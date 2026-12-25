"""Safe cross-platform EPUB filename templates, preview, atomic no-replace renaming, and Unicode byte limits."""
import ctypes, errno, os, re, sys, unicodedata, uuid
from dataclasses import dataclass
from pathlib import Path

from epub_metadata import EpubError, ExternalChange, list_backups
import persistence as tx
import documents

TEMPLATE_PRESETS = [
    '{author} - {title}',
    '{author_sort} - {title}',
    '{title} - {author}',
    '{title} ({year})',
    '{series} - {series_index} - {title}',
    '{author} - {title} ({year})',
]
PLACEHOLDERS = ('author', 'author_sort', 'title', 'title_sort', 'series', 'series_index', 'year', 'publisher', 'language', 'isbn')
SPACE_MODES = ('keep', 'underscore', 'hyphen')
COLLISION_POLICIES = ('skip', 'disambiguate', 'ask')
_ILLEGAL_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = {'CON', 'PRN', 'AUX', 'NUL'} | {f'COM{i}' for i in range(1, 10)} | {f'LPT{i}' for i in range(1, 10)}
MAX_STEM = 180          # conservative char cap
MAX_STEM_BYTES = 180    # conservative UTF-8 byte cap (reserves room for .epub + collision suffix)
_RESERVED_SUFFIX_BYTES = 20  # .epub (5) + ' (999)' (6) + margin

_DIR_CI_CACHE = {}
_LIBC = None


@dataclass
class RenamePlan:
    book: object
    old_path: Path
    new_path: Path
    status: str  # 'rename', 'unchanged', 'collision', 'invalid'
    reason: str = ''


def _fs_name_max_bytes(directory=None):
    """Query filesystem component byte limit where available, with conservative 255-byte fallback."""
    if directory is not None and hasattr(os, 'pathconf'):
        try:
            limit = int(os.pathconf(str(directory), 'PC_NAME_MAX'))
            if 64 <= limit <= 4096:
                return limit
        except (OSError, ValueError):
            pass
    return 255


def _truncate_utf8_safe(s, max_bytes):
    """Truncate a Unicode string so its UTF-8 encoding fits within max_bytes without splitting characters or combining marks."""
    if len(s.encode('utf-8')) <= max_bytes:
        return s
    out = []
    used = 0
    for ch in s:
        b = len(ch.encode('utf-8'))
        if used + b > max_bytes:
            break
        out.append(ch)
        used += b
    # Avoid leaving dangling combining marks at the end
    while out and unicodedata.combining(out[-1]):
        out.pop()
    return ''.join(out)


def sanitize_filename(stem, space_mode='keep', max_bytes=None, directory=None):
    """Sanitize a filename stem for Windows, macOS, and Linux, respecting UTF-8 byte limits."""
    s = unicodedata.normalize('NFC', str(stem or '').strip())
    s = _ILLEGAL_RE.sub('_', s)
    s = re.sub(r'\s+', ' ', s)
    # Remove empty brackets and doubled/dangling separators left by empty optional placeholders
    s = re.sub(r'\(\s*\)|\[\s*\]', '', s)
    s = re.sub(r'(?:\s*-\s*){2,}', ' - ', s)
    s = re.sub(r'\s+', ' ', s).strip(' .-_')
    if not s:
        return ''
    if space_mode == 'underscore':
        s = re.sub(r'\s+', '_', s)
        s = re.sub(r'_+', '_', s).strip(' .-_')
    elif space_mode == 'hyphen':
        s = re.sub(r'\s+', '-', s)
        s = re.sub(r'-+', '-', s).strip(' .-_')
    if not s:
        return ''
    fs_cap = _fs_name_max_bytes(directory) - _RESERVED_SUFFIX_BYTES
    byte_cap = min(max_bytes or MAX_STEM_BYTES, max(32, fs_cap))
    if len(s) > MAX_STEM:
        s = s[:MAX_STEM]
        while s and unicodedata.combining(s[-1]):
            s = s[:-1]
    s = _truncate_utf8_safe(s, byte_cap).rstrip(' .-_')
    if not s:
        return ''
    if s.upper() in _RESERVED or s.split('.')[0].upper() in _RESERVED:
        s = '_' + s
        s = _truncate_utf8_safe(s, byte_cap).rstrip(' .-_')
    return s


def _template_values(fields, author_sep=' & '):
    m = re.search(r'\b(\d{4})\b', fields.get('date') or '')
    authors = fields.get('authors') or []
    joined_authors = (author_sep or ' & ').join(authors)
    return {
        'title': fields.get('title') or '',
        'title_sort': fields.get('title_sort') or fields.get('title') or '',
        'author': joined_authors,
        'author_sort': fields.get('author_sort') or joined_authors,
        'series': fields.get('series') or '',
        'series_index': fields.get('series_index') or '',
        'year': m.group(1) if m else '',
        'publisher': fields.get('publisher') or '',
        'language': fields.get('language') or '',
        'isbn': fields.get('isbn') or '',
    }


def render_filename(fields, template, author_sep=' & ', space_mode='keep', directory=None, ext='.epub'):
    """Render an ebook filename from metadata fields and a template string, preserving its extension."""
    tpl = (template or '').strip()
    if not tpl:
        raise ValueError('Filename template cannot be empty')
    ext_clean = (ext or '.epub').strip().lower()
    if not ext_clean.startswith('.'):
        ext_clean = '.' + ext_clean
    for suf in (ext_clean, '.fb2.zip', '.fb2.gz', '.fb2.bz2', '.fb2.xz', '.epub', '.pdf', '.fb2', '.fbz', '.cbz', '.cbt', '.cb7', '.cbr'):
        if tpl.lower().endswith(suf):
            tpl = tpl[:-len(suf)].strip()
            break
    vals = _template_values(fields, author_sep=author_sep)

    def sub(match):
        key = match.group(1)
        if key not in vals:
            raise ValueError(f'Unknown placeholder: {{{key}}}')
        return vals[key]

    raw = re.sub(r'\{([a-z_]+)\}', sub, tpl)
    if '{' in raw or '}' in raw:
        raise ValueError('Malformed placeholder braces in template')
    stem = sanitize_filename(raw, space_mode=space_mode, directory=directory)
    if not stem:
        return ''
    if stem.lower().endswith(ext_clean):
        stem = stem[:-len(ext_clean)].rstrip(' .-_')
    return (stem + ext_clean) if stem else ''


def is_case_insensitive_dir(directory):
    """Dynamically probe whether a specific directory's filesystem is case-insensitive."""
    d = Path(directory).resolve()
    key = str(d)
    if key in _DIR_CI_CACHE:
        return _DIR_CI_CACHE[key]
    result = None
    try:
        # Read-only probe first using an existing entry with alphabetic characters
        for entry in d.iterdir():
            name = entry.name
            flipped = name.swapcase()
            if flipped != name:
                other = d / flipped
                if os.path.lexists(other):
                    try:
                        if os.path.samefile(entry, other):
                            result = True
                            break
                        else:
                            result = False
                            break
                    except OSError:
                        pass
                else:
                    result = False
                    break
        if result is None:
            # Empty directory: probe via a disposable temp file
            probe_lo = d / f'.caseprobe-{uuid.uuid4().hex[:8]}.a'
            probe_hi = d / (probe_lo.name[:-2] + '.A')
            try:
                probe_lo.write_bytes(b'')
                result = os.path.lexists(probe_hi) and _is_same_file(probe_lo, probe_hi)
            finally:
                try:
                    probe_lo.unlink()
                except OSError:
                    pass
    except OSError:
        result = (sys.platform == 'win32')
    if len(_DIR_CI_CACHE) >= 256:
        _DIR_CI_CACHE.pop(next(iter(_DIR_CI_CACHE)), None)
    _DIR_CI_CACHE[key] = bool(result)
    return bool(result)


def _is_same_file(a, b):
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _norm_key(p, case_insensitive=None):
    """Filesystem-aware normalized path key (accounts for Unicode NFC and actual directory case sensitivity)."""
    parent = p.parent.resolve(strict=False)
    ci = is_case_insensitive_dir(parent) if case_insensitive is None else bool(case_insensitive)
    name = unicodedata.normalize('NFC', p.name)
    if ci:
        name = name.casefold()
    return (str(parent).casefold() if ci else str(parent), name)


def _atomic_rename_noreplace(src, dst):
    """Atomically rename src -> dst without ever overwriting an existing dst (including broken symlinks).

    - Windows: os.rename() (MoveFileW without MOVEFILE_REPLACE_EXISTING) fails atomically with FileExistsError.
    - Linux: tries libc renameat2(..., RENAME_NOREPLACE); falls back to POSIX os.link()+os.unlink().
    - Other POSIX (macOS/BSD): uses atomic os.link(src, dst) + os.unlink(src) (fails with FileExistsError if dst exists).
    - Never silently falls back to overwrite-capable os.rename() on POSIX.
    """
    src_p, dst_p = Path(src), Path(dst)
    if sys.platform == 'win32':
        if os.path.lexists(dst_p):
            raise FileExistsError(errno.EEXIST, 'Destination already exists', str(dst_p))
        os.rename(src_p, dst_p)
        return

    # Linux renameat2 with RENAME_NOREPLACE
    if sys.platform.startswith('linux'):
        global _LIBC
        try:
            if _LIBC is None:
                _LIBC = ctypes.CDLL(None, use_errno=True)
            fn = getattr(_LIBC, 'renameat2', None)
            if fn is not None:
                AT_FDCWD = -100
                RENAME_NOREPLACE = 1
                res = fn(ctypes.c_int(AT_FDCWD), ctypes.c_char_p(os.fsencode(src_p)),
                         ctypes.c_int(AT_FDCWD), ctypes.c_char_p(os.fsencode(dst_p)),
                         ctypes.c_uint(RENAME_NOREPLACE))
                if res == 0:
                    return
                err = ctypes.get_errno()
                if err == errno.EEXIST:
                    raise FileExistsError(err, os.strerror(err), str(dst_p))
                if err not in (errno.ENOSYS, errno.EINVAL, errno.EOPNOTSUPP):
                    raise OSError(err, os.strerror(err), str(src_p), None, str(dst_p))
        except (OSError, AttributeError):
            raise

    # POSIX atomic link + unlink (refuses existing files, dirs, symlinks, and broken symlinks)
    try:
        os.link(src_p, dst_p)
    except FileExistsError:
        raise
    except OSError as e:
        if e.errno in (errno.EPERM, errno.EOPNOTSUPP, errno.ENOTSUP, errno.EXDEV):
            raise OSError(
                e.errno,
                'Filesystem does not support atomic no-replace rename; refusing unsafe overwrite-capable rename',
                str(src_p), None, str(dst_p),
            ) from e
        raise
    try:
        os.unlink(src_p)
    except OSError:
        # Clean up new link if original could not be unlinked
        try:
            os.unlink(dst_p)
        except OSError:
            pass
        raise


def preview_renames(books, template, collision_policy='skip', author_sep=' & ', space_mode='keep'):
    """Build a list of RenamePlan objects without touching the filesystem."""
    plans = []
    reserved = set()
    for b in books:
        old = b.path
        ci = is_case_insensitive_dir(old.parent)
        try:
            ext = documents.document_extension(old) or '.epub'
            fname = render_filename(b.fields, template, author_sep=author_sep, space_mode=space_mode,
                                    directory=old.parent, ext=ext)
        except ValueError as e:
            plans.append(RenamePlan(b, old, old, 'invalid', str(e)))
            continue
        if not fname:
            plans.append(RenamePlan(b, old, old, 'invalid', 'Rendered filename is empty'))
            continue
        target = old.with_name(fname)
        if target.name == old.name and target.parent == old.parent:
            reserved.add(_norm_key(target, ci))
            plans.append(RenamePlan(b, old, target, 'unchanged', 'Already matches template'))
            continue

        def is_taken(cand):
            ck = _norm_key(cand, ci)
            if ck in reserved:
                return True
            if os.path.lexists(cand):
                # Allow case-only rename of the exact same file on case-insensitive FS
                if ci and _is_same_file(old, cand):
                    return False
                return True
            return False

        if is_taken(target):
            if collision_policy == 'disambiguate':
                ext = documents.document_extension(target) or target.suffix
                stem = target.name[:-len(ext)] if ext and target.name.lower().endswith(ext) else target.stem
                n = 2
                while True:
                    cand = target.with_name(f'{stem} ({n}){ext}')
                    if not is_taken(cand):
                        target = cand
                        break
                    n += 1
                reserved.add(_norm_key(target, ci))
                plans.append(RenamePlan(b, old, target, 'rename', f'Disambiguated ({target.name})'))
            else:
                plans.append(RenamePlan(b, old, target, 'collision', f'Target already exists: {target.name}'))
        else:
            reserved.add(_norm_key(target, ci))
            plans.append(RenamePlan(b, old, target, 'rename', ''))
    return plans


def execute_renames(plans, ask_callback=None):
    """Execute rename plans atomically without overwriting unrelated existing files or broken symlinks.

    ask_callback(old_path, target_path) -> 'disambiguate' | 'skip'.
    Returns (renamed, skipped, failed) lists of (plan, message).
    """
    renamed, skipped, failed = [], [], []
    for pl in plans:
        if pl.status == 'collision' and ask_callback is not None:
            choice = ask_callback(pl.old_path, pl.new_path)
            if choice == 'disambiguate':
                ext = documents.document_extension(pl.new_path) or pl.new_path.suffix
                stem = pl.new_path.name[:-len(ext)] if ext and pl.new_path.name.lower().endswith(ext) else pl.new_path.stem
                n = 2
                cand = pl.new_path.with_name(f'{stem} ({n}){ext}')
                while os.path.lexists(cand):
                    n += 1
                    cand = pl.new_path.with_name(f'{stem} ({n}){ext}')
                pl = RenamePlan(pl.book, pl.old_path, cand, 'rename', f'Disambiguated ({cand.name})')
            else:
                skipped.append((pl, pl.reason))
                continue
        elif pl.status != 'rename':
            if pl.status in ('collision', 'invalid'):
                skipped.append((pl, pl.reason))
            continue

        b = pl.book
        old, new = pl.old_path, pl.new_path
        if not os.path.lexists(old):
            failed.append((pl, f'Source file no longer exists: {old.name}'))
            continue
        try:
            if old.resolve() != b.path or old.parent.resolve() != new.parent.resolve():
                raise ExternalChange('Rename plan no longer matches the document')
            ci = is_case_insensitive_dir(old.parent)
            is_case_only = ci and old.name != new.name and _is_same_file(old, new)
            with tx.directory_lock(old.parent):
                b._check_unchanged()
                if not is_case_only and os.path.lexists(new):
                    raise FileExistsError(new)
                # Retain original recovery copies. Publish verified aliases as
                # independent files before switching the live document name.
                if not is_case_only:
                    if list_backups(new):
                        raise EpubError('Target already has a backup history')
                    for item in reversed(list_backups(old)):
                        kind = '.pre-restore.bak' if item['name'][len(old.name):].startswith('.pre-restore.') else '.bak'
                        tx.publish_backup(tx.Snapshot.read(item['path']), new, kind)
                b._check_unchanged()
                if is_case_only:
                    mid = old.with_name(f'.rename-{uuid.uuid4().hex[:8]}.tmp')
                    _atomic_rename_noreplace(old, mid)
                    try:
                        _atomic_rename_noreplace(mid, new)
                    except OSError:
                        try:
                            _atomic_rename_noreplace(mid, old)
                        except OSError:
                            pass
                        raise
                else:
                    _atomic_rename_noreplace(old, new)
                b.path = new.resolve()
                renamed.append((pl, f'{old.name} -> {new.name}'))
                try:
                    b.snapshot = tx.Snapshot.read(b.path)
                    st = b.path.stat()
                    b.sig = (st.st_mtime_ns, st.st_size)
                except (OSError, EpubError):
                    b.needs_reload = True
                    renamed[-1] = (pl, f'Renamed to {new.name}. Reload required.')
        except ExternalChange as e:
            skipped.append((pl, str(e)))
        except FileExistsError:
            skipped.append((pl, f'Target already exists (collision during rename): {new.name}'))
        except (OSError, EpubError) as e:
            failed.append((pl, str(e)))
    return renamed, skipped, failed


def rename_after_save(book, settings, ask_callback=None):
    """Optionally rename a book after a successful save using configured template settings.

    Returns ('renamed' | 'unchanged' | 'skipped' | 'failed', message).
    Never rolls back or corrupts the saved EPUB if renaming fails.
    """
    tpl = settings.get('filename_template', '{author} - {title}')
    pol = settings.get('rename_collision_policy', 'skip')
    sep = settings.get('rename_author_sep', ' & ')
    sp = settings.get('rename_space_mode', 'keep')
    plans = preview_renames([book], tpl, collision_policy=('skip' if pol == 'ask' else pol),
                            author_sep=sep, space_mode=sp)
    pl = plans[0]
    if pl.status == 'unchanged':
        return 'unchanged', ''
    ren, skip, fail = execute_renames(plans, ask_callback=(ask_callback if pol == 'ask' else None))
    if ren:
        return 'renamed', ren[0][1]
    if fail:
        return 'failed', fail[0][1]
    return 'skipped', (skip[0][1] if skip else pl.reason)
