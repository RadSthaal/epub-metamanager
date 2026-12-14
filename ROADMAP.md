# Roadmap

This document outlines potential future improvements for **EPUB MetaManager**. Items listed here are candidate directions under consideration, not existing functionality or guaranteed delivery commitments.

---

## Planned and Potential Improvements

1. **EPUBCheck in development and CI testing**
   - Integrate W3C EPUBCheck into local development workflows and GitHub Actions CI to validate synthetic EPUB 2 and EPUB 3 test outputs against the full specification in addition to the existing built-in structural checks.

2. **Expanded legally redistributable EPUB test fixtures**
   - Add a broader set of public-domain or synthetic EPUB 2 and EPUB 3 fixtures directly in the repository (covering varied OPF layouts, multiple authors, complex refinements, non-ASCII metadata, and diverse cover encodings) so public CI exercises more real-world structures without relying on private books.

3. **Additional failure-injection and file-integrity tests**
   - Expand automated tests for simulated mid-save I/O errors, read-only targets, partial writes, malformed XMP/OPF edge cases, and backup recovery paths.

4. **Native Linux and macOS desktop verification**
   - Complete interactive desktop verification of the standalone Linux x64 (`.tar.gz`) and macOS (`arm64` and `x64`) packages across common desktop environments and display scaling configurations, and address any platform-specific issues found.

5. **Dependency maintenance**
   - Review and test dependency updates (including Dependabot pull requests and `pip-audit` checks) while keeping the dependency footprint minimal.

6. **Code signing**
   - Evaluate code signing and notarization options for Windows and macOS release packages to reduce SmartScreen and Gatekeeper friction on first launch.

7. **User-reported bug fixes**
   - Prioritize bug reports, edge-case metadata compatibility fixes, and usability issues reported during the `1.0.0-beta.1` public beta period.

---

For format feasibility notes beyond EPUB and PDF, see [docs/FORMAT_ROADMAP.md](docs/FORMAT_ROADMAP.md).
