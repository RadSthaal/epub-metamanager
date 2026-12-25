"""Rule-based batch editing, author/title sort, audit, duplicate detection, workflows, and undo/redo."""
import copy, hashlib, json, re
from pathlib import Path

from app_info import APP_NAME
from epub_metadata import (ADV, BASIC, DEFAULTS, KEYS, LISTS, PROTECTED, clear_unchecked, strip_html, validate_epub)

LABELS = {k: l for k, l, _ in BASIC + ADV}
OPS = {'set': 'Set value', 'clear': 'Clear field', 'append': 'Append value', 'prepend': 'Prepend value',
       'replace': 'Find and replace', 'regex': 'Regex find and replace', 'trim': 'Trim whitespace',
       'case': 'Change case', 'swap_sort': 'Swap comma-separated author sort',
       'gen_sort': 'Generate author sort from author', 'copy': 'Copy value from another field',
       'add_tags': 'Add subjects (Genre / Tags)', 'remove_tags': 'Remove subjects (Genre / Tags)'}
FORMATS = ['Lastname, Firstname', 'Firstname, Lastname', 'Firstname Lastname', 'Lastname Firstname']
CASES = ['upper', 'lower', 'title', 'capitalize']
SUFFIXES = {'jr', 'jr.', 'sr', 'sr.', 'ii', 'iii', 'iv', 'phd', 'ph.d.', 'md', 'm.d.', 'dr', 'dr.', 'mr', 'mrs', 'ms'}
PARTICLES = {'van', 'von', 'de', 'der', 'den', 'da', 'di', 'del', 'della', 'la', 'le', 'du', 'bin', 'ibn', 'al', 'el',
             'st', 'st.', 'ter', 'ten', 'op', 'dos', 'das', 'y'}
ORG_WORDS = {'inc', 'inc.', 'ltd', 'ltd.', 'llc', 'press', 'books', 'publishing', 'publishers', 'team', 'group',
             'editors', 'staff', 'and', '&', 'et', 'with', 'company', 'co.', 'university', 'various'}


DEFAULT_ARTICLES = DEFAULTS['title_sort_articles']
LANG_MAP = {
    'eng': 'en', 'english': 'en', 'en_us': 'en-US', 'en_gb': 'en-GB',
    'swe': 'sv', 'svenska': 'sv', 'swedish': 'sv',
    'ger': 'de', 'deu': 'de', 'german': 'de', 'deutsch': 'de',
    'fre': 'fr', 'fra': 'fr', 'french': 'fr', 'français': 'fr',
    'spa': 'es', 'spanish': 'es', 'español': 'es',
    'ita': 'it', 'italian': 'it', 'nor': 'no', 'nob': 'nb', 'dan': 'da', 'fin': 'fi', 'dut': 'nl', 'nld': 'nl',
}


def normalize_language(code):
    """Normalize common ISO 639-2/language names to clean BCP 47 / ISO 639-1 codes."""
    s = (code or '').strip()
    if not s:
        return ''
    low = s.replace('_', '-').lower()
    if low in LANG_MAP:
        return LANG_MAP[low]
    if low.replace('-', '_') in LANG_MAP:
        return LANG_MAP[low.replace('-', '_')]
    if re.fullmatch(r'[a-z]{2}-[a-z]{2}', low):
        a, b = low.split('-')
        return f'{a}-{b.upper()}'
    return low


def generate_title_sort(title, language='', articles_map=None):
    """Move common leading articles (language-aware when available) to the end."""
    s = (title or '').strip()
    if not s:
        return ''
    amap = articles_map or DEFAULT_ARTICLES
    lang = normalize_language(language).split('-')[0] if language else 'en'
    arts = amap.get(lang) or amap.get('en') or ['The', 'A', 'An']
    if not arts:
        return s
    pat = '|'.join(re.escape(a) for a in sorted(arts, key=len, reverse=True))
    m = re.match(rf'^({pat})\s+(.+)$', s, re.I)
    return f'{m.group(2).strip()}, {m.group(1)}' if m else s


# ---- name tools
def swap_sort(value):
    """Swap 'A, B' <-> 'B, A' per ' & ' part. Returns (new, None) or (None, reason)."""
    value = value.strip()
    if not value:
        return None, 'empty'
    out = []
    for part in value.split(' & '):
        bits = part.split(',')
        if len(bits) != 2 or not bits[0].strip() or not bits[1].strip():
            return None, 'needs exactly one comma separator'
        out.append(f'{bits[1].strip()}, {bits[0].strip()}')
    return ' & '.join(out), None


def parse_name(name):
    """Return (first, last) or None when the name is ambiguous/complex."""
    name = name.strip()
    if name.count(',') > 1 or re.search(r'[()\[\]\d/@]', name):
        return None
    if ',' in name:
        last, first = (s.strip() for s in name.split(','))
        toks = (first + ' ' + last).split()
        if not first or not last:
            return None
    else:
        toks = name.split()
        if len(toks) == 1:
            return '', toks[0]
        first, last = ' '.join(toks[:-1]), toks[-1]
    low = {t.lower() for t in toks}
    if len(toks) > 4 or low & (SUFFIXES | PARTICLES | ORG_WORDS):
        return None
    return first, last


def format_name(first, last, fmt):
    if not first:
        return last
    return {'Lastname, Firstname': f'{last}, {first}', 'Firstname, Lastname': f'{first}, {last}',
            'Firstname Lastname': f'{first} {last}', 'Lastname Firstname': f'{last} {first}'}[fmt]


def generate_sort(authors, fmt):
    """Per-author sort string joined with ' & '. Returns (value|None, flagged_names)."""
    if fmt not in FORMATS:
        raise ValueError(f'Unknown format: {fmt}')
    parts, flagged = [], []
    for a in authors:
        p = parse_name(a)
        if p is None:
            flagged.append(a)
        else:
            parts.append(format_name(*p, fmt))
    return (None if flagged or not parts else ' & '.join(parts)), flagged


# ---- rules
def split_values(key, s):
    sep = r'[;\n,]' if key == 'tags' else r'\s*&\s*|[;\n]'
    return [x.strip() for x in re.split(sep, s) if x.strip()]


def join_values(key, lst):
    return (' & ' if key == 'authors' else ', ' if key == 'tags' else '; ').join(lst)


def dedupe(items):
    seen, out = set(), []
    for x in items:
        x = x.strip()
        if x and x.casefold() not in seen:
            seen.add(x.casefold()); out.append(x)
    return out


def _case(x, mode):
    if mode == 'upper':
        return x.upper()
    if mode == 'lower':
        return x.lower()
    if mode == 'capitalize':
        return x[:1].upper() + x[1:].lower()
    return re.sub(r"[^\W\d_]+('[^\W\d_]+)?", lambda m: m.group(0).capitalize(), x)


def apply_rule(f, r, notes):
    """Apply one rule to metadata dict f in place; problems are appended to notes."""
    k, op, a, b = r.get('field'), r.get('op'), r.get('a', ''), r.get('b', '')
    if k not in KEYS or op not in OPS:
        notes.append('Invalid rule skipped'); return
    if op in ('swap_sort', 'gen_sort'):
        k = 'author_sort'
    lst, old = k in LISTS, copy.deepcopy(f[k])

    def each(fn):
        f[k] = dedupe([fn(x) for x in f[k]]) if lst else fn(f[k])
    try:
        if op == 'set':
            f[k] = dedupe(split_values(k, a)) if lst else a
        elif op == 'clear':
            f[k] = [] if lst else ''
        elif op == 'append':
            each(lambda x: x + a)
        elif op == 'prepend':
            each(lambda x: a + x)
        elif op == 'replace':
            if a:
                each(lambda x: x.replace(a, b))
        elif op == 'regex':
            rx = re.compile(a)
            each(lambda x: rx.sub(b, x))
        elif op == 'trim':
            each(lambda x: re.sub(r'[ \t]+', ' ', x.strip()))
        elif op == 'case':
            each(lambda x: _case(x, a if a in CASES else 'title'))
        elif op == 'swap_sort':
            new, why = swap_sort(f['author_sort'])
            if new is None:
                if f['author_sort']:
                    notes.append(f'Swap skipped ({why}): {f["author_sort"]}')
            else:
                f['author_sort'] = new
        elif op == 'gen_sort':
            new, flagged = generate_sort(f['authors'], a if a in FORMATS else FORMATS[0])
            if flagged:
                notes.append('Author sort needs manual review: ' + '; '.join(flagged))
            elif new:
                f['author_sort'] = new
        elif op == 'copy':
            if a not in KEYS:
                notes.append(f'Unknown source field: {a}'); return
            src = f[a]
            if lst:
                f[k] = dedupe(src if isinstance(src, list) else split_values(k, src))
            else:
                f[k] = join_values(a, src) if isinstance(src, list) else src
        elif op in ('add_tags', 'remove_tags'):
            if k != 'tags':
                notes.append(f'{op} only applies to Genre / Tags'); return
            vals = split_values('tags', a)
            if op == 'add_tags':
                f[k] = dedupe(f[k] + vals)
            else:
                drop = {v.casefold() for v in vals}
                f[k] = [t for t in f[k] if t.casefold() not in drop]
    except re.error as e:
        f[k] = old
        notes.append(f'Regex error: {e}')
    if k in PROTECTED and not f[k]:
        f[k] = old
        notes.append(f'{LABELS[k]} is required; change skipped')


def preview(books, rules):
    """List of (book, {key: (before, after)}, notes) without modifying anything.

    Respects per-document format capabilities so unsupported fields are explicitly reported
    and never silently written or dropped.
    """
    out = []
    for b in books:
        f, notes = copy.deepcopy(b.fields), []
        caps = getattr(b, 'capabilities', None)
        fmt_lbl = getattr(b, 'format_label', 'this format')
        if caps is not None and getattr(caps, 'is_read_only', False):
            notes.append(f'Read-only format ({fmt_lbl}): convert to CBZ or CBT to apply batch edits (skipped)')
            out.append((b, {}, notes))
            continue
        for r in rules:
            op = r.get('op')
            target_k = 'author_sort' if op in ('swap_sort', 'gen_sort') else r.get('field')
            if caps is not None and target_k in KEYS and target_k not in caps.writable_fields:
                notes.append(f'Unsupported for {fmt_lbl}: {LABELS.get(target_k, target_k)} (skipped)')
                continue
            apply_rule(f, r, notes)
        out.append((b, {k: (b.fields[k], f[k]) for k in KEYS if b.fields[k] != f[k]}, notes))
    return out


def apply(books, rules):
    """Stage rules in memory. Returns an undo snapshot."""
    snapshot = []
    for book, changes, _ in preview(books, rules):
        snapshot.append((book, copy.deepcopy(changes)))
        for key, (_, new) in changes.items():
            book.fields[key] = copy.deepcopy(new)
    return snapshot


def undo(snap):
    """Apply the inverse only where the staged batch value is still present."""
    conflicts = []
    for book, changes in snap:
        for key, (old, applied) in changes.items():
            if book.fields[key] == applied:
                book.fields[key] = copy.deepcopy(old)
            else:
                conflicts.append((book, key))
    return conflicts


# ---- presets
def validate_rules(obj):
    if not isinstance(obj, list):
        raise ValueError('Preset must be a list of rules')
    out = []
    for r in obj:
        if not isinstance(r, dict) or r.get('field') not in KEYS or r.get('op') not in OPS:
            raise ValueError(f'Invalid rule: {r}')
        out.append({'field': r['field'], 'op': r['op'], 'a': str(r.get('a', '')), 'b': str(r.get('b', ''))})
    return out


def save_rules(path, rules):
    Path(path).write_text(json.dumps(validate_rules(rules), indent=2), 'utf-8')


def load_rules(path):
    return validate_rules(json.loads(Path(path).read_text('utf-8')))


# ---- Cleanup profiles
BUILTIN_CLEANUP_PROFILES = {
    'Keep Everything': {k: True for k in KEYS + ['cover']},
    'Essential Metadata': {k: (k in {'title', 'authors', 'language', 'cover'}) for k in KEYS + ['cover']},
    'Standard Metadata': {
        k: (k in {'title', 'title_sort', 'authors', 'author_sort', 'tags', 'series', 'series_index',
                  'language', 'publisher', 'date', 'description', 'isbn', 'cover'})
        for k in KEYS + ['cover']
    },
}


# ---- Copy & Paste metadata
COPYABLE_FIELDS = ['authors', 'author_sort', 'tags', 'series', 'series_index', 'publisher',
                   'date', 'language', 'rights', 'description', 'isbn', 'asin', 'cover']
EDITION_COPY_WARN = {'isbn', 'asin'}


def copy_metadata(book, selected_fields):
    """Extract selected fields (never primary ID/UUID) into an in-memory clipboard dict."""
    clip = {'fields': {}, 'cover': None}
    for k in selected_fields:
        if k == 'cover':
            clip['cover'] = book.cover_bytes()
        elif k in COPYABLE_FIELDS and k in book.fields:
            clip['fields'][k] = copy.deepcopy(book.fields[k])
    return clip


def paste_metadata(books, clipboard, merge_lists=True):
    """Stage copied metadata onto target books in memory. Returns count of changed books."""
    if not clipboard:
        return 0
    changed = 0
    for b in books:
        touched = False
        caps = getattr(b, 'capabilities', None)
        for k, val in (clipboard.get('fields') or {}).items():
            if caps is not None and k not in caps.writable_fields:
                continue
            if k in LISTS:
                if merge_lists:
                    merged = dedupe(list(b.fields[k]) + list(val))
                    if merged != b.fields[k]:
                        b.fields[k] = merged
                        touched = True
                else:
                    if list(val) != b.fields[k]:
                        b.fields[k] = list(val)
                        touched = True
            else:
                if val != b.fields[k]:
                    b.fields[k] = val
                    touched = True
        if clipboard.get('cover') and (caps is None or getattr(caps, 'supports_cover_replace', caps.supports_cover)):
            b.set_cover(clipboard['cover'])
            touched = True
        if touched:
            changed += 1
    return changed


# ---- Bounded transactional Undo / Redo history
class HistoryStack:
    """Bounded undo/redo stack for staged in-memory metadata & cover changes."""
    def __init__(self, limit=50):
        self.limit = max(5, int(limit))
        self._undo = []
        self._redo = []

    @staticmethod
    def snapshot(books):
        return [(b, copy.deepcopy(b.fields), b.cover_new, b.strip) for b in books]

    @staticmethod
    def _restore(target, expected):
        """Replay a field only if its current value still matches our entry."""
        for (book, fields, cover, strip), (owner, previous, prior_cover, prior_strip) in zip(target, expected):
            if book is not owner:
                raise ValueError('History document mismatch')
            for key, value in fields.items():
                if value != previous[key] and book.fields[key] == previous[key]:
                    book.fields[key] = copy.deepcopy(value)
            if book.cover_new == prior_cover:
                book.cover_new = cover
            if book.strip == prior_strip:
                book.strip = strip

    def push(self, label, before_snap, after_snap):
        # Ignore no-op transactions
        if all(bf == af and bc == ac and bs == a_s for (_, bf, bc, bs), (_, af, ac, a_s) in zip(before_snap, after_snap)):
            return
        self._undo.append((label, before_snap, after_snap))
        if len(self._undo) > self.limit:
            self._undo.pop(0)
        self._redo.clear()

    @property
    def can_undo(self):
        return bool(self._undo)

    @property
    def can_redo(self):
        return bool(self._redo)

    def undo(self):
        if not self._undo:
            return None
        label, before, after = self._undo.pop()
        self._restore(before, after)
        self._redo.append((label, before, after))
        return label

    def redo(self):
        if not self._redo:
            return None
        label, before, after = self._redo.pop()
        self._restore(after, before)
        self._undo.append((label, before, after))
        return label


# ---- Duplicate Detection
def _file_sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(65536), b''):
            h.update(chunk)
    return h.hexdigest()


def detect_duplicates(books):
    """Detect exact duplicate files and different editions of the same work without modifying anything.

    Returns list of {'kind': 'exact_file'|'same_isbn'|'same_work'|'same_primary_id', 'key': str, 'label': str, 'books': [...]}.
    """
    from providers import _norm_author_tokens, _norm_title_tokens, extract_isbns
    groups = []
    # 1. Exact file hash
    by_hash = {}
    for b in books:
        try:
            h = _file_sha256(b.path)
            by_hash.setdefault(h, []).append(b)
        except OSError:
            pass
    exact_sets = []
    for h, bs in by_hash.items():
        if len(bs) > 1:
            exact_sets.append(set(bs))
            groups.append({'kind': 'exact_file', 'key': h[:12], 'label': f'Identical file ({len(bs)} copies)', 'books': bs})

    def already_exact(bs):
        s = set(bs)
        return any(s <= es for es in exact_sets)

    # 2. Matching valid ISBNs
    by_isbn = {}
    for b in books:
        for isbn in extract_isbns(b.fields, b.info):
            by_isbn.setdefault(isbn, []).append(b)
    for isbn, bs in by_isbn.items():
        if len(bs) > 1 and not already_exact(bs):
            groups.append({'kind': 'same_isbn', 'key': isbn, 'label': f'Same ISBN {isbn} ({len(bs)} books)', 'books': bs})

    # 3. Matching normalized title + primary author (different editions of same work)
    by_work = {}
    for b in books:
        t = tuple(_norm_title_tokens(b.fields.get('title')))
        a = _norm_author_tokens(b.fields['authors'][0])[-1] if b.fields.get('authors') and _norm_author_tokens(b.fields['authors'][0]) else ''
        if t:
            by_work.setdefault((t, a), []).append(b)
    for (t, a), bs in by_work.items():
        if len(bs) > 1 and not already_exact(bs):
            groups.append({'kind': 'same_work', 'key': f'{" ".join(t)}|{a}',
                           'label': f'Same work: {bs[0].fields["title"]} ({len(bs)} editions/copies)', 'books': bs})

    # 4. Matching primary identifier
    by_pid = {}
    for b in books:
        if getattr(b, 'format_id', '') == 'pdf':
            continue  # PDF primary is display text, not an identifier
        pid = (b.info.get('primary') or '').strip()
        if pid:
            by_pid.setdefault(pid.casefold(), []).append(b)
    for pid, bs in by_pid.items():
        if len(bs) > 1 and not already_exact(bs):
            groups.append({'kind': 'same_primary_id', 'key': pid,
                           'label': f'Same primary ID ({len(bs)} books)', 'books': bs})
    return groups


# ---- Metadata Audit
def audit_books(books, criteria=None, check_structure=False):
    """Non-destructive audit distinguishing optional missing metadata from validity/structural issues."""
    from providers import is_valid_isbn10, is_valid_isbn13
    crit = dict(DEFAULTS['audit_criteria'])
    if criteria:
        crit.update(criteria)
    issues = {
        'missing_genres': {'label': 'Missing genres', 'category': 'optional', 'books': []},
        'missing_author_sort': {'label': 'Missing author sort', 'category': 'optional', 'books': []},
        'missing_title_sort': {'label': 'Missing title sort', 'category': 'optional', 'books': []},
        'missing_isbn': {'label': 'Missing ISBN', 'category': 'optional', 'books': []},
        'missing_description': {'label': 'Missing description', 'category': 'optional', 'books': []},
        'missing_cover': {'label': 'Missing cover', 'category': 'optional', 'books': []},
        'missing_publisher': {'label': 'Missing publisher', 'category': 'optional', 'books': []},
        'missing_date': {'label': 'Missing publication date', 'category': 'optional', 'books': []},
        'inconsistent_author_sort': {'label': 'Inconsistent author sort', 'category': 'optional', 'books': []},
        'duplicate_subjects': {'label': 'Duplicate subjects (case-insensitive)', 'category': 'validity', 'books': []},
        'invalid_isbn': {'label': 'Invalid ISBN checksum', 'category': 'validity', 'books': []},
        'possible_duplicates': {'label': 'Possible duplicate books', 'category': 'optional', 'books': []},
        'structural_errors': {'label': 'EPUB structural problems', 'category': 'validity', 'books': []},
    }
    for b in books:
        f = b.fields
        caps = getattr(b, 'capabilities', None)
        writable = caps.writable_fields if caps is not None else set(KEYS)
        if crit.get('tags', True) and 'tags' in writable and not f['tags']:
            issues['missing_genres']['books'].append(b)
        if crit.get('author_sort', True) and 'author_sort' in writable and not f['author_sort'].strip():
            issues['missing_author_sort']['books'].append(b)
        if crit.get('title_sort', False) and 'title_sort' in writable and not f['title_sort'].strip():
            issues['missing_title_sort']['books'].append(b)
        if crit.get('isbn', False) and 'isbn' in writable and not f['isbn'].strip():
            issues['missing_isbn']['books'].append(b)
        if crit.get('description', True) and 'description' in writable and not f['description'].strip():
            issues['missing_description']['books'].append(b)
        if crit.get('cover', True) and (caps is None or caps.supports_cover) and not (b.cover_new or b.cover_path):
            issues['missing_cover']['books'].append(b)
        if crit.get('publisher', False) and 'publisher' in writable and not f['publisher'].strip():
            issues['missing_publisher']['books'].append(b)
        if crit.get('date', False) and 'date' in writable and not f['date'].strip():
            issues['missing_date']['books'].append(b)
        if 'author_sort' in writable and f['authors'] and f['author_sort']:
            expected, flagged = generate_sort(f['authors'], 'Lastname, Firstname')
            if not flagged and expected and expected.casefold() != f['author_sort'].strip().casefold():
                issues['inconsistent_author_sort']['books'].append(b)
        if len({t.casefold() for t in f['tags']}) < len(f['tags']):
            issues['duplicate_subjects']['books'].append(b)
        if f['isbn'].strip():
            clean = re.sub(r'[\s\-]', '', f['isbn'].strip()).upper()
            if not (is_valid_isbn13(clean) or is_valid_isbn10(clean)):
                issues['invalid_isbn']['books'].append(b)
        if check_structure:
            from documents import validate_document
            res = validate_document(b.path)
            if not res['ok']:
                issues['structural_errors']['books'].append(b)

    dup_books = []
    seen_d = set()
    for grp in detect_duplicates(books):
        for b in grp['books']:
            if b not in seen_d:
                seen_d.add(b)
                dup_books.append(b)
    issues['possible_duplicates']['books'] = dup_books
    return issues


# ---- Smart Batch Workflows (no eval, no arbitrary scripting)
WORKFLOW_OPS = {
    'cleanup': 'Metadata cleanup (Keep checkboxes / profile)',
    'gen_author_sort': 'Generate author sort',
    'gen_title_sort': 'Generate title sort (language-aware)',
    'norm_language': 'Normalize language codes',
    'norm_genres': 'Normalize genres using aliases',
    'dedupe_subjects': 'Remove duplicate subjects',
    'strip_html': 'Strip HTML from descriptions',
    'find_replace': 'Find and replace',
    'regex_replace': 'Regex find and replace',
    'copy_field': 'Copy metadata field',
    'online_lookup': 'Online metadata lookup (apply policies)',
    'fetch_missing_cover': 'Retrieve missing cover',
    'preview_filename': 'Generate filename preview',
    'validate_epub': 'Validate EPUB structure',
}


def validate_workflow_steps(steps):
    if not isinstance(steps, list):
        raise ValueError('Workflow must be a list of step objects')
    out = []
    for s in steps:
        if not isinstance(s, dict) or s.get('op') not in WORKFLOW_OPS:
            raise ValueError(f'Invalid workflow operation: {s}')
        out.append({
            'op': s['op'],
            'enabled': bool(s.get('enabled', True)),
            'params': dict(s.get('params') or {}),
        })
    return out


def run_workflow(books, steps, catalog=None, provider=None, settings=None, cancel_event=None, progress_cb=None):
    """Execute enabled workflow steps against books in memory (never saves files to disk).

    Returns {'changes': [(book, notes_list)], 'filename_previews': {book: str}, 'validations': {book: dict}}.
    """
    import renamer
    from providers import (CoverError, LookupCancelled, ProviderError, download_cover, extract_isbns,
                           plan_metadata_updates)
    valid_steps = [s for s in validate_workflow_steps(steps) if s['enabled']]
    stgs = settings or DEFAULTS
    changes, previews, validations = [], {}, {}
    total = max(1, len(books))
    for idx, b in enumerate(books):
        if cancel_event is not None and cancel_event.is_set():
            break
        notes = []
        caps = getattr(b, 'capabilities', None)
        writable = caps.writable_fields if caps is not None else set(KEYS)
        fmt_lbl = getattr(b, 'format_label', 'EPUB')
        for st in valid_steps:
            if cancel_event is not None and cancel_event.is_set():
                break
            op, p = st['op'], st['params']
            if op == 'cleanup':
                keep = p.get('keep') or stgs.get('keep') or {}
                cleared = clear_unchecked(b, keep)
                if cleared:
                    notes.append(f'Cleaned: {", ".join(cleared)}')
            elif op == 'gen_author_sort':
                if 'author_sort' not in writable:
                    notes.append(f'Author sort unsupported for {fmt_lbl} (skipped)')
                    continue
                fmt = p.get('format') or FORMATS[0]
                val, flagged = generate_sort(b.fields['authors'], fmt)
                if flagged:
                    notes.append('Author sort ambiguous: ' + '; '.join(flagged))
                elif val and val != b.fields['author_sort']:
                    b.fields['author_sort'] = val
                    notes.append(f'Author sort -> {val}')
            elif op == 'gen_title_sort':
                if 'title_sort' not in writable:
                    notes.append(f'Title sort unsupported for {fmt_lbl} (skipped)')
                    continue
                val = generate_title_sort(b.fields['title'], b.fields['language'], stgs.get('title_sort_articles'))
                if val and val != b.fields['title_sort']:
                    b.fields['title_sort'] = val
                    notes.append(f'Title sort -> {val}')
            elif op == 'norm_language':
                if 'language' not in writable:
                    notes.append(f'Language unsupported for {fmt_lbl} (skipped)')
                    continue
                nl = normalize_language(b.fields['language'])
                if nl and nl != b.fields['language']:
                    b.fields['language'] = nl
                    notes.append(f'Language -> {nl}')
            elif op == 'norm_genres' and catalog is not None:
                new_tags = []
                for t in b.fields['tags']:
                    c = catalog.resolve(t) or t
                    if c.casefold() not in {x.casefold() for x in new_tags}:
                        new_tags.append(c)
                if new_tags != b.fields['tags']:
                    b.fields['tags'] = new_tags
                    notes.append('Genres normalized')
            elif op == 'dedupe_subjects':
                nt = dedupe(b.fields['tags'])
                if nt != b.fields['tags']:
                    b.fields['tags'] = nt
                    notes.append('Duplicate subjects removed')
            elif op == 'strip_html':
                cl = strip_html(b.fields['description'])
                if cl != b.fields['description']:
                    b.fields['description'] = cl
                    notes.append('Stripped HTML from description')
            elif op in ('find_replace', 'regex_replace'):
                fld = p.get('field', 'title')
                if fld not in writable:
                    notes.append(f'{LABELS.get(fld, fld)} unsupported for {fmt_lbl} (skipped)')
                    continue
                rule = {'field': fld, 'op': 'replace' if op == 'find_replace' else 'regex',
                        'a': p.get('find', ''), 'b': p.get('replace', '')}
                apply_rule(b.fields, rule, notes)
            elif op == 'copy_field':
                tgt = p.get('target', 'title_sort')
                if tgt not in writable:
                    notes.append(f'{LABELS.get(tgt, tgt)} unsupported for {fmt_lbl} (skipped)')
                    continue
                rule = {'field': tgt, 'op': 'copy', 'a': p.get('source', 'title'), 'b': ''}
                apply_rule(b.fields, rule, notes)
            elif op == 'online_lookup' and provider is not None and catalog is not None:
                try:
                    res = provider.lookup(b.fields['title'], b.fields['authors'], extract_isbns(b.fields, b.info),
                                          cancel_event=cancel_event, catalog=catalog,
                                          strategy=stgs.get('lookup_strategy', 'preferred_fallback'))
                    if res.status == 'ok' and res.record:
                        opts = dict(stgs, auto_apply_metadata=True, require_manual_approval=False)
                        plan = plan_metadata_updates(b.fields, res.record, catalog,
                                                     policies=stgs.get('metadata_policies'), options=opts)
                        applied, skipped_f = [], []
                        for k, v in plan['auto'].items():
                            if k in writable:
                                b.fields[k] = v
                                applied.append(k)
                            else:
                                skipped_f.append(k)
                        if applied:
                            notes.append(f'Online ({res.source}): updated {", ".join(applied)}')
                        if skipped_f:
                            notes.append(f'Unsupported for {fmt_lbl}: {", ".join(skipped_f)} (skipped)')
                    elif res.status == 'ambiguous':
                        notes.append('Online lookup ambiguous (skipped)')
                except (ProviderError, LookupCancelled) as e:
                    if isinstance(e, LookupCancelled):
                        break
                    notes.append(f'Online error: {e}')
            elif op == 'fetch_missing_cover' and provider is not None:
                if caps is not None and not getattr(caps, 'supports_cover_replace', caps.supports_cover):
                    notes.append(f'Cover replacement unsupported for {fmt_lbl} (skipped)')
                    continue
                if not (b.cover_new or b.cover_path):
                    try:
                        covs = provider.discover_covers(b.fields['title'], b.fields['authors'],
                                                        extract_isbns(b.fields, b.info), cancel_event=cancel_event)
                        for c in covs:
                            if c.url:
                                raw, _, _, _, _, _ = download_cover(c.url, cache=provider.cache)
                                b.set_cover(raw)
                                notes.append(f'Cover fetched ({c.source})')
                                break
                    except (ProviderError, CoverError, LookupCancelled) as e:
                        if isinstance(e, LookupCancelled):
                            break
                        notes.append(f'Cover error: {e}')
            elif op == 'preview_filename':
                tpl = p.get('template') or stgs.get('filename_template', '{author} - {title}')
                try:
                    previews[b] = renamer.render_filename(b.fields, tpl,
                                                          author_sep=stgs.get('rename_author_sep', ' & '),
                                                          space_mode=stgs.get('rename_space_mode', 'keep'),
                                                          ext=(b.path.suffix.lower() or '.epub'))
                except ValueError as e:
                    notes.append(f'Filename error: {e}')
            elif op == 'validate_epub':
                from documents import validate_document
                validations[b] = validate_document(b.path)
                if not validations[b]['ok']:
                    notes.append(f'{fmt_lbl} validation failed: ' + '; '.join(validations[b]['errors'][:2]))
        changes.append((b, notes))
        if progress_cb:
            progress_cb(idx + 1, total)
    return {'changes': changes, 'filename_previews': previews, 'validations': validations}


# ---- Non-secret Settings Export & Import
EXPORT_VERSION = 1
_FORBIDDEN_EXPORT_KEYS = {'google_books_api_key', 'hardcover_api_token', 'pin', 'password',
                          'salt', 'nonce', 'ciphertext', 'credentials', 'derived_key'}
_EXPORT_SETTING_KEYS = (
    'metadata_policies', 'lookup_strategy', 'cover_policy', 'auto_fetch_metadata', 'auto_apply_metadata',
    'require_manual_approval', 'use_additional_providers', 'preserve_manual_edits', 'skip_ambiguous',
    'filename_template', 'auto_rename_on_save', 'rename_author_sep', 'rename_space_mode',
    'rename_collision_policy', 'cleanup_profiles', 'content_cleanup_profiles', 'workflows', 'presets', 'theme',
    'providers', 'enabled_providers', 'auto_select_parent_genres', 'genre_display_mode',
    'title_sort_articles', 'audit_criteria', 'keep',
)


def export_settings_bundle(settings, catalog):
    """Build a versioned JSON-serializable export dict containing zero credentials or secrets."""
    safe_settings = {k: copy.deepcopy(settings[k]) for k in _EXPORT_SETTING_KEYS if k in settings}
    return {
        'version': EXPORT_VERSION,
        'app': APP_NAME,
        'settings': safe_settings,
        'genres': catalog.to_dict(),
    }


def validate_import_bundle(bundle):
    if not isinstance(bundle, dict) or bundle.get('version') != EXPORT_VERSION:
        raise ValueError('Unsupported or invalid settings export file.')
    # Reject or strip any accidental secret keys
    def has_secret(obj):
        if isinstance(obj, dict):
            return any(k in _FORBIDDEN_EXPORT_KEYS or has_secret(v) for k, v in obj.items())
        return False
    if has_secret(bundle):
        raise ValueError('Import file contains forbidden credential keys and was rejected.')
    s = bundle.get('settings', {})
    g = bundle.get('genres', {})
    if not isinstance(s, dict) or not isinstance(g, dict):
        raise ValueError('Malformed settings/genres sections in import file.')
    return {'settings': {k: v for k, v in s.items() if k in _EXPORT_SETTING_KEYS}, 'genres': g}


def apply_import_bundle(bundle, settings, catalog, mode='merge'):
    """Apply a validated import bundle (mode='merge' or 'replace') safely without touching credentials."""
    clean = validate_import_bundle(bundle)
    # Snapshot for rollback on error
    old_settings = copy.deepcopy(settings)
    old_cat = catalog.to_dict()
    try:
        for k, v in clean['settings'].items():
            if mode == 'merge' and isinstance(settings.get(k), dict) and isinstance(v, dict):
                settings[k].update(copy.deepcopy(v))
            else:
                settings[k] = copy.deepcopy(v)
        g = clean['genres']
        if g:
            if mode == 'replace':
                if isinstance(g.get('genres'), list):
                    catalog.genres = list(g['genres'])
                if isinstance(g.get('aliases'), dict):
                    catalog.aliases = dict(g['aliases'])
                if isinstance(g.get('ignored'), list):
                    catalog.ignored = list(g['ignored'])
                if isinstance(g.get('category_maps'), dict):
                    catalog.category_maps = copy.deepcopy(g['category_maps'])
                if isinstance(g.get('parents'), dict):
                    catalog.parents = copy.deepcopy(g['parents'])
                if isinstance(g.get('favorites'), list):
                    catalog.favorites = list(g['favorites'])
            else:
                for x in g.get('genres', []):
                    if x and not catalog.resolve(x):
                        catalog.genres.append(x)
                for k, v in (g.get('aliases') or {}).items():
                    catalog.aliases.setdefault(k, v)
                for x in g.get('ignored', []):
                    if x and not catalog.is_ignored(x):
                        catalog.ignored.append(x)
                for k, v in (g.get('category_maps') or {}).items():
                    catalog.category_maps.setdefault(k, v)
                for k, v in (g.get('parents') or {}).items():
                    catalog.parents.setdefault(k, v)
                for x in g.get('favorites', []):
                    if x and not catalog.is_favorite(x):
                        catalog.favorites.append(x)
            catalog.save()
    except Exception:
        settings.clear()
        settings.update(old_settings)
        catalog.genres = old_cat['genres']
        catalog.aliases = old_cat['aliases']
        catalog.ignored = old_cat['ignored']
        catalog.category_maps = old_cat['category_maps']
        catalog.parents = old_cat['parents']
        catalog.favorites = old_cat['favorites']
        raise

