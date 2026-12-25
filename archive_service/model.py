"""Shared data models, revision-aware bounded cache, and ArchiveHandle interface."""

from __future__ import annotations

import collections
import hashlib
import os
import threading
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator

import persistence as tx

from .policy import ArchiveLimits, ArchiveLimitError, DEFAULT_LIMITS, check_cancel


@dataclass(frozen=True)
class ArchiveCapabilities:
    container_kind: str              # 'zip' | 'tar' | 'tar.gz' | 'tar.bz2' | 'tar.xz' | '7z' | 'rar4' | 'rar5'
    backend_name: str                # 'stdlib.zipfile' | 'stdlib.tarfile' | 'libarchive.ctypes' | 'libarchive.bsdtar'
    backend_version: str
    random_access: bool
    selective_read: bool
    writable: bool
    convertible_targets: tuple[str, ...]
    is_solid: bool = False
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class ArchiveEntry:
    raw_name: str
    path: str
    is_dir: bool
    size: int                        # -1 if unknown from listing
    packed_size: int                 # -1 if unknown
    entry_type: str                  # 'file' | 'dir'
    mtime: float | None
    index: int
    digest_sha256: str | None = None


@dataclass(frozen=True)
class ArchiveDiagnostic:
    code: str
    severity: str                    # 'error' | 'warning' | 'info'
    entry: str
    message: str


def _cache_path_key(path: Path | str) -> str:
    return os.path.normcase(str(Path(path).resolve(strict=False)))


class RevisionBoundedCache:
    """Thread-safe LRU byte cache keyed by (normalized_path, snapshot_digest, entry_path).

    Automatically isolates cached resources per file revision so stale data can never
    be returned after an on-disk modification or replacement.
    """

    def __init__(
        self,
        max_entries: int = DEFAULT_LIMITS.max_cache_entries,
        max_bytes: int = DEFAULT_LIMITS.max_cache_bytes,
    ):
        self._max_entries = max(0, int(max_entries))
        self._max_bytes = max(0, int(max_bytes))
        self._lock = threading.Lock()
        self._entries: collections.OrderedDict[tuple[str, bytes, str], bytes] = collections.OrderedDict()
        self._total_bytes = 0

    @property
    def max_entries(self) -> int:
        return self._max_entries

    @property
    def max_bytes(self) -> int:
        return self._max_bytes

    def get(self, snapshot: tx.Snapshot, entry_path: str) -> bytes | None:
        key = (_cache_path_key(snapshot.path), snapshot.digest, entry_path)
        with self._lock:
            data = self._entries.get(key)
            if data is None:
                return None
            self._entries.move_to_end(key)
            return data

    def put(self, snapshot: tx.Snapshot, entry_path: str, data: bytes) -> None:
        size = len(data)
        if self._max_entries <= 0 or self._max_bytes <= 0 or size > self._max_bytes:
            return
        key = (_cache_path_key(snapshot.path), snapshot.digest, entry_path)
        with self._lock:
            old = self._entries.pop(key, None)
            if old is not None:
                self._total_bytes -= len(old)
            while (len(self._entries) >= self._max_entries) or (
                self._total_bytes + size > self._max_bytes and self._entries
            ):
                _, evicted = self._entries.popitem(last=False)
                self._total_bytes -= len(evicted)
            self._entries[key] = data
            self._total_bytes += size

    def invalidate(self, path: Path | str) -> int:
        target = _cache_path_key(path)
        with self._lock:
            stale = [k for k in self._entries if k[0] == target]
            for k in stale:
                self._total_bytes -= len(self._entries.pop(k))
            return len(stale)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._total_bytes = 0

    @property
    def total_bytes(self) -> int:
        with self._lock:
            return self._total_bytes

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


DEFAULT_CACHE = RevisionBoundedCache()


class ArchiveHandle(ABC):
    """Unified read-only handle over a verified archive container snapshot."""

    def __init__(
        self,
        path: Path,
        snapshot: tx.Snapshot,
        container_kind: str,
        capabilities: ArchiveCapabilities,
        limits: ArchiveLimits,
        cache: RevisionBoundedCache | None = None,
    ):
        self.path = path
        self.snapshot = snapshot
        self.container_kind = container_kind
        self.capabilities = capabilities
        self.limits = limits
        if limits.max_cache_entries <= 0 or limits.max_cache_bytes <= 0:
            # Explicit cache opt-out: never read or populate any cache.
            self._cache_enabled = False
            self._cache = cache if cache is not None else DEFAULT_CACHE
        elif cache is not None:
            self._cache_enabled = True
            self._cache = cache
        elif (
            limits.max_cache_entries < DEFAULT_CACHE.max_entries
            or limits.max_cache_bytes < DEFAULT_CACHE.max_bytes
        ):
            # Stricter caller limits must not bypass enforcement via the global cache.
            self._cache_enabled = True
            self._cache = RevisionBoundedCache(limits.max_cache_entries, limits.max_cache_bytes)
        else:
            self._cache_enabled = True
            self._cache = DEFAULT_CACHE
        self._diagnostics: list[ArchiveDiagnostic] = []
        self._entries: tuple[ArchiveEntry, ...] = ()
        self._by_path: dict[str, ArchiveEntry] = {}
        self.comment: bytes = b''
        self.entry_comments: dict[str, bytes] = {}

    def _verify_revision_or_invalidate(self) -> None:
        """Verify the backing file still matches this handle's snapshot; invalidate cache on mismatch."""
        try:
            self.snapshot.verify()
        except tx.ExternalChange:
            self._cache.invalidate(self.path)
            raise
        except OSError as exc:
            self._cache.invalidate(self.path)
            raise tx.ExternalChange(f'Archive file no longer matches loaded revision: {exc}') from exc

    def _cache_get(self, entry_path: str) -> bytes | None:
        if not self._cache_enabled:
            return None
        return self._cache.get(self.snapshot, entry_path)

    def _cache_put(self, entry_path: str, data: bytes) -> None:
        if not self._cache_enabled:
            return
        if len(data) > self.limits.max_cache_bytes:
            return
        self._cache.put(self.snapshot, entry_path, data)

    def verify_unchanged(self) -> None:
        self._verify_revision_or_invalidate()

    def entries(self) -> tuple[ArchiveEntry, ...]:
        return self._entries

    def diagnostics(self) -> tuple[ArchiveDiagnostic, ...]:
        return tuple(self._diagnostics)

    def get_entry(self, entry_path: str) -> ArchiveEntry:
        if entry_path in self._by_path:
            return self._by_path[entry_path]
        # Accept raw_name lookup as well
        for e in self._entries:
            if e.raw_name == entry_path:
                return e
        raise KeyError(f'Archive entry not found: {entry_path!r}')

    @abstractmethod
    def read_bytes(
        self,
        entry_path: str,
        *,
        max_bytes: int | None = None,
        cancel: Callable[[], bool] | None = None,
    ) -> bytes:
        """Read one regular file entry as bytes with strict actual-size limits."""

    def preload_entries(
        self,
        entry_paths: list[str] | tuple[str, ...],
        *,
        max_entry_bytes: int | None = None,
        cancel: Callable[[], bool] | None = None,
    ) -> dict[str, bytes]:
        """Read multiple entries efficiently (single-pass on sequential/solid archives)."""
        check_cancel(cancel)
        self._verify_revision_or_invalidate()
        entry_cap = (
            self.limits.max_entry_bytes
            if max_entry_bytes is None
            else min(max_entry_bytes, self.limits.max_entry_bytes)
        )
        total_read = 0
        out: dict[str, bytes] = {}
        for p in entry_paths:
            check_cancel(cancel)
            data = self.read_bytes(p, max_bytes=entry_cap, cancel=cancel)
            if len(data) > entry_cap:
                raise ArchiveLimitError(f'Archive entry {p!r} exceeds safe size limit ({entry_cap} bytes).')
            total_read += len(data)
            if total_read > self.limits.max_total_uncompressed:
                raise ArchiveLimitError('Archive exceeds total uncompressed size limit.')
            out[p] = data
        return out

    def entry_digest(
        self,
        entry_path: str,
        *,
        max_bytes: int | None = None,
        cancel: Callable[[], bool] | None = None,
    ) -> str:
        """Return SHA-256 hex digest of an entry."""
        data = self.read_bytes(entry_path, max_bytes=max_bytes, cancel=cancel)
        return hashlib.sha256(data).hexdigest()

    @abstractmethod
    def iter_entries_bytes(
        self,
        *,
        max_entry_bytes: int | None = None,
        max_total_bytes: int | None = None,
        cancel: Callable[[], bool] | None = None,
        progress: Callable[[int, int, str], None] | None = None,
    ) -> Iterator[tuple[ArchiveEntry, bytes]]:
        """Yield (ArchiveEntry, bytes) for every regular file in archive order."""

    def close(self) -> None:
        """Release any open underlying handles."""

    def open_session(self, *, verify_mode: str = 'pinned'):
        """Return a revision-pinned ArchiveSession wrapping this handle (caller owns handle lifecycle)."""
        from .session import ArchiveSession

        return ArchiveSession(self, owns_handle=False, verify_mode=verify_mode)

    def __enter__(self) -> ArchiveHandle:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()
