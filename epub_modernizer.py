"""GUI-independent conservative EPUB 2 -> EPUB 3 modernization evaluator and converter.

Performs semantic migration (never merely changing @version):
- Generates a valid EPUB 3 navigation document (nav.xhtml, properties="nav", <nav epub:type="toc">)
  from toc.ncx (or spine headings if NCX absent) while keeping toc.ncx intact for EPUB 2 compatibility.
- Upgrades package @version to "3.0" and ensures <meta property="dcterms:modified">.
- Migrates EPUB 2 <meta name="cover" content="..."/> to manifest properties="cover-image".
- Preserves all existing metadata, accessibility properties, and content document bytes.
- Refuses DRM, already-EPUB-3, or malformed packages; commits atomically with verified backup.
"""

from __future__ import annotations

from collections import Counter
import datetime
import html
import os
import posixpath
import sys
import urllib.parse
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from lxml import etree

import document_protection as dp
import native_validation
import persistence as tx

OPF_NS = 'http://www.idpf.org/2007/opf'
DC_NS = 'http://purl.org/dc/elements/1.1/'


def _safe_xml_parser() -> etree.XMLParser:
    return etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)


def _close_open_preview(path: Path) -> None:
    dprev = sys.modules.get('document_preview')
    if dprev is not None and hasattr(dprev, 'DEFAULT_PREVIEW_MANAGER'):
        dprev.DEFAULT_PREVIEW_MANAGER.close_for_path(path)


@dataclass(frozen=True)
class ModernizationPlan:
    path: Path
    source_snapshot: tx.Snapshot
    eligible: bool
    reason: str
    changes: tuple[str, ...] = ()
    nav_entry: str = ''
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class ModernizationResult:
    path: Path
    committed: bool
    nav_entry: str = ''
    backup_path: Path | None = None
    warning: str = ''


_GUIDE_TO_LANDMARK = {
    'cover': 'cover',
    'title-page': 'titlepage',
    'toc': 'toc',
    'index': 'index',
    'glossary': 'glossary',
    'acknowledgements': 'acknowledgments',
    'bibliography': 'bibliography',
    'colophon': 'colophon',
    'copyright-page': 'copyright-page',
    'dedication': 'dedication',
    'epigraph': 'epigraph',
    'foreword': 'foreword',
    'loi': 'loi',
    'lot': 'lot',
    'notes': 'endnotes',
    'preface': 'preface',
    'text': 'bodymatter',
}


def _relativize_href(raw_src: str, base_dir: str, nav_dir: str) -> str:
    s = (raw_src or '').strip()
    if not s or ':' in s.split('/', 1)[0] or s.startswith('/'):
        return s
    path_part, sep, frag = s.partition('#')
    unquoted = urllib.parse.unquote(path_part)
    joined = posixpath.normpath(posixpath.join(base_dir, unquoted)) if base_dir else posixpath.normpath(unquoted)
    rel = posixpath.relpath(joined, nav_dir or '.')
    return rel + (sep + frag if sep else '')


def _extract_ncx_tree(parent_el: Any, ncx_dir: str, nav_dir: str) -> list[tuple[str, str, list[Any]]]:
    nodes: list[tuple[str, str, list[Any]]] = []
    for np in parent_el.xpath('./*[local-name()="navPoint"]'):
        lab = ''.join(np.xpath('./*[local-name()="navLabel"]/*[local-name()="text"]/text()')).strip()
        src = ''.join(np.xpath('./*[local-name()="content"]/@src')).strip()
        children = _extract_ncx_tree(np, ncx_dir, nav_dir)
        if lab and src:
            nodes.append((lab, _relativize_href(src, ncx_dir, nav_dir), children))
        elif children:
            nodes.extend(children)
    return nodes


def _render_toc_ol(items: list[tuple[str, str, list[Any]]], indent: str = '      ') -> str:
    lines: list[str] = [f'{indent}<ol>']
    inner = indent + '  '
    for label, href, children in items:
        link = f'<a href="{html.escape(href, quote=True)}">{html.escape(label)}</a>'
        if children:
            lines.append(f'{inner}<li>{link}')
            lines.append(_render_toc_ol(children, inner + '  '))
            lines.append(f'{inner}</li>')
        else:
            lines.append(f'{inner}<li>{link}</li>')
    lines.append(f'{indent}</ol>')
    return '\n'.join(lines)


def _build_nav_xhtml(
    title: str,
    toc_items: list[tuple[str, str, list[Any]]],
    landmarks: list[tuple[str, str, str]] | None = None,
) -> bytes:
    toc_ol = _render_toc_ol(toc_items, '      ')
    lm_block = ''
    if landmarks:
        lm_lis = '\n'.join(
            f'        <li><a epub:type="{html.escape(ltype, quote=True)}" '
            f'href="{html.escape(href, quote=True)}">{html.escape(label)}</a></li>'
            for ltype, href, label in landmarks
        )
        lm_block = (
            '    <nav epub:type="landmarks" id="landmarks">\n'
            '      <h2>Landmarks</h2>\n'
            '      <ol>\n'
            f'{lm_lis}\n'
            '      </ol>\n'
            '    </nav>\n'
        )
    doc = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">\n'
        f'  <head><title>{html.escape(title)}</title></head>\n'
        '  <body>\n'
        '    <nav epub:type="toc" id="toc">\n'
        f'      <h1>{html.escape(title)}</h1>\n'
        f'{toc_ol}\n'
        '    </nav>\n'
        f'{lm_block}'
        '  </body>\n'
        '</html>\n'
    )
    return doc.encode('utf-8')


def evaluate_epub2_modernization(epub_path: Path | str) -> ModernizationPlan:
    """Assess whether an EPUB 2 book can be conservatively modernized to EPUB 3."""
    p = Path(epub_path).resolve()
    prot = dp.analyze_protection(p)
    snap = tx.Snapshot.read(p)
    if not prot.editable:
        return ModernizationPlan(p, snap, False, prot.summary)
    try:
        with zipfile.ZipFile(p, 'r') as zf:
            names = set(zf.namelist())
            c_root = etree.fromstring(zf.read('META-INF/container.xml'), parser=_safe_xml_parser())
            opf_path = posixpath.normpath(urllib.parse.unquote(str(c_root.xpath('//*[local-name()="rootfile"]/@full-path')[0]).strip()))
            opf_dir = posixpath.dirname(opf_path)
            opf = etree.fromstring(zf.read(opf_path), parser=_safe_xml_parser())
            ver = (opf.get('version') or '').strip()
            if ver.startswith('3'):
                return ModernizationPlan(p, snap, False, f'Already EPUB {ver}.')
            changes = [
                f'Upgrade package version from {ver or "2.0"} to 3.0.',
                'Add EPUB 3 nav.xhtml navigation document while retaining toc.ncx compatibility.',
                'Add dcterms:modified timestamp metadata.',
            ]
            has_cover_meta = bool(opf.xpath('//*[local-name()="metadata"]/*[local-name()="meta" and @name="cover"]'))
            if has_cover_meta:
                changes.append('Add properties="cover-image" on existing cover manifest item.')
            nav_name = posixpath.join(opf_dir, 'nav.xhtml') if opf_dir else 'nav.xhtml'
            while nav_name in names:
                nav_name = posixpath.join(opf_dir, 'epub3-nav.xhtml') if opf_dir else 'epub3-nav.xhtml'
                if nav_name in names:
                    return ModernizationPlan(p, snap, False, 'Navigation document filename conflict.')
            # Pre-validate NCX if referenced so malformed/broken hierarchies refuse before writing
            spine = opf.xpath('./*[local-name()="spine"]')
            manifest = opf.xpath('./*[local-name()="manifest"]')
            if spine and manifest:
                ncx_id = (spine[0].get('toc') or '').strip()
                if ncx_id:
                    found_ncx = manifest[0].xpath(f'./*[local-name()="item" and @id={ncx_id!r}]')
                    if found_ncx:
                        ncx_href = urllib.parse.unquote(found_ncx[0].get('href') or '')
                        ncx_full = posixpath.normpath(posixpath.join(opf_dir, ncx_href)) if (ncx_href and opf_dir) else ncx_href
                        if ncx_full in names:
                            try:
                                ncx_root = etree.fromstring(zf.read(ncx_full), parser=_safe_xml_parser())
                                nm_els = ncx_root.xpath('//*[local-name()="navMap"]')
                                if not nm_els:
                                    return ModernizationPlan(p, snap, False, 'NCX navigation file is missing <navMap>.')
                            except Exception as exc:
                                return ModernizationPlan(p, snap, False, f'Unable to parse NCX navigation document: {exc}')
            return ModernizationPlan(
                p, snap, True, 'Eligible for conservative EPUB 2 -> EPUB 3 modernization.',
                changes=tuple(changes), nav_entry=nav_name,
                warnings=('Existing XHTML content documents are preserved byte-for-byte; run EPUBCheck after modernization for full EPUB 3 conformance.',),
            )
    except Exception as exc:
        return ModernizationPlan(p, snap, False, f'Unable to inspect EPUB: {exc}')


def modernize_epub2_to_epub3(
    plan: ModernizationPlan,
    *,
    backup: bool = True,
    validate_native: bool = True,
    epubcheck_jar: str = '',
    java_path: str = 'java',
    reject_new_errors: bool = True,
    require_epubcheck: bool = False,
    cancel: Callable[[], bool] | None = None,
) -> ModernizationResult:
    """Apply conservative EPUB 2 -> EPUB 3 modernization atomically with verified backup."""
    if not plan.eligible:
        raise tx.IntegrityError(plan.reason)
    _close_open_preview(plan.path)

    with tx.directory_lock(plan.path.parent):
        plan.source_snapshot.verify()
        prot = dp.analyze_protection(plan.path)
        if not prot.editable:
            raise tx.IntegrityError(prot.summary)
        if cancel and cancel():
            raise tx.IntegrityError('Cancelled before modernization.')

        with tx.sibling(plan.path, 'modernize', '.epub') as tmp:
            with zipfile.ZipFile(plan.path, 'r') as zin:
                names = set(zin.namelist())
                c_root = etree.fromstring(zin.read('META-INF/container.xml'), parser=_safe_xml_parser())
                opf_path = posixpath.normpath(urllib.parse.unquote(str(c_root.xpath('//*[local-name()="rootfile"]/@full-path')[0]).strip()))
                opf_dir = posixpath.dirname(opf_path)
                opf = etree.fromstring(zin.read(opf_path), parser=_safe_xml_parser())
                opf.set('version', '3.0')

                meta = opf.xpath('./*[local-name()="metadata"]')[0]
                manifest = opf.xpath('./*[local-name()="manifest"]')[0]
                spine = opf.xpath('./*[local-name()="spine"]')[0]

                # Title
                t_els = meta.xpath('./*[local-name()="title"]')
                book_title = (t_els[0].text or 'Table of Contents').strip() if t_els else 'Table of Contents'

                # Ensure dcterms:modified
                if not meta.xpath('./*[local-name()="meta" and @property="dcterms:modified"]'):
                    m_el = etree.SubElement(meta, f'{{{OPF_NS}}}meta')
                    m_el.set('property', 'dcterms:modified')
                    m_el.text = datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')

                # Migrate legacy OPF 2 opf:role and opf:file-as attributes on creator/contributor to EPUB 3 refines
                all_ids = {
                    (el.get('id') or '').strip()
                    for el in opf.iter()
                    if isinstance(el.tag, str) and (el.get('id') or '').strip()
                }
                existing_refines = {
                    ((m.get('refines') or '').strip(), (m.get('property') or '').strip())
                    for m in meta.xpath('./*[local-name()="meta" and @refines and @property]')
                }
                person_seq = 1
                opf_role_attr = f'{{{OPF_NS}}}role'
                opf_file_as_attr = f'{{{OPF_NS}}}file-as'
                for p_el in meta.xpath('./*[local-name()="creator" or local-name()="contributor"]'):
                    role_val = p_el.attrib.pop(opf_role_attr, None)
                    file_as_val = p_el.attrib.pop(opf_file_as_attr, None)
                    if role_val is None and file_as_val is None:
                        continue
                    pid = (p_el.get('id') or '').strip()
                    if not pid:
                        while f'person-{person_seq}' in all_ids:
                            person_seq += 1
                        pid = f'person-{person_seq}'
                        person_seq += 1
                        p_el.set('id', pid)
                        all_ids.add(pid)
                    ref_target = f'#{pid}'
                    if role_val and role_val.strip() and (ref_target, 'role') not in existing_refines:
                        rm = etree.SubElement(meta, f'{{{OPF_NS}}}meta')
                        rm.set('refines', ref_target)
                        rm.set('property', 'role')
                        rm.set('scheme', 'marc:relators')
                        rm.text = role_val.strip()
                        existing_refines.add((ref_target, 'role'))
                    if file_as_val and file_as_val.strip() and (ref_target, 'file-as') not in existing_refines:
                        fm = etree.SubElement(meta, f'{{{OPF_NS}}}meta')
                        fm.set('refines', ref_target)
                        fm.set('property', 'file-as')
                        fm.text = file_as_val.strip()
                        existing_refines.add((ref_target, 'file-as'))

                # Migrate cover meta -> properties="cover-image"
                cov_meta = meta.xpath('./*[local-name()="meta" and @name="cover"]')
                if cov_meta:
                    cid = (cov_meta[0].get('content') or '').strip()
                    if cid:
                        for it in manifest.xpath(f'./*[local-name()="item" and @id={cid!r}]'):
                            props = (it.get('properties') or '').split()
                            if 'cover-image' not in props:
                                props.append('cover-image')
                                it.set('properties', ' '.join(props))

                # Build nested TOC hierarchy from NCX (preserving parent/child navPoints and relative links)
                nav_dir = posixpath.dirname(plan.nav_entry)
                toc_items: list[tuple[str, str, list[Any]]] = []
                ncx_id = (spine.get('toc') or '').strip()
                ncx_href = ''
                if ncx_id:
                    found_ncx = manifest.xpath(f'./*[local-name()="item" and @id={ncx_id!r}]')
                    if found_ncx:
                        ncx_href = urllib.parse.unquote(found_ncx[0].get('href') or '')
                ncx_full = posixpath.normpath(posixpath.join(opf_dir, ncx_href)) if (ncx_href and opf_dir) else ncx_href
                if ncx_full and ncx_full in names:
                    ncx_dir = posixpath.dirname(ncx_full)
                    ncx_root = etree.fromstring(zin.read(ncx_full), parser=_safe_xml_parser())
                    nav_maps = ncx_root.xpath('//*[local-name()="navMap"]')
                    if not nav_maps:
                        raise tx.IntegrityError('NCX navigation document missing <navMap>.')
                    toc_items = _extract_ncx_tree(nav_maps[0], ncx_dir, nav_dir)
                if not toc_items:
                    id_to_href = {
                        (it.get('id') or '').strip(): (it.get('href') or '').strip()
                        for it in manifest.xpath('./*[local-name()="item"]')
                    }
                    for i, ir in enumerate(spine.xpath('./*[local-name()="itemref"]'), 1):
                        href = id_to_href.get((ir.get('idref') or '').strip(), '')
                        if href:
                            toc_items.append((f'Section {i}', _relativize_href(href, opf_dir, nav_dir), []))

                # Map standard EPUB 2 <guide><reference> elements to EPUB 3 landmarks
                landmarks: list[tuple[str, str, str]] = []
                for ref in opf.xpath('./*[local-name()="guide"]/*[local-name()="reference"]'):
                    gtype = (ref.get('type') or '').strip().lower()
                    ghref = (ref.get('href') or '').strip()
                    gtitle = (ref.get('title') or '').strip()
                    ltype = _GUIDE_TO_LANDMARK.get(gtype)
                    if ltype and ghref:
                        label = gtitle or gtype.replace('-', ' ').title()
                        landmarks.append((ltype, _relativize_href(ghref, opf_dir, nav_dir), label))

                nav_rel = posixpath.relpath(plan.nav_entry, opf_dir or '.')
                nav_bytes = _build_nav_xhtml(book_title, toc_items, landmarks=landmarks)
                nav_id = 'epub3-nav'
                existing_ids = {it.get('id') for it in manifest.xpath('./*[local-name()="item"]')}
                while nav_id in existing_ids:
                    nav_id += '-x'
                nav_item = etree.SubElement(manifest, f'{{{OPF_NS}}}item')
                nav_item.set('id', nav_id)
                nav_item.set('href', nav_rel)
                nav_item.set('media-type', 'application/xhtml+xml')
                nav_item.set('properties', 'nav')

                new_opf = etree.tostring(opf, encoding='utf-8', xml_declaration=True)

                infos = zin.infolist()
                ordered = [zi for zi in infos if zi.filename == 'mimetype'] + [zi for zi in infos if zi.filename != 'mimetype']
                with zipfile.ZipFile(tmp, 'w') as zout:
                    for zi in ordered:
                        nzi = zipfile.ZipInfo(zi.filename, date_time=zi.date_time)
                        nzi.external_attr = zi.external_attr
                        nzi.compress_type = zipfile.ZIP_STORED if zi.filename == 'mimetype' else (
                            zi.compress_type if zi.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED) else zipfile.ZIP_DEFLATED
                        )
                        zout.writestr(nzi, new_opf if zi.filename == opf_path else zin.read(zi.filename))
                    zout.writestr(plan.nav_entry, nav_bytes, compress_type=zipfile.ZIP_DEFLATED)

            tx._sync(tmp)
            cand_snap = tx.Snapshot.read(tmp)
            jar_str = str(epubcheck_jar or '').strip()
            java_str = str(java_path or 'java').strip() or 'java'
            if require_epubcheck and not jar_str:
                raise tx.IntegrityError(
                    'Baseline validation failed (epubcheck: unavailable - Official EPUBCheck JAR is not configured or not found.).'
                )
            if validate_native or require_epubcheck or jar_str:
                eng = 'both' if (validate_native and (jar_str or require_epubcheck)) else ('epubcheck' if (jar_str or require_epubcheck) else 'native')
                expected_engs = {'native', 'epubcheck'} if eng == 'both' else {eng}

                class _CancelShim:
                    def is_set(self) -> bool:
                        return bool(cancel and cancel())

                cancel_ev = _CancelShim() if cancel is not None else None

                def _run_gate(target_path: Path, label: str) -> Counter[tuple[str, str, str, str]]:
                    outcomes = native_validation.validate_single_document(
                        target_path,
                        engine=eng,
                        epubcheck_jar=jar_str,
                        java_path=java_str,
                        cancel_event=cancel_ev,
                    )
                    seen_engs: set[str] = set()
                    errs: Counter[tuple[str, str, str, str]] = Counter()
                    for o in outcomes:
                        seen_engs.add(o.engine)
                        if o.cancelled:
                            raise tx.IntegrityError(f'{label} validation cancelled ({o.engine}).')
                        if not o.complete or o.status not in ('completed', 'completed_with_findings'):
                            raise tx.IntegrityError(f'{label} validation failed ({o.engine}: {o.status} - {o.summary}).')
                        for d in o.diagnostics:
                            if d.severity in ('fatal', 'error'):
                                errs[(o.engine, d.id, d.resource, d.message)] += 1
                    missing_engs = sorted(expected_engs - seen_engs)
                    if missing_engs:
                        raise tx.IntegrityError(
                            f'{label} validation did not execute requested engine(s): {", ".join(missing_engs)}.'
                        )
                    return errs

                base_errs = _run_gate(plan.path, 'Baseline')
                cand_errs = _run_gate(tmp, 'Candidate')
                new_errs = cand_errs - base_errs
                if reject_new_errors and new_errs:
                    sample = sorted(new_errs.keys())[0]
                    raise tx.IntegrityError(
                        f'Modernization refused: introduced new validation error(s) '
                        f'({sample[0]}: {sample[1]} in {sample[2]} - {sample[3]}).'
                    )

            if cancel and cancel():
                raise tx.IntegrityError('Cancelled before publishing modernization.')
            saved_bak = tx.publish_backup(plan.source_snapshot, plan.path) if backup else None
            cand_snap.verify()
            plan.source_snapshot.verify()
            if cancel and cancel():
                raise tx.IntegrityError('Cancelled before publishing modernization.')
            os.replace(tmp, plan.path)

        warning = ''
        try:
            tx._sync_dir(plan.path.parent)
        except OSError:
            warning = 'Directory sync failed. Durability is uncertain.'
        return ModernizationResult(plan.path, True, plan.nav_entry, saved_bak, warning)
