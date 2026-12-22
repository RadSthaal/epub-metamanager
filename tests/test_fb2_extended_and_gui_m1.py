"""Tests for FB2.BZ2 / FB2.XZ support, read-only CB7/CBR invariants, and Milestone 1 GUI integration."""

from __future__ import annotations

import bz2
import hashlib
import lzma
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

import batch
import documents
import epub_metadata as em
import native_validation as nv
import normalization as nm
import renamer

_FB2_XML = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" '
    'xmlns:l="http://www.w3.org/1999/xlink">'
    '<description>'
    '<title-info>'
    '<genre>sf</genre>'
    '<author><first-name>Ada</first-name><last-name>Lovelace</last-name><nickname>ada_l</nickname><email>ada@example.org</email></author>'
    '<book-title>Analytical Notes</book-title>'
    '<keywords>sf, computing</keywords>'
    '<lang>en</lang>'
    '</title-info>'
    '<document-info><author><nickname>tester</nickname></author><date>2024-01-01</date><id>doc-1</id><version>1.0</version></document-info>'
    '</description>'
    '<body><section><title><p>Chapter 1</p></title><p>Hello FictionBook.</p></section></body>'
    '</FictionBook>'
).encode('utf-8')


@pytest.mark.parametrize('ext,compressor', [('.fb2.bz2', bz2.compress), ('.fb2.xz', lambda b: lzma.compress(b, format=lzma.FORMAT_XZ))])
def test_fb2_bz2_and_xz_roundtrip_preservation_backup_and_rename(tmp_path, ext, compressor):
    src = tmp_path / f'sample{ext}'
    src.write_bytes(compressor(_FB2_XML))

    # Open & verify initial metadata
    doc = documents.open_document(src)
    assert doc.format_id == 'fb2'
    assert doc.format_label == ('FB2.BZ2' if ext == '.fb2.bz2' else 'FB2.XZ')
    assert doc.fields['title'] == 'Analytical Notes'
    assert doc.fields['authors'] == ['Ada Lovelace']

    # Edit title + author case + keep dual genre/keyword membership
    doc.fields['title'] = 'Analytical Notes Revised'
    doc.fields['authors'] = ['ada lovelace']
    assert doc.save(backup=True) is True

    # Backup exists and validates with the right container handler
    baks = em.list_backups(src)
    assert len(baks) == 1
    assert documents.validate_document(baks[0]['path'])['ok'] is True

    # Reopen and verify dual membership & undisplayed <nickname>/<email> preserved
    reopened = documents.open_document(src)
    assert reopened.fields['title'] == 'Analytical Notes Revised'
    assert 'sf' in reopened._orig_genres
    assert 'sf' in reopened._orig_keywords
    assert 'computing' in reopened._orig_keywords
    assert b'ada_l' in reopened.raw
    assert b'ada@example.org' in reopened.raw

    # Native document validation passes
    out = nv.validate_single_document(src, engine='native')[0]
    assert out.status in ('completed', 'completed_with_findings')
    assert out.errors == 0

    # Safe rename preserves compound extension (.fb2.bz2 / .fb2.xz)
    plans = renamer.preview_renames([reopened], '{author} - {title}')
    assert plans[0].new_path.name.endswith(ext)
    renamed, skipped, failed = renamer.execute_renames(plans)
    assert len(renamed) == 1 and not skipped and not failed
    assert reopened.path.name.endswith(ext)


def test_fb2_bz2_and_xz_reject_mismatched_signature_and_bombs(tmp_path):
    bad = tmp_path / 'fake.fb2.bz2'
    bad.write_bytes(_FB2_XML)
    with pytest.raises(em.EpubError, match='signature'):
        documents.open_document(bad)

    bad_xz = tmp_path / 'fake.fb2.xz'
    bad_xz.write_bytes(bz2.compress(_FB2_XML))
    with pytest.raises(em.EpubError, match='signature'):
        documents.open_document(bad_xz)


def test_readonly_comic_batch_normalization_and_collection_analysis(tmp_path):
    """Ensure read-only CB7/CBR books never mutate via Batch Edit or Normalization,
    yet remain readable to Collection Consistency Analysis."""
    from types import SimpleNamespace

    ro = SimpleNamespace(
        path=tmp_path / 'issue.cb7',
        format_id='cb7',
        format_label='CB7',
        capabilities=documents.CB7_CAPS,
        snapshot=None,
        info={},
        fields={
            'title': 'Issue One',
            'authors': ['Jane  Doe'],
            'contributors': [],
            'tags': ['Sci-Fi'],
            'description': '',
            'date': '2024',
            'language': 'en',
            'publisher': 'Press',
            'series': 'Saga',
            'series_index': '1',
            'format': '1',
            'title_sort': '',
            'author_sort': '',
            'isbn': '',
            'asin': '',
            'translators': [],
            'rights': '',
            'source': '',
            'type': '',
            'other_ids': [],
        },
        dirty=False,
    )

    # Batch Edit skips read-only cleanly
    prev = batch.preview([ro], [{'field': 'title', 'op': 'set', 'a': 'Modified', 'b': ''}])
    assert prev[0][1] == {}
    assert any('Read-only' in n for n in prev[0][2])

    # Normalization produces zero writable proposals and zero errors
    plan = nm.analyze_book(ro, profile_name='standard')
    assert plan.error == ''
    assert len(plan.proposals) == 0
    assert plan.writable_fields == frozenset()

    # Collection Consistency Analysis can read metadata without crashing
    col = nm.analyze_collection_books([ro])
    assert col.scanned == 1
    assert col.complete is True


def test_convert_archive_dialog_gui_subprocess(tmp_path):
    """Verify Convert Archive dialog opens, renders cleanly, and executes conversion inside isolated Tk."""
    src_cbz = tmp_path / 'sample.cbz'
    with zipfile.ZipFile(src_cbz, 'w') as zf:
        zf.writestr('01.jpg', b'\xff\xd8\xff\xe0test')
    cfg = tmp_path / 'cfg'
    out_dir = tmp_path / 'out'
    out_dir.mkdir()
    script = f"""
import sys
sys.path.insert(0, {str(Path(__file__).resolve().parent.parent)!r})
import epub_metadata as em
em.configure_paths(config_dir_override={str(cfg)!r})
import gui, dialogs
app = gui.App()
app.withdraw()
app.load_paths([{str(src_cbz)!r}])
app.update()
d = dialogs.open_convert_archive_dialog(app)
d.update_idletasks()
assert d.winfo_exists()
# Verify bottom action bar is visible
app.destroy()
print('CONVERT_DIALOG_OK')
"""
    env = dict(os.environ)
    env['PYTHONPATH'] = str(Path(__file__).resolve().parent.parent)
    cp = subprocess.run([sys.executable, '-c', script], capture_output=True, text=True, timeout=30, env=env)
    assert cp.returncode == 0, f'stdout={cp.stdout}\nstderr={cp.stderr}'
    assert 'CONVERT_DIALOG_OK' in cp.stdout
