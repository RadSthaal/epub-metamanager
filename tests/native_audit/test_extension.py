from epub_audit import Limits, validate

from .fixtures import files, html, write
from .test_archive import OPF, Case
from .test_links import ONE


class Extra(Case):
    def test_manifest(self):
        for v in (2, 3):
            self.data = files(v)
            self.change(OPF, "<manifest>", '<manifest bogus="y">')
            self.check("package.attribute")

    def test_permitted(self):
        self.change(OPF, "<manifest>", '<manifest id="resources">')
        self.assertEqual(validate(write(self.path, self.data)).status, "checked")

    def test_item(self):
        self.change(OPF, 'id="ch"', 'id="ch" bogus="bad"')
        self.check("package.attribute")

    def test_namespace(self):
        self.change(OPF, '<item id="ch"', '<item xmlns="" id="ch"')
        self.check("package.manifest_child")

    def test_item_content(self):
        self.change(
            OPF,
            'media-type="application/xhtml+xml"/>',
            'media-type="application/xhtml+xml">oops</item>',
        )
        self.check("package.item_content")

    def test_spine_child(self):
        self.change(OPF, "</spine>", "<item/></spine>")
        self.check("package.spine_child")

    def test_extended(self):
        self.change(OPF, "<manifest>", '<manifest xmlns:t="urn:test" t:x="1">')
        self.assertEqual(self.check("package.extension").status, "checked")

    def test_name(self):
        self.data[ONE] = html(
            '<a name="legacy" id="start">Start</a><a href="#legacy">link</a>'
        )
        self.assertEqual(validate(write(self.path, self.data)).status, "checked")

    def test_limit_text(self):
        r = validate(write(self.path, self.data), limits=Limits(entries=3))
        self.assertIn("3 entries", r.to_text())
        self.assertFalse(r.complete)

    def test_data(self):
        self.data[ONE] = html(
            '<p id="start"><img alt="" src="data:image/png;base64,'
            + "a" * 4200
            + '"/></p>'
        )
        self.assertEqual(validate(write(self.path, self.data)).status, "checked")
