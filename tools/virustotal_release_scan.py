#!/usr/bin/env python3
"""Reusable local VirusTotal v3 release-verification tool for EPUB MetaManager.

Scans official GitHub-built release archives (verified against SHA256SUMS.txt)
and their four primary executables via the VirusTotal Free Public API v3:
- Reads API key strictly from VT_API_KEY environment variable or interactive
  getpass prompt; never hardcodes, prints, logs, or writes the key to disk.
- Refuses private files (.epub, .pdf, .enc, settings/credentials).
- Checks existing SHA-256 reports first (GET /api/v3/files/{sha256}) to avoid
  duplicate uploads.
- Automatically uses GET /api/v3/files/upload_url for files > 32 MB (up to 650 MB).
- Enforces Free Public API rate limits (<= 4 requests/min, >= 16s pacing, HTTP 429 backoff).
- Fetches behaviour_summary for any flagged artifact.
- Supports --followup <initial_report.json> to re-check all 8 SHA-256 hashes
  3-4 hours later without re-uploading files, recording any detection changes.

Non-commercial, open-source release verification use only (per VirusTotal Public API ToS).
"""

from __future__ import annotations

import argparse
import datetime
import getpass
import hashlib
import json
import os
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
import uuid
import zipfile
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
VT_BASE = "https://www.virustotal.com/api/v3"
DIRECT_UPLOAD_LIMIT = 31 * 1024 * 1024        # Use /files/upload_url safely before the 32 MB threshold
LARGE_UPLOAD_LIMIT = 650 * 1024 * 1024        # 650 MB
MIN_REQUEST_INTERVAL_S = 16.0                 # <= 4 req/min (Free Public API)

FORBIDDEN_EXTS = {".epub", ".pdf", ".enc", ".bak", ".log"}
FORBIDDEN_NAMES = {"settings.json", "credentials.json", "credentials.enc", "metadata_cache.db"}

ARCHIVE_SPECS = [
    ("Windows x64", "-Windows-x64.zip", "zip", "EPUB MetaManager.exe"),
    ("Linux x64", "-Linux-x64.tar.gz", "tar", "EPUB MetaManager"),
    ("macOS arm64", "-macOS-arm64.zip", "zip", "Contents/MacOS/EPUB MetaManager"),
    ("macOS x64", "-macOS-x64.zip", "zip", "Contents/MacOS/EPUB MetaManager"),
]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def redact(text: str, api_key: str) -> str:
    if api_key and api_key in text:
        return text.replace(api_key, "[REDACTED_VT_KEY]")
    return text


def get_api_key(dry_run: bool) -> str:
    if dry_run:
        return ""
    key = (os.environ.get("VT_API_KEY") or "").strip()
    if not key:
        if not sys.stdin.isatty():
            raise SystemExit("ERROR: VT_API_KEY environment variable is not set and stdin is not interactive.")
        key = getpass.getpass("Enter VirusTotal API key (input hidden): ").strip()
    if not key:
        raise SystemExit("ERROR: Empty VirusTotal API key.")
    return key


def parse_sha256sums(sums_path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in sums_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split(None, 1)
        if len(parts) == 2:
            out[parts[1].strip().lstrip("*")] = parts[0].strip().lower()
    return out


def discover_release_artifacts(release_dir: Path, tmp_bins: Path) -> list[dict[str, Any]]:
    sums_path = release_dir / "SHA256SUMS.txt"
    if not sums_path.is_file():
        raise FileNotFoundError(f"SHA256SUMS.txt not found in {release_dir}")
    expected = parse_sha256sums(sums_path)
    if not expected:
        raise ValueError(f"SHA256SUMS.txt in {release_dir} is empty")

    # Safety check: refuse if directory appears to contain private books/credentials
    for p in release_dir.iterdir():
        if p.is_file() and (p.suffix.lower() in FORBIDDEN_EXTS or p.name.lower() in FORBIDDEN_NAMES):
            raise ValueError(f"Refusing to scan directory containing private/forbidden file: {p.name}")

    items: list[dict[str, Any]] = []
    for plat, suffix, kind, exe_suffix in ARCHIVE_SPECS:
        matches = sorted(p for p in release_dir.iterdir() if p.is_file() and p.name.endswith(suffix))
        if len(matches) != 1:
            raise FileNotFoundError(f"Expected 1 archive ending with {suffix} in {release_dir}, found {len(matches)}")
        arch_path = matches[0]
        arch_sha = sha256_file(arch_path)
        exp_sha = expected.get(arch_path.name)
        if exp_sha != arch_sha:
            raise ValueError(f"SHA-256 mismatch for {arch_path.name}: expected {exp_sha}, got {arch_sha}")

        items.append({
            "label": f"{plat} archive",
            "filename": arch_path.name,
            "platform_arch": plat,
            "kind": "archive",
            "local_path": str(arch_path),
            "sha256": arch_sha,
            "size_bytes": arch_path.stat().st_size,
            "vt_url": f"https://www.virustotal.com/gui/file/{arch_sha}/detection",
        })

        # Extract primary executable into temporary folder
        safe_bin_name = f"{plat.lower().replace(' ', '_')}_{Path(exe_suffix).name.replace(' ', '_')}"
        out_bin = tmp_bins / safe_bin_name
        if kind == "zip":
            with zipfile.ZipFile(arch_path, "r") as z:
                exe_hits = [n for n in z.namelist() if n.endswith(exe_suffix) and not n.endswith("/")]
                if len(exe_hits) != 1:
                    raise ValueError(f"Expected 1 executable matching {exe_suffix} in {arch_path.name}, found {exe_hits}")
                data = z.read(exe_hits[0])
                orig_exe_name = exe_hits[0].split("/")[-1]
        else:
            with tarfile.open(arch_path, "r:gz") as tf:
                exe_hits = [m for m in tf.getmembers() if m.isfile() and m.name.endswith("/" + exe_suffix)]
                if len(exe_hits) != 1:
                    raise ValueError(f"Expected 1 executable matching {exe_suffix} in {arch_path.name}")
                extracted = tf.extractfile(exe_hits[0])
                assert extracted is not None
                data = extracted.read()
                orig_exe_name = exe_hits[0].name.split("/")[-1]

        out_bin.write_bytes(data)
        bin_sha = hashlib.sha256(data).hexdigest()
        items.append({
            "label": f"{plat} primary executable",
            "filename": orig_exe_name,
            "platform_arch": plat,
            "kind": "primary_executable",
            "local_path": str(out_bin),
            "sha256": bin_sha,
            "size_bytes": len(data),
            "vt_url": f"https://www.virustotal.com/gui/file/{bin_sha}/detection",
        })
    return items


class VTClient:
    def __init__(self, api_key: str, min_interval: float = MIN_REQUEST_INTERVAL_S) -> None:
        self._key = api_key
        self._min_interval = min_interval
        self._last_req = 0.0
        self.request_count = 0

    def _pace(self) -> None:
        now = time.monotonic()
        wait = self._min_interval - (now - self._last_req)
        if wait > 0:
            time.sleep(wait)
        self._last_req = time.monotonic()
        self.request_count += 1

    def _request_json(self, url: str, method: str = "GET", data: bytes | None = None, extra_headers: dict[str, str] | None = None, timeout: int = 120) -> tuple[int, dict[str, Any]]:
        for attempt in range(4):
            self._pace()
            headers = {"x-apikey": self._key, "Accept": "application/json", "User-Agent": "EPUB-MetaManager-ReleaseCheck/1.0"}
            if extra_headers:
                headers.update(extra_headers)
            req = urllib.request.Request(url, data=data, method=method, headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    body = resp.read().decode("utf-8", errors="replace")
                    return resp.status, (json.loads(body) if body.strip() else {})
            except urllib.error.HTTPError as e:
                body = e.read().decode("utf-8", errors="replace")
                if e.code == 404:
                    return 404, {}
                if e.code in (429, 503) and attempt < 3:
                    backoff = 30 * (attempt + 1)
                    print(f"    HTTP {e.code} rate/service limit; backing off {backoff}s...", flush=True)
                    time.sleep(backoff)
                    continue
                raise RuntimeError(redact(f"VirusTotal HTTP {e.code}: {body[:300]}", self._key)) from None
            except Exception as exc:
                raise RuntimeError(redact(f"VirusTotal request error: {exc}", self._key)) from None
        raise RuntimeError("VirusTotal request failed after retries")

    def get_file_report(self, sha256: str) -> dict[str, Any] | None:
        code, payload = self._request_json(f"{VT_BASE}/files/{sha256}")
        if code == 404:
            return None
        return payload.get("data", {})

    def get_behaviour_summary(self, sha256: str) -> dict[str, Any] | None:
        code, payload = self._request_json(f"{VT_BASE}/files/{sha256}/behaviour_summary")
        if code == 404:
            return None
        return payload.get("data", {})

    def upload_file(self, path: Path, upload_filename: str) -> str:
        size = path.stat().st_size
        if size > LARGE_UPLOAD_LIMIT:
            raise ValueError(f"File {path.name} ({size} B) exceeds VirusTotal 650 MB limit")

        if size <= DIRECT_UPLOAD_LIMIT:
            upload_url = f"{VT_BASE}/files"
        else:
            _, url_payload = self._request_json(f"{VT_BASE}/files/upload_url")
            upload_url = str(url_payload.get("data") or "")
            if not upload_url.startswith("https://"):
                raise RuntimeError("Failed to obtain valid VirusTotal large-file upload_url")

        boundary = f"----VTBoundary{uuid.uuid4().hex}"
        head = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{upload_filename}"\r\n'
            f"Content-Type: application/octet-stream\r\n\r\n"
        ).encode("utf-8")
        tail = f"\r\n--{boundary}--\r\n".encode("utf-8")
        body = head + path.read_bytes() + tail

        _, resp = self._request_json(
            upload_url,
            method="POST",
            data=body,
            extra_headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            timeout=300,
        )
        analysis_id = str((resp.get("data") or {}).get("id") or "")
        if not analysis_id:
            raise RuntimeError("VirusTotal upload did not return an analysis ID")
        return analysis_id

    def wait_analysis(self, analysis_id: str, max_wait_s: int = 240) -> str:
        deadline = time.monotonic() + max_wait_s
        status = "queued"
        while time.monotonic() < deadline:
            _, payload = self._request_json(f"{VT_BASE}/analyses/{analysis_id}")
            status = str(((payload.get("data") or {}).get("attributes") or {}).get("status") or "unknown")
            if status == "completed":
                return status
            print(f"    analysis status={status}; waiting...", flush=True)
        return status


def extract_report_fields(file_data: dict[str, Any] | None) -> dict[str, Any]:
    if not file_data:
        return {
            "analysis_status": "not_found",
            "scan_datetime_utc": "",
            "detecting_engines": None,
            "total_reporting_engines": None,
            "detections": [],
        }
    attrs = file_data.get("attributes") or {}
    stats = attrs.get("last_analysis_stats") or {}
    results = attrs.get("last_analysis_results") or {}

    malicious = int(stats.get("malicious", 0) or 0)
    suspicious = int(stats.get("suspicious", 0) or 0)
    undetected = int(stats.get("undetected", 0) or 0)
    harmless = int(stats.get("harmless", 0) or 0)
    total_reporting = malicious + suspicious + undetected + harmless

    detections = []
    for engine, info in sorted(results.items()):
        cat = str((info or {}).get("category") or "")
        if cat in ("malicious", "suspicious"):
            detections.append({
                "engine": engine,
                "category": cat,
                "label": str((info or {}).get("result") or cat),
            })

    ts = attrs.get("last_analysis_date")
    ts_str = (
        datetime.datetime.fromtimestamp(int(ts), tz=datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        if ts
        else ""
    )
    return {
        "analysis_status": "completed" if total_reporting > 0 else "queued",
        "scan_datetime_utc": ts_str,
        "detecting_engines": malicious + suspicious,
        "malicious": malicious,
        "suspicious": suspicious,
        "total_reporting_engines": total_reporting,
        "detections": detections,
    }


def summarize_behaviour(beh: dict[str, Any] | None) -> dict[str, Any] | None:
    if not beh:
        return None
    return {
        "verdicts": beh.get("verdicts") or [],
        "ip_traffic_count": len(beh.get("ip_traffic") or []),
        "dns_lookups_count": len(beh.get("dns_lookups") or []),
        "http_conversations_count": len(beh.get("http_conversations") or []),
        "processes_created_count": len(beh.get("processes_created") or []),
        "files_written_count": len(beh.get("files_written") or []),
        "files_dropped_count": len(beh.get("files_dropped") or []),
        "registry_keys_set_count": len(beh.get("registry_keys_set") or []),
        "registry_keys_opened_count": len(beh.get("registry_keys_opened") or []),
    }


def write_markdown_report(out_md: Path, payload: dict[str, Any]) -> None:
    lines = [
        f"# VirusTotal Release Verification Report (`{payload['mode']}`)",
        "",
        f"- **Timestamp (UTC):** `{payload['timestamp_utc']}`",
        f"- **API requests used:** `{payload['api_requests_used']}`",
        "",
        "| # | Artifact | Platform / Arch | Size (bytes) | SHA-256 | Detections | Status | Analysis Date (UTC) | Report |",
        "|---|---|---|---:|---|---|---|---|---|",
    ]
    for idx, a in enumerate(payload["artifacts"], 1):
        det = f"{a['detecting_engines']}/{a['total_reporting_engines']}" if a.get("total_reporting_engines") else "pending"
        labels = ", ".join(f"{d['engine']}: {d['label']}" for d in a.get("detections") or [])
        det_cell = f"{det} ({labels})" if labels else det
        lines.append(
            f"| {idx} | `{a['filename']}` | {a['platform_arch']} | {a['size_bytes']:,} | "
            f"`{a['sha256']}` | {det_cell} | {a.get('analysis_status')} | {a.get('scan_datetime_utc') or '-'} | "
            f"[VT]({a['vt_url']}) |"
        )
    if payload.get("followup_changes"):
        lines += ["", "## Changes Since Initial Scan", ""]
        for ch in payload["followup_changes"]:
            lines.append(f"- {ch}")
    out_md.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="VirusTotal v3 release artifact scanner (Free Public API compliant)")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--release-dir", type=Path, help="Directory containing official release archives and SHA256SUMS.txt")
    mode.add_argument("--followup", type=Path, help="Previous vt_report.json to re-check without re-uploading")
    parser.add_argument("--output-dir", type=Path, default=None, help="Output directory (default: .vt_reports/<timestamp>)")
    parser.add_argument("--dry-run", action="store_true", help="Verify local artifacts and upload plan without calling VirusTotal")
    parser.add_argument("--wait-seconds", type=int, default=180, help="Max seconds to wait per uploaded file analysis")
    args = parser.parse_args(argv)

    ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d_%H%M%SZ")
    out_dir = args.output_dir or (REPO_ROOT / ".vt_reports" / ts)
    out_dir.mkdir(parents=True, exist_ok=True)

    api_key = get_api_key(args.dry_run)

    if args.followup:
        prev = json.loads(args.followup.read_text(encoding="utf-8"))
        prev_items = prev.get("artifacts") or []
        if args.dry_run:
            print(f"[DRY-RUN] Would re-query {len(prev_items)} SHA-256 hashes from {args.followup} (0 uploads)")
            return 0
        client = VTClient(api_key)
        updated = []
        changes = []
        for idx, item in enumerate(prev_items, 1):
            print(f"[{idx}/{len(prev_items)}] Re-checking {item['platform_arch']} {item['filename']} ({item['sha256'][:12]}...)...", flush=True)
            fdata = client.get_file_report(item["sha256"])
            parsed = extract_report_fields(fdata)
            new_item = {**item, **parsed}
            if parsed.get("detecting_engines"):
                new_item["behaviour_summary"] = summarize_behaviour(client.get_behaviour_summary(item["sha256"]))
            old_det = item.get("detecting_engines")
            new_det = parsed.get("detecting_engines")
            if old_det != new_det or item.get("detections") != parsed.get("detections"):
                changes.append(
                    f"{item['platform_arch']} `{item['filename']}`: {old_det}/{item.get('total_reporting_engines')} -> {new_det}/{parsed.get('total_reporting_engines')}"
                )
            updated.append(new_item)
        report = {
            "mode": "followup",
            "timestamp_utc": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "previous_report": str(args.followup),
            "api_requests_used": client.request_count,
            "artifacts": updated,
            "followup_changes": changes,
        }
        (out_dir / "vt_followup_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        write_markdown_report(out_dir / "vt_followup_report.md", report)
        print(f"Follow-up complete ({client.request_count} API calls). Changes: {len(changes)}. Reports in {out_dir}")
        return 0

    # Initial scan mode
    with tempfile.TemporaryDirectory(prefix="vt_bins_") as tmp_dir:
        artifacts = discover_release_artifacts(args.release_dir.expanduser().resolve(), Path(tmp_dir))
        if args.dry_run:
            print(f"[DRY-RUN] Verified {len(artifacts)} official artifacts against SHA256SUMS.txt:")
            for i, a in enumerate(artifacts, 1):
                ep = "POST /files (<=32MB)" if a["size_bytes"] <= DIRECT_UPLOAD_LIMIT else "GET /files/upload_url (>32MB)"
                print(f"  {i}. [{a['platform_arch']}] {a['filename']} ({a['size_bytes']:,} B) -> {ep} | sha256={a['sha256']}")
            return 0

        client = VTClient(api_key)
        results = []
        for idx, item in enumerate(artifacts, 1):
            print(f"[{idx}/{len(artifacts)}] Checking {item['platform_arch']} {item['filename']} ({item['sha256'][:12]}...)...", flush=True)
            fdata = client.get_file_report(item["sha256"])
            if fdata is None:
                print(f"    Not in VirusTotal yet; uploading ({item['size_bytes']:,} bytes)...", flush=True)
                aid = client.upload_file(Path(item["local_path"]), item["filename"])
                print(f"    Uploaded (analysis_id={aid[:16]}...); waiting for completion...", flush=True)
                client.wait_analysis(aid, max_wait_s=args.wait_seconds)
                fdata = client.get_file_report(item["sha256"])
            else:
                print("    Existing VirusTotal report found (no duplicate upload).", flush=True)

            parsed = extract_report_fields(fdata)
            rec = {k: v for k, v in item.items() if k != "local_path"}
            rec.update(parsed)
            if parsed.get("detecting_engines"):
                rec["behaviour_summary"] = summarize_behaviour(client.get_behaviour_summary(item["sha256"]))
            results.append(rec)
            print(
                f"    Result: {rec.get('detecting_engines')}/{rec.get('total_reporting_engines')} "
                f"({rec.get('analysis_status')})",
                flush=True,
            )

        report = {
            "mode": "initial",
            "timestamp_utc": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "api_requests_used": client.request_count,
            "artifacts": results,
        }
        (out_dir / "vt_initial_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        write_markdown_report(out_dir / "vt_initial_report.md", report)
        print(f"Scan complete ({client.request_count} API calls). Reports written to: {out_dir}")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
