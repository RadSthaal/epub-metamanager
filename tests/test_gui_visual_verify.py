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
