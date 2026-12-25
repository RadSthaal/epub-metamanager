"""Regression tests for final-candidate mandatory validation (R3-F) and image transformation reporting (B1-R)."""

from __future__ import annotations

import hashlib
import io
import shutil
import sys
import threading
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

import batch_profiles as bp
import dialogs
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


def _make_epub(
    path: Path,
    *,
    title: str = 'Initial Title',
    body_text: str = 'Blue moon over the lake.',
    include_jpeg: bool = False,
    tiny_png: bool = False,
) -> Path:
    size = (16, 16) if tiny_png else (480, 320)
    im = Image.new('RGBA', size, (30, 110, 200, 255))
    if not tiny_png:
        for y in range(0, size[1], 16):
            for x in range(0, size[0], 16):
                if (x + y) % 32 == 0:
                    im.putpixel((x, y), (210, 70, 50, 255))
    png_buf = io.BytesIO()
    im.save(png_buf, format='PNG', optimize=True) if tiny_png else im.save(png_buf, format='PNG', compress_level=0)
    png_bytes = png_buf.getvalue()

    extra_manifest = ''
    extra_tag = ''
    extra_files: dict[str, bytes] = {}
    if include_jpeg:
        jpg_buf = io.BytesIO()
        im.convert('RGB').save(jpg_buf, format='JPEG', quality=99)
        extra_files['OEBPS/photo.jpg'] = jpg_buf.getvalue()
        extra_manifest = '<item id="photo" href="photo.jpg" media-type="image/jpeg"/>'
        extra_tag = '<p><img src="photo.jpg" alt="Photo"/></p>'

    opf = (
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
        '<dc:identifier id="uid">urn:uuid:22222222-3333-4444-5555-666666666666</dc:identifier>'
        f'<dc:title>{title}</dc:title><dc:language>en</dc:language>'
        '<dc:publisher>Example Press</dc:publisher>'
        '</metadata><manifest>'
        '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
        '<item id="one" href="one.xhtml" media-type="application/xhtml+xml"/>'
        '<item id="css" href="book.css" media-type="text/css"/>'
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
        '<link rel="stylesheet" href="book.css"/></head>'
        f'<body><h1>One</h1><p>{body_text}</p><p><img src="art.png" alt="Art"/></p>{extra_tag}</body></html>'
    ).encode('utf-8')
    with zipfile.ZipFile(path, 'w') as zf:
        zf.writestr('mimetype', b'application/epub+zip', zipfile.ZIP_STORED)
        zf.writestr(
            'META-INF/container.xml',
            b'<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0">'
            b'<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>',
        )
        zf.writestr('OEBPS/content.opf', opf)
        zf.writestr('OEBPS/nav.xhtml', nav)
        zf.writestr('OEBPS/one.xhtml', ch)
        zf.writestr('OEBPS/book.css', b'body { color: #222; background-color: #fff; }\n')
        zf.writestr('OEBPS/art.png', png_bytes)
        for name, data in extra_files.items():
            zf.writestr(name, data)
    return path


def _profile(*steps, reject_new_errors: bool = True, backup: bool = True) -> bp.BatchProfile:
    return bp.BatchProfile(
        profile_id='r3f_test',
        name='R3F Test',
        description='',
        steps=tuple(
            bp.ProfileStep(f's{i}', op_id, op_id, True, params)
            for i, (op_id, params) in enumerate(steps, 1)
        ),
        policy=bp.ProfilePolicy(backup=backup, reject_new_errors=reject_new_errors),
    )


def _title_step(val: str = 'Updated Title'):
    return ('metadata.edit', {'rules': [{'field': 'title', 'op': 'set', 'a': val}]})


def _replace_step(old: str = 'Blue moon', new: str = 'Silver moon'):
    return ('content.find_replace', {'query': old, 'replacement': new})


def _fake_jar(tmp_path: Path) -> Path:
    jar = tmp_path / 'sim_epubcheck.jar'
    jar.write_bytes(b'placeholder')
    return jar


def _make_sim_cli(calls: list[tuple[str, bytes]], *, mode: str = 'clean'):
    def _cli(path, jar='', **kw):
        p = Path(path)
        digest = _sha256(p)
        opf = _members(p)['OEBPS/content.opf']
        calls.append((digest, opf))
        if mode == 'fail_final' and b'Updated Title' in opf:
            return {'ok': False, 'error': 'Simulated validator crash'}
        if mode == 'regress_final' and b'Updated Title' in opf:
            return {
                'ok': True, 'tool_version': 'SIM', 'counts': {'ERROR': 1},
                'diagnostics': [{'code': 'RSC-005', 'path': 'OEBPS/content.opf', 'message': 'Synthetic error', 'severity': 'ERROR'}],
            }
        return {'ok': True, 'tool_version': 'SIM', 'counts': {'ERROR': 0}, 'diagnostics': []}
    return _cli


def test_r3f_combined_and_multiple_mutations_validate_final_bytes(tmp_path, monkeypatch):
    ep = _make_epub(tmp_path / 'multi.epub')
    orig_sha = _sha256(ep)
    jar = _fake_jar(tmp_path)
    calls: list[tuple[str, bytes]] = []
    monkeypatch.setattr(dialogs, 'run_epubcheck_cli', _make_sim_cli(calls, mode='clean'))

    prof = _profile(
        ('epub.appearance', {'mode': 'forced', 'theme': 'dark', 'require_epubcheck': True, 'epubcheck_jar': str(jar), 'java_path': sys.executable}),
        _title_step('Updated Title'),
        _replace_step('Blue moon', 'Silver moon'),
    )
    res = bp.execute_batch_profile(prof, [ep], dry_run=False)
    out = res.documents[0]
    assert out.committed
    final_sha = _sha256(ep)
    assert final_sha in {h for h, _ in calls}
    assert _sha256(out.backup_path) == orig_sha
    m = _members(ep)
    assert b'epub-appearance' in m['OEBPS/one.xhtml']
    assert b'Silver moon' in m['OEBPS/one.xhtml']
    assert b'Updated Title' in m['OEBPS/content.opf']


def test_r3f_regression_and_failure_refuse_publication(tmp_path, monkeypatch):
    jar = _fake_jar(tmp_path)
    for mode in ('regress_final', 'fail_final'):
        ep = _make_epub(tmp_path / f'{mode}.epub')
        orig_sha = _sha256(ep)
        calls: list[tuple[str, bytes]] = []
        monkeypatch.setattr(dialogs, 'run_epubcheck_cli', _make_sim_cli(calls, mode=mode))
        prof = _profile(
            ('epub.appearance', {'mode': 'forced', 'theme': 'dark', 'require_epubcheck': True, 'epubcheck_jar': str(jar), 'java_path': sys.executable}),
            _title_step('Updated Title'),
        )
        res = bp.execute_batch_profile(prof, [ep], dry_run=False)
        assert not res.documents[0].committed
        assert res.documents[0].status == 'refused'
        assert _sha256(ep) == orig_sha
        assert not list(tmp_path.glob(f'{ep.name}.bak*'))


def test_r3f_unchanged_candidate_and_rename_do_not_reinvoke_epubcheck(tmp_path, monkeypatch):
    # Single appearance step + rename: appearance validates src -> after once; final gate reuses evidence; rename does not re-run.
    ep = _make_epub(tmp_path / 'single.epub')
    orig_sha = _sha256(ep)
    jar = _fake_jar(tmp_path)
    calls: list[tuple[str, bytes]] = []
    monkeypatch.setattr(dialogs, 'run_epubcheck_cli', _make_sim_cli(calls, mode='clean'))

    prof = _profile(
        ('epub.appearance', {'mode': 'forced', 'theme': 'dark', 'require_epubcheck': True, 'epubcheck_jar': str(jar), 'java_path': sys.executable}),
        ('file.rename', {'template': '{title} - renamed'}),
    )
    res = bp.execute_batch_profile(prof, [ep], dry_run=False)
    out = res.documents[0]
    assert out.committed
    assert out.final_path.name == 'Initial Title - renamed.epub'
    assert out.final_path.is_file()
    final_sha = _sha256(out.final_path)
    assert len(calls) == 2
    assert calls[0][0] == orig_sha
    assert calls[1][0] == final_sha


def test_r3f_multiple_validation_steps_incomplete_missing_and_cancel(tmp_path, monkeypatch):
    jar = _fake_jar(tmp_path)
    # 1. Missing required JAR refuses before writing
    ep_missing = _make_epub(tmp_path / 'missing.epub')
    orig_m = _sha256(ep_missing)
    prof_missing = _profile(
        ('epub.appearance', {'mode': 'forced', 'theme': 'dark', 'require_epubcheck': True, 'epubcheck_jar': '', 'java_path': sys.executable}),
        _title_step('Updated Title'),
    )
    r_missing = bp.execute_batch_profile(prof_missing, [ep_missing], dry_run=False)
    assert not r_missing.documents[0].committed and _sha256(ep_missing) == orig_m

    # 2. Incomplete final validation outcome refuses publication
    ep_inc = _make_epub(tmp_path / 'inc.epub')
    orig_i = _sha256(ep_inc)
    real_vsd = nv.validate_single_document

    def _inc_vsd(path, *, engine='native', epubcheck_jar='', java_path='java', limits=None, cancel_event=None):
        outs = real_vsd(path, engine=engine, epubcheck_jar=epubcheck_jar, java_path=java_path, limits=limits, cancel_event=cancel_event)
        m = _members(Path(path))
        if 'OEBPS/content.opf' in m and b'Updated Title' in m['OEBPS/content.opf']:
            from dataclasses import replace
            return [replace(o, complete=False, status='incomplete') if o.engine == 'epubcheck' else o for o in outs]
        return outs

    monkeypatch.setattr(dialogs, 'run_epubcheck_cli', _make_sim_cli([], mode='clean'))
    monkeypatch.setattr(nv, 'validate_single_document', _inc_vsd)
    prof_inc = _profile(
        ('epub.appearance', {'mode': 'forced', 'theme': 'dark', 'require_epubcheck': True, 'epubcheck_jar': str(jar), 'java_path': sys.executable}),
        _title_step('Updated Title'),
        ('validation.native', {'engine': 'native'}),
    )
    r_inc = bp.execute_batch_profile(prof_inc, [ep_inc], dry_run=False)
    assert not r_inc.documents[0].committed and _sha256(ep_inc) == orig_i

    # 3. Cancelled before execution writes nothing
    monkeypatch.undo()
    ev = threading.Event()
    ev.set()
    r_can = bp.execute_batch_profile(prof_inc, [ep_inc], dry_run=False, cancel_event=ev)
    assert r_can.documents[0].status == 'cancelled' and _sha256(ep_inc) == orig_i


def test_r3f_verify_validated_candidate_rejects_mismatch(tmp_path):
    ep = _make_epub(tmp_path / 'ev.epub')
    snap = tx.Snapshot.read(ep)
    pol = nv.resolve_validation_policy(validate_native=True, require_epubcheck=False)
    ev = nv.validate_candidate_with_evidence(ep, pol, stage='Candidate')
    nv.verify_validated_candidate(ev, snap, pol)

    with pytest.raises(tx.IntegrityError, match='Missing'):
        nv.verify_validated_candidate(None, snap, pol)
    with pytest.raises(tx.IntegrityError, match='policy'):
        nv.verify_validated_candidate(ev, snap, nv.ValidationPolicy(validate_native=True, require_epubcheck=True, epubcheck_jar='x.jar'))

    _make_epub(ep, title='Tampered')
    snap2 = tx.Snapshot.read(ep)
    with pytest.raises(tx.IntegrityError, match='changed after mandatory validation'):
        nv.verify_validated_candidate(ev, snap2, pol)


@pytest.mark.skipif(
    not OFFICIAL_EPUBCHECK_JAR.is_file() or shutil.which('java') is None,
    reason='Official EPUBCheck v5.4.0 JAR or Java not available',
)
def test_r3f_official_epubcheck_combined_profile(tmp_path, monkeypatch):
    """Run REAL official EPUBCheck v5.4.0 on a combined profile that mutates after intermediate validation."""
    ep = _make_epub(tmp_path / 'official_combined.epub')
    orig_sha = _sha256(ep)
    java_bin = shutil.which('java') or 'java'
    real_cli = dialogs.run_epubcheck_cli
    validated_hashes: list[str] = []

    def _spy_cli(path, jar_path='', java_path='', timeout=120, cancel_event=None, proc_holder=None):
        validated_hashes.append(_sha256(Path(path)))
        return real_cli(
            path, jar_path=jar_path, java_path=java_path,
            timeout=timeout, cancel_event=cancel_event, proc_holder=proc_holder,
        )

    monkeypatch.setattr(dialogs, 'run_epubcheck_cli', _spy_cli)
    prof = _profile(
        ('epub.appearance', {
            'mode': 'forced', 'theme': 'dark',
            'require_epubcheck': True, 'epubcheck_jar': str(OFFICIAL_EPUBCHECK_JAR), 'java_path': java_bin,
        }),
        _title_step('Official Combined Title'),
    )
    res = bp.execute_batch_profile(prof, [ep], dry_run=False)
    out = res.documents[0]
    assert out.committed, res.to_text()
    final_sha = _sha256(ep)
    assert orig_sha in validated_hashes
    assert final_sha in validated_hashes
    assert final_sha != orig_sha
    assert _sha256(out.backup_path) == orig_sha


def test_b1r_image_transformation_reporting(tmp_path):
    # 1. Lossless PNG without resizing
    ep_ll = _make_epub(tmp_path / 'll.epub')
    rep_ll = iopt.optimize_epub_images(ep_ll, mode='lossless', dry_run=True)
    assert len(rep_ll.items) == 1
    it_ll = rep_ll.items[0]
    assert it_ll['is_lossy'] is False and it_ll['codec_lossy'] is False and it_ll['resized'] is False
    assert it_ll['transformation'] == 'lossless'
    assert rep_ll.resource_keys[0][-1] is False

    # 2. Unapproved PNG resizing yields zero proposals
    rep_no = iopt.optimize_epub_images(ep_ll, mode='custom', max_dimension=160, approve_lossy=False, dry_run=True)
    assert not rep_no.items

    # 3. Approved PNG resizing discloses lossy/resized in preview, resource_keys, registry plan/apply, and batch report
    snap = tx.Snapshot.read(ep_ll)
    cfg = iopt.normalize_optimize_options(mode='custom', quality=82, max_dimension=160, allow_webp=False, approve_lossy=True)
    rep_rz = iopt.optimize_epub_images(ep_ll, expected_snapshot=snap, dry_run=True, **cfg)
    assert len(rep_rz.items) == 1
    it_rz = rep_rz.items[0]
    assert it_rz['is_lossy'] is True and it_rz['codec_lossy'] is False and it_rz['resized'] is True
    assert it_rz['transformation'] == 'resized'
    assert it_rz['original_dimensions'] == [480, 320] and it_rz['new_dimensions'] == [160, 107]
    assert rep_rz.resource_keys[0][-1] is True
    assert any('480x320' in w and '160x107' in w for w in it_rz['warnings'])

    op = ops.ImageOptimizeOperation()
    ctx = ops.OperationContext(dry_run=False, backup=True)
    plan = op.plan(ep_ll, cfg, ctx)
    assert '480x320->160x107' in plan.changes[0].summary and 'resized/lossy' in plan.changes[0].summary
    op_res = op.apply(ep_ll, plan, ctx)
    assert op_res.committed and 'resized/lossy' in op_res.summary
    assert any('480x320' in w and '160x107' in w for w in op_res.warnings)

    # 4. Lossy JPEG recompression without resizing
    ep_jpg = _make_epub(tmp_path / 'jpg.epub', include_jpeg=True)
    rep_jpg = iopt.optimize_epub_images(ep_jpg, mode='custom', quality=75, approve_lossy=True, dry_run=True)
    jpg_item = next(it for it in rep_jpg.items if it['entry'].endswith('photo.jpg'))
    assert jpg_item['is_lossy'] is True and jpg_item['codec_lossy'] is True and jpg_item['resized'] is False
    assert jpg_item['transformation'] == 'lossy'

    # 5. Unchanged tiny PNG produces zero proposals
    ep_tiny = _make_epub(tmp_path / 'tiny.epub', tiny_png=True)
    assert not iopt.optimize_epub_images(ep_tiny, mode='lossless', dry_run=True).items


def _make_epub2_legacy(path: Path) -> Path:
    """Create a minimal valid EPUB 2.0 fixture suitable for epub.modernize."""
    opf = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="uid">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:opf="http://www.idpf.org/2007/opf">'
        '<dc:identifier id="uid">urn:uuid:33333333-4444-5555-6666-777777777777</dc:identifier>'
        '<dc:title>Legacy EPUB2</dc:title><dc:language>en</dc:language>'
        '</metadata><manifest>'
        '<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>'
        '<item id="one" href="one.xhtml" media-type="application/xhtml+xml"/>'
        '</manifest><spine toc="ncx"><itemref idref="one"/></spine></package>'
    ).encode('utf-8')
    ncx = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">'
        '<head><meta name="dtb:uid" content="urn:uuid:33333333-4444-5555-6666-777777777777"/></head>'
        '<docTitle><text>Legacy EPUB2</text></docTitle>'
        '<navMap><navPoint id="np1" playOrder="1"><navLabel><text>One</text></navLabel>'
        '<content src="one.xhtml"/></navPoint></navMap></ncx>'
    ).encode('utf-8')
    ch = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>One</title></head>'
        '<body><h1>One</h1><p>Legacy chapter.</p></body></html>'
    ).encode('utf-8')
    with zipfile.ZipFile(path, 'w') as zf:
        zf.writestr('mimetype', b'application/epub+zip', zipfile.ZIP_STORED)
        zf.writestr(
            'META-INF/container.xml',
            b'<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0">'
            b'<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>',
        )
        zf.writestr('OEBPS/content.opf', opf)
        zf.writestr('OEBPS/toc.ncx', ncx)
        zf.writestr('OEBPS/one.xhtml', ch)
    return path


@pytest.mark.parametrize('operation', ['epub.optimize_images', 'content.cleanup'])
@pytest.mark.parametrize('response', ['clean', 'failed', 'missing_no_mock', 'regression'])
def test_r3f_nonvalidating_mutators_enforce_required_epubcheck(tmp_path, monkeypatch, operation, response):
    ep = _make_epub(
        tmp_path / f'{operation}_{response}.epub',
        body_text='Blue moon <a href="http://example.invalid/promo">Promo</a> over the lake.',
    )
    orig_sha = _sha256(ep)
    jar = tmp_path / 'required.jar'
    if response != 'missing_no_mock':
        jar.write_bytes(b'placeholder')

    params = (
        {'mode': 'custom', 'max_dimension': 160, 'approve_lossy': True}
        if operation == 'epub.optimize_images'
        else {'domains': ['example.invalid']}
    )
    params.update(require_epubcheck=True, epubcheck_jar=str(jar), java_path=sys.executable)
    prof = _profile((operation, params))

    # Persist and re-import through public store API to mirror real profile execution.
    store = bp.ProfileStore(tmp_path / 'profiles.json')
    store.put(prof)
    store.export_profile(prof.profile_id, tmp_path / 'export.json')
    prof = bp.ProfileStore(tmp_path / 'imported.json').import_profile(tmp_path / 'export.json')

    calls: list[str] = []
    if response != 'missing_no_mock':
        def _cli(path, jar_path='', **kw):
            h = _sha256(Path(path))
            calls.append(h)
            if response == 'failed':
                return {'ok': False, 'error': 'Deterministic validator failure'}
            bad = response == 'regression' and h != orig_sha
            return {
                'ok': True, 'tool_version': 'SIM', 'counts': {'ERROR': int(bad)},
                'diagnostics': (
                    [{'code': 'RSC-005', 'path': 'OEBPS/content.opf', 'message': 'Synthetic regression', 'severity': 'ERROR'}]
                    if bad else []
                ),
            }
        monkeypatch.setattr(dialogs, 'run_epubcheck_cli', _cli)

    res = bp.execute_batch_profile(prof, [ep], dry_run=False)
    out = res.documents[0]
    if response == 'clean':
        assert out.committed
        final_sha = _sha256(ep)
        assert final_sha != orig_sha
        assert orig_sha in calls and final_sha in calls
        assert _sha256(out.backup_path) == orig_sha
        before_m = _members(out.backup_path)
        after_m = _members(ep)
        changed = {k for k in before_m if before_m[k] != after_m.get(k)}
        assert changed
        if operation == 'content.cleanup':
            assert b'example.invalid' not in after_m['OEBPS/one.xhtml']
    else:
        assert not out.committed
        assert _sha256(ep) == orig_sha
        assert not list(tmp_path.glob(f'{ep.name}.bak*'))


def test_r3f_policy_tool_pair_mismatch_refuses_relabeling(tmp_path, monkeypatch):
    from dataclasses import replace

    ep = _make_epub(tmp_path / 'tool_pair.epub')
    orig_sha = _sha256(ep)
    jar = _fake_jar(tmp_path)
    prof = _profile(('epub.appearance', {'mode': 'forced', 'theme': 'dark', 'require_epubcheck': True, 'epubcheck_jar': str(jar)}))
    prof = replace(prof, policy=replace(prof.policy, java_path='/required-java'))
    prof = bp.validate_profile_dict(prof.to_dict())

    def _cli(path, jar_path='', **kw):
        if kw.get('java_path') == '/required-java':
            return {'ok': False, 'error': 'Required Java configuration failed'}
        return {'ok': True, 'tool_version': 'SIM', 'counts': {'ERROR': 0}, 'diagnostics': []}

    monkeypatch.setattr(dialogs, 'run_epubcheck_cli', _cli)
    res = bp.execute_batch_profile(prof, [ep], settings={'java_path': sys.executable}, dry_run=False)
    out = res.documents[0]
    assert not out.committed
    assert _sha256(ep) == orig_sha
    assert not list(tmp_path.glob(f'{ep.name}.bak*'))


def test_r3f_post_internal_validation_candidate_mutation_refused(tmp_path, monkeypatch):
    ep = _make_epub(tmp_path / 'post_inner.epub')
    orig_sha = _sha256(ep)
    jar = _fake_jar(tmp_path)
    prof = _profile(('epub.appearance', {'mode': 'forced', 'theme': 'dark', 'require_epubcheck': True, 'epubcheck_jar': str(jar), 'java_path': sys.executable}))

    def _cli(path, jar_path='', **kw):
        return {'ok': True, 'tool_version': 'SIM', 'counts': {'ERROR': 0}, 'diagnostics': []}

    monkeypatch.setattr(dialogs, 'run_epubcheck_cli', _cli)
    real_replace = tx.os.replace
    mutated = []

    def _hook(src, dst, *args, **kw):
        result = real_replace(src, dst, *args, **kw)
        dst_p = Path(dst)
        if Path(src).name.startswith('.appearance-') and dst_p.parent.name.startswith('epubmm-batch-'):
            with zipfile.ZipFile(dst_p, 'a') as zf:
                zf.comment = b'external change after internal validation'
            mutated.append(_sha256(dst_p))
        return result

    monkeypatch.setattr(tx.os, 'replace', _hook)
    res = bp.execute_batch_profile(prof, [ep], dry_run=False)
    out = res.documents[0]
    assert mutated
    assert not out.committed
    assert 'changed after internal validation' in out.summary
    assert _sha256(ep) == orig_sha
    assert not list(tmp_path.glob(f'{ep.name}.bak*'))


def test_r3f_modernizer_cannot_weaken_profile_comparison_and_existing_errors_reported(tmp_path, monkeypatch):
    jar = _fake_jar(tmp_path)

    # Part A: Stricter enclosing profile comparison must reject new errors even when modernizer param is False.
    ep2 = _make_epub2_legacy(tmp_path / 'legacy.epub')
    orig2 = _sha256(ep2)
    prof_mod = _profile(
        ('epub.modernize', {'require_epubcheck': True, 'epubcheck_jar': str(jar), 'java_path': sys.executable, 'reject_new_errors': False}),
        reject_new_errors=True,
    )
    prof_mod = bp.validate_profile_dict(prof_mod.to_dict())
    assert prof_mod.policy.reject_new_errors is True

    mod_calls: list[tuple[str, bool]] = []

    def _mod_cli(path, jar_path='', **kw):
        h = _sha256(Path(path))
        bad = h != orig2
        mod_calls.append((h, bad))
        return {
            'ok': True, 'tool_version': 'SIM', 'counts': {'ERROR': int(bad)},
            'diagnostics': (
                [{'code': 'RSC-005', 'path': 'OEBPS/content.opf', 'message': 'Synthetic regression', 'severity': 'ERROR'}]
                if bad else []
            ),
        }

    monkeypatch.setattr(dialogs, 'run_epubcheck_cli', _mod_cli)
    r_mod = bp.execute_batch_profile(prof_mod, [ep2], dry_run=False)
    assert any(bad for _, bad in mod_calls)
    assert not r_mod.documents[0].committed
    assert _sha256(ep2) == orig2
    assert not list(tmp_path.glob(f'{ep2.name}.bak*'))

    # Part B: Identical pre-existing error permits commit in 2 calls and preserves actual error counts.
    ep_exist = _make_epub(tmp_path / 'existing_err.epub')
    orig_e = _sha256(ep_exist)
    exist_calls: list[str] = []

    def _exist_cli(path, jar_path='', **kw):
        exist_calls.append(_sha256(Path(path)))
        return {
            'ok': True, 'tool_version': 'SIM', 'counts': {'ERROR': 1},
            'diagnostics': [{'code': 'RSC-005', 'path': 'OEBPS/content.opf', 'message': 'Existing error', 'severity': 'ERROR'}],
        }

    monkeypatch.setattr(dialogs, 'run_epubcheck_cli', _exist_cli)
    prof_app = _profile(('epub.appearance', {'mode': 'forced', 'theme': 'dark', 'require_epubcheck': True, 'epubcheck_jar': str(jar), 'java_path': sys.executable}))
    r_app = bp.execute_batch_profile(prof_app, [ep_exist], dry_run=False)
    out_app = r_app.documents[0]
    assert out_app.committed
    assert len(exist_calls) == 2
    assert exist_calls[0] == orig_e
    assert exist_calls[1] == _sha256(ep_exist)
    assert out_app.validation_errors_before >= 1
    assert out_app.validation_errors_after >= 1


@pytest.mark.skipif(
    not OFFICIAL_EPUBCHECK_JAR.is_file() or shutil.which('java') is None,
    reason='Official EPUBCheck v5.4.0 JAR or Java not available',
)
def test_r3f_official_epubcheck_mandatory_mutator_workflows(tmp_path, monkeypatch):
    """Run REAL official EPUBCheck v5.4.0 on optimize_images and content.cleanup mandatory profiles."""
    java_bin = shutil.which('java') or 'java'
    real_cli = dialogs.run_epubcheck_cli

    # 1. Image optimization with mandatory official EPUBCheck v5.4.0
    ep_img = _make_epub(tmp_path / 'official_img.epub')
    orig_img = _sha256(ep_img)
    img_hashes: list[str] = []

    def _spy_img(path, jar_path='', java_path='', timeout=120, cancel_event=None, proc_holder=None):
        img_hashes.append(_sha256(Path(path)))
        return real_cli(
            path, jar_path=jar_path, java_path=java_path,
            timeout=timeout, cancel_event=cancel_event, proc_holder=proc_holder,
        )

    monkeypatch.setattr(dialogs, 'run_epubcheck_cli', _spy_img)
    prof_img = _profile(('epub.optimize_images', {
        'mode': 'custom', 'max_dimension': 160, 'approve_lossy': True,
        'require_epubcheck': True, 'epubcheck_jar': str(OFFICIAL_EPUBCHECK_JAR), 'java_path': java_bin,
    }))
    res_img = bp.execute_batch_profile(prof_img, [ep_img], dry_run=False)
    out_img = res_img.documents[0]
    assert out_img.committed, res_img.to_text()
    final_img = _sha256(ep_img)
    assert final_img != orig_img
    assert orig_img in img_hashes and final_img in img_hashes
    assert _sha256(out_img.backup_path) == orig_img
    with zipfile.ZipFile(ep_img, 'r') as zf:
        with Image.open(io.BytesIO(zf.read('OEBPS/art.png'))) as im:
            assert im.format == 'PNG' and im.size == (160, 107)

    # 2. Content cleanup with mandatory official EPUBCheck v5.4.0
    ep_clean = _make_epub(
        tmp_path / 'official_clean.epub',
        body_text='Blue moon <a href="http://example.invalid/promo">Promo</a> over the lake.',
    )
    orig_clean = _sha256(ep_clean)
    clean_hashes: list[str] = []

    def _spy_clean(path, jar_path='', java_path='', timeout=120, cancel_event=None, proc_holder=None):
        clean_hashes.append(_sha256(Path(path)))
        return real_cli(
            path, jar_path=jar_path, java_path=java_path,
            timeout=timeout, cancel_event=cancel_event, proc_holder=proc_holder,
        )

    monkeypatch.setattr(dialogs, 'run_epubcheck_cli', _spy_clean)
    prof_clean = _profile(('content.cleanup', {
        'domains': ['example.invalid'],
        'require_epubcheck': True, 'epubcheck_jar': str(OFFICIAL_EPUBCHECK_JAR), 'java_path': java_bin,
    }))
    res_clean = bp.execute_batch_profile(prof_clean, [ep_clean], dry_run=False)
    out_clean = res_clean.documents[0]
    assert out_clean.committed, res_clean.to_text()
    final_clean = _sha256(ep_clean)
    assert final_clean != orig_clean
    assert orig_clean in clean_hashes and final_clean in clean_hashes
    assert _sha256(out_clean.backup_path) == orig_clean
    assert b'example.invalid' not in _members(ep_clean)['OEBPS/one.xhtml']
    print('OFFICIAL_EPUBCHECK_IMG', {'orig': orig_img, 'final': final_img, 'consumed': img_hashes})
    print('OFFICIAL_EPUBCHECK_CLEAN', {'orig': orig_clean, 'final': final_clean, 'consumed': clean_hashes})
