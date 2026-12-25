"""Lossless comic archive conversion with independent ordered digest verification.

Supported routes:
  - CBR / CB7 / CBT / CBZ  ->  CBZ (ZIP)
  - CBR / CB7 / CBZ / CBT  ->  CBT (uncompressed PAX TAR)

Explicitly refused:
  - Target 'cbr' (proprietary RAR creation is not supported)
  - Target 'cb7' (direct 7z writing is deferred until backend reliability & licensing warrant it)

Publication boundary:
  Cooperative directory locking serializes cooperating writers only; it does not
  prevent arbitrary external or same-user privileged processes from modifying
  paths. Destination approvals bind the intended destination namespace (never
  following a symlink or reparse point on the destination leaf) and the parent
  directory identity. Verified candidate archives are bound to a snapshot before
  and after independent verification, revalidated after backup publication and
  directly before the irreversible atomic replacement / no-replace link (the
  cancellation point of no return). Once the atomic link or replacement
  succeeds, the output is treated as committed: subsequent synchronization or
  post-publish check faults are reported as committed outcomes with warnings
  rather than safe-to-retry failures.
"""

from __future__ import annotations

import hashlib
import io
import os
import stat
import tarfile
import time
import unicodedata
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping

import persistence as tx

from .backends import open_archive
from .policy import (
    ArchiveError,
    ArchiveLimitError,
    ArchiveLimits,
    ArchiveSecurityError,
    ArchiveUnsupportedError,
    DEFAULT_LIMITS,
    check_cancel,
)

SUPPORTED_CONVERSION_TARGETS = ('cbz', 'cbt')
_COMPRESSED_IMG_EXTS = ('.jpg', '.jpeg', '.png', '.webp', '.gif', '.avif')

NON_PRESERVED_CONTAINER_NOTES = (
    'Compression method, solid compression blocks, entry/archive comments, '
    'filesystem permissions/ownership, extra header fields, and container-specific '
    'timestamps may differ after conversion. All regular file bytes, page order, '
    'ComicInfo.xml, Unicode filenames, and directory structure are preserved byte-for-byte.'
)


@dataclass(frozen=True)
class ConversionResult:
    source: Path
    destination: Path | None
    source_format: str
    target_format: str
    status: str  # 'converted' | 'refused' | 'failed' | 'cancelled'
    entry_count: int = 0
    total_bytes: int = 0
    backup_path: Path | None = None
    elapsed_ms: float = 0.0
    message: str = ''
    source_unchanged: bool = True
    non_preserved_notes: str = NON_PRESERVED_CONTAINER_NOTES
    manifest_digest: str = ''
    committed: bool = False
    warning: str = ''


@dataclass(frozen=True)
class BatchConversionItem:
    index: int
    source: Path
    destination: Path
    target_format: str
    source_snapshot: tx.Snapshot | None
    dest_snapshot: tx.Snapshot | None
    require_absent_dest: bool
    overwrite: bool
    error: str = ''
    dest_parent_id: tuple[int, int] | None = None


@dataclass(frozen=True)
class BatchConversionPlan:
    target_format: str
    items: tuple[BatchConversionItem, ...]
    conflicts: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return not self.conflicts


def _is_link_or_reparse(path: Path) -> bool:
    """Return True if path is a symbolic link (including dangling) or Windows reparse point."""
    try:
        lst = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(lst.st_mode):
        return True
    reparse_flag = getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0)
    attrs = getattr(lst, 'st_file_attributes', 0)
    return bool(reparse_flag and (attrs & reparse_flag))


def _dir_identity(path: Path) -> tuple[int, int] | None:
    """Return (st_dev, st_ino) for a real directory (never following a symlink/reparse point)."""
    try:
        lst = os.lstat(path)
    except OSError:
        return None
    if not stat.S_ISDIR(lst.st_mode) or _is_link_or_reparse(path):
        return None
    return (int(lst.st_dev), int(lst.st_ino))


def _bind_destination_path(raw_dst: Path | str) -> tuple[Path, tuple[int, int] | None]:
    """Bind a destination to its intended namespace without following a leaf symlink.

    Resolves only the parent directory so a dangling or live symlink at the
    destination leaf can never redirect checks or publication to another path.
    """
    p = Path(os.path.abspath(os.fspath(raw_dst)))
    if not p.name or p.name in ('.', '..'):
        raise ArchiveSecurityError(f'Unsafe destination path: {raw_dst!r}')
    if _is_link_or_reparse(p):
        raise ArchiveSecurityError(
            f'Destination path is a symbolic link or reparse point; refusing redirection: {p.name!r}'
        )
    if os.path.lexists(p.parent) and _is_link_or_reparse(p.parent):
        raise ArchiveSecurityError(
            f'Destination parent directory is a symbolic link or reparse point: {p.parent}'
        )
    parent = p.parent.resolve(strict=False)
    if os.path.lexists(parent) and _is_link_or_reparse(parent):
        raise ArchiveSecurityError(
            f'Destination parent directory is a symbolic link or reparse point: {parent}'
        )
    bound_dst = parent / p.name
    if _is_link_or_reparse(bound_dst):
        raise ArchiveSecurityError(
            f'Destination path is a symbolic link or reparse point; refusing redirection: {bound_dst.name!r}'
        )
    return bound_dst, _dir_identity(parent)


def _verify_destination_namespace(dst: Path, expected_parent_id: tuple[int, int] | None) -> None:
    """Reject newly introduced links, reparse points, or parent-directory substitution."""
    if _is_link_or_reparse(dst):
        raise ArchiveSecurityError(
            f'Destination path became a symbolic link or reparse point: {dst.name!r}'
        )
    parent = dst.parent
    if _is_link_or_reparse(parent):
        raise ArchiveSecurityError(
            f'Destination parent directory became a symbolic link or reparse point: {parent}'
        )
    try:
        resolved_parent = parent.resolve(strict=True)
    except OSError as exc:
        raise tx.ExternalChange(f'Destination parent directory is no longer accessible: {exc}') from exc
    if os.path.normcase(str(resolved_parent)) != os.path.normcase(str(parent)):
        raise ArchiveSecurityError(
            f'Destination parent directory path changed or contains a symlink: {parent}'
        )
    if expected_parent_id is not None:
        cur_id = _dir_identity(parent)
        if cur_id != expected_parent_id:
            raise tx.ExternalChange(
                f'Destination parent directory was substituted ({parent}); refusing publication.'
            )


def _norm_path_key(path: Path) -> str:
    resolved = path.resolve(strict=False)
    return unicodedata.normalize('NFC', os.path.normcase(str(resolved))).casefold()


def _abs_path_key(path: Path) -> str:
    return unicodedata.normalize('NFC', os.path.normcase(str(path.absolute()))).casefold()


def _path_alias_keys(path: Path) -> set[tuple[str, object]]:
    """Return path and filesystem-identity keys detecting aliases, links, and case collisions."""
    keys: set[tuple[str, object]] = {
        ('norm', _norm_path_key(path)),
        ('abs', _abs_path_key(path)),
    }
    try:
        st = os.stat(path)
        keys.add(('ino', (int(st.st_dev), int(st.st_ino))))
    except OSError:
        pass
    try:
        lst = os.lstat(path)
        keys.add(('lino', (int(lst.st_dev), int(lst.st_ino))))
    except OSError:
        pass
    return keys


def _verify_snapshot_scope(snap: tx.Snapshot, target: Path, label: str) -> None:
    """Reject approval snapshots whose recorded path does not correspond to target."""
    if not isinstance(snap, tx.Snapshot):
        raise ArchiveError(f'Invalid {label} approval snapshot.')
    if label == 'destination':
        if _is_link_or_reparse(target) or _is_link_or_reparse(snap.path):
            raise ArchiveSecurityError(
                f'Destination approval snapshot or target is a symbolic link or reparse point: {target.name!r}'
            )
        snap_parent = os.path.normcase(str(snap.path.parent.resolve(strict=False)))
        tgt_parent = os.path.normcase(str(target.parent.resolve(strict=False)))
        if snap_parent != tgt_parent or os.path.normcase(snap.path.name) != os.path.normcase(target.name):
            raise ArchiveError(
                f'Destination approval snapshot path mismatch: '
                f'approved {snap.path.name!r} does not match {target.name!r}.'
            )
        return
    snap_norm = os.path.normcase(str(snap.path.resolve(strict=False)))
    tgt_norm = os.path.normcase(str(target.resolve(strict=False)))
    if snap_norm != tgt_norm:
        raise ArchiveError(
            f'{label.capitalize()} approval snapshot path mismatch: '
            f'approved {snap.path.name!r} does not match {target.name!r}.'
        )
    snap_abs = os.path.normcase(str(snap.path.absolute()))
    tgt_abs = os.path.normcase(str(target.absolute()))
    if snap_abs != tgt_abs:
        # Both must refer to the same canonical target and, if present, the same file object.
        if os.path.lexists(snap.path) and os.path.lexists(target):
            try:
                if not os.path.samefile(snap.path, target):
                    raise ArchiveError(
                        f'{label.capitalize()} approval snapshot does not refer to {target.name!r}.'
                    )
            except OSError as exc:
                raise ArchiveError(
                    f'Cannot verify {label} approval snapshot scope for {target.name!r}: {exc}'
                ) from exc


def _manifest_digest(manifest: list[tuple[str, str, int, str]]) -> str:
    h = hashlib.sha256()
    for kind, path, size, sha in manifest:
        h.update(f'{kind}\0{path}\0{size}\0{sha}\n'.encode('utf-8'))
    return h.hexdigest()


def _normalize_dir_name(name: str) -> str:
    return name if name.endswith('/') else name + '/'


def _verify_output_independent(
    tmp_path: Path,
    target_format: str,
    expected_manifest: list[tuple[str, str, int, str]],
    limits: ArchiveLimits,
) -> None:
    """Reopen the candidate archive using stdlib zipfile/tarfile and verify ordered directories and file digests."""
    got_manifest: list[tuple[str, str, int, str]] = []
    if target_format == 'cbz':
        with zipfile.ZipFile(tmp_path, 'r') as zf:
            bad = zf.testzip()
            if bad is not None:
                raise ArchiveError(f'Converted CBZ failed CRC check at {bad!r}')
            for zi in zf.infolist():
                if zi.is_dir():
                    got_manifest.append(('dir', _normalize_dir_name(zi.filename), 0, ''))
                    continue
                if zi.file_size > limits.max_entry_bytes:
                    raise ArchiveError(f'Converted CBZ entry exceeds size limit: {zi.filename!r}')
                data = zf.read(zi)
                got_manifest.append(('file', zi.filename, len(data), hashlib.sha256(data).hexdigest()))
    elif target_format == 'cbt':
        with tarfile.open(tmp_path, 'r:') as tf:
            for m in tf.getmembers():
                if m.isdir():
                    got_manifest.append(('dir', _normalize_dir_name(m.name), 0, ''))
                    continue
                if not m.isfile():
                    continue
                f = tf.extractfile(m)
                if f is None:
                    raise ArchiveError(f'Cannot read converted CBT entry: {m.name!r}')
                with f:
                    data = f.read()
                got_manifest.append(('file', m.name, len(data), hashlib.sha256(data).hexdigest()))
    else:
        raise ArchiveUnsupportedError(f'Unsupported conversion target format: {target_format!r}')

    if got_manifest != expected_manifest:
        if len(got_manifest) != len(expected_manifest):
            raise ArchiveError(
                f'Converted archive entry count mismatch: expected {len(expected_manifest)}, got {len(got_manifest)}'
            )
        for (ek, ep, es, eh), (gk, gp, gs, gh) in zip(expected_manifest, got_manifest):
            if (ek, ep, es, eh) != (gk, gp, gs, gh):
                raise ArchiveError(
                    f'Converted archive content/order mismatch at ({ek}, {ep!r}) vs ({gk}, {gp!r})'
                )


def _publish_no_replace(tmp_path: Path, dst_path: Path) -> None:
    """Atomically publish tmp_path to dst_path only if dst_path does not exist.

    On POSIX, links directly within the opened parent directory fd (O_NOFOLLOW)
    to prevent leaf/parent symlink redirection. Directory synchronization
    intentionally runs AFTER the caller marks publication as committed so a
    post-commit sync error is reported as a committed warning rather than a
    safe-to-retry failure.
    """
    if _is_link_or_reparse(dst_path):
        raise ArchiveSecurityError(
            f'Destination path is a symbolic link or reparse point: {dst_path.name!r}'
        )
    if os.name == 'nt':
        # Windows os.rename fails atomically when destination already exists.
        os.rename(tmp_path, dst_path)
    else:
        dir_flags = os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0) | getattr(os, 'O_NOFOLLOW', 0)
        dir_fd = os.open(dst_path.parent, dir_flags)
        try:
            os.link(
                tmp_path.name,
                dst_path.name,
                src_dir_fd=dir_fd,
                dst_dir_fd=dir_fd,
                follow_symlinks=False,
            )
            try:
                os.unlink(tmp_path.name, dir_fd=dir_fd)
            except OSError:
                pass
        finally:
            os.close(dir_fd)


def _replace_in_bound_dir(tmp_path: Path, dst_path: Path, expected_parent_id: tuple[int, int] | None) -> None:
    """Atomically replace dst_path with tmp_path while verifying bound parent directory identity."""
    if os.name == 'nt':
        if _is_link_or_reparse(dst_path) or _is_link_or_reparse(tmp_path):
            raise ArchiveSecurityError('Symbolic link or reparse point detected at publication boundary.')
        os.replace(tmp_path, dst_path)
        return
    dir_flags = os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0) | getattr(os, 'O_NOFOLLOW', 0)
    dir_fd = os.open(dst_path.parent, dir_flags)
    try:
        if expected_parent_id is not None:
            fst = os.fstat(dir_fd)
            if (int(fst.st_dev), int(fst.st_ino)) != expected_parent_id:
                raise tx.ExternalChange(
                    f'Destination parent directory was substituted ({dst_path.parent}); refusing replacement.'
                )
        os.replace(tmp_path.name, dst_path.name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
    finally:
        os.close(dir_fd)


class _BoundedTempWriter:
    """Binary file wrapper enforcing actual physical temporary output size (including headers/padding)."""

    def __init__(self, path: Path, max_bytes: int):
        self._max_bytes = max(0, int(max_bytes))
        self._fh = path.open('wb')
        self._peak = 0

    def _check_pos(self, end_pos: int) -> None:
        if end_pos > self._peak:
            self._peak = end_pos
        if self._peak > self._max_bytes:
            raise ArchiveLimitError(
                f'Temporary archive exceeded max_temp_bytes limit ({self._max_bytes} bytes).'
            )

    def write(self, data) -> int:
        pos = self._fh.tell()
        n = len(data)
        self._check_pos(pos + n)
        written = self._fh.write(data)
        self._check_pos(self._fh.tell())
        return written

    def tell(self) -> int:
        return self._fh.tell()

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        return self._fh.seek(offset, whence)

    def flush(self) -> None:
        self._fh.flush()
        self._check_pos(self._fh.tell())

    def readable(self) -> bool:
        return False

    def writable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def close(self) -> None:
        self._fh.close()

    def __enter__(self) -> _BoundedTempWriter:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


def _validate_target_format(target_format: str) -> str:
    tgt = str(target_format or '').lower().lstrip('.')
    if tgt == 'cbr':
        raise ArchiveUnsupportedError('RAR creation is not supported; convert to CBZ or CBT instead.')
    if tgt == 'cb7':
        raise ArchiveUnsupportedError('Direct CB7 writing is not supported; convert to CBZ or CBT instead.')
    if tgt not in SUPPORTED_CONVERSION_TARGETS:
        raise ArchiveUnsupportedError(f'Unsupported conversion target format: {target_format!r}')
    return tgt


def convert_archive(
    src_path: Path | str,
    dst_path: Path | str,
    target_format: str,
    *,
    overwrite: bool = False,
    backup: bool = True,
    approved_source_snapshot: tx.Snapshot | None = None,
    approved_dest_snapshot: tx.Snapshot | None = None,
    approved_dest_parent_id: tuple[int, int] | None = None,
    require_absent_dest: bool = False,
    limits: ArchiveLimits = DEFAULT_LIMITS,
    cancel: Callable[[], bool] | None = None,
    progress: Callable[[int, int, str], None] | None = None,
    _expected_source_kind: str | None = None,
) -> ConversionResult:
    """Losslessly convert a comic archive (CBZ/CBT/CB7/CBR) to CBZ or CBT.

    Never modifies the source file, never re-encodes images, preserves explicit
    directory entries in exact archive order, and verifies ordered per-entry
    SHA-256 digests independently before publishing the destination.

    Cancellation point of no return: the atomic ``os.replace`` /
    ``_publish_no_replace`` call under ``tx.directory_lock(dst.parent)``.
    Source revision, destination namespace/parent identity, destination revision
    (or absence), verified candidate snapshot, and cancellation are all
    rechecked immediately after backup publication and directly before that call.
    """
    t0 = time.perf_counter()
    src = Path(src_path).resolve()
    dst, initial_parent_id = _bind_destination_path(dst_path)
    expected_parent_id = (
        approved_dest_parent_id if approved_dest_parent_id is not None else initial_parent_id
    )
    tgt = _validate_target_format(target_format)

    if _path_alias_keys(src) & _path_alias_keys(dst):
        raise ArchiveError('Destination path must differ from (and not alias) the source path.')
    if not src.is_file():
        raise ArchiveError(f'Source archive not found: {src}')

    if approved_source_snapshot is not None:
        _verify_snapshot_scope(approved_source_snapshot, src, 'source')
        src_snapshot = approved_source_snapshot
        src_snapshot.verify()
    else:
        src_snapshot = tx.Snapshot.read(src)

    if os.path.lexists(dst.parent):
        _verify_destination_namespace(dst, expected_parent_id)

    if approved_dest_snapshot is not None:
        if require_absent_dest:
            raise ArchiveError(
                'Cannot combine approved_dest_snapshot with require_absent_dest=True.'
            )
        if not overwrite:
            raise ArchiveError(
                'approved_dest_snapshot requires explicit overwrite=True approval.'
            )
        _verify_snapshot_scope(approved_dest_snapshot, dst, 'destination')
        expected_dst_snap: tx.Snapshot | None = approved_dest_snapshot
        enforce_absent = False
    elif require_absent_dest:
        if os.path.lexists(dst):
            raise ArchiveError(
                f'Destination already exists ({dst.name}); approved absent target is no longer free.'
            )
        expected_dst_snap = None
        enforce_absent = True
    elif overwrite:
        if os.path.lexists(dst) and not _is_link_or_reparse(dst) and dst.is_file():
            expected_dst_snap = tx.Snapshot.read(dst)
            enforce_absent = False
        elif os.path.lexists(dst):
            raise ArchiveError(f'Destination exists and is not a regular file: {dst.name}')
        else:
            expected_dst_snap = None
            enforce_absent = True
    else:
        if os.path.lexists(dst):
            raise ArchiveError(
                f'Destination already exists ({dst.name}); explicit overwrite approval is required.'
            )
        expected_dst_snap = None
        enforce_absent = True

    check_cancel(cancel)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if expected_parent_id is None:
        expected_parent_id = _dir_identity(dst.parent)
    _verify_destination_namespace(dst, expected_parent_id)

    published = False
    backup_path: Path | None = None
    src_kind = ''
    file_count = 0
    total_bytes = 0
    manifest: list[tuple[str, str, int, str]] = []
    warnings: list[str] = []
    source_unchanged = True

    with open_archive(src, limits=limits, expected_kind=_expected_source_kind, cancel=cancel) as handle:
        src_kind = handle.container_kind
        all_entries = handle.entries()
        file_entries = [e for e in all_entries if not e.is_dir]
        if not file_entries:
            raise ArchiveError('Source archive contains no regular files to convert.')

        with tx.sibling(dst, 'convert', suffix=f'.{tgt}') as tmp:
            if os.name != 'nt':
                try:
                    os.chmod(tmp, 0o600)
                except OSError:
                    pass
            file_iter = iter(handle.iter_entries_bytes(cancel=cancel, progress=progress))
            if tgt == 'cbz':
                with _BoundedTempWriter(tmp, limits.max_temp_bytes) as bounded_out:
                    with zipfile.ZipFile(bounded_out, 'w') as zout:
                        for entry in all_entries:
                            check_cancel(cancel)
                            if entry.is_dir:
                                dir_name = _normalize_dir_name(entry.path)
                                zi = zipfile.ZipInfo(dir_name, (2020, 1, 1, 0, 0, 0))
                                zi.compress_type = zipfile.ZIP_STORED
                                zi.external_attr = (0o40755 << 16) | 0x10
                                if entry.mtime is not None:
                                    try:
                                        lt = time.localtime(entry.mtime)
                                        if 1980 <= lt.tm_year <= 2107:
                                            zi.date_time = (
                                                lt.tm_year, lt.tm_mon, lt.tm_mday,
                                                lt.tm_hour, lt.tm_min, lt.tm_sec,
                                            )
                                    except (OSError, OverflowError, ValueError):
                                        pass
                                zout.writestr(zi, b'', compress_type=zipfile.ZIP_STORED)
                                manifest.append(('dir', dir_name, 0, ''))
                                continue
                            f_entry, data = next(file_iter)
                            if f_entry.path != entry.path:
                                raise ArchiveError(
                                    f'Archive stream order mismatch: expected {entry.path!r}, got {f_entry.path!r}'
                                )
                            if entry.size >= 0 and len(data) != entry.size:
                                raise ArchiveError(
                                    f'Archive entry length mismatch for {entry.path!r}: '
                                    f'indexed {entry.size}, received {len(data)}.'
                                )
                            ext = Path(entry.path).suffix.lower()
                            ctype = zipfile.ZIP_STORED if ext in _COMPRESSED_IMG_EXTS else zipfile.ZIP_DEFLATED
                            zi = zipfile.ZipInfo(entry.path, (2020, 1, 1, 0, 0, 0))
                            zi.compress_type = ctype
                            if entry.mtime is not None:
                                try:
                                    lt = time.localtime(entry.mtime)
                                    if 1980 <= lt.tm_year <= 2107:
                                        zi.date_time = (
                                            lt.tm_year, lt.tm_mon, lt.tm_mday,
                                            lt.tm_hour, lt.tm_min, lt.tm_sec,
                                        )
                                except (OSError, OverflowError, ValueError):
                                    pass
                            zout.writestr(zi, data, compress_type=ctype)
                            digest = hashlib.sha256(data).hexdigest()
                            manifest.append(('file', entry.path, len(data), digest))
                            file_count += 1
                            total_bytes += len(data)
            else:
                with _BoundedTempWriter(tmp, limits.max_temp_bytes) as bounded_out:
                    with tarfile.open(fileobj=bounded_out, mode='w:', format=tarfile.PAX_FORMAT) as tout:
                        for entry in all_entries:
                            check_cancel(cancel)
                            if entry.is_dir:
                                dir_name = _normalize_dir_name(entry.path)
                                ti = tarfile.TarInfo(name=dir_name)
                                ti.type = tarfile.DIRTYPE
                                ti.mode = 0o755
                                ti.size = 0
                                if entry.mtime is not None:
                                    try:
                                        ti.mtime = int(entry.mtime)
                                    except (OSError, OverflowError, ValueError):
                                        ti.mtime = 0
                                tout.addfile(ti)
                                manifest.append(('dir', dir_name, 0, ''))
                                continue
                            f_entry, data = next(file_iter)
                            if f_entry.path != entry.path:
                                raise ArchiveError(
                                    f'Archive stream order mismatch: expected {entry.path!r}, got {f_entry.path!r}'
                                )
                            if entry.size >= 0 and len(data) != entry.size:
                                raise ArchiveError(
                                    f'Archive entry length mismatch for {entry.path!r}: '
                                    f'indexed {entry.size}, received {len(data)}.'
                                )
                            ti = tarfile.TarInfo(name=entry.path)
                            ti.size = len(data)
                            ti.mode = 0o644
                            if entry.mtime is not None:
                                try:
                                    ti.mtime = int(entry.mtime)
                                except (OSError, OverflowError, ValueError):
                                    ti.mtime = 0
                            tout.addfile(ti, io.BytesIO(data))
                            digest = hashlib.sha256(data).hexdigest()
                            manifest.append(('file', entry.path, len(data), digest))
                            file_count += 1
                            total_bytes += len(data)

            # Drain iterator to verify no trailing unexpected entries exist and subprocess closes cleanly.
            extra = next(file_iter, None)
            if extra is not None:
                raise ArchiveError(f'Archive stream contained unexpected trailing entry: {extra[0].path!r}')

            if tmp.stat().st_size > limits.max_temp_bytes:
                raise ArchiveLimitError(
                    f'Temporary archive exceeded max_temp_bytes limit ({limits.max_temp_bytes} bytes).'
                )

            tx._sync(tmp)
            check_cancel(cancel)
            candidate_snap = tx.Snapshot.read(tmp)
            _verify_output_independent(tmp, tgt, manifest, limits)
            candidate_snap.verify()
            src_snapshot.verify()

            def _verify_candidate_unchanged() -> None:
                if _is_link_or_reparse(tmp):
                    raise ArchiveSecurityError('Temporary candidate archive became a symbolic link or reparse point.')
                candidate_snap.verify()

            # Cooperative directory lock coordinates cooperating writers only.
            with tx.directory_lock(dst.parent):
                check_cancel(cancel)
                _verify_destination_namespace(dst, expected_parent_id)
                src_snapshot.verify()
                _verify_candidate_unchanged()
                if expected_dst_snap is not None:
                    expected_dst_snap.verify()
                    if backup and dst.is_file():
                        backup_path = tx.publish_backup(expected_dst_snap, dst, '.bak')
                    # Recheck source, destination namespace/revision, verified candidate
                    # identity+bytes, and cancellation immediately after backup and directly
                    # before the irreversible atomic replacement (point of no return).
                    check_cancel(cancel)
                    _verify_destination_namespace(dst, expected_parent_id)
                    src_snapshot.verify()
                    expected_dst_snap.verify()
                    _verify_candidate_unchanged()
                    _replace_in_bound_dir(tmp, dst, expected_parent_id)
                    published = True
                else:
                    if enforce_absent and os.path.lexists(dst):
                        raise ArchiveError(
                            f'Destination appeared concurrently ({dst.name}); refusing to overwrite.'
                        )
                    check_cancel(cancel)
                    _verify_destination_namespace(dst, expected_parent_id)
                    src_snapshot.verify()
                    _verify_candidate_unchanged()
                    if os.path.lexists(dst):
                        raise ArchiveError(
                            f'Destination appeared concurrently ({dst.name}); refusing to overwrite.'
                        )
                    try:
                        # Point of no return: atomic no-replace publication.
                        _publish_no_replace(tmp, dst)
                    except FileExistsError as exc:
                        raise ArchiveError(
                            f'Destination appeared concurrently ({dst.name}); refusing to overwrite.'
                        ) from exc
                    published = True

                # From here onwards, the output is committed on disk. Report any
                # durability or post-publish check fault as a committed warning rather
                # than a safe-to-retry failure.
                try:
                    tx._sync_dir(dst.parent)
                except OSError as exc:
                    warnings.append(
                        f'Directory sync failed ({exc}). Output committed to {dst.name}; '
                        'durability is uncertain—do not repeat the write.'
                    )

    if published:
        try:
            src_snapshot.verify()
        except Exception as exc:
            source_unchanged = False
            warnings.append(
                f'Output committed to {dst.name}, but source verification changed after publication ({type(exc).__name__}).'
            )

    warning_text = ' '.join(warnings)
    base_msg = f'Converted {file_count} file(s) ({total_bytes:,} bytes) with verified ordered SHA-256 digests.'
    if warning_text:
        base_msg = f'{base_msg} WARNING: {warning_text}'
    elapsed_ms = round((time.perf_counter() - t0) * 1000, 3)
    return ConversionResult(
        source=src,
        destination=dst,
        source_format=src_kind,
        target_format=tgt,
        status='converted',
        entry_count=file_count,
        total_bytes=total_bytes,
        backup_path=backup_path,
        elapsed_ms=elapsed_ms,
        message=base_msg,
        source_unchanged=source_unchanged,
        manifest_digest=_manifest_digest(manifest),
        committed=published,
        warning=warning_text,
    )


def plan_archive_batch(
    items: list[tuple[Path | str, Path | str]],
    target_format: str,
    *,
    overwrite: bool = False,
    approved_dest_snapshots: Mapping[int | Path, tx.Snapshot] | None = None,
) -> BatchConversionPlan:
    """Preflight an entire conversion batch before performing any writes.

    Detects:
      - Any destination aliasing any source across the full batch (including
        same-stem / different-extension overlaps, hard links, symlinks, and
        case/Unicode-normalization collisions).
      - Any duplicate or aliasing destinations across the batch.
      - Binds every source to its snapshot and every destination to its upfront
        approved snapshot (if existing and overwrite=True) or explicit absence.
    """
    tgt = _validate_target_format(target_format)
    conflicts: list[str] = []
    seen_conflicts: set[str] = set()

    def _add_conflict(msg: str) -> None:
        if msg not in seen_conflicts:
            seen_conflicts.add(msg)
            conflicts.append(msg)

    resolved_pairs: list[tuple[Path, Path]] = []
    dest_parent_ids: list[tuple[int, int] | None] = []
    for idx, (s, d) in enumerate(items):
        src_p = Path(s).resolve()
        try:
            dst_p, p_id = _bind_destination_path(d)
        except ArchiveError as exc:
            _add_conflict(f'Job {idx + 1} destination refused: {exc}')
            p_raw = Path(os.path.abspath(os.fspath(d)))
            dst_p = p_raw.parent / p_raw.name
            p_id = None
        resolved_pairs.append((src_p, dst_p))
        dest_parent_ids.append(p_id)

    src_alias_map: dict[tuple[str, object], list[tuple[int, Path]]] = {}
    dst_alias_map: dict[tuple[str, object], list[tuple[int, Path]]] = {}

    for idx, (src, dst) in enumerate(resolved_pairs):
        for key in _path_alias_keys(src):
            src_alias_map.setdefault(key, []).append((idx, src))
        for key in _path_alias_keys(dst):
            dst_alias_map.setdefault(key, []).append((idx, dst))

    for idx, (_src, dst) in enumerate(resolved_pairs):
        for key in _path_alias_keys(dst):
            for s_idx, s_path in src_alias_map.get(key, ()):
                if s_idx == idx:
                    _add_conflict(f'Destination {dst.name!r} aliases its own source {s_path.name!r}.')
                else:
                    _add_conflict(
                        f'Destination {dst.name!r} (job {idx + 1}) would overwrite queued source '
                        f'{s_path.name!r} (job {s_idx + 1}).'
                    )
            for d_idx, d_path in dst_alias_map.get(key, ()):
                if d_idx > idx:
                    _add_conflict(
                        f'Destinations {dst.name!r} (job {idx + 1}) and {d_path.name!r} (job {d_idx + 1}) '
                        'resolve to the same or colliding path.'
                    )

    planned: list[BatchConversionItem] = []
    for idx, (src, dst) in enumerate(resolved_pairs):
        src_snap: tx.Snapshot | None = None
        dst_snap: tx.Snapshot | None = None
        req_absent = False
        err = ''

        if not conflicts:
            if not src.is_file():
                err = f'Source archive not found: {src}'
            else:
                try:
                    src_snap = tx.Snapshot.read(src)
                except Exception as exc:
                    err = str(exc)

            if not err:
                explicit_dst = None
                if approved_dest_snapshots:
                    if idx in approved_dest_snapshots:
                        explicit_dst = approved_dest_snapshots[idx]
                    elif dst in approved_dest_snapshots:
                        explicit_dst = approved_dest_snapshots[dst]
                if explicit_dst is not None:
                    if not overwrite:
                        err = f'Overwrite approval is required to replace existing destination {dst.name!r}.'
                    else:
                        try:
                            _verify_snapshot_scope(explicit_dst, dst, 'destination')
                            dst_snap = explicit_dst
                        except Exception as exc:
                            err = str(exc)
                elif os.path.lexists(dst):
                    if not overwrite:
                        err = f'Destination already exists ({dst.name}); explicit overwrite approval is required.'
                    elif not dst.is_file():
                        err = f'Destination exists and is not a regular file: {dst.name}'
                    else:
                        try:
                            dst_snap = tx.Snapshot.read(dst)
                        except Exception as exc:
                            err = str(exc)
                else:
                    req_absent = True

        planned.append(
            BatchConversionItem(
                index=idx,
                source=src,
                destination=dst,
                target_format=tgt,
                source_snapshot=src_snap,
                dest_snapshot=dst_snap,
                require_absent_dest=req_absent,
                overwrite=overwrite,
                error=err,
                dest_parent_id=dest_parent_ids[idx],
            )
        )

    return BatchConversionPlan(target_format=tgt, items=tuple(planned), conflicts=tuple(conflicts))


def convert_archive_batch(
    items: list[tuple[Path | str, Path | str]],
    target_format: str,
    *,
    overwrite: bool = False,
    backup: bool = True,
    plan: BatchConversionPlan | None = None,
    limits: ArchiveLimits = DEFAULT_LIMITS,
    cancel: Callable[[], bool] | None = None,
    progress: Callable[[int, int, str], None] | None = None,
) -> list[ConversionResult]:
    """Convert multiple comic archives sequentially with whole-batch preflight protection.

    Preflights all sources and destinations before performing any output write.
    Batch-level source/destination aliasing or duplicate-destination conflicts
    refuse the entire plan with zero writes performed. Does not provide
    batch-level all-or-nothing rollback across independently committed files.
    """
    tgt = str(target_format or '').lower().lstrip('.')
    if plan is None:
        plan = plan_archive_batch(items, tgt, overwrite=overwrite)
    else:
        def _dst_pair(d: Path | str) -> Path:
            raw_d = Path(os.path.abspath(os.fspath(d)))
            return raw_d.parent.resolve(strict=False) / raw_d.name

        expected_pairs = [(Path(s).resolve(), _dst_pair(d)) for s, d in items]
        plan_pairs = [(it.source, it.destination) for it in plan.items]
        if expected_pairs != plan_pairs or plan.target_format != _validate_target_format(tgt):
            raise ArchiveError('Batch conversion plan does not match the requested items or target format.')

    if plan.conflicts:
        conflict_msg = 'Batch refused before any writes due to path conflicts: ' + '; '.join(plan.conflicts)
        return [
            ConversionResult(
                source=it.source,
                destination=None,
                source_format='',
                target_format=plan.target_format,
                status='refused',
                message=conflict_msg,
            )
            for it in plan.items
        ]

    results: list[ConversionResult] = []
    total = len(plan.items)
    for i, item in enumerate(plan.items):
        if cancel is not None and cancel():
            results.append(
                ConversionResult(
                    source=item.source,
                    destination=None,
                    source_format='',
                    target_format=item.target_format,
                    status='cancelled',
                    message='Cancelled before start.',
                )
            )
            continue
        if progress is not None:
            progress(i + 1, total, item.source.name)
        if item.error:
            results.append(
                ConversionResult(
                    source=item.source,
                    destination=None,
                    source_format='',
                    target_format=item.target_format,
                    status='refused',
                    message=item.error,
                )
            )
            continue
        try:
            res = convert_archive(
                item.source,
                item.destination,
                item.target_format,
                overwrite=item.overwrite,
                backup=backup,
                approved_source_snapshot=item.source_snapshot,
                approved_dest_snapshot=item.dest_snapshot,
                approved_dest_parent_id=item.dest_parent_id,
                require_absent_dest=item.require_absent_dest,
                limits=limits,
                cancel=cancel,
            )
            results.append(res)
        except Exception as exc:
            status = 'cancelled' if type(exc).__name__ == 'ArchiveCancelledError' else (
                'refused'
                if type(exc).__name__ in (
                    'ArchiveSecurityError',
                    'ArchiveEncryptedError',
                    'ArchiveLimitError',
                    'ArchiveUnsupportedError',
                    'ArchiveBackendUnavailableError',
                )
                else 'failed'
            )
            results.append(
                ConversionResult(
                    source=item.source,
                    destination=None,
                    source_format='',
                    target_format=item.target_format,
                    status=status,
                    message=str(exc),
                )
            )
    return results
