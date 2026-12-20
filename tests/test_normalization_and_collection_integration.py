"""Integration & cross-feature tests for Metadata Normalization, Genre Catalog snapshots,
Collection Consistency Analysis, transaction safety, and GUI dialogs.
"""

import hashlib
import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest.mock import patch

import pytest
from pypdf import PdfWriter

import batch
import content_cleanup
import documents
import epub_metadata as em
import genres
import native_validation as nv
import normalization as nm
from tests.native_audit.books import write_fb
from tests.native_audit.comics import INFO, png, write_comic
from tests.native_audit.fixtures import files as epub_files, write as write_epub

ROOT = Path(__file__).resolve().parents[1]


def _make_pdf(path: Path) -> Path:
    w = PdfWriter()
    w.add_blank_page(width=200, height=300)
    w.add_metadata({"/Title": "  Spaces   Title  ", "/Author": "  Jane   Doe  "})
    with path.open("wb") as f:
        w.write(f)
    return path


def test_normalization_profiles_settings_and_idempotence(tmp_path):
    p = write_epub(tmp_path / "book.epub", epub_files(3))
    b = em.Book(p)
    b.fields["title"] = "The   Great   Novel"
    b.fields["date"] = "2024/5/7"
    b.fields["isbn"] = "978-0-306-40615-7"
    b.fields["publisher"] = "Acme   Press"
    b.fields["description"] = "Line 1\r\nLine 2"
    b.save(backup=False)
    orig_sha = hashlib.sha256(p.read_bytes()).hexdigest()

    # Settings validation preserves valid profiles and custom rules
    s = em.validate_settings({
        "normalization_profile": "custom",
        "normalization_custom_rules": ["text.clean", "date.iso", "invalid.rule"],
        "normalization_author_order": "family",
        "normalization_use_genre_aliases": False,
    })
    assert s["normalization_profile"] == "custom"
    assert s["normalization_custom_rules"] == ["text.clean", "date.iso"]
    assert s["normalization_author_order"] == "family"
    assert s["normalization_use_genre_aliases"] is False

    # Conservative profile produces low-risk proposals only
    p_cons = nm.analyze_book(b, s, profile_name="conservative")
    assert all(pr.risk == "low" for pr in p_cons.proposals)
    assert any(pr.rule_id == "text.clean" for pr in p_cons.proposals)
    assert any(pr.rule_id == "date.iso" for pr in p_cons.proposals)

    # Selective approval: apply ONLY title + date, leave publisher untouched
    pick = [pr.id for pr in p_cons.proposals if pr.field in (("title",), ("date",))]
    assert len(pick) == 2
    changed = nm.apply_approved_proposals(b, p_cons, pick, reviewed=False)
    assert set(changed) == {"title", "date"}
    assert b.fields["title"] == "The Great Novel"
    assert b.fields["date"] == "2024-05-07"
    assert b.fields["publisher"] == "Acme   Press"
    # MUST NOT have written to disk!
    assert hashlib.sha256(p.read_bytes()).hexdigest() == orig_sha

    # Idempotence on applied fields
    p_after = nm.analyze_book(b, s, profile_name="conservative")
    assert not any(pr.field in (("title",), ("date",)) for pr in p_after.proposals)


def test_stale_proposals_conflict_and_catalog_change_rejected(tmp_path):
    p = write_epub(tmp_path / "stale.epub", epub_files(3))
    b = em.Book(p)
    b.fields["title"] = "the   lowercase title"
    b.fields["tags"] = ["Sci-Fi"]
    b.save(backup=False)

    cat_path = tmp_path / "genres.json"
    cat = genres.GenreCatalog(cat_path)
    cat_sha_before = hashlib.sha256(cat_path.read_bytes()).hexdigest()

    # Advanced profile uses genre aliases read-only without mutating genres.json
    plan = nm.analyze_book(b, em.DEFAULTS, catalog=cat, profile_name="advanced")
    assert hashlib.sha256(cat_path.read_bytes()).hexdigest() == cat_sha_before
    alias_props = [pr for pr in plan.proposals if pr.rule_id == "genre.alias"]
    assert alias_props and alias_props[0].proposed == "Science Fiction"

    # Explicit review required for non-low-risk proposals
    with pytest.raises(ValueError, match="Explicit review required"):
        nm.apply_approved_proposals(b, plan, [alias_props[0].id], reviewed=False, current_catalog=cat)

    # Conflicting proposals on the same field (if present) or repeated IDs rejected
    if plan.conflicts:
        with pytest.raises(ValueError, match="Conflicting"):
            nm.apply_approved_proposals(b, plan, list(plan.conflicts[0]), reviewed=True, current_catalog=cat)

    # Catalog mutation while dialog is open invalidates proposals
    cat.add_genre("Space Opera")
    with pytest.raises(ValueError, match="Genre catalog changed"):
        nm.apply_approved_proposals(b, plan, [alias_props[0].id], reviewed=True, current_catalog=cat)

    # Re-analyze with fresh catalog, then mutate staged field -> rejected as stale
    plan2 = nm.analyze_book(b, em.DEFAULTS, catalog=cat, profile_name="advanced")
    clean_prop = next(pr for pr in plan2.proposals if pr.field == ("title",) and pr.rule_id == "text.clean")
    b.fields["publisher"] = "Manual Unrelated Edit"
    with pytest.raises(ValueError, match="Staged metadata changed"):
        nm.apply_approved_proposals(b, plan2, [clean_prop.id], reviewed=True, current_catalog=cat)

    # Re-analyze with manual edit in place -> preserves manual edit and applies cleanly
    plan3 = nm.analyze_book(b, em.DEFAULTS, catalog=cat, profile_name="advanced")
    clean_prop3 = next(pr for pr in plan3.proposals if pr.field == ("title",) and pr.rule_id == "text.clean")
    nm.apply_approved_proposals(b, plan3, [clean_prop3.id], reviewed=True, current_catalog=cat)
    assert b.fields["title"] == "the lowercase title"
    assert b.fields["publisher"] == "Manual Unrelated Edit"

    # Needs-reload guard after failed refresh blocks normalization until reload
    b.needs_reload = True
    with pytest.raises(ValueError, match="requires reload"):
        nm.apply_approved_proposals(b, plan3, [clean_prop3.id], reviewed=True, current_catalog=cat)


def test_fb2_genre_keyword_separation_and_pdf_comic_capabilities(tmp_path):
    fb_p = write_fb(tmp_path / "story.fb2", "fb2")
    fb = documents.open_document(fb_p)
    fb.fields["tags"] = ["sf", "Custom   Keyword"]
    fb.save(backup=False)

    cat = genres.GenreCatalog(tmp_path / "genres.json")
    plan = nm.analyze_book(fb, em.DEFAULTS, catalog=cat, profile_name="advanced")
    # Standard FB2 code 'sf' stays in genres, custom keyword cleaned in keywords
    assert plan.record_before["genres"] == ["sf"]
    assert plan.record_before["keywords"] == ["Custom   Keyword"]
    kw_prop = next(pr for pr in plan.proposals if pr.field == ("keywords", 0))
    nm.apply_approved_proposals(fb, plan, [kw_prop.id], reviewed=True, current_catalog=cat)
    assert fb.fields["tags"] == ["sf", "Custom Keyword"]
    assert fb.save(backup=True)
    reopened = documents.open_document(fb_p)
    assert "sf" in reopened.fields["tags"] and "Custom Keyword" in reopened.fields["tags"]

    # PDF: never invents unsupported fields like series or title_sort
    pdf_p = _make_pdf(tmp_path / "doc.pdf")
    pdf_b = documents.open_document(pdf_p)
    pdf_plan = nm.analyze_book(pdf_b, em.DEFAULTS, profile_name="advanced")
    assert all(pr.field[0] in pdf_b.capabilities.writable_fields for pr in pdf_plan.proposals)
    assert not any(pr.field[0] in ("title_sort", "author_sort", "series") for pr in pdf_plan.proposals)

    # CBZ: volume normalization stays within ComicInfo capabilities
    cbz_p = write_comic(tmp_path / "issue.cbz", "cbz", [("001.png", png()), ("ComicInfo.xml", INFO)])
    cbz_b = documents.open_document(cbz_p)
    cbz_b.fields["title"] = "  Orbit   Issue  "
    cbz_plan = nm.analyze_book(cbz_b, em.DEFAULTS, profile_name="standard")
    assert all(pr.field[0] in cbz_b.capabilities.writable_fields for pr in cbz_plan.proposals)


def test_cross_feature_normalize_undo_save_validate_cleanup_and_restore(tmp_path):
    raw_files = epub_files(3)
    raw_files["Book/one.xhtml"] = raw_files["Book/one.xhtml"].replace(
        "</body>", "<p>Visit https://example.org/ad now</p></body>"
    )
    p = write_epub(tmp_path / "cross.epub", raw_files)
    b = em.Book(p)
    b.fields["title"] = "The   Horizon"
    b.fields["publisher"] = "North   Press"
    b.save(backup=False)
    orig_bytes = p.read_bytes()

    # Unknown metadata preserved across normalization
    orig_unknown = list(b.unknown)
    hits = content_cleanup.scan_epub_content(b, "example.org", {})
    assert hits
    hist = batch.HistoryStack()
    before = hist.snapshot([b])
    plan = nm.analyze_book(b, em.DEFAULTS, profile_name="standard")
    t_prop = next(pr for pr in plan.proposals if pr.field == ("title",))
    nm.apply_approved_proposals(b, plan, [t_prop.id], reviewed=True)
    hist.push("Normalize", before, hist.snapshot([b]))
    assert b.fields["title"] == "The Horizon"
    assert list(b.unknown) == orig_unknown

    # Content Cleanup MUST refuse dirty book with staged normalization edits
    with pytest.raises(em.EpubError):
        content_cleanup.apply_content_cleanup(b, "example.org", {}, {h.finding_id for h in hits})

    # Later manual edit on publisher -> Undo normalization MUST preserve later manual edit!
    b.fields["publisher"] = "Manual Publisher"
    hist.undo()
    assert b.fields["title"] == "The   Horizon"
    assert b.fields["publisher"] == "Manual Publisher"
    hist.redo()
    assert b.fields["title"] == "The Horizon"
    assert b.fields["publisher"] == "Manual Publisher"

    # Save through shared transaction protocol -> Validate with Native Document Audit -> Restore backup
    assert b.save(backup=True)
    val_out = nv.validate_single_document(b, engine="native")[0]
    assert val_out.complete is True and val_out.errors == 0
    baks = em.list_backups(p)
    assert len(baks) == 1
    em.restore_backup(p, baks[0]["path"], expected=b.snapshot)
    assert p.read_bytes() == orig_bytes


def test_collection_consistency_variants_conflicts_pdf_filter_and_cancel(tmp_path):
    e1 = write_epub(tmp_path / "a.epub", epub_files(3))
    e2 = write_epub(tmp_path / "b.epub", epub_files(3))
    pdf_p = _make_pdf(tmp_path / "c.pdf")

    b1 = documents.open_document(e1)
    b1.fields["title"] = "Book One"
    b1.fields["authors"] = ["Renée Müller"]
    b1.fields["publisher"] = "Nordic Press"
    b1.fields["isbn"] = "9780306406157"
    b1.save(backup=False)

    b2 = documents.open_document(e2)
    b2.fields["title"] = "Different Title Same ISBN"
    b2.fields["authors"] = ["Renee Muller"]
    b2.fields["publisher"] = "Nordic-Press"
    b2.fields["isbn"] = "978-0-306-40615-7"
    b2.save(backup=False)

    bp = documents.open_document(pdf_p)

    rep = nm.analyze_collection_books([b1, b2, bp])
    assert rep.complete is True and not rep.cancelled
    rules = {(o.rule_id, o.field) for o in rep.observations}
    assert ("collection.spelling", "authors") in rules
    assert ("collection.spelling", "publisher") in rules
    assert ("collection.identifier", "identifiers") in rules
    assert ("collection.conflict", "identifiers") in rules
    # PDF must NOT be listed in missing sort key observations
    for o in rep.observations:
        if o.rule_id == "collection.sort":
            assert "c.pdf" not in o.document_names

    # Cancellation
    cev = threading.Event()
    cev.set()
    rep_c = nm.analyze_collection_books([b1, b2], cancel_event=cev)
    assert rep_c.cancelled is True and rep_c.complete is False


def test_normalize_and_collection_gui_dialogs_in_subprocess(tmp_path):
    e1 = write_epub(tmp_path / "norm1.epub", epub_files(3))
    e2 = write_epub(tmp_path / "norm2.epub", epub_files(3))
    b1 = em.Book(e1)
    b1.fields["title"] = "Messy   Title"
    b1.fields["authors"] = ["Jane Doe"]
    b1.save(backup=False)
    b2 = em.Book(e2)
    b2.fields["title"] = "Second Book"
    b2.fields["authors"] = ["Jane  Doe"]
    b2.save(backup=False)
    orig1 = e1.read_bytes()

    script = f"""
import sys, time
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, {str(ROOT)!r})
import epub_metadata as em, gui, dialogs

em.configure_paths(config_dir_override=Path({str(tmp_path / 'cfg')!r}))
app = gui.App(skip_wizard=True)
try:
    app.load_paths([Path({str(e1)!r}), Path({str(e2)!r})], async_load=False)
    app.update()

    # 1. Normalize Metadata dialog
    nd = dialogs.open_normalize_metadata(app, initial_scope='all', initial_profile='standard')
    app.update()
    btns = {{}}
    def walk(w, out):
        for c in w.winfo_children():
            if c.winfo_class() == 'TButton':
                out[c.cget('text')] = c
            walk(c, out)
    walk(nd, btns)
    for name in ('Analyze', 'Apply Approved to Staged', 'Review Changes…', 'Close'):
        assert name in btns and btns[name].winfo_ismapped(), name
    nd._analyze()
    app.update()
    with patch.object(dialogs.messagebox, 'showinfo', return_value='ok'), \\
         patch.object(dialogs.messagebox, 'askyesno', return_value=True):
        nd._apply()
    app.update()
    book1 = next(b for b in app.books.values() if Path(b.path).name == 'norm1.epub')
    assert book1.fields['title'] == 'Messy Title' and book1.dirty
    nd.destroy()

    # 2. Collection Consistency dialog
    cd = dialogs.open_collection_consistency(app)
    app.update()
    cbtns = {{}}
    walk(cd, cbtns)
    for name in ('Analyze', 'Cancel', 'Copy Report', 'Export JSON…', 'Close'):
        assert name in cbtns and cbtns[name].winfo_ismapped(), name
    cd._start()
    deadline = time.time() + 10
    while cd._col_state['running'] and time.time() < deadline:
        app.update()
        time.sleep(0.02)
    app.update()
    assert cd._col_state['report'] is not None and cd._col_state['report'].complete
    cd.destroy()
    print('NORM_AND_COLLECTION_GUI_OK')
finally:
    app.destroy()
"""
    cp = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert cp.returncode == 0, f"STDOUT:\n{cp.stdout}\nSTDERR:\n{cp.stderr}"
    assert "NORM_AND_COLLECTION_GUI_OK" in cp.stdout
    # Disk file MUST remain untouched because Normalize only stages in memory!
    assert e1.read_bytes() == orig1
