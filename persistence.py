"""One local, single-file commit protocol. No Tk or document parsers here.

Transforms write only to their private candidate. Validation and approval must
complete before the destination is replaced. A refresh is never a rollback.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
import tempfile
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Callable


class IntegrityError(Exception):
    """Refused an unsafe edit or invalid document."""


class ExternalChange(IntegrityError):
    """The loaded revision is no longer current."""


def _identity(st):
    if os.name == "nt":
        # On Windows (CPython 3.12+), stat()/lstat() report CreationTime in st_ctime_ns
        # while os.fstat() reports NTFS ChangeTime in st_ctime_ns. st_birthtime_ns is
        # consistently CreationTime across stat(), lstat(), and fstat() (None on Py 3.11).
        return (
            st.st_dev,
            st.st_ino,
            st.st_size,
            st.st_mtime_ns,
            getattr(st, "st_birthtime_ns", None),
        )
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


@dataclass(frozen=True)
class Snapshot:
    path: Path
    identity: tuple[int, ...]
    digest: bytes

    @classmethod
    def read(cls, path):
        p = Path(path).absolute()
        start = p.lstat()
        if not stat.S_ISREG(start.st_mode):
            raise IntegrityError("Expected a regular file")
        identity = _identity(start)
        with p.open("rb") as f:
            if _identity(os.fstat(f.fileno())) != identity:
                raise ExternalChange("File changed on disk during open")
            digest = hashlib.file_digest(f, "sha256").digest()
        if _identity(p.lstat()) != identity:
            raise ExternalChange("File changed on disk during read")
        return cls(p, identity, digest)

    def verify(self):
        try:
            if self.read(self.path) == self:
                return
        except OSError as exc:
            raise ExternalChange("File no longer accessible") from exc
        raise ExternalChange("File changed on disk since it was loaded")


@dataclass(frozen=True)
class Approval:
    source: Snapshot
    operation: str
    # Field name and frozen value, resource digest, or selected cleanup IDs.
    changes: tuple[tuple[str, str | tuple[str, ...]], ...]


@dataclass(frozen=True)
class CommitResult:
    path: Path
    backup: Path | None
    digest: bytes
    refreshed: bool
    warning: str = ""
    committed: bool = True


@contextmanager
def directory_lock(directory):
    """Non-blocking kernel lock. Process exit releases it, including after a crash.

    Serialize directory mutations to cover renames and numbered backup creation.
    Never unlink a Windows lock object while another process could open it.
    """
    if os.name == "nt":
        import msvcrt

        key = Path(directory) / ".epub-metamanager.lock"
        if key.is_symlink() or (key.exists() and not key.is_file()):
            raise IntegrityError("Invalid lock path")
        fd = os.open(key, os.O_CREAT | os.O_RDWR | os.O_BINARY, 0o600)
    else:
        import fcntl

        fd = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        try:
            if os.name == "nt":
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise BlockingIOError(
                "Folder busy or locking unavailable. Reload and retry."
            ) from exc
        yield
    finally:
        # Unlock explicitly on Windows before closing; closing also releases kernel locks on crash.
        if os.name == "nt":
            with suppress(OSError):
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        with suppress(OSError):
            os.close(fd)


@contextmanager
def sibling(path, purpose, suffix=".tmp"):
    fd, name = tempfile.mkstemp(prefix=f".{purpose}-", suffix=suffix, dir=path.parent)
    os.close(fd)
    tmp = Path(name)
    try:
        yield tmp
    finally:
        if os.name == "nt":
            with suppress(OSError):
                os.chmod(tmp, stat.S_IWRITE | stat.S_IREAD)
        with suppress(OSError):
            tmp.unlink()


def _sync(path):
    with path.open("r+b") as f:
        os.fsync(f.fileno())


def _sync_dir(path):
    if os.name == "nt":
        return
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def publish_backup(source, destination, kind=".bak"):
    """Call under the destination directory lock. Never overwrite an existing name."""
    with sibling(destination, "backup") as tmp:
        shutil.copy2(source.path, tmp)
        if Snapshot.read(tmp).digest != source.digest:
            raise IntegrityError("Backup verification failed")
        _sync(tmp)
        source.verify()
        for i in range(100000):
            dest = destination.with_name(
                destination.name + kind + (str(i) if i else "")
            )
            try:
                if os.name == "nt":
                    os.rename(
                        tmp, dest
                    )  # Windows rename refuses any existing destination
                else:
                    os.link(tmp, dest, follow_symlinks=False)
            except FileExistsError:
                continue
            _sync_dir(destination.parent)
            return dest
        raise IntegrityError("No free backup name")


def commit(
    plan: Approval,
    write: Callable[[Path], None],
    validate: Callable[[Path], None],
    *,
    backup=True,
    backup_kind=".bak",
    check=None,
    refresh=None,
    suffix=".tmp",
):
    """Callbacks raise on failure. check() confirms the live approval is still current."""
    source = plan.source
    path = source.path
    if not plan.changes:
        raise IntegrityError("No changes approved")
    import sys as _sys
    _dprev = _sys.modules.get("document_preview")
    if _dprev is not None and hasattr(_dprev, "DEFAULT_PREVIEW_MANAGER"):
        _dprev.DEFAULT_PREVIEW_MANAGER.close_for_path(path)
    with directory_lock(path.parent):
        source.verify()
        if check:
            check()
        with sibling(path, "candidate", suffix) as tmp:
            write(tmp)
            _sync(tmp)
            candidate = Snapshot.read(tmp)
            validate(tmp)
            candidate.verify()
            source.verify()
            saved = publish_backup(source, path, backup_kind) if backup else None
            shutil.copymode(path, tmp)
            if Snapshot.read(tmp).digest != candidate.digest:
                raise IntegrityError("Candidate changed after validation")
            source.verify()
            if check:
                check()
            os.replace(tmp, path)
        # From here onwards every ordinary failure is a committed result.
        warnings = []
        try:
            _sync_dir(path.parent)
        except OSError:
            warnings.append("Directory sync failed. Durability is uncertain.")
        refreshed = True
        try:
            if Snapshot.read(path).digest != candidate.digest:
                raise ExternalChange("Destination changed after replacement")
            if refresh:
                refresh()
        except Exception as exc:
            refreshed = False
            warnings.append(
                f"Saved on disk. Reload required ({type(exc).__name__}). Do not repeat the write."
            )
        return CommitResult(
            path, saved, candidate.digest, refreshed, " ".join(warnings)
        )
