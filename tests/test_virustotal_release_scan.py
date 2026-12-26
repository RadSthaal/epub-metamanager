"""Offline regression tests for tools/virustotal_release_scan.py and its GitHub Actions workflow.

Uses ONLY dummy credentials, an ephemeral unique Windows Credential Manager target
(with guaranteed cleanup), and mocked HTTP responses. Never reads, modifies, or
displays the owner's real stored VirusTotal API key.
"""
from __future__ import annotations

import hashlib
import io
import json
import re
import sys
import tarfile
import urllib.error
import uuid
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tools import virustotal_release_scan as vt

DUMMY_KEY = "dummy_vt_key_0123456789abcdef0123456789abcdef0123456789abcdef0123"
DUMMY_KEY_2 = "dummy_vt_key_fedcba9876543210fedcba9876543210fedcba9876543210fedc"
WORKFLOW_PATH = ROOT / ".github" / "workflows" / "virustotal-release-verify.yml"


def _make_fake_release_dir(base: Path) -> Path:
    """Create a minimal synthetic release directory matching ARCHIVE_SPECS and SHA256SUMS.txt."""
    rel = base / "release"
    rel.mkdir(parents=True, exist_ok=True)
    sums_lines: list[str] = []

    files = [
        ("EPUB-MetaManager-9.9.9-Windows-x64.zip", "zip", "EPUB MetaManager/EPUB MetaManager.exe", b"WIN_EXE"),
        ("EPUB-MetaManager-9.9.9-Linux-x64.tar.gz", "tar", "EPUB-MetaManager/EPUB MetaManager/EPUB MetaManager", b"LIN_EXE"),
        ("EPUB-MetaManager-9.9.9-macOS-arm64.zip", "zip", "EPUB MetaManager.app/Contents/MacOS/EPUB MetaManager", b"ARM_EXE"),
        ("EPUB-MetaManager-9.9.9-macOS-x64.zip", "zip", "EPUB MetaManager.app/Contents/MacOS/EPUB MetaManager", b"X64_EXE"),
    ]
    for arch_name, kind, member, payload in files:
        arch_path = rel / arch_name
        if kind == "zip":
            with zipfile.ZipFile(arch_path, "w") as zf:
                zf.writestr(member, payload)
        else:
            with tarfile.open(arch_path, "w:gz") as tf:
                ti = tarfile.TarInfo(name=member)
                ti.size = len(payload)
                tf.addfile(ti, io.BytesIO(payload))
        digest = hashlib.sha256(arch_path.read_bytes()).hexdigest()
        sums_lines.append(f"{digest}  {arch_name}")

    (rel / "SHA256SUMS.txt").write_text("\n".join(sums_lines) + "\n", encoding="utf-8")
    return rel


def _completed_vt_payload(malicious: int = 0, suspicious: int = 0, undetected: int = 65, detections: dict | None = None) -> dict:
    return {
        "attributes": {
            "last_analysis_date": 1766747000,
            "last_analysis_stats": {
                "malicious": malicious,
                "suspicious": suspicious,
                "undetected": undetected,
                "harmless": 0,
            },
            "last_analysis_results": detections or {},
        }
    }


def _pending_vt_payload() -> dict:
    return {
        "attributes": {
            "last_analysis_stats": {"malicious": 0, "suspicious": 0, "undetected": 0, "harmless": 0},
            "last_analysis_results": {},
        }
    }


# ---------------------------------------------------------------------------
# 1. Credential Manager & validation tests (dummy key + unique target only)
# ---------------------------------------------------------------------------

@pytest.mark.skipif(sys.platform != "win32", reason="Windows Credential Manager test")
def test_windows_credential_manager_round_trip():
    target = f"{vt.WINDOWS_CREDENTIAL_TARGET}:pytest-{uuid.uuid4().hex}"
    assert vt.is_windows_credential_manager_available() is True
    try:
        assert vt.has_windows_credential(target_name=target) is False
        assert vt.load_windows_credential(target_name=target) is None

        vt.store_windows_credential(DUMMY_KEY, target_name=target)
        assert vt.has_windows_credential(target_name=target) is True
        assert vt.load_windows_credential(target_name=target) == DUMMY_KEY

        # Replace atomically
        vt.store_windows_credential(DUMMY_KEY_2, target_name=target)
        assert vt.load_windows_credential(target_name=target) == DUMMY_KEY_2

        # Delete
        assert vt.delete_windows_credential(target_name=target) is True
        assert vt.delete_windows_credential(target_name=target) is False
        assert vt.has_windows_credential(target_name=target) is False
    finally:
        vt.delete_windows_credential(target_name=target)


@pytest.mark.parametrize("bad_key", ["", "   ", "abc def", "abc\ndef", "abc\x00def", "abc\tdef"])
def test_validate_api_key_rejects_invalid_and_never_leaks(bad_key):
    with pytest.raises(ValueError) as exc:
        vt.validate_api_key(bad_key)
    if bad_key.strip():
        assert bad_key not in str(exc.value)


def test_get_api_key_precedence_and_fallbacks(monkeypatch):
    assert vt.get_api_key(dry_run=True) == ""

    # 1. VT_API_KEY env override wins over Windows Credential Manager
    monkeypatch.setenv("VT_API_KEY", DUMMY_KEY)
    with patch.object(vt, "load_windows_credential", return_value=DUMMY_KEY_2) as mock_load:
        assert vt.get_api_key(dry_run=False) == DUMMY_KEY
        mock_load.assert_not_called()

    # 2. Windows Credential Manager used when VT_API_KEY is unset
    monkeypatch.delenv("VT_API_KEY", raising=False)
    with (
        patch.object(vt, "is_windows_credential_manager_available", return_value=True),
        patch.object(vt, "load_windows_credential", return_value=DUMMY_KEY_2),
    ):
        assert vt.get_api_key(dry_run=False) == DUMMY_KEY_2

    # 3. Interactive getpass fallback when neither env nor stored credential exists
    with (
        patch.object(vt, "is_windows_credential_manager_available", return_value=False),
        patch.object(vt.sys.stdin, "isatty", return_value=True),
        patch.object(vt.getpass, "getpass", return_value=DUMMY_KEY),
    ):
        assert vt.get_api_key(dry_run=False) == DUMMY_KEY

    # 4. Non-interactive without credential fails cleanly
    with (
        patch.object(vt, "is_windows_credential_manager_available", return_value=False),
        patch.object(vt.sys.stdin, "isatty", return_value=False),
    ):
        with pytest.raises(SystemExit):
            vt.get_api_key(dry_run=False)


def test_credential_cli_commands_never_leak_secret(capsys, monkeypatch):
    target = f"{vt.WINDOWS_CREDENTIAL_TARGET}:cli-test"

    # --setup-credential success (hidden double prompt)
    with (
        patch.object(vt, "is_windows_credential_manager_available", return_value=True),
        patch.object(vt.sys.stdin, "isatty", return_value=True),
        patch.object(vt.getpass, "getpass", side_effect=[DUMMY_KEY, DUMMY_KEY]),
        patch.object(vt, "store_windows_credential") as mock_store,
    ):
        assert vt._cmd_setup_credential(target_name=target) == 0
        mock_store.assert_called_once_with(DUMMY_KEY, target_name=target)
    out, err = capsys.readouterr()
    assert DUMMY_KEY not in out and DUMMY_KEY not in err
    assert target in out

    # --setup-credential mismatch rejected
    with (
        patch.object(vt, "is_windows_credential_manager_available", return_value=True),
        patch.object(vt.sys.stdin, "isatty", return_value=True),
        patch.object(vt.getpass, "getpass", side_effect=[DUMMY_KEY, DUMMY_KEY_2]),
        patch.object(vt, "store_windows_credential") as mock_store,
    ):
        assert vt._cmd_setup_credential(target_name=target) == 1
        mock_store.assert_not_called()
    out, err = capsys.readouterr()
    assert DUMMY_KEY not in out + err and DUMMY_KEY_2 not in out + err

    # --setup-credential refuses non-interactive stdin
    with (
        patch.object(vt, "is_windows_credential_manager_available", return_value=True),
        patch.object(vt.sys.stdin, "isatty", return_value=False),
    ):
        assert vt._cmd_setup_credential(target_name=target) == 1

    # --setup-credential refuses non-Windows
    with patch.object(vt, "is_windows_credential_manager_available", return_value=False):
        assert vt._cmd_setup_credential(target_name=target) == 1

    # --credential-status reports booleans only without calling load_windows_credential
    monkeypatch.setenv("VT_API_KEY", DUMMY_KEY)
    with (
        patch.object(vt, "is_windows_credential_manager_available", return_value=True),
        patch.object(vt, "has_windows_credential", return_value=True),
        patch.object(vt, "load_windows_credential", side_effect=AssertionError("must not read secret")),
    ):
        assert vt._cmd_credential_status(target_name=target) == 0
    out, err = capsys.readouterr()
    assert "set" in out and "stored" in out
    assert DUMMY_KEY not in out + err

    # --delete-credential
    with (
        patch.object(vt, "is_windows_credential_manager_available", return_value=True),
        patch.object(vt, "delete_windows_credential", return_value=True),
    ):
        assert vt._cmd_delete_credential(target_name=target) == 0
    out, err = capsys.readouterr()
    assert "Deleted" in out and DUMMY_KEY not in out + err

    # No --api-key CLI flag accepted
    with pytest.raises(SystemExit):
        vt.main(["--credential-status", "--api-key", DUMMY_KEY])


def test_vtclient_repr_and_error_redaction():
    client = vt.VTClient(DUMMY_KEY, min_interval=0.0)
    assert DUMMY_KEY not in repr(client)

    err = urllib.error.HTTPError(
        url="https://www.virustotal.com/api/v3/files/abc",
        code=401,
        msg="Unauthorized",
        hdrs={},  # type: ignore[arg-type]
        fp=io.BytesIO(f"bad key {DUMMY_KEY}".encode("utf-8")),
    )
    with patch.object(vt.urllib.request, "urlopen", side_effect=err):
        with pytest.raises(vt.VTAuthError) as exc:
            client.get_file_report("a" * 64)
    assert DUMMY_KEY not in str(exc.value)
    assert "[REDACTED_VT_KEY]" in str(exc.value)


# ---------------------------------------------------------------------------
# 2. Artifact safety & mocked VirusTotal state machine tests
# ---------------------------------------------------------------------------

def test_discover_rejects_sha_mismatch_and_forbidden_files(tmp_path):
    rel = _make_fake_release_dir(tmp_path)
    (rel / "secret.epub").write_bytes(b"private")
    with pytest.raises(ValueError, match="forbidden"):
        vt.discover_release_artifacts(rel, tmp_path / "bins")
    (rel / "secret.epub").unlink()

    sums = rel / "SHA256SUMS.txt"
    first_hash = sums.read_text(encoding="utf-8").splitlines()[0].split()[0]
    sums.write_text(sums.read_text(encoding="utf-8").replace(first_hash, "0" * 64), encoding="utf-8")
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        vt.discover_release_artifacts(rel, tmp_path / "bins")


def test_extract_report_fields_distinguishes_states():
    nf = vt.extract_report_fields(None)
    assert nf["analysis_status"] == "not_found"
    assert nf["classification"] == "unavailable"

    pend = vt.extract_report_fields(_pending_vt_payload())
    assert pend["analysis_status"] == "pending"
    assert pend["classification"] == "pending"

    clean = vt.extract_report_fields(_completed_vt_payload(0, 0, 65))
    assert clean["analysis_status"] == "completed"
    assert clean["classification"] == "clean"

    flagged = vt.extract_report_fields(
        _completed_vt_payload(2, 0, 65, {"APEX": {"category": "malicious", "result": "Malicious"}})
    )
    assert flagged["analysis_status"] == "completed"
    assert flagged["classification"] == "flagged_unconfirmed"


def test_scan_state_machine_history_and_no_upload(tmp_path, monkeypatch):
    rel = _make_fake_release_dir(tmp_path)
    out1 = tmp_path / "out1"
    out2 = tmp_path / "out2"
    monkeypatch.setenv("VT_API_KEY", DUMMY_KEY)

    # First run: completed clean, completed flagged, incomplete/pending (reanalysis), missing (--no-upload)
    call_log: list[str] = []

    def fake_get_report(self, sha):
        call_log.append(f"get:{sha[:8]}")
        # Use predictable state per index based on artifact order
        if not hasattr(self, "_seen"):
            self._seen = {}
        idx = self._seen.setdefault(sha, len(self._seen))
        if idx == 0:
            return _completed_vt_payload(0, 0, 65)
        if idx == 1:
            return _completed_vt_payload(
                2, 0, 65,
                {
                    "APEX": {"category": "malicious", "result": "Malicious"},
                    "Microsoft": {"category": "malicious", "result": "Program:Win32/Wacapew.C!ml"},
                },
            )
        if idx == 2:
            return _pending_vt_payload()
        if idx == 3:
            return None
        return _completed_vt_payload(0, 0, 64)

    def fake_reanalyze(self, sha):
        call_log.append(f"reanalyze:{sha[:8]}")
        return "analysis-123"

    def fake_behaviour(self, sha):
        return {"verdicts": ["CLEAN"], "ip_traffic": [], "dns_lookups": [], "http_conversations": []}

    with (
        patch.object(vt.VTClient, "get_file_report", fake_get_report),
        patch.object(vt.VTClient, "request_reanalysis", fake_reanalyze),
        patch.object(vt.VTClient, "wait_analysis", return_value="completed"),
        patch.object(vt.VTClient, "get_behaviour_summary", fake_behaviour),
        patch.object(vt.VTClient, "upload_file", side_effect=AssertionError("must not upload with --no-upload")),
    ):
        rc = vt.main([
            "--release-dir", str(rel),
            "--output-dir", str(out1),
            "--no-upload",
            "--request-reanalysis",
            "--wait-seconds", "10",
            "--tag", "v9.9.9",
        ])
    assert rc == 0
    assert any(entry.startswith("reanalyze:") for entry in call_log)

    r1_text = (out1 / "vt_report.json").read_text(encoding="utf-8")
    assert DUMMY_KEY not in r1_text
    r1 = json.loads(r1_text)
    assert r1["summary"] == {"total": 8, "completed": 6, "clean": 5, "flagged": 1, "pending": 1, "unavailable": 1}
    assert len(r1["history"]) == 1
    assert (out1 / "vt_followup_report.md").is_file()
    md1 = (out1 / "vt_report.md").read_text(encoding="utf-8")
    assert DUMMY_KEY not in md1
    assert "confirmed false positive" not in md1.lower() or "never classify" in md1.lower()

    # Second run: transient error on one item, quota exhausted later, preserves history
    call_idx = {"n": 0}

    def fake_get_report_2(self, sha):
        n = call_idx["n"]
        call_idx["n"] += 1
        if n == 0:
            raise vt.VTTransientError("temporary 503")
        if n == 2:
            raise vt.VTQuotaError("QuotaExceededError")
        return _completed_vt_payload(0, 0, 65)

    with patch.object(vt.VTClient, "get_file_report", fake_get_report_2):
        rc2 = vt.main([
            "--release-dir", str(rel),
            "--output-dir", str(out2),
            "--no-upload",
            "--previous-report", str(out1 / "vt_report.json"),
            "--tag", "v9.9.9",
        ])
    assert rc2 == 0
    r2 = json.loads((out2 / "vt_report.json").read_text(encoding="utf-8"))
    assert len(r2["history"]) == 2
    assert r2["summary"]["unavailable"] >= 2
    assert r2["summary"]["completed"] >= 1


def test_release_dir_upload_respects_size_limit_endpoint(tmp_path, monkeypatch):
    client = vt.VTClient(DUMMY_KEY, min_interval=0.0)
    small = tmp_path / "small.bin"
    small.write_bytes(b"abc")
    seen_urls: list[str] = []

    def fake_req(url, method="GET", data=None, extra_headers=None, timeout=120):
        seen_urls.append(url)
        return 200, {"data": {"id": "aid-1"}}

    with patch.object(client, "_request_json", side_effect=fake_req):
        assert client.upload_file(small, "small.bin") == "aid-1"
    assert seen_urls == [f"{vt.VT_BASE}/files"]

    # Force >31 MB path via patched limit
    seen_urls.clear()

    def fake_req_large(url, method="GET", data=None, extra_headers=None, timeout=120):
        seen_urls.append(url)
        if url.endswith("/upload_url"):
            return 200, {"data": "https://upload.virustotal.example/big"}
        return 200, {"data": {"id": "aid-2"}}

    with (
        patch.object(vt, "DIRECT_UPLOAD_LIMIT", 1),
        patch.object(client, "_request_json", side_effect=fake_req_large),
    ):
        assert client.upload_file(small, "big.bin") == "aid-2"
    assert seen_urls == [f"{vt.VT_BASE}/files/upload_url", "https://upload.virustotal.example/big"]


# ---------------------------------------------------------------------------
# 3. Draft release notes rendering tests
# ---------------------------------------------------------------------------

def _sample_report() -> dict:
    return {
        "mode": "followup",
        "timestamp_utc": "2026-12-26T18:00:00Z",
        "tag": "v1.0.0-rc.1",
        "commit": "894da4ee07a5e2929d25bb25d0799205dcdb62fc",
        "build_run_id": "51807926492",
        "summary": {"total": 8, "completed": 5, "clean": 4, "flagged": 1, "pending": 2, "unavailable": 1},
        "artifacts": [
            {"platform_arch": "Windows x64", "kind": "archive", "filename": "win.zip", "sha256": "1" * 64, "vt_url": "https://vt/1", "analysis_status": "completed", "detecting_engines": 0, "total_reporting_engines": 65, "detections": []},
            {"platform_arch": "Windows x64", "kind": "primary_executable", "filename": "app.exe", "sha256": "2" * 64, "vt_url": "https://vt/2", "analysis_status": "completed", "detecting_engines": 2, "total_reporting_engines": 67, "detections": [{"engine": "APEX", "label": "Malicious"}, {"engine": "Microsoft", "label": "Program:Win32/Wacapew.C!ml"}], "behaviour_summary": {"verdicts": ["CLEAN"], "ip_traffic_count": 0, "dns_lookups_count": 0, "http_conversations_count": 0, "files_written_count": 0, "files_dropped_count": 0, "registry_keys_set_count": 0}},
            {"platform_arch": "Linux x64", "kind": "archive", "filename": "lin.tar.gz", "sha256": "3" * 64, "vt_url": "https://vt/3", "analysis_status": "completed", "detecting_engines": 0, "total_reporting_engines": 63, "detections": []},
            {"platform_arch": "Linux x64", "kind": "primary_executable", "filename": "app", "sha256": "4" * 64, "vt_url": "https://vt/4", "analysis_status": "pending", "detecting_engines": 0, "total_reporting_engines": 0, "detections": []},
            {"platform_arch": "macOS arm64", "kind": "archive", "filename": "arm.zip", "sha256": "5" * 64, "vt_url": "https://vt/5", "analysis_status": "completed", "detecting_engines": 0, "total_reporting_engines": 65, "detections": []},
            {"platform_arch": "macOS arm64", "kind": "primary_executable", "filename": "app", "sha256": "6" * 64, "vt_url": "https://vt/6", "analysis_status": "pending", "detecting_engines": 0, "total_reporting_engines": 0, "detections": []},
            {"platform_arch": "macOS x64", "kind": "archive", "filename": "x64.zip", "sha256": "7" * 64, "vt_url": "https://vt/7", "analysis_status": "completed", "detecting_engines": 0, "total_reporting_engines": 67, "detections": []},
            {"platform_arch": "macOS x64", "kind": "primary_executable", "filename": "app", "sha256": "8" * 64, "vt_url": "https://vt/8", "analysis_status": "unavailable", "detecting_engines": None, "total_reporting_engines": None, "detections": []},
        ],
    }


def test_update_release_notes_preserves_existing_sections_and_is_idempotent():
    report = _sample_report()
    rc1_style = (
        "## What's New Since `v1.0.0-beta.5`\n\nFeature bullet.\n\n"
        "## Security & Verification\n\nBuild provenance intro.\n\n"
        "### VirusTotal Scan Summary\n\nOld table here.\n\n"
        "### SHA-256 Checksums\n\nKeep checksums.\n\n"
        "### GitHub Artifact Attestations (Build Provenance)\n\nKeep attestations.\n\n"
        "### Platform-Specific SBOMs & Static Analysis\n\nKeep Pillow CVE-2026-137940.\n\n"
        "## Known Limitations & Important Notes\n\nKeep limitations.\n"
    )
    updated = vt.update_release_notes_markdown(rc1_style, report, repo="RadSthaal/epub-metamanager", tag="v1.0.0-rc.1")
    for keep in (
        "## What's New Since `v1.0.0-beta.5`",
        "Build provenance intro.",
        "### SHA-256 Checksums",
        "Keep checksums.",
        "### GitHub Artifact Attestations (Build Provenance)",
        "Keep Pillow CVE-2026-137940.",
        "## Known Limitations & Important Notes",
    ):
        assert keep in updated
    assert "Old table here." not in updated
    assert "**2/67** — flagged" in updated
    assert "**Pending** (queued" in updated
    assert "**Unavailable**" in updated
    assert "not automatically classified as a confirmed false positive" in updated
    assert "<!-- vt-verification:start timestamp=2026-12-26T18:00:00Z -->" in updated
    assert vt.VT_MARKER_END in updated

    # Idempotent second pass
    updated_twice = vt.update_release_notes_markdown(updated, report, repo="RadSthaal/epub-metamanager", tag="v1.0.0-rc.1")
    assert updated_twice == updated

    # Stale timestamp must NOT overwrite newer block
    older = {**report, "timestamp_utc": "2026-12-26T12:00:00Z"}
    assert vt.update_release_notes_markdown(updated, older, repo="RadSthaal/epub-metamanager", tag="v1.0.0-rc.1") == updated


def test_release_notes_include_dates_and_preserve_prior_completed_status():
    report = {
        "mode": "followup",
        "timestamp_utc": "2026-12-26T20:00:00Z",
        "tag": "v1.0.0-rc.1",
        "summary": {"total": 8, "completed": 1, "clean": 1, "flagged": 0, "pending": 1, "unavailable": 6},
        "artifacts": [
            {
                "platform_arch": "Windows x64", "kind": "archive", "filename": "win.zip",
                "sha256": "1" * 64, "vt_url": "https://vt/1",
                "analysis_status": "completed", "scan_datetime_utc": "2026-12-26 11:03:27 UTC",
                "detecting_engines": 0, "total_reporting_engines": 65, "detections": [],
            },
            {
                "platform_arch": "Windows x64", "kind": "primary_executable", "filename": "app.exe",
                "sha256": "2" * 64, "vt_url": "https://vt/2",
                "analysis_status": "pending", "detecting_engines": 0, "total_reporting_engines": 0, "detections": [],
                "previous_status": "completed", "previous_detecting_engines": 2,
                "previous_total_reporting_engines": 67, "previous_scan_datetime_utc": "2026-12-26 12:03:32 UTC",
            },
            {
                "platform_arch": "Linux x64", "kind": "archive", "filename": "lin.tar.gz",
                "sha256": "3" * 64, "vt_url": "https://vt/3",
                "analysis_status": "unavailable", "detecting_engines": None, "total_reporting_engines": None, "detections": [],
                "previous_status": "completed", "previous_detecting_engines": 0,
                "previous_total_reporting_engines": 63, "previous_scan_datetime_utc": "2026-12-26 11:06:30 UTC",
            },
        ],
    }
    block = vt.render_vt_summary_block(report)
    assert "**0/65** (2026-12-26 11:03 UTC, [VT](https://vt/1))" in block
    assert "**Pending** (prior: 2/67 on 2026-12-26 12:03 UTC, [VT](https://vt/2))" in block
    assert "**Unavailable** (prior: 0/63 on 2026-12-26 11:06 UTC, [VT](https://vt/3))" in block


def test_auth_error_exits_2_without_leaking_key(tmp_path, monkeypatch, capsys):
    rel = _make_fake_release_dir(tmp_path)
    monkeypatch.setenv("VT_API_KEY", DUMMY_KEY)
    with patch.object(vt.VTClient, "get_file_report", side_effect=vt.VTAuthError(vt.redact(f"401 {DUMMY_KEY}", DUMMY_KEY))):
        rc = vt.main(["--release-dir", str(rel), "--output-dir", str(tmp_path / "out"), "--no-upload"])
    assert rc == 2
    out, err = capsys.readouterr()
    assert DUMMY_KEY not in out + err
    assert "[REDACTED_VT_KEY]" in err


def test_update_release_notes_appends_when_missing_security_section(tmp_path):
    report = _sample_report()
    report_path = tmp_path / "vt_report.json"
    notes_in = tmp_path / "notes_in.md"
    notes_out = tmp_path / "notes_out.md"
    report_path.write_text(json.dumps(report), encoding="utf-8")
    notes_in.write_text("## Release Notes\n\nCustom text.\n", encoding="utf-8")

    rc = vt.main([
        "--render-release-notes", str(report_path),
        "--notes-in", str(notes_in),
        "--notes-out", str(notes_out),
        "--repo", "RadSthaal/epub-metamanager",
        "--tag", "v1.0.0-rc.1",
    ])
    assert rc == 0
    out = notes_out.read_text(encoding="utf-8")
    assert "## Release Notes\n\nCustom text." in out
    assert "## Security & Verification" in out
    assert "<!-- vt-verification:start timestamp=2026-12-26T18:00:00Z -->" in out
    assert DUMMY_KEY not in out


def test_build_draft_release_patch_preserves_tag_name_and_prerelease():
    report = _sample_report()
    draft_pre = {
        "id": 123,
        "tag_name": "v1.0.0-rc.1",
        "draft": True,
        "prerelease": True,
        "body": "## What's New\n\nKeep me.\n\n## Security & Verification\n\n### VirusTotal Scan Summary\n\nOld.\n\n### SHA-256 Checksums\n\nKeep sums.\n",
    }
    patch = vt.build_draft_release_patch(draft_pre, report, repo="RadSthaal/epub-metamanager", expected_tag="v1.0.0-rc.1")
    assert patch is not None
    assert patch["tag_name"] == "v1.0.0-rc.1"
    assert patch["draft"] is True
    assert patch["prerelease"] is True
    assert "## What's New\n\nKeep me." in patch["body"]
    assert "### SHA-256 Checksums\n\nKeep sums." in patch["body"]
    assert "Old." not in patch["body"]
    assert "**2/67** — flagged" in patch["body"]

    # Non-prerelease draft preserves prerelease=False
    draft_stable = {**draft_pre, "prerelease": False}
    patch_stable = vt.build_draft_release_patch(draft_stable, report, repo="RadSthaal/epub-metamanager", expected_tag="v1.0.0-rc.1")
    assert patch_stable is not None
    assert patch_stable["tag_name"] == "v1.0.0-rc.1"
    assert patch_stable["draft"] is True
    assert patch_stable["prerelease"] is False

    # Idempotent and stale-timestamp calls return None (no PATCH)
    updated_rel = {**draft_pre, "body": patch["body"]}
    assert vt.build_draft_release_patch(updated_rel, report, repo="RadSthaal/epub-metamanager", expected_tag="v1.0.0-rc.1") is None
    older_report = {**report, "timestamp_utc": "2026-12-26T12:00:00Z"}
    assert vt.build_draft_release_patch(updated_rel, older_report, repo="RadSthaal/epub-metamanager", expected_tag="v1.0.0-rc.1") is None


@pytest.mark.parametrize(
    "bad_release",
    [
        {"tag_name": "v1.0.0-rc.1", "draft": False, "prerelease": True, "body": "## Notes"},
        {"tag_name": "v1.0.0-rc.1", "draft": None, "body": "## Notes"},
        {"tag_name": "v1.0.0-rc.1", "body": "## Notes"},
        {"tag_name": "", "draft": True, "body": "## Notes"},
        {"tag_name": "untagged-34f12ecc30f42d245072", "draft": True, "body": "## Notes"},
        {"tag_name": "v2.0.0", "draft": True, "body": "## Notes"},
    ],
)
def test_build_draft_release_patch_refuses_published_and_mismatched_tag(bad_release):
    with pytest.raises(ValueError):
        vt.build_draft_release_patch(bad_release, _sample_report(), repo="RadSthaal/epub-metamanager", expected_tag="v1.0.0-rc.1")


# ---------------------------------------------------------------------------
# 4. Static security review of the GitHub Actions workflow
# ---------------------------------------------------------------------------

def test_workflow_security_invariants():
    assert WORKFLOW_PATH.is_file()
    text = WORKFLOW_PATH.read_text(encoding="utf-8")

    # Never triggered by untrusted pull requests
    assert "pull_request:" not in text
    assert "pull_request_target:" not in text

    # All GitHub Actions pinned to 40-char commit SHAs
    uses_refs = re.findall(r"uses:\s*([^\s#]+)", text)
    assert uses_refs
    for ref in uses_refs:
        assert re.fullmatch(r"[^@]+@[0-9a-f]{40}", ref), f"Unpinned action ref: {ref}"

    # Split into 3 isolated jobs and verify least privilege & secret isolation
    assert "\n  prepare-assets:\n" in text
    assert "\n  scan:\n" in text
    assert "\n  update-draft-release:\n" in text
    _, after_prep = text.split("\n  prepare-assets:\n", 1)
    prep_job, after_scan = after_prep.split("\n  scan:\n", 1)
    scan_job, update_job = after_scan.split("\n  update-draft-release:\n", 1)

    assert "cancel-in-progress: false" in text

    # Job 1: prepare-assets has attestations: read, tag/attestation verification, NO VT_API_KEY
    assert "attestations: read" in prep_job
    assert "git/ref/tags/" in prep_job
    assert "gh attestation verify" in prep_job
    assert "secrets.VT_API_KEY" not in prep_job
    assert "timeout-minutes: 10" in prep_job

    # Job 2: scan holds VT_API_KEY with zero write permissions
    assert "contents: read" in scan_job
    assert "contents: write" not in scan_job
    assert "secrets.VT_API_KEY" in scan_job
    assert "timeout-minutes: 45" in scan_job

    # Job 3: update-draft-release has contents: write, draft & tag_name guards, NO VT_API_KEY
    assert "secrets.VT_API_KEY" not in update_job
    assert "contents: write" in update_job
    assert "timeout-minutes: 10" in update_job
    assert "build_draft_release_patch" in update_job
    assert 'patch.get("draft") is not True' in update_job
    assert 'patch.get("tag_name") != rel.get("tag_name")' in update_job
    assert "rel.get(\"draft\") is not True" in update_job

    # Never interpolate untrusted inputs/event expressions directly inside run: blocks
    run_blocks = re.findall(r"(?m)^\s*run:\s*\|\n((?:\s{10,}.*\n)+)", text)
    for block in run_blocks:
        assert "${{ inputs." not in block
        assert "${{ github.event." not in block
