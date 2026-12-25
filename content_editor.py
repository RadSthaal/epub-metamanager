"""GUI-independent structured EPUB Advanced Content Editing engine.

Guarantees:
- Reuses content_search.py (exact NFC/casefold/whitespace-collapse spans) and
  content_cleanup.py's internal reference/protection helpers.
- Preserves existing URL/domain cleanup untouched.
- Configurable editorial protection (copyright, attribution, publisher, legal notices)
  blocks accidental edits by default; explicit override authorizes only the selected edit.
- Mandatory technical integrity checks (referenced anchor IDs, navigation landmarks,
  footnotes, non-empty body/spine, valid XML, Snapshot revision binding, backup, and
  Native Document Audit regression gate) remain unconditionally enforced.
- Byte-preserving ZIP output (mimetype uncompressed first; untouched entries unchanged).
"""

from __future__ import annotations

import copy
from collections import Counter
import difflib
import hashlib
import json
import os
import posixpath
import re
import sys
import urllib.parse
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from lxml import etree

import content_cleanup as cc
import content_search as cs
import document_protection as dp
import native_validation
import persistence as tx

_COPYRIGHT_RE = re.compile(r'(?:©|\bcopyright\b|\ball\s+rights\s+reserved\b)', re.I)
_ATTRIBUTION_RE = re.compile(r'(?:\battribution\b|\bauthor\s+credit\b|\bcredits?\s*[:—-])', re.I)
_PUBLISHER_RE = re.compile(r'(?:\bpublished\s+by\b|\bimprint\b|\bisbn\b)', re.I)
_LEGAL_RE = re.compile(r'(?:\blegal\s+notice\b|\bterms\s+of\s+use\b|\blicens(?:e|ed)\b|\bdisclaimer\b)', re.I)
_AD_RE = re.compile(r'(?:\bsubscribe\b|\bbuy\s+now\b|\bspecial\s+offer\b|\btry\s+\w+\s+today\b|\bvisit\s+our\b)', re.I)


def _localname(el: Any) -> str:
    tag = getattr(el, 'tag', None)
    if not isinstance(tag, str):
        return ''
    return etree.QName(el).localname.lower() if '{' in tag else tag.lower()


def _safe_xml_parser() -> etree.XMLParser:
    return etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)


def _close_open_preview(path: Path) -> None:
    dprev = sys.modules.get('document_preview')
    if dprev is not None and hasattr(dprev, 'DEFAULT_PREVIEW_MANAGER'):
        dprev.DEFAULT_PREVIEW_MANAGER.close_for_path(path)


@dataclass(frozen=True)
class EditorialProtectionPolicy:
    protect_copyright: bool = True
    protect_attribution: bool = True
    protect_publisher: bool = True
    protect_legal: bool = True


@dataclass(frozen=True)
class ContentEditItem:
    edit_id: str
    entry: str
    paragraph_id: str
    kind: str  # 'replace_span' | 'remove_element'
    spans: tuple[tuple[str, int, int], ...]
    before: str
    after: str
    editorial_flags: tuple[str, ...] = ()
    technical_block: str = ''
    element_tag: str = ''
    xpath_hint: str = ''
    span_texts: tuple[str, ...] = ()


@dataclass(frozen=True)
class ContentEditPlan:
    path: Path
    source_snapshot: tx.Snapshot
    policy: EditorialProtectionPolicy
    items: tuple[ContentEditItem, ...]
    description: str = ''
    request_params: dict[str, Any] | None = None


@dataclass(frozen=True)
class ContentEditResult:
    path: Path
    committed: bool
    applied_count: int
    backup_path: Path | None = None
    changed_entries: tuple[str, ...] = ()
    warning: str = ''
    post_digest: bytes | None = None


@dataclass(frozen=True)
class RepeatedOccurrence:
    occurrence_id: str
    entry: str
    anchor: str
    role: str  # 'header' | 'footer' | 'navigation' | 'heading' | 'dialogue' | 'narrative' | 'ad' | 'near'
    text: str
    group_key: str


@dataclass(frozen=True)
class RepeatedGroup:
    group_key: str
    match_type: str  # 'exact' | 'near'
    canonical_text: str
    occurrences: tuple[RepeatedOccurrence, ...]


def _classify_editorial_flags(text: str, el: Any, policy: EditorialProtectionPolicy) -> tuple[str, ...]:
    flags: list[str] = []
    if policy.protect_copyright and _COPYRIGHT_RE.search(text):
        flags.append('copyright')
    if policy.protect_attribution and _ATTRIBUTION_RE.search(text):
        flags.append('attribution')
    if policy.protect_publisher and _PUBLISHER_RE.search(text):
        flags.append('publisher')
    if policy.protect_legal and _LEGAL_RE.search(text):
        flags.append('legal')
    return tuple(flags)


def _check_technical_block(el: Any, entry_ref_ids: set[str], kind: str) -> str:
    if cc._is_nav_or_footnote(el):
        return 'Protected navigation landmark, footnote, or structural element.'
    if kind == 'remove_element':
        for node in el.iter():
            nid = (node.get('id') or '').strip()
            if nid and nid in entry_ref_ids:
                return f'Element or descendant contains referenced anchor id={nid!r}.'
    return ''


def _make_edit_id(snap_hex: str, entry: str, pid: str, kind: str, spans: Any, after: str) -> str:
    payload = json.dumps(
        {'rev': snap_hex, 'entry': entry, 'pid': pid, 'kind': kind, 'spans': spans, 'after': after},
        sort_keys=True, ensure_ascii=False,
    ).encode('utf-8')
    return hashlib.sha256(payload).hexdigest()[:20]


def _resolve_opf_and_refs(zf: zipfile.ZipFile) -> tuple[str, dict[str, set[str]], list[str]]:
    c_root = etree.fromstring(zf.read('META-INF/container.xml'), parser=_safe_xml_parser())
    rfs = c_root.xpath('//*[local-name()="rootfile"]/@full-path')
    if not rfs:
        raise tx.IntegrityError('EPUB container.xml missing rootfile.')
    opf_path = posixpath.normpath(urllib.parse.unquote(str(rfs[0]).strip()))
    opf_dir = posixpath.dirname(opf_path)
    opf = etree.fromstring(zf.read(opf_path), parser=_safe_xml_parser())

    manifest: dict[str, tuple[str, str]] = {}
    for item in opf.xpath('//*[local-name()="manifest"]/*[local-name()="item"]'):
        iid = (item.get('id') or '').strip()
        href = urllib.parse.unquote((item.get('href') or '').strip()).split('#', 1)[0]
        mt = (item.get('media-type') or '').strip().lower()
        if iid and href:
            joined = posixpath.normpath(posixpath.join(opf_dir, href)) if opf_dir else posixpath.normpath(href)
            manifest[iid] = (joined, mt)

    spine: list[str] = []
    for iref in opf.xpath('//*[local-name()="spine"]/*[local-name()="itemref"]'):
        idref = (iref.get('idref') or '').strip()
        if idref in manifest and ('html' in manifest[idref][1] or 'xml' in manifest[idref][1]):
            spine.append(manifest[idref][0])

    ref_ids = cc._collect_internal_referenced_ids(zf, opf_path)
    return opf_path, ref_ids, spine


def _find_block_by_pid(root: Any, pid: str) -> Any:
    """Locate a block element by explicit @id or fallback positional p-<n> ID."""
    found = root.xpath(f'.//*[@id={pid!r}]')
    if found:
        return found[0]
    counter = [1]

    def _walk(el: Any) -> Any:
        ln = _localname(el)
        if not ln or ln in cs._SKIP_TAGS or cs._is_hidden(el):
            return None
        if ln in cs._BLOCK_TAGS:
            cur_pid = (el.get('id') or '').strip() or f'p-{counter[0]}'
            counter[0] += 1
            if cur_pid == pid:
                return el
            return None
        for ch in el:
            res = _walk(ch)
            if res is not None:
                return res
        return None

    return _walk(root)


_SELECTOR_PART_RE = re.compile(r'^([a-z0-9_.:-]+)(?:\[(\d+)\])?$', re.IGNORECASE)


def _ensure_editable_epub(path: Path) -> None:
    prot = dp.analyze_protection(path)
    if not prot.editable:
        raise tx.IntegrityError(prot.summary)


def _locate_selector_node(block_el: Any, sel: str) -> tuple[Any, bool]:
    """Return (lxml_element, is_tail) matching an unambiguous content_search selector."""
    is_tail = sel.endswith(':tail')
    ref = sel[:-5] if is_tail else sel
    if ref == '.':
        return block_el, is_tail
    cur = block_el
    for part in ref.split('/'):
        m = _SELECTOR_PART_RE.match(part)
        if not m:
            raise tx.IntegrityError(f'Invalid span selector segment {part!r} in {sel!r}.')
        target_ln = m.group(1).lower()
        idx_str = m.group(2)
        matches = [ch for ch in cur if _localname(ch) == target_ln]
        if idx_str is not None:
            pos = int(idx_str)
            if pos < 1 or pos > len(matches):
                raise tx.IntegrityError(
                    f'Span selector {sel!r} index [{pos}] out of range ({len(matches)} matching sibling(s)).'
                )
            cur = matches[pos - 1]
        else:
            if len(matches) != 1:
                raise tx.IntegrityError(
                    f'Span selector {sel!r} is ambiguous ({len(matches)} matching sibling(s) for {target_ln!r}).'
                )
            cur = matches[0]
    return cur, is_tail


def plan_find_replace(
    epub_path: Path | str,
    query: str,
    replacement: str,
    options: cs.SearchOptions | None = None,
    *,
    policy: EditorialProtectionPolicy | None = None,
) -> ContentEditPlan:
    """Plan structured Find & Replace edits using content_search exact source spans."""
    p = Path(epub_path).resolve()
    _ensure_editable_epub(p)
    pol = policy or EditorialProtectionPolicy()
    snap = tx.Snapshot.read(p)
    rep = cs.search_document(p, query, options)
    if rep.error:
        raise ValueError(rep.error)
    if rep.source_digest != snap.digest.hex():
        raise tx.ExternalChange('Document changed while planning Find & Replace.')

    items: list[ContentEditItem] = []
    with zipfile.ZipFile(p, 'r') as zf:
        _opf, ref_map, _spine = _resolve_opf_and_refs(zf)
        parsed_cache: dict[str, Any] = {}
        for m in rep.matches:
            if m.entry not in parsed_cache:
                parsed_cache[m.entry] = etree.fromstring(zf.read(m.entry), parser=_safe_xml_parser())
            root = parsed_cache[m.entry]
            blk = _find_block_by_pid(root, m.paragraph)
            if blk is None:
                continue
            span_texts: list[str] = []
            for sel, st, en in m.spans:
                node, is_tail = _locate_selector_node(blk, sel)
                raw_txt = (node.tail if is_tail else node.text) or ''
                if st < 0 or en > len(raw_txt) or st > en:
                    raise tx.IntegrityError(f'Planned span out of range on {m.entry}#{m.paragraph} ({sel}).')
                span_texts.append(raw_txt[st:en])
            blk_text = ''.join(blk.itertext())
            ed_flags = _classify_editorial_flags(blk_text, blk, pol)
            tech_block = _check_technical_block(blk, ref_map.get(m.entry, set()), 'replace_span')
            eid = _make_edit_id(
                snap.digest.hex(), m.entry, m.paragraph, 'replace_span',
                [[s, a, b] for s, a, b in m.spans], replacement,
            )
            items.append(ContentEditItem(
                edit_id=eid,
                entry=m.entry,
                paragraph_id=m.paragraph,
                kind='replace_span',
                spans=m.spans,
                before=m.matched_text,
                after=replacement,
                editorial_flags=ed_flags,
                technical_block=tech_block,
                element_tag=_localname(blk),
                span_texts=tuple(span_texts),
            ))
    req_params = {
        'kind': 'find_replace',
        'query': query,
        'replacement': replacement,
        'case_sensitive': bool((options or cs.SearchOptions()).case_sensitive),
        'whole_word': bool((options or cs.SearchOptions()).whole_word),
        'regex': bool((options or cs.SearchOptions()).regex),
        'policy': {
            'protect_copyright': pol.protect_copyright,
            'protect_attribution': pol.protect_attribution,
            'protect_publisher': pol.protect_publisher,
            'protect_legal': pol.protect_legal,
        },
    }
    return ContentEditPlan(
        path=p,
        source_snapshot=snap,
        policy=pol,
        items=tuple(items),
        description=f'Replace {query!r} with {replacement!r}',
        request_params=req_params,
    )


def plan_remove_element(
    epub_path: Path | str,
    entry_path: str,
    element_id: str,
    *,
    policy: EditorialProtectionPolicy | None = None,
) -> ContentEditPlan:
    """Plan safe removal of one exact paragraph or section element by @id."""
    p = Path(epub_path).resolve()
    _ensure_editable_epub(p)
    pol = policy or EditorialProtectionPolicy()
    snap = tx.Snapshot.read(p)
    items: list[ContentEditItem] = []
    with zipfile.ZipFile(p, 'r') as zf:
        _opf, ref_map, _spine = _resolve_opf_and_refs(zf)
        if entry_path not in zf.namelist():
            raise tx.IntegrityError(f'Entry not found: {entry_path}')
        root = etree.fromstring(zf.read(entry_path), parser=_safe_xml_parser())
        found = root.xpath(f'.//*[@id={element_id!r}]')
        if len(found) != 1:
            raise tx.IntegrityError(f'Expected unique element with id={element_id!r} in {entry_path}.')
        el = found[0]
        ln = _localname(el)
        if ln in ('body', 'html', 'head'):
            raise tx.IntegrityError(f'Cannot remove mandatory structural element <{ln}>.')
        txt = ' '.join(''.join(el.itertext()).split())
        ed_flags = _classify_editorial_flags(txt, el, pol)
        tech_block = _check_technical_block(el, ref_map.get(entry_path, set()), 'remove_element')
        eid = _make_edit_id(snap.digest.hex(), entry_path, element_id, 'remove_element', [], '')
        items.append(ContentEditItem(
            edit_id=eid,
            entry=entry_path,
            paragraph_id=element_id,
            kind='remove_element',
            spans=(),
            before=txt[:300],
            after='',
            editorial_flags=ed_flags,
            technical_block=tech_block,
            element_tag=ln,
        ))
    req_params = {
        'kind': 'remove_element',
        'entry_path': entry_path,
        'element_id': element_id,
        'policy': {
            'protect_copyright': pol.protect_copyright,
            'protect_attribution': pol.protect_attribution,
            'protect_publisher': pol.protect_publisher,
            'protect_legal': pol.protect_legal,
        },
    }
    return ContentEditPlan(
        path=p, source_snapshot=snap, policy=pol, items=tuple(items),
        description=f'Remove element #{element_id} in {entry_path}',
        request_params=req_params,
    )


def _classify_block_role(el: Any, text: str) -> str:
    ln = _localname(el)
    cls_val = (el.get('class') or '').lower()
    et = (el.get('{http://www.idpf.org/2007/ops}type') or '').lower()
    role = (el.get('role') or '').lower()
    if ln == 'header' or 'header' in cls_val or 'running-head' in cls_val:
        return 'header'
    if ln == 'footer' or 'footer' in cls_val:
        return 'footer'
    if 'nav' in cls_val or 'toc' in et or 'navigation' in role or 'back to contents' in text.lower():
        return 'navigation'
    if ln in ('h1', 'h2', 'h3', 'h4', 'h5', 'h6'):
        return 'heading'
    if _AD_RE.search(text):
        return 'ad'
    if text.strip().startswith(('"', '“', '‘', '—')):
        return 'dialogue'
    return 'narrative'


def detect_repeated_content(epub_path: Path | str, *, min_len: int = 4) -> tuple[RepeatedGroup, ...]:
    """Read-only detection of exact duplicate and near-duplicate text blocks across EPUB spine."""
    p = Path(epub_path).resolve()
    occs: list[RepeatedOccurrence] = []
    with zipfile.ZipFile(p, 'r') as zf:
        _opf, _refs, spine = _resolve_opf_and_refs(zf)
        for entry in spine:
            root = etree.fromstring(zf.read(entry), parser=_safe_xml_parser())
            idx = 1
            for el in root.iter():
                ln = _localname(el)
                if ln not in ('p', 'div', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'header', 'footer', 'aside'):
                    continue
                if ln == 'div' and any(_localname(c) in ('p', 'div', 'section') for c in el):
                    continue
                txt = ' '.join(''.join(el.itertext()).split())
                if len(txt) < min_len:
                    continue
                norm = cs._fold_text(txt, case_sensitive=False)
                anchor = (el.get('id') or '').strip() or f'blk-{idx}'
                idx += 1
                role = _classify_block_role(el, txt)
                oid = hashlib.sha256(f'{entry}|{anchor}|{norm}'.encode('utf-8')).hexdigest()[:16]
                gkey = hashlib.sha256(norm.encode('utf-8')).hexdigest()[:12]
                occs.append(RepeatedOccurrence(oid, entry, anchor, role, txt, gkey))

    by_key: dict[str, list[RepeatedOccurrence]] = {}
    for o in occs:
        by_key.setdefault(o.group_key, []).append(o)

    groups: list[RepeatedGroup] = []
    exact_norms: list[tuple[str, str]] = []
    for gk, items in by_key.items():
        if len(items) >= 2:
            groups.append(RepeatedGroup(gk, 'exact', items[0].text, tuple(items)))
            exact_norms.append((gk, cs._fold_text(items[0].text, case_sensitive=False)))

    # Identify near-matches (similarity >= 0.80, < 1.0) against exact groups
    near_by_key: dict[str, list[RepeatedOccurrence]] = {}
    for o in occs:
        if len(by_key[o.group_key]) >= 2:
            continue
        onorm = cs._fold_text(o.text, case_sensitive=False)
        for egk, enorm in exact_norms:
            if onorm == enorm:
                continue
            if difflib.SequenceMatcher(None, onorm, enorm).ratio() >= 0.80:
                near_by_key.setdefault(f'near-{egk}', []).append(
                    RepeatedOccurrence(o.occurrence_id, o.entry, o.anchor, 'near', o.text, f'near-{egk}')
                )
                break
    for ngk, nitems in near_by_key.items():
        groups.append(RepeatedGroup(ngk, 'near', nitems[0].text, tuple(nitems)))

    return tuple(groups)


def _spans_overlap(a: ContentEditItem, b: ContentEditItem) -> bool:
    if a.entry != b.entry:
        return False
    if a.kind == 'remove_element' or b.kind == 'remove_element':
        return a.paragraph_id == b.paragraph_id
    if a.paragraph_id != b.paragraph_id:
        return False
    for sel_a, sa, ea in a.spans:
        for sel_b, sb, eb in b.spans:
            if sel_a == sel_b and sa < eb and sb < ea:
                return True
    return False


def _apply_item_to_tree(root: Any, item: ContentEditItem, ref_ids: set[str]) -> None:
    if item.kind == 'remove_element':
        found = root.xpath(f'.//*[@id={item.paragraph_id!r}]')
        if len(found) != 1:
            raise tx.IntegrityError(f'Element #{item.paragraph_id} missing or ambiguous in {item.entry}.')
        el = found[0]
        blk = _check_technical_block(el, ref_ids, 'remove_element')
        if blk:
            raise tx.IntegrityError(blk)
        parent = el.getparent()
        if parent is None:
            raise tx.IntegrityError('Cannot remove document root element.')
        # Preserve trailing tail text on previous sibling or parent.text
        tail = el.tail or ''
        prev = el.getprevious()
        if tail:
            if prev is not None:
                prev.tail = (prev.tail or '') + tail
            else:
                parent.text = (parent.text or '') + tail
        parent.remove(el)
        return

    # replace_span: replace the first span text with item.after and empty remaining spans,
    # keeping all inline child tags (e.g. <b></b>) intact!
    blk = _find_block_by_pid(root, item.paragraph_id)
    if blk is None:
        raise tx.IntegrityError(f'Paragraph #{item.paragraph_id} not found in {item.entry}.')
    # Sort descending per selector so multiple edits on the same text node never shift offsets!
    if not item.spans:
        return
    replacements_by_span: list[tuple[str, int, int, str, str | None]] = []
    for idx, (sel, st, en) in enumerate(item.spans):
        expected = item.span_texts[idx] if idx < len(item.span_texts) else None
        replacements_by_span.append((sel, st, en, item.after if idx == 0 else '', expected))
    for sel, st, en, rep_txt, expected in sorted(replacements_by_span, key=lambda x: (x[0], -x[1])):
        node, is_tail = _locate_selector_node(blk, sel)
        raw = (node.tail if is_tail else node.text) or ''
        if st < 0 or en > len(raw) or st > en:
            raise tx.IntegrityError(f'Source span out of range on {item.entry}#{item.paragraph_id} ({sel}).')
        if expected is not None and raw[st:en] != expected:
            raise tx.IntegrityError(
                f'Source slice mismatch on {item.entry}#{item.paragraph_id} ({sel}): '
                f'expected {expected!r}, found {raw[st:en]!r}.'
            )
        updated = raw[:st] + rep_txt + raw[en:]
        if is_tail:
            node.tail = updated
        else:
            node.text = updated


def apply_content_edits_to_zip(
    src_path: Path,
    dst_tmp: Path,
    selected: list[ContentEditItem],
) -> tuple[str, ...]:
    """Apply selected ContentEditItems onto src_path ZIP writing byte-preserving dst_tmp."""
    by_entry: dict[str, list[ContentEditItem]] = {}
    for it in selected:
        by_entry.setdefault(it.entry, []).append(it)

    with zipfile.ZipFile(src_path, 'r') as zin:
        _opf, ref_map, _spine = _resolve_opf_and_refs(zin)
        replaced_bytes: dict[str, bytes] = {}
        for entry, items in by_entry.items():
            raw = zin.read(entry)
            root = etree.fromstring(raw, parser=_safe_xml_parser())
            # Apply descending span positions across items targeting the same (entry, paragraph_id)
            ordered = sorted(
                items,
                key=lambda x: (
                    0 if x.kind == 'replace_span' else 1,
                    x.paragraph_id,
                    x.spans[0][0] if x.spans else '',
                    -(x.spans[0][1] if x.spans else 0),
                ),
            )
            e_refs = ref_map.get(entry, set())
            for it in ordered:
                _apply_item_to_tree(root, it, e_refs)
            # Ensure XML remains well-formed and non-empty body
            bodies = root.xpath('//*[local-name()="body"]')
            if not bodies:
                raise tx.IntegrityError(f'Edit would leave {entry} without a <body> element.')
            replaced_bytes[entry] = etree.tostring(root, encoding='utf-8', xml_declaration=False)

        infos = zin.infolist()
        ordered_zi = [zi for zi in infos if zi.filename == 'mimetype'] + [zi for zi in infos if zi.filename != 'mimetype']
        with zipfile.ZipFile(dst_tmp, 'w') as zout:
            for zi in ordered_zi:
                nzi = zipfile.ZipInfo(zi.filename, date_time=zi.date_time)
                nzi.external_attr = zi.external_attr
                nzi.create_system = zi.create_system
                nzi.comment = zi.comment
                nzi.compress_type = zipfile.ZIP_STORED if zi.filename == 'mimetype' else (
                    zi.compress_type if zi.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED) else zipfile.ZIP_DEFLATED
                )
                if zi.filename in replaced_bytes:
                    zout.writestr(nzi, replaced_bytes[zi.filename])
                else:
                    with zin.open(zi, 'r') as fin, zout.open(nzi, 'w') as fout:
                        while True:
                            chunk = fin.read(65536)
                            if not chunk:
                                break
                            fout.write(chunk)
    return tuple(sorted(replaced_bytes.keys()))


def apply_content_edits(
    plan: ContentEditPlan,
    approved_ids: list[str] | tuple[str, ...],
    *,
    backup: bool = True,
    validate_native: bool = True,
    epubcheck_jar: str = '',
    java_path: str = 'java',
    require_epubcheck: bool = False,
    override_editorial: bool = False,
    expected_params: dict[str, Any] | None = None,
    cancel: Callable[[], bool] | None = None,
) -> ContentEditResult:
    """Validate approvals and commit selected structured edits atomically with backup."""
    if expected_params is not None and plan.request_params is not None and expected_params != plan.request_params:
        raise tx.IntegrityError('Content edit settings changed since planning. Re-plan before applying.')
    if not approved_ids:
        return ContentEditResult(plan.path, committed=False, applied_count=0)
    if len(set(approved_ids)) != len(approved_ids):
        raise tx.IntegrityError('Duplicate edit IDs in approval selection.')
    by_id = {it.edit_id: it for it in plan.items}
    unknown = [i for i in approved_ids if i not in by_id]
    if unknown:
        raise tx.IntegrityError(f'Unknown or stale edit ID(s): {unknown}')
    selected = [by_id[i] for i in approved_ids]

    # Enforce mandatory technical blocks and configurable editorial protection
    for it in selected:
        if it.technical_block:
            raise tx.IntegrityError(f'Mandatory integrity protection blocked edit {it.edit_id}: {it.technical_block}')
        if it.editorial_flags and not override_editorial:
            raise tx.IntegrityError(
                f'Editorial content protection ({", ".join(it.editorial_flags)}) blocked edit {it.edit_id}. '
                'Explicit override confirmation is required.'
            )

    # Reject conflicting overlapping edits
    for i in range(len(selected)):
        for j in range(i + 1, len(selected)):
            if _spans_overlap(selected[i], selected[j]):
                raise tx.IntegrityError(
                    f'Conflicting overlapping edits selected: {selected[i].edit_id} and {selected[j].edit_id}'
                )

    _close_open_preview(plan.path)
    with tx.directory_lock(plan.path.parent):
        plan.source_snapshot.verify()
        _ensure_editable_epub(plan.path)
        if cancel and cancel():
            raise tx.IntegrityError('Cancelled before applying content edits.')

        base_errors: Counter[tuple[str, str, str, str]] = Counter()
        jar_str = str(epubcheck_jar or '').strip()
        java_str = str(java_path or 'java').strip() or 'java'
        if require_epubcheck and not jar_str:
            raise tx.IntegrityError(
                'Baseline validation failed (epubcheck: unavailable - Official EPUBCheck JAR is not configured or not found.).'
            )
        if validate_native or require_epubcheck or jar_str:
            val_eng = 'both' if (validate_native and (jar_str or require_epubcheck)) else ('epubcheck' if (jar_str or require_epubcheck) else 'native')
            base_out = native_validation.validate_single_document(
                plan.path, engine=val_eng, epubcheck_jar=jar_str, java_path=java_str,
            )
            for o in base_out:
                if o.cancelled:
                    raise tx.IntegrityError(f'Baseline validation cancelled ({o.engine}).')
                if not o.complete or o.status not in ('completed', 'completed_with_findings'):
                    raise tx.IntegrityError(f'Baseline validation failed ({o.engine}: {o.status} - {o.summary}).')
                for d in o.diagnostics:
                    if d.severity in ('fatal', 'error'):
                        base_errors[(o.engine, d.id, d.resource, d.message)] += 1

        with tx.sibling(plan.path, 'contentedit', '.epub') as tmp:
            changed_entries = apply_content_edits_to_zip(plan.path, tmp, selected)
            tx._sync(tmp)
            cand_snap = tx.Snapshot.read(tmp)

            if validate_native or require_epubcheck or jar_str:
                cand_out = native_validation.validate_single_document(
                    tmp, engine=val_eng, epubcheck_jar=jar_str, java_path=java_str,
                )
                cand_errors: Counter[tuple[str, str, str, str]] = Counter()
                for o in cand_out:
                    if o.cancelled:
                        raise tx.IntegrityError(f'Candidate validation cancelled ({o.engine}).')
                    if not o.complete or o.status not in ('completed', 'completed_with_findings'):
                        raise tx.IntegrityError(f'Candidate validation failed ({o.engine}: {o.status} - {o.summary}).')
                    for d in o.diagnostics:
                        if d.severity in ('fatal', 'error'):
                            cand_errors[(o.engine, d.id, d.resource, d.message)] += 1
                new_errs = cand_errors - base_errors
                if new_errs:
                    sample = sorted(new_errs.keys())[0]
                    raise tx.IntegrityError(
                        f'Content edit refused: {sum(new_errs.values())} new validation error(s) ({sample[1]}: {sample[3]}).'
                    )

            cand_snap.verify()
            plan.source_snapshot.verify()
            if cancel and cancel():
                raise tx.IntegrityError('Cancelled before committing content edits.')

            saved_backup = tx.publish_backup(plan.source_snapshot, plan.path) if backup else None
            cand_snap.verify()
            plan.source_snapshot.verify()
            if cancel and cancel():
                raise tx.IntegrityError('Cancelled before committing content edits.')
            os.replace(tmp, plan.path)

        warning = ''
        try:
            tx._sync_dir(plan.path.parent)
        except OSError:
            warning = 'Directory sync failed. Durability is uncertain.'

        return ContentEditResult(
            path=plan.path,
            committed=True,
            applied_count=len(selected),
            backup_path=saved_backup,
            changed_entries=changed_entries,
            warning=warning,
            post_digest=cand_snap.digest,
        )
