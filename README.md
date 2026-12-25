<p align="center">
  <img src="assets/app_icon.png" alt="EPUB MetaManager Logo" width="112" height="112">
</p>

<h1 align="center">EPUB MetaManager</h1>
<h3 align="center">Cross-platform EPUB, PDF, FB2, and Comic Book metadata editor</h3>

<p align="center">
  A lightweight, open-source desktop utility for viewing, editing, previewing, cleaning, validating, normalizing, repairing, optimizing, batch-processing, and renaming EPUB, PDF, FB2 (`.fb2`, `.fb2.zip`, `.fbz`, `.fb2.gz`, `.fb2.bz2`, `.fb2.xz`), CBZ, and CBT files — plus read-only CB7/CBR inspection and conversion — offline without a separate library database.
</p>

<p align="center">
  <a href="https://github.com/RadSthaal/epub-metamanager/actions/workflows/ci.yml"><img src="https://github.com/RadSthaal/epub-metamanager/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/RadSthaal/epub-metamanager/releases/tag/v1.0.0-beta.5"><img src="https://img.shields.io/github/v/release/RadSthaal/epub-metamanager?include_prereleases&label=release" alt="Release"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue.svg" alt="License: MIT"></a>
</p>

---

## Download (Public Prerelease: `v1.0.0-beta.5`)

Standalone portable archives for the **`v1.0.0-beta.5` public prerelease** are available on the [GitHub Release page](https://github.com/RadSthaal/epub-metamanager/releases/tag/v1.0.0-beta.5) — no Python installation required:

| Platform | Package | Direct Download |
|---|---|---|
| **Windows (x64)** | Portable `.zip` | [EPUB-MetaManager-1.0.0-beta.5-Windows-x64.zip](https://github.com/RadSthaal/epub-metamanager/releases/download/v1.0.0-beta.5/EPUB-MetaManager-1.0.0-beta.5-Windows-x64.zip) |
| **Linux (x64)** | Portable `.tar.gz` | [EPUB-MetaManager-1.0.0-beta.5-Linux-x64.tar.gz](https://github.com/RadSthaal/epub-metamanager/releases/download/v1.0.0-beta.5/EPUB-MetaManager-1.0.0-beta.5-Linux-x64.tar.gz) |
| **macOS (Apple Silicon, arm64)** | Portable `.zip` | [EPUB-MetaManager-1.0.0-beta.5-macOS-arm64.zip](https://github.com/RadSthaal/epub-metamanager/releases/download/v1.0.0-beta.5/EPUB-MetaManager-1.0.0-beta.5-macOS-arm64.zip) |
| **macOS (Intel, x64)** | Portable `.zip` | [EPUB-MetaManager-1.0.0-beta.5-macOS-x64.zip](https://github.com/RadSthaal/epub-metamanager/releases/download/v1.0.0-beta.5/EPUB-MetaManager-1.0.0-beta.5-macOS-x64.zip) |
| **Checksums** | SHA-256 | [SHA256SUMS.txt](https://github.com/RadSthaal/epub-metamanager/releases/download/v1.0.0-beta.5/SHA256SUMS.txt) |

*Verification files: `SHA256SUMS.txt`, per-archive `.sha256` sidecars, and CycloneDX SBOM files (`sbom-*.cdx.json`) on the release page are optional verification resources for integrity and supply-chain checks — they are not required to run the application.*

*Release candidate note: **`v1.0.0-rc.1`** (Integrated Document Workspace) is being prepared on the [GitHub Releases page](https://github.com/RadSthaal/epub-metamanager/releases). The direct download links above remain pinned to the latest publicly released prerelease (`v1.0.0-beta.5`) until `v1.0.0-rc.1` is published.*

*Important notes: `v1.0.0-beta.5` is an unsigned public beta prerelease. Windows SmartScreen or macOS Gatekeeper may display a warning on first launch (see [Installation & Running](#installation--running) below). Linux x64 builds target Ubuntu 22.04 (`GLIBC <= 2.35`) and use the target system `libstdc++.so.6`. Interactive desktop testing has been completed on Windows 11 and Linux WSLg; bare-metal Linux and native macOS interactive desktop testing remain ongoing, while all four platforms pass automated CI tests and packaged build checks.*

---

## What's New in `v1.0.0-rc.1` (Release Candidate)

`v1.0.0-rc.1` introduces the **Integrated Document Workspace** on top of `v1.0.0-beta.5`:

- **Shared Archive Service & Additional Formats:** Unified container signature validation, path/limit/stream security policies, lossless **CBZ ↔ CBT** conversion, read/write **FB2.BZ2** / **FB2.XZ**, and read-only **CB7** / **CBR** support (via optional OS `libarchive`/`bsdtar`; no GPL/LGPL native binaries bundled).
- **Offline Document Preview & Content Search:** Non-executing preview for EPUB, comic archives, FB2, and PDF (Book Card/notice) with chapter title fallbacks, collapsible technical details, exact Unicode source-span search, and Preview-to-Edit handoffs.
- **EPUB Appearance Editor:** `Preview Only`, `Reader Controlled`, `Adaptive Theme`, and `Forced Theme` modes with live offline Before/After chapter preview and reversible host-side recovery journals.
- **Advanced Content Editing, Repair, Optimization & Modernization:** Structured XML Find & Replace, repeated-content detection, safe paragraph/section removal, conservative EPUB repair (including verified CSS media-type repair), reference-safe image optimization (explicit lossy and resize disclosure), and semantic EPUB 2 → EPUB 3 modernization retaining `toc.ncx` with optional official W3C EPUBCheck gating.
- **Batch Processing Profiles & Consolidated GUI:** Declarative ordered multi-step workflows combining compatible edits into one verified candidate and backup per document with authentic SHA-256-bound validation evidence checks, unified validation with shared optional EPUBCheck setup, consolidated 7-menu bar (`File`, `Edit`, `Metadata`, `Document`, `Batch`, `View`, `Help`), and platform-scoped runtime icon asset allowlists.

## What's New in `v1.0.0-beta.5`

`v1.0.0-beta.5` is the first public prerelease since `v1.0.0-beta.2` and includes all improvements developed across the intermediate `beta.3`, `beta.4`, and `beta.5` milestones:

- **Expanded Format Support:** Added **FictionBook 2.0** (`.fb2`, `.fb2.zip`, `.fbz`, `.fb2.gz`) metadata and cover editing, and **Comic Book archive** (`.cbz`, `.cbt`) `ComicInfo.xml` editing with read-only first-page cover preview and byte-for-byte comic page preservation.
- **Native Document Validation & Unified EPUBCheck (`Tools → Validate Documents…`):** Read-only, offline native validation for EPUB 2/3, FB2/FB2.ZIP/FBZ/FB2.GZ, CBZ, and CBT alongside optional local W3C EPUBCheck execution (`native.*` vs. `epubcheck.*`), with cancellation, filtering, sorting, and text/JSON export. Native checks complement rather than replace full W3C EPUBCheck or full XSD schema validation, and native PDF validation is currently unsupported (reported explicitly as `unsupported`).
- **Metadata Normalization & Collection Consistency:** Added **Tools → Normalize Metadata…** (Conservative, Standard, Advanced, and Custom profiles with selective approval and staged-only in-memory updates) and **Tools → Collection Consistency Analysis…** (review-only detection of author, publisher, genre, and series variants, missing sort keys, duplicate identifiers, and conflicting titles).
- **Stronger File Safety & Metadata Preservation:** Consolidated all document saves, backup restorations, Content Cleanup writes, safe renames, genre catalog writes, and credential updates behind a shared single-file transaction protocol with streaming SHA-256 verification, directory locking, verified exclusive backups, copy-on-write EPUB cover replacement, richer EPUB 2/3 creator/subject XML identity preservation, and FictionBook dual genre/keyword and person-detail preservation.
- **Improved Review, Preview & Customization Workflows:** Added side-by-side **Review** metadata comparison (with cover thumbnails and per-field/per-book revert), offline visual **Before / After** Content Cleanup preview modes (Hover Preview, Side-by-side Panel, Disabled, and Preview Window), per-format **Settings → Metadata Layout** field visibility profiles, resizable Genre and Description panes, optional session-based metadata change color indicators, **File → Recent Folders**, and improved Windows dark menu bar hover navigation.
- **Cross-Platform Linux Reliability & Supply-Chain Transparency:** Switched Linux x64 release builds to Ubuntu 22.04 (`GLIBC <= 2.35`), fixed Linux cover rendering and Ubuntu 22.04 `libXft` emoji stability, added bundled third-party notices in `LICENSES/`, per-platform CycloneDX 1.5 SBOMs, and GitHub Artifact Attestations.

See [CHANGELOG.md](CHANGELOG.md) for the complete version history.

---

## Quick Start

1. **Download and extract** the portable archive for your operating system (or [run from source](#running-from-source-python-311)).
2. **Launch** `EPUB MetaManager` and click **Add Files** or **Add Folder** (optionally including subfolders) to load EPUB, PDF, FB2, CBZ, or CBT books.
3. **Edit metadata** in the right-hand panel — all changes remain in memory until you save.
4. **Save** your edits with **Save** or **Save All**. By default, an automatic `.bak` backup is created before each file is atomically replaced.

---

## Screenshots

| Light Mode | Dark Mode |
|---|---|
| ![Main Window — Light Mode](assets/screenshots/main_light.png) | ![Main Window — Dark Mode](assets/screenshots/main_dark.png) |

| Safe Filename Rename Preview (Multi-Format) | Batch Edit Rules |
|---|---|
| ![Rename Preview](assets/screenshots/rename_preview.png) | ![Batch Edit](assets/screenshots/batch_edit.png) |

| Content Cleanup Before/After Preview | Metadata Change Review (with Cover Comparison) |
|---|---|
| ![Content Cleanup Preview](assets/screenshots/cleanup_preview.png) | ![Metadata Change Review](assets/screenshots/review_changes.png) |

| Optional Local EPUBCheck Validation | Settings (Dark Mode) |
|---|---|
| ![EPUBCheck Validation](assets/screenshots/epubcheck_dialog.png) | ![Settings Dialog](assets/screenshots/settings_dark.png) |

| Validate Documents (Native & EPUBCheck) | Normalize Metadata (Staged Preview) |
|---|---|
| ![Validate Documents](assets/screenshots/validate_documents.png) | ![Normalize Metadata](assets/screenshots/normalize_metadata.png) |

| Collection Consistency Analysis (Review Only) | |
|---|---|
| ![Collection Consistency Analysis](assets/screenshots/collection_consistency.png) | |

*(All screenshots above use synthetic placeholder books, neutral paths, and synthetic generated covers.)*

---

## Features

### Multi-Format Compatibility
- **EPUB 2 and EPUB 3:** Locates the OPF dynamically through `META-INF/container.xml`, supports Dublin Core elements, OPF refinements, Calibre-compatible `title_sort`, `series`, and `series_index`, multiple authors and subjects, and preserves unknown metadata elements and distinct XML attributes by default.
- **PDF metadata:** Edits core metadata fields via pure-Python `pypdf` and synchronizes Document Info and XMP packets (including alternative `xmpmeta` prefixes and standalone `rdf:RDF`), while preserving pages, bookmarks, hyperlinks, annotations, forms, embedded attachments, and unknown XMP namespaces.
- **FB2, FB2.ZIP, FBZ, and FB2.GZ (FictionBook 2.0):** Edits `title-info` and `publish-info` metadata and cover images while preserving book body content, custom XML namespaces, undisplayed person details, unrelated binary assets, and unrelated archive entries. Validates actual file signatures, refuses ambiguous multi-FB2 archives, blocks XXE, and enforces bounded GZIP decompression limits.
- **CBZ and CBT (Comic Book ZIP / TAR):** Reads and writes `ComicInfo.xml` metadata (created only when saving edits) and provides a read-only cover preview from the first comic page while preserving all comic page images byte-for-byte, archive ordering, and unrelated entries. Validates actual ZIP/TAR signatures and refuses TAR symlinks, hard links, devices/FIFOs, and path traversal.
- **Format-aware safeguards:** Refuses DRM/encrypted EPUBs and encrypted PDFs; warns and requires explicit confirmation before saving digitally signed PDFs; disables unsupported controls cleanly per format.

### Metadata Editing
- **Basic and advanced fields:** Edit Title, Title Sort (with automatic article-moving generation), Author(s) (preserving names containing commas), Author Sort (with one-click Swap and Generate tools), Series and Series Index, Language, Publisher, Publication Date, Description (Plain Text or Raw HTML with Strip HTML), ISBN, ASIN, Contributors, Translators, Rights, Source, Format, Type, and other identifiers.
- **Clickable Genre Selector:** Alphabetical or grouped toggle buttons backed by a customizable `genres.json` catalog with aliases, parent/subgenre hierarchies, favorites, search filtering, context-menu catalog management, and preservation of non-catalog EPUB subjects.
- **Keep Checkboxes and Metadata Cleanup:** Each editable metadata field has a **Keep** checkbox beside it. These checkboxes do not restrict ordinary manual editing; they control which optional fields are retained when running **Clear unchecked fields** (for the current book, selected books, or all loaded books). Required metadata, primary identifiers, structural references, and unknown metadata remain protected during standard cleanup, and your Keep preferences are saved locally.
- **Cover preview and replacement (EPUB, FB2, FB2.ZIP, FBZ, FB2.GZ):** Preview existing covers (with EXIF normalization, CMYK handling, and cross-platform Tk PNG fallback), replace with local JPEG/PNG images (enforcing extension/MIME consistency), or browse covers from configured online providers. CBZ and CBT display page 1 as a read-only cover preview.
- **Metadata Change Review:** **Review** opens a side-by-side Original vs. Proposed comparison for the current book or all modified books, showing **Added**, **Modified**, **Removed**, or **Unchanged** status (changed-only by default with a *Show unchanged fields* toggle), side-by-side cover thumbnails, and per-field or per-book revert.
- **Content Cleanup & Visual Preview (EPUB):** **Tools → Content Cleanup** scans EPUB XHTML/XML for unwanted promotional hyperlinks or standalone URLs matching user-specified domains, with saved domain profiles, per-item review checkboxes, configurable offline preview modes (**Hover Preview**, **Side-by-side Panel**, **Disabled**, plus a separate **Preview Window…**), backups, and atomic saves. Save or discard pending metadata edits before running Content Cleanup. Copyright notices, rights statements, internal anchors, footnotes, and navigation are preserved.
- **Native Document Validation & Optional EPUBCheck:** **Tools → Validate Documents…** validates current, selected, or all loaded EPUB 2/3, FB2/FB2.ZIP/FBZ/FB2.GZ, CBZ, and CBT documents read-only via the built-in zero-dependency Native Document Audit engine (`native.*`), with optional side-by-side W3C EPUBCheck execution for EPUB (`epubcheck.*`), cancellation, filtering, sorting, and text/JSON export. Native checks do not replace full W3C EPUBCheck or full XSD validation, and PDF native validation is explicitly reported as `unsupported`. **Tools → Validate EPUB with EPUBCheck…** remains available for standalone local EPUBCheck runs.
- **Metadata Normalization & Collection Consistency:** **Tools → Normalize Metadata…** proposes deterministic metadata cleanups under Conservative, Standard, Advanced, or Custom profiles using read-only genre-catalog snapshots, selective approval, conflict/staleness checks, and staged-only updates persisted via **Save / Save All**. **Tools → Collection Consistency Analysis…** surfaces spelling variants, missing supported sort keys, duplicate identifiers, and conflicting titles as review-only suggestions.

### File Safety and Integrity
- **Shared single-file transaction protocol ([docs/TRANSACTIONS.md](docs/TRANSACTIONS.md)):** All document saves, backup restorations, Content Cleanup writes, safe renames, genre catalog updates, and credential writes share streaming SHA-256 snapshots, non-blocking directory locking, candidate validation, digest-verified exclusive backup publication, and atomic `os.replace`.
- **In-memory staging:** Manual metadata edits, batch rules, and accepted normalization proposals remain staged in memory until **Save** or **Save All**. Content Cleanup refuses dirty targets so unapproved metadata drafts are never saved implicitly.
- **Atomic writes and automatic backups:** Saves write to a temporary sibling file, verify candidate and backup digests, and swap into place atomically, creating non-overwriting `.bak` (`.bak1`, …) backups by default. Renaming retains verified recovery copies under both names.
- **Backup restoration and external-change protection:** Detects external file modifications before writing and refuses silent overwrite. **Tools → Restore Backup…** validates `.bak` files through the real format handler and preserves the current file as `.pre-restore.bak` before restoring.
- **Archive-entry preservation (EPUB):** Unmodified archive entries retain their original uncompressed content byte-for-byte with `mimetype` kept first and uncompressed (`ZIP_STORED`), preserving ZIP archive and member comments. Cover replacement uses copy-on-write when a cover image is shared with chapter content.
- **Input hardening:** Enforces bounded ZIP/XML/image limits and rejects path traversal, duplicate ZIP entries, POSIX ZIP symlinks, XML entity expansion (XXE), and pre-CRC archive bombs.

### Batch Editing and Organization
- **Rule-based Batch Editor:** Apply sequential declarative rules (set, clear, append, prepend, find/replace, regex, trim, case conversion, author-sort swap/generate, copy field, and tag add/remove/replace without duplicates) with a before/after preview, undo support, and reusable JSON presets. No arbitrary scripting or `eval`.
- **Safe file renaming:** Rename EPUB, PDF, FB2, FB2.ZIP, FBZ, FB2.GZ, CBZ, and CBT files from metadata templates with live preview, collision policies, atomic no-replace semantics, filesystem-aware case handling, and UTF-8 byte-length limits while preserving file extensions (including `.fb2.zip` and `.fb2.gz`).
- **Library tools & navigation:** Includes **Metadata Audit**, **Find Duplicates**, copy/paste metadata between books, format/status filters (EPUB/PDF/FB2/CBZ/CBT only, modified, missing genres, missing author sort), **File → Recent Folders** with **Clear Recent Locations**, per-format **Settings → Metadata Layout** field visibility, optional session-based metadata change color indicators, desktop hover switching on the Windows themed menu bar, and an integrated status-bar progress indicator with safe cancellation.

### Online Metadata Lookup
- **Offline by default:** No network requests occur unless you explicitly trigger a lookup or enable automatic genre suggestions.
- **Optional providers:** Supports **Open Library** (no API key required), **Hardcover** (personal API token), and **Google Books** (optional API key), with work/edition matching, field-level merge review, and cover lookup.
- **RAM-only session cache:** Provider responses and temporary cover previews are cached in memory for the current session only (respecting RFC 9111 HTTP cache directives, with conservative no-cache defaults for Google Books) and are never written to disk.
- **Configurable credential storage:** Choose **Session Only** (default), **PIN** (AES-256-GCM + Scrypt), **Password** (AES-256-GCM + Scrypt), or **Plaintext** under **Settings → Providers**.

### Platform Support
- **Cross-platform desktop GUI:** Built on Python 3.11+ and Tkinter/ttk for Windows, Linux, and macOS.
- **Themes and high-DPI support:** Light, Dark, and System theme detection (Windows, macOS, and Linux Freedesktop/GNOME/KDE/XFCE) with font-metric Treeview row heights and **View → Reset Layout**.
- **Portable mode:** Launch with `--portable` or place a `portable.flag` file beside the executable to store configuration and logs in a local `data/` folder.

---

## Supported Formats

| Format | Editable Fields | Cover Support | Notes |
|---|---|---|---|
| **EPUB 2 / EPUB 3** | All Basic & Advanced fields (Title, Sort, Authors, Tags, Series, ISBN, ASIN, Description, Publisher, Date, Language, Contributors, Translators, Rights, etc.) | Preview, Replace, Online Cover Browser | DRM/encrypted EPUBs are refused. Unmodified archive entries retain their original uncompressed content. |
| **PDF** | Title, Author(s), Genre/Tags, Description, Date, Language, Publisher, ISBN, Rights (synced between Document Info & XMP) | Disabled (page 1 is document content, not an EPUB cover) | Encrypted PDFs refused; digitally signed PDFs require explicit confirmation before saving. Native validation unsupported. |
| **FB2 / FB2.ZIP / FBZ / FB2.GZ / FB2.BZ2 / FB2.XZ** | Title, Author(s), Genre/Tags, Series & Index, Language, Publisher, Date, Description, ISBN, Translators | Preview, Replace, Online Cover Browser | Validates actual file signature; preserves body text, custom XML namespaces, unrelated binary assets, and unrelated ZIP entries. Refuses ambiguous multi-FB2 archives and enforces bounded decompression. |
| **CBZ / CBT** | Title, Author(s)/Writers, Genre/Tags, Series & Index, Language, Publisher, Date, Description, Contributors (`ComicInfo.xml`) | Read-only preview (first comic page); replacement disabled | Validates actual ZIP/TAR signature; preserves all comic page images byte-for-byte, archive ordering, and unrelated entries; refuses TAR symlinks/hard links/devices/FIFOs. Losslessly convertible between CBZ and CBT. `ComicInfo.xml` created only when saving edits. |
| **CB7 / CBR *(read-only)*** | Read-only `ComicInfo.xml` metadata inspection | Read-only preview (first comic page) | Requires optional OS-provided `libarchive` / `bsdtar` (never bundled); refuses encrypted/multi-volume RAR archives; losslessly convertible to editable CBZ or CBT. |

See [docs/FORMAT_ROADMAP.md](docs/FORMAT_ROADMAP.md) for the feasibility analysis of additional formats (`CB7`, `CBR`, `FB2.BZ2`, `FB2.XZ`, `MOBI`, `AZW3`, `M4B/MP3`).

---

## Testing, Verification & Security Notes

- **Automated test suite:** **750 passed, 8 skipped** locally on Windows 11 (`Python 3.13.17`, including real official W3C EPUBCheck `v5.4.0` combined-profile, image-optimization, and content-cleanup tests) and **745 passed, 13 skipped** locally on Ubuntu WSL2/Xvfb (`Python 3.14.4`), verified across the 6-job GitHub Actions CI matrix (Ubuntu, Windows, and macOS, including synthetic W3C EPUBCheck `v5.4.0` validation and `ubuntu-22.04` `libarchive.ctypes` + GUI smoke test) and both CodeQL analysis jobs (`0` open alerts).
- **Large-scale multi-format & EPUBCheck compatibility testing:** Verified in read-only, disposable-copy test runs across EPUB 2/3, PDF, FB2/FB2.ZIP/FBZ/FB2.GZ, CBZ, and CBT documents with original SHA-256 preservation, pixel-verified cover replacement, byte-identical backup restoration, W3C EPUBCheck `v5.4.0` and official FictionBook 2.0 / ComicInfo v2.0 XSD checks, and safe refusal of unsupported future formats.
- **Upstream Pillow `13.0.0` advisory (`CVE-2026-137940`):** Pillow `13.0.0` has a medium-severity upstream advisory (`GHSA-rr9w-vmjp-9cg9`) affecting integer division/modulo inside `PIL.ImageMath` with no patched PyPI release yet. Static transitive dependency inspection and runtime import verification confirm `PIL.ImageMath` is unreachable in EPUB MetaManager workflows (including image optimization). Dependabot tracking remains open, and CI applies a temporary scoped `--ignore-vuln CVE-2026-137940` `pip-audit` exception that will be removed once an official patched Pillow release is published. See [SECURITY.md](SECURITY.md) for the full assessment.

See [QUALITY_ASSURANCE.md](QUALITY_ASSURANCE.md) for the complete verification matrix and known limitations, [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) and [docs/TRANSACTIONS.md](docs/TRANSACTIONS.md) for technical architecture and persistence guarantees, and [ROADMAP.md](ROADMAP.md) for post-`v1.0.0-rc.1` plans.

---

## Installation & Running

### Prebuilt Standalone Packages (Portable Archives)
Download the archive for your platform from the [v1.0.0-beta.5 release](https://github.com/RadSthaal/epub-metamanager/releases/tag/v1.0.0-beta.5) (optionally verifying its SHA-256 checksum against `SHA256SUMS.txt`), extract, and run:
- **Windows (x64, `.zip`):** Extract and run `EPUB MetaManager.exe`. *(Unsigned beta build: Windows SmartScreen may show "Windows protected your PC" on first launch — click **More info → Run anyway**.)*
- **Linux (x64, `.tar.gz`):** Extract and run `./EPUB MetaManager`. Built on Ubuntu 22.04 (`GLIBC <= 2.35`) and uses the target system C++ runtime (`libstdc++.so.6`) for Pillow's AVIF codec. *(Optional local AppImage build script in `packaging/build_linux.sh`.)*
- **macOS (Apple Silicon `arm64` / Intel `x64`, `.zip`):** Extract and move `EPUB MetaManager.app` to Applications. *(Unsigned/unnotarized beta build: macOS Gatekeeper may block double-click on first launch — right-click → **Open**, or allow in **System Settings → Privacy & Security**; optional local DMG script in `packaging/build_macos.sh`.)*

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
Launch with `python main.py --portable` (or place an empty file named `portable.flag` beside the executable) to store `settings.json`, `genres.json`, credentials, and logs inside a local `data/` directory. Provider response caches and temporary cover previews are held in RAM for the current session only and are never written to disk.

---

## Optional Online API Setup

No API keys are required for offline editing or **Open Library**. Built-in setup guides and *Test Connection* buttons are included under **Settings → Providers** and **Help → Provider Setup Wizard…**:

- **Open Library:** No account or API key required ([docs](https://openlibrary.org/developers/api)).
- **Hardcover:** Create an account and copy your personal API token from `https://hardcover.app/account/api` ([docs](https://docs.hardcover.app/)).
- **Google Books (optional):** Enable the Books API in Google Cloud Console, create an API key restricted to Books API, and paste it in **Settings → Providers** ([docs](https://developers.google.com/books/docs/v1/using)).

See [docs/PROVIDER_TERMS.md](docs/PROVIDER_TERMS.md) for provider attribution, caching, and policy notes.

---

## Building Standalone Executables

Builds should be created natively on each target OS:

- **Windows:** `powershell -ExecutionPolicy Bypass -File packaging\build_windows.ps1`
- **Linux:** `bash packaging/build_linux.sh`
- **macOS:** `bash packaging/build_macos.sh`

Rebuilding platform icons from `icon.png`:

```bash
python packaging/build_icons.py
```

Running tests and dependency audit (reproducible pinned setup):

```bash
pip install -r requirements-dev.txt -c requirements-constraints.txt
pytest -v tests
pip-audit --ignore-vuln CVE-2026-137940
```

---

## Troubleshooting

- **Need to revert a file:** Open **Tools → Restore Backup…** to validate and atomically restore a `.bak` file (your current version is preserved as `.pre-restore.bak`).
- **Panel layout looks off:** Use **View → Reset Layout** to restore default book-list and column widths.
- **Logs & Diagnostics:** Open **Help → Diagnostics…** to copy a privacy-safe diagnostic summary (credentials and personal book titles are redacted) or open the rotating log folder.

---

## Documentation, Privacy & Licenses

- [QUALITY_ASSURANCE.md](QUALITY_ASSURANCE.md) — Detailed feature verification matrix, test suite overview, and known limitations
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — Modular monolith architecture and verification boundaries
- [docs/TRANSACTIONS.md](docs/TRANSACTIONS.md) — Shared single-file transaction and persistence contract
- [ROADMAP.md](ROADMAP.md) — Completed milestones (`v1.0.0-rc.1`) and future post-RC1 directions
- [LICENSE](LICENSE) — MIT License (`Copyright (c) 2026 RadSthaal`)
- [PRIVACY.md](PRIVACY.md) — Offline/online data flows, credential security, and local file locations
- [SECURITY.md](SECURITY.md) — Threat model, hardening controls, upstream advisories, and vulnerability reporting
- [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) — Dependency license inventory and CycloneDX SBOM reference
- [CONTRIBUTING.md](CONTRIBUTING.md) — Contribution guidelines
- [CHANGELOG.md](CHANGELOG.md) — Version history
