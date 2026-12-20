"""Original QA samples. Opaque bytes need not be decodable pictures."""

import gzip
from zipfile import ZIP_DEFLATED, ZipFile

FB = b"""<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" xmlns:l="http://www.w3.org/1999/xlink">
<description><title-info><genre>sf</genre><author><nickname>Test</nickname></author>
<book-title>Orbit</book-title><date value="2024-02-29">2024</date>
<coverpage><image l:href="#pic"/></coverpage><lang>sv-SE</lang><sequence name="Orbit" number="2"/></title-info>
<document-info><author><nickname>Maker</nickname></author><date>2024</date><id>doc</id><version>1.0</version></document-info></description>
<body><section><p id="a">Sample</p><image l:href="#pic"/></section></body>
<binary content-type="image/png" id="pic">YWJj</binary></FictionBook>"""


def fiction_cases():
    yield "baseline", FB
    for name, old, new in [
        ("genre", b">sf<", b">invented<"),
        ("title", b"<book-title>Orbit</book-title>", b""),
        ("nickname", b"<nickname>Test</nickname>", b""),
        ("lang", b"sv-SE", b"bad_tag"),
        ("number", b'number="2"', b'number="1.25"'),
        ("calendar", b"2024-02-29", b"2023-02-29"),
        ("binary", b"YWJj", b"^^^!"),
        ("image_link", b"#pic", b"#lost"),
        ("id", b'id="a"', b'id="pic"'),
        ("overlay", b"<body>", b'<body bogus="x">'),
        ("namespace", b"fictionbook/2.0", b"fictionbook/9.0"),
    ]:
        assert old in FB
        yield name, FB.replace(old, new, 1)


def write_fb(p, fmt, data=FB):
    if fmt in ("fbz", "fb2.zip"):
        with ZipFile(p, "w", ZIP_DEFLATED) as z:
            z.writestr("texts/Book.fb2", data)
    else:
        p.write_bytes(gzip.compress(data, mtime=0) if fmt == "fb2.gz" else data)
    return p


if __name__ == "__main__":
    import sys
    from pathlib import Path

    d = Path(sys.argv[1])
    d.mkdir()
    for fmt in ("fb2", "fb2.zip", "fbz", "fb2.gz"):
        write_fb(d / ("sample." + fmt), fmt)
