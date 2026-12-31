# Release Security Verification

This document records build provenance, SHA-256 checksums, dependency audit status, VirusTotal scan results, and detection investigation findings for **EPUB MetaManager** standalone distribution packages.

> **Important:** VirusTotal results are time-dependent snapshots of third-party antivirus engines. Zero detections does not guarantee absolute security, and antivirus engine signatures and heuristic verdicts change over time.

---

## `v1.0.0-rc.2` (Published Public Release Candidate — `2026-12-31`)

### 1. Build Provenance, Attestations & Static Analysis

- **Release:** [`v1.0.0-rc.2`](https://github.com/RadSthaal/epub-metamanager/releases/tag/v1.0.0-rc.2) (`isPrerelease: true`, published `2026-12-31T08:24:55Z`)
- **Source commit:** `875f5198101ca04260ae8b735c9e9be1e4622f6e` (annotated tag `v1.0.0-rc.2`, object `5cd79999dd4e5ea326d90a977bbd815c69f5e9fe`)
- **Official build workflow:** [GitHub Actions Release Build #52848489458](https://github.com/RadSthaal/epub-metamanager/actions/runs/52848489458) (built natively on `windows-latest`, `ubuntu-22.04`, `macos-15`, and `macos-15-intel`)
- **Packaging tool:** PyInstaller `6.22.3` (`--onedir` mode, official upstream bootloaders) with Python `3.13` and pinned constraints (`requirements-constraints.txt`)
- **GitHub Artifact Attestations:** Signed SLSA build provenance attestations cryptographically verified for all four distribution archives and `SHA256SUMS.txt` (`gh attestation verify <file> --repo RadSthaal/epub-metamanager`, invocation `runs/52848489458/attempts/2`)
- **Platform-specific SBOMs (CycloneDX 1.5):** `sbom-Windows-x64.cdx.json`, `sbom-Linux-x64.cdx.json` (also published as `sbom.cdx.json`), `sbom-macOS-arm64.cdx.json`, `sbom-macOS-x64.cdx.json` (integrity-bound through the attested `SHA256SUMS.txt`)
- **Static analysis (CodeQL):** [Run #52845309672](https://github.com/RadSthaal/epub-metamanager/actions/runs/52845309672) — `0` open alerts across Python and GitHub Actions
- **Known upstream dependency advisory:** Pillow `13.0.0` `CVE-2026-137940` (`GHSA-rr9w-vmjp-9cg9`, medium severity, integer divide/modulo in `PIL.ImageMath`; re-verified `2026-12-31`: `13.0.0` remains the latest PyPI release with no patched version available). Static dependency inspection and runtime testing found no use of the affected `PIL.ImageMath` functionality in tested application workflows, including image optimization. See [SECURITY.md](SECURITY.md) for details.

### 2. VirusTotal Verification Results (All Eight Official `v1.0.0-rc.2` Artifacts)

Verified automatically via [`.github/workflows/virustotal-release-verify.yml`](.github/workflows/virustotal-release-verify.yml) ([GitHub Actions run #52850528883](https://github.com/RadSthaal/epub-metamanager/actions/runs/52850528883), `2026-12-30 22:34:32 UTC`, `82` API requests):

- **Summary:** **8/8** completed (**5** zero detections, **3** flagged — unresolved), **0** pending, **0** unavailable.

| # | Artifact | Platform / Arch | Size (bytes) | SHA-256 | Detections | Classification | Analysis Date (UTC) | VirusTotal Report |
|---|---|---|---:|---|---|---|---|---|
| 1 | `EPUB-MetaManager-1.0.0-rc.2-Windows-x64.zip` | Windows x64 (archive) | 33,587,094 | `16885e4cc872878fe524956565eefa3b34a4d630bd42030cbb7b5d99c5c519fb` | **0/66** | Zero detections reported | `2026-12-30 22:13:29` | [Report](https://www.virustotal.com/gui/file/16885e4cc872878fe524956565eefa3b34a4d630bd42030cbb7b5d99c5c519fb/detection) |
| 2 | `EPUB MetaManager.exe` | Windows x64 (executable) | 8,588,802 | `2e6288622847f663eadbb70559604750913be70bf7fc575af9a07c2203881f2d` | **2/62** (`APEX: Malicious`; `Microsoft: Trojan:Win32/Wacatac.B!ml`) | Suspected false positive (unresolved) | `2026-12-30 22:15:52` | [Report](https://www.virustotal.com/gui/file/2e6288622847f663eadbb70559604750913be70bf7fc575af9a07c2203881f2d/detection) |
| 3 | `EPUB-MetaManager-1.0.0-rc.2-Linux-x64.tar.gz` | Linux x64 (archive) | 65,765,935 | `f852d96aad66c28bcfac9936934be38b38e6ac224b2381726e669ffa6d7d414c` | **0/62** | Zero detections reported | `2026-12-30 22:20:10` | [Report](https://www.virustotal.com/gui/file/f852d96aad66c28bcfac9936934be38b38e6ac224b2381726e669ffa6d7d414c/detection) |
| 4 | `EPUB MetaManager` | Linux x64 (executable) | 8,012,304 | `4fc5c321f05213503a8386b63b5e4f02d2a1e8ba301e7a73cf701c6ad2decdcd` | **1/65** (`Microsoft: Trojan:Script/Wacatac.C!ml`) | Suspected false positive (unresolved) | `2026-12-30 22:22:33` | [Report](https://www.virustotal.com/gui/file/4fc5c321f05213503a8386b63b5e4f02d2a1e8ba301e7a73cf701c6ad2decdcd/detection) |
| 5 | `EPUB-MetaManager-1.0.0-rc.2-macOS-arm64.zip` | macOS arm64 (archive) | 31,538,945 | `ae1928abd887ecbfa68eaaa38180f76edbbb2173583466cc2431dd37fae1ae43` | **0/64** | Zero detections reported | `2026-12-30 22:24:14` | [Report](https://www.virustotal.com/gui/file/ae1928abd887ecbfa68eaaa38180f76edbbb2173583466cc2431dd37fae1ae43/detection) |
| 6 | `EPUB MetaManager` | macOS arm64 (executable) | 8,145,456 | `de2b063bde96242405a3bbd01f5a61316a5b4992a8cdf79d7760d4d98a40dacf` | **0/63** | Zero detections reported | `2026-12-30 22:26:49` | [Report](https://www.virustotal.com/gui/file/de2b063bde96242405a3bbd01f5a61316a5b4992a8cdf79d7760d4d98a40dacf/detection) |
| 7 | `EPUB-MetaManager-1.0.0-rc.2-macOS-x64.zip` | macOS x64 (archive) | 30,632,032 | `402312f72dc5256352937af3974efc9e3c1d4cfe5e2b3d1347981a11a0c5f8eb` | **0/67** | Zero detections reported | `2026-12-30 22:28:46` | [Report](https://www.virustotal.com/gui/file/402312f72dc5256352937af3974efc9e3c1d4cfe5e2b3d1347981a11a0c5f8eb/detection) |
| 8 | `EPUB MetaManager` | macOS x64 (executable) | 8,104,176 | `913f3452aae934d14eebb255f10f34b780c355f7b1606b318f8cbe4bfa30a1d0` | **1/60** (`Microsoft: Trojan:Script/Wacatac.C!ml`) | Suspected false positive (unresolved) | `2026-12-30 22:30:48` | [Report](https://www.virustotal.com/gui/file/913f3452aae934d14eebb255f10f34b780c355f7b1606b318f8cbe4bfa30a1d0/detection) |

- **Flagged executables (`3/8` — unresolved, not vendor-confirmed):**
  - Windows x64 `EPUB MetaManager.exe` (`2/62`): `APEX: Malicious` and `Microsoft: Trojan:Win32/Wacatac.B!ml`. Behavioral summary verdicts: none recorded (`0` IP traffic, `0` DNS lookups, `0` HTTP conversations, `0` files written/dropped, `0` registry keys set; `1` process created, `11` registry keys opened).
  - Linux x64 `EPUB MetaManager` (`1/65`): `Microsoft: Trojan:Script/Wacatac.C!ml`. Behavioral summary: none recorded.
  - macOS x64 `EPUB MetaManager` (`1/60`): `Microsoft: Trojan:Script/Wacatac.C!ml`. Behavioral summary: none recorded.
- **Local Microsoft Defender scan (`2026-12-31`, Windows x64):** Scanned via `C:\Program Files\Windows Defender\MpCmdRun.exe` (`EngineVersion 1.1.26110.12`, `AVSignatureVersion 1.469.44.0`, `-Scan -ScanType 3 -DisableRemediation`, no exclusions modified):
  - `EPUB-MetaManager-1.0.0-rc.2-Windows-x64.zip` (`16885e4cc872878fe524956565eefa3b34a4d630bd42030cbb7b5d99c5c519fb`): **0 threats reported** (`exit 0`).
  - Extracted `EPUB MetaManager.exe` (`2e6288622847f663eadbb70559604750913be70bf7fc575af9a07c2203881f2d`): **0 threats reported** (`exit 0`).
  - Complete extracted Windows distribution directory (`EPUB-MetaManager-1.0.0-rc.2-Windows-x64`, including `_internal\`): **0 threats reported** (`exit 0`).
  - *Qualification:* A clean local Defender scan does not override or resolve the VirusTotal cloud/ML detections (`APEX` and Microsoft `Wacatac.*!ml`), which remain unresolved suspected false positives pending manual/vendor review.
- **Comparison with `v1.0.0-rc.1`:** All four distribution archives and the macOS arm64 executable remained at zero detections. Windows x64 executable remained at 2 heuristic verdicts (`APEX: Malicious`; `Microsoft: Trojan:Win32/Wacatac.B!ml` vs. `Program:Win32/Wacapew.C!ml` in RC1); Linux x64 and macOS x64 executables each moved from `0` detections in RC1 to `1` Microsoft ML detection (`Trojan:Script/Wacatac.C!ml`), matching the same pattern previously observed in `v1.0.0-beta.2`.
- **Archive & sandbox limitations:** Multi-file release archives (29–63 MB) exceed VirusTotal's automatic unpacking threshold (~3 MB), so archive scans do not replace scanning the extracted executable. Standalone PyInstaller `--onedir` executables cannot load sibling `_internal/` runtime files in isolated sandboxes, limiting dynamic sandbox coverage.

---

## Historical Record: `v1.0.0-rc.1` (`2026-12-26`)

### 1. Build Provenance, Attestations & Static Analysis

- **Release:** [`v1.0.0-rc.1`](https://github.com/RadSthaal/epub-metamanager/releases/tag/v1.0.0-rc.1) (`isPrerelease: true`, published `2026-12-26T20:18:08Z`)
- **Source commit:** `894da4ee07a5e2929d25bb25d0799205dcdb62fc`
- **Official build workflow:** [GitHub Actions Release Build #51807926492](https://github.com/RadSthaal/epub-metamanager/actions/runs/51807926492) (built natively on `windows-latest`, `ubuntu-22.04`, `macos-15`, and `macos-15-intel`)
- **Packaging tool:** PyInstaller `6.22.3` (`--onedir` mode, official upstream bootloaders) with Python `3.13` and pinned constraints (`requirements-constraints.txt`)
- **GitHub Artifact Attestations:** Signed SLSA build provenance attestations cover all four distribution archives and `SHA256SUMS.txt` (`gh attestation verify <file> --repo RadSthaal/epub-metamanager`)
- **Platform-specific SBOMs (CycloneDX 1.5):** `sbom-Windows-x64.cdx.json`, `sbom-Linux-x64.cdx.json` (also published as `sbom.cdx.json`), `sbom-macOS-arm64.cdx.json`, `sbom-macOS-x64.cdx.json`
- **Static analysis (CodeQL):** `0` open alerts across Python and GitHub Actions
- **Known upstream dependency advisory:** Pillow `13.0.0` `CVE-2026-137940` (`GHSA-rr9w-vmjp-9cg9`, medium severity, integer divide/modulo in `PIL.ImageMath`; no patched PyPI release yet, upstream fix targeted for Pillow `13.1.0`). Static dependency inspection and runtime testing found no use of the affected `PIL.ImageMath` functionality in the tested application workflows, including image optimization. See [SECURITY.md](SECURITY.md) for details.

### 2. VirusTotal Verification Results (All Eight Official Artifacts)

Verified automatically via [`.github/workflows/virustotal-release-verify.yml`](.github/workflows/virustotal-release-verify.yml) ([GitHub Actions run #51990368603](https://github.com/RadSthaal/epub-metamanager/actions/runs/51990368603), `2026-12-26 18:35:05 UTC`, `9` API requests, `0` re-uploads):

- **Summary:** **8/8** completed (**7** zero detections, **1** flagged — unresolved), **0** pending, **0** unavailable.

| # | Artifact | Platform / Arch | Size (bytes) | SHA-256 | Detections | Classification | Analysis Date (UTC) | VirusTotal Report |
|---|---|---|---:|---|---|---|---|---|
| 1 | `EPUB-MetaManager-1.0.0-rc.1-Windows-x64.zip` | Windows x64 (archive) | 31,389,597 | `f9d045a05b28f78a69b46b02596fccce5a84b11778192da1b94c38abe6f03f1f` | **0/65** | Zero detections reported | `2026-12-26 11:03:27` | [Report](https://www.virustotal.com/gui/file/f9d045a05b28f78a69b46b02596fccce5a84b11778192da1b94c38abe6f03f1f/detection) |
| 2 | `EPUB MetaManager.exe` | Windows x64 (executable) | 6,679,426 | `b12d834154176c2e25cad99b6c2af700ccd3bf9a264d17972af126a1ffabec24` | **2/67** (`APEX: Malicious`; `Microsoft: Program:Win32/Wacapew.C!ml`) | Suspected false positive (unresolved) | `2026-12-26 12:03:32` | [Report](https://www.virustotal.com/gui/file/b12d834154176c2e25cad99b6c2af700ccd3bf9a264d17972af126a1ffabec24/detection) |
| 3 | `EPUB-MetaManager-1.0.0-rc.1-Linux-x64.tar.gz` | Linux x64 (archive) | 63,183,742 | `14e9e54139679888ee41b260603dd9b5f1e9b1ffc2160f9108dacde913a75650` | **0/63** | Zero detections reported | `2026-12-26 11:06:30` | [Report](https://www.virustotal.com/gui/file/14e9e54139679888ee41b260603dd9b5f1e9b1ffc2160f9108dacde913a75650/detection) |
| 4 | `EPUB MetaManager` | Linux x64 (executable) | 6,102,928 | `77c024afdc0d12cb6165114b99162a796c98ff855703249b794d8a7b39309c03` | **0/56** | Zero detections reported | `2026-12-26 17:13:14` | [Report](https://www.virustotal.com/gui/file/77c024afdc0d12cb6165114b99162a796c98ff855703249b794d8a7b39309c03/detection) |
| 5 | `EPUB-MetaManager-1.0.0-rc.1-macOS-arm64.zip` | macOS arm64 (archive) | 29,114,126 | `cecbaeb572e69bde4c3f8e3100c90d3662ee0b2f5dc76ed66c04c8f5ea80acb6` | **0/65** | Zero detections reported | `2026-12-26 11:11:14` | [Report](https://www.virustotal.com/gui/file/cecbaeb572e69bde4c3f8e3100c90d3662ee0b2f5dc76ed66c04c8f5ea80acb6/detection) |
| 6 | `EPUB MetaManager` | macOS arm64 (executable) | 6,230,384 | `235b906d23e3a4c14625c0650dfaa08933f6e5947e305f4498c539579c983904` | **0/64** | Zero detections reported | `2026-12-26 11:12:29` | [Report](https://www.virustotal.com/gui/file/235b906d23e3a4c14625c0650dfaa08933f6e5947e305f4498c539579c983904/detection) |
| 7 | `EPUB-MetaManager-1.0.0-rc.1-macOS-x64.zip` | macOS x64 (archive) | 28,201,369 | `f27bf43c5ecccd6b1e7261c665ead23286e7d1d54cbc107f469a6b8d04e07cfb` | **0/67** | Zero detections reported | `2026-12-26 11:13:53` | [Report](https://www.virustotal.com/gui/file/f27bf43c5ecccd6b1e7261c665ead23286e7d1d54cbc107f469a6b8d04e07cfb/detection) |
| 8 | `EPUB MetaManager` | macOS x64 (executable) | 6,189,104 | `e675fda715552002b63deb5bf9d9b620fa1888e30d442da8c4391d599ea1985c` | **0/63** | Zero detections reported | `2026-12-26 17:24:31` | [Report](https://www.virustotal.com/gui/file/e675fda715552002b63deb5bf9d9b620fa1888e30d442da8c4391d599ea1985c/detection) |

- **Windows executable detections (`2/67` — unresolved, not vendor-confirmed):** `EPUB MetaManager.exe` was flagged by `APEX: Malicious` (SecureAge APEX) and `Microsoft: Program:Win32/Wacapew.C!ml` (machine-learning heuristic). VirusTotal's behavioral summary verdict is `CLEAN` (`0` network traffic, DNS lookups, HTTP conversations, written/dropped files, or registry writes). Local on-demand Microsoft Defender scans of both `EPUB-MetaManager-1.0.0-rc.1-Windows-x64.zip` and the extracted `EPUB MetaManager.exe` reported **no threats**. A Microsoft false-positive review submission has been initiated; detections are not vendor-confirmed false positives pending vendor response.
- **Comparison with `v1.0.0-beta.2`:** Linux x64 executable improved from `1/63` (`Microsoft`) to `0/56`, macOS x64 executable improved from `1/61` (`Microsoft`) to `0/63`, macOS arm64 executable remained clean (`0/64` vs. `0/62`), all four archives remained clean, and Windows x64 executable remained at 2 heuristic verdicts (`APEX` persisted; `Skyhigh` did not recur; `Microsoft: Program:Win32/Wacapew.C!ml` appeared).
- **Archive & sandbox limitations:** Multi-file release archives (28–63 MB) exceed VirusTotal's automatic unpacking threshold (~3 MB), so archive scans do not replace scanning the extracted executable. Standalone PyInstaller `--onedir` executables cannot load sibling `_internal/` runtime files in isolated sandboxes, limiting dynamic sandbox coverage.

### 3. Automated & Local Release Verification Procedure

- **Automated GitHub Actions workflow:** [`.github/workflows/virustotal-release-verify.yml`](.github/workflows/virustotal-release-verify.yml) runs automatically after successful `Release Build (Draft)` tag pushes (and manually via `workflow_dispatch` for existing tags). It isolates privileges across three jobs (`prepare-assets` verifies Git tag commit SHAs, SHA-256 checksums, and SLSA attestations with no `VT_API_KEY`; `scan` runs with `contents: read` only and repository secret `VT_API_KEY`; `update-draft-release` updates only the marked VirusTotal block on draft releases while preserving `tag_name`, `draft: true`, and `prerelease`).
- **Local maintainer tool (`tools/virustotal_release_scan.py`):** Uses VirusTotal Free Public API v3 (`<= 4 req/min`, `>= 16s` pacing, `<= 500 req/day`, `/api/v3/files/upload_url` for files `> 31 MB`). Never hardcodes, prints, logs, or commits API keys. Credential resolution order: `VT_API_KEY` environment variable, **Windows Credential Manager** (preferred persistent local storage on Windows), or hidden interactive prompt.

```powershell
# Owner-operated Windows Credential Manager setup / status / removal:
.\.venv\Scripts\python.exe tools\virustotal_release_scan.py --setup-credential
.\.venv\Scripts\python.exe tools\virustotal_release_scan.py --credential-status
.\.venv\Scripts\python.exe tools\virustotal_release_scan.py --delete-credential

# Initial scan (checks existing SHA-256 reports first; uploads only missing files):
.\.venv\Scripts\python.exe tools\virustotal_release_scan.py --release-dir "<release-folder>"

# Follow-up check without re-uploading:
.\.venv\Scripts\python.exe tools\virustotal_release_scan.py --followup ".vt_reports\<timestamp>\vt_report.json"
```

---

## Historical Record: `v1.0.0-beta.2` (`2026-12-15`)

### 1. Build Provenance & Dependency Audit

- **Release version:** `v1.0.0-beta.2`
- **Source commit:** `25626d7f0c870bf4fbb80e764d878be72b511ad4`
- **Official build workflow:** [GitHub Actions Release Build #49511460332](https://github.com/RadSthaal/epub-metamanager/actions/runs/49511460332) (built natively on `windows-latest`, `ubuntu-latest`, `macos-15`, and `macos-15-intel`)
- **Packaging tool:** PyInstaller `6.22.3` (`--onedir` mode, official upstream bootloaders) with Python `3.13` and pinned build constraints (`requirements-constraints.txt`)
- **Dependency vulnerability audit (`pip-audit`):** **0 known vulnerabilities** at release time
- **Software Bill of Materials (SBOM):** CycloneDX JSON at `packaging/sbom.cdx.json`

### 2. VirusTotal Scan Results (All Eight Official `v1.0.0-beta.2` Artifacts)

Initial API scan completed at `2026-12-15 11:23:01 UTC` (4 archives + Windows executable completed; 3 non-Windows executables initially queued). Follow-up check at `2026-12-15 13:11:04 UTC` retrieved the completed reports for all eight artifacts without re-uploading or triggering fresh reanalyses.

| # | Artifact | Platform / Arch | Size (bytes) | SHA-256 | Detections | Classification | Analysis Date (UTC) | VirusTotal Report |
|---|---|---|---:|---|---|---|---|---|
| 1 | `EPUB-MetaManager-1.0.0-beta.2-Windows-x64.zip` | Windows x64 (archive) | 32,385,139 | `62c75d8cbd3b7dbddf53d0db9d780b89306679f7ce9f2d09a1e59f2406acac09` | **0/64** | Zero detections reported | `2026-12-15 11:12:14` | [Report](https://www.virustotal.com/gui/file/62c75d8cbd3b7dbddf53d0db9d780b89306679f7ce9f2d09a1e59f2406acac09/detection) |
| 2 | `EPUB MetaManager.exe` | Windows x64 (executable) | 5,754,151 | `667f9e12fddbeb53345881199c3fe8fd72ada90c0b3866b984478869475d70c6` | **2/69** (`APEX: Malicious`; `Skyhigh: BehavesLike.Win64.Backdoor.tc`) | Suspected false positive (unresolved) | `2026-12-15 10:34:22` | [Report](https://www.virustotal.com/gui/file/667f9e12fddbeb53345881199c3fe8fd72ada90c0b3866b984478869475d70c6/detection) |
| 3 | `EPUB-MetaManager-1.0.0-beta.2-Linux-x64.tar.gz` | Linux x64 (archive) | 52,082,025 | `2c9ad817234b505e79c0405181275d6000238dcf8947bca479f025f27797d839` | **0/58** | Zero detections reported | `2026-12-15 11:15:38` | [Report](https://www.virustotal.com/gui/file/2c9ad817234b505e79c0405181275d6000238dcf8947bca479f025f27797d839/detection) |
| 4 | `EPUB MetaManager` | Linux x64 (executable) | 5,177,664 | `815b77e5f17fd134de120184a7be3758d4f8ea7690fa731817f405d59df49d8b` | **1/63** (`Microsoft: Trojan:Script/Wacatac.B!ml`) | Suspected false positive (unresolved) | `2026-12-15 11:28:10` | [Report](https://www.virustotal.com/gui/file/815b77e5f17fd134de120184a7be3758d4f8ea7690fa731817f405d59df49d8b/detection) |
| 5 | `EPUB-MetaManager-1.0.0-beta.2-macOS-arm64.zip` | macOS arm64 (archive) | 30,209,040 | `13c400973791ce993c871d221566b75bf37d96f22d27557fdd7cade112885ac6` | **0/66** | Zero detections reported | `2026-12-15 11:18:54` | [Report](https://www.virustotal.com/gui/file/13c400973791ce993c871d221566b75bf37d96f22d27557fdd7cade112885ac6/detection) |
| 6 | `EPUB MetaManager` | macOS arm64 (executable) | 5,297,888 | `b6528f1e65e04c42b05348fb70da315e97235f78e7f441e9f1f3607b04d447fa` | **0/62** | Zero detections reported | `2026-12-15 11:29:22` | [Report](https://www.virustotal.com/gui/file/b6528f1e65e04c42b05348fb70da315e97235f78e7f441e9f1f3607b04d447fa/detection) |
| 7 | `EPUB-MetaManager-1.0.0-beta.2-macOS-x64.zip` | macOS x64 (archive) | 29,296,707 | `ac4c67be9149b7b7c1abfcae769220084acaca64e6f4ba1711a21913235b699a` | **0/65** | Zero detections reported | `2026-12-15 11:21:18` | [Report](https://www.virustotal.com/gui/file/ac4c67be9149b7b7c1abfcae769220084acaca64e6f4ba1711a21913235b699a/detection) |
| 8 | `EPUB MetaManager` | macOS x64 (executable) | 5,256,608 | `f2a5ae5bcdaf97baa4741ed7148b90ebc21b938016cd97f92e710e7a1d071d1e` | **1/61** (`Microsoft: Trojan:Script/Wacatac.C!ml`) | Suspected false positive (unresolved) | `2026-12-15 11:29:41` | [Report](https://www.virustotal.com/gui/file/f2a5ae5bcdaf97baa4741ed7148b90ebc21b938016cd97f92e710e7a1d071d1e/detection) |

**Summary:** 5/8 artifacts reported zero detections (all four distribution archives plus the macOS ARM64 executable). 3/8 standalone executables received isolated heuristic/ML detections (4 total unresolved engine verdicts across 3 binaries; 0 vendor-confirmed false positives).

### 3. `v1.0.0-beta.2` Investigation Notes

- **`APEX` vs. `SecureAge`:** The `APEX: Malicious` verdict from the VirusTotal v3 REST API and `SecureAge: Malicious` in the web UI refer to the same engine (SecureAge APEX).
- **Binary structure comparison:** All four `v1.0.0-beta.2` executables embedded the exact same `1,795`-byte `main` entry point and standard PyInstaller `6.22.3` runtime hooks; the unflagged macOS ARM64 executable (`0/62`) and flagged macOS Intel x64 executable (`1/61`) shared an identical `5,131,082`-byte PyInstaller package (`PYZ.pyz = 5,103,423` bytes).
- **No binary tampering:** Binaries are never modified or obfuscated to evade antivirus detection.
