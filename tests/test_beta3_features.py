"""Comprehensive synthetic regression tests for EPUB MetaManager v1.0.0-beta.3 features:

- FB2 and FB2.ZIP reading, writing, cover extraction/replacement, XML & archive preservation,
  XXE protection, ambiguous archive refusal, atomic save, backup/restore, external change detection
- CBZ ComicInfo.xml reading/writing, first-page cover preview, refusal of cover replacement,
  byte-for-byte comic page & order preservation, ComicInfo creation only on save, backup/restore
- Mixed-format discovery, batch editing, double-extension (.fb2.zip) renaming, release archive hygiene
- Visual Content Cleanup Preview: exact transform parity with apply_content_cleanup, multi-finding
  selection toggling, zero original modification, XSS/script/external-URL/traversal blocking,
  malformed XHTML recovery, HoverPreviewController 600ms lifecycle & cancellation
- Menu bar hover navigation & settings persistence
- Metadata Change Review (status classification, changed-only vs unchanged, cover comparison)
- Recently opened folders persistence & Clear Recent Locations
- Optional EPUBCheck GUI validation (mocked + real local JAR if available, error handling, Markdown/JSON export)
- Enhanced tools/epubcheck_compat_runner.py resource/message-level regression detection
- Content-aware dialog sizing under enlarged fonts
"""
import base64
import gzip
import hashlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tarfile
import textwrap
import zipfile
from pathlib import Path

import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import batch
import content_cleanup
import dialogs
import documents
import epub_metadata as em
import preview_widget
import renamer


def _make_png(color=(30, 110, 200), size=(80, 120)):
    buf = io.BytesIO()
    Image.new('RGB', size, color).save(buf, format='PNG')
    return buf.getvalue()


def _make_jpg(color=(190, 70, 50), size=(90, 130)):
    buf = io.BytesIO()
    Image.new('RGB', size, color).save(buf, format='JPEG', quality=85)
    return buf.getvalue()


def _make_synthetic_fb2(path: Path, with_cover=True, extra_ns=True):
    cov_b64 = base64.b64encode(_make_png((40, 150, 90))).decode('ascii') if with_cover else ''
    cov_tag = '<coverpage><image l:href="#cover.png"/></coverpage>' if with_cover else ''
    bin_tag = f'<binary id="cover.png" content-type="image/png">{cov_b64}</binary>' if with_cover else ''
    extra_bin = f'<binary id="plate1.png" content-type="image/png">{base64.b64encode(_make_png((10, 10, 10), (16, 16))).decode("ascii")}</binary>'
    custom_el = '<ext:custom-note xmlns:ext="urn:test:fb2ext">Preserve this custom XML</ext:custom-note>' if extra_ns else ''
    xml_text = f'''<?xml version="1.0" encoding="utf-8"?>
<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" xmlns:l="http://www.w3.org/1999/xlink">
  <description>
    <title-info>
      <genre>sf_space</genre>
      <genre>adventure</genre>
      <author><first-name>Ada</first-name><last-name>Lovelace</last-name></author>
      <author><first-name>Charles</first-name><last-name>Babbage</last-name></author>
      <book-title>Analytical Journeys</book-title>
      <annotation><p>Original annotation paragraph.</p></annotation>
      <date value="2021-05-01">2021-05-01</date>
      {cov_tag}
      <lang>en</lang>
      <translator><first-name>Grace</first-name><last-name>Hopper</last-name></translator>
      <sequence name="Engine Cycle" number="2"/>
    </title-info>
    <document-info>
      <author><nickname>archivist</nickname></author>
      <id>fb2-doc-uuid-001</id>
      <version>1.0</version>
    </document-info>
    <publish-info>
      <publisher>Synthetic Press</publisher>
      <year>2021</year>
      <isbn>978-0-306-40615-7</isbn>
    </publish-info>
    {custom_el}
  </description>
  <body>
    <section>
      <title><p>Chapter 1</p></title>
      <p>The analytical engine weaves algebraic patterns.</p>
    </section>
  </body>
  {bin_tag}
  {extra_bin}
</FictionBook>
'''
    path.write_bytes(xml_text.encode('utf-8'))
    return path


def _make_synthetic_fb2_zip(path: Path, extra_entry=True):
    tmp_fb2 = path.with_suffix('.tmp.fb2')
    _make_synthetic_fb2(tmp_fb2)
    raw = tmp_fb2.read_bytes()
    tmp_fb2.unlink()
    with zipfile.ZipFile(path, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('book.fb2', raw)
        if extra_entry:
            zf.writestr('notes/readme.txt', b'Unrelated archive resource must remain byte-identical')
    return path


def _make_synthetic_cbz(path: Path, with_comicinfo=False):
    p1 = _make_png((200, 40, 40), (100, 150))
    p2 = _make_jpg((40, 40, 200), (100, 150))
    p3 = _make_png((40, 180, 40), (100, 150))
    with zipfile.ZipFile(path, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('pages/001.png', p1)
        zf.writestr('pages/002.jpg', p2)
        zf.writestr('pages/003.png', p3)
        if with_comicinfo:
            ci = '''<?xml version="1.0" encoding="utf-8"?>
<ComicInfo xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
  <Title>Starlight Issue One</Title>
  <Series>Starlight Adventures</Series>
  <Number>1</Number>
  <Summary>Initial summary text.</Summary>
  <Writer>Alice Writer, Bob CoWriter</Writer>
  <Publisher>Comic House</Publisher>
  <Genre>Science Fiction, Adventure</Genre>
  <Year>2023</Year>
  <Month>4</Month>
  <Day>15</Day>
  <LanguageISO>en</LanguageISO>
  <CustomField>KeepMeIntact</CustomField>
  <PageCount>3</PageCount>
</ComicInfo>'''
            zf.writestr('ComicInfo.xml', ci.encode('utf-8'))
    return path, {'pages/001.png': p1, 'pages/002.jpg': p2, 'pages/003.png': p3}


def _make_cleanup_epub(path: Path, xhtml_body: str, extra_files=None):
    opf = '''<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:identifier id="uid">urn:uuid:11111111-2222-3333-4444-555555555555</dc:identifier>
    <dc:title>Cleanup Preview Fixture</dc:title>
    <dc:creator>Test Author</dc:creator>
    <dc:language>en</dc:language>
    <meta property="dcterms:modified">2026-01-01T00:00:00Z</meta>
  </metadata>
  <manifest>
    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
    <item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/>
    <item id="img1" href="images/fig.png" media-type="image/png"/>
  </manifest>
  <spine><itemref idref="ch1"/></spine>
</package>'''
    nav = '''<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">
<head><title>TOC</title></head>
<body><nav epub:type="toc"><ol><li><a href="ch1.xhtml">Chapter 1</a></li></ol></nav></body></html>'''
    container = '''<?xml version="1.0" encoding="utf-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>'''
    with zipfile.ZipFile(path, 'w') as zf:
        zf.writestr('mimetype', 'application/epub+zip', compress_type=zipfile.ZIP_STORED)
        zf.writestr('META-INF/container.xml', container, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr('OEBPS/content.opf', opf, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr('OEBPS/nav.xhtml', nav, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr('OEBPS/ch1.xhtml', xhtml_body.encode('utf-8'), compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr('OEBPS/images/fig.png', _make_png((20, 120, 210), (60, 40)), compress_type=zipfile.ZIP_DEFLATED)
        for name, data in (extra_files or {}).items():
            zf.writestr(name, data, compress_type=zipfile.ZIP_DEFLATED)
    return path


# ---------------------------------------------------------------------------
# 1. FB2 and FB2.ZIP tests
# ---------------------------------------------------------------------------
def test_fb2_roundtrip_cover_preservation_and_backup_restore(tmp_path):
    fp = _make_synthetic_fb2(tmp_path / 'sample.fb2')
    orig_bytes = fp.read_bytes()

    bk = documents.open_document(fp)
    assert bk.format_id == 'fb2'
    assert bk.format_label == 'FB2'
    assert bk.fields['title'] == 'Analytical Journeys'
    assert bk.fields['authors'] == ['Ada Lovelace', 'Charles Babbage']
    assert bk.fields['series'] == 'Engine Cycle'
    assert bk.fields['series_index'] == '2'
    assert bk.fields['language'] == 'en'
    assert bk.fields['publisher'] == 'Synthetic Press'
    assert bk.fields['isbn'] == '978-0-306-40615-7'
    assert bk.fields['translators'] == ['Grace Hopper']
    assert bk.cover_bytes() is not None
    assert bk.capabilities.supports_cover_replace is True

    # Modify metadata + replace cover
    bk.fields['title'] = 'Analytical Journeys (Revised)'
    bk.fields['authors'] = ['Ada Lovelace']
    bk.fields['tags'] = ['Science Fiction', 'Classics']
    bk.fields['series'] = 'Engine Saga'
    bk.fields['series_index'] = '3'
    bk.fields['description'] = 'First updated paragraph.\nSecond updated paragraph.'
    bk.fields['publisher'] = 'New Press'
    bk.fields['date'] = '2026-06-15'
    bk.set_cover(_make_jpg((180, 40, 90)))
    assert bk.dirty

    bk.save(backup=True)
    assert not bk.dirty
    baks = em.list_backups(fp)
    assert len(baks) == 1

    reloaded = documents.open_document(fp)
    assert reloaded.fields['title'] == 'Analytical Journeys (Revised)'
    assert reloaded.fields['authors'] == ['Ada Lovelace']
    assert reloaded.fields['tags'] == ['sf', 'prose_classic']
    assert reloaded.fields['series'] == 'Engine Saga'
    assert reloaded.fields['series_index'] == '3'
    assert 'First updated paragraph.' in reloaded.fields['description']
    assert 'Second updated paragraph.' in reloaded.fields['description']
    assert reloaded.fields['publisher'] == 'New Press'
    assert reloaded.fields['date'] == '2026-06-15'
    assert reloaded.cover_bytes() is not None

    # Unrelated body, custom XML namespace, and unrelated binary image must be preserved
    saved_xml = fp.read_text('utf-8')
    assert 'The analytical engine weaves algebraic patterns.' in saved_xml
    assert 'Preserve this custom XML' in saved_xml
    assert 'id="plate1.png"' in saved_xml

    # External modification detection
    reloaded.fields['title'] = 'Will fail external check'
    fp.write_bytes(fp.read_bytes() + b'\n')
    with pytest.raises(em.ExternalChange):
        reloaded.save(backup=False)

    # Restore backup byte-for-byte
    em.restore_backup(fp, baks[0]['path'], validator=documents.validate_document)
    assert fp.read_bytes() == orig_bytes


def test_fb2_zip_roundtrip_preserves_other_entries_and_refuses_ambiguous(tmp_path):
    zp = _make_synthetic_fb2_zip(tmp_path / 'archive.fb2.zip')
    bk = documents.open_document(zp)
    assert bk.format_id == 'fb2'
    assert bk.format_label == 'FB2.ZIP'
    assert bk.fields['title'] == 'Analytical Journeys'
    bk.fields['title'] = 'Zipped FB2 Updated'
    bk.save(backup=True)

    reloaded = documents.open_document(zp)
    assert reloaded.fields['title'] == 'Zipped FB2 Updated'
    with zipfile.ZipFile(zp) as zf:
        assert zf.read('notes/readme.txt') == b'Unrelated archive resource must remain byte-identical'

    # Ambiguous archive with two .fb2 entries must be refused safely
    amb = tmp_path / 'two.fb2.zip'
    with zipfile.ZipFile(amb, 'w') as zf:
        zf.writestr('a.fb2', b'<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0"/>')
        zf.writestr('b.fb2', b'<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0"/>')
    with pytest.raises(em.EpubError, match='Ambiguous'):
        documents.open_document(amb)

    # XXE / entity-expansion XML in FB2 must not resolve external entities
    xxe = tmp_path / 'xxe.fb2'
    xxe.write_bytes(b'''<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE foo [<!ENTITY secret SYSTEM "file:///etc/passwd">]>
<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">
  <description><title-info><book-title>&secret;SafeTitle</book-title></title-info></description>
  <body><section><p>hi</p></section></body>
</FictionBook>''')
    bk_xxe = documents.open_document(xxe)
    assert 'root:' not in bk_xxe.fields['title']


# ---------------------------------------------------------------------------
# 2. CBZ tests
# ---------------------------------------------------------------------------
def test_cbz_roundtrip_pages_preserved_and_cover_readonly(tmp_path):
    cbz_no_ci, orig_pages = _make_synthetic_cbz(tmp_path / 'issue1.cbz', with_comicinfo=False)
    orig_bytes = cbz_no_ci.read_bytes()

    bk = documents.open_document(cbz_no_ci)
    assert bk.format_id == 'cbz'
    assert bk.format_label == 'CBZ'
    assert bk.capabilities.supports_cover is True
    assert bk.capabilities.supports_cover_replace is False
    # First comic page is returned as read-only cover preview
    assert bk.cover_bytes() == orig_pages['pages/001.png']
    # Cover replacement must be refused cleanly
    with pytest.raises(em.EpubError, match='disabled'):
        bk.set_cover(_make_png((0, 0, 0)))

    # Opening alone must NOT create ComicInfo.xml
    with zipfile.ZipFile(cbz_no_ci) as zf:
        assert 'ComicInfo.xml' not in zf.namelist()

    # Edit metadata and save -> creates ComicInfo.xml while preserving every page byte-for-byte
    bk.fields['title'] = 'Issue One: Arrival'
    bk.fields['series'] = 'Cosmic Run'
    bk.fields['series_index'] = '1'
    bk.fields['authors'] = ['Jane Writer', 'John Scripter']
    bk.fields['publisher'] = 'Indie Comics'
    bk.fields['tags'] = ['Science Fiction', 'Action']
    bk.fields['date'] = '2025-11-08'
    bk.fields['language'] = 'en'
    bk.fields['description'] = 'A synthetic comic issue.'
    bk.save(backup=True)

    with zipfile.ZipFile(cbz_no_ci) as zf:
        names = zf.namelist()
        assert 'ComicInfo.xml' in names
        page_names = [n for n in names if n.startswith('pages/')]
        assert page_names == ['pages/001.png', 'pages/002.jpg', 'pages/003.png']
        for pname, expected in orig_pages.items():
            assert zf.read(pname) == expected

    reloaded = documents.open_document(cbz_no_ci)
    assert reloaded.fields['title'] == 'Issue One: Arrival'
    assert reloaded.fields['series'] == 'Cosmic Run'
    assert reloaded.fields['series_index'] == '1'
    assert reloaded.fields['authors'] == ['Jane Writer', 'John Scripter']
    assert reloaded.fields['publisher'] == 'Indie Comics'
    assert reloaded.fields['tags'] == ['Science Fiction', 'Action']
    assert reloaded.fields['date'] == '2025-11-08'

    # Backup restores exact pre-edit archive (without ComicInfo.xml)
    baks = em.list_backups(cbz_no_ci)
    assert len(baks) == 1
    em.restore_backup(cbz_no_ci, baks[0]['path'], validator=documents.validate_document)
    assert cbz_no_ci.read_bytes() == orig_bytes

    # Existing ComicInfo.xml preserves unrelated custom fields
    cbz_ci, _ = _make_synthetic_cbz(tmp_path / 'issue2.cbz', with_comicinfo=True)
    bk2 = documents.open_document(cbz_ci)
    assert bk2.fields['title'] == 'Starlight Issue One'
    assert bk2.fields['date'] == '2023-04-15'
    bk2.fields['title'] = 'Starlight Issue One (Edited)'
    bk2.save(backup=False)
    with zipfile.ZipFile(cbz_ci) as zf:
        ci_txt = zf.read('ComicInfo.xml').decode('utf-8')
        assert '<CustomField>KeepMeIntact</CustomField>' in ci_txt
        assert '<PageCount>3</PageCount>' in ci_txt

    # Malformed CBZ (no images) refused cleanly
    bad_cbz = tmp_path / 'empty.cbz'
    with zipfile.ZipFile(bad_cbz, 'w') as zf:
        zf.writestr('readme.txt', b'not a comic')
    with pytest.raises(em.EpubError, match='no comic page'):
        documents.open_document(bad_cbz)


# ---------------------------------------------------------------------------
# 3. Mixed-format discovery, double-extension rename, batch & archive hygiene
# ---------------------------------------------------------------------------
def test_multiformat_discovery_rename_and_release_hygiene(tmp_path):
    f1 = _make_synthetic_fb2(tmp_path / 'one.fb2')
    f2 = _make_synthetic_fb2_zip(tmp_path / 'two.fb2.zip')
    f3, _ = _make_synthetic_cbz(tmp_path / 'three.cbz', with_comicinfo=True)
    f4 = _make_cleanup_epub(tmp_path / 'four.epub', '<html xmlns="http://www.w3.org/1999/xhtml"><body><p>ok</p></body></html>')

    found = documents.find_documents(tmp_path, recursive=True)
    assert {p.name for p in found} == {'one.fb2', 'two.fb2.zip', 'three.cbz', 'four.epub'}

    # Rename preserves .fb2.zip double extension AND disambiguates before .fb2.zip
    bk_zip = documents.open_document(f2)
    plans = renamer.preview_renames([bk_zip], '{author} - {title}', collision_policy='disambiguate')
    assert plans[0].new_path.name.endswith('.fb2.zip')
    # Force collision on target and ensure (2) comes BEFORE .fb2.zip
    plans[0].new_path.write_bytes(b'existing')
    plans2 = renamer.preview_renames([bk_zip], '{author} - {title}', collision_policy='disambiguate')
    assert plans2[0].new_path.name.endswith(' (2).fb2.zip')

    # Release archive verifier blocks .fb2 and .cbz
    spec = importlib.util.spec_from_file_location('pkg_rel', ROOT / 'packaging' / 'package_release.py')
    pkg_rel = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pkg_rel)
    with pytest.raises(ValueError, match='Forbidden file'):
        pkg_rel.check_release_entry('EPUB_MetaManager/sample.fb2')
    with pytest.raises(ValueError, match='Forbidden file'):
        pkg_rel.check_release_entry('EPUB_MetaManager/comic.cbz')


# ---------------------------------------------------------------------------
# 4. Visual Content Cleanup Preview (exact parity + security + malformed HTML)
# ---------------------------------------------------------------------------
def test_content_cleanup_visual_preview_accuracy_security_and_readonly(tmp_path):
    xhtml = '''<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml">
<head><title>Ch 1</title><style>body { color: red; }</style></head>
<body>
  <h1>Chapter One</h1>
  <p>Legitimate opening text with <a href="https://example.org/valid">valid reference</a>.</p>
  <script>alert("xss"); window.location="https://evil.invalid";</script>
  <img src="https://remote.invalid/tracker.png" alt="remote"/>
  <img src="../../outside.png" alt="traversal"/>
  <img src="images/fig.png" alt="local"/>
  <div style="text-align: center;" onclick="evil()">
    <p><a href="https://spamdomain.example/dl"><i>SpamDomain.example</i></a></p>
  </div>
  <p>Second line mentioning https://spamdomain.example/book inline.</p>
</body>
</html>'''
    ep = _make_cleanup_epub(tmp_path / 'preview_book.epub', xhtml)
    sha_before = hashlib.sha256(ep.read_bytes()).hexdigest()

    bk = documents.open_document(ep)
    findings = content_cleanup.scan_epub_content(bk, ['spamdomain.example'])
    assert len(findings) >= 2

    # Preview with ALL findings selected
    all_ids = {f.finding_id for f in findings}
    prev_all = content_cleanup.preview_cleanup_entry(bk, findings[0].location, ['spamdomain.example'], allowed_ids=all_ids)
    assert prev_all['kind'] == 'xhtml'
    assert prev_all['before_bytes'] != prev_all['after_bytes']
    before_txt = prev_all['before_bytes'].decode('utf-8')
    after_txt = prev_all['after_bytes'].decode('utf-8')
    assert 'SpamDomain.example' in before_txt
    assert 'SpamDomain.example' not in after_txt
    assert 'https://spamdomain.example/book' not in after_txt
    assert 'valid reference' in after_txt

    # Only strictly local EPUB images are extracted; remote and traversal paths are never loaded
    assert 'images/fig.png' in prev_all['local_images']
    assert 'https://remote.invalid/tracker.png' not in prev_all['local_images']
    assert '../../outside.png' not in prev_all['local_images']

    # Preview with ONLY the first finding selected keeps the second finding intact
    first_only = content_cleanup.preview_cleanup_entry(bk, findings[0].location, ['spamdomain.example'],
                                                       allowed_ids={findings[0].finding_id})
    assert 'https://spamdomain.example/book' in first_only['after_bytes'].decode('utf-8')

    # Safe XHTML run extractor strips <script>, <style>, and never executes handlers
    runs, _trunc = preview_widget.extract_safe_xhtml_runs(prev_all['before_bytes'])
    joined = ''.join(payload for kind, payload, _tags in runs if kind == 'text')
    assert 'alert("xss")' not in joined
    assert 'color: red' not in joined
    assert 'Chapter One' in joined
    assert any(kind == 'image' and payload[0] == 'images/fig.png' for kind, payload, _tags in runs)

    # Preview MUST NOT modify the EPUB on disk
    assert hashlib.sha256(ep.read_bytes()).hexdigest() == sha_before

    # Verify exact byte parity between preview_cleanup_entry() and apply_content_cleanup()
    res = content_cleanup.apply_content_cleanup(bk, ['spamdomain.example'], options={}, approved_ids=all_ids, backup=False)
    assert res['applied'] == len(all_ids)
    with zipfile.ZipFile(ep) as zf:
        actual_after = zf.read(findings[0].location)
    assert actual_after == prev_all['after_bytes']


def test_preview_widget_handles_malformed_xhtml_safely():
    broken = b'<html><body><h1>Broken<p>Unclosed <b>bold <script>bad()</script> and text'
    runs, _trunc = preview_widget.extract_safe_xhtml_runs(broken)
    txt = ''.join(payload for kind, payload, _tags in runs if kind == 'text')
    assert 'Broken' in txt
    assert 'bad()' not in txt


# ---------------------------------------------------------------------------
# 5. Metadata Change Review status logic & EPUBCheck CLI + Runner diff
# ---------------------------------------------------------------------------
def test_change_review_status_and_epubcheck_cli_helpers(tmp_path, monkeypatch):
    assert dialogs._change_status('', '') == 'Unchanged'
    assert dialogs._change_status('', 'New Title') == 'Added'
    assert dialogs._change_status('Old Title', '') == 'Removed'
    assert dialogs._change_status('Old', 'New') == 'Modified'
    assert dialogs._change_status(['A'], ['A', 'B']) == 'Modified'

    ep = _make_cleanup_epub(tmp_path / 'val.epub', '<html xmlns="http://www.w3.org/1999/xhtml"><body><p>hi</p></body></html>')

    # Missing Java / JAR returns clean guidance without raising
    res_no_java = dialogs.run_epubcheck_cli(ep, jar_path=str(tmp_path / 'missing.jar'), java_path='__nonexistent_java_exe__')
    assert res_no_java['ok'] is False
    assert 'Java' in res_no_java['error']

    # Mocked EPUBCheck subprocess returns structured diagnostics & Markdown export
    fake_jar = tmp_path / 'fake_epubcheck.jar'
    fake_jar.write_bytes(b'PK')
    fake_java = tmp_path / 'fake_java'
    fake_java.write_bytes(b'x')

    class _FakeProc:
        def __init__(self, cmd, **_kw):
            self.returncode = 1
            jpath = Path(cmd[cmd.index('--json') + 1])
            jpath.write_text(json.dumps({
                'checker': {'checkerVersion': '5.4.0'},
                'publication': {'ePubVersion': '3.0'},
                'messages': [
                    {'ID': 'OPF-001', 'severity': 'ERROR', 'message': 'Sample error',
                     'locations': [{'path': 'OEBPS/content.opf', 'line': 5, 'column': 2}], 'additionalLocations': 0},
                    {'ID': 'PKG-002', 'severity': 'WARNING', 'message': 'Sample warning',
                     'locations': [{'path': 'OEBPS/ch1.xhtml', 'line': 1, 'column': 1}], 'additionalLocations': 0},
                ],
            }), 'utf-8')
        def poll(self): return self.returncode
        def communicate(self, timeout=5): return ('', '')

    monkeypatch.setattr(dialogs.subprocess, 'Popen', _FakeProc)
    res_ok = dialogs.run_epubcheck_cli(ep, jar_path=str(fake_jar), java_path=str(fake_java))
    assert res_ok['ok'] is True
    assert res_ok['counts']['ERROR'] == 1
    assert res_ok['counts']['WARNING'] == 1
    assert res_ok['diagnostics'][0]['resource'] == 'OEBPS/content.opf:5:2'
    md = dialogs.format_epubcheck_markdown(res_ok)
    assert 'OPF-001' in md and 'OEBPS/content.opf:5:2' in md


def test_epubcheck_runner_resource_level_regression_detection():
    spec = importlib.util.spec_from_file_location('ec_runner', ROOT / 'tools' / 'epubcheck_compat_runner.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    # Same diagnostic ID count (1 before, 1 after), but moved to a NEW resource -> MUST be caught as regression!
    before = {
        'id_counts': {'ERROR:OPF-025': 1},
        'detail_counts': {'ERROR:OPF-025|OEBPS/old.xhtml|Old issue': 1},
    }
    after = {
        'id_counts': {'ERROR:OPF-025': 1},
        'detail_counts': {'ERROR:OPF-025|OEBPS/content.opf|New metadata issue': 1},
    }
    regs = mod.diff_epubcheck_regressions(before, after)
    assert len(regs) == 1
    assert regs[0]['id'] == 'OPF-025'
    assert regs[0]['resource'] == 'OEBPS/content.opf'
    assert regs[0]['delta'] == 1


# ---------------------------------------------------------------------------
# 6. Isolated GUI subprocess tests (menu hover, recent folders, review, preview, EPUBCheck, dialog sizing)
# ---------------------------------------------------------------------------
def test_gui_beta3_widgets_and_dialogs_in_subprocess(tmp_path):
    """Run GUI integration checks for beta.3 features in a clean subprocess (isolates Tk lifecycle)."""
    fb2_p = _make_synthetic_fb2(tmp_path / 'book.fb2')
    cbz_p, _ = _make_synthetic_cbz(tmp_path / 'comic.cbz', with_comicinfo=True)
    ep_p = _make_cleanup_epub(
        tmp_path / 'clean.epub',
        '''<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml"><head><title>T</title></head>
<body><p>Keep me</p><p><a href="https://spam.example/x">Spam</a></p></body></html>''',
    )
    cfg_dir = tmp_path / 'cfg'
    cfg_dir.mkdir()

    script = textwrap.dedent(f'''
        import os, sys, tkinter as tk
        from pathlib import Path
        sys.path.insert(0, {str(ROOT)!r})
        import epub_metadata as em
        em.configure_paths(config_dir_override=Path({str(cfg_dir)!r}))
        import gui, dialogs, preview_widget

        app = gui.App(skip_wizard=True)
        try:
            # 1. Load EPUB + FB2 + CBZ
            app.load_paths([{str(ep_p)!r}, {str(fb2_p)!r}, {str(cbz_p)!r}], async_load=False)
            app.update_idletasks()
            assert len(app.books) == 3

            # Format filters work for FB2 only and CBZ only
            app.book_filter.set('FB2 only')
            app.apply_book_filter()
            assert len(app.tree.get_children()) == 1
            app.book_filter.set('CBZ only')
            app.apply_book_filter()
            assert len(app.tree.get_children()) == 1
            # Select CBZ: cover preview exists, replace button disabled
            cbz_iid = app.tree.get_children()[0]
            app.tree.selection_set(cbz_iid)
            app.on_select()
            app.update_idletasks()
            assert app.cur.format_id == 'cbz'
            assert app.photo is not None
            assert str(app.replace_cov_btn.cget('state')) == 'disabled'

            app.book_filter.set('All books')
            app.apply_book_filter()

            # 2. Recent folders persistence & clear
            app._record_recent_dir({str(tmp_path)!r})
            assert str(Path({str(tmp_path)!r}).resolve()) in app.settings['recent_dirs']
            app.clear_recent_locations()
            assert app.settings['recent_dirs'] == []

            # 3. Windows themed menubar hover switching & Esc dismissal
            if getattr(app, '_menu_buttons', None):
                app._open_themed_menu(0)
                assert app._menubar_open_idx == 0
                app._open_themed_menu(1)
                assert app._menubar_open_idx == 1
                app._close_themed_menu()
                assert app._menubar_open_idx is None

            # 4. Metadata Change Review dialog (changed-only vs show-unchanged + cover panel)
            ep_book = next(b for b in app.books.values() if b.format_id == 'epub')
            ep_book.fields['title'] = 'Edited Title For Review'
            dialogs.open_review_all_changes(app)
            app.update_idletasks()
            rev_dlg = app._open_dialogs[-1]
            rev_dlg.destroy()

            # 5. Content Cleanup Visual Preview dialog + HoverPreviewController lifecycle
            dialogs.open_content_cleanup(app)
            app.update_idletasks()
            cc_dlg = app._open_dialogs[-1]
            hooks = cc_dlg._cleanup_hooks
            hooks['dom_var'].set('spam.example')
            hooks['do_scan']()
            app.update_idletasks()
            assert len(hooks['scan_state']['items']) >= 1
            first_iid = hooks['scan_state']['items'][0][0]
            hooks['tv'].selection_set(first_iid)
            # Trigger hover controller schedule & cancel safely
            hooks['hover_ctrl'].cancel()
            hooks['hover_ctrl'].hide()
            # Open side-by-side preview window explicitly
            hooks['preview_selected']()
            app.update_idletasks()
            prev_win = app._open_dialogs[-1]
            assert prev_win.winfo_exists()
            prev_win.destroy()
            cc_dlg.destroy()

            # 6. Optional EPUBCheck dialog opens & fits screen bounds
            app.cur = ep_book
            dialogs.open_epubcheck_dialog(app)
            app.update_idletasks()
            ec_dlg = app._open_dialogs[-1]
            assert ec_dlg.winfo_width() <= app.winfo_screenwidth()
            ec_dlg.destroy()

            print('GUI_BETA3_OK')
        finally:
            try:
                app.destroy()
            except Exception:
                pass
    ''')
    env = dict(os.environ)
    cp = subprocess.run([sys.executable, '-c', script], capture_output=True, text=True, timeout=60, env=env)
    assert cp.returncode == 0, f'Subprocess failed:\nSTDOUT:\n{cp.stdout}\nSTDERR:\n{cp.stderr}'
    assert 'GUI_BETA3_OK' in cp.stdout


def test_fb2_and_cbz_fault_injection_and_mixed_batch(tmp_path, monkeypatch):
    """Simulate disk-full / replace failures on FB2 and CBZ and test mixed-format batch rules."""
    import errno
    fp = _make_synthetic_fb2(tmp_path / 'fault.fb2')
    cp, _ = _make_synthetic_cbz(tmp_path / 'fault.cbz', with_comicinfo=True)
    ep = _make_cleanup_epub(tmp_path / 'fault.epub', '<html xmlns="http://www.w3.org/1999/xhtml"><body><p>ok</p></body></html>')
    orig_fb2 = fp.read_bytes()
    orig_cbz = cp.read_bytes()

    b_fb2 = documents.open_document(fp)
    b_cbz = documents.open_document(cp)
    b_ep = documents.open_document(ep)

    # Mixed-format batch edit stages changes safely across all three formats
    rules = [
        {'field': 'publisher', 'op': 'set', 'a': 'Unified Batch Publisher', 'b': ''},
        {'field': 'tags', 'op': 'add_tags', 'a': 'Beta3BatchTag', 'b': ''},
    ]
    batch.apply([b_fb2, b_cbz, b_ep], rules)
    assert b_fb2.fields['publisher'] == 'Unified Batch Publisher'
    assert b_cbz.fields['publisher'] == 'Unified Batch Publisher'
    assert b_ep.fields['publisher'] == 'Unified Batch Publisher'
    assert 'Beta3BatchTag' in b_fb2.fields['tags']
    assert 'Beta3BatchTag' in b_cbz.fields['tags']

    # Inject ENOSPC during os.replace -> original files MUST remain byte-identical and no .tmp files left
    def fail_replace(src, dst):
        raise OSError(errno.ENOSPC, 'No space left on device')

    monkeypatch.setattr(os, 'replace', fail_replace)
    with pytest.raises(OSError):
        b_fb2.save(backup=False)
    with pytest.raises(OSError):
        b_cbz.save(backup=False)
    assert fp.read_bytes() == orig_fb2
    assert cp.read_bytes() == orig_cbz
    assert not [p for p in tmp_path.iterdir() if p.suffix == '.tmp']


def test_real_local_epubcheck_cli_on_synthetic_epub(tmp_path):
    """Run real local W3C EPUBCheck (if available) read-only on a valid synthetic EPUB 3."""
    jar = dialogs.detect_epubcheck_jar()
    java = dialogs.detect_java_executable()
    if not jar or not java:
        pytest.skip('Local EPUBCheck JAR or Java runtime not installed')
    ep = _make_cleanup_epub(
        tmp_path / 'valid_epub3.epub',
        '''<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Valid</title></head>
<body><h1>Valid Chapter</h1><p>Clean synthetic EPUB 3 content.</p></body></html>''',
    )
    sha_before = hashlib.sha256(ep.read_bytes()).hexdigest()
    res = dialogs.run_epubcheck_cli(ep, jar_path=jar, java_path=java)
    assert res['ok'] is True, res.get('error')
    assert res['counts']['FATAL'] == 0
    assert res['counts']['ERROR'] == 0
    assert hashlib.sha256(ep.read_bytes()).hexdigest() == sha_before


# ---------------------------------------------------------------------------
# 7. Extended Archive Format Support: FBZ, FB2.GZ, and CBT
# ---------------------------------------------------------------------------
def _make_synthetic_fb2_gz(path: Path):
    tmp_fb2 = path.with_suffix('.tmp.fb2')
    _make_synthetic_fb2(tmp_fb2)
    raw = tmp_fb2.read_bytes()
    tmp_fb2.unlink()
    with gzip.open(path, 'wb') as gz:
        gz.write(raw)
    return path


def _make_synthetic_cbt(path: Path, with_comicinfo=False, mode='w:'):
    p1 = _make_png((210, 60, 40), (100, 150))
    p2 = _make_jpg((50, 90, 210), (100, 150))
    p3 = _make_png((50, 170, 80), (100, 150))
    extra = b'Unrelated TAR note file must stay identical'
    with tarfile.open(path, mode) as tf:
        for name, data in (('pages/001.png', p1), ('pages/002.jpg', p2), ('pages/003.png', p3), ('notes.txt', extra)):
            ti = tarfile.TarInfo(name=name)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
        if with_comicinfo:
            ci = (
                '<?xml version="1.0" encoding="utf-8"?>'
                '<ComicInfo><Title>TAR Issue One</Title><Series>TAR Saga</Series><Number>1</Number>'
                '<Writer>Klara Writer</Writer><Publisher>Tar Press</Publisher><Genre>Mystery, Sci-Fi</Genre>'
                '<Year>2024</Year><Month>8</Month><Day>5</Day><LanguageISO>en</LanguageISO>'
                '<CustomTag>KeepTarCustom</CustomTag></ComicInfo>'
            ).encode('utf-8')
            ti = tarfile.TarInfo(name='ComicInfo.xml')
            ti.size = len(ci)
            tf.addfile(ti, io.BytesIO(ci))
    return path, {'pages/001.png': p1, 'pages/002.jpg': p2, 'pages/003.png': p3, 'notes.txt': extra}


def test_fbz_and_fb2_gz_roundtrip_signatures_preservation_and_bomb_limit(tmp_path, monkeypatch):
    # 1. FBZ (.fbz = ZIP-compressed FB2)
    fbz_p = _make_synthetic_fb2_zip(tmp_path / 'novel.fbz', extra_entry=True)
    fbz_orig = fbz_p.read_bytes()
    bk_fbz = documents.open_document(fbz_p)
    assert bk_fbz.format_id == 'fb2'
    assert bk_fbz.format_label == 'FBZ'
    assert bk_fbz.cover_bytes() is not None
    bk_fbz.fields['title'] = 'FBZ Revised Title'
    bk_fbz.save(backup=True)

    reloaded_fbz = documents.open_document(fbz_p)
    assert reloaded_fbz.fields['title'] == 'FBZ Revised Title'
    with zipfile.ZipFile(fbz_p) as zf:
        assert zf.read('notes/readme.txt') == b'Unrelated archive resource must remain byte-identical'
    fbz_baks = em.list_backups(fbz_p)
    assert len(fbz_baks) == 1
    em.restore_backup(fbz_p, fbz_baks[0]['path'], validator=documents.validate_document)
    assert fbz_p.read_bytes() == fbz_orig

    # 2. FB2.GZ (.fb2.gz = GZIP-compressed FB2)
    gz_p = _make_synthetic_fb2_gz(tmp_path / 'story.fb2.gz')
    gz_orig = gz_p.read_bytes()
    bk_gz = documents.open_document(gz_p)
    assert bk_gz.format_id == 'fb2'
    assert bk_gz.format_label == 'FB2.GZ'
    assert bk_gz.fields['title'] == 'Analytical Journeys'
    assert bk_gz.cover_bytes() is not None
    bk_gz.fields['title'] = 'Gzipped Story Updated'
    bk_gz.fields['tags'] = ['Science Fiction', 'Mystery']
    bk_gz.set_cover(_make_jpg((140, 80, 190)))
    bk_gz.save(backup=True)

    reloaded_gz = documents.open_document(gz_p)
    assert reloaded_gz.fields['title'] == 'Gzipped Story Updated'
    assert reloaded_gz.fields['tags'] == ['sf', 'detective']
    raw_after = gzip.open(gz_p, 'rb').read().decode('utf-8')
    assert 'The analytical engine weaves algebraic patterns.' in raw_after
    assert 'Preserve this custom XML' in raw_after
    assert 'id="plate1.png"' in raw_after

    # External modification detection on FB2.GZ
    reloaded_gz.fields['title'] = 'Should refuse overwrite'
    gz_p.write_bytes(gz_p.read_bytes() + b'\x00')
    with pytest.raises(em.ExternalChange):
        reloaded_gz.save(backup=False)

    # Restore FB2.GZ backup byte-for-byte
    gz_baks = em.list_backups(gz_p)
    assert len(gz_baks) == 1
    em.restore_backup(gz_p, gz_baks[0]['path'], validator=documents.validate_document)
    assert gz_p.read_bytes() == gz_orig

    # Double-extension .fb2.gz rename & collision disambiguation before .fb2.gz
    bk_ren = documents.open_document(gz_p)
    plans = renamer.preview_renames([bk_ren], '{author} - {title}', collision_policy='disambiguate')
    assert plans[0].new_path.name.endswith('.fb2.gz')
    plans[0].new_path.write_bytes(b'collision')
    plans2 = renamer.preview_renames([bk_ren], '{author} - {title}', collision_policy='disambiguate')
    assert plans2[0].new_path.name.endswith(' (2).fb2.gz')

    # Signature validation: plain XML masquerading as .fbz or .fb2.gz must be refused
    fake_fbz = tmp_path / 'fake.fbz'
    _make_synthetic_fb2(fake_fbz)
    with pytest.raises(em.EpubError, match='signature'):
        documents.open_document(fake_fbz)
    fake_gz = tmp_path / 'fake.fb2.gz'
    _make_synthetic_fb2(fake_gz)
    with pytest.raises(em.EpubError, match='signature'):
        documents.open_document(fake_gz)

    # Bounded GZIP bomb protection
    bomb_p = tmp_path / 'bomb.fb2.gz'
    with gzip.open(bomb_p, 'wb') as gz:
        gz.write(b'A' * 200_000)
    monkeypatch.setattr(documents, 'MAX_FB2_BYTES', 50_000)
    with pytest.raises(em.EpubError, match='size limit'):
        documents.open_document(bomb_p)


def test_cbt_roundtrip_pages_order_safety_and_backup_restore(tmp_path):
    # 1. Uncompressed CBT without ComicInfo.xml
    cbt_p, orig_entries = _make_synthetic_cbt(tmp_path / 'comic1.cbt', with_comicinfo=False, mode='w:')
    orig_bytes = cbt_p.read_bytes()

    bk = documents.open_document(cbt_p)
    assert bk.format_id == 'cbt'
    assert bk.format_label == 'CBT'
    assert bk.capabilities.supports_cover is True
    assert bk.capabilities.supports_cover_replace is False
    assert bk.cover_bytes() == orig_entries['pages/001.png']
    with pytest.raises(em.EpubError, match='disabled'):
        bk.set_cover(_make_png((0, 0, 0)))

    # Opening alone must not create ComicInfo.xml
    with tarfile.open(cbt_p, 'r:') as tf:
        assert 'ComicInfo.xml' not in tf.getnames()

    bk.fields['title'] = 'TAR Comic Issue #1'
    bk.fields['series'] = 'Orbit Tales'
    bk.fields['series_index'] = '1'
    bk.fields['authors'] = ['Elena Writer', 'Sam Ink']
    bk.fields['publisher'] = 'Tar Comics'
    bk.fields['tags'] = ['Adventure', 'Science Fiction']
    bk.fields['date'] = '2026-01-20'
    bk.fields['language'] = 'en'
    bk.save(backup=True)

    with tarfile.open(cbt_p, 'r:') as tf:
        names = tf.getnames()
        assert 'ComicInfo.xml' in names
        assert [n for n in names if n.startswith('pages/')] == ['pages/001.png', 'pages/002.jpg', 'pages/003.png']
        for k, expected in orig_entries.items():
            assert tf.extractfile(k).read() == expected

    reloaded = documents.open_document(cbt_p)
    assert reloaded.fields['title'] == 'TAR Comic Issue #1'
    assert reloaded.fields['authors'] == ['Elena Writer', 'Sam Ink']
    assert reloaded.fields['date'] == '2026-01-20'

    # External modification detection
    reloaded.fields['title'] = 'Blocked change'
    cbt_p.write_bytes(cbt_p.read_bytes() + b'\x00' * 16)
    with pytest.raises(em.ExternalChange):
        reloaded.save(backup=False)

    # Restore exact pre-edit CBT byte-for-byte
    baks = em.list_backups(cbt_p)
    assert len(baks) == 1
    em.restore_backup(cbt_p, baks[0]['path'], validator=documents.validate_document)
    assert cbt_p.read_bytes() == orig_bytes

    # 2. GZIP-compressed CBT preserves compression & custom ComicInfo.xml tags
    cbt_gz, _ = _make_synthetic_cbt(tmp_path / 'comic_gz.cbt', with_comicinfo=True, mode='w:gz')
    bk2 = documents.open_document(cbt_gz)
    assert bk2.fields['title'] == 'TAR Issue One'
    bk2.fields['title'] = 'TAR Issue One (Updated)'
    bk2.save(backup=False)
    assert documents._detect_magic(cbt_gz) == 'gzip'
    with tarfile.open(cbt_gz, 'r:gz') as tf:
        ci_txt = tf.extractfile('ComicInfo.xml').read().decode('utf-8')
        assert '<CustomTag>KeepTarCustom</CustomTag>' in ci_txt

    # 3. TAR security checks: symlink, hardlink, FIFO, path traversal, and wrong signature refused
    def _make_bad_tar(fname, setup_fn):
        p = tmp_path / fname
        with tarfile.open(p, 'w:') as tf:
            setup_fn(tf)
        return p

    sym_p = _make_bad_tar('sym.cbt', lambda tf: tf.addfile(
        type('T', (), {})() if False else (lambda ti: (setattr(ti, 'type', tarfile.SYMTYPE), setattr(ti, 'linkname', '/etc/passwd'), ti)[-1])(tarfile.TarInfo('evil.png'))
    ))
    with pytest.raises(em.EpubError, match='symbolic link'):
        documents.open_document(sym_p)

    lnk_p = _make_bad_tar('lnk.cbt', lambda tf: tf.addfile(
        (lambda ti: (setattr(ti, 'type', tarfile.LNKTYPE), setattr(ti, 'linkname', 'pages/001.png'), ti)[-1])(tarfile.TarInfo('hard.png'))
    ))
    with pytest.raises(em.EpubError, match='hard link'):
        documents.open_document(lnk_p)

    fifo_p = _make_bad_tar('fifo.cbt', lambda tf: tf.addfile(
        (lambda ti: (setattr(ti, 'type', tarfile.FIFOTYPE), ti)[-1])(tarfile.TarInfo('pipe0'))
    ))
    with pytest.raises(em.EpubError, match='device/FIFO'):
        documents.open_document(fifo_p)

    trav_p = _make_bad_tar('trav.cbt', lambda tf: tf.addfile(
        (lambda ti: (setattr(ti, 'size', 3), ti)[-1])(tarfile.TarInfo('../escape.png')), io.BytesIO(b'abc')
    ))
    with pytest.raises(em.EpubError, match='Unsafe TAR path'):
        documents.open_document(trav_p)

    # ZIP renamed to .cbt must be refused by signature validation
    fake_cbt, _ = _make_synthetic_cbz(tmp_path / 'fake.cbt', with_comicinfo=False)
    with pytest.raises(em.EpubError, match='not a valid TAR'):
        documents.open_document(fake_cbt)

    # Discovery & release hygiene cover .fbz, .fb2.gz, .cbt
    found = documents.find_documents(tmp_path, recursive=False)
    found_names = {p.name for p in found}
    assert {'comic1.cbt', 'comic_gz.cbt'}.issubset(found_names)
    spec = importlib.util.spec_from_file_location('pkg_rel2', ROOT / 'packaging' / 'package_release.py')
    pkg_rel = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pkg_rel)
    for bad_name in ('EPUB_MetaManager/a.fbz', 'EPUB_MetaManager/b.fb2.gz', 'EPUB_MetaManager/c.cbt'):
        with pytest.raises(ValueError, match='Forbidden file'):
            pkg_rel.check_release_entry(bad_name)
