import copy
import unittest
from dataclasses import replace

import metadata_normalizer as m


class Core(unittest.TestCase):
    def setUp(self):
        self.x = {
            "title": "  A  title ",
            "date": "2024/2/29",
            "series_index": "003.50",
            "private": {"x": [1, 2]},
        }

    def test_select(self):
        before = copy.deepcopy(self.x)
        r = m.analyze(self.x, "epub3")
        p = next(x for x in r.proposals if x.field == ("date",))
        y = m.apply(self.x, r, [p.id])
        self.assertEqual(y, dict(self.x, date="2024-02-29"))
        y["private"]["x"].append(9)
        self.assertEqual(before, self.x)

    def test_stale(self):
        r = m.analyze(self.x, "epub3")
        self.x["private"]["x"].append(7)
        self.assertFalse(m.fresh(self.x, r))
        with self.assertRaises(ValueError):
            m.apply(self.x, r, [])

    def test_forge(self):
        r = m.analyze(self.x, "epub3")
        p = replace(r.proposals[0], proposed="evil")
        with self.assertRaises(ValueError):
            m.apply(self.x, replace(r, proposals=(p,)), [p.id])

    def test_repeat(self):
        r = m.analyze(self.x, "epub3")
        self.assertEqual(r, m.analyze(dict(reversed(list(self.x.items()))), "epub3"))
        y = m.apply(self.x, r, [p.id for p in r.proposals])
        self.assertEqual(y["series_index"], "3.50")
        self.assertFalse(m.propose(y, "epub3"))

    def test_fb(self):
        for fmt in ("fb2", "fb2.zip", "fbz", "fb2.gz", "pdf"):
            self.assertFalse(m.propose({"series_index": "002.50"}, fmt))

    def test_calendar(self):
        for s in ("2023/2/29", "12/1/2025", "2020-13", "2020-00-31", "0000"):
            self.assertFalse(m.propose({"date": s}, "epub2"))
        self.assertEqual(m.propose({"date": "2004/2"}, "cbt")[0].proposed, "2004-02")

    def test_profile(self):
        cfg = m.profile("custom", rules=["date.iso"])
        self.assertEqual(cfg, m.load_profile(cfg.to_json()))
        self.assertEqual(len(m.propose(self.x, "epub3", cfg)), 1)
        for t in (
            '{"x":"1"}',
            '{"name":1}',
            '{"rules":["oops"]}',
            '{"name":"custom","name":"standard"}',
        ):
            with self.assertRaises(ValueError):
                m.load_profile(t)

    def test_unknown(self):
        with self.assertRaises(ValueError):
            m.analyze({}, "cbr")

    def test_approval(self):
        x = {"series_index": "001"}
        r = m.analyze(x, "cbz")
        with self.assertRaises(ValueError):
            m.apply(x, r, [r.proposals[0].id])
        self.assertEqual(
            m.apply(x, r, [r.proposals[0].id], reviewed=True)["series_index"], "1"
        )
