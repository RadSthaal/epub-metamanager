<p align="center">
  <img src="assets/app_icon.png" alt="EPUB MetaManager Logo" width="112" height="112">
</p>

<h1 align="center">EPUB MetaManager</h1>
<h3 align="center">Free, open-source, offline-first ebook and document workspace for Windows, Linux, and macOS</h3>

<p align="center">
  An integrated cross-platform desktop application for EPUB metadata editing, batch ebook metadata editing, ebook batch renaming, EPUB content cleanup, EPUB appearance and theme editing, EPUB validation and repair, comic archive conversion, and offline ebook management — with no mandatory library database, no mandatory account, and backup-protected direct-file editing.
</p>

<p align="center">
  <a href="https://github.com/RadSthaal/epub-metamanager/actions/workflows/ci.yml"><img src="https://github.com/RadSthaal/epub-metamanager/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/RadSthaal/epub-metamanager/releases/tag/v1.0.0-rc.2"><img src="https://img.shields.io/badge/release-v1.0.0--rc.2%20(Release%20Candidate)-orange.svg" alt="Release: v1.0.0-rc.2 (Release Candidate)"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue.svg" alt="License: MIT"></a>
</p>

---

## Download (`v1.0.0-rc.2` — Release Candidate)

> **Release Candidate Prerelease:** `v1.0.0-rc.2` (published `2026-12-31`) is a targeted **Release Candidate** bugfix update addressing macOS compatibility reports in [#11](https://github.com/RadSthaal/epub-metamanager/issues/11) and [#12](https://github.com/RadSthaal/epub-metamanager/issues/12) — it is not a final stable release. Please keep independent backups of important libraries before testing batch or content-editing workflows.

Standalone portable archives are available directly on the [v1.0.0-rc.2 GitHub Release page](https://github.com/RadSthaal/epub-metamanager/releases/tag/v1.0.0-rc.2) — no Python installation required:

| Platform | Package | Direct Download | Checksum |
|---|---|---|---|
| **Windows (x64)** | Portable `.zip` | [EPUB-MetaManager-1.0.0-rc.2-Windows-x64.zip](https://github.com/RadSthaal/epub-metamanager/releases/download/v1.0.0-rc.2/EPUB-MetaManager-1.0.0-rc.2-Windows-x64.zip) | [`.sha256`](https://github.com/RadSthaal/epub-metamanager/releases/download/v1.0.0-rc.2/EPUB-MetaManager-1.0.0-rc.2-Windows-x64.zip.sha256) |
| **Linux (x64)** *(Ubuntu 22.04 baseline)* | Portable `.tar.gz` | [EPUB-MetaManager-1.0.0-rc.2-Linux-x64.tar.gz](https://github.com/RadSthaal/epub-metamanager/releases/download/v1.0.0-rc.2/EPUB-MetaManager-1.0.0-rc.2-Linux-x64.tar.gz) | [`.sha256`](https://github.com/RadSthaal/epub-metamanager/releases/download/v1.0.0-rc.2/EPUB-MetaManager-1.0.0-rc.2-Linux-x64.tar.gz.sha256) |
| **macOS (Apple Silicon, arm64)** | Portable `.zip` | [EPUB-MetaManager-1.0.0-rc.2-macOS-arm64.zip](https://github.com/RadSthaal/epub-metamanager/releases/download/v1.0.0-rc.2/EPUB-MetaManager-1.0.0-rc.2-macOS-arm64.zip) | [`.sha256`](https://github.com/RadSthaal/epub-metamanager/releases/download/v1.0.0-rc.2/EPUB-MetaManager-1.0.0-rc.2-macOS-arm64.zip.sha256) |
| **macOS (Intel, x64)** | Portable `.zip` | [EPUB-MetaManager-1.0.0-rc.2-macOS-x64.zip](https://github.com/RadSthaal/epub-metamanager/releases/download/v1.0.0-rc.2/EPUB-MetaManager-1.0.0-rc.2-macOS-x64.zip) | [`.sha256`](https://github.com/RadSthaal/epub-metamanager/releases/download/v1.0.0-rc.2/EPUB-MetaManager-1.0.0-rc.2-macOS-x64.zip.sha256) |
| **All checksums** | Combined SHA-256 | [SHA256SUMS.txt](https://github.com/RadSthaal/epub-metamanager/releases/download/v1.0.0-rc.2/SHA256SUMS.txt) | — |

- **Extract the complete archive first:** Unpack the entire `.zip` or `.tar.gz` archive into a folder before launching **EPUB MetaManager** so the executable can find its accompanying runtime files.
- **Optional verification files:** `SHA256SUMS.txt`, per-archive `.sha256` sidecars, and CycloneDX SBOM files (`sbom-*.cdx.json`) on the release page are optional verification resources — they are not required to run the application.
- **Platform notes:** Prebuilt binaries are currently unsigned and unnotarized, so Windows SmartScreen or macOS Gatekeeper may display an unrecognized-publisher prompt on first launch. Verify downloads with the checksums and GitHub Artifact Attestations in [Security & Verification](#security--verification). Linux x64 builds target Ubuntu 22.04 (`GLIBC <= 2.35`) and use the target system `libstdc++.so.6`. Automated CI tests and packaged smoke tests pass on all four platforms; bare-metal multi-distro Linux and native macOS interactive desktop testing remain ongoing.

---

## Key Capabilities & Identity

**EPUB MetaManager** is designed to stay lightweight, private, and direct:

- **Free and open source** under the [MIT License](LICENSE), with bundled third-party notices in `THIRD_PARTY_NOTICES.md` and `LICENSES/`.
- **Offline-first and privacy-focused:** Works completely offline by default; no telemetry, no mandatory account, and no network traffic unless you explicitly look up online metadata.
- **No mandatory library database:** Edit files directly inside your existing folders without importing them into a separate database.
- **Backup-protected editing:** Edits are staged in memory until saved, verified before writing, protected by non-overwriting `.bak` backups, and swapped into place atomically.
- **Optional online metadata providers:** Look up titles, descriptions, genres, and covers from Open Library, Hardcover, or Google Books when you choose, with RAM-only session caching.

---

## What's New in `v1.0.0-rc.2`

`v1.0.0-rc.2` is a targeted bugfix update addressing two macOS reports ([#11](https://github.com/RadSthaal/epub-metamanager/issues/11), [#12](https://github.com/RadSthaal/epub-metamanager/issues/12)) with no new application features:

- **More reliable HTTPS lookups on packaged macOS builds ([#11](https://github.com/RadSthaal/epub-metamanager/issues/11)):** Uses your operating system's certificate trust store (via `truststore`) with a controlled `certifi` fallback when native trust cannot initialize, while preserving explicit `SSL_CERT_FILE` / `SSL_CERT_DIR` overrides and full certificate verification.
- **Clearer error messages and diagnostics ([#11](https://github.com/RadSthaal/epub-metamanager/issues/11)):** Separates TLS certificate errors from general network issues, corrects packaged Pillow version and macOS Java stub detection, and writes redacted startup diagnostics to `app.log`.
- **Consistent Light and Dark Mode on macOS ([#12](https://github.com/RadSthaal/epub-metamanager/issues/12)):** Uses the `clam`-backed Light and Dark themes consistently on both source and packaged macOS builds while keeping the native macOS system menu bar intact.
- **More readable buttons and flexible layouts ([#12](https://github.com/RadSthaal/epub-metamanager/issues/12)):** Improves genre button contrast in Light and Dark themes, updates Cover Browser buttons, and wraps toolbars and compact editor rows more cleanly at narrower window sizes.
- **Automated cross-platform visual checks:** Adds automated GUI checks and actual screenshot capture across Windows, Linux, and macOS (source and packaged builds).

*Hardware confirmation note:* On `2026-12-31`, the original reporter confirmed that both [#11](https://github.com/RadSthaal/epub-metamanager/issues/11) and [#12](https://github.com/RadSthaal/epub-metamanager/issues/12) are resolved on **physical Apple Silicon hardware** (both issues are now closed). Physical **Intel macOS** hardware has not yet been tested interactively; Intel verification currently comes from automated CI and packaged screenshot checks.

> **Known Issue in `v1.0.0-rc.2` ([#16](https://github.com/RadSthaal/epub-metamanager/issues/16)):** Clicking **Dry Run (Preview)** or **Run Profile** inside **Batch → Batch Processing Profiles…** fails before execution with a file-not-found error (`'0'`) due to a GUI target-selection bug (the underlying batch processing engine is unaffected, and no document modification or corruption occurs). The `Selected` scope in **Document → Validate Documents…** and **Metadata → Normalize Metadata…** also falls back to the single current book instead of all selected books. Fixes are planned for `v1.0.0-rc.3`, together with a Pillow security update if an official patched version is available by then. The Batch Processing Profiles screenshot is omitted below until corrected.

### Baseline Capabilities from `v1.0.0-rc.1` (Integrated Document Workspace)

- **Offline Document Preview & Unicode Content Search:** Non-executing preview for EPUB, comic archives, FB2, and PDF (summary card and notice), chapter-title fallbacks, Unicode search across chapters, and direct jump-to-edit actions.
- **EPUB Appearance Editor:** `Preview Only`, `Reader Controlled`, `Adaptive Theme`, and `Forced Theme` modes with live offline Before/After chapter preview, contrast details, and reversible recovery records.
- **Advanced Content Editing, Repair, Optimization & Modernization:** Structured Find & Replace preserving inline formatting, repeated-content detection, safe paragraph/section removal, diagnostic-driven EPUB Repair (including stylesheet media-type fixes), reference-safe Image & Resource Optimization (with explicit lossy/resize approval and warnings), and conservative EPUB 2 → EPUB 3 modernization retaining `toc.ncx`.
- **Shared Archive Service & Expanded Formats:** Unified container safety checks, lossless **CBZ ↔ CBT** conversion, read/write **FB2.BZ2** / **FB2.XZ**, read-only **CB7** / **CBR** support (via optional OS-provided `libarchive`/`bsdtar`), and read-only document protection classification.
- **Batch Processing Profiles & Consolidated Interface:** Reusable ordered multi-step workflows with Dry Run, selective approval, collision preflight, single-backup atomic saves, unified validation with shared optional W3C EPUBCheck setup, a reorganized 7-menu bar (`File`, `Edit`, `Metadata`, `Document`, `Batch`, `View`, `Help`), and leaner runtime-only release archives.

See [CHANGELOG.md](CHANGELOG.md) for the complete version history.

---

## Quick Start

1. **Download and extract** the complete portable archive for your operating system (or [run from source](#running-from-source-python-311)).
2. **Launch** `EPUB MetaManager` and click **Add Files** or **Add Folder** (optionally including subfolders) to load EPUB, PDF, FB2, CBZ, CBT, CB7, or CBR files.
3. **Inspect or edit** metadata in the right-hand panel — or open **Document** tools for preview, search, appearance, cleanup, validation, repair, optimization, or archive conversion. Changes remain in memory until saved.
4. **Save** with **Save** or **Save All** (or preview a multi-step workflow with **Batch → Batch Processing Profiles…**). By default, a non-overwriting `.bak` backup is created before each file is atomically replaced.

---

## Featured Workflow: Batch Processing Profiles

**Batch Processing Profiles** (`Batch → Batch Processing Profiles…`) let you chain compatible steps into one reusable, repeatable workflow — for example:

1. Normalize author metadata.
2. Remove unwanted promotional links.
3. Apply a dark reading theme.
4. Optimize images.
5. Rename files using author, title, and year.
6. Validate the final EPUB.

Safeguards built into every run:

- **Dry Run preview:** Review every planned change, filename collision check, and conservative refusal before modifying any file.
- **Selective approval:** Sensitive operations (such as lossy/WebP conversion, image resizing, or removing text blocks) require explicit confirmation before running.
- **Reusable profiles & reports:** Configure ordered steps visually, reuse profiles on future folders, and export structured JSON or text summaries.
- **Backup protection:** Compatible edits combine into one verified update and a single non-overwriting `.bak` backup per document before atomic replacement.

---

## Features

### Metadata Editing, Normalization & Cover Management
- **Comprehensive fields:** Edit Title, Title Sort, Author(s) (preserving names containing commas), Author Sort (Swap / Generate), Series and Series Index, Language, Publisher, Publication Date, Description (Plain Text or Raw HTML with Strip HTML), ISBN, ASIN, Contributors, Translators, Rights, Source, Format, Type, and other identifiers.
- **Clickable Genre Selector:** Alphabetical or grouped toggle buttons backed by a customizable `genres.json` catalog with aliases, parent/subgenre hierarchies, favorites, search filtering, context-menu management, and preservation of non-catalog EPUB subjects.
- **Keep Checkboxes & Metadata Cleanup:** Each editable field has a **Keep** checkbox controlling which optional fields are preserved during **Clear unchecked fields** (required metadata, primary identifiers, and unknown metadata remain protected).
- **Cover Management:** Preview covers (with EXIF normalization, CMYK handling, and cross-platform Tk PNG fallback), replace covers on EPUB and FictionBook files with local JPEG/PNG images (enforcing extension/MIME consistency), or browse covers from optional online providers. Comic archives display page 1 as a read-only cover preview.
- **Metadata Change Review:** Side-by-side Original vs. Proposed comparison (**Added**, **Modified**, **Removed**, **Unchanged**) with cover thumbnails and per-field or per-book revert.
- **Metadata Normalization (`Metadata → Normalize Metadata…`):** Deterministic cleanup proposals under Conservative, Standard, Advanced, or Custom profiles using read-only genre-catalog snapshots, selective approval, conflict/staleness checks, and staged-only updates persisted via **Save / Save All**.
- **Collection Consistency Analysis (`Metadata → Collection Consistency Analysis…`):** Review-only detection of author, publisher, genre, and series spelling variants, missing supported sort keys, duplicate identifiers, and conflicting titles. Also includes **Metadata Audit…** and **Detect Duplicate Books…**.

### Reading, Preview, Appearance & Content Tools
- **Offline Document Preview (`Document → Document Preview…`):** Safe, non-executing preview for EPUB, comic archives, FB2, and PDF (summary card and notice), with chapter-title fallbacks (`nav.xhtml` → `toc.ncx` → headings), collapsible technical details, and automatic handle release before saving or renaming.
- **Unicode Content Search:** Search across chapters with Unicode normalization, case-insensitive matching, and whitespace folding, with direct Preview-to-Edit handoffs (`Find & Replace Selected…`, `Propose Removal…`, `Cleanup Rule…`).
- **EPUB Appearance Editor (`Document → Appearance Editor (EPUB)…`):** `Preview Only`, `Reader Controlled`, `Adaptive Theme`, and `Forced Theme` modes with live offline Before/After chapter preview, collapsible CSS/contrast details, and reversible recovery records.
- **Advanced Content Editing (`Document → Advanced Content Editor (EPUB)…`):** Structured XML Find & Replace preserving inline elements, repeated-content detection, and safe paragraph/section removal with configurable editorial protection and structural integrity checks.
- **Content Cleanup (`Document → Content Cleanup (EPUB)…`):** Scans EPUB XHTML/XML for unwanted promotional hyperlinks or standalone URLs matching user-specified domains, with saved domain profiles, per-item review checkboxes, configurable offline preview modes (**Hover Preview**, **Side-by-side Panel**, **Disabled**, **Preview Window…**), and protection for copyright notices, rights statements, internal anchors, footnotes, and navigation.
- **EPUB Repair (`Document → EPUB Repair…`):** Conservative diagnostic-driven structural repairs, including verified stylesheet media-type corrections.
- **Image & Resource Optimization (`Document → Optimize Images & Resources (EPUB)…`):** Reference-safe `Lossless`, `Reader Compatible`, `Modern/WebP` (requires explicit lossy approval), and `Custom` modes with accurate resize/lossy disclosure and dimension warnings.
- **EPUB 2 → EPUB 3 Modernization (`Document → Modernize EPUB 2 to EPUB 3…`):** Conservative semantic migration retaining `toc.ncx` for older e-readers, with optional official W3C EPUBCheck validation gating.

### Validation, Archive Handling & Protection Detection
- **Native Document Audit & Optional W3C EPUBCheck (`Document → Validate Documents…`):** Read-only, offline native validation (`native.*`) for EPUB 2/3, FB2/FB2.ZIP/FBZ/FB2.GZ, CBZ, and CBT alongside optional local W3C EPUBCheck execution (`epubcheck.*`), with cancellation, filtering, sorting, and text/JSON export. Native checks complement rather than replace full W3C EPUBCheck or full XSD validation; native PDF validation is reported explicitly as `unsupported`. Configure the optional EPUBCheck path via **File → Configure EPUBCheck…**.
- **Shared Archive Handling & Comic Archive Conversion (`Document → Convert Archive (CBZ / CBT)…`):** Unified container signature verification, strict path/link/collision/size/stream safety checks, and lossless conversion between `CBZ` and `CBT` (and from read-only `CB7`/`CBR` into editable `CBZ`/`CBT` when optional OS `libarchive`/`bsdtar` is available).
- **Read-Only Document Protection Classification:** Clearly identifies DRM, unknown encryption, font obfuscation, password-protected or digitally signed PDFs, encrypted archives, and inconclusive files before attempting edits.

### Batch Editing, File Renaming & Backup Safety
- **Batch Processing Profiles (`Batch → Batch Processing Profiles…`):** See [Featured Workflow: Batch Processing Profiles](#featured-workflow-batch-processing-profiles).
- **Rule-Based Batch Editor (`Batch → Batch Edit Rules…`):** Sequential declarative rules (set, clear, append, prepend, find/replace, regex, trim, case conversion, author-sort swap/generate, copy field, tag add/remove/replace) with before/after preview, undo support, and JSON presets. No arbitrary scripting or `eval`.
- **Safe File Renaming (`Batch → Rename Files…`):** Rename supported files using metadata templates with live preview, collision policies, atomic no-replace semantics, filesystem-aware case handling, and double-extension preservation (`.fb2.zip`, `.fb2.gz`, `.fb2.bz2`, `.fb2.xz`).
- **Backup & Restoration (`Document → Restore Backup…`):** In-memory staging, external-change detection, directory locking, streaming SHA-256 verification, non-overwriting `.bak` (`.bak1`, …) backups, and atomic replacement. Restoring a backup validates it first and preserves the current file as `.pre-restore.bak`.
- **Offline Metadata Preservation:** Unmodified EPUB archive entries retain their original uncompressed content byte-for-byte with `mimetype` stored first and uncompressed; cover replacement uses copy-on-write when an image is shared with chapter content.

### Optional Online Metadata Providers
- **Offline by default:** No network requests occur unless you explicitly trigger a lookup or enable automatic genre suggestions.
- **Supported providers:** **Open Library** (no API key required), **Hardcover** (personal API token), and **Google Books** (optional API key), with work/edition matching, field-level merge review, and cover lookup.
- **RAM-only session cache:** Provider responses and temporary cover previews stay in memory for the current session only (never written to disk) and respect HTTP cache directives (conservative no-cache default for Google Books).
- **Configurable credential storage:** Choose **Session Only** (default), **PIN** (AES-256-GCM + Scrypt), **Password** (AES-256-GCM + Scrypt), or **Plaintext** under **File → Settings… → Providers**.

### Cross-Platform Desktop Experience
- **Python 3.11+ & Tkinter/ttk** on Windows, Linux, and macOS with Light, Dark, and System theme detection, font-metric high-DPI sizing, **View → Reset Layout**, **File → Recent Folders**, per-format field visibility profiles, optional session-based change indicators, and an integrated status-bar progress indicator with cancellation.
- **Portable mode:** Launch with `--portable` or place a `portable.flag` file beside the executable to store settings, genres, credentials, and logs in a local `data/` directory.

---

## Supported Formats

| Format | Metadata Reading | Metadata Writing | Content Editing | Preview | Archive Conversion | Optional Backend / Notes |
|---|---|---|---|---|---|---|
| **EPUB 2 / EPUB 3** | Yes (full DC, OPF, Calibre, refinements) | Yes (preserves unknown XML & unmodified entries) | Yes (Appearance, Find & Replace, Cleanup, Repair, Image Optimization, EPUB 2→3 Modernization) | Offline chapter preview | — | Optional Java + `epubcheck.jar` for W3C EPUBCheck; DRM/encrypted EPUBs refused. |
| **PDF** | Yes (Document Info + XMP) | Yes (synced Document Info & XMP; narrower field set) | No (metadata-only) | Summary card / notice only | — | Encrypted PDFs refused; digitally signed PDFs require confirmation; native validation unsupported. |
| **FB2 / FB2.ZIP / FBZ / FB2.GZ / FB2.BZ2 / FB2.XZ** | Yes (FictionBook 2.0 `title-info` / `publish-info` + cover) | Yes (metadata + cover; preserves body & namespaces) | No (metadata & cover only) | Offline reading preview | — | Built-in Python codecs; validates signatures, blocks XXE, enforces bounded decompression. |
| **CBZ / CBT** | Yes (`ComicInfo.xml`) | Yes (`ComicInfo.xml`, created only on save) | No (metadata-only; pages preserved byte-for-byte) | Offline comic page / first-page preview | Lossless `CBZ ↔ CBT` | Built-in ZIP/TAR; refuses symlinks, hard links, devices/FIFOs, and path traversal. |
| **CB7 / CBR** *(read-only)* | Yes (`ComicInfo.xml`) | No (read-only) | No (read-only) | Offline comic page / first-page preview | Lossless `CB7/CBR → CBZ` or `CBT` | Requires optional OS-provided `libarchive` / `bsdtar` (never bundled); encrypted/multi-volume RAR refused. |

See [docs/FORMAT_ROADMAP.md](docs/FORMAT_ROADMAP.md) for feasibility notes on additional formats (`MOBI`, `AZW3`, `M4B/MP3`).

---

## Screenshots

All screenshots below use synthetic placeholder books and covers generated solely for testing and documentation.

### Official Packaged `v1.0.0-rc.2` Builds (Cross-Platform)

Window captures taken directly from the official frozen `v1.0.0-rc.2` release packages during automated verification (build `52848489458`, visual verification run [`52850528908`](https://github.com/RadSthaal/epub-metamanager/actions/runs/52850528908)):

| Windows x64 — Light Mode | Windows x64 — Dark Mode |
|---|---|
| ![Windows x64 Light Mode (frozen v1.0.0-rc.2)](assets/screenshots/windows_light.png) | ![Windows x64 Dark Mode (frozen v1.0.0-rc.2)](assets/screenshots/windows_dark.png) |

| macOS (Apple Silicon) — Light Mode | macOS (Intel x64) — Dark Mode |
|---|---|
| ![macOS Apple Silicon Light Mode (frozen v1.0.0-rc.2)](assets/screenshots/macos_light.png) | ![macOS Intel Dark Mode (frozen v1.0.0-rc.2)](assets/screenshots/macos_dark.png) |

| Linux (Ubuntu 22.04) — Light Mode | Linux (Ubuntu 22.04) — Dark Mode |
|---|---|
| ![Linux Ubuntu 22.04 Light Mode (frozen v1.0.0-rc.2)](assets/screenshots/linux_light.png) | ![Linux Ubuntu 22.04 Dark Mode (frozen v1.0.0-rc.2)](assets/screenshots/linux_dark.png) |

### Workspace & Dialog Tools (`v1.0.0-rc.2` Source Mode, Windows)

The dialog captures below were taken running `v1.0.0-rc.2` from source on Windows (Cover Browser from automated run [`52833455304`](https://github.com/RadSthaal/epub-metamanager/actions/runs/52833455304)). The **Batch Processing Profiles** screenshot is omitted pending the `v1.0.0-rc.3` fix for the known GUI target-selection issue noted above.

| Document Preview (EPUB) | Appearance Editor (Before / After) |
|---|---|
| ![Document Preview (RC2 source mode)](assets/screenshots/document_preview.png) | ![Appearance Editor (RC2 source mode)](assets/screenshots/appearance_editor.png) |

| Advanced Content Editor (Find & Replace) | Validate Documents (Native Audit) |
|---|---|
| ![Advanced Content Editor (RC2 source mode)](assets/screenshots/content_editor.png) | ![Validate Documents (RC2 source mode)](assets/screenshots/validate_documents.png) |

| Cover Browser (Dark Mode) | |
|---|---|
| ![Cover Browser (RC2 source mode)](assets/screenshots/cover_browser.png) | |

---

## Security & Verification

All `v1.0.0-rc.2` distribution packages were built natively on GitHub Actions from commit `875f5198101ca04260ae8b735c9e9be1e4622f6e` (official workflow run [`52848489458`](https://github.com/RadSthaal/epub-metamanager/actions/runs/52848489458)).

- **SHA-256 Checksums:** Verify downloads against [`SHA256SUMS.txt`](https://github.com/RadSthaal/epub-metamanager/releases/download/v1.0.0-rc.2/SHA256SUMS.txt) or each archive's `.sha256` sidecar file.
- **GitHub Artifact Attestations:** All four distribution archives and `SHA256SUMS.txt` carry signed SLSA build provenance attestations (`gh attestation verify <file> --repo RadSthaal/epub-metamanager`).
- **Platform-Specific SBOMs:** CycloneDX 1.5 SBOMs (`sbom-Windows-x64.cdx.json`, `sbom-Linux-x64.cdx.json` / `sbom.cdx.json`, `sbom-macOS-arm64.cdx.json`, `sbom-macOS-x64.cdx.json`) are attached to the release as optional supply-chain verification resources.
- **Static Analysis (CodeQL):** [Run `52845309672`](https://github.com/RadSthaal/epub-metamanager/actions/runs/52845309672) — `0` open alerts across Python and GitHub Actions.
- **Automated VirusTotal Verification:** Official release artifacts are verified via [`.github/workflows/virustotal-release-verify.yml`](.github/workflows/virustotal-release-verify.yml) (`tools/virustotal_release_scan.py`). For `v1.0.0-rc.2` (run [`52850528883`](https://github.com/RadSthaal/epub-metamanager/actions/runs/52850528883), `2026-12-30 22:34:32 UTC`), **8/8** scans completed: **5/8** reported **zero detections** (all four distribution archives plus the macOS arm64 executable), and **3/8** standalone executables reported unresolved heuristic/ML detections — Windows `EPUB MetaManager.exe` (`2/62`: `APEX: Malicious`, `Microsoft: Trojan:Win32/Wacatac.B!ml`), Linux `EPUB MetaManager` (`1/65`: `Microsoft: Trojan:Script/Wacatac.C!ml`), and macOS x64 `EPUB MetaManager` (`1/60`: `Microsoft: Trojan:Script/Wacatac.C!ml`). These remain **unresolved suspected false positives** (**not** vendor-confirmed false positives). On `2026-12-31`, local Microsoft Defender scans (`MpCmdRun.exe`, `EngineVersion 1.1.26110.12`, `AVSignatureVersion 1.469.44.0`) of the official Windows archive, extracted `EPUB MetaManager.exe`, and complete extracted Windows distribution directory reported **0 threats**. Zero detections does not guarantee absolute security. See [RELEASE_SECURITY.md](RELEASE_SECURITY.md) for full links, timestamps, hashes, behavioral summaries, and historical `v1.0.0-rc.1` / `v1.0.0-beta.2` records.
- **Upstream Pillow `13.0.0` Advisory (`CVE-2026-137940` / `GHSA-rr9w-vmjp-9cg9`):** Re-verified on `2026-12-31`: `13.0.0` remains the latest Pillow release on PyPI with no patched upstream release yet. This medium-severity integer divide/modulo issue resides inside `PIL.ImageMath`, which is not called by EPUB MetaManager or its supported document-processing workflows. Dependabot tracking remains open, and CI applies a temporary scoped `--ignore-vuln CVE-2026-137940` `pip-audit` exception. See [SECURITY.md](SECURITY.md) for details.
- **Automated & Visual Verification:** CI matrix [run `52845310715`](https://github.com/RadSthaal/epub-metamanager/actions/runs/52845310715) (`6/6` passed: `803 passed, 13 skipped` on Windows Python 3.11/3.13; `802 passed, 14 skipped` on Ubuntu/macOS Python 3.11/3.13 + `53 passed, 1 skipped` libarchive checks on Ubuntu 22.04); automated GUI & visual verification passed on both source ([run `52833455304`](https://github.com/RadSthaal/epub-metamanager/actions/runs/52833455304)) and all four packaged frozen binaries ([run `52850528908`](https://github.com/RadSthaal/epub-metamanager/actions/runs/52850528908): `15 passed, 0 failed, 0 unavailable` per platform). Native interactive testing on physical macOS hardware remains ongoing. See [QUALITY_ASSURANCE.md](QUALITY_ASSURANCE.md).

---

## Installation & Running

### Prebuilt Standalone Packages (Portable Archives)
Download the archive for your platform from the [`v1.0.0-rc.2` release](https://github.com/RadSthaal/epub-metamanager/releases/tag/v1.0.0-rc.2), optionally verify its checksum and attestation, **extract the complete archive**, and run:

- **Windows (x64, `.zip`):** Extract the entire ZIP and run `EPUB MetaManager.exe`. *(Unsigned build: Windows SmartScreen may show an unrecognized-publisher prompt on first launch; verify the download checksum and attestation before running.)*
- **Linux (x64, `.tar.gz`):** Extract the entire archive and run `./EPUB MetaManager`. Built on Ubuntu 22.04 (`GLIBC <= 2.35`) and uses the target system `libstdc++.so.6`. *(Optional local AppImage script in `packaging/build_linux.sh`.)*
- **macOS (Apple Silicon `arm64` / Intel `x64`, `.zip`):** Extract the archive and move `EPUB MetaManager.app` to Applications. *(Unsigned/unnotarized build: macOS Gatekeeper may display an unrecognized-developer prompt on first launch; verify the download checksum and attestation before opening.)*

### Running from Source (Python 3.11+)

Use a project virtual environment (or `start.bat` on Windows / `start.sh` on Linux and macOS, which automatically prefer `.venv`):

```bash
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# Linux / macOS:
source .venv/bin/activate

pip install -r requirements.txt
python main.py
```

On Windows, you can also run directly without activating: `.\.venv\Scripts\python.exe main.py`.
On Linux, ensure `python3-tk` is installed via your system package manager (e.g., `sudo apt install python3-tk`).

### Portable Mode
Launch with `python main.py --portable` (or place an empty file named `portable.flag` beside the executable) to store `settings.json`, `genres.json`, credentials, and logs inside a local `data/` directory.

---

## Optional Online API Setup

No API keys are required for offline editing or **Open Library**. Built-in setup guides and *Test Connection* buttons are included under **File → Settings… → Providers** and **Help → Provider Setup Wizard…**:

- **Open Library:** No account or API key required ([docs](https://openlibrary.org/developers/api)).
- **Hardcover:** Create an account and copy your personal API token from `https://hardcover.app/account/api` ([docs](https://docs.hardcover.app/)).
- **Google Books (optional):** Enable the Books API in Google Cloud Console, create an API key restricted to Books API, and paste it in **Settings → Providers** ([docs](https://developers.google.com/books/docs/v1/using)).

See [docs/PROVIDER_TERMS.md](docs/PROVIDER_TERMS.md) for provider attribution, caching, and policy notes.

---

## Building Standalone Executables & Running Tests

Builds should be created natively on each target OS:

- **Windows:** `powershell -ExecutionPolicy Bypass -File packaging\build_windows.ps1`
- **Linux:** `bash packaging/build_linux.sh`
- **macOS:** `bash packaging/build_macos.sh`

Running tests and dependency audit (reproducible pinned setup):

```bash
pip install -r requirements-dev.txt -c requirements-constraints.txt
pytest -v tests
pip-audit --ignore-vuln CVE-2026-137940
```

---

## Community, Feedback & Bug Reports

EPUB MetaManager is a free, open-source hobby project, and feedback from real-world use helps shape it toward a stable `v1.0.0` release.

- **Questions, ideas & general feedback:** Drop by [GitHub Discussions](https://github.com/RadSthaal/epub-metamanager/discussions) to ask a question, share suggestions, talk through workflows, or let me know how testing goes on your system (especially Linux desktops and Intel Macs).
- **Bugs & issues:** Please open a report on [GitHub Issues](https://github.com/RadSthaal/epub-metamanager/issues) with your **operating system**, **application version** (`v1.0.0-rc.2`), and **steps to reproduce** the issue. Do **not** upload private or copyrighted books or documents. For security vulnerabilities, please follow [SECURITY.md](SECURITY.md) instead of opening a public issue.

---

## Troubleshooting

- **Need to revert a file:** Open **Document → Restore Backup…** to validate and atomically restore a `.bak` file (your current version is preserved as `.pre-restore.bak`).
- **Panel layout looks off:** Use **View → Reset Layout** to restore default book-list and column widths.
- **Logs & Diagnostics:** Open **Help → Diagnostics…** to copy a privacy-safe diagnostic summary (credentials and personal book titles are redacted) or open the rotating log folder.

---

## Documentation, Privacy & Licenses

- [QUALITY_ASSURANCE.md](QUALITY_ASSURANCE.md) — Feature verification matrix, test suite overview, and known limitations
- [RELEASE_SECURITY.md](RELEASE_SECURITY.md) — Release build provenance, VirusTotal verification results, and automated scanning procedure
- [SECURITY.md](SECURITY.md) — Threat model, hardening controls, upstream advisories, and vulnerability reporting
- [PRIVACY.md](PRIVACY.md) — Offline/online data flows, credential security, and local file locations
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — Modular monolith architecture and verification boundaries
- [docs/TRANSACTIONS.md](docs/TRANSACTIONS.md) — Shared single-file transaction and persistence contract
- [ROADMAP.md](ROADMAP.md) — Completed milestones (`v1.0.0-rc.2`) and future post-RC2 directions (including deferred `v1.1` consolidation)
- [CHANGELOG.md](CHANGELOG.md) — Complete version history
- [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) — Dependency license inventory and CycloneDX SBOM reference
- [CONTRIBUTING.md](CONTRIBUTING.md) — Contribution guidelines
- [LICENSE](LICENSE) — MIT License (`Copyright (c) 2026 RadSthaal`)
