"""Comprehensive release-prep regression tests:
- General-purpose EPUB Content Cleanup (all XHTML/metadata safety cases)
- Backup discovery & atomic safe restoration
- Security hardening (archive limits, duplicate entries, symlinks, XML entities, log redaction)
- Multi-format PDF metadata support (Document Info + XMP sync, rich structural preservation, encryption refusal, digital signature detection)
- Mixed-format batch operations & extension-preserving renaming
- Centralized identity & SemVer prerelease comparison
- Runtime GUI regression tests (startup sash, Reset Layout, dark dialogs, status-bar progress, cancellation, icons, diagnostics)
"""
import io, logging, os, shutil, stat, sys, zipfile
from pathlib import Path

import pytest
from lxml import etree
from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, DictionaryObject, NameObject, NumberObject

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import app_info, app_logging, batch, content_cleanup, dialogs, documents, gui, renamer
from epub_metadata import (Book, EpubError, configure_paths, list_backups, restore_backup, validate_epub)
from PIL import Image
from test_metadata import EPUB2, EPUB3, make_epub


def make_img(w, h, fmt='PNG', color=(80, 120, 200)):
    buf = io.BytesIO()
    Image.new('RGB', (w, h), color).save(buf, format=fmt)
    return buf.getvalue()


def make_pdf(path, title='Synthetic PDF Book', author='Jane Doe', keywords='Fantasy, Adventure',
             subject='A synthetic test description.', xmp_xml=None, encrypt_pw=None, signed=False, pages=2):
    w = PdfWriter()
    for _ in range(pages):
        w.add_blank_page(width=400, height=600)
    meta = {}
    if title is not None:
        meta['/Title'] = title
    if author is not None:
        meta['/Author'] = author
    if keywords is not None:
        meta['/Keywords'] = keywords
    if subject is not None:
        meta['/Subject'] = subject
    meta['/Creator'] = 'TestCreator'
    meta['/Producer'] = 'TestProducer'
    w.add_metadata(meta)
    if xmp_xml:
        from pypdf.generic import StreamObject
        st = StreamObject()
        st[NameObject('/Type')] = NameObject('/Metadata')
        st[NameObject('/Subtype')] = NameObject('/XML')
        st._data = xmp_xml.encode('utf-8')
        w._root_object[NameObject('/Metadata')] = w._add_object(st)
    if signed:
        sig_field = DictionaryObject({NameObject('/FT'): NameObject('/Sig'), NameObject('/T'): NameObject('/Sig1')})
        acro = DictionaryObject({
            NameObject('/SigFlags'): NumberObject(3),
            NameObject('/Fields'): ArrayObject([w._add_object(sig_field)]),
        })
        w._root_object[NameObject('/AcroForm')] = w._add_object(acro)
    if encrypt_pw:
        w.encrypt(encrypt_pw)
    with open(path, 'wb') as f:
        w.write(f)
    return Path(path)


def make_cleanup_epub(path):
    """Build a synthetic EPUB containing all 9 content-cleanup edge cases."""
    opf = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
        '<dc:identifier id="uid">urn:uuid:11111111-2222-3333-4444-555555555555</dc:identifier>'
        '<dc:title>Cleanup Test Book</dc:title>'
        '<dc:creator>Ada Tester</dc:creator>'
        '<dc:language>en</dc:language>'
        '<dc:description>Great story. Downloaded from https://promo-site.example/book/123 enjoy!</dc:description>'
        '<dc:source>https://dl.promo-site.example/file</dc:source>'
        '<dc:rights>Copyright 2026 Author — official notice https://promo-site.example/legal</dc:rights>'
        '<meta property="dcterms:modified">2026-01-01T00:00:00Z</meta>'
        '</metadata>'
        '<manifest>'
        '<item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/>'
        '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
        '<item id="img1" href="pic.png" media-type="image/png"/>'
        '</manifest>'
        '<spine><itemref idref="ch1"/></spine>'
        '</package>'
    )
    ch1 = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
        '<head><title>Chapter 1</title></head>'
        '<body>'
        '<h1>Chapter 1</h1>'
        '<p>Real story sentence with <a href="https://promo-site.example/free">Visit Promo Site</a> inside.</p>'
        '<p><a href="https://sub.promo-site.example/go">https://sub.promo-site.example/go</a></p>'
        '<p>Downloaded from https://promo-site.example/dl</p>'
        '<p>Unrelated similar domain: <a href="https://mypromo-site.example/ok">Keep Similar</a> and '
        '<a href="https://promo-site.example.other.org/ok">Keep Other TLD</a>.</p>'
        '<p>Internal anchor <a href="#fn1" epub:type="noteref">1</a> and chapter <a href="nav.xhtml">TOC</a>.</p>'
        '<aside id="fn1" epub:type="footnote"><p>Footnote referencing https://promo-site.example/note</p></aside>'
        '<p>Copyright © 2026 All Rights Reserved https://promo-site.example/rights</p>'
        '<div><span><a href="http://promo-site.example">promo-site.example</a></span></div>'
        '</body></html>'
    )
    nav = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
        '<head><title>TOC</title></head>'
        '<body><nav epub:type="toc"><ol><li><a href="ch1.xhtml">Chapter 1</a></li></ol></nav></body></html>'
    )
    cnt = ('<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
           '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>'
           '</rootfiles></container>')
    img_bytes = make_img(40, 40, 'PNG')
    with zipfile.ZipFile(path, 'w') as z:
        z.writestr('mimetype', b'application/epub+zip', compress_type=zipfile.ZIP_STORED)
        z.writestr('META-INF/container.xml', cnt.encode('utf-8'), compress_type=zipfile.ZIP_DEFLATED)
        z.writestr('OEBPS/content.opf', opf.encode('utf-8'), compress_type=zipfile.ZIP_DEFLATED)
        z.writestr('OEBPS/ch1.xhtml', ch1.encode('utf-8'), compress_type=zipfile.ZIP_DEFLATED)
        z.writestr('OEBPS/nav.xhtml', nav.encode('utf-8'), compress_type=zipfile.ZIP_DEFLATED)
        z.writestr('OEBPS/pic.png', img_bytes, compress_type=zipfile.ZIP_DEFLATED)
    return Path(path), img_bytes


# ---- 1. App Info & SemVer
def test_app_info_semver_and_prerelease():
    p = app_info.parse_semver('1.0.0-beta.1')
    assert (p['major'], p['minor'], p['patch'], p['prerelease'], p['is_prerelease']) == (1, 0, 0, 'beta.1', True)
    assert app_info.compare_semver('1.0.0-alpha.1', '1.0.0-beta.1') < 0
    assert app_info.compare_semver('1.0.0-beta.1', '1.0.0-beta.2') < 0
    assert app_info.compare_semver('1.0.0-beta.2', '1.0.0-rc.1') < 0
    assert app_info.compare_semver('1.0.0-rc.1', '1.0.0') < 0
    assert app_info.compare_semver('1.0.0', '2.0.1') < 0
    assert app_info.compare_semver('2.0.1', '2.0.1') == 0
    assert len(app_info.win_version_tuple('2.0.1')) == 4


# ---- 2. General-Purpose EPUB Content Cleanup
def test_content_cleanup_domain_matching():
    doms = content_cleanup.normalize_domains('https://Promo-Site.Example/path, www.other.org')
    assert doms == ['promo-site.example', 'other.org']
    assert content_cleanup.url_matches_domains('https://promo-site.example/book', doms)
    assert content_cleanup.url_matches_domains('http://dl.promo-site.example/x', doms)
    assert not content_cleanup.url_matches_domains('https://mypromo-site.example/ok', doms)
    assert not content_cleanup.url_matches_domains('https://promo-site.example.other.net/ok', doms)
    assert not content_cleanup.url_matches_domains('#fn1', doms)
    assert not content_cleanup.url_matches_domains('nav.xhtml', doms)


def test_content_cleanup_scan_and_apply_preserves_safe_content(tmp_path):
    p, orig_img = make_cleanup_epub(tmp_path / 'promo.epub')
    bk = Book(p)
    findings = content_cleanup.scan_epub_content(bk, ['promo-site.example'])
    assert findings
    kinds = {f.kind for f in findings}
    assert 'hyperlink' in kinds
    assert 'plain_url' in kinds
    assert 'metadata' in kinds
    # Ensure copyright, footnote, unrelated domains, and internal links were NEVER flagged
    for f in findings:
        assert 'mypromo-site.example' not in f.before
        assert 'other.org' not in f.before
        assert 'Copyright' not in f.before
        assert 'Footnote' not in f.before
        assert 'rights' not in f.location

    # Scan must not modify the EPUB
    before_bytes = p.read_bytes()
    assert validate_epub(p)['ok']

    # Exclude one finding selectively and apply the rest
    sel_ids = {f.finding_id for f in findings[1:]}
    res = content_cleanup.apply_content_cleanup(bk, ['promo-site.example'], {}, approved_ids=sel_ids, backup=True)
    assert res['applied'] == len(sel_ids)
    assert res['backup_path'] is not None and res['backup_path'].exists()
    assert res['backup_path'].read_bytes() == before_bytes
    assert validate_epub(p)['ok']

    with zipfile.ZipFile(p, 'r') as z:
        assert z.read('OEBPS/pic.png') == orig_img  # untouched binary entry preserved byte-for-byte
        ch1 = z.read('OEBPS/ch1.xhtml').decode('utf-8')
        opf = z.read('OEBPS/content.opf').decode('utf-8')
        assert 'mypromo-site.example/ok' in ch1
        assert 'promo-site.example.other.org/ok' in ch1
        assert 'href="#fn1"' in ch1
        assert 'href="nav.xhtml"' in ch1
        assert 'Footnote referencing https://promo-site.example/note' in ch1
        assert 'Copyright © 2026 All Rights Reserved https://promo-site.example/rights' in ch1
        assert 'https://promo-site.example/legal' in opf  # dc:rights preserved!
        assert 'sub.promo-site.example' not in ch1
        assert 'dl.promo-site.example' not in opf


# ---- 4. Backup Discovery & Atomic Restoration
def test_backup_list_and_safe_restore(tmp_path):
    p = make_epub(tmp_path / 'novel.epub', EPUB3, cover=make_img(60, 80, 'PNG'))
    b = Book(p)
    orig_title = b.fields['title']
    b.fields['title'] = 'Edited Title'
    b.save(backup=True)
    baks = list_backups(p)
    assert len(baks) == 1
    assert baks[0]['name'] == 'novel.epub.bak'

    # Corrupt backup must be refused without touching target
    corrupt_bak = tmp_path / 'novel.epub.corrupt.bak'
    corrupt_bak.write_bytes(b'not a valid epub archive')
    with pytest.raises(EpubError):
        restore_backup(p, corrupt_bak, validator=documents.validate_document)
    assert Book(p).fields['title'] == 'Edited Title'

    # Valid backup restores atomically and saves .pre-restore.bak copy of edited version
    pre = restore_backup(p, baks[0]['path'], validator=documents.validate_document)
    assert pre is not None and pre.exists()
    assert Book(p).fields['title'] == orig_title
    assert Book(pre).fields['title'] == 'Edited Title'


# ---- 5. Security Hardening (ZIP bombs, duplicates, symlinks, XML entities, log redaction)
def test_security_zip_limits_duplicate_symlink_and_entity_guards(tmp_path, monkeypatch):
    # 1. Legitimate highly compressible EPUB (>100:1 repetitive XML/text) MUST be accepted
    comp_p = tmp_path / 'compressible.epub'
    big_chapter = ('<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml"><body>'
                   + ('<p>Repeated legitimate paragraph text for compression check.</p>' * 25000)
                   + '</body></html>').encode('utf-8')
    cnt = ('<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
           '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>'
           '</rootfiles></container>').encode('utf-8')
    with zipfile.ZipFile(comp_p, 'w', compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr('mimetype', b'application/epub+zip', compress_type=zipfile.ZIP_STORED)
        z.writestr('META-INF/container.xml', cnt)
        z.writestr('OEBPS/content.opf', EPUB2.encode('utf-8'))
        z.writestr('OEBPS/ch1.xhtml', big_chapter)
    b_comp = Book(comp_p)
    assert b_comp.fields['title'] == 'Old Title'
    b_comp.fields['publisher'] = 'Streamed Press'
    b_comp.save(backup=False)
    assert Book(comp_p).fields['publisher'] == 'Streamed Press'
    with zipfile.ZipFile(comp_p, 'r') as z:
        assert z.read('OEBPS/ch1.xhtml') == big_chapter  # streamed untouched byte-for-byte

    # 2. Archive exceeding total uncompressed size limit must be rejected cleanly
    import epub_metadata
    monkeypatch.setattr(epub_metadata, 'MAX_TOTAL_UNCOMPRESSED', 500_000)
    with pytest.raises(EpubError, match='total uncompressed size limit'):
        Book(comp_p)
    monkeypatch.undo()

    # 3. Archive exceeding entry-count limit must be rejected cleanly
    monkeypatch.setattr(epub_metadata, 'MAX_ARCHIVE_ENTRIES', 2)
    with pytest.raises(EpubError, match='entry count limit'):
        Book(comp_p)
    monkeypatch.undo()

    # 4. Duplicate ZIP entry rejected
    dup_p = tmp_path / 'dup.epub'
    with zipfile.ZipFile(dup_p, 'w') as z:
        z.writestr('mimetype', b'application/epub+zip', compress_type=zipfile.ZIP_STORED)
        z.writestr('META-INF/container.xml', b'<x/>')
        z.writestr('META-INF/container.xml', b'<y/>')
    with pytest.raises(EpubError, match='Duplicate archive entry'):
        Book(dup_p)

    # 5. POSIX symlink inside ZIP rejected
    sym_p = tmp_path / 'sym.epub'
    with zipfile.ZipFile(sym_p, 'w') as z:
        z.writestr('mimetype', b'application/epub+zip', compress_type=zipfile.ZIP_STORED)
        zi = zipfile.ZipInfo('OEBPS/evil_link')
        zi.external_attr = (stat.S_IFLNK | 0o777) << 16
        z.writestr(zi, b'/etc/passwd')
    with pytest.raises(EpubError, match='symbolic link'):
        Book(sym_p)

    # 6. Excessive XML <!ENTITY declarations rejected
    evil_xml = (
        '<?xml version="1.0"?><!DOCTYPE lolz ['
        + ''.join(f'<!ENTITY e{i} "xxxxxxxx">' for i in range(15))
        + ']><package xmlns="http://www.idpf.org/2007/opf"/>'
    ).encode('utf-8')
    from epub_metadata import _parse_xml_safe
    with pytest.raises(EpubError, match='entity declarations'):
        _parse_xml_safe(evil_xml)


def test_logging_redacts_secrets(tmp_path):
    configure_paths(config_dir_override=tmp_path / 'cfg')
    log = app_logging.setup_logging(secrets_provider=lambda: ['MY_SUPER_SECRET_TOKEN_999'])
    log.warning('Failed request with Bearer MY_SUPER_SECRET_TOKEN_999 and ?key=AIzaSyDummyKey12345')
    for h in log.handlers:
        h.flush()
    lp = app_logging.log_file_path()
    assert lp is not None and lp.exists()
    content = lp.read_text('utf-8')
    assert 'MY_SUPER_SECRET_TOKEN_999' not in content
    assert 'AIzaSyDummyKey12345' not in content
    assert '[REDACTED]' in content


# ---- 6. PDF Multi-Format Support & Mixed Collections
def test_pdf_metadata_roundtrip_xmp_sync_and_preservation(tmp_path):
    custom_xmp = (
        '<x:xmpmeta xmlns:x="adobe:ns:meta/">'
        '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" '
        'xmlns:custom="http://example.org/custom/1.0/">'
        '<rdf:Description rdf:about="">'
        '<custom:KeepMe>ImportantCustomValue</custom:KeepMe>'
        '</rdf:Description></rdf:RDF></x:xmpmeta>'
    )
    p = make_pdf(tmp_path / 'sample.pdf', title='Initial PDF', author='Alice Smith',
                 keywords='Science Fiction, Space', subject='Old summary', xmp_xml=custom_xmp, pages=3)
    doc = documents.open_document(p)
    assert doc.format_id == 'pdf'
    assert doc.fields['title'] == 'Initial PDF'
    assert doc.fields['authors'] == ['Alice Smith']
    assert doc.fields['tags'] == ['Science Fiction', 'Space']
    assert not doc.capabilities.supports_cover
    assert not doc.is_signed

    # Cover replacement must be refused cleanly
    with pytest.raises(EpubError):
        doc.set_cover(make_img(100, 100, 'JPEG'))

    doc.fields['title'] = 'Updated PDF Title'
    doc.fields['authors'] = ['Alice Smith', 'Bob Jones']
    doc.fields['tags'] = ['Science Fiction', 'Mystery']
    doc.fields['publisher'] = 'Test House'
    doc.fields['language'] = 'en'
    doc.fields['isbn'] = '9780141439518'
    doc.fields['rights'] = 'Copyright 2026'
    assert doc.dirty
    doc.save(backup=True)
    assert (tmp_path / 'sample.pdf.bak').exists()
    assert documents.validate_document(p)['ok']

    # Reload and verify both Document Info, XMP sync, page count, and preserved custom XMP
    doc2 = documents.open_document(p)
    assert doc2.fields['title'] == 'Updated PDF Title'
    assert doc2.fields['authors'] == ['Alice Smith', 'Bob Jones']
    assert set(doc2.fields['tags']) == {'Science Fiction', 'Mystery'}
    assert doc2.fields['publisher'] == 'Test House'
    assert doc2.fields['language'] == 'en'
    assert doc2.fields['isbn'] == '9780141439518'
    assert doc2.fields['rights'] == 'Copyright 2026'

    reader = PdfReader(str(p))
    assert len(reader.pages) == 3
    assert reader.metadata.get('/Title') == 'Updated PDF Title'
    xmp_bytes = reader.trailer['/Root']['/Metadata'].get_data().decode('utf-8')
    assert 'ImportantCustomValue' in xmp_bytes
    assert 'Updated PDF Title' in xmp_bytes


def test_pdf_encrypted_refused_and_signed_guarded(tmp_path):
    enc = make_pdf(tmp_path / 'locked.pdf', encrypt_pw='secret123')
    with pytest.raises(EpubError, match='Encrypted'):
        documents.open_document(enc)

    sig = make_pdf(tmp_path / 'signed.pdf', signed=True)
    doc = documents.open_document(sig)
    assert doc.is_signed is True
    doc.fields['title'] = 'Modified Signed'
    with pytest.raises(EpubError, match='digitally signed'):
        doc.save(backup=True, allow_signed=False)
    doc.save(backup=True, allow_signed=True)
    assert documents.open_document(sig).fields['title'] == 'Modified Signed'


def test_mixed_format_batch_and_rename_preserve_extensions(tmp_path):
    ep = make_epub(tmp_path / 'one.epub', EPUB3)
    pf = make_pdf(tmp_path / 'two.pdf', title='Two Book', author='Clara Author')
    b_ep = documents.open_document(ep)
    b_pf = documents.open_document(pf)
    b_ep.fields['title'] = 'One Book'
    b_ep.fields['authors'] = ['Clara Author']

    # Batch rule on EPUB-only field (author_sort) + shared field (publisher)
    rules = [
        {'field': 'author_sort', 'op': 'gen_sort', 'a': 'Lastname, Firstname', 'b': ''},
        {'field': 'publisher', 'op': 'set', 'a': 'Shared Press', 'b': ''},
    ]
    prev = batch.preview([b_ep, b_pf], rules)
    ep_ch, ep_notes = prev[0][1], prev[0][2]
    pf_ch, pf_notes = prev[1][1], prev[1][2]
    assert 'author_sort' in ep_ch and 'publisher' in ep_ch
    assert 'author_sort' not in pf_ch and 'publisher' in pf_ch
    assert any('Unsupported for PDF' in n for n in pf_notes)

    batch.apply([b_ep, b_pf], rules)
    assert b_ep.fields['author_sort'] == 'Author, Clara'
    assert b_pf.fields['author_sort'] == ''
    assert b_pf.fields['publisher'] == 'Shared Press'

    # Rename must preserve .epub and .pdf extensions
    plans = renamer.preview_renames([b_ep, b_pf], '{author} - {title}')
    assert plans[0].new_path.name == 'Clara Author - One Book.epub'
    assert plans[1].new_path.name == 'Clara Author - Two Book.pdf'
    ren, skip, fail = renamer.execute_renames(plans)
    assert len(ren) == 2 and not skip and not fail
    assert (tmp_path / 'Clara Author - One Book.epub').exists()
    assert (tmp_path / 'Clara Author - Two Book.pdf').exists()


# ---- 7. Sash Math & Frozen Resource Path Unit Tests
def test_sash_position_defaults_recovery_and_scaling():
    for width in (1024, 1280, 1366, 1920, 2560):
        for scale in (1.0, 1.25, 1.5, 2.0):
            # Default when saved_sash is 0, negative, too small, or excessively large
            for bad_sash in (0, -50, 20, width - 50, 9999, None):
                pos = gui.compute_sash_position(width, saved_sash=bad_sash, dpi_scale=scale)
                assert 220 <= pos <= int(width * 0.50), f'w={width} scale={scale} bad={bad_sash} -> {pos}'
    # Valid saved sash is respected
    assert gui.compute_sash_position(1200, saved_sash=420, dpi_scale=1.0) == 420
    # Valid saved sash larger than current smaller window is safely clamped
    clamped = gui.compute_sash_position(800, saved_sash=620, dpi_scale=1.0)
    assert 220 <= clamped <= 440


def test_frozen_resource_base_dir(tmp_path, monkeypatch):
    import epub_metadata
    meipass = tmp_path / '_internal'
    meipass.mkdir()
    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    monkeypatch.setattr(sys, '_MEIPASS', str(meipass), raising=False)
    assert epub_metadata.resource_base_dir() == meipass.resolve()


def test_windows_ico_uses_bmp_dib_frames():
    """Windows ICO frames must use BMP/DIB headers (not PNG-only) so Tk 8.6 iconbitmap() renders on taskbar."""
    import struct
    ico = Path(__file__).resolve().parent.parent / 'assets' / 'app_icon.ico'
    assert ico.exists()
    raw = ico.read_bytes()
    reserved, typ, count = struct.unpack_from('<HHH', raw, 0)
    assert (reserved, typ) == (0, 1) and count >= 7
    sizes = set()
    for i in range(count):
        w, h, _cc, _res, _pl, bpp, sz, off = struct.unpack_from('<BBBBHHII', raw, 6 + i * 16)
        sizes.add((w or 256, h or 256))
        hdr = raw[off:off + 4]
        assert hdr == b'\x28\x00\x00\x00', f'ICO frame {w or 256}x{h or 256} is not BMP/DIB: {hdr!r}'
    assert {(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)}.issubset(sizes)


# ---- 8. Runtime GUI Regression Test: Layout Sash, Dark Dialogs, Progress, Icons & Diagnostics
def test_gui_multiformat_layout_progress_and_diagnostics(tmp_path, monkeypatch):
    import time
    from tkinter import messagebox
    configure_paths(config_dir_override=tmp_path / 'gui_cfg')
    monkeypatch.setattr(messagebox, 'showinfo', lambda *a, **k: None)
    monkeypatch.setattr(messagebox, 'showwarning', lambda *a, **k: None)

    ep = make_epub(tmp_path / 'smoke.epub', EPUB3, cover=make_img(40, 50, 'PNG'))
    ep2 = make_epub(tmp_path / 'smoke2.epub', EPUB3, cover=make_img(40, 50, 'PNG'))
    pf = make_pdf(tmp_path / 'smoke.pdf', title='PDF Smoke', author='Sam Writer')
    bad = tmp_path / 'corrupt.epub'
    bad.write_bytes(b'not a zip')

    assert 'tkinterdnd2' not in sys.modules
    app = gui.App(skip_wizard=True)
    try:
        app.geometry('1200x760+40+40')
        app.update()
        app._restore_layout_prefs()
        app.update_idletasks()

        # 0. Startup book-list sash must NEVER collapse on clean config (pane_sash=0)
        sash = app.pw.sashpos(0)
        assert sash >= 220, f'Book-list panel collapsed on clean startup: sash={sash}'

        # Invalid saved sash positions (too small / too large) recover cleanly
        for bad_val in (0, 15, 9999):
            app._user_moved_sash = False
            app.settings['pane_sash'] = bad_val
            app._restore_layout_prefs()
            app.update_idletasks()
            assert app.pw.sashpos(0) >= 220

        # View -> Reset Layout restores usable default sash & column widths
        app.reset_layout()
        app.update_idletasks()
        assert app.pw.sashpos(0) >= 220
        assert app.tree.column('fmt', 'width') == 46

        # 0b. Clean empty-state overlay (no drag-and-drop wording) & Windows native HICON handles
        assert 'Add Files' in app.empty_lbl.cget('text') and 'Add Folder' in app.empty_lbl.cget('text')
        assert 'drag' not in app.empty_lbl.cget('text').lower()
        if sys.platform == 'win32':
            assert app._win_hicon_sm is not None and app._win_hicon_lg is not None
            assert app.menubar_frame is not None
            assert [b.cget('text') for b in app._menu_buttons] == ['File', 'Edit', 'Metadata', 'Document', 'Batch', 'View', 'Help']

        # 0c. Dark-mode Toplevel backgrounds, themed menu bar & live theme updates across newly opened dialogs
        app.settings['theme'] = 'dark'
        app.apply_theme()
        app.update_idletasks()
        assert str(app.cget('background')).lower() == gui.THEMES['dark']['bg'].lower()
        assert all(str(m.cget('background')).lower() == gui.THEMES['dark']['field_bg'].lower() for m in app._menu_widgets)

        app.setup_wizard_dialog()
        app.update_idletasks()
        wiz = app._open_dialogs[-1]
        assert str(wiz.cget('background')).lower() == gui.THEMES['dark']['bg'].lower()
        # Switching Light <-> Dark updates already-open dialogs too
        app.settings['theme'] = 'light'
        app.apply_theme()
        app.update_idletasks()
        assert str(wiz.cget('background')).lower() == gui.THEMES['light']['bg'].lower()
        app.settings['theme'] = 'dark'
        app.apply_theme()
        app.update_idletasks()
        assert str(wiz.cget('background')).lower() == gui.THEMES['dark']['bg'].lower()
        wiz.destroy()

        # Verify About & Diagnostics dialogs created in dark mode also inherit dark background
        dialogs.open_about(app)
        dialogs.open_diagnostics(app)
        app.update_idletasks()
        for dlg in list(app._open_dialogs):
            assert str(dlg.cget('background')).lower() == gui.THEMES['dark']['bg'].lower()
            dlg.destroy()

        app.withdraw()
        app.update_idletasks()

        # 1. Determinate & indeterminate progress bar + busy lock + light/dark themes
        app.start_progress('Scanning folder…', total=0, cancellable=True, lock_ops=True)
        assert app._op_busy is True
        assert app._op_indeterminate is True
        assert app.status_var.get() == 'Scanning folder…'
        save_btns = [b for b in app.toolbar.buttons if b.cget('text') == 'Save All']
        assert save_btns and str(save_btns[0].cget('state')) == 'disabled'

        app.update_progress(37, total=100, label='Loading books…')
        assert app._op_indeterminate is False
        assert app.status_var.get() == 'Loading books… 37 of 100 (37%)'

        app.settings['theme'] = 'dark'
        app.apply_theme()
        app.settings['theme'] = 'light'
        app.apply_theme()

        app.finish_progress('Ready')
        assert app._op_busy is False
        assert str(save_btns[0].cget('state')) == 'normal'
        assert not app.progress_bar.winfo_ismapped()

        # 2. Load EPUB and PDF files directly via load_paths (Add Files / CLI path)
        app.load_paths([ep, pf])
        app.update_idletasks()
        assert len(app.books) == 2

        # 3. Filter PDF only & verify PDF disabled cover controls
        app.book_filter.set('PDF only')
        app.apply_book_filter()
        assert len(app.tree.get_children()) == 1
        pdf_iid = app.tree.get_children()[0]
        app.tree.selection_set(pdf_iid)
        app.on_select()
        app.update_idletasks()
        assert app.cur.format_id == 'pdf'
        assert str(app.replace_cov_btn.cget('state')) == 'disabled'
        assert str(app.find_cov_btn.cget('state')) == 'disabled'
        app.book_filter.set('All books')
        app.apply_book_filter()

        # 4. Incremental async loading of additional EPUB + 1 corrupt file
        app.load_paths([ep2, bad], async_load=True)
        deadline = time.time() + 10.0
        while app._op_busy and time.time() < deadline:
            app._drain_queue()
            app.update_idletasks()
            time.sleep(0.02)
        app._drain_queue()
        app.update_idletasks()
        assert app._op_busy is False
        assert len(app.books) == 3
        assert '1 failed' in app.status_var.get()

        # 5. Safe cancellation between books during save_books (never interrupts an active atomic save)
        epubs_loaded = [b for b in app.books.values() if b.format_id == 'epub']
        assert len(epubs_loaded) == 2
        epubs_loaded[0].fields['publisher'] = 'Saved First'
        epubs_loaded[1].fields['publisher'] = 'Should Skip On Cancel'
        orig_save = epubs_loaded[0].save

        def save_then_cancel(*args, **kwargs):
            res = orig_save(*args, **kwargs)
            app.cancel_active_operation()
            return res

        epubs_loaded[0].save = save_then_cancel
        app.save_books(epubs_loaded)
        assert app._op_busy is False
        assert not app.progress_bar.winfo_ismapped()
        assert epubs_loaded[0].dirty is False
        assert epubs_loaded[1].dirty is True  # cleanly skipped before write; unsaved edit preserved
        assert documents.open_document(epubs_loaded[0].path).fields['publisher'] == 'Saved First'

        # 6. Diagnostics report must never include personal book titles, credentials, or tkinterdnd2
        diag = dialogs.build_diagnostic_report(app)
        assert app_info.APP_VERSION in diag
        assert 'PDF Smoke' not in diag
        assert 'tkinterdnd2' not in diag.lower()
        assert 'drag-and-drop' not in diag.lower()
        assert 'Session cache (RAM)' in diag

        # 7. Actual GUI Content Cleanup workflow (nested <div><p><a><i>Example.com</i></a></p></div> + error reporting)
        nested_ep = tmp_path / 'nested_promo.epub'
        make_cleanup_epub(nested_ep)
        # Inject the exact nested div/p/a/i bare-domain pattern + prefixed XHTML namespace into a chapter
        with zipfile.ZipFile(nested_ep, 'r') as zr:
            items_map = {n: zr.read(n) for n in zr.namelist()}
        ch1_txt = items_map['OEBPS/ch1.xhtml'].decode('utf-8').replace(
            '</body>',
            '<div style="float: none; margin: 10px 0px 10px 0px; text-align: center;">'
            '<p><a href="https://promo-site.example"><i>Promo-Site.Example</i></a></p></div></body>',
        )
        items_map['OEBPS/ch1.xhtml'] = ch1_txt.encode('utf-8')
        with zipfile.ZipFile(nested_ep, 'w') as zw:
            zw.writestr('mimetype', items_map['mimetype'], compress_type=zipfile.ZIP_STORED)
            for k, v in items_map.items():
                if k != 'mimetype':
                    zw.writestr(k, v)

        broken_ep = make_epub(tmp_path / 'will_break.epub', EPUB3)
        app.load_paths([nested_ep, broken_ep])
        app.update_idletasks()
        # Corrupt broken_ep on disk AFTER loading so Content Cleanup hits a real scan error on 1 of 2 books
        broken_ep.write_bytes(b'corrupted-after-load')
        monkeypatch.setattr(messagebox, 'askyesno', lambda *a, **k: True)
        dialogs.open_content_cleanup(app)
        cc_dlg = app._open_dialogs[-1]
        h = cc_dlg._cleanup_hooks
        h['scope'].set('all')
        h['dom_var'].set('https://promo-site.example/downloads')
        h['do_scan']()
        assert len(h['scan_state']['items']) >= 5
        assert len(h['scan_state']['errors']) == 1
        assert 'will_break.epub' in h['scan_state']['errors'][0]
        assert str(h['err_btn'].cget('state')) == 'normal'
        assert 'failed' in h['status_lbl'].cget('text').lower()
        assert not app.progress_bar.winfo_ismapped()
        # Verify bare-domain nested <i>Promo-Site.Example</i> finding is marked (removed)
        assert any('Promo-Site.Example' in f.before and f.after == '(removed)' for _, _, f in h['scan_state']['items'])
        # Apply cleanup to unaffected book and verify reopened book has 0 remaining findings & backup created
        h['do_apply']()
        assert len(content_cleanup.scan_epub_content(documents.open_document(nested_ep), 'promo-site.example')) == 0
        assert len(list_backups(nested_ep)) == 1
        assert validate_epub(nested_ep)['ok']
    finally:
        import gc
        app.closing.set()
        app.destroy()
        del app
        gc.collect()


# ---- 8. Rich PDF Structural Preservation (Pages, Bookmarks, Links, Annotations, Forms, Attachments, XMP)
def test_pdf_preserves_pages_bookmarks_links_annotations_forms_attachments_and_xmp(tmp_path):
    from pypdf.annotations import Link, Text
    from pypdf.generic import DecodedStreamObject, FloatObject, TextStringObject

    p = tmp_path / 'rich.pdf'
    w = PdfWriter()
    # Two pages with real text content streams
    for idx, label in enumerate(('Page One Content', 'Page Two Content')):
        pg = w.add_blank_page(width=400, height=600)
        font_dict = DictionaryObject({
            NameObject('/Type'): NameObject('/Font'),
            NameObject('/Subtype'): NameObject('/Type1'),
            NameObject('/BaseFont'): NameObject('/Helvetica'),
        })
        pg[NameObject('/Resources')] = DictionaryObject({
            NameObject('/Font'): DictionaryObject({NameObject('/F1'): w._add_object(font_dict)}),
        })
        stream = DecodedStreamObject()
        stream.set_data(f'BT /F1 12 Tf 40 500 Td ({label}) Tj ET'.encode('ascii'))
        pg[NameObject('/Contents')] = w._add_object(stream)

    # Bookmarks / outline
    w.add_outline_item(title='Chapter 1', page_number=0)
    w.add_outline_item(title='Chapter 2', page_number=1)

    # Hyperlink annotation + Text/sticky-note annotation on page 0
    w.add_annotation(0, Link(rect=(40, 440, 200, 460), url='https://example.org/ref'))
    w.add_annotation(0, Text(rect=(40, 400, 60, 420), text='Reviewer margin note'))

    # AcroForm text field
    field = DictionaryObject({
        NameObject('/FT'): NameObject('/Tx'),
        NameObject('/T'): TextStringObject('reader_note'),
        NameObject('/V'): TextStringObject('Original form value'),
        NameObject('/Subtype'): NameObject('/Widget'),
        NameObject('/Rect'): ArrayObject([FloatObject(40), FloatObject(350), FloatObject(200), FloatObject(370)]),
    })
    f_ref = w._add_object(field)
    w.pages[0][NameObject('/Annots')].append(f_ref)
    w._root_object[NameObject('/AcroForm')] = DictionaryObject({NameObject('/Fields'): ArrayObject([f_ref])})

    # Embedded attachment
    w.add_attachment('notes.txt', b'Attached payload 123')

    # Unrelated Document Info + unknown XMP namespace
    w.add_metadata({
        '/Title': 'Rich PDF Original',
        '/Author': 'Elena Archivist',
        '/Creator': 'CustomCreatorApp',
        '/Producer': 'CustomProducerEngine',
        '/CustomKey': 'PreserveThisInfoValue',
    })
    custom_xmp = (
        '<x:xmpmeta xmlns:x="adobe:ns:meta/">'
        '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" '
        'xmlns:custom="http://example.org/custom/1.0/">'
        '<rdf:Description rdf:about="">'
        '<custom:KeepMe>KeepCustomXMPValue</custom:KeepMe>'
        '</rdf:Description></rdf:RDF></x:xmpmeta>'
    )
    from pypdf.generic import StreamObject
    st = StreamObject()
    st[NameObject('/Type')] = NameObject('/Metadata')
    st[NameObject('/Subtype')] = NameObject('/XML')
    st._data = custom_xmp.encode('utf-8')
    w._root_object[NameObject('/Metadata')] = w._add_object(st)
    with open(p, 'wb') as f:
        w.write(f)

    # Edit metadata via PdfBook & save with backup
    doc = documents.open_document(p)
    doc.fields['title'] = 'Rich PDF Updated'
    doc.fields['tags'] = ['Reference', 'Archive']
    doc.fields['publisher'] = 'Archive Press'
    doc.fields['rights'] = 'CC-BY-4.0'
    doc.save(backup=True)

    # Verify backup created & valid
    baks = list_backups(p)
    assert len(baks) == 1
    assert documents.validate_document(p)['ok']

    # Verify ALL rich PDF structures preserved intact
    r = PdfReader(str(p))
    assert len(r.pages) == 2
    assert 'Page One Content' in (r.pages[0].extract_text() or '')
    assert 'Page Two Content' in (r.pages[1].extract_text() or '')
    outline_titles = [item.title for item in r.outline]
    assert outline_titles == ['Chapter 1', 'Chapter 2']

    annots = [a.get_object() for a in r.pages[0]['/Annots']]
    uris = [str(a['/A']['/URI']) for a in annots if a.get('/Subtype') == '/Link' and '/A' in a]
    texts = [str(a.get('/Contents', '')) for a in annots if a.get('/Subtype') == '/Text']
    assert 'https://example.org/ref' in uris
    assert 'Reviewer margin note' in texts

    fields = r.get_fields() or {}
    assert 'reader_note' in fields
    assert fields['reader_note'].get('/V') == 'Original form value'

    assert 'notes.txt' in r.attachments
    assert r.attachments['notes.txt'][0] == b'Attached payload 123'

    assert r.metadata.get('/Title') == 'Rich PDF Updated'
    assert r.metadata.get('/Creator') == 'CustomCreatorApp'
    assert r.metadata.get('/CustomKey') == 'PreserveThisInfoValue'

    xmp_out = r.trailer['/Root']['/Metadata'].get_data().decode('utf-8')
    assert 'KeepCustomXMPValue' in xmp_out
    assert 'Rich PDF Updated' in xmp_out

    # Verify backup restoration restores original PDF title atomically
    pre = restore_backup(p, baks[0]['path'], validator=documents.validate_document)
    assert pre is not None and pre.exists()
    assert documents.open_document(p).fields['title'] == 'Rich PDF Original'


def test_pdf_xmp_alternative_prefix_standalone_rdf_and_corrupt_xmp_guard(tmp_path):
    """Regression: XMP using alternative prefixes (meta:xmpmeta) or standalone RDF preserves custom metadata;
    corrupt XMP is never silently discarded."""
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import NameObject, StreamObject

    def _write_pdf_with_xmp(path, xmp_bytes):
        w = PdfWriter()
        w.add_blank_page(300, 400)
        w.add_metadata({'/Title': 'Orig'})
        st = StreamObject()
        st[NameObject('/Type')] = NameObject('/Metadata')
        st[NameObject('/Subtype')] = NameObject('/XML')
        st._data = xmp_bytes
        w._root_object[NameObject('/Metadata')] = w._add_object(st)
        with open(path, 'wb') as f:
            w.write(f)

    # 1. Alternative prefix meta:xmpmeta + custom attribute + second rdf:Description
    alt_xmp = (
        b'<?xpacket begin="\xef\xbb\xbf" id="W5M0MpCehiHzreSzNTczkc9d"?>'
        b'<meta:xmpmeta xmlns:meta="adobe:ns:meta/">'
        b'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" '
        b'xmlns:ext="http://example.org/ext/1.0/">'
        b'<rdf:Description rdf:about="" ext:CustomAttr="KeepAttr">'
        b'<ext:CustomTag>KeepMetaPrefixValue</ext:CustomTag>'
        b'</rdf:Description>'
        b'<rdf:Description rdf:about="urn:second"><ext:Second>KeepSecondDesc</ext:Second></rdf:Description>'
        b'</rdf:RDF></meta:xmpmeta>'
        b'<?xpacket end="w"?>'
    )
    p1 = tmp_path / 'alt_prefix.pdf'
    _write_pdf_with_xmp(p1, alt_xmp)
    doc1 = documents.open_document(p1)
    doc1.fields['title'] = 'Updated Alt Prefix'
    doc1.save(backup=False)
    xmp_out1 = PdfReader(str(p1)).trailer['/Root']['/Metadata'].get_data().decode('utf-8')
    assert 'KeepMetaPrefixValue' in xmp_out1
    assert 'KeepAttr' in xmp_out1
    assert 'KeepSecondDesc' in xmp_out1
    assert 'Updated Alt Prefix' in xmp_out1

    # 2. Standalone RDF packet (no xmpmeta wrapper) with non-standard RDF prefix
    rdf_only = (
        b'<r:RDF xmlns:r="http://www.w3.org/1999/02/22-rdf-syntax-ns#" xmlns:ext="http://example.org/ext/1.0/">'
        b'<r:Description r:about=""><ext:Solo>KeepStandaloneRDF</ext:Solo></r:Description>'
        b'</r:RDF>'
    )
    p2 = tmp_path / 'standalone_rdf.pdf'
    _write_pdf_with_xmp(p2, rdf_only)
    doc2 = documents.open_document(p2)
    doc2.fields['title'] = 'Updated Standalone'
    doc2.save(backup=False)
    xmp_out2 = PdfReader(str(p2)).trailer['/Root']['/Metadata'].get_data().decode('utf-8')
    assert 'KeepStandaloneRDF' in xmp_out2
    assert 'Updated Standalone' in xmp_out2

    # 3. Malformed existing XMP must fail safely instead of silently discarding custom XMP
    p3 = tmp_path / 'corrupt_xmp.pdf'
    _write_pdf_with_xmp(p3, b'<broken-xmp><unclosed')
    orig_bytes = p3.read_bytes()
    doc3 = documents.open_document(p3)
    doc3.fields['title'] = 'Should Fail Safely'
    with pytest.raises(EpubError, match='XMP'):
        doc3.save(backup=False)
    assert p3.read_bytes() == orig_bytes


def test_pdf_clear_date_and_preserve_untouched_date(tmp_path):
    """Regression: clearing a PDF date removes /CreationDate and XMP CreateDate; untouched dates stay intact."""
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import NameObject, StreamObject

    p = tmp_path / 'dated.pdf'
    w = PdfWriter()
    w.add_blank_page(300, 400)
    w.add_metadata({'/Title': 'Dated Book', '/CreationDate': "D:20200101123456+02'00'"})
    xmp = (
        b'<x:xmpmeta xmlns:x="adobe:ns:meta/">'
        b'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" '
        b'xmlns:xmp="http://ns.adobe.com/xap/1.0/">'
        b'<rdf:Description rdf:about=""><xmp:CreateDate>2020-01-01</xmp:CreateDate></rdf:Description>'
        b'</rdf:RDF></x:xmpmeta>'
    )
    st = StreamObject()
    st[NameObject('/Type')] = NameObject('/Metadata')
    st[NameObject('/Subtype')] = NameObject('/XML')
    st._data = xmp
    w._root_object[NameObject('/Metadata')] = w._add_object(st)
    with open(p, 'wb') as f:
        w.write(f)

    # 1. Edit title only -> original raw /CreationDate and XMP CreateDate must be preserved
    doc = documents.open_document(p)
    assert doc.fields['date'] == '2020-01-01'
    doc.fields['title'] = 'Dated Book Edited'
    doc.save(backup=False)
    r1 = PdfReader(str(p))
    assert r1.metadata.get('/CreationDate') == "D:20200101123456+02'00'"
    assert documents.open_document(p).fields['date'] == '2020-01-01'

    # 2. Explicitly clear date -> both /CreationDate and XMP CreateDate must be removed
    doc2 = documents.open_document(p)
    doc2.fields['date'] = ''
    doc2.save(backup=False)
    r2 = PdfReader(str(p))
    assert '/CreationDate' not in (r2.metadata or {})
    xmp_after = r2.trailer['/Root']['/Metadata'].get_data().decode('utf-8')
    assert '2020-01-01' not in xmp_after
    assert 'CreateDate' not in xmp_after
    assert documents.open_document(p).fields['date'] == ''
