"""GUI-independent, offline, read-only Shared Document Preview engine.

Supports:
- EPUB 2/3 (OPF spine, nav.xhtml / toc.ncx navigation, safe XHTML runs, local image resolution)
- Comics: CBZ, CBT, CB7, CBR (via revision-pinned ArchiveSession + bounded sliding-window preload)
- FictionBook: FB2, FB2.ZIP, FBZ, FB2.GZ, FB2.BZ2, FB2.XZ (sections, safe runs, embedded binaries)
- PDF (Book Card metadata + explicit notice disclosing deferred inline PDF rendering)

Security & hazard containment:
- Zero Tkinter, browser, network, subprocess, or disk-escaping file access.
- Strips/neutralizes <script>, SVG <script>, on* handlers, external/active URLs,
  CSS @import/url(), external @font-face loads, excessive XML depth, oversized XHTML,
  and oversized images.
- Preserves original files untouched and supports clean session closing before writes on Windows.
"""

from __future__ import annotations

import base64
import bz2
import gzip
import io
import lzma
import os
import posixpath
import re
import threading
import urllib.parse
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from lxml import etree

import archive_service
import document_protection as dp
import persistence as tx

MAX_PREVIEW_NODES = 4000
MAX_PREVIEW_CHARS = 80_000
MAX_PREVIEW_XML_BYTES = 2 * 1024 * 1024
MAX_PREVIEW_XML_DEPTH = 64
MAX_PREVIEW_IMAGE_BYTES = 15 * 1024 * 1024
MAX_PREVIEW_IMAGE_PIXELS = 8_000_000
MAX_PREVIEW_CACHE_ENTRIES = 24
MAX_PREVIEW_CACHE_BYTES = 16 * 1024 * 1024

PREVIEW_LIMITATIONS_NOTE = (
    'Simplified offline preview only: scripts, external links, remote images, CSS @import/url(), '
    'and embedded fonts are disabled for security. Layout and typography differ from physical e-readers.'
)

_SKIP_TAGS = frozenset({
    'script', 'style', 'iframe', 'object', 'embed', 'applet', 'form', 'input', 'button',
    'meta', 'link', 'head', 'audio', 'video', 'source', 'track',
})
_BLOCK_TAGS = frozenset({
    'p', 'div', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'blockquote', 'li', 'tr',
    'section', 'article', 'header', 'footer', 'pre', 'hr', 'dt', 'dd', 'figcaption',
})
_IMAGE_EXTS = ('.jpg', '.jpeg', '.png', '.webp', '.gif')
_HEX_COLOR_RE = re.compile(r'^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$')
_ALIGN_MAP = {'left': 'left', 'center': 'center', 'right': 'right', 'justify': 'left'}
_CSS_URL_RE = re.compile(r'url\s*\(\s*["\']?([^"\')]+)["\']?\s*\)', re.I)
_CSS_IMPORT_RE = re.compile(r'@import\b', re.I)
_CSS_FONT_FACE_RE = re.compile(r'@font-face\b', re.I)
_UNSAFE_SCHEME_RE = re.compile(r'^\s*(?:javascript|vbscript|data|file|http|https|ftp|mailto|tel)\s*:', re.I)

CNT_NS = 'urn:oasis:names:tc:opendocument:xmlns:container'
OPF_NS = 'http://www.idpf.org/2007/opf'
DC_NS = 'http://purl.org/dc/elements/1.1/'
XLINK_NS = 'http://www.w3.org/1999/xlink'
FB2_NS = 'http://www.gribuser.ru/xml/fictionbook/2.0'


def _localname(el: Any) -> str:
    tag = getattr(el, 'tag', None)
    if not isinstance(tag, str):
        return ''
    return etree.QName(el).localname.lower() if '{' in tag else tag.lower()


def _safe_xml_parser() -> etree.XMLParser:
    return etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)


def _norm_path_key(path: Path | str) -> str:
    return os.path.normcase(str(Path(path).resolve(strict=False)))


def _is_safe_relative_archive_ref(raw_ref: str) -> tuple[bool, str]:
    """Validate an internal archive reference without ever touching the host filesystem."""
    s = urllib.parse.unquote(str(raw_ref or '').strip())
    if not s:
        return False, 'empty'
    if s.startswith('#'):
        return True, s
    low = s.lower()
    if low.startswith(('http://', 'https://', 'ftp://')):
        return False, 'remote_url_blocked'
    if low.startswith('file:'):
        return False, 'local_file_url_blocked'
    if low.startswith(('javascript:', 'vbscript:', 'data:')):
        return False, 'active_scheme_blocked'
    if ':' in s.split('/', 1)[0]:
        return False, 'scheme_or_drive_blocked'
    if s.startswith('/') or '\\' in s:
        return False, 'unsafe_path_blocked'
    path_part = s.split('#', 1)[0].split('?', 1)[0]
    parts = [p for p in path_part.split('/') if p not in ('', '.')]
    if not parts or any(p == '..' for p in parts):
        return False, 'path_traversal_blocked'
    return True, posixpath.normpath('/'.join(parts))


def _resolve_internal_ref(base_entry: str, raw_ref: str) -> tuple[str | None, str]:
    """Resolve raw_ref relative to base_entry inside an archive. Returns (norm_path|None, block_reason)."""
    ok, res = _is_safe_relative_archive_ref(raw_ref)
    if not ok:
        return None, res
    if res.startswith('#'):
        return base_entry, ''
    base_dir = posixpath.dirname(base_entry.replace('\\', '/'))
    joined = posixpath.normpath(posixpath.join(base_dir, res)) if base_dir else posixpath.normpath(res)
    if joined.startswith(('/', '..')) or '/..' in joined or joined == '..':
        return None, 'path_traversal_blocked'
    return joined, ''


def _mime_for_image(name: str) -> str:
    ext = Path(name).suffix.lower()
    return {
        '.jpg': 'image/jpeg',
        '.jpeg': 'image/jpeg',
        '.png': 'image/png',
        '.webp': 'image/webp',
        '.gif': 'image/gif',
        '.svg': 'image/svg+xml',
    }.get(ext, 'application/octet-stream')


def _inspect_image_bytes(data: bytes, max_pixels: int = MAX_PREVIEW_IMAGE_PIXELS) -> tuple[int, int, str]:
    """Return (width, height, blocked_reason) without decoding unbounded pixel buffers."""
    if not data:
        return 0, 0, 'empty_image'
    if len(data) > MAX_PREVIEW_IMAGE_BYTES:
        return 0, 0, 'image_size_limit'
    try:
        from PIL import Image
        with Image.open(io.BytesIO(data)) as im:
            w, h = im.size
            if w <= 0 or h <= 0:
                return 0, 0, 'invalid_image_dimensions'
            if w * h > max_pixels:
                return w, h, 'image_pixel_limit'
            return int(w), int(h), ''
    except Exception:
        return 0, 0, 'invalid_image'


def _xml_max_depth(root: Any, limit: int = MAX_PREVIEW_XML_DEPTH) -> tuple[int, bool]:
    """Iterative XML depth check returning (max_depth_seen, exceeded)."""
    max_d = 0
    stack: list[tuple[Any, int]] = [(root, 1)]
    while stack:
        node, d = stack.pop()
        if d > max_d:
            max_d = d
        if d > limit:
            return d, True
        for child in node:
            stack.append((child, d + 1))
    return max_d, False


def _scan_css_hazards(css_text: str, hazards: set[str]) -> None:
    if not css_text:
        return
    if _CSS_IMPORT_RE.search(css_text):
        hazards.add('css_import_blocked')
    if _CSS_FONT_FACE_RE.search(css_text):
        hazards.add('font_load_blocked')
    for m in _CSS_URL_RE.finditer(css_text):
        ref = m.group(1).strip()
        ok, reason = _is_safe_relative_archive_ref(ref)
        if not ok:
            hazards.add(reason if 'blocked' in reason else 'css_url_blocked')
        else:
            hazards.add('css_url_blocked')


@dataclass(frozen=True)
class PreviewSection:
    index: int
    section_id: str
    title: str
    resource_path: str
    kind: str  # 'xhtml' | 'comic_page' | 'fb2_section' | 'pdf_notice'
    anchor: str = ''


@dataclass(frozen=True)
class PreviewImage:
    src: str
    alt: str
    data: bytes | None
    mime_type: str
    width: int = 0
    height: int = 0
    blocked_reason: str = ''


@dataclass(frozen=True)
class PreviewRenderResult:
    section: PreviewSection
    runs: tuple[tuple[Any, ...], ...]
    images: tuple[PreviewImage, ...]
    text_plain: str
    truncated: bool = False
    warnings: tuple[str, ...] = ()
    hazards_blocked: tuple[str, ...] = ()
    limitations: str = PREVIEW_LIMITATIONS_NOTE


@dataclass(frozen=True)
class BookCard:
    title: str
    authors: tuple[str, ...]
    series: str
    series_index: str
    language: str
    publisher: str
    date: str
    format_label: str
    page_or_section_count: int
    protection_summary: str
    protection_status: str
    description_excerpt: str = ''
    cover_bytes: bytes | None = None
    cover_mime: str = ''


def _parse_safe_inline_css(style_str: str, hazards: set[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    if not style_str:
        return out
    low = style_str.lower()
    if 'url(' in low or '@import' in low:
        _scan_css_hazards(style_str, hazards)
        return out
    for decl in style_str.split(';'):
        if ':' not in decl:
            continue
        k, v = decl.split(':', 1)
        k, v = k.strip().lower(), v.strip().lower()
        if k == 'text-align' and v in _ALIGN_MAP:
            out['align'] = _ALIGN_MAP[v]
        elif k == 'font-weight' and ('bold' in v or v in ('600', '700', '800', '900')):
            out['bold'] = '1'
        elif k == 'font-style' and v in ('italic', 'oblique'):
            out['italic'] = '1'
        elif k == 'color' and _HEX_COLOR_RE.match(v):
            out['fg'] = v
    return out


def extract_preview_runs(
    raw_bytes: bytes,
    *,
    max_nodes: int = MAX_PREVIEW_NODES,
    max_chars: int = MAX_PREVIEW_CHARS,
    max_depth: int = MAX_PREVIEW_XML_DEPTH,
    max_bytes: int = MAX_PREVIEW_XML_BYTES,
) -> tuple[list[tuple[Any, ...]], list[str], list[str], bool]:
    """Safely parse untrusted XHTML/XML into styled runs without network, script, or disk access.

    Returns (runs, warnings, hazards_blocked, truncated).
    """
    warnings: list[str] = []
    hazards: set[str] = set()
    if not raw_bytes:
        return [], warnings, [], False
    if len(raw_bytes) > max_bytes:
        hazards.add('size_limit')
        return (
            [('text', '[Section exceeds safe preview size limit.]', ('muted',))],
            [f'Section size ({len(raw_bytes)} bytes) exceeds safe preview limit ({max_bytes} bytes).'],
            sorted(hazards),
            True,
        )

    try:
        root = etree.fromstring(raw_bytes, parser=_safe_xml_parser())
    except Exception as exc:
        hazards.add('parse_error')
        warnings.append(f'Malformed XHTML/XML (safe parse error): {exc}')
        # Return safe escaped plain-text notice instead of crashing or running permissive HTML scripts
        return (
            [('text', '[Preview unavailable: malformed XHTML/XML document.]', ('muted',))],
            warnings,
            sorted(hazards),
            False,
        )

    depth_seen, depth_exceeded = _xml_max_depth(root, max_depth)
    if depth_exceeded:
        hazards.add('depth_limit')
        warnings.append(f'XML nesting depth ({depth_seen}) exceeds safe preview limit ({max_depth}).')
        return (
            [('text', '[Section exceeds safe XML nesting depth limit.]', ('muted',))],
            warnings,
            sorted(hazards),
            True,
        )

    body = None
    for el in root.iter():
        ln = _localname(el)
        if ln == 'body' and body is None:
            body = el
        elif ln == 'style' and el.text:
            _scan_css_hazards(el.text, hazards)
        elif ln == 'link':
            href = el.get('href') or ''
            if href and not _is_safe_relative_archive_ref(href)[0]:
                hazards.add('css_external_link_blocked')
        elif ln == 'script':
            hazards.add('script_blocked')

    start = body if body is not None else root
    runs: list[tuple[Any, ...]] = []
    state = {'nodes': 0, 'chars': 0, 'truncated': False}

    def _emit_text(txt: str, active_tags: tuple[str, ...]) -> None:
        if not txt or state['truncated']:
            return
        collapsed = re.sub(r'[ \t\r\n]+', ' ', txt)
        if not collapsed:
            return
        if state['chars'] + len(collapsed) > max_chars:
            collapsed = collapsed[: max(0, max_chars - state['chars'])]
            state['truncated'] = True
            hazards.add('char_limit')
        if collapsed:
            runs.append(('text', collapsed, active_tags))
            state['chars'] += len(collapsed)

    def _walk(el: Any, inherited: tuple[str, ...], in_svg: bool = False) -> None:
        if state['truncated']:
            return
        state['nodes'] += 1
        if state['nodes'] > max_nodes:
            state['truncated'] = True
            hazards.add('node_limit')
            return
        ln = _localname(el)
        if not ln:
            return

        # Record & strip event handlers (on*) on all elements including SVG
        for attr_name in el.attrib:
            al = str(attr_name).split('}')[-1].lower()
            if al.startswith('on'):
                hazards.add('event_handler_blocked')

        if ln == 'script':
            hazards.add('svg_script_blocked' if in_svg else 'script_blocked')
            return
        if ln in _SKIP_TAGS:
            if ln == 'style' and el.text:
                _scan_css_hazards(el.text, hazards)
            elif ln in ('iframe', 'object', 'embed', 'applet'):
                hazards.add('active_embed_blocked')
            return

        now_svg = in_svg or (ln == 'svg')
        tags = list(inherited)
        css = _parse_safe_inline_css(el.get('style') or '', hazards)
        if ln in ('h1', 'h2', 'h3', 'h4', 'h5', 'h6'):
            tags.append(ln if ln in ('h1', 'h2', 'h3') else 'h3')
        elif ln in ('b', 'strong') or css.get('bold'):
            tags.append('bold')
        elif ln in ('i', 'em') or css.get('italic'):
            tags.append('italic')
        elif ln == 'u':
            tags.append('underline')
        elif ln in ('code', 'pre'):
            tags.append('code')
        elif ln == 'blockquote':
            tags.append('quote')
        elif ln == 'a':
            href = (el.get('href') or '').strip()
            if href:
                ok, reason = _is_safe_relative_archive_ref(href)
                if not ok:
                    hazards.add(reason if 'blocked' in reason else 'unsafe_link_blocked')
                else:
                    tags.append('link')

        if css.get('align') == 'center':
            tags.append('center')
        elif css.get('align') == 'right':
            tags.append('right')

        tag_tuple = tuple(dict.fromkeys(tags))

        if ln == 'br':
            runs.append(('newline', '\n', ()))
            return
        if ln == 'hr':
            runs.append(('hr', '─' * 36 + '\n', ('muted', 'center')))
            return
        if ln in ('img', 'image'):
            src = el.get('src') or el.get(f'{{{XLINK_NS}}}href') or el.get('href') or ''
            alt = (el.get('alt') or '').strip()
            runs.append(('image', (src, alt), tag_tuple))
            return

        is_block = ln in _BLOCK_TAGS
        if is_block and runs and runs[-1][0] != 'newline':
            runs.append(('newline', '\n', ()))
        if ln == 'li':
            _emit_text('• ', tag_tuple)

        if el.text:
            _emit_text(el.text, tag_tuple)
        for child in el:
            _walk(child, tag_tuple, in_svg=now_svg)
            if child.tail:
                _emit_text(child.tail, tag_tuple)

        if is_block:
            runs.append(('newline', '\n\n' if ln in ('p', 'div', 'h1', 'h2', 'h3', 'blockquote') else '\n', ()))

    _walk(start, ())
    return runs, warnings, sorted(hazards), state['truncated']


def _runs_to_plain(runs: list[tuple[Any, ...]] | tuple[tuple[Any, ...], ...]) -> str:
    parts: list[str] = []
    for kind, payload, _tags in runs:
        if kind in ('text', 'newline', 'hr'):
            parts.append(str(payload))
        elif kind == 'image':
            _src, alt = payload
            parts.append(f'[Image: {alt}]' if alt else '[Image]')
    return ''.join(parts)


class DocumentPreviewSession:
    """Revision-pinned, strictly read-only offline preview session for one document."""

    def __init__(
        self,
        path: Path | str,
        *,
        max_image_pixels: int = MAX_PREVIEW_IMAGE_PIXELS,
        max_xml_bytes: int = MAX_PREVIEW_XML_BYTES,
        max_xml_depth: int = MAX_PREVIEW_XML_DEPTH,
    ):
        self.path = Path(path).resolve()
        self.max_image_pixels = max_image_pixels
        self.max_xml_bytes = max_xml_bytes
        self.max_xml_depth = max_xml_depth
        self._lock = threading.RLock()
        self._closed = False
        self._archive_session: archive_service.ArchiveSession | None = None
        self._cache = archive_service.RevisionBoundedCache(
            max_entries=MAX_PREVIEW_CACHE_ENTRIES,
            max_bytes=MAX_PREVIEW_CACHE_BYTES,
        )
        self.snapshot: tx.Snapshot | None = None
        self.protection: dp.ProtectionReport = dp.analyze_protection(self.path)
        self.format_label: str = self.protection.format_label
        self.sections: tuple[PreviewSection, ...] = ()
        self._book_card: BookCard | None = None
        self._opf_dir: str = ''
        self._fb2_root: Any = None
        self._fb2_sections_el: list[Any] = []
        self._fb2_binaries: dict[str, bytes] = {}
        self._comic_pages: list[str] = []
        self._hazards_global: set[str] = set()
        self._init_error: str = ''

        self._load()

    def _load(self) -> None:
        if not self.path.is_file():
            self._init_error = f'File not found: {self.path.name}'
            return
        self.snapshot = tx.Snapshot.read(self.path)
        low = self.path.name.lower()
        if low.endswith('.epub'):
            self._load_epub()
        elif low.endswith(('.cbz', '.cbt', '.cb7', '.cbr')):
            self._load_comic()
        elif low.endswith(('.fb2', '.fb2.zip', '.fbz', '.fb2.gz', '.fb2.bz2', '.fb2.xz')):
            self._load_fb2()
        elif low.endswith('.pdf'):
            self._load_pdf()
        else:
            self._init_error = f'Preview is not supported for {self.format_label} files.'

    def _load_epub(self) -> None:
        if self.protection.status in (
            dp.PROTECTION_DRM,
            dp.PROTECTION_UNKNOWN_ENCRYPTION,
            dp.PROTECTION_ENCRYPTED_ARCHIVE,
        ):
            self._init_error = self.protection.summary
            self._book_card = BookCard(
                title=self.path.stem, authors=(), series='', series_index='',
                language='', publisher='', date='', format_label='EPUB',
                page_or_section_count=0, protection_summary=self.protection.summary,
                protection_status=self.protection.status,
            )
            return
        sess = archive_service.open_archive_session(self.path, expected_kind='zip', cache=self._cache)
        self._archive_session = sess
        meta_cap = max(self.max_xml_bytes, MAX_PREVIEW_XML_BYTES)
        container_raw = sess.read_bytes('META-INF/container.xml', max_bytes=meta_cap)
        c_root = etree.fromstring(container_raw, parser=_safe_xml_parser())
        rf = c_root.xpath('//*[local-name()="rootfile"]/@full-path')
        if not rf:
            self._init_error = 'EPUB container.xml missing rootfile.'
            return
        opf_path = urllib.parse.unquote(str(rf[0]).strip())
        ok, norm_opf = _is_safe_relative_archive_ref(opf_path)
        if not ok:
            self._init_error = f'Unsafe OPF path refused ({norm_opf}).'
            return
        self._opf_dir = posixpath.dirname(norm_opf)
        opf_raw = sess.read_bytes(norm_opf, max_bytes=meta_cap)
        opf = etree.fromstring(opf_raw, parser=_safe_xml_parser())

        manifest: dict[str, tuple[str, str, str]] = {}
        nav_path = ''
        cover_path = ''
        for item in opf.xpath('//*[local-name()="manifest"]/*[local-name()="item"]'):
            iid = (item.get('id') or '').strip()
            href = (item.get('href') or '').strip()
            mt = (item.get('media-type') or '').strip().lower()
            props = (item.get('properties') or '').strip().split()
            resolved, _ = _resolve_internal_ref(norm_opf, href)
            if iid and resolved:
                manifest[iid] = (resolved, mt, ' '.join(props))
                if 'nav' in props:
                    nav_path = resolved
                if 'cover-image' in props:
                    cover_path = resolved

        # EPUB 2 cover fallback
        if not cover_path:
            for meta in opf.xpath('//*[local-name()="metadata"]/*[local-name()="meta" and @name="cover"]'):
                cid = (meta.get('content') or '').strip()
                if cid in manifest:
                    cover_path = manifest[cid][0]
                    break

        # Parse TOC labels from nav.xhtml first, then toc.ncx fallback
        toc_labels: dict[str, str] = {}
        if nav_path:
            try:
                nav_raw = sess.read_bytes(nav_path, max_bytes=self.max_xml_bytes)
                nav_root = etree.fromstring(nav_raw, parser=_safe_xml_parser())
                for a in nav_root.xpath('//*[local-name()="nav"]//*[local-name()="a"]'):
                    href = (a.get('href') or '').strip()
                    label = ' '.join(''.join(a.itertext()).split())
                    resolved, _ = _resolve_internal_ref(nav_path, href)
                    if resolved and label and resolved not in toc_labels:
                        toc_labels[resolved] = label
            except Exception:
                pass

        # Fallback: parse NCX navPoint labels for EPUB 2 (or EPUB 3 without complete nav.xhtml)
        ncx_path = ''
        spine_els = opf.xpath('//*[local-name()="spine"]')
        if spine_els:
            ncx_id = (spine_els[0].get('toc') or '').strip()
            if ncx_id and ncx_id in manifest:
                ncx_path = manifest[ncx_id][0]
        if not ncx_path:
            for _iid, (rp, mt, _pr) in manifest.items():
                if 'ncx' in mt:
                    ncx_path = rp
                    break
        if ncx_path:
            try:
                ncx_raw = sess.read_bytes(ncx_path, max_bytes=self.max_xml_bytes)
                ncx_root = etree.fromstring(ncx_raw, parser=_safe_xml_parser())
                for np in ncx_root.xpath('//*[local-name()="navPoint"]'):
                    lab_els = np.xpath('./*[local-name()="navLabel"]/*[local-name()="text"]')
                    cnt_els = np.xpath('./*[local-name()="content"]/@src')
                    if not lab_els or not cnt_els:
                        continue
                    label = ' '.join(''.join(lab_els[0].itertext()).split())
                    resolved, _ = _resolve_internal_ref(ncx_path, str(cnt_els[0]).strip())
                    if resolved and label and resolved not in toc_labels:
                        toc_labels[resolved] = label
            except Exception:
                pass

        def _heading_label(entry_path: str) -> str:
            try:
                raw_x = sess.read_bytes(entry_path, max_bytes=self.max_xml_bytes)
                root_x = etree.fromstring(raw_x, parser=_safe_xml_parser())
                for tag in ('h1', 'h2', 'title'):
                    els = root_x.xpath(f'//*[local-name()="{tag}"]')
                    for el in els[:2]:
                        txt = ' '.join(''.join(el.itertext()).split())
                        if txt:
                            return txt[:90]
            except Exception:
                pass
            return ''

        sections: list[PreviewSection] = []
        for idx, iref in enumerate(opf.xpath('//*[local-name()="spine"]/*[local-name()="itemref"]')):
            idref = (iref.get('idref') or '').strip()
            if idref not in manifest:
                continue
            rpath, mt, _props = manifest[idref]
            if 'html' not in mt and 'xml' not in mt:
                continue
            title = toc_labels.get(rpath) or _heading_label(rpath) or f'Section {len(sections) + 1}'
            sections.append(PreviewSection(idx, idref, title, rpath, 'xhtml'))
        self.sections = tuple(sections)

        # Metadata for Book Card
        def _dc(name: str) -> list[str]:
            return [' '.join(''.join(el.itertext()).split()) for el in opf.xpath(f'//*[local-name()="metadata"]//*[local-name()="{name}"]') if ''.join(el.itertext()).strip()]

        titles = _dc('title')
        authors = tuple(_dc('creator'))
        langs = _dc('language')
        pubs = _dc('publisher')
        dates = _dc('date')
        descs = _dc('description')
        desc_plain = re.sub(r'<[^>]+>', ' ', descs[0]) if descs else ''
        desc_plain = ' '.join(desc_plain.split())[:600]

        cov_bytes = None
        cov_mime = ''
        if cover_path:
            try:
                raw_cov = sess.read_bytes(cover_path, max_bytes=MAX_PREVIEW_IMAGE_BYTES)
                _w, _h, blk = _inspect_image_bytes(raw_cov, self.max_image_pixels)
                if not blk:
                    cov_bytes = raw_cov
                    cov_mime = _mime_for_image(cover_path)
            except Exception:
                pass

        self._book_card = BookCard(
            title=titles[0] if titles else self.path.stem,
            authors=authors,
            series='',
            series_index='',
            language=langs[0] if langs else '',
            publisher=pubs[0] if pubs else '',
            date=dates[0] if dates else '',
            format_label=f"EPUB {(opf.get('version') or '').strip() or '3.0'}",
            page_or_section_count=len(self.sections),
            protection_summary=self.protection.summary,
            protection_status=self.protection.status,
            description_excerpt=desc_plain,
            cover_bytes=cov_bytes,
            cover_mime=cov_mime,
        )

    def _load_comic(self) -> None:
        if self.protection.status == dp.PROTECTION_ENCRYPTED_ARCHIVE:
            self._init_error = self.protection.summary
            return
        sess = archive_service.open_archive_session(self.path, cache=self._cache)
        self._archive_session = sess
        pages = [
            e.path for e in sess.entries()
            if not e.is_dir and e.path.lower().endswith(_IMAGE_EXTS)
        ]
        self._comic_pages = pages
        self.sections = tuple(
            PreviewSection(i, f'page:{i}', Path(p).name, p, 'comic_page')
            for i, p in enumerate(pages)
        )
        cov_bytes = None
        cov_mime = ''
        if pages:
            try:
                raw = sess.read_bytes(pages[0], max_bytes=MAX_PREVIEW_IMAGE_BYTES)
                _w, _h, blk = _inspect_image_bytes(raw, self.max_image_pixels)
                if not blk:
                    cov_bytes = raw
                    cov_mime = _mime_for_image(pages[0])
            except Exception:
                pass
        # Optional ComicInfo.xml metadata
        title, authors, series, idx_s, lang, pub = self.path.stem, (), '', '', '', ''
        for e in sess.entries():
            if not e.is_dir and Path(e.path).name.lower() == 'comicinfo.xml':
                try:
                    raw_ci = sess.read_bytes(e.path, max_bytes=self.max_xml_bytes)
                    ci = etree.fromstring(raw_ci, parser=_safe_xml_parser())
                    def _t(tag: str) -> str:
                        found = ci.xpath(f'./*[local-name()="{tag}"]')
                        return (found[0].text or '').strip() if found else ''
                    title = _t('Title') or title
                    writer = _t('Writer')
                    if writer:
                        authors = tuple(w.strip() for w in writer.split(',') if w.strip())
                    series = _t('Series')
                    idx_s = _t('Number')
                    lang = _t('LanguageISO')
                    pub = _t('Publisher')
                except Exception:
                    pass
                break
        self._book_card = BookCard(
            title=title, authors=authors, series=series, series_index=idx_s,
            language=lang, publisher=pub, date='',
            format_label=self.format_label,
            page_or_section_count=len(pages),
            protection_summary=self.protection.summary,
            protection_status=self.protection.status,
            cover_bytes=cov_bytes, cover_mime=cov_mime,
        )

    def _read_fb2_raw(self) -> bytes:
        low = self.path.name.lower()
        if low.endswith(('.fb2.zip', '.fbz')):
            with zipfile.ZipFile(self.path, 'r') as zf:
                fb2_names = [n for n in zf.namelist() if n.lower().endswith('.fb2')]
                if not fb2_names:
                    raise ValueError('No .fb2 entry inside archive.')
                with zf.open(fb2_names[0], 'r') as f:
                    data = f.read(self.max_xml_bytes * 4 + 1)
                if len(data) > self.max_xml_bytes * 4:
                    raise ValueError('FB2 exceeds safe preview size limit.')
                return data
        if low.endswith('.fb2.gz'):
            with gzip.open(self.path, 'rb') as f:
                return f.read(self.max_xml_bytes * 4)
        if low.endswith('.fb2.bz2'):
            with bz2.open(self.path, 'rb') as f:
                return f.read(self.max_xml_bytes * 4)
        if low.endswith('.fb2.xz'):
            with lzma.open(self.path, 'rb') as f:
                return f.read(self.max_xml_bytes * 4)
        return self.path.read_bytes()

    def _load_fb2(self) -> None:
        raw = self._read_fb2_raw()
        root = etree.fromstring(raw, parser=_safe_xml_parser())
        self._fb2_root = root
        # Collect embedded binaries safely
        for b_el in root.xpath('//*[local-name()="binary"]'):
            bid = (b_el.get('id') or '').strip()
            if bid and b_el.text:
                try:
                    data = base64.b64decode(b_el.text.strip(), validate=False)
                    if data and len(data) <= MAX_PREVIEW_IMAGE_BYTES:
                        self._fb2_binaries[bid] = data
                except Exception:
                    pass
        secs: list[PreviewSection] = []
        bodies = root.xpath('//*[local-name()="body"]')
        main_body = bodies[0] if bodies else root
        sec_els = main_body.xpath('./*[local-name()="section"]') or [main_body]
        self._fb2_sections_el = sec_els
        for i, sel in enumerate(sec_els):
            t_el = sel.xpath('./*[local-name()="title"]')
            title = ' '.join(''.join(t_el[0].itertext()).split()) if t_el else f'Section {i + 1}'
            secs.append(PreviewSection(i, f'fb2:{i}', title[:120], f'section:{i}', 'fb2_section'))
        self.sections = tuple(secs)

        # Metadata
        title_els = root.xpath('//*[local-name()="title-info"]/*[local-name()="book-title"]')
        title = (title_els[0].text or '').strip() if title_els else self.path.stem
        authors = []
        for a in root.xpath('//*[local-name()="title-info"]/*[local-name()="author"]'):
            parts = [
                ''.join(a.xpath(f'./*[local-name()="{t}"]/text()')).strip()
                for t in ('first-name', 'middle-name', 'last-name')
            ]
            name = ' '.join(p for p in parts if p)
            if name:
                authors.append(name)
        lang_els = root.xpath('//*[local-name()="title-info"]/*[local-name()="lang"]')
        lang = (lang_els[0].text or '').strip() if lang_els else ''
        cov_bytes = None
        cov_mime = ''
        cov_hrefs = root.xpath('//*[local-name()="coverpage"]//*[local-name()="image"]/@*[local-name()="href"]')
        if cov_hrefs:
            cid = str(cov_hrefs[0]).lstrip('#').strip()
            if cid in self._fb2_binaries:
                raw_cov = self._fb2_binaries[cid]
                _w, _h, blk = _inspect_image_bytes(raw_cov, self.max_image_pixels)
                if not blk:
                    cov_bytes = raw_cov
                    cov_mime = _mime_for_image(cid)
        self._book_card = BookCard(
            title=title, authors=tuple(authors), series='', series_index='',
            language=lang, publisher='', date='',
            format_label=self.format_label,
            page_or_section_count=len(self.sections),
            protection_summary=self.protection.summary,
            protection_status=self.protection.status,
            cover_bytes=cov_bytes, cover_mime=cov_mime,
        )

    def _load_pdf(self) -> None:
        title, authors, pages = self.path.stem, (), 0
        if self.protection.status != dp.PROTECTION_PASSWORD_PDF:
            try:
                from documents import _require_pypdf
                PdfReader, _ = _require_pypdf()
                r = PdfReader(str(self.path), strict=False)
                pages = len(r.pages)
                meta = r.metadata or {}
                if meta.get('/Title'):
                    title = str(meta['/Title']).strip()
                if meta.get('/Author'):
                    authors = (str(meta['/Author']).strip(),)
            except Exception:
                pass
        self.sections = (PreviewSection(0, 'pdf:notice', 'PDF Preview Notice', str(self.path.name), 'pdf_notice'),)
        self._book_card = BookCard(
            title=title, authors=authors, series='', series_index='',
            language='', publisher='', date='',
            format_label='PDF',
            page_or_section_count=pages,
            protection_summary=self.protection.summary,
            protection_status=self.protection.status,
        )

    @property
    def init_error(self) -> str:
        return self._init_error

    @property
    def is_closed(self) -> bool:
        return self._closed

    def book_card(self) -> BookCard | None:
        return self._book_card

    def resolve_local_image(self, section_path: str, raw_src: str) -> PreviewImage:
        """Resolve an image reference strictly inside the current archive session."""
        if not raw_src:
            return PreviewImage(src='', alt='', data=None, mime_type='', blocked_reason='empty_image_src')
        resolved, reason = _resolve_internal_ref(section_path, raw_src)
        if not resolved:
            return PreviewImage(src=raw_src, alt='', data=None, mime_type='', blocked_reason=reason)
        if self._archive_session is None:
            return PreviewImage(src=raw_src, alt='', data=None, mime_type='', blocked_reason='no_archive_session')
        try:
            data = self._archive_session.read_bytes(resolved, max_bytes=MAX_PREVIEW_IMAGE_BYTES)
        except Exception:
            return PreviewImage(src=raw_src, alt='', data=None, mime_type='', blocked_reason='missing_local_image')
        w, h, blk = _inspect_image_bytes(data, self.max_image_pixels)
        if blk:
            return PreviewImage(src=raw_src, alt='', data=None, mime_type=_mime_for_image(resolved), width=w, height=h, blocked_reason=blk)
        return PreviewImage(src=raw_src, alt='', data=data, mime_type=_mime_for_image(resolved), width=w, height=h)

    def render_section(
        self,
        index: int = 0,
        *,
        cancel: Callable[[], bool] | None = None,
    ) -> PreviewRenderResult:
        """Render one section/page safely into runs and resolved in-memory images."""
        with self._lock:
            if self._closed:
                raise archive_service.ArchiveError('Preview session is closed.')
            if not self.sections:
                dummy = PreviewSection(0, 'none', 'Preview Unavailable', '', 'pdf_notice')
                msg = self._init_error or 'No previewable sections available.'
                return PreviewRenderResult(dummy, (('text', msg, ('muted',)),), (), msg, warnings=(msg,))
            idx = max(0, min(int(index), len(self.sections) - 1))
            sec = self.sections[idx]

            if sec.kind == 'xhtml':
                if self._archive_session is None:
                    msg = self._init_error or 'Archive session unavailable.'
                    return PreviewRenderResult(sec, (('text', msg, ('muted',)),), (), msg, warnings=(msg,))
                try:
                    raw = self._archive_session.read_bytes(
                        sec.resource_path, max_bytes=self.max_xml_bytes, cancel=cancel
                    )
                except archive_service.ArchiveLimitError as exc:
                    msg = f'Section exceeds safe preview size limit: {exc}'
                    return PreviewRenderResult(
                        sec, (('text', f'[{msg}]', ('muted',)),), (), msg,
                        truncated=True, warnings=(msg,), hazards_blocked=('size_limit',),
                    )
                runs, warnings, hazards, truncated = extract_preview_runs(
                    raw, max_bytes=self.max_xml_bytes, max_depth=self.max_xml_depth,
                )
                haz_set = set(hazards)
                # Inspect linked local stylesheets read-only to report blocked CSS @import / @font-face / url()
                try:
                    xroot = etree.fromstring(raw, parser=_safe_xml_parser())
                    for lnk in xroot.xpath('//*[local-name()="link"]'):
                        rel = (lnk.get('rel') or '').lower()
                        href = (lnk.get('href') or '').strip()
                        if 'stylesheet' in rel and href:
                            css_path, reason = _resolve_internal_ref(sec.resource_path, href)
                            if not css_path:
                                if reason and 'blocked' in reason:
                                    haz_set.add(reason)
                            else:
                                try:
                                    css_raw = self._archive_session.read_bytes(css_path, max_bytes=self.max_xml_bytes)
                                    _scan_css_hazards(css_raw.decode('utf-8', errors='replace'), haz_set)
                                except Exception:
                                    pass
                except Exception:
                    pass
                images: list[PreviewImage] = []
                for kind, payload, _tags in runs:
                    if kind == 'image':
                        src, alt = payload
                        pimg = self.resolve_local_image(sec.resource_path, src)
                        if pimg.blocked_reason:
                            haz_set.add(pimg.blocked_reason)
                        images.append(PreviewImage(
                            src=src, alt=alt, data=pimg.data, mime_type=pimg.mime_type,
                            width=pimg.width, height=pimg.height, blocked_reason=pimg.blocked_reason,
                        ))
                return PreviewRenderResult(
                    section=sec,
                    runs=tuple(runs),
                    images=tuple(images),
                    text_plain=_runs_to_plain(runs),
                    truncated=truncated,
                    warnings=tuple(warnings),
                    hazards_blocked=tuple(sorted(haz_set)),
                )

            if sec.kind == 'comic_page':
                if self._archive_session is None:
                    return PreviewRenderResult(sec, (), (), '', warnings=('Archive session unavailable.',))
                # Sliding window preload for smooth page turns
                if len(self._comic_pages) > 1:
                    try:
                        self._archive_session.preload_window(
                            self._comic_pages, center_index=idx, ahead=3, behind=1,
                            max_entry_bytes=MAX_PREVIEW_IMAGE_BYTES, cancel=cancel,
                        )
                    except archive_service.ArchiveCancelledError:
                        raise
                    except Exception:
                        pass
                raw = self._archive_session.read_bytes(sec.resource_path, max_bytes=MAX_PREVIEW_IMAGE_BYTES, cancel=cancel)
                w, h, blk = _inspect_image_bytes(raw, self.max_image_pixels)
                pimg = PreviewImage(
                    src=sec.resource_path, alt=sec.title,
                    data=(None if blk else raw), mime_type=_mime_for_image(sec.resource_path),
                    width=w, height=h, blocked_reason=blk,
                )
                warnings = (f'Comic page blocked: {blk}',) if blk else ()
                hazards = (blk,) if blk else ()
                return PreviewRenderResult(
                    section=sec,
                    runs=(('image', (sec.resource_path, sec.title), ()),),
                    images=(pimg,),
                    text_plain=f'[{sec.title}]',
                    warnings=warnings,
                    hazards_blocked=hazards,
                )

            if sec.kind == 'fb2_section':
                el = self._fb2_sections_el[idx]
                raw_sec = etree.tostring(el, encoding='utf-8')
                runs, warnings, hazards, truncated = extract_preview_runs(
                    raw_sec, max_bytes=self.max_xml_bytes, max_depth=self.max_xml_depth,
                )
                images = []
                haz_set = set(hazards)
                for kind, payload, _tags in runs:
                    if kind == 'image':
                        src, alt = payload
                        cid = src.lstrip('#').strip()
                        data = self._fb2_binaries.get(cid)
                        if data:
                            w, h, blk = _inspect_image_bytes(data, self.max_image_pixels)
                            if blk:
                                haz_set.add(blk)
                            images.append(PreviewImage(src, alt, None if blk else data, _mime_for_image(cid), w, h, blk))
                        else:
                            haz_set.add('missing_local_image')
                            images.append(PreviewImage(src, alt, None, '', blocked_reason='missing_local_image'))
                return PreviewRenderResult(
                    section=sec, runs=tuple(runs), images=tuple(images),
                    text_plain=_runs_to_plain(runs), truncated=truncated,
                    warnings=tuple(warnings), hazards_blocked=tuple(sorted(haz_set)),
                )

            # pdf_notice
            msg = (
                'Inline PDF page rendering is not included in this build (no mandatory browser '
                'or PDF rasterizer runtime). Metadata and protection details are shown in the Book Card above.'
            )
            return PreviewRenderResult(
                section=sec, runs=(('text', msg, ('muted',)),), images=(), text_plain=msg,
                warnings=('PDF inline page rendering is deferred.',),
            )

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            if self._archive_session is not None:
                try:
                    self._archive_session.close()
                except Exception:
                    pass
                self._archive_session = None

    def __enter__(self) -> DocumentPreviewSession:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


class PreviewSessionManager:
    """Tracks open DocumentPreviewSession instances so writes/renames release handles cleanly on Windows."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._sessions: dict[str, list[DocumentPreviewSession]] = {}

    def register(self, session: DocumentPreviewSession) -> DocumentPreviewSession:
        key = _norm_path_key(session.path)
        with self._lock:
            self._sessions.setdefault(key, []).append(session)
        return session

    def unregister(self, session: DocumentPreviewSession) -> None:
        key = _norm_path_key(session.path)
        with self._lock:
            items = self._sessions.get(key)
            if not items:
                return
            self._sessions[key] = [s for s in items if s is not session]
            if not self._sessions[key]:
                self._sessions.pop(key, None)

    def close_for_path(self, path: Path | str) -> int:
        key = _norm_path_key(path)
        with self._lock:
            items = self._sessions.pop(key, [])
        for s in items:
            try:
                s.close()
            except Exception:
                pass
        return len(items)

    def close_all(self) -> int:
        with self._lock:
            all_items = [s for lst in self._sessions.values() for s in lst]
            self._sessions.clear()
        for s in all_items:
            try:
                s.close()
            except Exception:
                pass
        return len(all_items)


DEFAULT_PREVIEW_MANAGER = PreviewSessionManager()
