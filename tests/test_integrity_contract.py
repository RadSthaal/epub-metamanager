"""Audit contract. All books and provider responses are synthetic."""

import io
import json
import logging
import os
import shutil
import sqlite3
import subprocess
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from lxml import etree as ET
from PIL import Image
from test_release_prep import make_img, make_pdf

import app_logging
import batch
import cache
import content_cleanup as cc
import documents as d
import epub_metadata as em
import genres
import providers
import renamer
from tools.epubcheck_compat_runner import build_synthetic_fixtures

OPF = "OEBPS/content.opf"
CHAPTER = "OEBPS/ch1.xhtml"


@pytest.fixture
def epub(tmp_path):
    return build_synthetic_fixtures(tmp_path)[1]


def rewrite(p, changes):
    with zipfile.ZipFile(p) as z:
        items = {n: z.read(n) for n in z.namelist()}
    for key, value in changes.items():
        items[key] = value(items[key]) if callable(value) else value
    with zipfile.ZipFile(p, "w") as z:
        z.comment = b"audit-note"
        for n, v in items.items():
            i = zipfile.ZipInfo(n)
            if n == CHAPTER:
                i.comment = b"entry-note"
            z.writestr(i, v)


@pytest.fixture
def fb(tmp_path):
    p = tmp_path / "book.fb2"
    p.write_text(
        f'''<FictionBook xmlns="{d.FB2_NS}"><description><title-info><genre match="74">sf</genre><author><first-name>Ada</first-name><last-name>North</last-name></author><book-title>Ön</book-title><lang>sv</lang></title-info><document-info><author><nickname>Test</nickname></author><date>2026</date><id>x</id><version>1</version></document-info></description><body><section><p>Story åäö</p></section></body></FictionBook>''',
        encoding="utf-8",
    )
    validate(p.read_bytes(), "FB2_SCHEMA")
    return d.open_document(p)


def validate(raw, key):
    if os.getenv(key):
        parser = ET.XMLParser(no_network=True, resolve_entities=False)
        ET.XMLSchema(ET.parse(os.environ[key], parser)).assertValid(
            ET.fromstring(raw, parser)
        )


def refused(b):
    before = b.path.read_bytes()
    with pytest.raises(em.EpubError):
        b.save()
    assert b.path.read_bytes() == before


@pytest.mark.parametrize("metadata", [True, False])
def test_01_cleanup_dirty(epub, metadata):
    key, tag = (OPF, b"dc:description") if metadata else (CHAPTER, b"p")
    close = b"</metadata>" if metadata else b"</body>"
    rewrite(
        epub,
        {
            key: lambda s: s.replace(
                close,
                b"<" + tag + b">Read https://example.org/b </" + tag + b">" + close,
            )
        },
    )
    b = em.Book(epub)
    before = epub.read_bytes()
    b.fields["title"] = "UNAPPROVED"
    b.set_cover(make_img(24, 36))
    ids = [f.finding_id for f in cc.scan_epub_content(b, "example.org", {})]
    assert ids
    with pytest.raises(em.EpubError):
        cc.apply_content_cleanup(b, "example.org", {}, ids)
    assert (
        epub.read_bytes() == before
        and b.cover_new
        and b.fields["title"] == "UNAPPROVED"
    )


def test_02_shared_cover(epub):
    red = make_img(48, 72, color="red")
    plate = "OEBPS/plate.png"
    rewrite(
        epub,
        {
            OPF: lambda s: s.replace(
                b"</manifest>",
                b'<item id="plate" href="plate.png" properties="cover-image" media-type="image/png"/></manifest>',
            ),
            CHAPTER: lambda s: s.replace(
                b"</body>", b'<p>Figure<img src="plate.png" alt="diagram"/></p></body>'
            ),
            plate: red,
        },
    )
    b = em.Book(epub)
    b.set_cover(make_img(48, 72, color="blue"))
    b.save()
    with zipfile.ZipFile(epub) as z:
        assert z.read(plate) == red
    assert Image.open(io.BytesIO(b.cover_bytes())).getpixel((0, 0)) == (0, 0, 255)


def test_03_multilingual(tmp_path):
    x = f'''<rdf:RDF xmlns:rdf="{d.RDF_NS}" xmlns:dc="{d.DC_NS}"><rdf:Description rdf:about=""><dc:title><rdf:Alt><rdf:li xml:lang="x-default">English</rdf:li><rdf:li xml:lang="sv">Svenska</rdf:li></rdf:Alt></dc:title><dc:language><rdf:Bag><rdf:li>en</rdf:li><rdf:li>sv</rdf:li></rdf:Bag></dc:language></rdf:Description></rdf:RDF>'''
    p = make_pdf(tmp_path / "book.pdf", title="English", xmp_xml=x)
    b = d.open_document(p)
    b.fields["tags"] = ["Tag"]
    b.save()
    from pypdf import PdfReader

    xml = ET.fromstring(PdfReader(p).trailer["/Root"]["/Metadata"].get_data())
    assert (
        xml.findtext(
            './/{*}title/{*}Alt/{*}li[@{http://www.w3.org/XML/1998/namespace}lang="sv"]'
        )
        == "Svenska"
    )
    assert [n.text for n in xml.findall(".//{*}language/{*}Bag/{*}li")] == ["en", "sv"]


def test_04_required_author(fb):
    fb.fields["authors"] = []
    refused(fb)


def test_04_mononym(fb):
    fb.fields["authors"] = ["Plato"]
    fb.save()
    assert (
        ET.fromstring(fb.raw).findtext(".//{*}title-info/{*}author/{*}nickname")
        == "Plato"
    )
    validate(fb.raw, "FB2_SCHEMA")


def test_05_genres(fb):
    fb.fields["tags"] = ["sf", "marketing", "Custom"]
    fb.save()
    r = ET.fromstring(fb.raw)
    assert {e.text: e.get("match") for e in r.findall(".//{*}genre")} == {
        "sf": "74",
        "marketing": None,
    }
    validate(fb.raw, "FB2_SCHEMA")


def test_05_custom(fb):
    fb.fields["tags"] = ["My Shelf"]
    before = fb.path.read_bytes()
    try:
        fb.save()
    except em.EpubError:
        assert fb.path.read_bytes() == before
    else:
        assert "other" not in fb.fields["tags"]
        validate(fb.raw, "FB2_SCHEMA")


def test_06_orphan(fb):
    fb.fields["series_index"] = "2"
    refused(fb)


def comic(tmp_path, xml):
    p = tmp_path / "book.cbz"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("1.png", make_img(8, 8))
        z.writestr("ComicInfo.xml", xml)
    return d.open_document(p)


def test_07_qualified(tmp_path):
    b = comic(
        tmp_path,
        b'<ComicInfo xmlns:x="urn:custom"><x:Title>Private</x:Title><Title>Real</Title></ComicInfo>',
    )
    assert b.fields["title"] == "Real"
    b.fields["title"] = "New"
    b.save()
    root = ET.fromstring(b._ci_raw)
    assert (
        root.findtext("{urn:custom}Title") == "Private"
        and root.findtext("Title") == "New"
    )


@pytest.mark.parametrize("volume", ["2147483648", "-2147483649"])
def test_08_volume(tmp_path, volume):
    b = comic(tmp_path, b"<ComicInfo/>")
    b.fields["format"] = volume
    refused(b)


def test_09_equal_size_time(epub):
    rewrite(epub, {})
    b = em.Book(epub)
    st = epub.stat()
    rewrite(epub, {OPF: lambda raw: raw.replace(b"Synthetic", b"EXTERNAL!")})
    os.utime(epub, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert epub.stat().st_size == st.st_size
    b.fields["publisher"] = "Mine"
    refused(b)


def test_09_process(epub, monkeypatch):
    a = em.Book(epub)
    a.fields["title"] = "Writer A"
    copy = shutil.copy2
    observed = []

    def after_backup(src, dst, *args, **kw):
        result = copy(src, dst, *args, **kw)
        if Path(src) == epub and not observed:
            child = """
import sys, epub_metadata as em
try:
    b=em.Book(sys.argv[1])
    b.fields['publisher']='Writer B'
    b.save()
    print('saved')
except (em.EpubError,BlockingIOError):
    print('conflict')
"""
            observed.append(
                subprocess.check_output(
                    [sys.executable, "-c", child, str(epub)],
                    cwd=Path(em.__file__).parent,
                    timeout=12,
                    text=True,
                ).strip()
            )
        return result

    monkeypatch.setattr(shutil, "copy2", after_backup)
    a.save()
    assert observed == ["conflict"] and em.Book(epub).fields["title"] == "Writer A"


def test_10_restore(epub):
    backup = Path(str(epub) + ".bak")
    before = epub.read_bytes()
    backup.write_bytes(before)
    rewrite(backup, {"META-INF/rights.xml": b"<rights/>"})
    with pytest.raises(em.EpubError):
        em.restore_backup(
            epub,
            backup,
            lambda p: d.validate_document(p, structural_only=True, format_hint="epub"),
        )
    assert epub.read_bytes() == before


def test_11_after_commit(epub, monkeypatch):
    b = em.Book(epub)
    b.fields["title"] = "Written"

    def fail():
        raise PermissionError("refresh failed")

    monkeypatch.setattr(b, "load", fail)
    assert b.save() and em.Book(epub).fields["title"] == "Written"
    assert b.last_commit.committed and not b.last_commit.refreshed
    with pytest.raises(em.EpubError):
        b.save()


def test_12_unsupported(tmp_path):
    b = d.open_document(make_pdf(tmp_path / "x.pdf"))
    b.fields["series"] = "Ignored"
    refused(b)


def test_13_delayed(epub):
    import gui

    b = em.Book(epub)
    b.set_cover(make_img(48, 72, color="red"))
    before = b.cover_new
    stub = SimpleNamespace(
        _ui_alive=lambda: True,
        books={0: b},
        cur=None,
        history=batch.HistoryStack(),
        refresh_row=lambda b: None,
    )
    gui.App._apply_auto_cover(stub, b, make_img(48, 72, color="blue"))
    assert b.cover_new == before


def test_14_undo(epub):
    b = em.Book(epub)
    snap = batch.apply([b], [{"field": "publisher", "op": "set", "a": "Publisher"}])
    b.fields["title"] = "Later edit"
    batch.undo(snap)
    assert (
        b.fields["title"] == "Later edit"
        and b.fields["publisher"] == b.orig["publisher"]
    )


@pytest.mark.parametrize("version", [0, 1])
def test_15_sort(tmp_path, version):
    b = em.Book(build_synthetic_fixtures(tmp_path)[version])
    old = b.fields["author_sort"]
    b.fields["authors"] = ["Corrected Author"]
    b.save()
    assert old and b.fields["author_sort"] == old


def test_16_rename(epub):
    original = epub.read_bytes()
    b = d.open_document(epub)
    b.fields["title"] = "Renamed"
    b.save()
    renamer.execute_renames(renamer.preview_renames([b], "{title}"))
    assert b.path != epub and any(
        i["path"].read_bytes() == original for i in em.list_backups(b.path)
    )


def test_17_partial(epub, monkeypatch):
    original = epub.read_bytes()
    b = em.Book(epub)
    b.fields["title"] = "Pending"

    def fail(src, dst):
        Path(dst).write_bytes(b"partial")
        raise OSError(28, "no space")

    monkeypatch.setattr(shutil, "copy2", fail)
    with pytest.raises(OSError):
        b.save()
    assert epub.read_bytes() == original and not em.list_backups(epub)


def test_18_catalog(tmp_path, monkeypatch):
    p = tmp_path / "genres.json"
    a = genres.GenreCatalog(p)
    b = genres.GenreCatalog(p)
    replace = genres._replace_with_retry
    attempted = []

    def interleave(*args, **kw):
        if not attempted:
            attempted.append("started")
            try:
                b.add_genre("AuditB")
            except OSError:
                attempted.append("conflict")
        return replace(*args, **kw)

    monkeypatch.setattr(genres, "_replace_with_retry", interleave)
    a.add_genre("AuditA")
    values = genres.GenreCatalog(p).genres
    assert (
        attempted
        and "AuditA" in values
        and ("conflict" in attempted or "AuditB" in values)
    )


def test_19_unknown_database(tmp_path, monkeypatch):
    p = tmp_path / "metadata_cache.db"
    con = sqlite3.connect(p)
    con.execute("CREATE TABLE unrelated(a)")
    con.close()

    def busy(*a, **kw):
        raise sqlite3.OperationalError("busy")

    monkeypatch.setattr(sqlite3, "connect", busy)
    cache.migrate_legacy_persistent_cache(tmp_path)
    assert p.exists()


def test_20_trace(tmp_path):
    code = """import app_logging,sys
log=app_logging.setup_logging(sys.argv[1],secrets_provider=lambda:['SYNTHETIC_ONLY'])
try:raise ValueError('SYNTHETIC_ONLY')
except ValueError:log.exception('test %s','SYNTHETIC_ONLY')
print(app_logging.log_file_path().read_text())"""
    output = subprocess.check_output(
        [sys.executable, "-c", code, str(tmp_path)],
        text=True,
        cwd=Path(app_logging.__file__).parent,
    )
    assert "[REDACTED]" in output and "SYNTHETIC_ONLY" not in output


@pytest.mark.parametrize("change", ["swap", "clear"])
def test_21_scope(change, monkeypatch):
    class Response(io.BytesIO):
        headers = {"Cache-Control": "max-age=90"}

    calls = []

    def fake(req, timeout):
        calls.append(1)
        if change == "clear" and len(calls) == 1:
            hc.cache.clear_all()
        return Response(json.dumps({"data": {"value": len(calls)}}).encode())

    hc = providers.HardcoverProvider("dummy-A", opener=fake, min_interval=0)
    method = hc._request_json

    def swap(*a, **kw):
        if not calls and change == "swap":
            hc.api_token = "dummy-B"
        return method(*a, **kw)

    monkeypatch.setattr(hc, "_request_json", swap)
    hc._gql("test", {}, "one")
    assert hc._gql("test", {}, "one")["value"] == 2


def test_22_age():
    assert not cache.compute_cache_ttl(
        {
            "Date": "Thu, 01 Jan 1970 00:00:00 GMT",
            "Expires": "Thu, 01 Jan 1970 00:01:00 GMT",
        },
        now=120,
    )


def test_23_duplicates(tmp_path):
    books = [
        d.open_document(make_pdf(tmp_path / (k + ".pdf"), title=k, author=k))
        for k in ("First", "Second")
    ]
    assert not batch.detect_duplicates(books)
    assert not batch.audit_books(books)["possible_duplicates"]["books"]


def test_24_isbn(fb):
    fb.fields["isbn"] = "123456789²"
    assert fb in batch.audit_books([fb])["invalid_isbn"]["books"]


def test_25_comments(epub):
    rewrite(epub, {})
    b = em.Book(epub)
    b.fields["title"] = "New"
    b.save()
    with zipfile.ZipFile(epub) as z:
        assert (
            z.comment == b"audit-note" and z.getinfo(CHAPTER).comment == b"entry-note"
        )


def test_27_full_approval(epub):
    b = em.Book(epub)
    b.fields["description"] = "A" * 185 + " https://example.org/one"
    b.save()
    f = cc.scan_epub_content(b, "example.org", {})[0]
    b.fields["description"] = "A" * 185 + " https://example.org/two"
    assert f.finding_id != cc.scan_epub_content(b, "example.org", {})[0].finding_id


def test_28_extracted_package(tmp_path, epub):
    exe = os.getenv("METAMANAGER_EXE")
    if not exe:
        pytest.skip("requires extracted package and display")
    b = em.Book(epub)
    b.set_cover(make_img(48, 72))
    b.save()
    result = subprocess.run(
        [exe, "--config-dir", str(tmp_path / "config"), "--gui-smoke-test", str(epub)],
        capture_output=True,
        timeout=50,
        text=True,
    )
    assert result.returncode == 0 and "cover_ok=True" in result.stdout, result.stderr


def test_27_keep_cue():
    import gui

    messages = []
    gui.App.clear_unchecked(
        SimpleNamespace(ask_scope=lambda title, msg, prev: messages.append(msg))
    )
    assert "primary" in messages[0].lower() and "isbn" in messages[0].lower()


@pytest.mark.parametrize("which", ["12", "26"])
def test_gui_contract(tmp_path, which):
    if sys.platform.startswith("linux") and not os.getenv("DISPLAY"):
        pytest.skip("requires Tk display")
    subprocess.run(
        [
            sys.executable,
            str(Path(__file__).with_name("integrity_gui.py")),
            str(tmp_path),
            which,
        ],
        check=True,
        timeout=25,
        cwd=Path(em.__file__).parent,
    )
