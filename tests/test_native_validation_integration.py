"""Integration tests for Native Document Audit adapter and Validate Documents GUI."""

import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from pypdf import PdfWriter

import document_audit
import documents
import native_validation as nv
from tests.native_audit.books import write_fb
from tests.native_audit.comics import INFO, png, write_comic
from tests.native_audit.fixtures import files as epub_files, write as write_epub

ROOT = Path(__file__).resolve().parents[1]


def _make_pdf(path: Path) -> Path:
    w = PdfWriter()
    w.add_blank_page(width=200, height=300)
    with path.open("wb") as f:
        w.write(f)
    return path


def test_native_validation_all_supported_formats_and_readonly(tmp_path):
    e2 = write_epub(tmp_path / "book2.epub", epub_files(2))
    e3 = write_epub(tmp_path / "book3.epub", epub_files(3))
    f1 = write_fb(tmp_path / "story.fb2", "fb2")
    f2 = write_fb(tmp_path / "story.fb2.zip", "fb2.zip")
    f3 = write_fb(tmp_path / "story.fbz", "fbz")
    f4 = write_fb(tmp_path / "story.fb2.gz", "fb2.gz")
    c1 = write_comic(tmp_path / "comic.cbz", "cbz", [("001.png", png()), ("ComicInfo.xml", INFO)])
    c2 = write_comic(tmp_path / "comic.cbt", "cbt", [("001.png", png()), ("ComicInfo.xml", INFO)])

    all_paths = [e2, e3, f1, f2, f3, f4, c1, c2]
    before = {p: p.read_bytes() for p in all_paths}

    rep = nv.validate_documents(all_paths, engine="native", max_workers=2)
    assert not rep.cancelled
    assert len(rep.outcomes) == 8
    for o in rep.outcomes:
        assert o.engine == "native"
        assert o.complete is True
        assert o.status in ("completed", "completed_with_findings")
        assert o.errors == 0
        for d in o.diagnostics:
            assert d.id.startswith("native.")
    # Strictly read-only
    for p, raw in before.items():
        assert p.read_bytes() == raw

    # Readable text and structured JSON output
    parsed = json.loads(rep.to_json())
    assert parsed["totals"]["outcomes"] == 8
    assert "EPUB MetaManager Document Validation Report" in rep.to_text()


def test_unsupported_pdf_and_future_formats_never_pass(tmp_path):
    pdf_p = _make_pdf(tmp_path / "doc.pdf")
    future_paths = []
    for ext in (".mobi", ".azw3"):
        fp = tmp_path / ("future" + ext)
        fp.write_bytes(b"placeholder")
        future_paths.append(fp)

    rep = nv.validate_documents([pdf_p, *future_paths], engine="native")
    assert len(rep.outcomes) == 3
    for o in rep.outcomes:
        assert o.status == "unsupported"
        assert o.complete is False

    # Placeholder (invalid signature) CB7/CBR must never report as passed
    comic_placeholders = []
    for ext in (".cbr", ".cb7"):
        fp = tmp_path / ("invalid" + ext)
        fp.write_bytes(b"placeholder")
        comic_placeholders.append(fp)
    rep_c = nv.validate_documents(comic_placeholders, engine="native")
    assert len(rep_c.outcomes) == 2
    for o in rep_c.outcomes:
        assert o.complete is False
        assert o.status in ("incomplete", "unavailable", "unsupported")
    t = rep.totals()
    assert t["completed"] == 0
    assert t["unsupported"] == 3


def test_both_engines_distinct_namespaces_and_unavailable_epubcheck(tmp_path):
    e3 = write_epub(tmp_path / "book3.epub", epub_files(3))
    pdf_p = _make_pdf(tmp_path / "doc.pdf")

    # Without configured EPUBCheck JAR -> unavailable (never completed!)
    rep_unavail = nv.validate_documents([e3, pdf_p], engine="both", epubcheck_jar="")
    by_pair = {(o.document_name, o.engine): o for o in rep_unavail.outcomes}
    assert by_pair[("book3.epub", "native")].complete is True
    assert by_pair[("book3.epub", "epubcheck")].status == "unavailable"
    assert by_pair[("book3.epub", "epubcheck")].complete is False
    assert by_pair[("doc.pdf", "native")].status == "unsupported"
    assert by_pair[("doc.pdf", "epubcheck")].status == "unsupported"

    # With mocked official EPUBCheck runner -> distinct namespaces native.* vs epubcheck.*
    fake_jar = tmp_path / "epubcheck.jar"
    fake_jar.write_bytes(b"jar")

    def fake_ec(path, jar, java_path="java", cancel_event=None):
        return {
            "ok": True,
            "passed": False,
            "version": "EPUBCheck v5.4.0",
            "counts": {"FATAL": 0, "ERROR": 1, "WARNING": 0, "INFO": 0, "USAGE": 0},
            "items": [
                {
                    "severity": "ERROR",
                    "id": "RSC-005",
                    "resource": "Book/one.xhtml",
                    "line": 12,
                    "message": "Synthetic official error",
                }
            ],
        }

    outs = nv.validate_single_document(
        e3, engine="both", epubcheck_jar=str(fake_jar), epubcheck_runner=fake_ec
    )
    assert len(outs) == 2
    nat_out, ec_out = outs
    assert nat_out.engine == "native"
    assert ec_out.engine == "epubcheck"
    assert ec_out.status == "completed_with_findings"
    assert ec_out.diagnostics[0].id == "epubcheck.RSC-005"
    assert all(d.id.startswith("native.") for d in nat_out.diagnostics)


def test_resource_limit_and_cancellation_never_marked_completed(tmp_path):
    e3 = write_epub(tmp_path / "book3.epub", epub_files(3))

    # Tight resource limit -> resource_limit (complete=False)
    lim_out = nv.validate_single_document(
        e3, engine="native", limits=document_audit.Limits(archive=16)
    )[0]
    assert lim_out.status == "resource_limit"
    assert lim_out.complete is False

    # Pre-cancelled event -> cancelled (complete=False)
    cev = threading.Event()
    cev.set()
    rep = nv.validate_documents([e3], engine="native", cancel_event=cev)
    assert rep.cancelled is True
    assert rep.outcomes[0].status == "cancelled"
    assert rep.outcomes[0].complete is False


def test_validate_documents_gui_dialog_stale_callback_and_buttons(tmp_path):
    """Run Validate Documents dialog in an isolated Tk subprocess verifying buttons, run, and safe close/removal."""
    e3 = write_epub(tmp_path / "gui_book.epub", epub_files(3))
    pdf_p = _make_pdf(tmp_path / "gui_doc.pdf")
    script = f"""
import sys, time
from pathlib import Path
sys.path.insert(0, {str(ROOT)!r})
import epub_metadata as em, gui, dialogs

cfg = Path({str(tmp_path / 'cfg')!r})
em.configure_paths(config_dir_override=cfg)
app = gui.App(skip_wizard=True)
try:
    app.load_paths([Path({str(e3)!r}), Path({str(pdf_p)!r})], async_load=False)
    app.update()
    dlg = dialogs.open_validate_documents(app, initial_scope='all', initial_engine='native')
    app.update()
    # Verify action buttons are mapped
    btns = {{}}
    def walk(w):
        for c in w.winfo_children():
            if c.winfo_class() == 'TButton':
                btns[c.cget('text')] = c
            walk(c)
    walk(dlg)
    for name in ('Validate', 'Cancel', 'Copy Report', 'Export Text…', 'Export JSON…', 'Close'):
        assert name in btns and btns[name].winfo_ismapped(), name
    dlg._start_validation()
    deadline = time.time() + 10
    while dlg._validate_state['running'] and time.time() < deadline:
        app.update()
        time.sleep(0.02)
    app.update()
    rep = dlg._validate_state['report']
    assert rep is not None and len(rep.outcomes) == 2
    statuses = {{o.document_name: o.status for o in rep.outcomes}}
    assert statuses['gui_doc.pdf'] == 'unsupported'
    assert statuses['gui_book.epub'] in ('completed', 'completed_with_findings')
    # Start another run then immediately remove document and destroy dialog to verify zero stale callback crash
    dlg._start_validation()
    app.books.clear()
    app.book_order.clear()
    dlg.destroy()
    for _ in range(10):
        app.update()
        time.sleep(0.02)
    print('VALIDATE_GUI_OK')
finally:
    app.destroy()
"""
    cp = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    assert "VALIDATE_GUI_OK" in cp.stdout
