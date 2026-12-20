import json
import tempfile
import unittest
from pathlib import Path

from epub_audit import Limits, validate


class API(unittest.TestCase):
    def test_bad_path(self):
        with tempfile.TemporaryDirectory() as d:
            result = validate(Path(d) / "absent")
            self.assertEqual(json.loads(result.to_json())["status"], "incomplete")
            self.assertIn("native.engine.io", result.to_text())

    def test_cancel(self):
        log = []
        r = validate("absent", progress=lambda *x: log.append(x), cancel=lambda: True)
        self.assertEqual(r.status, "cancelled")
        self.assertEqual(log, [("open", 0, 0)])

    def test_limits(self):
        with self.assertRaises(ValueError):
            Limits(entries=0)
