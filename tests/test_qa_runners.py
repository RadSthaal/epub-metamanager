"""Negative-control regression tests for QA verification runners (S08, S09, S10)."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import documents as d
import epub_metadata as em
from tests.native_audit.books import write_fb
from tests.test_integrity_contract import build_synthetic_fixtures
from tools import corpus_audit_runner as cr
from tools import epubcheck_compat_runner as ec


def _audit(path: Path, fmt: str = "EPUB3", digest: str | None = None) -> dict:
    return cr.audit_one_document(
        {
            "doc_id": "neg-ctrl",
            "actual_format": fmt,
            "local_relative_path": path.name,
            "sha256": digest or cr.sha256_file(path),
        },
        path.parent,
        mode="all",
        epubcheck_jar=None,
        schemas=cr._SchemaBank(None, None),
        is_holdout=False,
        run_epubcheck_on_edit=True,
    )


def test_s08_bad_input_digest_fails_closed(tmp_path):
    p = build_synthetic_fixtures(tmp_path)[1]
    rec = _audit(p, digest="0" * 64)
    assert rec["orig_sha_before_ok"] is False
    assert rec["compat"]["status"] == "fail"


def test_s08_unexpected_open_exception_is_error_not_policy_refusal(tmp_path):
    p = build_synthetic_fixtures(tmp_path)[1]
    with patch.object(d, "open_document", side_effect=RuntimeError("unexpected crash")):
        rec = _audit(p)
    assert rec["compat"]["status"] == "error"
    assert rec["normalize"]["status"] == "error"


def test_s08_restore_failure_is_hard_fail_not_policy_refusal(tmp_path):
    p = build_synthetic_fixtures(tmp_path)[1]
    with patch.object(em, "restore_backup", side_effect=em.EpubError("restore fault")):
        rec = _audit(p)
    assert rec["compat"]["backup_restore_ok"] is False
    assert rec["compat"]["status"] == "fail"


def test_s08_missing_validator_never_sets_post_external_ok_true(tmp_path):
    p = build_synthetic_fixtures(tmp_path)[1]
    rec = _audit(p)
    assert rec["compat"]["post_external_ok"] is None
    assert rec["compat"]["post_external_status"] == "unavailable"


def test_s08_empty_json_report_with_exit_2_rejected(tmp_path):
    p = build_synthetic_fixtures(tmp_path)[1]

    def fake_run(cmd, **_kw):
        Path(cmd[cmd.index("--json") + 1]).write_text("{}", encoding="utf-8")
        return SimpleNamespace(returncode=2, stderr="", stdout="")

    with patch.object(ec.subprocess, "run", fake_run):
        res = ec.run_epubcheck_json(tmp_path / "epubcheck.jar", p, tmp_path / "out.json", 10)
    assert res["ok"] is False
    assert "checker/messages" in res["error"]


def test_s08_incompatible_resume_checkpoint_rejected(tmp_path):
    corpus_dir = tmp_path / "corpus"
    corpus_dir.mkdir()
    p = build_synthetic_fixtures(corpus_dir)[0]
    manifest = {
        "documents": [
            {
                "audit_doc_id": "AUDIT-001",
                "corpus_doc_id": "EPUB2-0001",
                "format": "EPUB2",
                "relative_filename": p.name,
                "sha256": cr.sha256_file(p),
                "file_size": p.stat().st_size,
            }
        ]
    }
    (corpus_dir / "audit_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    out_dir = tmp_path / "out"
    runner = Path(cr.__file__).resolve()

    r1 = subprocess.run(
        [sys.executable, str(runner), "--corpus-dir", str(corpus_dir), "--tier", "T4", "--mode", "baseline", "--output-dir", str(out_dir)],
        capture_output=True, text=True,
    )
    assert r1.returncode == 0, r1.stderr

    r2 = subprocess.run(
        [sys.executable, str(runner), "--corpus-dir", str(corpus_dir), "--tier", "T4", "--mode", "all", "--resume", "--output-dir", str(out_dir)],
        capture_output=True, text=True,
    )
    assert r2.returncode == 2
    assert "Incompatible checkpoint" in r2.stderr


def test_s09_empty_normalization_is_noop_not_exercised_idempotence(tmp_path):
    p = build_synthetic_fixtures(tmp_path)[1]
    rec = _audit(p)
    assert rec["normalize"]["low_risk_count"] == 0
    assert rec["normalize"]["idempotent_exercised"] is False
    assert rec["normalize"]["idempotent_ok"] is None


def test_s09_missing_xsd_sets_valid_none_and_unavailable(tmp_path):
    fb = write_fb(tmp_path / "story.fb2", "fb2")
    rec = _audit(fb, fmt="FB2")
    assert rec["external"]["valid"] is None
    assert rec["external"]["ok"] is False
    assert rec["external"]["status"] == "unavailable"


def test_s09_fb2_body_tampering_caught_by_resource_preservation(tmp_path):
    fb = write_fb(tmp_path / "story.fb2", "fb2")
    orig_save = d.Fb2Book.save

    def altered(book, *args, **kw):
        ok = orig_save(book, *args, **kw)
        if kw.get("backup") is False:
            raw = book.path.read_bytes()
            assert b">Sample<" in raw
            book.path.write_bytes(raw.replace(b">Sample<", b">Tampered<"))
        return ok

    with patch.object(d.Fb2Book, "save", altered):
        rec = _audit(fb, fmt="FB2")
    assert rec["compat"]["resources_preserved"] is False
    assert rec["compat"]["status"] == "fail"


def test_s10_load_catalog_rows_supports_audit_manifest_json(tmp_path):
    p = build_synthetic_fixtures(tmp_path)[1]
    (tmp_path / "audit_manifest.json").write_text(
        json.dumps({
            "documents": [
                {
                    "audit_doc_id": "AUDIT-001",
                    "corpus_doc_id": "EPUB3-0001",
                    "format": "EPUB3",
                    "relative_filename": p.name,
                    "sha256": cr.sha256_file(p),
                    "file_size": p.stat().st_size,
                }
            ]
        }),
        encoding="utf-8",
    )
    rows = cr.load_catalog_rows(tmp_path)
    assert len(rows) == 1
    assert rows[0]["doc_id"] == "EPUB3-0001"
    assert rows[0]["actual_format"] == "EPUB3"
    assert rows[0]["local_relative_path"] == p.name


def test_s09_cover_pixel_verifier_checks_intended_png_and_jpeg_cover():
    png_bytes = ec.synthetic_cover_png()
    ok_png, fmt_png = ec.verify_synthetic_cover_bytes(png_bytes)
    assert ok_png and fmt_png == "PNG"
    jpg_bytes, jpg_fmt = em.Book._prepare_cover_bytes(png_bytes, target_fmt="JPEG")
    assert jpg_fmt == "JPEG"
    ok_jpg, fmt_jpg = ec.verify_synthetic_cover_bytes(jpg_bytes)
    assert ok_jpg and fmt_jpg == "JPEG"
    # Wrong color/dimensions must fail
    from PIL import Image
    import io
    bad = io.BytesIO()
    Image.new("RGB", (180, 270), (220, 20, 20)).save(bad, format="PNG")
    ok_bad, _ = ec.verify_synthetic_cover_bytes(bad.getvalue())
    assert ok_bad is False
