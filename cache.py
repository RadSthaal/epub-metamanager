"""Thread-safe, RAM-only session cache for metadata providers with RFC 9111 HTTP cache compliance.

Never persists provider API responses or temporary cover images to disk.
Safely removes obsolete persistent cache files (metadata_cache.db and covers/*.img) from older versions
only after verifying they contain no unrelated application data.
"""
import datetime, email.utils, json, logging, os, sqlite3, threading, time
from collections import OrderedDict
from pathlib import Path

_LOG = logging.getLogger('epub_editor.cache')

DEFAULT_SESSION_TTL = 1800      # 30 minutes default for Open Library / Hardcover when headers omit freshness
MAX_SESSION_TTL = 3600          # Never hold any single entry longer than 1 hour in RAM
DEFAULT_MAX_ENTRIES = 500
DEFAULT_MAX_META_BYTES = 8 * 1024 * 1024    # 8 MB metadata JSON cap
DEFAULT_MAX_COVER_MB = 50                   # 50 MB temporary cover image cap
_KNOWN_LEGACY_TABLES = frozenset({'entries', 'sqlite_sequence'})


def _headers_lower(headers):
    if not headers:
        return {}
    if hasattr(headers, 'items'):
        return {str(k).strip().lower(): str(v).strip() for k, v in headers.items() if k is not None and v is not None}
    return {}


def parse_cache_control(header_value):
    """Parse an HTTP Cache-Control header into a lowercase dict of directives."""
    out = {}
    if not header_value:
        return out
    for part in str(header_value).split(','):
        token = part.strip()
        if not token:
            continue
        if '=' in token:
            k, v = token.split('=', 1)
            k = k.strip().lower()
            v = v.strip().strip('"')
            if k:
                out[k] = v
        else:
            out[token.lower()] = True
    return out


def _parse_http_date(val):
    if not val:
        return None
    try:
        dt = email.utils.parsedate_to_datetime(str(val).strip())
        if dt is None:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt.timestamp()
    except (TypeError, ValueError, OverflowError):
        return None


def compute_cache_ttl(headers, provider='', now=None, default_ttl=DEFAULT_SESSION_TTL, max_ttl=MAX_SESSION_TTL):
    """Return permitted in-memory cache lifetime in seconds (0 means do not cache).

    Follows RFC 9111 precedence:
      1. Cache-Control: no-store / no-cache -> 0 (never cache/reuse without revalidation)
      2. Cache-Control: max-age=<N> minus Age
      3. Expires minus Date (or now) minus Age
      4. Missing/invalid headers:
         - Google Books: conservative 0 (Google APIs ToS §5(e) requires valid cache permission)
         - Open Library / Hardcover: bounded session default_ttl
    """
    now_ts = time.time() if now is None else float(now)
    prov = str(provider or '').strip().lower()
    hdrs = _headers_lower(headers)

    # Parse Age header conservatively
    age = 0
    if 'age' in hdrs and hdrs['age'] != '':
        try:
            age_val = int(hdrs['age'])
            if age_val < 0:
                return 0
            age = age_val
        except ValueError:
            if prov == 'googlebooks':
                return 0
            age = 0

    date = _parse_http_date(hdrs.get('date'))
    if date is not None:
        age = max(age, int(max(0, now_ts - date)))
    cc = parse_cache_control(hdrs.get('cache-control', ''))
    if 'no-store' in cc or 'no-cache' in cc:
        return 0

    # 1. Cache-Control: max-age takes precedence over Expires (RFC 9111 §5.2.2.1)
    if 'max-age' in cc:
        raw_ma = cc['max-age']
        if isinstance(raw_ma, str) and raw_ma.isascii() and raw_ma.isdigit() and len(raw_ma) <= 15:
            remaining = int(raw_ma) - age
            if remaining <= 0:
                return 0
            return min(remaining, max_ttl)
        return 0  # malformed max-age -> conservative no-cache

    # 2. Expires header (relative to Date header if valid, otherwise current time)
    if 'expires' in hdrs:
        exp_ts = _parse_http_date(hdrs['expires'])
        if exp_ts is None:
            return 0  # e.g. Expires: 0 or invalid date means already expired (RFC 9111 §5.3)
        base_ts = _parse_http_date(hdrs.get('date')) if 'date' in hdrs else None
        if base_ts is None:
            base_ts = now_ts
        remaining = int(exp_ts - base_ts) - age
        if remaining <= 0:
            return 0
        return min(remaining, max_ttl)

    # 3. Missing freshness headers: conservative for Google Books, bounded session default for others
    if prov == 'googlebooks':
        return 0
    return max(0, min(int(default_ttl), int(max_ttl)))


def migrate_legacy_persistent_cache(legacy_dir):
    """Safely remove obsolete disk cache files (metadata_cache.db, covers/*.img) without touching unrelated data."""
    res = {'removed_db': False, 'removed_covers': 0, 'skipped_unrelated': False, 'errors': []}
    if not legacy_dir:
        return res
    base = Path(legacy_dir)
    if not base.exists():
        return res

    # 1. Verify and remove obsolete metadata_cache.db only if it has no unrelated tables
    db_path = base / 'metadata_cache.db'
    if db_path.is_file() and not db_path.is_symlink() and not base.is_symlink():
        can_remove = False
        try:
            before = db_path.stat()
            if any(Path(str(db_path) + ext).exists() for ext in ('-wal', '-shm', '-journal')):
                res['skipped_unrelated'] = True
                return res
            conn = sqlite3.connect(f'{db_path.resolve().as_uri()}?mode=ro', uri=True, timeout=2.0)
            try:
                tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
                columns = {r[1] for r in conn.execute('PRAGMA table_info(entries)')}
            finally:
                conn.close()
            if (tables.issubset(_KNOWN_LEGACY_TABLES) and 'entries' in tables
                    and {'key', 'provider', 'kind', 'payload'} <= columns):
                can_remove = True
            else:
                res['skipped_unrelated'] = True
                _LOG.warning('Skipped removing %s because it contains unexpected tables: %s', db_path.name, sorted(tables))
        except (sqlite3.DatabaseError, OSError) as exc:
            res['errors'].append(str(exc))
        if can_remove:
            try:
                after = db_path.lstat()
                if os.path.samestat(before, after) and before.st_mtime_ns == after.st_mtime_ns:
                    db_path.unlink()
                    res['removed_db'] = True
            except OSError as exc:
                res['errors'].append(str(exc))

    # 2. Remove only our obsolete *.img / *.tmp files inside legacy covers/ directory
    covers_dir = base / 'covers'
    if res['removed_db'] and covers_dir.is_dir() and not covers_dir.is_symlink():
        try:
            for p in list(covers_dir.iterdir()):
                if not p.is_symlink() and p.is_file() and p.suffix.lower() == '.img':
                    try:
                        p.unlink()
                        res['removed_covers'] += 1
                    except OSError as e:
                        res['errors'].append(str(e))
            if not any(covers_dir.iterdir()):
                covers_dir.rmdir()
        except OSError as e:
            res['errors'].append(str(e))
    return res


class MetadataCache:
    """Unified, thread-safe, RAM-only session cache for metadata responses and temporary covers."""

    def __init__(self, legacy_cache_dir=None, ttl_days=None, max_entries=DEFAULT_MAX_ENTRIES,
                 max_meta_bytes=DEFAULT_MAX_META_BYTES, max_cover_mb=DEFAULT_MAX_COVER_MB,
                 default_ttl=DEFAULT_SESSION_TTL, max_ttl=MAX_SESSION_TTL):
        self.available = True
        self.default_ttl = int(default_ttl)
        self.max_ttl = int(max_ttl)
        self.max_entries = max(1, int(max_entries))
        self.max_meta_bytes = max(64 * 1024, int(max_meta_bytes))
        self.max_cover_bytes = max(1024 * 1024, int(max_cover_mb) * 1024 * 1024)
        self._lock = threading.RLock()
        self._epoch = 0
        self._entries = OrderedDict()   # key -> dict(provider, kind, payload, size, expires_at)
        self._meta_bytes = 0
        self._covers = OrderedDict()    # url -> dict(data, provider, size, expires_at)
        self._cover_bytes = 0
        self.migration_result = migrate_legacy_persistent_cache(legacy_cache_dir) if legacy_cache_dir else None

    @property
    def epoch(self):
        with self._lock:
            return self._epoch

    def get(self, key, now=None):
        now_ts = time.time() if now is None else float(now)
        with self._lock:
            item = self._entries.get(key)
            if item is None:
                return None
            if now_ts >= item['expires_at']:
                self._remove_entry_locked(key)
                return None
            self._entries.move_to_end(key)
            return item['payload']

    def set(self, key, provider, kind, value, headers=None, ttl_seconds=None, now=None, *, epoch=None):
        """Store a JSON-serializable response in RAM if permitted by HTTP cache headers / provider rules."""
        if value is None:
            return False
        now_ts = time.time() if now is None else float(now)
        if ttl_seconds is not None:
            ttl = max(0, min(int(ttl_seconds), self.max_ttl))
        else:
            ttl = compute_cache_ttl(headers, provider=provider, now=now_ts,
                                    default_ttl=self.default_ttl, max_ttl=self.max_ttl)
        if ttl <= 0:
            return False
        try:
            raw_size = len(json.dumps(value, ensure_ascii=False).encode('utf-8'))
        except (TypeError, ValueError):
            return False
        if raw_size > self.max_meta_bytes:
            return False
        with self._lock:
            if epoch is not None and epoch != self._epoch:
                return False
            self._purge_expired_locked(now_ts)
            if key in self._entries:
                self._remove_entry_locked(key)
            self._entries[key] = {
                'provider': str(provider),
                'kind': str(kind),
                'payload': value,
                'size': raw_size,
                'expires_at': now_ts + ttl,
            }
            self._meta_bytes += raw_size
            while len(self._entries) > self.max_entries or self._meta_bytes > self.max_meta_bytes:
                oldest = next(iter(self._entries))
                self._remove_entry_locked(oldest)
        return True

    def _remove_entry_locked(self, key):
        old = self._entries.pop(key, None)
        if old is not None:
            self._meta_bytes = max(0, self._meta_bytes - old['size'])

    def _remove_cover_locked(self, url_key):
        old = self._covers.pop(url_key, None)
        if old is not None:
            self._cover_bytes = max(0, self._cover_bytes - old['size'])

    def _purge_expired_locked(self, now_ts):
        for k in [k for k, v in self._entries.items() if now_ts >= v['expires_at']]:
            self._remove_entry_locked(k)
        for k in [k for k, v in self._covers.items() if now_ts >= v['expires_at']]:
            self._remove_cover_locked(k)

    def purge_expired(self, now=None):
        now_ts = time.time() if now is None else float(now)
        with self._lock:
            self._purge_expired_locked(now_ts)

    def purge_provider(self, provider):
        prov = str(provider)
        with self._lock:
            for k in [k for k, v in self._entries.items() if v['provider'] == prov]:
                self._remove_entry_locked(k)
            for k in [k for k, v in self._covers.items() if v['provider'] == prov]:
                self._remove_cover_locked(k)

    def invalidate(self, prefix=''):
        with self._lock:
            if not prefix:
                self._entries.clear()
                self._meta_bytes = 0
            else:
                for k in [k for k in self._entries if str(k).startswith(prefix)]:
                    self._remove_entry_locked(k)

    def get_cover(self, url_key, now=None):
        now_ts = time.time() if now is None else float(now)
        with self._lock:
            item = self._covers.get(url_key)
            if item is None:
                return None
            if now_ts >= item['expires_at']:
                self._remove_cover_locked(url_key)
                return None
            self._covers.move_to_end(url_key)
            return item['data']

    def put_cover(self, url_key, data, provider='', headers=None, ttl_seconds=None, now=None, *, epoch=None):
        if not data or len(data) > self.max_cover_bytes:
            return False
        now_ts = time.time() if now is None else float(now)
        if ttl_seconds is not None:
            ttl = max(0, min(int(ttl_seconds), self.max_ttl))
        else:
            ttl = compute_cache_ttl(headers, provider=provider, now=now_ts,
                                    default_ttl=self.default_ttl, max_ttl=self.max_ttl)
        if ttl <= 0:
            return False
        sz = len(data)
        with self._lock:
            if epoch is not None and epoch != self._epoch:
                return False
            self._purge_expired_locked(now_ts)
            if url_key in self._covers:
                self._remove_cover_locked(url_key)
            self._covers[url_key] = {
                'data': data,
                'provider': str(provider),
                'size': sz,
                'expires_at': now_ts + ttl,
            }
            self._cover_bytes += sz
            while self._cover_bytes > self.max_cover_bytes and self._covers:
                oldest = next(iter(self._covers))
                self._remove_cover_locked(oldest)
        return True

    def clear_provider(self, provider):
        """Remove all RAM-cached metadata and cover entries for a specific provider."""
        target = str(provider or '')
        with self._lock:
            self._epoch += 1
            for k in [k for k, v in self._entries.items() if v.get('provider') == target]:
                self._remove_entry_locked(k)
            for k in [k for k, v in self._covers.items() if v.get('provider') == target]:
                self._remove_cover_locked(k)

    def clear_all(self):
        with self._lock:
            self._epoch += 1
            self._entries.clear()
            self._meta_bytes = 0
            self._covers.clear()
            self._cover_bytes = 0

    def stats(self, now=None):
        now_ts = time.time() if now is None else float(now)
        with self._lock:
            self._purge_expired_locked(now_ts)
            work_n = sum(1 for v in self._entries.values() if v['kind'] == 'work')
            ed_n = sum(1 for v in self._entries.values() if v['kind'] == 'edition')
            return {
                'storage': 'memory',
                'meta_entries': len(self._entries),
                'work_entries': work_n,
                'edition_entries': ed_n,
                'meta_bytes': self._meta_bytes,
                'cover_files': len(self._covers),
                'cover_bytes': self._cover_bytes,
            }
