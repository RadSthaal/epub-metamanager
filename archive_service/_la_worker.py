"""Isolated subprocess worker for optional native libarchive reading via ctypes.

Running libarchive in a dedicated child process prevents a native crash inside an
untrusted RAR/7z decoder from taking down the main GUI process and guarantees hard
cancellation via process termination.

Invoked via:
  - Source mode:  python -m archive_service._la_worker <cmd> ...
  - Frozen mode:  EPUB MetaManager --archive-worker <cmd> ...
"""

from __future__ import annotations

import ctypes
import ctypes.util
import json
import locale
import os
import stat
import struct
import sys
from pathlib import Path
from typing import Any

# libarchive constants
_ARCHIVE_OK = 0
_ARCHIVE_EOF = 1
_ARCHIVE_WARN = -20
_ARCHIVE_FAILED = -25
_ARCHIVE_FATAL = -30
_ARCHIVE_READ_FORMAT_CAPS_ENCRYPT_DATA = 1 << 0
_ARCHIVE_READ_FORMAT_CAPS_ENCRYPT_METADATA = 1 << 1


def _candidate_library_names() -> list[str]:
    names: list[str] = []
    env_lib = os.environ.get('LIBARCHIVE', '').strip()
    if env_lib:
        names.append(env_lib)
    if sys.platform.startswith('linux'):
        names.extend(['libarchive.so.13', 'libarchive.so'])
        found = ctypes.util.find_library('archive')
        if found:
            names.append(found)
    elif sys.platform == 'darwin':
        names.extend([
            '/opt/homebrew/opt/libarchive/lib/libarchive.dylib',
            '/usr/local/opt/libarchive/lib/libarchive.dylib',
            'libarchive.dylib',
        ])
        found = ctypes.util.find_library('archive')
        if found:
            names.append(found)
    elif sys.platform == 'win32':
        for candidate in ('archive', 'libarchive', 'libarchive-13'):
            found = ctypes.util.find_library(candidate)
            if found:
                names.append(found)
        names.extend(['archive.dll', 'libarchive.dll', 'libarchive-13.dll'])
    else:
        found = ctypes.util.find_library('archive')
        if found:
            names.append(found)
    # Deduplicate while preserving order
    out: list[str] = []
    seen: set[str] = set()
    for n in names:
        if n and n not in seen:
            seen.add(n)
            out.append(n)
    return out


def _load_libarchive():
    last_err = ''
    for name in _candidate_library_names():
        try:
            lib = ctypes.CDLL(name)
            if hasattr(lib, 'archive_read_new') and hasattr(lib, 'archive_version_string'):
                _bind(lib)
                return lib, name
        except OSError as exc:
            last_err = str(exc)
    raise RuntimeError(f'libarchive shared library not available ({last_err or "not found"})')


def _bind(lib) -> None:
    c_vp = ctypes.c_void_p
    c_cp = ctypes.c_char_p
    c_int = ctypes.c_int
    c_int64 = ctypes.c_int64
    c_size = ctypes.c_size_t

    lib.archive_version_string.restype = c_cp
    lib.archive_version_string.argtypes = []
    lib.archive_read_new.restype = c_vp
    lib.archive_read_new.argtypes = []
    lib.archive_read_free.restype = c_int
    lib.archive_read_free.argtypes = [c_vp]
    lib.archive_read_support_format_7zip.restype = c_int
    lib.archive_read_support_format_7zip.argtypes = [c_vp]
    lib.archive_read_support_format_rar.restype = c_int
    lib.archive_read_support_format_rar.argtypes = [c_vp]
    if hasattr(lib, 'archive_read_support_format_rar5'):
        lib.archive_read_support_format_rar5.restype = c_int
        lib.archive_read_support_format_rar5.argtypes = [c_vp]
    lib.archive_read_support_filter_all.restype = c_int
    lib.archive_read_support_filter_all.argtypes = [c_vp]
    lib.archive_read_open_filename_w.restype = c_int if hasattr(lib, 'archive_read_open_filename_w') else c_int
    if hasattr(lib, 'archive_read_open_filename_w'):
        lib.archive_read_open_filename_w.argtypes = [c_vp, ctypes.c_wchar_p, c_size]
    lib.archive_read_open_filename.restype = c_int
    lib.archive_read_open_filename.argtypes = [c_vp, c_cp, c_size]
    lib.archive_read_next_header.restype = c_int
    lib.archive_read_next_header.argtypes = [c_vp, ctypes.POINTER(c_vp)]
    lib.archive_read_data.restype = ctypes.c_ssize_t
    lib.archive_read_data.argtypes = [c_vp, c_vp, c_size]
    lib.archive_read_data_skip.restype = c_int
    lib.archive_read_data_skip.argtypes = [c_vp]
    lib.archive_error_string.restype = c_cp
    lib.archive_error_string.argtypes = [c_vp]
    lib.archive_format_name.restype = c_cp
    lib.archive_format_name.argtypes = [c_vp]

    if hasattr(lib, 'archive_entry_pathname_w'):
        lib.archive_entry_pathname_w.restype = ctypes.c_wchar_p
        lib.archive_entry_pathname_w.argtypes = [c_vp]
    lib.archive_entry_pathname_utf8.restype = c_cp
    lib.archive_entry_pathname_utf8.argtypes = [c_vp]
    lib.archive_entry_pathname.restype = c_cp
    lib.archive_entry_pathname.argtypes = [c_vp]
    lib.archive_entry_filetype.restype = ctypes.c_uint
    lib.archive_entry_filetype.argtypes = [c_vp]
    lib.archive_entry_size.restype = c_int64
    lib.archive_entry_size.argtypes = [c_vp]
    lib.archive_entry_size_is_set.restype = c_int
    lib.archive_entry_size_is_set.argtypes = [c_vp]
    lib.archive_entry_mtime.restype = c_int64
    lib.archive_entry_mtime.argtypes = [c_vp]
    if hasattr(lib, 'archive_entry_is_encrypted'):
        lib.archive_entry_is_encrypted.restype = c_int
        lib.archive_entry_is_encrypted.argtypes = [c_vp]
    if hasattr(lib, 'archive_entry_hardlink_w'):
        lib.archive_entry_hardlink_w.restype = ctypes.c_wchar_p
        lib.archive_entry_hardlink_w.argtypes = [c_vp]
    if hasattr(lib, 'archive_entry_hardlink_utf8'):
        lib.archive_entry_hardlink_utf8.restype = c_cp
        lib.archive_entry_hardlink_utf8.argtypes = [c_vp]
    if hasattr(lib, 'archive_entry_hardlink'):
        lib.archive_entry_hardlink.restype = c_cp
        lib.archive_entry_hardlink.argtypes = [c_vp]
    if hasattr(lib, 'archive_entry_symlink_w'):
        lib.archive_entry_symlink_w.restype = ctypes.c_wchar_p
        lib.archive_entry_symlink_w.argtypes = [c_vp]
    if hasattr(lib, 'archive_entry_symlink_utf8'):
        lib.archive_entry_symlink_utf8.restype = c_cp
        lib.archive_entry_symlink_utf8.argtypes = [c_vp]
    if hasattr(lib, 'archive_entry_symlink'):
        lib.archive_entry_symlink.restype = c_cp
        lib.archive_entry_symlink.argtypes = [c_vp]


def _err_text(lib, arc) -> str:
    raw = lib.archive_error_string(arc)
    if not raw:
        return 'unknown libarchive error'
    return raw.decode('utf-8', errors='replace')


def _entry_name(lib, entry) -> str:
    # On Windows and macOS, prefer libarchive's wide-character pathname API to avoid
    # lossy ANSI codepage transcoding (Windows) and UTF-8-MAC NFD decomposition (macOS).
    if sys.platform in ('win32', 'darwin') and hasattr(lib, 'archive_entry_pathname_w'):
        wname = lib.archive_entry_pathname_w(entry)
        if wname:
            return wname
    raw = lib.archive_entry_pathname_utf8(entry)
    if not raw:
        raw = lib.archive_entry_pathname(entry)
    if not raw:
        return ''
    return raw.decode('utf-8', errors='surrogateescape')


def _entry_kind(lib, entry) -> str:
    if hasattr(lib, 'archive_entry_hardlink_w') and lib.archive_entry_hardlink_w(entry):
        return 'hardlink'
    if hasattr(lib, 'archive_entry_hardlink_utf8') and lib.archive_entry_hardlink_utf8(entry):
        return 'hardlink'
    if hasattr(lib, 'archive_entry_hardlink') and lib.archive_entry_hardlink(entry):
        return 'hardlink'
    if hasattr(lib, 'archive_entry_symlink_w') and lib.archive_entry_symlink_w(entry):
        return 'symlink'
    if hasattr(lib, 'archive_entry_symlink_utf8') and lib.archive_entry_symlink_utf8(entry):
        return 'symlink'
    if hasattr(lib, 'archive_entry_symlink') and lib.archive_entry_symlink(entry):
        return 'symlink'
    mode = int(lib.archive_entry_filetype(entry))
    if stat.S_ISREG(mode) or mode == 0:
        return 'file'
    if stat.S_ISDIR(mode):
        return 'dir'
    if stat.S_ISLNK(mode):
        return 'symlink'
    if stat.S_ISFIFO(mode):
        return 'fifo'
    if stat.S_ISCHR(mode):
        return 'char'
    if stat.S_ISBLK(mode):
        return 'block'
    if stat.S_ISSOCK(mode):
        return 'socket'
    return f'special:{oct(mode)}'


def _open_read(lib, path: str):
    arc = lib.archive_read_new()
    if not arc:
        raise RuntimeError('archive_read_new() failed')
    lib.archive_read_support_format_7zip(arc)
    lib.archive_read_support_format_rar(arc)
    if hasattr(lib, 'archive_read_support_format_rar5'):
        lib.archive_read_support_format_rar5(arc)
    lib.archive_read_support_filter_all(arc)
    if sys.platform == 'win32' and hasattr(lib, 'archive_read_open_filename_w'):
        rc = lib.archive_read_open_filename_w(arc, str(Path(path)), 65536)
    else:
        rc = lib.archive_read_open_filename(arc, os.fsencode(path), 65536)
    if rc != _ARCHIVE_OK:
        msg = _err_text(lib, arc)
        lib.archive_read_free(arc)
        raise RuntimeError(f'open failed: {msg}')
    return arc


def _cmd_probe() -> int:
    lib, loaded = _load_libarchive()
    ver = (lib.archive_version_string() or b'').decode('utf-8', errors='replace')
    has_rar5 = hasattr(lib, 'archive_read_support_format_rar5')
    payload = {
        'ok': True,
        'library': loaded,
        'version': ver,
        'rar5_api': bool(has_rar5),
    }
    sys.stdout.buffer.write(json.dumps(payload, ensure_ascii=False).encode('utf-8'))
    sys.stdout.buffer.flush()
    return 0


def _cmd_list(path: str, max_entries: int) -> int:
    lib, _ = _load_libarchive()
    arc = _open_read(lib, path)
    entries: list[dict[str, Any]] = []
    warnings: list[str] = []
    fmt_name = ''
    try:
        entry = ctypes.c_void_p()
        while True:
            rc = lib.archive_read_next_header(arc, ctypes.byref(entry))
            if rc == _ARCHIVE_EOF:
                break
            if rc == _ARCHIVE_WARN:
                warnings.append(_err_text(lib, arc))
            elif rc in (_ARCHIVE_FAILED, _ARCHIVE_FATAL):
                raise RuntimeError(_err_text(lib, arc))
            if len(entries) >= max_entries:
                raise RuntimeError(f'LIMIT: archive exceeds max entries ({max_entries})')
            if not fmt_name:
                fn_raw = lib.archive_format_name(arc)
                if fn_raw:
                    fmt_name = fn_raw.decode('utf-8', errors='replace')
            name = _entry_name(lib, entry)
            kind = _entry_kind(lib, entry)
            size = int(lib.archive_entry_size(entry)) if lib.archive_entry_size_is_set(entry) else -1
            mtime = int(lib.archive_entry_mtime(entry))
            encrypted = bool(
                hasattr(lib, 'archive_entry_is_encrypted') and lib.archive_entry_is_encrypted(entry)
            )
            entries.append({
                'name': name,
                'type': kind,
                'size': size,
                'mtime': mtime,
                'encrypted': encrypted,
            })
            src = lib.archive_read_data_skip(arc)
            if src in (_ARCHIVE_FAILED, _ARCHIVE_FATAL):
                raise RuntimeError(_err_text(lib, arc))
    finally:
        lib.archive_read_free(arc)
    sys.stdout.buffer.write(json.dumps({
        'ok': True,
        'format': fmt_name,
        'entries': entries,
        'warnings': warnings,
    }, ensure_ascii=False).encode('utf-8'))
    sys.stdout.buffer.flush()
    return 0


def _write_frame(out, tag: bytes, meta: dict[str, Any], payload: bytes = b'') -> None:
    meta_b = json.dumps(meta, ensure_ascii=False).encode('utf-8')
    out.write(tag)
    out.write(struct.pack('<IQ', len(meta_b), len(payload)))
    out.write(meta_b)
    if payload:
        out.write(payload)


def _cmd_stream(path: str, max_entry: int, max_total: int, wanted_json: str = '') -> int:
    """Stream selected or all regular entries using length-prefixed framing to stdout."""
    wanted: set[str] | None = None
    if wanted_json:
        items = json.loads(wanted_json)
        if items is not None:
            wanted = set(items)
    lib, _ = _load_libarchive()
    arc = _open_read(lib, path)
    out = sys.stdout.buffer
    buf = ctypes.create_string_buffer(65536)
    total = 0
    found = 0
    try:
        entry = ctypes.c_void_p()
        while True:
            rc = lib.archive_read_next_header(arc, ctypes.byref(entry))
            if rc == _ARCHIVE_EOF:
                break
            if rc in (_ARCHIVE_FAILED, _ARCHIVE_FATAL):
                raise RuntimeError(_err_text(lib, arc))
            name = _entry_name(lib, entry)
            kind = _entry_kind(lib, entry)
            encrypted = bool(
                hasattr(lib, 'archive_entry_is_encrypted') and lib.archive_entry_is_encrypted(entry)
            )
            if encrypted:
                raise RuntimeError(f'ENCRYPTED: entry is encrypted: {name}')
            if kind != 'file':
                if kind == 'dir':
                    _write_frame(out, b'DIR ', {'name': name, 'type': 'dir'})
                    lib.archive_read_data_skip(arc)
                    continue
                raise RuntimeError(f'SECURITY: unsupported entry type {kind}: {name}')
            if wanted is not None and name not in wanted:
                # Drain skipped regular entries while counting streamed bytes against max_total
                # so solid archives cannot bypass cumulative decompression budgets.
                skipped_entry_bytes = 0
                while True:
                    n = lib.archive_read_data(arc, buf, 65536)
                    if n == 0:
                        break
                    if n < 0:
                        raise RuntimeError(_err_text(lib, arc))
                    skipped_entry_bytes += n
                    total += n
                    if skipped_entry_bytes > max_entry:
                        raise RuntimeError(f'LIMIT: entry exceeds max_entry_bytes: {name}')
                    if total > max_total:
                        raise RuntimeError('LIMIT: archive exceeds max_total_uncompressed')
                continue
            chunks: list[bytes] = []
            entry_bytes = 0
            while True:
                n = lib.archive_read_data(arc, buf, 65536)
                if n == 0:
                    break
                if n < 0:
                    raise RuntimeError(_err_text(lib, arc))
                entry_bytes += n
                total += n
                if entry_bytes > max_entry:
                    raise RuntimeError(f'LIMIT: entry exceeds max_entry_bytes: {name}')
                if total > max_total:
                    raise RuntimeError('LIMIT: archive exceeds max_total_uncompressed')
                chunks.append(buf.raw[:n])
            data = b''.join(chunks)
            mtime = int(lib.archive_entry_mtime(entry))
            _write_frame(out, b'FILE', {'name': name, 'type': 'file', 'size': entry_bytes, 'mtime': mtime}, data)
            found += 1
            if wanted is not None and found >= len(wanted):
                break
        _write_frame(out, b'END ', {'ok': True})
        out.flush()
    finally:
        lib.archive_read_free(arc)
    return 0


def _configure_utf8_locale() -> None:
    """Activate a UTF-8 C locale so libarchive preserves non-ASCII entry pathnames."""
    for candidate in ('', 'C.UTF-8', 'en_US.UTF-8'):
        try:
            locale.setlocale(locale.LC_CTYPE, candidate)
            return
        except locale.Error:
            continue


def main(argv: list[str] | None = None) -> int:
    _configure_utf8_locale()
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        if not args or args[0] == 'probe':
            return _cmd_probe()
        if args[0] == 'list' and len(args) >= 3:
            return _cmd_list(args[1], int(args[2]))
        if args[0] == 'stream' and len(args) >= 4:
            wanted = args[4] if len(args) >= 5 else ''
            return _cmd_stream(args[1], int(args[2]), int(args[3]), wanted)
        sys.stderr.buffer.write(f'Invalid archive worker arguments: {args!r}\n'.encode('utf-8', errors='replace'))
        sys.stderr.buffer.flush()
        return 2
    except Exception as exc:
        sys.stderr.buffer.write(f'{exc}\n'.encode('utf-8', errors='replace'))
        sys.stderr.buffer.flush()
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
