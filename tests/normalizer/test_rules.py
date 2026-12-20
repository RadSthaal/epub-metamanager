import copy
import json
import subprocess
import sys
import unittest

import metadata_normalizer as m
from metadata_normalizer.core import loads
from metadata_normalizer.values import isbn, isbn13


class Review(unittest.TestCase):
    def changes(self, data, fmt="epub3", **options):
        before = copy.deepcopy(data)
        r = m.analyze(data, fmt, m.profile("advanced", **options))
        self.assertEqual(before, data)
        return {p.rule_id: p.proposed for p in r.proposals}

    def test_unicode(self):
        for v, w in [
            (" A\u030a  B ", "Å B"),
            (" 你好　世界 ", "你好　世界"),
            (" العربية\u200f ", "العربية\u200f"),
            (" ﬁ ", "ﬁ"),
            ("  A\u00a0B ", "A\u00a0B"),
        ]:
            self.assertEqual(self.changes({"title": v})["text.clean"], w)

    def test_styled(self):
        for title in ("iPhone", "NASA", "eBay", "k.d. lang", "McCloud", "Title\nNew"):
            self.assertFalse(self.changes({"title": title}))

    def test_controls(self):
        self.assertEqual(self.changes({"title": "a\0b"})["text.controls"], "a b")

    def test_title(self):
        r = m.analyze({"title": "abc__test.epub", "subtitle": "test.epub"}, "epub2")
        self.assertTrue(
            {"title.subtitle", "title.filename"} <= {x.rule_id for x in r.findings}
        )
        self.assertFalse(self.changes({"title": " "}))

    def test_sort(self):
        self.assertEqual(
            self.changes({"title": "The Way"}, articles=["The"])["title.sort"],
            "Way, The",
        )
        self.assertNotIn(
            "title.sort",
            self.changes({"title": "The Way", "title_sort": "Keep"}, articles=["The"]),
        )

    def test_capitalization(self):
        p = m.propose({"title": "my title"}, "epub3", m.profile("advanced"))[0]
        self.assertEqual(p.risk, "ambiguous")
        self.assertEqual(p.proposed, "My title")

    def test_punctuation(self):
        self.assertEqual(
            self.changes({"title": "A—B"}, punctuation={"—": "–"})["text.punctuation"],
            "A–B",
        )

    def test_cultural(self):
        for who in (
            "Björk",
            "王小明",
            "Chinua Achebe",
            "Ana de la Cruz",
            "The Group, Inc.",
        ):
            self.assertFalse(self.changes({"authors": [who]}, order="family"))

    def test_order(self):
        person = {
            "name": "Ana de la Cruz Jr.",
            "given": "Ana",
            "family": "de la Cruz",
            "suffix": "Jr.",
            "kind": "person",
            "role": "author",
            "id": "p1",
        }
        x = {"authors": [person]}
        changes = self.changes(x, order="family")
        self.assertEqual(changes["author.order"], "de la Cruz, Ana Jr.")
        self.assertEqual(changes["author.sort"], changes["author.order"])
        person["name"] = changes["author.order"]
        self.assertEqual(
            self.changes(x, order="given")["author.order"], "Ana de la Cruz Jr."
        )

    def test_organization(self):
        self.assertFalse(
            self.changes(
                {"authors": [{"kind": "organization", "name": "A B"}]},
                author_aliases={"A B": "New"},
            )
        )

    def test_initials(self):
        self.assertEqual(
            self.changes({"authors": [{"name": "J R Example", "kind": "person"}]})[
                "author.initials"
            ],
            "J. R. Example",
        )

    def test_roles(self):
        x = {
            "contributors": [
                {"name": " Anna ", "role": "editor", "identity": "123"},
                {"name": "Anna", "role": "illustrator"},
            ],
            "authors": ["A", "B"],
        }
        r = m.analyze(x, "epub3")
        p = r.proposals[0]
        self.assertIn("author.duplicate", [n.rule_id for n in r.findings])
        y = m.apply(x, r, [p.id])
        self.assertEqual(y["contributors"][0], dict(x["contributors"][0], name="Anna"))
        self.assertEqual(y["contributors"][1], x["contributors"][1])

    def test_alias(self):
        self.assertEqual(
            self.changes({"authors": ["First"]}, author_aliases={"first": "Second"})[
                "author.alias"
            ],
            "Second",
        )

    def test_fb2_tags(self):
        for fmt in ("fb2", "fb2.zip", "fbz", "fb2.gz"):
            x = {"tags": [" sci "], "genres": ["sci"], "keywords": ["sci"]}
            r = m.analyze(x, fmt, m.profile("advanced", genre_aliases={"sci": "sf"}))
            self.assertEqual(
                [(p.field, p.proposed) for p in r.proposals], [(("genres", 0), "sf")]
            )
            self.assertFalse(self.changes(x, fmt, genre_aliases={"sci": "not_a_genre"}))

    def test_genre(self):
        catalog = ["Mystery", "Other"]
        x = {"tags": ["mystery", "MYSTERY", "Own tag"]}
        r = m.analyze(x, "epub3", m.profile("advanced", catalog=catalog))
        self.assertIn("genre.duplicate", [n.rule_id for n in r.findings])
        self.assertEqual(catalog, ["Mystery", "Other"])
        self.assertEqual([p.proposed for p in r.proposals], ["Mystery", "Mystery"])
        self.assertEqual(
            self.changes(x, hierarchy={"mystery": "Fiction / Mystery"})[
                "genre.hierarchy"
            ],
            "Fiction / Mystery",
        )

    def test_languages(self):
        for value, expected in [
            ("EN_us", "en-US"),
            ("zh_hant_tw", "zh-Hant-TW"),
            ("Eng_GB", "en-GB"),
            ("ES_419", "es-419"),
            ("Svenska", "sv"),
            ("古典", "ja"),
            ("en_US_u_ca_gregory", "en-US-u-ca-gregory"),
            ("x_PRIV", "x-priv"),
        ]:
            self.assertIn(
                expected,
                self.changes({"language": value}, languages={"古典": "ja"}).values(),
            )
        for s in (
            "english or spanish",
            "en--gb",
            "en-u",
            "en-GB-US",
            "en-Latn-Latn",
            "123",
            "not_a_language_value!",
        ):
            self.assertFalse(self.changes({"language": s}))

    def test_valid_isbn(self):
        self.assertEqual(isbn("0-8044-2957-x"), "080442957X")
        self.assertEqual(isbn13("0-306-40615-2"), "9780306406157")
        self.assertEqual(isbn("978-0-306-40615-7"), "9780306406157")

    def test_bad_isbn(self):
        for s in (
            "0000000000",
            "0-306-40615-3",
            "9780306406158",
            "030!6406152",
            "12345",
            "ISBN-13: 0306406152",
            "abc",
            "978030640615X",
        ):
            self.assertIsNone(isbn(s))
            self.assertFalse(self.changes({"isbn": s}))

    def test_scheme(self):
        x = {
            "identifiers": [
                {"scheme": "ISBN-10", "value": "0-306-40615-2"},
                {"scheme": "Other", "value": " 42 "},
            ]
        }
        self.assertEqual(self.changes(x), {"isbn.format": "0306406152"})

    def test_doi_uuid(self):
        x = {
            "identifiers": [
                {"value": "https://doi.org/10.1000/aBc", "scheme": "DOI"},
                {"value": "{ABCDEF1234567890ABCDEF1234567890}", "scheme": "UUID"},
            ]
        }
        self.assertEqual(
            self.changes(x),
            {
                "doi.format": "10.1000/aBc",
                "uuid.format": "abcdef12-3456-7890-abcd-ef1234567890",
            },
        )

    def test_duplicate_id(self):
        x = {
            "isbn": "0306406152",
            "identifiers": [{"scheme": "ISBN", "value": "9780306406157"}],
        }
        self.assertIn(
            "identifier.duplicate", [f.rule_id for f in m.analyze(x, "epub3").findings]
        )

    def test_conflict(self):
        x = {"isbn": "0-306-40615-2"}
        r = m.analyze(x, "epub3", m.profile("advanced"))
        self.assertEqual(len(r.conflicts), 1)
        with self.assertRaises(ValueError):
            m.apply(x, r, r.conflicts[0], reviewed=True)
        self.assertEqual(
            m.apply(x, r, [r.conflicts[0][1]], reviewed=True)["isbn"], "9780306406157"
        )

    def test_partial(self):
        self.assertEqual(self.changes({"date": " 2020 "})["date.iso"], "2020")
        self.assertFalse(self.changes({"date": "2020/2"}, "pdf"))

    def test_decimal(self):
        self.assertEqual(
            self.changes({"series_index": "000.1234567890123456789000"})[
                "series.number"
            ],
            "0.1234567890123456789000",
        )
        self.assertFalse(self.changes({"series_index": "1e200"}))

    def test_comic(self):
        self.assertFalse(
            self.changes(
                {"format": "1.5", "isbn": "0-306-40615-2", "series_index": "Special"},
                "cbz",
            )
        )
        self.assertEqual(self.changes({"format": "002"}, "cbt")["series.volume"], "2")

    def test_publisher(self):
        self.assertEqual(
            self.changes(
                {"publisher": "Press"}, publisher_aliases={"press": "Press Ltd"}
            )["publisher.alias"],
            "Press Ltd",
        )
        self.assertIn(
            "publisher.duplicate",
            [
                f.rule_id
                for f in m.analyze({"publisher": ["Press", "press"]}, "epub2").findings
            ],
        )

    def test_html(self):
        x = {"description": '<p><a href="x">A</a></p>\r\n<p>B</p>'}
        self.assertFalse(m.propose(x, "epub2"))
        self.assertEqual(self.changes(x), {"description.plain": "A\n\nB"})

    def test_unsafe_markup(self):
        for v in ("<p>unclosed", "<!DOCTYPE p><p>Hi</p>", "<script>alert(1)</script>"):
            self.assertFalse(self.changes({"description": v}))

    def test_lines(self):
        self.assertEqual(
            self.changes({"description": "A\r\n\r\n\r\nB"})["description.blanks"],
            "A\n\nB",
        )

    def test_formats(self):
        for fmt in m.FORMATS:
            x = {"title": " Test ", "unknown": {"name": " x "}}
            r = m.analyze(x, fmt)
            self.assertEqual(len(r.proposals), 1)
            y = m.apply(x, r, [r.proposals[0].id])
            self.assertEqual(y["unknown"], x["unknown"])
            self.assertFalse(m.propose(y, fmt))

    def test_profile_safety(self):
        for options in (
            {"publisher_aliases": {"a": "b", "b": "a"}},
            {"languages": {"test": "?"}},
            {"catalog": ["a", "A"]},
            {"rules": ["run"]},
            {"order": "eval"},
        ):
            with self.assertRaises(ValueError):
                m.profile("custom", **options)

    def test_json(self):
        for s in ('{"x":Infinity}', "[" * 5000 + "]" * 5000, '{"x":1,"x":2}', "1e500"):
            with self.assertRaises(ValueError):
                loads(s)
        a = []
        a.append(a)
        with self.assertRaises(ValueError):
            m.analyze({"x": a}, "pdf")

    def test_cli(self):
        result = subprocess.run(
            [sys.executable, "-m", "metadata_normalizer", "epub3", "-", "--json"],
            input=b'{"title":"  X "}',
            capture_output=True,
            check=True,
        )
        self.assertEqual(json.loads(result.stdout)["proposals"][0]["proposed"], "X")


class Collection(unittest.TestCase):
    def test_groups(self):
        records = [
            {
                "title": "A",
                "authors": ["García"],
                "publisher": "A.B.",
                "series": "Books",
                "tags": ["sci-fi"],
                "isbn": "0306406152",
            },
            {
                "title": "B",
                "authors": ["Garcia"],
                "publisher": "AB",
                "series": "books",
                "tags": ["Sci Fi"],
                "isbn": "9780306406157",
            },
        ]
        before = copy.deepcopy(records)
        r = m.analyze_collection(records)
        self.assertEqual(records, before)
        self.assertEqual(
            {g.field for g in r.groups if g.rule_id == "collection.spelling"},
            {"publisher", "series", "authors", "tags"},
        )
        self.assertIn("collection.conflict", [g.rule_id for g in r.groups])
        self.assertEqual(r, m.analyze_collection(records))

    def test_cancel(self):
        log = []
        r = m.analyze_collection(
            [{}] * 100, progress=lambda i, n: log.append(i), cancel=lambda: len(log) > 5
        )
        self.assertTrue(r.cancelled)
        self.assertEqual(r.scanned, 5)

    def test_large(self):
        r = m.analyze_collection(
            {"title": str(i), "publisher": "Press"} for i in range(10000)
        )
        self.assertTrue(r.complete)
        self.assertEqual(r.scanned, 10000)

    def test_cap(self):
        self.assertFalse(m.analyze_collection([{}, {}], max_records=1).complete)


class Independence(unittest.TestCase):
    def test_all_presets(self):
        for name in ("conservative", "standard", "advanced", "custom"):
            cfg = m.profile(name)
            self.assertEqual(cfg, m.load_profile(cfg.to_json()))

    def test_canonical(self):
        x = {
            "title": " Test ",
            "language": "zh_hant_tw",
            "authors": [" Anne "],
            "isbn": "0-306-40615-2",
            "series_index": "000.25",
            "description": "A\r\nB",
            "date": "2024/2",
        }
        r = m.analyze(x, "epub3")
        out = m.apply(x, r, [p.id for p in r.proposals])
        self.assertFalse(m.propose(out, "epub3"))

    def test_unrelated(self):
        x = {"title": " X ", "tags": ["First ", " Second"], "raw": {"xml": "<p/>"}}
        r = m.analyze(x, "pdf")
        p = next(p for p in r.proposals if p.field == ("tags", 1))
        self.assertEqual(m.apply(x, r, [p.id]), dict(x, tags=["First ", "Second"]))

    def test_wrong_id(self):
        x = {"title": " x "}
        r = m.analyze(x, "pdf")
        with self.assertRaises(ValueError):
            m.apply(x, r, ["not-a-selection"])


class Guardrails(unittest.TestCase):
    def test_strict_low_only(self):
        for fmt in m.FORMATS:
            x = {
                "series_index": "0002",
                "title": " A ",
                "isbn": "0-306-40615-2",
                "language": "Swedish",
            }
            ps = m.propose(x, fmt, m.profile("conservative"))
            self.assertTrue(all(not p.review_required for p in ps))
            if fmt in ("cbz", "cbt"):
                self.assertFalse(any(p.field == ("series_index",) for p in ps))

    def test_long_titles_shared_ids(self):
        refs = [{"scheme": "doi", "value": f"10.1000/{i}"} for i in range(120)]
        rows = [{"title": "Z" * 50000 + x, "identifiers": refs} for x in ("A", "B")]
        result = m.analyze_collection(rows)
        self.assertEqual(
            sum(g.rule_id == "collection.conflict" for g in result.groups), 120
        )
        self.assertTrue(all(len(v) <= 256 for g in result.groups for v in g.examples))
        self.assertLess(len(result.to_json()), 200000)

    def test_xml_noncharacters(self):
        self.assertFalse(m.propose({"title": " Title\uffff "}, "epub2"))
