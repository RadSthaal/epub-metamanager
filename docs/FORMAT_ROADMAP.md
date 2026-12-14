# Multi-Format Expansion — Feasibility Report & Roadmap

EPUB MetaManager now uses a capability-driven document adapter architecture (`documents.py`) supporting **EPUB 2/3** and **PDF** side by side. This report evaluates additional ebook and audiobook formats for future releases.

## Summary Matrix

| Format | Container / Metadata Standard | Recommended Library & License | Read/Write Complexity | Cover Support | Main Risks / Licensing Caveats | Recommended Phase |
|---|---|---|---|---|---|---|
| **EPUB 2 / 3** | ZIP + OPF XML (Dublin Core + Calibre meta) | `zipfile` + `lxml` (BSD-3-Clause) | Implemented | Yes (JPEG/PNG) | DRM/encrypted archives refused | **Implemented** |
| **PDF** | PDF Document Info + XMP XML | `pypdf` (BSD-3-Clause, pure Python) | Implemented | No (page 1 is content, not cover metadata) | Encrypted PDFs refused; digitally signed PDFs warned/guarded | **Implemented** |
| **FB2 / FB2.ZIP** | Single UTF-8/CP1251 XML `<description><title-info>` (optionally zipped) | `lxml` + `zipfile` (already bundled — zero new deps!) | **Low** | Yes (`<coverpage>` + base64 `<binary>`) | Legacy Cyrillic encodings (windows-1251) must be preserved on write; strict XSD element ordering inside `<title-info>` | **Phase 1 (Best Next)** |
| **CBZ** | ZIP archive + `ComicInfo.xml` (Anansi/ComicRack standard) | `zipfile` + `lxml` (already bundled — zero new deps!) | **Low–Medium** | Read-only preview (first image); avoid rewriting page order | No universal embedded metadata standard other than `ComicInfo.xml`; adding/updating `ComicInfo.xml` is safe and non-destructive to comic pages | **Phase 1 (Best Next)** |
| **CBR** | RAR archive + `ComicInfo.xml` | `rarfile` (ISC) + external proprietary `unrar` / `rar` binary | **High (Write)** | Read-only (with external tool) | **Licensing & binary blocker:** Creating/modifying RAR archives requires proprietary WinRAR/`rar` CLI; cannot cleanly bundle cross-platform standalone writers. Read-only inspection or explicit CBZ conversion only. | **Defer / Read-Only Only** |
| **DRM-free MOBI** | PalmDOC / MOBI binary header + EXTH records | Custom pure-Python EXTH reader/writer or Calibre-derived logic | **High** | Complex (binary PDB record offsets) | **High corruption risk:** Rebuilding PalmDB record offset tables and EXTH padding bugs can corrupt Kindle files. Legacy format deprecated by Amazon. | **Phase 3 (Read-only first)** |
| **DRM-free AZW3 (KF8)** | PalmDB + KF8 EXTH + internal HTML/OPF | Custom binary container writer | **High** | Complex | Same PalmDB/EXTH binary risks as MOBI; DRM-protected files must be refused cleanly. | **Phase 3 (Read-only first)** |
| **M4B / MP3 (Audiobooks)** | MP4 atoms (`©nam`, `©ART`, `covr`, iTunes atoms) / ID3v2.3 & ID3v2.4 tags | `mutagen` (GPL-2.0-or-later) | **Medium** | Yes (`covr` / `APIC` frames) | **License compatibility warning:** `mutagen` is **GPL-2.0+**, which is incompatible with distributing a permissive MIT-only standalone bundle unless the whole app is GPL-compatible or a permissive tagger (`tinytag` MIT for read-only, or custom MP4/ID3 writer) is used! Also large files (hundreds of MB–GB) require streaming/in-place atom padding to avoid huge temp copies. | **Phase 2 (Resolve license first)** |

---

## Detailed Notes by Format

### Phase 1 — High Value, Zero New Dependencies
1. **FB2 & FB2.ZIP:** Uses `lxml` and `zipfile` already in the application. Standard `<title-info>` maps cleanly to Title, Authors, Genres, Series (`<sequence name="..." number="..."/>`), Language, Annotation (Description), Date, and base64 cover `<binary>`. Careful preservation of original encoding and `<title-info>` element order keeps files valid for FictionBook readers.
2. **CBZ (`ComicInfo.xml`):** Uses `zipfile` and `lxml`. Maps Title, Series, Number (Series index), Writer/Penciller (Authors/Contributors), Summary (Description), Publisher, Year/Month/Day, LanguageISO, and Genre/Tags. Preserves all comic page images byte-for-byte.

### Phase 2 — Careful License & Performance Design
3. **Audiobooks (M4B / MP3):** Very popular alongside ebooks, but requires solving two concrete issues first:
   - **License:** Avoid GPL-2.0 `mutagen` if keeping a permissive MIT license; evaluate permissive alternatives or a clean, well-tested minimal MP4/ID3v2.4 tagger.
   - **File size:** Audiobooks are commonly 200 MB–2 GB; atomic copy-on-save must verify free disk space and run asynchronously with progress + cancellation so the UI never freezes.

### Phase 3 — High Risk / Declining Formats
4. **CBR:** Recommend **not** implementing RAR write support due to proprietary `rar` licensing. If ever added, support read-only viewing only (or user-approved non-destructive conversion to CBZ).
5. **DRM-free MOBI / AZW3:** Binary PalmDB + EXTH header rewriting is error-prone and MOBI is deprecated in favor of EPUB. If pursued, implement **read-only metadata inspection first** before any write path, with strict refusal of DRM-encrypted records.
