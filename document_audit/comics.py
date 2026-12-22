"""Read-only ComicInfo inspection. Only regular, bounded ZIP and TAR data."""

import re
import tarfile
import unicodedata
from datetime import date

from epub_audit.archive import BLOCK, Archive, safe
from epub_audit.metadata import language
from epub_audit.xmlread import parse

FAMILY = "comic"
REFERENCE = "https://anansi-project.github.io/docs/comicinfo/schemas/v2.0"
GAPS = ("partial ComicInfo 2.0", "no image decoding", "simple uncompressed TAR only")
NIL = "http://www.w3.org/2001/XMLSchema-instance}nil"
EXTS = {"jpg", "jpeg", "png", "gif", "webp"}
# Field order and Manga values from Anansi v2.0. See THIRD_PARTY_COMICINFO.txt.
FIELD_ORDER = (
    "Title",
    "Series",
    "Number",
    "Count",
    "Volume",
    "AlternateSeries",
    "AlternateNumber",
    "AlternateCount",
    "Summary",
    "Notes",
    "Year",
    "Month",
    "Day",
    "Writer",
    "Penciller",
    "Inker",
    "Colorist",
    "Letterer",
    "CoverArtist",
    "Editor",
    "Publisher",
    "Imprint",
    "Genre",
    "Web",
    "PageCount",
    "LanguageISO",
    "Format",
    "BlackAndWhite",
    "Manga",
    "Characters",
    "Teams",
    "Locations",
    "ScanInformation",
    "StoryArc",
    "SeriesGroup",
    "AgeRating",
    "Pages",
    "CommunityRating",
    "MainCharacterOrTeam",
    "Review",
)
INTS = {"Volume", "Year", "Month", "Day", "Count", "AlternateCount", "PageCount"}


def info(name):
    return name.rsplit("/", 1)[-1].casefold() == "comicinfo.xml"


def tar_members(r, f, size):
    # Parse one fixed-size header. Never ask tarfile to follow links, recurse
    # through extension headers, or allocate a payload based on header length.
    seen = set()
    total = 0
    if size % 512:
        r.fail("tar", "Misaligned TAR length.")
    while True:
        r.tick("resources", len(seen), 0)
        head = f.read(512)
        if len(head) != 512:
            r.fail("tar", "Missing TAR end blocks.")
        if head == bytes(512):
            if f.read(512) != bytes(512):
                r.fail("tar", "Missing second TAR end block.")
            while True:
                r.tick()
                trailer = f.read(min(BLOCK, max(0, size - f.tell())))
                if not trailer:
                    break
                if any(trailer):
                    r.fail("tar", "Unexpected bytes after TAR terminator.")
            break
        if len(seen) >= r.lim.entries:
            r.stop("limit.entries", "Too many TAR entries.")
        try:
            entry = tarfile.TarInfo.frombuf(head, "utf-8", "strict")
        except (tarfile.TarError, ValueError, OverflowError):
            r.fail("tar", "Invalid TAR header, checksum or name encoding.")
        name = entry.name
        r.path = name
        if entry.type not in (tarfile.REGTYPE, tarfile.AREGTYPE, tarfile.DIRTYPE):
            r.stop(
                "archive.tar_type",
                "Links, extended headers and special files are unsupported.",
            )
        if entry.size < 0 or (entry.isdir() and entry.size):
            r.fail("tar", "Invalid TAR size.")
        if not safe(name):
            r.stop("archive.path", "Unsafe TAR path.")
        key = unicodedata.normalize("NFC", name.rstrip("/")).casefold()
        if key in seen:
            r.stop("archive.duplicate", "Duplicate or colliding TAR name.")
        seen.add(key)
        total += entry.size
        if total > r.lim.total or entry.size > r.lim.member:
            r.stop("limit.size", "TAR byte budget exceeded.")
        pad = (-entry.size) % 512
        if f.tell() + entry.size + pad > size:
            r.fail("tar", "Truncated TAR member.")
        if info(name) and entry.size > r.lim.xml:
            r.stop("limit.xml", "ComicInfo exceeds XML budget.")
        data = bytearray()
        left = entry.size
        while left:
            r.tick()
            chunk = f.read(min(left, BLOCK))
            if not chunk:
                r.fail("tar", "Truncated member.")
            if info(name):
                data.extend(chunk)
            elif len(data) < 24:
                data.extend(chunk[:24])
            left -= len(chunk)
            r.out.bytes_read += len(chunk)
        f.seek(pad, 1)
        r.out.members_read += 1
        if not entry.isdir():
            yield name, entry.size, bytes(data)


def zip_members(r, f):
    z = Archive(r, f, epub=False)
    for i, (name, entry) in enumerate(z.files.items()):
        r.tick("resources", i, len(z.files))
        if info(name) and entry.size > r.lim.xml:
            r.stop("limit.xml", "ComicInfo exceeds XML budget.")
        data = z.read(name, r.lim.xml if info(name) else 0)
        if not name.endswith("/"):
            yield name, entry.size, (data if info(name) else entry.prefix)


def natural(s):
    # Do not parse arbitrarily long digit strings as integers.
    return tuple(
        (1, len(t.lstrip("0")), t.lstrip("0")) if i % 2 else (0, t)
        for i, t in enumerate(re.split("([0-9]+)", s.casefold()))
    )


def inspect_path(r, path, fmt):
    """Read-only native ComicInfo/page validation for CB7/CBR via optional archive_service backend."""
    import archive_service

    limits = archive_service.ArchiveLimits(
        max_entries=r.lim.entries,
        max_entry_bytes=r.lim.member,
        max_total_uncompressed=r.lim.total,
        max_xml_bytes=r.lim.xml,
    )
    expected = "7z" if fmt == "cb7" else "rar"
    try:
        with archive_service.open_archive(
            path, limits=limits, expected_kind=expected, cancel=r.cancel
        ) as handle:
            items = []
            for e, data in handle.iter_entries_bytes(
                max_entry_bytes=r.lim.member,
                max_total_bytes=r.lim.total,
                cancel=r.cancel,
            ):
                r.out.members_read += 1
                r.out.bytes_read += len(data)
                if info(e.path) and len(data) > r.lim.xml:
                    r.stop("limit.xml", "ComicInfo exceeds XML budget.")
                items.append((e.path, len(data), data if info(e.path) else data[:24]))
    except archive_service.ArchiveBackendUnavailableError as exc:
        r.stop("comic.backend_unavailable", str(exc), "limitation")
    except archive_service.ArchiveCancelledError:
        r.stop("cancelled", "Cancelled.", "limitation")
    except archive_service.ArchiveEncryptedError as exc:
        r.stop("archive.encrypted", str(exc), "limitation")
    except archive_service.ArchiveLimitError as exc:
        r.stop("limit.size", str(exc), "limitation")
    except archive_service.ArchiveUnsupportedError as exc:
        r.stop("archive.compression", str(exc), "limitation")
    except archive_service.ArchiveSecurityError as exc:
        r.stop("archive.path", str(exc), "violation")
    except archive_service.ArchiveError as exc:
        r.fail("archive", str(exc))
    _inspect_members(r, items)


def inspect(r, stream, fmt, size):
    members = zip_members(r, stream) if fmt == "cbz" else tar_members(r, stream, size)
    _inspect_members(r, members)


def _inspect_members(r, members):
    names = []
    metadata = None
    for name, length, head in members:
        if info(name):
            if metadata is not None:
                r.fail("duplicate_info", "Multiple ComicInfo.xml candidates.")
            metadata = (name, head)
            continue
        if name.startswith("__MACOSX/") or name.rsplit("/", 1)[-1].startswith("._"):
            continue
        ext = name.rpartition(".")[2].lower()
        if ext not in EXTS:
            if ext in ("avif", "bmp", "tiff", "tif", "jxl", "heic", "svg"):
                r.warn(
                    "unsupported_image", "Possible page outside supported image types."
                )
            continue
        if not length:
            r.warn("empty_image", "Empty image member cannot supply a page.")
            continue
        names.append(name)
        valid = {
            "jpg": head.startswith(b"\xff\xd8\xff"),
            "jpeg": head.startswith(b"\xff\xd8\xff"),
            "png": head.startswith(b"\x89PNG\r\n\x1a\n"),
            "gif": head.startswith((b"GIF87a", b"GIF89a")),
            "webp": head.startswith(b"RIFF") and head[8:12] == b"WEBP",
        }
        if not valid[ext]:
            r.warn("signature", "Page extension and leading bytes disagree.")
    r.path = None
    if not names:
        r.stop("comic.no_pages", "No nonempty pages with a supported image extension.")
    if names != sorted(names, key=natural) or sorted(names, key=str.casefold) != sorted(
        names, key=natural
    ):
        r.warn(
            "order",
            "Archive, lexical or numeric page orders differ. Verify the intended sequence.",
        )
    if metadata is None:
        r.warn("optional", "Optional ComicInfo.xml is absent.")
        return
    r.path, raw = metadata
    if "/" in r.path:
        r.warn("location", "Nested ComicInfo.xml may be ignored by some readers.")
    r.tick("xml", 0, 1)
    nodes = parse(r, raw)
    if nodes:
        check(r, nodes[0], len(names))


def integer(r, n, value, bits=32):
    v = value.strip()
    if re.fullmatch(r"[+-]?[0-9]+", v):
        digits = v.lstrip("+-").lstrip("0") or "0"
        if len(digits) <= 20:
            num = int(digits) * (-1 if v.startswith("-") else 1)
            if -(1 << (bits - 1)) <= num < (1 << (bits - 1)):
                return num
    r.error("integer", "Expected a signed integer within the schema range.", n)
    return None


def check(r, root, count):
    if root.tag != "ComicInfo":
        r.fail("root", "Expected ComicInfo without a namespace.")
    if root.get(NIL) in ("true", "1") and not root.children:
        return
    seen = set()
    values = {}
    indexes = set()
    refs = 0
    last = -1
    for n in root.children:
        if "}" in n.tag:
            r.error("namespace", "ComicInfo elements must be unqualified.", n)
            continue
        if n.tag in FIELD_ORDER:
            pos = FIELD_ORDER.index(n.tag)
            if pos < last:
                r.error("sequence", "Element is out of ComicInfo 2.0 schema order.", n)
            last = max(last, pos)
        if n.tag == "Manga" and n.text not in (
            "",
            "Unknown",
            "No",
            "Yes",
            "YesAndRightToLeft",
        ):
            r.error("manga", "Unsupported Manga value for ComicInfo 2.0.", n)
        if n.tag in seen:
            r.error("repeated", "Repeated ComicInfo field.", n)
        seen.add(n.tag)
        if n.tag in INTS:
            # Empty elements have XSD defaults.
            num = (
                integer(r, n, n.text) if n.text else (0 if n.tag == "PageCount" else -1)
            )
            if num is not None:
                values[n.tag] = num
        if (
            n.tag == "LanguageISO"
            and n.text
            and (len(n.text) > 255 or not language(n.text))
        ):
            r.warn("language", "Review ComicInfo language code.", n)
        if n.tag != "Pages":
            continue
        for p in n.children:
            refs += 1
            if refs % 256 == 0:
                r.tick()
            if refs > r.lim.references:
                r.stop("limit.references", "Page reference budget exceeded.")
            if p.tag != "Page":
                r.error("page", "Expected Page under Pages.", p)
                continue
            if p.get(NIL) in ("1", "true"):
                continue
            if "Image" not in p.attrs:
                r.error("image_index", "Missing Image index.", p)
            else:
                index = integer(r, p, p.get("Image"))
                if index is not None:
                    if not 0 <= index < count:
                        r.warn(
                            "range", "Page index outside the recognized image list.", p
                        )
                    if index in indexes:
                        r.warn(
                            "duplicate_page",
                            "Multiple Page records use this image index.",
                            p,
                        )
                    indexes.add(index)
            for k in ("ImageSize", "ImageWidth", "ImageHeight"):
                if k in p.attrs:
                    integer(r, p, p.get(k), 64 if k == "ImageSize" else 32)
    if values.get("PageCount", 0) not in (0, count):
        r.warn("count", "Declared PageCount differs from supported image count.", root)
    y, m, d = (values.get(k, -1) for k in ("Year", "Month", "Day"))
    if (m != -1 and not 1 <= m <= 12) or (d != -1 and not 1 <= d <= 31):
        r.warn("date", "Review ComicInfo month or day.", root)
    elif -1 not in (y, m, d):
        try:
            date(y, m, d)
        except ValueError:
            r.warn("date", "Review invalid calendar combination.", root)
