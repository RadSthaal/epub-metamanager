# Third-Party Notices & Dependency License Inventory

This document records the direct, transitive, native, vocabulary/schema-derived, build-time, and QA-only open-source components used or redistributed by **EPUB MetaManager**. Verbatim license texts for the application and included schema/vocabulary notices are distributed in the `LICENSES/` directory alongside this file.

> **Note:** This inventory is a factual technical compliance reference audited against the project's actual environment and packaging configuration; it is not formal legal advice.

---

## 1. Runtime Python & Transitive Dependencies (Redistributed in Standalone Packages)

No GPL, AGPL, or LGPL runtime dependencies are included. `certifi` (`MPL-2.0`) is included strictly as an unmodified fallback CA certificate bundle under file-level copyleft compatibility.

| Component | Exact Version (Tested) | Upstream URL | SPDX Identifier | Copyright / Maintainer | Redistribution / Notice Obligations |
|---|---|---|---|---|---|
| **Python** | 3.13.17 (3.11–3.14 supported) | https://www.python.org/ | `PSF-2.0` | Python Software Foundation | Embedded runtime in standalone builds; retain PSF license notice. |
| **Tcl / Tk (Tkinter)** | 8.6.x | https://www.tcl-lang.org/ | `TCL` (BSD-style) | Regents of the University of California / Tcl Core Team | Cross-platform desktop GUI toolkit; retain Tcl/Tk license notice. |
| **lxml** | 6.2.1 | https://lxml.de/ | `BSD-3-Clause` | Infrae / Stefan Behnel & contributors | Retain copyright & BSD-3-Clause notice. Binary wheels bundle `libxml2` & `libxslt` (`MIT`). |
| **Pillow** | 13.0.0 | https://python-pillow.org/ | `MIT-CMU` | Secret Labs AB / Fredrik Lundh / Jeffrey A. Clark & contributors | Retain MIT-CMU permission notice. Binary wheels bundle permissive native image codecs (`libjpeg-turbo`, `zlib`, `libpng`, `libwebp`, `libtiff`, `libopenjp2`, `liblcms2`, `libavif`). Linux standalone builds exclude build-host `libstdc++.so.6` and use the target system C++ runtime. |
| **cryptography** | 51.0.1 | https://github.com/pyca/cryptography | `Apache-2.0 OR BSD-3-Clause` | Individual contributors (PyCA) | Retain license & OpenSSL (`Apache-2.0`) notices bundled in wheels. |
| **cffi** *(transitive of `cryptography`)* | 2.1.1 | https://github.com/python-cffi/cffi | `MIT-0` | Armin Rigo, Maciej Fijalkowski | Permissive C foreign function interface (no attribution required under MIT-0; recorded for transparency). |
| **pycparser** *(transitive of `cffi`)* | 3.12 | https://github.com/eliben/pycparser | `BSD-3-Clause` | Eli Bendersky | Retain BSD-3-Clause copyright notice. |
| **pypdf** | 7.3.1 | https://github.com/py-pdf/pypdf | `BSD-3-Clause` | Mathieu Fenniak & pypdf contributors | Pure-Python PDF metadata (Document Info + XMP) reading/writing; retain BSD-3-Clause notice. |
| **tinycss2** | 1.5.1 | https://github.com/Kozea/tinycss2 | `BSD-3-Clause` | Simon Sapin & Kozea contributors | Pure-Python CSS tokenizer used by `epub_appearance`; retain `LICENSES/LICENSE-tinycss2.txt`. |
| **webencodings** *(transitive of `tinycss2`)* | 0.6.1 | https://github.com/gsnedders/python-webencodings | `BSD-3-Clause` | Simon Sapin & Geoffrey Snedders | Pure-Python WHATWG encoding labels used by `tinycss2`; retain `LICENSES/LICENSE-webencodings.txt`. |
| **truststore** | 0.10.5 | https://github.com/sethmlarson/truststore | `MIT` | Copyright (c) 2022 Seth Michael Larson | Native OS TLS certificate trust store (`Security.framework` on macOS, CryptoAPI on Windows, OpenSSL system store on Linux). Verbatim copyright and MIT permission notice in `LICENSES/MIT-truststore.txt`. |
| **certifi** | 2026.11.20 | https://github.com/certifi/python-certifi | `MPL-2.0` | certifi contributors / Mozilla CA Root Program | Unmodified fallback Mozilla CA root certificate bundle (`cacert.pem`). Upstream notice and full verbatim MPL-2.0 license text in `LICENSES/MPL-2.0-certifi.txt`. Corresponding unmodified source is available at `https://pypi.org/project/certifi/2026.11.20/` and `https://github.com/certifi/python-certifi`; no modifications are made by EPUB MetaManager, and recipient source rights under MPL-2.0 are preserved. |

## 2. Vendored / Derived Schema & Vocabulary Data (Distributed in Source & Packages)

| Component | Source Revision | Upstream URL | SPDX Identifier | Copyright Holder | Verbatim Notice File |
|---|---|---|---|---|---|
| **FictionBook 2.0 Genre Identifiers** (`documents.py`, `document_audit/genres.py`, `metadata_normalizer/genres.py`) | `gribuser/fb2` commit `4d3740e319039911c30d291abb0c8b26ec99703b` (`FictionBookGenres.xsd`) | https://github.com/gribuser/fb2/blob/4d3740e319039911c30d291abb0c8b26ec99703b/FictionBookGenres.xsd | `BSD-2-Clause` | Copyright (c) 2004, Dmitry Gribov | `LICENSES/BSD-2-Clause-FictionBook.txt` (retained outside MIT grant; full XSD files are QA-only and not bundled) |
| **Anansi ComicInfo v2.0 Field Order & Manga Enumeration** (`document_audit/comics.py`) | `anansi-project/comicinfo` commit `99e1453a163c777b4b5320a68732f6f133ac7918` (`schema/v2.0/ComicInfo.xsd`) | https://github.com/anansi-project/comicinfo/blob/99e1453a163c777b4b5320a68732f6f133ac7918/schema/v2.0/ComicInfo.xsd | `MIT` | Copyright (c) 2021 anansi-project | `LICENSES/MIT-Anansi-ComicInfo.txt` (full XSD is QA-only and not bundled) |

> **License clarification:** The upstream `FictionBookGenres.xsd` notice contains two redistribution conditions (source and binary) without an endorsement clause and is therefore **BSD-2-Clause** (not BSD-3-Clause). Both the project's MIT notice (`LICENSES/MIT-EPUB-MetaManager.txt`) and Dmitry Gribov's verbatim BSD-2-Clause notice (`LICENSES/BSD-2-Clause-FictionBook.txt`) are distributed in source and standalone packages.

## 3. Build, Audit & QA-Only Tools (NOT Redistributed at Runtime, Except PyInstaller Bootloader)

| Component | Version (Tested) | Upstream URL | SPDX / License | Role / Distribution Boundary |
|---|---|---|---|---|
| **PyInstaller** | 6.22.3 | https://pyinstaller.org/ | `GPL-2.0-or-later WITH Bootloader-exception` | Standalone executable bundler. The PyInstaller Bootloader Exception permits distributing standalone applications under MIT without GPL contagion provided the bootloader itself is not modified. |
| **pytest** | 9.2.0 | https://docs.pytest.org/ | `MIT` | Automated test runner (dev only). |
| **pip-audit** | 2.10.1 | https://github.com/pypa/pip-audit | `Apache-2.0` | Vulnerability scanner & CycloneDX SBOM generator (dev only). |
| **pikepdf** (`requirements-qa.txt`) | 10.18.5 | https://github.com/pikepdf/pikepdf | `MPL-2.0` (bundles `libqpdf` `Apache-2.0`) | Optional isolated QA PDF syntax/metadata validator (QA only, never bundled). |
| **reportlab** (`requirements-qa.txt`) | 4.4.10 | https://www.reportlab.com/ | `BSD-3-Clause` | Optional isolated QA synthetic PDF fixture generator (QA only, never bundled). |
| **W3C EPUBCheck** *(external optional CLI)* | 5.4.0 | https://github.com/w3c/epubcheck | `BSD-3-Clause` | External optional user-supplied Java CLI validator; never bundled or downloaded automatically. |
| **libarchive / bsdtar** *(external optional OS library or CLI)* | OS-provided (e.g., Windows `System32\tar.exe`, Linux `libarchive13`, macOS Homebrew `libarchive`) | https://www.libarchive.org/ | `BSD-2-Clause` | Optional isolated subprocess reader for read-only `.cb7` (7z) and `.cbr` (RAR4/RAR5) archives; never bundled or downloaded automatically. Core editing works without it. |

## 4. Included Assets & Synthetic Fixtures

- `icon.png` and derived platform icons (`assets/app_icon.ico`, `assets/app_icon.icns`, `assets/app_icon.png`, `assets/icons/*`): Original artwork supplied by the project owner.
- Screenshots in `assets/screenshots/`: Generated exclusively from synthetic placeholder documents and synthetic generated covers; zero commercial covers or copyrighted book text included.
- Public automated tests (`tests/`): Use synthetic generated fixtures only. External real-world QA corpora remain strictly outside the repository and public distributions.

## 5. Optional External Metadata APIs

Used **only** when explicitly requested or enabled by the user (not bundled):

- **Open Library API** — https://openlibrary.org/developers/api
- **Hardcover API** — https://docs.hardcover.app/
- **Google Books API** — https://developers.google.com/books/docs/v1/using

See `docs/PROVIDER_TERMS.md` for provider attribution, caching, and terms-of-service notes.

## 6. Software Bill of Materials (SBOM)

A CycloneDX 1.5 JSON SBOM generated via `packaging/generate_sbom.py` is maintained at `packaging/sbom.cdx.json` and generated per target platform (`Windows-x64`, `Linux-x64`, `macOS-arm64`, `macOS-x64`) during official release builds. Each SBOM records SPDX license identifiers, PURLs, component role separation (application, embedded modules, bundled vocabularies, direct/transitive runtime Python dependencies, runtime interpreter/GUI toolkit, and excluded build/dev tools), and SHA-256 hashes of actual bundled native libraries when built with `--dist-dir`.

---

## Verbatim FictionBook Genre Identifier Notice (`BSD-2-Clause`)

```text
Genre values derived from https://github.com/gribuser/fb2/blob/4d3740e319039911c30d291abb0c8b26ec99703b/FictionBookGenres.xsd

Copyright (c) 2004, Dmitry Gribov
All rights reserved.

Redistribution and use in source and binary forms, with or without modification,
are permitted provided that the following conditions are met:

    * Redistributions of source code must retain the above copyright notice, this list
    of conditions and the following disclaimer.
    * Redistributions in binary form must reproduce the above copyright notice, this
    list of conditions and the following disclaimer in the documentation and/or other
    materials provided with the distribution.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND ANY
EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED WARRANTIES
OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT
SHALL THE COPYRIGHT OWNER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT,
INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED
TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR
BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN
CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN
ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF
SUCH DAMAGE
```

## Verbatim Anansi Project ComicInfo v2.0 Notice (`MIT`)

```text
MIT License

Copyright (c) 2021 anansi-project

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY AND
FITNESS FOR A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
