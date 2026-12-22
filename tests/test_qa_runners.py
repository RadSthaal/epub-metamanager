"""Negative-control regression tests for QA verification runners (S08, S09, S10)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import documents as d
import epub_metadata as em
from tests.native_audit.books import write_fb
from tests.test_integrity_contract import OPF, build_synthetic_fixtures, rewrite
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


# ---------------------------------------------------------------------------
# RC3 S03: Strict EPUBCheck JSON validation (runner & application UI)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "payload,rc",
    [
        ({"checker": {"checkerVersion": "5.4.0"}, "messages": [{}]}, 1),
        ({"checker": {"checkerVersion": "5.4.0"}, "messages": [{"severity": "ERROR", "message": "no id"}]}, 1),
        ({"checker": {"checkerVersion": "5.4.0"}, "messages": [{"ID": "RSC-005", "severity": "BOGUS", "message": "bad sev"}]}, 1),
        ({"checker": {"checkerVersion": "5.4.0"}, "messages": [{"ID": "RSC-005", "severity": "ERROR", "message": ""}]}, 1),
        ({"checker": {"checkerVersion": "5.4.0"}, "messages": [{"ID": "RSC-005", "severity": "ERROR", "message": "x", "locations": "bad"}]}, 1),
        ({"checker": {"checkerVersion": "5.4.0"}, "messages": [{"ID": "RSC-005", "severity": "ERROR", "message": "x", "locations": [{"line": "bad"}]}]}, 1),
        ({"checker": {"checkerVersion": "5.4.0"}, "messages": [{"ID": "RSC-005", "severity": "ERROR", "message": "x", "additionalLocations": -2}]}, 1),
        ({"checker": {"checkerVersion": "5.4.0"}, "messages": [{"ID": "RSC-005", "severity": "ERROR", "message": "err"}]}, 0),
        ({"checker": {"checkerVersion": "5.4.0"}, "messages": []}, 1),
        ({"checker": {"checkerVersion": "5.4.0"}, "messages": []}, 2),
    ],
)
def test_rc3_s03_rejects_malformed_or_inconsistent_epubcheck_reports_in_runner_and_ui(tmp_path, payload, rc):
    import dialogs
    import native_validation as nv
    from types import SimpleNamespace

    out = tmp_path / "report.json"
    out.write_text(json.dumps(payload), encoding="utf-8")
    with patch.object(ec.subprocess, "run", return_value=SimpleNamespace(returncode=rc, stdout="", stderr="")):
        r = ec.run_epubcheck_json(tmp_path / "jar", tmp_path / "book.epub", out, 10)
    assert not r["ok"], r

    p = build_synthetic_fixtures(tmp_path)[1]
    jar = tmp_path / "epubcheck.jar"
    jar.touch()

    class _FakeProc:
        returncode = rc
        def __init__(self, cmd, **kw):
            Path(cmd[cmd.index("--json") + 1]).write_text(json.dumps(payload), encoding="utf-8")
        def poll(self):
            return rc

    with patch.object(dialogs.subprocess, "Popen", _FakeProc), patch.object(dialogs, "detect_java_executable", return_value="java"):
        rep = nv.validate_documents([p], engine="epubcheck", epubcheck_jar=str(jar))
    assert rep.outcomes[0].status == "validator_error"
    assert not rep.outcomes[0].complete


def test_rc3_s03_accepts_valid_report_without_optional_locations_and_real_epubcheck_positive_control(tmp_path):
    import dialogs
    import native_validation as nv
    from types import SimpleNamespace

    # Valid warning without optional locations array is accepted
    valid_payload = {
        "checker": {"checkerVersion": "5.4.0"},
        "publication": {"ePubVersion": "3.0"},
        "messages": [
            {"ID": "OPF-003", "severity": "WARNING", "message": "Item exists in archive but not in OPF"},
            {"ID": "ACC-001", "severity": "INFO", "message": "Advisory note", "locations": []},
        ],
    }
    out = tmp_path / "valid.json"
    out.write_text(json.dumps(valid_payload), encoding="utf-8")
    with patch.object(ec.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout="", stderr="")):
        r = ec.run_epubcheck_json(tmp_path / "jar", tmp_path / "book.epub", out, 10)
    assert r["ok"] is True
    assert r["counts"]["WARNING"] == 1
    assert r["counts"]["INFO"] == 1

    # Positive control with real EPUBCheck v5.4.0 when configured
    jar_env = os.environ.get("EPUBCHECK_JAR", "").strip()
    if jar_env and Path(jar_env).is_file():
        p = build_synthetic_fixtures(tmp_path)[1]
        rep = nv.validate_documents([p], engine="both", epubcheck_jar=jar_env)
        assert rep.outcomes[0].status in ("completed", "completed_with_findings")
        assert rep.outcomes[0].complete is True


# ---------------------------------------------------------------------------
# RC3 S08 & S09: Changed-bytes resume, requested validator failure, idempotence exit, ComicInfo diff
# ---------------------------------------------------------------------------

def test_rc3_s08_resume_rehashes_actual_input_bytes_and_fails_on_tampered_file(tmp_path):
    p = build_synthetic_fixtures(tmp_path)[0]
    entry = {"doc_id": "A", "actual_format": "EPUB2", "local_relative_path": p.name, "sha256": cr.sha256_file(p)}
    (tmp_path / "manifest.json").write_text(json.dumps([entry]), encoding="utf-8")
    out_dir = tmp_path / "out"
    cmd = [sys.executable, cr.__file__, "--corpus-dir", str(tmp_path), "--tier", "T4", "--mode", "all", "--output-dir", str(out_dir)]
    assert subprocess.run(cmd).returncode == 0
    # Mutate actual input file bytes without changing manifest.json
    p.write_bytes(b"mutated-input-bytes")
    assert subprocess.run(cmd + ["--resume"]).returncode != 0


def test_rc3_s08_requested_baseline_validator_failure_propagates_to_compat_fail(tmp_path):
    p = build_synthetic_fixtures(tmp_path)[0]
    row = {"doc_id": "E1", "actual_format": "EPUB2", "local_relative_path": p.name, "sha256": cr.sha256_file(p)}
    with patch.object(cr, "run_epubcheck_json", return_value={"ok": False, "counts": {}, "error": "malformed report"}):
        rec = cr.audit_one_document(
            row, tmp_path, mode="all", epubcheck_jar=tmp_path / "stub.jar",
            schemas=cr._SchemaBank(None, None), is_holdout=False, run_epubcheck_on_edit=True,
        )
    assert rec["external"]["ok"] is False
    assert rec["compat"]["post_external_status"] == "validator_error"
    assert rec["compat"]["post_external_ok"] is False
    assert rec["compat"]["status"] == "fail"


def test_rc3_s09_failed_exercised_idempotence_exits_nonzero(tmp_path):
    p = build_synthetic_fixtures(tmp_path)[0]
    rewrite(p, {OPF: lambda s: s.replace(b"Sample Author", b"Sample   Author")})
    entry = {"doc_id": "A", "actual_format": "EPUB2", "local_relative_path": p.name, "sha256": cr.sha256_file(p)}
    (tmp_path / "manifest.json").write_text(json.dumps([entry]), encoding="utf-8")
    out_dir = tmp_path / "out"
    argv = [cr.__file__, "--corpus-dir", str(tmp_path), "--tier", "T4", "--mode", "all", "--output-dir", str(out_dir)]
    with patch.object(sys, "argv", argv), patch.object(cr.nm, "apply_approved_proposals", side_effect=RuntimeError("boom")):
        try:
            cr.main()
            code = 0
        except SystemExit as exc:
            code = exc.code
    summary = json.loads((out_dir / "anonymized_corpus_summary.json").read_text(encoding="utf-8"))
    assert summary["denominators"]["norm_idempotent_exercised"] == 1
    assert summary["denominators"]["norm_idempotent_ok"] == 0
    assert code != 0


@pytest.mark.parametrize(
    "side_effect,has_xsd,expect_post_ok,expect_status",
    [
        ([(True, []), (True, [])], True, True, "pass"),
        ([(True, []), (False, ["1: bad element"])], True, False, "fail"),
        ([(False, ["1: old err"]), (False, ["2: old err"])], True, True, "pass"),
        ([(False, ["1: old err"]), (False, ["1: old err", "2: new err"])], True, False, "fail"),
        ([(False, ["1: old err"]), (False, ["1: different new err"])], True, False, "fail"),
        ([], False, None, "pass"),
        ([RuntimeError("xsd crash")], True, False, "fail"),
    ],
)
def test_rc3_s09_comicinfo_schema_regression_matrix(tmp_path, side_effect, has_xsd, expect_post_ok, expect_status):
    from tests.native_audit.comics import write_comic, png, INFO

    p = tmp_path / "sample.cbz"
    write_comic(p, "cbz", [("ComicInfo.xml", INFO), ("1.png", png())])
    schemas = cr._SchemaBank(None, None)
    if has_xsd:
        schemas.comic_xsd = tmp_path / "dummy.xsd"
    row = {"doc_id": "C1", "actual_format": "CBZ", "local_relative_path": p.name, "sha256": cr.sha256_file(p)}
    if has_xsd:
        with patch.object(schemas, "validate_comic", side_effect=side_effect):
            rec = cr.audit_one_document(
                row, tmp_path, mode="all", epubcheck_jar=None, schemas=schemas, is_holdout=False, run_epubcheck_on_edit=True
            )
    else:
        rec = cr.audit_one_document(
            row, tmp_path, mode="all", epubcheck_jar=None, schemas=schemas, is_holdout=False, run_epubcheck_on_edit=True
        )
    assert rec["compat"]["post_external_ok"] is expect_post_ok, rec["compat"]
    assert rec["compat"]["status"] == expect_status, rec["compat"]


# ---------------------------------------------------------------------------
# RC3 Provenance: Deterministic cross-platform canonical vs raw source identity
# ---------------------------------------------------------------------------

def test_rc3_source_identity_canonical_matches_across_crlf_and_lf_while_raw_differs(tmp_path):
    from tools.source_identity import compute_source_identity

    t_lf = tmp_path / "lf"
    t_crlf = tmp_path / "crlf"
    for root, nl in ((t_lf, b"\n"), (t_crlf, b"\r\n")):
        (root / "sub").mkdir(parents=True)
        (root / "app.py").write_bytes(b"a = 1" + nl + b"b = 2" + nl)
        (root / "sub" / "mod.py").write_bytes(b"def f():" + nl + b"    return 42" + nl)
        (root / "README.md").write_bytes(b"# Title" + nl + b"Line" + nl)
        (root / "icon.bin").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x01\x02")
        # Excluded artifacts must not affect digests
        (root / "settings.json").write_text("{}", encoding="utf-8")
        (root / "temp.zip").write_bytes(b"PK\x03\x04")

    id_lf = compute_source_identity(t_lf)
    id_crlf = compute_source_identity(t_crlf)
    assert id_lf["canonical_source_digest"] == id_crlf["canonical_source_digest"]
    assert id_lf["canonical_python_digest"] == id_crlf["canonical_python_digest"]
    assert id_lf["raw_tree_digest"] != id_crlf["raw_tree_digest"]
    assert id_lf["raw_python_digest"] != id_crlf["raw_python_digest"]
    assert [f["path"] for f in id_lf["files"]] == ["README.md", "app.py", "icon.bin", "sub/mod.py"]
    assert id_lf["file_count"] == 4 and id_lf["python_file_count"] == 2


# ---------------------------------------------------------------------------
# Final S08: Explicitly requested missing/unusable validators & no-SHA256 resume
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "flag,filename,content",
    [
        ("--epubcheck-jar", "missing.jar", None),
        ("--epubcheck-jar", "corrupt.jar", b"not-a-jar"),
        ("--fb2-xsd", "missing_fb2.xsd", None),
        ("--fb2-xsd", "corrupt_fb2.xsd", b"<not-valid-xsd"),
        ("--comic-xsd", "missing_comic.xsd", None),
        ("--comic-xsd", "corrupt_comic.xsd", b"<not-valid-xsd"),
    ],
)
def test_s08_explicitly_requested_missing_or_unusable_validator_fails_closed(tmp_path, flag, filename, content):
    p = build_synthetic_fixtures(tmp_path)[0]
    entry = {"doc_id": "V1", "actual_format": "EPUB2", "local_relative_path": p.name, "sha256": cr.sha256_file(p)}
    (tmp_path / "manifest.json").write_text(json.dumps([entry]), encoding="utf-8")
    target = tmp_path / filename
    if content is not None:
        target.write_bytes(content)
    out_dir = tmp_path / "out"
    cmd = [
        sys.executable, cr.__file__,
        "--corpus-dir", str(tmp_path), "--tier", "T4", "--mode", "all",
        flag, str(target),
        "--output-dir", str(out_dir),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    assert res.returncode != 0, f"Expected nonzero exit for {flag}={target}, stdout={res.stdout}"
    assert "ERROR:" in res.stderr
    assert not (out_dir / "anonymized_corpus_summary.json").exists()


def test_s08_optional_unrequested_validators_still_succeed_without_claiming_execution(tmp_path):
    p = build_synthetic_fixtures(tmp_path)[0]
    entry = {"doc_id": "OPT1", "actual_format": "EPUB2", "local_relative_path": p.name, "sha256": cr.sha256_file(p)}
    (tmp_path / "manifest.json").write_text(json.dumps([entry]), encoding="utf-8")
    out_dir = tmp_path / "out"
    env = os.environ.copy()
    env.pop("EPUBCHECK_JAR", None)
    cmd = [
        sys.executable, cr.__file__,
        "--corpus-dir", str(tmp_path), "--tier", "T4", "--mode", "all",
        "--output-dir", str(out_dir),
    ]
    res = subprocess.run(cmd, env=env, capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    summary = json.loads((out_dir / "anonymized_corpus_summary.json").read_text(encoding="utf-8"))
    # Optional unrequested validator must not falsely count as executed when absent
    assert summary["denominators"]["opened"] == 1
    assert summary["denominators"]["pass1_ok"] == 1


def test_s08_resume_without_manifest_sha256_reuses_unchanged_and_rejects_modified_input(tmp_path):
    p = build_synthetic_fixtures(tmp_path)[0]
    orig_sha = cr.sha256_file(p)
    # Manifest intentionally omits sha256
    entry = {"doc_id": "NOHASH1", "actual_format": "EPUB2", "local_relative_path": p.name}
    (tmp_path / "manifest.json").write_text(json.dumps([entry]), encoding="utf-8")
    out_dir = tmp_path / "out"
    cmd = [
        sys.executable, cr.__file__,
        "--corpus-dir", str(tmp_path), "--tier", "T4", "--mode", "all",
        "--output-dir", str(out_dir),
    ]
    r1 = subprocess.run(cmd, capture_output=True, text=True)
    assert r1.returncode == 0, r1.stderr

    # Verify Run 1 recorded actual input_sha256 on the checkpoint row
    jsonl = out_dir / "private_corpus_results.jsonl"
    row1 = json.loads(jsonl.read_text(encoding="utf-8").splitlines()[-1])
    assert row1["input_sha256"] == orig_sha

    # Run 2 (--resume) on unchanged file cleanly reuses checkpoint (Pending=0)
    r2 = subprocess.run(cmd + ["--resume"], capture_output=True, text=True)
    assert r2.returncode == 0, r2.stderr
    assert "Pending=0" in r2.stdout

    # Mutate actual input bytes without changing manifest.json; --resume MUST fail closed
    p.write_bytes(b"tampered-without-manifest-sha")
    r3 = subprocess.run(cmd + ["--resume"], capture_output=True, text=True)
    assert r3.returncode != 0, f"Changed bytes under no-hash manifest must fail resume! stdout={r3.stdout}"
    assert "changed since checkpoint" in r3.stderr.lower()


def test_s08_resume_recomputes_legacy_checkpoint_rows_missing_input_sha256(tmp_path):
    p = build_synthetic_fixtures(tmp_path)[0]
    # Manifest intentionally omits sha256
    entry = {"doc_id": "LEG1", "actual_format": "EPUB2", "local_relative_path": p.name}
    (tmp_path / "manifest.json").write_text(json.dumps([entry]), encoding="utf-8")
    out_dir = tmp_path / "out"
    cmd = [
        sys.executable, cr.__file__,
        "--corpus-dir", str(tmp_path), "--tier", "T4", "--mode", "all",
        "--output-dir", str(out_dir),
    ]
    assert subprocess.run(cmd, capture_output=True, text=True).returncode == 0

    # Strip input_sha256 to simulate a legacy checkpoint row, then mutate input file
    jsonl = out_dir / "private_corpus_results.jsonl"
    legacy_row = json.loads(jsonl.read_text(encoding="utf-8").splitlines()[-1])
    legacy_row.pop("input_sha256", None)
    jsonl.write_text(json.dumps(legacy_row) + "\n", encoding="utf-8")

    # 1. On unchanged input, legacy row must NOT be blindly reused (Pending=1) and gets updated with input_sha256
    r_unchanged = subprocess.run(cmd + ["--resume"], capture_output=True, text=True)
    assert r_unchanged.returncode == 0, r_unchanged.stderr
    assert "Pending=1" in r_unchanged.stdout
    refreshed = json.loads(jsonl.read_text(encoding="utf-8").splitlines()[-1])
    assert refreshed["input_sha256"] == cr.sha256_file(p)

    # 2. Strip input_sha256 again and corrupt input bytes: must NOT inherit previous "pass" result
    jsonl.write_text(json.dumps(legacy_row) + "\n", encoding="utf-8")
    p.write_bytes(b"corrupted-legacy-input")
    r_corrupt = subprocess.run(cmd + ["--resume"], capture_output=True, text=True)
    assert "Pending=1" in r_corrupt.stdout
    summary = json.loads((out_dir / "anonymized_corpus_summary.json").read_text(encoding="utf-8"))
    assert summary["totals"]["compat_status"].get("pass", 0) == 0
