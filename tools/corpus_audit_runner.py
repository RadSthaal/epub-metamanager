#!/usr/bin/env python3
"""Reusable tiered real-world corpus validation, normalization, and compatibility audit runner.

Designed for read-only QA against the external EPUB-MetaManager-RealWorld-Corpus
(SQLite catalog is used ONLY by this QA tool; EPUB MetaManager has zero DB dependency).

Features:
- Deterministic tier selection (T0/T1/T2/T3/T4) and work-grouped holdout partitioning
  (grouping by work_id, parent_document_id, and sha256 so repackaged derivatives are
  never conflated with independent content diversity).
- Strictly read-only handling of originals with SHA-256 verification before and after.
- All write/round-trip/backup tests execute exclusively on disposable temporary copies.
- Baseline validation & Native vs External comparison:
    * EPUB2/EPUB3: Native Document Audit vs Official W3C EPUBCheck
    * FB2/FB2.ZIP/FBZ/FB2.GZ: Native Document Audit vs Official FictionBook 2.0 XSD
    * CBZ/CBT: Native Document Audit vs Official Anansi ComicInfo v2.0 XSD
    * PDF: Explicit unsupported native validation + pypdf/optional pikepdf checks
- Real-world Normalization dry-run & idempotence audit (Standard & Advanced profiles).
- Full supported-format write/round-trip/cover/resource/backup-restore compatibility audit.
- Resumable JSONL checkpointing (--resume), bounded concurrency (--workers), and
  separate anonymized aggregate summaries vs local private diagnostic logs.
"""

from __future__ import annotations

import argparse
import collections
import concurrent.futures
import datetime
import gzip
import hashlib
import io
import json
import os
import platform
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import traceback
import zipfile
from pathlib import Path
from typing import Any

from lxml import etree

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import document_audit  # noqa: E402
import documents  # noqa: E402
import epub_metadata as em  # noqa: E402
import native_validation as nv  # noqa: E402
import normalization as nm  # noqa: E402
from tools.epubcheck_compat_runner import (  # noqa: E402
    archive_entry_hashes,
    diff_epubcheck_regressions,
    discover_epubcheck_jar,
    run_epubcheck_json,
    sha256_file,
    synthetic_cover_png,
)

SUPPORTED_FORMATS = ("EPUB2", "EPUB3", "PDF", "FB2", "FB2.ZIP", "FBZ", "FB2.GZ", "CBZ", "CBT")
UNSUPPORTED_FORMATS = ("CBR", "CB7", "MOBI", "AZW3")
ALL_FORMATS = SUPPORTED_FORMATS + UNSUPPORTED_FORMATS

TIER_TARGETS = {
    "T0": 27,   # 3 per supported format
    "T1": 108,  # 12 per supported format
    "T2": 306,  # 34 per supported format
    "T3": 900,  # All supported corpus documents
    "T4": 1291, # All corpus documents (including unsupported safety check)
}


def load_catalog_rows(corpus_dir: Path) -> list[dict[str, Any]]:
    db = corpus_dir / "catalog.sqlite"
    if not db.is_file():
        raise FileNotFoundError(f"Corpus catalog not found: {db}")
    conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT doc_id, work_id, actual_format, format_version, local_relative_path,
                       file_size, sha256, language, has_cover, has_xmp_metadata, is_scanned_pdf,
                       original_or_derivative, parent_document_id, copyright_status, license
                FROM documents
                ORDER BY actual_format, doc_id
                """
            ).fetchall()
        ]
    finally:
        conn.close()
    return rows


def assign_holdout(rows: list[dict[str, Any]], holdout_mod: int = 10) -> set[str]:
    """Deterministically reserve ~10% of work clusters (grouped by work_id) as holdout."""
    work_ids = sorted({str(r.get("work_id") or r["doc_id"]) for r in rows})
    holdout_works = set()
    for wid in work_ids:
        h = int(hashlib.sha256(f"beta5-holdout:{wid}".encode("utf-8")).hexdigest()[:8], 16)
        if h % holdout_mod == 0:
            holdout_works.add(wid)
    return holdout_works


def select_tier_rows(
    rows: list[dict[str, Any]],
    tier: str,
    fmt_filter: str | None = None,
    include_holdout: bool = True,
) -> tuple[list[dict[str, Any]], set[str]]:
    holdout_works = assign_holdout(rows)
    if fmt_filter:
        want = {x.strip().upper() for x in fmt_filter.split(",") if x.strip()}
        filtered = [r for r in rows if str(r["actual_format"]).upper() in want]
    elif tier == "T4":
        filtered = list(rows)
    else:
        filtered = [r for r in rows if str(r["actual_format"]).upper() in SUPPORTED_FORMATS]

    if not include_holdout:
        filtered = [r for r in filtered if str(r.get("work_id") or r["doc_id"]) not in holdout_works]

    if tier in ("T3", "T4") or fmt_filter:
        return filtered, holdout_works

    per_fmt = max(1, TIER_TARGETS[tier] // len(SUPPORTED_FORMATS))
    by_fmt: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for r in filtered:
        by_fmt[str(r["actual_format"]).upper()].append(r)

    chosen: list[dict[str, Any]] = []
    for fmt in SUPPORTED_FORMATS:
        pool = by_fmt.get(fmt, [])
        if not pool:
            continue
        # Maximize diversity: prefer distinct languages, covers, XMP/scanned flags, and work_ids
        pool.sort(
            key=lambda r: (
                0 if r.get("original_or_derivative") == "original" else 1,
                str(r.get("language") or "zz"),
                int(r.get("has_cover") or 0),
                int(r.get("has_xmp_metadata") or 0),
                int(r.get("file_size") or 0),
                str(r["doc_id"]),
            )
        )
        picked: list[dict[str, Any]] = []
        seen_works: set[str] = set()
        step = max(1, len(pool) // per_fmt)
        for item in pool[::step]:
            if len(picked) >= per_fmt:
                break
            wid = str(item.get("work_id") or item["doc_id"])
            if wid not in seen_works or len(pool) <= per_fmt:
                picked.append(item)
                seen_works.add(wid)
        for item in pool:
            if len(picked) >= per_fmt:
                break
            if item not in picked:
                picked.append(item)
        chosen.extend(picked[:per_fmt])
    return chosen, holdout_works


def _extract_fb2_xml(path: Path, fmt: str) -> bytes:
    if fmt == "FB2":
        return path.read_bytes()
    if fmt == "FB2.GZ":
        return gzip.decompress(path.read_bytes())
    with zipfile.ZipFile(path, "r") as z:
        fb_names = [n for n in z.namelist() if n.lower().endswith(".fb2")]
        if len(fb_names) != 1:
            raise ValueError(f"Expected 1 .fb2 entry, found {len(fb_names)}")
        return z.read(fb_names[0])


def _extract_comicinfo_xml(path: Path, fmt: str) -> bytes | None:
    if fmt == "CBZ":
        with zipfile.ZipFile(path, "r") as z:
            matches = [n for n in z.namelist() if n.rsplit("/", 1)[-1].casefold() == "comicinfo.xml"]
            if not matches:
                return None
            if len(matches) > 1:
                raise ValueError(f"Multiple ComicInfo.xml entries ({len(matches)})")
            return z.read(matches[0])
    with tarfile.open(path, "r:*") as tf:
        matches = [m for m in tf.getmembers() if m.isfile() and m.name.rsplit("/", 1)[-1].casefold() == "comicinfo.xml"]
        if not matches:
            return None
        if len(matches) > 1:
            raise ValueError(f"Multiple ComicInfo.xml entries ({len(matches)})")
        f = tf.extractfile(matches[0])
        return f.read() if f is not None else None


def _comic_page_hashes(path: Path, fmt: str) -> list[tuple[str, str]]:
    out = []
    if fmt == "CBZ":
        with zipfile.ZipFile(path, "r") as z:
            for n in z.namelist():
                if n.rsplit("/", 1)[-1].casefold() == "comicinfo.xml":
                    continue
                if not n.endswith("/"):
                    out.append((n, hashlib.sha256(z.read(n)).hexdigest()))
    else:
        with tarfile.open(path, "r:*") as tf:
            for m in tf.getmembers():
                if m.isfile() and m.name.rsplit("/", 1)[-1].casefold() != "comicinfo.xml":
                    f = tf.extractfile(m)
                    if f is not None:
                        out.append((m.name, hashlib.sha256(f.read()).hexdigest()))
    return out


class _SchemaBank:
    """Thread-local lxml XMLSchema cache (lxml XMLSchema objects are validated per thread)."""

    def __init__(self, fb2_xsd: Path | None, comic_xsd: Path | None):
        self.fb2_xsd = fb2_xsd
        self.comic_xsd = comic_xsd
        self._tls = threading.local()

    def validate_fb2(self, xml_bytes: bytes) -> tuple[bool, list[str]]:
        if not self.fb2_xsd:
            return False, ["FB2 XSD unavailable"]
        sc = getattr(self._tls, "fb2", None)
        if sc is None:
            sc = etree.XMLSchema(etree.parse(str(self.fb2_xsd)))
            self._tls.fb2 = sc
        parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False)
        doc = etree.fromstring(xml_bytes, parser=parser)
        ok = sc.validate(doc)
        errs = [f"{e.line}:{e.message}" for e in list(sc.error_log)[:15]] if not ok else []
        return ok, errs

    def validate_comic(self, xml_bytes: bytes) -> tuple[bool, list[str]]:
        if not self.comic_xsd:
            return False, ["ComicInfo XSD unavailable"]
        sc = getattr(self._tls, "comic", None)
        if sc is None:
            sc = etree.XMLSchema(etree.parse(str(self.comic_xsd)))
            self._tls.comic = sc
        parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False)
        doc = etree.fromstring(xml_bytes, parser=parser)
        ok = sc.validate(doc)
        errs = [f"{e.line}:{e.message}" for e in list(sc.error_log)[:15]] if not ok else []
        return ok, errs


def audit_one_document(
    row: dict[str, Any],
    corpus_dir: Path,
    *,
    mode: str,
    epubcheck_jar: Path | None,
    schemas: _SchemaBank,
    is_holdout: bool,
    run_epubcheck_on_edit: bool,
    timeout: int = 120,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    doc_id = str(row["doc_id"])
    fmt = str(row["actual_format"]).upper()
    orig_path = corpus_dir / row["local_relative_path"]
    rec: dict[str, Any] = {
        "doc_id": doc_id,
        "work_id": row.get("work_id"),
        "parent_document_id": row.get("parent_document_id"),
        "original_or_derivative": row.get("original_or_derivative"),
        "is_holdout": is_holdout,
        "format": fmt,
        "language": row.get("language") or "",
        "file_size": int(row.get("file_size") or 0),
        "expected_sha256": row.get("sha256") or "",
        "orig_sha_before_ok": False,
        "orig_sha_after_ok": False,
        "native": {},
        "external": {},
        "normalize": {},
        "compat": {},
        "timings_ms": {},
        "issues": [],
    }

    if not orig_path.is_file():
        rec["issues"].append("Source file missing")
        rec["timings_ms"]["total"] = round((time.perf_counter() - t0) * 1000, 2)
        return rec

    sha_before = sha256_file(orig_path)
    rec["orig_sha_before_ok"] = (not rec["expected_sha256"]) or (sha_before == rec["expected_sha256"])

    # 1. Unsupported future format safety check (CBR, CB7, MOBI, AZW3)
    if fmt in UNSUPPORTED_FORMATS:
        nat = nv.validate_single_document(orig_path, engine="native")[0]
        rec["native"] = {"status": nat.status, "complete": nat.complete}
        open_refused = False
        try:
            documents.open_document(orig_path)
        except Exception:
            open_refused = True
        rec["compat"] = {"status": "unsupported_refused" if (open_refused and nat.status == "unsupported") else "unexpected_accept"}
        rec["orig_sha_after_ok"] = sha256_file(orig_path) == sha_before
        rec["timings_ms"]["total"] = round((time.perf_counter() - t0) * 1000, 2)
        return rec

    # 2. Native validation (read-only on original)
    if mode in ("baseline", "compare", "all"):
        tn0 = time.perf_counter()
        nat = nv.validate_single_document(orig_path, engine="native")[0]
        rec["timings_ms"]["native_validate"] = round((time.perf_counter() - tn0) * 1000, 2)
        rec["native"] = {
            "status": nat.status,
            "complete": nat.complete,
            "errors": nat.errors,
            "warnings": nat.warnings,
            "advisories": nat.advisories,
            "diag_ids": sorted({d.id for d in nat.diagnostics}),
            "summary": nat.summary,
        }

    # 3. External baseline validation (read-only)
    pre_ec = None
    if mode in ("baseline", "compare", "all"):
        te0 = time.perf_counter()
        if fmt in ("EPUB2", "EPUB3"):
            if epubcheck_jar is not None:
                with tempfile.TemporaryDirectory(prefix="corp_ec_") as td:
                    pre_ec = run_epubcheck_json(epubcheck_jar, orig_path, Path(td) / "pre.json", timeout)
                rec["external"] = {
                    "validator": "epubcheck",
                    "ok": pre_ec["ok"],
                    "counts": pre_ec["counts"],
                    "id_counts": pre_ec.get("id_counts", {}),
                    "error": pre_ec.get("error", ""),
                }
            else:
                rec["external"] = {"validator": "epubcheck", "ok": False, "status": "unavailable"}
        elif fmt in ("FB2", "FB2.ZIP", "FBZ", "FB2.GZ"):
            try:
                xml_b = _extract_fb2_xml(orig_path, fmt)
                ok, errs = schemas.validate_fb2(xml_b)
                rec["external"] = {
                    "validator": "FictionBook.xsd",
                    "ok": True,
                    "valid": ok,
                    "error_count": len(errs),
                    "sample_errors": errs[:5],
                }
            except Exception as exc:
                rec["external"] = {"validator": "FictionBook.xsd", "ok": False, "error": str(exc)}
        elif fmt in ("CBZ", "CBT"):
            try:
                ci_b = _extract_comicinfo_xml(orig_path, fmt)
                if ci_b is None:
                    rec["external"] = {"validator": "ComicInfo.xsd", "ok": True, "present": False, "valid": True}
                else:
                    ok, errs = schemas.validate_comic(ci_b)
                    rec["external"] = {
                        "validator": "ComicInfo.xsd",
                        "ok": True,
                        "present": True,
                        "valid": ok,
                        "error_count": len(errs),
                        "sample_errors": errs[:5],
                    }
            except Exception as exc:
                rec["external"] = {"validator": "ComicInfo.xsd", "ok": False, "error": str(exc)}
        elif fmt == "PDF":
            try:
                from pypdf import PdfReader
                rdr = PdfReader(str(orig_path))
                enc = bool(rdr.is_encrypted)
                pages = 0 if enc else len(rdr.pages)
                signed = False if enc else bool(documents._detect_pdf_signature(rdr))
                rec["external"] = {
                    "validator": "pypdf",
                    "ok": True,
                    "encrypted": enc,
                    "signed": signed,
                    "pages": pages,
                }
            except Exception as exc:
                rec["external"] = {"validator": "pypdf", "ok": False, "error": str(exc)}
        rec["timings_ms"]["external_validate"] = round((time.perf_counter() - te0) * 1000, 2)

    # 4. Normalization dry-run + idempotence check + Compatibility round-trip on disposable copy
    if mode in ("normalize", "compat", "all"):
        with tempfile.TemporaryDirectory(prefix="corp_work_") as td:
            work = Path(td) / orig_path.name
            shutil.copy2(orig_path, work)
            to0 = time.perf_counter()
            try:
                book = documents.open_document(work)
                rec["timings_ms"]["open"] = round((time.perf_counter() - to0) * 1000, 2)
            except Exception as exc:
                rec["timings_ms"]["open"] = round((time.perf_counter() - to0) * 1000, 2)
                msg = str(exc)
                rec["compat"] = {"status": "safely_refused", "reason": msg[:240]}
                rec["normalize"] = {"status": "refused_at_open", "reason": msg[:240]}
                rec["orig_sha_after_ok"] = sha256_file(orig_path) == sha_before
                rec["timings_ms"]["total"] = round((time.perf_counter() - t0) * 1000, 2)
                return rec

            # Cover extraction check
            cover_extracted = False
            try:
                cb = book.cover_bytes()
                cover_extracted = bool(cb)
            except Exception:
                cover_extracted = False

            # Normalization dry-run (Standard + Advanced)
            if mode in ("normalize", "all"):
                tnm0 = time.perf_counter()
                p_std = nm.analyze_book(book, em.DEFAULTS, profile_name="standard")
                p_adv = nm.analyze_book(book, em.DEFAULTS, profile_name="advanced")
                rec["timings_ms"]["normalize"] = round((time.perf_counter() - tnm0) * 1000, 2)

                low_ids = [pr.id for pr in p_std.proposals if pr.risk == "low" and not pr.review_required]
                # Verify idempotence on low-risk non-conflicting proposals in memory
                used_c = set()
                safe_pick = []
                for pr in p_std.proposals:
                    if pr.id not in low_ids:
                        continue
                    cfl = set()
                    for g in p_std.conflicts:
                        if pr.id in g:
                            cfl.update(g)
                    if not (cfl & used_c):
                        safe_pick.append(pr.id)
                        used_c.add(pr.id)

                idempotent_ok = True
                if safe_pick and not p_std.error:
                    b_clone = documents.open_document(work)
                    p_clone = nm.analyze_book(b_clone, em.DEFAULTS, profile_name="standard")
                    try:
                        nm.apply_approved_proposals(b_clone, p_clone, safe_pick, reviewed=False)
                        p_again = nm.analyze_book(b_clone, em.DEFAULTS, profile_name="standard")
                        still_low = [pr for pr in p_again.proposals if pr.risk == "low" and pr.field in {x.field for x in p_clone.proposals if x.id in safe_pick}]
                        idempotent_ok = len(still_low) == 0
                    except Exception:
                        idempotent_ok = False

                rec["normalize"] = {
                    "status": "error" if p_adv.error else "analyzed",
                    "error": p_adv.error,
                    "std_proposals": len(p_std.proposals),
                    "adv_proposals": len(p_adv.proposals),
                    "adv_findings": len(p_adv.findings),
                    "adv_conflicts": len(p_adv.conflicts),
                    "low_risk_count": len(safe_pick),
                    "ambiguous_count": sum(1 for pr in p_adv.proposals if pr.risk == "ambiguous"),
                    "review_count": sum(1 for pr in p_adv.proposals if pr.risk == "review"),
                    "unsupported_findings": sum(1 for f in p_adv.findings if f.risk == "unsupported"),
                    "rule_counts": dict(collections.Counter(pr.rule_id for pr in p_adv.proposals)),
                    "idempotent_ok": idempotent_ok,
                }

            # Compatibility write/round-trip/resource/backup audit
            if mode in ("compat", "all"):
                tc0 = time.perf_counter()
                compat: dict[str, Any] = {
                    "status": "unknown",
                    "cover_extracted": cover_extracted,
                    "pass1_ok": False,
                    "pass2_ok": False,
                    "cover_replace_tested": False,
                    "cover_replace_ok": True,
                    "resources_preserved": False,
                    "backup_restore_ok": False,
                    "post_external_ok": True,
                    "new_epubcheck_regressions": 0,
                    "reason": "",
                }
                orig_work_sha = sha256_file(work)
                try:
                    # Guard signed PDFs cleanly (report refusal rather than stripping signatures)
                    if fmt == "PDF" and getattr(book, "is_signed", False):
                        compat["status"] = "safely_refused"
                        compat["reason"] = "Digitally signed PDF skipped to avoid invalidating signature"
                        rec["compat"] = compat
                        rec["timings_ms"]["compat"] = round((time.perf_counter() - tc0) * 1000, 2)
                        rec["orig_sha_after_ok"] = sha256_file(orig_path) == sha_before
                        rec["timings_ms"]["total"] = round((time.perf_counter() - t0) * 1000, 2)
                        return rec

                    # Pre-edit resource snapshots
                    before_epub_hashes = None
                    before_comic_pages = None
                    before_pdf_pages = None
                    if fmt in ("EPUB2", "EPUB3"):
                        before_epub_hashes, _ = archive_entry_hashes(work, {book.opf_name})
                    elif fmt in ("CBZ", "CBT"):
                        before_comic_pages = _comic_page_hashes(work, fmt)
                    elif fmt == "PDF":
                        from pypdf import PdfReader
                        before_pdf_pages = len(PdfReader(str(work)).pages)

                    # Pass 1: individual title edit with backup=True
                    orig_title = book.fields.get("title", "")
                    new_title = (orig_title + " [Audit]").strip() if orig_title else "Compat Audit Title"
                    book.fields["title"] = new_title
                    # Ensure FB2 has at least one author if original had none (FB2 schema requires >=1 author)
                    if fmt in ("FB2", "FB2.ZIP", "FBZ", "FB2.GZ") and not book.fields.get("authors"):
                        book.fields["authors"] = ["Audit Author"]
                    if not book.save(backup=True):
                        raise RuntimeError("Pass 1 save returned False")
                    re1 = documents.open_document(work)
                    compat["pass1_ok"] = (re1.fields.get("title") == new_title)

                    # Pass 2: combined edit on writable fields + cover replacement where supported
                    if "publisher" in re1.capabilities.writable_fields:
                        re1.fields["publisher"] = "Compat Audit Press"
                    if "description" in re1.capabilities.writable_fields:
                        re1.fields["description"] = "Real-world corpus compatibility audit."
                    exclude_epub = {re1.opf_name} if fmt in ("EPUB2", "EPUB3") else set()
                    if fmt in ("EPUB2", "EPUB3") and re1.cover_path:
                        exclude_epub.add(re1.cover_path)
                    if re1.capabilities.supports_cover_replace and (fmt in ("EPUB2", "EPUB3") and re1.cover_path or fmt.startswith("FB")):
                        compat["cover_replace_tested"] = True
                        re1.set_cover(synthetic_cover_png())
                    if not re1.save(backup=False):
                        raise RuntimeError("Pass 2 save returned False")
                    re2 = documents.open_document(work)
                    if fmt in ("EPUB2", "EPUB3") and re2.cover_path:
                        exclude_epub.add(re2.cover_path)
                    p2_ok = re2.fields.get("title") == new_title
                    if "publisher" in re2.capabilities.writable_fields:
                        p2_ok = p2_ok and (re2.fields.get("publisher") == "Compat Audit Press")
                    if compat["cover_replace_tested"]:
                        compat["cover_replace_ok"] = bool(re2.cover_bytes())
                        p2_ok = p2_ok and compat["cover_replace_ok"]
                    compat["pass2_ok"] = p2_ok

                    # Resource preservation checks
                    if fmt in ("EPUB2", "EPUB3") and before_epub_hashes is not None:
                        b_unrel = {k: v for k, v in before_epub_hashes.items() if k not in exclude_epub}
                        a_unrel, mime_ok = archive_entry_hashes(work, exclude_epub)
                        compat["resources_preserved"] = (b_unrel == a_unrel) and mime_ok
                    elif fmt in ("CBZ", "CBT") and before_comic_pages is not None:
                        after_comic_pages = _comic_page_hashes(work, fmt)
                        compat["resources_preserved"] = (before_comic_pages == after_comic_pages)
                    elif fmt == "PDF" and before_pdf_pages is not None:
                        from pypdf import PdfReader
                        compat["resources_preserved"] = (len(PdfReader(str(work)).pages) == before_pdf_pages)
                    else:
                        compat["resources_preserved"] = True

                    # Post-edit external check
                    if fmt in ("EPUB2", "EPUB3") and run_epubcheck_on_edit and epubcheck_jar is not None and pre_ec and pre_ec.get("ok"):
                        post_ec = run_epubcheck_json(epubcheck_jar, work, Path(td) / "post.json", timeout)
                        if not post_ec.get("ok"):
                            compat["post_external_ok"] = False
                        else:
                            regs = diff_epubcheck_regressions(pre_ec, post_ec)
                            compat["new_epubcheck_regressions"] = len(regs)
                            if regs:
                                compat["post_external_ok"] = False
                                rec["issues"].append(f"New EPUBCheck regressions: {regs[:3]}")
                    elif fmt in ("CBZ", "CBT"):
                        ci_after = _extract_comicinfo_xml(work, fmt)
                        if ci_after is not None and schemas.comic_xsd is not None:
                            ok_ci, errs_ci = schemas.validate_comic(ci_after)
                            if not ok_ci and rec["external"].get("valid", True):
                                compat["post_external_ok"] = False
                                rec["issues"].append(f"Post-edit ComicInfo XSD errors: {errs_ci[:3]}")
                    elif fmt in ("FB2", "FB2.ZIP", "FBZ", "FB2.GZ"):
                        if rec["external"].get("valid") and schemas.fb2_xsd is not None:
                            ok_fb, errs_fb = schemas.validate_fb2(_extract_fb2_xml(work, fmt))
                            if not ok_fb:
                                compat["post_external_ok"] = False
                                rec["issues"].append(f"Post-edit FB2 XSD errors: {errs_fb[:3]}")

                    # Backup restoration byte-for-byte
                    baks = em.list_backups(work)
                    if baks:
                        em.restore_backup(work, baks[0]["path"], expected=re2.snapshot)
                        compat["backup_restore_ok"] = (sha256_file(work) == orig_work_sha)

                    all_ok = (
                        compat["pass1_ok"]
                        and compat["pass2_ok"]
                        and compat["cover_replace_ok"]
                        and compat["resources_preserved"]
                        and compat["backup_restore_ok"]
                        and compat["post_external_ok"]
                    )
                    compat["status"] = "pass" if all_ok else "fail"
                except (em.EpubError, ValueError) as exc:
                    compat["status"] = "safely_refused"
                    compat["reason"] = str(exc)[:240]
                except Exception as exc:
                    compat["status"] = "error"
                    compat["reason"] = f"{type(exc).__name__}: {exc}"[:240]
                    rec["issues"].append(compat["reason"])
                rec["compat"] = compat
                rec["timings_ms"]["compat"] = round((time.perf_counter() - tc0) * 1000, 2)

    rec["orig_sha_after_ok"] = (sha256_file(orig_path) == sha_before)
    rec["timings_ms"]["total"] = round((time.perf_counter() - t0) * 1000, 2)
    return rec


def summarize(records: list[dict[str, Any]], meta: dict[str, Any]) -> dict[str, Any]:
    by_fmt: dict[str, dict[str, Any]] = {}
    rule_totals = collections.Counter()
    native_status_totals = collections.Counter()
    compat_status_totals = collections.Counter()
    norm_status_totals = collections.Counter()
    timings_open, timings_nat, timings_norm, timings_compat = [], [], [], []
    unique_works = set()
    originals = derivatives = holdout_n = 0
    sha_before_ok = sha_after_ok = 0

    for r in records:
        fmt = r["format"]
        unique_works.add(str(r.get("work_id") or r["doc_id"]))
        if r.get("original_or_derivative") == "original":
            originals += 1
        else:
            derivatives += 1
        if r.get("is_holdout"):
            holdout_n += 1
        if r.get("orig_sha_before_ok"):
            sha_before_ok += 1
        if r.get("orig_sha_after_ok"):
            sha_after_ok += 1

        fb = by_fmt.setdefault(
            fmt,
            {
                "total": 0,
                "originals": 0,
                "derivatives": 0,
                "native_status": collections.Counter(),
                "native_errors": 0,
                "native_warnings": 0,
                "native_advisories": 0,
                "external_valid": 0,
                "external_invalid": 0,
                "external_unavailable_or_error": 0,
                "both_flagged": 0,
                "native_only_flagged": 0,
                "external_only_flagged": 0,
                "compat_status": collections.Counter(),
                "pass1_ok": 0,
                "pass2_ok": 0,
                "cover_replace_tested": 0,
                "cover_replace_ok": 0,
                "resources_preserved": 0,
                "backup_restore_ok": 0,
                "new_epubcheck_regressions": 0,
                "norm_analyzed": 0,
                "norm_std_proposals": 0,
                "norm_adv_proposals": 0,
                "norm_idempotent_ok": 0,
            },
        )
        fb["total"] += 1
        if r.get("original_or_derivative") == "original":
            fb["originals"] += 1
        else:
            fb["derivatives"] += 1

        nat = r.get("native") or {}
        if nat:
            st = nat.get("status", "unknown")
            fb["native_status"][st] += 1
            native_status_totals[st] += 1
            fb["native_errors"] += int(nat.get("errors", 0))
            fb["native_warnings"] += int(nat.get("warnings", 0))
            fb["native_advisories"] += int(nat.get("advisories", 0))

        ext = r.get("external") or {}
        if ext:
            nat_flagged = bool(nat.get("errors", 0) or not nat.get("complete", True))
            ext_flagged = False
            if ext.get("validator") == "epubcheck":
                if not ext.get("ok"):
                    fb["external_unavailable_or_error"] += 1
                else:
                    ec_err = int(ext["counts"].get("FATAL", 0)) + int(ext["counts"].get("ERROR", 0))
                    if ec_err == 0:
                        fb["external_valid"] += 1
                    else:
                        fb["external_invalid"] += 1
                        ext_flagged = True
                    if nat_flagged and ext_flagged:
                        fb["both_flagged"] += 1
                    elif nat_flagged and not ext_flagged:
                        fb["native_only_flagged"] += 1
                    elif ext_flagged and not nat_flagged:
                        fb["external_only_flagged"] += 1
            elif ext.get("validator") in ("FictionBook.xsd", "ComicInfo.xsd"):
                if not ext.get("ok"):
                    fb["external_unavailable_or_error"] += 1
                elif ext.get("valid"):
                    fb["external_valid"] += 1
                else:
                    fb["external_invalid"] += 1
                    ext_flagged = True
                if ext.get("ok"):
                    if nat_flagged and ext_flagged:
                        fb["both_flagged"] += 1
                    elif nat_flagged and not ext_flagged:
                        fb["native_only_flagged"] += 1
                    elif ext_flagged and not nat_flagged:
                        fb["external_only_flagged"] += 1
            elif ext.get("validator") == "pypdf":
                if ext.get("ok") and not ext.get("encrypted"):
                    fb["external_valid"] += 1
                else:
                    fb["external_invalid"] += 1

        nm_r = r.get("normalize") or {}
        if nm_r:
            nst = nm_r.get("status", "unknown")
            norm_status_totals[nst] += 1
            if nst == "analyzed":
                fb["norm_analyzed"] += 1
                fb["norm_std_proposals"] += int(nm_r.get("std_proposals", 0))
                fb["norm_adv_proposals"] += int(nm_r.get("adv_proposals", 0))
                if nm_r.get("idempotent_ok"):
                    fb["norm_idempotent_ok"] += 1
                for rk, rv in (nm_r.get("rule_counts") or {}).items():
                    rule_totals[rk] += rv

        cm = r.get("compat") or {}
        if cm:
            cst = cm.get("status", "unknown")
            fb["compat_status"][cst] += 1
            compat_status_totals[cst] += 1
            if cm.get("pass1_ok"):
                fb["pass1_ok"] += 1
            if cm.get("pass2_ok"):
                fb["pass2_ok"] += 1
            if cm.get("cover_replace_tested"):
                fb["cover_replace_tested"] += 1
                if cm.get("cover_replace_ok"):
                    fb["cover_replace_ok"] += 1
            if cm.get("resources_preserved"):
                fb["resources_preserved"] += 1
            if cm.get("backup_restore_ok"):
                fb["backup_restore_ok"] += 1
            fb["new_epubcheck_regressions"] += int(cm.get("new_epubcheck_regressions", 0))

        tm = r.get("timings_ms") or {}
        if "open" in tm:
            timings_open.append(tm["open"])
        if "native_validate" in tm:
            timings_nat.append(tm["native_validate"])
        if "normalize" in tm:
            timings_norm.append(tm["normalize"])
        if "compat" in tm:
            timings_compat.append(tm["compat"])

    for fmt_d in by_fmt.values():
        fmt_d["native_status"] = dict(fmt_d["native_status"])
        fmt_d["compat_status"] = dict(fmt_d["compat_status"])

    def _stats(vals):
        if not vals:
            return {}
        s = sorted(vals)
        return {
            "count": len(s),
            "total_s": round(sum(s) / 1000.0, 2),
            "median_ms": round(s[len(s) // 2], 2),
            "p95_ms": round(s[min(len(s) - 1, int(len(s) * 0.95))], 2),
            "max_ms": round(s[-1], 2),
        }

    return {
        "meta": meta,
        "totals": {
            "documents": len(records),
            "unique_works": len(unique_works),
            "originals": originals,
            "derivatives": derivatives,
            "holdout_documents": holdout_n,
            "orig_sha_before_ok": sha_before_ok,
            "orig_sha_after_ok": sha_after_ok,
            "native_status": dict(native_status_totals),
            "compat_status": dict(compat_status_totals),
            "norm_status": dict(norm_status_totals),
            "top_norm_rules": rule_totals.most_common(20),
        },
        "timings": {
            "open": _stats(timings_open),
            "native_validate": _stats(timings_nat),
            "normalize": _stats(timings_norm),
            "compat": _stats(timings_compat),
        },
        "by_format": by_fmt,
    }


def render_markdown(summary: dict[str, Any]) -> str:
    m = summary["meta"]
    t = summary["totals"]
    lines = [
        f"# Real-World Corpus Audit Summary (Tier {m['tier']}, Mode {m['mode']})",
        "",
        f"- **Timestamp (UTC):** `{m['timestamp_utc']}`",
        f"- **Git commit:** `{m['git_commit']}`",
        f"- **OS / Python:** `{m['os']}` / `Python {m['python_version']}`",
        f"- **Native Validator:** `document_audit {m['native_validator_version']}`",
        f"- **EPUBCheck:** `{m['epubcheck_version']}`",
        f"- **Total runtime:** `{m['elapsed_s']}s` (`{m['workers']}` workers)",
        f"- **Documents:** **{t['documents']}** (`{t['originals']}` originals, `{t['derivatives']}` repackaged derivatives, `{t['unique_works']}` unique works, `{t['holdout_documents']}` holdout docs)",
        f"- **Original SHA-256 Integrity:** before **{t['orig_sha_before_ok']}/{t['documents']}**, after **{t['orig_sha_after_ok']}/{t['documents']}**",
        f"- **Native Status Totals:** `{t['native_status']}`",
        f"- **Compat Status Totals:** `{t['compat_status']}`",
        f"- **Normalization Status Totals:** `{t['norm_status']}`",
        "",
        "## Per-Format Breakdown",
        "",
        "| Format | Total | Orig/Deriv | Native Status | Ext Valid/Invalid | Both/NatOnly/ExtOnly | Compat Pass/Refused/Fail | New EC Reg | Norm Analyzed (Adv Prop) |",
        "|---|---:|---:|---|---:|---:|---|---:|---:|",
    ]
    for fmt in sorted(summary["by_format"]):
        f = summary["by_format"][fmt]
        cs = f["compat_status"]
        lines.append(
            f"| `{fmt}` | {f['total']} | {f['originals']}/{f['derivatives']} | "
            f"`{f['native_status']}` | {f['external_valid']}/{f['external_invalid']} | "
            f"{f['both_flagged']}/{f['native_only_flagged']}/{f['external_only_flagged']} | "
            f"{cs.get('pass', 0)}/{cs.get('safely_refused', 0)}/{cs.get('fail', 0) + cs.get('error', 0)} | "
            f"{f['new_epubcheck_regressions']} | {f['norm_analyzed']} ({f['norm_adv_proposals']}) |"
        )
    lines.extend(["", "## Timings", "```json", json.dumps(summary["timings"], indent=2), "```"])
    return "\n".join(lines) + "\n"


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--corpus-dir", required=True, type=Path)
    ap.add_argument("--tier", default="T0", choices=("T0", "T1", "T2", "T3", "T4"))
    ap.add_argument("--format", default=None, help="Optional comma-separated format filter (e.g. EPUB2,EPUB3)")
    ap.add_argument("--mode", default="all", choices=("baseline", "compare", "normalize", "compat", "all"))
    ap.add_argument("--epubcheck-jar", default=None)
    ap.add_argument("--fb2-xsd", default=None, type=Path)
    ap.add_argument("--comic-xsd", default=None, type=Path)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--skip-post-epubcheck", action="store_true")
    ap.add_argument("--output-dir", required=True, type=Path)
    args = ap.parse_args()

    out_dir = args.output_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    jsonl_path = out_dir / "private_corpus_results.jsonl"

    jar = None
    ec_ver = "unavailable"
    try:
        jar = discover_epubcheck_jar(args.epubcheck_jar)
        cp = subprocess.run(["java", "-jar", str(jar), "--version"], capture_output=True, text=True, timeout=20)
        ec_ver = (cp.stdout or cp.stderr or "").strip().splitlines()[0]
    except Exception:
        jar = None

    fb2_xsd = args.fb2_xsd.resolve() if args.fb2_xsd and args.fb2_xsd.is_file() else None
    comic_xsd = args.comic_xsd.resolve() if args.comic_xsd and args.comic_xsd.is_file() else None
    schemas = _SchemaBank(fb2_xsd, comic_xsd)

    all_rows = load_catalog_rows(args.corpus_dir.resolve())
    selected, holdout_works = select_tier_rows(all_rows, args.tier, fmt_filter=args.format)

    done_map: dict[str, dict[str, Any]] = {}
    if args.resume and jsonl_path.is_file():
        for line in jsonl_path.read_text("utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
                done_map[str(obj["doc_id"])] = obj
            except Exception:
                pass

    pending = [r for r in selected if str(r["doc_id"]) not in done_map]
    print(
        f"Corpus Audit | Tier={args.tier} Mode={args.mode} | Selected={len(selected)} "
        f"Pending={len(pending)} Workers={args.workers} | EPUBCheck={ec_ver}"
    )

    t0 = time.perf_counter()
    lock = threading.Lock()
    completed_n = len(done_map)
    total_n = len(selected)

    with jsonl_path.open("a" if args.resume else "w", encoding="utf-8") as jf:
        def _work(row):
            wid = str(row.get("work_id") or row["doc_id"])
            return audit_one_document(
                row,
                args.corpus_dir.resolve(),
                mode=args.mode,
                epubcheck_jar=jar,
                schemas=schemas,
                is_holdout=(wid in holdout_works),
                run_epubcheck_on_edit=(not args.skip_post_epubcheck),
            )

        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
            futs = [pool.submit(_work, r) for r in pending]
            for fut in concurrent.futures.as_completed(futs):
                rec = fut.result()
                with lock:
                    done_map[str(rec["doc_id"])] = rec
                    jf.write(json.dumps(rec, ensure_ascii=False) + "\n")
                    jf.flush()
                    completed_n += 1
                    if completed_n % 25 == 0 or completed_n == total_n:
                        elapsed = time.perf_counter() - t0
                        print(
                            f"  [{completed_n}/{total_n}] fmt={rec['format']} "
                            f"nat={rec.get('native', {}).get('status', '-')} "
                            f"compat={rec.get('compat', {}).get('status', '-')} "
                            f"elapsed={elapsed:.1f}s",
                            flush=True,
                        )

    ordered = [done_map[str(r["doc_id"])] for r in selected if str(r["doc_id"]) in done_map]
    git_commit = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"], capture_output=True, text=True
    ).stdout.strip()
    meta = {
        "tier": args.tier,
        "mode": args.mode,
        "format_filter": args.format or "",
        "timestamp_utc": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "git_commit": git_commit,
        "python_version": platform.python_version(),
        "os": f"{platform.system()} {platform.release()} ({platform.machine()})",
        "native_validator_version": document_audit.VERSION,
        "epubcheck_version": ec_ver,
        "fb2_xsd": str(fb2_xsd.name) if fb2_xsd else "unavailable",
        "comic_xsd": str(comic_xsd.name) if comic_xsd else "unavailable",
        "workers": args.workers,
        "elapsed_s": round(time.perf_counter() - t0, 2),
    }
    summary = summarize(ordered, meta)
    (out_dir / "anonymized_corpus_summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False), "utf-8"
    )
    (out_dir / "anonymized_corpus_summary.md").write_text(render_markdown(summary), "utf-8")
    print(f"Audit complete in {meta['elapsed_s']}s. Summary: {out_dir / 'anonymized_corpus_summary.md'}")


if __name__ == "__main__":
    main()
