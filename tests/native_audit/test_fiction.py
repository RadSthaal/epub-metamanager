import json
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

from document_audit import Limits, validate

from .books import FB, fiction_cases, write_fb
from .fixtures import files, write


class Fiction(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.p = Path(d.name) / "candidate"

    def fb(self, data=FB, fmt="fb2", **kwargs):
        return validate(write_fb(self.p, fmt, data), fmt, **kwargs)

    def test_formats(self):
        for fmt in ("fb2", "fbz", "fb2.zip", "fb2.gz"):
            p = write_fb(self.p.with_suffix("." + fmt), fmt)
            before = p.read_bytes()
            r = validate(p)
            self.assertEqual(r.status, "checked", r.to_text())
            self.assertEqual(before, p.read_bytes())
            self.assertEqual(json.loads(r.to_json())["validator"], "native.fb2")

    def test_defects(self):
        for k, data in fiction_cases():
            with self.subTest(case=k):
                out = self.fb(data)
                if k not in ("baseline", "overlay"):
                    self.assertTrue(out.diagnostics, k)
                for d in out.diagnostics:
                    self.assertNotIn("epub-33", d.specification or "")

    def test_cover(self):
        self.assertIn(
            "native.fb2.cover_target", self.fb(FB.replace(b"#pic", b"#no")).to_text()
        )

    def test_image(self):
        self.assertIn(
            "native.fb2.image", self.fb(FB.replace(b"#pic", b"#no")).to_text()
        )

    def test_xml(self):
        self.assertFalse(self.fb(b"<broken>").complete)

    def test_entity(self):
        self.assertFalse(self.fb(b'<!DOCTYPE x [<!ENTITY x "a">]>' + FB).complete)

    def test_body(self):
        self.assertIn(
            "native.fb2.body", self.fb(FB.replace(b"section", b"sec")).to_text()
        )

    def test_limits(self):
        for fmt in ("fb2", "fbz", "fb2.gz"):
            self.assertFalse(self.fb(fmt=fmt, limits=Limits(xml=120)).complete)
        self.assertFalse(self.fb(fmt="fb2.gz", limits=Limits(ratio=1)).complete)

    def test_gzip(self):
        p = write_fb(self.p, "fb2.gz")
        original = p.read_bytes()
        for data in (
            original + original,
            original[:-1],
            b"bad",
            original[:-6] + b"123456",
        ):
            p.write_bytes(data)
            self.assertFalse(validate(p, "fb2.gz").complete)

    def test_zip(self):
        for name in ("../x", "extra.fb2"):
            with ZipFile(self.p, "w") as z:
                z.writestr("a.fb2", FB)
                z.writestr(name, FB)
            self.assertFalse(validate(self.p, "fbz").complete)

    def test_cancel(self):
        self.assertTrue(self.fb(cancel=lambda: True).cancelled)

    def test_epub(self):
        r = validate(write(self.p, files()), "epub")
        self.assertEqual(r.status, "checked")
        self.assertEqual(r.to_dict()["advisories"], 1)

    def test_diag(self):
        r = self.fb(
            FB.replace(b"image ", b"image l:other='x' ").replace(b"#pic", b"#x"),
            limits=Limits(diagnostics=1),
        )
        self.assertFalse(r.complete)
        self.assertTrue(r.report.truncated)
