# EPUB MetaManager — Architecture & Module Boundaries

**EPUB MetaManager** is a lightweight, offline-first **modular monolith** desktop application written in Python 3.11+ with Tkinter/ttk and zero mandatory database, background daemon, or external CLI runtime dependencies.

## 1. Core Application Layers

| Layer | Modules | Responsibility |
|---|---|---|
| **Identity & Configuration** | `app_info.py`, `app_logging.py`, `epub_metadata.py` (`load_settings`, `save_settings`, `validate_settings`, portable mode) | Centralized SemVer identity, OS/platform diagnostics, rotating redacted logging, and validated JSON settings. |
| **Shared Persistence & Transactions** | `persistence.py`, `mutations.py` (see [TRANSACTIONS.md](TRANSACTIONS.md)) | Canonical path + platform-safe stat identity (`st_birthtime_ns` on Windows, `st_ctime_ns` on POSIX), streaming SHA-256 snapshots, non-blocking directory locking (`fcntl.flock` / `msvcrt.locking`), immutable approvals, private sibling candidates, verified exclusive backup publication, atomic `os.replace`, and post-commit refresh status reporting. |
| **Document Adapters & Capabilities** | `epub_metadata.py`, `documents.py`, `renamer.py`, `content_cleanup.py`, `preview_widget.py` | Format-aware adapters for EPUB 2/3, PDF, FB2, FB2.ZIP, FBZ, FB2.GZ, CBZ, and CBT with explicit `FormatCapabilities` (readable/writable fields, cover support, cleanup support), safe renaming, and offline XHTML cleanup/preview. |
| **Native Document Validation** | `epub_audit/`, `document_audit/`, `native_validation.py` | Standalone, zero-dependency, read-only native validation engine (`0.4.1`) for EPUB 2/3, FB2/FB2.ZIP/FBZ/FB2.GZ, CBZ, and CBT integrated via direct Python API alongside optional official W3C EPUBCheck CLI (`native.*` vs `epubcheck.*` distinct diagnostic namespaces). |
| **Metadata Normalization & Collection Analysis** | `metadata_normalizer/`, `normalization.py` | Standalone, zero-dependency proposal engine (`0.2.1`) providing Conservative/Standard/Advanced/Custom profiles, detached read-only `GenreCatalog` snapshots, stale/conflict detection, and bounded one-pass collection consistency analysis. Never writes directly to disk; approved changes stage in `book.fields` and persist through `Book.save()` → `mutations.py` → `persistence.py`. |
| **Online Lookup & Security** | `providers.py`, `cache.py`, `credentials.py`, `genres.py`, `batch.py` | Opt-in Hardcover/Open Library/Google Books lookup, RAM-only RFC 9111 session cache with opaque random session-only credential scope IDs, optional AES-256-GCM + Scrypt credential storage, transactional `GenreCatalog`, and declarative batch/audit/duplicate tools. |
| **Desktop GUI** | `main.py`, `gui.py`, `dialogs.py` | Single cohesive Tkinter/ttk interface supporting light/dark/system themes, high-DPI layouts (`1024×768 @ 144 DPI`), background worker threads with monotonic run-ID stale-callback guards, and non-interactive `--gui-smoke-test`. |

## 2. Independent Verification Boundaries & Duplication Review

During `v1.0.0-beta.5` integration, infrastructure overlap across the codebase was audited explicitly:

- **ZIP / TAR / GZIP & XML reading:** `epub_metadata.py` and `documents.py` use `lxml` + Python `zipfile`/`tarfile`/`gzip` for read/write document editing, whereas `epub_audit` and `document_audit` intentionally use an isolated, zero-third-party-dependency byte-level ZIP/TAR/GZIP/Expat reader (`epub_audit.archive`, `document_audit.comics`, `document_audit.fiction`, `epub_audit.xmlread`).
  - **Architectural decision:** Retain this separation for `v1.0.0-beta.5`. Independent validation must not rely on the exact same parser that edits the files; keeping `document_audit`/`epub_audit` self-contained preserves both independent defect detection and standalone testability.
- **FictionBook genre vocabulary:** The 186-code enumeration derived from `gribuser/fb2` (`FictionBookGenres.xsd`, BSD-2-Clause) appears in `documents.py`, `document_audit/genres.py`, and `metadata_normalizer/genres.py` so each standalone package remains independently importable and testable with zero cross-coupling; all three are verified equal against the complete official `FictionBookGenres.xsd`.
- **Change proposals & approvals:** `mutations.py` governs disk-commit approvals (`persistence.Approval`), while `normalization.py` adapts `metadata_normalizer.Proposal` records into revision-bound, catalog-digest-bound staged updates that then pass through `mutations.py` on save.
- **Reference Appearance Engine (deferred):** A standalone reference Appearance Engine (which reuses archive-reading patterns from `epub_audit`) was reviewed for architectural alignment and intentionally **not** integrated into `v1.0.0-beta.5`.

## 3. Future Shared-Service Opportunities (Post-`beta.5`)

Planned architectural directions documented in [ROADMAP.md](../ROADMAP.md) (not implemented in `v1.0.0-beta.5`):

1. **Shared Archive Service (planned focus for `v1.0.0-beta.6`):** Standardize shared resource budgets, path-safety rules, and common container abstractions for supported and future archive backends (`CB7`, `CBR`, `FB2.BZ2`, `FB2.XZ`) without weakening the independent validation boundary.
2. **Document Preview Engine & Appearance Engine:** Unified chapter/comic/PDF preview and optional reader appearance simulation built on detached read-only snapshots and revision-aware proposals.
3. **Unified cross-module change plans:** Optional consolidation of Batch Edit, Normalization, Content Cleanup, and future Repair proposals under one common reviewable plan model.
