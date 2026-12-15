# External Metadata Provider Terms & Integration Notes

> **Note:** This document summarizes technical integration details and publicly documented API policies for optional online metadata providers. It is informational and not legal advice.

All three metadata providers are **strictly optional** and contacted only when you explicitly request online lookup or enable automatic genre suggestions under Settings. No provider credentials are bundled in source code or release packages.

---

## 1. Open Library (Internet Archive)

- **Official Documentation:** https://openlibrary.org/developers/api
- **Terms of Service:** Internet Archive Terms of Use (https://archive.org/about/terms.php)
- **Authentication:** None required (no API key or account needed).
- **Integration Method:** Official public JSON APIs (`/search.json`, `/isbn/<isbn>.json`, `/works/<id>.json`, and Covers API `covers.openlibrary.org`). No website scraping.
- **Rate Limits & Usage Policy:** Enforces per-provider request pacing, timeouts, and a descriptive `User-Agent` header identifying the application and repository.
- **Attribution & Caching:** The application displays `Open Library` as the source label. Responses and temporary cover previews are cached in RAM for the current session only (respecting HTTP `Cache-Control`, `Expires`, and `Age` headers and discarded on exit). No persistent disk cache is written, and no bulk harvesting or redistribution of datasets is performed.
- **Cover Images:** Covers API images may be subject to publisher copyright; covers are fetched only for local personal EPUB editing and are never bundled or redistributed.

---

## 2. Hardcover

- **Official Documentation:** https://docs.hardcover.app/
- **API Endpoint:** Official GraphQL API (`https://api.hardcover.app/v1/graphql`). No website scraping.
- **Authentication:** Requires a personal Hardcover account and Bearer API token from https://hardcover.app/account/api. No shared developer key is bundled.
- **Rate Limits & Usage Policy:** Hardcover enforces per-token API rate limits and terms against bulk scraping or redistribution. The application performs user-initiated lookups with pacing and credential-isolated RAM-only session caching (discarded on exit). Usage is governed by each user's Hardcover account agreement.
- **Cover Images:** Cover URLs returned by the API are downloaded directly on demand for local preview or embedding into personal EPUB files; none are bundled or redistributed.

---

## 3. Google Books API

- **Official Documentation:** https://developers.google.com/books/docs/v1/using
- **Terms of Service:** Google APIs Terms of Service (https://developers.google.com/terms)
- **Authentication:** Optional user-supplied Google Cloud API key restricted to the Books API. Disabled by default until configured under **Settings → Providers**.
- **Integration Method:** Official REST API (`https://www.googleapis.com/books/v1/volumes`). No website scraping.
- **Rate Limits & Quotas:** Subject to your Google Cloud project's Books API quotas.
- **Caching & Attribution:** Per Google APIs Terms of Service §5(e) and RFC 9111, responses and cover images are cached in RAM only for the current session and only when valid freshness headers (`Cache-Control: max-age` or future `Expires`, without `no-store`/`no-cache`) explicitly permit caching. Responses with missing, invalid, or restrictive cache headers are not cached; expired entries are never served after network failures; cache keys are isolated per API key. The application displays `Google Books` as the source provider.
- **Cover Images & Descriptions:** Temporary in-memory response caching is distinct from metadata or cover images that you explicitly choose to save into local EPUB or PDF files. Book descriptions and cover images returned by external providers may remain subject to publisher copyright and provider terms. Users are responsible for complying with applicable provider terms when saving returned content into files.
