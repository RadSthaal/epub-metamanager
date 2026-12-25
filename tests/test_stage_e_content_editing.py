"""Stage E regression tests: structured EPUB content editing, repeated-content detection, and protection rules."""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

import content_editor as cedit
import content_search as cs
import epub_metadata as em
import operations as ops


def _sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _make_edit_epub(path: Path) -> Path:
    one = (
        '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>One</title></head><body>'
        '<p id="rep">Wait. Wait. Wait.</p>'
        '<p id="inl">See <em>blue <b>mo</b>on</em> today.</p>'
        '<p id="uni">Cafe\u0301 Stra\u00dfe   sky</p>'
        '<p id="spot">Try Aurora today.</p>'
        '<section id="extra"><h2>Offer</h2><p>Sample promo</p></section>'
        '<p id="target">Keep anchored paragraph.</p>'
        '<p id="copy">\u00a9 2026 Fictional Press.</p>'
        '<p id="attr">Attribution \u2014 A. Example</p>'
        '<p id="pub">Published by Fictional Press.</p>'
        '<p id="leg">Legal notice \u2014 sample terms.</p>'
        '<p id="dup1">Subscribe to Aurora.</p>'
        '</body></html>'
    )
    two = (
        '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Two</title></head><body>'
        '<p id="ref"><a href="one.xhtml#target">Jump</a></p>'
        '<p id="dup2">Subscribe to Aurora.</p>'
        '<p id="near">Subscribe to Auroras.</p>'
        '</body></html>'
    )
    nav = (
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
        '<head><title>Nav</title></head><body><nav epub:type="toc"><ol>'
        '<li><a href="one.xhtml">One</a></li><li><a href="two.xhtml">Two</a></li>'
        '</ol></nav></body></html>'
    )
    opf = (
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
        '<dc:identifier id="uid">urn:uuid:44444444-4444-4444-4444-444444444444</dc:identifier>'
        '<dc:title>Edit Book</dc:title><dc:language>en</dc:language></metadata>'
        '<manifest>'
        '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
        '<item id="one" href="one.xhtml" media-type="application/xhtml+xml"/>'
        '<item id="two" href="two.xhtml" media-type="application/xhtml+xml"/>'
        '</manifest><spine><itemref idref="one"/><itemref idref="two"/></spine></package>'
    )
    with zipfile.ZipFile(path, 'w') as zf:
        zf.writestr('mimetype', 'application/epub+zip', zipfile.ZIP_STORED)
        zf.writestr(
            'META-INF/container.xml',
            '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0">'
            '<rootfiles><rootfile full-path="package.opf" media-type="application/oebps-package+xml"/></rootfiles></container>',
        )
        zf.writestr('package.opf', opf)
        zf.writestr('nav.xhtml', nav)
        zf.writestr('one.xhtml', one)
        zf.writestr('two.xhtml', two)
    return path


def test_content_editor_is_gui_independent():
    code = "import sys, content_editor; assert 'tkinter' not in sys.modules"
    p = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True)
    assert p.returncode == 0, p.stderr or p.stdout


def test_find_replace_single_many_inline_and_unicode(tmp_path):
    ep = _make_edit_epub(tmp_path / 'edit.epub')
    with zipfile.ZipFile(ep) as z:
        orig_two = z.read('two.xhtml')

    # Single middle occurrence of "Wait."
    plan = cedit.plan_find_replace(ep, 'Wait.', 'Listen.', cs.SearchOptions(case_sensitive=True))
    assert len(plan.items) == 3
    res = cedit.apply_content_edits(plan, [plan.items[1].edit_id], backup=True)
    assert res.committed and res.backup_path is not None
    with zipfile.ZipFile(ep) as z:
        assert b'Wait. Listen. Wait.' in z.read('one.xhtml')
        assert z.read('two.xhtml') == orig_two

    # Inline markup preserved (<b></b> kept even when emptied!)
    plan_inl = cedit.plan_find_replace(ep, 'blue moon', 'silver ')
    res_inl = cedit.apply_content_edits(plan_inl, [plan_inl.items[0].edit_id], backup=True)
    assert res_inl.committed
    with zipfile.ZipFile(ep) as z:
        html = z.read('one.xhtml').decode('utf-8')
        assert 'silver ' in html and '<b></b>' in html

    # Unicode NFC + ß->ss replace
    plan_uni = cedit.plan_find_replace(ep, 'strasse sky', 'avenue')
    assert len(plan_uni.items) == 1
    res_uni = cedit.apply_content_edits(plan_uni, [plan_uni.items[0].edit_id], backup=True)
    assert res_uni.committed
    with zipfile.ZipFile(ep) as z:
        assert 'avenue' in z.read('one.xhtml').decode('utf-8')


def test_remove_paragraph_section_and_anchor_refusal(tmp_path):
    ep = _make_edit_epub(tmp_path / 'rm.epub')
    orig_bytes = ep.read_bytes()

    # Remove paragraph #spot
    p_spot = cedit.plan_remove_element(ep, 'one.xhtml', 'spot')
    r_spot = cedit.apply_content_edits(p_spot, [p_spot.items[0].edit_id], backup=True)
    assert r_spot.committed
    assert r_spot.backup_path.read_bytes() == orig_bytes
    with zipfile.ZipFile(ep) as z:
        assert b'Try Aurora today.' not in z.read('one.xhtml')

    # Remove section #extra
    p_sec = cedit.plan_remove_element(ep, 'one.xhtml', 'extra')
    assert cedit.apply_content_edits(p_sec, [p_sec.items[0].edit_id], backup=True).committed
    with zipfile.ZipFile(ep) as z:
        assert b'id="extra"' not in z.read('one.xhtml')

    # Referenced anchor #target must be refused unconditionally
    p_ref = cedit.plan_remove_element(ep, 'one.xhtml', 'target')
    assert p_ref.items[0].technical_block
    with pytest.raises(Exception):
        cedit.apply_content_edits(p_ref, [p_ref.items[0].edit_id], override_editorial=True)


def test_editorial_protection_default_refusal_and_explicit_override(tmp_path):
    ep = _make_edit_epub(tmp_path / 'pol.epub')
    for query, flag in (
        ('Fictional Press.', 'copyright'),
        ('A. Example', 'attribution'),
        ('Legal notice', 'legal'),
    ):
        plan = cedit.plan_find_replace(ep, query, 'EDITED')
        target = next(it for it in plan.items if flag in it.editorial_flags)
        with pytest.raises(Exception):
            cedit.apply_content_edits(plan, [target.edit_id], override_editorial=False)
        res = cedit.apply_content_edits(plan, [target.edit_id], override_editorial=True)
        assert res.committed


def test_repeated_detection_refusals_and_operations(tmp_path):
    ep = _make_edit_epub(tmp_path / 'rep.epub')
    before = _sha256(ep)
    groups = cedit.detect_repeated_content(ep)
    assert _sha256(ep) == before
    assert any(g.match_type == 'exact' and len(g.occurrences) == 2 for g in groups)

    # Empty selection -> no-op; duplicate/unknown IDs refused
    plan = cedit.plan_find_replace(ep, 'Wait.', 'Hold.')
    assert cedit.apply_content_edits(plan, []).applied_count == 0
    with pytest.raises(Exception):
        cedit.apply_content_edits(plan, [plan.items[0].edit_id, plan.items[0].edit_id])
    with pytest.raises(Exception):
        cedit.apply_content_edits(plan, ['nonexistent'])

    # Operations registry dry-run + live apply
    op = ops.DEFAULT_OPERATION_REGISTRY.get('content.find_replace')
    ctx_dry = ops.OperationContext(dry_run=True)
    op_plan = op.plan(ep, {'query': 'Wait.', 'replacement': 'Pause.'}, ctx_dry)
    assert op.apply(ep, op_plan, ctx_dry).status == 'dry_run'
    assert _sha256(ep) == before
    assert op.apply(ep, op_plan, ops.OperationContext(dry_run=False)).committed
    assert ops.DEFAULT_OPERATION_REGISTRY.get('content.cleanup') is not None
