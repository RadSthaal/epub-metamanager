"""Stage B regression tests: Shared Document Preview, hazard containment, and Windows-safe session lifecycle."""

from __future__ import annotations

import contextlib
import hashlib
import io
import os
import struct
import subprocess
import sys
import tarfile
import zipfile
import zlib
from pathlib import Path

import pytest

import document_preview as dprev
import epub_metadata as em


def _sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _png(width: int = 2, height: int = 2, color: tuple[int, int, int] = (20, 60, 120)) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data) & 0xFFFFFFFF)

    raw_rows = (b'\x00' + bytes(color) * width) * height
    return (
        bytes.fromhex('89504e470d0a1a0a')
        + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0))
        + chunk(b'IDAT', zlib.compress(raw_rows))
        + chunk(b'IEND', b'')
    )


def _make_epub(path: Path, body_xhtml: str, *, extra_files: dict[str, bytes] | None = None, nav_label: str = 'Chapter One') -> Path:
    with zipfile.ZipFile(path, 'w') as zf:
        zf.writestr('mimetype', 'application/epub+zip', zipfile.ZIP_STORED)
        zf.writestr(
            'META-INF/container.xml',
            '<?xml version="1.0"?><container version="1.0" '
            'xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="OEBPS/content.opf" '
            'media-type="application/oebps-package+xml"/></rootfiles></container>',
        )
        zf.writestr(
            'OEBPS/content.opf',
            '<?xml version="1.0" encoding="utf-8"?><package version="3.0" '
            'unique-identifier="id" xmlns="http://www.idpf.org/2007/opf">'
            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
            '<dc:identifier id="id">urn:uuid:22222222-2222-2222-2222-222222222222</dc:identifier>'
            '<dc:title>Preview Book</dc:title><dc:language>en</dc:language>'
            '<dc:creator>Mira Author</dc:creator></metadata>'
            '<manifest>'
            '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
            '<item id="c1" href="ch1.xhtml" media-type="application/xhtml+xml"/>'
            '<item id="cov" href="cover.png" media-type="image/png" properties="cover-image"/>'
            '</manifest>'
            '<spine><itemref idref="c1"/></spine></package>',
        )
        zf.writestr(
            'OEBPS/nav.xhtml',
            '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Nav</title></head>'
            f'<body><nav epub:type="toc" xmlns:epub="http://www.idpf.org/2007/ops">'
            f'<ol><li><a href="ch1.xhtml">{nav_label}</a></li></ol></nav></body></html>',
        )
        zf.writestr('OEBPS/cover.png', _png(4, 4, (10, 80, 140)))
        zf.writestr('OEBPS/ch1.xhtml', body_xhtml)
        for name, data in (extra_files or {}).items():
            zf.writestr(name, data)
    return path


def _make_cbz(path: Path, count: int = 4) -> Path:
    with zipfile.ZipFile(path, 'w') as zf:
        for i in range(1, count + 1):
            zf.writestr(f'{i:03d}.png', _png(4, 4, (i * 30 % 255, 50, 90)))
        zf.writestr(
            'ComicInfo.xml',
            '<ComicInfo><Title>Issue One</Title><Writer>Pat Ink</Writer>'
            '<Series>Orbit</Series><Number>1</Number></ComicInfo>',
        )
    return path


def _make_fb2(path: Path) -> Path:
    xml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
        '<description><title-info>'
        '<genre>sf</genre><author><first-name>Ada</first-name><last-name>Lovelace</last-name></author>'
        '<book-title>Preview FB2</book-title><lang>en</lang>'
        '</title-info></description>'
        '<body><section><title><p>Part I</p></title><p>First paragraph.</p></section>'
        '<section><title><p>Part II</p></title><p>Second paragraph.</p></section></body></FictionBook>'
    )
    path.write_bytes(xml.encode('utf-8'))
    return path


@contextlib.contextmanager
def _offline_audit_guard():
    seen: list[str] = []
    active = True

    def _hook(event: str, args) -> None:
        if not active:
            return
        if event.startswith(('socket.', 'subprocess.', 'webbrowser.', 'os.system', 'os.startfile')):
            seen.append(event)
            raise PermissionError(f'blocked {event}')
        if event == 'open' and args and str(args[0]).endswith('qa-canary'):
            seen.append(event)
            raise PermissionError('blocked canary open')

    sys.addaudithook(_hook)
    try:
        yield seen
    finally:
        active = False


def test_document_preview_is_gui_independent():
    code = "import sys, document_preview; assert 'tkinter' not in sys.modules"
    p = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True)
    assert p.returncode == 0, p.stderr or p.stdout


def test_epub_preview_nav_images_and_book_card(tmp_path):
    body = (
        '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>C1</title></head>'
        '<body><h1>Heading</h1><p>Hello <em>world</em>!</p>'
        '<img src="cover.png" alt="Cover"/>'
        '<img src="../outside.png" alt="Escaped"/></body></html>'
    )
    ep = _make_epub(tmp_path / 'book.epub', body)
    with dprev.DocumentPreviewSession(ep) as sess:
        card = sess.book_card()
        assert card is not None
        assert card.title == 'Preview Book'
        assert card.authors == ('Mira Author',)
        assert card.cover_bytes is not None
        assert len(sess.sections) == 1
        assert sess.sections[0].title == 'Chapter One'
        res = sess.render_section(0)
        assert 'Hello world!' in res.text_plain
        assert len(res.images) == 2
        assert res.images[0].data is not None
        assert res.images[1].data is None
        assert res.images[1].blocked_reason == 'path_traversal_blocked'


def test_comic_fb2_and_pdf_preview(tmp_path):
    cbz = _make_cbz(tmp_path / 'comic.cbz', count=5)
    with dprev.DocumentPreviewSession(cbz) as sess:
        card = sess.book_card()
        assert card is not None and card.title == 'Issue One' and card.page_or_section_count == 5
        res = sess.render_section(2)
        assert res.section.kind == 'comic_page'
        assert res.images and res.images[0].data is not None

    fb2 = _make_fb2(tmp_path / 'story.fb2')
    with dprev.DocumentPreviewSession(fb2) as sess:
        assert len(sess.sections) == 2
        assert sess.sections[0].title == 'Part I'
        res = sess.render_section(1)
        assert 'Second paragraph.' in res.text_plain

    from pypdf import PdfWriter
    pdf = tmp_path / 'doc.pdf'
    w = PdfWriter()
    w.add_blank_page(width=200, height=200)
    w.add_metadata({'/Title': 'PDF Sample'})
    with pdf.open('wb') as f:
        w.write(f)
    with dprev.DocumentPreviewSession(pdf) as sess:
        card = sess.book_card()
        assert card is not None and card.title == 'PDF Sample' and card.page_or_section_count == 1
        res = sess.render_section(0)
        assert res.section.kind == 'pdf_notice'
        assert 'deferred' in res.warnings[0].lower() or 'not included' in res.text_plain.lower()


def test_preview_hazard_containment_offline_all_classes(tmp_path):
    # 1. Script + on* handler + unsafe schemes
    body_script = (
        '<html xmlns="http://www.w3.org/1999/xhtml"><head>'
        '<script>alert(1)</script>'
        '<style>@import url("https://evil.invalid/a.css"); @font-face { src: url("https://evil.invalid/f.woff2"); }</style>'
        '</head><body onload="alert(2)">'
        '<a href="javascript:alert(3)">Click</a>'
        '<img src="https://evil.invalid/x.png" alt="remote"/>'
        '<img src="file:///tmp/qa-canary" alt="local"/>'
        '<svg xmlns="http://www.w3.org/2000/svg"><script>alert(4)</script></svg>'
        '<p>Safe text</p></body></html>'
    )
    ep1 = _make_epub(tmp_path / 'hazards.epub', body_script)
    before = _sha256(ep1)
    with _offline_audit_guard() as seen:
        with dprev.DocumentPreviewSession(ep1) as sess:
            res = sess.render_section(0)
    assert seen == []
    assert _sha256(ep1) == before
    assert 'Safe text' in res.text_plain
    hz = set(res.hazards_blocked)
    assert 'script_blocked' in hz
    assert 'svg_script_blocked' in hz
    assert 'event_handler_blocked' in hz
    assert 'css_import_blocked' in hz
    assert 'font_load_blocked' in hz
    assert 'active_scheme_blocked' in hz
    assert 'remote_url_blocked' in hz
    assert 'local_file_url_blocked' in hz

    # 2. Malformed XML
    ep_bad = _make_epub(tmp_path / 'broken.epub', '<html xmlns="http://www.w3.org/1999/xhtml"><body><p>unclosed')
    with dprev.DocumentPreviewSession(ep_bad) as sess:
        res_bad = sess.render_section(0)
        assert 'parse_error' in res_bad.hazards_blocked

    # 3. Excessive nesting depth
    deep = '<div>' * 80 + 'deep' + '</div>' * 80
    ep_deep = _make_epub(tmp_path / 'deep.epub', f'<html xmlns="http://www.w3.org/1999/xhtml"><body>{deep}</body></html>')
    with dprev.DocumentPreviewSession(ep_deep, max_xml_depth=40) as sess:
        res_deep = sess.render_section(0)
        assert 'depth_limit' in res_deep.hazards_blocked

    # 4. Oversized XML & oversized image pixels
    ep_big = _make_epub(tmp_path / 'big.epub', '<html xmlns="http://www.w3.org/1999/xhtml"><body><p>' + ('A' * 5000) + '</p></body></html>')
    with dprev.DocumentPreviewSession(ep_big, max_xml_bytes=512) as sess:
        res_big = sess.render_section(0)
        assert res_big.truncated and 'size_limit' in res_big.hazards_blocked

    ep_px = _make_epub(tmp_path / 'pixels.epub', '<html xmlns="http://www.w3.org/1999/xhtml"><body><img src="big.png" alt="big"/></body></html>', extra_files={'OEBPS/big.png': _png(80, 80)})
    with dprev.DocumentPreviewSession(ep_px, max_image_pixels=100) as sess:
        res_px = sess.render_section(0)
        assert res_px.images[0].data is None
        assert res_px.images[0].blocked_reason == 'image_pixel_limit'


def test_preview_session_auto_closes_before_save_on_windows(tmp_path):
    ep = _make_epub(tmp_path / 'save_while_preview.epub', '<html xmlns="http://www.w3.org/1999/xhtml"><body><p>Hello</p></body></html>')
    book = em.Book(ep)
    sess = dprev.DEFAULT_PREVIEW_MANAGER.register(dprev.DocumentPreviewSession(ep))
    assert not sess.is_closed
    book.fields['title'] = 'Updated Title'
    # persistence.commit() must close the registered preview session so Windows os.replace succeeds!
    book.save(backup=True)
    assert sess.is_closed
    assert em.Book(ep).fields['title'] == 'Updated Title'
