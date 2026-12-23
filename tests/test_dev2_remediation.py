"""Regression tests for dev.2 independent acceptance remediation (D01–D17)."""

from __future__ import annotations

import hashlib
import io
import json
import threading
import zipfile
from pathlib import Path
from unittest import mock

import pytest
from lxml import etree
from PIL import Image, ImageOps

import appearance_service as appsvc
import batch_profiles as bp
import content_editor as cedit
import content_search as csearch
import document_protection as dp
import epub_modernizer as emod
import image_optimizer as iopt
import native_validation as nv
import operations as ops


def _sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _members(p: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(p, 'r') as zf:
        return {n: zf.read(n) for n in zf.namelist()}


def _write_zip(p: Path, data: dict[str, bytes]) -> None:
    with zipfile.ZipFile(p, 'w') as zf:
        ordered = (['mimetype'] if 'mimetype' in data else []) + [k for k in data if k != 'mimetype']
        for k in ordered:
            ct = zipfile.ZIP_STORED if k == 'mimetype' else zipfile.ZIP_DEFLATED
            zf.writestr(k, data[k], compress_type=ct)


def _make_epub(
    path: Path,
    *,
    version: str = '3.0',
    title: str = 'Blue Moon',
    author: str = 'Ana Åberg',
    extra: dict[str, bytes] | None = None,
    body_one: str = '<p id="p1">One <em>FIRST</em> and <em>LATER</em>.</p><p id="ad"><a href="https://example.invalid/one">Buy now</a></p>',
    body_two: str = '<p id="p2"><a href="https://example.invalid/two">Buy now</a></p><p id="keep">Keep me.</p>',
    with_guide: bool = False,
    nested_ncx: bool = False,
) -> Path:
    guide = (
        '<guide><reference type="text" title="Start" href="one.xhtml"/></guide>'
        if with_guide else ''
    )
    ncx_inner = (
        '<navPoint id="n1" playOrder="1"><navLabel><text>Ch 1</text></navLabel><content src="one.xhtml"/>'
        '<navPoint id="n2" playOrder="2"><navLabel><text>Ch 2</text></navLabel><content src="two.xhtml#keep"/></navPoint>'
        '</navPoint>'
        if nested_ncx else
        '<navPoint id="n1" playOrder="1"><navLabel><text>Ch 1</text></navLabel><content src="one.xhtml"/></navPoint>'
    )
    ncx_item = '<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>'
    nav_item = '' if version == '2.0' else '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
    spine_attr = ' toc="ncx"' if version == '2.0' else ''
    opf = (
        f'<package xmlns="http://www.idpf.org/2007/opf" version="{version}" unique-identifier="uid">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
        '<dc:identifier id="uid">urn:uuid:aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa</dc:identifier>'
        f'<dc:title>{title}</dc:title><dc:creator>{author}</dc:creator>'
        '<dc:date>2024-01-01</dc:date><dc:language>en</dc:language>'
        '</metadata>'
        f'<manifest>{ncx_item}{nav_item}'
        '<item id="one" href="one.xhtml" media-type="application/xhtml+xml"/>'
        '<item id="two" href="two.xhtml" media-type="application/xhtml+xml"/>'
        '<item id="css" href="style.css" media-type="text/css"/>'
        '</manifest>'
        f'<spine{spine_attr}><itemref idref="one"/><itemref idref="two"/></spine>{guide}</package>'
    ).encode('utf-8')
    nav = (
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
        '<head><title>Nav</title></head><body><nav epub:type="toc"><ol>'
        '<li><a href="one.xhtml">One</a></li><li><a href="two.xhtml">Two</a></li>'
        '</ol></nav></body></html>'
    ).encode('utf-8')
    ncx = (
        '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">'
        '<head><meta name="dtb:uid" content="urn:uuid:aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"/></head>'
        '<docTitle><text>Book</text></docTitle>'
        f'<navMap>{ncx_inner}</navMap></ncx>'
    ).encode('utf-8')
    one = (
        '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>One</title>'
        f'<link rel="stylesheet" href="style.css"/></head><body>{body_one}</body></html>'
    ).encode('utf-8')
    two = (
        '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Two</title>'
        f'<link rel="stylesheet" href="style.css"/></head><body>{body_two}</body></html>'
    ).encode('utf-8')
    data: dict[str, bytes] = {
        'mimetype': b'application/epub+zip',
        'META-INF/container.xml': (
            b'<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0">'
            b'<rootfiles><rootfile full-path="OEBPS/book.opf" media-type="application/oebps-package+xml"/></rootfiles></container>'
        ),
        'OEBPS/book.opf': opf,
        'OEBPS/toc.ncx': ncx,
        'OEBPS/one.xhtml': one,
        'OEBPS/two.xhtml': two,
        'OEBPS/style.css': b'body { color: #222; background-color: #eee; }\n',
    }
    if version != '2.0':
        data['OEBPS/nav.xhtml'] = nav
    if extra:
        data.update(extra)
    _write_zip(path, data)
    return path


def _profile(*steps: tuple[str, dict]) -> bp.BatchProfile:
    return bp.BatchProfile(
        'remed', 'Remediation', '',
        tuple(bp.ProfileStep(f's{i}', op, op, True, prm) for i, (op, prm) in enumerate(steps, 1)),
    )


def test_d01_sibling_selectors_and_slice_verification(tmp_path):
    ep = _make_epub(tmp_path / 'sib.epub')
    rep = csearch.search_document(ep, 'LATER')
    assert len(rep.matches) == 1
    assert rep.matches[0].spans == (('em[2]', 0, 5),)

    plan = cedit.plan_find_replace(ep, 'LATER', 'FIXED')
    assert len(plan.items) == 1 and plan.items[0].before == 'LATER'
    res = cedit.apply_content_edits(plan, [plan.items[0].edit_id])
    assert res.committed
    root = etree.fromstring(_members(ep)['OEBPS/one.xhtml'])
    assert root.xpath('//*[local-name()="em"]/text()') == ['FIRST', 'FIXED']

    # Ambiguous bare selector must refuse rather than hitting the first sibling
    blk = root.xpath('//*[@id="p1"]')[0]
    with pytest.raises(Exception):
        cedit._locate_selector_node(blk, 'em')


def test_d02_d03_empty_approval_and_readonly_preview(tmp_path):
    ep = _make_epub(tmp_path / 'app.epub')
    before = (_sha256(ep), ep.stat().st_ino, ep.stat().st_mtime_ns)

    # D02: Explicit empty approval applies nothing
    r_empty = bp.execute_batch_profile(
        _profile(('epub.appearance', {'mode': 'forced', 'theme': 'dark', 'chosen_ids': []})),
        [ep],
    ).documents[0]
    assert not r_empty.committed and r_empty.status == 'noop'
    assert (_sha256(ep), ep.stat().st_ino, ep.stat().st_mtime_ns) == before
    assert list(tmp_path.iterdir()) == [ep]

    # D03: Preview Only never replaces file or creates backup
    r_prev = bp.execute_batch_profile(_profile(('epub.appearance', {'mode': 'preview'})), [ep]).documents[0]
    assert not r_prev.committed and not r_prev.backup_path
    assert (_sha256(ep), ep.stat().st_ino, ep.stat().st_mtime_ns) == before
    assert list(tmp_path.iterdir()) == [ep]


def test_d04_d05_mandatory_validation_and_final_cancel(tmp_path, monkeypatch):
    ep = _make_epub(tmp_path / 'val.epub')
    before = _sha256(ep)
    title_step = ('metadata.edit', {'rules': [{'field': 'title', 'op': 'set', 'a': 'Changed'}]})

    # D04: Missing/unconfigured EPUBCheck must refuse without committing
    for eng in ('epubcheck', 'both'):
        r = bp.execute_batch_profile(_profile(title_step, ('validation.native', {'engine': eng})), [ep]).documents[0]
        assert not r.committed and r.status == 'refused' and _sha256(ep) == before

    r_miss = bp.execute_batch_profile(
        _profile(title_step, ('validation.native', {'engine': 'epubcheck', 'epubcheck_jar': str(tmp_path / 'nope.jar')})),
        [ep],
    ).documents[0]
    assert not r_miss.committed and r_miss.status == 'refused' and _sha256(ep) == before

    # D05: Cancellation triggered after candidate validation prevents backup and publication
    cancel = threading.Event()
    real_val = nv.validate_single_document

    def _hook(p, *args, **kw):
        out = real_val(p, *args, **kw)
        if Path(p) != ep:
            cancel.set()
        return out

    monkeypatch.setattr(nv, 'validate_single_document', _hook)
    r_can = bp.execute_batch_profile(
        _profile(title_step, ('validation.native', {'engine': 'native'})),
        [ep], cancel_event=cancel,
    ).documents[0]
    assert cancel.is_set() and not r_can.committed and r_can.status == 'cancelled'
    assert _sha256(ep) == before and r_can.backup_path is None


def test_d06_d07_lossless_jpeg_apng_and_min_ratio(tmp_path):
    # Oriented JPEG must stay untouched under lossless even with max_dimension set
    im = Image.new('RGB', (480, 320), (40, 90, 180))
    jbuf = io.BytesIO()
    exif = im.getexif()
    exif[274] = 6  # Rotate 90 CW
    im.save(jbuf, format='JPEG', quality=95, exif=exif)
    jpeg_raw = jbuf.getvalue()

    # Two-frame APNG (distinct frames so Pillow emits an actual animated PNG) must stay untouched under lossless
    a = Image.new('RGBA', (64, 64), (20, 120, 200, 200))
    b = Image.new('RGBA', (64, 64), (200, 40, 40, 200))
    pbuf = io.BytesIO()
    a.save(pbuf, format='PNG', save_all=True, append_images=[b], duration=[100, 150], loop=0, compress_level=0)
    apng_raw = pbuf.getvalue()
    assert Image.open(io.BytesIO(apng_raw)).n_frames == 2

    ep = _make_epub(
        tmp_path / 'img.epub',
        extra={'OEBPS/photo.jpg': jpeg_raw, 'OEBPS/anim.png': apng_raw},
    )
    before = _sha256(ep)
    rep = iopt.optimize_epub_images(ep, mode='lossless', max_dimension=1600, approve_lossy=False, dry_run=False)
    assert not rep.committed and _sha256(ep) == before
    after = _members(ep)
    assert after['OEBPS/photo.jpg'] == jpeg_raw
    assert Image.open(io.BytesIO(after['OEBPS/anim.png'])).n_frames == 2


def test_d08_d16_direct_writer_protection_and_rights_xml_classification(tmp_path):
    ep = _make_epub(tmp_path / 'rights.epub', extra={'META-INF/rights.xml': b'<rights/>'})
    before = _sha256(ep)
    prot = dp.analyze_protection(ep)
    assert prot.status == dp.PROTECTION_UNKNOWN_ENCRYPTION
    assert prot.confidence == 'inconclusive' and not prot.editable

    with pytest.raises(Exception):
        cedit.plan_remove_element(ep, 'OEBPS/one.xhtml', 'ad')
    with pytest.raises(Exception):
        appsvc.plan_appearance(ep, appsvc.build_config(mode='forced', theme='dark'))
    with pytest.raises(Exception):
        iopt.optimize_epub_images(ep, mode='lossless', dry_run=True)
    assert _sha256(ep) == before

    # Confirmed Adobe ADEPT rights.xml stays confirmed DRM
    ep_adept = _make_epub(
        tmp_path / 'adept.epub',
        extra={'META-INF/rights.xml': b'<rights xmlns="http://ns.adobe.com/adept"><licenseToken/></rights>'},
    )
    pr_adept = dp.analyze_protection(ep_adept)
    assert (pr_adept.status, pr_adept.confidence, pr_adept.editable) == (dp.PROTECTION_DRM, 'confirmed', False)


def test_d09_d10_d12_d13_profile_schema_rename_cleanup_and_idempotence(tmp_path):
    ep = _make_epub(tmp_path / 'prof.epub')
    before = _sha256(ep)

    # D09: non-boolean string "false", wrong schema_version, duplicate step_id must all raise ValueError
    base = _profile(('metadata.edit', {'rules': [{'field': 'title', 'op': 'set', 'a': 'Updated'}]})).to_dict()
    bad_bool = json.loads(json.dumps(base))
    bad_bool['steps'][0]['enabled'] = 'false'
    with pytest.raises(ValueError):
        bp.validate_profile_dict(bad_bool)
    bad_ver = json.loads(json.dumps(base))
    bad_ver['schema_version'] = 99
    with pytest.raises(ValueError):
        bp.validate_profile_dict(bad_ver)
    bad_dup = json.loads(json.dumps(base))
    bad_dup['steps'].append(dict(bad_dup['steps'][0]))
    with pytest.raises(ValueError):
        bp.validate_profile_dict(bad_dup)

    # D10: post-edit rename collision must refuse before any write
    occupied = tmp_path / 'Updated.epub'
    occupied.write_bytes(b'sentinel')
    dry = bp.execute_batch_profile(
        _profile(('metadata.edit', {'rules': [{'field': 'title', 'op': 'set', 'a': 'Updated'}]}), ('file.rename', {'template': '{title}'})),
        [ep], dry_run=True,
    ).documents[0]
    assert dry.final_path.name == 'Updated.epub' and dry.status == 'refused'
    live = bp.execute_batch_profile(
        _profile(('metadata.edit', {'rules': [{'field': 'title', 'op': 'set', 'a': 'Updated'}]}), ('file.rename', {'template': '{title}'})),
        [ep], dry_run=False,
    ).documents[0]
    assert not live.committed and live.status == 'refused'
    assert _sha256(ep) == before and occupied.read_bytes() == b'sentinel'

    # D12: selective cleanup maps uniquely onto candidate and preserves second link
    cparams = {'domains': ['example.invalid'], 'options': {'keep_link_text': False}}
    op = ops.DEFAULT_OPERATION_REGISTRY.get('content.cleanup')
    pl = op.plan(ep, cparams, ops.OperationContext(dry_run=True))
    one_ids = [fid for fid, ch in zip(pl.payload['approved_ids'], pl.changes) if ch.target.endswith('one.xhtml') and fid.startswith('hyperlink:')]
    assert len(one_ids) == 1
    r_clean = bp.execute_batch_profile(
        _profile(('content.cleanup', dict(cparams, approved_ids=one_ids))),
        [ep],
    ).documents[0]
    assert r_clean.committed
    m = _members(ep)
    assert b'Buy now' not in m['OEBPS/one.xhtml'] and b'example.invalid/two' in m['OEBPS/two.xhtml']

    # D13: running the same Forced Theme profile twice returns clean noop without crashing
    style_prof = _profile(('epub.appearance', {'mode': 'forced', 'theme': 'dark'}))
    r1 = bp.execute_batch_profile(style_prof, [ep]).documents[0]
    assert r1.committed
    after_first = _sha256(ep)
    r2 = bp.execute_batch_profile(style_prof, [ep]).documents[0]
    assert not r2.committed and r2.status == 'noop' and _sha256(ep) == after_first


def test_d14_d15_d17_nested_ncx_landmarks_and_sbom(tmp_path):
    ep = _make_epub(tmp_path / 'v2.epub', version='2.0', with_guide=True, nested_ncx=True)
    mplan = emod.evaluate_epub2_modernization(ep)
    assert mplan.eligible
    res = emod.modernize_epub2_to_epub3(mplan, backup=True, validate_native=True)
    assert res.committed
    nav = etree.fromstring(_members(ep)[mplan.nav_entry])
    assert nav.xpath('//*[local-name()="li"]/*[local-name()="ol"]//*[local-name()="a"]/@href') == ['two.xhtml#keep']
    assert nav.xpath('//*[local-name()="nav" and contains(@*, "landmarks")]//*[local-name()="a"]/@href') == ['one.xhtml']

    sbom_path = Path(__file__).resolve().parent.parent / 'packaging' / 'sbom.cdx.json'
    sbom = json.loads(sbom_path.read_text(encoding='utf-8'))
    by_name = {c['name']: c for c in sbom['components']}
    assert 'epub_appearance' in by_name
    assert by_name['epub_appearance']['licenses'][0]['license']['id'] == 'MIT'
    we_role = {p['name']: p['value'] for p in by_name['webencodings']['properties']}['epub-metamanager:role']
    assert we_role == 'direct-runtime'
