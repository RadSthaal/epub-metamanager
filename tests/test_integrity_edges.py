"""Follow-up integrity checks. Optional validator paths documented in QUALITY_ASSURANCE.md."""

import gzip
import io
import os
import shutil
import subprocess
import sys
import tarfile
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import pytest
from lxml import etree as ET
from PIL import Image
from test_integrity_contract import CHAPTER, epub, fb, rewrite, validate
from test_release_prep import make_img

import batch
import cache
import content_cleanup
import credentials
import documents
import epub_metadata as em
import genres
import providers


@pytest.mark.parametrize("ext", [".fb2", ".fb2.zip", ".fbz", ".fb2.gz", ".cbz", ".cbt"])
def test_wrapped_round_trips(tmp_path, fb, ext):
    p = tmp_path / ("multi" + ext)
    members = {
        "10.png": make_img(14, 18, color="red"),
        "2.png": make_img(14, 18, color="green"),
        "extra.bin": b"undisturbed",
    }
    if ext == ".fb2":
        p.write_bytes(fb.raw)
    elif ext == ".fb2.gz":
        p.write_bytes(gzip.compress(fb.raw))
    elif ext == ".cbt":
        with tarfile.open(p, "w") as archive:
            for n, v in members.items():
                entry = tarfile.TarInfo(n)
                entry.size = len(v)
                archive.addfile(entry, io.BytesIO(v))
    else:
        with zipfile.ZipFile(p, "w") as z:
            if ext.startswith(".f"):
                z.writestr("story.fb2", fb.raw)
            for k, v in members.items():
                z.writestr(k, v)
    original = p.read_bytes()
    b = documents.open_document(p)
    for step in (1, 2):
        text = f"Ångström 東京 {step}"
        b.fields["title"] = text
        if ext.startswith(".f") and step == 1:
            b.set_cover(make_img(24, 36))
            b.fields.update(authors=["Plato"], tags=["sf", "marketing", "Custom"])
        if ext.startswith(".c"):
            b.fields["format"] = str(2147483647 - step)
        assert b.save() and b.fields["title"] == text
        if ext == ".fb2":
            xml = p.read_bytes()
        elif ext == ".fb2.gz":
            xml = gzip.decompress(p.read_bytes())
        else:
            if ext == ".cbt":
                with tarfile.open(p) as t:
                    out = {m.name: t.extractfile(m).read() for m in t}
            else:
                with zipfile.ZipFile(p) as z:
                    out = {n: z.read(n) for n in z.namelist()}
            assert [n for n in out if n in members] == list(members)
            assert all(out[n] == v for n, v in members.items())
            xml = out["story.fb2" if ext.startswith(".f") else "ComicInfo.xml"]
        validate(xml, "FB2_SCHEMA" if ext.startswith(".f") else "COMIC_SCHEMA")
        assert text in "".join(ET.fromstring(xml).itertext())
        if ext.startswith(".f"):
            assert "Story åäö" in "".join(ET.fromstring(xml).itertext())
    em.restore_backup(p, str(p) + ".bak")
    assert p.read_bytes() == original


def test_full_vocabulary():
    if not os.getenv("FB2_SCHEMA"):
        pytest.skip("optional full FictionBook schema")
    path = Path(os.environ["FB2_SCHEMA"]).with_name("FictionBookGenres.xsd")
    assert documents._FB2_VALID_GENRES == set(
        ET.parse(str(path)).xpath('//*[local-name()="enumeration"]/@value')
    )


def test_independent_pdf(tmp_path):
    pikepdf = pytest.importorskip("pikepdf")
    canvas = pytest.importorskip("reportlab.pdfgen.canvas")
    if not all(shutil.which(x) for x in ("pdfinfo", "pdftotext")):
        pytest.skip("optional Poppler tools")
    p = tmp_path / "book.pdf"
    c = canvas.Canvas(str(p))
    c.drawString(72, 720, "Story 123")
    c.showPage()
    c.save()
    with pikepdf.open(p, allow_overwriting_input=True) as pdf:
        pdf.docinfo["/CustomInteger"] = 42
        with pdf.open_metadata(set_pikepdf_as_editor=False) as meta:
            meta["dc:title"] = "English"
        pdf.save(p)

    def inspect():
        with pikepdf.open(p) as pdf:
            assert not pdf.check_pdf_syntax()
            assert pdf.docinfo["/CustomInteger"] == 42
        assert b"Pages:" in subprocess.check_output(["pdfinfo", str(p)])
        return subprocess.check_output(["pdftotext", str(p), "-"])

    before = inspect()
    original = p.read_bytes()
    assert b"Story 123" in before
    b = documents.open_document(p)
    for k, v in [("tags", ["Example"]), ("title", "Revised")]:
        b.fields[k] = v
        b.save()
        assert inspect() == before
    em.restore_backup(p, str(p) + ".bak")
    assert p.read_bytes() == original


def test_epubcheck_shared_cover(epub):
    jar = os.getenv("EPUBCHECK_JAR")
    if not jar:
        pytest.skip("optional official EPUBCheck")
    from test_integrity_contract import OPF

    red = make_img(48, 72, color="red")
    rewrite(
        epub,
        {
            OPF: lambda s: s.replace(
                b"</manifest>",
                b'<item id="pic" href="pic.png" properties="cover-image" media-type="image/png"/></manifest>',
            ),
            CHAPTER: lambda s: s.replace(
                b"</body>", b'<p>Figure<img src="pic.png" alt="diagram"/></p></body>'
            ),
            "OEBPS/pic.png": red,
        },
    )

    def check():
        subprocess.run(["java", "-jar", jar, str(epub)], timeout=90, check=True)

    check()
    b = em.Book(epub)
    b.set_cover(make_img(48, 72, color="blue"))
    b.save()
    with zipfile.ZipFile(epub) as z:
        assert z.read("OEBPS/pic.png") == red
    check()


def test_cover_guard_is_local(monkeypatch):
    prior = Image.MAX_IMAGE_PIXELS
    data = make_img(24, 36)
    monkeypatch.setattr(em, "MAX_COVER_PIXELS", 49)
    with patch.object(
        Image.Image, "load", side_effect=AssertionError("premature decode")
    ):
        with pytest.raises(em.EpubError, match="pixel"):
            em.Book._prepare_cover_bytes(data)
    assert Image.MAX_IMAGE_PIXELS == prior


def test_late_clear_blocks_both_cache_types():
    c = cache.MetadataCache()
    epoch = c.epoch
    c.clear_all()
    assert not c.put_cover("url", b"data", ttl_seconds=120, epoch=epoch)
    assert not c.set("k", "hc", "search", {"v": 3}, ttl_seconds=120, epoch=epoch)
    assert c.get_cover("url") is None and c.get("k") is None


def test_credential_rotation_in_thread():
    started, release = threading.Event(), threading.Event()
    calls = []

    class Resp(io.BytesIO):
        headers = {"Cache-Control": "max-age=300"}

    def fake(req, timeout):
        calls.append(req.get_header("Authorization"))
        started.set()
        assert release.wait(5)
        return Resp(b'{"data":{"v":1}}')

    h = providers.HardcoverProvider("dummy-A", opener=fake, min_interval=0)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(h._gql, "query", {}, "same")
        assert started.wait(5)
        h.api_token = "dummy-B"
        release.set()
        future.result(timeout=5)
    assert h.cache.stats()["meta_entries"] == 0
    h._gql("query", {}, "same")
    assert calls == ["Bearer dummy-A", "Bearer dummy-B"]


def test_genres_two_processes(tmp_path, monkeypatch):
    p = tmp_path / "genres.json"
    a = genres.GenreCatalog(p)
    old = genres._replace_with_retry
    child = """import genres,sys
from pathlib import Path
catalog=genres.GenreCatalog(Path(sys.argv[1]))
try:catalog.add_genre('Other')
except genres.CatalogConflictError:print('busy')
"""

    def overlap(src, dst):
        assert (
            subprocess.check_output(
                [sys.executable, "-c", child, str(p)],
                text=True,
                cwd=Path(genres.__file__).parent,
                timeout=12,
            ).strip()
            == "busy"
        )
        old(src, dst)

    monkeypatch.setattr(genres, "_replace_with_retry", overlap)
    a.add_genre("First")
    assert "First" in genres.GenreCatalog(p).genres


def test_credential_temp_exclusive(tmp_path):
    p = tmp_path / "config.json"
    collision = tmp_path / "config.json.tmp"
    collision.write_bytes(b"other writer")
    credentials._atomic_write_json(p, {"name": "synthetic"})
    assert collision.read_bytes() == b"other writer"
    if os.name == "posix":
        assert p.stat().st_mode & 0o077 == 0


def test_full_history_retains_later_edit(epub):
    b = em.Book(epub)
    h = batch.HistoryStack()
    before = h.snapshot([b])
    b.fields["publisher"] = "Batch"
    h.push("Batch", before, h.snapshot([b]))
    b.fields["title"] = "Later"
    h.undo()
    assert b.fields["title"] == "Later" and b.fields["publisher"] == b.orig["publisher"]
    h.redo()
    assert b.fields["title"] == "Later" and b.fields["publisher"] == "Batch"


def test_cleanup_revision_and_timestamp(epub):
    rewrite(
        epub,
        {
            CHAPTER: lambda data: data.replace(
                b"</body>", b"<p>See https://example.org/ad </p></body>"
            )
        },
    )
    b = em.Book(epub)

    def ids():
        return {
            f.finding_id
            for f in content_cleanup.scan_epub_content(b, "example.org", {})
        }

    stale = ids()
    b.fields["publisher"] = "New"
    b.save()
    with pytest.raises(em.EpubError):
        content_cleanup.apply_content_cleanup(b, "example.org", {}, stale)
    assert ids() != stale
    import datetime

    class Later(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2030, 1, 1, tzinfo=tz)

    before = b.info["modified"]
    with patch.object(em.datetime, "datetime", Later):
        content_cleanup.apply_content_cleanup(b, "example.org", {}, ids())
    assert b.info["modified"] != before
