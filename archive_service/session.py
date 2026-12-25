"""Revision-pinned read-only archive sessions for fast preview and batch resource access.

Preserves Milestone 1 revision guarantees without re-hashing the full archive on every
warm page read:

- At session open, a full streaming SHA-256 persistence.Snapshot is already bound to the
  underlying ArchiveHandle.
- A kernel change-stamp (st_dev, st_ino, st_size, st_mtime_ns, fstat st_ctime_ns) is
  recorded from an open file descriptor whose path identity matches Snapshot.identity.
  On POSIX, fstat st_ctime_ns is inode ctime; on Windows NTFS, fstat st_ctime_ns is
  ChangeTime (advancing even on same-size in-place overwrites followed by os.utime()).
- For random-access ZIP and uncompressed TAR containers, a read-only file handle and
  parsed container index remain pinned under an RLock so repeated page reads avoid
  repeatedly reopening the file and re-parsing the Central Directory.
- Any identity/stamp mismatch or OSError immediately invalidates the cache, marks the
  session stale, releases pinned handles, and raises persistence.ExternalChange.
- Callers entering a write/publication boundary must still call verify_full() (or use
  verify_mode='strict') to execute a full streaming SHA-256 check.
"""

from __future__ import annotations

import os
import stat
import sys
import tarfile
import threading
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator

import persistence as tx

from .backends import TarArchiveHandle, ZipArchiveHandle, open_archive
from .model import ArchiveEntry, ArchiveHandle, RevisionBoundedCache
from .policy import (
    ArchiveError,
    ArchiveLimitError,
    ArchiveLimits,
    ArchiveUnsupportedError,
    DEFAULT_LIMITS,
    check_cancel,
    read_stream_bounded,
)


def _kernel_stamp(st: os.stat_result) -> tuple[int, int, int, int, int]:
    return (
        int(st.st_dev),
        int(st.st_ino),
        int(st.st_size),
        int(st.st_mtime_ns),
        int(getattr(st, 'st_ctime_ns', 0) or 0),
    )


@dataclass
class SessionStats:
    """Lightweight counters for benchmarking and verifying session caching behavior."""

    cache_hits: int = 0
    cache_misses: int = 0
    pinned_verifications: int = 0
    full_hash_verifications: int = 0


class ArchiveSession:
    """Thread-safe, revision-pinned read-only session over an ArchiveHandle."""

    def __init__(
        self,
        handle: ArchiveHandle,
        *,
        owns_handle: bool = False,
        verify_mode: str = 'pinned',
    ):
        if verify_mode not in ('pinned', 'strict'):
            raise ValueError(f'Invalid verify_mode: {verify_mode!r}')
        self.handle = handle
        self.path: Path = handle.path
        self.snapshot: tx.Snapshot = handle.snapshot
        self.limits: ArchiveLimits = handle.limits
        self.verify_mode: str = verify_mode
        self._owns_handle = owns_handle
        self._lock = threading.RLock()
        self._closed = False
        self._stale = False
        self._pinned_raw_f = None
        self._pinned_zf: zipfile.ZipFile | None = None
        self._pinned_tf: tarfile.TarFile | None = None
        self._kernel_stamp: tuple[int, int, int, int, int] = (0, 0, 0, 0, 0)
        self._fast_verify_supported = False
        self.stats = SessionStats()

        self._bind_pinned_handle()

    def _bind_pinned_handle(self) -> None:
        start = self.path.lstat()
        if not stat.S_ISREG(start.st_mode) or tx._identity(start) != self.snapshot.identity:
            self.handle._cache.invalidate(self.path)
            raise tx.ExternalChange('Archive file changed on disk before session could be pinned.')

        raw_f = self.path.open('rb')
        try:
            fst = os.fstat(raw_f.fileno())
            if tx._identity(fst) != self.snapshot.identity:
                raw_f.close()
                self.handle._cache.invalidate(self.path)
                raise tx.ExternalChange('Archive file changed on disk while pinning session.')
            stamp = _kernel_stamp(fst)
            self._kernel_stamp = stamp
            # On Windows Python < 3.12, fstat().st_ctime_ns reports CreationTime rather than NTFS ChangeTime,
            # so same-size in-place overwrites with restored mtime would not advance it; fall back to full SHA-256.
            self._fast_verify_supported = stamp[4] > 0 and not (os.name == 'nt' and sys.version_info < (3, 12))

            end = self.path.lstat()
            if not stat.S_ISREG(end.st_mode) or tx._identity(end) != self.snapshot.identity:
                raw_f.close()
                self.handle._cache.invalidate(self.path)
                raise tx.ExternalChange('Archive file changed on disk while pinning session.')

            if isinstance(self.handle, ZipArchiveHandle):
                self._pinned_raw_f = raw_f
                self._pinned_zf = zipfile.ZipFile(raw_f, 'r')
            elif isinstance(self.handle, TarArchiveHandle) and self.handle.container_kind == 'tar':
                self._pinned_raw_f = raw_f
                self._pinned_tf = tarfile.open(fileobj=raw_f, mode='r:')
            else:
                raw_f.close()
        except (tx.ExternalChange, ArchiveError):
            self._release_pinned()
            raise
        except Exception as exc:
            self._release_pinned()
            raise ArchiveError(f'Failed to pin archive session: {exc}') from exc

    def _release_pinned(self) -> None:
        for obj in (self._pinned_zf, self._pinned_tf, self._pinned_raw_f):
            if obj is not None:
                try:
                    obj.close()
                except Exception:
                    pass
        self._pinned_zf = None
        self._pinned_tf = None
        self._pinned_raw_f = None

    def _invalidate_and_raise(self, msg: str, cause: BaseException | None = None) -> None:
        self._stale = True
        self.handle._cache.invalidate(self.path)
        self._release_pinned()
        if cause is not None:
            raise tx.ExternalChange(msg) from cause
        raise tx.ExternalChange(msg)

    def _ensure_open(self) -> None:
        if self._closed:
            raise ArchiveError('Archive session is closed.')
        if self._stale:
            raise tx.ExternalChange('Archive session is stale because the file changed on disk.')

    def _verify_pinned_revision(self) -> None:
        self._ensure_open()
        if self.verify_mode == 'strict' or not self._fast_verify_supported:
            self.verify_full()
            return
        try:
            lst = self.path.lstat()
        except OSError as exc:
            self._invalidate_and_raise(f'Archive file no longer accessible: {exc}', exc)
        if not stat.S_ISREG(lst.st_mode) or tx._identity(lst) != self.snapshot.identity:
            self._invalidate_and_raise('Archive file changed on disk since session was opened.')

        if self._pinned_raw_f is not None:
            try:
                fst = os.fstat(self._pinned_raw_f.fileno())
            except OSError as exc:
                self._invalidate_and_raise(f'Pinned archive handle invalid: {exc}', exc)
            if (int(lst.st_dev), int(lst.st_ino)) != (self._kernel_stamp[0], self._kernel_stamp[1]):
                self._invalidate_and_raise('Archive file was replaced on disk since session was opened.')
            if _kernel_stamp(fst) != self._kernel_stamp:
                self._invalidate_and_raise('Archive file contents or metadata changed on disk since session was opened.')
        else:
            try:
                with self.path.open('rb') as probe_f:
                    fst = os.fstat(probe_f.fileno())
            except OSError as exc:
                self._invalidate_and_raise(f'Archive file no longer accessible: {exc}', exc)
            if tx._identity(fst) != self.snapshot.identity or _kernel_stamp(fst) != self._kernel_stamp:
                self._invalidate_and_raise('Archive file contents or metadata changed on disk since session was opened.')

        self.stats.pinned_verifications += 1

    def verify_full(self) -> None:
        """Execute a full streaming SHA-256 verification against the pinned Snapshot."""
        with self._lock:
            self._ensure_open()
            self.stats.full_hash_verifications += 1
            try:
                self.handle.verify_unchanged()
            except tx.ExternalChange:
                self._stale = True
                self._release_pinned()
                raise

    @property
    def is_closed(self) -> bool:
        return self._closed

    @property
    def is_stale(self) -> bool:
        return self._stale

    @property
    def capabilities(self):
        return self.handle.capabilities

    @property
    def container_kind(self) -> str:
        return self.handle.container_kind

    def entries(self) -> tuple[ArchiveEntry, ...]:
        return self.handle.entries()

    def get_entry(self, entry_path: str) -> ArchiveEntry:
        return self.handle.get_entry(entry_path)

    def diagnostics(self):
        return self.handle.diagnostics()

    def read_bytes(
        self,
        entry_path: str,
        *,
        max_bytes: int | None = None,
        cancel: Callable[[], bool] | None = None,
    ) -> bytes:
        """Read one regular file entry using the pinned handle and revision-keyed cache."""
        check_cancel(cancel)
        with self._lock:
            self._verify_pinned_revision()
            entry = self.handle.get_entry(entry_path)
            if entry.is_dir:
                raise ArchiveError(f'Cannot read directory entry as file: {entry.path!r}')
            cap = (
                self.limits.max_entry_bytes
                if max_bytes is None
                else min(max_bytes, self.limits.max_entry_bytes)
            )
            if entry.size >= 0 and entry.size > cap:
                raise ArchiveLimitError(
                    f'Archive entry {entry.path!r} exceeds safe size limit ({cap} bytes).'
                )
            cached = self.handle._cache_get(entry.path)
            if cached is not None:
                if len(cached) > cap:
                    raise ArchiveLimitError(
                        f'Archive entry {entry.path!r} exceeds safe size limit ({cap} bytes).'
                    )
                self.stats.cache_hits += 1
                return cached

            self.stats.cache_misses += 1
            if self._pinned_zf is not None and isinstance(self.handle, ZipArchiveHandle):
                zi = self.handle._info_by_path[entry.path]
                try:
                    with self._pinned_zf.open(zi, 'r') as stream:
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
                except (zipfile.BadZipFile, RuntimeError, OSError, ValueError) as exc:
                    raise ArchiveError(f'Corrupt ZIP entry {entry.path!r}: {exc}') from exc
                self._verify_pinned_revision()
                self.handle._cache_put(entry.path, data)
                return data

            if self._pinned_tf is not None and isinstance(self.handle, TarArchiveHandle):
                try:
                    member = self._pinned_tf.getmember(entry.raw_name)
                    f = self._pinned_tf.extractfile(member)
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
                self._verify_pinned_revision()
                self.handle._cache_put(entry.path, data)
                return data

            # Sequential/solid/compressed archives delegate to handle (which enforces bounds & caching).
            data = self.handle.read_bytes(entry.path, max_bytes=cap, cancel=cancel)
            self._verify_pinned_revision()
            return data

    def preload_entries(
        self,
        entry_paths: list[str] | tuple[str, ...],
        *,
        max_entry_bytes: int | None = None,
        cancel: Callable[[], bool] | None = None,
    ) -> dict[str, bytes]:
        """Preload multiple entries while respecting cache/memory limits and cancellation."""
        check_cancel(cancel)
        with self._lock:
            self._verify_pinned_revision()
            entry_cap = (
                self.limits.max_entry_bytes
                if max_entry_bytes is None
                else min(max_entry_bytes, self.limits.max_entry_bytes)
            )
            total_cap = self.limits.max_total_uncompressed
            out: dict[str, bytes] = {}
            missing: list[str] = []
            total_read = 0
            for p in entry_paths:
                check_cancel(cancel)
                entry = self.handle.get_entry(p)
                if entry.is_dir:
                    continue
                cached = self.handle._cache_get(entry.path)
                if cached is not None:
                    if len(cached) > entry_cap:
                        raise ArchiveLimitError(
                            f'Archive entry {entry.path!r} exceeds safe size limit ({entry_cap} bytes).'
                        )
                    total_read += len(cached)
                    if total_read > total_cap:
                        raise ArchiveLimitError('Archive exceeds total uncompressed size limit.')
                    self.stats.cache_hits += 1
                    out[p] = cached
                    out[entry.path] = cached
                else:
                    missing.append(entry.path)

            if not missing:
                return out

            if self._pinned_zf is not None or self._pinned_tf is not None:
                for mp in missing:
                    check_cancel(cancel)
                    data = self.read_bytes(mp, max_bytes=entry_cap, cancel=cancel)
                    total_read += len(data)
                    if total_read > total_cap:
                        raise ArchiveLimitError('Archive exceeds total uncompressed size limit.')
                    out[mp] = data
            else:
                # Single-pass preload on sequential/solid archives via handle.preload_entries
                loaded = self.handle.preload_entries(missing, max_entry_bytes=entry_cap, cancel=cancel)
                for mp in missing:
                    if mp in loaded:
                        data = loaded[mp]
                        self.stats.cache_misses += 1
                        total_read += len(data)
                        if total_read > total_cap:
                            raise ArchiveLimitError('Archive exceeds total uncompressed size limit.')
                        out[mp] = data
            return out

    def preload_window(
        self,
        entry_paths: list[str] | tuple[str, ...],
        *,
        center_index: int = 0,
        ahead: int = 4,
        behind: int = 1,
        max_entry_bytes: int | None = None,
        cancel: Callable[[], bool] | None = None,
    ) -> dict[str, bytes]:
        """Preload a bounded sliding window around center_index for smooth page navigation."""
        if not entry_paths:
            return {}
        n = len(entry_paths)
        idx = max(0, min(int(center_index), n - 1))
        lo = max(0, idx - max(0, int(behind)))
        hi = min(n, idx + max(0, int(ahead)) + 1)
        window = list(entry_paths[lo:hi])
        # Respect cache budget so huge windows don't thrash the LRU cache.
        if self.handle._cache_enabled and self.limits.max_cache_entries > 0:
            window = window[: self.limits.max_cache_entries]
        return self.preload_entries(window, max_entry_bytes=max_entry_bytes, cancel=cancel)

    def iter_entries_bytes(
        self,
        *,
        max_entry_bytes: int | None = None,
        max_total_bytes: int | None = None,
        cancel: Callable[[], bool] | None = None,
        progress: Callable[[int, int, str], None] | None = None,
    ) -> Iterator[tuple[ArchiveEntry, bytes]]:
        with self._lock:
            self._verify_pinned_revision()
            yield from self.handle.iter_entries_bytes(
                max_entry_bytes=max_entry_bytes,
                max_total_bytes=max_total_bytes,
                cancel=cancel,
                progress=progress,
            )

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._release_pinned()
            if self._owns_handle:
                self.handle.close()

    def __enter__(self) -> ArchiveSession:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


def open_archive_session(
    path: Path | str,
    *,
    limits: ArchiveLimits = DEFAULT_LIMITS,
    expected_kind: str | None = None,
    cache: RevisionBoundedCache | None = None,
    cancel: Callable[[], bool] | None = None,
    verify_mode: str = 'pinned',
) -> ArchiveSession:
    """Open an archive and return a revision-pinned read-only ArchiveSession."""
    handle = open_archive(
        path,
        limits=limits,
        expected_kind=expected_kind,
        cache=cache,
        cancel=cancel,
    )
    try:
        return ArchiveSession(handle, owns_handle=True, verify_mode=verify_mode)
    except Exception:
        handle.close()
        raise
