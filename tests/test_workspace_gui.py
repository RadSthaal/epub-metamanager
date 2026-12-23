"""GUI smoke and workflow tests for Stage E/F workspace dialogs and preview-to-edit handoffs."""

from __future__ import annotations

import hashlib
import os
import zipfile
from pathlib import Path
from unittest import mock

import pytest

import batch_profiles as bp
import content_editor as cedit
import epub_modernizer as emod
import workspace_dialogs as wd


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_epub2(path: Path, *, title: str = 'Legacy Sample', text: str = 'Hello repeated world.') -> Path:
    with zipfile.ZipFile(path, 'w') as zf:
        zf.writestr('mimetype', 'application/epub+zip', zipfile.ZIP_STORED)
        zf.writestr(
            'META-INF/container.xml',
            '<?xml version="1.0"?><container version="1.0" '
            'xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="OEBPS/content.opf" '
            'media-type="application/oebps-package+xml"/></rootfiles></container>',
        )
        zf.writestr(
            'OEBPS/content.opf',
            '<?xml version="1.0" encoding="utf-8"?>'
            '<package version="2.0" unique-identifier="uid" xmlns="http://www.idpf.org/2007/opf">'
            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
            '<dc:identifier id="uid">urn:uuid:22222222-2222-2222-2222-222222222222</dc:identifier>'
            f'<dc:title>{title}</dc:title><dc:language>en</dc:language>'
            '<dc:creator>Test Author</dc:creator></metadata>'
            '<manifest>'
            '<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>'
            '<item id="c1" href="ch1.xhtml" media-type="application/xhtml+xml"/>'
            '</manifest>'
            '<spine toc="ncx"><itemref idref="c1"/></spine></package>',
        )
        zf.writestr(
            'OEBPS/toc.ncx',
            '<?xml version="1.0" encoding="utf-8"?>'
            '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">'
            '<head><meta name="dtb:uid" content="urn:uuid:22222222-2222-2222-2222-222222222222"/></head>'
            '<docTitle><text>Legacy Sample</text></docTitle>'
            '<navMap><navPoint id="n1" playOrder="1"><navLabel><text>Chapter 1</text></navLabel>'
            '<content src="ch1.xhtml"/></navPoint></navMap></ncx>',
        )
        zf.writestr(
            'OEBPS/ch1.xhtml',
            '<?xml version="1.0" encoding="utf-8"?>'
            '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Ch1</title></head>'
            f'<body><p id="p1">{text}</p><p id="p2">{text}</p></body></html>',
        )
    return path


@pytest.fixture(scope='module')
def shared_app(tmp_path_factory):
    import gui
    tk_mod = pytest.importorskip('tkinter')
    try:
        app = gui.App()
    except tk_mod.TclError as exc:
        pytest.skip(f'Tk display unavailable: {exc}')
    app.withdraw()
    cfg = tmp_path_factory.mktemp('ws_gui_cfg')
    app.cfg_dir = cfg
    app.settings['backup'] = True
    try:
        yield app
    finally:
        try:
            app.destroy()
        except Exception:
            pass


def test_workspace_dialogs_open_and_close(shared_app, tmp_path: Path) -> None:
    app = shared_app
    epub = _make_epub2(tmp_path / 'sample.epub')
    before = _sha256(epub)
    d1 = wd.open_content_editor_dialog(app, epub, initial_query='Hello', initial_tab='find_replace')
    d2 = wd.open_epub_repair_dialog(app, epub)
    d3 = wd.open_image_optimizer_dialog(app, epub)
    d4 = wd.open_epub_modernizer_dialog(app, epub)
    app.update_idletasks()
    assert all(d is not None and d.winfo_exists() for d in (d1, d2, d3, d4))
    for d in (d1, d2, d3, d4):
        d.destroy()
    assert _sha256(epub) == before


def test_workspace_dialogs_reject_non_epub(shared_app, tmp_path: Path) -> None:
    app = shared_app
    pdf = tmp_path / 'sample.pdf'
    pdf.write_bytes(b'%PDF-1.4\n%%EOF\n')
    with mock.patch.object(wd.messagebox, 'showinfo') as m_info:
        assert wd.open_content_editor_dialog(app, pdf) is None
        assert wd.open_epub_repair_dialog(app, pdf) is None
        assert wd.open_image_optimizer_dialog(app, pdf) is None
        assert wd.open_epub_modernizer_dialog(app, pdf) is None
        assert m_info.call_count == 4


def test_tools_menu_exposes_stage_ef_dialogs() -> None:
    gui_src = (Path(__file__).resolve().parent.parent / 'gui.py').read_text(encoding='utf-8')
    for label in (
        'Advanced Content Editor (EPUB)…',
        'EPUB Repair…',
        'Optimize Images & Resources (EPUB)…',
        'Modernize EPUB 2 to EPUB 3…',
    ):
        assert label in gui_src, f'Missing Tools menu entry: {label}'


def test_preview_widget_exposes_epub_handoffs(shared_app, tmp_path: Path) -> None:
    src = (Path(__file__).resolve().parent.parent / 'preview_widget.py').read_text(encoding='utf-8')
    for label in ('Find & Replace Selected…', 'Propose Removal…', 'Cleanup Rule…'):
        assert label in src, f'Missing preview handoff: {label}'
    app = shared_app
    import preview_widget as pw
    epub = _make_epub2(tmp_path / 'preview_handoff.epub')
    dlg = pw.open_document_preview(app, epub)
    app.update_idletasks()
    assert dlg is not None and dlg.winfo_exists()
    dlg.destroy()


def test_content_editor_manual_vs_batch_parity(tmp_path: Path) -> None:
    a = _make_epub2(tmp_path / 'direct.epub', text='Promo phrase here.')
    b = _make_epub2(tmp_path / 'batch.epub', text='Promo phrase here.')
    plan = cedit.plan_find_replace(a, 'Promo phrase', 'Clean text')
    res = cedit.apply_content_edits(plan, [it.edit_id for it in plan.items], backup=False)
    assert res.committed and res.applied_count == 2

    prof = bp.BatchProfile(
        profile_id='parity',
        name='Parity Check',
        description='Manual vs batch parity check.',
        steps=(
            bp.ProfileStep(
                step_id='s1',
                operation_id='content.find_replace',
                label='Replace promo',
                params={'query': 'Promo phrase', 'replacement': 'Clean text'},
            ),
        ),
    )
    rep = bp.execute_batch_profile(prof, [b], dry_run=False)
    assert rep.documents[0].committed

    with zipfile.ZipFile(a) as za, zipfile.ZipFile(b) as zb:
        assert za.read('OEBPS/ch1.xhtml') == zb.read('OEBPS/ch1.xhtml')


def test_modernize_epubcheck_gate_refuses_missing_jar(tmp_path: Path) -> None:
    epub = _make_epub2(tmp_path / 'mod_gate.epub')
    before = _sha256(epub)
    mplan = emod.evaluate_epub2_modernization(epub)
    assert mplan.eligible
    with pytest.raises(Exception):
        emod.modernize_epub2_to_epub3(
            mplan,
            backup=False,
            validate_native=True,
            epubcheck_jar=str(tmp_path / 'missing-epubcheck.jar'),
            reject_new_errors=True,
        )
    assert _sha256(epub) == before


def test_add_step_to_batch_profile_persistence(tmp_path: Path) -> None:
    cfg = tmp_path / 'cfg'
    cfg.mkdir(parents=True, exist_ok=True)
    store = bp.ProfileStore(cfg / 'batch_profiles.json')
    prof = bp.make_default_cleanup_and_style_profile()
    step = bp.ProfileStep(
        step_id='rep1', operation_id='epub.repair', label='EPUB Safe Repair',
        params={'validate_native': True}, enabled=True,
    )
    updated = bp.BatchProfile(
        profile_id=prof.profile_id, name=prof.name, description=prof.description,
        steps=tuple(prof.steps) + (step,), policy=prof.policy,
    )
    store.put(updated)
    reloaded = bp.ProfileStore(cfg / 'batch_profiles.json').get(prof.profile_id)
    assert reloaded is not None
    assert any(s.operation_id == 'epub.repair' for s in reloaded.steps)
