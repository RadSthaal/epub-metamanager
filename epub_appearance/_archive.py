"""Small OCF ZIP subset. Never extract. Check both declared and actual inflation."""

import hashlib
import re
import stat
import struct
import unicodedata
import zlib
from dataclasses import dataclass

END = struct.Struct("<4s4H2LH")
ENTRY = struct.Struct("<4s6H3L5H2L")
LOCAL = struct.Struct("<4s5H3L2H")
BLOCK = 65536
MIME = b"application/epub+zip"


@dataclass(slots=True)
class Member:
    name: str
    offset: int
    flags: int
    method: int
    crc: int
    packed: int
    size: int
    start: int = 0
    digest: bytes = b""
    prefix: bytes = b""


def safe(name):
    return bool(
        name
        and not re.search(r"[\\\x00-\x1f\x7f]|^[A-Za-z]:", name)
        and all(
            part not in ("", ".", "..") for part in name.removesuffix("/").split("/")
        )
    )


class Archive:
    def __init__(self, r, stream, *, epub=True):
        self.r = r
        self.stream = stream
        self.epub = epub
        self.files = {}
        self.index()
        if not epub:
            return
        r.path = None
        if "mimetype" not in self.files:
            r.issue("archive.mime_missing", "Missing mimetype entry.")
        elif self.read("mimetype", 20) != MIME:
            r.issue("archive.mime_value", "Expected exactly application/epub+zip.")

    def bad(self, message):
        self.r.stop("archive.invalid", message, "violation")

    def get(self, n):
        data = self.stream.read(n)
        if len(data) != n:
            self.bad("Truncated ZIP record.")
        return data

    def index(self):
        r, f = self.r, self.stream
        length = f.seek(0, 2)
        if length > r.lim.archive:
            r.stop("limit.archive", "File exceeds archive byte limit.")
        f.seek(max(0, length - 65557))
        tail = f.read(65557)
        i = tail.rfind(b"PK\x05\x06")
        while i >= 0:
            if (
                len(tail) - i >= 22
                and int.from_bytes(tail[i + 20 : i + 22], "little")
                == len(tail) - i - 22
            ):
                break
            i = tail.rfind(b"PK\x05\x06", 0, i)
        if i < 0:
            self.bad("Missing ZIP end record.")
        _, disk, cdisk, here, count, span, pos, _ = END.unpack_from(tail, i)
        if 65535 in (count, here) or 0xFFFFFFFF in (span, pos):
            r.stop("archive.zip64", "ZIP64 directory is outside this reader's scope.")
        if disk or cdisk or here != count:
            self.bad("Split ZIP directory.")
        if count > r.lim.entries or span > r.lim.directory:
            r.stop("limit.directory", "Too many members or excess directory bytes.")
        if pos + span != length - len(tail) + i:
            self.bad("Invalid central directory extent.")
        f.seek(pos)
        members = []
        seen = set()
        total = 0
        for index in range(count):
            r.tick()
            (
                sig,
                _,
                _,
                flags,
                method,
                _,
                _,
                crc,
                packed,
                size,
                n,
                x,
                c,
                disk,
                _,
                attrs,
                offset,
            ) = ENTRY.unpack(self.get(46))
            if sig != b"PK\x01\x02" or disk:
                self.bad("Invalid directory entry.")
            if n > 1024:
                r.stop("limit.filename", "ZIP name exceeds 1024 bytes.")
            try:
                name = self.get(n).decode("utf-8")
            except UnicodeDecodeError:
                self.bad("Expected UTF-8 ZIP names.")
            r.path = name
            if not safe(name):
                r.stop("archive.path", "Unsafe archive path.", "violation")
            if stat.S_ISLNK(attrs >> 16):
                r.stop("archive.symlink", "ZIP symbolic links are unsupported.")
            key = unicodedata.normalize("NFC", name.rstrip("/")).casefold()
            if key in seen:
                r.stop(
                    "archive.duplicate",
                    "Repeated or canonically colliding ZIP name.",
                    "violation",
                )
            seen.add(key)
            if flags & 0x41:
                r.stop(
                    "archive.encrypted", "ZIP encryption is prohibited.", "violation"
                )
            if method not in (0, 8):
                r.stop(
                    "archive.compression",
                    "Only stored and Deflate entries are allowed.",
                    "violation",
                )
            if 0xFFFFFFFF in (size, packed, offset):
                r.stop("archive.zip64", "ZIP64 entry is unsupported.")
            total += size
            if size > r.lim.member or total > r.lim.total:
                r.stop("limit.size", "Declared expanded size exceeds budget.")
            if size > max(1, packed) * r.lim.ratio:
                r.stop("limit.ratio", "Compression ratio exceeds budget.")
            if name.endswith("/") and size:
                self.bad("Directory contains data.")
            members.append(Member(name, offset, flags, method, crc, packed, size))
            f.seek(x + c, 1)
        if f.tell() != pos + span:
            self.bad("Directory size or entry count mismatch.")
        members.sort(key=lambda m: m.offset)
        for j, m in enumerate(members):
            r.tick()
            r.path = m.name
            end = members[j + 1].offset if j + 1 < count else pos
            f.seek(m.offset)
            sig, need, flags, method, _, _, crc, packed, size, n, x = LOCAL.unpack(
                self.get(30)
            )
            if (
                sig != b"PK\x03\x04"
                or (flags, method) != (m.flags, m.method)
                or self.get(n) != m.name.encode()
            ):
                self.bad("Local header disagrees with central directory.")
            if self.epub and need not in (10, 20, 45):
                r.issue("archive.extract_version", "Unexpected ZIP extraction version.")
            if 0xFFFFFFFF in (packed, size):
                r.stop("archive.zip64", "ZIP64 local header is unsupported.")
            m.start = f.tell() + x
            finish = m.start + m.packed
            if finish > end:
                self.bad("Overlapping ZIP entries.")
            if flags & 8:
                f.seek(finish)
                descriptor = self.get(12)
                if descriptor[:4] == b"PK\x07\x08" and descriptor != struct.pack(
                    "<3L", m.crc, m.packed, m.size
                ):
                    descriptor = descriptor[4:] + self.get(4)
                if f.tell() > end:
                    self.bad("Overlapping data descriptor.")
                crc, packed, size = struct.unpack("<3L", descriptor)
            if (crc, packed, size) != (m.crc, m.packed, m.size):
                self.bad("ZIP CRC or size fields disagree.")
            if self.epub and m.name == "mimetype" and (m.offset or method or x):
                r.issue(
                    "archive.mime_header",
                    "mimetype must be first, stored and have no local extra field.",
                )
            self.files[m.name] = m

    def read(self, name, cap=0):
        """Hash and check one member. Retain bytes only for the current parse."""
        r, f = self.r, self.stream
        m = self.files[name]
        r.path = name
        if m.digest:
            return None
        f.seek(m.start)
        left = m.packed
        decoder = zlib.decompressobj(-15) if m.method == 8 else None
        data = bytearray()
        digest = hashlib.sha256()
        size = crc = 0
        pending = b""
        while left or pending:
            r.tick()
            if not pending:
                pending = self.get(min(left, BLOCK))
                left -= len(pending)
            if decoder:
                try:
                    chunk = decoder.decompress(pending, BLOCK)
                except zlib.error:
                    self.bad("Corrupt Deflate stream.")
                pending = decoder.unconsumed_tail
                if decoder.unused_data:
                    self.bad("Excess compressed data.")
            else:
                chunk, pending = pending, b""
            size += len(chunk)
            if size > m.size:
                self.bad("Expanded bytes exceed declared size.")
            r.out.bytes_read += len(chunk)
            crc = zlib.crc32(chunk, crc)
            digest.update(chunk)
            if len(m.prefix) < 24:
                m.prefix += chunk[: 24 - len(m.prefix)]
            if m.size <= cap:
                data.extend(chunk)
        if (decoder and not decoder.eof) or size != m.size or crc != m.crc:
            self.bad("CRC, size or Deflate end check failed.")
        m.digest = digest.digest()
        r.out.members_read += 1
        return bytes(data) if size <= cap else None
