from epub_audit import Limits, validate

from .fixtures import files, html, write
from .test_archive import OPF, Case

ONE = "Book/one.xhtml"
NAV = "Book/nav.xhtml"
NCX = "Book/toc.ncx"


class Checks(Case):
    def clean(self):
        report = validate(write(self.path, self.data))
        self.assertEqual(report.status, "checked", report.to_text())

    def test_metadata(self):
        for a, b, code in [
            ('id="uid"', 'id="ch"', "document.duplicate_id"),
            (
                'unique-identifier="uid"',
                'unique-identifier="absent"',
                "metadata.identifier",
            ),
            (">en<", ">bad_tag<", "metadata.language"),
            (">Test<", "> <", "metadata.required"),
            ("01-02T", "02-30T", "metadata.modified"),
            ("dcterms:modified", "dc:date", "metadata.modified"),
            ("03:04:05Z", "03:04:05+00:00", "metadata.modified"),
        ]:
            self.data = files()
            self.change(OPF, a, b)
            self.check(code)

    def test_language_and_refinement(self):
        for tag in ("zh-Hant-TW", "x-a", "i-klingon", "sv-SE", "en-US-u-ca-gregory"):
            self.data = files()
            self.change(OPF, ">en<", f">{tag}<")
            self.change(
                OPF,
                "</metadata>",
                '<meta property="dcterms:modified" refines="#uid">2024-01-02T00:00:00Z</meta></metadata>',
            )
            self.clean()

    def test_dc_date(self):
        self.change(OPF, "</metadata>", "<dc:date>2025-02-29</dc:date></metadata>")
        self.check("metadata.date")

    def test_ncx(self):
        self.data = files(2)
        self.change(NCX, "one.xhtml#start", "one.xhtml#absent")
        self.check("reference.fragment")
        self.change(NCX, "navMap", "none")
        self.check("navigation.ncx_map")
        self.change(OPF, ' toc="nav"', "")
        self.check("navigation.ncx_item")

    def test_nav(self):
        for key, a, b, code in [
            (OPF, 'properties="nav"', "", "count"),
            (NAV, "epub:type", "other", "toc"),
            (NAV, "ol", "ul", "list"),
            (NAV, ">Start<", "><", "label"),
            (NAV, "href=", "other=", "href"),
        ]:
            self.data = files()
            self.change(key, a, b)
            self.check("navigation." + code)

    def test_unicode(self):
        self.data["Book/é +雪.xhtml"] = self.data.pop(ONE)
        self.change(OPF, "one.xhtml", "%C3%A9%20+%E9%9B%AA.xhtml")
        self.change(
            NAV, "one.xhtml#start", "../Book/e%CC%81%20+雪.xhtml?x=3#t%3Aa%2Bb%25"
        )
        self.change("Book/é +雪.xhtml", "start", "t:a+b%")
        self.clean()

    def test_anchor(self):
        self.data[ONE] = html(
            '<p id="start"><a href="#start">ok</a><a href="#no">bad</a></p>'
        )
        d = next(
            x
            for x in self.check("reference.fragment").diagnostics
            if x.id.endswith(".fragment")
        )
        self.assertEqual((d.resource, d.line), (ONE, 3))
        self.assertGreater(d.column, 1)

    def test_malformed(self):
        for href in (
            "%ff",
            "%",
            "../../a",
            "a%2fb",
            "%2e%2e/../no",
            "bad\\file",
            "%00",
        ):
            self.data[ONE] = html(f'<a href="{href}">go</a>')
            self.check("reference.invalid")

    def test_external(self):
        self.data[ONE] = html(
            '<p id="start"><a href="https://example.invalid/a#x">x</a><a href="mailto:a@example.com">e</a><a href="#epubcfi(/2)">c</a></p>'
        )
        self.clean()

    def test_broken_assets(self):
        self.data[ONE] = html(
            '<img src="absent.jpg" alt="Photo"/>',
            '<link rel="stylesheet" href="none.css"/>',
        )
        r = self.check("reference.missing")
        self.assertIn("image target", r.to_text())
        self.assertIn("stylesheet target", r.to_text())

    def test_duplicate_anchor(self):
        self.data[ONE] = html('<p id="start"/><p id="start"/>')
        self.check("document.duplicate_id")

    def test_forward(self):
        self.data = {
            k: self.data[k]
            for k in ("mimetype", NAV, ONE, OPF, "META-INF/container.xml")
        }
        self.clean()

    def test_truncate(self):
        self.data[ONE] = html('<img src="x"/>' * 200)
        r = validate(write(self.path, self.data), limits=Limits(diagnostics=3))
        self.assertTrue(r.truncated)
        self.assertEqual(len(r.diagnostics), 3)
