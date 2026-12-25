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
    assert dry.status == 'refused' and not dry.committed and 'Updated.epub' in dry.summary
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


def test_d12_multi_occurrence_shift_and_intervening_mutation_refusal(tmp_path):
    link = '<a href="https://example.invalid/promo">Buy now</a>'
    ep = _make_epub(
        tmp_path / 'shift.epub',
        body_one=f'<p id="ad">A {link} B {link} C {link}</p>',
        body_two='<p id="keep">Keep me.</p>',
    )
    before = _sha256(ep)
    params = {'domains': ['example.invalid'], 'options': {'keep_link_text': False}}
    op = ops.DEFAULT_OPERATION_REGISTRY.get('content.cleanup')
    pl = op.plan(ep, params, ops.OperationContext(dry_run=True))
    ids = [fid for fid in pl.payload['approved_ids'] if fid.startswith('hyperlink:')]
    assert len(ids) == 3

    # Coalesced same-config steps remove A and B while keeping C intact
    prof_same = _profile(
        ('content.cleanup', dict(params, approved_ids=[ids[0]])),
        ('content.cleanup', dict(params, approved_ids=[ids[1]])),
    )
    r_same = bp.execute_batch_profile(prof_same, [ep]).documents[0]
    assert r_same.committed
    ad = etree.fromstring(_members(ep)['OEBPS/one.xhtml']).xpath('//*[@id="ad"]')[0]
    assert len(ad) == 1 and ad[0].text == 'Buy now' and (ad.text or '').rstrip().endswith('C')

    # Intervening structural mutation (different-config cleanup or find/replace) refuses second explicit-ID cleanup
    ep2 = _make_epub(
        tmp_path / 'shift_refuse.epub',
        body_one=f'<p id="p1">Intro phrase.</p><p id="ad">A {link} B {link} C {link}</p>',
        body_two='<p id="keep">Keep me.</p>',
    )
    before2 = _sha256(ep2)
    pl2 = op.plan(ep2, params, ops.OperationContext(dry_run=True))
    ids2 = [fid for fid in pl2.payload['approved_ids'] if fid.startswith('hyperlink:')]
    prof_intervening = _profile(
        ('content.find_replace', {'query': 'Intro phrase.', 'replacement': 'Changed intro.'}),
        ('content.cleanup', dict(params, approved_ids=[ids2[1]])),
    )
    r_ref = bp.execute_batch_profile(prof_intervening, [ep2]).documents[0]
    assert r_ref.status == 'refused' and not r_ref.committed
    assert _sha256(ep2) == before2


@pytest.mark.parametrize('dry', [True, False])
def test_d10_cross_batch_post_edit_rename_collision(tmp_path, dry):
    a = _make_epub(tmp_path / 'book_a.epub', title='First Title')
    b = _make_epub(tmp_path / 'book_b.epub', title='Second Title')
    before = {p.name: _sha256(p) for p in (a, b)}
    prof = _profile(
        ('metadata.edit', {'rules': [{'field': 'title', 'op': 'set', 'a': 'Updated'}]}),
        ('file.rename', {'template': '{title}'}),
    )
    pfs = bp.preflight_batch_profile(prof, [a, b])
    assert all(not pf.allowed and 'Duplicate rename destination' in pf.reason for pf in pfs)
    rep = bp.execute_batch_profile(prof, [a, b], dry_run=dry)
    assert all(d.status == 'refused' and not d.committed for d in rep.documents)
    assert {p.name: _sha256(p) for p in tmp_path.glob('*.epub')} == before


@pytest.mark.parametrize('engine', ['epubcheck', 'both'])
def test_d04_registry_reports_unavailable_epubcheck(tmp_path, engine):
    ep = _make_epub(tmp_path / 'val.epub')
    before = _sha256(ep)
    op = ops.DEFAULT_OPERATION_REGISTRY.get('validation.native')
    ctx = ops.OperationContext(dry_run=False)
    pl = op.plan(ep, {'engine': engine, 'epubcheck_jar': str(tmp_path / 'missing.jar')}, ctx)
    res = op.apply(ep, pl, ctx)
    assert not res.committed and _sha256(ep) == before
    assert res.status in ('unavailable', 'refused', 'error')
    assert 'epubcheck' in res.summary.lower()


def test_d16_missing_font_obfuscation_resource_inconclusive(tmp_path):
    enc = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container" '
        'xmlns:enc="http://www.w3.org/2001/04/xmlenc#">'
        '<enc:EncryptedData>'
        '<enc:EncryptionMethod Algorithm="http://www.idpf.org/2008/embedding"/>'
        '<enc:CipherData><enc:CipherReference URI="OEBPS/absent.bin"/></enc:CipherData>'
        '</enc:EncryptedData></encryption>'
    ).encode('utf-8')
    ep = _make_epub(tmp_path / 'missing_font.epub', extra={'META-INF/encryption.xml': enc})
    before = _sha256(ep)
    r = dp.analyze_protection(ep)
    assert _sha256(ep) == before
    assert r.status == dp.PROTECTION_FONT_OBFUSCATION
    assert r.confidence == 'inconclusive' and r.editable
    assert 'absent.bin' in ' '.join(r.notes)


@pytest.mark.parametrize('case', ['new', 'failed', 'cancelled', 'same'])
def test_modernize_epubcheck_gate(tmp_path, monkeypatch, case):
    import dialogs
    ep = _make_epub(tmp_path / 'mod_v2.epub', version='2.0', with_guide=True, nested_ncx=True)
    before = _sha256(ep)
    fake_jar = tmp_path / 'fake.jar'
    fake_jar.write_bytes(b'jar')

    def fake_cli(path, jar, **kw):
        v = etree.fromstring(_members(Path(path))['OEBPS/book.opf']).get('version')
        if v.startswith('3') and case in ('failed', 'cancelled'):
            return {'ok': False, 'cancelled': (case == 'cancelled'), 'error': 'synthetic error'}
        count = 1 if (case == 'same' or v.startswith('3')) else 0
        return {
            'ok': True,
            'tool_version': 'SIMULATED',
            'counts': {'ERROR': count},
            'diagnostics': [{'code': 'HTM-004', 'path': 'OEBPS/one.xhtml', 'severity': 'ERROR', 'message': 'DOCTYPE'}] * count,
        }

    monkeypatch.setattr(dialogs, 'run_epubcheck_cli', fake_cli)
    mplan = emod.evaluate_epub2_modernization(ep)
    assert mplan.eligible
    if case == 'same':
        res = emod.modernize_epub2_to_epub3(
            mplan, backup=True, validate_native=True,
            epubcheck_jar=str(fake_jar), reject_new_errors=True,
        )
        assert res.committed and res.backup_path is not None
    else:
        with pytest.raises(Exception):
            emod.modernize_epub2_to_epub3(
                mplan, backup=True, validate_native=True,
                epubcheck_jar=str(fake_jar), reject_new_errors=True,
            )
        assert _sha256(ep) == before


@pytest.mark.parametrize('dry', [True, False])
def test_d10_cleanup_publisher_converging_rename_preflight(tmp_path, dry):
    a = _make_epub(tmp_path / 'pub_a.epub', title='Title 0')
    b = _make_epub(tmp_path / 'pub_b.epub', title='Title 1')
    for idx, p in enumerate((a, b)):
        d = _members(p)
        pub = f'<dc:publisher>Press https://example.invalid/{idx}</dc:publisher>'.encode('utf-8')
        d['OEBPS/book.opf'] = d['OEBPS/book.opf'].replace(b'</metadata>', pub + b'</metadata>')
        _write_zip(p, d)
    before = {p.name: _sha256(p) for p in (a, b)}
    prof = _profile(
        ('content.cleanup', {'domains': ['example.invalid'], 'options': {'clean_metadata': True}}),
        ('file.rename', {'template': '{publisher}'}),
    )
    pfs = bp.preflight_batch_profile(prof, [a, b])
    assert all(not pf.allowed and 'Duplicate rename destination' in pf.reason for pf in pfs)
    rep = bp.execute_batch_profile(prof, [a, b], dry_run=dry)
    assert all(doc.status == 'refused' and not doc.committed for doc in rep.documents)
    assert {p.name: _sha256(p) for p in tmp_path.glob('*.epub')} == before


def test_d10_multiple_enabled_rename_steps_rejected(tmp_path):
    a = _make_epub(tmp_path / 'r1.epub', title='Alpha')
    b = _make_epub(tmp_path / 'r2.epub', title='Beta')
    prof = _profile(
        ('file.rename', {'template': '{title}'}),
        ('file.rename', {'template': '{year}'}),
    )
    with pytest.raises(ValueError, match='more than one enabled file.rename'):
        bp.validate_profile_dict(prof.to_dict())
    pfs = bp.preflight_batch_profile(prof, [a, b])
    assert all(not pf.allowed and 'multiple enabled file.rename' in pf.reason for pf in pfs)


@pytest.mark.parametrize('op_id', ['content.find_replace', 'epub.repair', 'epub.modernize'])
def test_require_epubcheck_preserved_and_enforced_in_operations(tmp_path, op_id):
    if op_id == 'epub.modernize':
        ep = _make_epub(tmp_path / 'req_ec.epub', version='2.0', with_guide=True)
        params = {'validate_native': True, 'require_epubcheck': True, 'epubcheck_jar': '', 'reject_new_errors': True}
    elif op_id == 'epub.repair':
        ep = _make_epub(tmp_path / 'req_ec.epub', extra={'OEBPS/cover.png': b'\x89PNG\r\n\x1a\n'})
        d = _members(ep)
        d['OEBPS/book.opf'] = d['OEBPS/book.opf'].replace(
            b'</manifest>',
            b'<item id="cov" href="cover.png" media-type="image/jpeg"/></manifest>',
        )
        _write_zip(ep, d)
        params = {'validate_native': True, 'require_epubcheck': True, 'epubcheck_jar': ''}
    else:
        ep = _make_epub(tmp_path / 'req_ec.epub')
        params = {'query': 'FIRST', 'replacement': 'SECOND', 'validate_native': True, 'require_epubcheck': True, 'epubcheck_jar': ''}
    before = _sha256(ep)
    op = ops.DEFAULT_OPERATION_REGISTRY.get(op_id)
    ctx = ops.OperationContext(dry_run=False, backup=False, settings={})
    pl = op.plan(ep, params, ctx)
    res = op.apply(ep, pl, ctx)
    assert not res.committed and res.status in ('error', 'refused', 'unavailable')
    assert 'epubcheck' in res.summary.lower()
    assert _sha256(ep) == before


def test_document_preview_chapter_title_fallbacks(tmp_path):
    import document_preview as dprev

    # EPUB 2 with NCX label fallback
    v2 = _make_epub(tmp_path / 'ncx_titles.epub', version='2.0', nested_ncx=True)
    sess2 = dprev.DocumentPreviewSession(v2)
    try:
        assert sess2.sections[0].title == 'Ch 1'
        assert sess2.sections[0].resource_path == 'OEBPS/one.xhtml'
        assert sess2.sections[1].title == 'Ch 2'
    finally:
        sess2.close()

    # EPUB 3 without nav labels: falls back to XHTML heading / <title>
    v3 = _make_epub(
        tmp_path / 'heading_titles.epub',
        version='3.0',
        body_one='<h1>Opening Chapter</h1><p>Text.</p>',
    )
    d = _members(v3)
    d.pop('OEBPS/toc.ncx', None)
    d['OEBPS/book.opf'] = d['OEBPS/book.opf'].replace(
        b'<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>', b'',
    )
    d['OEBPS/nav.xhtml'] = (
        b'<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
        b'<head><title>Nav</title></head><body><nav epub:type="toc"><ol></ol></nav></body></html>'
    )
    _write_zip(v3, d)
    sess3 = dprev.DocumentPreviewSession(v3)
    try:
        assert sess3.sections[0].title == 'Opening Chapter'
        assert sess3.sections[0].resource_path == 'OEBPS/one.xhtml'
        assert sess3.sections[1].title == 'Two'
    finally:
        sess3.close()


