"""Original synthetic publications only."""

import warnings
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


def html(body, head="", lang="en"):
    return f'''<?xml version="1.0" encoding="UTF-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="{lang}">
<head><title>Test</title>{head}</head><body>{body}</body></html>'''


def files(v=3):
    meta = (
        '<meta property="dcterms:modified">2025-01-02T03:04:05Z</meta>'
        if v == 3
        else ""
    )
    nav = (
        '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
        if v == 3
        else '<item id="nav" href="toc.ncx" media-type="application/x-dtbncx+xml"/>'
    )
    toc = "" if v == 3 else ' toc="nav"'
    data = {
        "mimetype": "application/epub+zip",
        "META-INF/container.xml": """<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0"><rootfiles><rootfile full-path="Book/book.opf" media-type="application/oebps-package+xml"/></rootfiles></container>""",
        "Book/book.opf": f'''<package xmlns="http://www.idpf.org/2007/opf" version="{v}.0" unique-identifier="uid">
<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
<dc:identifier id="uid">urn:uuid:8ab06397-70ec-4148-9099-c00333e109f9</dc:identifier>
<dc:title>Test</dc:title><dc:language>en</dc:language>{meta}</metadata>
<manifest><item id="ch" href="one.xhtml" media-type="application/xhtml+xml"/>{nav}</manifest>
<spine{toc}><itemref idref="ch"/></spine></package>''',
        "Book/one.xhtml": html('<h1 id="start">Start</h1>'),
    }
    if v == 3:
        data["Book/nav.xhtml"] = html(
            '<nav epub:type="toc"><h1>Contents</h1><ol><li><a href="one.xhtml#start">Start</a></li></ol></nav>'
        )
    else:
        data["Book/one.xhtml"] = data["Book/one.xhtml"].replace(
            ' xmlns:epub="http://www.idpf.org/2007/ops"', ""
        )
        data[
            "Book/toc.ncx"
        ] = """<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1"><head>
<meta name="dtb:uid" content="urn:uuid:8ab06397-70ec-4148-9099-c00333e109f9"/>
<meta name="dtb:depth" content="1"/><meta name="dtb:totalPageCount" content="0"/><meta name="dtb:maxPageNumber" content="0"/></head>
<docTitle><text>Test</text></docTitle><navMap><navPoint id="p" playOrder="1"><navLabel><text>Start</text></navLabel><content src="one.xhtml#start"/></navPoint></navMap></ncx>"""
    return data


def write(path, data, *, duplicate=False, compress=False):
    with ZipFile(path, "w") as z:
        for name, body in data.items():
            # Preserve literal backslashes on Windows (ZipInfo.__init__ rewrites os.sep to '/')
            zi = ZipInfo("placeholder")
            zi.filename = name
            zi.compress_type = ZIP_DEFLATED if compress or name != "mimetype" else 0
            z.writestr(zi, body)
        if duplicate:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                z.writestr("mimetype", data["mimetype"])
    return Path(path)


if __name__ == "__main__":
    import argparse

    p = argparse.ArgumentParser()
    p.add_argument("new_directory")
    d = Path(p.parse_args().new_directory)
    d.mkdir()
    for v in (2, 3):
        write(d / f"sample{v}.epub", files(v))
