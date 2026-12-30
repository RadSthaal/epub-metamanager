"""Focused unit tests for the cross-platform GUI & visual verification harness and workflow."""
from __future__ import annotations

import hashlib
import json
import re
import zipfile
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from tools import gui_visual_verify as gvv

ROOT = Path(__file__).resolve().parent.parent
WF_PATH = ROOT / '.github' / 'workflows' / 'gui-visual-verify.yml'


def test_workflow_security_triggers_runners_and_retention():
    txt = WF_PATH.read_text('utf-8')
    # Never runs on ordinary push / pull_request commits
    assert re.search(r'^\s*push:\s*$', txt, re.M) is None
    assert re.search(r'^\s*pull_request:\s*$', txt, re.M) is None
    assert 'workflow_dispatch:' in txt
    assert 'workflow_run:' in txt
    assert 'Release Build (Draft)' in txt

    # Covers all four free GitHub-hosted runner targets
    for runner in ('macos-15', 'macos-15-intel', 'windows-latest', 'ubuntu-22.04'):
        assert runner in txt
    for plat in ('macOS-arm64', 'macOS-x64', 'Windows-x64', 'Linux-x64'):
        assert plat in txt

    # Strictly read-only permissions, pinned action SHAs, 14-day artifact retention, zero private secrets/tunnels
    assert 'contents: write' not in txt
    assert 'actions: read' in txt
    assert 'persist-credentials: false' in txt
    assert 'retention-days: 14' in txt
    assert 'GITHUB_STEP_SUMMARY' in txt
    assert 'VT_API_KEY' not in txt
    assert 'HARDCOVER' not in txt.upper()
    assert 'ngrok' not in txt.lower()
    assert 'cloudflare' not in txt.lower()
    uses_lines = [ln.strip() for ln in txt.splitlines() if ln.strip().startswith('uses:')]
    assert uses_lines
    for ln in uses_lines:
        assert re.search(r'@[0-9a-f]{40}\b', ln), f'Action not pinned to full SHA: {ln}'


def test_capture_specific_window_refuses_without_target_handle(tmp_path):
    out = tmp_path / 'nope.png'
    ok, detail = gvv.capture_specific_window(out, hwnd=None, pid=None, xid=None)
    assert ok is False
    assert not out.exists()
    assert 'refus' in detail.lower() or 'unavailable' in detail.lower() or 'no ' in detail.lower()


def test_macos_community_test_build_workflow_invariants():
    wf = ROOT / '.github' / 'workflows' / 'macos-community-test-build.yml'
    txt = wf.read_text('utf-8')
    # Manual dispatch only; never creates tags or GitHub Releases
    assert 'workflow_dispatch:' in txt
    assert re.search(r'^\s*push:\s*$', txt, re.M) is None
    assert re.search(r'^\s*pull_request:\s*$', txt, re.M) is None
    assert 'action-gh-release' not in txt
    assert 'gh release create' not in txt
    assert 'git tag' not in txt

    # Strictly read-only, pinned SHAs, 14-day retention, free macos-15 ARM64 runner
    assert 'contents: write' not in txt
    assert 'contents: read' in txt
    assert 'persist-credentials: false' in txt
    assert 'retention-days: 14' in txt
    assert 'macos-15' in txt
    assert 'macOS-arm64' in txt
    assert 'VT_API_KEY' not in txt
    assert 'HARDCOVER' not in txt.upper()
    uses_lines = [ln.strip() for ln in txt.splitlines() if ln.strip().startswith('uses:')]
    assert uses_lines
    for ln in uses_lines:
        assert re.search(r'@[0-9a-f]{40}\b', ln), f'Action not pinned to full SHA: {ln}'

    # Reuses official packaging, verifies SHA-256, runs smoke + HTTPS tests, preserves Pillow disclosure
    for required in (
        'packaging/epub_metadata_editor.spec',
        'packaging/generate_sbom.py',
        'packaging/package_release.py',
        'requirements-constraints.txt',
        'shasum -a 256',
        '--gui-smoke-test',
        '--diagnostics-out',
        '--verify-https',
        'CVE-2026-137940',
        'UNOFFICIAL',
    ):
        assert required in txt, f'Missing required safeguard/step: {required}'


def test_sanitize_public_text_strips_secrets_and_personal_paths():
    synth_key = 'AIza' + 'SyntheticExampleKey9876543210123456'
    sample = (
        f'Error opening C:\\Users\\alice\\books\\secret.epub '
        f'or /Users/bob/Desktop/a.pdf and /home/carol/x.epub '
        f'url=https://example.com/?key={synth_key} Bearer eyJSynthTokenValue12345'
    )
    cleaned = gvv.sanitize_public_text(sample)
    assert 'alice' not in cleaned
    assert 'bob' not in cleaned
    assert 'carol' not in cleaned
    assert synth_key not in cleaned
    assert 'eyJSynthTokenValue12345' not in cleaned
    assert '<HOME>' in cleaned
    assert '[REDACTED]' in cleaned


def test_validate_captured_image_rejects_blank_and_tiny_accepts_rendered(tmp_path):
    # Blank white image
    blank = tmp_path / 'blank.png'
    Image.new('RGB', (800, 600), '#ffffff').save(blank)
    ok_b, msg_b = gvv.validate_captured_image(blank)
    assert ok_b is False
    assert 'blank' in msg_b.lower() or 'uniform' in msg_b.lower()

    # Tiny image
    tiny = tmp_path / 'tiny.png'
    im_t = Image.new('RGB', (80, 60), '#112233')
    ImageDraw.Draw(im_t).rectangle((0, 0, 40, 30), fill='#eeeeee')
    im_t.save(tiny)
    ok_t, msg_t = gvv.validate_captured_image(tiny)
    assert ok_t is False
    assert 'small' in msg_t.lower()

    # Realistic multi-color image
    real = tmp_path / 'real.png'
    im_r = Image.new('RGB', (1088, 700), '#202225')
    draw = ImageDraw.Draw(im_r)
    draw.rectangle((10, 10, 300, 690), fill='#2b2f36')
    draw.rectangle((320, 40, 1060, 200), fill='#1d65c1')
    im_r.save(real)
    ok_r, _msg_r = gvv.validate_captured_image(real)
    assert ok_r is True


def test_render_reports_separates_unavailable_and_documents_boundaries(tmp_path):
    results = {
        'mode': 'source',
        'generated_at': '2026-12-29T20:00:00Z',
        'environment': {
            'os': 'macOS 15', 'arch': 'arm64', 'python': '3.13.17',
            'tcl_tk': '8.6 / 8.6', 'tk_scaling': '1.00', 'screen': '1440x900',
        },
        'widget_assertions': [{'name': 'contrast', 'status': gvv.STATUS_PASS, 'detail': '5.7:1'}],
        'frozen_checks': [],
        'https_checks': [{'name': 'tls', 'status': gvv.STATUS_PASS, 'detail': 'HTTP 200'}],
        'visual_captures': [
            {'name': 'main_light', 'status': gvv.STATUS_UNAVAILABLE, 'detail': 'screencapture denied', 'file': ''},
        ],
        'diagnostics': 'Pillow=13.0.0',
        'app_log': 'INFO startup',
    }
    gvv.render_reports(results, tmp_path)
    data = json.loads((tmp_path / 'report.json').read_text('utf-8'))
    assert data['summary_counts'] == {'PASSED': 2, 'FAILED': 0, 'UNAVAILABLE': 1}
    md = (tmp_path / 'report.md').read_text('utf-8')
    assert 'UNAVAILABLE' in md
    assert 'Acceptance Boundaries' in md
    assert 'not' in md.lower() and 'interactive' in md.lower()
    html_txt = (tmp_path / 'report.html').read_text('utf-8')
    assert 'No validated screenshots were captured' in html_txt


def test_extract_release_archive_verifies_sha256_and_blocks_traversal(tmp_path):
    zpath = tmp_path / 'sample.zip'
    with zipfile.ZipFile(zpath, 'w') as zf:
        zf.writestr('pkg/ok.txt', b'hello')
    good_sha = hashlib.sha256(zpath.read_bytes()).hexdigest()
    sums = tmp_path / 'SHA256SUMS.txt'
    sums.write_text(f'{good_sha}  sample.zip\n', 'utf-8')

    out_ok = tmp_path / 'out_ok'
    gvv.extract_release_archive(zpath, out_ok, checksums_path=sums)
    assert (out_ok / 'pkg' / 'ok.txt').read_bytes() == b'hello'

    # Wrong checksum rejected
    sums.write_text('0' * 64 + '  sample.zip\n', 'utf-8')
    with pytest.raises(ValueError, match='SHA-256 mismatch'):
        gvv.extract_release_archive(zpath, tmp_path / 'out_bad_sha', checksums_path=sums)

    # Path traversal rejected
    evil = tmp_path / 'evil.zip'
    with zipfile.ZipFile(evil, 'w') as zf:
        zf.writestr('../escape.txt', b'nope')
    with pytest.raises(ValueError, match='path-traversal'):
        gvv.extract_release_archive(evil, tmp_path / 'out_evil')


# ---------------------------------------------------------------------------
# Targeted RC2 Acceptance Regressions (W1, W2, W3, Q2, W4)
# ---------------------------------------------------------------------------

def test_w3_extract_release_archive_blocks_relative_chained_cycles_hardlinks_and_preserves_internal(tmp_path):
    import io
    import os
    import stat
    import tarfile
    from unittest.mock import patch

    # Detect whether OS permits unprivileged symlink creation (Linux/macOS always; Windows needs Dev Mode).
    can_symlink = False
    probe_link = tmp_path / '_sym_probe'
    try:
        os.symlink('target', probe_link)
        can_symlink = True
        probe_link.unlink()
    except OSError:
        can_symlink = False

    # 1. Legitimate internal relative symlink allowed (ZIP & TAR.GZ)
    z_ok = tmp_path / 'internal.zip'
    with zipfile.ZipFile(z_ok, 'w') as zf:
        zf.writestr('local.txt', b'ok')
        zi = zipfile.ZipInfo('sub/link')
        zi.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(zi, '../local.txt')

    t_ok = tmp_path / 'internal.tar.gz'
    with tarfile.open(t_ok, 'w:gz') as tf:
        data = b'ok'
        ti_f = tarfile.TarInfo('local.txt')
        ti_f.size = len(data)
        tf.addfile(ti_f, io.BytesIO(data))
        ti_l = tarfile.TarInfo('sub/link')
        ti_l.type = tarfile.SYMTYPE
        ti_l.linkname = '../local.txt'
        tf.addfile(ti_l)

    if can_symlink:
        gvv.extract_release_archive(z_ok, tmp_path / 'z_ok')
        assert (tmp_path / 'z_ok' / 'sub' / 'link').is_symlink()
        gvv.extract_release_archive(t_ok, tmp_path / 't_ok')
        assert (tmp_path / 't_ok' / 'sub' / 'link').is_symlink()
    else:
        created = []
        with patch.object(gvv, '_create_verified_symlink', side_effect=lambda lt, tp, _d: created.append((lt, tp.name))):
            gvv.extract_release_archive(z_ok, tmp_path / 'z_ok')
            gvv.extract_release_archive(t_ok, tmp_path / 't_ok')
        assert created == [('../local.txt', 'link'), ('../local.txt', 'link')]

    # 2. Direct relative escape rejected (ZIP & TAR.GZ)
    z_esc = tmp_path / 'esc.zip'
    with zipfile.ZipFile(z_esc, 'w') as zf:
        zi = zipfile.ZipInfo('sub/link')
        zi.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(zi, '../../sibling.txt')
    with pytest.raises(ValueError, match='escapes'):
        gvv.extract_release_archive(z_esc, tmp_path / 'z_esc')
    assert not (tmp_path / 'z_esc' / 'sub' / 'link').exists()

    t_esc = tmp_path / 'esc.tar.gz'
    with tarfile.open(t_esc, 'w:gz') as tf:
        ti_l = tarfile.TarInfo('sub/link')
        ti_l.type = tarfile.SYMTYPE
        ti_l.linkname = '../../sibling.txt'
        tf.addfile(ti_l)
    with pytest.raises(ValueError, match='escapes'):
        gvv.extract_release_archive(t_esc, tmp_path / 't_esc')

    # 3. Chained symlink escape rejected
    z_chain = tmp_path / 'chain.zip'
    with zipfile.ZipFile(z_chain, 'w') as zf:
        zi1 = zipfile.ZipInfo('a/l1')
        zi1.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(zi1, '../b')
        zi2 = zipfile.ZipInfo('b')
        zi2.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(zi2, '../outside.txt')
    with pytest.raises(ValueError, match='escapes'):
        gvv.extract_release_archive(z_chain, tmp_path / 'z_chain')

    # 4. Symlink cycle rejected
    z_cyc = tmp_path / 'cyc.zip'
    with zipfile.ZipFile(z_cyc, 'w') as zf:
        zi1 = zipfile.ZipInfo('a')
        zi1.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(zi1, 'b')
        zi2 = zipfile.ZipInfo('b')
        zi2.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(zi2, 'a')
    with pytest.raises(ValueError, match='cycle'):
        gvv.extract_release_archive(z_cyc, tmp_path / 'z_cyc')

    # 5. Hardlink rejected in TAR.GZ
    t_hl = tmp_path / 'hl.tar.gz'
    with tarfile.open(t_hl, 'w:gz') as tf:
        ti_h = tarfile.TarInfo('hard')
        ti_h.type = tarfile.LNKTYPE
        ti_h.linkname = 'other'
        tf.addfile(ti_h)
    with pytest.raises(ValueError, match='hardlink'):
        gvv.extract_release_archive(t_hl, tmp_path / 't_hl')

    # 6. File extracted beneath a symlink parent directory rejected (order-independent)
    z_dirlink = tmp_path / 'dirlink.zip'
    with zipfile.ZipFile(z_dirlink, 'w') as zf:
        zf.writestr('linkdir/payload.txt', b'bad')
        zi = zipfile.ZipInfo('linkdir')
        zi.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(zi, 'realdir')
    with pytest.raises(ValueError, match='symlink parent'):
        gvv.extract_release_archive(z_dirlink, tmp_path / 'z_dirlink')

    # 7. Ambiguous executables rejected by locate_frozen_executable
    import app_info
    amb = tmp_path / 'amb'
    for d in ('one', 'two'):
        p = amb / d / app_info.APP_NAME / f'{app_info.APP_NAME}.exe'
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b'exe')
    with pytest.raises(ValueError, match='Ambiguous'):
        gvv.locate_frozen_executable(amb, platform_name='win32')


def test_q2_frozen_verification_fails_missing_truststore_early_exit_and_supports_file_outputs(tmp_path):
    import subprocess
    from unittest.mock import Mock, patch

    def _run_mock(*, missing=False, empty_stdout=False, early_exit=False, write_files=False):
        exe = tmp_path / f'fixture_{missing}_{empty_stdout}_{early_exit}_{write_files}'
        exe.write_bytes(b'stub')

        def _fake_run(cmd, **_kw):
            out = 'EPUB MetaManager 1.0.0-rc.2'
            if '--version-out' in cmd and write_files:
                Path(cmd[cmd.index('--version-out') + 1]).write_text('EPUB MetaManager 1.0.0-rc.2\n', 'utf-8')
            if '--gui-smoke-test' in cmd:
                Path(cmd[cmd.index('--diagnostics-out') + 1]).write_text(
                    'Packaged executable\n'
                    f'Dependencies: Pillow=13.0.0, truststore={"not installed" if missing else "0.10.5"}, certifi=2026.11.20\n'
                    f'TLS trust backend: {"certifi (fallback CA bundle)" if missing else "truststore (native OS certificate store)"}\n'
                    'Java available: no\n',
                    'utf-8',
                )
                log = Path(cmd[cmd.index('--config-dir') + 1]) / 'logs' / 'app.log'
                log.parent.mkdir(parents=True, exist_ok=True)
                log.write_text('[INFO] epub_editor.app: Starting fixture\n', 'utf-8')
            if '--verify-https' in cmd:
                out = 'tls_ok=True http_status=200'
                if '--verify-https-out' in cmd and write_files:
                    Path(cmd[cmd.index('--verify-https-out') + 1]).write_text(
                        json.dumps({
                            'ok': True, 'tls_ok': True, 'endpoint_ok': True,
                            'transport_verified': True, 'backend': 'truststore',
                            'http_status': 200, 'detail': 'ok',
                        }),
                        'utf-8',
                    )
            return subprocess.CompletedProcess(cmd, 0, '' if empty_stdout else out, '')

        child = Mock(pid=1234, returncode=(1 if early_exit else None))
        child.poll.return_value = 1 if early_exit else None
        with patch.object(gvv, 'create_synthetic_epub', return_value=tmp_path / 'fake.epub'), \
             patch.object(gvv, '_collect_env_info', return_value={}), \
             patch.object(gvv.subprocess, 'run', _fake_run), \
             patch.object(gvv.subprocess, 'Popen', return_value=child), \
             patch.object(gvv.time, 'sleep'), \
             patch.object(gvv, 'capture_specific_window', return_value=(False, 'no display')):
            return gvv.run_frozen_verification(tmp_path / 'out', executable=exe, run_https_check=True)

    # Missing truststore / fallback MUST FAIL
    res_miss = _run_mock(missing=True)
    assert any(c['name'] == 'Frozen truststore & certifi diagnostics' and c['status'] == gvv.STATUS_FAIL for c in res_miss['frozen_checks'])

    # Early exit (rc=1) MUST FAIL (not UNAVAILABLE)
    res_early = _run_mock(early_exit=True)
    assert all(c['status'] == gvv.STATUS_FAIL for c in res_early['visual_captures'])

    # Windows console=False (empty stdout) passes using structured file outputs
    res_files = _run_mock(empty_stdout=True, write_files=True)
    assert any(c['name'] == 'Frozen --version' and c['status'] == gvv.STATUS_PASS for c in res_files['frozen_checks'])
    assert any(c['name'] == 'Frozen --verify-https (public endpoint)' and c['status'] == gvv.STATUS_PASS for c in res_files['https_checks'])
    # Live running process with unavailable capture stays UNAVAILABLE (never PASSED or falsely FAILED)
    assert all(c['status'] == gvv.STATUS_UNAVAILABLE for c in res_files['visual_captures'])


def test_w1_provenance_verification_and_producer_checksums(tmp_path):
    sha_a = 'a' * 40
    sha_b = 'b' * 40
    base_meta = {
        'id': 99999,
        'repository': {'full_name': 'RadSthaal/epub-metamanager'},
        'head_repository': {'full_name': 'RadSthaal/epub-metamanager'},
        'path': '.github/workflows/release.yml',
        'status': 'completed',
        'conclusion': 'success',
        'event': 'push',
        'head_branch': 'v1.0.0-rc.2',
        'head_sha': sha_a,
    }
    prov = gvv.verify_workflow_run_provenance(
        base_meta,
        expected_repo='RadSthaal/epub-metamanager',
        expected_tag='v1.0.0-rc.2',
        expected_head_sha=sha_a,
    )
    assert prov['head_sha'] == sha_a and prov['run_id'] == '99999'

    # Reject wrong repo, fork head_repository, wrong workflow, failed run, untrusted event, mismatched SHA/tag
    for patch_kw, msg in (
        ({'repository': {'full_name': 'evil/repo'}}, 'repository mismatch'),
        ({'head_repository': {'full_name': 'fork/epub-metamanager'}}, 'head_repository mismatch'),
        ({'path': '.github/workflows/other.yml'}, 'path mismatch'),
        ({'conclusion': 'failure'}, 'not successfully completed'),
        ({'event': 'pull_request'}, 'Untrusted workflow run event'),
        ({'head_sha': sha_b}, 'head_sha mismatch'),
        ({'head_branch': 'v0.0.1'}, 'tag/branch mismatch'),
    ):
        bad = dict(base_meta, **patch_kw)
        with pytest.raises(ValueError, match=msg):
            gvv.verify_workflow_run_provenance(
                bad,
                expected_repo='RadSthaal/epub-metamanager',
                expected_tag='v1.0.0-rc.2',
                expected_head_sha=sha_a,
            )

    # Producer checksums required; duplicates & tampering rejected
    raw = tmp_path / 'raw'
    d1 = raw / 'release-macOS-arm64'
    d1.mkdir(parents=True)
    arch = d1 / 'EPUB-MetaManager-1.0.0-rc.2-macOS-arm64.zip'
    arch.write_bytes(b'zipbytes')
    good_h = hashlib.sha256(b'zipbytes').hexdigest()

    # Missing producer checksum file fails closed
    with pytest.raises(ValueError, match='Missing producer-supplied checksum'):
        gvv.verify_staged_release_artifacts(raw, tmp_path / 's1', expected_platforms=('macOS-arm64',))

    # Valid producer .sha256 succeeds and records provenance
    (d1 / f'{arch.name}.sha256').write_text(f'{good_h}  {arch.name}\n', 'utf-8')
    res = gvv.verify_staged_release_artifacts(
        raw, tmp_path / 's2',
        expected_platforms=('macOS-arm64',),
        artifact_records=[{'name': 'release-macOS-arm64', 'id': 123456}],
        provenance_meta={'tested_head_sha': sha_a, 'verifier_sha': sha_b, 'run_id': '99999'},
    )
    assert res['checksum_source'] == 'producer-verified'
    assert res['archives']['macOS-arm64']['artifact_id'] == '123456'
    assert res['verifier_sha'] == sha_b and res['tested_head_sha'] == sha_a

    # Tampered archive fails
    arch.write_bytes(b'TAMPERED')
    with pytest.raises(ValueError, match='checksum mismatch'):
        gvv.verify_staged_release_artifacts(raw, tmp_path / 's3', expected_platforms=('macOS-arm64',))

    # Duplicate basename across subdirectories fails
    arch.write_bytes(b'zipbytes')
    d2 = raw / 'dup'
    d2.mkdir()
    (d2 / arch.name).write_bytes(b'other')
    with pytest.raises(ValueError, match='Duplicate artifact basename'):
        gvv.verify_staged_release_artifacts(raw, tmp_path / 's4', expected_platforms=('macOS-arm64',))


def test_w2_community_workflow_gates_and_w1_visual_workflow_provenance():
    # W2: community workflow must NOT stage/upload binaries under always()
    cm = (ROOT / '.github' / 'workflows' / 'macos-community-test-build.yml').read_text('utf-8')
    assert 'if: always()' not in cm
    assert 'if: success()' in cm
    assert 'if: failure() || cancelled()' in cm
    assert 'EPUB-MetaManager-unofficial-test-FAILED-diagnostics-' in cm
    assert 'expected_sha' in cm
    assert 'refs/tags/*' in cm
    assert 'tls trust backend: truststore' in cm.lower()
    assert '--verify-https-out' in cm
    assert '--version-out' in cm

    # W1: visual workflow must NEVER regenerate SHA256SUMS.txt from downloaded bytes
    vw = (ROOT / '.github' / 'workflows' / 'gui-visual-verify.yml').read_text('utf-8')
    assert 'sha256sum *.zip *.tar.gz' not in vw
    assert 'verify_workflow_run_provenance' in vw
    assert 'verify_staged_release_artifacts' in vw
    assert '--provenance-json' in vw
    assert 'expected_head_sha' in vw
    # Revised screenshot capture policy invariants
    assert 'capture_scope:' in vw
    assert '--capture-scope' in vw
    assert 'EPUB_MM_ALLOW_FULLSCREEN_CAPTURE=1' in vw
    assert 'openbox' in vw


def test_fullscreen_capture_authorization_matrix(tmp_path):
    hosted_env = {
        'GITHUB_ACTIONS': 'true',
        'RUNNER_ENVIRONMENT': 'github-hosted',
        gvv.ALLOW_FULLSCREEN_ENV: '1',
    }
    # 1. Default window-only refused even on github-hosted runner with workflow opt-in
    ok, _ = gvv.is_fullscreen_capture_authorized(gvv.CAPTURE_SCOPE_WINDOW_ONLY, env=hosted_env)
    assert ok is False

    # 2. Local machine refused even when CLI explicitly passes window-and-fullscreen
    ok, _ = gvv.is_fullscreen_capture_authorized(gvv.CAPTURE_SCOPE_WINDOW_AND_FULLSCREEN, env={})
    assert ok is False

    # 3. Self-hosted runner refused even with all other flags set
    ok, _ = gvv.is_fullscreen_capture_authorized(
        gvv.CAPTURE_SCOPE_WINDOW_AND_FULLSCREEN,
        env={
            'GITHUB_ACTIONS': 'true',
            'RUNNER_ENVIRONMENT': 'self-hosted',
            gvv.ALLOW_FULLSCREEN_ENV: '1',
        },
    )
    assert ok is False

    # 4. GITHUB_ACTIONS=true alone (without explicit workflow opt-in) MUST be refused
    ok, _ = gvv.is_fullscreen_capture_authorized(
        gvv.CAPTURE_SCOPE_WINDOW_AND_FULLSCREEN,
        env={'GITHUB_ACTIONS': 'true', 'RUNNER_ENVIRONMENT': 'github-hosted'},
    )
    assert ok is False

    # 5. Full valid combination (explicit CLI + github-hosted + explicit workflow env) authorized
    ok, reason = gvv.is_fullscreen_capture_authorized(gvv.CAPTURE_SCOPE_WINDOW_AND_FULLSCREEN, env=hosted_env)
    assert ok is True
    assert 'github-hosted' in reason

    # 6. capture_fullscreen refuses and writes nothing without authorization
    out = tmp_path / 'refused_fullscreen.png'
    ok_fs, _det, method = gvv.capture_fullscreen(
        out,
        capture_scope=gvv.CAPTURE_SCOPE_WINDOW_AND_FULLSCREEN,
        env={'GITHUB_ACTIONS': 'true', 'RUNNER_ENVIRONMENT': 'github-hosted'},
    )
    assert ok_fs is False
    assert method == 'refused'
    assert not out.exists()


def test_render_reports_tracks_capture_method_and_visual_review_status(tmp_path):
    results = {
        'mode': 'frozen',
        'generated_at': '2026-12-30T20:00:00Z',
        'environment': {
            'os': 'macOS 15.8', 'arch': 'arm64', 'python': '3.13.17',
            'tcl_tk': '8.6.18 / 8.6.18', 'tk_scaling': '1.00', 'screen': '1440x900',
            'os_appearance': 'light', 'active_theme': 'dark (pref=dark, ttk=epub-dark, parent=clam)',
            'capture_scope': gvv.CAPTURE_SCOPE_WINDOW_AND_FULLSCREEN,
            'fullscreen_authorized': True,
        },
        'widget_assertions': [],
        'frozen_checks': [],
        'https_checks': [],
        'visual_captures': [
            {
                'name': 'frozen_desktop_dark',
                'status': gvv.STATUS_PASS,
                'detail': '1440x900 PNG',
                'file': 'screenshots/frozen_desktop_dark.png',
                'caption': 'Frozen desktop — Dark',
                'capture_method': 'full-screen-macos',
                'active_theme': 'dark (pref=dark)',
                'os_appearance': 'light',
                'visual_review': gvv.VISUAL_REVIEW_REQUIRED,
            },
            {
                'name': 'menu_file',
                'status': gvv.STATUS_UNAVAILABLE,
                'detail': 'assistive denied',
                'file': '',
                'caption': 'Opened menu — File',
                'capture_method': 'unavailable',
                'active_theme': 'dark',
                'os_appearance': 'light',
                'visual_review': gvv.VISUAL_REVIEW_NOT_CAPTURED,
            },
        ],
    }
    gvv.render_reports(results, tmp_path)
    md = (tmp_path / 'report.md').read_text('utf-8')
    assert 'Capture Method' in md
    assert 'Visual Review' in md
    assert 'full-screen-macos' in md
    assert gvv.VISUAL_REVIEW_REQUIRED in md
    assert gvv.VISUAL_REVIEW_NOT_CAPTURED in md
    assert 'distinct from visual correctness' in md.lower()
    html_txt = (tmp_path / 'report.html').read_text('utf-8')
    assert 'full-screen-macos' in html_txt
    assert gvv.VISUAL_REVIEW_REQUIRED in html_txt
    assert '8.6.18 / 8.6.18' in html_txt


def test_minimize_other_win32_windows_requires_authorization_and_skips_shell():
    class _FakeUser32:
        def __init__(self):
            self.windows = {
                10: (1000, 'TkTopLevel', True),        # keep_pid -> must NOT minimize
                20: (2000, 'ConsoleWindowClass', True),  # runner console -> MUST minimize
                30: (3000, 'Shell_TrayWnd', True),     # taskbar -> must NOT minimize
                40: (4000, 'Progman', True),           # desktop -> must NOT minimize
                50: (5000, 'CASCADIA_HOSTING_WINDOW_CLASS', True),  # Windows Terminal -> MUST minimize
                60: (6000, 'Notepad', False),          # invisible -> skip
            }
            self.minimized = []

        def list_windows(self):
            return list(self.windows.keys())

        def IsWindowVisible(self, hwnd):
            return self.windows[hwnd][2]

        def get_window_pid(self, hwnd):
            return self.windows[hwnd][0]

        def get_window_class(self, hwnd):
            return self.windows[hwnd][1]

        def ShowWindow(self, hwnd, cmd):
            self.minimized.append((hwnd, cmd))

    fake = _FakeUser32()
    # Refused locally / without authorization
    assert gvv._minimize_other_win32_windows(1000, capture_scope=gvv.CAPTURE_SCOPE_WINDOW_ONLY, env={}, user32_mod=fake) == 0
    assert fake.minimized == []

    # Authorized on isolated GitHub-hosted runner
    hosted_env = {
        'GITHUB_ACTIONS': 'true',
        'RUNNER_ENVIRONMENT': 'github-hosted',
        gvv.ALLOW_FULLSCREEN_ENV: '1',
    }
    count = gvv._minimize_other_win32_windows(
        1000, capture_scope=gvv.CAPTURE_SCOPE_WINDOW_AND_FULLSCREEN, env=hosted_env, user32_mod=fake,
    )
    assert count == 2
    assert fake.minimized == [(20, 6), (50, 6)]


def test_w4_source_cover_browser_uses_deterministic_discover_fn():
    import inspect
    body = inspect.getsource(gvv.run_source_verification)
    assert 'discover_fn=' in body
    assert '_deny_external_network' in body
    assert 'discover_covers' in body


def test_w1_gui_visual_verify_imports_and_runs_with_stdlib_only(tmp_path):
    """Ensure minimal CI prepare jobs without third-party site-packages can import and run provenance helpers."""
    import subprocess
    import sys

    script = (
        'import hashlib, pathlib, sys\n'
        f'sys.path.insert(0, {str(ROOT)!r})\n'
        'from tools import gui_visual_verify as g\n'
        'sha = "a" * 40\n'
        'prov = g.verify_workflow_run_provenance(\n'
        '    {"id": 1, "repository": {"full_name": "o/r"}, "head_repository": {"full_name": "o/r"},\n'
        '     "path": ".github/workflows/release.yml", "status": "completed", "conclusion": "success",\n'
        '     "event": "push", "head_branch": "v1.0.0-rc.2", "head_sha": sha},\n'
        '    expected_repo="o/r", expected_tag="v1.0.0-rc.2", expected_head_sha=sha)\n'
        'assert prov["head_sha"] == sha\n'
        f'raw = pathlib.Path({str(tmp_path / "raw")!r}); d = raw / "release-macOS-arm64"; d.mkdir(parents=True)\n'
        'z = d / "app-macOS-arm64.zip"; z.write_bytes(b"ok")\n'
        'h = hashlib.sha256(b"ok").hexdigest()\n'
        '(d / "app-macOS-arm64.zip.sha256").write_text(f"{h}  app-macOS-arm64.zip\\n", "utf-8")\n'
        f'st = g.verify_staged_release_artifacts(raw, pathlib.Path({str(tmp_path / "staged")!r}), expected_platforms=("macOS-arm64",), provenance_meta=prov)\n'
        'assert st["checksum_source"] == "producer-verified"\n'
        'cleaned = g.sanitize_public_text("Authorization: Bearer SynthToken1234567890 https://example.invalid/?key=SynthKeyValue")\n'
        'assert "SynthToken1234567890" not in cleaned and "SynthKeyValue" not in cleaned\n'
        'print("STDLIB_ONLY_OK")\n'
    )
    proc = subprocess.run([sys.executable, '-I', '-S', '-c', script], capture_output=True, text=True, timeout=15)
    assert proc.returncode == 0, f'STDLIB probe failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}'
    assert 'STDLIB_ONLY_OK' in proc.stdout
