import io, json, shutil, sys, time, urllib.error, zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import batch, renamer
from cache import MetadataCache
from epub_metadata import (Book, EpubError, active_config_mode, configure_paths, is_safe_archive_path, validate_epub)
from genres import GenreCatalog
from providers import (CoverCandidate, CoverError, GoogleBooksProvider, HardcoverProvider, MetadataRecord,
                       OpenLibraryProvider, ProviderManager, deduplicate_covers, download_cover,
                       plan_metadata_updates, validate_and_inspect_cover, validate_cover_url)


class FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def make_opener(routes, calls=None):
    def opener(req, timeout=10):
        url = req.full_url if hasattr(req, 'full_url') else str(req)
        body = req.data.decode('utf-8') if getattr(req, 'data', None) else ''
        if calls is not None:
            calls.append((url, body))
        for pat, val in routes.items():
            if pat in url or (body and pat in body):
                if isinstance(val, Exception):
                    raise val
                if isinstance(val, bytes):
                    return FakeResp(val)
                return FakeResp(json.dumps(val).encode('utf-8'))
        raise urllib.error.HTTPError(url, 404, 'Not Found', {}, None)
    return opener


def make_img(w=200, h=300, fmt='JPEG', seed=0):
    from PIL import Image, ImageDraw
    im = Image.new('RGB', (w, h), (30 + seed * 35 % 200, 60, 120))
    d = ImageDraw.Draw(im)
    if seed % 2 == 0:
        d.rectangle([10, 10, w // 2, h // 2], fill=(220, 180, 40))
        d.line([0, h - 1, w - 1, 0], fill=(255, 255, 255), width=4)
    else:
        d.ellipse([w // 3, h // 3, w - 10, h - 10], fill=(240, 40, 90))
        d.rectangle([0, h - h // 4, w, h], fill=(15, 220, 180))
    buf = io.BytesIO()
    im.save(buf, fmt)
    return buf.getvalue()


# ---- Stage 1: Extended metadata, smart matching, work vs edition, policies, generic-subject fallback
def test_hardcover_full_metadata_and_editions():
    routes = {
        'editions(': {'data': {'editions': [{'book': {
            'id': 101, 'title': 'The Secrets We Hide', 'description': 'A gripping thriller.',
            'release_date': '2025-08-01',
            'cached_contributors': [{'author': {'name': 'Karin Slaughter'}}],
            'cached_tags': {'Genre': [{'tag': 'Thriller'}, {'tag': 'Crime'}]},
            'cached_image': {'url': 'https://assets.hardcover.app/book101.jpg'},
            'book_series': [{'position': 12.0, 'series': {'name': 'Will Trent'}}],
            'editions': [
                {'id': 501, 'title': 'The Secrets We Hide', 'isbn_13': '9780008771157', 'isbn_10': '',
                 'asin': 'B0TEST1234', 'release_date': '2025-08-14', 'edition_format': 'Ebook',
                 'cached_image': {'url': 'https://assets.hardcover.app/ed501.jpg'},
                 'publisher': {'name': 'HarperCollins'}, 'language': {'code2': 'en', 'language': 'English'}},
                {'id': 502, 'title': 'The Secrets We Hide', 'isbn_13': '9780063421004', 'isbn_10': '',
                 'asin': '', 'release_date': '2025-08-14', 'edition_format': 'Hardcover',
                 'cached_image': {'url': 'https://assets.hardcover.app/ed502.jpg'},
                 'publisher': {'name': 'William Morrow'}, 'language': {'code2': 'en', 'language': 'English'}},
            ],
        }}]}}
    }
    hc = HardcoverProvider(api_token='tok', min_interval=0, opener=make_opener(routes))
    res = hc.lookup('The Secrets We Hide', ['Karin Slaughter'], ['9780008771157'])
    assert res.status == 'ok' and res.record is not None
    rec = res.record
    assert rec.edition_verified is True
    assert (rec.series, rec.series_index, rec.publisher, rec.language) == ('Will Trent', '12', 'HarperCollins', 'en')
    assert rec.description == 'A gripping thriller.' and rec.best_isbn() == '9780008771157'
    assert len(rec.editions) == 2 and len(rec.covers) == 3


def test_smart_matching_unicode_middle_names_and_distinct_works():
    routes = {
        '/search.json': {'docs': [
            {'key': '/works/OL1W', 'title': 'Café Society: A Novel', 'author_name': ['Kate Alice Marshall'],
             'first_publish_year': 2023, 'subject': ['Thriller']},
            {'key': '/works/OL2W', 'title': 'Completely Different Book', 'author_name': ['Kate Alice Marshall'],
             'first_publish_year': 2020, 'subject': ['Horror']},
        ]},
        '/works/OL1W.json': {'title': 'Café Society: A Novel', 'subjects': ['Thriller']},
    }
    ol = OpenLibraryProvider(min_interval=0, opener=make_opener(routes))
    res = ol.lookup('Cafe Society', ['Marshall, K. A.'], [])
    assert res.status == 'ok' and res.record.work_id == '/works/OL1W'

    # Distinct works with same title & author in different years must NOT be silently merged
    dup_routes = {'/search.json': {'docs': [
        {'key': '/works/OL10W', 'title': 'Shadows', 'author_name': ['John Smith'], 'first_publish_year': 1995, 'subject': ['Horror']},
        {'key': '/works/OL11W', 'title': 'Shadows', 'author_name': ['John Smith'], 'first_publish_year': 2022, 'subject': ['Romance']},
    ]}}
    res2 = OpenLibraryProvider(min_interval=0, opener=make_opener(dup_routes)).lookup('Shadows', ['John Smith'], [])
    assert res2.status == 'ambiguous' and len(res2.candidates) == 2


def test_generic_subject_triggers_fallback_and_policy_engine(tmp_path):
    cat = GenreCatalog(tmp_path / 'genres.json')
    # Open Library returns only generic "American literature" -> must NOT stop fallback!
    ol = OpenLibraryProvider(min_interval=0, opener=make_opener({
        '/search.json': {'docs': [{'key': '/works/OL1W', 'title': 'What Lies in the Woods',
                                   'author_name': ['Kate Alice Marshall'], 'subject': ['American literature']}]},
        '/works/OL1W.json': {'title': 'What Lies in the Woods', 'subjects': ['American literature']},
    }))
    gb = GoogleBooksProvider(min_interval=0, opener=make_opener({
        'intitle%3AWhat+Lies': {'items': [{'id': 'gb1', 'volumeInfo': {
            'title': 'What Lies in the Woods', 'authors': ['Kate Alice Marshall'],
            'description': 'Dark secret in the woods.', 'publisher': 'Flatiron Books', 'publishedDate': '2023',
            'language': 'en', 'categories': ['Fiction / Thrillers / Psychological'],
            'industryIdentifiers': [{'type': 'ISBN_13', 'identifier': '9781250859907'}],
        }}]},
    }))
    mgr = ProviderManager(providers={'openlibrary': ol, 'googlebooks': gb})
    mgr.order = ['openlibrary', 'googlebooks']
    mgr.enabled = {'openlibrary': True, 'googlebooks': True}
    res = mgr.lookup('What Lies in the Woods', ['Kate Alice Marshall'], [], catalog=cat, strategy='preferred_fallback')
    assert res.status == 'ok' and res.subject_class == 'useful_genres'
    assert res.record.description == 'Dark secret in the woods.'

    # Policy check: unverified edition -> ISBN goes to suggest, NOT auto; work fields auto-apply if enabled
    fields = {'title': 'What Lies in the Woods', 'authors': ['Kate Alice Marshall'], 'tags': ['Mystery'],
              'description': '', 'series': '', 'series_index': '', 'publisher': '', 'date': '', 'language': '',
              'isbn': '', 'asin': ''}
    opts = {'auto_apply_metadata': True, 'require_manual_approval': False, 'preserve_manual_edits': True}
    plan = plan_metadata_updates(fields, res.record, cat, options=opts, manual_fields={'description'})
    assert 'tags' in plan['auto'] and 'Psychological Thriller' in plan['auto']['tags'] and 'Mystery' in plan['auto']['tags']
    assert 'description' in plan['suggest'] and 'description' not in plan['auto']  # manual edit preserved!
    assert 'isbn' in plan['suggest'] and 'isbn' not in plan['auto']  # unverified edition NOT auto-written!


# ---- Stage 2: Cover safety, validation, deduplication
def test_cover_validation_security_and_dedupe(tmp_path):
    for bad_url in ('http://example.com/a.jpg', 'file:///etc/passwd', 'https://127.0.0.1/c.jpg',
                    'https://localhost/c.jpg', 'https://192.168.1.1/c.jpg', 'https://10.0.0.1/c.jpg'):
        with pytest.raises(CoverError):
            validate_cover_url(bad_url)

    # Reject tiny placeholder and solid-color placeholder
    from PIL import Image
    tiny = io.BytesIO(); Image.new('RGB', (10, 10), 'white').save(tiny, 'PNG')
    with pytest.raises(CoverError):
        validate_and_inspect_cover(tiny.getvalue())
    solid = io.BytesIO(); Image.new('RGB', (200, 300), 'white').save(solid, 'PNG')
    with pytest.raises(CoverError):
        validate_and_inspect_cover(solid.getvalue())

    # Valid download + cache + dedupe
    img_hi = make_img(400, 600, 'JPEG', seed=0)
    img_lo = make_img(200, 300, 'JPEG', seed=0)
    img_diff = make_img(300, 450, 'PNG', seed=1)
    cache = MetadataCache(tmp_path / 'cache')
    raw, w, h, fmt, sha, dh = download_cover('https://example.invalid/hi.jpg', cache=cache,
                                             opener=make_opener({'hi.jpg': img_hi}), validate_net=False)
    assert (w, h, fmt) == (400, 600, 'JPEG')
    # Served from cache even if network fails
    raw2, w2, _, _, _, _ = download_cover('https://example.invalid/hi.jpg', cache=cache,
                                          opener=make_opener({'hi.jpg': urllib.error.URLError('down')}), validate_net=False)
    assert raw2 == raw and w2 == 400

    _, w_l, h_l, _, sha_l, dh_l = validate_and_inspect_cover(img_lo)
    _, w_d, h_d, _, sha_d, dh_d = validate_and_inspect_cover(img_diff)
    c_lo = CoverCandidate(url='https://a/lo.jpg', width=w_l, height=h_l, sha256=sha_l, dhash=dh_l)
    c_hi = CoverCandidate(url='https://a/hi.jpg', width=w, height=h, sha256=sha, dhash=dh)
    c_diff = CoverCandidate(url='https://a/d.png', width=w_d, height=h_d, sha256=sha_d, dhash=dh_d)
    deduped = deduplicate_covers([c_lo, c_hi, c_diff])
    assert len(deduped) == 2 and any(c.width == 400 for c in deduped) and any(c.url == 'https://a/d.png' for c in deduped)


# ---- Stage 3: RAM-only session cache, legacy disk migration, genre hierarchy, auto-rename on save
def test_persistent_cache_ttl_eviction_and_corrupt_recovery(tmp_path):
    import sqlite3
    cdir = tmp_path / 'cache'
    cdir.mkdir()
    # 1. Legacy obsolete metadata_cache.db (only 'entries' table) and covers/*.img are safely removed
    legacy_db = cdir / 'metadata_cache.db'
    conn = sqlite3.connect(str(legacy_db))
    try:
        conn.execute('CREATE TABLE entries (key TEXT PRIMARY KEY, provider TEXT, kind TEXT, payload TEXT, created_at REAL, accessed_at REAL)')
        conn.execute("INSERT INTO entries VALUES ('gb:old', 'googlebooks', 'search', '{}', 1, 1)")
        conn.commit()
    finally:
        conn.close()
    cov_dir = cdir / 'covers'
    cov_dir.mkdir()
    (cov_dir / 'old.img').write_bytes(b'oldcover')
    # Unrelated files (e.g. settings/credentials/user notes) must NEVER be removed
    keep_file = cdir / 'keep_user_file.txt'
    keep_file.write_text('do not delete', encoding='utf-8')

    cache = MetadataCache(cdir, max_entries=2, max_cover_mb=1)
    assert not legacy_db.exists()
    assert not cov_dir.exists()
    assert keep_file.exists()

    # 2. RAM-only storage + LRU eviction + TTL expiration (zero disk files created)
    t0 = 1000.0
    assert cache.set('ol:work:1', 'openlibrary', 'work', {'title': 'A'}, ttl_seconds=60, now=t0)
    assert cache.set('ol:work:2', 'openlibrary', 'work', {'title': 'B'}, ttl_seconds=60, now=t0)
    assert cache.set('ol:work:3', 'openlibrary', 'work', {'title': 'C'}, ttl_seconds=60, now=t0)
    assert cache.get('ol:work:1', now=t0 + 1) is None  # evicted by max_entries=2
    assert cache.get('ol:work:2', now=t0 + 1) == {'title': 'B'}
    assert cache.get('ol:work:2', now=t0 + 61) is None  # expired
    assert not legacy_db.exists()
    st = cache.stats(now=t0 + 1)
    assert st['storage'] == 'memory'

    # 3. Unrelated SQLite DB with unknown tables is NEVER deleted
    other_dir = tmp_path / 'other_cache'
    other_dir.mkdir()
    unrelated_db = other_dir / 'metadata_cache.db'
    conn2 = sqlite3.connect(str(unrelated_db))
    try:
        conn2.execute('CREATE TABLE user_custom_data (id INTEGER PRIMARY KEY)')
        conn2.commit()
    finally:
        conn2.close()
    c2 = MetadataCache(other_dir)
    assert unrelated_db.exists() and c2.migration_result['skipped_unrelated'] is True
    c2.clear_all()
    assert c2.stats()['meta_entries'] == 0


def test_genre_hierarchy_cycles_ignored_and_bisac_normalization(tmp_path):
    cat = GenreCatalog(tmp_path / 'genres.json')
    cat.add_genre('Nordic Noir')
    cat.add_parent('Nordic Noir', 'Crime')
    assert cat.ancestors('Nordic Noir') == ['Crime']
    with pytest.raises(ValueError, match='Circular'):
        cat.add_parent('Crime', 'Nordic Noir')
    with pytest.raises(ValueError):
        cat.add_parent('Crime', 'Crime')

    assert set(cat.expand_with_parents(['Nordic Noir', 'Dark Romance'])) == {'Nordic Noir', 'Crime', 'Dark Romance', 'Romance'}
    cat.ignore_subject('OverDrive')
    cat.map_category('Cozy Whodunit', ['Mystery'])
    matched, unmatched = cat.match_subjects([
        'Fiction / Thrillers / Psychological',
        'Fiction / Romance / Contemporary',
        'Fiction / Mystery & Detective',
        'OverDrive',
        'Cozy Whodunit',
        'Rare Unmatched Tag',
    ])
    assert set(matched) == {'Psychological Thriller', 'Romance', 'Contemporary', 'Mystery', 'Detective'}
    assert unmatched == ['Rare Unmatched Tag']


def test_auto_rename_on_save_and_space_modes(tmp_path):
    from test_metadata import EPUB2, make_epub
    p = make_epub(tmp_path / 'ugly_name.epub', EPUB2)
    b = Book(p)
    b.fields['title'] = 'My New Book'
    b.fields['authors'] = ['Jane Doe', 'John Smith']
    assert b.save(backup=True)
    st, msg = renamer.rename_after_save(b, {
        'filename_template': '{author} - {title}',
        'rename_author_sep': ', ',
        'rename_space_mode': 'underscore',
        'rename_collision_policy': 'skip',
    })
    assert st == 'renamed' and b.path.name == 'Jane_Doe,_John_Smith_-_My_New_Book.epub' and b.path.exists()
    # Collision retains saved EPUB safely
    p2 = make_epub(tmp_path / 'other.epub', EPUB2)
    b2 = Book(p2)
    b2.fields['title'] = 'My New Book'
    b2.fields['authors'] = ['Jane Doe', 'John Smith']
    b2.save(backup=False)
    st2, _ = renamer.rename_after_save(b2, {
        'filename_template': '{author} - {title}',
        'rename_author_sep': ', ',
        'rename_space_mode': 'underscore',
        'rename_collision_policy': 'skip',
    })
    assert st2 == 'skipped' and b2.path.name == 'other.epub' and b2.path.exists()


# ---- Stage 4: Audit, duplicates, workflows, copy/paste, undo/redo, settings export/import, validation, portable mode
def test_audit_duplicates_workflow_copypaste_and_undo(tmp_path):
    from test_metadata import EPUB2, make_epub
    p1 = make_epub(tmp_path / 'b1.epub', EPUB2, cover=make_img(200, 300, 'JPEG'))
    p2 = tmp_path / 'b1_copy.epub'
    shutil.copy2(p1, p2)
    b1, b2 = Book(p1), Book(p2)
    b1.fields['tags'] = ['Romance', 'romance']
    b1.fields['isbn'] = '1234567890'  # invalid checksum
    b1.fields['language'] = 'eng'
    b1.fields['description'] = '<p>Hi <b>there</b></p>'

    dups = batch.detect_duplicates([b1, b2])
    assert any(g['kind'] == 'exact_file' for g in dups)

    audit = batch.audit_books([b1, b2], check_structure=True)
    assert b1 in audit['duplicate_subjects']['books']
    assert b1 in audit['invalid_isbn']['books']
    assert not audit['structural_errors']['books']

    # Undo/Redo + Smart Batch Workflow
    hist = batch.HistoryStack(limit=10)
    before = hist.snapshot([b1])
    cat = GenreCatalog(tmp_path / 'genres.json')
    res = batch.run_workflow([b1], [
        {'op': 'norm_language', 'enabled': True, 'params': {}},
        {'op': 'dedupe_subjects', 'enabled': True, 'params': {}},
        {'op': 'strip_html', 'enabled': True, 'params': {}},
        {'op': 'gen_title_sort', 'enabled': True, 'params': {}},
    ], catalog=cat)
    hist.push('Workflow', before, hist.snapshot([b1]))
    assert b1.fields['language'] == 'en' and b1.fields['tags'] == ['Romance'] and b1.fields['description'] == 'Hi there'
    assert hist.undo() == 'Workflow' and b1.fields['language'] == 'eng'
    assert hist.redo() == 'Workflow' and b1.fields['language'] == 'en'

    # Copy/Paste never copies primary ID/UUID
    clip = batch.copy_metadata(b1, ['publisher', 'tags'])
    b2.fields['tags'] = ['Horror']
    batch.paste_metadata([b2], clip, merge_lists=True)
    assert b2.fields['tags'] == ['Horror', 'Romance']


def test_settings_export_import_validation_and_portable_mode(tmp_path):
    cat = GenreCatalog(tmp_path / 'genres.json')
    cat.add_genre('Cozy Mystery')
    stgs = {'filename_template': '{title} ({year})', 'theme': 'dark', 'google_books_api_key': 'LEAK'}
    bundle = batch.export_settings_bundle(stgs, cat)
    assert 'google_books_api_key' not in json.dumps(bundle)

    # Rejects bundle containing forbidden credential keys
    bad = dict(bundle, credentials={'googlebooks': 'secret'})
    with pytest.raises(ValueError, match='forbidden'):
        batch.validate_import_bundle(bad)

    cat2 = GenreCatalog(tmp_path / 'genres2.json')
    stgs2 = {'filename_template': '{author} - {title}', 'theme': 'light'}
    batch.apply_import_bundle(bundle, stgs2, cat2, mode='merge')
    assert stgs2['theme'] == 'dark' and cat2.resolve('cozy mystery') == 'Cozy Mystery'

    # Unsafe archive path rejected
    assert not is_safe_archive_path('../escape.txt') and not is_safe_archive_path('/etc/passwd')
    evil = tmp_path / 'evil.epub'
    with zipfile.ZipFile(evil, 'w') as z:
        z.writestr('mimetype', b'application/epub+zip', zipfile.ZIP_STORED)
        z.writestr('../escape.txt', b'x')
    with pytest.raises(EpubError, match='Unsafe'):
        Book(evil)
    v = validate_epub(evil)
    assert not v['ok'] and any('Unsafe' in e for e in v['errors'])

    # Portable mode path isolation
    pdir = tmp_path / 'port_data'
    configure_paths(portable=True, config_dir_override=pdir)
    mode, cpath = active_config_mode()
    assert mode == 'portable' and cpath == pdir.resolve()
    configure_paths(portable=False, config_dir_override=None)


def test_release_packager_allowlist_and_archive():
    pkg_dir = Path(__file__).resolve().parent.parent / 'packaging'
    sys.path.insert(0, str(pkg_dir))
    import package_release
    for bad in ('app/credentials.enc', 'app/settings.json', 'app/book.epub', 'app/book.epub.bak', '.venv/x.py'):
        with pytest.raises(ValueError):
            package_release.check_release_entry(bad)
    import app_info
    rel = Path(__file__).resolve().parent.parent / 'release' / f'{app_info.APP_ARTIFACT_NAME}-{app_info.APP_VERSION}-Windows-x64.zip'
    if rel.exists():
        names = package_release.verify_archive(rel)
        assert any(n.endswith(f'{app_info.APP_NAME}.exe') for n in names)
        assert any(n.endswith('GETTING_STARTED.txt') for n in names)
        assert any(n.endswith('LICENSE') for n in names)

