"""Exercise the shared boundary independently of any document implementation."""

import os
import subprocess
import sys
from pathlib import Path
import pytest
import persistence as tx


@pytest.fixture
def plan(tmp_path):
    p = tmp_path / "book"
    p.write_bytes(b"old")
    return tx.Approval(tx.Snapshot.read(p), "test", (("title", "new"),))


def write(p):
    p.write_bytes(b"new")


def verify(p):
    assert p.read_bytes() == b"new"


def test_commit_backup_and_repeat(plan):
    p = plan.source.path
    collision = p.with_suffix(".bak")
    collision.write_bytes(b"previous")
    result = tx.commit(plan, write, verify)
    assert (
        result.committed and result.refreshed and result.backup.read_bytes() == b"old"
    )
    assert collision.read_bytes() == b"previous" and p.read_bytes() == b"new"
    with pytest.raises(tx.ExternalChange):
        tx.commit(plan, write, verify)


@pytest.mark.parametrize(
    "point", ["write", "validate", "check", "fsync", "copy", "replace"]
)
def test_failure(plan, point, monkeypatch):
    def fail(*a):
        if point == "copy":
            a[1].write_bytes(b"broken")
            return
        raise OSError("injected")

    if point in ("fsync", "replace"):
        monkeypatch.setattr(os, point, fail)
    if point == "copy":
        monkeypatch.setattr(tx.shutil, "copy2", fail)
    with pytest.raises((tx.IntegrityError, OSError)):
        tx.commit(
            plan,
            fail if point == "write" else write,
            fail if point == "validate" else verify,
            check=fail if point == "check" else None,
        )
    p = plan.source.path
    assert p.read_bytes() == b"old" and not list(p.parent.glob("*.tmp"))
    assert all(f.read_bytes() == b"old" for f in p.parent.glob("*.bak*"))


def test_validation_mutation(plan):
    with pytest.raises(tx.ExternalChange):
        tx.commit(plan, write, lambda p: p.write_bytes(b"other"))
    assert plan.source.path.read_bytes() == b"old"


def test_intervening_writer(plan):
    with pytest.raises(tx.ExternalChange):
        tx.commit(plan, write, lambda p: plan.source.path.write_bytes(b"other"))
    assert plan.source.path.read_bytes() == b"other"


def test_committed_refresh_failure(plan):
    def refresh():
        raise PermissionError("refresh")

    r = tx.commit(plan, write, verify, refresh=refresh)
    assert r.committed and not r.refreshed and "Reload" in r.warning
    assert r.path.read_bytes() == b"new" and r.backup.read_bytes() == b"old"


def test_process_death_releases_lock(plan):
    code = """import os,sys,persistence as tx
from pathlib import Path
with tx.directory_lock(Path(sys.argv[1])):
    os._exit(19)
"""
    proc = subprocess.run(
        [sys.executable, "-c", code, str(plan.source.path.parent)],
        timeout=10,
        cwd=Path(tx.__file__).parent,
    )
    assert proc.returncode == 19
    assert tx.commit(plan, write, verify).committed


def test_second_owner_refused(plan):
    with tx.directory_lock(plan.source.path.parent):
        with pytest.raises(BlockingIOError):
            tx.commit(plan, write, verify)


def test_review_changes_after_approval(tmp_path):
    import mutations, epub_metadata as em
    from tools.epubcheck_compat_runner import build_synthetic_fixtures

    _, p = build_synthetic_fixtures(tmp_path)
    b = em.Book(p)
    before = p.read_bytes()
    b.fields["tags"] = ["First"]
    approved = mutations.approval(b)
    b.fields["tags"].append("Another")
    with pytest.raises(em.EpubError, match="Review"):
        b.save(approved=approved)
    assert p.read_bytes() == before and not em.list_backups(p)


def test_live_draft_modified_during_write(tmp_path, monkeypatch):
    import epub_metadata as em
    from tools.epubcheck_compat_runner import build_synthetic_fixtures

    _, p = build_synthetic_fixtures(tmp_path)
    b = em.Book(p)
    before = p.read_bytes()
    b.fields["title"] = "Approved"
    original = em.Book._write_candidate

    def write_during(draft, path):
        original(draft, path)
        b.fields["title"] = "Pending"

    monkeypatch.setattr(em.Book, "_write_candidate", write_during)
    with pytest.raises(em.EpubError, match="review"):
        b.save()
    assert p.read_bytes() == before and b.fields["title"] == "Pending"


def test_restore_changed_target(tmp_path):
    import epub_metadata as em
    from tools.epubcheck_compat_runner import build_synthetic_fixtures

    _, p = build_synthetic_fixtures(tmp_path)
    b = em.Book(p)
    b.fields["title"] = "First"
    b.save()
    a = em.Book(p)
    a.fields["title"] = "Second"
    a.save()
    with pytest.raises(em.ExternalChange):
        em.restore_backup(p, str(p) + ".bak", expected=b.snapshot)
    assert em.Book(p).fields["title"] == "Second"
