# Third-Party Notices & Dependency License Inventory

This document lists the direct, transitive, native, and build-time open-source components used or redistributed by **EPUB MetaManager**.

> **Note:** This inventory is a technical compliance reference generated from the project's environment and packaging configuration; it is not formal legal advice.

## Runtime Python & Native Dependencies (Redistributed in Standalone Packages)

| Component | Version (Tested) | License | Role / Notes |
|---|---|---|---|
| **Python** | 3.13.x (3.11+ supported) | Python Software Foundation License v2 (PSF-2.0) | Embedded runtime in standalone builds |
| **Tcl / Tk (Tkinter)** | 8.6.x | Tcl/Tk License (BSD-style) | Cross-platform desktop GUI toolkit |
| **lxml** | 6.2.1 | BSD-3-Clause | XML/XHTML/OPF parsing and serialization (bundles `libxml2` & `libxslt` under MIT License) |
| **Pillow** | 13.0.0 | MIT-CMU (Historical Permission Notice and Disclaimer) | Cover image validation, thumbnail rendering, and format conversion (bundles native image codecs such as libjpeg-turbo, zlib, libpng, libwebp under permissive BSD/zlib/IJG licenses) |
| **cryptography** | 51.0.1 | Dual-licensed: Apache-2.0 OR BSD-3-Clause | AES-256-GCM encryption and Scrypt key derivation (bundles OpenSSL under Apache-2.0; transitive `cffi` MIT, `pycparser` BSD-3-Clause) |
| **pypdf** | 7.3.1 | BSD-3-Clause | Pure-Python PDF metadata (Document Info + XMP) reading and writing |

## Build, Audit & Test Tools (Not Redistributed at Runtime, Except PyInstaller Bootloader)

| Component | Role | License |
|---|---|---|
| **PyInstaller** | Standalone executable bundler | GPL-2.0 **with PyInstaller Bootloader Exception** (permits distributing standalone applications under any license without GPL contagion, provided the bootloader itself is not modified) |
| **pytest** | Automated test suite (dev only) | MIT License |
| **pip-audit** | Dependency vulnerability scanner & CycloneDX SBOM generator (dev only) | Apache-2.0 |

## Included Assets

- `icon.png` and derived icons (`assets/app_icon.ico`, `assets/app_icon.icns`, `assets/app_icon.png`, `assets/icons/*`): Original artwork supplied by the project owner.
- Demo screenshots in `assets/screenshots/`: Generated exclusively from synthetic placeholder books created during testing; no commercial covers or copyrighted book text included.

## Optional External Metadata APIs

Used **only** when explicitly requested or enabled by the user (not bundled):

- **Open Library API** — https://openlibrary.org/developers/api
- **Hardcover API** — https://docs.hardcover.app/
- **Google Books API** — https://developers.google.com/books/docs/v1/using

See `docs/PROVIDER_TERMS.md` for provider attribution, caching, and terms-of-service notes.

## Software Bill of Materials (SBOM)

A CycloneDX JSON SBOM generated via `pip-audit` is maintained at `packaging/sbom.cdx.json` and included in release archives.
