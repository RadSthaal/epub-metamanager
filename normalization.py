"""Transaction-safe Metadata Normalization and Collection Consistency adapter.

Bridges metadata_normalizer (0.2.1) with EPUB MetaManager's document models,
read-only GenreCatalog snapshots, settings, and staged-edit workflow.
Never writes directly to document files; approved proposals mutate staged in-memory
book.fields only, so all persistence flows through Book.save() -> mutations.py -> persistence.py.
"""

from __future__ import annotations

import copy
import hashlib
import json
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable

import metadata_normalizer as mn
from metadata_normalizer.core import CAPS, FB
from metadata_normalizer.profiles import ADVANCED, LOW, PRESETS, STANDARD, Profile

PROFILE_NAMES = ("conservative", "standard", "advanced", "custom")


def format_for_book(book) -> str:
    """Map an open EPUB MetaManager document adapter to its metadata_normalizer format token."""
    caps = getattr(book, "capabilities", None)
    fid = getattr(caps, "format_id", "") or ""
    if fid == "epub":
        ver = str(getattr(book, "version", "") or "")
        return "epub3" if ver.startswith("3") else "epub2"
    if fid == "pdf":
        return "pdf"
    p = Path(getattr(book, "path", ""))
    low = p.name.lower()
    for ext in ("fb2.zip", "fb2.gz", "fb2", "fbz", "cbz", "cbt"):
        if low.endswith("." + ext):
            return ext
    if fid in ("fb2", "cbz", "cbt"):
        return fid
    raise ValueError(f"Unsupported document format for normalization: {p.name}")


def _fb2_valid_genres() -> frozenset[str]:
    from documents import _FB2_VALID_GENRES

    return _FB2_VALID_GENRES


def book_to_record(book) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """Build a detached plain-JSON metadata record respecting format capabilities.

    Returns (fmt, record, aux) where aux preserves FictionBook genre/keyword split info.
    """
    fmt = format_for_book(book)
    caps = getattr(book, "capabilities", None)
    writable = set(getattr(caps, "writable_fields", CAPS[fmt])) & set(CAPS[fmt])
    record: dict[str, Any] = {}
    aux: dict[str, Any] = {}

    for key in sorted(writable):
        if key not in book.fields:
            continue
        val = book.fields[key]
        if fmt in FB and key == "tags":
            from documents import _split_fb2_tags_with_provenance
            orig_g = getattr(book, "_orig_genres", ())
            orig_k = getattr(book, "_orig_keywords", ())
            items = [str(x) for x in val] if isinstance(val, list) else []
            try:
                genres_list, keywords_list = _split_fb2_tags_with_provenance(items, orig_g, orig_k)
            except Exception:
                valid_codes = _fb2_valid_genres()
                genres_list = [s for s in items if s.strip() in valid_codes]
                keywords_list = [s for s in items if s.strip() not in valid_codes]
            if genres_list:
                record["genres"] = genres_list
            if keywords_list:
                record["keywords"] = keywords_list
            aux["fb2_had_genres"] = bool(genres_list)
            continue
        if isinstance(val, list):
            if val:
                record[key] = [str(x) for x in val]
        elif isinstance(val, str):
            # Include empty title_sort/author_sort on EPUB so title.sort / author.missing_sort work
            if val != "" or (fmt in ("epub2", "epub3") and key in ("title_sort", "author_sort")):
                record[key] = val

    return fmt, record, aux


def catalog_snapshot(catalog) -> tuple[str, tuple[str, ...], dict[str, str], dict[str, str]]:
    """Create an immutable, read-only snapshot of a GenreCatalog (never mutates genres.json).

    Returns (sha256_digest, catalog_genres, safe_aliases, safe_hierarchy).
    """
    if catalog is None:
        return "", (), {}, {}

    def _valid_token(s: Any) -> bool:
        return isinstance(s, str) and 0 < len(s) <= 256 and s.strip() == s and s.isprintable()

    raw_genres = list(getattr(catalog, "genres", ()) or ())
    seen_cf: set[str] = set()
    genres_clean: list[str] = []
    for g in raw_genres:
        if _valid_token(g) and g.casefold() not in seen_cf:
            seen_cf.add(g.casefold())
            genres_clean.append(g)
            if len(genres_clean) >= 1024:
                break

    raw_aliases = dict(getattr(catalog, "aliases", {}) or {})
    # Filter chains & collisions safely so Profile validation never fails on user catalogs
    alias_pairs: dict[str, str] = {}
    alias_cf: dict[str, str] = {}
    for k, v in sorted(raw_aliases.items()):
        if not (_valid_token(k) and _valid_token(v)):
            continue
        kcf, vcf = k.casefold(), v.casefold()
        if kcf == vcf or kcf in alias_cf:
            continue
        if len(alias_pairs) >= 512:
            break
        alias_pairs[k] = v
        alias_cf[kcf] = v
    # Drop chained keys where target is itself an alias key
    safe_aliases = {
        k: v for k, v in alias_pairs.items() if alias_cf.get(v.casefold(), v) == v
    }

    raw_parents = dict(getattr(catalog, "parents", {}) or {})
    hier_pairs: dict[str, str] = {}
    hier_cf: dict[str, str] = {}
    for k, v in sorted(raw_parents.items()):
        if not (_valid_token(k) and _valid_token(v)):
            continue
        kcf, vcf = k.casefold(), v.casefold()
        if kcf == vcf or kcf in hier_cf:
            continue
        if len(hier_pairs) >= 512:
            break
        hier_pairs[k] = v
        hier_cf[kcf] = v
    safe_hier = {
        k: v for k, v in hier_pairs.items() if hier_cf.get(v.casefold(), v) == v
    }

    payload = {
        "genres": genres_clean,
        "aliases": sorted(safe_aliases.items()),
        "parents": sorted(safe_hier.items()),
    }
    digest = hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return digest, tuple(genres_clean), safe_aliases, safe_hier


def _collect_articles(settings: dict[str, Any] | None) -> list[str]:
    if not isinstance(settings, dict):
        return ["The", "A", "An"]
    raw = settings.get("title_sort_articles")
    out: list[str] = []
    seen: set[str] = set()
    if isinstance(raw, dict):
        for lang_list in raw.values():
            if isinstance(lang_list, list):
                for a in lang_list:
                    if isinstance(a, str) and a.strip() == a and 0 < len(a) <= 40 and a.isprintable():
                        if a not in seen:
                            seen.add(a)
                            out.append(a)
    return out or ["The", "A", "An"]


def build_profile(
    settings: dict[str, Any] | None = None,
    catalog=None,
    *,
    profile_name: str | None = None,
    custom_rules: list[str] | tuple[str, ...] | None = None,
    use_genre_aliases: bool | None = None,
    author_order: str | None = None,
) -> tuple[Profile, str]:
    """Construct a validated metadata_normalizer.Profile from existing application settings."""
    s = settings if isinstance(settings, dict) else {}
    name = profile_name or s.get("normalization_profile", "standard")
    if name not in PROFILE_NAMES:
        name = "standard"

    use_aliases = (
        bool(use_genre_aliases)
        if use_genre_aliases is not None
        else bool(s.get("normalization_use_genre_aliases", True))
    )
    order = author_order or s.get("normalization_author_order", "keep")
    if order not in ("keep", "family", "given"):
        order = "keep"

    cat_digest, cat_genres, cat_aliases, cat_hier = catalog_snapshot(catalog)

    opts: dict[str, Any] = {
        "articles": _collect_articles(s),
        "order": order,
    }
    if name == "custom":
        raw_rules = custom_rules if custom_rules is not None else s.get("normalization_custom_rules", [])
        clean_rules = [r for r in raw_rules if r in ADVANCED]
        opts["rules"] = list(dict.fromkeys(clean_rules)) if clean_rules else list(STANDARD)
    if use_aliases and catalog is not None:
        if cat_genres:
            opts["catalog"] = list(cat_genres)
        if cat_aliases:
            opts["genre_aliases"] = cat_aliases
        if cat_hier:
            opts["hierarchy"] = cat_hier

    try:
        prof = mn.profile(name, **opts)
    except ValueError:
        # Fallback cleanly if expanded catalog + maps exceeds 64 KiB profile byte cap
        opts.pop("catalog", None)
        opts.pop("hierarchy", None)
        prof = mn.profile(name, **opts)
    return prof, cat_digest


@dataclass(frozen=True)
class NormalizationProposalPlan:
    book_key: str
    document_name: str
    format_token: str
    book_snapshot: Any
    record_before: dict[str, Any]
    aux: dict[str, Any]
    catalog_digest: str
    profile_name: str
    writable_fields: frozenset[str]
    report: mn.Report
    error: str = ""

    @property
    def proposals(self):
        return self.report.proposals if self.report is not None else ()

    @property
    def findings(self):
        return self.report.findings if self.report is not None else ()

    @property
    def conflicts(self):
        return self.report.conflicts if self.report is not None else ()


def analyze_book(
    book,
    settings: dict[str, Any] | None = None,
    catalog=None,
    *,
    profile: Profile | None = None,
    catalog_digest: str = "",
    profile_name: str | None = None,
    custom_rules: list[str] | tuple[str, ...] | None = None,
) -> NormalizationProposalPlan:
    """Capture detached revision + metadata snapshot and compute read-only normalization proposals."""
    if profile is None:
        profile, catalog_digest = build_profile(
            settings, catalog, profile_name=profile_name, custom_rules=custom_rules
        )
    book_key = str(getattr(book, "path", ""))
    doc_name = Path(book_key).name if book_key else "<book>"
    caps = getattr(book, "capabilities", None)
    writable = frozenset(getattr(caps, "writable_fields", ()))

    try:
        fmt, rec, aux = book_to_record(book)
        rep = mn.analyze(rec, fmt, profile)
        return NormalizationProposalPlan(
            book_key=book_key,
            document_name=doc_name,
            format_token=fmt,
            book_snapshot=getattr(book, "snapshot", None),
            record_before=copy.deepcopy(rec),
            aux=copy.deepcopy(aux),
            catalog_digest=catalog_digest,
            profile_name=profile.name,
            writable_fields=writable,
            report=rep,
            error="",
        )
    except Exception as exc:
        empty_rep = mn.Report("epub3", "", profile.to_json(), (), (), ())
        return NormalizationProposalPlan(
            book_key=book_key,
            document_name=doc_name,
            format_token="unknown",
            book_snapshot=getattr(book, "snapshot", None),
            record_before={},
            aux={},
            catalog_digest=catalog_digest,
            profile_name=profile.name,
            writable_fields=writable,
            report=empty_rep,
            error=str(exc),
        )


def analyze_books(
    books,
    settings: dict[str, Any] | None = None,
    catalog=None,
    *,
    profile_name: str | None = None,
    custom_rules: list[str] | tuple[str, ...] | None = None,
    cancel_event: threading.Event | None = None,
    progress_cb: Callable[[int, int, str], None] | None = None,
) -> list[NormalizationProposalPlan]:
    """Analyze multiple books read-only with one consistent detached catalog snapshot."""
    prof, cat_digest = build_profile(
        settings, catalog, profile_name=profile_name, custom_rules=custom_rules
    )
    seq = list(books)
    total = len(seq)
    plans: list[NormalizationProposalPlan] = []
    for i, b in enumerate(seq, 1):
        if cancel_event is not None and cancel_event.is_set():
            break
        plans.append(analyze_book(b, settings, catalog, profile=prof, catalog_digest=cat_digest))
        if progress_cb is not None:
            progress_cb(i, total, Path(getattr(b, "path", "")).name)
    return plans


def format_field_path(path: tuple) -> str:
    if not path:
        return ""
    if len(path) == 1:
        return str(path[0])
    return f"{path[0]}[{', '.join(str(x) for x in path[1:])}]"


def apply_approved_proposals(
    book,
    plan: NormalizationProposalPlan,
    selected_ids,
    *,
    reviewed: bool = False,
    current_catalog=None,
) -> dict[str, tuple[Any, Any]]:
    """Apply ONLY explicitly approved, non-stale, non-conflicting proposals to staged book.fields.

    NEVER writes to disk; caller saves through Book.save() -> mutations.py -> persistence.py.
    Returns dict of {field_name: (old_value, new_value)} applied to staged book.fields.
    """
    if plan.error:
        raise ValueError(f"Cannot apply proposals from failed analysis: {plan.error}")
    if getattr(book, "needs_reload", False):
        raise ValueError("Document requires reload before applying normalization proposals.")
    if getattr(book, "snapshot", None) != plan.book_snapshot:
        raise ValueError("Document revision changed on disk since analysis. Re-analyze before applying.")

    fmt_now, rec_now, _ = book_to_record(book)
    if fmt_now != plan.format_token or rec_now != plan.record_before:
        raise ValueError("Staged metadata changed since analysis. Re-analyze before applying.")

    if current_catalog is not None and plan.catalog_digest:
        now_digest, _, _, _ = catalog_snapshot(current_catalog)
        if now_digest != plan.catalog_digest:
            raise ValueError("Genre catalog changed since analysis. Re-analyze before applying.")

    ids = list(selected_ids)
    if not ids:
        return {}

    # Verify every selected proposal targets a writable field on this document
    by_id = {p.id: p for p in plan.proposals}
    for pid in ids:
        prop = by_id.get(pid)
        if prop is None:
            raise ValueError("Unknown or stale proposal ID.")
        root_field = prop.field[0]
        target_field = "tags" if (plan.format_token in FB and root_field in ("genres", "keywords")) else root_field
        if plan.writable_fields and target_field not in plan.writable_fields:
            raise ValueError(f"Unsupported field for this format: {target_field}")

    # Apply via metadata_normalizer's detached engine (enforces freshness, review_required, conflicts)
    updated_rec = mn.apply(plan.record_before, plan.report, ids, reviewed=reviewed)

    # Map changed record keys back into staged book.fields only (preserving all unrelated fields/keep/unknown)
    applied: dict[str, tuple[Any, Any]] = {}
    if plan.format_token in FB:
        old_g = plan.record_before.get("genres", [])
        old_k = plan.record_before.get("keywords", [])
        new_g = updated_rec.get("genres", [])
        new_k = updated_rec.get("keywords", [])
        if new_g != old_g or new_k != old_k:
            if plan.aux.get("fb2_had_genres") and not new_g:
                raise ValueError("FictionBook normalization cannot remove all standard genre codes.")
            old_tags = copy.deepcopy(book.fields.get("tags", []))
            new_tags = list(new_g) + list(new_k)
            if new_tags != old_tags:
                book.fields["tags"] = new_tags
                applied["tags"] = (old_tags, copy.deepcopy(new_tags))

    for key, new_val in updated_rec.items():
        if plan.format_token in FB and key in ("genres", "keywords"):
            continue
        if plan.record_before.get(key) != new_val:
            if key not in book.fields:
                raise ValueError(f"Unexpected target field: {key}")
            old_val = copy.deepcopy(book.fields[key])
            book.fields[key] = copy.deepcopy(new_val)
            applied[key] = (old_val, copy.deepcopy(new_val))

    return applied


@dataclass(frozen=True)
class CollectionObservation:
    rule_id: str
    field: str
    document_names: tuple[str, ...]
    document_keys: tuple[str, ...]
    examples: tuple[str, ...]
    explanation: str


@dataclass(frozen=True)
class CollectionAnalysisReport:
    scanned: int
    complete: bool
    cancelled: bool
    elapsed_ms: float
    reason: str
    observations: tuple[CollectionObservation, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "scanned": self.scanned,
            "complete": self.complete,
            "cancelled": self.cancelled,
            "elapsed_ms": self.elapsed_ms,
            "reason": self.reason,
            "observations": [asdict(o) for o in self.observations],
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, ensure_ascii=False)

    def to_text(self) -> str:
        lines = [
            f"EPUB MetaManager Collection Consistency Analysis ({self.scanned} document(s), "
            f"{len(self.observations)} observation(s), {self.elapsed_ms:.1f} ms, "
            f"{'complete' if self.complete else (self.reason or 'incomplete')})",
            "Note: Spelling and similarity groupings are review suggestions only; no automatic merges are performed.",
            "",
        ]
        for obs in self.observations:
            ex = ", ".join(obs.examples) if obs.examples else "(none)"
            docs = ", ".join(obs.document_names[:6]) + ("…" if len(obs.document_names) > 6 else "")
            lines.append(f"[{obs.rule_id}] {obs.field}: {obs.explanation}")
            lines.append(f"  Examples: {ex}")
            lines.append(f"  Documents ({len(obs.document_names)}): {docs}")
        return "\n".join(lines)


def analyze_collection_books(
    books,
    *,
    cancel_event: threading.Event | None = None,
    progress_cb: Callable[[int, int], None] | None = None,
    max_records: int = 50000,
) -> CollectionAnalysisReport:
    """Run bounded one-pass collection consistency analysis across loaded documents."""
    t0 = time.perf_counter()
    seq = list(books)
    records: list[dict[str, Any]] = []
    meta_index: list[tuple[str, str, set[str]]] = []

    for b in seq:
        key = str(getattr(b, "path", ""))
        name = Path(key).name if key else "<book>"
        caps = getattr(b, "capabilities", None)
        writable = set(getattr(caps, "writable_fields", ()))
        fmt, rec, _ = book_to_record(b)
        # Prevent false "missing sort key" findings on formats that do not support sort keys (PDF, FB2, CBZ, CBT)
        if "title_sort" not in writable:
            rec["title_sort"] = "__unsupported__"
        if "author_sort" not in writable:
            rec["author_sort"] = "__unsupported__"
        records.append(rec)
        meta_index.append((key, name, writable))

    col = mn.analyze_collection(
        records,
        cancel=(cancel_event.is_set if cancel_event is not None else None),
        progress=progress_cb,
        max_records=max_records,
    )

    obs: list[CollectionObservation] = []
    for grp in col.groups:
        # Filter collection.sort indices to documents that actually support that sort key
        indices = list(grp.records)
        if grp.rule_id == "collection.sort":
            indices = [idx for idx in indices if grp.field in meta_index[idx][2]]
            if not indices:
                continue
        doc_keys = tuple(meta_index[idx][0] for idx in indices)
        doc_names = tuple(meta_index[idx][1] for idx in indices)
        obs.append(
            CollectionObservation(
                rule_id=grp.rule_id,
                field=grp.field,
                document_names=doc_names,
                document_keys=doc_keys,
                examples=tuple(grp.examples),
                explanation=grp.explanation,
            )
        )

    elapsed = round((time.perf_counter() - t0) * 1000, 3)
    return CollectionAnalysisReport(
        scanned=col.scanned,
        complete=col.complete,
        cancelled=col.cancelled,
        elapsed_ms=elapsed,
        reason=col.reason,
        observations=tuple(obs),
    )
