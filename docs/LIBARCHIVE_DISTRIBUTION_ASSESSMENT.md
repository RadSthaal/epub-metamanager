# Optional `libarchive` Runtime Distribution Assessment

**Status:** Assessment complete (Stage A, `v1.0.0-dev.2`). **No native `libarchive` binary is bundled yet.**  
Owner approval is required before bundling any new native runtime dependency into official release archives.

## 1. Current Baseline

EPUB MetaManager's shared archive layer (`archive_service/`) uses Python standard-library readers (`zipfile`, `tarfile`, `gzip`, `bz2`, `lzma`) for `EPUB`, `CBZ`, `CBT`, and compressed FictionBook formats, and treats `libarchive` as an **optional, isolated-child-process backend** (`archive_service/_la_worker.py`) for read-only `CB7` (7-Zip) and `CBR` (RAR4/RAR5) archives.

| Platform | Official CI Backend Observed | Typical End-User Availability | Current Limitations |
|---|---|---|---|
| **Windows x64** | `libarchive.ctypes` (`C:\Strawberry\c\bin\libarchive-13.dll`, `libarchive 3.7.4` on GitHub runner) | Often absent unless Strawberry Perl / MSYS2 / libarchive is installed; falls back to `System32\tar.exe` (`bsdtar`) | Windows `System32\tar.exe` fails on non-CP1252 Unicode filenames inside solid `.7z` archives; `bsdtar` cannot stream isolated ctypes decoding. |
| **Linux x64** | `libarchive.ctypes` (`libarchive.so.13`: `3.6.0` on Ubuntu 22.04, `3.8.5` on Ubuntu 24.04) | Commonly available via distro package manager (`sudo apt install libarchive13`) | Absent on minimal installs/WSL images without `libarchive13`. |
| **macOS ARM64** | `libarchive.ctypes` (`libarchive.dylib`, `libarchive 3.7.4` on CI runner) | Often available via system/Homebrew (`brew install libarchive`) | Homebrew prefix varies (`/opt/homebrew` vs `/usr/local`); bundled runtime not required when Homebrew is installed. |
| **macOS Intel x64** | `libarchive.ctypes` (`libarchive.dylib`) | Often available via system/Homebrew | Same Homebrew prefix variation as ARM64. |

## 2. Provenance, Capabilities, and Transitive Dependency Risks

Third-party prebuilt binaries (e.g., MSYS2, Strawberry Perl, Conda-Forge, Homebrew bottles) frequently compile `libarchive` against additional native libraries with differing license and ABI profiles:

| Component | Typical License | Risk / Assessment |
|---|---|---|
| `libarchive` core | BSD-2-Clause | Permissive; compatible with MIT distribution with verbatim copyright notice. Includes clean-room read-only `RAR4`/`RAR5`, `7z`, `TAR`, and `ZIP` decoders (no proprietary UnRAR license required). |
| `zlib` | Zlib | Permissive; required for Deflate/GZIP inside 7z/ZIP/TAR. |
| `liblzma` (`xz`) | 0BSD / Public Domain | Permissive; required for LZMA/LZMA2 inside `.7z`/`.cb7` (including solid 7z). |
| `libbzip2` (`bz2`) | BSD-like | Permissive; small size, commonly enabled. |
| `libiconv` / `libxml2` / `liblz4` / `zstd` | **LGPL-2.1+** / MIT / BSD | **Care required:** GNU `libiconv` is LGPL (dynamic linking only with compliance obligations). Prefer native OS Unicode (`wchar_t` on Windows, UTF-8 on POSIX) and exclude unnecessary formats (`xml2`, `acl`, `xattr`, `crypto` engines) in any bundled build. |
| `lzo2` / `nettle` / `gmp` | **GPL-2.0+ / GPL-3.0+ / LGPL** | **Must exclude** from any bundled distribution to preserve EPUB MetaManager's MIT / zero-GPL/AGPL/LGPL runtime policy. |

## 3. Operational, Security, and Size Considerations

- **Security maintenance:** Bundling a native C library shifts CVE tracking and rapid rebuild responsibility onto EPUB MetaManager releases (parsers of untrusted `.7z` and `.rar` archives are high-value attack surfaces). Any bundled build must use a pinned upstream release tarball verified by SHA-256, built reproducibly in CI, tracked via CycloneDX SBOM entries, and updated promptly on security advisories.
- **Process isolation:** `archive_service/_la_worker.py` already executes `libarchive` in an isolated child process over stdin with bounded streaming output caps and watchdog deadlines. Keeping that boundary minimizes blast radius even if a native parser bug occurs.
- **Package size:** A stripped, permissive-only minimal build (`libarchive` + `zlib` + `liblzma` + optional `bzip2`, read-only 7z/RAR4/RAR5/TAR/ZIP formats) adds roughly **1.5–4 MB compressed** per platform archive (modest relative to the ~32 MB Windows package).
- **Ubuntu 22.04 `GLIBC 2.35` compatibility:** Any bundled Linux `libarchive.so.13` must be compiled on Ubuntu 22.04 (`GLIBC <= 2.35`) and verified by the existing ELF ABI check. In practice, Linux users typically have distro-maintained `libarchive13` which receives OS security updates automatically.
- **macOS signing & notarization:** Bundling `libarchive.dylib` adds another Mach-O binary requiring code signing, `@rpath`/install-name fixups, and notarization on both `arm64` and `x64`.

## 4. Recommendation

1. **Do NOT bundle third-party prebuilt `libarchive` binaries** (Strawberry Perl / MSYS2 / Homebrew bottles) due to transitive LGPL/GPL dependency risk and opaque build provenance.
2. **Keep `libarchive` optional** and preserve graceful absence behavior on all platforms (existing CI check with `EPUB_MM_DISABLE_LIBARCHIVE=1`).
3. **Recommended future option (requires owner approval):** If Windows end-user `CB7`/`CBR` support without external installs is prioritized for `v1.0.0`, consider compiling a **minimal, permissive-only source build for Windows x64 first** (`libarchive` + `zlib` + `liblzma` + `bzip2`, built cleanly in GitHub Actions with CMake/MSVC, zero GPL/LGPL libraries, SBOM + verbatim notices included), because Windows has the sharpest fallback gap (`System32\tar.exe` non-CP1252 solid-7z issue). On Linux, prefer distro `libarchive13` unless a reproducible Ubuntu 22.04 permissive build is explicitly requested; on macOS, prefer system/Homebrew `libarchive` until notarization is in place.
