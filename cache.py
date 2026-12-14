"""Persistent SQLite metadata cache and bounded local cover image cache.

Never stores credentials, authorization headers, authenticated URLs, or temporary errors.
"""
import contextlib, hashlib, json, os, shutil, sqlite3, threading, time
from pathlib import Path

DEFAULT_TTL_DAYS = 30
DEFAULT_MAX_META_ENTRIES = 2000
DEFAULT_MAX_COVER_MB = 100


class MetadataCache:
    """Thread-safe SQLite cache for provider work/edition lookups and bounded cover images."""
    def __init__(self, cache_dir, ttl_days=DEFAULT_TTL_DAYS, max_entries=DEFAULT_MAX_META_ENTRIES,
                 max_cover_mb=DEFAULT_MAX_COVER_MB):
        self.root = Path(cache_dir).resolve()
        self.db_path = self.root / 'metadata_cache.db'
        self.covers_dir = self.root / 'covers'
        self.ttl_seconds = max(60, int(ttl_days) * 86400)
        self.max_entries = max(50, int(max_entries))
        self.max_cover_bytes = max(1, int(max_cover_mb)) * 1024 * 1024
        self._lock = threading.Lock()
        self.available = True
        self._init_db()

    @contextlib.contextmanager
    def _conn(self):
        self.root.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=5)
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_db(self):
        with self._lock:
            try:
                with self._conn() as conn:
                    conn.execute(
                        'CREATE TABLE IF NOT EXISTS entries ('
                        '  key TEXT PRIMARY KEY,'
                        '  provider TEXT NOT NULL,'
                        '  kind TEXT NOT NULL,'
                        '  payload TEXT NOT NULL,'
                        '  created_at REAL NOT NULL,'
                        '  accessed_at REAL NOT NULL'
                        ')'
                    )
                    conn.execute('CREATE INDEX IF NOT EXISTS idx_accessed ON entries(accessed_at)')
                self.covers_dir.mkdir(parents=True, exist_ok=True)
                self.available = True
            except (sqlite3.Error, OSError):
                try:
                    if self.db_path.exists():
                        bak = self.db_path.with_suffix('.db.corrupt')
                        if bak.exists():
                            bak.unlink()
                        self.db_path.rename(bak)
                    with self._conn() as conn:
                        conn.execute(
                            'CREATE TABLE IF NOT EXISTS entries ('
                            '  key TEXT PRIMARY KEY,'
                            '  provider TEXT NOT NULL,'
                            '  kind TEXT NOT NULL,'
                            '  payload TEXT NOT NULL,'
                            '  created_at REAL NOT NULL,'
                            '  accessed_at REAL NOT NULL'
                            ')'
                        )
                    self.covers_dir.mkdir(parents=True, exist_ok=True)
                    self.available = True
                except (sqlite3.Error, OSError):
                    self.available = False

    def get(self, key):
        if not self.available:
            return None
        now = time.time()
        with self._lock:
            try:
                with self._conn() as conn:
                    row = conn.execute('SELECT payload, created_at FROM entries WHERE key = ?', (key,)).fetchone()
                    if not row:
                        return None
                    payload, created = row
                    if now - created > self.ttl_seconds:
                        conn.execute('DELETE FROM entries WHERE key = ?', (key,))
                        return None
                    conn.execute('UPDATE entries SET accessed_at = ? WHERE key = ?', (now, key))
                    return json.loads(payload)
            except (sqlite3.Error, OSError, ValueError):
                return None

    def set(self, key, provider, kind, value):
        """Store a JSON-serializable payload. Callers must not pass credentials or transient errors."""
        if not self.available or value is None:
            return
        now = time.time()
        try:
            raw = json.dumps(value, ensure_ascii=False)
        except (TypeError, ValueError):
            return
        with self._lock:
            try:
                with self._conn() as conn:
                    conn.execute(
                        'INSERT OR REPLACE INTO entries(key, provider, kind, payload, created_at, accessed_at) '
                        'VALUES (?, ?, ?, ?, ?, ?)',
                        (key, str(provider), str(kind), raw, now, now),
                    )
                    # Evict expired and oldest beyond max_entries
                    conn.execute('DELETE FROM entries WHERE ? - created_at > ?', (now, self.ttl_seconds))
                    cnt = conn.execute('SELECT COUNT(*) FROM entries').fetchone()[0]
                    if cnt > self.max_entries:
                        drop = cnt - self.max_entries
                        conn.execute(
                            'DELETE FROM entries WHERE key IN ('
                            '  SELECT key FROM entries ORDER BY accessed_at ASC LIMIT ?'
                            ')',
                            (drop,),
                        )
            except (sqlite3.Error, OSError):
                pass

    def invalidate(self, prefix=''):
        if not self.available:
            return
        with self._lock:
            try:
                with self._conn() as conn:
                    if prefix:
                        conn.execute('DELETE FROM entries WHERE key LIKE ?', (prefix + '%',))
                    else:
                        conn.execute('DELETE FROM entries')
            except (sqlite3.Error, OSError):
                pass

    # ---- bounded cover image cache (stored only inside verified self.covers_dir)
    def _cover_file(self, url_key):
        h = hashlib.sha256(str(url_key).encode('utf-8')).hexdigest()
        return self.covers_dir / f'{h}.img'

    def get_cover(self, url_key):
        p = self._cover_file(url_key)
        try:
            if not p.exists():
                return None
            st = p.stat()
            if time.time() - st.st_mtime > self.ttl_seconds:
                p.unlink(missing_ok=True)
                return None
            os.utime(p, None)
            return p.read_bytes()
        except OSError:
            return None

    def put_cover(self, url_key, data):
        if not data or len(data) > self.max_cover_bytes:
            return
        try:
            self.covers_dir.mkdir(parents=True, exist_ok=True)
            p = self._cover_file(url_key)
            tmp = p.with_suffix('.tmp')
            tmp.write_bytes(data)
            os.replace(tmp, p)
            self._evict_covers()
        except OSError:
            pass

    def _evict_covers(self):
        try:
            files = []
            total = 0
            for p in self.covers_dir.iterdir():
                if p.is_file() and p.suffix == '.img' and p.resolve().parent == self.covers_dir.resolve():
                    st = p.stat()
                    files.append((st.st_mtime, st.st_size, p))
                    total += st.st_size
            if total <= self.max_cover_bytes:
                return
            files.sort(key=lambda x: x[0])  # oldest first
            for _, sz, p in files:
                if total <= self.max_cover_bytes:
                    break
                try:
                    p.unlink()
                    total -= sz
                except OSError:
                    pass
        except OSError:
            pass

    def clear_all(self):
        """Delete all metadata entries and cached cover images owned by this cache directory."""
        self.invalidate('')
        try:
            if self.covers_dir.exists():
                cd_real = self.covers_dir.resolve()
                for p in list(self.covers_dir.iterdir()):
                    if p.is_file() and p.suffix in ('.img', '.tmp') and p.resolve().parent == cd_real:
                        p.unlink(missing_ok=True)
        except OSError:
            pass

    def stats(self):
        meta_count, work_count, edition_count = 0, 0, 0
        if self.available:
            with self._lock:
                try:
                    with self._conn() as conn:
                        meta_count = conn.execute('SELECT COUNT(*) FROM entries').fetchone()[0]
                        work_count = conn.execute("SELECT COUNT(*) FROM entries WHERE kind='work'").fetchone()[0]
                        edition_count = conn.execute("SELECT COUNT(*) FROM entries WHERE kind='edition'").fetchone()[0]
                except (sqlite3.Error, OSError):
                    pass
        cover_count, cover_bytes = 0, 0
        try:
            if self.covers_dir.exists():
                for p in self.covers_dir.iterdir():
                    if p.is_file() and p.suffix == '.img':
                        cover_count += 1
                        cover_bytes += p.stat().st_size
        except OSError:
            pass
        db_bytes = self.db_path.stat().st_size if self.db_path.exists() else 0
        return {
            'available': self.available,
            'meta_entries': meta_count,
            'work_entries': work_count,
            'edition_entries': edition_count,
            'db_bytes': db_bytes,
            'cover_files': cover_count,
            'cover_bytes': cover_bytes,
            'cache_dir': str(self.root),
        }
