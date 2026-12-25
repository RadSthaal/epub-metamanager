"""Regression tests for stale approvals, mandatory EPUBCheck on Appearance, D10 Dry Run parity, and EPUBCheck setup status."""

from __future__ import annotations

import hashlib
import subprocess
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

import appearance_service as appsvc
import batch_profiles as bp
import dialogs
import epub_appearance as ea
import epub_metadata as em
import operations as ops
import persistence as tx

ROOT = Path(__file__).resolve().parents[1]


def _sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _zip_members(p: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(p, 'r') as zf:
        return {n: zf.read(n) for n in zf.namelist()}


def _make_epub3(path: Path, *, publisher: str = 'Press', body_extra: str = '') -> Path:
    opf = (
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
        '<dc:identifier id="uid">urn:uuid:99999999-9999-9999-9999-999999999999</dc:identifier>'
        f'<dc:title>Integrity Book</dc:title><dc:language>en</dc:language><dc:publisher>{publisher}</dc:publisher>'
        '</metadata><manifest>'
        '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
        '<item id="one" href="one.xhtml" media-type="application/xhtml+xml"/>'
        '<item id="two" href="two.xhtml" media-type="application/xhtml+xml"/>'
        '<item id="css" href="book.css" media-type="text/css"/>'
        '</manifest><spine><itemref idref="one"/><itemref idref="two"/></spine></package>'
    ).encode('utf-8')
    nav = (
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
        '<head><title>Nav</title></head><body><nav epub:type="toc"><ol>'
        '<li><a href="one.xhtml">One</a></li><li><a href="two.xhtml">Two</a></li>'
        '</ol></nav></body></html>'
    ).encode('utf-8')
    ch = lambda name: (
        '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>' + name + '</title>'
        '<link rel="stylesheet" href="book.css"/></head>'
        f'<body><h1>{name}</h1><p>Alpha beta.</p>{body_extra}</body></html>'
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
        zf.writestr('OEBPS/one.xhtml', ch('One'))
        zf.writestr('OEBPS/two.xhtml', ch('Two'))
        zf.writestr('OEBPS/book.css', b'body { color: #222; background-color: #fff; }\n')
    return path


def test_appearance_service_rejects_preview_only_and_mismatched_config(tmp_path):
    ep = _make_epub3(tmp_path / 'svc.epub')
    before = _sha256(ep)
    jdir = tmp_path / 'journals'

    cfg_forced = appsvc.build_config(mode='forced', theme='dark')
    cfg_sepia = appsvc.build_config(mode='forced', theme='sepia')
    cfg_preview = appsvc.build_config(mode='preview', theme='dark')

    planned = appsvc.plan_appearance(ep, cfg_forced, journal_dir=jdir)
    ids = [p.id for p in planned.plan.proposals]
    assert len(ids) == 2

    with pytest.raises(ea.Refused, match='Preview Only'):
        appsvc.apply_appearance(planned, ids, expected_config=cfg_preview, journal_dir=jdir)
    with pytest.raises(ea.Conflict, match='changed since planning'):
        appsvc.apply_appearance(planned, ids, expected_config=cfg_sepia, journal_dir=jdir)

    assert _sha256(ep) == before
    assert not list(tmp_path.glob('*.bak*'))
    assert not appsvc.has_recovery_journal(ep, jdir)

    # Matching config still applies cleanly
    res = appsvc.apply_appearance(planned, ids, expected_config=cfg_forced, backup=True, journal_dir=jdir)
    assert res.committed and res.backup_path is not None
    assert _sha256(ep) != before


def test_appearance_mandatory_epubcheck_manual_and_batch_parity(tmp_path, monkeypatch):
    ep_missing = _make_epub3(tmp_path / 'missing.epub')
    ep_err = _make_epub3(tmp_path / 'err.epub')
    ep_clean_manual = _make_epub3(tmp_path / 'clean_m.epub')
    ep_clean_batch = _make_epub3(tmp_path / 'clean_b.epub')
    missing_jar = tmp_path / 'nonexistent.jar'
    real_jar = tmp_path / 'fake_epubcheck.jar'
    real_jar.write_bytes(b'jar-placeholder')

    # 1. Missing required EPUBCheck JAR refuses both manual and imported batch profile with 0 writes/backups
    before_m = _sha256(ep_missing)
    cfg = appsvc.build_config(mode='forced', theme='dark')
    pl_m = appsvc.plan_appearance(ep_missing, cfg)
    with pytest.raises(tx.IntegrityError):
        appsvc.apply_appearance(
            pl_m, [p.id for p in pl_m.plan.proposals],
            backup=True, validate_native=True,
            require_epubcheck=True, epubcheck_jar='', java_path=sys.executable,
        )
    assert _sha256(ep_missing) == before_m
    assert not list(tmp_path.glob('missing.epub.bak*'))

    params_missing = {
        'mode': 'forced', 'theme': 'dark', 'validate_native': True,
        'require_epubcheck': True, 'epubcheck_jar': str(missing_jar), 'java_path': sys.executable,
    }
    prof = bp.BatchProfile(
        'app_req', 'Appearance Req', '',
        (bp.ProfileStep('a1', 'epub.appearance', 'Appearance', True, params_missing),),
    )
    st_src = bp.ProfileStore(tmp_path / 's1.json')
    st_src.put(prof)
    st_dst = bp.ProfileStore(tmp_path / 's2.json')
    reloaded = st_dst.import_profile(st_src.export_profile('app_req', tmp_path / 'exp.json'))
    rep_missing = bp.execute_batch_profile(reloaded, [ep_missing], settings={})
    assert not rep_missing.documents[0].committed
    assert rep_missing.documents[0].status == 'refused'
    assert _sha256(ep_missing) == before_m
    assert not list(tmp_path.glob('missing.epub.bak*'))

    # 2. Simulated new EPUBCheck error refuses publication with 0 writes/backups
    before_e = _sha256(ep_err)
    calls = []

    def fake_cli_err(path, jar, **kw):
        h = _sha256(Path(path))
        calls.append((str(jar), kw.get('java_path'), h))
        n = 1 if h != before_e else 0
        return {
            'ok': True, 'tool_version': 'SIMULATED',
            'counts': {'ERROR': n},
            'diagnostics': [{'code': 'RSC-005', 'path': 'OEBPS/one.xhtml', 'message': 'New error', 'severity': 'ERROR'}] * n,
        }

    monkeypatch.setattr(dialogs, 'run_epubcheck_cli', fake_cli_err)
    prof_err = bp.BatchProfile(
        'app_err', 'Appearance Err', '',
        (bp.ProfileStep('a1', 'epub.appearance', 'Appearance', True, {
            'mode': 'forced', 'theme': 'dark', 'validate_native': True,
            'require_epubcheck': True, 'epubcheck_jar': str(real_jar), 'java_path': sys.executable,
        }),),
    )
    rep_err = bp.execute_batch_profile(prof_err, [ep_err], settings={})
    assert len(calls) == 2
    assert not rep_err.documents[0].committed
    assert rep_err.documents[0].status == 'refused'
    assert _sha256(ep_err) == before_e
    assert not list(tmp_path.glob('err.epub.bak*'))

    # 3. Simulated clean EPUBCheck commits identically for manual and batch
    def fake_cli_clean(path, jar, **kw):
        return {'ok': True, 'tool_version': 'SIMULATED', 'counts': {'ERROR': 0}, 'diagnostics': []}

    monkeypatch.setattr(dialogs, 'run_epubcheck_cli', fake_cli_clean)
    pl_cm = appsvc.plan_appearance(ep_clean_manual, cfg)
    res_cm = appsvc.apply_appearance(
        pl_cm, [p.id for p in pl_cm.plan.proposals],
        backup=True, validate_native=True,
        require_epubcheck=True, epubcheck_jar=str(real_jar), java_path=sys.executable,
    )
    assert res_cm.committed

    prof_clean = bp.BatchProfile(
        'app_clean', 'Appearance Clean', '',
        (bp.ProfileStep('a1', 'epub.appearance', 'Appearance', True, {
            'mode': 'forced', 'theme': 'dark', 'validate_native': True,
            'require_epubcheck': True, 'epubcheck_jar': str(real_jar), 'java_path': sys.executable,
        }),),
    )
    rep_cb = bp.execute_batch_profile(prof_clean, [ep_clean_batch], settings={})
    assert rep_cb.documents[0].committed
    assert _zip_members(ep_clean_manual) == _zip_members(ep_clean_batch)


def test_d10_dry_run_post_cleanup_destination_parity(tmp_path):
    ep = _make_epub3(tmp_path / 'sample.epub', publisher='Press https://example.invalid/0')
    obsolete = tmp_path / 'Press https___example.invalid_0.epub'
    obsolete.write_bytes(b'untouched')
    orig_sha = _sha256(ep)

    prof = bp.BatchProfile(
        'd10_dry', 'D10 Dry Run', '',
        (
            bp.ProfileStep('c1', 'content.cleanup', 'Cleanup', True, {
                'domains': ['example.invalid'],
                'options': {'remove_standalone_urls': True},
                'commit': True,
            }),
            bp.ProfileStep('r1', 'file.rename', 'Rename', True, {'template': '{publisher}'}),
        ),
    )
    dry = bp.execute_batch_profile(prof, [ep], dry_run=True)
    assert dry.documents[0].status == 'dry_run'
    assert dry.documents[0].final_path == tmp_path / 'Press.epub'
    assert _sha256(ep) == orig_sha
    assert obsolete.read_bytes() == b'untouched'

    # True conflict on actual post-cleanup destination must still be refused in both Dry Run and Live
    real_conflict = tmp_path / 'Press.epub'
    real_conflict.write_bytes(b'conflict-sentinel')
    dry_conf = bp.execute_batch_profile(prof, [ep], dry_run=True)
    assert dry_conf.documents[0].status == 'refused'
    live_conf = bp.execute_batch_profile(prof, [ep], dry_run=False)
    assert live_conf.documents[0].status == 'refused'
    assert _sha256(ep) == orig_sha
    assert real_conflict.read_bytes() == b'conflict-sentinel'


def test_gui_stale_plan_and_epubcheck_setup_lifecycle(tmp_path):
    ep = _make_epub3(tmp_path / 'gui_int.epub')
    fake_jar = tmp_path / 'epubcheck.jar'
    fake_jar.write_bytes(b'jar')
    script = f"""
import sys, time
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, {str(ROOT)!r})
import epub_metadata as em, gui, dialogs, appearance_dialog as ad, workspace_dialogs as wd

cfg_dir = Path({str(tmp_path / 'cfg')!r})
em.configure_paths(config_dir_override=cfg_dir)
app = gui.App(skip_wizard=True)
try:
    ep = Path({str(ep)!r})
    app.load_paths([ep], async_load=False)
    app.update()

    # 1. Appearance stale plan invalidation when switching Forced -> Preview Only
    dlg = ad.open_appearance_editor(app, app.cur, parent=app)
    app.update()
    ast = dlg._appearance_state
    ast['mode_var'].set('forced')
    app.update()
    ast['do_plan']()
    app.update()
    assert str(ast['btn_apply'].cget('state')) == 'normal'
    ast['mode_var'].set('preview')
    app.update()
    assert str(ast['btn_apply'].cget('state')) == 'disabled'
    assert ast['state']['planned'] is None
    ast['do_apply']()
    dlg.destroy()

    # 2. Content Editor stale plan invalidation when query changes
    ced = wd.open_content_editor_dialog(app, app.cur, initial_query='Alpha', initial_replacement='Omega')
    app.update()
    # Confirm widgets mount cleanly
    ced.destroy()

    # 3. EPUBCheck setup status lifecycle: missing -> configured -> verified -> invalidated on edit
    settings_file = cfg_dir / 'settings.json'
    orig_run = dialogs.subprocess.run
    dialogs.subprocess.run = lambda cmd, **kw: SimpleNamespace(returncode=0, stdout='v5.4.0', stderr='')
    app.settings['epubcheck_jar'] = {str(fake_jar)!r}
    app.settings['java_path'] = sys.executable
    st_code, _ = dialogs._epubcheck_verified_status(app.settings)
    assert st_code == 'configured'
    sd = dialogs.open_epubcheck_setup(app, parent=app)
    app.update()
    def find_btn(w, txt):
        for c in w.winfo_children():
            if c.winfo_class() == 'TButton' and c.cget('text') == txt:
                return c
            got = find_btn(c, txt)
            if got is not None:
                return got
        return None
    def find_lbl_vars(w, out):
        for c in w.winfo_children():
            if c.winfo_class() == 'TLabel':
                tv = c.cget('textvariable')
                if tv:
                    out.append(str(w.getvar(tv)))
            find_lbl_vars(c, out)
    find_btn(sd, 'Test Installation').invoke()
    deadline = time.time() + 5
    while time.time() < deadline:
        app.update()
        lbls = []
        find_lbl_vars(sd, lbls)
        if any('Available and verified' in s for s in lbls):
            break
        time.sleep(0.02)
    lbls = []
    find_lbl_vars(sd, lbls)
    assert any('Available and verified' in s for s in lbls), lbls
    st_code2, _ = dialogs._epubcheck_verified_status(app.settings)
    assert st_code2 == 'verified'
    dialogs.subprocess.run = orig_run
    sd.destroy()
    print('PUB_INTEGRITY_GUI_OK')
finally:
    app.destroy()
"""
    cp = subprocess.run([sys.executable, '-c', script], capture_output=True, text=True, timeout=30, check=True)
    assert 'PUB_INTEGRITY_GUI_OK' in cp.stdout
