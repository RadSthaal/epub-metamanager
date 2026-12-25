"""GUI smoke and workflow tests for Stage E/F workspace dialogs, visual appearance preview,
unified validation, menu consolidation, and preview-to-edit handoffs."""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

import batch_profiles as bp
import content_editor as cedit
import epub_modernizer as emod

REPO = Path(__file__).resolve().parent.parent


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


def test_workspace_gui_dialogs_in_subprocess(tmp_path: Path) -> None:
    """Exercise workspace dialogs, appearance preview, unified validation, EPUBCheck setup,
    and preview handoffs in an isolated subprocess to avoid cross-test Tk handle reuse on Windows."""
    epub = _make_epub2(tmp_path / 'sample.epub')
    pdf = tmp_path / 'sample.pdf'
    pdf.write_bytes(b'%PDF-1.4\n%%EOF\n')
    before = _sha256(epub)
    script = (
        f"import pathlib, sys, tkinter as tk\n"
        f"from unittest import mock\n"
        f"sys.path.insert(0, {str(REPO)!r})\n"
        f"import appearance_dialog as ad, batch_profile_dialog as bpd, dialogs, gui, preview_widget as pw, workspace_dialogs as wd\n"
        f"try:\n"
        f"    app = gui.App()\n"
        f"except tk.TclError as exc:\n"
        f"    print('SKIP_NO_DISPLAY:', exc)\n"
        f"    sys.exit(0)\n"
        f"app.withdraw()\n"
        f"app.cfg_dir = pathlib.Path({str(tmp_path / 'cfg')!r})\n"
        f"app.cfg_dir.mkdir(parents=True, exist_ok=True)\n"
        f"app.settings['backup'] = True\n"
        f"epub = pathlib.Path({str(epub)!r})\n"
        f"pdf = pathlib.Path({str(pdf)!r})\n"
        f"try:\n"
        f"    # 1. Stage E/F dialogs open and close cleanly\n"
        f"    ds = [\n"
        f"        wd.open_content_editor_dialog(app, epub, initial_query='Hello', initial_tab='find_replace'),\n"
        f"        wd.open_epub_repair_dialog(app, epub),\n"
        f"        wd.open_image_optimizer_dialog(app, epub),\n"
        f"        wd.open_epub_modernizer_dialog(app, epub),\n"
        f"    ]\n"
        f"    app.update_idletasks()\n"
        f"    assert all(d is not None and d.winfo_exists() for d in ds)\n"
        f"    for d in ds: d.destroy()\n"
        f"    # 2. Non-EPUB rejected\n"
        f"    with mock.patch.object(wd.messagebox, 'showinfo') as m_info:\n"
        f"        assert wd.open_content_editor_dialog(app, pdf) is None\n"
        f"        assert wd.open_epub_repair_dialog(app, pdf) is None\n"
        f"        assert wd.open_image_optimizer_dialog(app, pdf) is None\n"
        f"        assert wd.open_epub_modernizer_dialog(app, pdf) is None\n"
        f"        assert m_info.call_count == 4\n"
        f"    # 3. Document Preview opens with handoffs\n"
        f"    pd = pw.open_document_preview(app, epub)\n"
        f"    app.update_idletasks()\n"
        f"    assert pd is not None and pd.winfo_exists()\n"
        f"    pd.destroy()\n"
        f"    # 4. Appearance Editor visual preview opens read-only with real chapter content and closes cleanly\n"
        f"    ap = ad.open_appearance_editor(app, epub)\n"
        f"    app.update_idletasks()\n"
        f"    assert ap is not None and ap.winfo_exists()\n"
        f"    # Walk children to confirm SafeXhtmlPane loaded real chapter text (not fallback error)\n"
        f"    texts = []\n"
        f"    stack = [ap]\n"
        f"    while stack:\n"
        f"        w = stack.pop()\n"
        f"        if isinstance(w, tk.Text):\n"
        f"            texts.append(w.get('1.0', 'end'))\n"
        f"        stack.extend(w.winfo_children())\n"
        f"    assert any('Hello repeated world.' in t for t in texts), f'Preview missing chapter text: {{texts}}'\n"
        f"    ap.destroy()\n"
        f"    # 5. Batch Profiles dialog opens cleanly\n"
        f"    bp_dlg = bpd.open_batch_profiles_dialog(app)\n"
        f"    app.update_idletasks()\n"
        f"    assert bp_dlg is not None and bp_dlg.winfo_exists()\n"
        f"    bp_dlg.destroy()\n"
        f"    # 6. Shared EPUBCheck setup & unified validation wrappers open cleanly\n"
        f"    ec_setup = dialogs.open_epubcheck_setup(app)\n"
        f"    app.update_idletasks()\n"
        f"    assert ec_setup is not None and ec_setup.winfo_exists()\n"
        f"    ec_setup.destroy()\n"
        f"    print('WORKSPACE_GUI_OK')\n"
        f"finally:\n"
        f"    app.destroy()\n"
    )
    cp = subprocess.run([sys.executable, '-c', script], capture_output=True, text=True, timeout=60, env=dict(os.environ))
    assert cp.returncode == 0, f'Subprocess failed:\nSTDOUT:\n{cp.stdout}\nSTDERR:\n{cp.stderr}'
    if 'SKIP_NO_DISPLAY:' in cp.stdout:
        pytest.skip(cp.stdout.strip())
    assert 'WORKSPACE_GUI_OK' in cp.stdout
    assert _sha256(epub) == before


def test_menu_consolidation_and_context_menu() -> None:
    gui_src = (REPO / 'gui.py').read_text(encoding='utf-8')
    for top in ("('File', 'f', m_file)", "('Edit', 'e', m_edit)", "('Metadata', 'm', m_meta)",
                "('Document', 'd', m_doc)", "('Batch', 'b', m_batch)", "('View', 'v', m_view)", "('Help', 'h', m_help)"):
        assert top in gui_src, f'Missing top-level menu: {top}'
    for label in (
        'Advanced Content Editor (EPUB)…',
        'EPUB Repair…',
        'Optimize Images & Resources (EPUB)…',
        'Modernize EPUB 2 to EPUB 3…',
        'Configure EPUBCheck…',
        'Validate Documents…',
        'def _show_book_context_menu',
    ):
        assert label in gui_src, f'Missing consolidated menu item: {label}'
    # Legacy duplicate menu entries retired
    assert "label='Validate Current Document…'" not in gui_src
    assert "label='Validate EPUB with EPUBCheck…'" not in gui_src


def test_preview_widget_exposes_epub_handoffs_and_tech_toggle() -> None:
    src = (REPO / 'preview_widget.py').read_text(encoding='utf-8')
    for label in ('Find & Replace Selected…', 'Propose Removal…', 'Cleanup Rule…', 'Technical Details', '◀ Prev Match', 'Next Match ▶'):
        assert label in src, f'Missing preview control: {label}'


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
        params={'validate_native': True, 'require_epubcheck': True, 'epubcheck_jar': '', 'java_path': 'java'},
        enabled=True,
    )
    updated = bp.BatchProfile(
        profile_id=prof.profile_id, name=prof.name, description=prof.description,
        steps=tuple(prof.steps) + (step,), policy=prof.policy,
    )
    store.put(updated)
    reloaded = bp.ProfileStore(cfg / 'batch_profiles.json').get(prof.profile_id)
    assert reloaded is not None
    rep_step = next(s for s in reloaded.steps if s.operation_id == 'epub.repair')
    assert rep_step.params.get('require_epubcheck') is True
