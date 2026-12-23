"""Stage G regression tests: Batch Processing Profiles, combined single-candidate transactions, and security."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import threading
import zipfile
from pathlib import Path

import pytest

import batch_profiles as bp
import epub_metadata as em


def _sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _make_epub(path: Path, title: str = 'The  Star   Book', author: str = 'Jane Doe', year: str = '2024', drm: bool = False) -> Path:
    with zipfile.ZipFile(path, 'w') as zf:
        zf.writestr('mimetype', 'application/epub+zip', zipfile.ZIP_STORED)
        zf.writestr(
            'META-INF/container.xml',
            '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0">'
            '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>',
        )
        zf.writestr(
            'OEBPS/content.opf',
            '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">'
            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
            '<dc:identifier id="uid">urn:uuid:88888888-8888-8888-8888-888888888888</dc:identifier>'
            f'<dc:title>{title}</dc:title><dc:creator>{author}</dc:creator>'
            f'<dc:date>{year}-05-01</dc:date><dc:language>en</dc:language></metadata>'
            '<manifest>'
            '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
            '<item id="c1" href="c1.xhtml" media-type="application/xhtml+xml"/>'
            '<item id="css" href="s.css" media-type="text/css"/>'
            '</manifest><spine><itemref idref="c1"/></spine></package>',
        )
        zf.writestr(
            'OEBPS/nav.xhtml',
            '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
            '<head><title>Nav</title></head><body><nav epub:type="toc"><ol><li><a href="c1.xhtml">Ch 1</a></li></ol></nav></body></html>',
        )
        zf.writestr(
            'OEBPS/c1.xhtml',
            '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>C1</title><link rel="stylesheet" href="s.css"/></head>'
            '<body><p>Hello promotional phrase here.</p></body></html>',
        )
        zf.writestr('OEBPS/s.css', 'body { color: #111; background-color: #fff; }')
        if drm:
            zf.writestr('META-INF/rights.xml', '<rights/>')
    return path


def test_batch_profiles_are_gui_independent():
    code = "import sys, batch_profiles; assert 'tkinter' not in sys.modules"
    p = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True)
    assert p.returncode == 0, p.stderr or p.stdout


def test_profile_store_crud_and_import_security(tmp_path):
    store = bp.ProfileStore(tmp_path / 'profiles.json')
    prof = bp.make_default_cleanup_and_style_profile()
    store.put(prof)
    assert len(store.list_profiles()) == 1
    dup = store.duplicate(prof.profile_id, 'My Copy')
    assert dup.name == 'My Copy' and len(store.list_profiles()) == 2
    exp = store.export_profile(prof.profile_id, tmp_path / 'exported.json')
    imp = store.import_profile(exp)
    assert imp.profile_id != prof.profile_id
    store.delete(dup.profile_id)
    assert len(store.list_profiles()) == 2

    # Reject unknown operation / forbidden code keys / extra fields
    for bad in (
        {'name': 'Evil', 'steps': [{'operation_id': 'os.system'}]},
        {'name': 'Evil', 'steps': [{'operation_id': 'metadata.edit', 'params': {'command': 'whoami'}}]},
        {'name': 'Evil', 'steps': [], 'exec': 'print(1)'},
    ):
        with pytest.raises(ValueError):
            bp.validate_profile_dict(bad)


def test_combined_single_candidate_dry_run_apply_and_backup_recovery(tmp_path):
    ep = _make_epub(tmp_path / 'orig.epub', title='The  Star   Book', author='Jane Doe', year='2024')
    orig_bytes = ep.read_bytes()
    orig_sha = _sha256(ep)

    prof = bp.BatchProfile(
        profile_id='combo',
        name='Combo',
        description='Multi-step single candidate',
        steps=(
            bp.ProfileStep('s1', 'metadata.normalize', 'Normalize', True, {'profile': 'standard'}),
            bp.ProfileStep('s2', 'metadata.author_sort', 'Author Sort', True, {'format': 'Firstname Lastname'}),
            bp.ProfileStep('s3', 'content.find_replace', 'Replace phrase', True, {'query': 'promotional phrase', 'replacement': 'story'}),
            bp.ProfileStep('s4', 'epub.appearance', 'Forced dark', True, {'mode': 'forced', 'theme': 'dark'}),
            bp.ProfileStep('s5', 'file.rename', 'Rename', True, {'template': '{author} - {title} ({year})'}),
            bp.ProfileStep('s6', 'validation.native', 'Audit', True, {'engine': 'native'}),
        ),
        policy=bp.ProfilePolicy(backup=True, reject_new_errors=True),
    )

    # Dry run leaves disk byte-identical
    dry = bp.execute_batch_profile(prof, [ep], dry_run=True)
    assert not dry.documents[0].committed
    assert dry.documents[0].status == 'dry_run'
    assert _sha256(ep) == orig_sha and ep.exists()

    # Live combined execution -> ONE verified backup, renamed output, all edits applied!
    rep = bp.execute_batch_profile(prof, [ep], dry_run=False)
    doc_out = rep.documents[0]
    assert doc_out.committed and doc_out.status == 'committed', rep.to_text()
    assert doc_out.backup_path is not None and doc_out.backup_path.read_bytes() == orig_bytes
    assert len(list(tmp_path.glob('orig.epub.bak*'))) == 1
    assert doc_out.final_path != ep and doc_out.final_path.is_file()
    final_book = em.Book(doc_out.final_path)
    assert final_book.fields['author_sort'] == 'Jane Doe'
    assert '  ' not in final_book.fields['title']
    with zipfile.ZipFile(doc_out.final_path) as z:
        html = z.read('OEBPS/c1.xhtml').decode('utf-8')
        assert 'story' in html and 'promotional phrase' not in html
        assert 'prefers-color-scheme' in html or '!important' in html


def test_preflight_collision_dirty_drm_and_cancel(tmp_path):
    ep1 = _make_epub(tmp_path / 'a.epub', title='Same', author='Author', year='2020')
    ep2 = _make_epub(tmp_path / 'b.epub', title='Same', author='Author', year='2020')
    ep_drm = _make_epub(tmp_path / 'drm.epub', title='Locked', author='Author', year='2020', drm=True)

    # Duplicate destination collision refused in preflight
    prof_ren = bp.BatchProfile(
        'ren', 'Rename', '', (bp.ProfileStep('r', 'file.rename', 'Rename', True, {'template': '{author} - {title}'}),),
    )
    pfs = bp.preflight_batch_profile(prof_ren, [ep1, ep2])
    assert all(not p.allowed and 'Duplicate rename' in p.reason for p in pfs)

    # DRM refused under refuse policy
    prof_ref = bp.BatchProfile(
        'ed', 'Edit', '', (bp.ProfileStep('e', 'content.find_replace', 'FR', True, {'query': 'x', 'replacement': 'y'}),),
        policy=bp.ProfilePolicy(unsupported_action='refuse'),
    )
    rep_drm = bp.execute_batch_profile(prof_ref, [ep_drm])
    assert rep_drm.documents[0].status == 'refused' and not rep_drm.documents[0].committed

    # Unrelated dirty staged edits refused
    book = em.Book(ep1)
    book.fields['publisher'] = 'Unsaved Edit'
    assert book.dirty
    rep_dirty = bp.execute_batch_profile(prof_ref, [book])
    assert rep_dirty.documents[0].status == 'refused' and 'unsaved' in rep_dirty.documents[0].summary.lower()

    # Cancellation
    ev = threading.Event()
    ev.set()
    rep_cancel = bp.execute_batch_profile(prof_ref, [ep1], cancel_event=ev)
    assert rep_cancel.cancelled and rep_cancel.documents[0].status == 'cancelled'
