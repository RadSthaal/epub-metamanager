import json
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

from document_audit import Limits, validate

from .books import fiction_cases, write_fb
from .comics import INFO, comic_cases, png, write_comic


class Comics(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.p = Path(d.name) / "test"

    def book(self, fmt="cbz", data=INFO, items=None, **options):
        if items is None:
            items = [("001.png", png()), ("ComicInfo.xml", data)]
        p = write_comic(self.p, fmt, items)
        before = p.read_bytes()
        out = validate(p, fmt, **options)
        self.assertEqual(p.read_bytes(), before)
        return out

    def test_comics(self):
        for fmt in ("cbz", "cbt"):
            r = self.book(fmt)
            self.assertEqual(r.status, "checked", r.to_text())
            self.assertEqual(r.diagnostics, [])

    def test_schema_cases(self):
        for family, cases in [("comic", comic_cases), ("fiction", fiction_cases)]:
            for name, data in cases():
                out = (
                    self.book(data=data)
                    if family == "comic"
                    else validate(write_fb(self.p, "fb2", data), "fb2")
                )
                if name in ("baseline", "other_enum", "empty_volume", "overlay"):
                    self.assertEqual(out.status, "checked", f"{family}:{name}")
                else:
                    self.assertTrue(out.diagnostics, f"{family}:{name} expected findings")

    def test_absence(self):
        for fmt in ("cbz", "cbt"):
            r = self.book(fmt, items=[("a.png", png())])
            self.assertTrue(r.complete)
            self.assertEqual(r.status, "checked")
            self.assertIn("comic.optional", r.to_text())

    def test_no_images(self):
        self.assertFalse(self.book(items=[("ComicInfo.xml", INFO)]).complete)

    def test_signature(self):
        self.assertIn("comic.signature", self.book(items=[("x.jpg", png())]).to_text())

    def test_order(self):
        self.assertIn(
            "comic.order",
            self.book(items=[("10.png", png()), ("2.png", png())]).to_text(),
        )

    def test_duplicate(self):
        for fmt in ("cbz", "cbt"):
            self.assertIn(
                "archive.duplicate",
                self.book(fmt, items=[("X.png", png()), ("x.png", png())]).to_text(),
            )
            self.assertIn(
                "comic.duplicate_info",
                self.book(
                    fmt, items=[("ComicInfo.xml", INFO), ("sub/ComicInfo.xml", INFO)]
                ).to_text(),
            )

    def test_escape(self):
        for fmt in ("cbz", "cbt"):
            for name in ("../a.png", "/absolute.png", "C:/file.png", "a\\b.png"):
                self.assertFalse(self.book(fmt, items=[(name, png())]).complete)

    def test_special(self):
        for kind in (
            tarfile.SYMTYPE,
            tarfile.LNKTYPE,
            tarfile.FIFOTYPE,
            tarfile.CHRTYPE,
        ):
            with tarfile.open(self.p, "w") as tar:
                info = tarfile.TarInfo("link")
                info.type = kind
                tar.addfile(info)
            self.assertFalse(validate(self.p, "cbt").complete)

    def test_truncated(self):
        for fmt in ("cbz", "cbt"):
            self.book(fmt)
            self.p.write_bytes(self.p.read_bytes()[:128])
            self.assertFalse(validate(self.p, fmt).complete)

    def test_tar_integrity(self):
        self.book("cbt")
        raw = self.p.read_bytes()
        for bad in (b"A" + raw[1:], raw[:-1] + b"x", raw[:2048]):
            self.p.write_bytes(bad)
            self.assertFalse(validate(self.p, "cbt").complete)

    def test_budget(self):
        for fmt in ("cbz", "cbt"):
            for lim in (
                Limits(xml=10),
                Limits(entries=1),
                Limits(total=50),
                Limits(archive=200),
            ):
                self.assertFalse(self.book(fmt, limits=lim).complete)

    def test_cancel(self):
        for fmt in ("cbz", "cbt"):
            events = []
            r = self.book(
                fmt,
                progress=lambda *x, log=events: log.append(x),
                cancel=lambda log=events: len(log) > 1,
            )
            self.assertTrue(r.cancelled)

    def test_page(self):
        self.assertIn(
            "comic.range",
            self.book(data=INFO.replace(b'Image="0"', b'Image="-1"')).to_text(),
        )
        self.assertIn(
            "comic.integer",
            self.book(data=INFO.replace(b'Image="0"', b'Image="1.5"')).to_text(),
        )

    def test_date(self):
        self.assertIn(
            "comic.date",
            self.book(
                data=b"<ComicInfo><Year>2025</Year><Month>2</Month><Day>29</Day></ComicInfo>"
            ).to_text(),
        )

    def test_malformed(self):
        for raw in (b"<", b"<!DOCTYPE x [<!ENTITY x 'test'>]><ComicInfo/>"):
            self.assertFalse(self.book(data=raw).complete)

    def test_cli(self):
        self.book()
        cli = subprocess.run(
            [
                sys.executable,
                "-m",
                "document_audit",
                str(self.p),
                "--format",
                "cbz",
                "--json",
            ],
            capture_output=True,
            check=True,
        )
        self.assertEqual(json.loads(cli.stdout)["validator"], "native.comic")
