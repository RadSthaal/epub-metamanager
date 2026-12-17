# Privacy Notice

This document describes what data **EPUB MetaManager** processes locally, when optional network requests occur, and how API credentials are handled.

## Offline-First Operation

- All core editing features (opening, viewing, editing, cleaning, previewing, validating, batch-editing, content cleanup, backup restoration, and renaming EPUB, PDF, FB2, FB2.ZIP, FBZ, FB2.GZ, CBZ, and CBT files) work **100% offline**.
- The Visual Content Cleanup Preview renders XHTML locally without JavaScript execution, network requests, or external file loading.
- Optional **Tools → Validate EPUB with EPUBCheck…** executes a user-configured local `epubcheck.jar` and Java runtime strictly read-only on disk; EPUB MetaManager never downloads EPUBCheck automatically or transmits EPUB files to an online validator.
- The application contains **no telemetry, analytics, crash-reporting uploads, advertising, or user tracking**.
- No user account is required to use the application.
- **No ebook files (EPUB, PDF, FB2, FB2.ZIP, FBZ, FB2.GZ, CBZ, CBT), book contents, local paths, or configuration files are ever uploaded** to external services.

## Optional External Metadata Providers

Network requests are sent **only** when you explicitly trigger an online action (such as *Suggest Genres*, *Fetch Metadata*, *Batch Metadata Lookup*, *Find Covers*, *Test Connection*, or opt-in automatic lookup in Settings).

| Provider | Endpoints Contacted | Data Sent | Auth Required | Session Caching (RAM Only) | Cover Downloads |
|---|---|---|---|---|---|
| **Open Library** | `https://openlibrary.org/search.json`, `https://openlibrary.org/isbn/...`, `https://openlibrary.org/works/...`, `https://covers.openlibrary.org/...` | Book ISBN, title, and/or author only | No | RAM-only session cache (RFC 9111 headers respected; discarded on exit) | Optional (user-initiated or configured cover policy) |
| **Hardcover** | `https://api.hardcover.app/v1/graphql` + cover image HTTPS URLs returned by API | Book ISBN, title, and/or author only | Yes (personal API token) | RAM-only session cache, isolated per credential (RFC 9111 headers respected; discarded on exit) | Optional |
| **Google Books** | `https://www.googleapis.com/books/v1/volumes` + cover image HTTPS URLs returned by API | Book ISBN, title, and/or author only | Optional API key (recommended for quota) | RAM-only session cache strictly gated by valid HTTP `Cache-Control` / `Expires` headers per Google APIs ToS §5(e); not cached when headers omit permission; discarded on exit | Optional |

### Optional Manual Update Check

- **Help → Check for Updates…** is strictly manual and never runs automatically on startup.
- When a public GitHub repository URL is configured in `app_info.py`, clicking it sends a single HTTPS GET request to the GitHub Releases API to compare version numbers. It never automatically downloads or executes updates.

## Credential Storage

Under **Settings → Providers → Credential Security**, you choose how API keys/tokens are stored:

1. **Session Only (default):** Kept in memory only; never written to disk; cleared on exit.
2. **Medium Security — PIN:** Encrypted at rest in `credentials.enc` using **AES-256-GCM** with **Scrypt** key derivation (4–12 digit PIN; 8–12 random digits recommended).
3. **High Security — Password:** Encrypted at rest in `credentials.enc` using **AES-256-GCM** with **Scrypt** key derivation (12+ character passphrase).
4. **Low Security — Plaintext:** Stored unencrypted in `credentials.json` (explicitly warned in the UI).

Notes and limitations:
- Local encryption protects stored API credentials at rest on disk. It cannot protect credentials against malware or an attacker who has access to the running, unlocked application process.
- Credentials are never written to `settings.json`, exported settings bundles, cache keys, diagnostic reports, or application logs (automatic secret redaction is applied to logs and HTTP error messages).

## Local Files Stored by the Application

In Standard Mode, files are stored in your OS per-user application data directory (or in `./data/` beside the executable in Portable Mode):

- `settings.json` — Non-secret UI and application preferences, including recently opened folder paths (clearable anytime via **File → Recent Folders → Clear Recent Locations** or **Settings → General → Clear Recent Locations**) and optional local EPUBCheck/Java tool paths.
- `genres.json` — Local genre catalog, aliases, hierarchy, and favorites.
- `credentials.enc` or `credentials.json` — API credentials (only if persisted; absent in Session Only mode).
- `logs/app.log` — Rotating application log (max 1 MB × 3 backups; credentials automatically redacted).

Provider metadata responses and temporary cover previews are held in RAM only for the current session and discarded when the application exits. Obsolete persistent cache files (`metadata_cache.db` and `covers/*.img`) from older pre-release versions are safely removed on startup after verifying they contain no unrelated data. Metadata already saved into EPUB or PDF files is not affected.

## Diagnostics

**Help → Diagnostics…** generates a local system summary (application version, OS, Python/Tcl/Tk versions, active theme, display scaling, dependency versions, and provider status). It excludes credentials and personal book titles, and is never uploaded automatically.
