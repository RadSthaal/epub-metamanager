"""Focused regression tests for v1.0.0-beta.3 usability and customization improvements."""
import json
import subprocess
import sys
import textwrap
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import app_info
import epub_metadata as em
import genres
import gui


def _make_epub(path: Path):
    opf = '''<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:identifier id="uid">urn:uuid:11111111-2222-3333-4444-555555555555</dc:identifier>
    <dc:title>Usability Fixture</dc:title>
    <dc:creator>Test Author</dc:creator>
    <dc:publisher>Original Press</dc:publisher>
    <dc:language>en</dc:language>
    <dc:subject>Science Fiction</dc:subject>
    <meta property="dcterms:modified">2026-01-01T00:00:00Z</meta>
  </metadata>
  <manifest>
    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
    <item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/>
  </manifest>
  <spine><itemref idref="ch1"/></spine>
</package>'''
    nav = '''<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">
<head><title>Contents</title></head><body><nav epub:type="toc"><ol><li><a href="ch1.xhtml">Ch 1</a></li></ol></nav></body></html>'''
    ch1 = '''<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Ch 1</title></head>
<body><p>Normal prose.</p><p><a href="https://spam.example/x">Spam</a></p></body></html>'''
    container = '''<?xml version="1.0" encoding="utf-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>'''
    with zipfile.ZipFile(path, 'w') as zf:
        zf.writestr('mimetype', 'application/epub+zip', compress_type=zipfile.ZIP_STORED)
        zf.writestr('META-INF/container.xml', container, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr('OEBPS/content.opf', opf, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr('OEBPS/nav.xhtml', nav, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr('OEBPS/ch1.xhtml', ch1, compress_type=zipfile.ZIP_DEFLATED)
    return path


def test_os_info_detection_and_fallbacks():
    osi = app_info.get_os_info()
    assert osi['summary'] and osi['arch'] and osi['python']
    assert app_info._parse_linux_os_release('/nonexistent/os-release') == {}


def test_metadata_change_color_states_refinement_and_repeated_or_failed_saves():
    # Unchanged -> neutral (NOT blue!)
    assert gui.compute_field_change_state('Title', 'Title', 'Title') == 'unchanged'
    # Unsaved edit -> amber
    assert gui.compute_field_change_state('Title', 'Title', 'Title 2') == 'pending_modified'
    # Failed save keeps saved_val == 'Title' -> STILL pending_modified (never green!)
    assert gui.compute_field_change_state('Title', 'Title', 'Title 2') == 'pending_modified'
    # Successful save -> green
    assert gui.compute_field_change_state('Title', 'Title 2', 'Title 2') == 'saved_modified'
    # Repeated edit after save -> amber again; revert to original & save -> unchanged
    assert gui.compute_field_change_state('Title', 'Title 2', 'Title 3') == 'pending_modified'
    assert gui.compute_field_change_state('Title', 'Title', 'Title') == 'unchanged'
    # Pending vs saved removals clearly distinguished
    assert gui.compute_field_change_state('Pub', 'Pub', '') == 'pending_removed'
    assert gui.compute_field_change_state('Pub', '', '') == 'saved_removed'

    # Genre change states: unchanged selected stays absent (keeps default blue), changes get semantic states
    gmap = gui.compute_genre_change_states(['Fantasy', 'Mystery'], ['Fantasy', 'Mystery'], ['Fantasy', 'Sci-Fi'])
    assert 'fantasy' not in gmap
    assert gmap['sci-fi'] == 'pending_added'
    assert gmap['mystery'] == 'pending_removed'
    gmap_saved = gui.compute_genre_change_states(['Fantasy', 'Mystery'], ['Fantasy', 'Sci-Fi'], ['Fantasy', 'Sci-Fi'])
    assert 'fantasy' not in gmap_saved
    assert gmap_saved['sci-fi'] == 'saved_added'
    assert gmap_saved['mystery'] == 'saved_removed'


def test_genre_catalog_merge_parent_cycle_safety_and_fb2_mapping(tmp_path):
    gp = tmp_path / 'genres.json'
    cat = genres.GenreCatalog(path=gp)
    cat.add_genre('Space Opera')
    cat.add_genre('Hard Sci-Fi')
    cat.set_parent('Space Opera', 'Science Fiction')
    cat.set_parent('Hard Sci-Fi', 'Space Opera')

    # Cycle must be blocked
    with pytest.raises(ValueError, match='Circular'):
        cat.set_parent('Science Fiction', 'Hard Sci-Fi')

    # Merge Space Opera -> Science Fiction: Hard Sci-Fi safely reparented to Science Fiction, alias added
    cat.merge_genre('Space Opera', 'Science Fiction', add_alias=True)
    assert 'Space Opera' not in cat.genres
    assert cat.resolve('Space Opera') == 'Science Fiction'
    assert cat.get_parents('Hard Sci-Fi') == ['Science Fiction']

    # FB2 standardized genre mapping remains unaffected
    import documents
    assert documents._FB2_LABEL_TO_CODE.get('science fiction') == 'sf'


def test_settings_validation_for_new_usability_keys():
    s = em.validate_settings({
        'cleanup_preview_mode': 'panel',
        'cleanup_geo_compact': '900x580+20+20',
        'cleanup_geo_panel': '1260x660+20+20',
        'genre_height': 240,
        'desc_height': 10,
        'show_change_indicators': False,
        'field_visibility': {'epub': {'publisher': False}, 'pdf': {'title': True}, 'bogus': {'x': True}},
    })
    assert s['cleanup_preview_mode'] == 'panel'
    assert s['genre_height'] == 240 and s['desc_height'] == 10
    assert s['show_change_indicators'] is False
    assert s['field_visibility'] == {'epub': {'publisher': False}, 'pdf': {'title': True}}

    # Invalid values fall back safely
    bad = em.validate_settings({'cleanup_preview_mode': 'invalid', 'genre_height': 9999, 'desc_height': 1})
    assert bad['cleanup_preview_mode'] == 'hover'
    assert bad['genre_height'] == 120 and bad['desc_height'] == 5


def test_gui_usability_preview_modes_os_bar_resize_visibility_and_badges(tmp_path):
    ep = _make_epub(tmp_path / 'book.epub')
    cfg = tmp_path / 'isolated_cfg'
    cfg.mkdir()

    script = textwrap.dedent(f'''
        import os, sys
        from pathlib import Path
        sys.path.insert(0, {str(ROOT)!r})
        import epub_metadata as em
        em.configure_paths(config_dir_override=Path({str(cfg)!r}))
        import app_info, dialogs, gui

        app = gui.App(skip_wizard=True)
        try:
            app.geometry('1120x740+40+40')
            app.load_paths([{str(ep)!r}], async_load=False)
            app.update()

            # 1. Status bar OS info + privacy-safe diagnostics
            mode_txt = app.mode_lbl.cget('text')
            osi = app_info.get_os_info()
            assert osi['summary'] in mode_txt and 'Mode:' in mode_txt
            diag = dialogs.build_diagnostic_report(app)
            assert osi['summary'] in diag and osi['arch'] in diag
            user_name = os.environ.get('USERNAME') or os.environ.get('USER') or ''
            if len(user_name) >= 3:
                assert user_name not in diag

            # 2. Content Cleanup preview modes: default hover, mutually exclusive, persistent, compact vs panel
            dialogs.open_content_cleanup(app)
            app.update()
            cc = app._open_dialogs[-1]
            h = cc._cleanup_hooks
            assert h['panel_state']['mode'] == 'hover'
            assert h['hover_ctrl'].enabled is True and h['panel_state']['visible'] is False
            h['set_preview_mode']('panel')
            app.update()
            assert h['hover_ctrl'].enabled is False and h['panel_state']['visible'] is True
            assert app.settings['cleanup_preview_mode'] == 'panel'
            h['set_preview_mode']('disabled')
            app.update()
            assert h['hover_ctrl'].enabled is False and h['panel_state']['visible'] is False
            assert app.settings['cleanup_preview_mode'] == 'disabled'
            cc.destroy()

            # 3. Resizable Genre & Description heights + Reset Layout
            app.genre_sel.set_canvas_height(220)
            app._save_genre_height(220)
            app._save_desc_height(9)
            reloaded_s = em.load_settings()
            assert reloaded_s['genre_height'] == 220 and reloaded_s['desc_height'] == 9
            app.reset_layout()
            assert app.genre_sel.get_canvas_height() == 120
            assert app.settings['desc_height'] == 5

            # 4. Field visibility hides widget WITHOUT clearing metadata or Keep state
            bk = app.cur
            assert bk.fields['publisher'] == 'Original Press'
            app.settings['field_visibility'] = {{'epub': {{'publisher': False}}}}
            app._apply_format_capabilities(bk)
            app.update()
            assert bk.fields['publisher'] == 'Original Press'
            assert app.keep['publisher'].get() is True

            # 5. Metadata change badges: neutral when unchanged, amber on edit, hidden when disabled
            assert app.change_badges['title'].cget('text') == ''
            bk.fields['title'] = 'Edited Title'
            app._update_change_indicators(bk)
            assert 'Unsaved' in app.change_badges['title'].cget('text')
            app.settings['show_change_indicators'] = False
            app._update_change_indicators(bk)
            assert app.change_badges['title'].cget('text') == ''

            print('USABILITY_GUI_OK')
        finally:
            try:
                app.destroy()
            except Exception:
                pass
    ''')
    cp = subprocess.run([sys.executable, '-c', script], capture_output=True, text=True, timeout=60)
    assert cp.returncode == 0, f'STDOUT:\n{cp.stdout}\nSTDERR:\n{cp.stderr}'
    assert 'USABILITY_GUI_OK' in cp.stdout


def test_hidden_fields_save_safety_change_lifecycle_and_catalog_isolation(tmp_path):
    """Verify: (4) hidden fields never lose data on save, (5) indicators across repeated/failed saves,
    undo, backup restore & doc switch, and (6) catalog rename/merge/delete never silently edits books."""
    ep1 = _make_epub(tmp_path / 'book_a.epub')
    ep2 = _make_epub(tmp_path / 'book_b.epub')
    cfg = tmp_path / 'isolated_cfg2'
    cfg.mkdir()

    script = textwrap.dedent(f'''
        import sys
        from pathlib import Path
        sys.path.insert(0, {str(ROOT)!r})
        import epub_metadata as em
        em.configure_paths(config_dir_override=Path({str(cfg)!r}))
        import documents, gui

        app = gui.App(skip_wizard=True)
        try:
            app.geometry('1100x720+40+40')
            app.load_paths([{str(ep1)!r}, {str(ep2)!r}], async_load=False)
            app.update()

            iids = list(app.books.keys())
            b1 = app.books[iids[0]]
            b2 = app.books[iids[1]]

            # ---- (4) Hide publisher & description, edit title, save & reopen -> hidden fields untouched
            app.settings['field_visibility'] = {{'epub': {{'publisher': False, 'description': False}}}}
            app._apply_format_capabilities(b1)
            app.update()
            b1_orig_pub = b1.fields['publisher']
            assert b1_orig_pub == 'Original Press'
            assert app.keep['publisher'].get() is True

            # Edit visible title via widget + trigger changed()
            app.vars['title'].set('Saved Once Title')
            app.update()
            assert b1.fields['title'] == 'Saved Once Title'
            assert b1.fields['publisher'] == 'Original Press'
            assert 'Unsaved' in app.change_badges['title'].cget('text')
            assert app.change_badges['publisher'].cget('text') == ''

            # ---- (5a) Failed save MUST NOT mark field as Saved (green)
            real_save = b1.save
            def _fail_save(*a, **k):
                raise OSError('Simulated disk failure')
            b1.save = _fail_save
            try:
                b1.save(backup=True)
            except OSError:
                pass
            b1.save = real_save
            app._update_change_indicators(b1)
            assert 'Unsaved' in app.change_badges['title'].cget('text')
            assert 'Saved' not in app.change_badges['title'].cget('text')

            # ---- (5b) Successful Save #1 -> green Saved badge; hidden publisher still preserved on disk
            b1.save(backup=True)
            app._update_change_indicators(b1)
            assert 'Saved' in app.change_badges['title'].cget('text')
            reopened = documents.open_document(b1.path)
            assert reopened.fields['publisher'] == 'Original Press'
            assert reopened.fields['title'] == 'Saved Once Title'

            # ---- (5c) Repeated edit -> amber Unsaved -> Undo -> back to Saved; Edit again -> Save #2 -> green Saved
            app.vars['title'].set('Second Edit Title')
            app.update()
            assert 'Unsaved' in app.change_badges['title'].cget('text')
            app.undo_action()
            app.update()
            assert b1.fields['title'] == 'Saved Once Title'
            assert 'Saved' in app.change_badges['title'].cget('text')

            app.vars['title'].set('Saved Twice Title')
            app.update()
            b1.save(backup=True)
            app._update_change_indicators(b1)
            assert 'Saved' in app.change_badges['title'].cget('text')

            # ---- (5d) Switch between Book A (saved edits) and Book B (clean) -> no cross-book leakage
            app.tree.selection_set(iids[1])
            app.on_select()
            app.update()
            assert app.cur is b2
            assert app.change_badges['title'].cget('text') == ''
            app.tree.selection_set(iids[0])
            app.on_select()
            app.update()
            assert app.cur is b1
            assert 'Saved' in app.change_badges['title'].cget('text')

            # ---- (5e) Backup restoration restores original file -> change badge returns to neutral unchanged
            baks = em.list_backups(b1.path)
            assert baks
            earliest_bak = sorted(baks, key=lambda x: x['path'].name)[0]['path']
            em.restore_backup(b1.path, earliest_bak, validator=documents.validate_document)
            restored_b1 = documents.open_document(b1.path)
            app.replace_loaded_book(b1, restored_b1)
            app.update()
            assert app.cur.fields['title'] == 'Usability Fixture'
            assert app.change_badges['title'].cget('text') == ''

            # ---- (6) Genre catalog rename / merge / delete NEVER silently modifies loaded or on-disk books
            orig_tags_b1 = list(app.cur.fields['tags'])
            orig_tags_b2 = list(b2.fields['tags'])
            assert 'Science Fiction' in orig_tags_b1
            app.catalog.rename_genre('Science Fiction', 'Sci-Fi Renamed')
            app.catalog.add_genre('Speculative')
            app.catalog.merge_genre('Sci-Fi Renamed', 'Speculative', add_alias=True)
            app.catalog.delete_genre('Speculative')
            assert app.cur.fields['tags'] == orig_tags_b1
            assert b2.fields['tags'] == orig_tags_b2
            assert documents.open_document(app.cur.path).fields['tags'] == orig_tags_b1

            print('LIFECYCLE_AND_ISOLATION_OK')
        finally:
            try:
                app.destroy()
            except Exception:
                pass
    ''')
    cp = subprocess.run([sys.executable, '-c', script], capture_output=True, text=True, timeout=60)
    assert cp.returncode == 0, f'STDOUT:\n{cp.stdout}\nSTDERR:\n{cp.stderr}'
    assert 'LIFECYCLE_AND_ISOLATION_OK' in cp.stdout


def test_genre_catalog_transactional_rollback_concurrency_utf8_and_alias_collision(tmp_path, monkeypatch):
    # 1. Failed mutation rolls back in memory so subsequent mark_recent NEVER persists failed rename
    gp = tmp_path / 'genres.json'
    cat = genres.GenreCatalog(path=gp)
    assert 'Fantasy' in cat.genres

    real_replace = genres._replace_with_retry
    monkeypatch.setattr(genres, '_replace_with_retry', lambda *a, **k: (_ for _ in ()).throw(PermissionError(13, 'Locked')))
    with pytest.raises(PermissionError):
        cat.rename_genre('Fantasy', 'Renamed Fantasy')
    assert 'Fantasy' in cat.genres and 'Renamed Fantasy' not in cat.genres

    monkeypatch.setattr(genres, '_replace_with_retry', real_replace)
    cat.mark_recent('Action')
    reloaded = genres.GenreCatalog(path=gp)
    assert 'Fantasy' in reloaded.genres and 'Renamed Fantasy' not in reloaded.genres

    # 2. Concurrent catalog edits: Instance B must NOT silently overwrite Instance A's addition
    cat_a = genres.GenreCatalog(path=gp)
    cat_b = genres.GenreCatalog(path=gp)
    cat_a.add_genre('Cyberpunk')
    with pytest.raises(genres.CatalogConflictError):
        cat_b.add_genre('Steampunk')
    assert 'Steampunk' not in cat_b.genres
    assert 'Cyberpunk' in genres.GenreCatalog(path=gp).genres

    # 3. Invalid UTF-8 bytes handled as corrupt=True (NOT UnicodeDecodeError, NOT access_error)
    bad_utf8 = tmp_path / 'bad_utf8.json'
    raw_bad = b'\xff\xfe\x80\x81invalid utf8'
    bad_utf8.write_bytes(raw_bad)
    cat_bad = genres.GenreCatalog(path=bad_utf8)
    assert cat_bad.corrupt is True and cat_bad.access_error == ''
    assert bad_utf8.read_bytes() == raw_bad

    # 4. Genre name / alias collision blocked on rename
    with pytest.raises(ValueError, match='already an alias'):
        cat_a.rename_genre('Fantasy', 'Sci-Fi')


def test_review3_change_baselines_accept_suggestions_geometry_and_settings_cancel(tmp_path):
    # Multi-finding XHTML with identical snippet twice to verify finding-specific focus_occurrence
    dup_ch = '''<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Ch</title></head><body>
<p>Intro 1</p><p><a href="https://spam.example/a">Spam Link</a></p>
<p>Middle prose</p><p><a href="https://spam.example/b">Spam Link</a></p>
</body></html>'''
    ep = _make_epub(tmp_path / 'review3.epub')
    with zipfile.ZipFile(ep, 'a') as zf:
        pass
    # Build clean EPUB with two identical-text links and a custom non-catalog genre
    opf = '''<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:identifier id="uid">urn:uuid:aaaaaaaa-2222-3333-4444-555555555555</dc:identifier>
    <dc:title>Baseline Book</dc:title>
    <dc:creator>Author</dc:creator>
    <dc:language>en</dc:language>
    <dc:subject>CustomRareTag</dc:subject>
    <meta property="dcterms:modified">2026-01-01T00:00:00Z</meta>
  </metadata>
  <manifest>
    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
    <item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/>
  </manifest>
  <spine><itemref idref="ch1"/></spine>
</package>'''
    nav = '''<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">
<head><title>Contents</title></head><body><nav epub:type="toc"><ol><li><a href="ch1.xhtml">Ch 1</a></li></ol></nav></body></html>'''
    container = '''<?xml version="1.0" encoding="utf-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>'''
    with zipfile.ZipFile(ep, 'w') as zf:
        zf.writestr('mimetype', 'application/epub+zip', compress_type=zipfile.ZIP_STORED)
        zf.writestr('META-INF/container.xml', container, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr('OEBPS/content.opf', opf, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr('OEBPS/nav.xhtml', nav, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr('OEBPS/ch1.xhtml', dup_ch, compress_type=zipfile.ZIP_DEFLATED)

    import content_cleanup
    bk_check = em.Book(ep)
    fnds = content_cleanup.scan_epub_content(bk_check, 'spam.example', {})
    assert len(fnds) == 2
    p2 = content_cleanup.preview_cleanup_entry(
        bk_check, 'OEBPS/ch1.xhtml', 'spam.example', {}, focus_finding_id=fnds[1].finding_id,
    )
    assert p2['focus_occurrence'] == 2

    cfg = tmp_path / 'cfg_r3'
    cfg.mkdir()
    script = textwrap.dedent(f'''
        import sys
        from pathlib import Path
        sys.path.insert(0, {str(ROOT)!r})
        import epub_metadata as em
        em.configure_paths(config_dir_override=Path({str(cfg)!r}))
        s0 = em.load_settings()
        s0['show_change_indicators'] = False
        s0['cleanup_preview_mode'] = 'hover'
        s0['cleanup_geo_compact'] = '777x555+100+100'
        s0['genre_height'] = 240
        em.save_settings(s0)
        import dialogs, gui

        app = gui.App(skip_wizard=True)
        try:
            app.geometry('1100x720+40+40')
            app.load_paths([{str(ep)!r}], async_load=False)
            app.update()

            # 1. Baseline initialized on load even when show_change_indicators=False
            bk = app.cur
            app.vars['title'].set('Edited While Hidden')
            app.update()
            bk.save(backup=False)
            app.settings['show_change_indicators'] = True
            app._update_change_indicators(bk)
            assert 'Saved' in app.change_badges['title'].cget('text')

            # 2. accept_all_suggestions immediately refreshes pending indicators
            st = app._sugg_state(bk)
            st['suggested'] = ['Fantasy']
            app.accept_all_suggestions()
            app.update()
            assert 'Unsaved' in app.change_badges['tags'].cget('text')
            assert app.genre_sel.change_states.get('fantasy') == 'pending_added'

            # 3. Removing custom non-catalog genre still keeps red removal indicator pill
            app.on_genres_changed(['Fantasy'], [])
            app.update()
            assert app.genre_sel.change_states.get('customraretag') == 'pending_removed'
            assert any(getattr(b, '_genre_name', '') == 'CustomRareTag' for b in app.genre_sel._buttons)

            # 4. Unrelated text edit does NOT rebuild genre buttons
            orig_render = app.genre_sel.render
            renders = [0]
            app.genre_sel.render = lambda: (renders.__setitem__(0, renders[0] + 1), orig_render())
            app.vars['publisher'].set('New Pub')
            app.update()
            assert renders[0] == 0
            app.genre_sel.render = orig_render

            # 5. Remembered cleanup_geo_compact is NOT overwritten by after_idle(fit_dialog_geometry)
            dialogs.open_content_cleanup(app)
            app.update_idletasks()
            app.update()
            cc = app._open_dialogs[-1]
            cc.update_idletasks()
            cc.update()
            assert abs(cc.winfo_width() - 777) <= 10 and abs(cc.winfo_height() - 555) <= 10, (
                f'Expected ~777x555, got {{cc.winfo_width()}}x{{cc.winfo_height()}}'
            )
            cc.destroy()

            print('REVIEW3_GUI_OK')
        finally:
            try:
                app.destroy()
            except Exception:
                pass
    ''')
    cp = subprocess.run([sys.executable, '-c', script], capture_output=True, text=True, timeout=60)
    assert cp.returncode == 0, f'STDOUT:\n{cp.stdout}\nSTDERR:\n{cp.stderr}'
    assert 'REVIEW3_GUI_OK' in cp.stdout


