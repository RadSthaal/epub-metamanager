"""Gate B reliability regression suite: S03, S04, S05, S06, and S07 (including GUI & multi-process tests)."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from unittest.mock import patch

import pytest

import credentials
import dialogs
import epub_metadata as em
import genres
import native_validation as nv
import normalization as nm
from tests.test_integrity_contract import build_synthetic_fixtures


# ---------------------------------------------------------------------------
# S03: Unified EPUBCheck preserves real parser version, code, resource, line, col, totals
# ---------------------------------------------------------------------------

def test_s03_unified_epubcheck_uses_real_parser_output_in_both_and_official_modes(tmp_path):
    p = build_synthetic_fixtures(tmp_path)[1]
    b = em.Book(p)
    jar = tmp_path / "epubcheck.jar"
    jar.write_bytes(b"fake-jar")

    class FakeProc:
        returncode = 1

        def __init__(self, cmd, **_kw):
            out_path = Path(cmd[cmd.index("--json") + 1])
            out_path.write_text(
                json.dumps({
                    "checker": {"checkerVersion": "5.4.0"},
                    "publication": {"ePubVersion": "3.0"},
                    "messages": [
                        {
                            "ID": "RSC-005",
                            "severity": "ERROR",
                            "message": "Broken cross-reference",
                            "locations": [{"path": "OEBPS/ch1.xhtml", "line": 12, "column": 7}],
                        },
                        {
                            "ID": "OPF-096",
                            "severity": "WARNING",
                            "message": "Unreachable spine item",
                            "locations": [{"path": "OEBPS/content.opf", "line": 4, "column": 2}],
                        },
                    ],
                }),
                encoding="utf-8",
            )

        def poll(self):
            return 1

    with patch.object(dialogs.subprocess, "Popen", FakeProc), patch.object(
        dialogs, "detect_java_executable", return_value="java"
    ):
        rep_ec = nv.validate_documents([b], engine="epubcheck", epubcheck_jar=str(jar))
        rep_both = nv.validate_documents([b], engine="both", epubcheck_jar=str(jar))

    assert rep_ec.totals()["errors"] == 1
    assert rep_ec.totals()["warnings"] == 1
    out = rep_ec.outcomes[0]
    assert out.validator_version == "5.4.0"
    assert out.status == "completed_with_findings"
    err_diag = next(d for d in out.diagnostics if d.id == "epubcheck.RSC-005")
    assert err_diag.resource == "OEBPS/ch1.xhtml"
    assert err_diag.line == 12
    assert err_diag.column == 7
    assert "Broken cross-reference" in err_diag.message
    assert "epubcheck.RSC-005" in rep_ec.to_json()
    assert "OEBPS/ch1.xhtml" in rep_ec.to_text()

    # Combined mode has distinct native + epubcheck outcomes
    engines = {o.engine for o in rep_both.outcomes}
    assert engines == {"native", "epubcheck"}
    ec_out = next(o for o in rep_both.outcomes if o.engine == "epubcheck")
    assert ec_out.validator_version == "5.4.0"
    assert any(d.id == "epubcheck.RSC-005" for d in ec_out.diagnostics)


def test_s03_malformed_empty_epubcheck_json_is_validator_error(tmp_path):
    p = build_synthetic_fixtures(tmp_path)[1]
    jar = tmp_path / "epubcheck.jar"
    jar.write_bytes(b"fake-jar")

    class EmptyProc:
        returncode = 2

        def __init__(self, cmd, **_kw):
            Path(cmd[cmd.index("--json") + 1]).write_text("{}", encoding="utf-8")

        def poll(self):
            return 2

    with patch.object(dialogs.subprocess, "Popen", EmptyProc), patch.object(
        dialogs, "detect_java_executable", return_value="java"
    ):
        rep = nv.validate_documents([p], engine="epubcheck", epubcheck_jar=str(jar))
    assert rep.outcomes[0].status == "validator_error"
    assert rep.outcomes[0].complete is False


# ---------------------------------------------------------------------------
# S04: Collection Consistency complete membership, omitted counts, witnesses, read-only IDs
# ---------------------------------------------------------------------------

def test_s04_large_group_discloses_total_omitted_and_preserves_conflicting_witness(tmp_path):
    base = build_synthetic_fixtures(tmp_path)[1]
    books = []
    # 70 books sharing ISBN, with the conflicting title at index 69 (beyond MAX_GROUP_MEMBERS=64)
    for i in range(70):
        b = em.Book(shutil.copyfile(base, tmp_path / f"{i:02d}.epub"))
        b.fields.update(title=("Witness Title" if i == 69 else "Common Title"), isbn="9780306406157")
        books.append(b)
    rep = nm.analyze_collection_books(books)
    assert rep.complete is True
    conf = next(o for o in rep.observations if o.rule_id == "collection.conflict")
    assert conf.total_count == 70
    assert conf.omitted_count == 70 - len(conf.document_names)
    assert conf.omitted_count > 0
    assert "69.epub" in conf.document_names
    assert "omitted" in rep.to_text()


def test_s04_readonly_primary_uuid_and_doi_other_ids_detected_without_becoming_writable(tmp_path):
    base = build_synthetic_fixtures(tmp_path)[1]
    b1 = em.Book(base)
    b2 = em.Book(shutil.copyfile(base, tmp_path / "copy.epub"))
    b2.fields["title"] = "Different Title"
    b1.fields["other_ids"] = ["doi:10.1234/audit-doi"]
    b2.fields["other_ids"] = ["doi:10.1234/audit-doi"]

    rep = nm.analyze_collection_books([b1, b2])
    conflicts = [o for o in rep.observations if o.rule_id == "collection.conflict"]
    assert len(conflicts) >= 2  # both primary UUID and DOI detected
    # Primary/uuid remain read-only (never added to writable_fields)
    assert "primary" not in b1.capabilities.writable_fields
    assert "uuid" not in b1.capabilities.writable_fields


# ---------------------------------------------------------------------------
# S05 & S06: Stale context invalidation, bounded prep, worker exception GUI recovery
# ---------------------------------------------------------------------------

def test_s05_catalog_omission_and_live_disk_edit_rejected_at_staging(tmp_path):
    p = build_synthetic_fixtures(tmp_path)[1]
    b = em.Book(p)
    cat = genres.GenreCatalog(tmp_path / "genres.json")
    b.fields["tags"] = ["Sci-Fi"]
    plan = nm.analyze_book(b, em.DEFAULTS, catalog=cat, profile_name="advanced")
    pid = next(x.id for x in plan.proposals if x.rule_id == "genre.alias")

    # Omitting catalog on a catalog-bound plan must fail closed
    with pytest.raises(ValueError, match="Genre catalog is required"):
        nm.apply_approved_proposals(b, plan, [pid], reviewed=True, current_catalog=None)

    # External disk write must fail at staging time
    ext = em.Book(p)
    ext.fields["publisher"] = "External Writer"
    ext.save(backup=False)
    with pytest.raises((ValueError, em.EpubError)):
        nm.apply_approved_proposals(b, plan, [pid], reviewed=True, current_catalog=cat)


def test_s06_precancel_and_oversize_and_max_records_bounded(tmp_path):
    p = build_synthetic_fixtures(tmp_path)[1]
    b = em.Book(p)

    # Pre-cancelled: 0 book_to_record calls
    cev = threading.Event()
    cev.set()
    with patch.object(nm, "book_to_record", wraps=nm.book_to_record) as spy:
        rep_c = nm.analyze_collection_books([b] * 10, cancel_event=cev)
    assert rep_c.cancelled is True and rep_c.complete is False and spy.call_count == 0

    # max_records=1 bounds preparation itself
    with patch.object(nm, "book_to_record", wraps=nm.book_to_record) as spy2:
        rep_lim = nm.analyze_collection_books([b] * 10, max_records=1)
    assert rep_lim.complete is False and spy2.call_count == 1

    # Oversized field returns explicit incomplete report rather than crashing
    b.fields["description"] = "x" * 65537
    rep_ov = nm.analyze_collection_books([b])
    assert rep_ov.complete is False
    assert "oversized" in rep_ov.reason or "String too long" in rep_ov.reason


def test_s05_s06_gui_toggled_context_and_worker_exception_recovery(tmp_path):
    """Real Tk subprocess test verifying S05 dialog invalidation and S06 worker exception recovery."""
    p = build_synthetic_fixtures(tmp_path)[1]
    script = f"""
import sys, time
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, {str(Path(em.__file__).parent)!r})
import epub_metadata as em, gui, dialogs, normalization as nm

em.configure_paths(config_dir_override=Path({str(tmp_path / 'cfg')!r}))
app = gui.App(skip_wizard=True)
try:
    app.load_paths([Path({str(p)!r})], async_load=False)
    app.update()
    bk = next(iter(app.books.values()))
    bk.fields['tags'] = ['Sci-Fi']

    # S05: toggle alias setting after analysis -> proposals must invalidate and Apply disable
    nd = dialogs.open_normalize_metadata(app, initial_scope='all', initial_profile='advanced')
    app.update()
    nd._analyze()
    app.update()
    assert len(nd._norm_state['prop_map']) >= 1
    # Find checkbutton variable by toggling via widget invoke
    cbs = [w for w in nd.winfo_children()[0].winfo_children() if w.winfo_class() == 'TCheckbutton']
    assert cbs, 'alias checkbutton missing'
    cbs[0].invoke()
    app.update()
    assert len(nd._norm_state['prop_map']) == 0, 'plans did not invalidate on alias toggle'
    nd.destroy()

    # S06: worker exception must restore Analyze button and allow a subsequent run
    cd = dialogs.open_collection_consistency(app)
    app.update()
    with patch.object(nm, 'analyze_collection_books', side_effect=RuntimeError('injected boom')):
        cd._start()
        deadline = time.time() + 5.0
        while cd._col_state['running'] and time.time() < deadline:
            app.update()
            time.sleep(0.02)
    assert not cd._col_state['running'], 'dialog remained stuck running after worker exception'
    # Subsequent run must succeed cleanly
    cd._start()
    deadline = time.time() + 5.0
    while cd._col_state['running'] and time.time() < deadline:
        app.update()
        time.sleep(0.02)
    assert not cd._col_state['running'] and cd._col_state['report'] is not None
    cd.destroy()
    print('S05_S06_GUI_OK')
finally:
    app.destroy()
"""
    cp = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=30)
    assert cp.returncode == 0, f"STDOUT:\n{cp.stdout}\nSTDERR:\n{cp.stderr}"
    assert "S05_S06_GUI_OK" in cp.stdout


# ---------------------------------------------------------------------------
# S07: Concurrent credential updates (in-process, encrypted, and separate-process)
# ---------------------------------------------------------------------------

def test_s07_concurrent_disjoint_merge_and_same_key_conflict(tmp_path):
    # Disjoint keys across two stale plaintext instances: both preserved
    a = credentials.CredentialStore(tmp_path, mode="plaintext")
    b = credentials.CredentialStore(tmp_path, mode="plaintext")
    a.set_credentials({"provider_a": "synth-token-a"})
    b.set_credentials({"provider_b": "synth-token-b"})
    reloaded = credentials.CredentialStore(tmp_path)
    assert reloaded.get("provider_a") == "synth-token-a"
    assert reloaded.get("provider_b") == "synth-token-b"

    # Conflicting update to the SAME key must raise CredentialConflictError and preserve newer disk value
    c1 = credentials.CredentialStore(tmp_path, mode="plaintext")
    c2 = credentials.CredentialStore(tmp_path, mode="plaintext")
    c1.set_credentials({"provider_a": "newer-token-a", "provider_b": "synth-token-b"})
    with pytest.raises(credentials.CredentialConflictError):
        c2.set_credentials({"provider_a": "stale-token-a", "provider_b": "synth-token-b"})
    assert credentials.CredentialStore(tmp_path).get("provider_a") == "newer-token-a"


def test_s07_separate_processes_disjoint_credential_updates(tmp_path):
    """Two separate OS processes load before either writes; stale writer merges disjoint key without losing first writer."""
    ready = tmp_path / "p2_loaded"
    go = tmp_path / "p1_done"
    repo_str = str(Path(em.__file__).parent)
    p2_code = f"""
import sys, time
from pathlib import Path
sys.path.insert(0, {repo_str!r})
import credentials
s = credentials.CredentialStore(Path({str(tmp_path)!r}), mode='plaintext')
Path({str(ready)!r}).write_text('ready', encoding='utf-8')
deadline = time.time() + 10.0
while not Path({str(go)!r}).exists() and time.time() < deadline:
    time.sleep(0.02)
s.set_credentials({{'hardcover': 'synth-hc-2'}})
"""
    p1_code = f"""
import sys
from pathlib import Path
sys.path.insert(0, {repo_str!r})
import credentials
s = credentials.CredentialStore(Path({str(tmp_path)!r}), mode='plaintext')
s.set_credentials({{'googlebooks': 'synth-gb-1'}})
"""
    p2 = subprocess.Popen([sys.executable, "-c", p2_code])
    import time as _t
    deadline = _t.time() + 10.0
    while not ready.exists() and _t.time() < deadline:
        _t.sleep(0.02)
    assert ready.exists()
    p1 = subprocess.run([sys.executable, "-c", p1_code], timeout=15)
    assert p1.returncode == 0
    go.write_text("go", encoding="utf-8")
    assert p2.wait(timeout=15) == 0
    final = credentials.CredentialStore(tmp_path)
    assert final.get("googlebooks") == "synth-gb-1"
    assert final.get("hardcover") == "synth-hc-2"
