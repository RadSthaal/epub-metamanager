"""Defensive checks on tiny local synthetic data."""

import io
import json
import random
import struct
import subprocess
import sys
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from epub_audit import Limits, validate

from .fixtures import files, html, write
from .test_archive import CON, OPF, Case
from .test_links import NAV, ONE


class Security(Case):
    def test_big_ratio(self):
        self.data["s"] = b"0" * 300000
        r = self.check("limit.ratio")
        self.assertEqual(r.bytes_read, 0)

    def test_real_output(self):
        self.data["payload"] = b"A" * 300000
        raw = bytearray(write(self.path, self.data).read_bytes())
        local = raw.rfind(b"PK\x03\x04")
        central = raw.rfind(b"PK\x01\x02")
        for p in (local + 22, central + 24):
            struct.pack_into("<I", raw, p, 1)
        self.path.write_bytes(raw)
        r = validate(self.path)
        self.assertIn("exceed declared", r.to_text())
        self.assertLess(r.bytes_read, 65536)

    def test_symlink(self):
        write(self.path, self.data)
        with ZipFile(self.path, "a") as z:
            info = ZipInfo("link")
            info.create_system = 3
            info.external_attr = 0o120777 << 16
            z.writestr(info, "../file")
        self.assertIn("native.archive.symlink", validate(self.path).to_text())

    def test_metadata_forgery(self):
        for off, fmt, val, expected in [
            (8, "H", 1, "archive.encrypted"),
            (10, "H", 12, "archive.compression"),
            (42, "I", 0, "archive.invalid"),
            (24, "I", 0xFFFFFFFF, "archive.zip64"),
        ]:
            raw = bytearray(write(self.path, self.data).read_bytes())
            struct.pack_into("<" + fmt, raw, raw.rfind(b"PK\x01\x02") + off, val)
            self.path.write_bytes(raw)
            self.assertIn(expected, validate(self.path).to_text())

    def test_many_entries(self):
        self.data.update({f"i{i}": "" for i in range(4097)})
        self.check("limit.directory")

    def test_descriptor(self):
        class Pipe(io.BytesIO):
            def seek(self, *args):
                raise io.UnsupportedOperation()

        b = Pipe()
        with ZipFile(b, "w") as z:
            for name, data in self.data.items():
                z.writestr(name, data, 0 if name == "mimetype" else ZIP_DEFLATED)
        self.path.write_bytes(b.getvalue())
        report = validate(self.path)
        self.assertEqual(report.status, "checked", report.to_text())

    def test_canonical_collisions(self):
        for a, b in (("ß", "ss"), ("é", "e\u0301"), ("a", "A")):
            self.data = files() | {a: b"a", b: b"b"}
            self.check("archive.duplicate")

    def test_local_extra(self):
        with ZipFile(self.path, "w") as z:
            info = ZipInfo("mimetype")
            info.extra = b"\x01\x50\x00\x00"
            for name, data in self.data.items():
                z.writestr(info if name == "mimetype" else name, data)
        self.assertIn("archive.mime_header", validate(self.path).to_text())

    def test_deep(self):
        self.data[ONE] = html("<div>" * 110 + "</div>" * 110)
        self.check("limit.structure")

    def test_doctype(self):
        self.data[ONE] = (
            '<!DOCTYPE html SYSTEM "https://example.invalid/entities.dtd">\n'
            + html('<p id="start">Hi</p>').split("\n", 1)[1]
        )
        p = write(self.path, self.data)
        with (
            patch("socket.socket", side_effect=AssertionError),
            patch("subprocess.Popen", side_effect=AssertionError),
        ):
            r = validate(p)
            self.assertEqual(r.status, "checked", r.to_text())

    def test_dtd_utf16(self):
        self.data[ONE] = '<!DOCTYPE html [<!ENTITY x "a">]><html>&x;</html>'.encode(
            "utf-16"
        )
        self.check("xml.declaration")

    def test_utf16(self):
        self.data[ONE] = self.data[ONE].replace("UTF-8", "UTF-16").encode("utf-16")
        r = validate(write(self.path, self.data))
        self.assertEqual(r.status, "checked", r.to_text())

    def test_bad_encoding(self):
        self.change(ONE, "UTF-8", "unknown")
        self.check("xml.encoding")

    def test_budget(self):
        self.data[ONE] = html('<a id="start" href="#a">a</a><p id="a"/>')
        for limits, code in [
            (Limits(nodes=4), "limit.structure"),
            (Limits(anchors=1), "limit.index"),
            (Limits(references=1), "limit.references"),
        ]:
            r = validate(write(self.path, self.data), limits=limits)
            self.assertIn(code, r.to_text())
            self.assertFalse(r.complete)

    def test_bad_uri(self):
        self.data[ONE] = html('<a href="' + "a" * 4100 + '"/>')
        self.check("limit.url")

    def test_cancel_midway(self):
        log = []
        r = validate(
            write(self.path, self.data),
            progress=lambda *x: log.append(x),
            cancel=lambda: bool(log) and log[-1][0] == "resources",
        )
        self.assertTrue(r.cancelled)
        self.assertLess(r.members_read, 5)

    def test_random_mutations(self):
        base = write(self.path, self.data).read_bytes()
        rng = random.Random(434)
        for i in range(200):
            raw = bytearray(base)
            raw[rng.randrange(len(raw))] ^= 1 << rng.randrange(8)
            self.path.write_bytes(raw)
            json.loads(validate(self.path).to_json())

    def test_cli(self):
        for outcome in (0, 1, 2):
            if outcome == 1:
                self.change(NAV, "#start", "#no")
            p = write(self.path, self.data)
            if outcome == 2:
                p.write_bytes(b"bad")
            result = subprocess.run(
                [sys.executable, "-m", "epub_audit", str(p), "--json"],
                capture_output=True,
                check=False,
                timeout=10,
            )
            self.assertEqual(result.returncode, outcome)
            self.assertEqual(json.loads(result.stdout)["format_version"], 1)


class MoreCases(Case):
    def test_nav_target(self):
        self.change(OPF, 'idref="ch"', 'idref="nav"')
        self.check("navigation.spine")

    def test_baseref(self):
        self.change(ONE, "<head>", '<head><base href="https://example.invalid/"/>')
        self.assertFalse(self.check("reference.base").complete)

    def test_multiple_roots(self):
        self.change(
            CON,
            "</rootfiles>",
            '<rootfile full-path="Book/alt.opf" media-type="application/oebps-package+xml"/></rootfiles>',
        )
        self.data["Book/alt.opf"] = self.data[OPF]
        r = validate(write(self.path, self.data))
        self.assertEqual(len(r.versions), 2)
        self.assertEqual(r.members_read, len(self.data))
        self.assertEqual(r.status, "checked", r.to_text())

    def test_css_limit(self):
        self.data[ONE] = html("<style>p{color:#fff}</style>")
        r = validate(write(self.path, self.data), limits=Limits(css=10))
        self.assertIn("limit.css", r.to_text())

    def test_large_stored_and_deflate(self):
        self.data["img.bin"] = random.Random(1).randbytes(1024 * 1024)
        r = validate(write(self.path, self.data))
        self.assertEqual(r.status, "checked")
        self.assertEqual(r.members_read, len(self.data))

    def test_css_depth(self):
        self.data[ONE] = html("<style>" + "(" * 100 + ")</style>")
        self.check("limit.css_depth")

    def test_css_aggregate(self):
        self.data[ONE] = html('<p style="color:#aaa"/>' * 5)
        report = validate(write(self.path, self.data), limits=Limits(css_total=30))
        self.assertIn("limit.css_total", report.to_text())

    def test_refines(self):
        self.change(
            OPF,
            "</metadata>",
            '<meta property="title-type" refines="#missing">main</meta></metadata>',
        )
        self.check("metadata.refines")

    def test_list_children(self):
        self.data[ONE] = html("<ul><p>Bad</p></ul>")
        self.check("content.list")

    def test_basic_positive(self):
        self.data[ONE] = html(
            '<h1 id="start">Title</h1><ol><li><a href="#top">Back</a></li></ol>'
        )
        self.assertEqual(validate(write(self.path, self.data)).status, "checked")
