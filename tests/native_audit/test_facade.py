import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import document_audit
import epub_audit

from .books import write_fb
from .comics import INFO, png, write_comic
from .fixtures import files, write


class Unified(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.p = Path(folder.name) / "candidate.tmp"

    def test_api_same(self):
        for v in (2, 3):
            write(self.p, files(v))
            self.assertEqual(
                epub_audit.validate(self.p),
                document_audit.validate(self.p, "epub").report,
            )

    def test_pdf_unavailable(self):
        with self.assertRaises(ValueError):
            document_audit.validate(self.p, "pdf")
        cli = subprocess.run(
            [sys.executable, "-m", "document_audit", str(self.p.with_suffix(".pdf"))],
            capture_output=True,
            check=False,
        )
        self.assertEqual(cli.returncode, 2)
        self.assertNotIn(b"checked", cli.stdout)

    def test_budget_not_success(self):
        for fmt in document_audit.FORMATS:
            if fmt == "epub":
                write(self.p, files())
            elif fmt.startswith("fb"):
                write_fb(self.p, fmt)
            else:
                write_comic(self.p, fmt, [("a.png", png()), ("ComicInfo.xml", INFO)])
            out = document_audit.validate(
                self.p, fmt, limits=document_audit.Limits(archive=8)
            )
            raw = json.loads(out.to_json())
            self.assertFalse(raw["complete"])
            self.assertEqual(raw["status"], "incomplete")
            self.assertGreater(raw["errors"], 0)
            self.assertGreaterEqual(raw["elapsed_ms"], 0)

    def test_cli_no_third_party(self):
        write_fb(self.p, "fbz")
        cli = subprocess.run(
            [
                sys.executable,
                "-S",
                "-m",
                "document_audit",
                str(self.p),
                "--format",
                "fbz",
                "--json",
            ],
            capture_output=True,
            check=True,
        )
        self.assertEqual(json.loads(cli.stdout)["status"], "checked")
