"""Gate A P0 regression suite: EPUB & FictionBook metadata identity and provenance (S01, S02, H01)."""
from __future__ import annotations

import gzip
import zipfile
from pathlib import Path

import pytest
from lxml import etree as E

import batch
import documents as d
import epub_metadata as em
import normalization as n
from tests.test_integrity_contract import OPF, build_synthetic_fixtures, rewrite


# ---------------------------------------------------------------------------
# S01: EPUB 2 & EPUB 3 creator and subject identity & refinement preservation
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("version", [2, 3])
def test_s01_two_author_whitespace_cleanup_preserves_ids_sorts_and_roles(tmp_path, version):
    p = build_synthetic_fixtures(tmp_path)[version - 2]
    two = (
        b'<dc:creator opf:role="aut" opf:file-as="Two, Writer">Writer Two</dc:creator>'
        if version == 2
        else b'<dc:creator id="second">Writer Two</dc:creator>'
             b'<meta refines="#second" property="file-as">Two, Writer</meta>'
             b'<meta refines="#second" property="role" scheme="marc:relators">aut</meta>'
    )
    rewrite(p, {OPF: lambda s: s.replace(b"Sample Author", b"Sample   Author").replace(b"</metadata>", two + b"</metadata>")})

    orig_bytes = p.read_bytes()
    b = em.Book(p)
    before_sort = b.fields["author_sort"]
    assert before_sort == "Author, Sample & Two, Writer"

    plan = n.analyze_book(b, em.DEFAULTS, profile_name="standard")
    pr = next(x for x in plan.proposals if x.rule_id == "text.clean" and x.original == "Sample   Author")
    assert pr.risk == "low" and not pr.review_required
    n.apply_approved_proposals(b, plan, [pr.id])
    assert b.path.read_bytes() == orig_bytes
    assert b.save(backup=True)

    # Independent XML inspection
    with zipfile.ZipFile(p) as z:
        opf_root = E.fromstring(z.read(OPF))
    creators = opf_root.findall(".//{http://purl.org/dc/elements/1.1/}creator")
    assert [c.text for c in creators] == ["Sample Author", "Writer Two"]
    if version == 2:
        assert creators[0].get("{http://www.idpf.org/2007/opf}file-as") == "Author, Sample"
        assert creators[1].get("{http://www.idpf.org/2007/opf}file-as") == "Two, Writer"
    else:
        assert creators[0].get("id") == "creator1"
        assert creators[1].get("id") == "second"
        raw = z.read(OPF) if False else zipfile.ZipFile(p).read(OPF)
        assert b'refines="#creator1"' in raw and b"Author, Sample" in raw
        assert b'refines="#second"' in raw and b"Two, Writer" in raw

    reopened = em.Book(p)
    assert reopened.fields["author_sort"] == before_sort

    # Repeated save + byte-identical backup restore
    reopened.fields["publisher"] = "Second Save Press"
    assert reopened.save(backup=False)
    assert em.Book(p).fields["author_sort"] == before_sort
    baks = em.list_backups(p)
    em.restore_backup(p, baks[0]["path"])
    assert p.read_bytes() == orig_bytes


def test_s01_epub3_subject_refinements_lang_and_bisac_preserved_manual_and_batch(tmp_path):
    p = build_synthetic_fixtures(tmp_path)[1]
    rewrite(
        p,
        {
            OPF: lambda s: s.replace(
                b"<dc:subject>Science Fiction</dc:subject>",
                b'<dc:subject id="s1" xml:lang="en">Science   Fiction</dc:subject>'
                b'<meta refines="#s1" property="authority">BISAC</meta>'
                b'<meta refines="#s1" property="term">FIC028000</meta>'
                b'<meta refines="#s1" property="custom:note">keep-me</meta>',
            )
        },
    )

    b = em.Book(p)
    # Normalization path
    plan = n.analyze_book(b, em.DEFAULTS, profile_name="standard")
    pr = next(x for x in plan.proposals if x.rule_id == "text.clean" and x.original == "Science   Fiction")
    n.apply_approved_proposals(b, plan, [pr.id])
    assert b.save(backup=True)

    with zipfile.ZipFile(p) as z:
        raw = z.read(OPF)
    for token in (b'id="s1"', b'xml:lang="en"', b'refines="#s1"', b"BISAC", b"FIC028000", b"keep-me", b">Science Fiction<"):
        assert token in raw

    # Batch edit adding a new tag must keep existing subject's refinements intact
    b2 = em.Book(p)
    batch.apply([b2], [{"field": "tags", "op": "add_tags", "a": "Space Opera"}])
    assert b2.save(backup=False)
    with zipfile.ZipFile(p) as z:
        raw2 = z.read(OPF)
    for token in (b'id="s1"', b'xml:lang="en"', b"BISAC", b"FIC028000", b"keep-me", b">Space Opera<"):
        assert token in raw2


def test_s01_ambiguous_multi_author_rewrite_refused_without_modifying_file(tmp_path):
    p = build_synthetic_fixtures(tmp_path)[1]
    two = b'<dc:creator id="second">Writer Two</dc:creator><meta refines="#second" property="file-as">Two, Writer</meta>'
    rewrite(p, {OPF: lambda s: s.replace(b"</metadata>", two + b"</metadata>")})
    orig_bytes = p.read_bytes()

    b = em.Book(p)
    # Simultaneous completely different names for BOTH rich creators is ambiguous
    b.fields["authors"] = ["Completely New One", "Completely New Two"]
    with pytest.raises(em.EpubError, match="Ambiguous authors edit"):
        b.save(backup=True)
    assert p.read_bytes() == orig_bytes
    assert b.fields["authors"] == ["Completely New One", "Completely New Two"]


def test_s01_reordering_two_authors_preserves_both_identities(tmp_path):
    p = build_synthetic_fixtures(tmp_path)[1]
    two = b'<dc:creator id="second">Writer Two</dc:creator><meta refines="#second" property="file-as">Two, Writer</meta>'
    rewrite(p, {OPF: lambda s: s.replace(b"</metadata>", two + b"</metadata>")})
    b = em.Book(p)
    b.fields["authors"] = ["Writer Two", "Sample Author"]
    assert b.save()
    with zipfile.ZipFile(p) as z:
        opf_root = E.fromstring(z.read(OPF))
    creators = opf_root.findall(".//{http://purl.org/dc/elements/1.1/}creator")
    assert [(c.get("id"), c.text) for c in creators] == [("second", "Writer Two"), ("creator1", "Sample Author")]


# ---------------------------------------------------------------------------
# S02: FictionBook genre vs keyword provenance across all 4 containers
# ---------------------------------------------------------------------------

def _write_fb2_variant(tmp_path: Path, ext: str, xml_bytes: bytes) -> Path:
    p = tmp_path / f"book.{ext}"
    if ext == "fb2":
        p.write_bytes(xml_bytes)
    elif ext == "fb2.gz":
        p.write_bytes(gzip.compress(xml_bytes))
    else:
        with zipfile.ZipFile(p, "w") as z:
            z.writestr("story.fb2", xml_bytes)
    return p


@pytest.mark.parametrize("ext", ["fb2", "fb2.gz", "fbz", "fb2.zip"])
@pytest.mark.parametrize("word", ["marketing", "adventure"])
def test_s02_fb2_keyword_provenance_and_match_attr_preserved(tmp_path, ext, word):
    raw = (
        '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
        '<description><title-info>'
        '<genre match="90">sf</genre>'
        '<author><nickname>Test</nickname></author>'
        '<book-title>Orbit</book-title>'
        f'<keywords>{word}, My   Shelf</keywords>'
        '<lang>sv</lang>'
        '</title-info><document-info><author><nickname>Maker</nickname></author>'
        '<date>2024</date><id>doc</id><version>1.0</version></document-info>'
        '</description><body><section><p>Sample</p></section></body></FictionBook>'
    ).encode("utf-8")
    p = _write_fb2_variant(tmp_path, ext, raw)
    orig_bytes = p.read_bytes()

    # Normalization edit of unrelated keyword
    b = d.open_document(p)
    plan = n.analyze_book(b, em.DEFAULTS, profile_name="standard")
    pr = next(x for x in plan.proposals if x.rule_id == "text.clean" and x.original == "My   Shelf")
    n.apply_approved_proposals(b, plan, [pr.id])
    assert b.save(backup=True)

    # Independent XML check
    reopened = d.open_document(p)
    ti = E.fromstring(reopened.raw).find(".//{*}title-info")
    genres = ti.findall("{*}genre")
    assert [(g.text, g.get("match")) for g in genres] == [("sf", "90")]
    assert ti.findtext("{*}keywords") == f"{word}, My Shelf"

    # Manual edit adding a custom tag must still keep `word` as a keyword, not a genre
    reopened.fields["tags"] = list(reopened.fields["tags"]) + ["Custom Tag"]
    assert reopened.save(backup=False)
    ti2 = E.fromstring(d.open_document(p).raw).find(".//{*}title-info")
    assert [g.text for g in ti2.findall("{*}genre")] == ["sf"]
    assert ti2.findtext("{*}keywords") == f"{word}, My Shelf, Custom Tag"

    # Exact backup restoration
    baks = em.list_backups(p)
    em.restore_backup(p, baks[0]["path"])
    assert p.read_bytes() == orig_bytes


# ---------------------------------------------------------------------------
# H01: FictionBook author identity preservation across all 4 containers
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("ext", ["fb2", "fb2.gz", "fbz", "fb2.zip"])
def test_h01_fb2_author_preserves_id_email_homepage_and_name_parts(tmp_path, ext):
    raw = (
        '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
        '<description><title-info>'
        '<genre>sf</genre>'
        '<author>'
        '<first-name>Mary   Ann</first-name>'
        '<last-name>North</last-name>'
        '<home-page>https://example.org/mary</home-page>'
        '<email>test@example.org</email>'
        '<id>person1</id>'
        '</author>'
        '<book-title>Orbit</book-title><lang>sv</lang>'
        '</title-info><document-info><author><nickname>Test</nickname></author>'
        '<date>2024</date><id>doc</id><version>1.0</version></document-info>'
        '</description><body><section><p>Sample</p></section></body></FictionBook>'
    ).encode("utf-8")
    p = _write_fb2_variant(tmp_path, ext, raw)
    orig_bytes = p.read_bytes()

    b = d.open_document(p)
    plan = n.analyze_book(b, em.DEFAULTS, profile_name="standard")
    pr = next(x for x in plan.proposals if x.rule_id == "text.clean" and x.original == "Mary   Ann North")
    n.apply_approved_proposals(b, plan, [pr.id])
    assert b.save(backup=True)

    person = E.fromstring(d.open_document(p).raw).find(".//{*}title-info/{*}author")
    assert person.findtext("{*}first-name") == "Mary Ann"
    assert person.findtext("{*}middle-name") is None
    assert person.findtext("{*}last-name") == "North"
    assert person.findtext("{*}home-page") == "https://example.org/mary"
    assert person.findtext("{*}email") == "test@example.org"
    assert person.findtext("{*}id") == "person1"

    baks = em.list_backups(p)
    em.restore_backup(p, baks[0]["path"])
    assert p.read_bytes() == orig_bytes


def test_h01_fb2_ambiguous_multi_author_rewrite_refused_safely(tmp_path):
    raw = (
        '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
        '<description><title-info>'
        '<genre>sf</genre>'
        '<author><first-name>Alice</first-name><last-name>One</last-name><email>a@example.org</email><id>p1</id></author>'
        '<author><first-name>Bob</first-name><last-name>Two</last-name><email>b@example.org</email><id>p2</id></author>'
        '<book-title>Orbit</book-title><lang>sv</lang>'
        '</title-info><document-info><author><nickname>Test</nickname></author>'
        '<date>2024</date><id>doc</id><version>1.0</version></document-info>'
        '</description><body><section><p>Sample</p></section></body></FictionBook>'
    ).encode("utf-8")
    p = _write_fb2_variant(tmp_path, "fb2", raw)
    orig_bytes = p.read_bytes()

    b = d.open_document(p)
    b.fields["authors"] = ["Charlie Three", "Dana Four"]
    with pytest.raises(em.EpubError, match="Ambiguous FictionBook author edit"):
        b.save(backup=True)
    assert p.read_bytes() == orig_bytes
    assert b.fields["authors"] == ["Charlie Three", "Dana Four"]


def test_s01_duplicate_bare_and_enriched_creator_preserves_file_as(tmp_path):
    """Real-world EPUBs can contain duplicate <dc:creator> elements where the first
    copy is bare and a later copy carries opf:file-as or EPUB 3 refinements; Pass 1
    deduplication must retain the richer element so untouched author_sort is preserved."""
    p = build_synthetic_fixtures(tmp_path)[0]
    rewrite(
        p,
        {
            OPF: lambda s: s.replace(
                b'<dc:creator opf:role="aut" opf:file-as="Author, Sample">Sample Author</dc:creator>',
                b'<dc:creator opf:role="aut">Sample Author</dc:creator>'
                b'<dc:creator opf:role="aut" opf:file-as="Author, Sample">Sample Author</dc:creator>',
            )
        },
    )
    b = em.Book(p)
    assert b.fields["author_sort"] == "Author, Sample"
    b.fields["authors"] = ["Sample Author", "Co Author"]
    assert b.save(backup=False)
    reopened = em.Book(p)
    assert reopened.fields["authors"] == ["Sample Author", "Co Author"]
    assert reopened.fields["author_sort"] == "Author, Sample"
    opf = E.fromstring(reopened.raw)
    creators = opf.findall(".//{http://purl.org/dc/elements/1.1/}creator")
    assert len(creators) == 2
    assert creators[0].get("{http://www.idpf.org/2007/opf}file-as") == "Author, Sample"


def test_s01_duplicate_bare_and_enriched_subject_preserves_refinements(tmp_path):
    p = build_synthetic_fixtures(tmp_path)[1]
    rewrite(
        p,
        {
            OPF: lambda s: s.replace(
                b"</metadata>",
                b'<dc:subject>Fiction</dc:subject>'
                b'<dc:subject id="s1" xml:lang="en">Fiction</dc:subject>'
                b'<meta refines="#s1" property="authority">BISAC</meta>'
                b'<meta refines="#s1" property="term">FIC000000</meta>'
                b"</metadata>",
            )
        },
    )
    b = em.Book(p)
    b.fields["tags"] = ["Fiction", "Drama"]
    assert b.save(backup=False)
    opf = E.fromstring(em.Book(p).raw)
    sub = [el for el in opf.findall(".//{http://purl.org/dc/elements/1.1/}subject") if (el.text or "").strip() == "Fiction"]
    assert len(sub) == 1
    assert sub[0].get("id") == "s1"
    assert sub[0].get("{http://www.w3.org/XML/1998/namespace}lang") == "en"
    refs = opf.xpath(".//*[local-name()='meta' and @refines='#s1']")
    assert {m.get("property"): (m.text or "").strip() for m in refs} == {"authority": "BISAC", "term": "FIC000000"}


# ---------------------------------------------------------------------------
# RC3 S01: Distinct EPUB identities, complementary duplicates, ambiguous removal
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("kind", ["creator", "subject"])
def test_rc3_s01_distinct_epub3_identities_preserved_across_norm_batch_reorder_and_repeat(tmp_path, kind):
    p = build_synthetic_fixtures(tmp_path)[1]
    field = "authors" if kind == "creator" else "tags"
    dirty_val = "Sample   Author" if kind == "creator" else "Science   Fiction"
    clean_val = " ".join(dirty_val.split())
    extra = (
        f'<dc:{kind} id="u1" xml:lang="de" xmlns:x="urn:ext" x:tag="one">Alex</dc:{kind}>'
        f'<dc:{kind} id="u2" xml:lang="en">Alex</dc:{kind}>'
        '<meta refines="#u2" property="alternate-script" xml:lang="fr">Alexandre</meta>'
        '<meta refines="#u2" property="authority">BISAC</meta>'
        '<meta refines="#u2" property="term">FIC000000</meta>'
    )
    rewrite(
        p,
        {
            OPF: lambda s: s.replace(b"</metadata>", extra.encode() + b"</metadata>").replace(
                clean_val.encode(), dirty_val.encode()
            )
        },
    )

    # 1. Normalization cleanup of another entry preserves both distinct 'Alex' identities & order
    b = em.Book(p)
    plan = n.analyze_book(b, em.DEFAULTS, profile_name="standard")
    pr = next(x for x in plan.proposals if x.original == dirty_val and x.rule_id == "text.clean")
    n.apply_approved_proposals(b, plan, [pr.id])
    assert b.save(backup=True)

    opf = E.fromstring(em.Book(p).raw)
    alex_els = [el for el in opf.findall(f".//{{*}}{kind}") if (el.text or "").strip() == "Alex"]
    assert [el.get("id") for el in alex_els] == ["u1", "u2"]
    assert alex_els[0].get("{http://www.w3.org/XML/1998/namespace}lang") == "de"
    assert alex_els[0].get("{urn:ext}tag") == "one"
    assert alex_els[1].get("{http://www.w3.org/XML/1998/namespace}lang") == "en"
    assert opf.xpath('string(//*[@refines="#u2" and @property="alternate-script"])') == "Alexandre"
    assert opf.xpath('string(//*[@refines="#u2" and @property="authority"])') == "BISAC"
    assert opf.xpath('string(//*[@refines="#u2" and @property="term"])') == "FIC000000"

    # 2. Manual addition + reorder + repeated save preserve both identities & refinements
    b2 = em.Book(p)
    added = "Co Author" if kind == "creator" else "Space Opera"
    if kind == "subject":
        batch.apply([b2], [{"field": "tags", "op": "add_tags", "a": added}])
    else:
        b2.fields[field] = ["Alex", "Alex", clean_val, added]
    assert b2.save(backup=False)
    b3 = em.Book(p)
    b3.fields["publisher"] = "Repeat Save Press"
    assert b3.save(backup=False)

    opf3 = E.fromstring(em.Book(p).raw)
    alex3 = [el for el in opf3.findall(f".//{{*}}{kind}") if (el.text or "").strip() == "Alex"]
    assert [el.get("id") for el in alex3] == ["u1", "u2"]
    assert alex3[0].get("{urn:ext}tag") == "one"
    assert opf3.xpath('string(//*[@refines="#u2" and @property="alternate-script"])') == "Alexandre"

    # 3. Ambiguous single-copy removal of one 'Alex' must be refused preserving bytes & staged draft
    b4 = em.Book(p)
    orig_bytes = p.read_bytes()
    reduced = list(b4.fields[field])
    reduced.remove("Alex")
    b4.fields[field] = reduced
    with pytest.raises(em.EpubError, match="(?i)ambig"):
        b4.save(backup=False)
    assert p.read_bytes() == orig_bytes
    assert b4.fields[field] == reduced

    # 4. Explicit removal of ALL 'Alex' copies succeeds cleanly
    b5 = em.Book(p)
    b5.fields[field] = [v for v in b5.fields[field] if v != "Alex"]
    assert b5.save(backup=False)
    opf5 = E.fromstring(em.Book(p).raw)
    assert [el for el in opf5.findall(f".//{{*}}{kind}") if (el.text or "").strip() == "Alex"] == []


def test_rc3_s01_epub2_complementary_duplicates_preserved_on_coauthor_and_repeat_save(tmp_path):
    p = build_synthetic_fixtures(tmp_path)[0]
    rewrite(
        p,
        {
            OPF: lambda s: s.replace(
                b'<dc:creator opf:role="aut"',
                b'<dc:creator xml:lang="de">Sample Author</dc:creator><dc:creator opf:role="aut"',
            )
        },
    )
    b = em.Book(p)
    b.fields["authors"] = ["Sample Author", "Second Author"]
    assert b.save(backup=True)

    # Repeated save must remain stable and retain both complementary elements
    b2 = em.Book(p)
    b2.fields["publisher"] = "Repeat Press"
    assert b2.save(backup=False)

    opf = E.fromstring(em.Book(p).raw)
    people = [el for el in opf.findall(".//{*}creator") if (el.text or "").strip() == "Sample Author"]
    assert len(people) == 2
    assert any(el.get("{http://www.w3.org/XML/1998/namespace}lang") == "de" for el in people)
    assert any(el.get("{http://www.idpf.org/2007/opf}file-as") == "Author, Sample" for el in people)
    assert any((el.text or "").strip() == "Second Author" for el in opf.findall(".//{*}creator"))


# ---------------------------------------------------------------------------
# RC3 S02: Simultaneous FictionBook <genre> + <keywords> dual membership
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("variant", ["fb2", "fb2.gz", "fbz", "fb2.zip"])
@pytest.mark.parametrize("dual_term", ["sf", "marketing", "adventure"])
def test_rc3_s02_fb2_dual_genre_and_keyword_membership_preserved_all_containers(tmp_path, variant, dual_term):
    raw = (
        '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
        '<description><title-info>'
        f'<genre match="70">{dual_term}</genre>'
        '<author><nickname>Test</nickname></author>'
        '<book-title>Orbit</book-title>'
        f'<keywords>{dual_term}, My   Shelf, Custom Tag</keywords>'
        '<lang>sv</lang>'
        '</title-info><document-info><author><nickname>Maker</nickname></author>'
        '<date>2024</date><id>doc</id><version>1.0</version></document-info>'
        '</description><body><section><p>Sample</p></section></body></FictionBook>'
    ).encode("utf-8")
    p = _write_fb2_variant(tmp_path, variant, raw)

    # 1. Normalization cleanup of another keyword preserves dual membership + match="70"
    b = d.open_document(p)
    plan = n.analyze_book(b, em.DEFAULTS, profile_name="standard")
    pr = next(x for x in plan.proposals if x.original == "My   Shelf" and x.rule_id == "text.clean")
    n.apply_approved_proposals(b, plan, [pr.id])
    assert b.save(backup=True)

    root = E.fromstring(d.open_document(p).raw)
    genres = [(g.text or "").strip() for g in root.findall(".//{*}title-info/{*}genre")]
    match_attr = root.find(".//{*}title-info/{*}genre").get("match")
    kws = [x.strip() for x in (root.findtext(".//{*}title-info/{*}keywords") or "").split(",") if x.strip()]
    assert genres == [dual_term]
    assert match_attr == "70"
    assert kws == [dual_term, "My Shelf", "Custom Tag"]

    # 2. Manual tag edit + unrelated edit + repeated save preserve dual membership
    b2 = d.open_document(p)
    b2.fields["tags"] = list(b2.fields["tags"]) + ["Extra Note"]
    assert b2.save(backup=False)
    b3 = d.open_document(p)
    b3.fields["title"] = "Orbit Revised"
    assert b3.save(backup=False)

    root3 = E.fromstring(d.open_document(p).raw)
    genres3 = [(g.text or "").strip() for g in root3.findall(".//{*}title-info/{*}genre")]
    kws3 = [x.strip() for x in (root3.findtext(".//{*}title-info/{*}keywords") or "").split(",") if x.strip()]
    assert genres3 == [dual_term]
    assert root3.find(".//{*}title-info/{*}genre").get("match") == "70"
    assert kws3 == [dual_term, "My Shelf", "Custom Tag", "Extra Note"]


# ---------------------------------------------------------------------------
# RC3 H01: Undisplayed FictionBook <nickname> and person metadata preservation
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("variant", ["fb2", "fb2.gz", "fbz", "fb2.zip"])
def test_rc3_h01_fb2_undisplayed_nickname_and_person_meta_preserved_all_containers(tmp_path, variant):
    raw = (
        '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
        '<description><title-info>'
        '<genre>sf</genre>'
        '<author xml:lang="en">'
        '<first-name>Alex</first-name><middle-name>Q.</middle-name><last-name>North</last-name>'
        '<nickname>A.N.</nickname>'
        '<home-page>https://example.org/alex</home-page>'
        '<email>a@example.org</email>'
        '<id>aa</id>'
        '</author>'
        '<author><first-name>Sam</first-name><last-name>West</last-name><nickname>S.W.</nickname><id>bb</id></author>'
        '<book-title>Orbit</book-title><lang>sv</lang>'
        '</title-info><document-info><author><nickname>Maker</nickname></author>'
        '<date>2024</date><id>doc</id><version>1.0</version></document-info>'
        '</description><body><section><p>Sample</p></section></body></FictionBook>'
    ).encode("utf-8")
    p = _write_fb2_variant(tmp_path, variant, raw)

    # 1. Case-only edit on author 1 preserves middle-name, nickname, home-page, email, id, attr, and author 2
    b = d.open_document(p)
    assert b.fields["authors"] == ["Alex Q. North", "Sam West"]
    b.fields["authors"] = ["ALEX Q. North", "Sam West"]
    assert b.save(backup=True)

    # 2. Repeated save after unrelated edit preserves all person subtrees
    b2 = d.open_document(p)
    b2.fields["title"] = "Orbit II"
    assert b2.save(backup=False)

    authors = E.fromstring(d.open_document(p).raw).findall(".//{*}title-info/{*}author")
    assert len(authors) == 2
    a0, a1 = authors
    assert a0.get("{http://www.w3.org/XML/1998/namespace}lang") == "en"
    assert a0.findtext("{*}first-name") == "ALEX"
    assert a0.findtext("{*}middle-name") == "Q."
    assert a0.findtext("{*}last-name") == "North"
    assert a0.findtext("{*}nickname") == "A.N."
    assert a0.findtext("{*}home-page") == "https://example.org/alex"
    assert a0.findtext("{*}email") == "a@example.org"
    assert a0.findtext("{*}id") == "aa"
    assert a1.findtext("{*}nickname") == "S.W."
    assert a1.findtext("{*}id") == "bb"

    # 3. Replacing a full-name+nickname person with a conflicting mononym refuses safely
    b3 = d.open_document(p)
    orig_bytes = p.read_bytes()
    b3.fields["authors"] = ["DifferentNick", "Sam West"]
    with pytest.raises(em.EpubError, match="(?i)ambig"):
        b3.save(backup=False)
    assert p.read_bytes() == orig_bytes
    assert b3.fields["authors"] == ["DifferentNick", "Sam West"]
