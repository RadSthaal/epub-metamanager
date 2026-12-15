#!/usr/bin/env python3
"""Reusable local EPUBCheck compatibility test runner for EPUB MetaManager.

Validates a directory of EPUB files (recursively) using official W3C EPUBCheck
before and after EPUB MetaManager metadata edits, verifying:
- Read-only handling of originals (SHA-256 verified before and after)
- Safe handling of DRM-protected / unsupported files without bypassing protection
- EPUBCheck validation before and after editing (detecting newly introduced
  FATAL, ERROR, and WARNING diagnostics)
- Metadata round-trip persistence and unknown-metadata preservation
- Byte-for-byte archive-entry content preservation for all non-OPF entries
  and EPUB mimetype storage rules
- Backup creation and restoration via epub_metadata.restore_backup()
- EPUB 2 and EPUB 3 breakdown

Outputs two separate reports into --output-dir (default: .epubcheck_reports/<ts>/):
1. anonymized_summary.json & anonymized_summary.md (safe to share; no filenames,
   paths, titles, authors, or ISBNs)
2. private_failures.json & private_failures.md (local-only; contains full paths
   and diagnostic details for failures/regressions/unsupported files)

EPUBCheck and Java are development/testing tools only; they are NOT runtime
dependencies of EPUB MetaManager.
"""

from __future__ import annotations

import argparse
import collections
import datetime
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import traceback
import zipfile
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import epub_metadata as em  # noqa: E402


DEFAULT_JAR_CANDIDATES = [
    REPO_ROOT / ".tools" / "epubcheck" / "epubcheck-5.4.0" / "epubcheck.jar",
]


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
    data = json.loads(json_out.read_text(encoding="utf-8", errors="replace"))
    counts = {"FATAL": 0, "ERROR": 0, "WARNING": 0, "INFO": 0, "USAGE": 0}
    id_counts: dict[str, int] = collections.Counter()
    messages = []
    for msg in data.get("messages", []):
        sev = str(msg.get("severity", "")).upper()
        mid = str(msg.get("ID", "UNKNOWN"))
        n_additional = int(msg.get("additionalLocations", 0) or 0)
        locs = msg.get("locations") or []
        n_occ = max(1, len(locs) + n_additional)
        if sev in counts:
            counts[sev] += n_occ
        if sev in ("FATAL", "ERROR", "WARNING"):
            id_counts[f"{sev}:{mid}"] += n_occ
            messages.append({
                "id": mid,
                "severity": sev,
                "message": msg.get("message", ""),
                "occurrences": n_occ,
            })
    return {
        "ok": True,
        "returncode": cp.returncode,
        "epub_version_reported": str((data.get("publication") or {}).get("ePubVersion", "") or ""),
        "counts": counts,
        "id_counts": dict(id_counts),
        "messages": messages,
    }


def diff_epubcheck_regressions(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    """Return any FATAL/ERROR/WARNING diagnostic IDs whose count increased after editing."""
    b_map = before.get("id_counts", {})
    a_map = after.get("id_counts", {})
    msg_lookup = {f"{m['severity']}:{m['id']}": m["message"] for m in after.get("messages", [])}
    regressions = []
    for key, after_n in sorted(a_map.items()):
        before_n = b_map.get(key, 0)
        if after_n > before_n:
            sev, mid = key.split(":", 1)
            regressions.append({
                "severity": sev,
                "id": mid,
                "before": before_n,
                "after": after_n,
                "delta": after_n - before_n,
                "message": msg_lookup.get(key, ""),
            })
    return regressions


def non_opf_entry_hashes(epub_path: Path, opf_name: str) -> tuple[dict[str, str], bool]:
    with zipfile.ZipFile(epub_path, "r") as z:
        infos = z.infolist()
        mimetype_ok = bool(
            infos
            and infos[0].filename == "mimetype"
            and infos[0].compress_type == zipfile.ZIP_STORED
        )
        hashes = {}
        for info in infos:
            if info.filename != opf_name:
                hashes[info.filename] = hashlib.sha256(z.read(info.filename)).hexdigest()
    return hashes, mimetype_ok


def test_single_epub(orig_path: Path, index: int, jar: Path, timeout: int) -> tuple[dict[str, Any], dict[str, Any] | None]:
    book_id = f"Book-{index:04d}"
    orig_size = orig_path.stat().st_size
    orig_sha_before = sha256_file(orig_path)

    anon: dict[str, Any] = {
        "book_id": book_id,
        "size_mb": round(orig_size / (1024 * 1024), 2),
        "epub_version": "unknown",
        "zip_entries": 0,
        "status": "unknown",
        "pre_epubcheck": {},
        "post_epubcheck": {},
        "new_regressions": [],
        "roundtrip_ok": False,
        "archive_hashes_ok": False,
        "mimetype_ok": False,
        "backup_restore_ok": False,
        "original_unchanged": False,
    }
    private_detail: dict[str, Any] = {
        "book_id": book_id,
        "source_path": str(orig_path),
        "issues": [],
    }

    with tempfile.TemporaryDirectory(prefix="epubcheck_compat_") as tmpdir:
        tmp = Path(tmpdir)
        work_copy = tmp / f"work_{index:04d}.epub"
        shutil.copy2(orig_path, work_copy)

        # 1. Inspect archive entry count
        try:
            with zipfile.ZipFile(work_copy, "r") as z:
                anon["zip_entries"] = len(z.namelist())
        except Exception as exc:
            anon["status"] = "unsupported_or_invalid"
            private_detail["issues"].append(f"Invalid ZIP archive: {exc}")
            anon["original_unchanged"] = sha256_file(orig_path) == orig_sha_before
            return anon, private_detail

        # 2. Load via EPUB MetaManager (must refuse DRM/encrypted cleanly without bypassing)
        try:
            book = em.Book(work_copy)
        except em.EpubError as exc:
            msg = str(exc)
            low = msg.lower()
            if "drm" in low or "encrypt" in low:
                anon["status"] = "drm_refused"
            else:
                anon["status"] = "unsupported_or_invalid"
            private_detail["issues"].append(f"Book load refused ({anon['status']}): {msg}")
            anon["original_unchanged"] = sha256_file(orig_path) == orig_sha_before
            return anon, private_detail
        except Exception as exc:
            anon["status"] = "load_error"
            private_detail["issues"].append(f"Unexpected load exception: {exc}\n{traceback.format_exc()}")
            anon["original_unchanged"] = sha256_file(orig_path) == orig_sha_before
            return anon, private_detail

        anon["epub_version"] = str(book.version or "unknown")
        orig_title = book.fields.get("title", "")
        orig_tags = list(book.fields.get("tags", []))
        orig_authors = list(book.fields.get("authors", []))
        orig_unknown_count = len(book.unknown)

        # 3. Pre-edit EPUBCheck
        pre_ec = run_epubcheck_json(jar, work_copy, tmp / "pre.json", timeout)
        anon["pre_epubcheck"] = pre_ec["counts"]
        if not pre_ec["ok"]:
            private_detail["issues"].append(f"Pre-edit EPUBCheck failure: {pre_ec.get('error')}")

        # 4. Snapshot non-OPF archive entry hashes
        try:
            before_hashes, _ = non_opf_entry_hashes(work_copy, book.opf_name)
        except Exception as exc:
            anon["status"] = "error"
            private_detail["issues"].append(f"Hash snapshot failed: {exc}")
            anon["original_unchanged"] = sha256_file(orig_path) == orig_sha_before
            return anon, private_detail

        # 5. Apply reversible metadata edit and save with backup
        test_title = (orig_title + " [CompatTest]").strip()
        test_tag = "EPUBCheckCompatTestTag"
        book.fields["title"] = test_title
        if test_tag not in book.fields["tags"]:
            book.fields["tags"] = list(book.fields["tags"]) + [test_tag]
        try:
            saved = book.save(backup=True)
            if not saved:
                raise RuntimeError("Book.save(backup=True) returned False despite staged edits")
        except Exception as exc:
            anon["status"] = "save_error"
            private_detail["issues"].append(f"Save failed: {exc}\n{traceback.format_exc()}")
            anon["original_unchanged"] = sha256_file(orig_path) == orig_sha_before
            return anon, private_detail

        # 6. Verify round-trip metadata & archive hashes
        try:
            reopened = em.Book(work_copy)
            rt_ok = (
                reopened.fields.get("title") == test_title
                and test_tag in reopened.fields.get("tags", [])
                and list(reopened.fields.get("authors", [])) == orig_authors
                and len(reopened.unknown) == orig_unknown_count
            )
            anon["roundtrip_ok"] = rt_ok
            if not rt_ok:
                private_detail["issues"].append("Metadata round-trip verification mismatch after save/reopen")

            after_hashes, mimetype_ok = non_opf_entry_hashes(work_copy, reopened.opf_name)
            anon["mimetype_ok"] = mimetype_ok
            anon["archive_hashes_ok"] = before_hashes == after_hashes
            if not mimetype_ok:
                private_detail["issues"].append("Post-save EPUB mimetype entry is missing, not first, or compressed")
            if before_hashes != after_hashes:
                changed = sorted(set(before_hashes) ^ set(after_hashes)) + sorted(
                    k for k in before_hashes if k in after_hashes and before_hashes[k] != after_hashes[k]
                )
                private_detail["issues"].append(f"Non-OPF archive entries modified: {changed[:10]}")
        except Exception as exc:
            private_detail["issues"].append(f"Reopen/hash check failed: {exc}\n{traceback.format_exc()}")

        # 7. Post-edit EPUBCheck & regression diff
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

        # 8. Backup creation & restoration check
        try:
            backups = em.list_backups(work_copy)
            if not backups:
                private_detail["issues"].append("No .bak backup found after save(backup=True)")
            else:
                em.restore_backup(work_copy, backups[0]["path"])
                restored = em.Book(work_copy)
                restored_hashes, restored_mime_ok = non_opf_entry_hashes(work_copy, restored.opf_name)
                bak_ok = (
                    restored.fields.get("title") == orig_title
                    and list(restored.fields.get("tags", [])) == orig_tags
                    and restored_hashes == before_hashes
                    and restored_mime_ok
                )
                anon["backup_restore_ok"] = bak_ok
                if not bak_ok:
                    private_detail["issues"].append("Backup restoration did not match pre-edit metadata/hashes")
        except Exception as exc:
            private_detail["issues"].append(f"Backup restoration failed: {exc}\n{traceback.format_exc()}")

    # 9. Verify original untouched byte-for-byte
    orig_unchanged = sha256_file(orig_path) == orig_sha_before
    anon["original_unchanged"] = orig_unchanged
    if not orig_unchanged:
        private_detail["issues"].append("CRITICAL: Original file SHA-256 changed!")

    all_ok = (
        anon["roundtrip_ok"]
        and anon["archive_hashes_ok"]
        and anon["mimetype_ok"]
        and anon["backup_restore_ok"]
        and anon["original_unchanged"]
        and not anon["new_regressions"]
        and pre_ec["ok"]
        and post_ec["ok"]
    )
    anon["status"] = "pass" if all_ok else "fail"
    return anon, (private_detail if not all_ok else None)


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

    # EPUB 2.0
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

    # EPUB 3.0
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
) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)

    status_counts = collections.Counter(r["status"] for r in anon_results)
    version_breakdown: dict[str, dict[str, int]] = {}
    for r in anon_results:
        v = r["epub_version"]
        b = version_breakdown.setdefault(v, {"total": 0, "pass": 0, "fail": 0, "drm_or_unsupported": 0, "new_regressions": 0})
        b["total"] += 1
        if r["status"] == "pass":
            b["pass"] += 1
        elif r["status"] in ("drm_refused", "unsupported_or_invalid"):
            b["drm_or_unsupported"] += 1
        else:
            b["fail"] += 1
        if r["new_regressions"]:
            b["new_regressions"] += 1

    summary = {
        "environment": env_info,
        "totals": {
            "discovered": len(anon_results),
            "passed": status_counts["pass"],
            "failed": status_counts["fail"] + status_counts["load_error"] + status_counts["save_error"] + status_counts["error"],
            "drm_refused": status_counts["drm_refused"],
            "unsupported_or_invalid": status_counts["unsupported_or_invalid"],
            "with_new_epubcheck_regressions": sum(1 for r in anon_results if r["new_regressions"]),
            "all_originals_unchanged": all(r["original_unchanged"] for r in anon_results),
        },
        "by_epub_version": version_breakdown,
        "books": anon_results,
    }

    (out_dir / "anonymized_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")

    # Anonymized Markdown report
    t = summary["totals"]
    lines = [
        "# EPUBCheck Compatibility Run — Anonymized Summary",
        "",
        f"- **EPUBCheck:** `{env_info['epubcheck_version']}`",
        f"- **Java:** `{env_info['java_version']}`",
        f"- **Git commit:** `{env_info['git_commit']}` (clean worktree: `{env_info['git_worktree_clean']}`)",
        f"- **Python / OS:** `{env_info['python_version']}` on `{env_info['os']}`",
        f"- **Timestamp (UTC):** `{env_info['timestamp_utc']}`",
        "",
        "## Aggregate Totals",
        "",
        f"- Discovered EPUB files: **{t['discovered']}**",
        f"- Passed: **{t['passed']}**",
        f"- Failed: **{t['failed']}**",
        f"- DRM-protected (safely refused): **{t['drm_refused']}**",
        f"- Unsupported / invalid archives: **{t['unsupported_or_invalid']}**",
        f"- Books with newly introduced EPUBCheck errors/warnings: **{t['with_new_epubcheck_regressions']}**",
        f"- All original files verified unchanged (SHA-256): **{t['all_originals_unchanged']}**",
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
    lines += [
        "",
        "## Per-Book Anonymized Results",
        "",
        "| ID | Version | Size (MB) | Entries | Status | Pre (F/E/W) | Post (F/E/W) | New Regressions | Round-Trip | Hashes | Backup Restore |",
        "|---|---|---:|---:|---|---|---|---|---|---|---|",
    ]
    for r in anon_results:
        pre = r["pre_epubcheck"]
        post = r["post_epubcheck"]
        pre_s = f"{pre.get('FATAL', 0)}/{pre.get('ERROR', 0)}/{pre.get('WARNING', 0)}" if pre else "-"
        post_s = f"{post.get('FATAL', 0)}/{post.get('ERROR', 0)}/{post.get('WARNING', 0)}" if post else "-"
        reg_s = ", ".join(f"{x['severity']}:{x['id']}(+{x['delta']})" for x in r["new_regressions"]) or "None"
        lines.append(
            f"| {r['book_id']} | {r['epub_version']} | {r['size_mb']:.2f} | {r['zip_entries']} | {r['status']} | "
            f"{pre_s} | {post_s} | {reg_s} | {r['roundtrip_ok']} | {r['archive_hashes_ok'] and r['mimetype_ok']} | {r['backup_restore_ok']} |"
        )
    (out_dir / "anonymized_summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    # Private failure report (local only — gitignored)
    (out_dir / "private_failures.json").write_text(
        json.dumps({"environment": env_info, "failures": private_failures}, indent=2),
        encoding="utf-8",
    )
    plines = [
        "# EPUBCheck Compatibility Run — Private Failure Details (DO NOT PUBLISH)",
        "",
        f"Total non-passing / refused entries: **{len(private_failures)}**",
        "",
    ]
    for item in private_failures:
        plines.append(f"## {item['book_id']} — `{item['source_path']}`")
        for iss in item.get("issues", []):
            plines.append(f"- {iss}")
        for reg in item.get("new_regressions", []):
            plines.append(
                f"  - Regression `{reg['severity']}:{reg['id']}` ({reg['before']} -> {reg['after']}): {reg['message']}"
            )
        plines.append("")
    (out_dir / "private_failures.md").write_text("\n".join(plines) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="EPUBCheck compatibility runner for EPUB MetaManager")
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--input-dir", type=Path, help="Directory of EPUB files to scan recursively (read-only)")
    src.add_argument("--synthetic", action="store_true", help="Self-test using generated synthetic EPUB 2 & EPUB 3 fixtures")
    parser.add_argument("--epubcheck-jar", type=str, default=None, help="Path to epubcheck.jar")
    parser.add_argument("--output-dir", type=Path, default=None, help="Directory for reports (default: .epubcheck_reports/<timestamp>)")
    parser.add_argument("--limit", type=int, default=0, help="Optional maximum number of EPUB files to process")
    parser.add_argument("--timeout", type=int, default=120, help="Per-book EPUBCheck timeout in seconds")
    args = parser.parse_args(argv)

    jar = discover_epubcheck_jar(args.epubcheck_jar)
    env_info = detect_tool_versions(jar)
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir = args.output_dir or (REPO_ROOT / ".epubcheck_reports" / ts)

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
        if args.limit > 0:
            epubs = epubs[: args.limit]

    try:
        print(f"EPUBCheck: {env_info['epubcheck_version']} | Java: {env_info['java_version']}")
        print(f"Git commit: {env_info['git_commit']} | Discovered {len(epubs)} EPUB file(s)")
        anon_results = []
        private_failures = []
        for idx, epub_path in enumerate(epubs, 1):
            anon, priv = test_single_epub(epub_path, idx, jar, args.timeout)
            anon_results.append(anon)
            if priv is not None:
                private_failures.append(priv)
            print(
                f"  [{idx}/{len(epubs)}] {anon['book_id']} (EPUB {anon['epub_version']}): {anon['status']} "
                f"| new_regressions={len(anon['new_regressions'])}"
            )

        write_reports(out_dir, env_info, anon_results, private_failures)
        print(f"Reports written to: {out_dir}")
        failed = sum(1 for r in anon_results if r["status"] not in ("pass", "drm_refused", "unsupported_or_invalid"))
        return 0 if failed == 0 else 1
    finally:
        if tmp_synth_ctx is not None:
            tmp_synth_ctx.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
