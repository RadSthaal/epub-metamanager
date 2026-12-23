"""Stage F regression tests: conservative EPUB repair, image optimization, and EPUB 2 -> 3 modernization."""

from __future__ import annotations

import hashlib
import io
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from PIL import Image

import epub_modernizer as emod
import epub_repair as erep
import image_optimizer as iopt
import operations as ops


def _png_bytes(w: int = 32, h: int = 32, mode: str = 'RGB') -> bytes:
    im = Image.new(mode, (w, h), (30, 120, 200, 180) if mode == 'RGBA' else (30, 120, 200))
    buf = io.BytesIO()
    im.save(buf, format='PNG', compress_level=0)  # uncompressed so lossless optimize yields real savings
    return buf.getvalue()


def _jpeg_bytes(w: int = 200, h: int = 200) -> bytes:
    im = Image.new('RGB', (w, h))
    px = im.load()
    for y in range(h):
        for x in range(w):
            px[x, y] = ((x * 3) % 256, (y * 5) % 256, ((x + y) * 2) % 256)
    buf = io.BytesIO()
    im.save(buf, format='JPEG', quality=95)
    return buf.getvalue()


def _make_epub2(path: Path, *, with_ncx: bool = True, with_cover_meta: bool = True) -> Path:
    meta_cov = '<meta name="cover" content="cov"/>' if with_cover_meta else ''
    ncx_item = '<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>' if with_ncx else ''
    toc_attr = ' toc="ncx"' if with_ncx else ''
    opf = (
        '<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="uid">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
        '<dc:identifier id="uid">urn:uuid:55555555-5555-5555-5555-555555555555</dc:identifier>'
        '<dc:title>Classic Book</dc:title><dc:creator>Ada</dc:creator><dc:language>en</dc:language>'
        f'{meta_cov}</metadata>'
        '<manifest>'
        f'{ncx_item}'
        '<item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/>'
        '<item id="cov" href="cover.png" media-type="image/png"/>'
        f'</manifest><spine{toc_attr}><itemref idref="ch1"/></spine></package>'
    )
    ncx = (
        '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">'
        '<head><meta name="dtb:uid" content="urn:uuid:55555555-5555-5555-5555-555555555555"/></head>'
        '<docTitle><text>Classic Book</text></docTitle>'
        '<navMap><navPoint id="n1" playOrder="1"><navLabel><text>Chapter 1</text></navLabel>'
        '<content src="ch1.xhtml"/></navPoint></navMap></ncx>'
    )
    ch1 = (
        '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Ch1</title></head>'
        '<body><h1>Chapter 1</h1><p>Body text.</p><img src="cover.png" alt="Cover"/></body></html>'
    )
    with zipfile.ZipFile(path, 'w') as zf:
        zf.writestr('mimetype', 'application/epub+zip', zipfile.ZIP_STORED)
        zf.writestr(
            'META-INF/container.xml',
            '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0">'
            '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>',
        )
        zf.writestr('OEBPS/content.opf', opf)
        if with_ncx:
            zf.writestr('OEBPS/toc.ncx', ncx)
        zf.writestr('OEBPS/ch1.xhtml', ch1)
        zf.writestr('OEBPS/cover.png', _png_bytes(64, 64))
    return path


def test_stage_f_modules_are_gui_independent():
    code = "import sys, epub_repair, image_optimizer, epub_modernizer; assert 'tkinter' not in sys.modules"
    p = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True)
    assert p.returncode == 0, p.stderr or p.stdout


def test_epub_repair_all_six_conservative_fixes(tmp_path):
    ep = tmp_path / 'broken.epub'
    png = _png_bytes(8, 8)
    with zipfile.ZipFile(ep, 'w') as zf:
        # Intentionally put container.xml before mimetype (mimetype_order)
        zf.writestr(
            'META-INF/container.xml',
            '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0">'
            '<rootfiles><rootfile full-path="package.opf" media-type="application/oebps-package+xml"/></rootfiles></container>',
        )
        zf.writestr('mimetype', 'application/epub+zip', zipfile.ZIP_DEFLATED)
        zf.writestr(
            'package.opf',
            '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">'
            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
            '<dc:identifier id="uid">urn:uuid:66666666-6666-6666-6666-666666666666</dc:identifier>'
            '<dc:title>Repair</dc:title><dc:language>en</dc:language></metadata>'
            '<manifest>'
            '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
            '<item id="one" href="one.xhtml" media-type="application/xhtml+xml"/>'
            '<item id="two" href="two.xhtml" media-type="application/xhtml+xml"/>'
            '<item id="dot" href="dot.png" media-type="image/jpeg"/>'  # wrong media-type!
            '</manifest><spine><itemref idref="one"/><itemref idref="TWO"/></spine></package>',  # case idref!
        )
        zf.writestr(
            'nav.xhtml',
            '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
            '<head><title>Nav</title></head><body><nav epub:type="toc"><ol>'
            '<li><a href="two.xhtml#nex">Next</a></li></ol></nav></body></html>',  # broken prefix frag!
        )
        zf.writestr(
            'one.xhtml',
            '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>One</title></head>'
            '<body><img src="Dot.png" alt="d"/><span/></body></html>',  # case link + empty span!
        )
        zf.writestr(
            'two.xhtml',
            '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Two</title></head>'
            '<body><h1 id="next">Two</h1></body></html>',
        )
        zf.writestr('dot.png', png)

    plan = erep.plan_epub_repairs(ep)
    kinds = {p.kind for p in plan.proposals}
    assert kinds == {
        'mimetype_order',
        'media_type_mismatch',
        'case_spine_idref',
        'case_broken_link',
        'broken_toc_fragment',
        'empty_inline_shell',
    }
    res = erep.apply_epub_repairs(plan, [p.repair_id for p in plan.proposals], backup=True, validate_native=True)
    assert res.committed and res.backup_path is not None
    with zipfile.ZipFile(ep) as z:
        assert z.namelist()[0] == 'mimetype'
        assert z.getinfo('mimetype').compress_type == zipfile.ZIP_STORED
        assert b'image/png' in z.read('package.opf')
        assert b'idref="two"' in z.read('package.opf')
        assert b'src="dot.png"' in z.read('one.xhtml')
        assert b'<span/>' not in z.read('one.xhtml')
        assert b'#next' in z.read('nav.xhtml')


def test_resource_analysis_and_image_optimization_modes(tmp_path):
    ep = tmp_path / 'img.epub'
    big_png = _png_bytes(160, 160)
    big_jpg = _jpeg_bytes(240, 240)
    with zipfile.ZipFile(ep, 'w') as zf:
        zf.writestr('mimetype', 'application/epub+zip', zipfile.ZIP_STORED)
        zf.writestr(
            'META-INF/container.xml',
            '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0">'
            '<rootfiles><rootfile full-path="package.opf" media-type="application/oebps-package+xml"/></rootfiles></container>',
        )
        zf.writestr(
            'package.opf',
            '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">'
            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
            '<dc:identifier id="uid">urn:uuid:77777777-7777-7777-7777-777777777777</dc:identifier>'
            '<dc:title>Images</dc:title><dc:language>en</dc:language></metadata>'
            '<manifest>'
            '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
            '<item id="c1" href="c1.xhtml" media-type="application/xhtml+xml"/>'
            '<item id="p1" href="a.png" media-type="image/png"/>'
            '<item id="j1" href="b.jpg" media-type="image/jpeg"/>'
            '<item id="bg" href="bg.png" media-type="image/png"/>'
            '<item id="css" href="s.css" media-type="text/css"/>'
            '</manifest><spine><itemref idref="c1"/></spine></package>',
        )
        zf.writestr('nav.xhtml', '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>N</title></head><body><nav epub:type="toc" xmlns:epub="http://www.idpf.org/2007/ops"><ol><li><a href="c1.xhtml">1</a></li></ol></nav></body></html>')
        zf.writestr('c1.xhtml', '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>C1</title></head><body><img src="a.png" alt="a"/><img src="b.jpg" alt="b"/></body></html>')
        zf.writestr('s.css', 'body { background: url("bg.png"); }')
        zf.writestr('a.png', big_png)
        zf.writestr('dup.png', big_png)
        zf.writestr('bg.png', big_png)
        zf.writestr('b.jpg', big_jpg)

    ana = iopt.analyze_epub_resources(ep)
    assert 'bg.png' in ana.referenced
    assert any('a.png' in g and 'dup.png' in g for g in ana.duplicate_groups)

    # Lossless dry-run & commit
    r_ll = iopt.optimize_epub_images(ep, mode='lossless', dry_run=True)
    assert r_ll.changed_count >= 1 and r_ll.bytes_saved > 0 and not r_ll.committed
    r_ll_live = iopt.optimize_epub_images(ep, mode='lossless', dry_run=False, backup=True)
    assert r_ll_live.committed and r_ll_live.bytes_saved > 0

    # Modern/WebP requires explicit approve_lossy=True
    with pytest.raises(Exception):
        iopt.optimize_epub_images(ep, mode='modern', approve_lossy=False)
    r_webp = iopt.optimize_epub_images(ep, mode='modern', quality=60, approve_lossy=True, dry_run=False, backup=True)
    assert r_webp.committed and any('WebP' in w for w in r_webp.warnings)
    with zipfile.ZipFile(ep) as z:
        assert 'b.webp' in z.namelist()
        assert b'b.webp' in z.read('c1.xhtml')
        assert b'image/webp' in z.read('package.opf')


def test_epub2_modernization_preserves_ncx_and_content(tmp_path):
    ep = _make_epub2(tmp_path / 'classic.epub')
    with zipfile.ZipFile(ep) as z:
        orig_ch1 = z.read('OEBPS/ch1.xhtml')
        orig_ncx = z.read('OEBPS/toc.ncx')

    mplan = emod.evaluate_epub2_modernization(ep)
    assert mplan.eligible
    res = emod.modernize_epub2_to_epub3(mplan, backup=True, validate_native=True)
    assert res.committed and res.backup_path is not None
    with zipfile.ZipFile(ep) as z:
        assert z.read('OEBPS/ch1.xhtml') == orig_ch1
        assert z.read('OEBPS/toc.ncx') == orig_ncx
        opf = z.read('OEBPS/content.opf').decode('utf-8')
        assert 'version="3.0"' in opf
        assert 'dcterms:modified' in opf
        assert 'properties="cover-image"' in opf
        assert 'properties="nav"' in opf
        assert res.nav_entry in z.namelist()

    # Re-evaluating modernized EPUB must report already EPUB 3
    assert not emod.evaluate_epub2_modernization(ep).eligible
    assert {'epub.repair', 'epub.optimize_images', 'epub.modernize', 'metadata.normalize', 'file.rename'}.issubset(
        set(ops.DEFAULT_OPERATION_REGISTRY.ids())
    )
