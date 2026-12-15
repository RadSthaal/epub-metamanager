# Quality Assurance and Verification

This document records the implementation, testing, and verification status of **EPUB MetaManager** (`v1.0.0-beta.2`).

It distinguishes between automated checks, packaged smoke tests, interactive desktop testing, and independent verification. No test counts, coverage percentages, or platform compatibility claims are estimated or inferred beyond observed results.

---

## Status Definitions

| Status | Meaning |
|---|---|
| **Implemented and tested** | Implemented in the codebase and exercised by automated tests and/or verified manual checks. |
| **Implemented but not fully verified** | Implemented and covered by automated tests or build smoke checks, but native interactive verification on one or more target platforms or external validators remains pending. |
| **Partially implemented** | Core behavior exists, with documented scope or format limits. |
| **Not implemented** | Not present in the current release. |
| **Planned improvement** | Candidate work for a future release (see [ROADMAP.md](ROADMAP.md)). |

---

## Feature and Safety Verification Matrix

| Area | Status | Implementation | Verification & Relevant Test Files |
|---|---|---|---|
| **EPUB round-trip testing** | Implemented and tested | `epub_metadata.py` (`Book`, `save`, `_write_zip`) | Synthetic EPUB 2 and EPUB 3 read/edit/save/reopen round-trip tests in `tests/test_metadata.py`; 8-book real-world round-trip integration in `tests/test_v201_integration_8books.py`. |
| **Testing with eight privately supplied real-world EPUB books** | Implemented and tested | `tests/test_v201_integration_8books.py` | Verified on temporary copies locally (Windows) and during independent Linux verification (Python 3.13 + Xvfb). Skipped automatically in public CI because the commercial books are not redistributed. See anonymized profiles below. |
| **EPUB 2 and EPUB 3 compatibility** | Implemented and tested | `epub_metadata.py` (`Book`, dynamic `META-INF/container.xml` OPF lookup, `dcterms:modified`, OPF 3 `refines`, OPF 2 `<meta>` attributes) | Tested with synthetic EPUB 2/3 fixtures (`tests/test_metadata.py`) and 4 EPUB 2.0 + 4 EPUB 3.0 private books (`tests/test_v201_integration_8books.py`). |
| **Preservation of unchanged archive resources** | Implemented and tested | `epub_metadata.py` (`_write_zip`) | Unmodified archive entries are copied with their uncompressed content preserved byte-for-byte (SHA-256 verified before and after save in `tests/test_metadata.py` and `tests/test_v201_integration_8books.py`), keeping `mimetype` first and uncompressed (`ZIP_STORED`). See technical note below on archive-entry vs. entire-ZIP preservation. |
| **Atomic saving** | Implemented and tested | `epub_metadata.py`, `documents.py`, `credentials.py` (`tempfile` + `os.replace`) | Verified across EPUB saves (`tests/test_metadata.py`), PDF saves (`tests/test_release_prep.py`), settings persistence (`tests/test_v201_safety.py`), credential storage (`tests/test_credentials.py`), and fault-injection tests for interrupted writes, `ENOSPC` disk-full, and permission errors (`tests/test_file_safety_faults.py`). |
| **Automatic backups** | Implemented and tested | `epub_metadata.py`, `documents.py` (`.bak`, `.bak1`, … non-overwriting sequence) | Verified non-overwriting backup creation on EPUB and PDF saves (`tests/test_metadata.py`, `tests/test_release_prep.py`, `tests/test_v201_integration_8books.py`). |
| **Backup restoration** | Implemented and tested | `epub_metadata.py` (`list_backups`, `restore_backup`), `dialogs.py` (**Tools → Restore Backup…**) | Validates backup before restoring, preserves current file as `.pre-restore.bak`, and restores atomically; corrupt-backup refusal and failed-restore recovery tested in `tests/test_release_prep.py` and `tests/test_file_safety_faults.py`. |
| **External file modification detection** | Implemented and tested | `epub_metadata.py`, `documents.py` (tracks file mtime/size at load time and refuses silent overwrite on mismatch) | Verified for both EPUB and PDF in `tests/test_metadata.py` (`test_external_change_skipped`) and `tests/test_file_safety_faults.py`. |
| **EPUB structural validation** | Partially implemented | `epub_metadata.py` (`validate_epub`, optional `run_epubcheck` wrapper), `tools/epubcheck_compat_runner.py` | Built-in structural checks are tested in `tests/test_metadata.py` and `tests/test_release_prep.py`. W3C EPUBCheck (`v5.4.0`) pre/post-edit compatibility auditing via `tools/epubcheck_compat_runner.py` has been verified on synthetic EPUB 2.0/3.0 fixtures and a 303-book private real-world EPUB collection (302/302 valid EPUBs passed with 0 newly introduced EPUBCheck errors or warnings; 1 invalid archive missing `META-INF/container.xml` safely refused). Automated EPUBCheck execution in GitHub Actions CI remains a planned improvement. |
| **Content Cleanup** | Implemented and tested | `content_cleanup.py`, `dialogs.py` (**Tools → Content Cleanup**) | Namespace-aware XHTML/XML domain cleanup tested via unit/integration tests and GUI workflow + error-reporting tests (`tests/test_release_prep.py`), plus manual Windows desktop verification on real EPUB files. Preserves copyright/rights statements, internal anchors, footnotes, and navigation. |
| **Multiple authors** | Implemented and tested | `epub_metadata.py`, `documents.py`, `batch.py`, `gui.py` | Preserves author names containing commas without splitting; handles per-author `file-as` / `author_sort` generation and swap (`tests/test_metadata.py`, `tests/test_batch.py`, `tests/test_v201_integration_8books.py`). |
| **Calibre-compatible metadata** | Implemented and tested | `epub_metadata.py` (`calibre:series`, `calibre:series_index`, `calibre:title_sort`, EPUB 3 `belongs-to-collection` / `group-position`) | Tested in EPUB 2 and EPUB 3 round-trips (`tests/test_metadata.py`) and verified on 5 private books containing Calibre metadata (`tests/test_v201_integration_8books.py`). |
| **Metadata comparison and review** | Implemented and tested | `dialogs.py` (Review Online Changes, field-level merge policy), `providers.py` | Policy engine and smart work/edition matching tested in `tests/test_v2_core.py` and `tests/test_providers_and_renamer.py`; interactive dialog verified on Windows. |
| **Batch editing with preview** | Implemented and tested | `batch.py`, `dialogs.py` (**Batch Edit**, JSON presets, undo snapshot) | Rule evaluation, non-mutating preview, undo, tags de-duplication, JSON presets, and mixed EPUB/PDF reporting tested in `tests/test_batch.py`, `tests/test_release_prep.py`, and `tests/test_v201_integration_8books.py`. |
| **Metadata Audit** | Implemented and tested | `batch.py`, `dialogs.py` (**Tools → Metadata Audit**) | Missing-field audit logic tested in `tests/test_v2_core.py` (`test_audit_duplicates_workflow_copypaste_and_undo`). |
| **Duplicate Detection** | Implemented and tested | `batch.py`, `dialogs.py` (**Tools → Find Duplicates**) | Normalized title/author and ISBN duplicate grouping tested in `tests/test_v2_core.py` (`test_audit_duplicates_workflow_copypaste_and_undo`). |
| **Cover lookup and replacement** | Implemented and tested | `epub_metadata.py` (`set_cover`, EXIF normalization, extension/MIME matching), `providers.py`, `dialogs.py` | Local JPEG/PNG cover replacement, EXIF/MIME consistency, and image size/pixel validation tested in `tests/test_metadata.py`, `tests/test_v201_safety.py`, `tests/test_v2_core.py`, and `tests/test_v201_integration_8books.py`. |
| **PDF metadata and document preservation** | Implemented and tested | `documents.py` (`PdfDocument` via pure-Python `pypdf`) | Document Info + XMP sync, alternative XMP prefixes (`meta:xmpmeta`) and standalone `rdf:RDF`, date clearing, encrypted PDF refusal, signed PDF warning guard, and preservation of pages, bookmarks, links, annotations, forms, embedded attachments, and unknown XMP namespaces tested in `tests/test_release_prep.py`. |
| **RAM-only session caching** | Implemented and tested | `cache.py`, `providers.py` | Thread-safe bounded in-memory HTTP cache respecting RFC 9111 `Cache-Control`, `Age`, `Date`, and `Expires` (conservative no-cache default for Google Books), credential-scoped keys, and safe startup cleanup of legacy disk cache files tested in `tests/test_providers_and_renamer.py` and `tests/test_v2_core.py`. |
| **Cross-platform CI** | Implemented and tested | `.github/workflows/ci.yml` | Automated matrix on `ubuntu-latest` (Python 3.11, 3.13 + `pip-audit`), `windows-latest` (Python 3.11, 3.13), and `macos-latest` (Python 3.13). Run `49305703376` on commit `27ab6a8`: 5/5 jobs passed. |
| **Standalone application packaging** | Implemented but not fully verified | `.github/workflows/release.yml`, `packaging/epub_metadata_editor.spec`, `packaging/package_release.py` | Automated PyInstaller builds and archive packaging succeed for Windows x64, Linux x64, macOS arm64, and macOS x64 with packaged binary `--version` smoke tests. Windows x64 has been interactively tested on Windows 11; Linux and macOS packages await full native interactive desktop verification. |
| **SHA-256 checksum verification** | Implemented and tested | `packaging/package_release.py`, `.github/workflows/release.yml` | Per-artifact `.sha256` sidecars and combined `SHA256SUMS.txt` are generated fail-fast during release builds and verified against uploaded release assets. |

---

## Archive-Entry Preservation vs. Entire-ZIP Preservation

When an EPUB is saved (`epub_metadata.py`, `_write_zip`):

- **Archive-entry content preservation:** Every unmodified entry inside the EPUB (XHTML chapters, CSS, fonts, images, NCX/nav files, and other assets) has its uncompressed bytes copied unchanged into the new archive, preserving `compress_type`, `date_time`, and `external_attr`. `mimetype` is written first as an uncompressed `ZIP_STORED` entry.
- **Outer ZIP container rewrite:** The ZIP archive itself is written to a new temporary file and atomically swapped into place with `os.replace`. Consequently, the outer `.epub` file is **not** byte-for-byte identical to the original archive after an edit: modified entries (such as the OPF file or a replaced cover) and ZIP central-directory offsets change. If a book has no unsaved modifications, `save()` skips rewriting the file altogether.

---

## Test Categories and Automated Suite

The repository contains **11 test modules** totaling **107 tests** locally (**105 executed, 2 skipped** in public CI where the privately supplied commercial EPUB fixtures are absent):

| Test File | Tests | Category | Scope |
|---|---:|---|---|
| `tests/test_batch.py` | 18 | Unit | Author sort swap/generation, text/regex rules, tag deduplication, comma-containing authors, non-mutating preview, undo, JSON presets. |
| `tests/test_credentials.py` | 10 | Unit | Session-only default, plaintext separation, PIN (including leading zeros) & Unicode password validation, AES-256-GCM + Scrypt random salts/nonces, corrupt ciphertext handling, malformed KDF parameter rejection, mode migrations, lock/unlock/reset, secret redaction. |
| `tests/test_file_safety_faults.py` | 10 | Fault Injection / Safety | Interrupted mid-write saves, disk-full (`ENOSPC`) errors, permission failures during backup/save, external file modifications (EPUB & PDF), corrupt backup refusal (EPUB & PDF), failed backup restoration recovery, partial batch-operation save failures with undo preservation, structural backup restoration for EPUBs missing `dc:language`/`unique-identifier`, mismatched cover extension vs. `media-type` normalization, and saving EPUBs with duplicate `<dc:subject>`/`<dc:creator>` entries. |
| `tests/test_genres.py` | 9 | Unit / Integration | Genre catalog initialization & preservation, Unicode/duplicate CRUD, malformed JSON recovery, alias mapping, ISBN validation, mocked Open Library lookups & error handling, HTML stripping, title sort, multiple `dc:subject` elements. |
| `tests/test_metadata.py` | 17 | Unit / Integration | EPUB 2 & 3 round-trips, `dcterms:modified`, optional field add/remove, protected required/primary IDs, `clear_unchecked`, `strip_unknown`, untouched archive-entry hash equality & `mimetype` order, clean no-rewrite, non-overwriting backups, external-change refusal, cover replacement, invalid/DRM rejection, XXE blocking, settings (`test_real_fixture` skipped in public CI). |
| `tests/test_providers_and_renamer.py` | 7 | Unit / Integration | Open Library, Google Books, and Hardcover provider adapters (mocked), fallback/cancellation, filename templates & sanitization, collision handling, RAM-only RFC 9111 session cache, credential isolation, legacy cache cleanup. |
| `tests/test_release_prep.py` | 17 | Unit / Integration / GUI | SemVer/prerelease parsing, Content Cleanup domain matching & preservation, backup discovery & safe restore, ZIP/XML security limits, log redaction, PDF round-trip/XMP/encryption/signature/structure/alternative-prefix/date-clearing preservation, mixed-format batch/rename, DPI sash math, frozen resource paths, BMP/DIB ICO frames, end-to-end GUI integration (multi-format, Content Cleanup workflow & error reporting, dark dialogs, status-bar progress, diagnostics). |
| `tests/test_v201_gui.py` | 3 | GUI Regression | Linux system-theme detection, window geometry clamping, dynamic Treeview `rowheight` across 10–22 pt fonts and 100%–200% scaling, light/dark theme switching, wrapping toolbar, scoped mouse-wheel routing. |
| `tests/test_v201_integration_8books.py` | 1 | Integration | End-to-end workflow across all 8 privately supplied EPUBs on temporary copies (structural validation, edit/save/reopen, SHA-256 check of all non-OPF entries, transparent PNG cover replacement & MIME check, safe rename, batch apply/undo, original file SHA-256 invariance). Skipped in public CI. |
| `tests/test_v201_safety.py` | 6 | Unit / Safety | Atomic no-replace rename refusal (TOCTOU), missing source & case-only rename, broken symlink detection (`lexists`), UTF-8 byte-length filename truncation & reserved names, settings validation/persistence, cover EXIF & format consistency. |
| `tests/test_v2_core.py` | 10 | Unit / Integration | Hardcover metadata/editions, smart title/author matching, metadata policy engine, cover validation/deduplication, RAM cache eviction & legacy DB migration, genre hierarchy & BISAC normalization, auto-rename on save, audit/duplicates/copy-paste/undo, settings export/import & portable mode, release packager allowlist. |

### Distinction Between Verification Levels

1. **Unit tests:** Isolated checks of parsing, serialization, validation, renaming, caching, encryption, and batch logic using synthetic fixtures and mocked HTTP responses.
2. **Integration tests:** Multi-component tests exercising full EPUB and PDF load/edit/save/reopen/rename/backup/restore pipelines, including `tests/test_v201_integration_8books.py`.
3. **GUI regression tests:** Headless/Xvfb and Windows Tkinter tests verifying widget geometry, Treeview font-metric row heights, theme switching, dialogs, Content Cleanup UI flow, and status-bar progress (`tests/test_v201_gui.py`, `tests/test_release_prep.py`).
4. **Packaged binary smoke tests:** Automated execution of packaged PyInstaller binaries in GitHub Actions (`.github/workflows/release.yml`, run `49313800136`) and allowlist/permission/checksum verification on all four targets (Windows x64, Linux x64, macOS arm64, macOS x64).
5. **Interactive desktop testing:** Manual desktop verification on Windows 11 x64 (file/folder loading, metadata editing, Content Cleanup, dark/light themes, taskbar icon, layout, saving, and packaged `.exe` execution).
6. **Independent verification:** Prior to public release, an independent Linux (Python 3.13 + Xvfb) review verified the automated test suite, the 8-book EPUB integration test, Linux Treeview row-height regression, and archive SHA-256 checksums, and surfaced two PDF edge cases (alternative XMP prefixes and explicit PDF date clearing) that were subsequently fixed and covered by regression tests in `tests/test_release_prep.py`.

---

## Anonymized Technical Profiles of the Eight Private EPUB Test Books

During development and independent verification, eight privately supplied commercial EPUB books were tested on temporary copies (original file hashes verified unchanged). To respect copyright and privacy, no titles, authors, ISBNs, filenames, covers, or local paths are published. Their verified technical characteristics are:

| Profile | EPUB Version | Size (MB) | ZIP Entries | OPF Location | Authors | Subjects | Series | ISBN | ASIN | Cover Format | Calibre Metadata | EPUB 3 `refines` | Unknown Meta Elements |
|---|---:|---:|---:|---|---:|---:|---|---|---|---|---|---|---:|
| Book 1 | 3.0 | 3.83 | 97 | `OEBPS/` | 1 | 2 | No | Yes | No | `.jpg` | No | Yes | 29 |
| Book 2 | 3.0 | 4.46 | 62 | `OEBPS/` | 1 | 2 | Yes | Yes | No | `.png` | Yes | Yes | 1 |
| Book 3 | 3.0 | 3.25 | 68 | `OEBPS/` | 1 | 7 | No | Yes | No | `.jpg` | No | Yes | 17 |
| Book 4 | 2.0 | 3.78 | 128 | Root (`.`) | 1 | 1 | No | No | Yes | `.jpeg` | Yes | No | 1 |
| Book 5 | 2.0 | 1.59 | 64 | Root (`.`) | 1 | 1 | Yes | No | Yes | `.jpeg` | Yes | No | 1 |
| Book 6 | 2.0 | 2.89 | 55 | Root (`.`) | 1 | 3 | Yes | No | Yes | `.jpeg` | Yes | No | 1 |
| Book 7 | 3.0 | 1.34 | 114 | `OEBPS/` | 1 | 6 | No | Yes | No | `.jpg` | No | No | 0 |
| Book 8 | 2.0 | 1.47 | 59 | Root (`.`) | 1 | 1 | No | No | No | `.jpeg` | Yes | No | 4 |

---

## Large-Scale Real-World EPUB Compatibility Audit (EPUBCheck v5.4.0)

Separately from the eight-book development set above, a real-world compatibility and integrity audit was run locally against a 303-book private EPUB collection using `tools/epubcheck_compat_runner.py` on disposable temporary copies (all original files were verified unchanged via SHA-256 before and after testing; no private books, titles, filenames, or covers are stored in the repository).

- **Environment:** `EPUBCheck v5.4.0`, `openjdk version "25.0.5.1" 2026-11-17 LTS`, Python `3.13.17` on Windows 11 (`AMD64`), Git commit `7cbfbb658d507d3c858e529bb9b537c70b64f1fa`
- **Final verification runtime:** `1761.19s` (10 parallel workers)
- **Discovered / Tested / Skipped:** **303** discovered, **302** eligible DRM-free EPUB files tested (**178** EPUB 2.0, **124** EPUB 3.0), **1** structurally invalid file excluded (`Missing META-INF/container.xml`, safely refused at load time; **0** DRM-protected files)
- **Editing operations:** **604** total (302 individual title/tag edits + 302 combined multi-author, series/index, publisher, description, and cover-replacement edits)
- **Verified results (final run after fixes):**
  - Overall pass rate: **302/302**
  - Metadata round-trips: **604/604** (**302/302** Pass 1 individual + **302/302** Pass 2 combined)
  - Cover replacements tested and verified: **299/299**
  - Unrelated archive-entry contents and `mimetype` rules preserved: **302/302** (**0** unexpected changes)
  - Backups created and restored byte-for-byte (exact SHA-256 match): **302/302**
  - Newly introduced EPUBCheck errors or warnings: **0**
  - Original file SHA-256 integrity: **303/303** unchanged
- **Pre-existing EPUBCheck diagnostics vs. regressions:**
  - **250** of the 302 original EPUB files contained pre-existing EPUBCheck diagnostics prior to editing (`FATAL=0`, `ERROR=216,595`, `WARNING=30`). The high aggregate error count is heavily skewed by a small subset of non-compliant retail/converted EPUBs: **99.77%** (`216,096`) are `ERROR:RSC-005` (per-element XHTML/OPF markup errors), with a median of **4** errors per affected book, while the top 10 books account for **37.9%** and the top 20 books account for **60.1%** of all pre-existing errors.
  - Regression detection compares each book individually by `(severity, ID)` occurrence count before and after editing, so newly introduced diagnostics cannot be masked by unrelated resolved diagnostics, and timeouts, crashes, or malformed validator output fail the book rather than passing.
- **Confirmed application defects discovered and fixed in `7cbfbb6`:**
  1. `restore_backup()` previously rejected structurally intact `.bak` backups of EPUBs lacking `dc:language` or `unique-identifier`. Fixed via `structural_only=True` validation for backup restoration while retaining strict ZIP, path-safety, encryption, `mimetype`, `container.xml`, and OPF XML integrity checks.
  2. Cover replacement previously wrote JPEG bytes into a `.png` file when the original OPF manifest declared `href="...cover.png"` with `media-type="image/jpeg"`. Fixed by prioritizing filename extension in `_target_cover_format()` and updating the manifest `media-type` on save.
  3. Post-save verification previously raised `Verification failed` when an original EPUB contained duplicate `<dc:subject>` or `<dc:creator>` elements that `Opf.sync()` deduplicated on write. Fixed by comparing edited list fields against deduplicated values while leaving untouched duplicate fields unmodified when only unrelated metadata is edited.

### Reproducing the EPUBCheck Compatibility Runner Locally

Java and W3C EPUBCheck are development/testing tools only and are not runtime dependencies of EPUB MetaManager. To run the compatibility suite locally against your own EPUB directory (read-only, using temporary copies):

```bash
# Self-test on generated synthetic EPUB 2 & EPUB 3 fixtures:
python tools/epubcheck_compat_runner.py --synthetic --epubcheck-jar /path/to/epubcheck.jar

# Audit a local directory of EPUB files recursively (originals are never modified):
python tools/epubcheck_compat_runner.py --input-dir /path/to/epubs --epubcheck-jar /path/to/epubcheck.jar --workers 4 --resume
```

---

## Known Limitations

- **Beta status:** `v1.0.0-beta.2` is a public beta prerelease. While atomic saves and automatic `.bak` backups reduce risk, no software can guarantee zero data loss or full compatibility with every real-world EPUB or PDF variant. Keep independent backups of important libraries.
- **Interactive Linux and macOS verification pending:** Automated unit/GUI tests and packaged binary builds pass on Linux and macOS in GitHub Actions, and independent headless Linux (Xvfb) verification was performed on the source tree, but full interactive desktop verification of the packaged Linux x64 and macOS arm64/x64 binaries on real desktop environments remains pending.
- **Unsigned packages:** Prebuilt binaries for Windows and macOS are currently unsigned and unnotarized, which triggers OS warnings (Windows SmartScreen, macOS Gatekeeper) on first launch.
- **EPUBCheck integration pending:** Built-in structural validation checks core EPUB requirements, and an optional `run_epubcheck()` helper exists for local use if `epubcheck` is installed externally, but automated W3C EPUBCheck validation is not yet integrated into CI or release verification.
- **Format-dependent metadata capabilities:** PDF metadata editing is intentionally narrower than EPUB editing (no series, title/author sort, or cover replacement in PDF; encrypted PDFs are refused; digitally signed PDFs require explicit confirmation because saving invalidates existing digital signatures). DRM-protected or encrypted EPUBs are refused.
