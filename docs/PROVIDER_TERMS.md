# External Metadata Provider Terms & Compliance Notes

> **Disclaimer:** This document summarizes technical integration findings and publicly documented API policies for the project owner's release review. It is **not legal advice**.

All three metadata providers are **strictly optional** and contacted only when the user explicitly requests online lookup or opts in under Settings. No provider credentials are bundled in source code or release artifacts.

---

## 1. Open Library (Internet Archive)

- **Official Documentation:** https://openlibrary.org/developers/api
- **Terms of Service:** Internet Archive Terms of Use (https://archive.org/about/terms.php)
- **Authentication:** None required (no API key or account needed).
- **Integration Method:** Official public JSON APIs (`/search.json`, `/isbn/<isbn>.json`, `/works/<id>.json`, and Covers API `covers.openlibrary.org`). No scraping.
- **Rate Limits & Usage Policy:** Respectful rate limiting and a descriptive `User-Agent` header are required. The application enforces per-provider request pacing, timeouts, and local caching.
- **Attribution & Licensing:** Bibliographic records are generally CC0 / public domain where applicable; Open Library requests responsible use and attribution where displaying sourced records (the application shows `Open Library` as the source label).
- **Caching & Redistribution:** Responses and temporary cover previews are cached in RAM for the current session only (respecting HTTP `Cache-Control` / `Expires` / `Age` headers and discarded on exit). No persistent disk cache is written. Bulk harvesting or redistributing Open Library datasets is NOT performed by this application.
- **Cover Images:** Covers API images may be subject to publisher copyright; the application fetches covers only for the user's own local EPUB editing and never bundles or redistributes covers.
- **Owner Decision Needed:** Low risk; ensure `User-Agent` contact/URL is updated in `providers.py` / `app_info.py` once the public repository URL is established.

---

## 2. Hardcover

- **Official Documentation:** https://docs.hardcover.app/
- **API Endpoint:** Official GraphQL API (`https://api.hardcover.app/v1/graphql`). No scraping.
- **Authentication:** Requires each user to create their own Hardcover account and generate a personal Bearer API token at https://hardcover.app/account/api. No shared developer key is bundled.
- **Rate Limits & Usage Policy:** Hardcover enforces per-token API rate limits and terms against bulk scraping/redistribution. The application performs single-book or user-initiated batch lookups with pacing and credential-isolated RAM-only session caching (discarded on exit).
- **Attribution & Commercial/Non-Commercial Notes:** Hardcover API terms should be reviewed by the project owner before any commercial redistribution; in an open-source personal utility where each end user supplies their own personal token, usage is governed by each user's Hardcover account agreement.
- **Cover Images:** Cover URLs returned by the API are downloaded directly by the user's client for preview/embedding into their personal EPUB; none are bundled or redistributed.
- **Owner Decision Needed:** Verify whether Hardcover's current API Terms require explicit user-facing attribution text in the About dialog or README.

---

## 3. Google Books API

- **Official Documentation:** https://developers.google.com/books/docs/v1/using
- **Terms of Service:** Google APIs Terms of Service (https://developers.google.com/terms)
- **Authentication:** Optional user-supplied Google Cloud API key restricted to the Books API (separate from Google AI / Gemini / Antigravity subscriptions or quotas). Disabled by default until configured.
- **Integration Method:** Official REST API (`https://www.googleapis.com/books/v1/volumes`). No scraping.
- **Rate Limits & Quotas:** Subject to Google Cloud project quotas (not guaranteed unlimited or permanently free).
- **Caching & Attribution Requirements:** Per Google APIs Terms of Service §5(e) and RFC 9111, responses and cover images are cached in RAM only for the current session and **only** when valid freshness headers (`Cache-Control: max-age` or future `Expires`, without `no-store`/`no-cache`) explicitly permit caching. Responses with missing, invalid, or restrictive cache headers are not cached; expired entries are never served after network failures; cache keys are isolated per API key. Any obsolete persistent `metadata_cache.db` or `covers/*.img` files are safely removed on startup. The application displays `Google Books` as the source provider.
- **Cover Images & Descriptions (Permanent Import Distinction):** Temporary in-memory response caching is distinct from metadata or cover images that a user explicitly chooses to save into their own personal EPUB/PDF files. Book descriptions and cover images returned by external providers may remain subject to publisher copyright and provider terms (including Google Books branding/attribution and non-redistribution rules). Users are responsible for complying with applicable provider terms when saving returned content into files.
- **Owner Review Note:** RAM-only caching and user-supplied credentials reduce persistent-storage compliance risk, but do not automatically resolve third-party copyright or branding obligations for permanently saved descriptions or cover images. Confirm keeping Google Books opt-in (disabled by default until configured by the user).
