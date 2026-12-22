"""Focused failure-injection and file-safety regression tests.

Exercises interrupted writes, disk-full (ENOSPC), permission errors, external
file modifications, corrupt backups, failed backup restoration, and partial
batch-operation failures on disposable temporary files only.
"""

from __future__ import annotations

import errno
import hashlib
import os
import shutil
import sys
import zipfile
from pathlib import Path

import pytest
from pypdf import PdfWriter

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import batch
import documents
import epub_metadata as em


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_minimal_epub(path: Path, title: str = "Fault Test Book") -> Path:
    container = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
        '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>'
        '</rootfiles></container>'
    )
    opf = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
        '<dc:identifier id="uid">urn:uuid:aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa</dc:identifier>'
        f'<dc:title>{title}</dc:title>'
        '<dc:creator>Sample Author</dc:creator>'
        '<dc:language>en</dc:language>'
        '<meta property="dcterms:modified">2026-01-01T00:00:00Z</meta>'
        '</metadata>'
        '<manifest>'
        '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
        '<item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/>'
        '</manifest>'
        '<spine><itemref idref="ch1"/></spine>'
        '</package>'
    )
    nav = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
        '<head><title>Nav</title></head><body><nav epub:type="toc"><ol><li><a href="ch1.xhtml">Ch 1</a></li></ol></nav></body></html>'
    )
    ch1 = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Ch 1</title></head><body><p>Body</p></body></html>'
    )
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml", container, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/content.opf", opf, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/nav.xhtml", nav, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/ch1.xhtml", ch1, compress_type=zipfile.ZIP_DEFLATED)
    return path


def _make_minimal_pdf(path: Path, title: str = "Fault Test PDF") -> Path:
    w = PdfWriter()
    w.add_blank_page(width=200, height=200)
    w.add_metadata({"/Title": title, "/Author": "Sample Author"})
    with path.open("wb") as f:
        w.write(f)
    return path


def test_interrupted_write_preserves_original_epub_and_cleans_temp(tmp_path, monkeypatch):
    p = _make_minimal_epub(tmp_path / "book.epub")
    orig_sha = _sha256(p)
    book = em.Book(p)
    book.fields["title"] = "Updated Title"

    def _boom(*args, **kwargs):
        raise RuntimeError("Simulated mid-write interruption")

    monkeypatch.setattr(em.Book, "_write_zip", _boom)
    with pytest.raises(RuntimeError, match="mid-write interruption"):
        book.save(backup=True)

    assert _sha256(p) == orig_sha
    assert not list(tmp_path.glob("*.tmp"))
    assert em.Book(p).fields["title"] == "Fault Test Book"


def test_disk_full_enospc_preserves_original_epub_and_pdf(tmp_path, monkeypatch):
    epub_p = _make_minimal_epub(tmp_path / "diskfull.epub")
    pdf_p = _make_minimal_pdf(tmp_path / "diskfull.pdf")
    epub_sha = _sha256(epub_p)
    pdf_sha = _sha256(pdf_p)

    epub_book = em.Book(epub_p)
    epub_book.fields["title"] = "No Space EPUB"
    pdf_book = documents.PdfBook(pdf_p)
    pdf_book.fields["title"] = "No Space PDF"

    def _enospc(src, dst):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(os, "replace", _enospc)

    with pytest.raises(OSError) as exc_epub:
        epub_book.save(backup=False)
    assert exc_epub.value.errno == errno.ENOSPC
    assert _sha256(epub_p) == epub_sha
    assert not list(tmp_path.glob("*.tmp"))

    with pytest.raises(OSError) as exc_pdf:
        pdf_book.save(backup=False)
    assert exc_pdf.value.errno == errno.ENOSPC
    assert _sha256(pdf_p) == pdf_sha
    assert not list(tmp_path.glob("*.tmp"))


def test_permission_failure_during_save_and_backup_preserves_original(tmp_path, monkeypatch):
    epub_p = _make_minimal_epub(tmp_path / "perm.epub")
    pdf_p = _make_minimal_pdf(tmp_path / "perm.pdf")
    epub_sha = _sha256(epub_p)
    pdf_sha = _sha256(pdf_p)

    epub_book = em.Book(epub_p)
    epub_book.fields["title"] = "Blocked EPUB"
    pdf_book = documents.PdfBook(pdf_p)
    pdf_book.fields["title"] = "Blocked PDF"

    def _deny_copy(*args, **kwargs):
        raise PermissionError(errno.EACCES, "Permission denied")

    monkeypatch.setattr(shutil, "copy2", _deny_copy)

    with pytest.raises(PermissionError):
        epub_book.save(backup=True)
    assert _sha256(epub_p) == epub_sha
    assert not list(tmp_path.glob("*.tmp"))

    with pytest.raises(PermissionError):
        pdf_book.save(backup=True)
    assert _sha256(pdf_p) == pdf_sha
    assert not list(tmp_path.glob("*.tmp"))


def test_external_file_modification_refuses_silent_overwrite_epub_and_pdf(tmp_path):
    epub_p = _make_minimal_epub(tmp_path / "ext.epub")
    pdf_p = _make_minimal_pdf(tmp_path / "ext.pdf")

    epub_book = em.Book(epub_p)
    pdf_book = documents.PdfBook(pdf_p)

    epub_book.fields["title"] = "Stale EPUB Edit"
    pdf_book.fields["title"] = "Stale PDF Edit"

    # Simulate external modification to both files after load
    _make_minimal_epub(epub_p, title="Externally Modified EPUB Title Much Longer")
    _make_minimal_pdf(pdf_p, title="Externally Modified PDF Title Much Longer")
    ext_epub_sha = _sha256(epub_p)
    ext_pdf_sha = _sha256(pdf_p)

    with pytest.raises(em.EpubError, match="changed on disk"):
        epub_book.save(backup=True)
    assert _sha256(epub_p) == ext_epub_sha

    with pytest.raises(em.EpubError, match="changed on disk"):
        pdf_book.save(backup=True)
    assert _sha256(pdf_p) == ext_pdf_sha


def test_corrupt_backups_refused_without_modifying_live_files(tmp_path):
    epub_p = _make_minimal_epub(tmp_path / "live.epub")
    pdf_p = _make_minimal_pdf(tmp_path / "live.pdf")
    epub_sha = _sha256(epub_p)
    pdf_sha = _sha256(pdf_p)

    bad_epub_bak = tmp_path / "live.epub.bak"
    bad_epub_bak.write_bytes(b"not a valid zip archive at all")

    bad_pdf_bak = tmp_path / "live.pdf.bak"
    bad_pdf_bak.write_bytes(b"%PDF-1.7\ncorrupted truncated payload")

    with pytest.raises(em.EpubError, match="Backup validation failed"):
        em.restore_backup(epub_p, bad_epub_bak, validator=documents.validate_document)
    assert _sha256(epub_p) == epub_sha
    assert not (tmp_path / "live.epub.pre-restore.bak").exists()

    with pytest.raises(em.EpubError, match="Backup validation failed"):
        em.restore_backup(pdf_p, bad_pdf_bak, validator=documents.validate_document)
    assert _sha256(pdf_p) == pdf_sha
    assert not (tmp_path / "live.pdf.pre-restore.bak").exists()


def test_failed_backup_restoration_preserves_live_file_and_pre_restore_copy(tmp_path, monkeypatch):
    epub_p = _make_minimal_epub(tmp_path / "restore_fail.epub", title="Original V1")
    book = em.Book(epub_p)
    book.fields["title"] = "Edited V2"
    assert book.save(backup=True)

    bak = tmp_path / "restore_fail.epub.bak"
    assert bak.is_file()
    v2_sha = _sha256(epub_p)

    def _fail_replace(src, dst):
        raise PermissionError(errno.EACCES, "Cannot replace target during restore")

    monkeypatch.setattr(os, "replace", _fail_replace)
    with pytest.raises(PermissionError):
        em.restore_backup(epub_p, bak, validator=documents.validate_document)

    # Live file remains intact, pre-restore safety copy exists, temp cleaned up
    assert _sha256(epub_p) == v2_sha
    assert (tmp_path / "restore_fail.epub.pre-restore.bak").is_file()
    assert not list(tmp_path.glob(".restore-*.tmp"))


def test_partial_batch_operation_failures_report_errors_and_preserve_undo(tmp_path, monkeypatch):
    p1 = _make_minimal_epub(tmp_path / "b1.epub", title="Alpha")
    p2 = _make_minimal_epub(tmp_path / "b2.epub", title="Beta")
    p3 = _make_minimal_pdf(tmp_path / "b3.pdf", title="Gamma PDF")
    b1, b2, b3 = em.Book(p1), em.Book(p2), documents.PdfBook(p3)
    books = [b1, b2, b3]

    # 1. Mixed-format batch with one unsupported field (series on PDF) + one valid tag add
    rules = [
        {"field": "tags", "op": "add_tags", "a": "BatchSafeTag", "b": ""},
        {"field": "series", "op": "set", "a": "Test Series", "b": ""},
    ]
    preview_rows = batch.preview(books, rules)
    all_notes = [n for _, _, notes in preview_rows for n in notes]
    assert any("unsupported" in w.lower() and "series" in w.lower() for w in all_notes)
    assert preview_rows

    snap = batch.apply(books, rules)
    assert "BatchSafeTag" in b1.fields["tags"]
    assert "BatchSafeTag" in b2.fields["tags"]
    assert "BatchSafeTag" in b3.fields["tags"]
    assert b1.fields["series"] == "Test Series"
    assert b3.fields["series"] == ""  # PDF does not support series

    # 2. Simulate save failing on book #2 only: book #1 and #3 save cleanly, book #2 stays intact
    orig_p2_sha = _sha256(p2)
    real_replace = os.replace

    def _fail_only_b2(src, dst):
        if Path(dst).name == "b2.epub":
            raise OSError(errno.ENOSPC, "Disk full on b2")
        return real_replace(src, dst)

    monkeypatch.setattr(os, "replace", _fail_only_b2)
    saved_ok, save_errs = [], []
    for bk in books:
        try:
            bk.save(backup=True)
            saved_ok.append(bk.path.name)
        except OSError as exc:
            save_errs.append((bk.path.name, str(exc)))

    assert saved_ok == ["b1.epub", "b3.pdf"]
    assert len(save_errs) == 1 and save_errs[0][0] == "b2.epub"
    assert _sha256(p2) == orig_p2_sha
    assert "BatchSafeTag" in em.Book(p1).fields["tags"]
    assert "BatchSafeTag" in documents.PdfBook(p3).fields["tags"]

    # Undo restores in-memory staged state cleanly
    batch.undo(snap)
    assert "BatchSafeTag" not in b2.fields["tags"]


def test_restore_backup_allows_structurally_valid_epub_missing_dc_language_and_uid(tmp_path):
    """Real-world EPUBs lacking dc:language or unique-identifier must still restore cleanly from .bak."""
    p = tmp_path / "missing_lang.epub"
    container = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
        '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>'
        '</rootfiles></container>'
    )
    opf = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<package xmlns="http://www.idpf.org/2007/opf" version="2.0">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
        '<dc:title>No Lang Original</dc:title>'
        '<dc:creator>Author</dc:creator>'
        '</metadata>'
        '<manifest><item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/></manifest>'
        '<spine><itemref idref="ch1"/></spine>'
        '</package>'
    )
    ch1 = '<?xml version="1.0" encoding="UTF-8"?><html xmlns="http://www.w3.org/1999/xhtml"><head><title>C</title></head><body><p>Hi</p></body></html>'
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml", container, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/content.opf", opf, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/ch1.xhtml", ch1, compress_type=zipfile.ZIP_DEFLATED)

    orig_sha = _sha256(p)
    # Full spec validation still flags the missing metadata
    assert not em.validate_epub(p)["ok"]
    assert em.validate_epub(p, structural_only=True)["ok"]

    book = em.Book(p)
    book.fields["title"] = "Edited Title"
    assert book.save(backup=True)

    bak = tmp_path / "missing_lang.epub.bak"
    assert bak.is_file()
    em.restore_backup(p, bak)
    assert _sha256(p) == orig_sha


def test_cover_replacement_fixes_mismatched_png_href_with_jpeg_media_type(tmp_path):
    """If an EPUB declares href='images/cover.png' with media-type='image/jpeg', replacement must write PNG bytes and fix media-type."""
    import io
    from PIL import Image

    p = tmp_path / "mismatched_cover.epub"
    container = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
        '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>'
        '</rootfiles></container>'
    )
    opf = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="uid">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
        '<dc:identifier id="uid">urn:uuid:bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb</dc:identifier>'
        '<dc:title>Mismatched Cover</dc:title><dc:language>en</dc:language>'
        '<meta name="cover" content="cover-image"/>'
        '</metadata>'
        '<manifest>'
        '<item id="cover-image" href="images/cover.png" media-type="image/jpeg"/>'
        '<item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/>'
        '</manifest>'
        '<spine><itemref idref="ch1"/></spine>'
        '</package>'
    )
    buf_orig = io.BytesIO()
    Image.new("RGB", (60, 90), (200, 50, 50)).save(buf_orig, format="JPEG")
    ch1 = '<?xml version="1.0" encoding="UTF-8"?><html xmlns="http://www.w3.org/1999/xhtml"><head><title>C</title></head><body><p>Hi</p></body></html>'
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml", container, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/content.opf", opf, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/images/cover.png", buf_orig.getvalue(), compress_type=zipfile.ZIP_STORED)
        z.writestr("OEBPS/ch1.xhtml", ch1, compress_type=zipfile.ZIP_DEFLATED)

    buf_new = io.BytesIO()
    Image.new("RGBA", (80, 120), (20, 120, 200, 255)).save(buf_new, format="PNG")
    book = em.Book(p)
    book.set_cover(buf_new.getvalue())
    assert book.save(backup=False)

    reopened = em.Book(p)
    assert reopened.cover_path.endswith(".png")
    assert Image.open(io.BytesIO(reopened.cover_bytes())).format == "PNG"
    with zipfile.ZipFile(p, "r") as z:
        opf_after = em.Opf(z.read(reopened.opf_name))
        assert opf_after.cover_item().get("media-type") == "image/png"


def test_save_succeeds_when_original_opf_has_duplicate_subjects_or_creators(tmp_path):
    """Real-world EPUBs with duplicate dc:subject or dc:creator elements must save and deduplicate cleanly."""
    p = tmp_path / "dup_meta.epub"
    container = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
        '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>'
        '</rootfiles></container>'
    )
    opf = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="uid">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
        '<dc:identifier id="uid">urn:uuid:cccccccc-cccc-4ccc-8ccc-cccccccccccc</dc:identifier>'
        '<dc:title>Dup Meta</dc:title>'
        '<dc:creator>Same Author</dc:creator>'
        '<dc:creator>Same Author</dc:creator>'
        '<dc:language>en</dc:language>'
        '<dc:subject>Fiction</dc:subject>'
        '<dc:subject>Fiction</dc:subject>'
        '<dc:subject>Mystery</dc:subject>'
        '</metadata>'
        '<manifest><item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/></manifest>'
        '<spine><itemref idref="ch1"/></spine>'
        '</package>'
    )
    ch1 = '<?xml version="1.0" encoding="UTF-8"?><html xmlns="http://www.w3.org/1999/xhtml"><head><title>C</title></head><body><p>Hi</p></body></html>'
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml", container, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/content.opf", opf, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/ch1.xhtml", ch1, compress_type=zipfile.ZIP_DEFLATED)

    book = em.Book(p)
    # Editing only an unrelated field (title) must preserve untouched duplicate authors/subjects
    book.fields["title"] = "Dup Meta Renamed"
    assert book.save(backup=False)
    reopened_title_only = em.Book(p)
    assert reopened_title_only.fields["title"] == "Dup Meta Renamed"
    assert reopened_title_only.fields["authors"] == ["Same Author", "Same Author"]
    assert reopened_title_only.fields["tags"] == ["Fiction", "Fiction", "Mystery"]

    # Editing tags/authors intentionally deduplicates only those edited fields
    reopened_title_only.fields["tags"] = list(reopened_title_only.fields["tags"]) + ["Thriller"]
    reopened_title_only.fields["authors"] = list(reopened_title_only.fields["authors"]) + ["Second Author"]
    assert reopened_title_only.save(backup=True)

    reopened = em.Book(p)
    assert reopened.fields["tags"] == ["Fiction", "Mystery", "Thriller"]
    assert reopened.fields["authors"] == ["Same Author", "Second Author"]


def test_make_tk_photo_handles_cmyk_and_imagetk_fallback():
    """Cover rendering must handle CMYK/palette images and fall back to Tk PNG if ImageTk fails."""
    import subprocess

    repo_root = Path(__file__).resolve().parent.parent
    code = (
        "import sys, tkinter as tk\n"
        f"sys.path.insert(0, {str(repo_root)!r})\n"
        "from PIL import Image\n"
        "import PIL.ImageTk as _itk, gui\n"
        "root = tk.Tk(); root.withdraw()\n"
        "try:\n"
        "    for mode in ('RGB', 'RGBA', 'CMYK', 'P'):\n"
        "        im = Image.new('RGB', (40, 60), (40, 120, 200)).convert(mode)\n"
        "        ph = gui.make_tk_photo(root, im)\n"
        "        assert ph.width() == 40 and ph.height() == 60\n"
        "    def _broken(*a, **k): raise ImportError('Simulated _imagingtk failure on Linux')\n"
        "    _itk.PhotoImage = _broken\n"
        "    im_cmyk = Image.new('CMYK', (32, 48), (10, 20, 30, 0))\n"
        "    ph_fb = gui.make_tk_photo(root, im_cmyk)\n"
        "    assert ph_fb.width() == 32 and ph_fb.height() == 48\n"
        "finally:\n"
        "    root.destroy()\n"
    )
    cp = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30)
    assert cp.returncode == 0, f"stdout={cp.stdout}\nstderr={cp.stderr}"


def test_gui_smoke_test_loads_synthetic_epub_cover_and_dialogs(tmp_path):
    """Packaged --gui-smoke-test flow must load a synthetic EPUB, render its cover, and open/close dialogs cleanly."""
    import io, subprocess
    from PIL import Image

    p = tmp_path / "smoke_cover.epub"
    buf = io.BytesIO()
    Image.new("RGB", (100, 150), (35, 115, 205)).save(buf, format="PNG")
    container = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
        '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>'
        '</rootfiles></container>'
    )
    opf = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
        '<dc:identifier id="uid">urn:uuid:dddddddd-dddd-4ddd-8ddd-dddddddddddd</dc:identifier>'
        '<dc:title>Smoke Cover Book</dc:title><dc:creator>Test Author</dc:creator><dc:language>en</dc:language>'
        '<meta property="dcterms:modified">2026-01-01T00:00:00Z</meta>'
        '</metadata>'
        '<manifest>'
        '<item id="cov" href="cover.png" media-type="image/png" properties="cover-image"/>'
        '<item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/>'
        '</manifest><spine><itemref idref="ch1"/></spine></package>'
    )
    ch1 = '<?xml version="1.0" encoding="UTF-8"?><html xmlns="http://www.w3.org/1999/xhtml"><body><p>Hi</p></body></html>'
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml", container)
        z.writestr("OEBPS/content.opf", opf)
        z.writestr("OEBPS/cover.png", buf.getvalue())
        z.writestr("OEBPS/ch1.xhtml", ch1)

    cfg = tmp_path / "cfg"
    repo_root = Path(__file__).resolve().parent.parent
    cp = subprocess.run(
        [sys.executable, "-X", "faulthandler", str(repo_root / "main.py"), "--config-dir", str(cfg), "--gui-smoke-test", str(p)],
        capture_output=True, text=True, timeout=60,
    )
    assert cp.returncode == 0, f"stdout={cp.stdout}\nstderr={cp.stderr}"
    assert "cover_ok=True" in cp.stdout


def test_release_archive_hygiene_rejects_secrets_and_env_files(tmp_path):
    """verify_archive() must reject .env files and embedded JWT / API-key patterns."""
    import importlib.util

    pr_path = Path(__file__).resolve().parent.parent / "packaging" / "package_release.py"
    spec = importlib.util.spec_from_file_location("package_release", pr_path)
    package_release = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(package_release)

    z_env = tmp_path / "bad_env.zip"
    with zipfile.ZipFile(z_env, "w") as z:
        z.writestr("app/.env", "SECRET=1")
    with pytest.raises(ValueError, match="Forbidden file"):
        package_release.verify_archive(z_env)

    z_jwt = tmp_path / "bad_jwt.zip"
    fake_jwt = ".".join((
        "eyJ" + "hbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9",
        "eyJ" + "zdWIiOiIxMjM0NTY3ODkwMTIzNDU2Nzg5MCJ9",
        "abcdefghijklmno",
    ))
    with zipfile.ZipFile(z_jwt, "w") as z:
        z.writestr("app/config.txt", f"token={fake_jwt}")
    with pytest.raises(ValueError, match="Potential secret"):
        package_release.verify_archive(z_jwt)


def test_provider_opaque_session_cred_scope_and_inflight_isolation():
    """Credential cache scopes must be opaque random session IDs (never derived from secrets)
    and isolate repeated, replaced, removed, anonymous, cleared, and in-flight requests."""
    import io
    import json
    import cache as cache_mod
    import providers

    class _FakeResp(io.BytesIO):
        def __init__(self, payload):
            super().__init__(json.dumps(payload).encode("utf-8"))
            self.headers = {"Cache-Control": "max-age=300"}
        def __enter__(self):
            return self
        def __exit__(self, *a):
            self.close()

    ram = cache_mod.MetadataCache()
    calls = {"n": 0}

    def _opener(req, timeout=10):
        calls["n"] += 1
        return _FakeResp({"call": calls["n"]})

    # 1. Anonymous vs authenticated + opaque non-secret scope IDs
    anon_p = providers.HardcoverProvider(api_token="", min_interval=0.0, opener=_opener, cache=ram)
    assert anon_p._cred_scope() == "anon"
    p1 = providers.HardcoverProvider(api_token="secret_tok_alpha", min_interval=0.0, opener=_opener, cache=ram)
    p2 = providers.HardcoverProvider(api_token="secret_tok_beta", min_interval=0.0, opener=_opener, cache=ram)
    s1, s2 = p1._cred_scope(), p2._cred_scope()
    assert s1.startswith("auth-") and s2.startswith("auth-") and s1 != s2
    assert "secret_tok" not in s1 and "secret_tok" not in s2

    # 2. Repeated requests with unchanged credentials hit RAM cache
    r1 = p1._request_json("https://api.example/book", cache_key="hc:b1")
    r2 = p1._request_json("https://api.example/book", cache_key="hc:b1")
    assert r1 == r2 == {"call": 1} and calls["n"] == 1
    assert ram.stats()["storage"] == "memory"
    for ck in ram._entries:
        assert "secret_tok" not in ck

    # 3. Different provider instance is isolated (no cache reuse across credentials)
    r_p2 = p2._request_json("https://api.example/book", cache_key="hc:b1")
    assert r_p2 == {"call": 2} and calls["n"] == 2

    # 4. Credential replacement rotates scope -> cache miss
    p1.api_token = "secret_tok_gamma"
    assert p1._cred_scope() != s1
    r3 = p1._request_json("https://api.example/book", cache_key="hc:b1")
    assert r3 == {"call": 3} and calls["n"] == 3

    # 5. Credential removal switches to 'anon' -> isolated from authenticated entries
    p1.api_token = ""
    assert p1._cred_scope() == "anon"
    r4 = p1._request_json("https://api.example/book", cache_key="hc:b1")
    assert r4 == {"call": 4} and calls["n"] == 4

    # 6. Session cache clearing evicts entries cleanly
    ram.clear_provider("hardcover")
    assert ram.stats()["meta_entries"] == 0

    # 7. In-flight request during credential change MUST NOT be cached under stale or new scope
    p_fly = providers.HardcoverProvider(api_token="tok_inflight_1", min_interval=0.0, cache=ram)

    def _mutating_opener(req, timeout=10):
        calls["n"] += 1
        # Simulate user changing token while HTTP request is in flight
        p_fly.api_token = "tok_inflight_2"
        return _FakeResp({"call": calls["n"]})

    p_fly._opener = _mutating_opener
    res_fly = p_fly._request_json("https://api.example/fly", cache_key="hc:fly")
    assert res_fly["call"] == 5
    assert ram.stats()["meta_entries"] == 0

    # 8. ProviderManager clears cached entries on credential change/reset
    pm = providers.ProviderManager(cache=ram)
    ram.set("hc:old:auth-123", "hardcover", "search", {"ok": True}, headers={"Cache-Control": "max-age=300"})
    assert ram.stats()["meta_entries"] == 1
    pm.clear_runtime_credentials()
    assert ram.stats()["meta_entries"] == 0


def test_restore_backup_allows_preexisting_duplicate_manifest_id_while_strict_flags_it(tmp_path):
    """Real-world EPUBs with pre-existing duplicate manifest IDs must restore their own .bak cleanly."""
    p = tmp_path / "dup_manifest.epub"
    container = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
        '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>'
        '</rootfiles></container>'
    )
    opf = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
        '<dc:identifier id="uid">urn:uuid:dddddddd-dddd-4ddd-8ddd-dddddddddddd</dc:identifier>'
        '<dc:title>Dup Manifest</dc:title><dc:language>en</dc:language>'
        '<meta property="dcterms:modified">2025-01-01T00:00:00Z</meta>'
        '</metadata>'
        '<manifest>'
        '<item id="dup" href="ch1.xhtml" media-type="application/xhtml+xml"/>'
        '<item id="dup" href="ch2.xhtml" media-type="application/xhtml+xml"/>'
        '</manifest>'
        '<spine><itemref idref="dup"/></spine>'
        '</package>'
    )
    ch = '<?xml version="1.0" encoding="UTF-8"?><html xmlns="http://www.w3.org/1999/xhtml"><head><title>C</title></head><body><p>Hi</p></body></html>'
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml", container, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/content.opf", opf, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/ch1.xhtml", ch, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/ch2.xhtml", ch, compress_type=zipfile.ZIP_DEFLATED)

    orig = p.read_bytes()
    strict = em.validate_epub(p, structural_only=False)
    assert not strict["ok"] and any("Duplicate manifest item id" in e for e in strict["errors"])
    struct = em.validate_epub(p, structural_only=True)
    assert struct["ok"] and any("Duplicate manifest item id" in w for w in struct["warnings"])

    b = em.Book(p)
    b.fields["title"] = "Edited Title"
    assert b.save(backup=True)
    baks = em.list_backups(p)
    assert len(baks) == 1
    em.restore_backup(p, baks[0]["path"], expected=b.snapshot)
    assert p.read_bytes() == orig



