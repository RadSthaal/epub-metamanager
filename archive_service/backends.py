"""Archive backend implementations (stdlib ZIP, stdlib TAR, optional isolated libarchive/bsdtar)."""

from __future__ import annotations

from dataclasses import replace
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import threading
import time
import zipfile
from pathlib import Path
from typing import Callable, Iterator

import persistence as tx

from .model import (
    ArchiveCapabilities,
    ArchiveDiagnostic,
    ArchiveEntry,
    ArchiveHandle,
    DEFAULT_CACHE,
    RevisionBoundedCache,
)
from .policy import (
    ArchiveBackendUnavailableError,
    ArchiveCancelledError,
    ArchiveEncryptedError,
    ArchiveError,
    ArchiveLimitError,
    ArchiveLimits,
    ArchiveSecurityError,
    ArchiveUnsupportedError,
    DEFAULT_LIMITS,
    check_cancel,
    check_name_collision,
    detect_container_signature,
    detect_rar_flags,
    hash_stream_bounded,
    read_stream_bounded,
    validate_entry_path,
)


# ---------------------------------------------------------------------------
# Stdlib ZIP Backend (CBZ / ZIP)
# ---------------------------------------------------------------------------

_SUPPORTED_ZIP_COMPRESS_TYPES = frozenset({
    zipfile.ZIP_STORED,
    zipfile.ZIP_DEFLATED,
    zipfile.ZIP_BZIP2,
    zipfile.ZIP_LZMA,
})


def _check_zip_multivolume(path: Path) -> None:
    """Reject split / multi-volume ZIP archives via EOCD and ZIP64 locator headers."""
    try:
        file_size = path.stat().st_size
        read_len = min(file_size, 65557 + 20)
        if read_len < 22:
            return
        with path.open('rb') as f:
            f.seek(file_size - read_len)
            tail = f.read(read_len)
    except OSError:
        return
    # Locate the End of Central Directory record matching the trailing comment length.
    pos = len(tail) - 22
    while pos >= 0:
        idx = tail.rfind(b'PK\x05\x06', 0, pos + 4)
        if idx < 0:
            break
        if idx + 22 <= len(tail):
            _sig, disk_num, cd_disk, disk_entries, total_entries, _cd_sz, _cd_off, comment_len = (
                struct.unpack_from('<4sHHHHIIH', tail, idx)
            )
            if idx + 22 + comment_len == len(tail):
                if disk_num != 0 or cd_disk != 0 or disk_entries != total_entries:
                    raise ArchiveUnsupportedError(
                        'Split or multi-volume ZIP archives are not supported.'
                    )
                if idx >= 20 and tail[idx - 20 : idx - 16] == b'PK\x06\x07':
                    _l_sig, l_cd_disk, _eocd64_off, total_disks = struct.unpack_from(
                        '<4sIQI', tail, idx - 20
                    )
                    if l_cd_disk != 0 or total_disks > 1:
                        raise ArchiveUnsupportedError(
                            'Split or multi-volume ZIP64 archives are not supported.'
                        )
                return
        pos = idx - 1


class ZipArchiveHandle(ArchiveHandle):
    """Read-only random-access ZIP handle enforcing shared archive security policies."""

    def __init__(
        self,
        path: Path,
        snapshot: tx.Snapshot,
        limits: ArchiveLimits,
        cache: RevisionBoundedCache | None = None,
    ):
        caps = ArchiveCapabilities(
            container_kind='zip',
            backend_name='stdlib.zipfile',
            backend_version=sys.version.split()[0],
            random_access=True,
            selective_read=True,
            writable=True,
            convertible_targets=('cbt', 'cbz'),
            is_solid=False,
        )
        super().__init__(path, snapshot, 'zip', caps, limits, cache)
        self._info_by_path: dict[str, zipfile.ZipInfo] = {}
        self._index()

    def _index(self) -> None:
        _check_zip_multivolume(self.path)
        try:
            with zipfile.ZipFile(self.path, 'r') as zf:
                infolist = zf.infolist()
                if not infolist:
                    raise ArchiveError('Archive is empty.')
                if len(infolist) > self.limits.max_entries:
                    raise ArchiveLimitError(
                        f'Archive exceeds safe entry limit ({self.limits.max_entries})'
                    )
                self.comment = zf.comment or b''
                seen_exact: set[str] = set()
                seen_fold: dict[str, str] = {}
                total_unc = 0
                entries: list[ArchiveEntry] = []
                for idx, zi in enumerate(infolist):
                    if getattr(zi, 'volume', 0) != 0:
                        raise ArchiveUnsupportedError(
                            f'Split or multi-volume ZIP entry is not supported: {zi.filename!r}'
                        )
                    if zi.filename in seen_exact:
                        raise ArchiveSecurityError(f'Archive contains duplicate entry: {zi.filename!r}')
                    safe_path = validate_entry_path(zi.filename, limits=self.limits)
                    check_name_collision(safe_path, seen_exact, seen_fold)
                    if zi.flag_bits & 1:
                        raise ArchiveEncryptedError(f'Encrypted ZIP entry refused: {zi.filename!r}')
                    if ((zi.external_attr >> 16) & 0o170000) == 0o120000:
                        raise ArchiveSecurityError(f'Archive symlink refused: {zi.filename!r}')
                    is_dir = zi.is_dir()
                    if is_dir:
                        if zi.file_size != 0:
                            raise ArchiveError(
                                f'ZIP directory entry has unexpected non-zero payload: {zi.filename!r}'
                            )
                    else:
                        if zi.compress_type not in _SUPPORTED_ZIP_COMPRESS_TYPES:
                            raise ArchiveUnsupportedError(
                                f'Unsupported ZIP compression method ({zi.compress_type}) for {zi.filename!r}'
                            )
                        if zi.file_size < 0 or zi.file_size > self.limits.max_entry_bytes:
                            raise ArchiveLimitError(
                                f'Archive entry exceeds single-entry size limit: {zi.filename!r}'
                            )
                        total_unc += zi.file_size
                        if total_unc > self.limits.max_total_uncompressed:
                            raise ArchiveLimitError('Archive exceeds total uncompressed size limit.')
                    if zi.comment:
                        self.entry_comments[safe_path] = zi.comment
                    entry = ArchiveEntry(
                        raw_name=zi.filename,
                        path=safe_path,
                        is_dir=is_dir,
                        size=0 if is_dir else int(zi.file_size),
                        packed_size=int(zi.compress_size),
                        entry_type='dir' if is_dir else 'file',
                        mtime=None,
                        index=idx,
                    )
                    entries.append(entry)
                    self._by_path[safe_path] = entry
                    self._info_by_path[safe_path] = zi
                self._entries = tuple(entries)
        except ArchiveError:
            raise
        except (zipfile.BadZipFile, OSError, ValueError) as exc:
            raise ArchiveError(f'Invalid ZIP archive: {exc}') from exc
        self._verify_revision_or_invalidate()

    def read_bytes(
        self,
        entry_path: str,
        *,
        max_bytes: int | None = None,
        cancel: Callable[[], bool] | None = None,
    ) -> bytes:
        check_cancel(cancel)
        self._verify_revision_or_invalidate()
        entry = self.get_entry(entry_path)
        if entry.is_dir:
            raise ArchiveError(f'Cannot read directory entry as file: {entry.path!r}')
        cap = self.limits.max_entry_bytes if max_bytes is None else min(max_bytes, self.limits.max_entry_bytes)
        if entry.size > cap:
            raise ArchiveLimitError(
                f'Archive entry {entry.path!r} exceeds safe size limit ({cap} bytes).'
            )
        cached = self._cache_get(entry.path)
        if cached is not None:
            if len(cached) > cap:
                raise ArchiveLimitError(
                    f'Archive entry {entry.path!r} exceeds safe size limit ({cap} bytes).'
                )
            return cached
        zi = self._info_by_path[entry.path]
        try:
            with self.path.open('rb') as raw_f:
                if tx._identity(os.fstat(raw_f.fileno())) != self.snapshot.identity:
                    self._cache.invalidate(self.path)
                    raise tx.ExternalChange('Archive file changed on disk since it was opened.')
                with zipfile.ZipFile(raw_f, 'r') as zf:
                    with zf.open(zi, 'r') as stream:
                        data = read_stream_bounded(stream, cap, cancel=cancel, label=entry.path)
            if entry.size >= 0 and len(data) != entry.size:
                raise ArchiveError(
                    f'ZIP entry size mismatch for {entry.path!r}: declared {entry.size}, read {len(data)}.'
                )
        except (ArchiveError, tx.ExternalChange):
            raise
        except NotImplementedError as exc:
            raise ArchiveUnsupportedError(
                f'Unsupported ZIP compression method for {entry.path!r}: {exc}'
            ) from exc
        except RuntimeError as exc:
            msg = str(exc)
            if 'password' in msg.lower() or 'encrypt' in msg.lower():
                raise ArchiveEncryptedError(f'Encrypted ZIP entry refused: {entry.path!r}') from exc
            raise ArchiveError(f'Failed to read ZIP entry {entry.path!r}: {exc}') from exc
        except (zipfile.BadZipFile, OSError, ValueError) as exc:
            raise ArchiveError(f'Corrupt ZIP entry {entry.path!r}: {exc}') from exc
        self._verify_revision_or_invalidate()
        self._cache_put(entry.path, data)
        return data

    def entry_digest(
        self,
        entry_path: str,
        *,
        max_bytes: int | None = None,
        cancel: Callable[[], bool] | None = None,
    ) -> str:
        check_cancel(cancel)
        self._verify_revision_or_invalidate()
        entry = self.get_entry(entry_path)
        cap = self.limits.max_entry_bytes if max_bytes is None else min(max_bytes, self.limits.max_entry_bytes)
        cached = self._cache_get(entry.path)
        if cached is not None:
            if len(cached) > cap:
                raise ArchiveLimitError(
                    f'Archive entry {entry.path!r} exceeds safe size limit ({cap} bytes).'
                )
            return hashlib.sha256(cached).hexdigest()
        zi = self._info_by_path[entry.path]
        try:
            with self.path.open('rb') as raw_f:
                if tx._identity(os.fstat(raw_f.fileno())) != self.snapshot.identity:
                    self._cache.invalidate(self.path)
                    raise tx.ExternalChange('Archive file changed on disk since it was opened.')
                with zipfile.ZipFile(raw_f, 'r') as zf:
                    with zf.open(zi, 'r') as stream:
                        digest, _ = hash_stream_bounded(stream, cap, cancel=cancel, label=entry.path)
            self._verify_revision_or_invalidate()
            return digest
        except (ArchiveError, tx.ExternalChange):
            raise
        except NotImplementedError as exc:
            raise ArchiveUnsupportedError(f'Unsupported ZIP compression method for {entry.path!r}: {exc}') from exc
        except (zipfile.BadZipFile, RuntimeError, OSError, ValueError) as exc:
            raise ArchiveError(f'Corrupt ZIP entry {entry.path!r}: {exc}') from exc

    def iter_entries_bytes(
        self,
        *,
        max_entry_bytes: int | None = None,
        max_total_bytes: int | None = None,
        cancel: Callable[[], bool] | None = None,
        progress: Callable[[int, int, str], None] | None = None,
    ) -> Iterator[tuple[ArchiveEntry, bytes]]:
        check_cancel(cancel)
        self._verify_revision_or_invalidate()
        entry_cap = (
            self.limits.max_entry_bytes
            if max_entry_bytes is None
            else min(max_entry_bytes, self.limits.max_entry_bytes)
        )
        total_cap = (
            self.limits.max_total_uncompressed
            if max_total_bytes is None
            else min(max_total_bytes, self.limits.max_total_uncompressed)
        )
        files = [e for e in self._entries if not e.is_dir]
        total_read = 0
        try:
            with self.path.open('rb') as raw_f:
                if tx._identity(os.fstat(raw_f.fileno())) != self.snapshot.identity:
                    self._cache.invalidate(self.path)
                    raise tx.ExternalChange('Archive file changed on disk since it was opened.')
                with zipfile.ZipFile(raw_f, 'r') as zf:
                    for i, entry in enumerate(files):
                        check_cancel(cancel)
                        zi = self._info_by_path[entry.path]
                        with zf.open(zi, 'r') as stream:
                            data = read_stream_bounded(stream, entry_cap, cancel=cancel, label=entry.path)
                        if entry.size >= 0 and len(data) != entry.size:
                            raise ArchiveError(
                                f'ZIP entry size mismatch for {entry.path!r}: declared {entry.size}, read {len(data)}.'
                            )
                        total_read += len(data)
                        if total_read > total_cap:
                            raise ArchiveLimitError('Archive exceeds total uncompressed size limit.')
                        self._verify_revision_or_invalidate()
                        if progress is not None:
                            progress(i + 1, len(files), entry.path)
                        yield entry, data
        except (ArchiveError, tx.ExternalChange):
            raise
        except NotImplementedError as exc:
            raise ArchiveUnsupportedError(f'Unsupported ZIP compression method: {exc}') from exc
        except RuntimeError as exc:
            if 'password' in str(exc).lower() or 'encrypt' in str(exc).lower():
                raise ArchiveEncryptedError('Encrypted ZIP entry refused.') from exc
            raise ArchiveError(f'Failed reading ZIP archive: {exc}') from exc
        except (zipfile.BadZipFile, OSError, ValueError) as exc:
            raise ArchiveError(f'Corrupt ZIP archive: {exc}') from exc


# ---------------------------------------------------------------------------
# Stdlib TAR Backend (CBT / TAR / TAR.GZ / TAR.BZ2 / TAR.XZ)
# ---------------------------------------------------------------------------

_TAR_MODE_MAP = {
    'tar': ('r:', 'tar'),
    'gzip': ('r:gz', 'tar.gz'),
    'bzip2': ('r:bz2', 'tar.bz2'),
    'xz': ('r:xz', 'tar.xz'),
}


class TarArchiveHandle(ArchiveHandle):
    """Read-only streaming TAR handle enforcing shared archive security policies."""

    def __init__(
        self,
        path: Path,
        snapshot: tx.Snapshot,
        magic: str,
        limits: ArchiveLimits,
        cache: RevisionBoundedCache | None = None,
    ):
        if magic not in _TAR_MODE_MAP:
            raise ArchiveUnsupportedError(f'File signature ({magic}) is not a valid TAR archive.')
        self._rmode, kind = _TAR_MODE_MAP[magic]
        caps = ArchiveCapabilities(
            container_kind=kind,
            backend_name='stdlib.tarfile',
            backend_version=sys.version.split()[0],
            random_access=(magic == 'tar'),
            selective_read=True,
            writable=True,
            convertible_targets=('cbz', 'cbt'),
            is_solid=(magic != 'tar'),
        )
        super().__init__(path, snapshot, kind, caps, limits, cache)
        self._index()

    def _index(self) -> None:
        try:
            with tarfile.open(self.path, self._rmode) as tf:
                entries: list[ArchiveEntry] = []
                seen_exact: set[str] = set()
                seen_fold: dict[str, str] = {}
                total_unc = 0
                while True:
                    m = tf.next()
                    if m is None:
                        break
                    if len(entries) >= self.limits.max_entries:
                        raise ArchiveLimitError(
                            f'TAR archive exceeds safe entry limit ({self.limits.max_entries})'
                        )
                    if m.issym():
                        raise ArchiveSecurityError(f'TAR symbolic link refused: {m.name}')
                    if m.islnk():
                        raise ArchiveSecurityError(f'TAR hard link refused: {m.name}')
                    if m.ischr() or m.isblk() or m.isfifo() or m.isdev():
                        raise ArchiveSecurityError(f'TAR special device/FIFO entry refused: {m.name}')
                    if getattr(m, 'sparse', None):
                        raise ArchiveSecurityError(f'TAR sparse entry refused: {m.name}')
                    if not (m.isfile() or m.isdir()):
                        raise ArchiveSecurityError(f'Unsupported TAR entry type refused: {m.name}')
                    stripped = m.name
                    while stripped.startswith('./'):
                        stripped = stripped[2:]
                    if stripped in ('', '.'):
                        if m.isdir():
                            continue
                        raise ArchiveSecurityError(f'Unsafe TAR entry name: {m.name!r}')
                    try:
                        safe_path = validate_entry_path(
                            m.name, limits=self.limits, allow_leading_dot_slash=True
                        )
                    except ArchiveSecurityError as exc:
                        raise ArchiveSecurityError(f'Unsafe TAR path refused: {m.name} ({exc})') from exc
                    check_name_collision(safe_path, seen_exact, seen_fold)
                    is_dir = m.isdir()
                    if is_dir:
                        if m.size != 0:
                            raise ArchiveError(
                                f'TAR directory entry has unexpected non-zero payload: {m.name!r}'
                            )
                    else:
                        if m.size < 0 or m.size > self.limits.max_entry_bytes:
                            raise ArchiveLimitError(
                                f'TAR entry exceeds single-entry size limit: {m.name}'
                            )
                        total_unc += m.size
                        if total_unc > self.limits.max_total_uncompressed:
                            raise ArchiveLimitError('TAR archive exceeds total uncompressed size limit.')
                    entry = ArchiveEntry(
                        raw_name=m.name,
                        path=safe_path,
                        is_dir=is_dir,
                        size=0 if is_dir else int(m.size),
                        packed_size=-1,
                        entry_type='dir' if is_dir else 'file',
                        mtime=float(m.mtime) if m.mtime is not None else None,
                        index=len(entries),
                    )
                    entries.append(entry)
                    self._by_path[safe_path] = entry
                if not entries:
                    raise ArchiveError('TAR archive is empty.')
                self._entries = tuple(entries)
        except ArchiveError:
            raise
        except (tarfile.TarError, OSError, EOFError, ValueError) as exc:
            raise ArchiveError(f'Invalid TAR archive: {exc}') from exc
        self._verify_revision_or_invalidate()

    def read_bytes(
        self,
        entry_path: str,
        *,
        max_bytes: int | None = None,
        cancel: Callable[[], bool] | None = None,
    ) -> bytes:
        check_cancel(cancel)
        self._verify_revision_or_invalidate()
        entry = self.get_entry(entry_path)
        if entry.is_dir:
            raise ArchiveError(f'Cannot read directory entry as file: {entry.path!r}')
        cap = self.limits.max_entry_bytes if max_bytes is None else min(max_bytes, self.limits.max_entry_bytes)
        if entry.size > cap:
            raise ArchiveLimitError(f'TAR entry {entry.path!r} exceeds safe size limit ({cap} bytes).')
        cached = self._cache_get(entry.path)
        if cached is not None:
            if len(cached) > cap:
                raise ArchiveLimitError(f'TAR entry {entry.path!r} exceeds safe size limit ({cap} bytes).')
            return cached
        try:
            with self.path.open('rb') as raw_f:
                if tx._identity(os.fstat(raw_f.fileno())) != self.snapshot.identity:
                    self._cache.invalidate(self.path)
                    raise tx.ExternalChange('Archive file changed on disk since it was opened.')
                with tarfile.open(fileobj=raw_f, mode=self._rmode) as tf:
                    m = tf.getmember(entry.raw_name)
                    f = tf.extractfile(m)
                    if f is None:
                        raise ArchiveError(f'Cannot read TAR entry: {entry.raw_name!r}')
                    with f:
                        data = read_stream_bounded(f, cap, cancel=cancel, label=entry.path)
            if entry.size >= 0 and len(data) != entry.size:
                raise ArchiveError(
                    f'TAR entry size mismatch for {entry.path!r}: declared {entry.size}, read {len(data)}.'
                )
        except (ArchiveError, tx.ExternalChange):
            raise
        except (tarfile.TarError, KeyError, OSError, EOFError, ValueError) as exc:
            raise ArchiveError(f'Failed to read TAR entry {entry.path!r}: {exc}') from exc
        self._verify_revision_or_invalidate()
        self._cache_put(entry.path, data)
        return data

    def iter_entries_bytes(
        self,
        *,
        max_entry_bytes: int | None = None,
        max_total_bytes: int | None = None,
        cancel: Callable[[], bool] | None = None,
        progress: Callable[[int, int, str], None] | None = None,
    ) -> Iterator[tuple[ArchiveEntry, bytes]]:
        check_cancel(cancel)
        self._verify_revision_or_invalidate()
        entry_cap = (
            self.limits.max_entry_bytes
            if max_entry_bytes is None
            else min(max_entry_bytes, self.limits.max_entry_bytes)
        )
        total_cap = (
            self.limits.max_total_uncompressed
            if max_total_bytes is None
            else min(max_total_bytes, self.limits.max_total_uncompressed)
        )
        files = [e for e in self._entries if not e.is_dir]
        total_read = 0
        done = 0
        try:
            with self.path.open('rb') as raw_f:
                if tx._identity(os.fstat(raw_f.fileno())) != self.snapshot.identity:
                    self._cache.invalidate(self.path)
                    raise tx.ExternalChange('Archive file changed on disk since it was opened.')
                with tarfile.open(fileobj=raw_f, mode=self._rmode) as tf:
                    while True:
                        check_cancel(cancel)
                        m = tf.next()
                        if m is None:
                            break
                        if not m.isfile():
                            continue
                        try:
                            safe_path = validate_entry_path(
                                m.name, limits=self.limits, allow_leading_dot_slash=True
                            )
                        except ArchiveSecurityError as exc:
                            raise ArchiveSecurityError(f'Unsafe TAR path refused: {m.name} ({exc})') from exc
                        entry = self._by_path.get(safe_path)
                        if entry is None:
                            continue
                        f = tf.extractfile(m)
                        if f is None:
                            raise ArchiveError(f'Cannot read TAR entry: {m.name!r}')
                        with f:
                            data = read_stream_bounded(f, entry_cap, cancel=cancel, label=entry.path)
                        if entry.size >= 0 and len(data) != entry.size:
                            raise ArchiveError(
                                f'TAR entry size mismatch for {entry.path!r}: declared {entry.size}, read {len(data)}.'
                            )
                        total_read += len(data)
                        if total_read > total_cap:
                            raise ArchiveLimitError('TAR archive exceeds total uncompressed size limit.')
                        self._verify_revision_or_invalidate()
                        done += 1
                        if progress is not None:
                            progress(done, len(files), entry.path)
                        yield entry, data
        except (ArchiveError, tx.ExternalChange):
            raise
        except (tarfile.TarError, OSError, EOFError, ValueError) as exc:
            raise ArchiveError(f'Failed reading TAR archive: {exc}') from exc


# ---------------------------------------------------------------------------
# Optional Isolated libarchive / bsdtar Backend (CB7 / CBR)
# ---------------------------------------------------------------------------

_BACKEND_CACHE_LOCK = threading.Lock()
_BACKEND_PROBE_CACHE: dict[str, str] | None = None

_MTREE_OCT_RE = re.compile(rb'\\([0-7]{3})')
_ENCRYPT_ERR_MARKERS = ('passphrase', 'password', 'encrypted', 'decrypt')
_UNSUP_ERR_MARKERS = ('unsupported', 'unimplemented', 'not supported', 'unknown format', 'unknown compression')


def _worker_cmd(*extra: str) -> list[str]:
    if getattr(sys, 'frozen', False):
        return [sys.executable, '--archive-worker', *extra]
    return [sys.executable, '-m', 'archive_service._la_worker', *extra]


def _classify_libarchive_error(
    stderr_text: str,
    default_msg: str,
    *,
    returncode: int | None = None,
) -> ArchiveError:
    low = (stderr_text or '').lower()
    if returncode is not None and (returncode < 0 or returncode >= 0xC0000000):
        extra = ''
        if sys.platform == 'win32':
            extra = (
                ' (Windows System32 tar.exe/bsdtar can fail on archives containing '
                'non-codepage Unicode entry names; the main application process was unaffected.)'
            )
        return ArchiveError(
            f'{default_msg}: isolated archive backend subprocess crashed '
            f'(exit code {returncode:#x}){extra}'
        )
    if stderr_text.startswith('ENCRYPTED:') or any(k in low for k in _ENCRYPT_ERR_MARKERS):
        return ArchiveEncryptedError(f'Encrypted archive refused: {stderr_text.strip() or default_msg}')
    if stderr_text.startswith('LIMIT:'):
        return ArchiveLimitError(stderr_text.strip())
    if stderr_text.startswith('SECURITY:'):
        return ArchiveSecurityError(stderr_text.strip())
    if any(k in low for k in _UNSUP_ERR_MARKERS):
        return ArchiveUnsupportedError(f'Unsupported archive feature: {stderr_text.strip() or default_msg}')
    detail = stderr_text.strip()
    if detail:
        if detail == 'tar.exe: (null)' and sys.platform == 'win32':
            return ArchiveError(
                f'{default_msg}: {detail} (Windows System32 tar.exe/bsdtar may reject '
                'non-codepage Unicode entry names in 7z/RAR archives.)'
            )
        return ArchiveError(f'{default_msg}: {detail}')
    return ArchiveError(default_msg)


def _find_verified_bsdtar() -> tuple[str, str] | None:
    """Locate a verified libarchive bsdtar binary (never mistake GNU tar for bsdtar)."""
    candidates: list[str] = []
    if sys.platform == 'win32':
        sys32 = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32' / 'tar.exe'
        if sys32.is_file():
            candidates.append(str(sys32))
    found_bsdtar = shutil.which('bsdtar')
    if found_bsdtar:
        candidates.append(found_bsdtar)
    if sys.platform == 'darwin':
        for p in ('/opt/homebrew/opt/libarchive/bin/bsdtar', '/usr/local/opt/libarchive/bin/bsdtar', '/usr/bin/tar'):
            if Path(p).is_file():
                candidates.append(p)
    seen: set[str] = set()
    for exe in candidates:
        if exe in seen:
            continue
        seen.add(exe)
        try:
            cp = subprocess.run(
                [exe, '--version'],
                capture_output=True,
                text=True,
                timeout=5,
                creationflags=(getattr(subprocess, 'CREATE_NO_WINDOW', 0) if sys.platform == 'win32' else 0),
            )
            out = (cp.stdout or '').strip()
            if cp.returncode == 0 and 'bsdtar' in out.lower() and 'libarchive' in out.lower():
                return exe, out.splitlines()[0].strip()
        except Exception:
            continue
    return None


def probe_optional_archive_backend(*, force_refresh: bool = False) -> dict[str, str]:
    """Probe availability of optional libarchive backend (ctypes worker or verified bsdtar).

    Honors EPUB_MM_DISABLE_LIBARCHIVE=1 for negative testing.
    """
    if os.environ.get('EPUB_MM_DISABLE_LIBARCHIVE', '').strip() in ('1', 'true', 'yes'):
        return {
            'available': '0',
            'backend': '',
            'version': '',
            'executable': '',
            'note': 'Optional libarchive backend disabled by EPUB_MM_DISABLE_LIBARCHIVE.',
        }
    global _BACKEND_PROBE_CACHE
    with _BACKEND_CACHE_LOCK:
        if _BACKEND_PROBE_CACHE is not None and not force_refresh:
            return dict(_BACKEND_PROBE_CACHE)

    # Prefer isolated ctypes libarchive worker on POSIX (native libarchive.so.13 / Homebrew dylib),
    # or on Windows if LIBARCHIVE / archive.dll is explicitly installed.
    cflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0) if sys.platform == 'win32' else 0
    try:
        cp = subprocess.run(
            _worker_cmd('probe'),
            capture_output=True,
            text=True,
            timeout=8,
            creationflags=cflags,
        )
        if cp.returncode == 0 and cp.stdout.strip():
            info = json.loads(cp.stdout)
            if info.get('ok'):
                res = {
                    'available': '1',
                    'backend': 'libarchive.ctypes',
                    'version': str(info.get('version') or 'libarchive'),
                    'executable': str(info.get('library') or ''),
                    'note': 'Isolated libarchive ctypes worker.',
                }
                with _BACKEND_CACHE_LOCK:
                    _BACKEND_PROBE_CACHE = res
                return dict(res)
    except Exception:
        pass

    bsdtar = _find_verified_bsdtar()
    if bsdtar is not None:
        exe, ver = bsdtar
        res = {
            'available': '1',
            'backend': 'libarchive.bsdtar',
            'version': ver,
            'executable': exe,
            'note': 'Verified system bsdtar/libarchive subprocess.',
        }
    else:
        res = {
            'available': '0',
            'backend': '',
            'version': '',
            'executable': '',
            'note': (
                'Optional libarchive backend not found. Install libarchive13/bsdtar '
                '(Linux), libarchive via Homebrew (macOS), or ensure System32 tar.exe '
                'is available (Windows) to read CB7 and CBR archives.'
            ),
        }
    with _BACKEND_CACHE_LOCK:
        _BACKEND_PROBE_CACHE = res
    return dict(res)


def _unescape_mtree_bytes(raw: bytes) -> str:
    """Unescape bsdtar mtree octal escapes at the raw byte level before UTF-8 decoding."""
    def _repl(match: re.Match[bytes]) -> bytes:
        return bytes([int(match.group(1), 8)])

    decoded_bytes = _MTREE_OCT_RE.sub(_repl, raw)
    return decoded_bytes.decode('utf-8', errors='surrogateescape')


def _parse_mtree_listing(stdout_bytes: bytes, limits: ArchiveLimits) -> tuple[ArchiveEntry, ...]:
    entries: list[ArchiveEntry] = []
    seen_exact: set[str] = set()
    seen_fold: dict[str, str] = {}
    total_unc = 0
    for raw_line in stdout_bytes.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(b'#') or line.startswith(b'/set '):
            continue
        parts = line.split(b' ')
        raw_name_b = parts[0]
        attrs: dict[str, str] = {}
        for tok in parts[1:]:
            if b'=' in tok:
                k, v = tok.split(b'=', 1)
                attrs[k.decode('ascii', errors='ignore')] = _unescape_mtree_bytes(v)
        raw_name = _unescape_mtree_bytes(raw_name_b)
        if raw_name in ('.', './'):
            continue
        etype = attrs.get('type', 'file').lower()
        if etype in ('link', 'symlink'):
            raise ArchiveSecurityError(f'Archive symbolic link refused: {raw_name!r}')
        if etype in ('char', 'block', 'fifo', 'socket'):
            raise ArchiveSecurityError(f'Archive special entry ({etype}) refused: {raw_name!r}')
        if etype not in ('file', 'dir'):
            raise ArchiveSecurityError(f'Unsupported archive entry type ({etype}) refused: {raw_name!r}')
        if 'link' in attrs:
            raise ArchiveSecurityError(f'Archive link entry refused: {raw_name!r}')
        if len(entries) >= limits.max_entries:
            raise ArchiveLimitError(f'Archive exceeds safe entry limit ({limits.max_entries})')
        safe_path = validate_entry_path(raw_name, limits=limits, allow_leading_dot_slash=True)
        check_name_collision(safe_path, seen_exact, seen_fold)
        is_dir = (etype == 'dir')
        size = 0 if is_dir else int(attrs.get('size', '-1') or '-1')
        if not is_dir and size >= 0:
            if size > limits.max_entry_bytes:
                raise ArchiveLimitError(f'Archive entry exceeds single-entry size limit: {raw_name!r}')
            total_unc += size
            if total_unc > limits.max_total_uncompressed:
                raise ArchiveLimitError('Archive exceeds total uncompressed size limit.')
        mtime_val: float | None = None
        if 'time' in attrs:
            try:
                mtime_val = float(attrs['time'])
            except ValueError:
                pass
        entries.append(
            ArchiveEntry(
                raw_name=raw_name,
                path=safe_path,
                is_dir=is_dir,
                size=size,
                packed_size=-1,
                entry_type=etype,
                mtime=mtime_val,
                index=len(entries),
            )
        )
    if not entries:
        raise ArchiveError('Archive is empty or contains no readable entries.')
    return tuple(entries)


def _kill_proc(proc: subprocess.Popen) -> None:
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2.0)
    except Exception:
        pass


_MAX_STDERR_CAPTURE_BYTES = 64 * 1024


class _BoundedStderrCollector:
    """Drain subprocess stderr concurrently in a daemon thread with bounded retention."""

    def __init__(self, pipe, max_bytes: int = _MAX_STDERR_CAPTURE_BYTES):
        self._pipe = pipe
        self._max_bytes = max_bytes
        self._buf = bytearray()
        self.truncated = False
        self._thread = threading.Thread(target=self._run, daemon=True)
        if pipe is not None:
            self._thread.start()

    def _run(self) -> None:
        pipe = self._pipe
        if pipe is None:
            return
        try:
            while True:
                chunk = pipe.read(4096)
                if not chunk:
                    break
                if len(self._buf) < self._max_bytes:
                    keep = self._max_bytes - len(self._buf)
                    self._buf.extend(chunk[:keep])
                    if len(chunk) > keep:
                        self.truncated = True
                else:
                    self.truncated = True
        except Exception:
            pass

    def finish(self, timeout: float = 1.0) -> str:
        if self._pipe is not None:
            self._thread.join(timeout=timeout)
        txt = bytes(self._buf).decode('utf-8', errors='replace')
        if self.truncated:
            txt += ' [stderr truncated]'
        return txt


class _SubprocessWatchdog:
    """Enforce wall-clock deadline and cancellation independently of blocked pipe reads."""

    def __init__(
        self,
        proc: subprocess.Popen,
        timeout_s: float,
        cancel: Callable[[], bool] | None,
    ):
        self._proc = proc
        self._deadline = time.monotonic() + max(0.0, float(timeout_s))
        self._cancel = cancel
        self._stop = threading.Event()
        self.reason: str | None = None
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            if self._cancel is not None:
                try:
                    if self._cancel():
                        self.reason = 'cancelled'
                        _kill_proc(self._proc)
                        return
                except Exception:
                    self.reason = 'cancelled'
                    _kill_proc(self._proc)
                    return
            if time.monotonic() >= self._deadline:
                self.reason = 'timeout'
                _kill_proc(self._proc)
                return
            self._stop.wait(0.015)

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=1.0)

    def raise_if_triggered(self, timeout_s: float) -> None:
        if self.reason == 'cancelled':
            raise ArchiveCancelledError('Archive operation cancelled.')
        if self.reason == 'timeout':
            raise ArchiveLimitError(f'Archive read timed out after {timeout_s:.2f}s.')


def _read_framed_stream(
    stdout,
    *,
    limits: ArchiveLimits,
    max_entry_bytes: int,
    max_total_bytes: int,
    cancel: Callable[[], bool] | None,
) -> Iterator[tuple[dict, bytes]]:
    total = 0
    hdr_struct = struct.Struct('<IQ')
    while True:
        check_cancel(cancel)
        tag = stdout.read(4)
        if not tag:
            break
        if len(tag) != 4:
            raise ArchiveError('Truncated archive worker frame header.')
        raw_lens = stdout.read(hdr_struct.size)
        if len(raw_lens) != hdr_struct.size:
            raise ArchiveError('Truncated archive worker frame lengths.')
        meta_len, data_len = hdr_struct.unpack(raw_lens)
        if meta_len > 1024 * 1024 or data_len > max_entry_bytes:
            raise ArchiveLimitError('Archive entry exceeds safe size limit.')
        meta_b = stdout.read(meta_len)
        if len(meta_b) != meta_len:
            raise ArchiveError('Truncated archive worker metadata frame.')
        meta = json.loads(meta_b.decode('utf-8'))
        if tag == b'END ':
            break
        if tag == b'DIR ':
            yield meta, b''
            continue
        if tag == b'FILE':
            total += data_len
            if total > max_total_bytes:
                raise ArchiveLimitError('Archive exceeds total uncompressed size limit.')
            chunks: list[bytes] = []
            left = data_len
            while left > 0:
                check_cancel(cancel)
                c = stdout.read(min(left, 65536))
                if not c:
                    raise ArchiveError('Truncated archive worker payload frame.')
                chunks.append(c)
                left -= len(c)
            yield meta, b''.join(chunks)
            continue
        raise ArchiveError(f'Unknown archive worker frame tag: {tag!r}')


class LibArchiveHandle(ArchiveHandle):
    """Read-only handle over CB7 (7z) or CBR (RAR4/RAR5) via isolated libarchive subprocess."""

    def __init__(
        self,
        path: Path,
        snapshot: tx.Snapshot,
        magic: str,
        limits: ArchiveLimits,
        cache: RevisionBoundedCache | None = None,
    ):
        probe = probe_optional_archive_backend()
        if probe.get('available') != '1':
            raise ArchiveBackendUnavailableError(probe.get('note') or 'Optional libarchive backend unavailable.')
        self._backend = probe['backend']
        self._exe = probe['executable']
        self._is_solid = False
        if magic in ('rar4', 'rar5'):
            flags = detect_rar_flags(path)
            if flags.get('encrypted_headers'):
                raise ArchiveEncryptedError(f'Encrypted {magic.upper()} archive headers refused.')
            if flags.get('multi_volume'):
                raise ArchiveUnsupportedError(f'Multi-volume {magic.upper()} archives are not supported.')
            self._is_solid = bool(flags.get('solid'))
        caps = ArchiveCapabilities(
            container_kind=magic,
            backend_name=self._backend,
            backend_version=probe['version'],
            random_access=False,
            selective_read=True,
            writable=False,
            convertible_targets=('cbz', 'cbt'),
            is_solid=self._is_solid,
            notes=(
                'Read-only via isolated optional libarchive backend; convert to CBZ or CBT to edit metadata.',
            ),
        )
        super().__init__(path, snapshot, magic, caps, limits, cache)
        self._index()

    def _cflags(self) -> int:
        return getattr(subprocess, 'CREATE_NO_WINDOW', 0) if sys.platform == 'win32' else 0

    def _index(self) -> None:
        if self._backend == 'libarchive.ctypes':
            cp = subprocess.run(
                _worker_cmd('list', str(self.path), str(self.limits.max_entries)),
                capture_output=True,
                text=True,
                encoding='utf-8',
                errors='replace',
                timeout=self.limits.max_subprocess_timeout_s,
                creationflags=self._cflags(),
            )
            if cp.returncode != 0:
                raise _classify_libarchive_error(
                    cp.stderr,
                    f'Failed to list {self.container_kind.upper()} archive',
                    returncode=cp.returncode,
                )
            try:
                payload = json.loads(cp.stdout)
            except json.JSONDecodeError as exc:
                raise ArchiveError(f'Invalid archive worker listing output: {exc}') from exc
            entries: list[ArchiveEntry] = []
            seen_exact: set[str] = set()
            seen_fold: dict[str, str] = {}
            total_unc = 0
            for idx, item in enumerate(payload.get('entries', ())):
                raw_name = str(item.get('name') or '')
                if item.get('encrypted'):
                    raise ArchiveEncryptedError(f'Encrypted archive entry refused: {raw_name!r}')
                etype = str(item.get('type') or 'file')
                if etype in ('symlink', 'hardlink'):
                    raise ArchiveSecurityError(f'Archive link entry ({etype}) refused: {raw_name!r}')
                if etype not in ('file', 'dir'):
                    raise ArchiveSecurityError(f'Archive special entry ({etype}) refused: {raw_name!r}')
                safe_path = validate_entry_path(raw_name, limits=self.limits, allow_leading_dot_slash=True)
                check_name_collision(safe_path, seen_exact, seen_fold)
                is_dir = (etype == 'dir')
                size = 0 if is_dir else int(item.get('size', -1))
                if not is_dir and size >= 0:
                    if size > self.limits.max_entry_bytes:
                        raise ArchiveLimitError(f'Archive entry exceeds single-entry size limit: {raw_name!r}')
                    total_unc += size
                    if total_unc > self.limits.max_total_uncompressed:
                        raise ArchiveLimitError('Archive exceeds total uncompressed size limit.')
                entries.append(
                    ArchiveEntry(
                        raw_name=raw_name,
                        path=safe_path,
                        is_dir=is_dir,
                        size=size,
                        packed_size=-1,
                        entry_type=etype,
                        mtime=float(item['mtime']) if item.get('mtime') is not None else None,
                        index=idx,
                    )
                )
            if not entries:
                raise ArchiveError('Archive is empty.')
            self._entries = tuple(entries)
            for w in payload.get('warnings', ()):
                self._diagnostics.append(ArchiveDiagnostic('warning', 'warning', '', str(w)))
        else:
            # Verified bsdtar mode: feed archive via stdin ('@-') so untrusted names cannot inject flags.
            try:
                with self.path.open('rb') as raw_in:
                    cp = subprocess.run(
                        [self._exe, '-cf', '-', '--format=mtree', '--options=mtree:type,size,link', '@-'],
                        stdin=raw_in,
                        capture_output=True,
                        timeout=self.limits.max_subprocess_timeout_s,
                        creationflags=self._cflags(),
                    )
            except subprocess.TimeoutExpired as exc:
                raise ArchiveLimitError('Archive listing timed out.') from exc
            except OSError as exc:
                raise ArchiveError(f'Failed to invoke bsdtar: {exc}') from exc
            stderr_txt = (cp.stderr or b'').decode('utf-8', errors='replace')
            if cp.returncode != 0:
                raise _classify_libarchive_error(
                    stderr_txt,
                    f'Failed to list {self.container_kind.upper()} archive',
                    returncode=cp.returncode,
                )
            mtree_entries = _parse_mtree_listing(cp.stdout or b'', self.limits)
            # bsdtar --format=mtree sorts sibling entries lexicographically and may synthesize
            # parent directories. Run a fast header-only '-tf -' pass to establish true archive order
            # while keeping mtree authoritative for entry types, links, and sizes.
            try:
                with self.path.open('rb') as raw_in:
                    if tx._identity(os.fstat(raw_in.fileno())) != self.snapshot.identity:
                        self._cache.invalidate(self.path)
                        raise tx.ExternalChange('Archive file changed on disk since it was opened.')
                    cp_ord = subprocess.run(
                        [self._exe, '-tf', '-'],
                        stdin=raw_in,
                        capture_output=True,
                        timeout=self.limits.max_subprocess_timeout_s,
                        creationflags=self._cflags(),
                    )
            except subprocess.TimeoutExpired as exc:
                raise ArchiveLimitError('Archive ordering listing timed out.') from exc
            except OSError as exc:
                raise ArchiveError(f'Failed to invoke bsdtar for entry ordering: {exc}') from exc
            if cp_ord.returncode != 0:
                raise _classify_libarchive_error(
                    (cp_ord.stderr or b'').decode('utf-8', errors='replace'),
                    f'Failed to determine entry order for {self.container_kind.upper()} archive',
                    returncode=cp_ord.returncode,
                )
            by_lookup: dict[str, ArchiveEntry] = {}
            for me in mtree_entries:
                by_lookup[me.path] = me
                if me.is_dir:
                    by_lookup[me.path.rstrip('/')] = me
                    by_lookup[me.path.rstrip('/') + '/'] = me
            ordered_entries: list[ArchiveEntry] = []
            seen_ordered: set[str] = set()
            for raw_line in (cp_ord.stdout or b'').splitlines():
                name_txt = raw_line.decode('utf-8', errors='surrogateescape').rstrip('\r\n')
                if not name_txt or name_txt in ('.', './'):
                    continue
                safe_p = validate_entry_path(name_txt, limits=self.limits, allow_leading_dot_slash=True)
                matched = by_lookup.get(safe_p)
                if matched is None:
                    matched = by_lookup.get(safe_p.rstrip('/') + '/')
                if matched is None:
                    matched = by_lookup.get(safe_p.rstrip('/'))
                if matched is None:
                    raise ArchiveError(f'Archive listing mismatch: unexpected entry {name_txt!r}')
                if matched.path in seen_ordered:
                    raise ArchiveError(f'Archive listing contains duplicate entry {name_txt!r}')
                seen_ordered.add(matched.path)
                ordered_entries.append(replace(matched, index=len(ordered_entries)))
            missing_files = [me.path for me in mtree_entries if not me.is_dir and me.path not in seen_ordered]
            if missing_files:
                raise ArchiveError(
                    f'Archive listing mismatch: missing file entry {missing_files[0]!r}'
                )
            if not ordered_entries:
                raise ArchiveError('Archive is empty or contains no readable entries.')
            self._entries = tuple(ordered_entries)

        for e in self._entries:
            self._by_path[e.path] = e
        self._verify_revision_or_invalidate()

    def _validate_stream_dir(self, raw_name: str) -> None:
        if raw_name in ('.', './'):
            return
        safe_path = validate_entry_path(raw_name, limits=self.limits, allow_leading_dot_slash=True)
        entry = self._by_path.get(safe_path)
        if entry is None:
            raise ArchiveError(f'Backend emitted unexpected directory entry: {raw_name!r}')
        if not entry.is_dir:
            raise ArchiveError(f'Backend entry type mismatch for {raw_name!r}: expected file, got dir.')

    def _stream_entries(
        self,
        *,
        wanted_paths: set[str] | None,
        max_entry_bytes: int,
        max_total_bytes: int,
        cancel: Callable[[], bool] | None,
        progress: Callable[[int, int, str], None] | None,
        stop_early_when_found: bool,
    ) -> Iterator[tuple[ArchiveEntry, bytes]]:
        check_cancel(cancel)
        self._verify_revision_or_invalidate()
        expected_files = [e for e in self._entries if not e.is_dir]
        total_files = len(expected_files)
        expected_pos = 0
        seen_files: set[str] = set()
        found = 0
        total_read = 0
        timeout_s = float(self.limits.max_subprocess_timeout_s)

        if self._backend == 'libarchive.ctypes':
            wanted_raw = None
            if wanted_paths is not None:
                wanted_raw = [self.get_entry(p).raw_name for p in wanted_paths]
            proc = subprocess.Popen(
                _worker_cmd(
                    'stream',
                    str(self.path),
                    str(max_entry_bytes),
                    str(max_total_bytes),
                    json.dumps(wanted_raw) if wanted_raw is not None else '',
                ),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                creationflags=self._cflags(),
            )
            stderr_col = _BoundedStderrCollector(proc.stderr)
            watchdog = _SubprocessWatchdog(proc, timeout_s, cancel)
            early_stopped = False
            try:
                assert proc.stdout is not None
                for meta, data in _read_framed_stream(
                    proc.stdout,
                    limits=self.limits,
                    max_entry_bytes=max_entry_bytes,
                    max_total_bytes=max_total_bytes,
                    cancel=cancel,
                ):
                    watchdog.raise_if_triggered(timeout_s)
                    check_cancel(cancel)
                    mtype = str(meta.get('type') or '')
                    raw_name = str(meta.get('name') or '')
                    if mtype == 'dir':
                        self._validate_stream_dir(raw_name)
                        continue
                    if mtype != 'file':
                        raise ArchiveSecurityError(f'Backend emitted unsupported entry type ({mtype}): {raw_name!r}')
                    safe_path = validate_entry_path(raw_name, limits=self.limits, allow_leading_dot_slash=True)
                    entry = self._by_path.get(safe_path)
                    if entry is None:
                        raise ArchiveError(f'Backend emitted unexpected archive entry: {raw_name!r}')
                    if entry.is_dir:
                        raise ArchiveError(f'Backend entry type mismatch for {raw_name!r}: expected dir, got file.')
                    if safe_path in seen_files:
                        raise ArchiveError(f'Backend emitted duplicate archive entry: {raw_name!r}')
                    seen_files.add(safe_path)
                    if wanted_paths is None:
                        if expected_pos >= total_files or expected_files[expected_pos].path != entry.path:
                            exp_name = expected_files[expected_pos].path if expected_pos < total_files else '<EOF>'
                            raise ArchiveError(
                                f'Backend entry order mismatch: expected {exp_name!r}, got {entry.path!r}.'
                            )
                        expected_pos += 1
                    elif entry.path not in wanted_paths:
                        raise ArchiveError(f'Backend emitted unrequested entry: {entry.path!r}')
                    if entry.size >= 0 and len(data) != entry.size:
                        raise ArchiveError(
                            f'Backend payload length mismatch for {entry.path!r}: '
                            f'indexed {entry.size} bytes, received {len(data)} bytes.'
                        )
                    self._verify_revision_or_invalidate()
                    found += 1
                    total_read += len(data)
                    if total_read > max_total_bytes:
                        raise ArchiveLimitError('Archive exceeds total uncompressed size limit.')
                    if progress is not None:
                        progress(found, total_files if wanted_paths is None else len(wanted_paths), entry.path)
                    yield entry, data
                    if stop_early_when_found and wanted_paths is not None and found >= len(wanted_paths):
                        early_stopped = True
                        break
                watchdog.raise_if_triggered(timeout_s)
                if early_stopped:
                    watchdog.stop()
                    _kill_proc(proc)
                    return
                remaining = max(0.05, watchdog._deadline - time.monotonic())
                try:
                    rc = proc.wait(timeout=remaining)
                except subprocess.TimeoutExpired as exc:
                    _kill_proc(proc)
                    raise ArchiveLimitError(f'Archive read timed out after {timeout_s:.2f}s.') from exc
                watchdog.stop()
                watchdog.raise_if_triggered(timeout_s)
                stderr_txt = stderr_col.finish()
                if rc != 0:
                    raise _classify_libarchive_error(
                        stderr_txt,
                        f'Failed to read {self.container_kind.upper()} archive',
                        returncode=rc,
                    )
                if wanted_paths is None and expected_pos != total_files:
                    raise ArchiveError(
                        f'Backend stream ended early: expected {total_files} file(s), received {expected_pos}.'
                    )
                if wanted_paths is not None and found < len(wanted_paths):
                    raise ArchiveError(
                        f'Backend stream omitted requested entries: expected {len(wanted_paths)}, received {found}.'
                    )
            except (ArchiveError, tx.ExternalChange):
                watchdog.stop()
                _kill_proc(proc)
                watchdog.raise_if_triggered(timeout_s)
                raise
            except (OSError, EOFError, ValueError, json.JSONDecodeError) as exc:
                watchdog.stop()
                _kill_proc(proc)
                watchdog.raise_if_triggered(timeout_s)
                stderr_txt = stderr_col.finish()
                if stderr_txt.strip():
                    raise _classify_libarchive_error(
                        stderr_txt,
                        f'Failed to read {self.container_kind.upper()} archive',
                    ) from exc
                raise ArchiveError(f'Corrupt {self.container_kind.upper()} worker stream: {exc}') from exc
            finally:
                watchdog.stop()
                _kill_proc(proc)
                stderr_col.finish(timeout=0.5)
                for pipe in (proc.stdout, proc.stderr):
                    if pipe is not None:
                        try:
                            pipe.close()
                        except Exception:
                            pass
            return

        # Verified bsdtar mode: stream single-pass PAX archive to stdout via stdin '@-'
        raw_in = self.path.open('rb')
        if tx._identity(os.fstat(raw_in.fileno())) != self.snapshot.identity:
            raw_in.close()
            self._cache.invalidate(self.path)
            raise tx.ExternalChange('Archive file changed on disk since it was opened.')
        proc = subprocess.Popen(
            [self._exe, '-cf', '-', '--format=pax', '@-'],
            stdin=raw_in,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=self._cflags(),
        )
        stderr_col = _BoundedStderrCollector(proc.stderr)
        watchdog = _SubprocessWatchdog(proc, timeout_s, cancel)
        early_stopped = False
        try:
            assert proc.stdout is not None
            with tarfile.open(fileobj=proc.stdout, mode='r|') as tf:
                for m in tf:
                    watchdog.raise_if_triggered(timeout_s)
                    check_cancel(cancel)
                    if m.issym() or m.islnk():
                        raise ArchiveSecurityError(f'Archive link entry refused: {m.name!r}')
                    if m.ischr() or m.isblk() or m.isfifo() or m.isdev():
                        raise ArchiveSecurityError(f'Archive special entry refused: {m.name!r}')
                    if m.isdir():
                        self._validate_stream_dir(m.name)
                        continue
                    if not m.isfile():
                        raise ArchiveSecurityError(f'Unsupported archive entry type refused: {m.name!r}')
                    try:
                        safe_path = validate_entry_path(
                            m.name, limits=self.limits, allow_leading_dot_slash=True
                        )
                    except ArchiveSecurityError as exc:
                        raise ArchiveSecurityError(f'Unsafe archive path refused: {m.name} ({exc})') from exc
                    entry = self._by_path.get(safe_path)
                    if entry is None:
                        raise ArchiveError(f'Backend emitted unexpected archive entry: {m.name!r}')
                    if entry.is_dir:
                        raise ArchiveError(f'Backend entry type mismatch for {m.name!r}: expected dir, got file.')
                    if safe_path in seen_files:
                        raise ArchiveError(f'Backend emitted duplicate archive entry: {m.name!r}')
                    seen_files.add(safe_path)
                    if wanted_paths is None:
                        if expected_pos >= total_files or expected_files[expected_pos].path != entry.path:
                            exp_name = expected_files[expected_pos].path if expected_pos < total_files else '<EOF>'
                            raise ArchiveError(
                                f'Backend entry order mismatch: expected {exp_name!r}, got {entry.path!r}.'
                            )
                        expected_pos += 1
                    if wanted_paths is not None and safe_path not in wanted_paths:
                        # Drain skipped regular entry bytes so solid archives enforce cumulative limits
                        # AND verify skipped payload matches the indexed length.
                        f_skip = tf.extractfile(m)
                        skipped_bytes = 0
                        if f_skip is not None:
                            with f_skip:
                                while True:
                                    watchdog.raise_if_triggered(timeout_s)
                                    check_cancel(cancel)
                                    chunk = f_skip.read(65536)
                                    if not chunk:
                                        break
                                    skipped_bytes += len(chunk)
                                    total_read += len(chunk)
                                    if skipped_bytes > max_entry_bytes:
                                        raise ArchiveLimitError(
                                            f'Archive entry {entry.path!r} exceeds safe size limit.'
                                        )
                                    if total_read > max_total_bytes:
                                        raise ArchiveLimitError('Archive exceeds total uncompressed size limit.')
                        if entry.size >= 0 and skipped_bytes != entry.size:
                            raise ArchiveError(
                                f'Backend payload length mismatch for skipped entry {entry.path!r}: '
                                f'indexed {entry.size} bytes, received {skipped_bytes} bytes.'
                            )
                        continue
                    f = tf.extractfile(m)
                    if f is None:
                        raise ArchiveError(f'Cannot read archive entry: {m.name!r}')
                    with f:
                        data = read_stream_bounded(f, max_entry_bytes, cancel=cancel, label=entry.path)
                    watchdog.raise_if_triggered(timeout_s)
                    if entry.size >= 0 and len(data) != entry.size:
                        raise ArchiveError(
                            f'Backend payload length mismatch for {entry.path!r}: '
                            f'indexed {entry.size} bytes, received {len(data)} bytes.'
                        )
                    self._verify_revision_or_invalidate()
                    total_read += len(data)
                    if total_read > max_total_bytes:
                        raise ArchiveLimitError('Archive exceeds total uncompressed size limit.')
                    found += 1
                    if progress is not None:
                        progress(found, total_files if wanted_paths is None else len(wanted_paths), entry.path)
                    yield entry, data
                    if stop_early_when_found and wanted_paths is not None and found >= len(wanted_paths):
                        early_stopped = True
                        break
            watchdog.raise_if_triggered(timeout_s)
            if early_stopped:
                watchdog.stop()
                _kill_proc(proc)
                return
            remaining = max(0.05, watchdog._deadline - time.monotonic())
            try:
                rc = proc.wait(timeout=remaining)
            except subprocess.TimeoutExpired as exc:
                _kill_proc(proc)
                raise ArchiveLimitError(f'Archive read timed out after {timeout_s:.2f}s.') from exc
            watchdog.stop()
            watchdog.raise_if_triggered(timeout_s)
            stderr_txt = stderr_col.finish()
            if rc != 0:
                raise _classify_libarchive_error(
                    stderr_txt,
                    f'Failed to read {self.container_kind.upper()} archive',
                    returncode=rc,
                )
            if wanted_paths is None and expected_pos != total_files:
                raise ArchiveError(
                    f'Backend stream ended early: expected {total_files} file(s), received {expected_pos}.'
                )
            if wanted_paths is not None and found < len(wanted_paths):
                raise ArchiveError(
                    f'Backend stream omitted requested entries: expected {len(wanted_paths)}, received {found}.'
                )
        except (ArchiveError, tx.ExternalChange):
            watchdog.stop()
            _kill_proc(proc)
            watchdog.raise_if_triggered(timeout_s)
            raise
        except (tarfile.TarError, OSError, EOFError, ValueError) as exc:
            watchdog.stop()
            _kill_proc(proc)
            watchdog.raise_if_triggered(timeout_s)
            stderr_txt = stderr_col.finish()
            if stderr_txt.strip():
                raise _classify_libarchive_error(stderr_txt, f'Failed to read {self.container_kind.upper()} archive') from exc
            raise ArchiveError(f'Corrupt {self.container_kind.upper()} stream: {exc}') from exc
        finally:
            watchdog.stop()
            _kill_proc(proc)
            stderr_col.finish(timeout=0.5)
            for pipe in (proc.stdout, proc.stderr):
                if pipe is not None:
                    try:
                        pipe.close()
                    except Exception:
                        pass
            try:
                raw_in.close()
            except Exception:
                pass

    def preload_entries(
        self,
        entry_paths: list[str] | tuple[str, ...],
        *,
        max_entry_bytes: int | None = None,
        cancel: Callable[[], bool] | None = None,
    ) -> dict[str, bytes]:
        check_cancel(cancel)
        self._verify_revision_or_invalidate()
        entry_cap = (
            self.limits.max_entry_bytes
            if max_entry_bytes is None
            else min(max_entry_bytes, self.limits.max_entry_bytes)
        )
        total_cap = self.limits.max_total_uncompressed
        total_read = 0
        out: dict[str, bytes] = {}
        missing: set[str] = set()
        for p in entry_paths:
            check_cancel(cancel)
            entry = self.get_entry(p)
            cached = self._cache_get(entry.path)
            if cached is not None:
                if len(cached) > entry_cap:
                    raise ArchiveLimitError(
                        f'Archive entry {entry.path!r} exceeds safe size limit ({entry_cap} bytes).'
                    )
                total_read += len(cached)
                if total_read > total_cap:
                    raise ArchiveLimitError('Archive exceeds total uncompressed size limit.')
                out[p] = cached
                out[entry.path] = cached
            else:
                missing.add(entry.path)
        if missing:
            rem_total = max(0, total_cap - total_read)
            for entry, data in self._stream_entries(
                wanted_paths=missing,
                max_entry_bytes=entry_cap,
                max_total_bytes=rem_total,
                cancel=cancel,
                progress=None,
                stop_early_when_found=True,
            ):
                check_cancel(cancel)
                self._verify_revision_or_invalidate()
                self._cache_put(entry.path, data)
                out[entry.path] = data
                out[entry.raw_name] = data
        return out

    def read_bytes(
        self,
        entry_path: str,
        *,
        max_bytes: int | None = None,
        cancel: Callable[[], bool] | None = None,
    ) -> bytes:
        check_cancel(cancel)
        self._verify_revision_or_invalidate()
        entry = self.get_entry(entry_path)
        if entry.is_dir:
            raise ArchiveError(f'Cannot read directory entry as file: {entry.path!r}')
        cap = self.limits.max_entry_bytes if max_bytes is None else min(max_bytes, self.limits.max_entry_bytes)
        cached = self._cache_get(entry.path)
        if cached is not None:
            if len(cached) > cap:
                raise ArchiveLimitError(f'Archive entry {entry.path!r} exceeds safe size limit ({cap} bytes).')
            return cached
        res = self.preload_entries([entry.path], max_entry_bytes=cap, cancel=cancel)
        if entry.path not in res:
            raise ArchiveError(f'Failed to extract entry {entry.path!r} from {self.container_kind.upper()} archive.')
        return res[entry.path]

    def iter_entries_bytes(
        self,
        *,
        max_entry_bytes: int | None = None,
        max_total_bytes: int | None = None,
        cancel: Callable[[], bool] | None = None,
        progress: Callable[[int, int, str], None] | None = None,
    ) -> Iterator[tuple[ArchiveEntry, bytes]]:
        entry_cap = (
            self.limits.max_entry_bytes
            if max_entry_bytes is None
            else min(max_entry_bytes, self.limits.max_entry_bytes)
        )
        total_cap = (
            self.limits.max_total_uncompressed
            if max_total_bytes is None
            else min(max_total_bytes, self.limits.max_total_uncompressed)
        )
        yield from self._stream_entries(
            wanted_paths=None,
            max_entry_bytes=entry_cap,
            max_total_bytes=total_cap,
            cancel=cancel,
            progress=progress,
            stop_early_when_found=False,
        )


def open_archive(
    path: Path | str,
    *,
    limits: ArchiveLimits = DEFAULT_LIMITS,
    expected_kind: str | None = None,
    cache: RevisionBoundedCache | None = None,
    cancel: Callable[[], bool] | None = None,
) -> ArchiveHandle:
    """Open an archive container read-only using the appropriate verified backend.

    Supported container kinds: 'zip', 'tar', 'gzip' (tar.gz), 'bzip2' (tar.bz2),
    'xz' (tar.xz), '7z', 'rar4', 'rar5'.
    """
    check_cancel(cancel)
    p = Path(path).resolve()
    if not p.is_file():
        raise ArchiveError(f'Archive file not found: {p}')
    snapshot = tx.Snapshot.read(p)
    magic = detect_container_signature(p)

    if expected_kind == 'zip' and magic != 'zip':
        raise ArchiveError(f'File signature ({magic}) does not match expected ZIP archive.')
    if expected_kind == 'tar' and magic not in ('tar', 'gzip', 'bzip2', 'xz'):
        raise ArchiveError(f'File signature ({magic}) does not match expected TAR archive.')
    if expected_kind == '7z' and magic != '7z':
        raise ArchiveError(f'File signature ({magic}) does not match expected 7z archive.')
    if expected_kind == 'rar' and magic not in ('rar4', 'rar5'):
        raise ArchiveError(f'File signature ({magic}) does not match expected RAR archive.')

    if magic == 'zip':
        return ZipArchiveHandle(p, snapshot, limits, cache)
    if magic in ('tar', 'gzip', 'bzip2', 'xz'):
        return TarArchiveHandle(p, snapshot, magic, limits, cache)
    if magic in ('7z', 'rar4', 'rar5'):
        return LibArchiveHandle(p, snapshot, magic, limits, cache)
    raise ArchiveUnsupportedError(f'Unsupported archive container signature: {magic}')
