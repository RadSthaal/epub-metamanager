import io
import struct
import tarfile
import zlib
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


def png():
    def block(k, v):
        return struct.pack(">I", len(v)) + k + v + struct.pack(">I", zlib.crc32(k + v))

    return (
        b"\x89PNG\r\n\x1a\n"
        + block(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
        + block(b"IDAT", zlib.compress(b"\0\x00\x40\x80"))
        + block(b"IEND", b"")
    )


INFO = b'<ComicInfo><Title>Orbit</Title><Number>1.5</Number><Volume>3</Volume><PageCount>1</PageCount><Pages><Page Image="0"/></Pages></ComicInfo>'


def write_comic(p, fmt, items):
    if fmt == "cbz":
        with ZipFile(p, "w", ZIP_DEFLATED) as z:
            for name, data in items:
                zi = ZipInfo("placeholder")
                zi.filename = name
                zi.compress_type = ZIP_DEFLATED
                z.writestr(zi, data)
    else:
        with tarfile.open(p, "w", format=tarfile.USTAR_FORMAT) as z:
            for name, data in items:
                item = tarfile.TarInfo(name)
                item.size = len(data)
                z.addfile(item, io.BytesIO(data))
    return p


def comic_cases():
    yield "baseline", INFO
    yield (
        "other_enum",
        INFO.replace(b"<Pages>", b"<AgeRating>Imaginary</AgeRating><Pages>"),
    )
    for name, old, new in [
        ("decimal_volume", b">3<", b">3.5<"),
        ("overflow", b">3<", b">2147483648<"),
        ("wrong_namespace", b"<ComicInfo>", b'<ComicInfo xmlns="urn:bad">'),
        ("page_missing", b' Image="0"', b""),
        ("range", b'Image="0"', b'Image="2"'),
        ("count", b"<PageCount>1", b"<PageCount>2"),
        ("repeat", b"</Title>", b"</Title><Title>B</Title>"),
        ("order", b"<Title>Orbit</Title>", b"<Series>B</Series><Title>Orbit</Title>"),
        ("enum", b"<Pages>", b"<Manga>UnknownValue</Manga><Pages>"),
        ("empty_volume", b"<Volume>3</Volume>", b"<Volume/>"),
    ]:
        assert old in INFO
        yield name, INFO.replace(old, new)


if __name__ == "__main__":
    import sys

    d = Path(sys.argv[1])
    d.mkdir()
    for fmt in ("cbz", "cbt"):
        write_comic(
            d / ("sample." + fmt), fmt, [("001.png", png()), ("ComicInfo.xml", INFO)]
        )
