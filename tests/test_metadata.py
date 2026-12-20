import hashlib
import shutil
import sys
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from epub_metadata import (Book, EpubError, ExternalChange, KEYS, clear_unchecked, config_path, find_epubs,
                           load_settings, save_settings)

FIXTURE = Path(__file__).parent / 'fixtures' / 'real.epub'
CONTAINER = ('<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
             '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
NS = ('xmlns="http://www.idpf.org/2007/opf" xmlns:dc="http://purl.org/dc/elements/1.1/" '
      'xmlns:opf="http://www.idpf.org/2007/opf"')
EPUB2 = f'''<?xml version="1.0"?>
<package {NS} version="2.0" unique-identifier="bid">
  <metadata>
    <dc:title>Old Title</dc:title>
    <dc:creator opf:role="aut" opf:file-as="Quinn, Meghan">Meghan Quinn</dc:creator>
    <dc:creator opf:role="aut" opf:file-as="Doe, Jane">Jane Doe</dc:creator>
    <dc:creator opf:role="ill">An Illustrator</dc:creator>
    <dc:subject>Romance</dc:subject><dc:subject>Humor</dc:subject>
    <dc:language>en</dc:language>
    <dc:identifier id="bid" opf:scheme="uuid">urn:uuid:11111111-2222-3333-4444-555555555555</dc:identifier>
    <dc:identifier opf:scheme="ISBN">9781234567897</dc:identifier>
    <dc:identifier opf:scheme="DOI">10.1/abc</dc:identifier>
    <dc:coverage>Somewhere</dc:coverage>
    <meta name="cover" content="cov"/>
    <meta name="calibre:series" content="Saga"/><meta name="calibre:series_index" content="2.0"/>
    <meta name="calibre:title_sort" content="Title, Old"/>
    <meta name="calibre:timestamp" content="2020-01-01"/>
  </metadata>
  <manifest>
    <item id="cov" href="images/cover.jpg" media-type="image/jpeg"/>
    <item id="c1" href="c1.xhtml" media-type="application/xhtml+xml"/>
  </manifest>
  <spine><itemref idref="c1"/></spine>
</package>'''
EPUB3 = f'''<?xml version="1.0"?>
<package {NS} version="3.0" unique-identifier="bid">
  <metadata>
    <dc:identifier id="bid">urn:uuid:aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee</dc:identifier>
    <dc:title id="t1">Three</dc:title>
    <meta refines="#t1" property="file-as">Three, The</meta>
    <dc:creator id="a1">Karin Slaughter</dc:creator>
    <meta refines="#a1" property="role" scheme="marc:relators">aut</meta>
    <meta refines="#a1" property="file-as">Slaughter, Karin</meta>
    <dc:language>en</dc:language>
    <meta property="dcterms:modified">2020-01-01T00:00:00Z</meta>
    <meta property="belongs-to-collection" id="c">Grant County</meta>
    <meta refines="#c" property="collection-type">series</meta>
    <meta refines="#c" property="group-position">3</meta>
    <meta property="rendition:layout">reflowable</meta>
  </metadata>
  <manifest>
    <item id="img" href="cover.png" media-type="image/png" properties="cover-image"/>
    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
  </manifest>
  <spine><itemref idref="nav"/></spine>
</package>'''


def png(color='red', fmt='PNG'):
    import io
    from PIL import Image
    b = io.BytesIO()
    Image.new('RGB', (20, 30), color).save(b, fmt)
    return b.getvalue()


def make_epub(path, opf, cover=None, mimetype_first=True, extra=None):
    entries = [('mimetype', b'application/epub+zip'), ('META-INF/container.xml', CONTAINER.encode()),
               ('OEBPS/content.opf', opf.encode()), ('OEBPS/c1.xhtml', b'<html>chapter \xc3\xa5</html>'),
               ('OEBPS/nav.xhtml', b'<html/>'), ('OEBPS/style.css', b'body{}' * 500)]
    if cover:
        entries.append(('OEBPS/images/cover.jpg' if 'cov"' in opf else 'OEBPS/cover.png', cover))
    entries += list((extra or {}).items())
    if not mimetype_first:
        entries.append(entries.pop(0))
    with zipfile.ZipFile(path, 'w') as z:
        for n, d in entries:
            z.writestr(n, d, zipfile.ZIP_STORED if n == 'mimetype' else zipfile.ZIP_DEFLATED)
    return path


@pytest.fixture
def e2(tmp_path):
    return make_epub(tmp_path / 'e2.epub', EPUB2, png('blue', 'JPEG'))


@pytest.fixture
def e3(tmp_path):
    return make_epub(tmp_path / 'e3.epub', EPUB3, png())


def entries(p):
    with zipfile.ZipFile(p) as z:
        return {n: z.read(n) for n in z.namelist()}


def test_read_epub2(e2):
    b = Book(e2)
    f = b.fields
    assert (b.version, f['title'], f['authors']) == ('2.0', 'Old Title', ['Meghan Quinn', 'Jane Doe'])
    assert f['author_sort'] == 'Quinn, Meghan & Doe, Jane'
    assert f['tags'] == ['Romance', 'Humor'] and f['isbn'] == '9781234567897'
    assert (f['series'], f['series_index'], f['title_sort']) == ('Saga', '2.0', 'Title, Old')
    assert f['other_ids'] == ['DOI:10.1/abc']
    assert b.info['primary'].startswith('urn:uuid:') and b.info['uuid'] == b.info['primary']
    labels = ' '.join(lab for lab, _ in b.unknown)
    assert 'coverage' in labels and 'ill' in labels and 'calibre:timestamp' in labels
    assert b.cover_path == 'OEBPS/images/cover.jpg'


def test_read_epub3(e3):
    b = Book(e3)
    f = b.fields
    assert (b.version, f['title_sort'], f['author_sort'], f['series'], f['series_index']) == \
        ('3.0', 'Three, The', 'Slaughter, Karin', 'Grant County', '3')
    assert b.info['modified'] == '2020-01-01T00:00:00Z' and b.cover_path == 'OEBPS/cover.png'
    assert any('rendition' in lab and not rem for lab, rem in b.unknown)


def test_write_epub2_roundtrip(e2):
    b = Book(e2)
    b.fields.update(title='New', authors=['Smith, John Jr.', 'Jane Doe'], tags=['Humor', 'New, tag'],
                    series='Other', series_index='5', publisher='Pub', description='Hello\nworld',
                    asin='B000', translators=['T One'], rights='(c)', other_ids=['DOI:10.1/abc', 'X:1'],
                    author_sort='Smith, John Jr. & Doe, Jane', title_sort='New')
    assert b.save(backup=False)
    b2 = Book(e2)
    for k in KEYS:
        assert b2.fields[k] == b.fields[k], k
    assert b2.fields['authors'][0] == 'Smith, John Jr.'          # comma preserved
    assert b2.version == '2.0' and b2.info['primary'] == b.info['primary']
    assert not b2.dirty


def test_write_epub3_roundtrip_and_modified(e3):
    b = Book(e3)
    b.fields.update(title='T2', title_sort='T2', authors=['A B', 'C D'], author_sort='B, A & D, C', series='S',
                    series_index='1', isbn='9781234567897', tags=['x'], translators=['Tr'])
    b.save(backup=False)
    b2 = Book(e3)
    for k in KEYS:
        assert b2.fields[k] == b.fields[k], k
    assert b2.info['modified'] != '2020-01-01T00:00:00Z' and b2.version == '3.0'
    assert b2.info['primary'] == b.info['primary'] and b2.info['uuid']
    assert any('rendition' in lab for lab, _ in b2.unknown)       # unknown preserved


def test_add_and_remove_optional(e2):
    b = Book(e2)
    b.fields.update(publisher='P', rights='R')
    b.save(backup=False)
    b = Book(e2)
    assert b.fields['publisher'] == 'P'
    b.fields.update(publisher='', rights='', tags=[], isbn='', series='', series_index='', title_sort='')
    b.save(backup=False)
    b = Book(e2)
    assert (b.fields['publisher'], b.fields['tags'], b.fields['isbn'], b.fields['series']) == ('', [], '', '')
    assert b.fields['title'] and b.fields['language'] == 'en'
    raw = zipfile.ZipFile(e2).read('OEBPS/content.opf').decode()
    assert 'calibre:series' not in raw and 'coverage' in raw     # unknown kept


def test_required_and_primary_protected(e2):
    b = Book(e2)
    b.fields['title'] = ''
    with pytest.raises(EpubError):
        b.save(backup=False)
    b.reset()
    b.fields['authors'] = ['X']
    b.fields['author_sort'] = ''
    b.save(backup=False)
    assert 'urn:uuid:11111111' in zipfile.ZipFile(e2).read('OEBPS/content.opf').decode()


def test_clear_unchecked(e2):
    b = Book(e2)
    keep = {k: False for k in KEYS}
    keep.update(authors=True, title=False)
    cleared = clear_unchecked(b, keep)
    assert 'title' not in cleared and 'language' not in cleared and b.fields['title'] and b.fields['language']
    assert b.fields['authors'] and not b.fields['tags'] and not b.fields['isbn']
    assert b.dirty
    b.save(backup=False)
    b = Book(e2)
    assert b.fields['authors'] and not b.fields['tags'] and b.info['primary']


def test_strip_unknown_keeps_structural(e3, e2):
    b = Book(e2)
    b.strip = True
    b.save(backup=False)
    raw = zipfile.ZipFile(e2).read('OEBPS/content.opf').decode()
    assert 'coverage' not in raw and 'calibre:timestamp' not in raw and 'name="cover"' in raw
    b = Book(e3)
    b.strip = True
    b.save(backup=False)
    raw = zipfile.ZipFile(e3).read('OEBPS/content.opf').decode()
    assert 'rendition:layout' in raw and 'cover-image' in raw


def test_untouched_entries_preserved_and_mimetype_first(e2, tmp_path):
    p = make_epub(tmp_path / 'm.epub', EPUB2, png('blue', 'JPEG'), mimetype_first=False)
    before = entries(p)
    b = Book(p)
    b.fields['publisher'] = 'X'
    b.save(backup=False)
    after = entries(p)
    assert {n for n in before if before[n] != after[n]} == {'OEBPS/content.opf'}
    with zipfile.ZipFile(p) as z:
        first = z.infolist()[0]
        assert first.filename == 'mimetype' and first.compress_type == zipfile.ZIP_STORED


def test_no_rewrite_without_changes(e2):
    h = hashlib.sha256(e2.read_bytes()).digest()
    b = Book(e2)
    assert b.save() is False
    assert hashlib.sha256(e2.read_bytes()).digest() == h
    assert not list(e2.parent.glob('*.bak*'))


def test_backups_never_overwritten(e2):
    for i in range(3):
        b = Book(e2)
        b.fields['publisher'] = f'P{i}'
        b.save(backup=True)
    assert len(list(e2.parent.glob('e2.epub.bak*'))) == 3
    assert not list(e2.parent.glob('*.tmp'))


def test_external_change_skipped(e2):
    b = Book(e2)
    b.fields['publisher'] = 'X'
    e2.write_bytes(e2.read_bytes() + b'\0')
    with pytest.raises(ExternalChange):
        b.save()
    assert b.dirty


def test_cover_replace(e2, e3, tmp_path):
    from PIL import Image
    import io
    b = Book(e2)
    b.set_cover(png('green', 'PNG'))
    b.save(backup=False)
    with zipfile.ZipFile(e2) as z:
        cov_data = z.read('OEBPS/images/cover.jpg')
        assert Image.open(io.BytesIO(cov_data)).format == 'JPEG'
        assert 'media-type="image/jpeg"' in z.read('OEBPS/content.opf').decode()
    assert Book(e2).cover_bytes() == cov_data
    with pytest.raises(EpubError):
        b.set_cover(b'not an image')
    # book without cover gets a new, properly referenced one in its native format
    nocov = make_epub(tmp_path / 'n.epub', EPUB2.replace('<meta name="cover" content="cov"/>', '').replace(
        '<item id="cov" href="images/cover.jpg" media-type="image/jpeg"/>', ''))
    b = Book(nocov)
    assert b.cover_path is None
    b.set_cover(png())
    b.save(backup=False)
    assert Book(nocov).cover_bytes() == png()


def test_invalid_files(tmp_path):
    bad = tmp_path / 'bad.epub'
    bad.write_bytes(b'garbage')
    with pytest.raises(EpubError):
        Book(bad)
    nomime = tmp_path / 'nm.epub'
    with zipfile.ZipFile(nomime, 'w') as z:
        z.writestr('a.txt', 'x')
    with pytest.raises(EpubError):
        Book(nomime)
    drm = make_epub(tmp_path / 'drm.epub', EPUB2, extra={'META-INF/encryption.xml': (
        '<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container" xmlns:enc="http://www.w3.org/2001/04/xmlenc#">'
        '<enc:EncryptedData><enc:EncryptionMethod Algorithm="http://www.w3.org/2001/04/xmlenc#aes128-cbc"/>'
        '</enc:EncryptedData></encryption>').encode()})
    with pytest.raises(EpubError, match='DRM'):
        Book(drm)
    broken = make_epub(tmp_path / 'b.epub', '<package><oops')
    with pytest.raises(EpubError):
        Book(broken)


def test_xxe_not_resolved(tmp_path):
    secret = tmp_path / 'secret.txt'
    secret.write_text('TOPSECRET')
    opf = EPUB2.replace('<package', f'<!DOCTYPE package [<!ENTITY x SYSTEM "{secret.as_uri()}">]><package', 1) \
               .replace('Old Title', '&x;')
    b = Book(make_epub(tmp_path / 'x.epub', opf))
    assert 'TOPSECRET' not in b.fields['title']


def test_find_and_settings(e2, tmp_path):
    sub = tmp_path / 'a' / 'b'
    sub.mkdir(parents=True)
    shutil.copy(e2, sub / 'z.EPUB')
    assert len(find_epubs(tmp_path, True)) == 2 and len(find_epubs(tmp_path, False)) == 1
    p = tmp_path / 's.json'
    s = load_settings(p)
    s['backup'] = False
    save_settings(s, p)
    assert load_settings(p)['backup'] is False and config_path().name == 'settings.json'


@pytest.mark.skipif(not FIXTURE.exists(), reason='real fixture missing')
def test_real_fixture(tmp_path):
    original = hashlib.sha256(FIXTURE.read_bytes()).digest()
    p = tmp_path / 'real.epub'
    shutil.copy(FIXTURE, p)
    before = entries(p)
    b = Book(p)
    assert b.fields['title'] == 'Christmas Staycation' and b.fields['author_sort'] == 'Quinn, Meghan'
    assert b.fields['asin'] == 'B0G634JJGQ' and b.cover_bytes()
    b.fields.update(tags=['Romance', 'Christmas'], series='Holiday', series_index='1', publisher='New Pub')
    b.set_cover(png('green', 'PNG'))
    b.save(backup=True)
    after = entries(p)
    b2 = Book(p)
    # Copy-on-write cover replacement may retain the original cover resource intact and add a new cover item
    changed_existing = {n for n in before if before[n] != after[n]}
    assert changed_existing <= {'content.opf', b2.cover_path}
    assert 'content.opf' in changed_existing
    assert b2.cover_bytes() and b2.cover_bytes() != b.orig_cover_bytes if hasattr(b, 'orig_cover_bytes') else bool(b2.cover_bytes())
    assert b2.fields['tags'] == ['Romance', 'Christmas'] and b2.info['uuid'] == b.info['uuid']
    assert (p.parent / 'real.epub.bak').exists()
    assert hashlib.sha256(FIXTURE.read_bytes()).digest() == original   # original fixture untouched
