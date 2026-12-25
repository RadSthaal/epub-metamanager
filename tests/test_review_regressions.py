"""Regression tests for every P0/P1/P2 finding from the independent beta.3 review and Windows menu bar audit."""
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
import threading
import zipfile
from pathlib import Path

import pytest
from lxml import etree
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import batch
import content_cleanup
import dialogs
import documents
import epub_metadata as em
import preview_widget

# Minimal strict FictionBook 2.0 XSD subset (enforcing exact <title-info>, <publish-info>, <description> sequences & types)
FB2_XSD = b'''<?xml version="1.0" encoding="utf-8"?>
<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"
           targetNamespace="http://www.gribuser.ru/xml/fictionbook/2.0"
           xmlns="http://www.gribuser.ru/xml/fictionbook/2.0"
           elementFormDefault="qualified">
  <xs:simpleType name="genreType">
    <xs:restriction base="xs:token">
      <xs:enumeration value="sf"/><xs:enumeration value="sf_space"/><xs:enumeration value="sf_fantasy"/>
      <xs:enumeration value="detective"/><xs:enumeration value="det_crime"/><xs:enumeration value="thriller"/>
      <xs:enumeration value="adventure"/><xs:enumeration value="prose_classic"/><xs:enumeration value="prose_history"/>
      <xs:enumeration value="prose_contemporary"/><xs:enumeration value="love_contemporary"/><xs:enumeration value="humor"/>
      <xs:enumeration value="nonf_biography"/><xs:enumeration value="nonfiction"/><xs:enumeration value="children"/>
      <xs:enumeration value="other"/>
    </xs:restriction>
  </xs:simpleType>
  <xs:complexType name="authorType">
    <xs:sequence>
      <xs:element name="first-name" type="xs:string" minOccurs="0"/>
      <xs:element name="middle-name" type="xs:string" minOccurs="0"/>
      <xs:element name="last-name" type="xs:string" minOccurs="0"/>
      <xs:element name="nickname" type="xs:string" minOccurs="0"/>
      <xs:element name="home-page" type="xs:string" minOccurs="0" maxOccurs="unbounded"/>
      <xs:element name="email" type="xs:string" minOccurs="0" maxOccurs="unbounded"/>
      <xs:element name="id" type="xs:string" minOccurs="0"/>
    </xs:sequence>
  </xs:complexType>
  <xs:complexType name="dateType">
    <xs:simpleContent>
      <xs:extension base="xs:string">
        <xs:attribute name="value" type="xs:date" use="optional"/>
      </xs:extension>
    </xs:simpleContent>
  </xs:complexType>
  <xs:complexType name="sequenceType">
    <xs:attribute name="name" type="xs:string" use="required"/>
    <xs:attribute name="number" type="xs:integer" use="optional"/>
  </xs:complexType>
  <xs:element name="FictionBook">
    <xs:complexType>
      <xs:sequence>
        <xs:element name="description">
          <xs:complexType>
            <xs:sequence>
              <xs:element name="title-info">
                <xs:complexType>
                  <xs:sequence>
                    <xs:element name="genre" type="genreType" minOccurs="1" maxOccurs="unbounded"/>
                    <xs:element name="author" type="authorType" minOccurs="1" maxOccurs="unbounded"/>
                    <xs:element name="book-title" type="xs:string" minOccurs="1" maxOccurs="1"/>
                    <xs:element name="annotation" minOccurs="0" maxOccurs="1">
                      <xs:complexType><xs:sequence><xs:any processContents="lax" minOccurs="0" maxOccurs="unbounded"/></xs:sequence></xs:complexType>
                    </xs:element>
                    <xs:element name="keywords" type="xs:string" minOccurs="0" maxOccurs="1"/>
                    <xs:element name="date" type="dateType" minOccurs="0" maxOccurs="1"/>
                    <xs:element name="coverpage" minOccurs="0" maxOccurs="1">
                      <xs:complexType><xs:sequence><xs:element name="image" minOccurs="1" maxOccurs="unbounded">
                        <xs:complexType><xs:anyAttribute processContents="lax"/></xs:complexType>
                      </xs:element></xs:sequence></xs:complexType>
                    </xs:element>
                    <xs:element name="lang" type="xs:language" minOccurs="1" maxOccurs="1"/>
                    <xs:element name="src-lang" type="xs:language" minOccurs="0" maxOccurs="1"/>
                    <xs:element name="translator" type="authorType" minOccurs="0" maxOccurs="unbounded"/>
                    <xs:element name="sequence" type="sequenceType" minOccurs="0" maxOccurs="unbounded"/>
                  </xs:sequence>
                </xs:complexType>
              </xs:element>
              <xs:element name="document-info" minOccurs="0">
                <xs:complexType><xs:sequence><xs:any processContents="lax" minOccurs="0" maxOccurs="unbounded"/></xs:sequence></xs:complexType>
              </xs:element>
              <xs:element name="publish-info" minOccurs="0">
                <xs:complexType>
                  <xs:sequence>
                    <xs:element name="book-name" type="xs:string" minOccurs="0"/>
                    <xs:element name="publisher" type="xs:string" minOccurs="0"/>
                    <xs:element name="city" type="xs:string" minOccurs="0"/>
                    <xs:element name="year" type="xs:gYear" minOccurs="0"/>
                    <xs:element name="isbn" type="xs:string" minOccurs="0"/>
                    <xs:element name="sequence" type="sequenceType" minOccurs="0" maxOccurs="unbounded"/>
                  </xs:sequence>
                </xs:complexType>
              </xs:element>
            </xs:sequence>
          </xs:complexType>
        </xs:element>
        <xs:element name="body" minOccurs="1" maxOccurs="unbounded">
          <xs:complexType><xs:sequence><xs:any processContents="lax" minOccurs="0" maxOccurs="unbounded"/></xs:sequence></xs:complexType>
        </xs:element>
        <xs:element name="binary" minOccurs="0" maxOccurs="unbounded">
          <xs:complexType>
            <xs:simpleContent>
              <xs:extension base="xs:base64Binary">
                <xs:attribute name="id" type="xs:ID" use="required"/>
                <xs:attribute name="content-type" type="xs:string" use="required"/>
              </xs:extension>
            </xs:simpleContent>
          </xs:complexType>
        </xs:element>
      </xs:sequence>
    </xs:complexType>
  </xs:element>
</xs:schema>'''

# Anansi ComicInfo v2.0 XSD subset (enforcing exact <xs:sequence> order and integer types)
COMICINFO_XSD = b'''<?xml version="1.0" encoding="utf-8"?>
<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema" elementFormDefault="qualified">
  <xs:element name="ComicInfo">
    <xs:complexType>
      <xs:sequence>
        <xs:element name="Title" type="xs:string" minOccurs="0"/>
        <xs:element name="Series" type="xs:string" minOccurs="0"/>
        <xs:element name="Number" type="xs:string" minOccurs="0"/>
        <xs:element name="Count" type="xs:int" minOccurs="0"/>
        <xs:element name="Volume" type="xs:int" minOccurs="0"/>
        <xs:element name="AlternateSeries" type="xs:string" minOccurs="0"/>
        <xs:element name="AlternateNumber" type="xs:string" minOccurs="0"/>
        <xs:element name="AlternateCount" type="xs:int" minOccurs="0"/>
        <xs:element name="Summary" type="xs:string" minOccurs="0"/>
        <xs:element name="Notes" type="xs:string" minOccurs="0"/>
        <xs:element name="Year" type="xs:int" minOccurs="0"/>
        <xs:element name="Month" type="xs:int" minOccurs="0"/>
        <xs:element name="Day" type="xs:int" minOccurs="0"/>
        <xs:element name="Writer" type="xs:string" minOccurs="0"/>
        <xs:element name="Penciller" type="xs:string" minOccurs="0"/>
        <xs:element name="Inker" type="xs:string" minOccurs="0"/>
        <xs:element name="Colorist" type="xs:string" minOccurs="0"/>
        <xs:element name="Letterer" type="xs:string" minOccurs="0"/>
        <xs:element name="CoverArtist" type="xs:string" minOccurs="0"/>
        <xs:element name="Editor" type="xs:string" minOccurs="0"/>
        <xs:element name="Translator" type="xs:string" minOccurs="0"/>
        <xs:element name="Publisher" type="xs:string" minOccurs="0"/>
        <xs:element name="Imprint" type="xs:string" minOccurs="0"/>
        <xs:element name="Genre" type="xs:string" minOccurs="0"/>
        <xs:element name="Tags" type="xs:string" minOccurs="0"/>
        <xs:element name="Web" type="xs:string" minOccurs="0"/>
        <xs:element name="PageCount" type="xs:int" minOccurs="0"/>
        <xs:element name="LanguageISO" type="xs:string" minOccurs="0"/>
        <xs:element name="Format" type="xs:string" minOccurs="0"/>
      </xs:sequence>
    </xs:complexType>
  </xs:element>
</xs:schema>'''


def _png(color=(40, 120, 200), size=(60, 90)):
    buf = io.BytesIO()
    Image.new('RGB', size, color).save(buf, format='PNG')
    return buf.getvalue()


def _make_epub3(path: Path, chapters: dict, desc=''):
    manifest_items = [
        '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
    ]
    spine_items = []
    nav_lis = []
    for idx, fname in enumerate(chapters, 1):
        cid = f'ch{idx}'
        manifest_items.append(f'<item id="{cid}" href="{fname}" media-type="application/xhtml+xml"/>')
        spine_items.append(f'<itemref idref="{cid}"/>')
        nav_lis.append(f'<li><a href="{fname}">Chapter {idx}</a></li>')
    desc_xml = f'<dc:description>{desc}</dc:description>' if desc else ''
    opf = f'''<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:identifier id="uid">urn:uuid:22222222-3333-4444-8555-666666666666</dc:identifier>
    <dc:title>Review Regression Fixture</dc:title>
    <dc:creator>Synthetic Author</dc:creator>
    <dc:language>en</dc:language>
    {desc_xml}
    <meta property="dcterms:modified">2026-01-01T00:00:00Z</meta>
  </metadata>
  <manifest>{"".join(manifest_items)}</manifest>
  <spine>{"".join(spine_items)}</spine>
</package>'''
    nav = f'''<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">
<head><title>Table of Contents</title></head>
<body><nav epub:type="toc"><h1>Contents</h1><ol>{"".join(nav_lis)}</ol></nav></body></html>'''
    container = '''<?xml version="1.0" encoding="utf-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>'''
    with zipfile.ZipFile(path, 'w') as zf:
        zf.writestr('mimetype', 'application/epub+zip', compress_type=zipfile.ZIP_STORED)
        zf.writestr('META-INF/container.xml', container, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr('OEBPS/content.opf', opf, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr('OEBPS/nav.xhtml', nav, compress_type=zipfile.ZIP_DEFLATED)
        for fname, body in chapters.items():
            zf.writestr(f'OEBPS/{fname}', body.encode('utf-8'), compress_type=zipfile.ZIP_DEFLATED)
    return path


# ---------------------------------------------------------------------------
# 1. P0 Content Cleanup Selection Integrity
# ---------------------------------------------------------------------------
def test_p0_cleanup_selection_integrity_rejects_changed_options_and_never_aliases(tmp_path):
    ch1 = '''<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Ch 1</title></head>
<body>
  <p><a href="https://spam.example/promo">Spam Link</a></p>
  <p>Visit https://spam.example/standalone for details.</p>
</body></html>'''
    ep = _make_epub3(tmp_path / 'sel_integrity.epub', {'ch1.xhtml': ch1})
    bk = documents.open_document(ep)
    opts_both = {'clean_links': True, 'clean_text_urls': True, 'clean_metadata': True, 'remove_empty_containers': True}
    findings = content_cleanup.scan_epub_content(bk, ['spam.example'], options=opts_both)
    link_f = next(f for f in findings if f.kind == 'hyperlink')
    url_f = next(f for f in findings if f.kind == 'plain_url')
    assert link_f.finding_id != url_f.finding_id

    # Reproduce exact review scenario: select ONLY hyperlink, then disable clean_links and apply
    opts_no_links = dict(opts_both, clean_links=False)
    with pytest.raises(em.EpubError, match='rescan|no longer match'):
        content_cleanup.apply_content_cleanup(
            bk, ['spam.example'], opts_no_links, approved_ids={link_f.finding_id}, backup=False,
        )
    # Standalone URL MUST still be untouched on disk!
    with zipfile.ZipFile(ep) as zf:
        raw_after = zf.read('OEBPS/ch1.xhtml').decode('utf-8')
    assert 'https://spam.example/standalone' in raw_after
    assert 'https://spam.example/promo' in raw_after

    # Applying ONLY link_f with matching options removes ONLY the link and leaves standalone URL intact
    res = content_cleanup.apply_content_cleanup(
        bk, ['spam.example'], opts_both, approved_ids={link_f.finding_id}, backup=False, expected_config=link_f.config,
    )
    assert res['applied'] == 1
    with zipfile.ZipFile(ep) as zf:
        raw_after2 = zf.read('OEBPS/ch1.xhtml').decode('utf-8')
    assert 'https://spam.example/promo' not in raw_after2
    assert 'https://spam.example/standalone' in raw_after2


# ---------------------------------------------------------------------------
# 2. P0 Copyright Descendants & Internal Anchor Preservation + EPUBCheck
# ---------------------------------------------------------------------------
def test_p0_cleanup_preserves_nested_copyright_and_internal_anchor_ids_and_passes_epubcheck(tmp_path):
    ch1 = '''<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Ch 1</title></head>
<body>
  <p>Copyright &#169; 2026 <span>https://spam.example/legal</span></p>
  <p>Jump to <a href="#target">the target anchor</a> or <a href="#boxid">the box</a>.</p>
  <p><a id="target" href="https://spam.example/out">External Target Link</a></p>
  <div id="boxid"><p><a href="https://spam.example">spam.example</a></p></div>
  <p>Removable inline URL: https://spam.example/remove-me here.</p>
</body></html>'''
    ep = _make_epub3(tmp_path / 'anchors.epub', {'ch1.xhtml': ch1}, desc='Info at https://spam.example/meta')

    # If local EPUBCheck is installed, verify EPUB is valid BEFORE cleanup
    jar = dialogs.detect_epubcheck_jar()
    java = dialogs.detect_java_executable()
    if jar and java:
        pre = dialogs.run_epubcheck_cli(ep, jar_path=jar, java_path=java)
        assert pre['ok'] and pre['passed'], f'Pre-cleanup EPUBCheck failed: {pre}'

    bk = documents.open_document(ep)
    findings = content_cleanup.scan_epub_content(bk, ['spam.example'])
    # Nested copyright URL must NOT appear as a finding
    assert not any('legal' in f.before for f in findings)
    # Metadata preview with EMPTY selection must NOT alter metadata text
    meta_prev_empty = content_cleanup.preview_cleanup_entry(
        bk, 'metadata:description', ['spam.example'], allowed_ids=set(),
    )
    assert meta_prev_empty['after_text'] == meta_prev_empty['before_text']

    # Apply all discovered findings
    all_ids = {f.finding_id for f in findings}
    res = content_cleanup.apply_content_cleanup(bk, ['spam.example'], {}, approved_ids=all_ids, backup=True)
    assert res['applied'] >= 3

    with zipfile.ZipFile(ep) as zf:
        out_xml = zf.read('OEBPS/ch1.xhtml').decode('utf-8')
    # Copyright block intact
    assert 'https://spam.example/legal' in out_xml
    # Referenced id="target" preserved (link unwrapped to <span id="target">)
    assert 'id="target"' in out_xml
    assert 'https://spam.example/out' not in out_xml
    # Referenced container id="boxid" NOT deleted by empty-container cleanup
    assert 'id="boxid"' in out_xml
    # Removable inline URL removed
    assert 'https://spam.example/remove-me' not in out_xml

    # Verify EPUBCheck passes AFTER cleanup with 0 FATAL / 0 ERROR
    if jar and java:
        post = dialogs.run_epubcheck_cli(ep, jar_path=jar, java_path=java)
        assert post['ok'] and post['passed'], f'Post-cleanup EPUBCheck failed: {post}'


# ---------------------------------------------------------------------------
# 3. P0 FB2 Cover Resource Collision & Shared Body Image Preservation
# ---------------------------------------------------------------------------
def test_p0_fb2_cover_collision_and_shared_body_image_preservation(tmp_path):
    illus_bytes = _png((15, 190, 40), (40, 40))
    new_cov = _png((200, 30, 30), (80, 120))
    b64_illus = base64.b64encode(illus_bytes).decode('ascii')

    # Case A: No coverpage declared, but unrelated binary id="cover.png" already exists
    fb2_a = tmp_path / 'collision.fb2'
    fb2_a.write_bytes(f'''<?xml version="1.0" encoding="utf-8"?>
<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" xmlns:l="http://www.w3.org/1999/xlink">
  <description>
    <title-info>
      <genre>sf</genre>
      <author><first-name>Ada</first-name><last-name>Lovelace</last-name></author>
      <book-title>Illustration Collision</book-title>
      <lang>en</lang>
    </title-info>
  </description>
  <body><section><p>Body text</p><image l:href="#cover.png"/></section></body>
  <binary id="cover.png" content-type="image/png">{b64_illus}</binary>
</FictionBook>'''.encode('utf-8'))

    bk_a = documents.open_document(fb2_a)
    bk_a.set_cover(new_cov)
    bk_a.save(backup=False)
    root_a = etree.fromstring(fb2_a.read_bytes())
    bins_a = {el.get('id'): base64.b64decode(el.text.strip()) for el in root_a.findall('{http://www.gribuser.ru/xml/fictionbook/2.0}binary')}
    assert bins_a['cover.png'] == illus_bytes, 'Existing unrelated cover.png was overwritten!'
    reloaded_a = documents.open_document(fb2_a)
    assert reloaded_a.cover_id != 'cover.png'
    assert reloaded_a.cover_bytes() == new_cov

    # Case B: Existing cover ID is ALSO referenced in <body>
    fb2_b = tmp_path / 'shared.fb2'
    fb2_b.write_bytes(f'''<?xml version="1.0" encoding="utf-8"?>
<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" xmlns:l="http://www.w3.org/1999/xlink">
  <description>
    <title-info>
      <genre>sf</genre>
      <author><first-name>Ada</first-name><last-name>Lovelace</last-name></author>
      <book-title>Shared Cover</book-title>
      <coverpage><image l:href="#shared.png"/></coverpage>
      <lang>en</lang>
    </title-info>
  </description>
  <body><section><image l:href="#shared.png"/></section></body>
  <binary id="shared.png" content-type="image/png">{b64_illus}</binary>
</FictionBook>'''.encode('utf-8'))

    bk_b = documents.open_document(fb2_b)
    bk_b.set_cover(new_cov)
    bk_b.save(backup=False)
    root_b = etree.fromstring(fb2_b.read_bytes())
    bins_b = {el.get('id'): base64.b64decode(el.text.strip()) for el in root_b.findall('{http://www.gribuser.ru/xml/fictionbook/2.0}binary')}
    assert bins_b['shared.png'] == illus_bytes, 'Body-referenced shared.png was overwritten!'
    reloaded_b = documents.open_document(fb2_b)
    assert reloaded_b.cover_id != 'shared.png'
    assert reloaded_b.cover_bytes() == new_cov


# ---------------------------------------------------------------------------
# 4. P0 FictionBook 2.0 XSD Schema Correctness & UTF-16 Support
# ---------------------------------------------------------------------------
def test_p0_fb2_xsd_schema_order_date_genres_and_utf16(tmp_path):
    schema = etree.XMLSchema(etree.XML(FB2_XSD))

    # UTF-16 LE with BOM FictionBook XML must be accepted and stay valid XSD after edits
    fb2_utf16 = tmp_path / 'utf16_book.fb2'
    xml_str = '''<?xml version="1.0" encoding="utf-16"?>
<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" xmlns:l="http://www.w3.org/1999/xlink">
  <description>
    <title-info>
      <genre>sf</genre>
      <author><first-name>Ada</first-name><last-name>Lovelace</last-name><email>ada@example.org</email></author>
      <book-title>UTF-16 Book</book-title>
      <lang>en</lang>
    </title-info>
    <publish-info>
      <publisher>Orig Press</publisher>
      <year>2020</year>
    </publish-info>
  </description>
  <body><section><p>Hello UTF-16.</p></section></body>
</FictionBook>'''
    fb2_utf16.write_bytes(xml_str.encode('utf-16'))

    bk = documents.open_document(fb2_utf16)
    assert bk.fields['title'] == 'UTF-16 Book'
    bk.fields['authors'] = ['Ada Lovelace', 'Charles Babbage']
    bk.fields['tags'] = ['Science Fiction', 'Mystery', 'CustomKeywordTag']
    bk.fields['date'] = '2026-06-15'
    bk.fields['series'] = 'Engine Cycle'
    bk.fields['series_index'] = '2'
    bk.fields['description'] = 'Schema-ordered annotation.'
    bk.set_cover(_png((30, 90, 180)))
    bk.save(backup=False)

    # Independent XSD validation MUST pass!
    parsed = etree.fromstring(fb2_utf16.read_bytes())
    schema.assertValid(parsed)

    # Verify publish-info/year has ONLY 4-digit year '2026', while title-info/date has '2026-06-15'
    ns = {'f': 'http://www.gribuser.ru/xml/fictionbook/2.0'}
    assert parsed.xpath('string(//f:publish-info/f:year)', namespaces=ns) == '2026'
    assert parsed.xpath('string(//f:title-info/f:date/@value)', namespaces=ns) == '2026-06-15'
    # Existing author <email> preserved when author name unchanged
    assert parsed.xpath('string(//f:title-info/f:author[1]/f:email)', namespaces=ns) == 'ada@example.org'
    # Standardized genre codes written; custom tag stored in <keywords>
    genres = [el.text for el in parsed.xpath('//f:title-info/f:genre', namespaces=ns)]
    assert set(genres) == {'sf', 'detective'}
    assert 'CustomKeywordTag' in parsed.xpath('string(//f:title-info/f:keywords)', namespaces=ns)


# ---------------------------------------------------------------------------
# 5. P0 ComicInfo.xml XSD Schema Correctness & Validation (CBZ & CBT)
# ---------------------------------------------------------------------------
def test_p0_comicinfo_xsd_validation_dates_volume_commas_and_ambiguity(tmp_path):
    schema = etree.XMLSchema(etree.XML(COMICINFO_XSD))

    cbz_p = tmp_path / 'strict.cbz'
    with zipfile.ZipFile(cbz_p, 'w') as zf:
        zf.comment = b'Original CBZ archive comment'
        zf.writestr('001.png', _png())
        zf.writestr('ComicInfo.xml', b'<?xml version="1.0" encoding="utf-8"?><ComicInfo><Title>Old</Title><Year>2023</Year><Month>4</Month><Day>15</Day></ComicInfo>')

    bk = documents.open_document(cbz_p)
    # 1. Invalid Volume ('Paperback') rejected
    bk.fields['format'] = 'Paperback'
    with pytest.raises(em.EpubError, match='Volume must be a whole integer'):
        bk.save(backup=False)
    bk.fields['format'] = '2'

    # 2. Comma-containing author ('Doe, Jane') rejected instead of silently splitting
    bk.fields['authors'] = ['Doe, Jane']
    with pytest.raises(em.EpubError, match='comma'):
        bk.save(backup=False)
    bk.fields['authors'] = ['Jane Doe', 'John Smith']

    # 3. Invalid dates ('Spring 2026', '2026-99-99') rejected
    for bad_d in ('Spring 2026', '2026-99-99', '2026-02-30'):
        bk.fields['date'] = bad_d
        with pytest.raises(em.EpubError, match='date|month|calendar'):
            bk.save(backup=False)

    # 4. Updating 2023-04-15 -> '2026' removes obsolete Month & Day and passes Anansi ComicInfo XSD!
    bk.fields['date'] = '2026'
    bk.fields['title'] = 'Valid Comic'
    bk.fields['series'] = 'Star Run'
    bk.fields['series_index'] = '1'
    bk.fields['publisher'] = 'Indie Press'
    bk.fields['tags'] = ['Science Fiction', 'Adventure']
    bk.fields['description'] = 'Clean summary.'
    bk.fields['language'] = 'en'
    bk.save(backup=False)

    with zipfile.ZipFile(cbz_p) as zf:
        assert zf.comment == b'Original CBZ archive comment'
        ci_bytes = zf.read('ComicInfo.xml')
    parsed_ci = etree.fromstring(ci_bytes)
    schema.assertValid(parsed_ci)
    assert parsed_ci.find('Year').text == '2026'
    assert parsed_ci.find('Month') is None
    assert parsed_ci.find('Day') is None

    # 5. Ambiguous duplicate ComicInfo.xml refused cleanly
    dup_cbz = tmp_path / 'dup_ci.cbz'
    with zipfile.ZipFile(dup_cbz, 'w') as zf:
        zf.writestr('001.png', _png())
        zf.writestr('ComicInfo.xml', b'<ComicInfo><Title>A</Title></ComicInfo>')
        zf.writestr('sub/ComicInfo.xml', b'<ComicInfo><Title>B</Title></ComicInfo>')
    with pytest.raises(em.EpubError, match='Ambiguous comic archive'):
        documents.open_document(dup_cbz)


# ---------------------------------------------------------------------------
# 6. P1 EPUBCheck Subprocess Deadlock/Timeout/Cancel + Preview Cache + Release Hygiene
# ---------------------------------------------------------------------------
def test_p1_epubcheck_subprocess_no_deadlock_timeout_cancel_and_release_hygiene(tmp_path, monkeypatch):
    import threading
    import dialogs

    ep = _make_epub3(tmp_path / 'ec.epub', {'ch1.xhtml': '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>T</title></head><body><p>ok</p></body></html>'})
    fake_jar = tmp_path / 'fake.jar'
    fake_jar.write_bytes(b'PK')

    real_popen = subprocess.Popen
    active_script = {'path': None}

    def _fake_popen(cmd, *args, **kwargs):
        # Swap ['java', '-jar', jar, '--json', json_out, epub] -> [sys.executable, script, ...]
        # Preserves ALL real OS subprocess temp-file redirection, polling, timeout, and terminate!
        idx = cmd.index('--json')
        new_cmd = [sys.executable, str(active_script['path'])] + cmd[idx:]
        return real_popen(new_cmd, *args, **kwargs)

    monkeypatch.setattr(dialogs.subprocess, 'Popen', _fake_popen)

    # 1. >100KB stdout + >100KB stderr MUST NOT deadlock (uses temp files, not un-drained PIPEs)
    noisy_py = tmp_path / 'noisy.py'
    noisy_py.write_text(
        'import json, sys; from pathlib import Path\n'
        'sys.stdout.write("X" * 120000); sys.stdout.flush()\n'
        'sys.stderr.write("Y" * 120000); sys.stderr.flush()\n'
        'j = Path(sys.argv[sys.argv.index("--json") + 1])\n'
        'j.write_text(json.dumps({"checker":{"checkerVersion":"5.4.0"},"publication":{"ePubVersion":"3.0"},"messages":[]}), "utf-8")\n',
        'utf-8',
    )
    active_script['path'] = noisy_py
    res = dialogs.run_epubcheck_cli(ep, jar_path=str(fake_jar), java_path=sys.executable, timeout=15)
    assert res['ok'] is True and res['passed'] is True
    assert res['counts']['ERROR'] == 0

    # 2. EPUBCheck with ERROR diagnostic: ok=True (checker ran), passed=False (validation failed)
    err_py = tmp_path / 'err_diag.py'
    err_py.write_text(
        'import json, sys; from pathlib import Path\n'
        'j = Path(sys.argv[sys.argv.index("--json") + 1])\n'
        'j.write_text(json.dumps({"checker":{"checkerVersion":"5.4.0"},"publication":{"ePubVersion":"3.0"},'
        '"messages":[{"ID":"RSC-005","severity":"ERROR","message":"bad","locations":[{"path":"a.xhtml","line":1,"column":1}]}]}), "utf-8")\n'
        'sys.exit(1)\n',
        'utf-8',
    )
    active_script['path'] = err_py
    res_err = dialogs.run_epubcheck_cli(ep, jar_path=str(fake_jar), java_path=sys.executable, timeout=15)
    assert res_err['ok'] is True and res_err['passed'] is False
    assert res_err['counts']['ERROR'] == 1

    # 3. Malformed JSON -> ok=False, passed=False
    bad_json_py = tmp_path / 'bad_json.py'
    bad_json_py.write_text(
        'import sys; from pathlib import Path\n'
        'j = Path(sys.argv[sys.argv.index("--json") + 1])\n'
        'j.write_text("{not valid json", "utf-8")\n',
        'utf-8',
    )
    active_script['path'] = bad_json_py
    res_bad = dialogs.run_epubcheck_cli(ep, jar_path=str(fake_jar), java_path=sys.executable, timeout=15)
    assert res_bad['ok'] is False and res_bad['passed'] is False

    # 4. Timeout cleanly terminates subprocess
    slow_py = tmp_path / 'slow.py'
    slow_py.write_text('import time; time.sleep(30)\n', 'utf-8')
    active_script['path'] = slow_py
    res_to = dialogs.run_epubcheck_cli(ep, jar_path=str(fake_jar), java_path=sys.executable, timeout=1)
    assert res_to['ok'] is False and res_to['passed'] is False and res_to['timed_out'] is True

    # 5. Cancellation cleanly terminates subprocess
    cancel_ev = threading.Event()
    threading.Timer(0.25, cancel_ev.set).start()
    res_can = dialogs.run_epubcheck_cli(ep, jar_path=str(fake_jar), java_path=sys.executable, timeout=15, cancel_event=cancel_ev)
    assert res_can['ok'] is False and res_can['passed'] is False and res_can['cancelled'] is True

    # 6. BoundedPreviewCache byte & count eviction
    cache = preview_widget.BoundedPreviewCache(max_entries=3, max_bytes=10_000)
    cache['a'] = {'before_bytes': b'x' * 4000, 'after_bytes': b''}
    cache['b'] = {'before_bytes': b'y' * 4000, 'after_bytes': b''}
    cache['c'] = {'before_bytes': b'z' * 4000, 'after_bytes': b''}
    assert 'a' not in cache and 'b' in cache and 'c' in cache
    assert cache.total_bytes <= 10_000

    # 7. Release hygiene MUST reject compound .fb2.zip AND .fb2.gz!
    spec = importlib.util.spec_from_file_location('pkg_rel3', ROOT / 'packaging' / 'package_release.py')
    pkg_rel = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pkg_rel)
    for bad in ('app/book.fb2.zip', 'app/book.fb2.gz', 'app/book.fbz', 'app/comic.cbt'):
        with pytest.raises(ValueError, match='Forbidden file'):
            pkg_rel.check_release_entry(bad)


# ---------------------------------------------------------------------------
# 7. P0/P1 GUI Subprocess Regression: Windows Menu Bar, View Errors, Review Changes, CBZ Labels
# ---------------------------------------------------------------------------
def test_p0_p1_gui_windows_menu_errors_review_and_comic_labels(tmp_path):
    cbz_p = tmp_path / 'comic.cbz'
    with zipfile.ZipFile(cbz_p, 'w') as zf:
        zf.writestr('001.png', _png())
        zf.writestr('ComicInfo.xml', b'<ComicInfo><Title>Comic One</Title></ComicInfo>')
    ep1 = _make_epub3(tmp_path / 'ep1.epub', {'ch1.xhtml': '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>T</title></head><body><p>ok</p></body></html>'})
    ep2 = _make_epub3(tmp_path / 'ep2.epub', {'ch1.xhtml': '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>T</title></head><body><p>ok</p></body></html>'})
    cfg = tmp_path / 'cfg'
    cfg.mkdir()

    script = textwrap.dedent(f'''
        import sys
        from pathlib import Path
        sys.path.insert(0, {str(ROOT)!r})
        import epub_metadata as em
        em.configure_paths(config_dir_override=Path({str(cfg)!r}))
        import gui, dialogs

        app = gui.App(skip_wizard=True)
        try:
            app.geometry('1100x720+60+60')
            app.load_paths([{str(ep1)!r}, {str(ep2)!r}, {str(cbz_p)!r}], async_load=False)
            app.update()

            # 1. Windows themed menu bar real interactions (open, hover switch, cascade, keyboard, click, Escape)
            if sys.platform == 'win32' and getattr(app, '_menu_buttons', None):
                app._menu_buttons[0].event_generate('<Button-1>', x=5, y=5)
                app.update()
                assert app._menubar_open_idx == 0 and app._themed_popup.winfo_viewable()
                app._menu_buttons[5].event_generate('<Enter>')
                app.update()
                assert app._menubar_open_idx == 5
                app.settings['theme'] = 'dark'
                app.apply_theme()
                light_row = next(r for r in app._themed_popup._rows if 'Light' in r['lbl'].cget('text'))
                light_row['lbl'].event_generate('<Button-1>', x=10, y=5)
                app.update()
                assert app.settings['theme'] == 'light' and app._menubar_open_idx is None
                app.event_generate('<Alt-h>')
                app.update()
                assert app._menubar_open_idx == 6
                app.event_generate('<Escape>')
                app.update()
                assert app._menubar_open_idx is None

            # 2. CBZ/CBT UI field labels switch to ComicInfo terminology
            cbz_iid = next(iid for iid, b in app.books.items() if b.format_id == 'cbz')
            app.tree.selection_set(cbz_iid)
            app.on_select()
            app.update()
            assert app.field_lbls['authors'].cget('text') == 'Writer(s)'
            assert app.field_lbls['format'].cget('text') == 'Volume (integer)'
            assert app.field_lbls['series_index'].cget('text') == 'Issue Number'

            # 3. Review Metadata Changes preserves cover_new even if cover_bytes() raises
            ep_books = [b for b in app.books.values() if b.format_id == 'epub']
            b_mod = ep_books[1]
            b_mod.fields['description'] = 'A' * 220
            b_mod.cover_new = b'fake_new_cover'
            b_mod.cover_path = 'cover.png'
            orig_cb = b_mod.cover_bytes
            b_mod.cover_bytes = lambda: (_ for _ in ()).throw(RuntimeError('corrupt orig'))
            dialogs.open_review_all_changes(app)
            app.update()
            assert b_mod.cover_new == b'fake_new_cover', 'Staged cover_new was lost!'
            b_mod.cover_bytes = orig_cb
            app._open_dialogs[-1].destroy()

            # 4. Content Cleanup View Errors dialog opens without TypeError
            dialogs.open_content_cleanup(app)
            app.update()
            cc = app._open_dialogs[-1]
            cc._cleanup_hooks['scan_state']['errors'] = ['broken.epub: ZipError']
            cc._cleanup_hooks['err_btn'].config(state='normal')
            cc._cleanup_hooks['err_btn'].invoke()
            app.update()
            err_dlg = app._open_dialogs[-1]
            assert 'Scan Errors' in err_dlg.title()
            err_dlg.destroy()
            cc.destroy()

            print('REVIEW_GUI_OK')
        finally:
            try:
                app.destroy()
            except Exception:
                pass
    ''')
    cp = subprocess.run([sys.executable, '-c', script], capture_output=True, text=True, timeout=60)
    assert cp.returncode == 0, f'STDOUT:\n{cp.stdout}\nSTDERR:\n{cp.stderr}'
    assert 'REVIEW_GUI_OK' in cp.stdout


# ---------------------------------------------------------------------------
# 8. GenreCatalog PermissionError / Lock Safety + Transient Retry
# ---------------------------------------------------------------------------
def test_genre_catalog_permission_error_never_marks_corrupt_or_renames(tmp_path, monkeypatch):
    import json
    import genres

    gp = tmp_path / 'genres.json'
    orig_data = {'genres': ['Nordic Noir', 'Science Fiction'], 'aliases': {'Sci-Fi': 'Science Fiction'}}
    gp.write_text(json.dumps(orig_data), 'utf-8')

    # 1. Persistent PermissionError on load: MUST NOT set corrupt=True, MUST NOT rename, MUST refuse save overwrite
    real_read_text = Path.read_text

    def _deny_read(self, *args, **kwargs):
        if self == gp:
            raise PermissionError(13, 'Permission denied', str(gp))
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, 'read_text', _deny_read)
    cat = genres.GenreCatalog(path=gp)
    assert cat.corrupt is False
    assert cat.access_error != ''
    assert gp.exists()
    assert not list(tmp_path.glob('*.corrupt*'))
    with pytest.raises(PermissionError, match='Refusing to overwrite'):
        cat.save()
    assert gp.exists() and not list(tmp_path.glob('*.corrupt*'))

    # 2. Transient sharing lock (fails twice, succeeds on 3rd attempt) recovers via retry!
    calls = {'n': 0}

    def _flaky_read(self, *args, **kwargs):
        if self == gp:
            calls['n'] += 1
            if calls['n'] <= 2:
                raise PermissionError(13, 'Sharing violation', str(gp))
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, 'read_text', _flaky_read)
    cat2 = genres.GenreCatalog(path=gp)
    assert cat2.corrupt is False and cat2.access_error == ''
    assert 'Nordic Noir' in cat2.genres
    assert calls['n'] == 3

    # 3. Genuine malformed JSON still sets corrupt=True (distinct from access_error)
    monkeypatch.setattr(Path, 'read_text', real_read_text)
    bad_gp = tmp_path / 'bad_genres.json'
    bad_gp.write_text('{broken json', 'utf-8')
    cat_bad = genres.GenreCatalog(path=bad_gp)
    assert cat_bad.corrupt is True and cat_bad.access_error == ''


# ---------------------------------------------------------------------------
# 9. Content Cleanup Scope Invalidation, Preview Error exact=False, ref_ids Reuse & Aligned/Collapsible UI
# ---------------------------------------------------------------------------
def test_cleanup_scope_invalidation_preview_error_ref_reuse_and_aligned_panel(tmp_path, monkeypatch):
    # 1. ScanConfig includes scope and book_keys
    c1 = content_cleanup.make_scan_config('spam.example', {'scope': 'current', 'book_keys': ('a.epub',)})
    c2 = content_cleanup.make_scan_config('spam.example', {'scope': 'all', 'book_keys': ('a.epub', 'b.epub')})
    assert c1 != c2

    # 2. preview_cleanup_entry MUST NOT report exact=True when XML parsing/transform fails
    bad_ep = _make_epub3(tmp_path / 'malformed_ch.epub', {'ch1.xhtml': '<html xmlns="http://www.w3.org/1999/xhtml"><body><p>unclosed'})
    bk_bad = em.Book(bad_ep)
    prev_bad = content_cleanup.preview_cleanup_entry(bk_bad, 'OEBPS/ch1.xhtml', 'spam.example', {})
    assert prev_bad['exact'] is False
    assert prev_bad['preview_error'] != ''

    # 3. preview_cleanup_entry reuses entry_ref_ids without rescanning all XHTML entries
    paras = ''.join(f'<p>Paragraph number {i}: ordinary book prose with stable surrounding context.</p>\n' for i in range(1, 55))
    long_ch = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Long</title></head><body>\n'
        + paras
        + '<p><a href="https://spam.example/promo">Download from Spam.Example</a></p>\n'
        + '<p>Closing paragraph 56 after the promotional link.</p>\n</body></html>'
    )
    long_ep = _make_epub3(tmp_path / 'long.epub', {'ch1.xhtml': long_ch})
    bk_long = em.Book(long_ep)
    ref_map = {}
    fnds = content_cleanup.scan_epub_content(bk_long, 'spam.example', {}, ref_map_out=ref_map)
    assert len(fnds) == 1

    ref_calls = {'n': 0}
    orig_collect = content_cleanup._collect_internal_referenced_ids

    def _counting_collect(*a, **k):
        ref_calls['n'] += 1
        return orig_collect(*a, **k)

    monkeypatch.setattr(content_cleanup, '_collect_internal_referenced_ids', _counting_collect)
    prev_ok = content_cleanup.preview_cleanup_entry(
        bk_long, 'OEBPS/ch1.xhtml', 'spam.example', {},
        allowed_ids={fnds[0].finding_id},
        entry_ref_ids=ref_map.get('OEBPS/ch1.xhtml', frozenset()),
    )
    assert prev_ok['exact'] is True and prev_ok['preview_error'] == ''
    assert ref_calls['n'] == 0

    # 4. GUI subprocess: Before/After aligned scroll, optional sync scroll, scope invalidation, collapsible panel
    ep2 = _make_epub3(tmp_path / 'second.epub', {'ch1.xhtml': '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>T</title></head><body><p>clean</p></body></html>'})
    cfg = tmp_path / 'cfg_ui'
    cfg.mkdir()
    script = textwrap.dedent(f'''
        import sys
        from pathlib import Path
        sys.path.insert(0, {str(ROOT)!r})
        import epub_metadata as em
        em.configure_paths(config_dir_override=Path({str(cfg)!r}))
        import content_cleanup, dialogs, gui, preview_widget

        app = gui.App(skip_wizard=True)
        try:
            app.geometry('1100x720+40+40')
            app.load_paths([{str(long_ep)!r}, {str(ep2)!r}], async_load=False)
            app.update()

            # Test aligned Before/After + Sync scroll toggle
            bk = next(b for b in app.books.values() if b.path.name == 'long.epub')
            data = content_cleanup.preview_cleanup_entry(bk, 'OEBPS/ch1.xhtml', 'spam.example', {{}})
            win = preview_widget.open_cleanup_preview_window(app, app, data, title_suffix='Long')
            app.update()
            view = next(w for w in win.winfo_children() if isinstance(w, preview_widget.BeforeAfterPreviewFrame))
            b_top = view.before_pane.text.yview()[0]
            a_top = view.after_pane.text.yview()[0]
            assert b_top > 0.3 and a_top > 0.3, f'Before/After not aligned: {{b_top}} vs {{a_top}}'

            # Sync scroll ON -> scrolling Before moves After
            view.sync_var.set(True)
            view.before_pane.text.yview_moveto(0.1)
            app.update()
            assert abs(view.after_pane.text.yview()[0] - view.before_pane.text.yview()[0]) < 0.08

            # Sync scroll OFF -> scrolling Before leaves After independent
            view.sync_var.set(False)
            prev_after = view.after_pane.text.yview()[0]
            view.before_pane.text.yview_moveto(0.6)
            app.update()
            assert abs(view.after_pane.text.yview()[0] - prev_after) < 0.02
            win.destroy()

            # Test Content Cleanup dialog: scope invalidation + collapsible right-side preview panel
            dialogs.open_content_cleanup(app)
            app.update()
            cc = app._open_dialogs[-1]
            h = cc._cleanup_hooks
            h['dom_var'].set('spam.example')
            h['scope'].set('all')
            h['do_scan']()
            app.update()
            assert h['scan_state']['stale'] is False
            assert h['panel_state']['visible'] is False

            # Show & hide collapsible preview panel
            h['toggle_preview_panel']()
            app.update()
            assert h['panel_state']['visible'] is True
            h['toggle_preview_panel']()
            app.update()
            assert h['panel_state']['visible'] is False

            # Changing scope MUST invalidate stale scan and disable Apply
            h['scope'].set('current')
            app.update()
            assert h['scan_state']['stale'] is True
            assert str(h['apply_btn'].cget('state')) == 'disabled'
            cc.destroy()
            print('TARGETED_UI_OK')
        finally:
            try:
                app.destroy()
            except Exception:
                pass
    ''')
    cp2 = subprocess.run([sys.executable, '-c', script], capture_output=True, text=True, timeout=60)
    assert cp2.returncode == 0, f'STDOUT:\n{cp2.stdout}\nSTDERR:\n{cp2.stderr}'
    assert 'TARGETED_UI_OK' in cp2.stdout
