import tempfile
import unittest
from pathlib import Path

from epub_audit import Limits, validate

from .fixtures import files, write

OPF = "Book/book.opf"
CON = "META-INF/container.xml"


class Case(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path = Path(d.name) / "candidate.tmp"
        self.data = files()

    def check(self, code, **kw):
        report = validate(write(self.path, self.data, **kw))
        self.assertIn(
            "native." + code, [d.id for d in report.diagnostics], report.to_text()
        )
        return report

    def change(self, key, a, b):
        self.assertIn(a, self.data[key])
        self.data[key] = self.data[key].replace(a, b)


class ArchiveTests(Case):
    def test_baselines(self):
        for v in (2, 3):
            write(self.path, files(v))
            before = self.path.read_bytes()
            r = validate(self.path)
            self.assertEqual(r.status, "checked", r.to_text())
            self.assertEqual(r.members_read, 5)
            self.assertEqual(self.path.read_bytes(), before)
            self.assertEqual(r.versions[OPF], f"{v}.0")

    def test_junk(self):
        self.path.write_bytes(b"bad")
        self.assertEqual(
            validate(self.path).diagnostics[0].id, "native.archive.invalid"
        )

    def test_duplicate(self):
        self.check("archive.duplicate", duplicate=True)

    def test_paths(self):
        for name in ("../a", "/abs", "a/../b", "x\\y", "C:/a", "a//b"):
            self.data = files() | {name: b"x"}
            self.check("archive.path")

    def test_mime(self):
        self.check("archive.mime_header", compress=True)
        self.data["mimetype"] = self.data.pop("mimetype") + " "
        self.check("archive.mime_header")
        self.check("archive.mime_value")
        del self.data["mimetype"]
        self.check("archive.mime_missing")

    def test_crc(self):
        p = write(self.path, self.data)
        p.write_bytes(p.read_bytes().replace(b"epub+zip", b"epub+bad"))
        self.assertIn("CRC", validate(p).to_text())

    def test_container(self):
        self.change(CON, "Book/book.opf", "Book/no.opf")
        self.check("container.package_missing")
        self.change(CON, "application/oebps-package+xml", "bad")
        self.check("container.type")
        self.data[CON] = "<x/>"
        self.check("container.rootfiles")
        self.data[CON] = "<"
        self.check("xml.syntax")
        del self.data[CON]
        self.check("container.missing")

    def test_opf(self):
        for a, b, code in [
            ("2007/opf", "wrong", "namespace"),
            ("3.0", "3.3", "version"),
            ('idref="ch"', 'idref="missing"', "idref"),
            ("<itemref", '<itemref linear="no"', "linear"),
            ("one.xhtml", "bad.xhtml", "missing"),
            ("one.xhtml", "nav.xhtml", "duplicate_href"),
            ('id="ch"', 'id="ch" fallback="ch"', "fallback_cycle"),
        ]:
            self.data = files()
            self.change(OPF, a, b)
            self.check("package." + code)

    def test_limits(self):
        for kw in (
            {"entries": 1},
            {"total": 40},
            {"ratio": 1},
            {"xml": 20},
            {"depth": 2},
            {"archive": 100},
        ):
            self.assertFalse(
                validate(write(self.path, self.data), limits=Limits(**kw)).complete
            )

    def test_entity(self):
        self.data[CON] = (
            '<!DOCTYPE container [<!ENTITY x SYSTEM "file:///absent">]><container>&x;</container>'
        )
        self.check("xml.declaration")
