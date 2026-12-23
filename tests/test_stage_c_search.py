"""Stage C regression tests: Shared Content Search engine and exact M2 oracle verification."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

import content_search as csearch
import operations as ops


def _make_search_epub(path: Path) -> Path:
    one = (
        '<html xmlns="http://www.w3.org/1999/xhtml"><body>'
        '<h1 id="start">Orbit</h1>'
        '<p id="a">One <em>blue <strong>mo</strong>on</em> &amp; <a href="two.xhtml#next">star</a>!</p>'
        '<p id="b">Cafe\u0301 Stra\u00dfe   sky</p>'
        '<p id="c" dir="rtl">\u0633\u0644\u0627\u0645 \u6d77\u6708</p>'
        '<p id="d">Echo Echo</p>'
        '<p hidden="hidden">Echo</p>'
        '<p>North</p><p>South</p>'
        '</body></html>'
    )
    two = (
        '<html xmlns="http://www.w3.org/1999/xhtml"><body>'
        '<h1 id="next">Return</h1><p id="e">Echo</p>'
        '</body></html>'
    )
    with zipfile.ZipFile(path, 'w') as zf:
        zf.writestr('mimetype', 'application/epub+zip', zipfile.ZIP_STORED)
        zf.writestr(
            'META-INF/container.xml',
            '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0">'
            '<rootfiles><rootfile full-path="package.opf" media-type="application/oebps-package+xml"/></rootfiles></container>',
        )
        zf.writestr(
            'package.opf',
            '<package xmlns="http://www.idpf.org/opf" version="3.0" unique-identifier="uid">'
            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
            '<dc:identifier id="uid">urn:uuid:16d65ea2-5187-4468-83de-182435e25aeb</dc:identifier>'
            '<dc:title>Search</dc:title><dc:language>en</dc:language></metadata>'
            '<manifest><item id="one" href="one.xhtml" media-type="application/xhtml+xml"/>'
            '<item id="two" href="two.xhtml" media-type="application/xhtml+xml"/></manifest>'
            '<spine><itemref idref="one"/><itemref idref="two"/></spine></package>',
        )
        zf.writestr('one.xhtml', one)
        zf.writestr('two.xhtml', two)
    return path


def test_content_search_is_gui_independent():
    code = "import sys, content_search; assert 'tkinter' not in sys.modules"
    p = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True)
    assert p.returncode == 0, p.stderr or p.stdout


def test_search_exact_unicode_nfc_casefold_and_spans(tmp_path):
    ep = _make_search_epub(tmp_path / 'search.epub')

    # Inline nested tags + entities
    r1 = csearch.search_document(ep, 'blue moon & star!')
    assert len(r1.matches) == 1
    assert r1.matches[0].paragraph == 'a'
    assert r1.matches[0].spans == (
        ('em', 0, 5), ('em/strong', 0, 2), ('em/strong:tail', 0, 2),
        ('em:tail', 0, 3), ('a', 0, 4), ('a:tail', 0, 1),
    )

    # NFD source ('Cafe\u0301') matched by NFC uppercase query ('CAFÉ')
    r2 = csearch.search_document(ep, 'CAF\u00c9')
    assert len(r2.matches) == 1
    assert r2.matches[0].paragraph == 'b'
    assert r2.matches[0].spans == (('.', 0, 5),)

    # ß -> ss casefold + collapsed whitespace
    r3 = csearch.search_document(ep, 'strasse sky')
    assert len(r3.matches) == 1
    assert r3.matches[0].paragraph == 'b'
    assert r3.matches[0].spans == (('.', 6, 18),)

    # RTL & CJK
    assert csearch.search_document(ep, '\u0633\u0644\u0627\u0645').matches[0].spans == (('.', 0, 4),)
    assert csearch.search_document(ep, '\u6d77\u6708').matches[0].spans == (('.', 5, 7),)

    # Hidden paragraph excluded; non-overlapping Echo counts
    r_echo = csearch.search_document(ep, 'Echo')
    assert len(r_echo.matches) == 3
    assert [(m.entry, m.paragraph, m.spans) for m in r_echo.matches] == [
        ('one.xhtml', 'd', (('.', 0, 4),)),
        ('one.xhtml', 'd', (('.', 5, 9),)),
        ('two.xhtml', 'e', (('.', 0, 4),)),
    ]

    # Paragraph boundary non-crossing & absent triple repeat
    assert len(csearch.search_document(ep, 'North South').matches) == 0
    assert len(csearch.search_document(ep, 'Echo Echo Echo').matches) == 0


def test_search_against_m2_oracle_if_present():
    import os
    raw = (os.environ.get('METAMANAGER_M2_ZIP') or '').strip()
    m2_zip = Path(raw) if raw else None
    if m2_zip is None or not m2_zip.is_file():
        pytest.skip('External M2 verification archive not supplied (set METAMANAGER_M2_ZIP)')
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        with zipfile.ZipFile(m2_zip) as z:
            with zipfile.ZipFile(io.BytesIO(z.read('MetaManager-v1-milestone2-verification.zip'))) as m2:
                m2.extractall(tdp)
        oracle = json.loads((tdp / 'm2' / 'fixtures' / 'search.json').read_text(encoding='utf-8'))
        ep = tdp / 'm2' / 'fixtures' / 'search.epub'
        observed = []
        seen_q = []
        for row in oracle['matches']:
            if row['query'] not in seen_q:
                seen_q.append(row['query'])
                rep = csearch.search_document(ep, row['query'])
                observed.extend(m.to_oracle_dict() for m in rep.matches)
        assert observed == oracle['matches']
        for absent in oracle['absent']:
            assert csearch.search_document(ep, absent).matches == ()


def test_search_options_fb2_comic_cancel_and_operation(tmp_path):
    ep = _make_search_epub(tmp_path / 's.epub')
    assert len(csearch.search_document(ep, 'ECHO', csearch.SearchOptions(case_sensitive=True)).matches) == 0
    assert len(csearch.search_document(ep, 'Ech', csearch.SearchOptions(whole_word=True)).matches) == 0
    assert len(csearch.search_document(ep, r'Ec.o', csearch.SearchOptions(regex=True)).matches) == 3
    assert 'Invalid regex' in csearch.search_document(ep, '[bad', csearch.SearchOptions(regex=True)).error
    assert csearch.search_document(ep, 'Echo', cancel=lambda: True).cancelled

    fb2 = tmp_path / 'story.fb2'
    fb2.write_bytes(
        b'<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
        b'<body><section><p>Stardust journey</p></section></body></FictionBook>'
    )
    assert len(csearch.search_document(fb2, 'stardust').matches) == 1

    cbz = tmp_path / 'comic.cbz'
    with zipfile.ZipFile(cbz, 'w') as zf:
        zf.writestr('001.jpg', b'img')
        zf.writestr('ComicInfo.xml', '<ComicInfo><Title>Galactic Dawn</Title><Summary>Starship adventure</Summary></ComicInfo>')
    assert len(csearch.search_document(cbz, 'starship').matches) == 1

    op = ops.DEFAULT_OPERATION_REGISTRY.get('content.search')
    ctx = ops.OperationContext(dry_run=False)
    plan = op.plan(ep, {'query': 'Echo'}, ctx)
    res = op.apply(ep, plan, ctx)
    assert res.status == 'applied' and len(res.data['report']['matches']) == 3
