# Multi-Format Support & Future Format Assessment

**EPUB MetaManager** uses a capability-driven document adapter architecture (`documents.py`) that separates metadata serialization from archive/compression container handling.

## Currently Supported Formats (`integration/v1.0` — `1.0.0-dev.2`)

| Format | Container & Metadata Standard | Library & License | Cover Support | Notes & Safety Guarantees |
|---|---|---|---|---|
| **EPUB 2 / 3** | ZIP + OPF XML (Dublin Core + OPF3 refinements + Calibre meta) | `zipfile` + `lxml` (BSD-3-Clause) | Preview, Replace, Online Cover Browser | DRM/encrypted archives refused; unmodified entries preserved byte-for-byte; `mimetype` stored first uncompressed. |
| **PDF** | PDF Document Info + XMP XML | `pypdf` (BSD-3-Clause, pure Python) | Disabled (page 1 is document content) | Encrypted PDFs refused; digitally signed PDFs require explicit confirmation; preserves pages, bookmarks, links, annotations, forms, attachments, and unknown XMP namespaces. |
| **FB2 / FB2.ZIP / FBZ / FB2.GZ / FB2.BZ2 / FB2.XZ** | FictionBook 2.0 XML (`<description><title-info>`, `<publish-info>`), optionally in ZIP, GZIP, BZIP2, or XZ | `lxml` + stdlib `zipfile` / `gzip` / `bz2` / `lzma` (zero new deps) | Preview, Replace, Online Cover Browser (`<coverpage>` + base64 `<binary>`) | Validates actual file signature; preserves body text, custom XML namespaces, unrelated binaries, and unrelated ZIP entries; refuses ambiguous multi-FB2 archives; blocks XXE and enforces bounded decompression via `archive_service.policy`. |
| **CBZ / CBT** | ZIP (`.cbz`) or TAR (`.cbt`, uncompressed or gzip/bzip2/xz) + `ComicInfo.xml` | `archive_service` + `lxml` + stdlib `zipfile` / `tarfile` | Read-only preview (first comic page); replacement disabled | Validates actual ZIP/TAR signatures; preserves all comic page images byte-for-byte, archive ordering, and unrelated entries; creates `ComicInfo.xml` only on explicit save; refuses symlinks, hard links, devices/FIFOs, sparse entries, path traversal, and NFC/case collisions. Losslessly convertible between CBZ and CBT. |
| **CB7 / CBR *(read-only)*** | 7-Zip (`.cb7`) or RAR4/RAR5 (`.cbr`) + `ComicInfo.xml` | Optional isolated OS `libarchive` / `bsdtar` (`BSD-2-Clause`, never bundled) | Read-only preview (first comic page); replacement disabled | Read-only metadata/page/cover access and native validation when optional backend is available; refuses encrypted and multi-volume RAR archives; losslessly convertible to editable CBZ or CBT. RAR creation and direct CB7 writing are not supported. |

---

## Historical Format Evaluations & Future Directions

The assessments below document prior dependency, licensing, security, and write-reliability evaluations. In `1.0.0-dev.2` (`integration/v1.0`), `FB2.BZ2` and `FB2.XZ` read/write support and read-only `CB7`/`CBR` support (with lossless conversion to `CBZ`/`CBT`) are implemented; direct `CB7`/`CBR` writing, `MOBI`/`AZW3`, `CBA`, and audiobook formats remain unimplemented.

### 1. CB7 (7-Zip Comic Book Archive) — via `py7zr`
- **Metadata standard:** `ComicInfo.xml` (can reuse `_ComicBookBase` and `_parse_comicinfo_xml` / `_build_comicinfo_xml`).
- **Dependency & licensing:** `py7zr` is licensed under **LGPL-2.1-or-later** and pulls in native/compiled helper codecs (`pybcj`, `pyppmd`, `pyzstd`, `inflate64`, `brotli`/`pycryptodomex`). While LGPL is compatible with an MIT application if distributed according to LGPL terms, bundling compiled extensions inside PyInstaller standalone archives increases build complexity, binary size, and LGPL relinking/notice obligations.
- **Security & resource limits:** Solid 7z archives require decompressing entire solid blocks to read or update a single entry (`ComicInfo.xml`), creating high RAM/CPU/decompression-bomb risks unless strict per-entry and total-uncompressed limits are enforced during extraction.
- **Write-support limitations:** `py7zr` does not support in-place entry updates; adding or editing `ComicInfo.xml` requires full archive extraction and re-compression, which is slower and risks changing compression settings on large comic archives.
- **Assessment:** Feasible as a future optional format if solid-archive limits and LGPL bundling notices are reviewed and approved.

### 2. CBR (RAR Comic Book Archive) — via `rarfile` + external tool
- **Metadata standard:** `ComicInfo.xml`.
- **Dependency & licensing:** Python's `rarfile` (ISC license) is a wrapper only; it requires an external binary (`unrar`, `unar`, `bsdtar`, or `7z`) on the user's system. RAR creation/modification (`rar`) is **proprietary commercial software** and cannot be bundled in an open-source MIT standalone release.
- **Security & write-support limitations:**
  - **No open-source write support:** Editing `ComicInfo.xml` directly inside `.cbr` is not feasible with free/open-source libraries.
  - **External binary risks:** Invoking external extraction binaries introduces platform-dependent PATH discovery, subprocess argument hardening, and archive-extraction vulnerability exposure (path traversal, symlink handling, resource exhaustion).
- **Assessment:** Do **not** implement native `.cbr` write support. If pursued in a future release, limit `.cbr` to read-only inspection or opt-in lossless conversion to `.cbz` (see below).

### 3. Lossless CBR-to-CBZ Conversion (Without Re-encoding Pages)
- **Design:** Extract comic page images and any existing `ComicInfo.xml` from a `.cbr` using a user-configured or verified external tool (`unar` / `bsdtar` / `unrar`) into a bounded temporary staging directory (with strict symlink, traversal, entry-count, and size checks), then pack the exact untouched page bytes into a new `.cbz` archive (`ZIP_STORED` or `ZIP_DEFLATED`, never re-encoding JPEG/PNG/WebP images).
- **Safety rules:** Never delete or overwrite the original `.cbr` file; create the new `.cbz` alongside it atomically without replacing existing files; clearly document that an external RAR extraction utility is required.
- **Assessment:** Practical, safe future utility that avoids proprietary RAR writing while allowing users to manage comic metadata in standard `.cbz`.

### 4. FB2.BZ2 and FB2.XZ (Bzip2 / LZMA-Compressed FictionBook)
- **Metadata standard:** Identical FictionBook 2.0 XML (`Fb2Book`).
- **Dependency & licensing:** Zero new dependencies — Python's standard library provides `bz2` and `lzma`.
- **Security & write-support limitations:** Both formats can have extremely high compression ratios, so bounded streaming decompression (matching `_read_gzip_bounded()` with `MAX_FB2_BYTES`) is mandatory to defend against decompression bombs. Because `Fb2Book` now separates metadata from container I/O (`_fb2_container_read` / `_fb2_container_write`), adding `bzip2` and `xz` containers in a future release would be small and self-contained.
- **Assessment:** Low-risk future extension if user demand warrants it.

### 5. Formats Explicitly Out of Scope or Deferred
- **CBA (ACE Comic Book Archive):** Explicitly **not planned**. The ACE archive format is obsolete, lacks maintained cross-platform open-source libraries, and historical `unace` parsers have a poor security track record.
- **DRM-free MOBI / AZW3 (KF8):** High corruption risk when rewriting PalmDB record tables and EXTH headers; deprecated legacy formats. Deferred (read-only inspection would be required before considering any write path).
- **M4B / MP3 (Audiobooks):** Common tagger `mutagen` is GPL-2.0-or-later (incompatible with an MIT-only standalone bundle without relicensing or choosing a permissive library), and large multi-hundred-MB files require specialized streaming/in-place atom handling. Deferred.
