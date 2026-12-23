"""Stage D regression tests: EPUB Appearance Engine host adapter, reversible commits, and operation contract."""

from __future__ import annotations

import hashlib
import io
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

import appearance_service as appsvc
import document_preview as dprev
import epub_appearance as ea
import operations as ops


def _sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _zip_members(p: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(p, 'r') as zf:
        return {n: zf.read(n) for n in zf.namelist()}


def _make_style_epub(path: Path) -> Path:
    css = b'body { color: #222; background-color: #eee; }\np { margin: 1em; }\n'
    one = (
        '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>One</title>'
        '<link rel="stylesheet" href="book.css"/></head>'
        '<body><h1>Chapter 1</h1><p>Hello appearance.</p></body></html>'
    ).encode('utf-8')
    two = (
        '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Two</title>'
        '<link rel="stylesheet" href="book.css"/></head>'
        '<body><h1>Chapter 2</h1><p>Second page.</p></body></html>'
    ).encode('utf-8')
    nav = (
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
        '<head><title>Nav</title></head><body><nav epub:type="toc"><ol>'
        '<li><a href="one.xhtml">One</a></li><li><a href="two.xhtml">Two</a></li>'
        '</ol></nav></body></html>'
    ).encode('utf-8')
    opf = (
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
        '<dc:identifier id="uid">urn:uuid:33333333-3333-3333-3333-333333333333</dc:identifier>'
        '<dc:title>Style Book</dc:title><dc:language>en</dc:language>'
        '<dc:creator>Mira</dc:creator></metadata>'
        '<manifest>'
        '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
        '<item id="one" href="one.xhtml" media-type="application/xhtml+xml"/>'
        '<item id="two" href="two.xhtml" media-type="application/xhtml+xml"/>'
        '<item id="css" href="book.css" media-type="text/css"/>'
        '</manifest><spine><itemref idref="one"/><itemref idref="two"/></spine></package>'
    ).encode('utf-8')
    with zipfile.ZipFile(path, 'w') as zf:
        zf.writestr('mimetype', b'application/epub+zip', zipfile.ZIP_STORED)
        zf.writestr(
            'META-INF/container.xml',
            '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0">'
            '<rootfiles><rootfile full-path="package.opf" media-type="application/oebps-package+xml"/></rootfiles></container>',
        )
        zf.writestr('package.opf', opf)
        zf.writestr('nav.xhtml', nav)
        zf.writestr('one.xhtml', one)
        zf.writestr('two.xhtml', two)
        zf.writestr('book.css', css)
    return path


def test_appearance_service_is_gui_independent():
    code = "import sys, appearance_service, epub_appearance; assert 'tkinter' not in sys.modules"
    p = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True)
    assert p.returncode == 0, p.stderr or p.stdout


def test_appearance_preview_only_makes_no_writes(tmp_path):
    ep = _make_style_epub(tmp_path / 'style.epub')
    before = _sha256(ep)
    cfg = appsvc.build_config(mode='preview', theme='sepia', profile='mono', typography={'size': 1.15, 'line_height': 1.5})
    prev = appsvc.preview_appearance(ep, cfg)
    assert prev['css']
    assert prev['simulation']
    assert prev['limitations']
    assert _sha256(ep) == before
    # Custom palette also works
    custom = appsvc.build_config(
        mode='preview',
        theme={'background': '#101820', 'text': '#f0f4f8', 'link': '#7ab8ff'},
    )
    prev2 = appsvc.preview_appearance(ep, custom)
    assert '#101820' in prev2['css'].lower()


@pytest.mark.parametrize('mode,theme', [
    ('reader', 'light'),
    ('adaptive', 'light'),
    ('forced', 'dark'),
])
def test_appearance_apply_backup_preserve_untouched_and_restore(tmp_path, mode, theme):
    ep = _make_style_epub(tmp_path / f'{mode}.epub')
    orig_members = _zip_members(ep)
    jdir = tmp_path / 'journals'

    # Open a preview session first to verify Windows-safe auto-close on commit!
    sess = dprev.DEFAULT_PREVIEW_MANAGER.register(dprev.DocumentPreviewSession(ep))
    assert not sess.is_closed

    cfg = appsvc.build_config(mode=mode, theme=theme, dark='dark')
    planned = appsvc.plan_appearance(ep, cfg)
    assert len(planned.plan.proposals) == 2

    chosen = [p.id for p in planned.plan.proposals] if mode == 'reader' else [planned.plan.proposals[0].id]
    cmp_view = appsvc.compare_appearance(planned, chosen)
    assert cmp_view

    res = appsvc.apply_appearance(planned, chosen, backup=True, validate_native=True, journal_dir=jdir)
    assert sess.is_closed
    assert res.committed and res.backup_path is not None and res.backup_path.is_file()
    assert res.journal_saved and appsvc.has_recovery_journal(ep, jdir)

    after_members = _zip_members(ep)
    assert set(after_members) == set(orig_members)
    assert after_members['mimetype'] == orig_members['mimetype']
    assert after_members['package.opf'] == orig_members['package.opf']
    assert after_members['nav.xhtml'] == orig_members['nav.xhtml']
    assert after_members['two.xhtml'] == orig_members['two.xhtml']
    changed = {k for k in orig_members if after_members[k] != orig_members[k]}
    assert changed == set(res.changed_paths)

    # Restore exact original member bytes using the host-side journal
    rest = appsvc.restore_appearance(ep, jdir, backup=True, validate_native=True)
    assert rest.committed
    assert _zip_members(ep) == orig_members
    assert not appsvc.has_recovery_journal(ep, jdir)


def test_appearance_stale_conflict_and_operation_registry(tmp_path):
    ep = _make_style_epub(tmp_path / 'ops.epub')
    jdir = tmp_path / 'j'
    cfg = appsvc.build_config(mode='reader')
    planned = appsvc.plan_appearance(ep, cfg)

    # Partial reader body color/background approval must fail (joint dependency)
    with pytest.raises(ea.Conflict):
        appsvc.apply_appearance(planned, [planned.plan.proposals[0].id], journal_dir=jdir)

    # Registry dry-run & live apply
    op = ops.DEFAULT_OPERATION_REGISTRY.get('epub.appearance')
    dry_ctx = ops.OperationContext(dry_run=True)
    op_plan = op.plan(ep, {'mode': 'forced', 'theme': 'dark', 'journal_dir': jdir}, dry_ctx)
    before = _sha256(ep)
    dry_res = op.apply(ep, op_plan, dry_ctx)
    assert dry_res.status == 'dry_run' and not dry_res.committed and _sha256(ep) == before

    # Stale snapshot rejected
    other = _make_style_epub(tmp_path / 'other.epub')
    import os
    os.replace(other, ep)
    with pytest.raises(Exception):
        appsvc.apply_appearance(planned, [p.id for p in planned.plan.proposals], journal_dir=jdir)
