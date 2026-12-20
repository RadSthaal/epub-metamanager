"""Local genre catalog (genres.json), hierarchy, aliases, ignored subjects, and intelligent normalization."""
import contextlib, copy, errno, hashlib, json, os, re, tempfile, time, unicodedata
from pathlib import Path

from epub_metadata import config_path
from persistence import directory_lock

DEFAULT_GENRES = [
    'Action', 'Adventure', 'Biography', 'Children', 'Comedy', 'Contemporary', 'Crime',
    'Dark Romance', 'Detective', 'Drama', 'Dystopian', 'Fantasy', 'Historical Fiction',
    'Horror', 'Mystery', 'Non-fiction', 'Psychological Thriller', 'Romance',
    'Romantic Comedy', 'Science Fiction', 'Suspense', 'Thriller', 'True Crime', 'Young Adult',
]
DEFAULT_ALIASES = {
    'Sci-Fi': 'Science Fiction',
    'Crime Fiction': 'Crime',
    'Psychological Thrillers': 'Psychological Thriller',
    'Romantic Fiction': 'Romance',
    'Detective Fiction': 'Mystery',
    'Thrillers': 'Thriller',
    'Mysteries': 'Mystery',
    'Romances': 'Romance',
    'YA': 'Young Adult',
}
DEFAULT_PARENTS = {
    'Dark Romance': ['Romance'],
    'Romantic Comedy': ['Romance', 'Comedy'],
    'Psychological Thriller': ['Thriller'],
    'Detective': ['Mystery'],
    'True Crime': ['Non-fiction', 'Crime'],
}
GENERIC_SUBJECTS = {
    'fiction', 'general', 'literature', 'american literature', 'english literature',
    'british literature', 'modern literature', 'books', 'novels', 'novel', 'stories',
    'short stories', 'ebook', 'ebooks', 'e-book', 'reading', 'bestsellers', 'bestseller',
    'new york times bestseller', 'large type books', 'accessible book', 'protected daisy',
    'in library', 'lending library', 'overdrive', 'open library staff picks',
}
MAX_RECENT = 12


def genres_path():
    return config_path().parent / 'genres.json'


def _clean_list(items, sort_items=True):
    seen, out = set(), []
    for x in items:
        s = unicodedata.normalize('NFC', str(x or '')).strip()
        if s and s.casefold() not in seen:
            seen.add(s.casefold())
            out.append(s)
    return sorted(out, key=lambda v: v.casefold()) if sort_items else out


def is_generic_subject(subject):
    s = re.sub(r'\s+', ' ', str(subject or '')).strip().casefold()
    if not s or s in GENERIC_SUBJECTS:
        return True
    if s.startswith(('nyt:', 'award:', 'place:', 'time:', 'reading_level:', 'lexile')):
        return True
    return False


class CatalogConflictError(OSError):
    """Raised when genres.json was modified externally since it was last loaded or saved."""


def _file_sig(path):
    try:
        st = path.stat()
        h = hashlib.sha256(path.read_bytes()).hexdigest()
        return (st.st_mtime_ns, st.st_size, h)
    except OSError:
        return None


def _is_transient_access_error(exc):
    if isinstance(exc, PermissionError):
        return True
    winerr = getattr(exc, 'winerror', None)
    if winerr in (5, 32, 33):  # ACCESS_DENIED, SHARING_VIOLATION, LOCK_VIOLATION
        return True
    return getattr(exc, 'errno', None) in (errno.EACCES, errno.EBUSY)


def _read_text_with_retry(path, retries=4, delay=0.05):
    for attempt in range(retries):
        try:
            return path.read_text('utf-8')
        except OSError as e:
            if attempt + 1 < retries and _is_transient_access_error(e):
                time.sleep(delay * (attempt + 1))
                continue
            raise


def _replace_with_retry(src, dst, retries=4, delay=0.05):
    for attempt in range(retries):
        try:
            os.replace(src, dst)
            return
        except OSError as e:
            if attempt + 1 < retries and _is_transient_access_error(e):
                time.sleep(delay * (attempt + 1))
                continue
            raise


class GenreCatalog:
    def __init__(self, path=None):
        self.path = Path(path) if path else genres_path()
        self.genres = []
        self.aliases = {}
        self.ignored = []
        self.category_maps = {}
        self.parents = {}
        self.favorites = []
        self.recent = []
        self.corrupt = False
        self.access_error = ''
        self.error = ''
        self._file_sig = None
        self.load()

    def _snapshot_state(self):
        return (
            list(self.genres), dict(self.aliases), list(self.ignored),
            copy.deepcopy(self.category_maps), copy.deepcopy(self.parents),
            list(self.favorites), list(self.recent),
            self.corrupt, self.access_error, self.error, self._file_sig,
        )

    def _restore_state(self, snap):
        (self.genres, self.aliases, self.ignored, self.category_maps, self.parents,
         self.favorites, self.recent, self.corrupt, self.access_error, self.error, self._file_sig) = snap

    @contextlib.contextmanager
    def _transaction(self):
        snap = self._snapshot_state()
        try:
            yield
            self.save()
        except Exception:
            self._restore_state(snap)
            raise

    def _load_defaults_in_memory(self):
        self.genres = list(DEFAULT_GENRES)
        self.aliases = dict(DEFAULT_ALIASES)
        self.ignored, self.category_maps, self.favorites, self.recent = [], {}, [], []
        self.parents = {k: list(v) for k, v in DEFAULT_PARENTS.items()}

    def load(self):
        self.corrupt, self.access_error, self.error = False, '', ''
        self._file_sig = None
        try:
            self._file_sig = _file_sig(self.path)
            raw = _read_text_with_retry(self.path)
            if self._file_sig is None or self._file_sig != _file_sig(self.path):
                raise OSError('Catalog changed during load. Reload it before saving.')
        except FileNotFoundError:
            self._load_defaults_in_memory()
            try:
                self.save()
            except OSError:
                pass
            return
        except UnicodeDecodeError as e:
            self.corrupt = True
            self.access_error = ''
            self.error = f'Malformed genres.json (invalid UTF-8 encoding: {e}); using defaults in memory without overwriting file.'
            self._load_defaults_in_memory()
            return
        except PermissionError as e:
            self.corrupt = False
            self.access_error = (
                f'Permission denied or file locked reading {self.path.name} ({e}); '
                'using defaults in memory without modifying or renaming the file.'
            )
            self.error = self.access_error
            self._load_defaults_in_memory()
            return
        except OSError as e:
            self.corrupt = False
            self.access_error = (
                f'Could not access {self.path.name} ({e}); '
                'using defaults in memory without modifying or renaming the file.'
            )
            self.error = self.access_error
            self._load_defaults_in_memory()
            return

        try:
            data = json.loads(raw)
            if not isinstance(data, dict) or not isinstance(data.get('genres'), list):
                raise ValueError('Expected JSON object with a "genres" list')
            raw_aliases = data.get('aliases', {})
            if not isinstance(raw_aliases, dict):
                raise ValueError('"aliases" must be a JSON object')
            self.genres = _clean_list(data['genres'])
            self.aliases = {str(k).strip(): str(v).strip() for k, v in raw_aliases.items()
                            if str(k).strip() and str(v).strip()}
            self.ignored = _clean_list(data.get('ignored', []) if isinstance(data.get('ignored'), list) else [])
            raw_cm = data.get('category_maps', {})
            self.category_maps = {}
            if isinstance(raw_cm, dict):
                for k, v in raw_cm.items():
                    ks = str(k).strip()
                    vals = [v] if isinstance(v, str) else (v if isinstance(v, list) else [])
                    cleaned = _clean_list(vals)
                    if ks and cleaned:
                        self.category_maps[ks] = cleaned
            raw_p = data.get('parents', {})
            self.parents = {}
            if isinstance(raw_p, dict):
                for k, v in raw_p.items():
                    ks = str(k).strip()
                    vals = [v] if isinstance(v, str) else (v if isinstance(v, list) else [])
                    cleaned = _clean_list(vals)
                    if ks and cleaned:
                        self.parents[ks] = cleaned
            self.favorites = _clean_list(data.get('favorites', []) if isinstance(data.get('favorites'), list) else [])
            self.recent = _clean_list(data.get('recent', []) if isinstance(data.get('recent'), list) else [], sort_items=False)[:MAX_RECENT]
        except (ValueError, UnicodeDecodeError) as e:
            self.corrupt = True
            self.access_error = ''
            self.error = f'Malformed genres.json ({e}); using defaults in memory without overwriting file.'
            self._load_defaults_in_memory()

    def to_dict(self):
        return {
            'genres': _clean_list(self.genres),
            'aliases': dict(sorted(self.aliases.items(), key=lambda kv: kv[0].casefold())),
            'ignored': _clean_list(self.ignored),
            'category_maps': dict(sorted(self.category_maps.items(), key=lambda kv: kv[0].casefold())),
            'parents': dict(sorted(self.parents.items(), key=lambda kv: kv[0].casefold())),
            'favorites': _clean_list(self.favorites),
            'recent': list(self.recent[:MAX_RECENT]),
        }

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with directory_lock(self.path.parent):
                self._save_locked()
        except BlockingIOError as exc:
            raise CatalogConflictError('Genre catalog busy. Reload before saving.') from exc

    def _save_locked(self):
        if self.access_error:
            raise PermissionError(
                f'Refusing to overwrite {self.path.name} because the existing file could not be read '
                f'({self.access_error}). Resolve file permissions or locks and reload first.'
            )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        cur_sig = _file_sig(self.path)
        if cur_sig != self._file_sig or (cur_sig is None and self.path.exists()):
            raise CatalogConflictError(
                    f'{self.path.name} was modified externally since it was loaded; '
                    'reload the genre catalog before saving to avoid losing concurrent changes.'
                )
        if self.corrupt and self.path.exists():
            # Preserve the unreadable file even if the subsequent write fails.
            from persistence import publish_backup, Snapshot
            publish_backup(Snapshot.read(self.path), self.path, '.corrupt')
        payload = self.to_dict()
        data_txt = json.dumps(payload, indent=2, ensure_ascii=False)
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                'w', encoding='utf-8', dir=str(self.path.parent),
                prefix='.genres_', suffix='.tmp', delete=False,
            ) as tf:
                tmp_path = Path(tf.name)
                tf.write(data_txt)
                tf.flush()
                os.fsync(tf.fileno())
            if _file_sig(self.path) != cur_sig:
                raise CatalogConflictError('Genre catalog changed during save. Reload first.')
            _replace_with_retry(tmp_path, self.path)
            self.corrupt, self.error = False, ''
            tmp_path = None
        finally:
            if tmp_path is not None and tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
        self.genres = payload['genres']
        self.aliases = payload['aliases']
        self.ignored = payload['ignored']
        self.category_maps = payload['category_maps']
        self.parents = payload['parents']
        self.favorites = payload['favorites']
        self.recent = payload['recent']
        self._file_sig = _file_sig(self.path)

    def _genre_map(self):
        return {g.casefold(): g for g in self.genres}

    def _alias_map(self):
        return {k.casefold(): v for k, v in self.aliases.items()}

    def resolve(self, name):
        """Return canonical catalog genre if name matches a genre or alias, else None."""
        s = unicodedata.normalize('NFC', str(name or '')).strip()
        if not s:
            return None
        gm = self._genre_map()
        if s.casefold() in gm:
            return gm[s.casefold()]
        am = self._alias_map()
        target = am.get(s.casefold())
        if target:
            return gm.get(target.casefold(), target)
        return None

    def add_genre(self, name):
        s = unicodedata.normalize('NFC', str(name or '')).strip()
        if not s:
            raise ValueError('Genre name cannot be empty')
        existing = self.resolve(s)
        if existing:
            return existing, False
        with self._transaction():
            self.genres = _clean_list(self.genres + [s])
        return s, True

    def rename_genre(self, old_name, new_name):
        old_s = unicodedata.normalize('NFC', str(old_name or '')).strip()
        new_s = unicodedata.normalize('NFC', str(new_name or '')).strip()
        if not new_s:
            raise ValueError('New genre name cannot be empty')
        gm = self._genre_map()
        if old_s.casefold() not in gm:
            raise ValueError(f'Genre not found: {old_s}')
        cur = gm[old_s.casefold()]
        if new_s.casefold() != cur.casefold() and new_s.casefold() in gm:
            raise ValueError(f'Genre already exists: {gm[new_s.casefold()]}')
        am = self._alias_map()
        if new_s.casefold() in am:
            raise ValueError(f'"{new_s}" is already an alias for "{am[new_s.casefold()]}"')
        with self._transaction():
            self.genres = _clean_list([new_s if g.casefold() == cur.casefold() else g for g in self.genres])
            for k, v in list(self.aliases.items()):
                if v.casefold() == cur.casefold():
                    self.aliases[k] = new_s
            for k, vals in list(self.category_maps.items()):
                self.category_maps[k] = _clean_list([new_s if x.casefold() == cur.casefold() else x for x in vals])
            new_parents = {}
            for k, vals in self.parents.items():
                nk = new_s if k.casefold() == cur.casefold() else k
                new_parents[nk] = _clean_list([new_s if x.casefold() == cur.casefold() else x for x in vals])
            self.parents = new_parents
            self.favorites = _clean_list([new_s if x.casefold() == cur.casefold() else x for x in self.favorites])
            self.recent = _clean_list([new_s if x.casefold() == cur.casefold() else x for x in self.recent], sort_items=False)

    def merge_genre(self, source_name, target_name, add_alias=True):
        """Merge source catalog genre into target catalog genre safely without modifying any loaded books."""
        gm = self._genre_map()
        src = gm.get(unicodedata.normalize('NFC', str(source_name or '')).strip().casefold())
        dst = gm.get(unicodedata.normalize('NFC', str(target_name or '')).strip().casefold())
        if not src or not dst:
            raise ValueError('Both source and target genres must exist in the catalog')
        if src.casefold() == dst.casefold():
            raise ValueError('Cannot merge a genre into itself')
        scf, dcf = src.casefold(), dst.casefold()
        with self._transaction():
            self.genres = [g for g in self.genres if g.casefold() != scf]
            new_aliases = {}
            for k, v in self.aliases.items():
                if k.casefold() == dcf:
                    continue
                new_aliases[k] = dst if v.casefold() == scf else v
            if add_alias:
                new_aliases[src] = dst
            self.aliases = new_aliases
            for k, vals in list(self.category_maps.items()):
                self.category_maps[k] = _clean_list([dst if x.casefold() == scf else x for x in vals])
            src_parents = [p for p in self.get_parents(src) if p.casefold() != dcf]
            self.parents = {k: list(v) for k, v in self.parents.items() if k.casefold() != scf}
            for child, pvals in list(self.parents.items()):
                if any(x.casefold() == scf for x in pvals):
                    updated = [x for x in pvals if x.casefold() != scf]
                    if child.casefold() != dcf and child.casefold() not in {a.casefold() for a in self.ancestors(dst)}:
                        updated.append(dst)
                    updated = _clean_list(updated)
                    if updated:
                        self.parents[child] = updated
                    else:
                        self.parents.pop(child, None)
            for sp in src_parents:
                if sp.casefold() != dcf and dcf not in {a.casefold() for a in self.ancestors(sp)}:
                    cur_dp = self.get_parents(dst)
                    if sp.casefold() not in {x.casefold() for x in cur_dp}:
                        self.parents[dst] = _clean_list(cur_dp + [sp])
            self.favorites = _clean_list([dst if g.casefold() == scf else g for g in self.favorites])
            self.recent = _clean_list([dst if g.casefold() == scf else g for g in self.recent], sort_items=False)

    def set_parent(self, child, new_parent):
        """Set a single parent for child genre (or clear parents if new_parent is empty), preventing cycles."""
        gm = self._genre_map()
        c = gm.get(str(child or '').strip().casefold())
        if not c:
            raise ValueError(f'Genre not found: {child}')
        p_raw = str(new_parent or '').strip()
        if not p_raw:
            with self._transaction():
                self.parents = {k: v for k, v in self.parents.items() if k.casefold() != c.casefold()}
            return
        p = gm.get(p_raw.casefold())
        if not p:
            raise ValueError(f'Parent genre not found: {new_parent}')
        if c.casefold() == p.casefold():
            raise ValueError('A genre cannot be its own parent')
        if c.casefold() in {a.casefold() for a in self.ancestors(p)}:
            raise ValueError(f'Circular parent relationship detected: {c} -> {p}')
        with self._transaction():
            self.parents = {k: v for k, v in self.parents.items() if k.casefold() != c.casefold()}
            self.parents[c] = [p]

    def delete_genre(self, name):
        s = str(name).strip().casefold()
        with self._transaction():
            self.genres = [g for g in self.genres if g.casefold() != s]
            self.aliases = {k: v for k, v in self.aliases.items() if v.casefold() != s}
            self.category_maps = {k: [x for x in v if x.casefold() != s] for k, v in self.category_maps.items()}
            self.category_maps = {k: v for k, v in self.category_maps.items() if v}
            self.parents = {k: [x for x in v if x.casefold() != s] for k, v in self.parents.items() if k.casefold() != s}
            self.parents = {k: v for k, v in self.parents.items() if v}
            self.favorites = [g for g in self.favorites if g.casefold() != s]
            self.recent = [g for g in self.recent if g.casefold() != s]

    def set_alias(self, alias, target):
        a, t = str(alias).strip(), str(target).strip()
        if not a or not t:
            raise ValueError('Alias and target genre are required')
        gm = self._genre_map()
        if t.casefold() not in gm:
            raise ValueError(f'Target genre does not exist: {t}')
        canon = gm[t.casefold()]
        if a.casefold() in gm:
            raise ValueError(f'"{a}" is already a catalog genre')
        with self._transaction():
            self.aliases = {k: v for k, v in self.aliases.items() if k.casefold() != a.casefold()}
            self.aliases[a] = canon

    def delete_alias(self, alias):
        a = str(alias).strip()
        with self._transaction():
            self.aliases = {k: v for k, v in self.aliases.items() if k.casefold() != a.casefold()}

    # ---- ignored subjects & explicit category mappings
    def is_ignored(self, subject):
        cf = str(subject or '').strip().casefold()
        return any(x.casefold() == cf for x in self.ignored)

    def ignore_subject(self, subject):
        s = str(subject or '').strip()
        if s and not self.is_ignored(s):
            with self._transaction():
                self.ignored = _clean_list(self.ignored + [s])

    def unignore_subject(self, subject):
        cf = str(subject or '').strip().casefold()
        with self._transaction():
            self.ignored = [x for x in self.ignored if x.casefold() != cf]

    def map_category(self, raw_subject, targets):
        """Map an unmatched raw subject/category permanently to one or more catalog genres."""
        raw = str(raw_subject or '').strip()
        if not raw:
            raise ValueError('Subject cannot be empty')
        gm = self._genre_map()
        resolved = []
        for t in (targets if isinstance(targets, (list, tuple, set)) else [targets]):
            c = gm.get(str(t).strip().casefold())
            if not c:
                raise ValueError(f'Target genre does not exist: {t}')
            if c not in resolved:
                resolved.append(c)
        if not resolved:
            raise ValueError('At least one target genre is required')
        with self._transaction():
            self.category_maps = {k: v for k, v in self.category_maps.items() if k.casefold() != raw.casefold()}
            self.category_maps[raw] = resolved

    # ---- parent / subgenre hierarchy (cycle-free DAG)
    def get_parents(self, genre):
        cf = str(genre or '').strip().casefold()
        for k, vals in self.parents.items():
            if k.casefold() == cf:
                return list(vals)
        return []

    def ancestors(self, genre):
        """Return all ancestor parent genres (BFS), safe against any malformed cycle."""
        seen, out = {str(genre or '').strip().casefold()}, []
        queue = list(self.get_parents(genre))
        while queue:
            cur = queue.pop(0)
            cf = cur.casefold()
            if cf in seen:
                continue
            seen.add(cf)
            out.append(cur)
            queue.extend(self.get_parents(cur))
        return out

    def add_parent(self, child, parent):
        gm = self._genre_map()
        c = gm.get(str(child or '').strip().casefold())
        p = gm.get(str(parent or '').strip().casefold())
        if not c or not p:
            raise ValueError('Both subgenre and parent genre must exist in the catalog')
        if c.casefold() == p.casefold():
            raise ValueError('A genre cannot be its own parent')
        # Cycle check: if child is already an ancestor of parent, adding child -> parent creates a cycle
        if c.casefold() in {a.casefold() for a in self.ancestors(p)}:
            raise ValueError(f'Circular parent relationship detected: {c} -> {p}')
        cur = self.get_parents(c)
        if p.casefold() not in {x.casefold() for x in cur}:
            with self._transaction():
                self.parents[c] = _clean_list(cur + [p])

    def remove_parent(self, child, parent):
        gm = self._genre_map()
        c = gm.get(str(child or '').strip().casefold())
        if not c:
            return
        cur = [x for x in self.get_parents(c) if x.casefold() != str(parent or '').strip().casefold()]
        with self._transaction():
            if cur:
                self.parents[c] = cur
            else:
                self.parents.pop(c, None)

    def expand_with_parents(self, genres):
        """Return genres plus all ancestor parents, deduplicated preserving order."""
        out, seen = [], set()
        for g in genres:
            for item in [g] + self.ancestors(g):
                cf = item.casefold()
                if cf not in seen:
                    seen.add(cf)
                    out.append(item)
        return out

    # ---- favorites & recent
    def toggle_favorite(self, genre):
        gm = self._genre_map()
        c = gm.get(str(genre or '').strip().casefold())
        if not c:
            return False
        if any(x.casefold() == c.casefold() for x in self.favorites):
            with self._transaction():
                self.favorites = [x for x in self.favorites if x.casefold() != c.casefold()]
            return False
        with self._transaction():
            self.favorites = _clean_list(self.favorites + [c])
        return True

    def is_favorite(self, genre):
        cf = str(genre or '').strip().casefold()
        return any(x.casefold() == cf for x in self.favorites)

    def mark_recent(self, genre):
        c = self.resolve(genre)
        if not c:
            return
        try:
            with self._transaction():
                self.recent = ([c] + [x for x in self.recent if x.casefold() != c.casefold()])[:MAX_RECENT]
        except OSError:
            pass

    # ---- intelligent subject/category normalization
    def _match_hierarchical(self, s):
        """Normalize BISAC / Open Library hierarchical categories without blind phrase splitting."""
        cm = {k.casefold(): v for k, v in self.category_maps.items()}
        if s.casefold() in cm:
            return [c for x in cm[s.casefold()] if (c := self.resolve(x))]
        hit = self.resolve(s)
        if hit:
            return [hit]
        # Split major hierarchy delimiters (' / ', ' -- ')
        segs = [p.strip() for p in re.split(r'\s*(?:--|/)\s*', s) if p.strip()]
        hits = []

        def add_hit(val):
            c = self.resolve(val)
            if c and c.casefold() not in {h.casefold() for h in hits}:
                hits.append(c)
                return True
            return False

        # Try adjacent segment combinations first (e.g. 'Thrillers' / 'Psychological' -> 'Psychological Thriller')
        consumed = set()
        if len(segs) > 1:
            for i in range(len(segs) - 1):
                a, b = segs[i], segs[i + 1]
                for combo in (f'{b} {a}', f'{a} {b}', f'{b} {a.rstrip("s")}', f'{a.rstrip("s")} {b}'):
                    if add_hit(combo):
                        consumed.update((i, i + 1))
                        break
            for i, seg in enumerate(segs):
                if i in consumed:
                    continue
                if add_hit(seg):
                    continue
                # Handle 'Mystery & Detective' or comma lists like 'Fiction, romance, general'
                subparts = [p.strip() for p in re.split(r'\s*(?:&|,)\s*', seg) if p.strip()]
                if len(subparts) > 1:
                    for sp in subparts:
                        add_hit(sp)
        else:
            # Comma / ampersand separated flat subject (e.g. 'Fiction, romance, general')
            subparts = [p.strip() for p in re.split(r'\s*(?:&|,)\s*', s) if p.strip()]
            if len(subparts) > 1:
                for sp in subparts:
                    add_hit(sp)
        return hits

    def match_subjects(self, subjects):
        """Normalize raw subjects against catalog, aliases, category maps & ignored list.

        Returns (matched_genres, unmatched_subjects).
        """
        matched, unmatched = [], []
        seen_m, seen_u = set(), set()
        for raw in subjects or []:
            s = re.sub(r'\s+', ' ', unicodedata.normalize('NFC', str(raw or ''))).strip()
            if not s or self.is_ignored(s):
                continue
            hits = self._match_hierarchical(s)
            if hits:
                for h in hits:
                    if h.casefold() not in seen_m:
                        seen_m.add(h.casefold())
                        matched.append(h)
            elif s.casefold() not in seen_u:
                seen_u.add(s.casefold())
                unmatched.append(s)
        matched.sort(key=lambda v: v.casefold())
        unmatched.sort(key=lambda v: v.casefold())
        return matched, unmatched

    def classify_subjects(self, subjects):
        """Classify lookup subject usefulness: 'no_subjects', 'generic_only', 'unmatched_only', or 'useful_genres'."""
        raw = [re.sub(r'\s+', ' ', str(s or '')).strip() for s in (subjects or []) if str(s or '').strip()]
        if not raw:
            return 'no_subjects', [], []
        matched, unmatched = self.match_subjects(raw)
        if matched:
            return 'useful_genres', matched, unmatched
        non_generic = [u for u in unmatched if not is_generic_subject(u)]
        if not non_generic:
            return 'generic_only', [], unmatched
        return 'unmatched_only', [], unmatched
