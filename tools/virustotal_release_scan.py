#!/usr/bin/env python3
"""Reusable local & CI VirusTotal v3 release-verification tool for EPUB MetaManager.

Scans official GitHub-built release archives (verified against SHA256SUMS.txt)
and their four primary executables via the VirusTotal Free Public API v3:
- Credential resolution order (never accepts an API key via CLI arguments,
  never prints, logs, or persists the key to disk/reports):
    1. VT_API_KEY environment variable (GitHub Actions secret or temporary override)
    2. Windows Credential Manager (preferred persistent local storage on Windows)
    3. Hidden interactive getpass prompt (TTY fallback)
- Owner-operated local credential management commands (Windows):
    --setup-credential   Store or replace the API key (hidden double prompt)
    --delete-credential  Remove the stored API key
    --credential-status  Report boolean availability only (never reads secret text)
- Refuses private files (.epub, .pdf, .fb2, comic archives, .enc, settings/credentials).
- Checks existing SHA-256 reports first (GET /api/v3/files/{sha256}) to avoid
  duplicate uploads, and distinguishes completed analyses from incomplete/queued
  records (total_reporting_engines == 0).
- Optionally requests reanalysis (POST /api/v3/files/{sha256}/analyse) for
  incomplete records without re-uploading binaries.
- Automatically uses GET /api/v3/files/upload_url for files > 31 MB (up to 650 MB).
- Enforces Free Public API rate limits (<= 4 requests/min, >= 16s pacing, HTTP 429 backoff).
- Handles auth failures, quota exhaustion, and transient errors gracefully while
  still producing machine-readable JSON and human-readable Markdown reports.
- Preserves historical scan results across runs.
- Updates only the VirusTotal summary block inside draft GitHub release notes.

Non-commercial, open-source release verification use only (per VirusTotal Public API ToS).
"""

from __future__ import annotations

import argparse
import ctypes
import datetime
import getpass
import hashlib
import json
import os
import re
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

# Windows Credential Manager constants (generic per-user credential stored locally)
WINDOWS_CREDENTIAL_TARGET = "EPUB-MetaManager:VirusTotal-API-Key"
WINDOWS_CREDENTIAL_USER = "virustotal-api"
WINDOWS_CREDENTIAL_COMMENT = "EPUB MetaManager release verification VirusTotal v3 API key"
CRED_TYPE_GENERIC = 1
CRED_PERSIST_LOCAL_MACHINE = 2
CRED_MAX_CREDENTIAL_BLOB_SIZE = 2560
ERROR_NOT_FOUND = 1168

VT_MARKER_START = "<!-- vt-verification:start -->"
VT_MARKER_END = "<!-- vt-verification:end -->"

FORBIDDEN_EXTS = {
    ".epub", ".pdf", ".fb2", ".cbz", ".cbt", ".cb7", ".cbr",
    ".enc", ".bak", ".log", ".env", ".pem", ".key",
}
FORBIDDEN_NAMES = {
    "settings.json", "credentials.json", "credentials.enc",
    "metadata_cache.db", "genres.json", ".env",
}

ARCHIVE_SPECS = [
    ("Windows x64", "-Windows-x64.zip", "zip", "EPUB MetaManager.exe"),
    ("Linux x64", "-Linux-x64.tar.gz", "tar", "EPUB MetaManager"),
    ("macOS arm64", "-macOS-arm64.zip", "zip", "Contents/MacOS/EPUB MetaManager"),
    ("macOS x64", "-macOS-x64.zip", "zip", "Contents/MacOS/EPUB MetaManager"),
]

SBOM_BY_PLATFORM = {
    "Windows x64": "sbom-Windows-x64.cdx.json",
    "Linux x64": "sbom-Linux-x64.cdx.json",
    "macOS arm64": "sbom-macOS-arm64.cdx.json",
    "macOS x64": "sbom-macOS-x64.cdx.json",
}

_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_MARKER_START_RE = re.compile(r"<!--\s*vt-verification:start(?:\s+timestamp=([0-9T:Z+\-]+))?\s*-->")


class VTAuthError(RuntimeError):
    """Authentication or authorization error (HTTP 401/403)."""


class VTQuotaError(RuntimeError):
    """VirusTotal API quota or persistent rate limit reached."""


class VTTransientError(RuntimeError):
    """Transient HTTP 5xx, network, or malformed-response error."""


# ---------------------------------------------------------------------------
# Windows Credential Manager backend (ctypes -> advapi32.dll, stdlib only)
# ---------------------------------------------------------------------------

_ADVAPI32_CACHE: Any = None


def _get_advapi32() -> Any:
    """Lazily bind Win32 Credential Manager APIs with explicit ctypes signatures."""
    global _ADVAPI32_CACHE
    if sys.platform != "win32":
        raise RuntimeError("Windows Credential Manager is only available on Windows.")
    if _ADVAPI32_CACHE is not None:
        return _ADVAPI32_CACHE

    from ctypes import wintypes

    class _FILETIME(ctypes.Structure):
        _fields_ = [
            ("dwLowDateTime", wintypes.DWORD),
            ("dwHighDateTime", wintypes.DWORD),
        ]

    class _CREDENTIALW(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD),
            ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR),
            ("Comment", wintypes.LPWSTR),
            ("LastWritten", _FILETIME),
            ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
            ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        ]

    dll = ctypes.WinDLL("advapi32", use_last_error=True)
    dll.CredWriteW.argtypes = [ctypes.POINTER(_CREDENTIALW), wintypes.DWORD]
    dll.CredWriteW.restype = wintypes.BOOL
    dll.CredReadW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.POINTER(_CREDENTIALW)),
    ]
    dll.CredReadW.restype = wintypes.BOOL
    dll.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    dll.CredDeleteW.restype = wintypes.BOOL
    dll.CredFree.argtypes = [ctypes.c_void_p]
    dll.CredFree.restype = None

    _ADVAPI32_CACHE = (dll, _CREDENTIALW)
    return _ADVAPI32_CACHE


def is_windows_credential_manager_available() -> bool:
    if sys.platform != "win32":
        return False
    try:
        _get_advapi32()
        return True
    except OSError:
        return False


def validate_api_key(key: str) -> str:
    """Validate API key syntax without ever including key contents in error text."""
    cleaned = key.strip()
    if not cleaned:
        raise ValueError("VirusTotal API key must not be empty.")
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise ValueError("VirusTotal API key must not contain whitespace or control characters.")
    if len(cleaned.encode("utf-16-le")) > CRED_MAX_CREDENTIAL_BLOB_SIZE:
        raise ValueError("VirusTotal API key exceeds Windows Credential Manager size limit.")
    return cleaned


def _decode_credential_blob(raw: bytes) -> str:
    if not raw:
        return ""
    if b"\x00" not in raw and all(0x20 <= b <= 0x7E for b in raw):
        return raw.decode("utf-8").strip()
    try:
        return raw.decode("utf-16-le").strip()
    except UnicodeDecodeError:
        return raw.decode("utf-8", errors="strict").strip()


def store_windows_credential(api_key: str, *, target_name: str = WINDOWS_CREDENTIAL_TARGET) -> None:
    """Create or atomically replace a generic credential in Windows Credential Manager."""
    cleaned = validate_api_key(api_key)
    dll, cred_struct = _get_advapi32()
    encoded = cleaned.encode("utf-16-le")
    buf_type = ctypes.c_ubyte * len(encoded)
    buf = buf_type.from_buffer_copy(encoded)
    try:
        cred = cred_struct()
        cred.Flags = 0
        cred.Type = CRED_TYPE_GENERIC
        cred.TargetName = target_name
        cred.Comment = WINDOWS_CREDENTIAL_COMMENT
        cred.CredentialBlobSize = len(encoded)
        cred.CredentialBlob = ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte))
        cred.Persist = CRED_PERSIST_LOCAL_MACHINE
        cred.AttributeCount = 0
        cred.Attributes = None
        cred.TargetAlias = None
        cred.UserName = WINDOWS_CREDENTIAL_USER
        ok = dll.CredWriteW(ctypes.byref(cred), 0)
        if not ok:
            err = ctypes.get_last_error()
            raise RuntimeError(f"Failed to store credential in Windows Credential Manager (Win32 error {err}).")
    finally:
        ctypes.memset(buf, 0, len(encoded))


def load_windows_credential(*, target_name: str = WINDOWS_CREDENTIAL_TARGET) -> str | None:
    """Load a generic credential from Windows Credential Manager, or None if absent."""
    dll, cred_struct = _get_advapi32()
    ptr = ctypes.POINTER(cred_struct)()
    ok = dll.CredReadW(target_name, CRED_TYPE_GENERIC, 0, ctypes.byref(ptr))
    if not ok:
        err = ctypes.get_last_error()
        if err == ERROR_NOT_FOUND:
            return None
        raise RuntimeError(f"Failed to read credential from Windows Credential Manager (Win32 error {err}).")
    try:
        cred = ptr.contents
        size = int(cred.CredentialBlobSize or 0)
        if size <= 0 or not cred.CredentialBlob:
            return None
        raw = ctypes.string_at(cred.CredentialBlob, size)
        try:
            decoded = _decode_credential_blob(raw)
        except UnicodeDecodeError as exc:
            raise RuntimeError("Stored credential could not be decoded safely.") from exc
        return decoded or None
    finally:
        dll.CredFree(ptr)


def has_windows_credential(*, target_name: str = WINDOWS_CREDENTIAL_TARGET) -> bool:
    """Check whether a generic credential exists without copying or decoding secret bytes."""
    dll, cred_struct = _get_advapi32()
    ptr = ctypes.POINTER(cred_struct)()
    ok = dll.CredReadW(target_name, CRED_TYPE_GENERIC, 0, ctypes.byref(ptr))
    if not ok:
        err = ctypes.get_last_error()
        if err == ERROR_NOT_FOUND:
            return False
        raise RuntimeError(f"Failed to query Windows Credential Manager (Win32 error {err}).")
    dll.CredFree(ptr)
    return True


def delete_windows_credential(*, target_name: str = WINDOWS_CREDENTIAL_TARGET) -> bool:
    """Delete a generic credential from Windows Credential Manager. Returns False if absent."""
    dll, _ = _get_advapi32()
    ok = dll.CredDeleteW(target_name, CRED_TYPE_GENERIC, 0)
    if not ok:
        err = ctypes.get_last_error()
        if err == ERROR_NOT_FOUND:
            return False
        raise RuntimeError(f"Failed to delete credential from Windows Credential Manager (Win32 error {err}).")
    return True


# ---------------------------------------------------------------------------
# General helpers & credential resolution
# ---------------------------------------------------------------------------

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


def get_api_key(dry_run: bool, *, target_name: str = WINDOWS_CREDENTIAL_TARGET) -> str:
    """Resolve VirusTotal API key without accepting CLI arguments or echoing secrets.

    Precedence:
      1. VT_API_KEY environment variable (CI / temporary override)
      2. Windows Credential Manager (preferred persistent local storage on Windows)
      3. Hidden interactive getpass prompt (TTY fallback)
    """
    if dry_run:
        return ""
    env_raw = os.environ.get("VT_API_KEY")
    if env_raw is not None and env_raw.strip():
        try:
            return validate_api_key(env_raw)
        except ValueError as exc:
            raise SystemExit(f"ERROR: Invalid VT_API_KEY environment variable: {exc}") from None

    if is_windows_credential_manager_available():
        try:
            stored = load_windows_credential(target_name=target_name)
        except RuntimeError as exc:
            raise SystemExit(f"ERROR: {exc}") from None
        if stored:
            try:
                return validate_api_key(stored)
            except ValueError as exc:
                raise SystemExit(f"ERROR: Invalid stored VirusTotal API key: {exc}") from None

    if not sys.stdin.isatty():
        raise SystemExit(
            "ERROR: VirusTotal API key unavailable (set VT_API_KEY, store it via "
            "--setup-credential on Windows, or run interactively)."
        )
    prompted = getpass.getpass("Enter VirusTotal API key (input hidden): ")
    try:
        return validate_api_key(prompted)
    except ValueError as exc:
        raise SystemExit(f"ERROR: {exc}") from None


def _cmd_setup_credential(*, target_name: str = WINDOWS_CREDENTIAL_TARGET) -> int:
    if not is_windows_credential_manager_available():
        print("ERROR: --setup-credential requires Windows Credential Manager on Windows.", file=sys.stderr)
        return 1
    if not sys.stdin.isatty():
        print(
            "ERROR: --setup-credential requires an interactive terminal (TTY) so the API key "
            "is never passed via command-line arguments or piped stdin.",
            file=sys.stderr,
        )
        return 1
    first = getpass.getpass("Enter VirusTotal API key (input hidden): ")
    second = getpass.getpass("Confirm VirusTotal API key (input hidden): ")
    if first != second:
        print("ERROR: API key confirmation did not match. Credential was not modified.", file=sys.stderr)
        return 1
    try:
        validated = validate_api_key(first)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    try:
        store_windows_credential(validated, target_name=target_name)
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    print(f"Stored VirusTotal API key in Windows Credential Manager (target: {target_name}).")
    return 0


def _cmd_delete_credential(*, target_name: str = WINDOWS_CREDENTIAL_TARGET) -> int:
    if not is_windows_credential_manager_available():
        print("ERROR: --delete-credential requires Windows Credential Manager on Windows.", file=sys.stderr)
        return 1
    try:
        deleted = delete_windows_credential(target_name=target_name)
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    if deleted:
        print(f"Deleted VirusTotal API key from Windows Credential Manager (target: {target_name}).")
    else:
        print(f"No stored VirusTotal API key found in Windows Credential Manager (target: {target_name}).")
    return 0


def _cmd_credential_status(*, target_name: str = WINDOWS_CREDENTIAL_TARGET) -> int:
    env_set = bool((os.environ.get("VT_API_KEY") or "").strip())
    if is_windows_credential_manager_available():
        try:
            win_status = "stored" if has_windows_credential(target_name=target_name) else "not stored"
        except RuntimeError:
            win_status = "error"
    else:
        win_status = "unavailable"
    tty_status = "available" if sys.stdin.isatty() else "unavailable"
    print(f"VT_API_KEY environment variable: {'set' if env_set else 'not set'}")
    print(f"Windows Credential Manager ({target_name}): {win_status}")
    print(f"Interactive fallback (TTY): {tty_status}")
    return 0


# ---------------------------------------------------------------------------
# Artifact discovery & safety validation
# ---------------------------------------------------------------------------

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


def _validate_archive_member_name(name: str) -> None:
    if name.startswith("/") or name.startswith("\\"):
        raise ValueError(f"Unsafe absolute archive member path: {name!r}")
    normalized = name.replace("\\", "/")
    parts = normalized.split("/")
    if ".." in parts:
        raise ValueError(f"Unsafe path traversal in archive member: {name!r}")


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
                _validate_archive_member_name(exe_hits[0])
                data = z.read(exe_hits[0])
                orig_exe_name = exe_hits[0].replace("\\", "/").split("/")[-1]
        else:
            with tarfile.open(arch_path, "r:gz") as tf:
                exe_hits = [m for m in tf.getmembers() if m.isfile() and m.name.endswith("/" + exe_suffix)]
                if len(exe_hits) != 1:
                    raise ValueError(f"Expected 1 executable matching {exe_suffix} in {arch_path.name}")
                _validate_archive_member_name(exe_hits[0].name)
                extracted = tf.extractfile(exe_hits[0])
                assert extracted is not None
                data = extracted.read()
                orig_exe_name = exe_hits[0].name.replace("\\", "/").split("/")[-1]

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


# ---------------------------------------------------------------------------
# VirusTotal v3 HTTP client
# ---------------------------------------------------------------------------

class VTClient:
    def __init__(self, api_key: str, min_interval: float = MIN_REQUEST_INTERVAL_S) -> None:
        self._key = api_key
        self._min_interval = min_interval
        self._last_req = 0.0
        self.request_count = 0

    def __repr__(self) -> str:
        return f"VTClient(request_count={self.request_count})"

    def _pace(self) -> None:
        now = time.monotonic()
        wait = self._min_interval - (now - self._last_req)
        if wait > 0:
            time.sleep(wait)
        self._last_req = time.monotonic()
        self.request_count += 1

    def _request_json(
        self,
        url: str,
        method: str = "GET",
        data: bytes | None = None,
        extra_headers: dict[str, str] | None = None,
        timeout: int = 120,
    ) -> tuple[int, dict[str, Any]]:
        for attempt in range(4):
            self._pace()
            headers = {
                "x-apikey": self._key,
                "Accept": "application/json",
                "User-Agent": "EPUB-MetaManager-ReleaseCheck/1.0",
            }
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
                if e.code in (401, 403):
                    raise VTAuthError(
                        redact(f"VirusTotal authentication/authorization failed (HTTP {e.code}): {body[:300]}", self._key)
                    ) from None
                if e.code == 429:
                    if "QuotaExceededError" in body or attempt >= 3:
                        raise VTQuotaError(
                            redact(f"VirusTotal API quota or rate limit exceeded (HTTP 429): {body[:300]}", self._key)
                        ) from None
                    backoff = 30 * (attempt + 1)
                    print(f"    HTTP 429 rate limit; backing off {backoff}s...", flush=True)
                    time.sleep(backoff)
                    continue
                if e.code >= 500 and attempt < 3:
                    backoff = 30 * (attempt + 1)
                    print(f"    HTTP {e.code} service error; backing off {backoff}s...", flush=True)
                    time.sleep(backoff)
                    continue
                raise VTTransientError(redact(f"VirusTotal HTTP {e.code}: {body[:300]}", self._key)) from None
            except Exception as exc:
                if attempt < 3 and isinstance(exc, (TimeoutError, urllib.error.URLError, OSError)):
                    backoff = 15 * (attempt + 1)
                    print(f"    Transient network error; retrying in {backoff}s...", flush=True)
                    time.sleep(backoff)
                    continue
                raise VTTransientError(redact(f"VirusTotal request error: {exc}", self._key)) from None
        raise VTTransientError("VirusTotal request failed after retries")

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

    def request_reanalysis(self, sha256: str) -> str:
        _, payload = self._request_json(f"{VT_BASE}/files/{sha256}/analyse", method="POST", data=b"")
        analysis_id = str((payload.get("data") or {}).get("id") or "")
        if not analysis_id:
            raise VTTransientError("VirusTotal reanalysis request did not return an analysis ID")
        return analysis_id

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
                raise VTTransientError("Failed to obtain valid VirusTotal large-file upload_url")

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
            raise VTTransientError("VirusTotal upload did not return an analysis ID")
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


# ---------------------------------------------------------------------------
# Report parsing, aggregation, history & rendering
# ---------------------------------------------------------------------------

def extract_report_fields(file_data: dict[str, Any] | None) -> dict[str, Any]:
    if not file_data:
        return {
            "analysis_status": "not_found",
            "classification": "unavailable",
            "scan_datetime_utc": "",
            "detecting_engines": None,
            "malicious": None,
            "suspicious": None,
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
    if total_reporting > 0:
        status = "completed"
        classification = "flagged_unconfirmed" if (malicious + suspicious) > 0 else "clean"
    else:
        status = "pending"
        classification = "pending"
    return {
        "analysis_status": status,
        "classification": classification,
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


def compute_summary(artifacts: list[dict[str, Any]]) -> dict[str, int]:
    completed = 0
    clean = 0
    flagged = 0
    pending = 0
    unavailable = 0
    for a in artifacts:
        st = a.get("analysis_status")
        total = a.get("total_reporting_engines") or 0
        det = a.get("detecting_engines") or 0
        if st == "completed" or (st not in ("pending", "unavailable", "not_found") and total > 0):
            completed += 1
            if det > 0:
                flagged += 1
            else:
                clean += 1
        elif st in ("pending", "queued"):
            pending += 1
        else:
            unavailable += 1
    return {
        "total": len(artifacts),
        "completed": completed,
        "clean": clean,
        "flagged": flagged,
        "pending": pending,
        "unavailable": unavailable,
    }


def _status_label_for_artifact(a: dict[str, Any]) -> str:
    st = a.get("analysis_status")
    total = a.get("total_reporting_engines")
    det = a.get("detecting_engines")
    if st == "completed" and total:
        return f"{det}/{total}"
    if st in ("pending", "queued"):
        return "pending"
    return "unavailable"


def _compute_changes(prev_artifacts: list[dict[str, Any]], new_artifacts: list[dict[str, Any]]) -> list[str]:
    prev_by_sha = {str(a.get("sha256") or ""): a for a in prev_artifacts if a.get("sha256")}
    changes: list[str] = []
    for a in new_artifacts:
        prev = prev_by_sha.get(str(a.get("sha256") or ""))
        if not prev:
            continue
        old_st = prev.get("analysis_status")
        new_st = a.get("analysis_status")
        old_det = prev.get("detecting_engines")
        new_det = a.get("detecting_engines")
        if old_st != new_st or old_det != new_det or prev.get("detections") != a.get("detections"):
            changes.append(
                f"{a['platform_arch']} `{a['filename']}`: "
                f"{_status_label_for_artifact(prev)} ({old_st}) -> "
                f"{_status_label_for_artifact(a)} ({new_st})"
            )
    return changes


def _build_history_entry(report: dict[str, Any]) -> dict[str, Any]:
    return {
        "timestamp_utc": report["timestamp_utc"],
        "mode": report["mode"],
        "tag": report.get("tag") or "",
        "summary": report["summary"],
        "api_requests_used": report["api_requests_used"],
        "artifacts_snapshot": [
            {
                "platform_arch": a.get("platform_arch"),
                "kind": a.get("kind"),
                "filename": a.get("filename"),
                "sha256": a.get("sha256"),
                "analysis_status": a.get("analysis_status"),
                "detecting_engines": a.get("detecting_engines"),
                "total_reporting_engines": a.get("total_reporting_engines"),
            }
            for a in report["artifacts"]
        ],
    }


def write_markdown_report(out_md: Path, payload: dict[str, Any]) -> None:
    summary = payload.get("summary") or compute_summary(payload.get("artifacts") or [])
    lines = [
        f"# VirusTotal Release Verification Report (`{payload['mode']}`)",
        "",
        f"- **Timestamp (UTC):** `{payload['timestamp_utc']}`",
    ]
    if payload.get("tag"):
        lines.append(f"- **Release tag:** `{payload['tag']}`")
    if payload.get("commit"):
        lines.append(f"- **Commit:** `{payload['commit']}`")
    lines += [
        f"- **API requests used:** `{payload['api_requests_used']}`",
        (
            f"- **Summary:** `{summary['completed']}/{summary['total']}` completed "
            f"(`{summary['clean']}` clean, `{summary['flagged']}` flagged — unconfirmed), "
            f"`{summary['pending']}` pending, `{summary['unavailable']}` unavailable"
        ),
        "",
        "| # | Artifact | Platform / Arch | Size (bytes) | SHA-256 | Detections | Status | Analysis Date (UTC) | Report |",
        "|---|---|---|---:|---|---|---|---|---|",
    ]
    for idx, a in enumerate(payload["artifacts"], 1):
        st = a.get("analysis_status")
        if st == "completed" and a.get("total_reporting_engines"):
            det = f"{a['detecting_engines']}/{a['total_reporting_engines']}"
            labels = ", ".join(f"{d['engine']}: {d['label']}" for d in a.get("detections") or [])
            det_cell = f"{det} ({labels})" if labels else det
        elif st in ("pending", "queued"):
            det_cell = "pending"
        else:
            det_cell = "unavailable"
        lines.append(
            f"| {idx} | `{a['filename']}` | {a['platform_arch']} | {a['size_bytes']:,} | "
            f"`{a['sha256']}` | {det_cell} | {st} | {a.get('scan_datetime_utc') or '-'} | "
            f"[VT]({a['vt_url']}) |"
        )
    changes = payload.get("changes_since_previous") or payload.get("followup_changes") or []
    if changes:
        lines += ["", "## Changes Since Previous Scan", ""]
        for ch in changes:
            lines.append(f"- {ch}")
    flagged_items = [a for a in payload.get("artifacts") or [] if a.get("analysis_status") == "completed" and (a.get("detecting_engines") or 0) > 0]
    if flagged_items:
        lines += [
            "",
            "## Flagged Artifacts (Manual Review Required)",
            "",
            "Automated scans never classify detections as confirmed false positives.",
            "",
        ]
        for a in flagged_items:
            labels = "; ".join(f"`{d['engine']}: {d['label']}`" for d in a.get("detections") or [])
            lines.append(f"- **{a['platform_arch']} `{a['filename']}`** (`{a['detecting_engines']}/{a['total_reporting_engines']}`): {labels}")
    errors = [a for a in payload.get("artifacts") or [] if a.get("error")]
    if errors:
        lines += ["", "## Unavailable / Error Notes", ""]
        for a in errors:
            lines.append(f"- **{a['platform_arch']} `{a['filename']}`**: {a['error']}")
    lines += [
        "",
        "> VirusTotal results are time-dependent third-party snapshots. Zero detections does not guarantee absolute security.",
    ]
    out_md.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _short_utc_label(scan_dt: str) -> str:
    m = re.match(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2})(?::\d{2})? UTC$", str(scan_dt or "").strip())
    if m:
        return f"{m.group(1)} UTC"
    return str(scan_dt or "").strip()


def _parse_iso_utc(raw_ts: str | None) -> datetime.datetime | None:
    if not raw_ts:
        return None
    s = str(raw_ts).strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt.astimezone(datetime.timezone.utc)


def _format_cell_md(a: dict[str, Any] | None) -> str:
    if not a:
        return "**Unavailable**"
    st = a.get("analysis_status")
    url = a.get("vt_url") or (
        f"https://www.virustotal.com/gui/file/{a['sha256']}/detection" if a.get("sha256") else ""
    )
    vt_link = f"[VT]({url})" if url else ""
    if st == "completed" and a.get("total_reporting_engines"):
        det = a.get("detecting_engines") or 0
        tot = a.get("total_reporting_engines")
        dt_lbl = _short_utc_label(str(a.get("scan_datetime_utc") or ""))
        details = ", ".join(part for part in (dt_lbl, vt_link) if part)
        suffix = f" ({details})" if details else ""
        if det > 0:
            return f"**{det}/{tot}** — flagged{suffix}"
        return f"**{det}/{tot}**{suffix}"

    prior_note = ""
    if a.get("previous_status") == "completed" and a.get("previous_total_reporting_engines"):
        p_det = a.get("previous_detecting_engines")
        p_tot = a.get("previous_total_reporting_engines")
        p_dt = _short_utc_label(str(a.get("previous_scan_datetime_utc") or ""))
        prior_note = f"prior: {p_det}/{p_tot}" + (f" on {p_dt}" if p_dt else "")

    if st in ("pending", "queued"):
        details = ", ".join(part for part in (prior_note or "queued", vt_link) if part)
        return f"**Pending** ({details})" if details else "**Pending**"
    details = ", ".join(part for part in (prior_note, vt_link) if part)
    return f"**Unavailable** ({details})" if details else "**Unavailable**"


def render_vt_summary_block(report: dict[str, Any]) -> str:
    """Render the reusable marked VirusTotal summary block for draft release notes."""
    artifacts = report.get("artifacts") or []
    summary = report.get("summary") or compute_summary(artifacts)
    raw_ts = str(report.get("timestamp_utc") or "").strip()
    ts = raw_ts.replace("T", " ").replace("Z", " UTC")
    start_marker = f"<!-- vt-verification:start timestamp={raw_ts} -->" if raw_ts else VT_MARKER_START

    by_key: dict[tuple[str, str], dict[str, Any]] = {}
    for a in artifacts:
        by_key[(str(a.get("platform_arch") or ""), str(a.get("kind") or ""))] = a

    lines = [
        start_marker,
        "### VirusTotal Scan Summary",
        "",
        (
            f"Latest check recorded at `{ts}` — "
            f"**{summary['completed']}/{summary['total']}** completed "
            f"({summary['clean']} clean, {summary['flagged']} flagged), "
            f"**{summary['pending']}** pending, **{summary['unavailable']}** unavailable. "
            "VirusTotal results are time-dependent third-party engine snapshots; zero detections does not guarantee absolute security."
        ),
        "",
        "| Platform | Distribution Archive | Primary Executable | Platform SBOM |",
        "|---|---|---|---|",
    ]
    for plat, _, _, _ in ARCHIVE_SPECS:
        arch = by_key.get((plat, "archive"))
        exe = by_key.get((plat, "primary_executable"))
        sbom = SBOM_BY_PLATFORM[plat]
        lines.append(f"| **{plat}** | {_format_cell_md(arch)} | {_format_cell_md(exe)} | `{sbom}` |")

    lines.append("")
    flagged = [
        a for a in artifacts
        if a.get("analysis_status") == "completed" and (a.get("detecting_engines") or 0) > 0
    ]
    for a in flagged:
        labels = ", ".join(f"`{d['engine']}: {d['label']}`" for d in a.get("detections") or [])
        beh = a.get("behaviour_summary") or {}
        beh_note = ""
        if beh:
            verdicts = ", ".join(str(v) for v in beh.get("verdicts") or []) or "none recorded"
            beh_note = (
                f" Behavioral summary verdict: `{verdicts}` "
                f"(`{beh.get('ip_traffic_count', 0)}` network traffic, "
                f"`{beh.get('dns_lookups_count', 0)}` DNS lookups, "
                f"`{beh.get('http_conversations_count', 0)}` HTTP conversations, "
                f"`{beh.get('files_written_count', 0)}` written files, "
                f"`{beh.get('files_dropped_count', 0)}` dropped files, "
                f"`{beh.get('registry_keys_set_count', 0)}` registry keys set). "
                "Note: PyInstaller `--onedir` standalone sandbox execution coverage may be limited because sibling `_internal/` runtime files are absent."
            )
        lines.append(
            f"- **{a['platform_arch']} `{a['filename']}` (`{a['detecting_engines']}/{a['total_reporting_engines']}`):** "
            f"{labels}. Flagged — requires manual review (not automatically classified as a confirmed false positive).{beh_note}"
        )

    pending = [a for a in artifacts if a.get("analysis_status") in ("pending", "queued")]
    if pending:
        names = ", ".join(f"{a['platform_arch']} `{a['filename']}`" for a in pending)
        lines.append(f"- **Pending analyses:** {names} remain queued on VirusTotal and have not yet produced completed reports.")

    unavailable = [a for a in artifacts if a.get("analysis_status") not in ("completed", "pending", "queued")]
    if unavailable:
        names = ", ".join(f"{a['platform_arch']} `{a['filename']}`" for a in unavailable)
        lines.append(f"- **Unavailable analyses:** {names} could not be retrieved during this run.")

    lines.append(
        "- **Archive & sandbox limits:** Multi-file release archives (28–63 MB) exceed VirusTotal's automatic "
        "archive-unpacking limit, so archive scans do not replace scanning the extracted executable. Standalone "
        "`--onedir` executables cannot load sibling `_internal/` runtime files in isolated sandboxes, limiting dynamic sandbox coverage."
    )
    lines.append(VT_MARKER_END)
    return "\n".join(lines)


def update_release_notes_markdown(
    existing_body: str,
    report: dict[str, Any],
    *,
    repo: str,
    tag: str,
) -> str:
    """Update only the VirusTotal verification block while preserving all other release notes."""
    block = render_vt_summary_block(report)
    body = existing_body or ""

    # 1. Replace existing marked span (refusing to overwrite strictly newer results)
    start_match = _MARKER_START_RE.search(body)
    if start_match and VT_MARKER_END in body[start_match.end():]:
        existing_dt = _parse_iso_utc(start_match.group(1))
        new_dt = _parse_iso_utc(report.get("timestamp_utc"))
        if existing_dt and new_dt and new_dt < existing_dt:
            print(
                f"NOTE: Existing VirusTotal block ({existing_dt.isoformat()}) is newer than "
                f"report ({new_dt.isoformat()}); keeping existing notes unchanged.",
                file=sys.stderr,
            )
            return body
        end_idx = body.index(VT_MARKER_END, start_match.end()) + len(VT_MARKER_END)
        return body[:start_match.start()] + block + body[end_idx:]

    # 2. Replace existing "### VirusTotal Scan Summary" subsection up to next ## or ### heading
    vt_heading = re.search(r"(?m)^###\s+VirusTotal Scan Summary[ \t]*$", body)
    if vt_heading:
        after = body[vt_heading.end():]
        next_heading = re.search(r"(?m)^#{2,3}\s+", after)
        if next_heading:
            end_idx = vt_heading.end() + next_heading.start()
            return body[:vt_heading.start()] + block + "\n\n" + body[end_idx:].lstrip("\r\n")
        return body[:vt_heading.start()].rstrip() + "\n\n" + block + "\n"

    # 3. Insert inside existing "## Security & Verification" heading if present
    sec_heading = re.search(r"(?m)^##\s+Security\s*&\s*Verification[ \t]*$", body)
    if sec_heading:
        insert_pos = sec_heading.end()
        tail = body[insert_pos:].lstrip("\r\n")
        return body[:insert_pos] + "\n\n" + block + ("\n\n" + tail if tail else "\n")

    # 4. Append a complete Security & Verification section, preserving all prior notes verbatim
    repo_label = repo or "RadSthaal/epub-metamanager"
    tag_label = tag or str(report.get("tag") or "vX.Y.Z")
    provenance_lines = [
        f"## Security & Verification",
        "",
    ]
    if report.get("commit") and report.get("build_run_id"):
        run_url = report.get("build_run_url") or f"https://github.com/{repo_label}/actions/runs/{report['build_run_id']}"
        provenance_lines += [
            (
                f"Official `{tag_label}` distribution packages were built natively on GitHub Actions from commit "
                f"`{report['commit']}` (workflow run [`{report['build_run_id']}`]({run_url}))."
            ),
            "",
        ]
    provenance_lines += [
        block,
        "",
        "### SHA-256 Checksums",
        "",
        "Verify downloaded archives against `SHA256SUMS.txt` or per-archive `.sha256` sidecar files attached to this release.",
        "",
        "### GitHub Artifact Attestations (Build Provenance)",
        "",
        "```bash",
        f"gh attestation verify SHA256SUMS.txt --repo {repo_label}",
        "```",
        "",
        "Platform-specific CycloneDX 1.5 SBOMs (`sbom-*.cdx.json`) are attached as optional supply-chain verification resources.",
    ]
    section = "\n".join(provenance_lines)
    prefix = body.rstrip()
    return (prefix + "\n\n" + section + "\n") if prefix else (section + "\n")


def build_draft_release_patch(
    release: dict[str, Any],
    report: dict[str, Any],
    *,
    repo: str,
    expected_tag: str,
) -> dict[str, Any] | None:
    """Build a PATCH payload for a draft GitHub release preserving tag_name and prerelease.

    Returns None when the release notes are already up to date (or strictly newer).
    Raises ValueError if the release is not a draft or its tag_name does not match expected_tag.
    """
    if release.get("draft") is not True:
        raise ValueError(f"Refusing to modify non-draft release {expected_tag!r}.")

    existing_tag = str(release.get("tag_name") or "").strip()
    if not existing_tag:
        raise ValueError(f"Refusing to modify draft release with empty tag_name (expected {expected_tag!r}).")
    if expected_tag and existing_tag != expected_tag:
        raise ValueError(
            f"Refusing to modify draft release: tag_name {existing_tag!r} does not match expected {expected_tag!r}."
        )

    old_body = str(release.get("body") or "")
    new_body = update_release_notes_markdown(old_body, report, repo=repo, tag=existing_tag)
    if new_body == old_body:
        return None

    patch: dict[str, Any] = {
        "tag_name": existing_tag,
        "body": new_body,
        "draft": True,
    }
    if isinstance(release.get("prerelease"), bool):
        patch["prerelease"] = release["prerelease"]
    return patch


# ---------------------------------------------------------------------------
# Artifact processing logic
# ---------------------------------------------------------------------------

def _attach_previous_fields(rec: dict[str, Any], prev_item: dict[str, Any] | None) -> dict[str, Any]:
    if prev_item is None:
        return rec
    rec["previous_status"] = prev_item.get("analysis_status")
    rec["previous_detecting_engines"] = prev_item.get("detecting_engines")
    rec["previous_total_reporting_engines"] = prev_item.get("total_reporting_engines")
    if prev_item.get("analysis_status") == "completed":
        rec["previous_scan_datetime_utc"] = prev_item.get("scan_datetime_utc") or ""
        rec["previous_detections"] = prev_item.get("detections") or []
    return rec


def _make_unavailable_record(
    base_item: dict[str, Any],
    error_msg: str,
    prev_item: dict[str, Any] | None = None,
) -> dict[str, Any]:
    rec = {k: v for k, v in base_item.items() if k != "local_path"}
    rec.update({
        "analysis_status": "unavailable",
        "classification": "unavailable",
        "scan_datetime_utc": "",
        "detecting_engines": None,
        "malicious": None,
        "suspicious": None,
        "total_reporting_engines": None,
        "detections": [],
        "error": error_msg,
    })
    return _attach_previous_fields(rec, prev_item)


def _query_one_artifact(
    client: VTClient,
    item: dict[str, Any],
    *,
    allow_upload: bool,
    request_reanalysis: bool,
    wait_seconds: int,
    prev_item: dict[str, Any] | None = None,
) -> dict[str, Any]:
    sha = item["sha256"]
    if not _HEX64_RE.match(sha):
        raise ValueError(f"Invalid SHA-256 digest for {item.get('filename')}: {sha!r}")

    fdata = client.get_file_report(sha)
    if fdata is None:
        if not allow_upload:
            print("    Not found in VirusTotal (--no-upload enabled).", flush=True)
            return _make_unavailable_record(item, "Not found in VirusTotal (--no-upload enabled)", prev_item=prev_item)
        print(f"    Not in VirusTotal yet; uploading ({item['size_bytes']:,} bytes)...", flush=True)
        aid = client.upload_file(Path(item["local_path"]), item["filename"])
        print(f"    Uploaded (analysis_id={aid[:16]}...); waiting for completion...", flush=True)
        if wait_seconds > 0:
            client.wait_analysis(aid, max_wait_s=wait_seconds)
        fdata = client.get_file_report(sha)
    else:
        initial_parsed = extract_report_fields(fdata)
        if initial_parsed["analysis_status"] == "completed":
            print("    Completed VirusTotal report found (no upload or reanalysis).", flush=True)
        elif request_reanalysis:
            print("    Incomplete VirusTotal record found; requesting reanalysis...", flush=True)
            aid = client.request_reanalysis(sha)
            print(f"    Reanalysis requested (analysis_id={aid[:16]}...); waiting for completion...", flush=True)
            if wait_seconds > 0:
                client.wait_analysis(aid, max_wait_s=wait_seconds)
            fdata = client.get_file_report(sha)
        else:
            print("    Incomplete VirusTotal record found (reanalysis disabled).", flush=True)

    parsed = extract_report_fields(fdata)
    rec = {k: v for k, v in item.items() if k != "local_path"}
    rec.update(parsed)
    if parsed.get("analysis_status") != "completed" and prev_item is not None:
        _attach_previous_fields(rec, prev_item)
    if parsed.get("analysis_status") == "completed" and (parsed.get("detecting_engines") or 0) > 0:
        try:
            rec["behaviour_summary"] = summarize_behaviour(client.get_behaviour_summary(sha))
        except VTTransientError as exc:
            rec["behaviour_summary_error"] = str(exc)
    return rec


def _load_previous_report(path: Path | None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if not path:
        return [], []
    prev = json.loads(path.read_text(encoding="utf-8"))
    return list(prev.get("artifacts") or []), list(prev.get("history") or [])


def _write_reports(out_dir: Path, report: dict[str, Any], legacy_prefix: str) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    text = json.dumps(report, indent=2) + "\n"
    (out_dir / "vt_report.json").write_text(text, encoding="utf-8")
    write_markdown_report(out_dir / "vt_report.md", report)
    # Backwards-compatible filenames
    (out_dir / f"{legacy_prefix}.json").write_text(text, encoding="utf-8")
    write_markdown_report(out_dir / f"{legacy_prefix}.md", report)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="VirusTotal v3 release artifact scanner (Free Public API compliant)")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--release-dir", type=Path, help="Directory containing official release archives and SHA256SUMS.txt")
    mode.add_argument("--followup", type=Path, help="Previous vt_report.json to re-check without re-uploading")
    mode.add_argument("--setup-credential", action="store_true", help="Store or replace API key in Windows Credential Manager (hidden interactive prompt)")
    mode.add_argument("--delete-credential", action="store_true", help="Delete stored API key from Windows Credential Manager")
    mode.add_argument("--credential-status", action="store_true", help="Check availability of credential sources without reading secret text")
    mode.add_argument("--render-release-notes", type=Path, help="Update release notes Markdown from a generated vt_report.json")

    parser.add_argument("--output-dir", type=Path, default=None, help="Output directory (default: .vt_reports/<timestamp>)")
    parser.add_argument("--dry-run", action="store_true", help="Verify local artifacts and upload plan without calling VirusTotal")
    parser.add_argument("--wait-seconds", type=int, default=180, help="Max seconds to wait per uploaded or reanalyzed file")
    parser.add_argument("--no-upload", action="store_true", help="Do not upload missing files; mark them unavailable instead")
    parser.add_argument("--request-reanalysis", action="store_true", help="Request reanalysis for existing incomplete/queued records")
    parser.add_argument("--previous-report", type=Path, default=None, help="Prior vt_report.json to preserve history and diff changes")
    parser.add_argument("--tag", default="", help="Optional release tag label recorded in report metadata")
    parser.add_argument("--commit", default="", help="Optional source commit SHA recorded in report metadata")
    parser.add_argument("--build-run-id", default="", help="Optional GitHub Actions build run ID recorded in report metadata")
    parser.add_argument("--build-run-url", default="", help="Optional GitHub Actions build run URL recorded in report metadata")

    # Release-notes rendering options
    parser.add_argument("--notes-in", type=Path, default=None, help="Input release notes Markdown file for --render-release-notes")
    parser.add_argument("--notes-out", type=Path, default=None, help="Output release notes Markdown file for --render-release-notes")
    parser.add_argument("--repo", default="RadSthaal/epub-metamanager", help="GitHub repository (owner/name) for --render-release-notes")
    args = parser.parse_args(argv)

    if args.setup_credential:
        return _cmd_setup_credential()
    if args.delete_credential:
        return _cmd_delete_credential()
    if args.credential_status:
        return _cmd_credential_status()
    if args.render_release_notes:
        if not args.notes_out:
            parser.error("--notes-out is required with --render-release-notes")
        report_data = json.loads(args.render_release_notes.read_text(encoding="utf-8"))
        existing = args.notes_in.read_text(encoding="utf-8") if args.notes_in and args.notes_in.is_file() else ""
        updated = update_release_notes_markdown(
            existing,
            report_data,
            repo=args.repo,
            tag=args.tag or str(report_data.get("tag") or ""),
        )
        args.notes_out.parent.mkdir(parents=True, exist_ok=True)
        args.notes_out.write_text(updated, encoding="utf-8")
        return 0

    ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d_%H%M%SZ")
    out_dir = args.output_dir or (REPO_ROOT / ".vt_reports" / ts)

    api_key = get_api_key(args.dry_run)

    if args.followup:
        prev_items, prev_history = _load_previous_report(args.followup)
        if args.dry_run:
            print(f"[DRY-RUN] Would re-query {len(prev_items)} SHA-256 hashes from {args.followup} (0 uploads)")
            return 0
        client = VTClient(api_key)
        updated: list[dict[str, Any]] = []
        quota_exhausted = False
        for idx, item in enumerate(prev_items, 1):
            print(f"[{idx}/{len(prev_items)}] Re-checking {item['platform_arch']} {item['filename']} ({item['sha256'][:12]}...)...", flush=True)
            if quota_exhausted:
                updated.append(_make_unavailable_record(item, "VirusTotal API quota or rate limit reached", prev_item=item))
                continue
            try:
                rec = _query_one_artifact(
                    client,
                    item,
                    allow_upload=False,
                    request_reanalysis=args.request_reanalysis,
                    wait_seconds=args.wait_seconds,
                    prev_item=item,
                )
            except VTAuthError as exc:
                print(f"ERROR: {exc}", file=sys.stderr)
                return 2
            except VTQuotaError as exc:
                print(f"    WARNING: {exc}", flush=True)
                quota_exhausted = True
                rec = _make_unavailable_record(item, str(exc), prev_item=item)
            except VTTransientError as exc:
                print(f"    WARNING: {exc}", flush=True)
                rec = _make_unavailable_record(item, str(exc), prev_item=item)
            updated.append(rec)
            print(f"    Result: {_status_label_for_artifact(rec)} ({rec.get('analysis_status')})", flush=True)

        changes = _compute_changes(prev_items, updated)
        summary = compute_summary(updated)
        report: dict[str, Any] = {
            "mode": "followup",
            "timestamp_utc": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "previous_report": str(args.followup),
            "tag": args.tag,
            "commit": args.commit,
            "build_run_id": args.build_run_id,
            "build_run_url": args.build_run_url,
            "api_requests_used": client.request_count,
            "summary": summary,
            "artifacts": updated,
            "changes_since_previous": changes,
            "followup_changes": changes,
        }
        report["history"] = [*prev_history, _build_history_entry(report)]
        _write_reports(out_dir, report, "vt_followup_report")
        print(f"Follow-up complete ({client.request_count} API calls). Changes: {len(changes)}. Reports in {out_dir}")
        return 0

    # Release-directory scan mode (supports initial, auto, and --no-upload follow-up)
    prev_items, prev_history = _load_previous_report(args.previous_report)
    prev_by_sha = {str(a.get("sha256") or ""): a for a in prev_items if a.get("sha256")}
    with tempfile.TemporaryDirectory(prefix="vt_bins_") as tmp_dir:
        artifacts = discover_release_artifacts(args.release_dir.expanduser().resolve(), Path(tmp_dir))
        if args.dry_run:
            print(f"[DRY-RUN] Verified {len(artifacts)} official artifacts against SHA256SUMS.txt:")
            for i, a in enumerate(artifacts, 1):
                if args.no_upload:
                    ep = "GET /files/{sha256} (--no-upload)"
                else:
                    ep = "POST /files (<=31MB)" if a["size_bytes"] <= DIRECT_UPLOAD_LIMIT else "GET /files/upload_url (>31MB)"
                print(f"  {i}. [{a['platform_arch']}] {a['filename']} ({a['size_bytes']:,} B) -> {ep} | sha256={a['sha256']}")
            return 0

        client = VTClient(api_key)
        results: list[dict[str, Any]] = []
        quota_exhausted = False
        for idx, item in enumerate(artifacts, 1):
            print(f"[{idx}/{len(artifacts)}] Checking {item['platform_arch']} {item['filename']} ({item['sha256'][:12]}...)...", flush=True)
            prev_item = prev_by_sha.get(item["sha256"])
            if quota_exhausted:
                results.append(_make_unavailable_record(item, "VirusTotal API quota or rate limit reached", prev_item=prev_item))
                continue
            try:
                rec = _query_one_artifact(
                    client,
                    item,
                    allow_upload=not args.no_upload,
                    request_reanalysis=args.request_reanalysis,
                    wait_seconds=args.wait_seconds,
                    prev_item=prev_item,
                )
            except VTAuthError as exc:
                print(f"ERROR: {exc}", file=sys.stderr)
                return 2
            except VTQuotaError as exc:
                print(f"    WARNING: {exc}", flush=True)
                quota_exhausted = True
                rec = _make_unavailable_record(item, str(exc), prev_item=prev_item)
            except VTTransientError as exc:
                print(f"    WARNING: {exc}", flush=True)
                rec = _make_unavailable_record(item, str(exc), prev_item=prev_item)
            results.append(rec)
            print(f"    Result: {_status_label_for_artifact(rec)} ({rec.get('analysis_status')})", flush=True)

        changes = _compute_changes(prev_items, results) if prev_items else []
        summary = compute_summary(results)
        scan_mode = "followup" if args.no_upload else "initial"
        report = {
            "mode": scan_mode,
            "timestamp_utc": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "previous_report": str(args.previous_report) if args.previous_report else "",
            "tag": args.tag,
            "commit": args.commit,
            "build_run_id": args.build_run_id,
            "build_run_url": args.build_run_url,
            "api_requests_used": client.request_count,
            "summary": summary,
            "artifacts": results,
            "changes_since_previous": changes,
            "followup_changes": changes,
        }
        report["history"] = [*prev_history, _build_history_entry(report)]
        _write_reports(out_dir, report, "vt_followup_report" if args.no_upload else "vt_initial_report")
        print(f"Scan complete ({client.request_count} API calls). Reports written to: {out_dir}")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
