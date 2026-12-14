import io, json, sys, threading, urllib.error
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import renamer
from epub_metadata import Book
from genres import GenreCatalog
from providers import (GoogleBooksProvider, HardcoverProvider, LookupCancelled, OpenLibraryProvider, ProviderError,
                       ProviderManager, normalize_author_query)


class FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def make_opener(routes, calls=None):
    def opener(req, timeout=10):
        url = req.full_url if hasattr(req, 'full_url') else str(req)
        hdrs = dict(req.header_items()) if hasattr(req, 'header_items') else {}
        body = req.data.decode('utf-8') if getattr(req, 'data', None) else ''
        if calls is not None:
            calls.append((url, hdrs, body))
        for pat, val in routes.items():
            if pat in url or (body and pat in body):
                if isinstance(val, Exception):
                    raise val
                return FakeResp(json.dumps(val).encode('utf-8'))
        raise urllib.error.HTTPError(url, 404, 'Not Found', {}, None)
    return opener


def test_open_library_dedupes_duplicate_works_and_author_format():
    assert normalize_author_query('Slaughter, Karin') == 'Karin Slaughter'
    routes = {
        '/search.json': {'docs': [
            {'key': '/works/OL1W', 'title': 'Pretty Girls', 'author_name': ['Karin Slaughter'],
             'first_publish_year': 2001, 'edition_count': 7, 'subject': ['Fiction, Thrillers, Suspense']},
            {'key': '/works/OL2W', 'title': 'Pretty girls', 'author_name': ['Karin Slaughter'],
             'first_publish_year': 2015, 'edition_count': 1, 'subject': []},
            {'key': '/works/OL3W', 'title': 'Pretty Girls (Enhanced)', 'author_name': ['Karin Slaughter'],
             'first_publish_year': 2015, 'edition_count': 1, 'subject': []},
        ]},
        '/works/OL1W.json': {'title': 'Pretty Girls', 'subjects': ['Fiction, Thrillers, Suspense', 'Mystery']},
    }
    prov = OpenLibraryProvider(min_interval=0, opener=make_opener(routes))
    res = prov.lookup('Pretty Girls', ['Slaughter, Karin'], [])
    assert res.status == 'ok' and 'Mystery' in res.subjects


def test_google_books_provider_isbn_fallback_and_quota():
    calls = []
    routes = {
        'isbn%3A9780140449136': {'items': [{
            'id': 'gb1',
            'volumeInfo': {
                'title': 'The Odyssey',
                'authors': ['Homer'],
                'publishedDate': '1996-01-01',
                'categories': ['Fiction / Classics', 'Fiction / Action & Adventure'],
            },
        }]},
        'intitle%3AMad+Mabel': {'items': [{
            'id': 'gb2',
            'volumeInfo': {
                'title': 'Mad Mabel',
                'authors': ['Sally Hepworth'],
                'publishedDate': '2025',
                'categories': ['Fiction / Psychological Thriller', 'Fiction / Mystery'],
            },
        }]},
    }
    gb = GoogleBooksProvider(api_key='TESTKEY', min_interval=0, opener=make_opener(routes, calls))
    r1 = gb.lookup('The Odyssey', ['Homer'], ['9780140449136'])
    assert r1.status == 'ok' and r1.source == 'Google Books' and 'Fiction / Classics' in r1.subjects
    assert 'key=TESTKEY' in calls[0][0]

    r2 = gb.lookup('Mad Mabel', ['Sally Hepworth'], [])
    assert r2.status == 'ok' and 'Fiction / Mystery' in r2.subjects

    # 429 without key gives helpful message
    gb429 = GoogleBooksProvider(api_key='', min_interval=0,
                                opener=make_opener({'googleapis': urllib.error.HTTPError('u', 429, 'Too Many', {}, None)}))
    with pytest.raises(ProviderError, match='API key'):
        gb429.lookup('Any', ['Author'], [])


def test_hardcover_provider_auth_isbn_and_search():
    hc_no_tok = HardcoverProvider(api_token='', min_interval=0)
    with pytest.raises(ProviderError, match='API token'):
        hc_no_tok.lookup('Dune', ['Frank Herbert'], [])

    calls = []
    routes = {
        'editions(': {'data': {'editions': [{'book': {
            'id': 42, 'title': 'Mad Mabel', 'release_date': '2025-05-01',
            'cached_contributors': [{'author': {'name': 'Sally Hepworth'}}],
            'cached_tags': {'Genre': [{'tag': 'Mystery'}, {'tag': 'Psychological Thriller'}]},
        }}]}},
        'search(': {'data': {'search': {'results': {'hits': [
            {'document': {'id': 99, 'title': 'Christmas Staycation', 'author_names': ['Meghan Quinn'],
                          'release_year': 2026, 'genres': ['Romantic Comedy']}}
        ]}}}},
    }
    hc = HardcoverProvider(api_token='secret_tok', min_interval=0, opener=make_opener(routes, calls))
    r1 = hc.lookup('Mad Mabel', ['Sally Hepworth'], ['9781761773877'])
    assert r1.status == 'ok' and r1.subjects == ['Mystery', 'Psychological Thriller']
    assert calls[0][1].get('Authorization') == 'Bearer secret_tok'

    r2 = hc.lookup('Christmas Staycation', ['Meghan Quinn'], [])
    assert r2.status == 'ok' and r2.subjects == ['Romantic Comedy']


def test_provider_manager_fallback_and_cancel(tmp_path):
    # OL returns ok with 0 subjects -> falls back to Google Books which has subjects!
    ol = OpenLibraryProvider(min_interval=0, opener=make_opener({
        '/search.json': {'docs': [{'key': '/works/OL9W', 'title': 'Mad Mabel', 'author_name': ['Sally Hepworth']}]},
        '/works/OL9W.json': {'title': 'Mad Mabel', 'subjects': []},
    }))
    gb = GoogleBooksProvider(min_interval=0, opener=make_opener({
        'intitle%3AMad+Mabel': {'items': [{'id': 'g1', 'volumeInfo': {
            'title': 'Mad Mabel', 'authors': ['Sally Hepworth'], 'categories': ['Fiction / Mystery / Suspense']
        }}]},
    }))
    mgr = ProviderManager(providers={'openlibrary': ol, 'googlebooks': gb})
    mgr.order = ['openlibrary', 'googlebooks']
    mgr.enabled = {'openlibrary': True, 'googlebooks': True}
    res = mgr.lookup('Mad Mabel', ['Sally Hepworth'], [])
    assert res.status == 'ok' and res.source == 'Google Books'
    cat = GenreCatalog(tmp_path / 'genres.json')
    matched, _ = cat.match_subjects(res.subjects)
    assert matched == ['Mystery', 'Suspense']

    ev = threading.Event()
    ev.set()
    with pytest.raises(LookupCancelled):
        mgr.lookup('Mad Mabel', ['Sally Hepworth'], [], cancel_event=ev)


def test_filename_template_and_sanitization():
    f = {'title': 'A: Very/Bad*Title?', 'authors': ['Jane Doe'], 'author_sort': 'Doe, Jane',
         'series': '', 'series_index': '', 'date': '2024-05-01'}
    assert renamer.render_filename(f, '{author} - {title}') == 'Jane Doe - A_ Very_Bad_Title.epub'
    assert renamer.render_filename(f, '{series} {series_index} - {title} ({year})') == 'A_ Very_Bad_Title_ (2024).epub'
    assert renamer.sanitize_filename('CON') == '_CON'
    assert renamer.sanitize_filename('a' * 250) == 'a' * renamer.MAX_STEM
    with pytest.raises(ValueError):
        renamer.render_filename(f, '{unknown_field}')
    with pytest.raises(ValueError):
        renamer.render_filename(f, '{title')


def test_safe_rename_collisions_and_unsaved_state(tmp_path):
    from test_metadata import EPUB2, make_epub
    p1 = make_epub(tmp_path / 'raw1.epub', EPUB2)
    p2 = make_epub(tmp_path / 'raw2.epub', EPUB2)
    b1, b2 = Book(p1), Book(p2)
    b1.fields['title'] = 'Same Title'
    b1.fields['authors'] = ['Author One']
    b2.fields['title'] = 'Same Title'
    b2.fields['authors'] = ['Author One']
    assert b1.dirty  # unsaved metadata edit

    # Skip policy detects intra-batch collision
    plans = renamer.preview_renames([b1, b2], '{author} - {title}', collision_policy='skip')
    assert [p.status for p in plans] == ['rename', 'collision']

    # Disambiguate policy resolves cleanly
    plans2 = renamer.preview_renames([b1, b2], '{author} - {title}', collision_policy='disambiguate')
    assert [p.new_path.name for p in plans2] == ['Author One - Same Title.epub', 'Author One - Same Title (2).epub']
    renamed, skipped, failed = renamer.execute_renames(plans2)
    assert len(renamed) == 2 and not skipped and not failed
    assert b1.path.name == 'Author One - Same Title.epub' and b1.path.exists()
    assert b1.dirty  # unsaved edits preserved across rename!
    assert b1.save(backup=True)
    assert (tmp_path / 'Author One - Same Title.epub.bak').exists()


def test_google_books_disables_caching_and_purges_legacy_cache(tmp_path):
    """RAM-only session cache: RFC 9111 HTTP headers, conservative Google Books rules, credential isolation & cover headers."""
    import io, json, providers
    from PIL import Image
    from cache import MetadataCache, compute_cache_ttl

    # 1. RFC 9111 HTTP cache header parsing & precedence
    base_now = 1700000000.0
    assert compute_cache_ttl({'Cache-Control': 'no-store, max-age=600'}, 'googlebooks', now=base_now) == 0
    assert compute_cache_ttl({'Cache-Control': 'no-cache, max-age=600'}, 'openlibrary', now=base_now) == 0
    assert compute_cache_ttl({'Cache-Control': 'max-age=300', 'Age': '50'}, 'googlebooks', now=base_now) == 250
    assert compute_cache_ttl({'Cache-Control': 'max-age=60', 'Age': '60'}, 'googlebooks', now=base_now) == 0
    assert compute_cache_ttl({'Cache-Control': 'max-age=120', 'Expires': 'Thu, 01 Jan 1970 00:00:00 GMT'}, 'googlebooks', now=base_now) == 120
    assert compute_cache_ttl({'Date': 'Tue, 14 Nov 2023 22:13:20 GMT', 'Expires': 'Tue, 14 Nov 2023 22:18:20 GMT'}, 'googlebooks', now=base_now) == 300
    assert compute_cache_ttl({'Expires': '0'}, 'googlebooks', now=base_now) == 0
    # Missing/malformed headers: conservative 0 for Google Books, bounded default for Open Library / Hardcover
    assert compute_cache_ttl({}, 'googlebooks', now=base_now) == 0
    assert compute_cache_ttl({'Cache-Control': 'max-age=bad'}, 'googlebooks', now=base_now) == 0
    assert compute_cache_ttl({}, 'openlibrary', now=base_now) > 0
    assert compute_cache_ttl({}, 'hardcover', now=base_now) > 0

    class _BinResp:
        def __init__(self, b, hdrs=None):
            self._b = io.BytesIO(b)
            self.headers = dict(hdrs or {})
        def read(self, n=-1):
            return self._b.read(n)
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False

    c = MetadataCache(tmp_path)
    payload = json.dumps({
        'items': [{
            'id': 'gb1',
            'volumeInfo': {
                'title': 'Dune', 'authors': ['Frank Herbert'], 'categories': ['Science Fiction'],
                'imageLinks': {'thumbnail': 'https://books.google.com/books/content?id=gb1&printsec=frontcover'},
            },
        }]
    }).encode('utf-8')

    # 2. Google Books WITHOUT cache headers -> never cached (hits network every time)
    calls = []
    def opener_no_hdr(req, timeout=10):
        calls.append(req.full_url)
        return _BinResp(payload, hdrs={})

    gb_nc = providers.GoogleBooksProvider(api_key='KEY_A', min_interval=0, opener=opener_no_hdr, cache=c)
    assert gb_nc.lookup('Dune', ['Frank Herbert'], ['9780441172719']).status == 'ok'
    assert gb_nc.lookup('Dune', ['Frank Herbert'], ['9780441172719']).status == 'ok'
    assert len(calls) == 2

    # 3. Google Books WITH valid Cache-Control: max-age=300 -> reused in RAM for same key, isolated across different keys
    calls_ma = []
    def opener_ma(req, timeout=10):
        calls_ma.append(req.full_url)
        return _BinResp(payload, hdrs={'Cache-Control': 'public, max-age=300'})

    gb_a = providers.GoogleBooksProvider(api_key='KEY_A', min_interval=0, opener=opener_ma, cache=c)
    assert gb_a.lookup('Dune', ['Frank Herbert'], ['9780441172719']).status == 'ok'
    assert gb_a.lookup('Dune', ['Frank Herbert'], ['9780441172719']).status == 'ok'
    assert len(calls_ma) == 1  # cached in RAM within max-age
    # Switching API key must NOT reuse KEY_A's cached entry
    gb_b = providers.GoogleBooksProvider(api_key='KEY_B', min_interval=0, opener=opener_ma, cache=c)
    assert gb_b.lookup('Dune', ['Frank Herbert'], ['9780441172719']).status == 'ok'
    assert len(calls_ma) == 2
    # New session starts empty and writes nothing to disk
    assert not (tmp_path / 'metadata_cache.db').exists()
    assert MetadataCache(tmp_path).stats()['meta_entries'] == 0

    # 4. Cover caching respects HTTP headers and stores in RAM only (no disk files)
    from PIL import ImageDraw
    buf = io.BytesIO()
    im = Image.new('RGB', (160, 240), (20, 80, 140))
    ImageDraw.Draw(im).rectangle([20, 20, 140, 220], fill=(220, 180, 70))
    im.save(buf, format='JPEG')
    jpg = buf.getvalue()
    cov_calls = []
    def cov_opener_no_hdr(req, timeout=12):
        cov_calls.append(req.full_url)
        return _BinResp(jpg, hdrs={})

    gb_cov_url = 'https://books.google.com/books/content?id=gb1&printsec=frontcover'
    providers.download_cover(gb_cov_url, cache=c, opener=cov_opener_no_hdr, validate_net=False)
    providers.download_cover(gb_cov_url, cache=c, opener=cov_opener_no_hdr, validate_net=False)
    assert len(cov_calls) == 2 and c.get_cover(gb_cov_url) is None

    ol_cov_url = 'https://covers.openlibrary.org/b/id/123-L.jpg'
    providers.download_cover(ol_cov_url, cache=c, opener=cov_opener_no_hdr, validate_net=False)
    providers.download_cover(ol_cov_url, cache=c, opener=cov_opener_no_hdr, validate_net=False)
    assert len(cov_calls) == 3 and c.get_cover(ol_cov_url) is not None
    assert not (tmp_path / 'covers').exists()
