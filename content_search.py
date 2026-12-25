"""GUI-independent, revision-bound Shared Content Search engine.

Supports:
- EPUB 2/3 in OPF spine order via ArchiveSession
- FictionBook (FB2, FB2.ZIP, FBZ, FB2.GZ, FB2.BZ2, FB2.XZ)
- ComicInfo.xml text fields inside comic archives (CBZ, CBT, CB7, CBR)

Semantics:
- Excludes hidden elements (`hidden` attribute or ancestor) and non-body tags (<script>, <style>, <head>).
- Never crosses block/paragraph boundaries.
- Collapses whitespace runs, applies Unicode NFC normalization and Unicode casefold
  (when case_sensitive=False), and maps matches back to exact half-open Unicode scalar
  offsets inside the decoded source XML text/tail nodes BEFORE folding.
- Deterministic SHA-256 match IDs bound to match payload and separate source Snapshot digest.
"""

from __future__ import annotations

import bz2
import gzip
import hashlib
import json
import lzma
import posixpath
import re
import unicodedata
import urllib.parse
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from lxml import etree

import archive_service
import persistence as tx

MAX_SEARCH_XML_BYTES = 4 * 1024 * 1024
MAX_SEARCH_DOCS = 500
MAX_SEARCH_MATCHES = 5000

_SKIP_TAGS = frozenset({'script', 'style', 'head', 'title', 'meta', 'link', 'noscript'})
_BLOCK_TAGS = frozenset({
    'p', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'li', 'blockquote',
    'dd', 'dt', 'td', 'th', 'pre', 'figcaption',
})


def _localname(el: Any) -> str:
    tag = getattr(el, 'tag', None)
    if not isinstance(tag, str):
        return ''
    return etree.QName(el).localname.lower() if '{' in tag else tag.lower()


def _safe_xml_parser() -> etree.XMLParser:
    return etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)


def _fold_text(s: str, *, case_sensitive: bool = False) -> str:
    norm = unicodedata.normalize('NFC', s)
    if not case_sensitive:
        norm = norm.casefold()
    return ' '.join(norm.split())


def _is_hidden(el: Any) -> bool:
    return 'hidden' in el.attrib


@dataclass(frozen=True)
class SearchOptions:
    case_sensitive: bool = False
    whole_word: bool = False
    regex: bool = False
    max_matches: int = MAX_SEARCH_MATCHES
    max_docs: int = MAX_SEARCH_DOCS
    include_fb2: bool = True
    include_comicinfo: bool = True


@dataclass(frozen=True)
class SearchMatch:
    id: str
    entry: str
    paragraph: str
    query: str
    spans: tuple[tuple[str, int, int], ...]
    matched_text: str = ''
    snippet: str = ''

    def to_oracle_dict(self) -> dict[str, Any]:
        return {
            'entry': self.entry,
            'id': self.id,
            'paragraph': self.paragraph,
            'query': self.query,
            'spans': [[sel, s, e] for sel, s, e in self.spans],
        }


@dataclass(frozen=True)
class SearchReport:
    document_path: str
    source_digest: str
    query: str
    matches: tuple[SearchMatch, ...]
    searched_entries: int
    cancelled: bool = False
    truncated: bool = False
    error: str = ''

    def to_dict(self) -> dict[str, Any]:
        return {
            'document_path': self.document_path,
            'source_digest': self.source_digest,
            'query': self.query,
            'searched_entries': self.searched_entries,
            'cancelled': self.cancelled,
            'truncated': self.truncated,
            'error': self.error,
            'matches': [m.to_oracle_dict() for m in self.matches],
        }


def _match_id(entry: str, paragraph: str, query: str, spans: list[list[Any]]) -> str:
    payload = {
        'entry': entry,
        'paragraph': paragraph,
        'query': query,
        'spans': spans,
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode('utf-8')
    return hashlib.sha256(raw).hexdigest()


def _collect_segments(block_el: Any) -> list[tuple[str, str]]:
    """Collect ordered (selector, raw_text) text/tail segments inside a block element.

    Sibling elements sharing the same localname are disambiguated with 1-based indices
    (e.g. 'em[1]', 'em[2]'). Unique child localnames stay bare ('em') to preserve
    stable selector paths.
    """
    segs: list[tuple[str, str]] = []

    def _walk(el: Any, path: str, is_root: bool = False) -> None:
        if not is_root:
            ln = _localname(el)
            if not ln or ln in _SKIP_TAGS or _is_hidden(el):
                return
        if el.text:
            segs.append((path, el.text))
        totals: dict[str, int] = {}
        for child in el:
            cln = _localname(child)
            if cln:
                totals[cln] = totals.get(cln, 0) + 1
        seen: dict[str, int] = {}
        for child in el:
            cln = _localname(child)
            if cln:
                seen[cln] = seen.get(cln, 0) + 1
                step = f'{cln}[{seen[cln]}]' if totals[cln] > 1 else cln
                cpath = step if path == '.' else f'{path}/{step}'
            else:
                cpath = path
            if not cln or cln in _SKIP_TAGS or _is_hidden(child):
                # Still preserve tail text after a skipped/hidden inline element
                if child.tail:
                    segs.append((f'{cpath}:tail' if cpath != '.' else '.', child.tail))
                continue
            _walk(child, cpath, is_root=False)
            if child.tail:
                segs.append((f'{cpath}:tail', child.tail))

    _walk(block_el, '.', is_root=True)
    return segs


def _build_folded_map(
    segs: list[tuple[str, str]],
    *,
    case_sensitive: bool,
) -> tuple[str, list[tuple[int, int, int]]]:
    """Fold segment text (NFC + optional casefold + collapse whitespace) with exact raw char mapping.

    Returns (folded_str, char_map) where char_map[i] == (seg_idx, raw_start, raw_end)
    gives the half-open source span in segs[seg_idx][1] responsible for folded_str[i].
    """
    # Step 1: flatten into (seg_idx, raw_pos, ch)
    flat: list[tuple[int, int, str]] = []
    for s_idx, (_sel, text) in enumerate(segs):
        for pos, ch in enumerate(text):
            flat.append((s_idx, pos, ch))

    if not flat:
        return '', []

    # Step 2: group combining marks with preceding base scalar (within same segment)
    groups: list[tuple[int, int, int, str]] = []  # (seg_idx, start_pos, end_pos, raw_chunk)
    i = 0
    n = len(flat)
    while i < n:
        s_idx, start_pos, ch = flat[i]
        chunk_chars = [ch]
        end_pos = start_pos + 1
        j = i + 1
        while j < n and flat[j][0] == s_idx and unicodedata.combining(flat[j][2]):
            chunk_chars.append(flat[j][2])
            end_pos = flat[j][1] + 1
            j += 1
        groups.append((s_idx, start_pos, end_pos, ''.join(chunk_chars)))
        i = j

    # Step 3: NFC + optional casefold + whitespace collapse
    out_chars: list[str] = []
    char_map: list[tuple[int, int, int]] = []
    in_ws = True  # strips leading whitespace like str.split()
    pending_ws: tuple[int, int, int] | None = None

    for s_idx, st, en, chunk in groups:
        if chunk.isspace():
            if not in_ws and pending_ws is None:
                pending_ws = (s_idx, st, en)
            elif pending_ws is not None and pending_ws[0] == s_idx and pending_ws[2] == st:
                pending_ws = (s_idx, pending_ws[1], en)
            in_ws = True
            continue
        folded = unicodedata.normalize('NFC', chunk)
        if not case_sensitive:
            folded = folded.casefold()
        for fc in folded:
            if fc.isspace():
                if not in_ws and pending_ws is None:
                    pending_ws = (s_idx, st, en)
                in_ws = True
                continue
            if pending_ws is not None:
                out_chars.append(' ')
                char_map.append(pending_ws)
                pending_ws = None
            in_ws = False
            out_chars.append(fc)
            char_map.append((s_idx, st, en))

    return ''.join(out_chars), char_map


def _spans_for_range(
    segs: list[tuple[str, str]],
    char_map: list[tuple[int, int, int]],
    match_start: int,
    match_end: int,
) -> tuple[tuple[tuple[str, int, int], ...], str]:
    merged: list[list[Any]] = []
    last_key: tuple[int, int, int] | None = None
    for idx in range(match_start, match_end):
        s_idx, st, en = char_map[idx]
        if (s_idx, st, en) == last_key:
            continue
        last_key = (s_idx, st, en)
        sel = segs[s_idx][0]
        if merged and merged[-1][3] == s_idx and merged[-1][2] == st:
            merged[-1][2] = en
        elif merged and merged[-1][3] == s_idx and st < merged[-1][2]:
            merged[-1][2] = max(merged[-1][2], en)
        else:
            merged.append([sel, st, en, s_idx])
    raw_pieces = [segs[s_idx][1][st:en] for _sel, st, en, s_idx in merged]
    return tuple((m[0], m[1], m[2]) for m in merged), ''.join(raw_pieces)


def _find_ranges(folded: str, query: str, opts: SearchOptions) -> list[tuple[int, int]]:
    if not query:
        return []
    if opts.regex:
        flags = 0 if opts.case_sensitive else re.IGNORECASE
        pat = re.compile(query, flags)
        return [(m.start(), m.end()) for m in pat.finditer(folded) if m.end() > m.start()]

    needle = _fold_text(query, case_sensitive=opts.case_sensitive)
    if not needle:
        return []
    if opts.whole_word:
        pat = re.compile(r'\b' + re.escape(needle) + r'\b')
        return [(m.start(), m.end()) for m in pat.finditer(folded)]

    ranges: list[tuple[int, int]] = []
    pos = 0
    step = len(needle)
    while True:
        idx = folded.find(needle, pos)
        if idx < 0:
            break
        ranges.append((idx, idx + step))
        pos = idx + step  # non-overlapping matches (matches str.count)
    return ranges


def search_xml_blocks(
    entry_name: str,
    raw_bytes: bytes,
    query: str,
    opts: SearchOptions,
    *,
    block_tags: frozenset[str] = _BLOCK_TAGS,
    remaining: int = MAX_SEARCH_MATCHES,
) -> tuple[list[SearchMatch], bool]:
    """Search block elements in an XML/XHTML document returning (matches, truncated)."""
    root = etree.fromstring(raw_bytes, parser=_safe_xml_parser())
    matches: list[SearchMatch] = []
    truncated = False

    def _walk_blocks(el: Any, p_counter: list[int]) -> None:
        nonlocal truncated
        if truncated:
            return
        ln = _localname(el)
        if not ln or ln in _SKIP_TAGS or _is_hidden(el):
            return
        if ln in block_tags:
            segs = _collect_segments(el)
            folded, char_map = _build_folded_map(segs, case_sensitive=opts.case_sensitive)
            if folded:
                ranges = _find_ranges(folded, query, opts)
                pid = (el.get('id') or '').strip() or f'p-{p_counter[0]}'
                p_counter[0] += 1
                for st, en in ranges:
                    if len(matches) >= remaining:
                        truncated = True
                        return
                    spans, matched_txt = _spans_for_range(segs, char_map, st, en)
                    spans_list = [[sel, s, e] for sel, s, e in spans]
                    mid = _match_id(entry_name, pid, query, spans_list)
                    snip_lo = max(0, st - 24)
                    snip_hi = min(len(folded), en + 24)
                    matches.append(SearchMatch(
                        id=mid,
                        entry=entry_name,
                        paragraph=pid,
                        query=query,
                        spans=spans,
                        matched_text=matched_txt,
                        snippet=folded[snip_lo:snip_hi],
                    ))
            return
        for child in el:
            _walk_blocks(child, p_counter)

    _walk_blocks(root, [1])
    return matches, truncated


def _resolve_epub_spine_entries(sess: archive_service.ArchiveSession) -> list[str]:
    c_raw = sess.read_bytes('META-INF/container.xml', max_bytes=MAX_SEARCH_XML_BYTES)
    c_root = etree.fromstring(c_raw, parser=_safe_xml_parser())
    rfs = c_root.xpath('//*[local-name()="rootfile"]/@full-path')
    if not rfs:
        return []
    opf_path = posixpath.normpath(urllib.parse.unquote(str(rfs[0]).strip()))
    opf_dir = posixpath.dirname(opf_path)
    opf_raw = sess.read_bytes(opf_path, max_bytes=MAX_SEARCH_XML_BYTES)
    opf = etree.fromstring(opf_raw, parser=_safe_xml_parser())

    manifest: dict[str, tuple[str, str]] = {}
    for item in opf.xpath('//*[local-name()="manifest"]/*[local-name()="item"]'):
        iid = (item.get('id') or '').strip()
        href = urllib.parse.unquote((item.get('href') or '').strip()).split('#', 1)[0]
        mt = (item.get('media-type') or '').strip().lower()
        if iid and href:
            joined = posixpath.normpath(posixpath.join(opf_dir, href)) if opf_dir else posixpath.normpath(href)
            if not joined.startswith(('/', '..')) and '/..' not in joined:
                manifest[iid] = (joined, mt)

    spine: list[str] = []
    for iref in opf.xpath('//*[local-name()="spine"]/*[local-name()="itemref"]'):
        idref = (iref.get('idref') or '').strip()
        if idref in manifest:
            rpath, mt = manifest[idref]
            if 'html' in mt or 'xml' in mt:
                spine.append(rpath)
    return spine


def _read_fb2_bytes(path: Path) -> bytes:
    low = path.name.lower()
    if low.endswith(('.fb2.zip', '.fbz')):
        with zipfile.ZipFile(path, 'r') as zf:
            names = [n for n in zf.namelist() if n.lower().endswith('.fb2')]
            if not names:
                raise ValueError('No .fb2 entry found in archive.')
            with zf.open(names[0], 'r') as f:
                return f.read(MAX_SEARCH_XML_BYTES * 4)
    if low.endswith('.fb2.gz'):
        with gzip.open(path, 'rb') as f:
            return f.read(MAX_SEARCH_XML_BYTES * 4)
    if low.endswith('.fb2.bz2'):
        with bz2.open(path, 'rb') as f:
            return f.read(MAX_SEARCH_XML_BYTES * 4)
    if low.endswith('.fb2.xz'):
        with lzma.open(path, 'rb') as f:
            return f.read(MAX_SEARCH_XML_BYTES * 4)
    return path.read_bytes()


def search_document(
    target: Path | str | Any,
    query: str,
    options: SearchOptions | None = None,
    *,
    cancel: Callable[[], bool] | None = None,
) -> SearchReport:
    """Search one document (EPUB, FB2, or Comic archive ComicInfo.xml) read-only."""
    opts = options or SearchOptions()
    path = Path(target.path) if hasattr(target, 'path') else Path(target)
    if not path.is_file():
        return SearchReport(str(path), '', query, (), 0, error=f'File not found: {path.name}')
    if not query:
        return SearchReport(str(path), '', query, (), 0)

    if opts.regex:
        try:
            re.compile(query, 0 if opts.case_sensitive else re.IGNORECASE)
        except re.error as exc:
            return SearchReport(str(path), '', query, (), 0, error=f'Invalid regex: {exc}')

    snap = tx.Snapshot.read(path)
    src_hex = snap.digest.hex()
    low = path.name.lower()
    all_matches: list[SearchMatch] = []
    searched = 0
    truncated = False

    try:
        if low.endswith('.epub'):
            with archive_service.open_archive_session(path, expected_kind='zip') as sess:
                entries = _resolve_epub_spine_entries(sess)[: opts.max_docs]
                for entry_name in entries:
                    if cancel and cancel():
                        return SearchReport(str(path), src_hex, query, tuple(all_matches), searched, cancelled=True)
                    raw = sess.read_bytes(entry_name, max_bytes=MAX_SEARCH_XML_BYTES, cancel=cancel)
                    searched += 1
                    rem = opts.max_matches - len(all_matches)
                    if rem <= 0:
                        truncated = True
                        break
                    ms, hit_cap = search_xml_blocks(entry_name, raw, query, opts, remaining=rem)
                    all_matches.extend(ms)
                    if hit_cap:
                        truncated = True
                        break
        elif opts.include_fb2 and low.endswith(('.fb2', '.fb2.zip', '.fbz', '.fb2.gz', '.fb2.bz2', '.fb2.xz')):
            if cancel and cancel():
                return SearchReport(str(path), src_hex, query, (), 0, cancelled=True)
            raw = _read_fb2_bytes(path)
            searched = 1
            ms, truncated = search_xml_blocks(
                path.name, raw, query, opts,
                block_tags=frozenset({'p', 'subtitle', 'v', 'text-author'}),
                remaining=opts.max_matches,
            )
            all_matches.extend(ms)
        elif opts.include_comicinfo and low.endswith(('.cbz', '.cbt', '.cb7', '.cbr')):
            with archive_service.open_archive_session(path) as sess:
                for e in sess.entries():
                    if cancel and cancel():
                        return SearchReport(str(path), src_hex, query, tuple(all_matches), searched, cancelled=True)
                    if not e.is_dir and Path(e.path).name.lower() == 'comicinfo.xml':
                        raw = sess.read_bytes(e.path, max_bytes=MAX_SEARCH_XML_BYTES, cancel=cancel)
                        searched = 1
                        root = etree.fromstring(raw, parser=_safe_xml_parser())
                        for child in root:
                            tag = _localname(child)
                            txt = (child.text or '').strip()
                            if not txt:
                                continue
                            folded = _fold_text(txt, case_sensitive=opts.case_sensitive)
                            for st, en in _find_ranges(folded, query, opts):
                                if len(all_matches) >= opts.max_matches:
                                    truncated = True
                                    break
                                segs = [('.', txt)]
                                _f, cmap = _build_folded_map(segs, case_sensitive=opts.case_sensitive)
                                spans, mtxt = _spans_for_range(segs, cmap, st, en)
                                mid = _match_id(e.path, tag, query, [[s, a, b] for s, a, b in spans])
                                all_matches.append(SearchMatch(mid, e.path, tag, query, spans, mtxt, folded[:80]))
                        break
        else:
            return SearchReport(
                str(path), src_hex, query, (), 0,
                error=f'Content search is not supported for {path.suffix or path.name}.',
            )
    except archive_service.ArchiveCancelledError:
        return SearchReport(str(path), src_hex, query, tuple(all_matches), searched, cancelled=True)
    except Exception as exc:
        return SearchReport(str(path), src_hex, query, tuple(all_matches), searched, error=str(exc))

    return SearchReport(
        document_path=str(path),
        source_digest=src_hex,
        query=query,
        matches=tuple(all_matches),
        searched_entries=searched,
        cancelled=False,
        truncated=truncated,
    )
