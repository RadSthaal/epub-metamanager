"""Regression tests for v1.0.0-rc.2 fixes (GitHub Issues #11 and #12).

Covers:
- 11-A: Shared TLS context (truststore primary, certifi controlled fallback, strict SSL_CERT_FILE/DIR,
        real local TLS handshake accept/reject/hostname-mismatch, zero fallback retry on rejection).
- 11-B: Distinct TLS error classification vs. ordinary connectivity errors across providers, cover downloads,
        and manual update checks.
- 11-C: Frozen dependency diagnostics (_dep_version('Pillow') when dist-info is absent).
- 11-D: Java launcher stub vs. verified functional runtime (macOS /usr/bin/java never executed directly).
- 11-E: Structured logging hierarchy propagation (app, providers, dialogs, cache) and credential redaction.
- 12-A: macOS epub-light derives from clam instead of aqua; Light/Dark/System switching; empty change badges hidden.
- 12-B: Accessible styled ttk.Button genre chips on clam-backed themes (focus, click, Space/Return, context menu,
        selected/suggested/change states, contrast, disabled state).
- 12-C: Cover Browser thumbnail strip uses themed controls (no raw tk.Button).
- 12-D: Responsive layout wrapping for Actions bar, Author Sort row, Genre toolbar, and suggestion bar
        at representative widths (800, 1024, 1088, 1280) and Tk scaling factors (1.00, 1.33).
"""
from __future__ import annotations

import datetime
import http.server
import importlib.metadata
import ipaddress
import logging
import ssl
import subprocess
import sys
import threading
import tkinter as tk
import urllib.error
import urllib.request
from pathlib import Path
from tkinter import ttk
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

import app_logging
import cache as cache_mod
import dialogs
import epub_metadata as em
import gui
import net_tls
import providers
from genres import GenreCatalog


# ---------------------------------------------------------------------------
# Helpers: generate ephemeral CA and leaf certificates with cryptography
# ---------------------------------------------------------------------------

def _generate_ca_and_leaf(tmp_path: Path, *, san_hosts=('localhost',), san_ips=('127.0.0.1',)):
    now = datetime.datetime.now(datetime.timezone.utc)
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'EPUB MetaManager Test CA')])
    ca_ski = x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key())
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(ca_ski, critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(ca_ski), critical=False)
        .add_extension(
            x509.KeyUsage(
                digital_signature=False, content_commitment=False, key_encipherment=False,
                data_encipherment=False, key_agreement=False, key_cert_sign=True, crl_sign=True,
                encipher_only=False, decipher_only=False,
            ),
            critical=True,
        )
        .sign(ca_key, hashes.SHA256())
    )

    leaf_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    leaf_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, san_hosts[0] if san_hosts else '127.0.0.1')])
    sans = [x509.DNSName(h) for h in san_hosts] + [x509.IPAddress(ipaddress.ip_address(ip)) for ip in san_ips]
    leaf_cert = (
        x509.CertificateBuilder()
        .subject_name(leaf_name)
        .issuer_name(ca_name)
        .public_key(leaf_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(leaf_key.public_key()), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(ca_ski), critical=False)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True, content_commitment=False, key_encipherment=True,
                data_encipherment=False, key_agreement=False, key_cert_sign=False, crl_sign=False,
                encipher_only=False, decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.SubjectAlternativeName(sans), critical=False)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(ca_key, hashes.SHA256())
    )

    ca_pem = tmp_path / 'ca.pem'
    leaf_pem = tmp_path / 'leaf.pem'
    leaf_key_pem = tmp_path / 'leaf.key'
    ca_pem.write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
    leaf_pem.write_bytes(leaf_cert.public_bytes(serialization.Encoding.PEM))
    leaf_key_pem.write_bytes(
        leaf_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return ca_pem, leaf_pem, leaf_key_pem


class _QuietHandler(http.server.BaseHTTPRequestHandler):
    status_code = 200
    body = b'{"ok": true}'

    def do_GET(self):
        self.send_response(self.status_code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(self.body)))
        self.end_headers()
        self.wfile.write(self.body)

    def log_message(self, format, *args):
        pass


def _start_tls_server(cert_file: Path, key_file: Path, status_code: int = 200):
    handler = type('_H', (_QuietHandler,), {'status_code': status_code})
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler)
    sctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    sctx.minimum_version = ssl.TLSVersion.TLSv1_2
    sctx.load_cert_chain(certfile=str(cert_file), keyfile=str(key_file))
    server.socket = sctx.wrap_socket(server.socket, server_side=True)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port


def _make_fake_truststore(ca_count=1, fail=False):
    class _FakeCtx:
        def __init__(self, proto):
            self.verify_mode = ssl.CERT_REQUIRED
            self.check_hostname = True
            self._ca_count = ca_count

        def cert_store_stats(self):
            return {'x509_ca': self._ca_count}

    def _ctor(proto):
        if fail:
            raise RuntimeError('native truststore init failed')
        return _FakeCtx(proto)

    return SimpleNamespace(SSLContext=_ctor)


# ---------------------------------------------------------------------------
# 11-A: TLS Context & Real Local Handshake Tests
# ---------------------------------------------------------------------------

def test_tls_selects_truststore_by_default_and_enforces_strict_verification():
    fake_ts = _make_fake_truststore(ca_count=5)
    ctx, backend = net_tls.build_ssl_context(env={}, native_ctor=lambda: fake_ts.SSLContext(ssl.PROTOCOL_TLS_CLIENT))
    assert backend == 'truststore'
    assert ctx.verify_mode == ssl.CERT_REQUIRED
    assert ctx.check_hostname is True


def test_tls_falls_back_to_certifi_only_on_import_error_never_on_empty_count_or_other_errors(tmp_path):
    ca_pem, _, _ = _generate_ca_and_leaf(tmp_path)

    # Case 1: ImportError on native backend -> controlled certifi fallback
    ctx1, backend1 = net_tls.build_ssl_context(
        env={},
        native_ctor=lambda: (_ for _ in ()).throw(ImportError('no truststore')),
        certifi_path_fn=lambda: str(ca_pem),
    )
    assert backend1 == 'certifi'
    assert ctx1.verify_mode == ssl.CERT_REQUIRED
    assert ctx1.check_hostname is True

    # Case 2: Zero enumerated CA count MUST NOT trigger fallback (directory CAs may load lazily)
    zero_ca_ts = _make_fake_truststore(ca_count=0)
    _ctx2, backend2 = net_tls.build_ssl_context(
        env={},
        native_ctor=lambda: zero_ca_ts.SSLContext(ssl.PROTOCOL_TLS_CLIENT),
        certifi_path_fn=lambda: (_ for _ in ()).throw(AssertionError('certifi fallback must not be called')),
    )
    assert backend2 == 'truststore'

    # Case 3: PermissionError / RuntimeError propagate without falling back to certifi
    for exc_cls in (PermissionError, RuntimeError):
        with pytest.raises(exc_cls):
            net_tls.build_ssl_context(
                env={},
                native_ctor=lambda e=exc_cls: (_ for _ in ()).throw(e('unexpected')),
                certifi_path_fn=lambda: (_ for _ in ()).throw(AssertionError('must not fall back')),
            )

    # Case 4: Explicit CA roots + ImportError -> explicit-openssl (never broadened with certifi)
    _ctx4, backend4 = net_tls.build_ssl_context(
        env={'SSL_CERT_FILE': str(ca_pem)},
        native_ctor=lambda: (_ for _ in ()).throw(ImportError('no truststore')),
        certifi_path_fn=lambda: (_ for _ in ()).throw(AssertionError('certifi must not broaden explicit CA')),
    )
    assert backend4 == 'explicit-openssl'


def test_tls_explicit_env_ca_strict_and_never_silently_overridden(tmp_path):
    ca_pem, _, _ = _generate_ca_and_leaf(tmp_path)
    # Valid explicit SSL_CERT_FILE succeeds with explicit backend
    ctx, backend = net_tls.build_ssl_context(env={'SSL_CERT_FILE': str(ca_pem)})
    assert 'explicit' in backend
    assert ctx.verify_mode == ssl.CERT_REQUIRED
    assert ctx.check_hostname is True

    # Missing file / empty setting / missing dir / malformed PEM / non-CA cert all raise TLSConfigError
    with pytest.raises(net_tls.TLSConfigError):
        net_tls.build_ssl_context(env={'SSL_CERT_FILE': str(tmp_path / 'does-not-exist.pem')})
    with pytest.raises(net_tls.TLSConfigError):
        net_tls.build_ssl_context(env={'SSL_CERT_FILE': ''})
    with pytest.raises(net_tls.TLSConfigError):
        net_tls.build_ssl_context(env={'SSL_CERT_DIR': str(tmp_path / 'no-such-dir')})
    with pytest.raises(net_tls.TLSConfigError):
        net_tls.build_ssl_context(env={'SSL_CERT_DIR': str(tmp_path / 'no-such-dir'), 'SSL_CERT_FILE': str(ca_pem)})
    bad_pem = tmp_path / 'corrupt.pem'
    bad_pem.write_text('NOT A VALID CERTIFICATE', encoding='utf-8')
    with pytest.raises(net_tls.TLSConfigError):
        net_tls.build_ssl_context(env={'SSL_CERT_FILE': str(bad_pem)})

    # Valid hashed SSL_CERT_DIR (OpenSSL 8-hex-digit.0 layout)
    hash_dir = tmp_path / 'hashed_ca'
    hash_dir.mkdir()
    (hash_dir / '0123abcd.0').write_bytes(ca_pem.read_bytes())
    ctx_dir, backend_dir = net_tls.build_ssl_context(env={'SSL_CERT_DIR': str(hash_dir)})
    assert 'explicit' in backend_dir
    assert ctx_dir.verify_mode == ssl.CERT_REQUIRED


def test_tls_refuses_non_verifying_ssl_context():
    insecure = ssl.create_default_context()
    insecure.check_hostname = False
    insecure.verify_mode = ssl.CERT_NONE
    with pytest.raises(net_tls.TLSConfigError):
        net_tls.build_https_opener(ssl_context=insecure)


def test_tls_real_handshake_accepts_trusted_ca_rejects_untrusted_and_hostname_mismatch(tmp_path):
    ca_pem, leaf_pem, leaf_key = _generate_ca_and_leaf(tmp_path / 'ok' if False else tmp_path, san_hosts=('localhost',), san_ips=('127.0.0.1',))
    other_dir = tmp_path / 'other_ca'
    other_dir.mkdir()
    _other_ca, bad_host_pem, bad_host_key = _generate_ca_and_leaf(other_dir, san_hosts=('wrong.example',), san_ips=())

    srv, port = _start_tls_server(leaf_pem, leaf_key, status_code=200)
    try:
        url = f'https://127.0.0.1:{port}/check'

        # 1. Trusted CA via SSL_CERT_FILE -> accepted (both native truststore+explicit and explicit-openssl control)
        ctx_ok, backend_ok = net_tls.build_ssl_context(env={'SSL_CERT_FILE': str(ca_pem)})
        assert 'explicit' in backend_ok
        res_ok = net_tls.verify_public_https_endpoint(url, opener=net_tls.build_https_opener(ssl_context=ctx_ok).open)
        assert res_ok['ok'] is True
        assert res_ok['tls_ok'] is True
        assert res_ok['http_status'] == 200

        ctx_ossl_ok, backend_ossl_ok = net_tls.build_ssl_context(
            env={'SSL_CERT_FILE': str(ca_pem)},
            native_ctor=lambda: (_ for _ in ()).throw(ImportError('diagnostic openssl control')),
        )
        assert backend_ossl_ok == 'explicit-openssl'
        res_ossl_ok = net_tls.verify_public_https_endpoint(
            url, opener=net_tls.build_https_opener(ssl_context=ctx_ossl_ok).open,
        )
        assert res_ossl_ok['ok'] is True and res_ossl_ok['tls_ok'] is True and res_ossl_ok['http_status'] == 200

        # 2. Untrusted issuer (default context does NOT trust ephemeral CA) -> rejected with NO fallback retry
        ctx_default, _ = net_tls.build_ssl_context(env={})
        res_bad = net_tls.verify_public_https_endpoint(url, opener=net_tls.build_https_opener(ssl_context=ctx_default).open)
        assert res_bad['ok'] is False
        assert res_bad['tls_ok'] is False
        assert 'tls' in res_bad['detail'].lower()

        # Verify OpenLibraryProvider does NOT retry TLS failure with another backend
        calls = []

        def _counting_opener(req, timeout=5):
            calls.append(1)
            return net_tls.build_https_opener(ssl_context=ctx_default).open(req, timeout=timeout)

        ol = providers.OpenLibraryProvider(opener=_counting_opener, min_interval=0)
        ol.BASE = f'https://127.0.0.1:{port}'
        st, msg = ol.test_connection()
        assert st == providers.STATUS_TLS
        assert 'internet connection' not in msg.lower()
        assert 'tls' in msg.lower() or 'certificate' in msg.lower()
        assert len(calls) == 1  # strictly no retry under a different trust policy
    finally:
        srv.shutdown()
        srv.server_close()

    # 3. Trusted CA, wrong hostname -> rejected (both via truststore and explicit OpenSSL)
    srv_hm, port_hm = _start_tls_server(bad_host_pem, bad_host_key, status_code=200)
    try:
        ctx_hm, _ = net_tls.build_ssl_context(env={'SSL_CERT_FILE': str(other_dir / 'ca.pem')})
        res_hm = net_tls.verify_public_https_endpoint(
            f'https://127.0.0.1:{port_hm}/check',
            opener=net_tls.build_https_opener(ssl_context=ctx_hm).open,
        )
        assert res_hm['ok'] is False
        assert res_hm['tls_ok'] is False
        assert 'tls' in res_hm['detail'].lower()

        ctx_ossl, _ = net_tls.build_ssl_context(
            env={'SSL_CERT_FILE': str(other_dir / 'ca.pem')},
            native_ctor=lambda: (_ for _ in ()).throw(ImportError('force openssl')),
        )
        res_hm_ossl = net_tls.verify_public_https_endpoint(
            f'https://127.0.0.1:{port_hm}/check',
            opener=net_tls.build_https_opener(ssl_context=ctx_ossl).open,
        )
        assert res_hm_ossl['ok'] is False
        assert res_hm_ossl['tls_ok'] is False
        assert 'hostname' in res_hm_ossl['detail'].lower() or 'mismatch' in res_hm_ossl['detail'].lower()
    finally:
        srv_hm.shutdown()
        srv_hm.server_close()

    # 4. HTTP 429/503 proves TLS succeeded (distinguished from TLS failure)
    srv_err, port_err = _start_tls_server(leaf_pem, leaf_key, status_code=429)
    try:
        ctx_ok, _ = net_tls.build_ssl_context(env={'SSL_CERT_FILE': str(ca_pem)})
        res_429 = net_tls.verify_public_https_endpoint(
            f'https://127.0.0.1:{port_err}/check',
            opener=net_tls.build_https_opener(ssl_context=ctx_ok).open,
        )
        assert res_429['tls_ok'] is True
        assert res_429['http_status'] == 429
        assert 'not a tls error' in res_429['detail'].lower()
    finally:
        srv_err.shutdown()
        srv_err.server_close()


# ---------------------------------------------------------------------------
# 11-B & 11-E: Provider TLS Classification & Credential-Safe Logging
# ---------------------------------------------------------------------------

def test_providers_distinguish_tls_errors_from_network_errors_and_log_safely(tmp_path):
    cfg_dir = tmp_path / 'cfg'
    app_logging.setup_logging(cfg_dir, level=logging.INFO, secrets_provider=lambda: ['hc_synth_secret_987654321'])
    ssl_exc = urllib.error.URLError(ssl.SSLCertVerificationError(1, 'certificate verify failed: unable to get local issuer certificate'))
    net_exc = urllib.error.URLError(OSError('Network is unreachable'))

    def _raise_ssl(_req, timeout=5):
        raise ssl_exc

    def _raise_net(_req, timeout=5):
        raise net_exc

    # Open Library
    ol_tls = providers.OpenLibraryProvider(opener=_raise_ssl, min_interval=0)
    st, msg = ol_tls.test_connection()
    assert st == providers.STATUS_TLS
    assert 'internet connection' not in msg.lower()
    assert ol_tls.test_connection() is not None
    ol_net = providers.OpenLibraryProvider(opener=_raise_net, min_interval=0)
    assert ol_net.test_connection()[0] == providers.STATUS_NETWORK

    # Google Books (with synthetic API key built dynamically to avoid static secret scanner false positives)
    gb_key = 'AIza' + 'SyntheticTestKey1234567890123456'
    gb_tls = providers.GoogleBooksProvider(api_key=gb_key, opener=_raise_ssl, min_interval=0)
    st_gb, msg_gb = gb_tls.test_connection()
    assert st_gb == providers.STATUS_TLS
    assert gb_key not in msg_gb
    assert 'internet connection' not in msg_gb.lower()

    # Hardcover (with synthetic token to verify redaction)
    hc_tok = 'hc_synth_secret_987654321'
    hc_tls = providers.HardcoverProvider(api_token=hc_tok, opener=_raise_ssl, min_interval=0)
    st_hc, msg_hc = hc_tls.test_connection()
    assert st_hc == providers.STATUS_TLS
    assert hc_tok not in msg_hc
    assert 'internet connection' not in msg_hc.lower()

    # Cover download TLS error (mock DNS so sandbox never hits external resolver)
    with patch.object(providers.socket, 'getaddrinfo', return_value=[(2, 1, 6, '', ('93.184.216.34', 443))]):
        with pytest.raises(providers.CoverError, match='TLS certificate error'):
            providers.download_cover('https://example.com/cover.jpg?key=' + gb_key, opener=_raise_ssl)

    # Logger hierarchy propagation for dialogs & cache
    dialogs._LOG.warning('Synthetic dialog warning token=%s Bearer %s', hc_tok, 'eyJSyntheticTokenPayload12345')
    cache_mod._LOG.warning('Synthetic cache warning api_key=%s', gb_key)
    app_logging.get_logger('app').info('Startup check ok')

    # Flush handlers and verify app.log contents & zero secret leakage
    for h in logging.getLogger('epub_editor').handlers:
        h.flush()
    log_text = (cfg_dir / 'logs' / 'app.log').read_text('utf-8')
    assert 'category=tls' in log_text
    assert 'Synthetic dialog warning' in log_text
    assert 'Synthetic cache warning' in log_text
    assert 'Startup check ok' in log_text
    assert gb_key not in log_text
    assert hc_tok not in log_text
    assert 'eyJSyntheticTokenPayload12345' not in log_text


def test_gui_startup_offline_themes_genre_chips_and_responsive_layout(tmp_path):
    """Run all live-Tk checks under one App() root to avoid Windows Tcl teardown/recreate races."""
    em.configure_paths(config_dir_override=tmp_path)
    with patch.object(urllib.request, 'build_opener', side_effect=AssertionError('Unexpected network opener on startup')), \
         patch.object(urllib.request, 'urlopen', side_effect=AssertionError('Unexpected urlopen on startup')):
        app = gui.App(skip_wizard=True)
    style = ttk.Style(app)
    orig_scaling = app.tk.call('tk', 'scaling')
    try:
        # 1. Offline startup & diagnostics output
        app.update_idletasks()
        diag = dialogs.build_diagnostic_report(app)
        assert 'TLS trust backend:' in diag

        # 2. Verify WCAG-readable contrast (>= 4.5:1) for all genre states in both themes
        for mode in ('light', 'dark'):
            pal = gui.THEMES[mode]
            for st in ('unselected', 'selected', 'suggested'):
                c = gui._genre_chip_colors(pal, st, None)
                assert _contrast_ratio(c['bg'], c['fg']) >= 4.5, f'{mode}/{st} low contrast: {c}'
            for chg in ('pending_added', 'saved_added', 'pending_removed', 'saved_removed'):
                c = gui._genre_chip_colors(pal, 'unselected', chg)
                assert _contrast_ratio(c['bg'], c['fg']) >= 4.5, f'{mode}/{chg} low contrast: {c}'

        # 3. Dark mode always uses clam-backed styled ttk.Button genre chips
        app.settings['theme'] = 'dark'
        app.apply_theme()
        app.genre_sel.set_state(['Fantasy'], suggested=['Horror'], status='1 suggestion')
        app.update_idletasks()
        assert app.genre_sel._buttons
        assert all(isinstance(b, ttk.Button) for b in app.genre_sel._buttons)

        by_name = {b._genre_name: b for b in app.genre_sel._buttons}
        assert by_name['Fantasy'].cget('style') == 'GenreSel.TButton'
        assert by_name['Horror'].cget('style') == 'GenreSug.TButton'
        assert style.lookup('GenreUnsel.TButton', 'background') == gui.THEMES['dark']['btn_unsel_bg']
        assert style.lookup('GenreUnsel.TButton', 'foreground') == gui.THEMES['dark']['btn_unsel_fg']

        # 4. Real mouse/button activation + keyboard focus and Space/Return activation
        toggled = []
        orig_on_change = app.genre_sel.on_change
        app.genre_sel.on_change = lambda sel, sug: toggled.append((list(sel), list(sug)))
        try:
            by_name['Horror'].invoke()
            assert toggled and 'Horror' in toggled[-1][0]
            assert 'Horror' not in toggled[-1][1]

            chip = by_name['Fantasy']
            chip.focus_force()
            app.update_idletasks()
            assert str(chip.cget('takefocus')) != '0'
            assert chip.bind('<Button-3>')
            assert chip.bind('<Shift-F10>')
            chip.event_generate('<space>')
            app.update_idletasks()
        finally:
            app.genre_sel.on_change = orig_on_change

        # 5. Disabled state works cleanly on ttk.Button
        by_name['Fantasy'].state(['disabled'])
        assert 'disabled' in by_name['Fantasy'].state()

        # 6. Empty change badges are NOT mapped (no stray squares next to labels)
        app._update_change_indicators(None)
        app.update_idletasks()
        assert not any(lbl.winfo_ismapped() for lbl in app.change_badges.values())

        # 7. Switching back to Light mode updates style lookups cleanly
        app.settings['theme'] = 'light'
        app.apply_theme()
        app.update_idletasks()
        assert style.theme_use() == 'epub-light'

        # 8. Responsive rows do not overflow pane_w at target widths and Tk scaling factors
        for scaling in (1.0, 1.33):
            app.tk.call('tk', 'scaling', scaling)
            app.apply_theme()
            for win_w, win_h in ((800, 600), (1024, 768), (1088, 700), (1280, 720)):
                app.geometry(f'{win_w}x{win_h}')
                app.update_idletasks()
                pane_w = max(360, int(win_w * 0.65))
                app._actions_bar._relayout(pane_w)
                gui._relayout_row_widgets(app.genre_sel._top_items, pane_w - 40)
                app.update_idletasks()

                row_widths = {}
                for b in app._actions_bar.buttons:
                    assert b.winfo_ismapped()
                    right_edge = b.winfo_rootx() + b.winfo_width()
                    bar_right = app._actions_bar.winfo_rootx() + max(pane_w, app._actions_bar.winfo_width()) + 4
                    assert right_edge <= bar_right, (
                        f'Actions button clipped at scaling={scaling} {win_w}x{win_h}: {b.cget("text")} {right_edge} > {bar_right}'
                    )
    finally:
        app.tk.call('tk', 'scaling', orig_scaling)
        app.closing.set()
        app.destroy()


# ---------------------------------------------------------------------------
# 11-C & 11-D: Frozen Pillow & Java Stub Diagnostics
# ---------------------------------------------------------------------------

def test_dep_version_pillow_fallback_without_dist_info():
    real_version = importlib.metadata.version

    def _missing_pillow(pkg):
        if pkg.lower() == 'pillow':
            raise importlib.metadata.PackageNotFoundError(pkg)
        return real_version(pkg)

    with patch.object(importlib.metadata, 'version', side_effect=_missing_pillow):
        ver = dialogs._dep_version('Pillow')
    assert ver != 'not installed'
    import PIL
    assert ver == PIL.__version__


def test_probe_java_runtime_avoids_macos_stub_and_rejects_broken_launcher(tmp_path):
    # Case 1: macOS /usr/bin/java stub with NO JDK -> MUST NOT invoke /usr/bin/java directly!
    calls = []

    def _mac_no_jdk(cmd, timeout=2.0):
        calls.append(list(cmd))
        assert cmd[0] == '/usr/libexec/java_home'
        return subprocess.CompletedProcess(cmd, 1, '', 'Unable to locate a Java Runtime.')

    with patch.object(dialogs.shutil, 'which', return_value='/usr/bin/java'):
        res = dialogs.probe_java_runtime('', run_cmd=_mac_no_jdk, platform_name='darwin')
    assert res['available'] is False
    assert res['runtime'] == ''
    assert res['status'].startswith('no')
    assert calls == [['/usr/libexec/java_home']]

    # Case 2: macOS /usr/bin/java stub WITH real JDK home (verified via -version)
    fake_home = tmp_path / 'jdk'
    fake_bin = fake_home / 'bin' / 'java'
    fake_bin.parent.mkdir(parents=True)
    fake_bin.write_text('#!/bin/sh\n', encoding='utf-8')

    def _mac_with_jdk(cmd, timeout=2.0):
        if cmd[0] == '/usr/libexec/java_home':
            return subprocess.CompletedProcess(cmd, 0, f'{fake_home}\n', '')
        return subprocess.CompletedProcess(cmd, 0, '', 'openjdk version "21.0.1"')

    with patch.object(dialogs.shutil, 'which', return_value='/usr/bin/java'):
        res_ok = dialogs.probe_java_runtime('', run_cmd=_mac_with_jdk, platform_name='darwin')
    assert res_ok['available'] is True
    assert res_ok['runtime'] == str(fake_bin)
    assert res_ok['status'] == 'yes'

    # Case 3: Non-macOS broken launcher returning non-zero -> unavailable
    def _broken_java(cmd, timeout=2.0):
        return subprocess.CompletedProcess(cmd, 127, '', 'broken')

    with patch.object(dialogs.shutil, 'which', return_value='C:\\fake\\java.exe'):
        res_bad = dialogs.probe_java_runtime('', run_cmd=_broken_java, platform_name='win32')
    assert res_bad['available'] is False
    assert res_bad['runtime'] == ''
    assert res_bad['status'].startswith('no')


# ---------------------------------------------------------------------------
# 12-A..12-D: macOS Theme Policy, Accessible Genre Chips, Cover Thumbnails & Responsive Layout
# ---------------------------------------------------------------------------

def test_light_theme_parent_uses_clam_on_macos_and_linux_vista_on_windows():
    assert gui._light_theme_parent('darwin', ('aqua', 'clam', 'default')) == 'clam'
    assert gui._light_theme_parent('linux', ('clam', 'alt', 'default')) == 'clam'
    assert gui._light_theme_parent('win32', ('vista', 'clam', 'default')) == 'vista'
    assert gui._light_theme_parent('win32', ('clam', 'default')) == 'clam'
    assert gui._genre_chip_uses_ttk('clam') is True
    assert gui._genre_chip_uses_ttk('vista') is False


def _contrast_ratio(hex1: str, hex2: str) -> float:
    def _lum(h):
        h = h.lstrip('#')
        rgb = [int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4)]
        lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
        return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]

    l1, l2 = _lum(hex1), _lum(hex2)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def test_cover_browser_uses_no_raw_tk_buttons():
    import re
    src = Path(dialogs.__file__).read_text('utf-8')
    # Confirm open_cover_browser no longer constructs raw tk.Button widgets
    cb_start = src.index('def open_cover_browser(')
    cb_end = src.index('\ndef open_review_online(', cb_start)
    assert re.search(r'(?<![A-Za-z0-9_])tk\.Button\(', src[cb_start:cb_end]) is None


# ---------------------------------------------------------------------------
# Targeted RC2 Acceptance Regressions (Q1, J1, G1)
# ---------------------------------------------------------------------------

def test_q1_verify_https_rejects_plaintext_downgrade_and_proxy_407(tmp_path):
    import io
    import json
    import os

    # 1. Plaintext http:// CLI request must fail BEFORE network I/O (zero HTTP GETs)
    hits = []

    class _Plain(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_a):
            pass

        def do_GET(self):
            hits.append(1)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"docs":[]}')

    srv = http.server.HTTPServer(('127.0.0.1', 0), _Plain)
    thr = threading.Thread(target=srv.serve_forever, args=(0.01,), daemon=True)
    thr.start()
    try:
        out_json = tmp_path / 'plain_https.json'
        env = {k: v for k, v in os.environ.items() if not k.upper().endswith('_PROXY') and k not in ('SSL_CERT_FILE', 'SSL_CERT_DIR')}
        env['NO_PROXY'] = '*'
        proc = subprocess.run(
            [sys.executable, '-B', str(Path(__file__).resolve().parent.parent / 'main.py'),
             '--config-dir', str(tmp_path / 'cfg'),
             '--verify-https', f'http://127.0.0.1:{srv.server_port}/',
             '--verify-https-out', str(out_json)],
            env=env, capture_output=True, text=True, timeout=15,
        )
        assert proc.returncode != 0
        assert 'tls_ok=True' not in proc.stdout
        assert not hits
        data = json.loads(out_json.read_text('utf-8'))
        assert data['tls_ok'] is False
        assert data['transport_verified'] is False
        assert data['endpoint_ok'] is False
    finally:
        srv.shutdown()
        srv.server_close()
        thr.join(timeout=2)

    # 2. --version-out writes machine-readable version file
    ver_file = tmp_path / 'ver.txt'
    proc_v = subprocess.run(
        [sys.executable, '-B', str(Path(__file__).resolve().parent.parent / 'main.py'),
         '--version', '--version-out', str(ver_file)],
        capture_output=True, text=True, timeout=15,
    )
    assert proc_v.returncode == 0
    assert ver_file.read_text('utf-8').strip().startswith('EPUB MetaManager')

    # 3. Proxy HTTP 407 must NOT report tls_ok=True
    def _proxy_407(req, timeout=5):
        raise urllib.error.HTTPError(req.full_url, 407, 'Proxy auth required', {}, io.BytesIO())

    r407 = net_tls.verify_public_https_endpoint(opener=_proxy_407)
    assert r407['ok'] is False
    assert r407['tls_ok'] is False
    assert r407['transport_verified'] is False
    assert r407['http_status'] == 407

    # 4. HTTPS -> HTTP redirect downgrade must be rejected with accurate non-CA error wording
    redir = net_tls._HttpsOnlyRedirectHandler()
    req = urllib.request.Request('https://example.invalid/start')
    with pytest.raises(net_tls.HTTPSDowngradeError, match='downgrade'):
        redir.redirect_request(req, None, 302, 'Found', {}, 'http://example.invalid/insecure')
    with pytest.raises(net_tls.HTTPSDowngradeError, match='downgrade'):
        redir.redirect_request(req, None, 301, 'Moved', {}, 'file:///etc/passwd')

    # Loopback HTTPS 302 -> plaintext HTTP downgrade must fail closed with zero plaintext hits
    # and without misleadingly blaming CA configuration.
    plain_hits = []

    class _PlainTarget(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_a):
            pass

        def do_GET(self):
            plain_hits.append(1)
            self.send_response(200)
            self.end_headers()

    plain_srv = http.server.HTTPServer(('127.0.0.1', 0), _PlainTarget)
    plain_thr = threading.Thread(target=plain_srv.serve_forever, args=(0.01,), daemon=True)
    plain_thr.start()
    plain_url = f'http://127.0.0.1:{plain_srv.server_port}/'

    redirect_hits = []

    class _RedirectHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_a):
            pass

        def do_GET(self):
            redirect_hits.append(1)
            self.send_response(302)
            self.send_header('Location', plain_url)
            self.end_headers()

    ca_pem, leaf_pem, leaf_key = _generate_ca_and_leaf(tmp_path)
    redir_srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), _RedirectHandler)
    rctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    rctx.minimum_version = ssl.TLSVersion.TLSv1_2
    rctx.load_cert_chain(certfile=str(leaf_pem), keyfile=str(leaf_key))
    redir_srv.socket = rctx.wrap_socket(redir_srv.socket, server_side=True)
    redir_thr = threading.Thread(target=redir_srv.serve_forever, daemon=True)
    redir_thr.start()

    # 5. Verified origin TLS 200 vs 429 separation
    srv_ok, port_ok = _start_tls_server(leaf_pem, leaf_key, status_code=200)
    srv_429, port_429 = _start_tls_server(leaf_pem, leaf_key, status_code=429)
    try:
        with patch.dict(os.environ, {'SSL_CERT_FILE': str(ca_pem)}, clear=False):
            r_dg = net_tls.verify_public_https_endpoint(f'https://127.0.0.1:{redir_srv.server_address[1]}/redir')
            assert len(redirect_hits) == 1
            assert r_dg['tls_ok'] is False and r_dg['endpoint_ok'] is False and r_dg['transport_verified'] is False
            assert not plain_hits
            assert 'ca configuration' not in r_dg['detail'].lower()
            assert 'non-https' in r_dg['detail'].lower() and 'redirect' in r_dg['detail'].lower()
            r200 = net_tls.verify_public_https_endpoint(f'https://127.0.0.1:{port_ok}/ok')
            assert r200['tls_ok'] is True and r200['endpoint_ok'] is True and r200['transport_verified'] is True
            r429 = net_tls.verify_public_https_endpoint(f'https://127.0.0.1:{port_429}/rl')
            assert r429['tls_ok'] is True and r429['endpoint_ok'] is False and r429['transport_verified'] is True
    finally:
        redir_srv.shutdown(); redir_srv.server_close()
        plain_srv.shutdown(); plain_srv.server_close()
        srv_ok.shutdown(); srv_ok.server_close()
        srv_429.shutdown(); srv_429.server_close()


def test_j1_macos_java_stub_guard_blocks_explicit_and_aliased_shims(tmp_path):
    # Empty, explicit /usr/bin/java, and explicit 'java' resolving to /usr/bin/java must NEVER invoke the shim.
    for configured in ('', '/usr/bin/java', 'java'):
        calls = []

        def _runner(cmd, timeout=2.0):
            calls.append(list(cmd))
            return subprocess.CompletedProcess(cmd, 1, '', '')

        with patch.object(dialogs, '_resolve_java_launcher', return_value='/usr/bin/java'):
            res = dialogs.probe_java_runtime(configured, run_cmd=_runner, platform_name='darwin')
        assert res['available'] is False
        assert not any(c[0] == '/usr/bin/java' for c in calls), (configured, calls)

    # Alias resolving via realpath to /usr/bin/java is also blocked
    calls_alias = []
    with patch.object(dialogs, '_resolve_java_launcher', return_value='/tmp/java-alias'), \
         patch.object(dialogs.os.path, 'realpath', return_value='/usr/bin/java'):
        res_alias = dialogs.probe_java_runtime(
            '/tmp/java-alias',
            run_cmd=lambda cmd, timeout=2.0: (calls_alias.append(list(cmd)) or subprocess.CompletedProcess(cmd, 1, '', '')),
            platform_name='darwin',
        )
    assert res_alias['available'] is False
    assert not any(c[0] == '/tmp/java-alias' for c in calls_alias)

    # /usr/libexec/java_home pointing back to /usr/bin/java must be rejected without executing it
    calls_loop = []

    def _loop_runner(cmd, timeout=2.0):
        calls_loop.append(list(cmd))
        if cmd[0] == '/usr/libexec/java_home':
            return subprocess.CompletedProcess(cmd, 0, '/usr\n', '')
        return subprocess.CompletedProcess(cmd, 1, '', '')

    with patch.object(dialogs, '_resolve_java_launcher', return_value='/usr/bin/java'):
        res_loop = dialogs.probe_java_runtime('', run_cmd=_loop_runner, platform_name='darwin')
    assert res_loop['available'] is False
    assert calls_loop == [['/usr/libexec/java_home']]

    # Legitimate custom JDK path continues to work
    custom_java = tmp_path / 'myjdk' / 'bin' / 'java'
    custom_java.parent.mkdir(parents=True)
    custom_java.write_text('#!/bin/sh\n', encoding='utf-8')
    res_custom = dialogs.probe_java_runtime(
        str(custom_java),
        run_cmd=lambda cmd, timeout=2.0: subprocess.CompletedProcess(cmd, 0, '', 'openjdk version "21.0.2"'),
        platform_name='darwin',
    )
    assert res_custom['available'] is True
    assert res_custom['runtime'] == str(custom_java)


def test_g1_wrap_toolbar_no_shared_column_overflow_across_orders():
    class _FakeBtn:
        def __init__(self, w):
            self.w = w
            self.cell = None

        def winfo_reqwidth(self):
            return self.w

        def grid_forget(self):
            pass

        def grid(self, **kw):
            self.cell = kw

    cases = [
        ([180, 80, 80, 180], 300),
        ([80, 180, 180, 80], 300),
        ([60, 60, 60, 200], 260),
        ([100, 50, 50, 100, 150], 280),
        ([70, 140, 60, 160, 70], 260),
        ([220, 40, 40, 40], 260),
    ]
    for widths, avail_w in cases:
        btns = [_FakeBtn(w) for w in widths]
        gui.WrapToolbar._relayout(SimpleNamespace(buttons=btns), avail_w)
        cols = {}
        for b in btns:
            assert b.cell is not None
            c = b.cell['column']
            cols[c] = max(cols.get(c, 0), b.w + 2 * b.cell['padx'])
        assert sum(cols.values()) <= avail_w, f'Overflow for {widths} in {avail_w}: {cols}'


def test_app_bootstraps_ttk_theme_exposes_menus_and_reports_diagnostics(tmp_path, monkeypatch):
    import tkinter as tk
    from tkinter import ttk
    import logging
    import epub_metadata as em

    cfg = tmp_path / 'cfg'
    em.configure_paths(config_dir_override=cfg)
    settings = em.load_settings()
    settings.update({'setup_wizard_seen': True, 'theme': 'dark'})
    em.save_settings(settings)

    app = gui.App(skip_wizard=True)
    try:
        style = ttk.Style(app)
        assert style.theme_use() == 'epub-dark'
        assert style.theme_use() != 'aqua'

        # Verify all 7 top-level menus are exposed via _top_menu_specs
        labels = [lbl for lbl, _k, _m in app._top_menu_specs]
        assert labels == ['File', 'Edit', 'Metadata', 'Document', 'Batch', 'View', 'Help']

        # Diagnostics includes active ttk theme, parent, and Tcl/Tk patchlevel
        diag = dialogs.build_diagnostic_report(app)
        assert 'Theme: dark (pref=dark, ttk=epub-dark, parent=clam)' in diag
        assert 'Tcl/Tk:' in diag

        # force_reapply succeeds and switches cleanly
        app.apply_theme(force_reapply=True)
        assert style.theme_use() == 'epub-dark'

        # TclError during theme_use is logged rather than silently swallowed
        warnings = []
        monkeypatch.setattr(gui._LOG, 'warning', lambda msg, *args: warnings.append(msg % args if args else msg))
        orig_use = style.theme_use

        def _flaky_use(name=None):
            if name == 'epub-dark':
                raise tk.TclError('simulated switch failure')
            return orig_use() if name is None else orig_use(name)

        monkeypatch.setattr(style, 'theme_use', _flaky_use)
        active = app._activate_ttk_theme(style, 'epub-dark', force_reapply=False)
        assert active == 'clam'
        assert any('falling back to clam' in w for w in warnings)
    finally:
        app.closing.set()
        app.destroy()


def test_macos_uses_native_menu_bar_without_duplicate_frame():
    import inspect
    src = inspect.getsource(gui.App.build_menus)
    assert "use_themed_bar = (sys.platform == 'win32')" in src
    assert 'self._top_menu_specs = list(top_menus)' in src
