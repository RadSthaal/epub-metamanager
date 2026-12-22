"""Lossless comic archive conversion with independent ordered digest verification.

Supported routes:
  - CBR / CB7 / CBT / CBZ  ->  CBZ (ZIP)
  - CBR / CB7 / CBZ / CBT  ->  CBT (uncompressed PAX TAR)

Explicitly refused:
  - Target 'cbr' (proprietary RAR creation is not supported)
  - Target 'cb7' (direct 7z writing is deferred until backend reliability & licensing warrant it)
"""

from __future__ import annotations

import hashlib
import io
import os
import tarfile
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import persistence as tx

from .backends import open_archive
from .policy import (
    ArchiveError,
    ArchiveLimits,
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


def _manifest_digest(manifest: list[tuple[str, int, str]]) -> str:
    h = hashlib.sha256()
    for path, size, sha in manifest:
        h.update(f'{path}\0{size}\0{sha}\n'.encode('utf-8'))
    return h.hexdigest()


def _verify_output_independent(
    tmp_path: Path,
    target_format: str,
    expected_manifest: list[tuple[str, int, str]],
    limits: ArchiveLimits,
) -> None:
    """Reopen the candidate archive using stdlib zipfile/tarfile and verify ordered file digests."""
    got_manifest: list[tuple[str, int, str]] = []
    if target_format == 'cbz':
        with zipfile.ZipFile(tmp_path, 'r') as zf:
            bad = zf.testzip()
            if bad is not None:
                raise ArchiveError(f'Converted CBZ failed CRC check at {bad!r}')
            for zi in zf.infolist():
                if zi.is_dir():
                    continue
                if zi.file_size > limits.max_entry_bytes:
                    raise ArchiveError(f'Converted CBZ entry exceeds size limit: {zi.filename!r}')
                data = zf.read(zi)
                got_manifest.append((zi.filename, len(data), hashlib.sha256(data).hexdigest()))
    elif target_format == 'cbt':
        with tarfile.open(tmp_path, 'r:') as tf:
            for m in tf.getmembers():
                if not m.isfile():
                    continue
                f = tf.extractfile(m)
                if f is None:
                    raise ArchiveError(f'Cannot read converted CBT entry: {m.name!r}')
                with f:
                    data = f.read()
                got_manifest.append((m.name, len(data), hashlib.sha256(data).hexdigest()))
    else:
        raise ArchiveUnsupportedError(f'Unsupported conversion target format: {target_format!r}')

    if got_manifest != expected_manifest:
        if len(got_manifest) != len(expected_manifest):
            raise ArchiveError(
                f'Converted archive entry count mismatch: expected {len(expected_manifest)}, got {len(got_manifest)}'
            )
        for (ep, es, eh), (gp, gs, gh) in zip(expected_manifest, got_manifest):
            if (ep, es, eh) != (gp, gs, gh):
                raise ArchiveError(
                    f'Converted archive content/order mismatch at {ep!r} vs {gp!r}'
                )


def _publish_no_replace(tmp_path: Path, dst_path: Path) -> None:
    if os.name == 'nt':
        # Windows os.rename fails atomically when destination already exists.
        os.rename(tmp_path, dst_path)
    else:
        os.link(tmp_path, dst_path, follow_symlinks=False)
        tx._sync_dir(dst_path.parent)
        try:
            tmp_path.unlink()
        except OSError:
            pass


def convert_archive(
    src_path: Path | str,
    dst_path: Path | str,
    target_format: str,
    *,
    overwrite: bool = False,
    backup: bool = True,
    limits: ArchiveLimits = DEFAULT_LIMITS,
    cancel: Callable[[], bool] | None = None,
    progress: Callable[[int, int, str], None] | None = None,
    _expected_source_kind: str | None = None,
) -> ConversionResult:
    """Losslessly convert a comic archive (CBZ/CBT/CB7/CBR) to CBZ or CBT.

    Never modifies the source file, never re-encodes images, and verifies ordered
    per-entry SHA-256 digests independently before publishing the destination.
    """
    t0 = time.perf_counter()
    src = Path(src_path).resolve()
    dst = Path(dst_path).resolve()
    tgt = str(target_format or '').lower().lstrip('.')

    if tgt == 'cbr':
        raise ArchiveUnsupportedError('RAR creation is not supported; convert to CBZ or CBT instead.')
    if tgt == 'cb7':
        raise ArchiveUnsupportedError('Direct CB7 writing is not supported; convert to CBZ or CBT instead.')
    if tgt not in SUPPORTED_CONVERSION_TARGETS:
        raise ArchiveUnsupportedError(f'Unsupported conversion target format: {target_format!r}')
    if src == dst:
        raise ArchiveError('Destination path must differ from the source path.')
    if not src.is_file():
        raise ArchiveError(f'Source archive not found: {src}')

    src_snapshot = tx.Snapshot.read(src)
    check_cancel(cancel)

    dst.parent.mkdir(parents=True, exist_ok=True)
    with open_archive(src, limits=limits, expected_kind=_expected_source_kind, cancel=cancel) as handle:
        src_kind = handle.container_kind
        file_entries = [e for e in handle.entries() if not e.is_dir]
        if not file_entries:
            raise ArchiveError('Source archive contains no regular files to convert.')

        manifest: list[tuple[str, int, str]] = []
        total_bytes = 0
        backup_path: Path | None = None

        with tx.directory_lock(dst.parent):
            if os.path.lexists(dst) and not overwrite:
                raise ArchiveError(
                    f'Destination already exists ({dst.name}); explicit overwrite approval is required.'
                )
            with tx.sibling(dst, 'convert', suffix=f'.{tgt}') as tmp:
                if tgt == 'cbz':
                    with zipfile.ZipFile(tmp, 'w') as zout:
                        for entry, data in handle.iter_entries_bytes(
                            cancel=cancel, progress=progress
                        ):
                            ext = Path(entry.path).suffix.lower()
                            ctype = zipfile.ZIP_STORED if ext in _COMPRESSED_IMG_EXTS else zipfile.ZIP_DEFLATED
                            zi = zipfile.ZipInfo(entry.path, (2020, 1, 1, 0, 0, 0))
                            zi.compress_type = ctype
                            if entry.mtime is not None:
                                try:
                                    lt = time.localtime(entry.mtime)
                                    if 1980 <= lt.tm_year <= 2107:
                                        zi.date_time = (lt.tm_year, lt.tm_mon, lt.tm_mday, lt.tm_hour, lt.tm_min, lt.tm_sec)
                                except (OSError, OverflowError, ValueError):
                                    pass
                            zout.writestr(zi, data, compress_type=ctype)
                            digest = hashlib.sha256(data).hexdigest()
                            manifest.append((entry.path, len(data), digest))
                            total_bytes += len(data)
                else:
                    with tarfile.open(tmp, 'w:', format=tarfile.PAX_FORMAT) as tout:
                        for entry, data in handle.iter_entries_bytes(
                            cancel=cancel, progress=progress
                        ):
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
                            manifest.append((entry.path, len(data), digest))
                            total_bytes += len(data)

                tx._sync(tmp)
                check_cancel(cancel)
                _verify_output_independent(tmp, tgt, manifest, limits)
                src_snapshot.verify()

                if os.path.lexists(dst):
                    if not overwrite:
                        raise ArchiveError(
                            f'Destination appeared concurrently ({dst.name}); refusing to overwrite.'
                        )
                    if backup and dst.is_file():
                        backup_path = tx.publish_backup(tx.Snapshot.read(dst), dst, '.bak')
                    os.replace(tmp, dst)
                    try:
                        tx._sync_dir(dst.parent)
                    except OSError:
                        pass
                else:
                    _publish_no_replace(tmp, dst)

    src_snapshot.verify()
    elapsed_ms = round((time.perf_counter() - t0) * 1000, 3)
    return ConversionResult(
        source=src,
        destination=dst,
        source_format=src_kind,
        target_format=tgt,
        status='converted',
        entry_count=len(manifest),
        total_bytes=total_bytes,
        backup_path=backup_path,
        elapsed_ms=elapsed_ms,
        message=f'Converted {len(manifest)} file(s) ({total_bytes:,} bytes) with verified ordered SHA-256 digests.',
        source_unchanged=True,
        manifest_digest=_manifest_digest(manifest),
    )


def convert_archive_batch(
    items: list[tuple[Path | str, Path | str]],
    target_format: str,
    *,
    overwrite: bool = False,
    backup: bool = True,
    limits: ArchiveLimits = DEFAULT_LIMITS,
    cancel: Callable[[], bool] | None = None,
    progress: Callable[[int, int, str], None] | None = None,
) -> list[ConversionResult]:
    """Convert multiple comic archives sequentially with per-file outcome reporting."""
    results: list[ConversionResult] = []
    total = len(items)
    tgt = str(target_format or '').lower().lstrip('.')
    for i, (src_p, dst_p) in enumerate(items):
        src = Path(src_p)
        dst = Path(dst_p)
        if cancel is not None and cancel():
            results.append(
                ConversionResult(
                    source=src,
                    destination=None,
                    source_format='',
                    target_format=tgt,
                    status='cancelled',
                    message='Cancelled before start.',
                )
            )
            continue
        if progress is not None:
            progress(i + 1, total, src.name)
        try:
            res = convert_archive(
                src,
                dst,
                tgt,
                overwrite=overwrite,
                backup=backup,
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
                    source=src,
                    destination=None,
                    source_format='',
                    target_format=tgt,
                    status=status,
                    message=str(exc),
                )
            )
    return results
