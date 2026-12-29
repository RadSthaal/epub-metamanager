"""Shared HTTPS TLS trust configuration and error classification (strict verification always)."""
from __future__ import annotations

import logging
import os
import ssl
import sys
import urllib.error
import urllib.request
from pathlib import Path

from credentials import redact_secrets

_LOG = logging.getLogger('epub_editor.tls')

DEFAULT_VERIFY_URL = 'https://openlibrary.org/search.json?title=Dune&fields=key,title&limit=1'
DEFAULT_USER_AGENT = 'EPUBMetaManager/1.0 (+https://github.com/RadSthaal/epub-metamanager)'


class TLSConfigError(OSError):
    """Raised when an explicit user TLS configuration (e.g. SSL_CERT_FILE/SSL_CERT_DIR) is invalid."""


def _enforce_strict_context(ctx: ssl.SSLContext) -> ssl.SSLContext:
    """Guarantee certificate chain and hostname verification remain enabled."""
    ctx.check_hostname = True
    ctx.verify_mode = ssl.CERT_REQUIRED
    return ctx


def _linux_ca_count(ctx: ssl.SSLContext) -> int:
    try:
        stats = ctx.cert_store_stats()
        return int(stats.get('x509_ca', 0))
    except Exception:
        return 0


def build_ssl_context(
    env=None,
    *,
    truststore_mod=None,
    certifi_mod=None,
    platform_name: str | None = None,
) -> tuple[ssl.SSLContext, str]:
    """Build a strict SSLContext using Option B precedence:

    1. Explicit SSL_CERT_FILE / SSL_CERT_DIR environment variables (strictly validated; never silently overridden).
    2. Native OS certificate trust store via truststore (Security.framework on macOS, CryptoAPI on Windows,
       OpenSSL system store on Linux).
    3. Controlled certifi CA bundle fallback ONLY when truststore cannot initialize or a Linux system store
       has zero loaded CA certificates.
    4. Stdlib default context fallback if neither truststore nor certifi is installed.

    Certificate chain validation and hostname verification are always enforced.
    """
    env_map = os.environ if env is None else env
    plat = sys.platform if platform_name is None else platform_name

    # Priority 1: Explicit user-configured CA overrides (strictly validated; never silently fall back).
    cafile = str(env_map.get('SSL_CERT_FILE') or '').strip()
    capath = str(env_map.get('SSL_CERT_DIR') or '').strip()
    if cafile or capath:
        if cafile and not Path(cafile).is_file():
            raise TLSConfigError(f'Configured SSL_CERT_FILE does not exist or is not a file: {cafile}')
        if capath and not Path(capath).is_dir():
            raise TLSConfigError(f'Configured SSL_CERT_DIR does not exist or is not a directory: {capath}')
        try:
            ctx = ssl.create_default_context(cafile=cafile or None, capath=capath or None)
        except Exception as exc:
            raise TLSConfigError(f'Failed to load configured TLS CA certificates: {exc}') from exc
        return _enforce_strict_context(ctx), 'env'

    # Priority 2: Native operating-system certificate trust store via truststore.
    fallback_reason = ''
    try:
        ts = truststore_mod
        if ts is None:
            import truststore as ts  # type: ignore[no-redef]
        ctx = ts.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        _enforce_strict_context(ctx)
        if plat.startswith('linux'):
            # Unwrap underlying OpenSSL store check if exposed; fall back only when store is genuinely empty.
            inner = getattr(ctx, '_ctx', ctx)
            ca_count = _linux_ca_count(inner)
            if ca_count <= 0:
                fallback_reason = 'Linux system OpenSSL trust store has no loaded CA certificates'
                _LOG.warning('%s; falling back to bundled certifi CA certificates', fallback_reason)
            else:
                return ctx, 'truststore'
        else:
            return ctx, 'truststore'
    except Exception as exc:
        fallback_reason = f'truststore unavailable ({type(exc).__name__}: {exc})'
        _LOG.warning('%s; falling back to bundled certifi CA certificates', fallback_reason)

    # Priority 3: Controlled certifi CA bundle fallback.
    try:
        cf = certifi_mod
        if cf is None:
            import certifi as cf  # type: ignore[no-redef]
        bundle = str(cf.where() or '').strip()
        if not bundle or not Path(bundle).is_file():
            raise TLSConfigError(f'certifi CA bundle missing or unreadable: {bundle!r}')
        ctx = ssl.create_default_context(cafile=bundle)
        _enforce_strict_context(ctx)
        _LOG.info('Using certifi CA bundle fallback (%s)', fallback_reason or 'primary backend unavailable')
        return ctx, 'certifi'
    except Exception as exc:
        _LOG.warning('certifi fallback unavailable (%s: %s); using stdlib default SSL context', type(exc).__name__, exc)

    # Priority 4: Stdlib default fallback (still strictly verifying).
    ctx = ssl.create_default_context()
    return _enforce_strict_context(ctx), 'stdlib'


def build_https_opener(*handlers, ssl_context: ssl.SSLContext | None = None, env=None) -> urllib.request.OpenerDirector:
    """Create a urllib OpenerDirector with strict shared TLS trust and default proxy support."""
    ctx = ssl_context if ssl_context is not None else build_ssl_context(env=env)[0]
    if not isinstance(ctx, (ssl.SSLContext,)) and not (
        getattr(ctx, 'verify_mode', None) == ssl.CERT_REQUIRED and getattr(ctx, 'check_hostname', False) is True
    ):
        raise TLSConfigError('Refusing to construct HTTPS opener with non-verifying SSL context')
    if getattr(ctx, 'verify_mode', None) != ssl.CERT_REQUIRED or getattr(ctx, 'check_hostname', False) is not True:
        raise TLSConfigError('Refusing to construct HTTPS opener without CERT_REQUIRED and check_hostname=True')
    return urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx), *handlers)


def tls_backend_summary(env=None) -> str:
    """Return an offline, privacy-safe summary of the active TLS trust backend."""
    env_map = os.environ if env is None else env
    has_file = bool(str(env_map.get('SSL_CERT_FILE') or '').strip())
    has_dir = bool(str(env_map.get('SSL_CERT_DIR') or '').strip())
    try:
        _ctx, backend = build_ssl_context(env=env_map)
    except TLSConfigError as exc:
        return f'invalid explicit configuration ({type(exc).__name__})'
    except Exception as exc:
        return f'unavailable ({type(exc).__name__})'
    if backend == 'env':
        parts = [name for name, flag in (('SSL_CERT_FILE', has_file), ('SSL_CERT_DIR', has_dir)) if flag]
        return f'env ({", ".join(parts)})'
    if backend == 'truststore':
        return 'truststore (native OS certificate store)'
    if backend == 'certifi':
        return 'certifi (fallback CA bundle)'
    return 'stdlib default OpenSSL store'


def _walk_exception_chain(exc: BaseException | None):
    seen = set()
    cur = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        yield cur
        reason = getattr(cur, 'reason', None)
        if isinstance(reason, BaseException) and id(reason) not in seen:
            yield from _walk_exception_chain(reason)
        nxt = getattr(cur, '__cause__', None) or getattr(cur, '__context__', None)
        cur = nxt


def is_tls_error(exc: BaseException | None) -> bool:
    """Return True if exc (or any wrapped reason/cause) is a TLS/certificate configuration or verification error."""
    for item in _walk_exception_chain(exc):
        if isinstance(item, (TLSConfigError, ssl.SSLError)):
            return True
    return False


def describe_tls_error(exc: BaseException | None, secrets=None) -> str:
    """Return a concise, actionable, secret-redacted description of a TLS failure."""
    for item in _walk_exception_chain(exc):
        if isinstance(item, TLSConfigError):
            return redact_secrets(str(item), secrets)
        if isinstance(item, ssl.SSLCertVerificationError):
            msg = getattr(item, 'verify_message', None) or str(item)
            low = msg.lower()
            if 'hostname' in low or 'ip address mismatch' in low:
                return redact_secrets(f'certificate hostname mismatch ({msg})', secrets)
            if 'self-signed' in low or 'self signed' in low or 'local issuer' in low or 'unknown ca' in low:
                return redact_secrets(f'untrusted certificate issuer ({msg})', secrets)
            return redact_secrets(f'certificate verification failed ({msg})', secrets)
        if isinstance(item, ssl.SSLError):
            return redact_secrets(f'TLS handshake error ({item})', secrets)
    return redact_secrets(str(exc or 'unknown TLS error'), secrets)


def verify_public_https_endpoint(
    url: str = DEFAULT_VERIFY_URL,
    timeout: float = 10.0,
    *,
    opener=None,
    user_agent: str = DEFAULT_USER_AGENT,
) -> dict:
    """Perform an explicitly requested public HTTPS check (no private credentials).

    Distinguishes successful TLS negotiation (including HTTP 4xx/5xx service responses)
    from TLS verification failures and general transport errors.
    """
    backend = 'injected'
    open_fn = opener
    if open_fn is None:
        try:
            ctx, backend = build_ssl_context()
        except TLSConfigError as exc:
            detail = describe_tls_error(exc)
            return {
                'ok': False,
                'tls_ok': False,
                'http_status': None,
                'backend': 'env-invalid',
                'url': url,
                'detail': f'TLS configuration error: {detail}',
            }
        open_fn = build_https_opener(ssl_context=ctx).open
    req = urllib.request.Request(url, headers={'User-Agent': user_agent, 'Accept': 'application/json'})
    try:
        with open_fn(req, timeout=timeout) as resp:
            code = int(getattr(resp, 'status', None) or resp.getcode() or 200)
            resp.read(1024)
            return {
                'ok': True,
                'tls_ok': True,
                'http_status': code,
                'backend': backend,
                'url': url,
                'detail': f'TLS verified and HTTPS request succeeded (HTTP {code})',
            }
    except urllib.error.HTTPError as exc:
        # An HTTP error response proves TLS certificate verification & handshake succeeded.
        return {
            'ok': True,
            'tls_ok': True,
            'http_status': int(exc.code),
            'backend': backend,
            'url': url,
            'detail': f'TLS verified; endpoint returned HTTP {exc.code} (service/rate response, not a TLS error)',
        }
    except Exception as exc:
        if is_tls_error(exc):
            detail = describe_tls_error(exc)
            return {
                'ok': False,
                'tls_ok': False,
                'http_status': None,
                'backend': backend,
                'url': url,
                'detail': f'TLS verification failed: {detail}',
            }
        return {
            'ok': False,
            'tls_ok': False,
            'http_status': None,
            'backend': backend,
            'url': url,
            'detail': f'Network/transport error (not a TLS certificate error): {redact_secrets(str(exc))}',
        }
