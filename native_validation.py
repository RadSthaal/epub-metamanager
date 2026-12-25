"""Unified read-only document validation adapter for EPUB MetaManager.

Integrates Native Document Audit (document_audit / epub_audit) directly via Python API
alongside optional official W3C EPUBCheck CLI execution for EPUB files, while keeping
diagnostic namespaces strictly distinct (native.* vs epubcheck.*) and never presenting
incomplete, cancelled, unavailable, or unsupported checks as passed.
"""

from __future__ import annotations

import concurrent.futures
from contextlib import contextmanager
from contextvars import ContextVar
import json
import os
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable

import document_audit

SUPPORTED_NATIVE_FORMATS = tuple(document_audit.FORMATS)  # epub, fb2.*, fbz, cbz, cbt, cb7, cbr
FUTURE_UNSUPPORTED_EXTENSIONS = (".mobi", ".azw3")
NATIVE_LIMITATIONS_NOTE = (
    "Native Document Audit checks EPUB 2/3, FB2/FB2.ZIP/FBZ/FB2.GZ/FB2.BZ2/FB2.XZ, CBZ, and CBT read-only, "
    "plus CB7 and CBR when the optional libarchive/bsdtar backend is available. "
    "PDF native validation is not supported, and MOBI/AZW3 are unsupported formats. "
    "Native validation does not claim complete W3C EPUBCheck or full XSD schema equivalence."
)


def _path_and_label(item) -> tuple[Path, str, str]:
    """Return (path, display_name, detected_format_label) for a Book/document or Path."""
    if hasattr(item, "path"):
        p = Path(item.path)
        name = p.name
        fmt_id = getattr(getattr(item, "capabilities", None), "format_id", "") or ""
        if fmt_id == "epub":
            ver = str(getattr(item, "version", "") or "")
            return p, name, "EPUB3" if ver.startswith("3") else "EPUB2"
        if fmt_id == "pdf":
            return p, name, "PDF"
    else:
        p = Path(item)
        name = p.name
    low = name.lower()
    for compound, label in (
        (".fb2.zip", "FB2.ZIP"),
        (".fb2.gz", "FB2.GZ"),
        (".fb2.bz2", "FB2.BZ2"),
        (".fb2.xz", "FB2.XZ"),
    ):
        if low.endswith(compound):
            return p, name, label
    ext = p.suffix.lower()
    mapping = {
        ".epub": "EPUB",
        ".pdf": "PDF",
        ".fb2": "FB2",
        ".fbz": "FBZ",
        ".cbz": "CBZ",
        ".cbt": "CBT",
        ".cbr": "CBR",
        ".cb7": "CB7",
        ".mobi": "MOBI",
        ".azw3": "AZW3",
    }
    return p, name, mapping.get(ext, ext.lstrip(".").upper() or "UNKNOWN")


def native_format_for_path(path: Path) -> str | None:
    """Return document_audit format token for a supported native format, else None."""
    low = path.name.lower()
    for fmt in SUPPORTED_NATIVE_FORMATS:
        if low.endswith("." + fmt):
            return fmt
    return None


def available_engines_for_format(fmt_label: str, epubcheck_configured: bool = False) -> tuple[str, ...]:
    """Return available validation engine IDs for a detected format label."""
    up = (fmt_label or "").upper()
    engines = []
    if up in ("EPUB", "EPUB2", "EPUB3", "FB2", "FB2.ZIP", "FBZ", "FB2.GZ", "FB2.BZ2", "FB2.XZ", "CBZ", "CBT", "CB7", "CBR"):
        engines.append("native")
    if up in ("EPUB", "EPUB2", "EPUB3") and epubcheck_configured:
        engines.append("epubcheck")
    return tuple(engines)


@dataclass(frozen=True)
class ValidationDiagnostic:
    document_name: str
    document_path: str
    format_label: str
    engine: str  # 'native' | 'epubcheck'
    validator: str
    validator_version: str
    id: str
    severity: str  # 'fatal' | 'error' | 'warning' | 'info'
    kind: str  # 'violation' | 'advisory' | 'limitation' | 'official'
    category: str
    resource: str
    line: int | None
    column: int | None
    message: str
    specification: str
    suggestion: str


@dataclass(frozen=True)
class DocumentValidationOutcome:
    document_name: str
    document_path: str
    format_label: str
    engine: str
    validator: str
    validator_version: str
    status: str  # completed | completed_with_findings | incomplete | resource_limit | cancelled | unsupported | unavailable | validator_error
    complete: bool
    cancelled: bool
    elapsed_ms: float
    errors: int
    warnings: int
    advisories: int
    limitations: tuple[str, ...]
    diagnostics: tuple[ValidationDiagnostic, ...]
    summary: str
    protection: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ValidationBatchReport:
    engine_mode: str
    outcomes: tuple[DocumentValidationOutcome, ...]
    cancelled: bool
    elapsed_ms: float
    limitations_note: str = NATIVE_LIMITATIONS_NOTE

    def counts_by_status(self) -> dict[str, int]:
        counts = {
            "completed": 0,
            "completed_with_findings": 0,
            "incomplete": 0,
            "resource_limit": 0,
            "cancelled": 0,
            "unsupported": 0,
            "unavailable": 0,
            "validator_error": 0,
        }
        for o in self.outcomes:
            counts[o.status] = counts.get(o.status, 0) + 1
        return counts

    def totals(self) -> dict[str, int]:
        return {
            "outcomes": len(self.outcomes),
            "errors": sum(o.errors for o in self.outcomes),
            "warnings": sum(o.warnings for o in self.outcomes),
            "advisories": sum(o.advisories for o in self.outcomes),
            **self.counts_by_status(),
        }

    def all_diagnostics(self) -> list[ValidationDiagnostic]:
        out: list[ValidationDiagnostic] = []
        for o in self.outcomes:
            out.extend(o.diagnostics)
        return out

    def to_dict(self) -> dict[str, Any]:
        return {
            "engine_mode": self.engine_mode,
            "cancelled": self.cancelled,
            "elapsed_ms": self.elapsed_ms,
            "limitations_note": self.limitations_note,
            "totals": self.totals(),
            "outcomes": [o.to_dict() for o in self.outcomes],
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, ensure_ascii=False)

    def to_text(self) -> str:
        t = self.totals()
        lines = [
            f"EPUB MetaManager Document Validation Report (engine={self.engine_mode})",
            f"Outcomes: {t['outcomes']} | Completed: {t['completed']} | With findings: {t['completed_with_findings']} | "
            f"Incomplete: {t['incomplete']} | Resource limit: {t['resource_limit']} | Cancelled: {t['cancelled']} | "
            f"Unsupported: {t['unsupported']} | Unavailable: {t['unavailable']} | Validator errors: {t['validator_error']}",
            f"Diagnostics: {t['errors']} error(s), {t['warnings']} warning(s), {t['advisories']} advisory(s) | "
            f"Elapsed: {self.elapsed_ms:.1f} ms",
            f"Scope note: {self.limitations_note}",
            "",
        ]
        for o in self.outcomes:
            lines.append(
                f"[{o.status.upper()}] {o.document_name} ({o.format_label}) — "
                f"{o.validator} {o.validator_version} ({o.elapsed_ms:.1f} ms): {o.summary}"
            )
            if o.protection:
                lines.append(
                    f"  Protection: {o.protection.get('summary', '')} "
                    f"[{o.protection.get('status', 'inconclusive')}/{o.protection.get('confidence', 'inconclusive')}]"
                )
            for d in o.diagnostics:
                loc = d.resource or "(archive)"
                if d.line:
                    loc += f":{d.line}:{d.column or 1}"
                lines.append(f"  {d.severity.upper()} {d.id} [{d.kind}] {loc} — {d.message}")
                if d.specification:
                    lines.append(f"    Ref: {d.specification}")
                if d.suggestion:
                    lines.append(f"    Suggestion: {d.suggestion}")
        return "\n".join(lines)


def _protection_dict(path: Path) -> dict[str, Any] | None:
    try:
        import document_protection
        return document_protection.analyze_protection(path).to_dict()
    except Exception:
        return None


def _run_native_one(
    path: Path,
    name: str,
    fmt_label: str,
    *,
    limits: document_audit.Limits | None = None,
    cancel_event: threading.Event | None = None,
    progress_cb: Callable[[str, int, int], None] | None = None,
) -> DocumentValidationOutcome:
    t0 = time.perf_counter()
    if cancel_event is not None and cancel_event.is_set():
        return DocumentValidationOutcome(
            document_name=name,
            document_path=str(path),
            format_label=fmt_label,
            engine="native",
            validator="native.document_audit",
            validator_version=document_audit.VERSION,
            status="cancelled",
            complete=False,
            cancelled=True,
            elapsed_ms=0.0,
            errors=0,
            warnings=0,
            advisories=0,
            limitations=(),
            diagnostics=(),
            summary="Validation cancelled before start.",
        )

    native_fmt = native_format_for_path(path)
    if native_fmt is None:
        reason = (
            "Native PDF validation is not supported in this version."
            if fmt_label == "PDF"
            else f"Unsupported format for native validation ({fmt_label})."
        )
        return DocumentValidationOutcome(
            document_name=name,
            document_path=str(path),
            format_label=fmt_label,
            engine="native",
            validator="native.document_audit",
            validator_version=document_audit.VERSION,
            status="unsupported",
            complete=False,
            cancelled=False,
            elapsed_ms=round((time.perf_counter() - t0) * 1000, 3),
            errors=0,
            warnings=0,
            advisories=0,
            limitations=(reason,),
            diagnostics=(),
            summary=reason,
            protection=_protection_dict(path),
        )

    try:
        res = document_audit.validate(
            path,
            fmt=native_fmt,
            limits=limits or document_audit.DEFAULT,
            progress=progress_cb,
            cancel=(cancel_event.is_set if cancel_event is not None else None),
        )
    except Exception as exc:
        elapsed = round((time.perf_counter() - t0) * 1000, 3)
        return DocumentValidationOutcome(
            document_name=name,
            document_path=str(path),
            format_label=fmt_label,
            engine="native",
            validator="native.document_audit",
            validator_version=document_audit.VERSION,
            status="validator_error",
            complete=False,
            cancelled=False,
            elapsed_ms=elapsed,
            errors=1,
            warnings=0,
            advisories=0,
            limitations=(),
            diagnostics=(
                ValidationDiagnostic(
                    document_name=name,
                    document_path=str(path),
                    format_label=fmt_label,
                    engine="native",
                    validator="native.document_audit",
                    validator_version=document_audit.VERSION,
                    id="native.engine.internal",
                    severity="error",
                    kind="limitation",
                    category="engine",
                    resource="",
                    line=None,
                    column=None,
                    message=f"Internal native validator error: {exc}",
                    specification="",
                    suggestion="",
                ),
            ),
            summary=f"Internal validator error: {exc}",
            protection=_protection_dict(path),
        )

    diags = tuple(
        ValidationDiagnostic(
            document_name=name,
            document_path=str(path),
            format_label=fmt_label,
            engine="native",
            validator=res.validator,
            validator_version=document_audit.VERSION,
            id=d.id,
            severity=d.severity,
            kind=d.kind,
            category=d.category,
            resource=d.resource or "",
            line=d.line,
            column=d.column,
            message=d.message,
            specification=d.specification or "",
            suggestion=d.suggestion or "",
        )
        for d in res.diagnostics
    )
    n_err = sum(1 for d in diags if d.severity in ("fatal", "error"))
    n_warn = sum(1 for d in diags if d.severity == "warning")
    n_adv = sum(1 for d in diags if d.kind == "advisory")

    if res.cancelled:
        status = "cancelled"
        summary = "Validation cancelled."
    elif not res.complete:
        has_unavailable = any(d.id.endswith(".backend_unavailable") for d in diags)
        has_limit = res.report.truncated or any(
            ".limit." in d.id or d.id.startswith("native.limit.") for d in diags
        )
        if has_unavailable:
            status = "unavailable"
            summary = next((d.message for d in diags if d.id.endswith(".backend_unavailable")), "Optional backend unavailable.")
        elif has_limit:
            status = "resource_limit"
            summary = f"Stopped at resource limit ({len(diags)} finding(s))."
        else:
            status = "incomplete"
            summary = f"Validation incomplete ({len(diags)} finding(s))."
    elif diags:
        status = "completed_with_findings"
        summary = f"Completed with {n_err} error(s), {n_warn} warning(s), {n_adv} advisory(s)."
    else:
        status = "completed"
        summary = "Completed with no findings."

    return DocumentValidationOutcome(
        document_name=name,
        document_path=str(path),
        format_label=fmt_label,
        engine="native",
        validator=res.validator,
        validator_version=document_audit.VERSION,
        status=status,
        complete=bool(res.complete),
        cancelled=bool(res.cancelled),
        elapsed_ms=res.elapsed_ms,
        errors=n_err,
        warnings=n_warn,
        advisories=n_adv,
        limitations=tuple(res.limitations),
        diagnostics=diags,
        summary=summary,
        protection=_protection_dict(path),
    )


def _run_epubcheck_one(
    path: Path,
    name: str,
    fmt_label: str,
    *,
    epubcheck_jar: str = "",
    java_path: str = "java",
    cancel_event: threading.Event | None = None,
    epubcheck_runner: Callable[..., dict[str, Any]] | None = None,
) -> DocumentValidationOutcome:
    t0 = time.perf_counter()
    if cancel_event is not None and cancel_event.is_set():
        return DocumentValidationOutcome(
            document_name=name,
            document_path=str(path),
            format_label=fmt_label,
            engine="epubcheck",
            validator="official.epubcheck",
            validator_version="",
            status="cancelled",
            complete=False,
            cancelled=True,
            elapsed_ms=0.0,
            errors=0,
            warnings=0,
            advisories=0,
            limitations=(),
            diagnostics=(),
            summary="EPUBCheck cancelled before start.",
        )

    if not path.name.lower().endswith(".epub"):
        msg = f"Official EPUBCheck supports EPUB files only ({fmt_label} is not supported)."
        return DocumentValidationOutcome(
            document_name=name,
            document_path=str(path),
            format_label=fmt_label,
            engine="epubcheck",
            validator="official.epubcheck",
            validator_version="",
            status="unsupported",
            complete=False,
            cancelled=False,
            elapsed_ms=round((time.perf_counter() - t0) * 1000, 3),
            errors=0,
            warnings=0,
            advisories=0,
            limitations=(msg,),
            diagnostics=(),
            summary=msg,
            protection=_protection_dict(path),
        )

    jar = str(epubcheck_jar or "").strip()
    if not jar or not Path(jar).is_file():
        msg = "Official EPUBCheck JAR is not configured or not found."
        return DocumentValidationOutcome(
            document_name=name,
            document_path=str(path),
            format_label=fmt_label,
            engine="epubcheck",
            validator="official.epubcheck",
            validator_version="",
            status="unavailable",
            complete=False,
            cancelled=False,
            elapsed_ms=round((time.perf_counter() - t0) * 1000, 3),
            errors=0,
            warnings=0,
            advisories=0,
            limitations=(msg,),
            diagnostics=(),
            summary=msg,
            protection=_protection_dict(path),
        )

    if epubcheck_runner is None:
        from dialogs import run_epubcheck_cli as epubcheck_runner

    res = epubcheck_runner(path, jar, java_path=java_path or "java", cancel_event=cancel_event)
    elapsed = round((time.perf_counter() - t0) * 1000, 3)
    ver = str(res.get("tool_version") or res.get("version") or "external")

    if res.get("cancelled"):
        return DocumentValidationOutcome(
            document_name=name,
            document_path=str(path),
            format_label=fmt_label,
            engine="epubcheck",
            validator="official.epubcheck",
            validator_version=ver,
            status="cancelled",
            complete=False,
            cancelled=True,
            elapsed_ms=elapsed,
            errors=0,
            warnings=0,
            advisories=0,
            limitations=(),
            diagnostics=(),
            summary="EPUBCheck cancelled.",
        )

    if not res.get("ok"):
        err_msg = str(res.get("error") or "EPUBCheck execution failed.")
        return DocumentValidationOutcome(
            document_name=name,
            document_path=str(path),
            format_label=fmt_label,
            engine="epubcheck",
            validator="official.epubcheck",
            validator_version=ver,
            status="validator_error",
            complete=False,
            cancelled=False,
            elapsed_ms=elapsed,
            errors=1,
            warnings=0,
            advisories=0,
            limitations=(),
            diagnostics=(
                ValidationDiagnostic(
                    document_name=name,
                    document_path=str(path),
                    format_label=fmt_label,
                    engine="epubcheck",
                    validator="official.epubcheck",
                    validator_version=ver,
                    id="epubcheck.EXEC_ERROR",
                    severity="error",
                    kind="limitation",
                    category="engine",
                    resource="",
                    line=None,
                    column=None,
                    message=err_msg,
                    specification="",
                    suggestion="",
                ),
            ),
            summary=err_msg,
            protection=_protection_dict(path),
        )

    def _parse_int(val):
        try:
            n = int(val)
            return n if n > 0 else None
        except (TypeError, ValueError):
            return None

    diags = []
    raw_items = res.get("diagnostics") if "diagnostics" in res else (res.get("items") or ())
    for item in raw_items or ():
        if not isinstance(item, dict):
            continue
        sev = str(item.get("severity") or "INFO").lower()
        if sev not in ("fatal", "error", "warning", "info"):
            sev = "info"
        raw_id = str(item.get("code") or item.get("id") or "UNKNOWN")
        ec_id = raw_id if raw_id.startswith("epubcheck.") else f"epubcheck.{raw_id}"
        res_raw = str(item.get("path") or item.get("resource") or "")
        line_num = _parse_int(item.get("line"))
        col_num = _parse_int(item.get("column"))
        # Fallback: parse trailing :line or :line:col embedded in resource string when line/column absent
        if line_num is None and ":" in res_raw and not res_raw.startswith("("):
            parts = res_raw.rsplit(":", 2)
            if len(parts) == 3 and parts[1].isdigit() and parts[2].isdigit():
                res_raw = parts[0]
                line_num = int(parts[1])
                col_num = int(parts[2])
            else:
                parts2 = res_raw.rsplit(":", 1)
                if len(parts2) == 2 and parts2[1].isdigit():
                    res_raw = parts2[0]
                    line_num = int(parts2[1])
        diags.append(
            ValidationDiagnostic(
                document_name=name,
                document_path=str(path),
                format_label=fmt_label,
                engine="epubcheck",
                validator="official.epubcheck",
                validator_version=ver,
                id=ec_id,
                severity=sev,
                kind="official",
                category="epubcheck",
                resource=res_raw,
                line=line_num,
                column=col_num,
                message=str(item.get("message") or ""),
                specification="https://www.w3.org/publishing/epubcheck/",
                suggestion="",
            )
        )
    diags_t = tuple(diags)
    counts = res.get("counts") or {}
    n_err = int(counts.get("FATAL", 0)) + int(counts.get("ERROR", 0))
    n_warn = int(counts.get("WARNING", 0))
    n_adv = int(counts.get("INFO", 0)) + int(counts.get("USAGE", 0))
    if diags_t or n_err or n_warn:
        status = "completed_with_findings"
        summary = f"EPUBCheck completed: {n_err} fatal/error(s), {n_warn} warning(s)."
    else:
        status = "completed"
        summary = "EPUBCheck completed with no errors or warnings."

    return DocumentValidationOutcome(
        document_name=name,
        document_path=str(path),
        format_label=fmt_label,
        engine="epubcheck",
        validator="official.epubcheck",
        validator_version=ver,
        status=status,
        complete=True,
        cancelled=False,
        elapsed_ms=elapsed,
        errors=n_err,
        warnings=n_warn,
        advisories=n_adv,
        limitations=("Official W3C EPUBCheck external CLI validation.",),
        diagnostics=diags_t,
        summary=summary,
        protection=_protection_dict(path),
    )


def validate_single_document(
    item,
    *,
    engine: str = "native",
    epubcheck_jar: str = "",
    java_path: str = "java",
    limits: document_audit.Limits | None = None,
    cancel_event: threading.Event | None = None,
    progress_cb: Callable[[str, int, int], None] | None = None,
    epubcheck_runner: Callable[..., dict[str, Any]] | None = None,
) -> list[DocumentValidationOutcome]:
    """Validate one document (Book/adapter or Path) read-only using native, epubcheck, or both."""
    if engine not in ("native", "epubcheck", "both"):
        raise ValueError(f"Unsupported validation engine mode: {engine!r}")
    path, name, fmt_label = _path_and_label(item)
    outcomes: list[DocumentValidationOutcome] = []
    if engine in ("native", "both"):
        outcomes.append(
            _run_native_one(
                path,
                name,
                fmt_label,
                limits=limits,
                cancel_event=cancel_event,
                progress_cb=progress_cb,
            )
        )
    if engine in ("epubcheck", "both"):
        if cancel_event is not None and cancel_event.is_set():
            outcomes.append(
                _run_epubcheck_one(
                    path,
                    name,
                    fmt_label,
                    epubcheck_jar=epubcheck_jar,
                    java_path=java_path,
                    cancel_event=cancel_event,
                    epubcheck_runner=epubcheck_runner,
                )
            )
        else:
            outcomes.append(
                _run_epubcheck_one(
                    path,
                    name,
                    fmt_label,
                    epubcheck_jar=epubcheck_jar,
                    java_path=java_path,
                    cancel_event=cancel_event,
                    epubcheck_runner=epubcheck_runner,
                )
            )
    return outcomes


def validate_documents(
    items,
    *,
    engine: str = "native",
    epubcheck_jar: str = "",
    java_path: str = "java",
    limits: document_audit.Limits | None = None,
    max_workers: int | None = None,
    cancel_event: threading.Event | None = None,
    progress_cb: Callable[[int, int, str], None] | None = None,
    epubcheck_runner: Callable[..., dict[str, Any]] | None = None,
) -> ValidationBatchReport:
    """Validate multiple documents read-only with bounded worker concurrency and cancellation."""
    if engine not in ("native", "epubcheck", "both"):
        raise ValueError(f"Unsupported validation engine mode: {engine!r}")
    seq = list(items)
    t0 = time.perf_counter()
    total = len(seq)
    if total == 0:
        return ValidationBatchReport(engine, (), False, 0.0)

    workers = max_workers if max_workers is not None else min(4, max(1, os.cpu_count() or 2))
    workers = max(1, min(int(workers), 8, total))

    results: list[list[DocumentValidationOutcome] | None] = [None] * total
    done_count = 0
    done_lock = threading.Lock()

    def _run_idx(idx: int, item):
        nonlocal done_count
        _, name, _ = _path_and_label(item)
        out = validate_single_document(
            item,
            engine=engine,
            epubcheck_jar=epubcheck_jar,
            java_path=java_path,
            limits=limits,
            cancel_event=cancel_event,
            epubcheck_runner=epubcheck_runner,
        )
        with done_lock:
            done_count += 1
            cur = done_count
        if progress_cb is not None:
            progress_cb(cur, total, name)
        return idx, out

    if workers == 1:
        for i, item in enumerate(seq):
            _, out = _run_idx(i, item)
            results[i] = out
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            futs = [pool.submit(_run_idx, i, item) for i, item in enumerate(seq)]
            for fut in concurrent.futures.as_completed(futs):
                idx, out = fut.result()
                results[idx] = out

    flat: list[DocumentValidationOutcome] = []
    for chunk in results:
        if chunk:
            flat.extend(chunk)
    was_cancelled = bool(cancel_event is not None and cancel_event.is_set()) or any(
        o.cancelled for o in flat
    )
    elapsed = round((time.perf_counter() - t0) * 1000, 3)
    return ValidationBatchReport(engine, tuple(flat), was_cancelled, elapsed)


def group_validation_diagnostics(
    diagnostics: list[ValidationDiagnostic] | tuple[ValidationDiagnostic, ...],
) -> list[dict[str, Any]]:
    """Group repeated diagnostics without altering any original diagnostic or count."""
    groups: dict[tuple[str, str, str, str, str, str, str], dict[str, Any]] = {}
    for d in diagnostics:
        key = (d.document_name, d.engine, d.validator, d.severity, d.kind, d.id, d.message)
        loc = d.resource + (f":{d.line}" if d.line else "")
        grp = groups.get(key)
        if grp is None:
            grp = {
                "document_name": d.document_name,
                "format_label": d.format_label,
                "engine": d.engine,
                "validator": d.validator,
                "validator_version": d.validator_version,
                "severity": d.severity,
                "kind": d.kind,
                "id": d.id,
                "message": d.message,
                "specification": d.specification,
                "suggestion": d.suggestion,
                "count": 0,
                "resources": [],
                "seen_resources": set(),
                "items": [],
            }
            groups[key] = grp
        grp["count"] += 1
        grp["items"].append(d)
        if loc and loc not in grp["seen_resources"]:
            grp["seen_resources"].add(loc)
            grp["resources"].append(loc)
    out: list[dict[str, Any]] = []
    for grp in groups.values():
        grp.pop("seen_resources", None)
        out.append(grp)
    return out


def summarize_validation_report(
    report: ValidationBatchReport,
    *,
    safe_repair_counts: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Build a concise, plain-language summary without altering diagnostic totals."""
    t = report.totals()
    engines_used = sorted({o.engine for o in report.outcomes})
    native_only = engines_used == ["native"]

    # Aggregate top repeated finding categories across all outcomes
    cat_counts: dict[tuple[str, str, str], int] = {}
    for d in report.all_diagnostics():
        k = (d.id, d.severity, d.message)
        cat_counts[k] = cat_counts.get(k, 0) + 1
    top_findings = [
        {"id": k[0], "severity": k[1], "message": k[2], "count": cnt}
        for k, cnt in sorted(cat_counts.items(), key=lambda kv: (-kv[1], kv[0][0]))[:5]
    ]

    repair_total = sum(safe_repair_counts.values()) if safe_repair_counts else 0
    status_parts = []
    for key, label in (
        ("completed", "completed"),
        ("completed_with_findings", "with findings"),
        ("incomplete", "incomplete"),
        ("resource_limit", "resource limit"),
        ("cancelled", "cancelled"),
        ("unsupported", "unsupported"),
        ("unavailable", "unavailable"),
        ("validator_error", "validator error"),
    ):
        if t.get(key, 0):
            status_parts.append(f"{t[key]} {label}")
    status_line = ", ".join(status_parts) if status_parts else "0 outcomes"

    lines = [
        f"Summary: {t['errors']} error(s), {t['warnings']} warning(s), {t['advisories']} advisory(s) "
        f"| Status: {status_line} ({report.elapsed_ms:.0f} ms)"
        + (" [CANCELLED]" if report.cancelled else ""),
    ]
    if safe_repair_counts is not None:
        if repair_total > 0:
            lines.append(
                f"Safe EPUB repairs available: {repair_total} proposal(s) across "
                f"{sum(1 for v in safe_repair_counts.values() if v > 0)} document(s). Click Repair EPUB… to review."
            )
        else:
            lines.append("Safe EPUB repairs available: 0 proposal(s) (non-repairable warnings/advisories are left untouched).")
    if top_findings:
        top_txt = "; ".join(f"{f['id']} ({f['count']}×)" for f in top_findings[:4])
        lines.append(f"Most common findings: {top_txt}")
    if native_only:
        lines.append("Note: Native Document Audit only — does not claim full W3C EPUBCheck specification compliance.")

    return {
        "totals": t,
        "native_only": native_only,
        "safe_repair_total": repair_total,
        "top_findings": top_findings,
        "text": "\n".join(lines),
    }


@dataclass(frozen=True)
class ValidationPolicy:
    """Shared pre-publication validation policy across mutations and restorations."""
    validate_native: bool = True
    require_epubcheck: bool = False
    epubcheck_jar: str = ""
    java_path: str = "java"

    @property
    def run_epubcheck(self) -> bool:
        return bool(self.require_epubcheck or self.epubcheck_jar)

    @property
    def enabled(self) -> bool:
        return bool(self.validate_native or self.run_epubcheck)

    @property
    def engine(self) -> str:
        if self.validate_native and self.run_epubcheck:
            return "both"
        return "epubcheck" if self.run_epubcheck else "native"


def resolve_validation_policy(
    *,
    validate_native: bool = True,
    require_epubcheck: bool = False,
    epubcheck_jar: str = "",
    java_path: str = "java",
    settings: dict[str, Any] | None = None,
    explicit_jar_key: bool = True,
) -> ValidationPolicy:
    """Resolve validation policy without ever silently downgrading required EPUBCheck."""
    req_ec = bool(require_epubcheck)
    jar_str = str(epubcheck_jar or "").strip()
    if req_ec and not jar_str and not explicit_jar_key and settings:
        jar_str = str(settings.get("epubcheck_jar") or "").strip()
    java_str = str(java_path or "").strip()
    if not java_str and settings:
        java_str = str(settings.get("java_path") or "").strip()
    java_str = java_str or "java"
    return ValidationPolicy(
        validate_native=bool(validate_native),
        require_epubcheck=req_ec,
        epubcheck_jar=jar_str,
        java_path=java_str,
    )


def validate_gate_outcomes(
    outcomes,
    policy: ValidationPolicy,
    *,
    stage: str,
    cancel_exc_factory: Callable[[str], Exception] | None = None,
):
    """Validate exact engine coverage, completion, and cancellation; return error-count Counter."""
    from collections import Counter
    import persistence as tx

    # Preserve cancellation classification even when outcome list is partial.
    for o in outcomes:
        if o.cancelled:
            msg = f"{stage} validation cancelled ({o.engine})."
            if cancel_exc_factory is not None:
                raise cancel_exc_factory(msg)
            raise tx.IntegrityError(msg)
    expected = ("native", "epubcheck") if policy.engine == "both" else (policy.engine,)
    if Counter(o.engine for o in outcomes) != Counter(expected):
        raise tx.IntegrityError(f"{stage} validation engine coverage mismatch.")
    errors: Counter[tuple[str, str, str, str]] = Counter()
    for o in outcomes:
        if not o.complete or o.status not in ("completed", "completed_with_findings"):
            raise tx.IntegrityError(
                f"{stage} validation did not complete ({o.engine}: {o.status} - {o.summary})."
            )
        for d in o.diagnostics:
            if d.severity in ("fatal", "error"):
                errors[(o.engine, d.id, d.resource, d.message)] += 1
    return errors


@dataclass(frozen=True)
class ValidatedCandidate:
    """Immutable SHA-256-bound evidence tying a completed validation run to one policy."""
    candidate_sha256: str
    policy: ValidationPolicy
    error_counts: tuple[tuple[tuple[str, str, str, str], int], ...] = ()

    def error_counter(self):
        from collections import Counter
        return Counter(dict(self.error_counts))


def validate_candidate_with_evidence(
    path: Path | str,
    policy: ValidationPolicy,
    *,
    stage: str,
    limits: document_audit.Limits | None = None,
    cancel_event: threading.Event | None = None,
    cancel_exc_factory: Callable[[str], Exception] | None = None,
) -> ValidatedCandidate:
    """Validate path under policy and return evidence bound to its exact SHA-256 digest."""
    import persistence as tx

    p = Path(path).resolve()
    snap = tx.Snapshot.read(p)
    errs = run_required_validation_gate(
        p, policy, stage=stage, limits=limits,
        cancel_event=cancel_event, cancel_exc_factory=cancel_exc_factory,
    )
    snap.verify()
    return ValidatedCandidate(
        candidate_sha256=snap.digest.hex(),
        policy=policy,
        error_counts=tuple(sorted(errs.items())),
    )


def verify_validated_candidate(
    evidence: ValidatedCandidate | None,
    candidate_snapshot: Any,
    required_policy: ValidationPolicy,
) -> None:
    """Fail closed unless evidence matches both the exact staged bytes and required policy."""
    import persistence as tx

    if evidence is None:
        raise tx.IntegrityError('Missing required final-candidate validation evidence.')
    if evidence.policy != required_policy:
        raise tx.IntegrityError('Validation evidence does not match the required validation policy.')
    if evidence.candidate_sha256 != candidate_snapshot.digest.hex():
        raise tx.IntegrityError('Candidate bytes changed after mandatory validation.')


# Scoped observations of completed gates; an operation result alone is not validation evidence.
_gate_observations: ContextVar = ContextVar("gate_observations", default=None)


@contextmanager
def observe_validation_gates():
    observations = []
    token = _gate_observations.set(observations)
    try:
        yield observations
    finally:
        _gate_observations.reset(token)


def run_required_validation_gate(
    path: Path | str,
    policy: ValidationPolicy,
    *,
    stage: str,
    limits: document_audit.Limits | None = None,
    cancel_event: threading.Event | None = None,
    cancel_exc_factory: Callable[[str], Exception] | None = None,
):
    """Run baseline or candidate validation under policy; raise IntegrityError on any failure."""
    from collections import Counter
    import persistence as tx

    if policy.require_epubcheck and not policy.epubcheck_jar:
        raise tx.IntegrityError(
            f"{stage} validation failed (epubcheck: unavailable - Official EPUBCheck JAR is not configured or not found.)."
        )
    if not policy.enabled:
        return Counter()
    observations = _gate_observations.get()
    snap = tx.Snapshot.read(path) if observations is not None else None
    outcomes = validate_single_document(
        path,
        engine=policy.engine,
        epubcheck_jar=policy.epubcheck_jar,
        java_path=policy.java_path,
        limits=limits,
        cancel_event=cancel_event,
    )
    counts = validate_gate_outcomes(outcomes, policy, stage=stage, cancel_exc_factory=cancel_exc_factory)
    if snap is not None:
        snap.verify()
        observations.append((stage, ValidatedCandidate(
            snap.digest.hex(), policy, tuple(sorted(counts.items())),
        ), limits))
    return counts
