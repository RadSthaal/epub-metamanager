"""Online metadata & cover providers: Hardcover, Open Library, and Google Books (stdlib + Pillow)."""
import copy, hashlib, io, ipaddress, json, logging, os, re, socket, threading, time, unicodedata, uuid
import urllib.error, urllib.parse, urllib.request
from dataclasses import dataclass, field

import net_tls
from credentials import CredentialsLockedError, redact_secrets
from epub_metadata import DEFAULT_METADATA_POLICIES

_LOG = logging.getLogger('epub_editor.providers')

PROVIDER_GUIDES = {
    'openlibrary': {
        'name': 'Open Library',
        'description': 'Open, community-maintained book catalog run by the Internet Archive.',
        'metadata_types': 'Titles, authors, ISBNs, descriptions, covers, editions, work subjects',
        'auth_requirement': 'No API key or account required',
        'requires_key': False,
        'key_label': '',
        'get_key_url': '',
        'get_key_label': '',
        'docs_url': 'https://openlibrary.org/developers/api',
        'links': [
            ('Open Library API Documentation', 'https://openlibrary.org/developers/api'),
        ],
        'setup_steps': [
            'No API key or account is required to use Open Library.',
            'Enable Open Library in the provider list (enabled by default).',
            'Click Test Connection to verify that Open Library is reachable.',
        ],
        'notes': (
            'Open Library is a public-good service. Responsible usage, caching, and rate limits apply; '
            'availability and subject coverage vary by book and are not guaranteed.'
        ),
    },
    'googlebooks': {
        'name': 'Google Books',
        'description': 'Google Books volume search with BISAC categories, descriptions, covers and ISBNs.',
        'metadata_types': 'Titles, authors, ISBNs, descriptions, publishers, dates, covers, BISAC categories',
        'auth_requirement': 'Google Cloud API key recommended (optional provider)',
        'requires_key': True,
        'key_label': 'Google Books API key',
        'get_key_url': 'https://console.cloud.google.com/apis/credentials',
        'get_key_label': 'Get API Key',
        'docs_url': 'https://developers.google.com/books/docs/v1/using',
        'links': [
            ('Google Cloud Console', 'https://console.cloud.google.com/'),
            ('Enable Books API', 'https://console.cloud.google.com/apis/library/books.googleapis.com'),
            ('Google Cloud Credentials', 'https://console.cloud.google.com/apis/credentials'),
            ('Google Books API Docs', 'https://developers.google.com/books/docs/v1/using'),
        ],
        'setup_steps': [
            'Sign in to Google Cloud Console (console.cloud.google.com).',
            'Create a new Google Cloud project or select an existing project.',
            'Open APIs & Services → Library and enable "Books API".',
            'Navigate to APIs & Services → Credentials.',
            'Click Create Credentials → API key.',
            'Edit the key and restrict it under API restrictions to "Books API".',
            'Copy the API key into EPUB MetaManager.',
            'Click Test Connection to verify the key works.',
        ],
        'notes': (
            'Google Books is completely optional. Google Books API credentials and quotas are managed in '
            'Google Cloud Console and are separate from unrelated Google AI or Gemini subscriptions '
            'or quotas. API quotas and terms are set by Google and may change.'
        ),
    },
    'hardcover': {
        'name': 'Hardcover',
        'description': 'Community book-tracking catalog with rich genres, series, descriptions, editions and covers.',
        'metadata_types': 'Titles, authors, genres, series, descriptions, ISBNs, publishers, editions, covers',
        'auth_requirement': 'Hardcover account and personal API token required',
        'requires_key': True,
        'key_label': 'Hardcover API token',
        'get_key_url': 'https://hardcover.app/account/api',
        'get_key_label': 'Get API Token',
        'docs_url': 'https://docs.hardcover.app/',
        'links': [
            ('Hardcover Website', 'https://hardcover.app/'),
            ('Hardcover Account API Settings', 'https://hardcover.app/account/api'),
            ('Hardcover API Documentation', 'https://docs.hardcover.app/'),
        ],
        'setup_steps': [
            'Create a Hardcover account at hardcover.app (if you do not have one).',
            'Sign in to your Hardcover account.',
            'Open Account Settings → API (hardcover.app/account/api).',
            'Copy your personal API token.',
            'Paste the token into EPUB MetaManager.',
            'Enable Hardcover in the provider list.',
            'Click Test Connection to verify your token.',
        ],
        'notes': (
            'Hardcover enforces per-minute and daily rate limits on personal API tokens. '
            'Access terms, quotas, and tiers are controlled by Hardcover and may change over time.'
        ),
    },
}

PROVIDER_LABELS = {pid: g['name'] for pid, g in PROVIDER_GUIDES.items()}

STATUS_READY = 'Ready'
STATUS_NOT_CONFIGURED = 'Not configured'
STATUS_LOCKED = 'Credentials locked'
STATUS_OK = 'Connection successful'
STATUS_INVALID = 'Invalid credentials'
STATUS_AUTH_REQ = 'Authentication required'
STATUS_DENIED = 'Permission denied'
STATUS_QUOTA = 'Quota exceeded'
STATUS_RATE = 'Rate limited'
STATUS_NETWORK = 'Network unavailable'
STATUS_TLS = 'TLS certificate error'
STATUS_UNAVAILABLE = 'Provider unavailable'
STATUS_DISABLED = 'Provider disabled'

EDITION_FIELDS = {'isbn', 'asin', 'publisher', 'date', 'language'}
WORK_FIELDS = {'title', 'authors', 'tags', 'description', 'series', 'series_index'}
POLICY_FIELDS = ('title', 'authors', 'tags', 'description', 'series', 'series_index',
                 'publisher', 'date', 'language', 'isbn', 'asin', 'cover')
POLICY_MODES = ('keep', 'fill', 'replace', 'suggest')
TAG_POLICY_MODES = ('keep', 'merge', 'fill', 'replace', 'suggest')
POLICY_PRESETS = {
    'Recommended defaults': copy.deepcopy(DEFAULT_METADATA_POLICIES),
    'Fill missing only': {k: ('keep' if k in ('title', 'authors', 'asin') else 'fill') for k in POLICY_FIELDS},
    'Keep everything': {k: 'keep' for k in POLICY_FIELDS},
}

MAX_COVER_BYTES = 15 * 1024 * 1024
MAX_COVER_PIXELS = 25_000_000
MIN_COVER_DIM = 80


class ProviderError(Exception):
    def __init__(self, message='', *, error_kind='service', http_code=None):
        super().__init__(message)
        self.error_kind = error_kind
        self.http_code = http_code


class LookupCancelled(Exception):
    pass


class CoverError(Exception):
    pass


@dataclass
class EditionInfo:
    edition_id: str = ''
    title: str = ''
    isbn_10: str = ''
    isbn_13: str = ''
    asin: str = ''
    publisher: str = ''
    date: str = ''
    language: str = ''
    edition_format: str = ''
    cover_url: str = ''
    source: str = ''
    provider_id: str = ''

    def best_isbn(self):
        return self.isbn_13 or self.isbn_10

    def summary(self):
        bits = [x for x in (self.edition_format, self.language, self.publisher, self.date[:4] if self.date else '', self.best_isbn()) if x]
        return ' · '.join(bits) if bits else self.title


@dataclass
class CoverCandidate:
    url: str = ''
    thumb_url: str = ''
    provider_id: str = ''
    source: str = ''
    edition_title: str = ''
    edition_format: str = ''
    language: str = ''
    isbn: str = ''
    width: int = 0
    height: int = 0
    file_size: int = 0
    is_original: bool = False
    raw_bytes: bytes = None
    sha256: str = ''
    dhash: int = None


@dataclass
class MetadataRecord:
    """Unified work + edition metadata returned by one or merged across multiple providers."""
    title: str = ''
    authors: list = field(default_factory=list)
    subjects: list = field(default_factory=list)
    description: str = ''
    series: str = ''
    series_index: str = ''
    isbn_10: str = ''
    isbn_13: str = ''
    asin: str = ''
    publisher: str = ''
    date: str = ''
    language: str = ''
    cover_url: str = ''
    work_id: str = ''
    edition_id: str = ''
    edition_verified: bool = False
    edition_label: str = ''
    editions: list = field(default_factory=list)
    covers: list = field(default_factory=list)
    # field_name -> (provider_name, 'work' | 'edition_verified' | 'edition_unverified')
    field_sources: dict = field(default_factory=dict)

    def best_isbn(self):
        return self.isbn_13 or self.isbn_10

    def as_field_dict(self):
        return {
            'title': self.title,
            'authors': list(self.authors),
            'description': self.description,
            'series': self.series,
            'series_index': self.series_index,
            'publisher': self.publisher,
            'date': self.date,
            'language': self.language,
            'isbn': self.best_isbn(),
            'asin': self.asin,
        }


@dataclass
class Candidate:
    key: str
    title: str
    authors: list = field(default_factory=list)
    year: str = ''
    subjects: list = field(default_factory=list)
    source: str = ''
    provider_id: str = ''
    edition_count: int = 0
    isbns: list = field(default_factory=list)
    record: object = None  # optional pre-populated MetadataRecord

    def label(self):
        auth = ', '.join(self.authors[:3]) if self.authors else 'Unknown author'
        yr = f' ({self.year})' if self.year else ''
        return f'{self.title} — {auth}{yr}'


@dataclass
class LookupResult:
    source: str
    status: str  # 'ok', 'ambiguous', 'not_found', 'error'
    subjects: list = field(default_factory=list)
    candidates: list = field(default_factory=list)
    matched: object = None
    record: object = None  # MetadataRecord when status == 'ok'
    subject_class: str = ''  # 'not_found', 'no_subjects', 'generic_only', 'unmatched_only', 'useful_genres', 'ambiguous', 'error'
    diagnostics: list = field(default_factory=list)
    message: str = ''
    provider_id: str = ''


# ---- ISBN validation & smart normalization
def is_valid_isbn10(s):
    if not s.isascii() or len(s) != 10 or not s[:9].isdigit() or (not s[9].isdigit() and s[9] != 'X'):
        return False
    total = sum((10 - i) * (10 if c == 'X' else int(c)) for i, c in enumerate(s))
    return total % 11 == 0


def is_valid_isbn13(s):
    if not s.isascii() or len(s) != 13 or not s.isdigit() or not s.startswith(('978', '979')):
        return False
    total = sum((1 if i % 2 == 0 else 3) * int(c) for i, c in enumerate(s))
    return total % 10 == 0


def normalize_isbn(val):
    clean = re.sub(r'^(?:urn:)?isbn\s*:\s*', '', str(val or '').strip(), flags=re.I)
    clean = re.sub(r'[\s\-]', '', clean).upper()
    if is_valid_isbn13(clean) or is_valid_isbn10(clean):
        return clean
    return ''


def extract_isbns(fields, info=None):
    """Extract valid ISBN-13 / ISBN-10 values from isbn, primary identifier, and other_ids."""
    raw = []
    if fields.get('isbn'):
        raw.append(fields['isbn'])
    if info and info.get('primary'):
        raw.append(info['primary'])
    raw.extend(fields.get('other_ids') or [])
    seen, out = set(), []
    for item in raw:
        s = re.sub(r'^(?:urn:)?isbn\s*:\s*', '', str(item or '').strip(), flags=re.I)
        for token in re.findall(r'[0-9Xx][0-9Xx\-\s]{8,20}[0-9Xx]', s) or [s]:
            clean = re.sub(r'[\s\-]', '', token).upper()
            if (is_valid_isbn13(clean) or is_valid_isbn10(clean)) and clean not in seen:
                seen.add(clean)
                out.append(clean)
    return out


_EDITION_RE = re.compile(
    r'\s*[\(\[]\s*(?:deluxe|enhanced|special|revised|updated|anniversary|unabridged|abridged|'
    r'large\s+print|french|spanish|german|english|swedish|uk|us|illustrated|collector\'?s?|'
    r'ebook|kindle|paperback|hardcover|edition)\b[^\)\]]*[\)\]]\s*$',
    re.I,
)


def _fold_text(text):
    """Unicode NFKD accent-folding and whitespace normalization for search matching only."""
    nfkd = unicodedata.normalize('NFKD', str(text or ''))
    no_marks = ''.join(ch for ch in nfkd if not unicodedata.combining(ch))
    return re.sub(r'\s+', ' ', no_marks).strip().casefold()


def normalize_author_query(author):
    """Turn 'Slaughter, Karin' into 'Karin Slaughter' for search queries."""
    s = re.sub(r'\s+', ' ', str(author or '')).strip()
    if s.count(',') == 1:
        a, b = (x.strip() for x in s.split(','))
        if a and b:
            return f'{b} {a}'
    return s


def _norm_title_tokens(text, strip_subtitle=False):
    s = _EDITION_RE.sub('', str(text or '').strip())
    if strip_subtitle and ':' in s:
        s = s.split(':', 1)[0]
    s = re.sub(r'[^\w\s]', ' ', _fold_text(s))
    toks = [t for t in s.split() if t]
    if toks and toks[0] in ('the', 'a', 'an', 'en', 'ett', 'den', 'det', 'le', 'la', 'der', 'die', 'das') and len(toks) > 1:
        toks = toks[1:]
    return toks


def _norm_author_tokens(text):
    s = normalize_author_query(text)
    s = re.sub(r'[^\w\s]', ' ', _fold_text(s))
    return [t for t in s.split() if t]


def _title_match(a, b):
    """Return (is_exact_norm, similarity_0_to_1) without inventing probabilities."""
    ta, tb = _norm_title_tokens(a), _norm_title_tokens(b)
    if not ta or not tb:
        return False, 0.0
    if ta == tb:
        return True, 1.0
    # Check main title match when one side has a subtitle
    ma, mb = _norm_title_tokens(a, strip_subtitle=True), _norm_title_tokens(b, strip_subtitle=True)
    if ma and ma == mb:
        return True, 0.95
    sa, sb = set(ta), set(tb)
    overlap = len(sa & sb) / max(len(sa), len(sb))
    if ta[:min(len(ta), len(tb))] == tb[:min(len(ta), len(tb))] and min(len(ta), len(tb)) >= 2:
        overlap = max(overlap, 0.85)
    return False, overlap


def _author_match(book_authors, cand_authors):
    """Match authors handling reversed names, middle names/initials, accented chars, and multiple authors."""
    if not book_authors or not cand_authors:
        return 0.5
    c_sets = [set(_norm_author_tokens(a)) for a in cand_authors if _norm_author_tokens(a)]
    c_all = {t for s in c_sets for t in s}
    if not c_all:
        return 0.5
    hits = 0.0
    for a in book_authors:
        at = _norm_author_tokens(a)
        if not at:
            continue
        last = at[-1]
        if last in c_all:
            # Verify first name or initial doesn't directly contradict if both have full first names
            if len(at) >= 2:
                first = at[0]
                matched_person = any(
                    last in cs and (first in cs or any(len(t) == 1 and first.startswith(t) for t in cs) or
                                    (len(first) == 1 and any(t.startswith(first) for t in cs)) or len(cs) == 1)
                    for cs in c_sets
                )
                hits += 1.0 if matched_person else 0.4
            else:
                hits += 1.0
    return hits / max(1, len(book_authors))


def _dedupe_candidates(scored):
    """Collapse only clear duplicate records of the same edition/work (same work key, shared ISBN, or edition suffix stub).

    Never merges distinct literary works with different work IDs and distinct publication years.
    """
    best = {}
    for item in scored:
        exact_t, score, ts, as_, cand = item
        base_t = tuple(_norm_title_tokens(cand.title))
        first_a = _norm_author_tokens(cand.authors[0])[-1] if cand.authors and _norm_author_tokens(cand.authors[0]) else ''
        is_edition_stub = bool(_EDITION_RE.search(cand.title or ''))
        # Key includes year unless one is clearly an edition stub or shares work key / ISBN
        matched_key = None
        for k, (_, prev_item) in best.items():
            pc = prev_item[4]
            same_id = bool(cand.key and cand.key == pc.key)
            shared_isbn = bool(set(cand.isbns) & set(pc.isbns))
            same_work_stub = (
                k[0] == base_t and k[1] == first_a and
                (is_edition_stub or bool(_EDITION_RE.search(pc.title or '')) or
                 not cand.year or not pc.year or cand.year == pc.year or
                 (len(cand.subjects) == 0) != (len(pc.subjects) == 0))
            )
            if same_id or shared_isbn or same_work_stub:
                matched_key = k
                break
        key = matched_key or (base_t, first_a, cand.year, cand.key)
        prev = best.get(key)
        rank = (exact_t, len(cand.subjects) > 0, len(cand.subjects), cand.edition_count, score)
        if prev is None or rank > prev[0]:
            if prev is not None and prev[1][4].subjects:
                merged = list(cand.subjects)
                for s in prev[1][4].subjects:
                    if s not in merged:
                        merged.append(s)
                cand.subjects = merged
            best[key] = (rank, item)
        elif cand.subjects:
            merged = list(prev[1][4].subjects)
            for s in cand.subjects:
                if s not in merged:
                    merged.append(s)
            prev[1][4].subjects = merged
    out = [v[1] for v in best.values()]
    out.sort(key=lambda x: (x[0], x[1], len(x[4].subjects), x[4].edition_count), reverse=True)
    return out


# ---- Safe HTTPS cover downloader & perceptual dedupe
def validate_cover_url(url):
    """Validate HTTPS-only external URL and reject local/private/loopback/reserved destinations."""
    u = str(url or '').strip()
    if not u:
        raise CoverError('Empty cover URL')
    parsed = urllib.parse.urlparse(u)
    if parsed.scheme.lower() != 'https' or not parsed.hostname:
        raise CoverError(f'Unsafe cover URL scheme (HTTPS required): {parsed.scheme!r}')
    host = parsed.hostname.strip().lower()
    if host in ('localhost', 'localhost.localdomain') or host.endswith('.local'):
        raise CoverError('Blocked local/private cover host')
    try:
        ip = ipaddress.ip_address(host)
        if not ip.is_global:
            raise CoverError('Blocked non-public cover IP address')
    except ValueError:
        try:
            infos = socket.getaddrinfo(host, parsed.port or 443, type=socket.SOCK_STREAM)
        except OSError as e:
            raise CoverError(f'Could not resolve cover host {host}: {e}') from e
        for _, _, _, _, sockaddr in infos:
            ip = ipaddress.ip_address(sockaddr[0])
            if not ip.is_global:
                raise CoverError(f'Blocked private/non-public cover destination: {host}')
    return u


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urllib.parse.urljoin(req.full_url, newurl)
        validate_cover_url(target)
        return super().redirect_request(req, fp, code, msg, headers, target)


def compute_dhash(img):
    """Lightweight 64-bit difference hash via Pillow for near-identical cover detection."""
    gray = img.convert('L').resize((9, 8))
    px = list(gray.get_flattened_data()) if hasattr(gray, 'get_flattened_data') else list(gray.getdata())
    bits = 0
    for row in range(8):
        off = row * 9
        for col in range(8):
            bits = (bits << 1) | (1 if px[off + col] > px[off + col + 1] else 0)
    return bits


def hamming_distance(a, b):
    if a is None or b is None:
        return 64
    return (a ^ b).bit_count()


def validate_and_inspect_cover(data, convert_webp=True):
    """Validate cover bytes safely with Pillow. Returns (safe_bytes, width, height, fmt, sha256, dhash)."""
    if not data or len(data) > MAX_COVER_BYTES:
        raise CoverError('Cover image is empty or exceeds size limit')
    from PIL import Image
    try:
        with Image.open(io.BytesIO(data)) as im:
            if im.width * im.height > MAX_COVER_PIXELS:
                raise CoverError('Cover image exceeds safe pixel limit')
            im.verify()
        with Image.open(io.BytesIO(data)) as im:
            im.load()
            w, h = im.size
            fmt = (im.format or '').upper()
            if fmt not in ('JPEG', 'PNG', 'WEBP'):
                raise CoverError(f'Unsupported image format: {fmt or "unknown"}')
            if w < MIN_COVER_DIM or h < MIN_COVER_DIM:
                raise CoverError(f'Cover image too small ({w}x{h}); likely a placeholder')
            if w * h > MAX_COVER_PIXELS:
                raise CoverError('Cover image exceeds maximum pixel count')
            # Reject single-color blank placeholder images
            extrema = im.convert('RGB').getextrema()
            if all(lo == hi for lo, hi in extrema):
                raise CoverError('Image appears to be a solid-color placeholder')
            dh = compute_dhash(im)
            out_bytes = data
            if fmt == 'WEBP' and convert_webp:
                buf = io.BytesIO()
                im.convert('RGB').save(buf, format='JPEG', quality=92)
                out_bytes = buf.getvalue()
                fmt = 'JPEG'
    except CoverError:
        raise
    except Exception as e:
        raise CoverError(f'Invalid or corrupted image: {e}') from e
    return out_bytes, w, h, fmt, hashlib.sha256(out_bytes).hexdigest(), dh


def _is_google_books_url(url):
    try:
        host = (urllib.parse.urlparse(str(url or '')).hostname or '').lower()
    except ValueError:
        return False
    return (
        host in ('books.google.com', 'books.googleusercontent.com', 'www.googleapis.com', 'googleapis.com')
        or host.endswith('.books.google.com')
        or host.endswith('.googleusercontent.com')
    )


def download_cover(url, cache=None, timeout=12, opener=None, validate_net=True, provider=''):
    """Safely download and validate a cover image (using RAM-only session cache with HTTP header compliance)."""
    if validate_net:
        validate_cover_url(url)
    prov = provider or ('googlebooks' if _is_google_books_url(url) else '')
    if cache is not None:
        epoch = cache.epoch
        cached = cache.get_cover(url)
        if cached:
            try:
                return validate_and_inspect_cover(cached)
            except CoverError:
                pass
    req = urllib.request.Request(url, headers={'User-Agent': MetadataProvider.UA})
    resp_headers = {}
    try:
        if opener is not None:
            resp_ctx = opener(req, timeout=timeout)
        else:
            op = net_tls.build_https_opener(_SafeRedirectHandler())
            resp_ctx = op.open(req, timeout=timeout)
        with resp_ctx as resp:
            if hasattr(resp, 'headers') and resp.headers is not None:
                resp_headers = dict(resp.headers.items())
            chunks, total = [], 0
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_COVER_BYTES:
                    raise CoverError('Cover download exceeded maximum size (15 MB)')
                chunks.append(chunk)
            raw = b''.join(chunks)
    except CoverError:
        raise
    except Exception as e:
        if net_tls.is_tls_error(e):
            detail = net_tls.describe_tls_error(e)
            _LOG.warning('Cover download TLS verification failed (provider=%s, category=tls): %s', prov or 'cover', detail)
            raise CoverError(f'Cover download TLS certificate error: {detail}') from e
        _LOG.warning('Cover download failed (provider=%s, category=network, error=%s)', prov or 'cover', type(e).__name__)
        raise CoverError(f'Cover download failed ({type(e).__name__})') from e
    res = validate_and_inspect_cover(raw)
    if cache is not None:
        cache.put_cover(url, res[0], provider=prov, headers=resp_headers, epoch=epoch)
    return res


def deduplicate_covers(covers, near_threshold=4):
    """Deduplicate identical covers by SHA-256 and near-identical by URL/dHash, keeping highest resolution."""
    out = []
    seen_urls = set()
    for c in covers:
        if c.url and not c.is_original:
            if c.url in seen_urls:
                continue
            seen_urls.add(c.url)
        if c.is_original:
            out.insert(0, c)
            continue
        dup_idx = None
        for i, existing in enumerate(out):
            if existing.is_original:
                continue
            if c.sha256 and existing.sha256 and c.sha256 == existing.sha256:
                dup_idx = i
                break
            if c.dhash is not None and existing.dhash is not None and hamming_distance(c.dhash, existing.dhash) <= near_threshold:
                # Only treat as duplicate if same language/format or identical aspect ratio
                dup_idx = i
                break
        if dup_idx is not None:
            if (c.width * c.height) > (out[dup_idx].width * out[dup_idx].height):
                out[dup_idx] = c
        else:
            out.append(c)
    return out


# ---- Base Provider
class _SameOrigin(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        source, target = map(urllib.parse.urlsplit, (req.full_url, newurl))
        if target.scheme != 'https' or target.netloc.lower() != source.netloc.lower():
            raise urllib.error.URLError('Blocked cross-origin provider redirect')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _json_response(response):
    limit = 8 * 1024 * 1024
    data = bytearray()
    while len(data) <= limit:
        chunk = response.read(min(65536, limit + 1 - len(data)))
        if not chunk:
            return json.loads(data.decode('utf-8'))
        data.extend(chunk)
    raise ValueError('Provider response exceeds 8 MiB')


class MetadataProvider:
    """Base interface for online metadata & cover providers."""
    provider_id = ''
    name = 'Provider'
    UA = 'EPUBMetaManager/1.0 (https://openlibrary.org; offline desktop utility)'

    def __init__(self, timeout=10, min_interval=0.5, opener=None, cache=None):
        self.timeout = timeout
        self.min_interval = min_interval
        self._opener = opener
        if cache is None:
            from cache import MetadataCache
            cache = MetadataCache()
        self.cache = cache
        self._lock = threading.Lock()
        self._scope_lock = threading.RLock()
        self._scope_id = f'auth-{uuid.uuid4().hex[:12]}'
        self._last_req = 0.0

    def _secret_values(self):
        return ()

    def rotate_cred_scope(self):
        """Assign a fresh opaque, session-only cache scope ID (never derived from secrets)."""
        with self._scope_lock:
            self._scope_id = f'auth-{uuid.uuid4().hex[:12]}'
            return self._scope_id

    def _cred_scope(self):
        """Return an opaque, session-only scope ID isolating authenticated RAM cache entries without hashing secrets."""
        if not any(self._secret_values()):
            return 'anon'
        with self._scope_lock:
            return self._scope_id

    def _redact(self, text):
        return redact_secrets(text, self._secret_values())

    def _check_cancel(self, cancel_event):
        if cancel_event is not None and cancel_event.is_set():
            raise LookupCancelled()

    def _throttle(self, cancel_event=None):
        self._check_cancel(cancel_event)
        with self._lock:
            wait = self.min_interval - (time.monotonic() - self._last_req)
            if wait > 0:
                end = time.monotonic() + wait
                while time.monotonic() < end:
                    self._check_cancel(cancel_event)
                    time.sleep(min(0.05, max(0.0, end - time.monotonic())))
            self._last_req = time.monotonic()

    def _request_json(self, url, data=None, headers=None, cache_key=None, cache_kind='search',
                      cancel_event=None, use_cache=True, force_refresh=False, request_scope=None):
        with self._scope_lock:
            scope_before = request_scope or self._cred_scope()
            epoch = self.cache.epoch if self.cache is not None else None
            if scope_before != self._cred_scope():
                use_cache = False
        ck = f'{cache_key or f"{self.provider_id}:{url}"}:{scope_before}'
        if use_cache and not force_refresh and self.cache is not None:
            hit = self.cache.get(ck)
            if hit is not None:
                return hit
        self._throttle(cancel_event)
        hdrs = {'User-Agent': self.UA, 'Accept': 'application/json'}
        if headers:
            hdrs.update(headers)
        req = urllib.request.Request(url, data=data, headers=hdrs)
        resp_headers = {}
        try:
            open_fn = self._opener or net_tls.build_https_opener(_SameOrigin()).open
            with open_fn(req, timeout=self.timeout) as resp:
                if hasattr(resp, 'headers') and resp.headers is not None:
                    resp_headers = dict(resp.headers.items())
                parsed = _json_response(resp)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                parsed = None
            elif e.code == 429:
                _LOG.warning('provider=%s op=request category=rate http=%d', self.provider_id, e.code)
                raise ProviderError(f'{self.name}: rate limit / quota exceeded (HTTP 429)', error_kind='rate', http_code=429) from e
            elif e.code in (401, 403):
                _LOG.warning('provider=%s op=request category=auth http=%d', self.provider_id, e.code)
                raise ProviderError(f'{self.name}: authentication rejected (HTTP {e.code})', error_kind='auth', http_code=e.code) from e
            else:
                _LOG.warning('provider=%s op=request category=http http=%d', self.provider_id, e.code)
                raise ProviderError(f'{self.name}: HTTP {e.code}', error_kind='http', http_code=e.code) from e
        except (net_tls.TLSConfigError, urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
            if net_tls.is_tls_error(e):
                detail = net_tls.describe_tls_error(e)
                _LOG.warning('provider=%s op=request category=tls detail=%s', self.provider_id, detail)
                raise ProviderError(f'{self.name}: TLS certificate error ({detail})', error_kind='tls') from e
            _LOG.warning('provider=%s op=request category=network error=%s', self.provider_id, type(e).__name__)
            raise ProviderError(f'{self.name}: network error ({type(e).__name__})', error_kind='network') from e
        with self._scope_lock:
            if use_cache and self.cache is not None and parsed is not None and self._cred_scope() == scope_before:
                self.cache.set(ck, self.provider_id, cache_kind, parsed, headers=resp_headers, epoch=epoch)
        return parsed

    def _classify_http_error(self, code, body=''):
        low = (body or '').lower()
        if code == 401:
            return STATUS_INVALID, 'Credentials were rejected. Verify your API key or token.'
        if code == 403:
            if 'quota' in low or 'limit' in low:
                return STATUS_QUOTA, 'API quota exceeded. Check your provider quota settings.'
            return STATUS_DENIED, 'Permission denied. Ensure the required API is enabled and key restrictions allow it.'
        if code == 429:
            if 'quota' in low or 'day' in low:
                return STATUS_QUOTA, 'Daily API quota exceeded.'
            return STATUS_RATE, 'Rate limited by provider. Wait a moment and try again.'
        if code == 400 and ('key' in low or 'auth' in low or 'token' in low):
            return STATUS_INVALID, 'Invalid or missing credentials.'
        if 500 <= code < 600:
            return STATUS_UNAVAILABLE, f'Provider server returned HTTP {code}. Try again later.'
        return STATUS_UNAVAILABLE, f'Unexpected HTTP {code} from {self.name}.'

    def test_connection(self, cancel_event=None):
        raise NotImplementedError

    def lookup(self, title, authors, isbns, cancel_event=None, force_refresh=False):
        raise NotImplementedError

    def fetch_record(self, candidate, cancel_event=None, force_refresh=False):
        return candidate.record or MetadataRecord(title=candidate.title, authors=list(candidate.authors),
                                                  subjects=list(candidate.subjects), work_id=candidate.key)

    def fetch_subjects(self, candidate, cancel_event=None):
        rec = self.fetch_record(candidate, cancel_event=cancel_event)
        return list(rec.subjects)


# ---- Open Library
def _ol_desc(val):
    if isinstance(val, dict):
        return str(val.get('value') or '').strip()
    return str(val or '').strip()


def _ol_lang(langs):
    if not isinstance(langs, list) or not langs:
        return ''
    k = langs[0].get('key') if isinstance(langs[0], dict) else str(langs[0])
    code = str(k or '').rsplit('/', 1)[-1].lower()
    return {'eng': 'en', 'swe': 'sv', 'ger': 'de', 'deu': 'de', 'fre': 'fr', 'fra': 'fr', 'spa': 'es'}.get(code, code)


class OpenLibraryProvider(MetadataProvider):
    provider_id = 'openlibrary'
    name = 'Open Library'
    BASE = 'https://openlibrary.org'
    COVERS = 'https://covers.openlibrary.org/b'

    def test_connection(self, cancel_event=None):
        url = f'{self.BASE}/search.json?title=Dune&fields=key,title&limit=1'
        try:
            data = self._request_json(url, cancel_event=cancel_event, use_cache=False)
            if isinstance(data, dict) and 'docs' in data:
                return STATUS_OK, 'Open Library responded normally.'
            return STATUS_UNAVAILABLE, 'Unexpected response from Open Library.'
        except ProviderError as e:
            if e.error_kind == 'rate' or e.http_code == 429:
                return STATUS_RATE, self._redact(str(e))
            if e.error_kind == 'tls' or net_tls.is_tls_error(e):
                detail = net_tls.describe_tls_error(e)
                return STATUS_TLS, f'SSL/TLS certificate verification failed for Open Library: {detail}'
            if e.error_kind == 'network':
                return STATUS_NETWORK, 'Could not reach Open Library. Check your internet connection.'
            return STATUS_UNAVAILABLE, self._redact(str(e))

    def _work_json(self, work_key, cancel_event=None, force_refresh=False):
        if not work_key:
            return None
        key = work_key if work_key.startswith('/') else f'/works/{work_key}'
        return self._request_json(f'{self.BASE}{key}.json', cache_key=f'ol:work:{key}',
                                  cache_kind='work', cancel_event=cancel_event, force_refresh=force_refresh)

    def _editions_json(self, work_key, cancel_event=None, force_refresh=False):
        if not work_key:
            return []
        key = work_key if work_key.startswith('/') else f'/works/{work_key}'
        data = self._request_json(f'{self.BASE}{key}/editions.json?limit=12', cache_key=f'ol:eds:{key}',
                                  cache_kind='edition', cancel_event=cancel_event, force_refresh=force_refresh)
        return (data or {}).get('entries') or [] if isinstance(data, dict) else []

    def _build_record(self, work_data, ed_data=None, fallback_title='', fallback_authors=None,
                      fallback_subs=None, work_key='', edition_verified=False, extra_editions=None):
        wd = work_data if isinstance(work_data, dict) else {}
        ed = ed_data if isinstance(ed_data, dict) else {}
        title = wd.get('title') or ed.get('title') or fallback_title
        subs = []
        for s in list(wd.get('subjects') or []) + list(ed.get('subjects') or []) + list(fallback_subs or []):
            ss = str(s or '').strip()
            if ss and ss not in subs:
                subs.append(ss)
        desc = _ol_desc(wd.get('description')) or _ol_desc(ed.get('description'))
        isbn13 = next((normalize_isbn(x) for x in (ed.get('isbn_13') or []) if normalize_isbn(x)), '')
        isbn10 = next((normalize_isbn(x) for x in (ed.get('isbn_10') or []) if normalize_isbn(x)), '')
        pubs = ed.get('publishers') or []
        publisher = str(pubs[0]).strip() if pubs else ''
        pub_date = str(ed.get('publish_date') or wd.get('first_publish_date') or '').strip()
        lang = _ol_lang(ed.get('languages'))
        covers, editions = [], []

        def add_cover_id(cid, etitle='', efmt='', elang='', eisbn=''):
            if isinstance(cid, int) and cid > 0:
                covers.append(CoverCandidate(
                    url=f'{self.COVERS}/id/{cid}-L.jpg?default=false',
                    thumb_url=f'{self.COVERS}/id/{cid}-M.jpg?default=false',
                    provider_id=self.provider_id, source=self.name,
                    edition_title=etitle or title, edition_format=efmt, language=elang, isbn=eisbn,
                ))

        for cid in (ed.get('covers') or [])[:3]:
            add_cover_id(cid, ed.get('title') or title, str(ed.get('physical_format') or ''), lang, isbn13 or isbn10)
        for cid in (wd.get('covers') or [])[:4]:
            add_cover_id(cid, title)

        for entry in extra_editions or []:
            if not isinstance(entry, dict):
                continue
            e13 = next((normalize_isbn(x) for x in (entry.get('isbn_13') or []) if normalize_isbn(x)), '')
            e10 = next((normalize_isbn(x) for x in (entry.get('isbn_10') or []) if normalize_isbn(x)), '')
            ep = entry.get('publishers') or []
            elang = _ol_lang(entry.get('languages'))
            efmt = str(entry.get('physical_format') or '')
            ecid = (entry.get('covers') or [None])[0]
            ecurl = f'{self.COVERS}/id/{ecid}-L.jpg?default=false' if isinstance(ecid, int) and ecid > 0 else ''
            editions.append(EditionInfo(
                edition_id=entry.get('key') or '', title=entry.get('title') or title,
                isbn_10=e10, isbn_13=e13, publisher=str(ep[0]).strip() if ep else '',
                date=str(entry.get('publish_date') or ''), language=elang, edition_format=efmt,
                cover_url=ecurl, source=self.name, provider_id=self.provider_id,
            ))
            if isinstance(ecid, int) and ecid > 0:
                add_cover_id(ecid, entry.get('title') or title, efmt, elang, e13 or e10)

        rec = MetadataRecord(
            title=title, authors=list(fallback_authors or []), subjects=subs, description=desc,
            isbn_10=isbn10, isbn_13=isbn13, publisher=publisher, date=pub_date, language=lang,
            cover_url=covers[0].url if covers else '',
            work_id=work_key or wd.get('key') or '', edition_id=ed.get('key') or '',
            edition_verified=edition_verified,
            edition_label=str(ed.get('physical_format') or ('Matched ISBN edition' if edition_verified else '')),
            editions=editions, covers=deduplicate_covers(covers),
        )
        ed_tag = 'edition_verified' if edition_verified else 'edition_unverified'
        for k, val in rec.as_field_dict().items():
            if val:
                rec.field_sources[k] = (self.name, 'work' if k in WORK_FIELDS else ed_tag)
        if rec.subjects:
            rec.field_sources['tags'] = (self.name, 'work')
        if rec.cover_url:
            rec.field_sources['cover'] = (self.name, ed_tag if ed.get('covers') else 'work')
        return rec

    def fetch_record(self, candidate, cancel_event=None, force_refresh=False):
        if candidate.record is not None and not force_refresh:
            return candidate.record
        wd = self._work_json(candidate.key, cancel_event=cancel_event, force_refresh=force_refresh) if candidate.key else None
        eds = self._editions_json(candidate.key, cancel_event=cancel_event, force_refresh=force_refresh) if candidate.key else []
        return self._build_record(wd, fallback_title=candidate.title, fallback_authors=candidate.authors,
                                  fallback_subs=candidate.subjects, work_key=candidate.key,
                                  edition_verified=False, extra_editions=eds)

    def _lookup_isbn(self, isbn, title, authors, cancel_event=None, force_refresh=False):
        ed = self._request_json(f'{self.BASE}/isbn/{urllib.parse.quote(isbn)}.json',
                                cache_key=f'ol:isbn:{isbn}', cache_kind='edition',
                                cancel_event=cancel_event, force_refresh=force_refresh)
        if not isinstance(ed, dict):
            return None
        works = ed.get('works') or []
        work_key = works[0].get('key') if works and isinstance(works[0], dict) else ''
        wd = self._work_json(work_key, cancel_event=cancel_event, force_refresh=force_refresh) if work_key else None
        rec = self._build_record(wd, ed_data=ed, fallback_title=ed.get('title') or isbn,
                                 fallback_authors=authors, work_key=work_key, edition_verified=True)
        cand = Candidate(key=work_key, title=rec.title or isbn, authors=list(authors),
                         year=rec.date[:4] if rec.date else '', subjects=list(rec.subjects),
                         source=self.name, provider_id=self.provider_id, isbns=[isbn], record=rec)
        if title and rec.title and _title_match(title, rec.title)[1] < 0.45:
            return LookupResult(self.name, 'ambiguous', candidates=[cand], provider_id=self.provider_id,
                                subject_class='ambiguous',
                                message=f'ISBN {isbn} returned a different title; please confirm.')
        return LookupResult(self.name, 'ok', subjects=rec.subjects, matched=cand, record=rec,
                            provider_id=self.provider_id, message=f'Matched via ISBN {isbn}')

    def _lookup_title_author(self, title, authors, cancel_event=None, force_refresh=False):
        if not title:
            return LookupResult(self.name, 'not_found', provider_id=self.provider_id,
                                subject_class='not_found', message='No ISBN or title available for lookup.')
        params = {
            'title': title,
            'fields': 'key,title,author_name,subject,first_publish_year,edition_count,isbn,cover_i,publisher,language',
            'limit': '10',
        }
        if authors:
            params['author'] = normalize_author_query(authors[0])
        ck = f'ol:search:{_fold_text(title)}:{_fold_text(params.get("author", ""))}'
        data = self._request_json(f'{self.BASE}/search.json?{urllib.parse.urlencode(params)}',
                                  cache_key=ck, cache_kind='search', cancel_event=cancel_event, force_refresh=force_refresh)
        docs = (data or {}).get('docs') if isinstance(data, dict) else []
        if not docs and authors:
            params.pop('author')
            data = self._request_json(f'{self.BASE}/search.json?{urllib.parse.urlencode(params)}',
                                      cache_key=f'ol:search:{_fold_text(title)}:', cache_kind='search',
                                      cancel_event=cancel_event, force_refresh=force_refresh)
            docs = (data or {}).get('docs') if isinstance(data, dict) else []
        scored = []
        for d in docs or []:
            ct = d.get('title') or ''
            ca = d.get('author_name') or []
            exact_t, ts = _title_match(title, ct)
            as_ = _author_match(authors, ca)
            if ts < 0.55 or (authors and ca and as_ == 0.0):
                continue
            cand = Candidate(
                key=d.get('key') or '', title=ct, authors=list(ca),
                year=str(d.get('first_publish_year') or ''),
                subjects=[str(s).strip() for s in d.get('subject') or [] if str(s).strip()],
                source=self.name, provider_id=self.provider_id,
                edition_count=int(d.get('edition_count') or 0),
                isbns=[normalize_isbn(x) for x in (d.get('isbn') or [])[:6] if normalize_isbn(x)],
            )
            scored.append((exact_t, ts * 0.65 + as_ * 0.35, ts, as_, cand))
        if not scored:
            return LookupResult(self.name, 'not_found', provider_id=self.provider_id,
                                subject_class='not_found', message='No matching book found.')
        scored = _dedupe_candidates(scored)
        top_ex, top_score, top_ts, top_as, top = scored[0]
        close = [c for ex, sc, _, _, c in scored if sc >= top_score - 0.10 and ex == top_ex]
        if (top_ex or top_ts >= 0.85) and top_as >= 0.5 and len(close) == 1:
            rec = self.fetch_record(top, cancel_event=cancel_event, force_refresh=force_refresh)
            return LookupResult(self.name, 'ok', subjects=rec.subjects, matched=top, record=rec,
                                provider_id=self.provider_id, message='Matched by title and author')
        return LookupResult(self.name, 'ambiguous', candidates=[c for _, _, _, _, c in scored[:6]],
                            provider_id=self.provider_id, subject_class='ambiguous',
                            message='Multiple or uncertain matches; please choose the right book.')

    def lookup(self, title, authors, isbns, cancel_event=None, force_refresh=False):
        isbn_res = None
        for isbn in isbns or []:
            res = self._lookup_isbn(isbn, title, authors, cancel_event=cancel_event, force_refresh=force_refresh)
            if res is not None:
                if res.status != 'ok' or res.subjects:
                    return res
                isbn_res = isbn_res or res
        ta_res = self._lookup_title_author(title, authors, cancel_event=cancel_event, force_refresh=force_refresh)
        if isbn_res is not None and ta_res.status == 'ok' and ta_res.record:
            # Merge richer work fields from title+author search into verified ISBN record
            if not isbn_res.record.subjects and ta_res.record.subjects:
                isbn_res.record.subjects = list(ta_res.record.subjects)
                isbn_res.subjects = list(ta_res.record.subjects)
            if not isbn_res.record.description and ta_res.record.description:
                isbn_res.record.description = ta_res.record.description
            if ta_res.record.covers:
                isbn_res.record.covers = deduplicate_covers(isbn_res.record.covers + ta_res.record.covers)
            return isbn_res
        return isbn_res or ta_res


# ---- Google Books
class GoogleBooksProvider(MetadataProvider):
    provider_id = 'googlebooks'
    name = 'Google Books'
    BASE = 'https://www.googleapis.com/books/v1/volumes'

    def __init__(self, api_key='', timeout=10, min_interval=0.5, opener=None, cache=None):
        super().__init__(timeout=timeout, min_interval=min_interval, opener=opener, cache=cache)
        self._api_key = (api_key or '').strip()

    @property
    def api_key(self):
        return self._api_key

    @api_key.setter
    def api_key(self, value):
        new_val = (value or '').strip()
        with self._scope_lock:
            if new_val != self._api_key:
                self._api_key = new_val
                self.rotate_cred_scope()

    def _secret_values(self):
        return (self.api_key,) if self.api_key else ()

    def test_connection(self, cancel_event=None):
        params = {'q': 'isbn:9780140449136', 'maxResults': '1'}
        if self.api_key:
            params['key'] = self.api_key
        url = f'{self.BASE}?{urllib.parse.urlencode(params)}'
        req = urllib.request.Request(url, headers={'User-Agent': self.UA, 'Accept': 'application/json'})
        try:
            self._throttle(cancel_event)
            open_fn = self._opener or net_tls.build_https_opener(_SameOrigin()).open
            with open_fn(req, timeout=self.timeout) as resp:
                data = _json_response(resp)
            if isinstance(data, dict) and 'kind' in data:
                return STATUS_OK, 'Google Books responded normally.'
            return STATUS_UNAVAILABLE, 'Unexpected response from Google Books.'
        except urllib.error.HTTPError as e:
            body = ''
            try:
                body = e.read(400).decode('utf-8', 'replace')
            except Exception:
                pass
            st, msg = self._classify_http_error(e.code, body)
            if st == STATUS_QUOTA and not self.api_key:
                msg = 'Daily unauthenticated quota exceeded. Add a Google Books API key in Settings.'
            _LOG.warning('provider=%s op=test_connection category=http http=%d', self.provider_id, e.code)
            return st, self._redact(msg)
        except (net_tls.TLSConfigError, urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
            if net_tls.is_tls_error(e):
                detail = net_tls.describe_tls_error(e)
                _LOG.warning('provider=%s op=test_connection category=tls detail=%s', self.provider_id, detail)
                return STATUS_TLS, f'SSL/TLS certificate verification failed for Google Books: {detail}'
            _LOG.warning('provider=%s op=test_connection category=network error=%s', self.provider_id, type(e).__name__)
            return STATUS_NETWORK, 'Could not reach Google Books. Check your internet connection.'

    def _search(self, q, max_results=6, cancel_event=None, force_refresh=False):
        params = {'q': q, 'maxResults': str(max_results)}
        with self._scope_lock:
            scope = self._cred_scope()
            if self.api_key:
                params['key'] = self.api_key
        url = f'{self.BASE}?{urllib.parse.urlencode(params)}'
        ck = f'gb:search:{_fold_text(q)}:{max_results}'
        try:
            # RAM-only session cache strictly gated by HTTP Cache-Control / Expires headers (Google APIs ToS §5(e))
            data = self._request_json(url, cache_key=ck, cache_kind='search', request_scope=scope,
                                      cancel_event=cancel_event, force_refresh=force_refresh)
        except ProviderError as e:
            if '429' in str(e) and not self.api_key:
                raise ProviderError('Google Books: daily unauthenticated quota exceeded (add API key in Settings)') from e
            raise
        return (data or {}).get('items') or [] if isinstance(data, dict) else []

    def _item_to_record(self, item, edition_verified=False):
        vi = item.get('volumeInfo') or {}
        cats = [str(c).strip() for c in vi.get('categories') or [] if str(c).strip()]
        isbn13 = isbn10 = ''
        for ident in vi.get('industryIdentifiers') or []:
            t, v = ident.get('type'), normalize_isbn(ident.get('identifier'))
            if t == 'ISBN_13' and v:
                isbn13 = v
            elif t == 'ISBN_10' and v:
                isbn10 = v
        img_links = vi.get('imageLinks') or {}
        cover_url = ''
        thumb_url = ''
        for k in ('extraLarge', 'large', 'medium', 'thumbnail', 'smallThumbnail'):
            u = str(img_links.get(k) or '').strip()
            if u:
                u = re.sub(r'^http://', 'https://', u, flags=re.I)
                if not cover_url:
                    cover_url = u
                thumb_url = u
        covers = []
        if cover_url:
            covers.append(CoverCandidate(
                url=cover_url, thumb_url=thumb_url or cover_url, provider_id=self.provider_id, source=self.name,
                edition_title=vi.get('title') or '', language=vi.get('language') or '', isbn=isbn13 or isbn10,
            ))
        ed = EditionInfo(
            edition_id=item.get('id') or '', title=vi.get('title') or '', isbn_10=isbn10, isbn_13=isbn13,
            publisher=str(vi.get('publisher') or '').strip(), date=str(vi.get('publishedDate') or '').strip(),
            language=str(vi.get('language') or '').strip(), cover_url=cover_url,
            source=self.name, provider_id=self.provider_id,
        )
        rec = MetadataRecord(
            title=vi.get('title') or '', authors=list(vi.get('authors') or []), subjects=cats,
            description=str(vi.get('description') or '').strip(),
            isbn_10=isbn10, isbn_13=isbn13, publisher=ed.publisher, date=ed.date, language=ed.language,
            cover_url=cover_url, work_id=item.get('id') or '', edition_id=item.get('id') or '',
            edition_verified=edition_verified, editions=[ed], covers=covers,
        )
        ed_tag = 'edition_verified' if edition_verified else 'edition_unverified'
        for k, val in rec.as_field_dict().items():
            if val:
                rec.field_sources[k] = (self.name, 'work' if k in WORK_FIELDS else ed_tag)
        if cats:
            rec.field_sources['tags'] = (self.name, 'work')
        if cover_url:
            rec.field_sources['cover'] = (self.name, ed_tag)
        return rec

    def _item_to_candidate(self, item, edition_verified=False):
        rec = self._item_to_record(item, edition_verified=edition_verified)
        yr = rec.date[:4] if len(rec.date) >= 4 and rec.date[:4].isdigit() else rec.date
        return Candidate(
            key=rec.edition_id, title=rec.title, authors=list(rec.authors), year=yr,
            subjects=list(rec.subjects), source=self.name, provider_id=self.provider_id,
            isbns=[x for x in (rec.isbn_13, rec.isbn_10) if x], record=rec,
        )

    def lookup(self, title, authors, isbns, cancel_event=None, force_refresh=False):
        for isbn in isbns or []:
            items = self._search(f'isbn:{isbn}', max_results=3, cancel_event=cancel_event, force_refresh=force_refresh)
            if items:
                cand = self._item_to_candidate(items[0], edition_verified=True)
                if title and cand.title and _title_match(title, cand.title)[1] < 0.45:
                    return LookupResult(self.name, 'ambiguous', candidates=[cand], provider_id=self.provider_id,
                                        subject_class='ambiguous',
                                        message=f'ISBN {isbn} returned a different title; please confirm.')
                return LookupResult(self.name, 'ok', subjects=cand.subjects, matched=cand, record=cand.record,
                                    provider_id=self.provider_id, message=f'Matched via ISBN {isbn}')
        if not title:
            return LookupResult(self.name, 'not_found', provider_id=self.provider_id,
                                subject_class='not_found', message='No ISBN or title available for lookup.')
        q = f'intitle:{title}'
        if authors:
            q += f' inauthor:{normalize_author_query(authors[0])}'
        items = self._search(q, max_results=8, cancel_event=cancel_event, force_refresh=force_refresh)
        if not items and authors:
            items = self._search(f'intitle:{title}', max_results=8, cancel_event=cancel_event, force_refresh=force_refresh)
        scored = []
        for it in items:
            cand = self._item_to_candidate(it, edition_verified=False)
            exact_t, ts = _title_match(title, cand.title)
            as_ = _author_match(authors, cand.authors)
            if ts < 0.55 or (authors and cand.authors and as_ == 0.0):
                continue
            scored.append((exact_t, ts * 0.65 + as_ * 0.35, ts, as_, cand))
        if not scored:
            return LookupResult(self.name, 'not_found', provider_id=self.provider_id,
                                subject_class='not_found', message='No matching book found.')
        scored = _dedupe_candidates(scored)
        top_ex, top_score, top_ts, top_as, top = scored[0]
        close = [c for ex, sc, _, _, c in scored if sc >= top_score - 0.10 and ex == top_ex]
        if (top_ex or top_ts >= 0.85) and top_as >= 0.5 and len(close) == 1:
            return LookupResult(self.name, 'ok', subjects=top.subjects, matched=top, record=top.record,
                                provider_id=self.provider_id, message='Matched by title and author')
        return LookupResult(self.name, 'ambiguous', candidates=[c for _, _, _, _, c in scored[:6]],
                            provider_id=self.provider_id, subject_class='ambiguous',
                            message='Multiple or uncertain matches; please choose the right book.')


# ---- Hardcover
def _parse_hardcover_tags(cached_tags):
    out, seen = [], set()

    def add(v):
        s = str(v or '').strip()
        if s and s.casefold() not in seen:
            seen.add(s.casefold())
            out.append(s)

    if isinstance(cached_tags, dict):
        buckets = [('Genre', cached_tags.get('Genre'))] + [(k, v) for k, v in cached_tags.items() if k != 'Genre']
        for _, items in buckets:
            if isinstance(items, list):
                for it in items:
                    add(it.get('tag') if isinstance(it, dict) else it)
    elif isinstance(cached_tags, list):
        for it in cached_tags:
            add(it.get('tag') if isinstance(it, dict) else it)
    return out


def _parse_hardcover_authors(cached_contributors):
    out = []
    if isinstance(cached_contributors, list):
        for c in cached_contributors:
            if isinstance(c, dict):
                a = c.get('author') or {}
                name = a.get('name') if isinstance(a, dict) else c.get('name')
                if name:
                    out.append(str(name).strip())
            elif isinstance(c, str) and c.strip():
                out.append(c.strip())
    return out


def _hc_image_url(obj):
    if isinstance(obj, dict):
        u = str(obj.get('url') or '').strip()
        return u if u.startswith('https://') else ''
    return ''


class HardcoverProvider(MetadataProvider):
    provider_id = 'hardcover'
    name = 'Hardcover'
    ENDPOINT = 'https://api.hardcover.app/v1/graphql'

    _BOOK_FIELDS_FULL = (
        'id title description release_date cached_tags cached_contributors cached_image '
        'book_series { position series { name } } '
        'editions(limit: 12) { id title isbn_10 isbn_13 asin release_date edition_format cached_image '
        '  publisher { name } language { code2 language } }'
    )
    _BOOK_FIELDS_MIN = 'id title description release_date cached_tags cached_contributors cached_image'

    def __init__(self, api_token='', timeout=10, min_interval=0.6, opener=None, cache=None):
        super().__init__(timeout=timeout, min_interval=min_interval, opener=opener, cache=cache)
        self._api_token = (api_token or '').strip()

    @property
    def api_token(self):
        return self._api_token

    @api_token.setter
    def api_token(self, value):
        new_val = (value or '').strip()
        with self._scope_lock:
            if new_val != self._api_token:
                self._api_token = new_val
                self.rotate_cred_scope()

    def _secret_values(self):
        return (self.api_token,) if self.api_token else ()

    def test_connection(self, cancel_event=None):
        if not self.api_token:
            return STATUS_AUTH_REQ, 'Enter your Hardcover API token first.'
        auth = self.api_token if self.api_token.lower().startswith('bearer ') else f'Bearer {self.api_token}'
        body = json.dumps({'query': '{ books(limit: 1) { id } }'}).encode('utf-8')
        req = urllib.request.Request(
            self.ENDPOINT, data=body,
            headers={'User-Agent': self.UA, 'Accept': 'application/json',
                     'Authorization': auth, 'Content-Type': 'application/json'},
        )
        try:
            self._throttle(cancel_event)
            open_fn = self._opener or net_tls.build_https_opener(_SameOrigin()).open
            with open_fn(req, timeout=self.timeout) as resp:
                data = _json_response(resp)
            if isinstance(data, dict) and data.get('errors'):
                err = self._redact(str(data['errors'][0].get('message', 'GraphQL error')))
                if 'auth' in err.lower() or 'token' in err.lower() or 'unauthor' in err.lower():
                    return STATUS_INVALID, 'Hardcover rejected the API token.'
                return STATUS_UNAVAILABLE, f'Hardcover error: {err}'
            if isinstance(data, dict) and 'data' in data:
                return STATUS_OK, 'Hardcover responded normally.'
            return STATUS_UNAVAILABLE, 'Unexpected response from Hardcover.'
        except urllib.error.HTTPError as e:
            ebody = ''
            try:
                ebody = e.read(400).decode('utf-8', 'replace')
            except Exception:
                pass
            st, msg = self._classify_http_error(e.code, ebody)
            _LOG.warning('provider=%s op=test_connection category=http http=%d', self.provider_id, e.code)
            return st, self._redact(msg)
        except (net_tls.TLSConfigError, urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
            if net_tls.is_tls_error(e):
                detail = net_tls.describe_tls_error(e)
                _LOG.warning('provider=%s op=test_connection category=tls detail=%s', self.provider_id, detail)
                return STATUS_TLS, f'SSL/TLS certificate verification failed for Hardcover: {detail}'
            _LOG.warning('provider=%s op=test_connection category=network error=%s', self.provider_id, type(e).__name__)
            return STATUS_NETWORK, 'Could not reach Hardcover. Check your internet connection.'

    def _gql(self, query, variables, cache_key, cache_kind='search', cancel_event=None, force_refresh=False):
        with self._scope_lock:
            token = self.api_token
            scope = self._cred_scope()
            if not token:
                raise ProviderError('Hardcover: API token required (configure in Settings)')
            auth = token if token.lower().startswith('bearer ') else f'Bearer {token}'
        body = json.dumps({'query': query, 'variables': variables}).encode('utf-8')
        data = self._request_json(
            self.ENDPOINT, data=body,
            headers={'Authorization': auth, 'Content-Type': 'application/json'},
            cache_key=f'hc:{cache_key}', cache_kind=cache_kind, request_scope=scope,
            cancel_event=cancel_event, force_refresh=force_refresh,
        )
        if not isinstance(data, dict):
            return {}
        if data.get('errors'):
            msg = self._redact(str(data['errors'][0].get('message', 'GraphQL error')))
            raise ProviderError(f'Hardcover: {msg}')
        return data.get('data') or {}

    def _book_to_record(self, bk, matched_isbn='', edition_verified=False):
        rel = str(bk.get('release_date') or '').strip()
        series_name, series_idx = '', ''
        bs = bk.get('book_series') or []
        if isinstance(bs, list) and bs and isinstance(bs[0], dict):
            ser = bs[0].get('series') or {}
            series_name = str(ser.get('name') or '').strip()
            pos = bs[0].get('position')
            if pos is not None and str(pos).strip():
                series_idx = str(int(pos)) if isinstance(pos, float) and pos.is_integer() else str(pos).strip()
        editions, covers = [], []
        work_cover = _hc_image_url(bk.get('cached_image'))
        if work_cover:
            covers.append(CoverCandidate(
                url=work_cover, thumb_url=work_cover, provider_id=self.provider_id, source=self.name,
                edition_title=bk.get('title') or '',
            ))
        matched_ed = None
        for ed in bk.get('editions') or []:
            if not isinstance(ed, dict):
                continue
            e13 = normalize_isbn(ed.get('isbn_13'))
            e10 = normalize_isbn(ed.get('isbn_10'))
            pub = (ed.get('publisher') or {}).get('name') if isinstance(ed.get('publisher'), dict) else ''
            lang_obj = ed.get('language') if isinstance(ed.get('language'), dict) else {}
            lang = str(lang_obj.get('code2') or lang_obj.get('language') or '').strip()
            ecover = _hc_image_url(ed.get('cached_image'))
            ei = EditionInfo(
                edition_id=str(ed.get('id') or ''), title=ed.get('title') or bk.get('title') or '',
                isbn_10=e10, isbn_13=e13, asin=str(ed.get('asin') or '').strip(),
                publisher=str(pub or '').strip(), date=str(ed.get('release_date') or '').strip(),
                language=lang, edition_format=str(ed.get('edition_format') or '').strip(),
                cover_url=ecover, source=self.name, provider_id=self.provider_id,
            )
            editions.append(ei)
            if ecover:
                covers.append(CoverCandidate(
                    url=ecover, thumb_url=ecover, provider_id=self.provider_id, source=self.name,
                    edition_title=ei.title, edition_format=ei.edition_format, language=ei.language,
                    isbn=ei.best_isbn(),
                ))
            if matched_isbn and matched_isbn in (e13, e10):
                matched_ed = ei

        if matched_ed is None and len(editions) == 1:
            matched_ed = editions[0]

        rec = MetadataRecord(
            title=bk.get('title') or '',
            authors=_parse_hardcover_authors(bk.get('cached_contributors')),
            subjects=_parse_hardcover_tags(bk.get('cached_tags')),
            description=str(bk.get('description') or '').strip(),
            series=series_name, series_index=series_idx,
            isbn_10=matched_ed.isbn_10 if matched_ed else '',
            isbn_13=matched_ed.isbn_13 if matched_ed else '',
            asin=matched_ed.asin if matched_ed else '',
            publisher=matched_ed.publisher if matched_ed else '',
            date=(matched_ed.date if matched_ed and matched_ed.date else rel),
            language=matched_ed.language if matched_ed else '',
            cover_url=(matched_ed.cover_url if matched_ed and matched_ed.cover_url else work_cover),
            work_id=str(bk.get('id') or ''),
            edition_id=matched_ed.edition_id if matched_ed else '',
            edition_verified=edition_verified,
            edition_label=matched_ed.edition_format if matched_ed else '',
            editions=editions, covers=deduplicate_covers(covers),
        )
        ed_tag = 'edition_verified' if edition_verified else 'edition_unverified'
        for k, val in rec.as_field_dict().items():
            if val:
                rec.field_sources[k] = (self.name, 'work' if k in WORK_FIELDS else ed_tag)
        if rec.subjects:
            rec.field_sources['tags'] = (self.name, 'work')
        if rec.cover_url:
            rec.field_sources['cover'] = (self.name, ed_tag if (matched_ed and matched_ed.cover_url) else 'work')
        return rec

    def _fetch_book_by_id(self, book_id, cancel_event=None, force_refresh=False):
        q = f'query ($id: Int!) {{ books(where: {{id: {{_eq: $id}}}}, limit: 1) {{ {self._BOOK_FIELDS_FULL} }} }}'
        try:
            data = self._gql(q, {'id': int(book_id)}, f'work:{book_id}', cache_kind='work',
                             cancel_event=cancel_event, force_refresh=force_refresh)
        except ProviderError:
            q_min = f'query ($id: Int!) {{ books(where: {{id: {{_eq: $id}}}}, limit: 1) {{ {self._BOOK_FIELDS_MIN} }} }}'
            data = self._gql(q_min, {'id': int(book_id)}, f'work_min:{book_id}', cache_kind='work',
                             cancel_event=cancel_event, force_refresh=force_refresh)
        bks = data.get('books') or []
        return bks[0] if bks else None

    def fetch_record(self, candidate, cancel_event=None, force_refresh=False):
        if candidate.record is not None and not force_refresh:
            return candidate.record
        if candidate.key and str(candidate.key).isdigit():
            bk = self._fetch_book_by_id(int(candidate.key), cancel_event=cancel_event, force_refresh=force_refresh)
            if bk:
                rec = self._book_to_record(bk, edition_verified=False)
                if not rec.subjects and candidate.subjects:
                    rec.subjects = list(candidate.subjects)
                return rec
        return MetadataRecord(title=candidate.title, authors=list(candidate.authors),
                              subjects=list(candidate.subjects), work_id=candidate.key)

    def lookup(self, title, authors, isbns, cancel_event=None, force_refresh=False):
        if not self.api_token:
            raise ProviderError('Hardcover: API token required (configure in Settings)')
        q_isbn = (
            'query ($isbn: String!) {'
            ' editions(where: {_or: [{isbn_13: {_eq: $isbn}}, {isbn_10: {_eq: $isbn}}]}, limit: 3) {'
            f'  book {{ {self._BOOK_FIELDS_FULL} }}'
            ' } }'
        )
        for isbn in isbns or []:
            try:
                data = self._gql(q_isbn, {'isbn': isbn}, f'isbn:{isbn}', cache_kind='edition',
                                 cancel_event=cancel_event, force_refresh=force_refresh)
            except ProviderError:
                q_min = (
                    'query ($isbn: String!) {'
                    ' editions(where: {_or: [{isbn_13: {_eq: $isbn}}, {isbn_10: {_eq: $isbn}}]}, limit: 3) {'
                    f'  book {{ {self._BOOK_FIELDS_MIN} }}'
                    ' } }'
                )
                data = self._gql(q_min, {'isbn': isbn}, f'isbn_min:{isbn}', cache_kind='edition',
                                 cancel_event=cancel_event, force_refresh=force_refresh)
            eds = [e.get('book') for e in (data.get('editions') or []) if isinstance(e, dict) and e.get('book')]
            if eds:
                rec = self._book_to_record(eds[0], matched_isbn=isbn, edition_verified=True)
                cand = Candidate(key=rec.work_id, title=rec.title, authors=list(rec.authors),
                                 year=rec.date[:4] if rec.date else '', subjects=list(rec.subjects),
                                 source=self.name, provider_id=self.provider_id, isbns=[isbn], record=rec)
                if title and rec.title and _title_match(title, rec.title)[1] < 0.45:
                    return LookupResult(self.name, 'ambiguous', candidates=[cand], provider_id=self.provider_id,
                                        subject_class='ambiguous',
                                        message=f'ISBN {isbn} returned a different title; please confirm.')
                return LookupResult(self.name, 'ok', subjects=rec.subjects, matched=cand, record=rec,
                                    provider_id=self.provider_id, message=f'Matched via ISBN {isbn}')
        if not title:
            return LookupResult(self.name, 'not_found', provider_id=self.provider_id,
                                subject_class='not_found', message='No ISBN or title available for lookup.')
        q_str = f'{title} {normalize_author_query(authors[0])}'.strip() if authors else title
        q_search = 'query ($q: String!) { search(query: $q, query_type: "Book", per_page: 8, page: 1) { results } }'
        data = self._gql(q_search, {'q': q_str}, f'search:{_fold_text(q_str)}', cache_kind='search',
                         cancel_event=cancel_event, force_refresh=force_refresh)
        raw_res = (data.get('search') or {}).get('results') or {}
        hits = raw_res.get('hits') if isinstance(raw_res, dict) else []
        scored = []
        for h in hits or []:
            doc = h.get('document') if isinstance(h, dict) else None
            if not isinstance(doc, dict):
                continue
            ct = doc.get('title') or ''
            ca = list(doc.get('author_names') or [])
            exact_t, ts = _title_match(title, ct)
            as_ = _author_match(authors, ca)
            if ts < 0.55 or (authors and ca and as_ == 0.0):
                continue
            genres = [str(g).strip() for g in (doc.get('genres') or []) if str(g).strip()]
            cand = Candidate(
                key=str(doc.get('id') or ''), title=ct, authors=ca,
                year=str(doc.get('release_year') or ''), subjects=genres,
                source=self.name, provider_id=self.provider_id,
            )
            scored.append((exact_t, ts * 0.65 + as_ * 0.35, ts, as_, cand))
        if not scored:
            return LookupResult(self.name, 'not_found', provider_id=self.provider_id,
                                subject_class='not_found', message='No matching book found.')
        scored = _dedupe_candidates(scored)
        top_ex, top_score, top_ts, top_as, top = scored[0]
        close = [c for ex, sc, _, _, c in scored if sc >= top_score - 0.10 and ex == top_ex]
        if (top_ex or top_ts >= 0.85) and top_as >= 0.5 and len(close) == 1:
            rec = self.fetch_record(top, cancel_event=cancel_event, force_refresh=force_refresh)
            return LookupResult(self.name, 'ok', subjects=rec.subjects, matched=top, record=rec,
                                provider_id=self.provider_id, message='Matched by title and author')
        return LookupResult(self.name, 'ambiguous', candidates=[c for _, _, _, _, c in scored[:6]],
                            provider_id=self.provider_id, subject_class='ambiguous',
                            message='Multiple or uncertain matches; please choose the right book.')


# ---- Record merging & policy engine
def merge_records(primary, secondary):
    """Merge missing work/edition fields, subjects, editions, and covers from secondary into primary."""
    if primary is None:
        return copy.deepcopy(secondary)
    if secondary is None:
        return primary
    out = copy.deepcopy(primary)
    for k in ('title', 'description', 'series', 'series_index', 'publisher', 'date', 'language', 'asin', 'cover_url'):
        if not getattr(out, k) and getattr(secondary, k):
            setattr(out, k, getattr(secondary, k))
            if k in secondary.field_sources:
                out.field_sources[k] = secondary.field_sources[k]
    if not out.authors and secondary.authors:
        out.authors = list(secondary.authors)
        if 'authors' in secondary.field_sources:
            out.field_sources['authors'] = secondary.field_sources['authors']
    if not out.isbn_13 and secondary.isbn_13:
        out.isbn_13 = secondary.isbn_13
    if not out.isbn_10 and secondary.isbn_10:
        out.isbn_10 = secondary.isbn_10
    if (out.isbn_13 or out.isbn_10) and 'isbn' not in out.field_sources and 'isbn' in secondary.field_sources:
        out.field_sources['isbn'] = secondary.field_sources['isbn']
    if secondary.edition_verified and not out.edition_verified:
        out.edition_verified = True
    seen_s = {s.casefold() for s in out.subjects}
    for s in secondary.subjects:
        if s.casefold() not in seen_s:
            seen_s.add(s.casefold())
            out.subjects.append(s)
    if out.subjects and 'tags' not in out.field_sources and 'tags' in secondary.field_sources:
        out.field_sources['tags'] = secondary.field_sources['tags']
    seen_ed = {(e.provider_id, e.edition_id, e.best_isbn()) for e in out.editions}
    for e in secondary.editions:
        ek = (e.provider_id, e.edition_id, e.best_isbn())
        if ek not in seen_ed:
            seen_ed.add(ek)
            out.editions.append(e)
    out.covers = deduplicate_covers(out.covers + secondary.covers)
    return out


def plan_metadata_updates(fields, record, catalog, policies=None, options=None, manual_fields=None,
                          selected_fields=None):
    """Apply per-field update policies against a MetadataRecord without mutating fields.

    Returns {
        'auto': {field: new_value},
        'suggest': {field: {'value': new_value, 'source': str, 'match_kind': str}},
        'matched_genres': [...],
        'unmatched_subjects': [...],
        'sources': {field: (provider, match_kind)},
    }.
    """
    pol = dict(DEFAULT_METADATA_POLICIES)
    if policies:
        pol.update(policies)
    opts = options or {}
    manual = set(manual_fields or ())
    preserve_manual = bool(opts.get('preserve_manual_edits', True))
    auto_apply = bool(opts.get('auto_apply_metadata', False)) and not bool(opts.get('require_manual_approval', True))
    auto_parents = bool(opts.get('auto_select_parent_genres', False))
    allowed = set(selected_fields) if selected_fields is not None else set(POLICY_FIELDS)

    auto, suggest, sources = {}, {}, {}
    if record is None:
        return {'auto': auto, 'suggest': suggest, 'matched_genres': [], 'unmatched_subjects': [], 'sources': sources}

    matched_g, unmatched_s = catalog.match_subjects(record.subjects)
    if auto_parents and matched_g:
        matched_g = catalog.expand_with_parents(matched_g)

    def place(k, new_val, mode, is_edition=False):
        if not new_val:
            return
        cur = fields.get(k)
        if new_val == cur:
            return
        src_name, match_kind = record.field_sources.get(k, ('Online', 'edition_verified' if record.edition_verified else 'work'))
        if is_edition and not record.edition_verified:
            match_kind = 'edition_unverified'
        sources[k] = (src_name, match_kind)
        if preserve_manual and k in manual:
            suggest[k] = {'value': new_val, 'source': src_name, 'match_kind': match_kind}
            return
        # Edition-specific fields require verified edition before automatic application
        can_auto = auto_apply and (not is_edition or record.edition_verified)
        if mode == 'suggest':
            suggest[k] = {'value': new_val, 'source': src_name, 'match_kind': match_kind}
        elif mode == 'fill':
            if not cur:
                if can_auto:
                    auto[k] = new_val
                else:
                    suggest[k] = {'value': new_val, 'source': src_name, 'match_kind': match_kind}
        elif mode == 'replace':
            if can_auto:
                auto[k] = new_val
            else:
                suggest[k] = {'value': new_val, 'source': src_name, 'match_kind': match_kind}
        elif mode == 'merge' and k == 'tags':
            cur_list = list(cur or [])
            cur_cf = {x.casefold() for x in cur_list}
            merged = list(cur_list) + [g for g in new_val if g.casefold() not in cur_cf]
            if merged != cur_list:
                if can_auto:
                    auto[k] = merged
                else:
                    suggest[k] = {'value': merged, 'source': src_name, 'match_kind': match_kind}

    if 'tags' in allowed and pol.get('tags', 'merge') != 'keep' and matched_g:
        place('tags', matched_g, pol.get('tags', 'merge'), is_edition=False)

    rec_map = record.as_field_dict()
    for k in ('title', 'authors', 'description', 'series', 'series_index', 'publisher', 'date', 'language', 'isbn', 'asin'):
        if k not in allowed:
            continue
        mode = pol.get(k, 'keep')
        if mode == 'keep':
            continue
        val = rec_map.get(k)
        if not val:
            continue
        place(k, val, mode, is_edition=(k in EDITION_FIELDS))

    return {
        'auto': auto,
        'suggest': suggest,
        'matched_genres': matched_g,
        'unmatched_subjects': unmatched_s,
        'sources': sources,
    }


# ---- Multi-provider coordinator
class ProviderManager:
    """Coordinates Hardcover, Open Library, and Google Books with caching, policies, and cover discovery."""
    def __init__(self, settings=None, providers=None, cred_store=None, cache=None):
        self.providers = providers or {}
        self.cred_store = cred_store
        self.cache = cache
        self.order = ['hardcover', 'openlibrary', 'googlebooks']
        self.enabled = {'openlibrary': True, 'googlebooks': False, 'hardcover': False}
        self.last_status = {}
        if not providers:
            self.configure(settings or {})

    def configure(self, settings):
        self.order = [p for p in settings.get('providers', ['hardcover', 'openlibrary', 'googlebooks']) if p in PROVIDER_LABELS]
        for p in PROVIDER_LABELS:
            if p not in self.order:
                self.order.append(p)
        en = settings.get('enabled_providers') or {}
        self.enabled = {p: bool(en.get(p, p == 'openlibrary')) for p in PROVIDER_LABELS}
        self.sync_credentials()

    def sync_credentials(self):
        gb_key, hc_tok = '', ''
        if self.cred_store is not None and not self.cred_store.is_locked:
            gb_key = self.cred_store.get('googlebooks')
            hc_tok = self.cred_store.get('hardcover')
        if 'openlibrary' not in self.providers:
            self.providers['openlibrary'] = OpenLibraryProvider(cache=self.cache)
        else:
            self.providers['openlibrary'].cache = self.cache
        if 'googlebooks' not in self.providers or getattr(self.providers['googlebooks'], 'api_key', None) != gb_key:
            if 'googlebooks' in self.providers and self.cache is not None:
                self.providers['googlebooks'].rotate_cred_scope()
                self.cache.clear_provider('googlebooks')
            self.providers['googlebooks'] = GoogleBooksProvider(api_key=gb_key, cache=self.cache)
        else:
            self.providers['googlebooks'].cache = self.cache
        if 'hardcover' not in self.providers or getattr(self.providers['hardcover'], 'api_token', None) != hc_tok:
            if 'hardcover' in self.providers and self.cache is not None:
                self.providers['hardcover'].rotate_cred_scope()
                self.cache.clear_provider('hardcover')
            self.providers['hardcover'] = HardcoverProvider(api_token=hc_tok, cache=self.cache)
        else:
            self.providers['hardcover'].cache = self.cache

    def clear_runtime_credentials(self):
        if 'googlebooks' in self.providers:
            self.providers['googlebooks'].api_key = ''
        if 'hardcover' in self.providers:
            self.providers['hardcover'].api_token = ''
        if self.cache is not None:
            self.cache.clear_provider('googlebooks')
            self.cache.clear_provider('hardcover')
        self.last_status.pop('googlebooks', None)
        self.last_status.pop('hardcover', None)

    def needs_unlock(self):
        if self.cred_store is None or not self.cred_store.is_locked:
            return False
        return any(self.enabled.get(pid) for pid in ('googlebooks', 'hardcover'))

    def provider_status(self, pid):
        if not self.enabled.get(pid):
            return STATUS_DISABLED
        if pid in self.last_status:
            return self.last_status[pid][0]
        if pid == 'openlibrary':
            return STATUS_READY
        if self.cred_store is not None and self.cred_store.is_locked:
            return STATUS_LOCKED
        key = self.cred_store.get(pid) if self.cred_store is not None else ''
        return STATUS_READY if key else STATUS_NOT_CONFIGURED

    def test_connection(self, pid, cancel_event=None, override_secret=None):
        if pid not in self.providers:
            return STATUS_UNAVAILABLE, 'Unknown provider.'
        if pid in ('googlebooks', 'hardcover') and override_secret is None and self.cred_store and self.cred_store.is_locked:
            return STATUS_LOCKED, 'Unlock credentials before testing this provider.'
        prov = self.providers[pid]
        if override_secret is not None:
            if pid == 'googlebooks':
                prov = GoogleBooksProvider(api_key=override_secret, cache=self.cache)
            elif pid == 'hardcover':
                prov = HardcoverProvider(api_token=override_secret, cache=self.cache)
        st, detail = prov.test_connection(cancel_event=cancel_event)
        self.last_status[pid] = (st, detail)
        return st, detail

    def active_providers(self):
        return [self.providers[pid] for pid in self.order if self.enabled.get(pid) and pid in self.providers]

    def lookup(self, title, authors, isbns, cancel_event=None, catalog=None,
               strategy='preferred_fallback', force_refresh=False, wanted_fields=None):
        """Query enabled providers using configured strategy without stopping on generic-only subjects."""
        active = self.active_providers()
        if not active:
            raise ProviderError('No metadata providers are enabled (check Settings).')
        merged_rec = None
        first_amb = None
        sources_used, diagnostics, errors = [], [], []
        best_subj_class = 'not_found'
        rank_cls = {'not_found': 0, 'no_subjects': 1, 'generic_only': 2, 'unmatched_only': 3, 'useful_genres': 4}

        def record_has_all_wanted(rec):
            if rec is None:
                return False
            if catalog is not None:
                cls, _, _ = catalog.classify_subjects(rec.subjects)
                if cls != 'useful_genres':
                    return False
            elif not rec.subjects:
                return False
            if wanted_fields:
                rmap = rec.as_field_dict()
                for f in wanted_fields:
                    if f == 'cover' and not rec.cover_url:
                        return False
                    if f in rmap and not rmap[f]:
                        return False
            return True

        for prov in active:
            if cancel_event is not None and cancel_event.is_set():
                raise LookupCancelled()
            if prov.provider_id == 'hardcover' and self.cred_store and self.cred_store.is_locked:
                diagnostics.append('Hardcover: skipped (credentials locked)')
                continue
            try:
                res = prov.lookup(title, authors, isbns, cancel_event=cancel_event, force_refresh=force_refresh)
            except LookupCancelled:
                raise
            except (ProviderError, CredentialsLockedError) as e:
                err_txt = redact_secrets(str(e), self.cred_store.all_secrets() if self.cred_store else ())
                errors.append(err_txt)
                diagnostics.append(f'{prov.name}: error — {err_txt}')
                continue

            if res.status == 'ok':
                rec = res.record or MetadataRecord(title=title, authors=list(authors or []), subjects=list(res.subjects))
                if catalog is not None:
                    cls, mg, _ = catalog.classify_subjects(rec.subjects)
                else:
                    cls = 'useful_genres' if rec.subjects else 'no_subjects'
                diagnostics.append(f'{prov.name}: {res.message} ({cls})')
                if rank_cls.get(cls, 0) > rank_cls.get(best_subj_class, 0):
                    best_subj_class = cls
                has_useful = (cls == 'useful_genres') or bool(rec.description or rec.series or rec.cover_url or rec.publisher or rec.best_isbn())
                if merged_rec is None:
                    merged_rec = copy.deepcopy(rec)
                    if has_useful:
                        sources_used.append(prov.name)
                else:
                    if not sources_used and has_useful:
                        merged_rec = merge_records(rec, merged_rec)
                        sources_used.append(prov.name)
                    else:
                        merged_rec = merge_records(merged_rec, rec)
                        if has_useful:
                            sources_used.append(prov.name)
                if strategy == 'first_useful' and cls == 'useful_genres':
                    return LookupResult(
                        prov.name, 'ok', subjects=merged_rec.subjects, matched=res.matched,
                        record=merged_rec, subject_class=cls, diagnostics=diagnostics,
                        message=res.message, provider_id=prov.provider_id,
                    )
                if strategy == 'preferred_fallback' and record_has_all_wanted(merged_rec):
                    break
            elif res.status == 'ambiguous':
                diagnostics.append(f'{prov.name}: ambiguous ({len(res.candidates)} candidates)')
                if first_amb is None:
                    first_amb = res
            else:
                diagnostics.append(f'{prov.name}: not found')

        if merged_rec is not None:
            if catalog is not None:
                best_subj_class, _, _ = catalog.classify_subjects(merged_rec.subjects)
            src_label = ' + '.join(dict.fromkeys(sources_used)) if sources_used else active[0].name
            return LookupResult(
                src_label, 'ok', subjects=merged_rec.subjects, record=merged_rec,
                subject_class=best_subj_class, diagnostics=diagnostics,
                message=f'Matched via {src_label}',
                provider_id=active[0].provider_id,
            )
        if first_amb is not None:
            first_amb.diagnostics = diagnostics
            return first_amb
        if errors:
            raise ProviderError('; '.join(errors))
        return LookupResult(active[0].name, 'not_found', subject_class='not_found',
                            diagnostics=diagnostics, provider_id=active[0].provider_id,
                            message='No matching book found.')

    def discover_covers(self, title, authors, isbns, original_cover_bytes=None, cancel_event=None, force_refresh=False):
        """Discover candidate covers from the current EPUB plus all enabled providers."""
        covers = []
        if original_cover_bytes:
            try:
                raw, w, h, _, sha, dh = validate_and_inspect_cover(original_cover_bytes, convert_webp=False)
                covers.append(CoverCandidate(
                    provider_id='epub', source='Current EPUB', edition_title='Original EPUB cover',
                    width=w, height=h, file_size=len(raw), is_original=True,
                    raw_bytes=original_cover_bytes, sha256=sha, dhash=dh,
                ))
            except CoverError:
                pass
        try:
            res = self.lookup(title, authors, isbns, cancel_event=cancel_event,
                              strategy='merge_all', force_refresh=force_refresh)
            if res.status == 'ok' and res.record:
                covers.extend(res.record.covers)
        except (ProviderError, LookupCancelled):
            pass
        return deduplicate_covers(covers)

    def fetch_record(self, candidate, cancel_event=None, force_refresh=False):
        prov = self.providers.get(candidate.provider_id)
        if prov is None:
            return candidate.record or MetadataRecord(title=candidate.title, authors=list(candidate.authors),
                                                      subjects=list(candidate.subjects))
        return prov.fetch_record(candidate, cancel_event=cancel_event, force_refresh=force_refresh)

    def fetch_subjects(self, candidate, cancel_event=None):
        return self.fetch_record(candidate, cancel_event=cancel_event).subjects
