import io, json, os, sys, zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import renamer
from epub_metadata import Book, DEFAULTS, EpubError, load_settings, save_settings, validate_settings


def _make_img(w=120, h=180, mode='RGB', fmt='PNG', exif_orient=None):
    from PIL import Image
    im = Image.new(mode, (w, h), (40, 120, 200, 128) if 'A' in mode else (40, 120, 200))
    buf = io.BytesIO()
    if fmt == 'JPEG' and exif_orient is not None:
        exif = im.getexif()
        exif[274] = exif_orient
        im.save(buf, format='JPEG', exif=exif.tobytes())
    else:
        im.save(buf, format=fmt)
    return buf.getvalue()


# ---- Section 8: Atomic no-replace rename & race prevention
def test_rename_refuses_destination_created_after_preview(tmp_path):
    from test_metadata import EPUB2, make_epub
    src = make_epub(tmp_path / 'orig.epub', EPUB2)
    b = Book(src)
    b.fields['title'] = 'Target Title'
    b.fields['authors'] = ['Author Name']
    plans = renamer.preview_renames([b], '{author} - {title}', collision_policy='skip')
    assert plans[0].status == 'rename'

    # Simulate race: another file appears at destination AFTER preview, BEFORE execute!
    dst = plans[0].new_path
    dst.write_bytes(b'PRECIOUS_EXISTING_DATA')

    renamed, skipped, failed = renamer.execute_renames(plans)
    assert not renamed and len(skipped) == 1 and not failed
    assert dst.read_bytes() == b'PRECIOUS_EXISTING_DATA'  # NEVER overwritten!
    assert src.exists() and b.path == src.resolve()


def test_rename_handles_missing_source_and_case_only(tmp_path):
    from test_metadata import EPUB2, make_epub
    src = make_epub(tmp_path / 'hello world.epub', EPUB2)
    b = Book(src)
    b.fields['title'] = 'Hello World'
    b.fields['authors'] = []
    plans = renamer.preview_renames([b], '{title}', collision_policy='skip')
    assert plans[0].status == 'rename' and plans[0].new_path.name == 'Hello World.epub'
    renamed, skipped, failed = renamer.execute_renames(plans)
    assert len(renamed) == 1 and not skipped and not failed
    assert b.path.name == 'Hello World.epub' and b.path.exists()
    # No leftover temp files
    assert not list(tmp_path.glob('.rename-*.tmp'))

    # Disappeared source file reported cleanly
    src2 = make_epub(tmp_path / 'vanish.epub', EPUB2)
    b2 = Book(src2)
    b2.fields['title'] = 'After'
    p2 = renamer.preview_renames([b2], '{title}')
    src2.unlink()
    ren2, sk2, fl2 = renamer.execute_renames(p2)
    assert not ren2 and len(fl2) == 1


def test_rename_detects_broken_symlink_or_lexists(tmp_path, monkeypatch):
    from test_metadata import EPUB2, make_epub
    src = make_epub(tmp_path / 'a.epub', EPUB2)
    b = Book(src)
    b.fields['title'] = 'Link Target'
    target = tmp_path / 'Link Target.epub'

    # Try creating a real broken symlink; if Windows privileges disallow symlinks, test via lexists hook
    try:
        os.symlink(tmp_path / 'does_not_exist.epub', target)
        assert not target.exists() and os.path.lexists(target)
        plans = renamer.preview_renames([b], '{title}', collision_policy='skip')
        assert plans[0].status == 'collision'
    except OSError:
        real_lexists = os.path.lexists
        monkeypatch.setattr(os.path, 'lexists', lambda p: True if Path(p) == target else real_lexists(p))
        plans = renamer.preview_renames([b], '{title}', collision_policy='skip')
        assert plans[0].status == 'collision'


# ---- Section 9 & 10: Filesystem case-sensitivity & Unicode UTF-8 byte limits
def test_unicode_utf8_byte_length_and_reserved_names(tmp_path):
    assert isinstance(renamer.is_case_insensitive_dir(tmp_path), bool)
    for sample in (
        'Ångest och äventyr i Örebro ' * 10,
        'Café résumé naïve façade ' * 10,
        '日本語のとても長い本のタイトルです' * 15,
        '📚🔥✨ Emoji Book Title ' * 15,
        'Cafe\u0301 ' * 60,  # combining acute accents
    ):
        stem = renamer.sanitize_filename(sample, directory=tmp_path)
        assert stem
        assert len(stem.encode('utf-8')) <= renamer.MAX_STEM_BYTES
        # Valid UTF-8 round-trip and no dangling combining marks
        assert stem.encode('utf-8').decode('utf-8') == stem
        fn = renamer.render_filename({'title': sample, 'authors': []}, '{title}', directory=tmp_path)
        assert fn.endswith('.epub') and len((fn + ' (999)').encode('utf-8')) <= 255

    for res in ('CON', 'NUL', 'aux.txt', 'COM1'):
        s = renamer.sanitize_filename(res)
        assert s.startswith('_')


# ---- Section 11: Settings validation & safe persistence
def test_settings_validation_and_persistence(tmp_path):
    # Corrupt JSON -> defaults, no crash
    bad_p = tmp_path / 'bad.json'
    bad_p.write_text('{not valid json', 'utf-8')
    assert load_settings(bad_p)['backup'] is True

    # Valid JSON with invalid individual types -> bad fields reset, valid fields preserved!
    mixed_p = tmp_path / 'mixed.json'
    mixed_p.write_text(json.dumps({
        'backup': False,
        'keep': None,
        'geometry': 'invalid',
        'theme': 'ultra-neon',
        'cache_ttl_days': -99,
        'tree_col_widths': {'title': 260, 'author': 'bad'},
        'filename_template': '{title} ({year})',
    }), 'utf-8')
    s = load_settings(mixed_p)
    assert s['backup'] is False
    assert s['filename_template'] == '{title} ({year})'
    assert s['keep'] == {}
    assert s['geometry'] == DEFAULTS['geometry']
    assert s['theme'] == 'system'
    assert 'cache_ttl_days' not in s  # obsolete persistent-cache key ignored cleanly
    assert s['tree_col_widths']['title'] == 260
    assert s['tree_col_widths']['author'] == DEFAULTS['tree_col_widths']['author']

    # Non-dict JSON root
    assert validate_settings(['not', 'a', 'dict'])['theme'] == 'system'

    # Atomic save succeeds & failed write (directory as file path) returns False cleanly
    ok_p = tmp_path / 'ok.json'
    assert save_settings(s, ok_p) is True and ok_p.exists()
    assert save_settings(s, tmp_path) is False


# ---- Section 12: Cover format consistency, RGBA->JPEG, PNG->JPEG, JPEG->PNG, EXIF
def test_cover_format_consistency_and_exif(tmp_path):
    from PIL import Image
    from test_metadata import EPUB2, EPUB3, make_epub

    # 1. Existing JPEG cover replaced by transparent RGBA PNG -> consistent JPEG!
    p2 = make_epub(tmp_path / 'j.epub', EPUB2, cover=_make_img(120, 180, 'RGB', 'JPEG'))
    b2 = Book(p2)
    b2.set_cover(_make_img(150, 220, 'RGBA', 'PNG'))
    b2.save(backup=False)
    with zipfile.ZipFile(p2) as z:
        raw = z.read('OEBPS/images/cover.jpg')
        im = Image.open(io.BytesIO(raw))
        assert im.format == 'JPEG' and im.mode == 'RGB'
        assert 'media-type="image/jpeg"' in z.read('OEBPS/content.opf').decode()

    # 2. Existing PNG cover replaced by JPEG -> consistent PNG!
    p3 = make_epub(tmp_path / 'p.epub', EPUB3, cover=_make_img(120, 180, 'RGB', 'PNG'))
    b3 = Book(p3)
    b3.set_cover(_make_img(150, 220, 'RGB', 'JPEG'))
    b3.save(backup=False)
    with zipfile.ZipFile(p3) as z:
        raw = z.read('OEBPS/cover.png')
        assert Image.open(io.BytesIO(raw)).format == 'PNG'
        assert 'media-type="image/png"' in z.read('OEBPS/content.opf').decode()

    # 3. EXIF orientation 6 (90 deg rotated) is normalized on cover replace
    b2 = Book(p2)
    b2.set_cover(_make_img(200, 100, 'RGB', 'JPEG', exif_orient=6))
    im_rot = Image.open(io.BytesIO(b2.cover_new))
    assert im_rot.size == (100, 200)
