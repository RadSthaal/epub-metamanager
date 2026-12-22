"""FB2 metadata and local binary review. Images remain opaque."""

import base64
import binascii
import bz2
import lzma
import re
import zlib
from datetime import date

from epub_audit.archive import BLOCK, Archive
from epub_audit.metadata import language
from epub_audit.xmlread import identifiers, parse

from .genres import GENRES

FAMILY = "fb2"
REFERENCE = "https://github.com/gribuser/fb2/blob/4d3740e319039911c30d291abb0c8b26ec99703b/FictionBook.xsd"
GAPS = (
    "partial FictionBook 2 checks",
    "no runtime schema validation",
    "no pixel decoding",
)
F = "http://www.gribuser.ru/xml/fictionbook/2.0}"
XL = "http://www.w3.org/1999/xlink}href"


def gunzip(r, stream, size, cap):
    decoder = zlib.decompressobj(31)
    out = bytearray()
    pending = b""
    left = size
    while left or pending:
        r.tick()
        if not pending:
            pending = stream.read(min(left, BLOCK))
            if not pending:
                r.fail("gzip", "Truncated gzip input.")
            left -= len(pending)
        try:
            chunk = decoder.decompress(pending, BLOCK)
        except zlib.error:
            r.fail("gzip", "Invalid gzip data or checksum.")
        out.extend(chunk)
        if len(out) > cap:
            r.stop("limit.xml", "Expanded FB2 exceeds byte budget.")
        if len(out) > max(1, size) * r.lim.ratio:
            r.stop("limit.ratio", "Gzip expansion exceeds ratio budget.")
        if decoder.unused_data:
            r.stop("archive.multiple", "Trailing data or multiple gzip streams.")
        pending = decoder.unconsumed_tail
    if not decoder.eof:
        r.fail("gzip", "Incomplete gzip stream.")
    return bytes(out)


def _decompress_single(r, stream, size, cap, kind):
    if kind == "fb2.gz":
        decoder = zlib.decompressobj(31)
        label, err_cls = "gzip", zlib.error
        is_gzip = True
    elif kind == "fb2.bz2":
        decoder = bz2.BZ2Decompressor()
        label, err_cls = "bzip2", OSError
        is_gzip = False
    else:
        decoder = lzma.LZMADecompressor(format=lzma.FORMAT_XZ)
        label, err_cls = "xz", lzma.LZMAError
        is_gzip = False
    out = bytearray()
    left = size
    while left:
        r.tick()
        chunk_in = stream.read(min(left, BLOCK))
        if not chunk_in:
            r.fail(label, f"Truncated {label} input.")
        left -= len(chunk_in)
        try:
            if is_gzip:
                pending = chunk_in
                while pending:
                    r.tick()
                    chunk = decoder.decompress(pending, BLOCK)
                    out.extend(chunk)
                    if len(out) > cap:
                        r.stop("limit.xml", "Expanded FB2 exceeds byte budget.")
                    if len(out) > max(1, size) * r.lim.ratio:
                        r.stop("limit.ratio", f"{label.capitalize()} expansion exceeds ratio budget.")
                    if decoder.unused_data:
                        r.stop("archive.multiple", f"Trailing data or multiple {label} streams.")
                    pending = decoder.unconsumed_tail
            else:
                chunk = decoder.decompress(chunk_in, max_length=BLOCK)
                out.extend(chunk)
                if len(out) > cap:
                    r.stop("limit.xml", "Expanded FB2 exceeds byte budget.")
                if len(out) > max(1, size) * r.lim.ratio:
                    r.stop("limit.ratio", f"{label.capitalize()} expansion exceeds ratio budget.")
                while not decoder.needs_input and not decoder.eof:
                    r.tick()
                    extra = decoder.decompress(b"", max_length=BLOCK)
                    out.extend(extra)
                    if len(out) > cap:
                        r.stop("limit.xml", "Expanded FB2 exceeds byte budget.")
                    if len(out) > max(1, size) * r.lim.ratio:
                        r.stop("limit.ratio", f"{label.capitalize()} expansion exceeds ratio budget.")
                if decoder.eof and (decoder.unused_data or left > 0):
                    r.stop("archive.multiple", f"Trailing data or multiple {label} streams.")
        except err_cls:
            r.fail(label, f"Invalid {label} data or checksum.")
    if not decoder.eof:
        r.fail(label, f"Incomplete {label} stream.")
    return bytes(out)


def inspect(r, stream, fmt, size):
    cap = min(r.lim.xml, r.lim.member, r.lim.total)
    if fmt in ("fbz", "fb2.zip"):
        z = Archive(r, stream, epub=False)
        matches = [n for n in z.files if n.lower().endswith(".fb2")]
        r.path = None
        if len(matches) != 1:
            r.stop("archive.selection", "Expected exactly one FB2 member.")
        name = matches[0]
        if z.files[name].size > cap:
            r.stop("limit.xml", "FB2 member exceeds byte budget.")
        for i, k in enumerate(z.files):
            r.tick("resources", i, len(z.files))
            if k == name:
                data = z.read(k, cap)
            else:
                z.read(k)
        r.path = name
    else:
        r.path = "document.fb2"
        if fmt == "fb2.gz":
            data = gunzip(r, stream, size, cap)
        elif fmt in ("fb2.bz2", "fb2.xz"):
            data = _decompress_single(r, stream, size, cap, fmt)
        else:
            data = stream.read(cap + 1)
            if len(data) > cap:
                r.stop("limit.xml", "FB2 exceeds byte budget.")
        r.out.members_read = 1
        r.out.bytes_read = len(data)
    r.tick("xml", 0, 1)
    nodes = parse(r, data)
    if nodes:
        check(r, nodes)


def check(r, nodes):
    root = nodes[0]
    if root.tag != F + "FictionBook":
        r.fail("root", "Expected FictionBook in the 2.0 namespace.")
    r.version = "2.0"
    r.out.versions[r.path] = "2.0"
    if len(identifiers(r, nodes)) > r.lim.anchors:
        r.stop("limit.index", "ID budget exceeded.")
    desc = root.find(F + "description")
    if len(desc) != 1:
        r.error("description", "Expected one description.", root)
    bodies = root.find(F + "body")
    if not bodies or not bodies[0].find(F + "section"):
        r.error("body", "A main body with a section is required.", root)
    for d in desc:
        for section, fields in (
            ("title-info", ("author", "genre", "lang", "book-title")),
            ("document-info", ("author", "date", "id", "version")),
        ):
            group = d.find(F + section)
            if len(group) != 1:
                r.error("metadata", f"Expected one {section}.", d)
            for block in group:
                for key in fields:
                    children = block.find(F + key)
                    if not children:
                        r.error("required", f"Missing {key} in {section}.", block)
                    elif key not in ("author", "genre") and len(children) > 1:
                        r.error("repeated", f"Repeated {key}.", block)
                    elif key in ("lang", "book-title", "id") and not children[0].text:
                        r.warn("empty", f"Review empty {key}.", children[0])
    binaries = {b.get("id"): b for b in root.find(F + "binary") if b.get("id")}
    covers = set()
    for n in nodes:
        if n.tag == F + "coverpage":
            children = n.find(F + "image")
            if not children:
                r.error("cover", "Cover page has no image.", n)
            covers.update(children)
    refs = 0
    for i, n in enumerate(nodes):
        if i % 256 == 0:
            r.tick()
        if n.tag in (F + "author", F + "translator"):
            parts = {c.tag for c in n.children}
            if (
                F + "nickname" not in parts
                and not {F + "first-name", F + "last-name"} <= parts
            ):
                r.error("author", "Expected nickname or first and last names.", n)
            elif not any(
                c.text
                for c in n.children
                if c.tag in (F + "nickname", F + "first-name", F + "last-name")
            ):
                r.warn("empty_author", "Review blank author names.", n)
        elif n.tag == F + "genre" and " ".join(n.text.split()) not in GENRES:
            r.error("genre", "Unknown FictionBook genre code.", n)
        elif n.tag in (F + "lang", F + "src-lang") and (
            len(n.text) > 255 or not language(n.text)
        ):
            r.warn("language", "Review language identifier.", n)
        elif n.tag == F + "date" and "value" in n.attrs:
            value = n.get("value")
            try:
                if not re.fullmatch(
                    r"[0-9]{4}-[0-9]{2}-[0-9]{2}(?:Z|[+-][0-9]{2}:[0-9]{2})?", value
                ):
                    raise ValueError
                date.fromisoformat(value[:10])
            except ValueError:
                if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
                    r.error("calendar", "Invalid machine-readable calendar date.", n)
                else:
                    r.warn("date", "Review machine-readable calendar date.", n)
        elif n.tag == F + "year" and not re.fullmatch(
            r"-?[0-9]{4,}(?:Z|[+-][0-9]{2}:[0-9]{2})?", n.text
        ):
            r.warn("year", "Review publication year.", n)
        elif n.tag == F + "sequence":
            if "name" not in n.attrs:
                r.error("sequence", "Missing sequence name.", n)
            if "number" in n.attrs and not re.fullmatch(
                "[+-]?[0-9]+", n.get("number").strip()
            ):
                r.error("number", "Sequence number must be an integer.", n)
        elif n.tag == F + "binary":
            if not n.get("id") or not n.get("content-type"):
                r.error("binary", "Binary requires ID and media type.", n)
            if n.children:
                r.error("binary_structure", "Binary cannot contain child elements.", n)
            try:
                raw = n.text.encode("ascii").translate(None, b" \r\n\t")
                if not raw:
                    r.warn("empty_binary", "Empty embedded binary.", n)
                if base64.b64encode(base64.b64decode(raw, validate=True)) != raw:
                    raise ValueError
            except (ValueError, binascii.Error):
                r.error("base64", "Invalid base64 payload or padding.", n)
        elif n.tag == F + "image":
            refs += 1
            if refs > r.lim.references:
                r.stop("limit.references", "Too many image references.")
            href = n.get(XL)
            if not href:
                r.error("href", "Image needs an XLink href.", n)
            elif not href.startswith("#"):
                r.warn("external", "Nonlocal image was not fetched.", n)
            elif href[1:] not in binaries:
                if n in covers:
                    r.error("cover_target", "Cover references an absent binary.", n)
                else:
                    r.error("image", "Image references an absent binary.", n)
            elif not binaries[href[1:]].get("content-type").startswith("image/"):
                r.warn("media", "Image uses a non-image binary.", n)
