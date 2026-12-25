"""Regression tests for shared approval lifecycle, validation policy, CSS repair validation, and EPUBCheck status."""

from __future__ import annotations

import hashlib
import shutil
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

import appearance_service as appsvc
import content_editor as ce
import dialogs
import epub_metadata as em
import epub_repair as er
import image_optimizer as iopt
import native_validation as nv
import operations as ops
import persistence as tx

ROOT = Path(__file__).resolve().parents[1]
OFFICIAL_EPUBCHECK_JAR = ROOT / '.tools' / 'epubcheck' / 'epubcheck-5.4.0' / 'epubcheck.jar'


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_epub3(
    path: Path,
    *,
    body_html: str = '<h1>Chapter One</h1><p id="p1">Alpha beta gamma.</p>',
    css_bytes: bytes = b'body { color: #222; background-color: #fff; }\n',
    css_media_type: str = 'text/css',
    css_linked: bool = True,
    css_href: str = 'book.css',
    extra_manifest: str = '',
    extra_files: dict[str, bytes] | None = None,
) -> Path:
    link = f'<link rel="stylesheet" href="{css_href}"/>' if css_linked else ''
    opf = (
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
        '<dc:identifier id="uid">urn:uuid:12345678-1234-5678-9abc-123456789abc</dc:identifier>'
        '<dc:title>Contract Book</dc:title><dc:language>en</dc:language>'
        '<dc:publisher>Example Press</dc:publisher>'
        '</metadata><manifest>'
        '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
        '<item id="one" href="one.xhtml" media-type="application/xhtml+xml"/>'
        f'<item id="css" href="{css_href}" media-type="{css_media_type}"/>'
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
        f'{link}</head><body>{body_html}</body></html>'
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
        zf.writestr(f'OEBPS/{css_href}', css_bytes)
        for name, data in (extra_files or {}).items():
            zf.writestr(name, data)
    return path


def test_approval_lifecycle_generation_and_invalidation(tmp_path):
    ep = _make_epub3(tmp_path / 'lc.epub')
    lc = ops.ApprovalLifecycle()

    # 1. Config change during pending plan rejects late worker result.
    r1 = lc.begin('content.find_replace', ep, {'q': 'Alpha', 'r': 'Omega'})
    assert not lc.accept(r1, {'items': 1}, current_config={'q': 'Beta', 'r': 'Omega'})
    assert lc.approved_plan is None

    # 2. Out-of-order completion: gen 1 finishing after gen 2 starts is discarded.
    r_old = lc.begin('content.find_replace', ep, {'q': 'Alpha'})
    r_new = lc.begin('content.find_replace', ep, {'q': 'Beta'})
    assert r_new.generation > r_old.generation
    assert not lc.accept(r_old, {'stale': True}, current_config={'q': 'Beta'})
    assert lc.accept(r_new, {'fresh': True}, current_config={'q': 'Beta'})
    pl, err = lc.verify_for_apply(current_path=ep, current_config={'q': 'Beta'})
    assert err == '' and pl == {'fresh': True}

    # 3. Starting a new plan immediately clears previous approval.
    r3 = lc.begin('content.find_replace', ep, {'q': 'Gamma'})
    assert lc.approved_plan is None
    assert lc.verify_for_apply(current_path=ep, current_config={'q': 'Gamma'})[0] is None

    # 4. Cancellation invalidates in-flight request.
    assert lc.cancel() is True
    assert not lc.accept(r3, {'cancelled': True}, current_config={'q': 'Gamma'})

    # 5. Disk revision change blocks apply.
    r4 = lc.begin('content.find_replace', ep, {'q': 'Alpha'})
    assert lc.accept(r4, {'ok': True}, current_config={'q': 'Alpha'})
    ep.write_bytes(ep.read_bytes() + b'\x00')
    pl, err = lc.verify_for_apply(current_path=ep, current_config={'q': 'Alpha'})
    assert pl is None and 'disk' in err.lower()

    # 6. Closing dialog permanently rejects late completion and apply.
    r5 = lc.begin('content.find_replace', ep, {'q': 'Alpha'})
    lc.close()
    assert not lc.accept(r5, {'late': True}, current_config={'q': 'Alpha'})
    assert lc.verify_for_apply(current_path=ep, current_config={'q': 'Alpha'})[0] is None


def test_content_editor_and_image_optimizer_service_guards(tmp_path):
    ep = _make_epub3(tmp_path / 'guards.epub')
    before = _sha256(ep)

    plan = ce.plan_find_replace(ep, 'Alpha', 'Omega')
    assert plan.items
    assert plan.request_params is not None
    wrong_params = dict(plan.request_params, replacement='Tampered')
    with pytest.raises(tx.IntegrityError, match='changed since planning'):
        ce.apply_content_edits(plan, [plan.items[0].edit_id], expected_params=wrong_params)
    assert _sha256(ep) == before

    # Element removal plan also binds request_params
    rplan = ce.plan_remove_element(ep, 'OEBPS/one.xhtml', 'p1')
    assert rplan.request_params is not None
    with pytest.raises(tx.IntegrityError, match='changed since planning'):
        ce.apply_content_edits(
            rplan,
            [rplan.items[0].edit_id],
            expected_params=dict(rplan.request_params, element_id='other'),
        )
    assert _sha256(ep) == before

    # Image optimizer refuses mismatched options and stale snapshot before write
    snap = tx.Snapshot.read(ep)
    with pytest.raises(tx.IntegrityError, match='changed since preview'):
        iopt.optimize_epub_images(
            ep,
            mode='lossless',
            dry_run=False,
            expected_options={'mode': 'reader_compatible', 'quality': 82, 'max_dimension': None, 'allow_webp': False},
            expected_snapshot=snap,
        )
    assert _sha256(ep) == before

    # Mutate file on disk and verify stale snapshot rejection
    _make_epub3(ep, body_html='<h1>Changed</h1><p id="p1">Updated on disk.</p>')
    after_disk = _sha256(ep)
    with pytest.raises(tx.IntegrityError):
        iopt.optimize_epub_images(
            ep,
            mode='lossless',
            dry_run=False,
            expected_options={'mode': 'lossless', 'quality': 82, 'max_dimension': None, 'allow_webp': False},
            expected_snapshot=snap,
        )
    assert _sha256(ep) == after_disk


def test_validation_policy_never_downgrades_required_epubcheck(tmp_path):
    ep = _make_epub3(tmp_path / 'pol.epub')
    policy = nv.resolve_validation_policy(
        validate_native=True,
        require_epubcheck=True,
        epubcheck_jar='',
        java_path='java',
        settings={'epubcheck_jar': str(tmp_path / 'other.jar'), 'java_path': 'java'},
        explicit_jar_key=True,
    )
    assert policy.require_epubcheck is True
    assert policy.epubcheck_jar == ''
    with pytest.raises(tx.IntegrityError, match='not configured or not found'):
        nv.run_required_validation_gate(ep, policy, stage='Candidate')


def test_appearance_restore_enforces_required_epubcheck(tmp_path, monkeypatch):
    ep = _make_epub3(tmp_path / 'restore_req.epub')
    jdir = tmp_path / 'journals'
    cfg = appsvc.build_config(mode='forced', theme='dark')
    planned = appsvc.plan_appearance(ep, cfg, journal_dir=jdir)
    appsvc.apply_appearance(planned, [p.id for p in planned.plan.proposals], backup=True, journal_dir=jdir)
    applied_sha = _sha256(ep)
    fake_jar = tmp_path / 'fake_epubcheck.jar'
    fake_jar.write_bytes(b'jar-placeholder')

    # 1. Missing required JAR refuses restore and leaves EPUB + journal intact.
    with pytest.raises(tx.IntegrityError, match='epubcheck'):
        appsvc.restore_appearance(
            ep, jdir, backup=True, validate_native=True,
            require_epubcheck=True, epubcheck_jar='', java_path=sys.executable,
        )
    assert _sha256(ep) == applied_sha
    assert appsvc.has_recovery_journal(ep, jdir)

    # 2. Simulated incomplete EPUBCheck execution refuses restore.
    def _mk_out(p: Path, engine: str, status: str, complete: bool, diags=(), summary='ok'):
        return nv.DocumentValidationOutcome(
            document_name=p.name, document_path=str(p), format_label='EPUB',
            engine=engine, validator=engine, validator_version='1.0',
            status=status, complete=complete, cancelled=False, elapsed_ms=1.0,
            errors=sum(1 for d in diags if d.severity in ('fatal', 'error')),
            warnings=0, advisories=0, limitations=(), diagnostics=diags, summary=summary,
        )

    def _fake_fail(path, *, engine='native', epubcheck_jar='', java_path='java', limits=None, cancel_event=None):
        p = Path(path)
        outs = []
        if engine in ('native', 'both'):
            outs.append(_mk_out(p, 'native', 'completed', True))
        if engine in ('epubcheck', 'both'):
            outs.append(_mk_out(p, 'epubcheck', 'validator_error', False, summary='boom'))
        return outs

    monkeypatch.setattr(nv, 'validate_single_document', _fake_fail)
    with pytest.raises(tx.IntegrityError, match='did not complete'):
        appsvc.restore_appearance(
            ep, jdir, backup=True, validate_native=True,
            require_epubcheck=True, epubcheck_jar=str(fake_jar), java_path=sys.executable,
        )
    assert _sha256(ep) == applied_sha
    assert appsvc.has_recovery_journal(ep, jdir)

    # 3. Simulated new RSC-005 error on candidate refuses restore.
    def _fake_rsc005(path, *, engine='native', epubcheck_jar='', java_path='java', limits=None, cancel_event=None):
        p = Path(path)
        is_candidate = p.resolve() != ep.resolve()
        diags = ()
        if is_candidate and engine in ('epubcheck', 'both'):
            diags = (nv.ValidationDiagnostic(
                document_name=p.name, document_path=str(p), format_label='EPUB',
                engine='epubcheck', validator='EPUBCheck', validator_version='5.4.0',
                id='RSC-005', severity='error', kind='official', category='markup',
                resource='OEBPS/one.xhtml', line=1, column=1, message='Bad markup',
                specification='', suggestion='',
            ),)
        outs = []
        if engine in ('native', 'both'):
            outs.append(_mk_out(p, 'native', 'completed', True))
        if engine in ('epubcheck', 'both'):
            status = 'completed_with_findings' if diags else 'completed'
            outs.append(_mk_out(p, 'epubcheck', status, True, diags=diags, summary='checked'))
        return outs

    monkeypatch.setattr(nv, 'validate_single_document', _fake_rsc005)
    with pytest.raises(Exception, match='RSC-005|error'):
        appsvc.restore_appearance(
            ep, jdir, backup=True, validate_native=True,
            require_epubcheck=True, epubcheck_jar=str(fake_jar), java_path=sys.executable,
        )
    assert _sha256(ep) == applied_sha
    assert appsvc.has_recovery_journal(ep, jdir)

    # 4. Clean native-only restore succeeds when EPUBCheck is not required.
    monkeypatch.undo()
    res = appsvc.restore_appearance(ep, jdir, backup=True, validate_native=True, require_epubcheck=False)
    assert res.committed
    assert _sha256(ep) != applied_sha
    assert not appsvc.has_recovery_journal(ep, jdir)


@pytest.mark.parametrize('payload,should_offer', [
    (b'{"publisher":"Press","edition":2}', False),
    (b'["a","b"]', False),
    (b'p { definitely not a declaration }', False),
    (b'p { }', False),
    (b'<?xml version="1.0"?><page-template/>', False),
    (b'body { color: #111; background: #fff; }\n', True),
    (b'@charset "utf-8";\n@namespace epub "http://www.idpf.org/2007/ops";\n@media screen { p { margin: 0; } }\n', True),
    (b'@import url("other.css");\n', True),
    (b'@font-face { font-family: "Book"; src: url("f.woff2"); }\n', True),
    (b'body { color: "unterminated', False),
])
def test_css_media_type_repair_structural_validation(tmp_path, payload, should_offer):
    extra_manifest = (
        '<item id="othercss" href="other.css" media-type="text/css"/>'
        '<item id="font1" href="f.woff2" media-type="font/woff2"/>'
    )
    extra_files = {
        'OEBPS/other.css': b'p { margin: 0; }\n',
        'OEBPS/f.woff2': b'wOF2\x00\x01\x00\x00',
    }
    ep = _make_epub3(
        tmp_path / 'css_check.epub',
        css_bytes=payload,
        css_media_type='application/octet-stream',
        css_linked=True,
        extra_manifest=extra_manifest,
        extra_files=extra_files,
    )
    plan = er.plan_epub_repairs(ep)
    mime_items = [it for it in plan.proposals if it.kind == 'media_type_mismatch']
    if should_offer:
        assert mime_items, f'Expected repair offer for {payload!r}'
        res = er.apply_epub_repairs(plan, [mime_items[0].repair_id], backup=True, validate_native=True)
        assert res.committed
        with zipfile.ZipFile(ep, 'r') as zf:
            assert zf.read('OEBPS/book.css') == payload
    else:
        assert not mime_items, f'Unexpected repair offer for invalid CSS {payload!r}: {mime_items}'


def test_css_media_type_repair_rejects_unlinked_and_xpgt(tmp_path):
    ep_unlinked = _make_epub3(
        tmp_path / 'unlinked.epub',
        css_bytes=b'body { color: #111; }\n',
        css_media_type='application/octet-stream',
        css_linked=False,
    )
    assert not [it for it in er.plan_epub_repairs(ep_unlinked).proposals if it.kind == 'media_type_mismatch']

    ep_xpgt = _make_epub3(
        tmp_path / 'xpgt.epub',
        css_bytes=b'<ade:template xmlns:ade="http://ns.adobe.com/2006/ade"/>',
        css_media_type='application/octet-stream',
        css_linked=True,
        css_href='page-template.xpgt',
    )
    assert not [it for it in er.plan_epub_repairs(ep_xpgt).proposals if it.kind == 'media_type_mismatch']


def test_epubcheck_verified_status_lifecycle(tmp_path, monkeypatch):
    cfg_file = tmp_path / 'settings.json'
    monkeypatch.setattr(em, 'config_path', lambda: cfg_file)

    jar = tmp_path / 'epubcheck.jar'
    jar.write_bytes(b'jar')
    java_exe = Path(sys.executable)

    # 1. Verified pair persists across save/load.
    s = dict(em.DEFAULTS)
    s['epubcheck_jar'] = str(jar)
    s['java_path'] = str(java_exe)
    s['epubcheck_verified_jar'] = str(jar)
    s['epubcheck_verified_java'] = str(java_exe)
    s['epubcheck_verified_detail'] = 'EPUBCheck v5.4.0'
    em.save_settings(s)
    reloaded = em.load_settings()
    assert reloaded['epubcheck_verified_jar'] == str(jar)
    assert reloaded['epubcheck_verified_java'] == str(java_exe)
    status, _ = dialogs._epubcheck_verified_status(reloaded)
    assert status == 'verified'

    # 2. Changing epubcheck_jar drops verified state on validate_settings.
    other_jar = tmp_path / 'other.jar'
    other_jar.write_bytes(b'other')
    changed = dict(reloaded, epubcheck_jar=str(other_jar))
    validated = em.validate_settings(changed)
    assert validated['epubcheck_verified_jar'] == ''
    assert validated['epubcheck_verified_java'] == ''
    assert validated['epubcheck_verified_detail'] == ''

    # 3. Deleting the JAR drops live status to failed.
    jar.unlink()
    status_missing, _ = dialogs._epubcheck_verified_status(reloaded)
    assert status_missing == 'failed'


def test_epubcheck_setup_failed_retest_and_fresh_first_test(tmp_path):
    import subprocess
    jar = tmp_path / 'epubcheck.jar'
    jar.write_bytes(b'jar')
    java_exe = Path(sys.executable)
    script = f"""
import sys, time
from pathlib import Path
from types import SimpleNamespace
import tkinter.ttk as ttk
sys.path.insert(0, {str(ROOT)!r})
import epub_metadata as em, gui, dialogs

def _walk(w):
    yield w
    for c in w.winfo_children():
        yield from _walk(c)

def _find_btn(root, text):
    for w in _walk(root):
        if isinstance(w, ttk.Button) and str(w.cget('text')) == text:
            return w
    raise AssertionError(f'Button not found: {{text}}')

def _entries(root):
    return [w for w in _walk(root) if isinstance(w, ttk.Entry)]

def _label_texts(root):
    out = []
    for w in _walk(root):
        if isinstance(w, ttk.Label):
            tv = str(w.cget('textvariable') or '')
            if tv:
                out.append(str(root.getvar(tv)))
            else:
                out.append(str(w.cget('text')))
    return out

# Case A: Fresh config, failed first test must NOT create settings.json
cfg_fresh = Path({str(tmp_path / 'cfg_fresh')!r})
em.configure_paths(config_dir_override=cfg_fresh)
assert not em.config_path().exists()
app = gui.App(skip_wizard=True)
try:
    def _fail_run(*a, **kw):
        return SimpleNamespace(returncode=1, stdout='', stderr='boom')
    dialogs.subprocess.run = _fail_run
    d = dialogs.open_epubcheck_setup(app, parent=app)
    app.update()
    ents = _entries(d)
    ents[0].delete(0, 'end'); ents[0].insert(0, {str(jar)!r})
    ents[1].delete(0, 'end'); ents[1].insert(0, {str(java_exe)!r})
    _find_btn(d, 'Test Installation').invoke()
    deadline = time.time() + 5.0
    while time.time() < deadline and 'Status: Failed' not in _label_texts(d):
        app.update()
        time.sleep(0.02)
    assert 'Status: Failed' in _label_texts(d), _label_texts(d)
    assert not em.config_path().exists()
    d.destroy()

    # Case B: Existing verified config, failed retest clears both memory and disk while keeping paths
    cfg_retest = Path({str(tmp_path / 'cfg_retest')!r})
    em.configure_paths(config_dir_override=cfg_retest)
    s = dict(em.DEFAULTS)
    s['epubcheck_jar'] = {str(jar)!r}
    s['java_path'] = {str(java_exe)!r}
    s['epubcheck_verified_jar'] = {str(jar)!r}
    s['epubcheck_verified_java'] = {str(java_exe)!r}
    s['epubcheck_verified_detail'] = 'EPUBCheck v5.4.0'
    em.save_settings(s)
    app.settings = em.load_settings()
    d2 = dialogs.open_epubcheck_setup(app, parent=app)
    app.update()
    _find_btn(d2, 'Test Installation').invoke()
    deadline = time.time() + 5.0
    while time.time() < deadline and 'Status: Failed' not in _label_texts(d2):
        app.update()
        time.sleep(0.02)
    assert 'Status: Failed' in _label_texts(d2), _label_texts(d2)
    assert app.settings['epubcheck_verified_jar'] == ''
    assert app.settings['epubcheck_verified_java'] == ''
    assert app.settings['epubcheck_jar'] == {str(jar)!r}
    disk = em.load_settings()
    assert disk['epubcheck_verified_jar'] == ''
    assert disk['epubcheck_verified_java'] == ''
    assert disk['epubcheck_jar'] == {str(jar)!r}
    d2.destroy()
finally:
    app.destroy()
"""
    proc = subprocess.run([sys.executable, '-c', script], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, f'stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}'


@pytest.mark.skipif(
    not OFFICIAL_EPUBCHECK_JAR.is_file() or shutil.which('java') is None,
    reason='Official EPUBCheck v5.4.0 JAR or Java not available',
)
def test_official_epubcheck_appearance_apply_and_restore(tmp_path):
    ep = _make_epub3(tmp_path / 'official.epub')
    jdir = tmp_path / 'journals'
    java_bin = shutil.which('java') or 'java'
    orig_bytes = ep.read_bytes()

    cfg = appsvc.build_config(mode='forced', theme='dark')
    planned = appsvc.plan_appearance(ep, cfg, journal_dir=jdir)
    res_apply = appsvc.apply_appearance(
        planned,
        [p.id for p in planned.plan.proposals],
        backup=True,
        validate_native=True,
        epubcheck_jar=str(OFFICIAL_EPUBCHECK_JAR),
        java_path=java_bin,
        require_epubcheck=True,
        journal_dir=jdir,
    )
    assert res_apply.committed
    assert ep.read_bytes() != orig_bytes

    res_restore = appsvc.restore_appearance(
        ep,
        jdir,
        backup=True,
        validate_native=True,
        epubcheck_jar=str(OFFICIAL_EPUBCHECK_JAR),
        java_path=java_bin,
        require_epubcheck=True,
    )
    assert res_restore.committed
    assert not appsvc.has_recovery_journal(ep, jdir)
