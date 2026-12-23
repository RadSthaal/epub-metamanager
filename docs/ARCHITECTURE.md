# EPUB MetaManager — Architecture & Module Boundaries

**EPUB MetaManager** is a lightweight, offline-first **modular monolith** desktop application written in Python 3.11+ with Tkinter/ttk and zero mandatory database, background daemon, or external CLI runtime dependencies.

## 1. Core Application Layers

| Layer | Modules | Responsibility |
|---|---|---|
| **Identity & Configuration** | `app_info.py`, `app_logging.py`, `epub_metadata.py` (`load_settings`, `save_settings`, `validate_settings`, portable mode) | Centralized SemVer identity, OS/platform diagnostics, rotating redacted logging, and validated JSON settings. |
| **Shared Persistence & Transactions** | `persistence.py`, `mutations.py` (see [TRANSACTIONS.md](TRANSACTIONS.md)) | Canonical path + platform-safe stat identity (`st_birthtime_ns` on Windows, `st_ctime_ns` on POSIX), streaming SHA-256 snapshots, non-blocking directory locking (`fcntl.flock` / `msvcrt.locking`), immutable approvals, private sibling candidates, verified exclusive backup publication, atomic `os.replace`, and post-commit refresh status reporting. |
| **Shared Archive Service** | `archive_service/` (`policy.py`, `model.py`, `backends.py`, `_la_worker.py`, `converter.py`) | Unified container signature detection, strict path/link/collision/limit/stream security policies, revision-aware LRU caching (`RevisionBoundedCache`), stdlib ZIP/TAR handles, optional isolated `libarchive`/`bsdtar` reader for read-only `.cb7`/`.cbr`, and lossless comic archive conversion (`CBZ`/`CBT`) with independent ordered SHA-256 verification. |
| **Document Adapters & Capabilities** | `epub_metadata.py`, `documents.py`, `renamer.py`, `content_cleanup.py`, `preview_widget.py` | Format-aware adapters for EPUB 2/3, PDF, FB2, FB2.ZIP, FBZ, FB2.GZ, FB2.BZ2, FB2.XZ, CBZ, CBT, CB7 (read-only), and CBR (read-only) with explicit `FormatCapabilities`, safe renaming, and offline XHTML cleanup/preview. |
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

## 3. Milestone 1 Shared Archive Infrastructure (`v1.0.0-dev.1`)

The shared archive service (`archive_service/`) consolidates untrusted-container handling for comic archives (`CBZ`, `CBT`, `CB7`, `CBR`) and bounded single-stream decompression (`gzip`, `bzip2`, `xz`) while retaining the proven EPUB ZIP writer (`epub_metadata.py`) and independent `document_audit`/`epub_audit` validation readers.

Future shared-service work planned for later milestones (see [ROADMAP.md](../ROADMAP.md)):
1. **Shared Document Preview & Appearance Engine (Stage B–D):** Reusable chapter/section/comic preview, shared content search, and EPUB reading-appearance workflows built on detached read-only snapshots and `archive_service.session`.
2. **Advanced Content Editing, Repair, Optimization & Batch Processing Profiles (Stage E–H):** Shared structured editing, conservative EPUB repair, lossless/approved image optimization, and declarative multi-step processing profiles routed through `operations.py`, `mutations.py`, and `persistence.py`.

## 4. Integrated Document Workspace (`v1.0.0-dev.2`, Stages A–G)

- **Shared Document Foundation (`archive_service/session.py`, `document_protection.py`, `operations.py`):** Revision-pinned read-only resource sessions backed by a one-time full SHA-256 `persistence.Snapshot` plus kernel change-stamp (`os.fstat(fd).st_ctime_ns` + `lstat()` identity check), read-only protection analysis distinguishing `none`, `drm`, `unknown_encryption`, `font_obfuscation`, `password_pdf`, `signed_pdf`, `encrypted_archive`, and `inconclusive`, and a GUI-independent `OperationRegistry` shared across manual editing and batch processing.
- **Shared Document Preview & Content Search (`document_preview.py`, `preview_widget.py`, `content_search.py`):** Offline, non-executing preview sessions (`EPUB`, `CBZ`/`CBT`/`CB7`/`CBR` via `ArchiveSession`, `FB2`, `PDF` Book Card/notice) with automatic handle release before writes/renames (`DEFAULT_PREVIEW_MANAGER.close_for_path()`), exact Unicode NFC/casefold/whitespace-collapse source-span search, and Preview "Find Selected" workflow.
- **EPUB Appearance Editor (`epub_appearance/`, `appearance_service.py`, `appearance_dialog.py`):** Integrated MIT `epub_appearance` (`tinycss2==1.5.1`, `webencodings==0.6.1`, BSD-3-Clause) supporting `Preview Only`, `Reader Controlled`, `Adaptive Theme`, and `Forced Theme` modes, contrast analysis, E-Ink profiles, and reversible host-side recovery journals.
- **Advanced Content Editing (`content_editor.py`):** Structured XML Find & Replace reusing `content_search.py`, repeated-content detection, safe paragraph/section removal, configurable editorial protection, and mandatory technical integrity checks alongside existing URL/domain cleanup.
- **Repair, Modernization & Optimization (`epub_repair.py`, `image_optimizer.py`, `epub_modernizer.py`):** Conservative diagnostic-driven EPUB structural repairs, reference-safe image optimization (`lossless`, `reader_compatible`, `modern`/WebP with explicit lossy approval, `custom`), and semantic EPUB 2 → EPUB 3 modernization retaining `toc.ncx`.
- **Batch Processing Profiles (`batch_profiles.py`, `batch_profile_dialog.py`):** Strictly declarative multi-step profiles with preflight collision/dirty/protection checks, combined single-candidate transactions per document, validation regression gating, backup recovery, and structured JSON/text reporting.

See [LIBARCHIVE_DISTRIBUTION_ASSESSMENT.md](LIBARCHIVE_DISTRIBUTION_ASSESSMENT.md) for the optional `libarchive` native runtime evaluation.
