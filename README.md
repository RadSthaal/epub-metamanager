<p align="center">
  <img src="assets/app_icon.png" alt="EPUB MetaManager Logo" width="112" height="112">
</p>

<h1 align="center">EPUB MetaManager</h1>
<h3 align="center">Cross-platform EPUB and PDF metadata editor</h3>

<p align="center">
  <strong>A lightweight, open-source EPUB &amp; PDF metadata editor for Windows, Linux and macOS.</strong>
</p>

<p align="center">
  <strong>Version:</strong> <code>1.0.0-beta.1</code> ·
  <strong>License:</strong> <a href="LICENSE">MIT</a> ·
  <strong>Repository:</strong> <a href="https://github.com/RadSthaal/epub-metamanager">github.com/RadSthaal/epub-metamanager</a><br>
  No Calibre dependency · No database · No telemetry · Safe atomic saves with backups
</p>

---

## Screenshots

| Light Mode | Dark Mode |
|---|---|
| ![Main Window — Light Mode](assets/screenshots/main_light.png) | ![Main Window — Dark Mode](assets/screenshots/main_dark.png) |

| Safe Filename Rename Preview (EPUB & PDF) | Batch Edit Rules |
|---|---|
| ![Rename Preview](assets/screenshots/rename_preview.png) | ![Batch Edit](assets/screenshots/batch_edit.png) |

*(All screenshots above use synthetic placeholder books and synthetic generated covers.)*

---

## Key Features

- **Offline-first & lightweight:** Built on Python 3.11+ and Tkinter/ttk. Opens, edits, cleans, validates, batch-processes, and renames books completely offline with zero mandatory accounts.
- **EPUB 2 & EPUB 3 + PDF support:**
  - **EPUB 2/3:** Full Dublin Core, OPF refinements, Calibre-compatible title sort / series / series index, multiple authors & subjects, cover preview & replacement, and preservation of unknown metadata and untouched archive entries byte-for-byte.
  - **PDF:** Document Info + XMP metadata synchronization via pure-Python `pypdf`, preserving pages, annotations, bookmarks, forms, and unknown XMP namespaces. Encrypted PDFs are refused; digitally signed PDFs trigger an explicit warning and confirmation before saving.
- **File integrity first:**
  - All changes stay in memory until you click **Save** or **Save All**.
  - Atomic temporary-file writes (`os.replace`), automatic non-overwriting backups (`.bak`, `.bak1`, …), external-change detection, and **Tools → Restore Backup…** with pre-restore safety copies.
  - Safe, atomic no-replace file renaming with templates, collision policies, filesystem-aware case sensitivity, and UTF-8 byte-length limits (preserving `.epub` / `.pdf` extensions).
  - Security hardening against ZIP bombs, path traversal, duplicate ZIP entries, ZIP symlinks, XML XXE/entity expansion, and oversized images.
- **Simple File & Folder Loading:** Load single or multiple EPUB/PDF files via **Add Files**, scan folders (optionally recursive) via **Add Folder**, or open files directly from the command line / OS *Open With*, with an integrated status-bar progress indicator.
- **Clickable Genre Selector & Catalog:** Alphabetical or Grouped view, favorites, aliases, parent/subgenre hierarchies, custom genres saved to `genres.json`, and optional online genre suggestions.
- **Tools → Content Cleanup (EPUB):** General-purpose, namespace-aware XHTML/XML cleanup to remove unwanted promotional hyperlinks, standalone URLs, or download-site references for user-specified domains (with saved profiles, non-destructive scan, per-item review/toggle, backup, and atomic validation). Copyright notices, rights statements, DRM, internal anchors, footnotes, and navigation are never modified.
- **Batch Editing & Smart Workflows:** Declarative rule-based batch edits with before/after preview, JSON presets, Smart Batch Workflows, Metadata Audit, Duplicate Detection, and Undo/Redo (zero `eval` or arbitrary scripting).
- **Optional Online Enrichment & Cover Browser:** Works with **Open Library** (no key needed), **Hardcover** (personal API token), and **Google Books** (optional Google Cloud API key). Includes work vs. edition separation, Review Online Changes, and Cover Browser.
- **Configurable Credential Security:** Choose **Session Only** (default), **PIN** (AES-256-GCM + Scrypt), **Password** (AES-256-GCM + Scrypt), or **Plaintext** under *Settings → Providers*.
- **Portable Mode & Themes:** Light, Dark, and System theme detection (Windows, macOS, and Linux Freedesktop/GNOME/KDE/XFCE). Run portably via `--portable` or a `portable.flag` file beside the executable.

---

## Supported Formats

| Format | Editable Fields | Cover Support | Notes |
|---|---|---|---|
| **EPUB 2 / EPUB 3** | All Basic & Advanced fields (Title, Sort, Authors, Tags, Series, ISBN, ASIN, Description, Publisher, Date, Language, Contributors, Translators, Rights, etc.) | Preview, Replace, Online Cover Browser | DRM/encrypted EPUBs are refused. Unmodified archive entries are preserved byte-for-byte. |
| **PDF** | Title, Author(s), Genre/Tags, Description, Date, Language, Publisher, ISBN, Rights (synced between Document Info & XMP) | Disabled (page 1 is document content, not an EPUB cover) | Encrypted PDFs refused; digitally signed PDFs require explicit confirmation before saving. |

See [docs/FORMAT_ROADMAP.md](docs/FORMAT_ROADMAP.md) for the feasibility analysis of future formats (FB2, CBZ, CBR, MOBI, AZW3, M4B/MP3).

---

## Installation & Running

### Prebuilt Standalone Packages (Portable Archives)
Download the portable archive for your platform from the [GitHub Releases](https://github.com/RadSthaal/epub-metamanager/releases) page, verify its SHA-256 checksum against `SHA256SUMS.txt`, extract, and run:
- **Windows (x64, `.zip`):** Extract and run `EPUB MetaManager.exe`. *(Unsigned beta build: Windows SmartScreen may show "Windows protected your PC" on first launch — click **More info → Run anyway**.)*
- **Linux (x64, `.tar.gz`):** Extract and run `./EPUB MetaManager`. *(Optional local AppImage build script in `packaging/build_linux.sh`.)*
- **macOS (Apple Silicon `arm64` / Intel `x64`, `.zip`):** Extract and move `EPUB MetaManager.app` to Applications. *(Unsigned/unnotarized beta build: macOS Gatekeeper may block double-click on first launch — right-click → **Open**, or allow in **System Settings → Privacy & Security**; optional local DMG script in `packaging/build_macos.sh`.)*

### Running from Source (Python 3.11+)

Use the project virtual environment (or `start.bat` on Windows / `start.sh` on Linux and macOS, which automatically prefer `.venv`):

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

No API keys are required for offline editing or **Open Library**. Built-in step-by-step setup guides and *Test Connection* buttons are included under **Settings → Providers** (and **Help → Provider Setup Wizard…**):

- **Open Library:** No account or API key required ([docs](https://openlibrary.org/developers/api)).
- **Hardcover:** Create an account and copy your personal API token from `https://hardcover.app/account/api` ([docs](https://docs.hardcover.app/)).
- **Google Books (optional):** Enable the Books API in Google Cloud Console, create an API key restricted to Books API, and paste it in *Settings → Providers* ([docs](https://developers.google.com/books/docs/v1/using)). Note that Google Books quotas are separate from Google AI / Gemini subscriptions.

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

Running tests & dependency audit:

```bash
pip install -r requirements-dev.txt
pytest -v tests
pip-audit
```

---

## Troubleshooting

- **Need to revert a file:** Open **Tools → Restore Backup…** to validate and atomically restore a `.bak` file (your current version is preserved as `.pre-restore.bak`).
- **Panel layout looks off:** Use **View → Reset Layout** to restore default book-list and column widths.
- **Logs & Diagnostics:** Open **Help → Diagnostics…** to copy a privacy-safe diagnostic summary (credentials and personal book titles are redacted) or open the rotating log folder.

---

## Privacy, Security & Licenses

- [LICENSE](LICENSE) — MIT License (`Copyright (c) 2026 RadSthaal`)
- [PRIVACY.md](PRIVACY.md) — Exact offline/online data flows, credential security, and local file locations
- [SECURITY.md](SECURITY.md) — Threat model, hardening controls, and vulnerability reporting
- [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) — Full dependency license inventory and CycloneDX SBOM reference
- [CONTRIBUTING.md](CONTRIBUTING.md) — Contribution guidelines
- [CHANGELOG.md](CHANGELOG.md) — Version history
