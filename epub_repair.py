"""GUI-independent, conservative, diagnostic-driven EPUB repair engine.

Independently implemented from public EPUB 2/3 standards (zero AGPL/GPL code).
Every repair requires explicit approval, preserves untouched entries byte-for-byte,
verifies Native Document Audit (and optional EPUBCheck) before and after, refuses
newly introduced errors or ambiguous targets, creates a verified backup, and commits
atomically via persistence.py.
"""

from __future__ import annotations

from collections import Counter
import hashlib
import os
import posixpath
import re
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

_OPF_NS = 'http://www.idpf.org/2007/opf'
_ADOBE_PAGE_TEMPLATE_MT = 'application/vnd.adobe-page-template+xml'
_VALID_CSS_AT_RULES = frozenset({
    'charset', 'namespace', 'import', 'media', 'font-face', 'page', 'supports', 'layer',
})
_MAX_CSS_SNIFF_BYTES = 2 << 20

AUTO_REPAIR_SCOPE_SUMMARY = (
    'Auto-repair checks unambiguous issues only: mimetype order/compression, image and structurally verified '
    '.css stylesheet manifest media-type mismatches, unique case-only spine idrefs and relative links, '
    'empty attribute-free <span> shells, and unique TOC fragment prefixes. '
    'Adobe Page Templates (.xpgt), XML/JSON/malformed resources, ambiguous matches, editorial advisories, '
    'and DRM/encrypted files are intentionally left untouched.'
)


def _css_balanced(text: str) -> bool:
    """Reject unclosed strings, comments, or brackets before trusting EOF-recovered CSS."""
    stack: list[str] = []
    quote = ''
    i = 0
    n = len(text)
    pairs = {')': '(', ']': '[', '}': '{'}
    while i < n:
        c = text[i]
        i += 1
        if c == '\\':
            if i >= n:
                return False
            i += 1
        elif quote:
            if c == quote:
                quote = ''
        elif c in ('"', "'"):
            quote = c
        elif c == '/' and i < n and text[i] == '*':
            end = text.find('*/', i + 1)
            if end < 0:
                return False
            i = end + 2
        elif c in '([{':
            stack.append(c)
            if len(stack) > 64:
                return False
        elif c in pairs:
            if not stack or stack.pop() != pairs[c]:
                return False
    return not stack and not quote


_CSS_PROP_RE = re.compile(r'^(?:--|-?[a-zA-Z_])[a-zA-Z0-9_-]*$')


def _css_tokens_have_error(tokens: Any, depth: int = 0) -> bool:
    if depth > 24:
        return True
    for tok in tokens:
        if tok.type == 'error':
            return True
        inner = getattr(tok, 'content', None) or getattr(tok, 'arguments', None)
        if inner and _css_tokens_have_error(inner, depth + 1):
            return True
    return False


def _valid_css_selector(prelude: Any) -> bool:
    """Require a non-empty, error-free selector with at least one CSS selector atom."""
    import tinycss2
    sel = tinycss2.serialize(prelude).strip()
    if not sel or _css_tokens_have_error(prelude):
        return False
    sig = [t for t in prelude if t.type not in ('whitespace', 'comment')]
    if not sig:
        return False
    has_atom = False
    i = 0
    while i < len(sig):
        t = sig[i]
        if t.type in ('curly-block', 'string', 'number', 'error'):
            return False
        if t.type in ('ident', 'hash', 'square-block'):
            has_atom = True
        elif t.type == 'literal' and t.value == '*':
            has_atom = True
        elif t.type == 'literal' and t.value == '.':
            if i + 1 < len(sig) and sig[i + 1].type == 'ident':
                has_atom = True
                i += 1
            else:
                return False
        elif t.type == 'literal' and t.value == ':':
            if i + 1 < len(sig) and sig[i + 1].type == 'literal' and sig[i + 1].value == ':':
                i += 1
            if i + 1 < len(sig) and sig[i + 1].type in ('ident', 'function'):
                has_atom = True
                i += 1
            else:
                return False
        i += 1
    return has_atom


def _validate_css_declarations(content: Any) -> tuple[bool, int]:
    """Require every item in a declaration block to be a valid CSS property: value pair."""
    import tinycss2
    count = 0
    for item in tinycss2.parse_blocks_contents(content, skip_comments=True, skip_whitespace=True):
        if item.type != 'declaration':
            return False, 0
        if not _CSS_PROP_RE.fullmatch(item.name or ''):
            return False, 0
        val_txt = tinycss2.serialize(item.value).strip()
        if not val_txt or _css_tokens_have_error(item.value):
            return False, 0
        count += 1
    return True, count


def _validate_css_rules(rules: Any, *, depth: int = 0) -> tuple[bool, int, bool]:
    """Validate parsed stylesheet rules conservatively.

    Returns ``(ok, valid_declaration_count, has_valid_import)``.
    """
    import tinycss2
    if depth > 16:
        return False, 0, False
    total_decls = 0
    has_import = False
    for rule in rules:
        if rule.type == 'qualified-rule':
            if not _valid_css_selector(rule.prelude) or rule.content is None:
                return False, 0, False
            ok_d, n_d = _validate_css_declarations(rule.content)
            if not ok_d or n_d == 0:
                return False, 0, False
            total_decls += n_d
        elif rule.type == 'at-rule':
            kind = rule.lower_at_keyword
            if kind not in _VALID_CSS_AT_RULES:
                return False, 0, False
            if kind in ('charset', 'namespace', 'import'):
                if rule.content is not None or _css_tokens_have_error(rule.prelude):
                    return False, 0, False
                has_target = any(t.type in ('string', 'url') or (t.type == 'function' and t.lower_name == 'url') for t in rule.prelude)
                if not has_target:
                    return False, 0, False
                if kind == 'import':
                    has_import = True
            elif kind in ('font-face', 'page'):
                if rule.content is None:
                    return False, 0, False
                ok_d, n_d = _validate_css_declarations(rule.content)
                if not ok_d or n_d == 0:
                    return False, 0, False
                total_decls += n_d
            elif kind in ('media', 'supports', 'layer'):
                if rule.content is None or _css_tokens_have_error(rule.prelude):
                    return False, 0, False
                if not tinycss2.serialize(rule.prelude).strip():
                    return False, 0, False
                nested = tinycss2.parse_stylesheet(rule.content, skip_comments=True, skip_whitespace=True)
                ok_n, n_d, imp_n = _validate_css_rules(nested, depth=depth + 1)
                if not ok_n:
                    return False, 0, False
                total_decls += n_d
                has_import = has_import or imp_n
        else:
            return False, 0, False
    return True, total_decls, has_import


def _is_verified_css_bytes(data: bytes) -> bool:
    """Conservatively verify genuine UTF-8 CSS stylesheets (rejecting XML, JSON, and malformed rules).

    Supported subset: standard qualified rules with valid selector atoms and non-empty
    property: value declarations, plus @charset, @namespace, @import, @font-face, @page,
    @media, @supports, and @layer. Requires at least one valid declaration or @import.
    """
    if not data or len(data) > _MAX_CSS_SNIFF_BYTES or b'\x00' in data:
        return False
    try:
        text = data.decode('utf-8')
    except UnicodeDecodeError:
        return False
    stripped = text.lstrip('\ufeff').lstrip()
    if not stripped or stripped.startswith(('<', '{', '[')) or not _css_balanced(text):
        return False
    try:
        import tinycss2
        rules = tinycss2.parse_stylesheet(text, skip_comments=True, skip_whitespace=True)
    except Exception:
        return False
    ok, decl_count, has_import = _validate_css_rules(rules, depth=0)
    return bool(ok and (decl_count >= 1 or has_import))


def _safe_xml_parser() -> etree.XMLParser:
    return etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)


def _localname(el: Any) -> str:
    tag = getattr(el, 'tag', None)
    if not isinstance(tag, str):
        return ''
    return etree.QName(el).localname.lower() if '{' in tag else tag.lower()


def _close_open_preview(path: Path) -> None:
    dprev = sys.modules.get('document_preview')
    if dprev is not None and hasattr(dprev, 'DEFAULT_PREVIEW_MANAGER'):
        dprev.DEFAULT_PREVIEW_MANAGER.close_for_path(path)


def _sniff_media_type(data: bytes, name: str) -> str:
    if data.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'image/png'
    if data.startswith(b'\xff\xd8\xff'):
        return 'image/jpeg'
    if data[:6] in (b'GIF87a', b'GIF89a'):
        return 'image/gif'
    if data.startswith(b'RIFF') and data[8:12] == b'WEBP':
        return 'image/webp'
    if name.lower().endswith('.svg'):
        return 'image/svg+xml'
    return ''


@dataclass(frozen=True)
class RepairProposal:
    repair_id: str
    kind: str  # 'mimetype_order' | 'media_type_mismatch' | 'case_broken_link' | 'case_spine_idref' | 'broken_toc_fragment' | 'empty_inline_shell'
    target_entry: str
    description: str
    before: str
    after: str
    payload: dict[str, Any]


@dataclass(frozen=True)
class RepairPlan:
    path: Path
    source_snapshot: tx.Snapshot
    proposals: tuple[RepairProposal, ...]
    skipped_ambiguous: tuple[str, ...] = ()


@dataclass(frozen=True)
class RepairResult:
    path: Path
    committed: bool
    applied_ids: tuple[str, ...]
    backup_path: Path | None = None
    changed_entries: tuple[str, ...] = ()
    before_errors: int = 0
    after_errors: int = 0
    warning: str = ''


def _rid(kind: str, entry: str, detail: str) -> str:
    return hashlib.sha256(f'{kind}|{entry}|{detail}'.encode('utf-8')).hexdigest()[:16]


def _resolve_opf_path(zf: zipfile.ZipFile) -> str:
    c_root = etree.fromstring(zf.read('META-INF/container.xml'), parser=_safe_xml_parser())
    rfs = c_root.xpath('//*[local-name()="rootfile"]/@full-path')
    if not rfs:
        raise tx.IntegrityError('EPUB container.xml missing rootfile.')
    return posixpath.normpath(urllib.parse.unquote(str(rfs[0]).strip()))


def plan_epub_repairs(epub_path: Path | str) -> RepairPlan:
    """Scan an EPUB read-only and propose conservative, unambiguous structural repairs."""
    p = Path(epub_path).resolve()
    prot = dp.analyze_protection(p)
    if not prot.editable:
        raise tx.IntegrityError(prot.summary)
    snap = tx.Snapshot.read(p)
    proposals: list[RepairProposal] = []
    ambiguous: list[str] = []

    with zipfile.ZipFile(p, 'r') as zf:
        infos = zf.infolist()
        names = [zi.filename for zi in infos]
        name_set = set(names)
        ci_map: dict[str, list[str]] = {}
        for n in names:
            ci_map.setdefault(n.casefold(), []).append(n)

        # 1. mimetype_order / compression
        if 'mimetype' in name_set:
            mi = zf.getinfo('mimetype')
            if names[0] != 'mimetype' or mi.compress_type != zipfile.ZIP_STORED:
                proposals.append(RepairProposal(
                    repair_id=_rid('mimetype_order', 'mimetype', f'{names[0]}:{mi.compress_type}'),
                    kind='mimetype_order',
                    target_entry='mimetype',
                    description='Move mimetype to first archive entry and store uncompressed.',
                    before=f'index={names.index("mimetype")}, compress={mi.compress_type}',
                    after='index=0, compress=STORED',
                    payload={},
                ))

        if 'META-INF/container.xml' not in name_set:
            return RepairPlan(p, snap, tuple(proposals), tuple(ambiguous))
        opf_path = _resolve_opf_path(zf)
        opf_dir = posixpath.dirname(opf_path)
        opf_root = etree.fromstring(zf.read(opf_path), parser=_safe_xml_parser())

        manifest_ids: dict[str, list[str]] = {}
        manifest_items: list[tuple[str, str, str, str]] = []
        nav_entries: list[str] = []
        xhtml_entries: list[str] = []
        for item in opf_root.xpath('//*[local-name()="manifest"]/*[local-name()="item"]'):
            iid = (item.get('id') or '').strip()
            href = urllib.parse.unquote((item.get('href') or '').strip()).split('#', 1)[0]
            mt = (item.get('media-type') or '').strip().lower()
            props = (item.get('properties') or '').strip().split()
            if iid:
                manifest_ids.setdefault(iid.casefold(), []).append(iid)
            joined = posixpath.normpath(posixpath.join(opf_dir, href)) if opf_dir else posixpath.normpath(href)
            manifest_items.append((iid, joined, mt, ' '.join(props)))
            if 'nav' in props and joined in name_set:
                nav_entries.append(joined)
            if ('html' in mt or joined.lower().endswith(('.xhtml', '.html'))) and joined in name_set:
                xhtml_entries.append(joined)

        # Collect stylesheet <link> targets from XHTML documents before media-type verification
        stylesheet_targets: set[str] = set()
        for xe in xhtml_entries:
            try:
                xr = etree.fromstring(zf.read(xe), parser=_safe_xml_parser())
            except Exception:
                continue
            bdir = posixpath.dirname(xe)
            for el in xr.xpath('//*[local-name()="link" and @href]'):
                rels = (el.get('rel') or '').lower().split()
                if 'stylesheet' not in rels:
                    continue
                href = (el.get('href') or '').strip()
                if not href or ':' in href.split('/', 1)[0] or href.startswith('#'):
                    continue
                path_part = urllib.parse.unquote(href).split('#', 1)[0]
                if not path_part:
                    continue
                joined = posixpath.normpath(posixpath.join(bdir, path_part)) if bdir else posixpath.normpath(path_part)
                stylesheet_targets.add(joined)

        # 2. media_type_mismatch (images + verified genuine .css stylesheets only)
        for iid, rpath, mt, _props in manifest_items:
            if rpath not in name_set:
                continue
            if mt.startswith('image/'):
                sniffed = _sniff_media_type(zf.read(rpath)[:32], rpath)
                if sniffed and sniffed != mt:
                    proposals.append(RepairProposal(
                        repair_id=_rid('media_type_mismatch', opf_path, f'{iid}:{sniffed}'),
                        kind='media_type_mismatch',
                        target_entry=opf_path,
                        description=f'Update manifest item {iid!r} media-type to match actual file bytes.',
                        before=f'{iid}: {mt}',
                        after=f'{iid}: {sniffed}',
                        payload={'item_id': iid, 'old_mt': mt, 'new_mt': sniffed},
                    ))
                continue
            # Never convert legacy Adobe Page Templates (.xpgt) or XML declarations to text/css.
            low_path = rpath.lower()
            if mt == _ADOBE_PAGE_TEMPLATE_MT or low_path.endswith('.xpgt'):
                continue
            if (
                mt != 'text/css'
                and low_path.endswith('.css')
                and rpath in stylesheet_targets
                and not mt.startswith(('font/', 'audio/', 'video/'))
                and not mt.endswith('+xml')
                and mt not in ('application/xml', 'text/xml')
            ):
                if _is_verified_css_bytes(zf.read(rpath)):
                    proposals.append(RepairProposal(
                        repair_id=_rid('media_type_mismatch', opf_path, f'{iid}:text/css'),
                        kind='media_type_mismatch',
                        target_entry=opf_path,
                        description=f'Update verified CSS stylesheet {iid!r} media-type to text/css (resource bytes preserved).',
                        before=f'{iid}: {mt or "(empty)"}',
                        after=f'{iid}: text/css',
                        payload={'item_id': iid, 'old_mt': mt, 'new_mt': 'text/css'},
                    ))
                else:
                    ambiguous.append(
                        f'Skipped stylesheet media-type repair for {rpath!r} (declared {mt!r}): '
                        'content could not be verified as valid non-XML CSS.'
                    )

        # 3. case_spine_idref
        exact_ids = {i for lst in manifest_ids.values() for i in lst}
        for iref in opf_root.xpath('//*[local-name()="spine"]/*[local-name()="itemref"]'):
            idref = (iref.get('idref') or '').strip()
            if idref and idref not in exact_ids:
                cands = manifest_ids.get(idref.casefold(), [])
                if len(cands) == 1:
                    proposals.append(RepairProposal(
                        repair_id=_rid('case_spine_idref', opf_path, f'{idref}->{cands[0]}'),
                        kind='case_spine_idref',
                        target_entry=opf_path,
                        description=f'Fix case-mismatched spine idref {idref!r} -> {cands[0]!r}.',
                        before=f'idref="{idref}"',
                        after=f'idref="{cands[0]}"',
                        payload={'old_idref': idref, 'new_idref': cands[0]},
                    ))
                elif len(cands) > 1:
                    ambiguous.append(f'Ambiguous spine idref {idref!r}: {cands}')

        # Cache parsed XHTML IDs for TOC fragment repairs
        entry_ids_cache: dict[str, list[str]] = {}
        for xe in set(xhtml_entries + nav_entries):
            try:
                xr = etree.fromstring(zf.read(xe), parser=_safe_xml_parser())
                entry_ids_cache[xe] = sorted({(el.get('id') or '').strip() for el in xr.xpath('//*[@id]') if (el.get('id') or '').strip()})
            except Exception:
                continue

        # 4. case_broken_link + 5. empty_inline_shell
        for xe in xhtml_entries:
            try:
                xr = etree.fromstring(zf.read(xe), parser=_safe_xml_parser())
            except Exception:
                continue
            bdir = posixpath.dirname(xe)
            for el in xr.iter():
                for attr in ('src', 'href'):
                    val = el.get(attr)
                    if not val or ':' in val.split('/', 1)[0] or val.startswith('#'):
                        continue
                    path_part, sep, frag = urllib.parse.unquote(val).partition('#')
                    joined = posixpath.normpath(posixpath.join(bdir, path_part)) if bdir else posixpath.normpath(path_part)
                    if joined not in name_set:
                        matches = ci_map.get(joined.casefold(), [])
                        if len(matches) == 1:
                            rel_new = posixpath.relpath(matches[0], bdir or '.')
                            if rel_new.startswith('./'):
                                rel_new = rel_new[2:]
                            new_val = rel_new + (sep + frag if sep else '')
                            proposals.append(RepairProposal(
                                repair_id=_rid('case_broken_link', xe, f'{attr}:{val}->{new_val}'),
                                kind='case_broken_link',
                                target_entry=xe,
                                description=f'Fix case-mismatched {attr} reference in {xe}.',
                                before=f'{attr}="{val}"',
                                after=f'{attr}="{new_val}"',
                                payload={'attr': attr, 'old_val': val, 'new_val': new_val},
                            ))
                        elif len(matches) > 1:
                            ambiguous.append(f'Ambiguous case link {val!r} in {xe}: {matches}')
                # empty attribute-free <span>
                if _localname(el) == 'span' and not el.attrib and not el.text and len(el) == 0:
                    proposals.append(RepairProposal(
                        repair_id=_rid('empty_inline_shell', xe, f'span:{len(proposals)}'),
                        kind='empty_inline_shell',
                        target_entry=xe,
                        description=f'Remove empty attribute-free <span> in {xe}.',
                        before='<span/>',
                        after='',
                        payload={'tag': 'span'},
                    ))

        # 6. broken_toc_fragment (unique unambiguous prefix match only)
        for ne in nav_entries:
            try:
                nr = etree.fromstring(zf.read(ne), parser=_safe_xml_parser())
            except Exception:
                continue
            bdir = posixpath.dirname(ne)
            for a in nr.xpath('//*[local-name()="nav"]//*[local-name()="a" and @href]'):
                href = a.get('href') or ''
                if '#' not in href or ':' in href.split('/', 1)[0]:
                    continue
                path_part, _, frag = urllib.parse.unquote(href).partition('#')
                if not frag:
                    continue
                target_file = ne if not path_part else (posixpath.normpath(posixpath.join(bdir, path_part)) if bdir else posixpath.normpath(path_part))
                ids_in_target = entry_ids_cache.get(target_file)
                if not ids_in_target or frag in ids_in_target:
                    continue
                prefix_matches = [tid for tid in ids_in_target if tid.startswith(frag)]
                if len(prefix_matches) == 1:
                    new_href = f'{path_part}#{prefix_matches[0]}' if path_part else f'#{prefix_matches[0]}'
                    proposals.append(RepairProposal(
                        repair_id=_rid('broken_toc_fragment', ne, f'{href}->{new_href}'),
                        kind='broken_toc_fragment',
                        target_entry=ne,
                        description=f'Fix broken TOC fragment #{frag} -> #{prefix_matches[0]} in {ne}.',
                        before=href,
                        after=new_href,
                        payload={'old_href': href, 'new_href': new_href},
                    ))
                elif len(prefix_matches) > 1:
                    ambiguous.append(f'Ambiguous TOC fragment {href!r} in {ne}: {prefix_matches}')

    return RepairPlan(p, snap, tuple(proposals), tuple(ambiguous))


def apply_repairs_to_zip(src_path: Path, dst_tmp: Path, selected: list[RepairProposal]) -> tuple[str, ...]:
    """Apply selected RepairProposals to src_path ZIP writing byte-preserving dst_tmp."""
    by_entry: dict[str, list[RepairProposal]] = {}
    for rp in selected:
        if rp.kind != 'mimetype_order':
            by_entry.setdefault(rp.target_entry, []).append(rp)
    fix_mime = any(rp.kind == 'mimetype_order' for rp in selected)
    changed: set[str] = {'mimetype'} if fix_mime else set()

    with zipfile.ZipFile(src_path, 'r') as zin:
        replaced: dict[str, bytes] = {}
        for entry, rps in by_entry.items():
            root = etree.fromstring(zin.read(entry), parser=_safe_xml_parser())
            for rp in rps:
                if rp.kind == 'media_type_mismatch':
                    for el in root.xpath(f'//*[local-name()="manifest"]/*[local-name()="item" and @id={rp.payload["item_id"]!r}]'):
                        el.set('media-type', rp.payload['new_mt'])
                elif rp.kind == 'case_spine_idref':
                    for el in root.xpath(f'//*[local-name()="spine"]/*[local-name()="itemref" and @idref={rp.payload["old_idref"]!r}]'):
                        el.set('idref', rp.payload['new_idref'])
                elif rp.kind == 'case_broken_link':
                    attr = rp.payload['attr']
                    for el in root.iter():
                        if el.get(attr) == rp.payload['old_val']:
                            el.set(attr, rp.payload['new_val'])
                elif rp.kind == 'broken_toc_fragment':
                    for el in root.xpath('//*[local-name()="nav"]//*[local-name()="a" and @href]'):
                        if el.get('href') == rp.payload['old_href']:
                            el.set('href', rp.payload['new_href'])
                elif rp.kind == 'empty_inline_shell':
                    for el in list(root.iter()):
                        if _localname(el) == 'span' and not el.attrib and not el.text and len(el) == 0:
                            par = el.getparent()
                            if par is not None:
                                tail = el.tail or ''
                                prev = el.getprevious()
                                if tail:
                                    if prev is not None:
                                        prev.tail = (prev.tail or '') + tail
                                    else:
                                        par.text = (par.text or '') + tail
                                par.remove(el)
                                break
            replaced[entry] = etree.tostring(root, encoding='utf-8', xml_declaration=False)
            changed.add(entry)

        infos = zin.infolist()
        if fix_mime:
            ordered = [zi for zi in infos if zi.filename == 'mimetype'] + [zi for zi in infos if zi.filename != 'mimetype']
        else:
            ordered = infos

        with zipfile.ZipFile(dst_tmp, 'w') as zout:
            for zi in ordered:
                nzi = zipfile.ZipInfo(zi.filename, date_time=zi.date_time)
                nzi.external_attr = zi.external_attr
                nzi.create_system = zi.create_system
                nzi.comment = zi.comment
                if zi.filename == 'mimetype':
                    nzi.compress_type = zipfile.ZIP_STORED
                else:
                    nzi.compress_type = zi.compress_type if zi.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED) else zipfile.ZIP_DEFLATED
                if zi.filename in replaced:
                    zout.writestr(nzi, replaced[zi.filename])
                else:
                    with zin.open(zi, 'r') as fin, zout.open(nzi, 'w') as fout:
                        while True:
                            chunk = fin.read(65536)
                            if not chunk:
                                break
                            fout.write(chunk)
    return tuple(sorted(changed))


def apply_epub_repairs(
    plan: RepairPlan,
    approved_ids: list[str] | tuple[str, ...],
    *,
    backup: bool = True,
    validate_native: bool = True,
    epubcheck_jar: str = '',
    java_path: str = 'java',
    require_epubcheck: bool = False,
    cancel: Callable[[], bool] | None = None,
) -> RepairResult:
    """Apply explicitly approved repairs with backup, validation, and atomic commit."""
    if not approved_ids:
        return RepairResult(plan.path, committed=False, applied_ids=())
    if len(set(approved_ids)) != len(approved_ids):
        raise tx.IntegrityError('Duplicate repair IDs in selection.')
    by_id = {p.repair_id: p for p in plan.proposals}
    unknown = [i for i in approved_ids if i not in by_id]
    if unknown:
        raise tx.IntegrityError(f'Unknown or stale repair ID(s): {unknown}')
    selected = [by_id[i] for i in approved_ids]

    _close_open_preview(plan.path)
    with tx.directory_lock(plan.path.parent):
        plan.source_snapshot.verify()
        prot = dp.analyze_protection(plan.path)
        if not prot.editable:
            raise tx.IntegrityError(prot.summary)
        if cancel and cancel():
            raise tx.IntegrityError('Cancelled before repair.')
        pre_errs = 0
        base_counts: Counter[tuple[str, str, str, str]] = Counter()
        jar_str = str(epubcheck_jar or '').strip()
        java_str = str(java_path or 'java').strip() or 'java'
        if require_epubcheck and not jar_str:
            raise tx.IntegrityError(
                'Baseline validation failed (epubcheck: unavailable - Official EPUBCheck JAR is not configured or not found.).'
            )
        if validate_native or require_epubcheck or jar_str:
            val_eng = 'both' if (validate_native and (jar_str or require_epubcheck)) else ('epubcheck' if (jar_str or require_epubcheck) else 'native')
            base = native_validation.validate_single_document(
                plan.path, engine=val_eng, epubcheck_jar=jar_str, java_path=java_str,
            )
            for o in base:
                if o.cancelled:
                    raise tx.IntegrityError(f'Baseline validation cancelled ({o.engine}).')
                if not o.complete or o.status not in ('completed', 'completed_with_findings'):
                    raise tx.IntegrityError(f'Baseline validation failed ({o.engine}: {o.status} - {o.summary}).')
                for d in o.diagnostics:
                    if d.severity in ('fatal', 'error'):
                        base_counts[(o.engine, d.id, d.resource, d.message)] += 1
            pre_errs = sum(base_counts.values())

        with tx.sibling(plan.path, 'repair', '.epub') as tmp:
            changed = apply_repairs_to_zip(plan.path, tmp, selected)
            tx._sync(tmp)
            cand_snap = tx.Snapshot.read(tmp)
            post_errs = 0
            if validate_native or require_epubcheck or jar_str:
                cand = native_validation.validate_single_document(
                    tmp, engine=val_eng, epubcheck_jar=jar_str, java_path=java_str,
                )
                cand_counts: Counter[tuple[str, str, str, str]] = Counter()
                for o in cand:
                    if o.cancelled:
                        raise tx.IntegrityError(f'Candidate validation cancelled ({o.engine}).')
                    if not o.complete or o.status not in ('completed', 'completed_with_findings'):
                        raise tx.IntegrityError(f'Candidate validation failed ({o.engine}: {o.status} - {o.summary}).')
                    for d in o.diagnostics:
                        if d.severity in ('fatal', 'error'):
                            cand_counts[(o.engine, d.id, d.resource, d.message)] += 1
                post_errs = sum(cand_counts.values())
                new_errs = cand_counts - base_counts
                if new_errs:
                    sample = sorted(new_errs.keys())[0]
                    raise tx.IntegrityError(
                        f'Repair refused: introduced {sum(new_errs.values())} new validation error(s) ({sample[1]}: {sample[3]}).'
                    )
            cand_snap.verify()
            plan.source_snapshot.verify()
            if cancel and cancel():
                raise tx.IntegrityError('Cancelled before publishing repair.')
            saved_bak = tx.publish_backup(plan.source_snapshot, plan.path) if backup else None
            cand_snap.verify()
            plan.source_snapshot.verify()
            if cancel and cancel():
                raise tx.IntegrityError('Cancelled before publishing repair.')
            os.replace(tmp, plan.path)

        warning = ''
        try:
            tx._sync_dir(plan.path.parent)
        except OSError:
            warning = 'Directory sync failed. Durability is uncertain.'
        return RepairResult(plan.path, True, tuple(approved_ids), saved_bak, changed, pre_errs, post_errs, warning)
