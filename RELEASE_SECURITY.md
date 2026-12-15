# Release Security Verification (`v1.0.0-beta.2`)

This document records build provenance, SHA-256 checksums, dependency audit status, VirusTotal scan results, and detection investigation findings for the official **EPUB MetaManager `v1.0.0-beta.2`** standalone distribution packages.

> **Important:** VirusTotal results are time-dependent snapshots of third-party antivirus engines and do not guarantee the absence of malware. Antivirus engine signatures and heuristic verdicts change over time.

---

## 1. Build Provenance & Dependency Audit

- **Release version:** `v1.0.0-beta.2`
- **Source commit:** `25626d7f0c870bf4fbb80e764d878be72b511ad4`
- **Official build workflow:** [GitHub Actions Release Build #49511460332](https://github.com/RadSthaal/epub-metamanager/actions/runs/49511460332) (built natively on `windows-latest`, `ubuntu-latest`, `macos-15`, and `macos-15-intel`)
- **Packaging tool:** PyInstaller `6.22.3` (`--onedir` mode, official upstream bootloaders) with Python `3.13` and pinned build constraints (`requirements-constraints.txt`)
- **Dependency vulnerability audit (`pip-audit`):** **0 known vulnerabilities**
- **Software Bill of Materials (SBOM):** CycloneDX JSON at `packaging/sbom.cdx.json`

---

## 2. VirusTotal Scan Results (All Eight Official Artifacts)

Initial API scan completed at `2026-12-15 11:23:01 UTC` (4 archives + Windows executable completed; 3 non-Windows executables initially queued). Follow-up check at `2026-12-15 13:11:04 UTC` retrieved the completed reports for all eight artifacts without re-uploading or triggering fresh reanalyses.

### Classification Legend

- **No detections reported:** `0` reporting engines flagged the file at the recorded analysis timestamp.
- **Suspected false positive (unresolved):** Technical provenance, binary structure comparison, and sandbox analysis strongly indicate a false positive, but the vendor has not yet confirmed or updated its signatures.
- **Vendor-confirmed false positive:** Confirmed by the antivirus vendor after review *(currently 0)*.
- **Unresolved detection:** Flagged by one or more engines and not yet cleared by the vendor.

### Artifact Table

| # | Artifact | Platform / Arch | Size (bytes) | SHA-256 | Detections | Classification | Analysis Date (UTC) | VirusTotal Report |
|---|---|---|---:|---|---|---|---|---|
| 1 | `EPUB-MetaManager-1.0.0-beta.2-Windows-x64.zip` | Windows x64 (archive) | 32,385,139 | `62c75d8cbd3b7dbddf53d0db9d780b89306679f7ce9f2d09a1e59f2406acac09` | **0/64** | No detections reported | `2026-12-15 11:12:14` | [Report](https://www.virustotal.com/gui/file/62c75d8cbd3b7dbddf53d0db9d780b89306679f7ce9f2d09a1e59f2406acac09/detection) |
| 2 | `EPUB MetaManager.exe` | Windows x64 (executable) | 5,754,151 | `667f9e12fddbeb53345881199c3fe8fd72ada90c0b3866b984478869475d70c6` | **2/69** (`APEX: Malicious`; `Skyhigh: BehavesLike.Win64.Backdoor.tc`) | Suspected false positive (unresolved) | `2026-12-15 10:34:22` | [Report](https://www.virustotal.com/gui/file/667f9e12fddbeb53345881199c3fe8fd72ada90c0b3866b984478869475d70c6/detection) |
| 3 | `EPUB-MetaManager-1.0.0-beta.2-Linux-x64.tar.gz` | Linux x64 (archive) | 52,082,025 | `2c9ad817234b505e79c0405181275d6000238dcf8947bca479f025f27797d839` | **0/58** | No detections reported | `2026-12-15 11:15:38` | [Report](https://www.virustotal.com/gui/file/2c9ad817234b505e79c0405181275d6000238dcf8947bca479f025f27797d839/detection) |
| 4 | `EPUB MetaManager` | Linux x64 (executable) | 5,177,664 | `815b77e5f17fd134de120184a7be3758d4f8ea7690fa731817f405d59df49d8b` | **1/63** (`Microsoft: Trojan:Script/Wacatac.B!ml`) | Suspected false positive (unresolved) | `2026-12-15 11:28:10` | [Report](https://www.virustotal.com/gui/file/815b77e5f17fd134de120184a7be3758d4f8ea7690fa731817f405d59df49d8b/detection) |
| 5 | `EPUB-MetaManager-1.0.0-beta.2-macOS-arm64.zip` | macOS arm64 (archive) | 30,209,040 | `13c400973791ce993c871d221566b75bf37d96f22d27557fdd7cade112885ac6` | **0/66** | No detections reported | `2026-12-15 11:18:54` | [Report](https://www.virustotal.com/gui/file/13c400973791ce993c871d221566b75bf37d96f22d27557fdd7cade112885ac6/detection) |
| 6 | `EPUB MetaManager` | macOS arm64 (executable) | 5,297,888 | `b6528f1e65e04c42b05348fb70da315e97235f78e7f441e9f1f3607b04d447fa` | **0/62** | No detections reported | `2026-12-15 11:29:22` | [Report](https://www.virustotal.com/gui/file/b6528f1e65e04c42b05348fb70da315e97235f78e7f441e9f1f3607b04d447fa/detection) |
| 7 | `EPUB-MetaManager-1.0.0-beta.2-macOS-x64.zip` | macOS x64 (archive) | 29,296,707 | `ac4c67be9149b7b7c1abfcae769220084acaca64e6f4ba1711a21913235b699a` | **0/65** | No detections reported | `2026-12-15 11:21:18` | [Report](https://www.virustotal.com/gui/file/ac4c67be9149b7b7c1abfcae769220084acaca64e6f4ba1711a21913235b699a/detection) |
| 8 | `EPUB MetaManager` | macOS x64 (executable) | 5,256,608 | `f2a5ae5bcdaf97baa4741ed7148b90ebc21b938016cd97f92e710e7a1d071d1e` | **1/61** (`Microsoft: Trojan:Script/Wacatac.C!ml`) | Suspected false positive (unresolved) | `2026-12-15 11:29:41` | [Report](https://www.virustotal.com/gui/file/f2a5ae5bcdaf97baa4741ed7148b90ebc21b938016cd97f92e710e7a1d071d1e/detection) |

**Summary:** 5/8 artifacts reported **0 detections** (all four distribution archives plus the macOS ARM64 executable). 3/8 standalone executables received isolated heuristic/ML detections (4 total unresolved engine verdicts across 3 binaries; 0 vendor-confirmed false positives to date).

---

## 3. Investigation Findings

### Engine Identity Clarification (`APEX` vs. `SecureAge`)
- The `APEX: Malicious` verdict returned by the VirusTotal v3 REST API and the `SecureAge: Malicious` verdict displayed in the VirusTotal web UI refer to the **same antivirus engine** (**SecureAge APEX**, SecureAge Technology's AI deep-learning PE scanner).

### Binary Structure Comparison (Flagged Binaries vs. Unflagged macOS ARM64)
Inspection of the embedded PyInstaller `6.22.3` CArchive (`MEI` cookie) across all four primary executables confirms:
- All four executables embed the exact same `1,795`-byte compiled `main` entry point and the same 13 standard PyInstaller `6.22.3` runtime hooks (`pyiboot01_bootstrap`, `pyi_rth_cryptography_openssl`, `pyi_rth_inspect`, `pyi_rth_pkgutil`, `pyi_rth_multiprocessing`, `pyi_rth__tkinter`, etc.; Windows adds only the standard `pyimod04_pywin32` hook).
- In particular, the **unflagged macOS ARM64 executable** (`0/62`) and the **flagged macOS Intel x64 executable** (`1/61`, `Microsoft: Trojan:Script/Wacatac.C!ml`) contain an **identical `5,131,082`-byte PyInstaller package (`PYZ.pyz = 5,103,423` bytes)** and identical 13-entry CArchive TOC. They differ only in the upstream PyInstaller Mach-O bootloader stub (`arm64` vs. `x86_64`).

### Per-Detection Analysis
1. **Windows x64 (`EPUB MetaManager.exe`, 2/69 — `APEX: Malicious`, `Skyhigh: BehavesLike.Win64.Backdoor.tc`):**
   - Built natively on `windows-latest` in GitHub Actions run `49511460332` from commit `25626d7`.
   - 67/69 engines (including Microsoft Defender, Bitdefender, Kaspersky, ESET, CrowdStrike, Malwarebytes, and Sophos) reported clean.
   - VirusTotal behavioral analysis returned `verdicts: ["CLEAN"]` across all 4 sandboxes (`0/4` detections; `IDS Rules: NOT FOUND`; `Sigma Rules: NOT FOUND`), with `0` network connections, `0` dropped/written files, `0` registry writes, and no child processes or services spawned.
   - **Assessment:** Suspected false positives consistent with generic ML/heuristic detections on unsigned PyInstaller PE32+ executables with an embedded archive overlay.
2. **Linux x64 (`EPUB MetaManager`, 1/63 — `Microsoft: Trojan:Script/Wacatac.B!ml`) and macOS Intel x64 (`EPUB MetaManager`, 1/61 — `Microsoft: Trojan:Script/Wacatac.C!ml`):**
   - Built natively on `ubuntu-latest` and `macos-15-intel` in GitHub Actions run `49511460332` from commit `25626d7`.
   - 62/63 (Linux) and 60/61 (macOS Intel) other engines reported clean, and Microsoft itself reported clean on the Windows x64 executable, the macOS ARM64 executable (identical `PYZ.pyz` payload), and all four distribution archives.
   - VirusTotal behavioral sandboxes returned `verdicts: ["CLEAN"]` with `0` dropped files and `0` HTTP conversations.
   - **Assessment:** Suspected false positives consistent with Microsoft Defender `!ml` (machine-learning) heuristic detections on unsigned x86_64 PyInstaller executables.

---

## 4. Scanning & Unsigned-Binary Limitations

- **Archive vs. standalone executable scanning:** Multi-file release archives (29–52 MB) exceed VirusTotal's automatic archive-unpacking threshold (~3 MB), so scanning an archive alone does not guarantee static analysis of the executable inside.
- **Standalone `onedir` executable sandbox limitation:** Because EPUB MetaManager is packaged in PyInstaller `--onedir` mode, running an extracted primary executable inside a sandbox without its sibling `_internal/` runtime directory cannot load `python313.dll` / `libpython3.13.so.1.0` / `Python.framework` and exits during bootloader initialization. Sandbox network/DNS/process counters on standalone Linux/macOS runs reflect host VM background activity rather than application code execution.
- **Unsigned binaries:** Prebuilt `v1.0.0-beta.2` packages are currently unsigned and unnotarized, which may trigger Windows SmartScreen or macOS Gatekeeper warnings on first launch. Always verify downloaded archives against `SHA256SUMS.txt` from the official GitHub Release page.
- **No binary tampering:** Binaries are never modified or obfuscated to evade antivirus detection.

---

## 5. Future Release Scanning Procedure (VirusTotal Free Public API v3)

VirusTotal's Free Public API v3 permits non-commercial, open-source release verification subject to **4 requests/minute**, **500 requests/day**, and **650 MB** max file size (files > 32 MB use `/api/v3/files/upload_url`). Verification is maintained as an optional local maintainer step using `tools/virustotal_release_scan.py` (never embedding API keys in source control or release binaries):

```powershell
# Initial scan (checks existing SHA-256 reports first; uploads only missing files):
.\.venv\Scripts\python.exe tools\virustotal_release_scan.py --release-dir "<release-folder>"

# Follow-up check 3-4 hours later without re-uploading:
.\.venv\Scripts\python.exe tools\virustotal_release_scan.py --followup ".vt_reports\<timestamp>\vt_initial_report.json"
```
