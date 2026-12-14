# Security Policy

## Scope and Threat Model

**EPUB MetaManager** is a local desktop utility that parses untrusted or user-supplied EPUB archives, XML/XHTML files, PDF documents, and cover images, and optionally contacts HTTPS metadata APIs.

Built-in security controls include:

- **EPUB / ZIP resource limits & hardening:** Rejects path traversal (`..`), absolute paths, duplicate archive entries, POSIX symbolic links inside ZIP archives, corrupted ZIP files, and encrypted/DRM archives. Enforces practical bounded resource limits instead of brittle compression-ratio heuristics (so legitimate highly compressible XML/XHTML books are never falsely rejected):
  - **Parsed XML files (`container.xml`, `encryption.xml`, OPF):** 10 MB per file (bounded reads before XML parsing).
  - **Cover image reads:** 50 MB / 25 megapixels max.
  - **Single archive entry:** 250 MB max (unmodified entries are streamed in 64 KB chunks during saving so large media entries are never loaded wholly into RAM).
  - **Total uncompressed archive size:** 1 GB max.
  - **Archive entry count:** 20,000 entries max.
- **XML / XHTML hardening:** Uses `lxml` with `resolve_entities=False`, `no_network=True`, `load_dtd=False`, `huge_tree=False`, and rejects excessive `<!ENTITY` declarations.
- **Image hardening:** Enforces download size limits, pixel count limits (25 MP), magic-byte validation via Pillow, EXIF orientation handling, and HTTPS-only remote cover URLs.
- **Filesystem safety:** Atomic temporary-file writes (`os.replace`), backup creation without overwriting existing backups, external-change detection before writes, and atomic no-replace file renaming (never silently overwriting unrelated destinations or broken symlinks).
- **Credential security:** Optional AES-256-GCM + Scrypt local encryption, Session-Only default, separate credential file, and automatic secret redaction from logs, HTTP error messages, cache keys, and diagnostics.
- **PDF safety:** Refuses encrypted/password-protected PDFs and detects digitally signed PDFs before saving (requiring explicit confirmation).
- **No arbitrary code execution:** Batch rules and Smart Batch Workflows are strictly declarative (no `eval`, `exec`, or embedded scripting engine).

## Reporting a Vulnerability

Please **do not** open a public GitHub issue for security vulnerabilities.

Once the public repository is hosted on GitHub:
1. Use GitHub **Private Vulnerability Reporting** (Security tab → *Report a vulnerability*) if enabled, or contact the project maintainer directly via the contact address published in the repository profile.
2. Include a description of the issue, reproduction steps or a minimal synthetic sample file (never send copyrighted ebooks or real API keys), and the affected application version and OS.

## Supported Versions

Security fixes will be provided for the latest public release line.
