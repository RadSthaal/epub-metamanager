"""Cross-operation regression tests for corrective design contracts (B1, B2, R1, R2, R3, packaging)."""

from __future__ import annotations

import hashlib
import io
import json
import shutil
import threading
import zipfile
from pathlib import Path

import pytest
from lxml import etree as ET
from PIL import Image

import appearance_service as appsvc
import batch_profiles as bp
import epub_repair as erep
import image_optimizer as iopt
import native_validation as nv
import operations as ops
import persistence as tx

ROOT = Path(__file__).resolve().parents[1]
OFFICIAL_EPUBCHECK_JAR = ROOT / '.tools' / 'epubcheck' / 'epubcheck-5.4.0' / 'epubcheck.jar'


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _members(path: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(path, 'r') as zf:
        return {n: zf.read(n) for n in zf.namelist()}


def _write_zip(path: Path, members: dict[str, bytes], *, compresslevel: int = 6) -> Path:
    with zipfile.ZipFile(path, 'w') as zf:
        for name, data in members.items():
            zi = zipfile.ZipInfo(name, (2025, 1, 1, 0, 0, 0))
            ct = zipfile.ZIP_STORED if name == 'mimetype' else zipfile.ZIP_DEFLATED
            zf.writestr(zi, data, compress_type=ct, compresslevel=compresslevel)
    return path


def _make_epub(
    path: Path,
    *,
    css: bytes = b'body { color: #222; background-color: #fff; }\n',
    css_mt: str = 'text/css',
    include_jpeg: bool = False,
    compresslevel: int = 6,
) -> Path:
    img_buf = io.BytesIO()
    im = Image.new('RGBA', (240, 240), (30, 120, 200, 255))
    for y in range(0, 240, 8):
        for x in range(0, 240, 8):
            if (x + y) % 16 == 0:
                im.putpixel((x, y), (220, 60, 40, 255))
    im.save(img_buf, format='PNG', compress_level=0)
    png_bytes = img_buf.getvalue()

    extra_manifest = ''
    extra_img_tag = ''
    members: dict[str, bytes] = {}
    if include_jpeg:
        jpg_buf = io.BytesIO()
        im.convert('RGB').save(jpg_buf, format='JPEG', quality=99)
        members['OEBPS/photo.jpg'] = jpg_buf.getvalue()
        extra_manifest = '<item id="photo" href="photo.jpg" media-type="image/jpeg"/>'
        extra_img_tag = '<p><img src="photo.jpg" alt="Photo"/></p>'

    opf = (
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
        '<dc:identifier id="uid">urn:uuid:11111111-2222-3333-4444-555555555555</dc:identifier>'
        '<dc:title>Design Book</dc:title><dc:language>en</dc:language>'
        '</metadata><manifest>'
        '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
        '<item id="one" href="one.xhtml" media-type="application/xhtml+xml"/>'
        f'<item id="css" href="style.css" media-type="{css_mt}"/>'
        '<item id="art" href="art.png" media-type="image/png"/>'
        f'{extra_manifest}'
        '</manifest><spine><itemref idref="one"/></spine></package>'
    ).encode('utf-8')
    nav = (
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
        '<head><title>Nav</title></head><body><nav epub:type="toc"><ol>'
        '<li><a href="one.xhtml">One</a></li></ol></nav></body></html>'
    ).encode('utf-8')
    ch = (
        '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>One</title>'
        '<link rel="stylesheet" href="style.css"/></head>'
        f'<body><h1>One</h1><p>Hello world.</p><p><img src="art.png" alt="Art"/></p>{extra_img_tag}</body></html>'
    ).encode('utf-8')
    ordered = {
        'mimetype': b'application/epub+zip',
        'META-INF/container.xml': (
            b'<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0">'
            b'<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>'
        ),
        'OEBPS/content.opf': opf,
        'OEBPS/nav.xhtml': nav,
        'OEBPS/one.xhtml': ch,
        'OEBPS/style.css': css,
        'OEBPS/art.png': png_bytes,
    }
    ordered.update(members)
    return _write_zip(path, ordered, compresslevel=compresslevel)


def test_b2_require_target_and_image_snapshot_binding(tmp_path):
    a = _make_epub(tmp_path / 'a.epub')
    b = tmp_path / 'b.epub'
    shutil.copyfile(a, b)
    assert _sha256(a) == _sha256(b)

    snap_a = tx.Snapshot.read(a)
    assert ops.require_target(a, snap_a) == snap_a
    with pytest.raises(tx.IntegrityError):
        ops.require_target(b, snap_a)
    with pytest.raises(tx.IntegrityError):
        ops.require_target(a, None)

    cfg = iopt.normalize_optimize_options(mode='lossless')
    before_a, before_b = _sha256(a), _sha256(b)
    with pytest.raises(tx.IntegrityError, match='Target or revision'):
        iopt.optimize_epub_images(b, dry_run=False, expected_snapshot=snap_a, expected_options=cfg, **cfg)
    assert _sha256(a) == before_a and _sha256(b) == before_b
    assert not list(tmp_path.glob('*.bak*'))

    # Registry rejects wrong target copy and tampered params as 'refused'
    op = ops.ImageOptimizeOperation()
    ctx = ops.OperationContext()
    plan = op.plan(a, {'mode': 'lossless'}, ctx)
    assert plan.reviewed_effects
    res_wrong = op.apply(b, plan, ctx)
    assert res_wrong.status == 'refused' and not res_wrong.committed
    plan.payload['params']['quality'] = 33
    res_tampered = op.apply(a, plan, ctx)
    assert res_tampered.status == 'refused' and not res_tampered.committed
    assert _sha256(a) == before_a and _sha256(b) == before_b


def test_b1_exact_image_resources_and_duplicate_entry_refusal(tmp_path):
    p = _make_epub(tmp_path / 'mixed.epub', include_jpeg=True)
    snap = tx.Snapshot.read(p)
    cfg = iopt.normalize_optimize_options(mode='custom', quality=82, max_dimension=None, allow_webp=False, approve_lossy=True)
    rep = iopt.optimize_epub_images(p, dry_run=True, expected_snapshot=snap, **cfg)
    assert {k[0] for k in rep.resource_keys} == {'OEBPS/art.png', 'OEBPS/photo.jpg'}

    # Empty, subset, altered digest, superset, reversed consent, and missing snapshot all refuse
    for bad_keys, bad_snap, bad_cfg in [
        ((), snap, cfg),
        (rep.resource_keys[:1], snap, cfg),
        ((rep.resource_keys[0][:3] + ('0' * 64,) + rep.resource_keys[0][4:], rep.resource_keys[1]), snap, cfg),
        (rep.resource_keys + rep.resource_keys[:1], snap, cfg),
        (rep.resource_keys, None, cfg),
        (rep.resource_keys, snap, dict(cfg, approve_lossy=False)),
    ]:
        with pytest.raises(tx.IntegrityError):
            iopt.optimize_epub_images(
                p, dry_run=False, expected_snapshot=bad_snap,
                expected_options=cfg, expected_resources=bad_keys, **bad_cfg,
            )

    # Preexisting duplicate archive entry refused before rendering
    dup_p = tmp_path / 'dup.epub'
    with zipfile.ZipFile(p, 'r') as zin, zipfile.ZipFile(dup_p, 'w') as zout:
        for zi in zin.infolist():
            zout.writestr(zi, zin.read(zi.filename))
        zout.writestr('OEBPS/art.png', zin.read('OEBPS/art.png'))
    with pytest.raises(tx.IntegrityError, match='duplicate'):
        iopt.optimize_epub_images(dup_p, dry_run=True, mode='lossless')

    # Lossless-only apply leaves JPEG bytes untouched and changes only PNG
    orig_members = _members(p)
    res_ll = iopt.optimize_epub_images(p, dry_run=False, mode='lossless')
    assert res_ll.committed
    after_members = _members(p)
    assert [k for k in orig_members if orig_members[k] != after_members[k]] == ['OEBPS/art.png']
    assert after_members['OEBPS/photo.jpg'] == orig_members['OEBPS/photo.jpg']


@pytest.mark.parametrize('compression', [1, 6])
def test_r1_exact_appearance_restore_and_intervening_guards(tmp_path, compression):
    p = _make_epub(tmp_path / f'lvl{compression}.epub', compresslevel=compression)
    orig_sha = _sha256(p)
    jdir = tmp_path / 'journals'
    # Pre-seed an unrelated .bak so Appearance uses numbered backup (.bak1)
    sentinel_bak = tmp_path / (p.name + '.bak')
    sentinel_bak.write_bytes(b'prior-unrelated-backup')
    cfg = appsvc.build_config(mode='forced', theme='dark')
    pl = appsvc.plan_appearance(p, cfg, journal_dir=jdir)
    appsvc.apply_appearance(pl, [x.id for x in pl.plan.proposals], backup=True, journal_dir=jdir)
    styled_sha = _sha256(p)
    assert styled_sha != orig_sha

    jfile = next(jdir.glob('*.json'))
    jdata = json.loads(jfile.read_text(encoding='utf-8'))
    assert jdata['version'] == 2
    assert jdata['origin_sha256'] == orig_sha
    assert jdata['origin_backup_name'] == p.name + '.bak1'

    # Engine refuses stacking a conflicting overlay until restored
    cfg2 = appsvc.build_config(mode='forced', theme='sepia')
    with pytest.raises(Exception, match='restoration'):
        appsvc.plan_appearance(p, cfg2, journal_dir=jdir)

    res = appsvc.restore_appearance(p, jdir, backup=True, validate_native=True)
    assert res.committed
    assert _sha256(p) == orig_sha
    assert sentinel_bak.read_bytes() == b'prior-unrelated-backup'
    assert not appsvc.has_recovery_journal(p, jdir)


@pytest.mark.parametrize('case', ['intervening_edit', 'wrong_backup', 'missing_backup', 'legacy_v1', 'bad_name'])
def test_r1_restore_refusals_preserve_state(tmp_path, case):
    p = _make_epub(tmp_path / 'guard.epub')
    jdir = tmp_path / 'journals'
    cfg = appsvc.build_config(mode='forced', theme='dark')
    pl = appsvc.plan_appearance(p, cfg, journal_dir=jdir)
    appsvc.apply_appearance(pl, [x.id for x in pl.plan.proposals], backup=True, journal_dir=jdir)
    bak = tmp_path / (p.name + '.bak')
    jfile = next(jdir.glob('*.json'))
    data = json.loads(jfile.read_text(encoding='utf-8'))

    if case == 'intervening_edit':
        m = _members(p)
        m['OEBPS/content.opf'] = m['OEBPS/content.opf'].replace(b'</metadata>', b' </metadata>')
        _write_zip(p, m)
    elif case == 'wrong_backup':
        shutil.copyfile(p, bak)
    elif case == 'missing_backup':
        bak.unlink()
    elif case == 'legacy_v1':
        data.pop('origin_sha256', None)
        data.pop('origin_backup_name', None)
        jfile.write_text(json.dumps(data), encoding='utf-8')
    elif case == 'bad_name':
        data['origin_backup_name'] = './' + bak.name
        jfile.write_text(json.dumps(data), encoding='utf-8')

    before_epub = _sha256(p)
    before_j = jfile.read_bytes()
    with pytest.raises(tx.IntegrityError):
        appsvc.restore_appearance(p, jdir, backup=True, validate_native=True)
    assert _sha256(p) == before_epub
    assert jfile.read_bytes() == before_j


def test_r1_mixed_batch_does_not_register_exact_appearance_journal(tmp_path):
    p = _make_epub(tmp_path / 'mixed_batch.epub')
    monkey_orig = dict(appsvc._SESSION_JOURNALS)
    appsvc._SESSION_JOURNALS.clear()
    try:
        prof = bp.BatchProfile(
            'mix', 'Mixed', '',
            (
                bp.ProfileStep('a1', 'epub.appearance', 'Appear', True, {'mode': 'forced', 'theme': 'dark'}),
                bp.ProfileStep(
                    'm1', 'metadata.edit', 'Meta', True,
                    {'rules': [{'field': 'publisher', 'op': 'set', 'a': 'Updated Press'}]},
                ),
            ),
        )
        res = bp.execute_batch_profile(prof, [p], dry_run=False)
        assert res.documents[0].committed
        assert b'Updated Press' in _members(p)['OEBPS/content.opf']
        assert _sha256(p) not in appsvc._SESSION_JOURNALS
    finally:
        appsvc._SESSION_JOURNALS.clear()
        appsvc._SESSION_JOURNALS.update(monkey_orig)


@pytest.mark.parametrize('payload,expect_offer', [
    (b'.chapter > p, h1 { margin: 0; color: #223344; }', True),
    (b'body p { text-indent: 1em; }', True),
    (b'@media screen { body { font-family: serif; } }', True),
    (b'@media screen { p,,h1 { color: red; } }', False),
    (b'p,,h1 { color: red; }', False),
    (b'p > { color: red; }', False),
    (b'p > > span { color: red; }', False),
    (b'p ??? { color: red; }', False),
    (b'. { color: red; }', False),
    (b'{"edition": 1}', False),
    (b'<?xml version="1.0"?><a/>', False),
    (b'', False),
])
def test_r2_strict_css_selector_validation(tmp_path, payload, expect_offer):
    p = _make_epub(tmp_path / 'css.epub', css=payload, css_mt='text/plain')
    orig_members = _members(p)
    plan = erep.plan_epub_repairs(p)
    proposals = [it for it in plan.proposals if it.payload.get('new_mt') == 'text/css']
    assert bool(proposals) == expect_offer
    if proposals:
        res = erep.apply_epub_repairs(plan, [proposals[0].repair_id], backup=True, validate_native=True)
        assert res.committed
        after = _members(p)
        assert [k for k in orig_members if orig_members[k] != after[k]] == ['OEBPS/content.opf']
        assert after['OEBPS/style.css'] == payload
        orig_xml = ET.fromstring(orig_members['OEBPS/content.opf'])
        orig_xml.xpath('//*[@id="css"]')[0].set('media-type', 'text/css')
        assert ET.tostring(orig_xml, method='c14n') == ET.tostring(ET.fromstring(after['OEBPS/content.opf']), method='c14n')


def test_r3_policy_identity_rebind_and_engine_coverage(tmp_path, monkeypatch):
    p = _make_epub(tmp_path / 'pol.epub')
    lc = ops.ApprovalLifecycle()
    op = 'content.find_replace'
    cfg = {'q': 'Hello', 'r': 'Hi'}
    unchecked = (False, '', 'java')
    checked = (True, str(tmp_path / 'ep.jar'), 'java')
    req = lc.begin(op, p, cfg, validation_policy=unchecked)
    assert not lc.accept(req, 'plan', current_config=cfg, current_policy=checked)
    assert lc.accept(req, 'plan', current_config=cfg, current_policy=unchecked)
    # Wrong policy or operation refused at verify_for_apply
    assert lc.verify_for_apply(current_path=p, current_config=cfg, current_operation=op, current_policy=checked)[0] is None
    assert lc.verify_for_apply(current_path=p, current_config=cfg, current_operation='epub.repair', current_policy=unchecked)[0] is None
    # Strictly strengthening issues fresh generation
    gen_before = lc.generation
    assert lc.rebind_stronger_policy(current_path=p, current_config=cfg, current_operation=op, new_policy=checked)
    assert lc.generation == gen_before + 1
    assert lc.verify_for_apply(current_path=p, current_config=cfg, current_operation=op, current_policy=checked)[0] == 'plan'
    # Weakening fails closed and invalidates
    assert not lc.rebind_stronger_policy(current_path=p, current_config=cfg, current_operation=op, new_policy=unchecked)
    assert lc.approved_plan is None

    # Engine coverage mismatch (duplicate/missing engine) rejected by validate_gate_outcomes
    policy = nv.resolve_validation_policy(require_epubcheck=True, epubcheck_jar=str(tmp_path / 'ep.jar'))
    native_only = nv.validate_single_document(p, engine='native')
    with pytest.raises(tx.IntegrityError, match='engine coverage mismatch'):
        nv.validate_gate_outcomes(native_only, policy, stage='Candidate')
    with pytest.raises(tx.IntegrityError, match='engine coverage mismatch'):
        nv.validate_gate_outcomes(native_only + native_only, nv.resolve_validation_policy(validate_native=True), stage='Candidate')

    # Batch _check_validation_outcomes rejects duplicate engine too
    ok, err, was_c = bp._check_validation_outcomes(native_only + native_only, 'native')
    assert not ok and not was_c and 'mismatch' in err.lower()


def test_packaging_spec_allowlists_runtime_assets():
    spec_text = (ROOT / 'packaging' / 'epub_metadata_editor.spec').read_text(encoding='utf-8')
    assert "(str(ROOT / 'assets'), 'assets')" not in spec_text
    assert "_runtime_assets = [ROOT / 'assets' / 'app_icon.png']" in spec_text
    assert "ROOT / 'assets' / 'app_icon.ico'" in spec_text
    for notice in ('LICENSE', 'PRIVACY.md', 'THIRD_PARTY_NOTICES.md', 'LICENSES'):
        assert notice in spec_text


@pytest.mark.skipif(
    not OFFICIAL_EPUBCHECK_JAR.is_file() or shutil.which('java') is None,
    reason='Official EPUBCheck v5.4.0 JAR or Java not available',
)
def test_official_epubcheck_exact_restore_and_css_repair(tmp_path):
    java_bin = shutil.which('java') or 'java'
    p = _make_epub(tmp_path / 'ec_restore.epub', compresslevel=1)
    orig_sha = _sha256(p)
    jdir = tmp_path / 'journals'
    cfg = appsvc.build_config(mode='forced', theme='dark')
    pl = appsvc.plan_appearance(p, cfg, journal_dir=jdir)
    appsvc.apply_appearance(
        pl, [x.id for x in pl.plan.proposals], backup=True, validate_native=True,
        epubcheck_jar=str(OFFICIAL_EPUBCHECK_JAR), java_path=java_bin,
        require_epubcheck=True, journal_dir=jdir,
    )
    assert _sha256(p) != orig_sha
    res = appsvc.restore_appearance(
        p, jdir, backup=True, validate_native=True,
        epubcheck_jar=str(OFFICIAL_EPUBCHECK_JAR), java_path=java_bin,
        require_epubcheck=True,
    )
    assert res.committed and _sha256(p) == orig_sha

    p_css = _make_epub(tmp_path / 'ec_css.epub', css=b'.chapter > p, h1 { margin: 0; }\n', css_mt='text/plain')
    rplan = erep.plan_epub_repairs(p_css)
    css_items = [it for it in rplan.proposals if it.payload.get('new_mt') == 'text/css']
    assert len(css_items) == 1
    rres = erep.apply_epub_repairs(
        rplan, [css_items[0].repair_id], backup=True, validate_native=True,
        epubcheck_jar=str(OFFICIAL_EPUBCHECK_JAR), java_path=java_bin,
        require_epubcheck=True,
    )
    assert rres.committed
