import io, json, sys, urllib.error, zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import batch
from epub_metadata import Book, strip_html
from genres import DEFAULT_GENRES, GenreCatalog
from providers import OpenLibraryProvider, ProviderError, extract_isbns, is_valid_isbn10, is_valid_isbn13


class FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def make_opener(routes, calls=None):
    def opener(req, timeout=10):
        url = req.full_url if hasattr(req, 'full_url') else str(req)
        if calls is not None:
            calls.append(url)
        for pat, val in routes.items():
            if pat in url:
                if isinstance(val, Exception):
                    raise val
                return FakeResp(json.dumps(val).encode('utf-8'))
        raise urllib.error.HTTPError(url, 404, 'Not Found', {}, None)
    return opener


def test_catalog_init_and_never_overwrites(tmp_path):
    p = tmp_path / 'genres.json'
    cat = GenreCatalog(p)
    assert p.exists() and set(DEFAULT_GENRES).issubset(set(cat.genres))
    # Custom user file is preserved on reload
    p.write_text(json.dumps({'genres': ['Cozy Mystery', 'Nordic Noir'], 'aliases': {'Cozy': 'Cozy Mystery'}}), 'utf-8')
    cat2 = GenreCatalog(p)
    assert cat2.genres == ['Cozy Mystery', 'Nordic Noir']
    assert cat2.resolve('cozy') == 'Cozy Mystery'


def test_catalog_duplicates_unicode_and_crud(tmp_path):
    p = tmp_path / 'genres.json'
    cat = GenreCatalog(p)
    canon, added = cat.add_genre('Sci-Fi')  # alias -> Science Fiction
    assert canon == 'Science Fiction' and not added
    canon, added = cat.add_genre('  romance ')
    assert canon == 'Romance' and not added
    canon, added = cat.add_genre('Svensk Deckare – ÅÄÖ')
    assert added and canon in cat.genres
    assert GenreCatalog(p).resolve('svensk deckare – åäö') == 'Svensk Deckare – ÅÄÖ'
    cat.rename_genre('Science Fiction', 'Sci-Fi & Space')
    assert 'Sci-Fi & Space' in cat.genres and cat.aliases['Sci-Fi'] == 'Sci-Fi & Space'
    cat.set_alias('Space Opera', 'Sci-Fi & Space')
    assert cat.resolve('space opera') == 'Sci-Fi & Space'
    cat.delete_genre('Sci-Fi & Space')
    assert 'Sci-Fi' not in cat.aliases and 'Space Opera' not in cat.aliases


def test_catalog_malformed_not_destroyed(tmp_path):
    p = tmp_path / 'genres.json'
    p.write_text('{bad json', 'utf-8')
    cat = GenreCatalog(p)
    assert cat.corrupt and cat.genres == DEFAULT_GENRES
    assert p.read_text('utf-8') == '{bad json'  # untouched on load
    cat.add_genre('Custom Genre')
    assert not cat.corrupt and (tmp_path / 'genres.json.corrupt').read_text('utf-8') == '{bad json'


def test_alias_mapping_and_unmatched(tmp_path):
    cat = GenreCatalog(tmp_path / 'genres.json')
    matched, unmatched = cat.match_subjects([
        'Sci-Fi', 'science fiction', 'Detective Fiction', 'Fiction -- Romance',
        '19th Century Swedish Baking', 'Psychological Thrillers'
    ])
    assert matched == ['Mystery', 'Psychological Thriller', 'Romance', 'Science Fiction']
    assert unmatched == ['19th Century Swedish Baking']


def test_isbn_validation_and_extraction():
    assert is_valid_isbn13('9780140449136') and not is_valid_isbn13('9780140449137')
    assert is_valid_isbn10('0306406152') and is_valid_isbn10('043942089X') and not is_valid_isbn10('0306406153')
    isbns = extract_isbns(
        {'isbn': '978-0-14-044913-6', 'other_ids': ['ISBN:0-306-40615-2', 'DOI:10.1/x', '1234567890']},
        {'primary': 'urn:isbn:043942089X'}
    )
    assert isbns == ['9780140449136', '043942089X', '0306406152']


def test_open_library_isbn_and_cache():
    calls = []
    routes = {
        '/isbn/9780140449136.json': {'title': 'The Odyssey', 'works': [{'key': '/works/OL1W'}], 'publish_date': '1996'},
        '/works/OL1W.json': {'title': 'The Odyssey', 'subjects': ['Adventure', 'Epic poetry', 'Sci-Fi']},
    }
    prov = OpenLibraryProvider(min_interval=0, opener=make_opener(routes, calls))
    res = prov.lookup('The Odyssey', ['Homer'], ['9780140449136'])
    assert res.status == 'ok' and 'Adventure' in res.subjects and res.source == 'Open Library'
    n_calls = len(calls)
    res2 = prov.lookup('The Odyssey', ['Homer'], ['9780140449136'])
    assert res2.status == 'ok' and len(calls) == n_calls  # cached


def test_open_library_fallback_ambiguous_and_errors():
    routes = {
        '/search.json': {'docs': [
            {'key': '/works/OL2W', 'title': 'Christmas Staycation', 'author_name': ['Meghan Quinn'],
             'first_publish_year': 2026, 'subject': ['Romantic Fiction']},
        ]},
        '/works/OL2W.json': {'title': 'Christmas Staycation', 'subjects': ['Romantic Comedy', 'Holidays']},
    }
    prov = OpenLibraryProvider(min_interval=0, opener=make_opener(routes))
    res = prov.lookup('Christmas Staycation', ['Meghan Quinn'], ['9780140449136'])  # ISBN 404 -> fallback
    assert res.status == 'ok' and 'Romantic Comedy' in res.subjects and 'Romantic Fiction' in res.subjects

    # Ambiguous results -> returns candidates instead of guessing
    amb_routes = {'/search.json': {'docs': [
        {'key': '/works/OL3W', 'title': 'The Secret', 'author_name': ['Jane Doe'], 'first_publish_year': 2010},
        {'key': '/works/OL4W', 'title': 'The Secret', 'author_name': ['Jane Smith'], 'first_publish_year': 2015},
    ]}}
    amb = OpenLibraryProvider(min_interval=0, opener=make_opener(amb_routes))
    res_a = amb.lookup('The Secret', [], [])
    assert res_a.status == 'ambiguous' and len(res_a.candidates) == 2

    # Not found -> never invents genres
    empty = OpenLibraryProvider(min_interval=0, opener=make_opener({'/search.json': {'docs': []}}))
    res_e = empty.lookup('Nonexistent Book XYZ', ['Nobody'], [])
    assert res_e.status == 'not_found' and res_e.subjects == []

    # Network error -> ProviderError
    err = OpenLibraryProvider(min_interval=0, opener=make_opener({'/search.json': urllib.error.URLError('offline')}))
    with pytest.raises(ProviderError):
        err.lookup('Any', ['Author'], [])


def test_strip_html_and_title_sort():
    assert strip_html('<p>Hello <b>world</b>!</p><p>Line 1<br/>Line 2 &amp; more</p>') == 'Hello world!\n\nLine 1\nLine 2 & more'
    assert batch.generate_title_sort('The Great Gatsby') == 'Great Gatsby, The'
    assert batch.generate_title_sort('A Tale of Two Cities') == 'Tale of Two Cities, A'
    assert batch.generate_title_sort('An Island') == 'Island, An'
    assert batch.generate_title_sort('Dune') == 'Dune'


def test_multiple_subjects_separate_dc_subject(tmp_path):
    from test_metadata import EPUB2, make_epub
    p = make_epub(tmp_path / 's.epub', EPUB2)
    b = Book(p)
    b.fields['tags'] = ['Romance', 'Dark Romance', 'Cozy, Holiday']
    b.save(backup=False)
    raw = zipfile.ZipFile(p).read('OEBPS/content.opf').decode()
    assert raw.count('<dc:subject>') == 3
    assert Book(p).fields['tags'] == ['Romance', 'Dark Romance', 'Cozy, Holiday']
