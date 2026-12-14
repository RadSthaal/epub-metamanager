import hashlib, io, shutil, sys, zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import batch, renamer
from epub_metadata import Book, validate_epub

WORKSPACE = Path(__file__).resolve().parent.parent.parent


def _discover_8_books():
    """Find the 8 supplied EPUBs from either the unpacked folder or zip archive (read-only)."""
    for d in WORKSPACE.iterdir():
        if d.is_dir() and '8 filer' in d.name:
            found = sorted(p for p in d.rglob('*') if p.is_file() and p.suffix.lower() == '.epub')
            if len(found) == 8:
                return ('dir', found)
    for z in WORKSPACE.glob('*.zip'):
        if '8 filer' in z.name:
            return ('zip', z)
    return (None, None)


def _png_rgba():
    from PIL import Image
    im = Image.new('RGBA', (160, 240), (30, 140, 210, 180))
    buf = io.BytesIO()
    im.save(buf, format='PNG')
    return buf.getvalue()


KIND, SOURCE = _discover_8_books()


@pytest.mark.skipif(KIND is None, reason='Supplied 8-book EPUB set not present in workspace')
def test_all_eight_supplied_epubs_end_to_end(tmp_path):
    extracted = []
    if KIND == 'dir':
        orig_hashes = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in SOURCE}
        for p in SOURCE:
            dst = tmp_path / p.name
            shutil.copy2(p, dst)
            extracted.append(dst)
    else:
        orig_hashes = {SOURCE: hashlib.sha256(SOURCE.read_bytes()).hexdigest()}
        with zipfile.ZipFile(SOURCE) as z:
            for info in z.infolist():
                if info.filename.lower().endswith('.epub'):
                    dst = tmp_path / Path(info.filename).name
                    dst.write_bytes(z.read(info))
                    extracted.append(dst)
    assert len(extracted) == 8

    books = []
    for p in extracted:
        # 1. Open, parse & structural validation
        val = validate_epub(p)
        assert val['ok'], f'{p.name}: {val["errors"]}'
        b = Book(p)
        orig_title = b.fields['title']
        assert orig_title

        # Snapshot SHA-256 of all non-OPF archive entries
        with zipfile.ZipFile(p) as z:
            before_hashes = {n: hashlib.sha256(z.read(n)).digest() for n in z.namelist() if n != b.opf_name}

        # 2. Edit title & author, save with backup, verify preservation of unrelated resources
        b.fields['title'] = orig_title + ' (Edited)'
        b.fields['authors'] = list(b.fields['authors']) + ['Co Author']
        assert b.save(backup=True)
        assert p.with_name(p.name + '.bak').exists()

        b2 = Book(p)
        assert b2.fields['title'] == orig_title + ' (Edited)'
        assert 'Co Author' in b2.fields['authors']
        with zipfile.ZipFile(p) as z:
            first = z.infolist()[0]
            assert first.filename == 'mimetype' and first.compress_type == zipfile.ZIP_STORED
            after_hashes = {n: hashlib.sha256(z.read(n)).digest() for n in z.namelist() if n != b2.opf_name}
        assert before_hashes == after_hashes, f'Unrelated entry changed in {p.name}'

        # 3. Cover replacement with transparent PNG -> format consistent with extension & MIME
        b2.set_cover(_png_rgba())
        assert b2.save(backup=False)
        from PIL import Image
        b3 = Book(p)
        assert b3.cover_bytes()
        cov_fmt = Image.open(io.BytesIO(b3.cover_bytes())).format
        if b3.cover_path.lower().endswith(('.jpg', '.jpeg')):
            assert cov_fmt == 'JPEG'
        elif b3.cover_path.lower().endswith('.png'):
            assert cov_fmt == 'PNG'

        # 4. Safe filename rename
        b3.fields['title'] = orig_title
        b3.fields['authors'] = b.orig['authors'][:-1] if len(b.orig['authors']) > 1 else b.orig['authors']
        plans = renamer.preview_renames([b3], '{title} ({author})', collision_policy='disambiguate')
        ren, sk, fl = renamer.execute_renames(plans)
        assert (len(ren) == 1 or plans[0].status == 'unchanged') and not sk and not fl and b3.path.exists()
        books.append(b3)

    # 5. Batch operations across all 8 books
    snap = batch.apply(books, [
        {'field': 'tags', 'op': 'add_tags', 'a': 'IntegrationTest', 'b': ''},
        {'field': 'author_sort', 'op': 'gen_sort', 'a': 'Lastname, Firstname', 'b': ''},
    ])
    assert all('IntegrationTest' in bk.fields['tags'] for bk in books)
    batch.undo(snap)
    assert all('IntegrationTest' not in bk.fields['tags'] for bk in books)

    # 6. Original files untouched byte-for-byte
    for orig_p, expected_sha in orig_hashes.items():
        assert hashlib.sha256(orig_p.read_bytes()).hexdigest() == expected_sha
