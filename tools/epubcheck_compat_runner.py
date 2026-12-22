#!/usr/bin/env python3
"""Reusable local EPUBCheck compatibility and integrity test runner for EPUB MetaManager.

Validates a directory of EPUB files (recursively) using official W3C EPUBCheck
before and after individual and combined EPUB MetaManager metadata edits, verifying:
- Read-only handling of originals (SHA-256 verified before and after)
- Safe refusal of DRM-protected / unsupported files without bypassing protection
- Pre-edit and post-edit EPUBCheck JSON validation (detecting newly introduced
  FATAL, ERROR, and WARNING diagnostics separately from pre-existing issues)
- Pass 1 (individual title + tag edit) and Pass 2 (combined multi-author,
  series/series_index, publisher, description, and cover replacement where supported)
- Byte-for-byte archive-entry content preservation for all unrelated archive entries
  and EPUB mimetype storage rules
- Backup creation and byte-for-byte restoration via epub_metadata.restore_backup()
- EPUB 2 and EPUB 3 breakdown
- Parallel execution (--workers) and incremental JSONL checkpointing (--resume)

Outputs two separate report sets into --output-dir (default: .epubcheck_reports/<ts>/):
1. anonymized_summary.json & anonymized_summary.md (safe to share; zero filenames,
   paths, titles, authors, or ISBNs)
2. private_failures.json & private_failures.md (local-only; full paths and
   diagnostic details for failures, regressions, and skipped/DRM files)

EPUBCheck and Java are development/testing tools only; they are NOT runtime
dependencies of EPUB MetaManager.
"""

from __future__ import annotations

import argparse
import collections
import concurrent.futures
import datetime
import hashlib
import io
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import zipfile
from pathlib import Path
from typing import Any

from PIL import Image

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import epub_metadata as em  # noqa: E402


DEFAULT_JAR_CANDIDATES = [
    REPO_ROOT / ".tools" / "epubcheck" / "epubcheck-5.4.0" / "epubcheck.jar",
]

_SYNTH_COVER_BYTES: bytes | None = None


def synthetic_cover_png() -> bytes:
    global _SYNTH_COVER_BYTES
    if _SYNTH_COVER_BYTES is None:
        im = Image.new("RGBA", (180, 270), (42, 118, 188, 220))
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        _SYNTH_COVER_BYTES = buf.getvalue()
    return _SYNTH_COVER_BYTES


def discover_epubcheck_jar(explicit: str | None) -> Path:
    if explicit:
        p = Path(explicit).expanduser().resolve()
        if not p.is_file():
            raise FileNotFoundError(f"EPUBCheck JAR not found: {p}")
        return p
    for cand in DEFAULT_JAR_CANDIDATES:
        if cand.is_file():
            return cand
    tools_dir = REPO_ROOT / ".tools" / "epubcheck"
    if tools_dir.is_dir():
        found = sorted(tools_dir.rglob("epubcheck.jar"))
        if found:
            return found[-1]
    raise FileNotFoundError(
        "EPUBCheck JAR not found. Pass --epubcheck-jar or place epubcheck under .tools/epubcheck/."
    )


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def detect_tool_versions(jar: Path) -> dict[str, str]:
    def _run(cmd: list[str]) -> str:
        try:
            cp = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
            out = (cp.stdout or cp.stderr or "").strip()
            return out.splitlines()[0] if out else "unknown"
        except Exception as exc:
            return f"error: {exc}"

    git_commit = _run(["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"])
    git_dirty = _run(["git", "-C", str(REPO_ROOT), "status", "--porcelain"])
    return {
        "epubcheck_version": _run(["java", "-jar", str(jar), "--version"]),
        "java_version": _run(["java", "-version"]),
        "git_commit": git_commit,
        "git_worktree_clean": "yes" if not git_dirty else "no",
        "python_version": platform.python_version(),
        "os": f"{platform.system()} {platform.release()} ({platform.machine()})",
        "timestamp_utc": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def effective_source_tree_digest(repo_root: Path = REPO_ROOT) -> str:
    """Compute a deterministic cross-platform canonical SHA-256 digest over Python source files."""
    from tools.source_identity import compute_source_identity
    return compute_source_identity(repo_root, include_files=False)["canonical_python_digest"]


def verify_synthetic_cover_bytes(cov_bytes: bytes | None) -> tuple[bool, str]:
    """Verify replaced cover bytes decode to the intended synthetic cover (PNG or white-composited JPEG)."""
    if not cov_bytes:
        return False, "Cover bytes empty"
    try:
        ref_rgba = Image.open(io.BytesIO(synthetic_cover_png())).convert("RGBA")
        exp_size = ref_rgba.size
        cx, cy = exp_size[0] // 2, exp_size[1] // 2
        ref_direct = ref_rgba.convert("RGB").getpixel((cx, cy))
        bg = Image.new("RGB", exp_size, (255, 255, 255))
        bg.paste(ref_rgba, mask=ref_rgba.split()[-1])
        ref_comp = bg.getpixel((cx, cy))

        im = Image.open(io.BytesIO(cov_bytes))
        fmt = im.format or ""
        rgb = im.convert("RGB")
        if rgb.size != exp_size:
            return False, f"Unexpected cover dimensions {rgb.size[0]}x{rgb.size[1]} (expected {exp_size[0]}x{exp_size[1]})"
        px = rgb.getpixel((cx, cy))
        ok_direct = all(abs(a - b) <= 18 for a, b in zip(px, ref_direct))
        ok_comp = all(abs(a - b) <= 18 for a, b in zip(px, ref_comp))
        if not (ok_direct or ok_comp):
            return False, f"Unexpected cover center pixel {px} (expected near {ref_direct} or {ref_comp})"
        return True, fmt
    except Exception as exc:
        return False, f"Invalid cover image: {exc}"


def run_epubcheck_json(jar: Path, epub_path: Path, json_out: Path, timeout: int) -> dict[str, Any]:
    cmd = ["java", "-jar", str(jar), "--json", str(json_out), str(epub_path)]
    try:
        cp = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "error": f"EPUBCheck timed out after {timeout}s",
            "counts": {"FATAL": 1, "ERROR": 0, "WARNING": 0, "INFO": 0, "USAGE": 0},
            "messages": [],
            "id_counts": {},
        }
    if not json_out.is_file():
        return {
            "ok": False,
            "error": f"EPUBCheck produced no JSON report (rc={cp.returncode}): {(cp.stderr or cp.stdout).strip()[:400]}",
            "counts": {"FATAL": 1, "ERROR": 0, "WARNING": 0, "INFO": 0, "USAGE": 0},
            "messages": [],
            "id_counts": {},
        }
    try:
        data = json.loads(json_out.read_text(encoding="utf-8", errors="replace"))
    except Exception as exc:
        return {
            "ok": False,
            "error": f"EPUBCheck produced malformed JSON output: {exc}",
            "counts": {"FATAL": 1, "ERROR": 0, "WARNING": 0, "INFO": 0, "USAGE": 0},
            "messages": [],
            "id_counts": {},
        }
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("checker"), dict)
        or not isinstance(data.get("messages"), list)
        or (data.get("publication") is not None and not isinstance(data.get("publication"), dict))
    ):
        return {
            "ok": False,
            "error": (
                f"EPUBCheck JSON report missing required checker/messages structure "
                f"(rc={cp.returncode})"
            ),
            "counts": {"FATAL": 1, "ERROR": 0, "WARNING": 0, "INFO": 0, "USAGE": 0},
            "messages": [],
            "id_counts": {},
        }

    def _invalid(reason: str) -> dict[str, Any]:
        return {
            "ok": False,
            "error": f"{reason} (rc={cp.returncode})",
            "counts": {"FATAL": 1, "ERROR": 0, "WARNING": 0, "INFO": 0, "USAGE": 0},
            "messages": [],
            "id_counts": {},
        }

    valid_severities = {"FATAL", "ERROR", "WARNING", "INFO", "USAGE"}
    counts = {"FATAL": 0, "ERROR": 0, "WARNING": 0, "INFO": 0, "USAGE": 0}
    id_counts: dict[str, int] = collections.Counter()
    detail_counts: dict[str, int] = collections.Counter()
    messages = []
    for idx, msg in enumerate(data.get("messages", [])):
        if not isinstance(msg, dict):
            return _invalid(f"EPUBCheck JSON messages[{idx}] is not an object")
        raw_sev = msg.get("severity")
        raw_id = msg.get("ID")
        raw_text = msg.get("message")
        if not isinstance(raw_sev, str) or raw_sev.strip().upper() not in valid_severities:
            return _invalid(f"EPUBCheck JSON messages[{idx}] has missing or invalid severity: {raw_sev!r}")
        if not isinstance(raw_id, str) or not raw_id.strip():
            return _invalid(f"EPUBCheck JSON messages[{idx}] is missing required diagnostic ID")
        if not isinstance(raw_text, str) or not raw_text.strip():
            return _invalid(f"EPUBCheck JSON messages[{idx}] is missing required message text")
        sev = raw_sev.strip().upper()
        mid = raw_id.strip()
        text = raw_text.strip()
        raw_add = msg.get("additionalLocations", 0)
        if raw_add is None:
            raw_add = 0
        if isinstance(raw_add, bool) or not isinstance(raw_add, int) or raw_add < 0:
            return _invalid(f"EPUBCheck JSON messages[{idx}] has invalid additionalLocations: {raw_add!r}")
        n_additional = raw_add
        raw_locs = msg.get("locations")
        if raw_locs is not None and not isinstance(raw_locs, list):
            return _invalid(f"EPUBCheck JSON messages[{idx}] has invalid locations structure")
        locs = raw_locs or []
        for lidx, loc in enumerate(locs):
            if not isinstance(loc, dict):
                return _invalid(f"EPUBCheck JSON messages[{idx}].locations[{lidx}] is not an object")
            rp = loc.get("path")
            if rp is not None and not isinstance(rp, str):
                return _invalid(f"EPUBCheck JSON messages[{idx}].locations[{lidx}].path is invalid")
            ln = loc.get("line", -1)
            cl = loc.get("column", -1)
            if ln is not None and (isinstance(ln, bool) or not isinstance(ln, int) or ln < -1):
                return _invalid(f"EPUBCheck JSON messages[{idx}].locations[{lidx}].line is invalid")
            if cl is not None and (isinstance(cl, bool) or not isinstance(cl, int) or cl < -1):
                return _invalid(f"EPUBCheck JSON messages[{idx}].locations[{lidx}].column is invalid")
        n_occ = max(1, len(locs) + n_additional)
        counts[sev] += n_occ
        if sev in ("FATAL", "ERROR", "WARNING"):
            id_counts[f"{sev}:{mid}"] += n_occ
            if locs:
                for loc in locs:
                    res_path = str(loc.get("path", "") or "")
                    detail_counts[f"{sev}:{mid}|{res_path}|{text}"] += 1
                if n_additional > 0:
                    detail_counts[f"{sev}:{mid}|(additional)|{text}"] += n_additional
            else:
                detail_counts[f"{sev}:{mid}||{text}"] += n_occ
            messages.append({
                "id": mid,
                "severity": sev,
                "message": text,
                "occurrences": n_occ,
                "resources": sorted({str(loc.get("path", "") or "") for loc in locs if loc.get("path")}),
            })
    if cp.returncode not in (0, 1):
        return _invalid(f"EPUBCheck exited with unexpected code {cp.returncode}")
    if cp.returncode == 0 and (counts["FATAL"] + counts["ERROR"] > 0):
        return _invalid("EPUBCheck exited 0 while reporting FATAL/ERROR diagnostics")
    if cp.returncode == 1 and (counts["FATAL"] + counts["ERROR"] + counts["WARNING"] == 0):
        return _invalid("EPUBCheck exited 1 without reporting any FATAL, ERROR, or WARNING diagnostics")
    return {
        "ok": True,
        "returncode": cp.returncode,
        "checker_version": str(data["checker"].get("checkerVersion", "") or ""),
        "epub_version_reported": str((data.get("publication") or {}).get("ePubVersion", "") or ""),
        "counts": counts,
        "id_counts": dict(id_counts),
        "detail_counts": dict(detail_counts),
        "messages": messages,
    }


def diff_epubcheck_regressions(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    """Return any FATAL/ERROR/WARNING diagnostics whose count increased after editing.

    Compares both (severity, ID, resource_path, message) detail granularity and (severity, ID) totals
    so a newly introduced diagnostic on another resource or message cannot be hidden by an unrelated
    resolved occurrence of the same ID.
    """
    b_det = before.get("detail_counts")
    a_det = after.get("detail_counts")
    regressions = []
    if isinstance(b_det, dict) and isinstance(a_det, dict) and (b_det or a_det):
        for key, after_n in sorted(a_det.items()):
            before_n = b_det.get(key, 0)
            if after_n > before_n:
                sev_id, res_path, msg_txt = key.split("|", 2)
                sev, mid = sev_id.split(":", 1)
                regressions.append({
                    "severity": sev,
                    "id": mid,
                    "resource": res_path,
                    "before": before_n,
                    "after": after_n,
                    "delta": after_n - before_n,
                    "message": msg_txt,
                })
        return regressions

    b_map = before.get("id_counts", {})
    a_map = after.get("id_counts", {})
    msg_lookup = {f"{m['severity']}:{m['id']}": m["message"] for m in after.get("messages", [])}
    for key, after_n in sorted(a_map.items()):
        before_n = b_map.get(key, 0)
        if after_n > before_n:
            sev, mid = key.split(":", 1)
            regressions.append({
                "severity": sev,
                "id": mid,
                "resource": "",
                "before": before_n,
                "after": after_n,
                "delta": after_n - before_n,
                "message": msg_lookup.get(key, ""),
            })
    return regressions


def archive_entry_hashes(epub_path: Path, exclude: set[str]) -> tuple[dict[str, str], bool]:
    with zipfile.ZipFile(epub_path, "r") as z:
        infos = z.infolist()
        mimetype_ok = bool(
            infos
            and infos[0].filename == "mimetype"
            and infos[0].compress_type == zipfile.ZIP_STORED
        )
        hashes = {}
        for info in infos:
            if info.filename not in exclude:
                hashes[info.filename] = hashlib.sha256(z.read(info.filename)).hexdigest()
    return hashes, mimetype_ok


def test_single_epub(orig_path: Path, index: int, jar: Path, timeout: int) -> tuple[dict[str, Any], dict[str, Any] | None]:
    t0 = time.monotonic()
    book_id = f"Book-{index:04d}"
    orig_size = orig_path.stat().st_size
    orig_sha_before = sha256_file(orig_path)

    anon: dict[str, Any] = {
        "book_id": book_id,
        "size_mb": round(orig_size / (1024 * 1024), 2),
        "epub_version": "unknown",
        "zip_entries": 0,
        "status": "unknown",
        "edit_ops": 0,
        "pre_epubcheck": {},
        "post_epubcheck": {},
        "pre_id_counts": {},
        "new_regressions": [],
        "pass1_roundtrip_ok": False,
        "pass2_roundtrip_ok": False,
        "cover_tested": False,
        "cover_ok": True,
        "archive_hashes_ok": False,
        "mimetype_ok": False,
        "backup_created": False,
        "backup_restore_exact_ok": False,
        "original_unchanged": False,
        "elapsed_s": 0.0,
    }
    private_detail: dict[str, Any] = {
        "book_id": book_id,
        "source_path": str(orig_path),
        "status": "unknown",
        "issues": [],
    }

    with tempfile.TemporaryDirectory(prefix="epubcheck_compat_") as tmpdir:
        tmp = Path(tmpdir)
        work_copy = tmp / f"work_{index:04d}.epub"
        shutil.copy2(orig_path, work_copy)

        # 1. Inspect ZIP archive
        try:
            with zipfile.ZipFile(work_copy, "r") as z:
                anon["zip_entries"] = len(z.namelist())
        except Exception as exc:
            anon["status"] = "unsupported_or_invalid"
            private_detail["status"] = anon["status"]
            private_detail["issues"].append(f"Invalid ZIP archive: {exc}")
            anon["original_unchanged"] = sha256_file(orig_path) == orig_sha_before
            anon["elapsed_s"] = round(time.monotonic() - t0, 2)
            return anon, private_detail

        # 2. Load via EPUB MetaManager (refuse DRM/encrypted cleanly without bypassing)
        try:
            book = em.Book(work_copy)
        except em.EpubError as exc:
            msg = str(exc)
            low = msg.lower()
            if "drm" in low or "encrypt" in low:
                anon["status"] = "drm_refused"
            else:
                anon["status"] = "unsupported_or_invalid"
            private_detail["status"] = anon["status"]
            private_detail["issues"].append(f"Book load refused ({anon['status']}): {msg}")
            anon["original_unchanged"] = sha256_file(orig_path) == orig_sha_before
            anon["elapsed_s"] = round(time.monotonic() - t0, 2)
            return anon, private_detail
        except Exception as exc:
            anon["status"] = "load_error"
            private_detail["status"] = anon["status"]
            private_detail["issues"].append(f"Unexpected load exception: {exc}\n{traceback.format_exc()}")
            anon["original_unchanged"] = sha256_file(orig_path) == orig_sha_before
            anon["elapsed_s"] = round(time.monotonic() - t0, 2)
            return anon, private_detail

        anon["epub_version"] = str(book.version or "unknown")
        orig_title = book.fields.get("title", "")
        orig_authors = list(book.fields.get("authors", []))
        orig_unknown_count = len(book.unknown)
        orig_opf = book.opf_name
        orig_cover_path = book.cover_path

        # 3. Pre-edit EPUBCheck
        pre_ec = run_epubcheck_json(jar, work_copy, tmp / "pre.json", timeout)
        anon["pre_epubcheck"] = pre_ec["counts"]
        anon["pre_id_counts"] = pre_ec.get("id_counts", {})
        if not pre_ec["ok"]:
            private_detail["issues"].append(f"Pre-edit EPUBCheck failure: {pre_ec.get('error')}")

        # 4. Snapshot all non-OPF archive entry hashes
        try:
            before_non_opf, _ = archive_entry_hashes(work_copy, {orig_opf})
        except Exception as exc:
            anon["status"] = "error"
            private_detail["status"] = anon["status"]
            private_detail["issues"].append(f"Hash snapshot failed: {exc}")
            anon["original_unchanged"] = sha256_file(orig_path) == orig_sha_before
            anon["elapsed_s"] = round(time.monotonic() - t0, 2)
            return anon, private_detail

        # 5. Pass 1 — Individual metadata edit (title + subject tag) with backup=True
        test_title = (orig_title + " [Audit]").strip()
        test_tag = "CompatAuditTag"
        book.fields["title"] = test_title
        if test_tag not in book.fields["tags"]:
            book.fields["tags"] = list(book.fields["tags"]) + [test_tag]
        anon["edit_ops"] += 1
        try:
            saved1 = book.save(backup=True)
            if not saved1:
                raise RuntimeError("Pass 1 Book.save(backup=True) returned False")
        except Exception as exc:
            anon["status"] = "save_error"
            private_detail["status"] = anon["status"]
            private_detail["issues"].append(f"Pass 1 save failed: {exc}\n{traceback.format_exc()}")
            anon["original_unchanged"] = sha256_file(orig_path) == orig_sha_before
            anon["elapsed_s"] = round(time.monotonic() - t0, 2)
            return anon, private_detail

        try:
            reopened1 = em.Book(work_copy)
            p1_rt = (
                reopened1.fields.get("title") == test_title
                and test_tag in reopened1.fields.get("tags", [])
                and list(reopened1.fields.get("authors", [])) == orig_authors
                and len(reopened1.unknown) == orig_unknown_count
            )
            anon["pass1_roundtrip_ok"] = p1_rt
            if not p1_rt:
                private_detail["issues"].append("Pass 1 metadata round-trip mismatch")
            after1_hashes, mime1_ok = archive_entry_hashes(work_copy, {reopened1.opf_name})
            if not mime1_ok:
                private_detail["issues"].append("Pass 1 post-save mimetype missing, not first, or compressed")
            if before_non_opf != after1_hashes:
                changed = sorted(set(before_non_opf) ^ set(after1_hashes)) + sorted(
                    k for k in before_non_opf if k in after1_hashes and before_non_opf[k] != after1_hashes[k]
                )
                private_detail["issues"].append(f"Pass 1 non-OPF archive entries modified: {changed[:10]}")
        except Exception as exc:
            private_detail["issues"].append(f"Pass 1 reopen/hash check failed: {exc}\n{traceback.format_exc()}")
            reopened1 = None

        # 6. Pass 2 — Combined edit (multiple authors, series/index, publisher, description, + cover replacement if present)
        p2_hashes_ok = False
        p2_mime_ok = False
        if reopened1 is not None:
            co_author = "Audit, Co-Author"
            new_authors = list(reopened1.fields.get("authors", [])) + [co_author]
            reopened1.fields["authors"] = new_authors
            reopened1.fields["series"] = "Compat Audit Series"
            reopened1.fields["series_index"] = "2"
            reopened1.fields["publisher"] = "Compat Audit Press"
            reopened1.fields["description"] = "Combined metadata compatibility audit description."

            exclude_after_p2 = {reopened1.opf_name}
            cover_replaced = False
            if reopened1.cover_path:
                anon["cover_tested"] = True
                try:
                    reopened1.set_cover(synthetic_cover_png())
                    cover_replaced = True
                    exclude_after_p2.add(reopened1.cover_path)
                except Exception as exc:
                    anon["cover_ok"] = False
                    private_detail["issues"].append(f"Cover set_cover failed: {exc}")

            anon["edit_ops"] += 1
            try:
                saved2 = reopened1.save(backup=False)
                if not saved2:
                    raise RuntimeError("Pass 2 Book.save(backup=False) returned False")
                reopened2 = em.Book(work_copy)
                if reopened2.cover_path and cover_replaced:
                    exclude_after_p2.add(reopened2.cover_path)
                p2_rt = (
                    reopened2.fields.get("title") == test_title
                    and test_tag in reopened2.fields.get("tags", [])
                    and co_author in reopened2.fields.get("authors", [])
                    and len(reopened2.fields.get("authors", [])) == len(list(dict.fromkeys(new_authors)))
                    and reopened2.fields.get("series") == "Compat Audit Series"
                    and reopened2.fields.get("series_index") == "2"
                    and reopened2.fields.get("publisher") == "Compat Audit Press"
                    and "compatibility audit" in reopened2.fields.get("description", "").lower()
                    and len(reopened2.unknown) == orig_unknown_count
                )
                anon["pass2_roundtrip_ok"] = p2_rt
                if not p2_rt:
                    private_detail["issues"].append("Pass 2 combined metadata round-trip mismatch")

                if cover_replaced:
                    cov_bytes = reopened2.cover_bytes()
                    cov_valid, cov_info = verify_synthetic_cover_bytes(cov_bytes)
                    if not cov_valid:
                        anon["cover_ok"] = False
                        private_detail["issues"].append(f"Replaced cover verification failed: {cov_info}")
                    else:
                        ext = Path(reopened2.cover_path or "").suffix.lower()
                        if ext in (".jpg", ".jpeg") and cov_info != "JPEG":
                            anon["cover_ok"] = False
                            private_detail["issues"].append(f"Cover format mismatch: ext={ext}, bytes={cov_info}")
                        elif ext == ".png" and cov_info != "PNG":
                            anon["cover_ok"] = False
                            private_detail["issues"].append(f"Cover format mismatch: ext={ext}, bytes={cov_info}")

                before_unrelated = {k: v for k, v in before_non_opf.items() if k not in exclude_after_p2}
                after2_unrelated, p2_mime_ok = archive_entry_hashes(work_copy, exclude_after_p2)
                p2_hashes_ok = before_unrelated == after2_unrelated
                if not p2_mime_ok:
                    private_detail["issues"].append("Pass 2 post-save mimetype missing, not first, or compressed")
                if not p2_hashes_ok:
                    changed = sorted(set(before_unrelated) ^ set(after2_unrelated)) + sorted(
                        k for k in before_unrelated if k in after2_unrelated and before_unrelated[k] != after2_unrelated[k]
                    )
                    private_detail["issues"].append(f"Pass 2 unrelated archive entries modified: {changed[:10]}")
            except Exception as exc:
                private_detail["issues"].append(f"Pass 2 save/reopen failed: {exc}\n{traceback.format_exc()}")

        anon["archive_hashes_ok"] = p2_hashes_ok
        anon["mimetype_ok"] = p2_mime_ok

        # 7. Post-edit EPUBCheck (after Pass 1 + Pass 2) & regression diff
        post_ec = run_epubcheck_json(jar, work_copy, tmp / "post.json", timeout)
        anon["post_epubcheck"] = post_ec["counts"]
        if not post_ec["ok"]:
            private_detail["issues"].append(f"Post-edit EPUBCheck failure: {post_ec.get('error')}")
        regressions = diff_epubcheck_regressions(pre_ec, post_ec)
        anon["new_regressions"] = [
            {"severity": r["severity"], "id": r["id"], "delta": r["delta"]} for r in regressions
        ]
        if regressions:
            private_detail["new_regressions"] = regressions
            private_detail["issues"].append(
                f"Introduced {len(regressions)} new EPUBCheck diagnostic(s): "
                + ", ".join(f"{r['severity']}:{r['id']}(+{r['delta']})" for r in regressions)
            )

        # 8. Backup creation & byte-for-byte restoration verification
        try:
            backups = em.list_backups(work_copy)
            if not backups:
                private_detail["issues"].append("No .bak backup found after save(backup=True)")
            else:
                anon["backup_created"] = True
                em.restore_backup(work_copy, backups[0]["path"])
                restored_sha = sha256_file(work_copy)
                pre_restore_exists = any(".pre-restore.bak" in b["name"] for b in em.list_backups(work_copy))
                exact_ok = (restored_sha == orig_sha_before) and pre_restore_exists
                anon["backup_restore_exact_ok"] = exact_ok
                if not exact_ok:
                    private_detail["issues"].append(
                        f"Backup restoration mismatch (exact_sha={restored_sha == orig_sha_before}, pre_restore_bak={pre_restore_exists})"
                    )
        except Exception as exc:
            private_detail["issues"].append(f"Backup restoration failed: {exc}\n{traceback.format_exc()}")

    # 9. Verify original untouched byte-for-byte
    orig_unchanged = sha256_file(orig_path) == orig_sha_before
    anon["original_unchanged"] = orig_unchanged
    if not orig_unchanged:
        private_detail["issues"].append("CRITICAL: Original file SHA-256 changed!")

    all_ok = (
        anon["pass1_roundtrip_ok"]
        and anon["pass2_roundtrip_ok"]
        and anon["cover_ok"]
        and anon["archive_hashes_ok"]
        and anon["mimetype_ok"]
        and anon["backup_created"]
        and anon["backup_restore_exact_ok"]
        and anon["original_unchanged"]
        and not anon["new_regressions"]
        and pre_ec["ok"]
        and post_ec["ok"]
    )
    anon["status"] = "pass" if all_ok else "fail"
    private_detail["status"] = anon["status"]
    anon["elapsed_s"] = round(time.monotonic() - t0, 2)
    return anon, (private_detail if not all_ok else None)


def select_pilot_subset(epubs: list[Path], n: int) -> list[Path]:
    """Select n technically varied EPUBs (stratified by file size and EPUB version)."""
    if len(epubs) <= n:
        return epubs
    sized = sorted(epubs, key=lambda p: p.stat().st_size)
    # Pick evenly spaced indices across the size spectrum
    step = (len(sized) - 1) / max(1, n - 1)
    idxs = sorted({round(i * step) for i in range(n)})
    return [sized[i] for i in idxs]


def build_synthetic_fixtures(target_dir: Path) -> list[Path]:
    """Create minimal EPUBCheck-valid EPUB 2.0 and EPUB 3.0 synthetic fixtures for runner self-tests."""
    container_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">\n'
        '  <rootfiles>\n'
        '    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>\n'
        '  </rootfiles>\n'
        '</container>\n'
    )
    p2 = target_dir / "synthetic_epub2.epub"
    opf2 = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="BookId">\n'
        '  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:opf="http://www.idpf.org/2007/opf">\n'
        '    <dc:title>Synthetic EPUB 2 Book</dc:title>\n'
        '    <dc:creator opf:role="aut" opf:file-as="Author, Sample">Sample Author</dc:creator>\n'
        '    <dc:language>en</dc:language>\n'
        '    <dc:identifier id="BookId">urn:uuid:11111111-1111-4111-8111-111111111111</dc:identifier>\n'
        '    <dc:subject>Fiction</dc:subject>\n'
        '  </metadata>\n'
        '  <manifest>\n'
        '    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>\n'
        '    <item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/>\n'
        '  </manifest>\n'
        '  <spine toc="ncx">\n'
        '    <itemref idref="ch1"/>\n'
        '  </spine>\n'
        '</package>\n'
    )
    ncx2 = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">\n'
        '  <head>\n'
        '    <meta name="dtb:uid" content="urn:uuid:11111111-1111-4111-8111-111111111111"/>\n'
        '    <meta name="dtb:depth" content="1"/>\n'
        '    <meta name="dtb:totalPageCount" content="0"/>\n'
        '    <meta name="dtb:maxPageNumber" content="0"/>\n'
        '  </head>\n'
        '  <docTitle><text>Synthetic EPUB 2 Book</text></docTitle>\n'
        '  <navMap>\n'
        '    <navPoint id="np1" playOrder="1"><navLabel><text>Chapter 1</text></navLabel><content src="ch1.xhtml"/></navPoint>\n'
        '  </navMap>\n'
        '</ncx>\n'
    )
    ch2 = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.1//EN" "http://www.w3.org/TR/xhtml11/DTD/xhtml11.dtd">\n'
        '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Chapter 1</title></head>'
        '<body><h1>Chapter 1</h1><p>Synthetic EPUB 2 text.</p></body></html>\n'
    )
    with zipfile.ZipFile(p2, "w") as z:
        z.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml", container_xml, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/content.opf", opf2, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/toc.ncx", ncx2, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/ch1.xhtml", ch2, compress_type=zipfile.ZIP_DEFLATED)

    p3 = target_dir / "synthetic_epub3.epub"
    opf3 = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="pub-id">\n'
        '  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">\n'
        '    <dc:identifier id="pub-id">urn:uuid:22222222-2222-4222-8222-222222222222</dc:identifier>\n'
        '    <dc:title>Synthetic EPUB 3 Book</dc:title>\n'
        '    <dc:creator id="creator1">Sample Author</dc:creator>\n'
        '    <meta refines="#creator1" property="file-as">Author, Sample</meta>\n'
        '    <dc:language>en</dc:language>\n'
        '    <dc:subject>Science Fiction</dc:subject>\n'
        '    <meta property="dcterms:modified">2026-01-01T00:00:00Z</meta>\n'
        '  </metadata>\n'
        '  <manifest>\n'
        '    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>\n'
        '    <item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/>\n'
        '  </manifest>\n'
        '  <spine>\n'
        '    <itemref idref="ch1"/>\n'
        '  </spine>\n'
        '</package>\n'
    )
    nav3 = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE html>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
        '<head><title>Navigation</title></head><body>'
        '<nav epub:type="toc"><h1>Contents</h1><ol><li><a href="ch1.xhtml">Chapter 1</a></li></ol></nav>'
        '</body></html>\n'
    )
    ch3 = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE html>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Chapter 1</title></head>'
        '<body><h1>Chapter 1</h1><p>Synthetic EPUB 3 text.</p></body></html>\n'
    )
    with zipfile.ZipFile(p3, "w") as z:
        z.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml", container_xml, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/content.opf", opf3, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/nav.xhtml", nav3, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/ch1.xhtml", ch3, compress_type=zipfile.ZIP_DEFLATED)

    return [p2, p3]


def write_reports(
    out_dir: Path,
    env_info: dict[str, str],
    anon_results: list[dict[str, Any]],
    private_failures: list[dict[str, Any]],
    total_wall_s: float,
) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    anon_results = sorted(anon_results, key=lambda r: r["book_id"])
    private_failures = sorted(private_failures, key=lambda r: r["book_id"])

    status_counts = collections.Counter(r["status"] for r in anon_results)
    version_breakdown: dict[str, dict[str, int]] = {}
    pre_diag_totals = collections.Counter()
    pre_books_with_diag = 0
    new_reg_ids = collections.Counter()

    for r in anon_results:
        v = r["epub_version"]
        b = version_breakdown.setdefault(
            v, {"total": 0, "pass": 0, "fail": 0, "drm_or_unsupported": 0, "new_regressions": 0}
        )
        b["total"] += 1
        if r["status"] == "pass":
            b["pass"] += 1
        elif r["status"] in ("drm_refused", "unsupported_or_invalid"):
            b["drm_or_unsupported"] += 1
        else:
            b["fail"] += 1
        if r["new_regressions"]:
            b["new_regressions"] += 1
            for reg in r["new_regressions"]:
                new_reg_ids[f"{reg['severity']}:{reg['id']}"] += 1

        pre = r.get("pre_epubcheck") or {}
        if pre.get("FATAL", 0) or pre.get("ERROR", 0) or pre.get("WARNING", 0):
            pre_books_with_diag += 1
        for k in ("FATAL", "ERROR", "WARNING"):
            pre_diag_totals[k] += int(pre.get(k, 0))

    tested_books = [r for r in anon_results if r["status"] not in ("drm_refused", "unsupported_or_invalid")]
    skipped_books = [r for r in anon_results if r["status"] in ("drm_refused", "unsupported_or_invalid")]

    totals = {
        "discovered": len(anon_results),
        "tested": len(tested_books),
        "skipped": len(skipped_books),
        "passed": status_counts["pass"],
        "failed": status_counts["fail"] + status_counts["load_error"] + status_counts["save_error"] + status_counts["error"],
        "drm_refused": status_counts["drm_refused"],
        "unsupported_or_invalid": status_counts["unsupported_or_invalid"],
        "total_edit_operations": sum(int(r.get("edit_ops", 0)) for r in anon_results),
        "pass1_roundtrip_ok": sum(1 for r in tested_books if r["pass1_roundtrip_ok"]),
        "pass2_roundtrip_ok": sum(1 for r in tested_books if r["pass2_roundtrip_ok"]),
        "covers_tested": sum(1 for r in tested_books if r["cover_tested"]),
        "covers_ok": sum(1 for r in tested_books if r["cover_tested"] and r["cover_ok"]),
        "archive_hashes_ok": sum(1 for r in tested_books if r["archive_hashes_ok"] and r["mimetype_ok"]),
        "unexpected_archive_changes": sum(1 for r in tested_books if not (r["archive_hashes_ok"] and r["mimetype_ok"])),
        "backups_created": sum(1 for r in tested_books if r["backup_created"]),
        "backup_restore_exact_ok": sum(1 for r in tested_books if r["backup_restore_exact_ok"]),
        "pre_existing_books_with_diagnostics": pre_books_with_diag,
        "pre_existing_diagnostics": dict(pre_diag_totals),
        "books_with_new_epubcheck_regressions": sum(1 for r in anon_results if r["new_regressions"]),
        "new_regression_id_counts": dict(new_reg_ids),
        "all_originals_unchanged": all(r["original_unchanged"] for r in anon_results),
        "wall_time_seconds": round(total_wall_s, 2),
    }

    # Strip pre_id_counts from per-book JSON if large, keep compact summary
    summary = {
        "environment": env_info,
        "totals": totals,
        "by_epub_version": version_breakdown,
        "books": [{k: v for k, v in r.items() if k != "pre_id_counts"} for r in anon_results],
    }

    (out_dir / "anonymized_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")

    lines = [
        "# EPUBCheck Compatibility & Integrity Audit — Anonymized Summary",
        "",
        f"- **EPUBCheck:** `{env_info['epubcheck_version']}`",
        f"- **Java:** `{env_info['java_version']}`",
        f"- **Git commit:** `{env_info['git_commit']}` (clean worktree: `{env_info['git_worktree_clean']}`)",
        f"- **Python / OS:** `{env_info['python_version']}` on `{env_info['os']}`",
        f"- **Timestamp (UTC):** `{env_info['timestamp_utc']}`",
        f"- **Total execution time:** `{totals['wall_time_seconds']:.2f}s`",
        "",
        "## Aggregate Totals",
        "",
        f"- Discovered EPUB files: **{totals['discovered']}**",
        f"- Tested EPUB files: **{totals['tested']}**",
        f"- Skipped (DRM / unsupported / invalid): **{totals['skipped']}** (DRM refused: **{totals['drm_refused']}**, unsupported/invalid: **{totals['unsupported_or_invalid']}**)",
        f"- Passed all checks: **{totals['passed']}** / **{totals['tested']}** tested",
        f"- Failed: **{totals['failed']}**",
        f"- Total editing operations executed: **{totals['total_edit_operations']}**",
        f"- Metadata round-trips passed: Pass 1 (individual) **{totals['pass1_roundtrip_ok']}/{totals['tested']}**, Pass 2 (combined) **{totals['pass2_roundtrip_ok']}/{totals['tested']}**",
        f"- Cover replacements tested & verified: **{totals['covers_ok']}/{totals['covers_tested']}**",
        f"- Unrelated archive-entry hashes + `mimetype` preserved: **{totals['archive_hashes_ok']}/{totals['tested']}** (unexpected changes: **{totals['unexpected_archive_changes']}**)",
        f"- Backups created & restored byte-for-byte: **{totals['backup_restore_exact_ok']}/{totals['tested']}**",
        f"- Pre-existing EPUBCheck diagnostics: **{totals['pre_existing_books_with_diagnostics']}** book(s) (FATAL={pre_diag_totals['FATAL']}, ERROR={pre_diag_totals['ERROR']}, WARNING={pre_diag_totals['WARNING']})",
        f"- Books with newly introduced EPUBCheck errors/warnings: **{totals['books_with_new_epubcheck_regressions']}**",
        f"- All original files verified unchanged (SHA-256): **{totals['all_originals_unchanged']}**",
        "",
        "## Breakdown by EPUB Version",
        "",
        "| EPUB Version | Total | Passed | Failed | DRM / Unsupported | New EPUBCheck Regressions |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for ver, st in sorted(version_breakdown.items()):
        lines.append(
            f"| {ver} | {st['total']} | {st['pass']} | {st['fail']} | {st['drm_or_unsupported']} | {st['new_regressions']} |"
        )

    if new_reg_ids:
        lines += ["", "## Newly Introduced EPUBCheck Diagnostic IDs", ""]
        for k, cnt in new_reg_ids.most_common():
            lines.append(f"- `{k}`: {cnt} book(s)")

    (out_dir / "anonymized_summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    # Private failure & skipped report (local only — gitignored)
    (out_dir / "private_failures.json").write_text(
        json.dumps({"environment": env_info, "totals": totals, "failures_and_skipped": private_failures}, indent=2),
        encoding="utf-8",
    )
    plines = [
        "# EPUBCheck Compatibility Audit — Private Failure & Skipped Report (DO NOT PUBLISH)",
        "",
        f"Total non-passing / skipped entries: **{len(private_failures)}**",
        "",
    ]
    for item in private_failures:
        plines.append(f"## {item['book_id']} [{item.get('status')}] — `{item['source_path']}`")
        for iss in item.get("issues", []):
            plines.append(f"- {iss}")
        for reg in item.get("new_regressions", []):
            plines.append(
                f"  - Regression `{reg['severity']}:{reg['id']}` ({reg['before']} -> {reg['after']}): {reg['message']}"
            )
        plines.append("")
    (out_dir / "private_failures.md").write_text("\n".join(plines) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="EPUBCheck compatibility and integrity audit runner")
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--input-dir", type=Path, help="Directory of EPUB files to scan recursively (read-only)")
    src.add_argument("--synthetic", action="store_true", help="Self-test using generated synthetic EPUB 2 & EPUB 3 fixtures")
    parser.add_argument("--epubcheck-jar", type=str, default=None, help="Path to epubcheck.jar")
    parser.add_argument("--output-dir", type=Path, default=None, help="Directory for reports & checkpoints")
    parser.add_argument("--pilot", type=int, default=0, help="Run a stratified pilot subset of N books")
    parser.add_argument("--limit", type=int, default=0, help="Optional maximum number of EPUB files to process")
    parser.add_argument("--workers", type=int, default=min(6, max(1, (os.cpu_count() or 2) // 2)), help="Parallel worker threads")
    parser.add_argument("--resume", action="store_true", help="Resume from checkpoint.jsonl in --output-dir")
    parser.add_argument("--timeout", type=int, default=120, help="Per-book EPUBCheck timeout in seconds")
    args = parser.parse_args(argv)

    jar = discover_epubcheck_jar(args.epubcheck_jar)
    env_info = detect_tool_versions(jar)
    env_info["effective_source_digest"] = effective_source_tree_digest()
    env_info["epubcheck_jar_sha256"] = sha256_file(jar)
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir = args.output_dir or (REPO_ROOT / ".epubcheck_reports" / ts)
    out_dir.mkdir(parents=True, exist_ok=True)
    ckpt_path = out_dir / "checkpoint.jsonl"
    ckpt_meta_path = out_dir / "checkpoint_meta.json"
    ckpt_sig = {
        "effective_source_digest": env_info["effective_source_digest"],
        "git_commit": env_info["git_commit"],
        "git_worktree_clean": env_info["git_worktree_clean"],
        "epubcheck_version": env_info["epubcheck_version"],
        "epubcheck_jar_sha256": env_info["epubcheck_jar_sha256"],
        "python_version": env_info["python_version"],
    }

    tmp_synth_ctx = None
    if args.synthetic:
        tmp_synth_ctx = tempfile.TemporaryDirectory(prefix="epubcheck_synth_")
        epubs = build_synthetic_fixtures(Path(tmp_synth_ctx.name))
    else:
        in_dir = args.input_dir.expanduser().resolve()
        if not in_dir.is_dir():
            print(f"ERROR: Input directory does not exist: {in_dir}", file=sys.stderr)
            return 2
        epubs = sorted(p for p in in_dir.rglob("*") if p.is_file() and p.suffix.lower() == ".epub")
        if args.pilot > 0:
            epubs = select_pilot_subset(epubs, args.pilot)
        elif args.limit > 0:
            epubs = epubs[: args.limit]

    # Load existing checkpoint if --resume (strict signature + per-input SHA-256 verification)
    completed_by_path: dict[str, tuple[str, dict[str, Any], dict[str, Any] | None]] = {}
    if args.resume and ckpt_path.is_file():
        if not ckpt_meta_path.is_file():
            print("ERROR: Incompatible checkpoint (missing checkpoint_meta.json).", file=sys.stderr)
            return 2
        saved_sig = json.loads(ckpt_meta_path.read_text(encoding="utf-8"))
        if saved_sig != ckpt_sig:
            print(
                f"ERROR: Incompatible checkpoint metadata; refusing to reuse stale results.\n"
                f"  saved={saved_sig}\n  current={ckpt_sig}",
                file=sys.stderr,
            )
            return 2
        for line in ckpt_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            rec = json.loads(line)
            completed_by_path[rec["source_path"]] = (
                str(rec.get("input_sha256", "")),
                rec["anon"],
                rec.get("private"),
            )
        print(f"Resumed {len(completed_by_path)} previously completed book(s) from {ckpt_path}")
    else:
        if ckpt_path.is_file():
            ckpt_path.unlink()
        ckpt_meta_path.write_text(json.dumps(ckpt_sig, indent=2), encoding="utf-8")

    t_start = time.monotonic()
    lock = threading.Lock()
    anon_results: list[dict[str, Any]] = []
    private_failures: list[dict[str, Any]] = []

    todo: list[tuple[int, Path]] = []
    for idx, p in enumerate(epubs, 1):
        key = str(p)
        if key in completed_by_path:
            rec_sha, a, pr = completed_by_path[key]
            if rec_sha and rec_sha == sha256_file(p):
                anon_results.append(a)
                if pr is not None:
                    private_failures.append(pr)
                continue
        todo.append((idx, p))

    try:
        print(f"EPUBCheck: {env_info['epubcheck_version']} | Java: {env_info['java_version']}")
        print(
            f"Git commit: {env_info['git_commit']} | Total={len(epubs)} | Pending={len(todo)} | Workers={args.workers}",
            flush=True,
        )

        done_count = len(anon_results)

        def _worker(item: tuple[int, Path]) -> tuple[str, dict[str, Any], dict[str, Any] | None]:
            idx, path = item
            a, pr = test_single_epub(path, idx, jar, args.timeout)
            return str(path), a, pr

        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
            futs = [pool.submit(_worker, item) for item in todo]
            for fut in concurrent.futures.as_completed(futs):
                src_key, a, pr = fut.result()
                with lock:
                    anon_results.append(a)
                    if pr is not None:
                        private_failures.append(pr)
                    with ckpt_path.open("a", encoding="utf-8") as cf:
                        cf.write(json.dumps({
                            "source_path": src_key,
                            "input_sha256": sha256_file(Path(src_key)),
                            "anon": a,
                            "private": pr,
                        }) + "\n")
                    done_count += 1
                    if done_count % 10 == 0 or done_count == len(epubs) or a["status"] != "pass":
                        elapsed = time.monotonic() - t_start
                        rate = done_count / max(0.1, elapsed)
                        eta = (len(epubs) - done_count) / max(0.01, rate)
                        print(
                            f"  [{done_count}/{len(epubs)}] {a['book_id']} (EPUB {a['epub_version']}): {a['status']} "
                            f"| new_reg={len(a['new_regressions'])} | elapsed={elapsed:.1f}s | eta={eta:.0f}s",
                            flush=True,
                        )

        total_wall = time.monotonic() - t_start
        write_reports(out_dir, env_info, anon_results, private_failures, total_wall)
        print(f"Completed {len(anon_results)} book(s) in {total_wall:.1f}s. Reports written to: {out_dir}", flush=True)
        failed = sum(1 for r in anon_results if r["status"] not in ("pass", "drm_refused", "unsupported_or_invalid"))
        return 0 if failed == 0 else 1
    finally:
        if tmp_synth_ctx is not None:
            tmp_synth_ctx.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
