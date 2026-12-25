"""Small bounded, immutable input boundary."""

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

from ._archive import MIME, Archive


class Refused(ValueError):
    pass


class Cancelled(Refused):
    pass


def tick(cancel):
    if cancel and cancel():
        raise Cancelled("Cancelled")


def digest(data):
    return sha256(data).hexdigest()


@dataclass(frozen=True)
class Snapshot:
    revision: str
    members: tuple[tuple[str, bytes], ...]

    @property
    def fingerprint(self):
        h = sha256()
        for name, value in self.members:
            h.update(name.encode() + b"\0" + sha256(value).digest())
        return h.hexdigest()


class Guard:
    lim = SimpleNamespace(
        archive=96 << 20,
        entries=2500,
        directory=3 << 20,
        member=16 << 20,
        total=64 << 20,
        ratio=250,
    )

    def __init__(self, cancel):
        self.cancel = cancel
        self.out = SimpleNamespace(bytes_read=0, members_read=0)

    def tick(self):
        tick(self.cancel)

    def stop(self, code, msg, *a):
        raise Refused(code + " " + msg)

    issue = stop


def read(path, revision="0", *, cancel=None):
    """Read an EPUB or detached host candidate path once."""
    guard = Guard(cancel)
    guard.tick()
    if not Path(path).is_file():
        raise Refused("Expected a regular file")
    with Path(path).open("rb") as stream:
        z = Archive(guard, stream)
        files = tuple(
            (name, MIME if name == "mimetype" else z.read(name, guard.lim.member))
            for name in sorted(z.files)
        )
    return Snapshot(str(revision), files)
