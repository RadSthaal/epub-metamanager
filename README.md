<p align="center">
  <img src="assets/app_icon.png" alt="EPUB MetaManager Logo" width="112" height="112">
</p>

<h1 align="center">EPUB MetaManager</h1>
<h3 align="center">Cross-platform EPUB, PDF, FB2, CBZ, and CBT metadata editor</h3>

<p align="center">
  A lightweight, open-source desktop utility for viewing, editing, cleaning, validating, batch-processing, and renaming EPUB, PDF, FB2, FB2.ZIP, FBZ, FB2.GZ, CBZ, and CBT files offline without a separate library database.
</p>

<p align="center">
  <a href="https://github.com/RadSthaal/epub-metamanager/actions/workflows/ci.yml"><img src="https://github.com/RadSthaal/epub-metamanager/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/RadSthaal/epub-metamanager/releases/tag/v1.0.0-beta.2"><img src="https://img.shields.io/github/v/release/RadSthaal/epub-metamanager?include_prereleases&label=release" alt="Release"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue.svg" alt="License: MIT"></a>
</p>

---

## Current Development Status (`v1.0.0-beta.5` Release Candidate)

This source tree is preparing **`v1.0.0-beta.5` (Native Validation, Metadata Normalization & Reliability)** as a local release candidate (not yet published). It builds on the `beta.4` shared single-file transaction architecture ([docs/TRANSACTIONS.md](docs/TRANSACTIONS.md)) and adds:

- **Native Document Audit (`Tools → Validate Documents…`):** Read-only, zero-dependency native validation for EPUB 2/3, FB2, FB2.ZIP, FBZ, FB2.GZ, CBZ, and CBT alongside optional official W3C EPUBCheck (`native.*` vs `epubcheck.*` distinct diagnostic namespaces), bounded concurrency, cancellation, sorting/filtering, and text/JSON export. PDF native validation remains unsupported (explicitly reported as `unsupported`, never as passed). Native checks do not claim complete W3C EPUBCheck or full XSD schema equivalence.
- **Metadata Normalization (`Tools → Normalize Metadata…`):** Configurable profiles (**Conservative**, **Standard**, **Advanced**, **Custom**), detached read-only `GenreCatalog` alias snapshots, explicit selective approval, stale-proposal and conflict rejection, and strict staged-only application (never writing directly to disk; all persistence flows through **Review Changes…** and **Save / Save All**).
- **Collection Consistency Analysis (`Tools → Collection Consistency Analysis…`):** Bounded one-pass detection of author, publisher, genre, and series spelling variants, missing supported sort keys, duplicate identifiers, and conflicting titles sharing an identifier (review-only suggestions; never auto-merges).

Save or discard pending metadata edits before running **Tools → Content Cleanup**. Keep verified `.bak` backups enabled. The latest published prebuilt binaries remain `v1.0.0-beta.2` below until `v1.0.0-beta.5` is reviewed and released.

## Download (Latest Published Prerelease: `v1.0.0-beta.2`)

Standalone portable archives are available on the [GitHub Release page](https://github.com/RadSthaal/epub-metamanager/releases/tag/v1.0.0-beta.2) — no Python installation required:

| Platform | Package | Direct Download |
|---|---|---|
| **Windows (x64)** | Portable `.zip` | [EPUB-MetaManager-1.0.0-beta.2-Windows-x64.zip](https://github.com/RadSthaal/epub-metamanager/releases/download/v1.0.0-beta.2/EPUB-MetaManager-1.0.0-beta.2-Windows-x64.zip) |
| **Linux (x64)** | Portable `.tar.gz` | [EPUB-MetaManager-1.0.0-beta.2-Linux-x64.tar.gz](https://github.com/RadSthaal/epub-metamanager/releases/download/v1.0.0-beta.2/EPUB-MetaManager-1.0.0-beta.2-Linux-x64.tar.gz) |
| **macOS (Apple Silicon, arm64)** | Portable `.zip` | [EPUB-MetaManager-1.0.0-beta.2-macOS-arm64.zip](https://github.com/RadSthaal/epub-metamanager/releases/download/v1.0.0-beta.2/EPUB-MetaManager-1.0.0-beta.2-macOS-arm64.zip) |
| **macOS (Intel, x64)** | Portable `.zip` | [EPUB-MetaManager-1.0.0-beta.2-macOS-x64.zip](https://github.com/RadSthaal/epub-metamanager/releases/download/v1.0.0-beta.2/EPUB-MetaManager-1.0.0-beta.2-macOS-x64.zip) |
| **Checksums** | SHA-256 | [SHA256SUMS.txt](https://github.com/RadSthaal/epub-metamanager/releases/download/v1.0.0-beta.2/SHA256SUMS.txt) |

*Note: `v1.0.0-beta.2` is an unsigned beta prerelease. Windows SmartScreen or macOS Gatekeeper may display a warning on first launch (see [Installation & Running](#installation--running) below). Full interactive desktop verification has been completed on Windows; Linux and macOS packages have passed automated CI tests and packaged build checks.*

---

## Quick Start

1. **Download and extract** the portable archive for your operating system (or [run from source](#running-from-source-python-311)).
2. **Launch** `EPUB MetaManager` and click **Add Files** or **Add Folder** (optionally including subfolders) to load EPUB or PDF books.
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
- **EPUB 2 and EPUB 3:** Locates the OPF dynamically through `META-INF/container.xml`, supports Dublin Core elements, OPF refinements, Calibre-compatible `title_sort`, `series`, and `series_index`, multiple authors and subjects, and preserves unknown metadata elements by default.
- **PDF metadata:** Edits core metadata fields via pure-Python `pypdf` and synchronizes Document Info and XMP packets (including alternative `xmpmeta` prefixes and standalone `rdf:RDF`), while preserving pages, bookmarks, hyperlinks, annotations, forms, embedded attachments, and unknown XMP namespaces.
- **FB2, FB2.ZIP, FBZ, and FB2.GZ (FictionBook 2.0):** Edits `title-info` and `publish-info` metadata (title, authors, genres, annotation, date, language, translators, series/sequence, publisher, ISBN) and cover images while preserving book body content, custom XML namespaces, unrelated binary assets, and unrelated archive entries. Validates actual file signatures, refuses ambiguous multi-FB2 archives, blocks XXE, and enforces bounded GZIP decompression limits.
- **CBZ and CBT (Comic Book ZIP / TAR):** Reads and writes `ComicInfo.xml` metadata (created only when saving edits) and provides a read-only cover preview from the first comic page while preserving all comic page images byte-for-byte, archive ordering, and unrelated entries. Validates actual ZIP/TAR signatures and refuses TAR symlinks, hard links, devices/FIFOs, and path traversal.
- **Format-aware safeguards:** Refuses DRM/encrypted EPUBs and encrypted PDFs; warns and requires explicit confirmation before saving digitally signed PDFs; disables unsupported controls cleanly per format.

### Metadata Editing
- **Basic and advanced fields:** Edit Title, Title Sort (with automatic article-moving generation), Author(s) (preserving names containing commas), Author Sort (with one-click Swap and Generate tools), Series and Series Index, Language, Publisher, Publication Date, Description (Plain Text or Raw HTML with Strip HTML), ISBN, ASIN, Contributors, Translators, Rights, Source, Format, Type, and other identifiers.
- **Clickable Genre Selector:** Alphabetical or grouped toggle buttons backed by a customizable `genres.json` catalog with aliases, parent/subgenre hierarchies, favorites, search filtering, and preservation of non-catalog EPUB subjects.
- **Keep Checkboxes and Metadata Cleanup:** Each editable metadata field has a **Keep** checkbox beside it. These checkboxes do not restrict ordinary manual editing; they control which optional fields are retained when running **Clear unchecked fields** (for the current book, selected books, or all loaded books). Required metadata, primary identifiers, structural references, and unknown metadata remain protected during standard cleanup, and your Keep preferences are saved locally.
- **Cover preview and replacement (EPUB, FB2, FB2.ZIP):** Preview existing covers (with EXIF normalization, CMYK handling, and cross-platform Tk PNG fallback), replace with local JPEG/PNG images (enforcing extension/MIME consistency), or browse covers from configured online providers. CBZ displays page 1 as a read-only cover preview.
- **Metadata Change Review:** **Review** opens a side-by-side Original vs. Proposed comparison for the current book or all modified books, showing **Added**, **Modified**, **Removed**, or **Unchanged** status (changed-only by default with a *Show unchanged fields* toggle), side-by-side cover thumbnails, and per-field or per-book revert.
- **Content Cleanup & Visual Preview (EPUB):** **Tools → Content Cleanup** scans EPUB XHTML/XML for unwanted promotional hyperlinks or standalone URLs matching user-specified domains, with saved domain profiles, per-item review checkboxes, a safe offline hover preview (600 ms) and resizable side-by-side **Before / After** visual preview (zero JavaScript, zero network access, exact cleanup engine parity), backups, and atomic saves. Copyright notices, rights statements, internal anchors, footnotes, and navigation are preserved.
- **Native Document Validation & Optional EPUBCheck:** **Tools → Validate Documents…** validates current, selected, or all loaded EPUB 2/3, FB2/FB2.ZIP/FBZ/FB2.GZ, CBZ, and CBT documents read-only via the integrated zero-dependency Native Document Audit engine (`native.*`), with optional side-by-side W3C EPUBCheck execution for EPUB (`epubcheck.*`), cancellation, filtering, sorting, and text/JSON export. PDF native validation is explicitly reported as unsupported. **Tools → Validate EPUB with EPUBCheck…** remains available for standalone local EPUBCheck validation.
- **Metadata Normalization & Collection Consistency:** **Tools → Normalize Metadata…** proposes deterministic metadata cleanups under Conservative, Standard, Advanced, or Custom profiles using detached read-only `GenreCatalog` snapshots, selective approval, conflict/staleness guards, and staged-only in-memory updates persisted through the shared transaction protocol. **Tools → Collection Consistency Analysis…** surfaces spelling variants, missing supported sort keys, duplicate identifiers, and conflicting titles as review-only suggestions.

### File Safety and Integrity
- **Shared single-file transaction protocol ([docs/TRANSACTIONS.md](docs/TRANSACTIONS.md)):** All document saves, backup restorations, Content Cleanup writes, renames, genre catalog updates, and credential saves route through `persistence.py` and `mutations.py`, combining streaming SHA-256 content snapshots, non-blocking directory locking (`flock` on POSIX, byte-range lock file `.epub-metamanager.lock` on Windows), private candidate validation, verified exclusive backup publication, atomic `os.replace`, and post-commit refresh status reporting.
- **In-memory staging:** Manual metadata edits and batch rules are staged until **Save** or **Save All**. Content Cleanup refuses dirty targets so unapproved metadata drafts are never saved implicitly.
- **Atomic writes and automatic backups:** Saves write to a temporary sibling file, verify the candidate and backup digests, and swap into place atomically, creating non-overwriting `.bak` (`.bak1`, …) backups by default. Renaming retains verified recovery copies under both names.
- **Backup restoration and external-change protection:** Detects external modifications (including equal-size, equal-timestamp content changes and inode replacement) and refuses silent overwrite. **Tools → Restore Backup…** validates `.bak` files through the real format handler and preserves the current file as `.pre-restore.bak` before restoring.
- **Archive-entry preservation (EPUB):** Unmodified archive entries retain their original uncompressed content byte-for-byte with `mimetype` kept first and uncompressed (`ZIP_STORED`), preserving ZIP archive and member comments. Cover replacement uses a conservative copy-on-write resource so shared chapter illustrations are not overwritten.
- **Input hardening:** Enforces bounded ZIP/XML/image limits and rejects path traversal, duplicate ZIP entries, POSIX ZIP symlinks, XML entity expansion (XXE), and pre-CRC archive bombs.

### Batch Editing and Organization
- **Rule-based Batch Editor:** Apply sequential declarative rules (set, clear, append, prepend, find/replace, regex, trim, case conversion, author-sort swap/generate, copy field, and tag add/remove/replace without duplicates) with a before/after preview, undo support, and reusable JSON presets. No arbitrary scripting or `eval`.
- **Safe file renaming:** Rename EPUB, PDF, FB2, FB2.ZIP, FBZ, FB2.GZ, CBZ, and CBT files from metadata templates with live preview, collision policies, atomic no-replace semantics, filesystem-aware case handling, and UTF-8 byte-length limits while preserving file extensions (including `.fb2.zip` and `.fb2.gz`).
- **Library tools & navigation:** Includes **Metadata Audit**, **Find Duplicates**, copy/paste metadata between books, format/status filters (EPUB/PDF/FB2/CBZ/CBT only, modified, missing genres, missing author sort), **File → Recent Folders** with **Clear Recent Locations**, desktop hover switching on the Windows themed menu bar, and an integrated status-bar progress indicator with safe cancellation.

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

## Testing and Verification

- **Automated test suite (`v1.0.0-beta.5` local RC):** **497 tests across 36 test modules** (`pytest -q tests`), combining the `beta.4` transaction/format/GUI suite, the integrated Native Document Audit (`0.4.1`) and Metadata Normalizer (`0.2.1`) suites, and full integration, metadata-identity, reliability, QA-runner, and packaging regression suites:
  - **Windows 11 x64 (`Python 3.13.17`, with `EPUBCHECK_JAR`, pinned official `FB2_SCHEMA` & `COMIC_SCHEMA`, and built `v1.0.0-beta.5` EXE):** **495 passed, 0 failed, 2 skipped** (`12` subtests passed; `494 passed, 3 skipped` in source-only run plus `1 passed` on `test_28_extracted_package` against the rebuilt `v1.0.0-beta.5` executable). Independent `pikepdf`/`reportlab` syntax validation also passed in an isolated QA venv (`requirements-qa.txt`).
  - **Ubuntu 26.04.1 LTS WSL2 / WSLg (`Python 3.14.4`, `Tk 8.6`):** Full Xvfb suite, High-DPI (`1024×768 @ 144 DPI`) main-window and five-dialog accessibility audit, live WSLg `--gui-smoke-test`, and local Linux PyInstaller build + ELF ABI inspection (`libstdc++.so.6` excluded, zero `GLIBCXX`/`CXXABI` versioned symbols) + packaged `test_28_extracted_package`.
- **Real-world multi-format corpus audit (`1,291` documents across 13 format categories):** Audited read-only originals with disposable write copies (`tools/corpus_audit_runner.py`, `1,291/1,291` original SHA-256 unchanged, exit code `0`):
  - **391/391** unsupported future formats (`CBR`, `CB7`, `MOBI`, `AZW3`) safely refused.
  - **895/895** eligible supported documents (`100` EPUB2, `100` EPUB3, `99` unencrypted PDF, `99` valid FB2 × 4 containers, `100` CBZ, `100` CBT) passed Pass 1 individual edits, Pass 2 combined edits (including `description`), resource preservation, pixel-verified cover replacement (**571/571**), post-edit external validation (**796/796** executed across EPUBCheck `v5.4.0` + pinned official `FictionBook.xsd` & `ComicInfo.xsd` with `0` new EPUBCheck regressions; `99` PDFs `not_applicable`), and byte-identical backup restoration (`5` unreadable/encrypted originals recorded as `expected_policy_refusal`: `1` encrypted PDF + `1` malformed FB2 without `<title-info>` and its `3` repackaged derivatives; `0` unexpected failures).
  - **895/895** opened documents analyzed for normalization (`14/14` exercised multi-proposal/single-proposal idempotence runs passed, `881` no-op with zero safe auto-applied proposals); **Collection Consistency** scanned all `895` opened documents in `234.1 ms` (`19` observations, `complete=True`, explicit omitted-member count tracking).
- **Private real-world EPUB compatibility audit (W3C EPUBCheck `v5.4.0`):** Re-verified across all 303 private EPUB files (`302/302` eligible EPUB 2/3 passed, `604/604` round-trips, `299/299` pixel-verified cover replacements, `302/302` archive hashes and byte-exact backup restorations, `0` new EPUBCheck regressions, `303/303` original SHA-256 unchanged, exit code `0`).

See [QUALITY_ASSURANCE.md](QUALITY_ASSURANCE.md) for the complete verification matrix, Native vs. External validator comparisons, and known limitations; [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) and [docs/TRANSACTIONS.md](docs/TRANSACTIONS.md) for system architecture and transaction guarantees; and [ROADMAP.md](ROADMAP.md) for future directions.

---

## Supported Formats

| Format | Editable Fields | Cover Support | Notes |
|---|---|---|---|
| **EPUB 2 / EPUB 3** | All Basic & Advanced fields (Title, Sort, Authors, Tags, Series, ISBN, ASIN, Description, Publisher, Date, Language, Contributors, Translators, Rights, etc.) | Preview, Replace, Online Cover Browser | DRM/encrypted EPUBs are refused. Unmodified archive entries retain their original uncompressed content. |
| **PDF** | Title, Author(s), Genre/Tags, Description, Date, Language, Publisher, ISBN, Rights (synced between Document Info & XMP) | Disabled (page 1 is document content, not an EPUB cover) | Encrypted PDFs refused; digitally signed PDFs require explicit confirmation before saving. |
| **FB2 / FB2.ZIP / FBZ / FB2.GZ** | Title, Author(s), Genre/Tags, Series & Index, Language, Publisher, Date, Description, ISBN, Translators | Preview, Replace, Online Cover Browser | Validates actual file signature; preserves body text, custom XML namespaces, unrelated binary assets, and unrelated ZIP entries. Refuses ambiguous multi-FB2 archives and bounded against GZIP bombs. |
| **CBZ / CBT** | Title, Author(s)/Writers, Genre/Tags, Series & Index, Language, Publisher, Date, Description, Contributors (`ComicInfo.xml`) | Read-only preview (first comic page); replacement disabled | Validates actual ZIP/TAR signature; preserves all comic page images byte-for-byte, archive ordering, and unrelated entries; refuses TAR symlinks/hard links/devices/FIFOs. `ComicInfo.xml` created only when saving edits. |

See [docs/FORMAT_ROADMAP.md](docs/FORMAT_ROADMAP.md) for the feasibility analysis of additional formats (FB2, CBZ, CBR, MOBI, AZW3, M4B/MP3).

---

## Installation & Running

### Prebuilt Standalone Packages (Portable Archives)
Download the archive for your platform from the [v1.0.0-beta.2 release](https://github.com/RadSthaal/epub-metamanager/releases/tag/v1.0.0-beta.2), verify its SHA-256 checksum against `SHA256SUMS.txt`, extract, and run:
- **Windows (x64, `.zip`):** Extract and run `EPUB MetaManager.exe`. *(Unsigned beta build: Windows SmartScreen may show "Windows protected your PC" on first launch — click **More info → Run anyway**.)*
- **Linux (x64, `.tar.gz`):** Extract and run `./EPUB MetaManager`. Uses the system C++ runtime (`libstdc++.so.6`) for Pillow's AVIF codec. *(Optional local AppImage build script in `packaging/build_linux.sh`.)*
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
pip-audit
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
- [ROADMAP.md](ROADMAP.md) — Potential future improvements
- [LICENSE](LICENSE) — MIT License (`Copyright (c) 2026 RadSthaal`)
- [PRIVACY.md](PRIVACY.md) — Offline/online data flows, credential security, and local file locations
- [SECURITY.md](SECURITY.md) — Threat model, hardening controls, and vulnerability reporting
- [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) — Dependency license inventory and CycloneDX SBOM reference
- [CONTRIBUTING.md](CONTRIBUTING.md) — Contribution guidelines
- [CHANGELOG.md](CHANGELOG.md) — Version history
