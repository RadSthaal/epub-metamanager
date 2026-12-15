# Roadmap

This document outlines potential future improvements for **EPUB MetaManager**. Items listed here are candidate directions under consideration, not existing functionality or guaranteed delivery commitments.

---

## Planned and Potential Improvements

1. **EPUBCheck in development and CI testing**
   - A local W3C EPUBCheck (`v5.4.0`) compatibility runner (`tools/epubcheck_compat_runner.py`) is implemented and verified on synthetic EPUB 2.0 and EPUB 3.0 fixtures. Planned next steps: run compatibility validation against a larger real-world private EPUB collection (without publishing private books) and evaluate adding EPUBCheck validation of synthetic fixtures in GitHub Actions CI.

2. **Expanded legally redistributable EPUB test fixtures**
   - Add a broader set of public-domain or synthetic EPUB 2 and EPUB 3 fixtures directly in the repository (covering varied OPF layouts, multiple authors, complex refinements, non-ASCII metadata, and diverse cover encodings) so public CI exercises more real-world structures without relying on private books.

3. **Additional failure-injection and file-integrity tests**
   - Initial fault-injection coverage (interrupted writes, `ENOSPC`, permission failures, external modification, corrupt/failed backup restoration, partial batch failures) is implemented in `tests/test_file_safety_faults.py`. Further edge-case tests for malformed OPF/XMP recovery and multi-step rename faults remain candidate improvements.

4. **Native Linux and macOS desktop verification**
   - Complete interactive desktop verification of the standalone Linux x64 (`.tar.gz`) and macOS (`arm64` and `x64`) packages across common desktop environments and display scaling configurations, and address any platform-specific issues found.

5. **Dependency maintenance**
   - Verified dependency constraints (`requirements-constraints.txt`) are now used in CI and release workflows with a monthly Dependabot schedule (`.github/dependabot.yml`) and ongoing `pip-audit` checks. Future work covers periodic constraint refreshes and reviewing security updates while keeping the dependency footprint minimal.

6. **Code signing**
   - Evaluate code signing and notarization options for Windows and macOS release packages to reduce SmartScreen and Gatekeeper friction on first launch.

7. **User-reported bug fixes**
   - Prioritize bug reports, edge-case metadata compatibility fixes, and usability issues reported during the `1.0.0-beta.1` public beta period.

---

For format feasibility notes beyond EPUB and PDF, see [docs/FORMAT_ROADMAP.md](docs/FORMAT_ROADMAP.md).
