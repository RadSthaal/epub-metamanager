"""Shared HTTPS TLS trust configuration and error classification (strict verification always)."""
from __future__ import annotations

import http.client
import logging
import os
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from credentials import redact_secrets

_LOG = logging.getLogger('epub_editor.tls')

DEFAULT_VERIFY_URL = 'https://openlibrary.org/search.json?title=Dune&fields=key,title&limit=1'
DEFAULT_USER_AGENT = 'EPUBMetaManager/1.0 (+https://github.com/RadSthaal/epub-metamanager)'
_HASH_ENTRY_RE = re.compile(r'^[0-9a-f]{8}\.\d+$')


class TLSConfigError(OSError):
    """Raised when an explicit user TLS configuration (SSL_CERT_FILE/SSL_CERT_DIR) or fallback store is invalid."""


class HTTPSDowngradeError(OSError):
    """Raised when plaintext HTTP or a non-HTTPS redirect is attempted during HTTPS verification."""


def _enforce_strict_context(ctx: ssl.SSLContext) -> ssl.SSLContext:
    """Guarantee certificate chain and hostname verification remain enabled."""
    ctx.check_hostname = True
    ctx.verify_mode = ssl.CERT_REQUIRED
    return ctx


def _create_native_ssl_context() -> ssl.SSLContext:
    """Default seam: construct standalone truststore.SSLContext using the native OS trust store."""
    import truststore
    return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)


def _certifi_bundle_path() -> str:
    """Default seam: resolve bundled certifi CA bundle path."""
    import certifi
    return str(certifi.where() or '').strip()


def _validate_ca_pem_file(path: Path) -> list[str]:
    """Read and validate a PEM file contains at least one CA certificate (BasicConstraints ca=True)."""
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization

    if not path.is_file():
        raise TLSConfigError(f'Configured TLS CA file does not exist or is not a regular file')
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise TLSConfigError('Configured TLS CA file is unreadable') from exc
    if not raw.strip():
        raise TLSConfigError('Configured TLS CA file is empty')
    try:
        certs = x509.load_pem_x509_certificates(raw)
    except Exception as exc:
        raise TLSConfigError('Configured TLS CA file contains invalid PEM certificate data') from exc
    if not certs:
        raise TLSConfigError('Configured TLS CA file contains no certificates')
    pems: list[str] = []
    for cert in certs:
        try:
            bc = cert.extensions.get_extension_for_class(x509.BasicConstraints).value
            if not bc.ca:
                raise TLSConfigError('Configured TLS CA file contains a non-CA certificate')
        except x509.ExtensionNotFound as exc:
            raise TLSConfigError('Configured TLS CA file contains a certificate without CA BasicConstraints') from exc
        pems.append(cert.public_bytes(serialization.Encoding.PEM).decode('ascii'))
    return pems


def _load_explicit_ca_pems(env_map) -> list[str]:
    """Strictly validate SSL_CERT_FILE and SSL_CERT_DIR together (distinguishing absent vs. empty)."""
    paths: list[Path] = []
    if 'SSL_CERT_FILE' in env_map:
        raw_file = str(env_map['SSL_CERT_FILE'])
        if not raw_file.strip():
            raise TLSConfigError('SSL_CERT_FILE is set but empty')
        paths.append(Path(raw_file))
    if 'SSL_CERT_DIR' in env_map:
        raw_dir = str(env_map['SSL_CERT_DIR'])
        if not raw_dir.strip():
            raise TLSConfigError('SSL_CERT_DIR is set but empty')
        for segment in raw_dir.split(os.pathsep):
            if not segment.strip():
                raise TLSConfigError('SSL_CERT_DIR contains an empty directory entry')
            dpath = Path(segment)
            if not dpath.is_dir():
                raise TLSConfigError('Configured SSL_CERT_DIR entry does not exist or is not a directory')
            try:
                entries = sorted(p for p in dpath.iterdir() if _HASH_ENTRY_RE.fullmatch(p.name))
            except OSError as exc:
                raise TLSConfigError('Configured SSL_CERT_DIR entry is unreadable') from exc
            if not entries:
                raise TLSConfigError('Configured SSL_CERT_DIR contains no OpenSSL hashed CA entries')
            paths.extend(entries)

    pems: list[str] = []
    for p in paths:
        pems.extend(_validate_ca_pem_file(p))
    return pems


def build_ssl_context(
    env=None,
    *,
    native_ctor=None,
    certifi_path_fn=None,
) -> tuple[ssl.SSLContext, str]:
    """Build a strict SSLContext using Option B precedence:

    1. Read and strictly validate SSL_CERT_FILE / SSL_CERT_DIR together before selecting any backend.
       Never mask missing, empty, malformed, or non-CA explicit entries by falling back.
    2. Prefer standalone truststore.SSLContext(PROTOCOL_TLS_CLIENT) (native OS trust store).
       Never infer unavailability from certificate enumeration counts (directories may load lazily).
    3. Use certifi CA bundle fallback ONLY on a recognized backend ImportError when no explicit CA
       overrides are configured. Unexpected errors (e.g. PermissionError, RuntimeError) propagate.
    4. When explicit CA roots are supplied and truststore is unavailable (ImportError), construct an
       explicit-root-only ssl.SSLContext without broadening trust with certifi.

    Certificate chain validation and hostname verification are always enforced.
    """
    env_map = os.environ if env is None else env
    explicit_pems = _load_explicit_ca_pems(env_map)
    ctor = _create_native_ssl_context if native_ctor is None else native_ctor
    bundle_fn = _certifi_bundle_path if certifi_path_fn is None else certifi_path_fn

    backend = 'truststore'
    try:
        ctx = ctor()
    except ImportError:
        if explicit_pems:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            backend = 'explicit-openssl'
            _LOG.info('TLS backend truststore unavailable; using explicit CA configuration only')
        else:
            bundle = str(bundle_fn() or '').strip()
            if not bundle or not Path(bundle).is_file():
                raise TLSConfigError('Fallback certifi CA bundle is missing or unreadable')
            try:
                ctx = ssl.create_default_context(cafile=bundle)
            except Exception as exc:
                raise TLSConfigError('Failed to initialize fallback certifi CA bundle') from exc
            backend = 'certifi'
            _LOG.warning('TLS backend truststore unavailable; using bundled certifi CA fallback')

    for pem in explicit_pems:
        try:
            ctx.load_verify_locations(cadata=pem)
        except Exception as exc:
            raise TLSConfigError('Failed to load validated explicit CA certificate') from exc

    if explicit_pems and backend == 'truststore':
        backend = 'truststore+explicit'

    return _enforce_strict_context(ctx), backend


def build_https_opener(*handlers, ssl_context: ssl.SSLContext | None = None, env=None) -> urllib.request.OpenerDirector:
    """Create a urllib OpenerDirector with strict shared TLS trust and default proxy support."""
    ctx = ssl_context if ssl_context is not None else build_ssl_context(env=env)[0]
    if getattr(ctx, 'verify_mode', None) != ssl.CERT_REQUIRED or getattr(ctx, 'check_hostname', False) is not True:
        raise TLSConfigError('Refusing to construct HTTPS opener without CERT_REQUIRED and check_hostname=True')
    return urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx), *handlers)


def tls_backend_summary(env=None) -> str:
    """Return an offline, privacy-safe summary of the active TLS trust backend."""
    env_map = os.environ if env is None else env
    has_file = 'SSL_CERT_FILE' in env_map
    has_dir = 'SSL_CERT_DIR' in env_map
    try:
        _ctx, backend = build_ssl_context(env=env_map)
    except TLSConfigError:
        return 'invalid explicit configuration (TLSConfigError)'
    except Exception as exc:
        return f'unavailable ({type(exc).__name__})'
    if backend == 'truststore+explicit':
        parts = [name for name, flag in (('SSL_CERT_FILE', has_file), ('SSL_CERT_DIR', has_dir)) if flag]
        return f'truststore + explicit ({", ".join(parts)})'
    if backend == 'explicit-openssl':
        parts = [name for name, flag in (('SSL_CERT_FILE', has_file), ('SSL_CERT_DIR', has_dir)) if flag]
        return f'explicit OpenSSL ({", ".join(parts)})'
    if backend == 'truststore':
        return 'truststore (native OS certificate store)'
    if backend == 'certifi':
        return 'certifi (fallback CA bundle)'
    return backend


def _walk_exception_chain(exc: BaseException | None):
    seen = set()
    cur = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        yield cur
        reason = getattr(cur, 'reason', None)
        if isinstance(reason, BaseException) and id(reason) not in seen:
            yield from _walk_exception_chain(reason)
        nxt = getattr(cur, '__cause__', None)
        if nxt is None and not getattr(cur, '__suppress_context__', False):
            nxt = getattr(cur, '__context__', None)
        cur = nxt


def is_tls_error(exc: BaseException | None) -> bool:
    """Return True if exc (or any wrapped reason/cause) is a TLS/certificate configuration or verification error."""
    for item in _walk_exception_chain(exc):
        if isinstance(item, (TLSConfigError, HTTPSDowngradeError, ssl.SSLError)):
            return True
    return False


def describe_tls_error(exc: BaseException | None, secrets=None) -> str:
    """Return a concise, allowlisted, privacy-safe TLS diagnostic description (never leaks raw exception text)."""
    del secrets  # Static allowlisted strings only; never interpolate dynamic exception text.
    found_ssl = None
    for item in _walk_exception_chain(exc):
        if isinstance(item, HTTPSDowngradeError):
            return 'refused non-HTTPS redirect or plaintext HTTP transport'
        if isinstance(item, TLSConfigError):
            return 'invalid TLS CA configuration (check SSL_CERT_FILE / SSL_CERT_DIR)'
        if isinstance(item, ssl.SSLCertVerificationError):
            code = getattr(item, 'verify_code', None)
            msg = str(getattr(item, 'verify_message', None) or '').lower()
            if code in (62, 64, 2148204815, -67602) or 'hostname' in msg or 'ip address mismatch' in msg or 'cn_no_match' in msg:
                return 'TLS certificate hostname mismatch (check server certificate or proxy configuration)'
            if code in (10, 2148204801, -67818) or 'expired' in msg:
                return 'TLS certificate expired (check system clock and server certificate)'
            if code in (18, 19, 20, 21, 2148204809, -67843) or 'self-signed' in msg or 'self signed' in msg or 'local issuer' in msg or 'unknown ca' in msg:
                return 'TLS certificate issuer untrusted (check system time, CA trust configuration, or organization CA)'
            if code is not None:
                return f'TLS certificate verification failed (code {code}; check system time or CA trust configuration)'
            return 'TLS certificate verification failed (check system time or CA trust configuration)'
        if isinstance(item, ssl.SSLError) and found_ssl is None:
            found_ssl = item
    if found_ssl is not None:
        return 'TLS handshake error'
    return 'TLS verification error'


def _validate_https_url(url: str) -> tuple[bool, str]:
    """Require an explicit https:// URL with a non-empty hostname."""
    raw = str(url or '').strip()
    if not raw:
        return False, 'empty URL'
    try:
        parts = urllib.parse.urlsplit(raw)
    except ValueError:
        return False, 'malformed URL'
    scheme = (parts.scheme or '').lower()
    if scheme != 'https':
        return False, f'disallowed scheme {scheme or "none"!r}'
    if not parts.hostname:
        return False, 'missing hostname'
    return True, ''


class _NoPlainHttpHandler(urllib.request.HTTPHandler):
    """Block any plaintext HTTP request during HTTPS verification."""

    def http_open(self, req):
        raise HTTPSDowngradeError('Plaintext HTTP transport is prohibited during HTTPS verification')


class _HttpsOnlyRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Reject any redirect targeting a non-HTTPS URL or missing hostname."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        resolved = urllib.parse.urljoin(req.full_url, newurl)
        ok, reason = _validate_https_url(resolved)
        if not ok:
            raise HTTPSDowngradeError(f'Refused HTTPS-to-non-HTTPS redirect downgrade ({reason})')
        return super().redirect_request(req, fp, code, msg, headers, resolved)


class _VerifiedHTTPSHandler(urllib.request.HTTPSHandler):
    """HTTPSHandler that records whether an actual TLS socket handshake completed."""

    def __init__(self, *, context: ssl.SSLContext, tls_state: dict):
        super().__init__(context=context)
        self._tls_state = tls_state

    def https_open(self, req):
        tls_state = self._tls_state
        ssl_ctx = self._context

        class _TrackedHTTPSConnection(http.client.HTTPSConnection):
            def connect(self):
                super().connect()
                sock = self.sock
                cipher = sock.cipher() if sock is not None and hasattr(sock, 'cipher') else None
                ver = sock.version() if sock is not None and hasattr(sock, 'version') else None
                if cipher and ver:
                    tls_state['tls_handshake'] = True
                    tls_state['tls_version'] = ver
                    tls_state['host'] = self.host

        def _conn_factory(host, port=None, **kwargs):
            kwargs.pop('context', None)
            return _TrackedHTTPSConnection(host, port=port, context=ssl_ctx, **kwargs)

        return self.do_open(_conn_factory, req)


def verify_public_https_endpoint(
    url: str = DEFAULT_VERIFY_URL,
    timeout: float = 10.0,
    *,
    opener=None,
    user_agent: str = DEFAULT_USER_AGENT,
) -> dict:
    """Perform an explicitly requested public HTTPS check (no private credentials).

    Rejects non-HTTPS URLs and redirect downgrades before network I/O, requires verified TLS
    transport on the origin connection (never treating proxy HTTP 407 as verified TLS), and
    separates TLS verification (`tls_ok`) from positive application responses (`endpoint_ok`).
    """
    ok_url, url_reason = _validate_https_url(url)
    if not ok_url:
        return {
            'ok': False,
            'tls_ok': False,
            'endpoint_ok': False,
            'transport_verified': False,
            'http_status': None,
            'backend': 'none',
            'url': url,
            'final_url': url,
            'detail': f'Refused non-HTTPS URL before network I/O ({url_reason})',
        }

    backend = 'injected'
    open_fn = opener
    tls_state: dict = {'tls_handshake': False, 'tls_version': None, 'host': None}
    if open_fn is None:
        try:
            ctx, backend = build_ssl_context()
        except TLSConfigError as exc:
            detail = describe_tls_error(exc)
            return {
                'ok': False,
                'tls_ok': False,
                'endpoint_ok': False,
                'transport_verified': False,
                'http_status': None,
                'backend': 'env-invalid',
                'url': url,
                'final_url': url,
                'detail': f'TLS configuration error: {detail}',
            }
        ctx = _enforce_strict_context(ctx)
        open_fn = urllib.request.build_opener(
            _NoPlainHttpHandler(),
            _VerifiedHTTPSHandler(context=ctx, tls_state=tls_state),
            _HttpsOnlyRedirectHandler(),
        ).open

    req = urllib.request.Request(url, headers={'User-Agent': user_agent, 'Accept': 'application/json'})
    try:
        with open_fn(req, timeout=timeout) as resp:
            final_url = url
            geturl = getattr(resp, 'geturl', None)
            if callable(geturl):
                final_url = str(geturl() or url)
            ok_final, final_reason = _validate_https_url(final_url)
            if not ok_final:
                return {
                    'ok': False,
                    'tls_ok': False,
                    'endpoint_ok': False,
                    'transport_verified': False,
                    'http_status': None,
                    'backend': backend,
                    'url': url,
                    'final_url': final_url,
                    'detail': f'Refused non-HTTPS final URL ({final_reason})',
                }
            if opener is None and not tls_state['tls_handshake']:
                return {
                    'ok': False,
                    'tls_ok': False,
                    'endpoint_ok': False,
                    'transport_verified': False,
                    'http_status': None,
                    'backend': backend,
                    'url': url,
                    'final_url': final_url,
                    'detail': 'Response received without a verified origin TLS handshake',
                }
            code = int(getattr(resp, 'status', None) or resp.getcode() or 200)
            body = resp.read(4096) or b''
            endpoint_ok = (200 <= code < 300) and len(body) > 0
            return {
                'ok': True,
                'tls_ok': True,
                'endpoint_ok': endpoint_ok,
                'transport_verified': True,
                'http_status': code,
                'response_bytes': len(body),
                'tls_version': tls_state.get('tls_version'),
                'backend': backend,
                'url': url,
                'final_url': final_url,
                'detail': f'TLS verified and HTTPS request succeeded (HTTP {code})',
            }
    except urllib.error.HTTPError as exc:
        code = int(exc.code)
        if code == 407:
            return {
                'ok': False,
                'tls_ok': False,
                'endpoint_ok': False,
                'transport_verified': False,
                'http_status': 407,
                'backend': backend,
                'url': url,
                'final_url': url,
                'detail': 'Proxy authentication required (HTTP 407); origin HTTPS TLS was not verified',
            }
        exc_url = str(getattr(exc, 'url', None) or getattr(exc, 'filename', None) or url)
        ok_exc_url, exc_url_reason = _validate_https_url(exc_url)
        if not ok_exc_url:
            return {
                'ok': False,
                'tls_ok': False,
                'endpoint_ok': False,
                'transport_verified': False,
                'http_status': code,
                'backend': backend,
                'url': url,
                'final_url': exc_url,
                'detail': f'Refused non-HTTPS error URL ({exc_url_reason})',
            }
        if opener is None and not tls_state['tls_handshake']:
            return {
                'ok': False,
                'tls_ok': False,
                'endpoint_ok': False,
                'transport_verified': False,
                'http_status': code,
                'backend': backend,
                'url': url,
                'final_url': exc_url,
                'detail': f'HTTP {code} received without verified origin TLS handshake',
            }
        return {
            'ok': True,
            'tls_ok': True,
            'endpoint_ok': False,
            'transport_verified': True,
            'http_status': code,
            'tls_version': tls_state.get('tls_version'),
            'backend': backend,
            'url': url,
            'final_url': exc_url,
            'detail': f'TLS verified; endpoint returned HTTP {code} (service/rate response, not a TLS error)',
        }
    except Exception as exc:
        if is_tls_error(exc):
            detail = describe_tls_error(exc)
            return {
                'ok': False,
                'tls_ok': False,
                'endpoint_ok': False,
                'transport_verified': False,
                'http_status': None,
                'backend': backend,
                'url': url,
                'final_url': url,
                'detail': f'TLS verification failed: {detail}',
            }
        return {
            'ok': False,
            'tls_ok': False,
            'endpoint_ok': False,
            'transport_verified': False,
            'http_status': None,
            'backend': backend,
            'url': url,
            'final_url': url,
            'detail': f'Network/transport error (not a TLS certificate error): {redact_secrets(type(exc).__name__)}',
        }
