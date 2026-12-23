"""Regression tests for Appearance compatibility refinements, CSS media-type repair, XPGT classification, and validation summary/grouping."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

import appearance_service as appsvc
import epub_appearance as ea
import epub_repair as erep
import native_validation as nv
import operations as ops

ROOT = Path(__file__).resolve().parents[1]


def _sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _zip_members(p: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(p, 'r') as zf:
        return {n: zf.read(n) for n in zf.namelist()}


def _build_epub(
    path: Path,
    *,
    version: str = '3.0',
    chapters: list[tuple[str, str]] | None = None,
    css_name: str = 'book.css',
    css_body: str = 'body { color: #222; background: #fff; }\np { margin: 1em; }\n',
    css_mt: str = 'text/css',
    extra_manifest: str = '',
    extra_meta: str = '',
    extra_files: dict[str, bytes] | None = None,
    link_css_in_chapters: bool = True,
    link_extra: str = '',
) -> Path:
    if chapters is None:
        chapters = [
            (
                'ch1.xhtml',
                '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
                f'<head><title>Ch 1</title>'
                + (f'<link rel="stylesheet" href="{css_name}"/>' if link_css_in_chapters else '')
                + f'{link_extra}</head>'
                '<body><header><h1 role="doc-title" epub:type="title">Chapter 1</h1></header>'
                '<p class="body-text" xml:lang="en">Hello <abbr title="EPUB">EPUB</abbr>.</p>'
                '<ul><li class="item">One</li></ul>'
                '<footer><small>End</small></footer></body></html>',
            )
        ]
    manifest_items = []
    spine_items = []
    if version == '3.0':
        manifest_items.append('<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>')
        toc_attr = ''
    else:
        manifest_items.append('<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>')
        toc_attr = ' toc="ncx"'
    if css_name:
        manifest_items.append(f'<item id="css1" href="{css_name}" media-type="{css_mt}"/>')
    for i, (cname, _body) in enumerate(chapters, 1):
        manifest_items.append(f'<item id="c{i}" href="{cname}" media-type="application/xhtml+xml"/>')
        spine_items.append(f'<itemref idref="c{i}"/>')
    opf = (
        f'<package xmlns="http://www.idpf.org/2007/opf" version="{version}" unique-identifier="uid">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
        '<dc:identifier id="uid">urn:uuid:88888888-8888-8888-8888-888888888888</dc:identifier>'
        '<dc:title>Compat Book</dc:title><dc:language>en</dc:language>'
        f'{extra_meta}</metadata>'
        f'<manifest>{"".join(manifest_items)}{extra_manifest}</manifest>'
        f'<spine{toc_attr}>{"".join(spine_items)}</spine></package>'
    ).encode('utf-8')
    with zipfile.ZipFile(path, 'w') as zf:
        zf.writestr('mimetype', b'application/epub+zip', zipfile.ZIP_STORED)
        zf.writestr(
            'META-INF/container.xml',
            b'<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0">'
            b'<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>',
        )
        zf.writestr('OEBPS/content.opf', opf)
        if version == '3.0':
            zf.writestr(
                'OEBPS/nav.xhtml',
                '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
                '<head><title>Nav</title></head><body><nav epub:type="toc"><ol>'
                + ''.join(f'<li><a href="{c}">{c}</a></li>' for c, _ in chapters)
                + '</ol></nav></body></html>',
            )
        else:
            zf.writestr(
                'OEBPS/toc.ncx',
                '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">'
                '<head><meta name="dtb:uid" content="urn:uuid:88888888-8888-8888-8888-888888888888"/></head>'
                '<docTitle><text>Compat Book</text></docTitle><navMap>'
                + ''.join(
                    f'<navPoint id="n{i}" playOrder="{i}"><navLabel><text>{c}</text></navLabel><content src="{c}"/></navPoint>'
                    for i, (c, _) in enumerate(chapters, 1)
                )
                + '</navMap></ncx>',
            )
        if css_name:
            zf.writestr(f'OEBPS/{css_name}', css_body.encode('utf-8'))
        for cname, cbody in chapters:
            zf.writestr(f'OEBPS/{cname}', cbody.encode('utf-8'))
        for k, v in (extra_files or {}).items():
            zf.writestr(k, v)
    return path


def test_ordinary_classes_semantics_and_css_preserved(tmp_path):
    ep = _build_epub(tmp_path / 'semantic.epub', version='3.0')
    orig = _zip_members(ep)
    jdir = tmp_path / 'j'
    cfg = appsvc.build_config(mode='forced', theme='dark')
    planned = appsvc.plan_appearance(ep, cfg, journal_dir=jdir)
    assert planned.eligibility is not None
    assert planned.eligibility.status == 'compatible'
    assert planned.eligibility.eligible_chapters == 1
    assert planned.eligibility.ineligible_chapters == 0
    res = appsvc.apply_appearance(planned, [p.id for p in planned.plan.proposals], backup=True, journal_dir=jdir)
    assert res.committed and res.backup_path is not None
    after = _zip_members(ep)
    ch1 = after['OEBPS/ch1.xhtml'].decode('utf-8')
    assert 'class="body-text"' in ch1
    assert 'role="doc-title"' in ch1
    assert 'epub:type="title"' in ch1
    assert 'xml:lang="en"' in ch1
    assert '<abbr title="EPUB">EPUB</abbr>' in ch1
    assert '/* epub-appearance v1 */' in ch1
    assert '!important' in ch1
    assert after['OEBPS/book.css'] == orig['OEBPS/book.css']
    assert after['OEBPS/content.opf'] == orig['OEBPS/content.opf']
    # Exact restore
    appsvc.restore_appearance(ep, jdir, backup=True, validate_native=True)
    assert _zip_members(ep) == orig


def test_responsive_vs_fixed_viewport(tmp_path):
    resp = _build_epub(
        tmp_path / 'responsive.epub',
        version='2.0',
        link_extra='<meta name="viewport" content="width=device-width, initial-scale=1"/>',
    )
    cfg = appsvc.build_config(mode='forced', theme='dark')
    pl_resp = appsvc.plan_appearance(resp, cfg)
    assert len(pl_resp.plan.proposals) == 1
    assert pl_resp.eligibility and pl_resp.eligibility.status == 'compatible'

    fixed = _build_epub(
        tmp_path / 'fixed_vp.epub',
        version='2.0',
        link_extra='<meta name="viewport" content="width=600, height=800"/>',
    )
    pl_fixed = appsvc.plan_appearance(fixed, cfg)
    assert len(pl_fixed.plan.proposals) == 0
    assert pl_fixed.eligibility and pl_fixed.eligibility.status == 'refused'
    assert 'fixed' in pl_fixed.eligibility.summary.lower()

    pre_pag = _build_epub(
        tmp_path / 'pre_pag.epub',
        version='3.0',
        extra_meta='<meta property="rendition:layout">pre-paginated</meta>',
    )
    pl_pre = appsvc.plan_appearance(pre_pag, cfg)
    assert len(pl_pre.plan.proposals) == 0
    assert pl_pre.eligibility and pl_pre.eligibility.status == 'refused'


def test_font_obfuscation_allowed_but_drm_and_unknown_encryption_refused(tmp_path):
    enc_font = (
        '<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container" '
        'xmlns:enc="http://www.w3.org/2001/04/xmlenc#">'
        '<enc:EncryptedData>'
        '<enc:EncryptionMethod Algorithm="http://www.idpf.org/2008/embedding"/>'
        '<enc:CipherData><enc:CipherReference URI="OEBPS/fonts/sample.otf"/></enc:CipherData>'
        '</enc:EncryptedData></encryption>'
    ).encode('utf-8')
    font_bytes = b'OTTO' + b'\x00' * 32
    ep_obf = _build_epub(
        tmp_path / 'obf.epub',
        version='3.0',
        extra_manifest='<item id="f1" href="fonts/sample.otf" media-type="font/otf"/>',
        extra_files={'META-INF/encryption.xml': enc_font, 'OEBPS/fonts/sample.otf': font_bytes},
    )
    orig = _zip_members(ep_obf)
    cfg = appsvc.build_config(mode='adaptive', theme='light', dark='dark')
    pl = appsvc.plan_appearance(ep_obf, cfg)
    assert len(pl.plan.proposals) == 1
    res = appsvc.apply_appearance(pl, [p.id for p in pl.plan.proposals], backup=True)
    assert res.committed
    after = _zip_members(ep_obf)
    assert after['META-INF/encryption.xml'] == orig['META-INF/encryption.xml']
    assert after['OEBPS/fonts/sample.otf'] == font_bytes
    assert b'@media (prefers-color-scheme: dark)' in after['OEBPS/ch1.xhtml']

    # Unknown encryption algorithm or encrypted XHTML must be strictly refused
    enc_unknown = enc_font.replace(
        b'http://www.idpf.org/2008/embedding', b'http://example.invalid/custom-drm'
    )
    ep_drm = _build_epub(
        tmp_path / 'drm.epub',
        version='3.0',
        extra_files={'META-INF/encryption.xml': enc_unknown},
    )
    pl_drm = appsvc.assess_appearance_eligibility(ep_drm, cfg)
    assert pl_drm.status == 'refused'

    enc_xhtml = enc_font.replace(b'OEBPS/fonts/sample.otf', b'OEBPS/ch1.xhtml')
    ep_enc_html = _build_epub(
        tmp_path / 'enc_html.epub',
        version='3.0',
        extra_files={'META-INF/encryption.xml': enc_xhtml},
    )
    pl_enc_html = appsvc.assess_appearance_eligibility(ep_enc_html, cfg)
    assert pl_enc_html.status == 'refused'


def test_selector_complexity_comma_list_vs_single_long_selector(tmp_path):
    ns_css = (
        '@namespace epub "http://www.idpf.org/2007/ops";\n'
        + 'a.long-cls-name-one, b.long-cls-name-two, c.long-cls-name-three, '
        'd.long-cls-name-four, e.long-cls-name-five { margin: 0; }\n'
        'body { color: #111; background-color: #fff; }\n'
        '@media all and (prefers-color-scheme: dark) { img.dark-invert:not(.no-inv) { background: transparent !important; filter: invert(100%); } }\n'
    )
    ep = _build_epub(tmp_path / 'ns_css.epub', version='3.0', css_body=ns_css)
    cfg = appsvc.build_config(mode='adaptive', theme='light', dark='dark')
    pl = appsvc.plan_appearance(ep, cfg)
    assert len(pl.plan.proposals) == 1
    assert pl.eligibility and pl.eligibility.status == 'compatible'

    bad_css = 'a ' * 140 + '{ color: red; }\n'
    ep_bad = _build_epub(tmp_path / 'bad_sel.epub', version='3.0', css_body=bad_css)
    with pytest.raises(ea.Refused, match='Selector complexity'):
        appsvc.plan_appearance(ep_bad, cfg)
    el_bad = appsvc.assess_appearance_eligibility(ep_bad, cfg)
    assert el_bad.status == 'refused'
    assert 'selector' in el_bad.summary.lower()


def test_partial_chapter_eligibility_preserves_protected_chapter(tmp_path):
    good = (
        '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Good</title>'
        '<link rel="stylesheet" href="book.css"/></head>'
        '<body><h1>Chapter 1</h1><p class="prose">Clean prose.</p></body></html>'
    )
    table_ch = (
        '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Table</title>'
        '<link rel="stylesheet" href="book.css"/></head>'
        '<body><h1>Data</h1><table><tr><td>Cell</td></tr></table></body></html>'
    )
    ep = _build_epub(tmp_path / 'partial.epub', version='3.0', chapters=[('good.xhtml', good), ('table.xhtml', table_ch)])
    orig = _zip_members(ep)
    cfg = appsvc.build_config(mode='forced', theme='sepia')
    pl = appsvc.plan_appearance(ep, cfg)
    assert [p.path for p in pl.plan.proposals] == ['OEBPS/good.xhtml']
    assert pl.eligibility is not None
    assert pl.eligibility.status == 'partially_compatible'
    assert pl.eligibility.eligible_chapters == 1
    assert pl.eligibility.ineligible_chapters == 1
    assert 'OEBPS/table.xhtml' in pl.eligibility.ineligible_reasons
    assert 'table' in pl.eligibility.ineligible_reasons['OEBPS/table.xhtml'].lower()
    appsvc.apply_appearance(pl, [p.id for p in pl.plan.proposals], backup=True)
    after = _zip_members(ep)
    assert after['OEBPS/table.xhtml'] == orig['OEBPS/table.xhtml']
    assert b'/* epub-appearance v1 */' in after['OEBPS/good.xhtml']


def test_epub2_forced_allowed_epub2_adaptive_refused_and_batch_parity(tmp_path):
    ep_manual = _build_epub(tmp_path / 'm.epub', version='2.0')
    ep_batch = _build_epub(tmp_path / 'b.epub', version='2.0')
    orig = _zip_members(ep_manual)

    # Adaptive on EPUB 2 remains unsupported
    cfg_adap = appsvc.build_config(mode='adaptive', theme='light', dark='dark')
    pl_adap = appsvc.plan_appearance(ep_manual, cfg_adap)
    assert len(pl_adap.plan.proposals) == 0
    assert pl_adap.eligibility and pl_adap.eligibility.status == 'unsupported'
    assert 'EPUB 3' in pl_adap.eligibility.summary

    # Forced on EPUB 2 succeeds and matches Batch operation output
    cfg_forced = appsvc.build_config(mode='forced', theme='dark')
    pl_m = appsvc.plan_appearance(ep_manual, cfg_forced)
    assert len(pl_m.plan.proposals) == 1
    appsvc.apply_appearance(pl_m, [p.id for p in pl_m.plan.proposals], backup=True)

    op = ops.DEFAULT_OPERATION_REGISTRY.get('epub.appearance')
    ctx = ops.OperationContext(dry_run=False)
    op_plan = op.plan(ep_batch, {'mode': 'forced', 'theme': 'dark', 'validate_native': True}, ctx)
    op_res = op.apply(ep_batch, op_plan, ctx)
    assert op_res.committed
    assert _zip_members(ep_manual) == _zip_members(ep_batch)
    assert _zip_members(ep_manual)['OEBPS/book.css'] == orig['OEBPS/book.css']

    # Preview Only never writes to disk and exposes mode_css + eligibility
    before = _sha256(ep_batch)
    pv = appsvc.preview_appearance(ep_batch, appsvc.build_config(mode='adaptive', theme='light', dark='nord-dark'))
    assert '@media (prefers-color-scheme: dark)' in pv['mode_css']
    assert 'eligibility' in pv
    assert _sha256(ep_batch) == before


@pytest.mark.parametrize('bad_mt', ['application/octet-stream', 'text/plain', 'application/css'])
def test_epub_repair_verified_css_media_type(tmp_path, bad_mt):
    css_body = 'body { margin: 1em; }\np { text-indent: 1.2em; }\n'
    ep = _build_epub(tmp_path / 'css_mt.epub', version='2.0', css_body=css_body, css_mt=bad_mt)
    orig_css = _zip_members(ep)['OEBPS/book.css']

    pre = nv.validate_documents([ep], engine='native').outcomes[0]
    assert any(d.id == 'native.reference.stylesheet' for d in pre.diagnostics)

    plan = erep.plan_epub_repairs(ep)
    assert len(plan.proposals) == 1
    p0 = plan.proposals[0]
    assert p0.kind == 'media_type_mismatch'
    assert p0.payload['new_mt'] == 'text/css'

    res = erep.apply_epub_repairs(plan, [p0.repair_id], backup=True, validate_native=True)
    assert res.committed
    after = _zip_members(ep)
    assert after['OEBPS/book.css'] == orig_css
    assert b'media-type="text/css"' in after['OEBPS/content.opf']

    post = nv.validate_documents([ep], engine='native').outcomes[0]
    assert not any(d.id == 'native.reference.stylesheet' for d in post.diagnostics)


def test_epub_repair_preserves_xpgt_and_rejects_xml_or_invalid_css(tmp_path):
    xpgt = b'<ade:template xmlns="http://www.w3.org/1999/xhtml" xmlns:ade="http://ns.adobe.com/2006/ade"/>'
    ep_xpgt = _build_epub(
        tmp_path / 'xpgt.epub',
        version='2.0',
        extra_manifest='<item id="pt" href="page-template.xpgt" media-type="application/vnd.adobe-page-template+xml"/>',
        extra_files={'OEBPS/page-template.xpgt': xpgt},
        link_extra='<link rel="stylesheet" type="application/vnd.adobe-page-template+xml" href="page-template.xpgt"/>',
    )
    orig_xpgt = _zip_members(ep_xpgt)
    val = nv.validate_documents([ep_xpgt], engine='native').outcomes[0]
    pt_diags = [d for d in val.diagnostics if d.id == 'native.reference.page_template']
    assert pt_diags and pt_diags[0].severity == 'info' and pt_diags[0].kind == 'advisory'
    assert not any(d.id == 'native.reference.stylesheet' for d in val.diagnostics)
    pl_xpgt = erep.plan_epub_repairs(ep_xpgt)
    assert len(pl_xpgt.proposals) == 0
    assert _zip_members(ep_xpgt) == orig_xpgt

    # XML disguised as .css must NOT be converted to text/css
    ep_xml_css = _build_epub(
        tmp_path / 'xml_as_css.epub',
        version='2.0',
        css_body='<?xml version="1.0"?><ade:template/>',
        css_mt='application/octet-stream',
    )
    pl_xml = erep.plan_epub_repairs(ep_xml_css)
    assert len(pl_xml.proposals) == 0
    assert pl_xml.skipped_ambiguous

    # Broken CSS must NOT be auto-repaired
    ep_bad_css = _build_epub(
        tmp_path / 'broken_css.epub',
        version='2.0',
        css_body='body { color: red',
        css_mt='text/plain',
    )
    pl_bad = erep.plan_epub_repairs(ep_bad_css)
    assert len(pl_bad.proposals) == 0
    assert pl_bad.skipped_ambiguous


def test_validation_summary_and_grouping_preserve_counts_and_exports(tmp_path):
    chapters = [
        (
            f'ch{i}.xhtml',
            '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Ch</title>'
            '<link rel="stylesheet" href="s.css"/></head><body><p>Text</p></body></html>',
        )
        for i in range(1, 5)
    ]
    ep = _build_epub(tmp_path / 'rep.epub', version='2.0', css_name='s.css', css_mt='text/plain', chapters=chapters)
    rep = nv.validate_documents([ep], engine='native')
    o = rep.outcomes[0]
    st_count = sum(1 for d in o.diagnostics if d.id == 'native.reference.stylesheet')
    assert st_count == 4

    grouped = nv.group_validation_diagnostics(o.diagnostics)
    st_grp = [g for g in grouped if g['id'] == 'native.reference.stylesheet']
    assert len(st_grp) == 1
    assert st_grp[0]['count'] == 4
    assert len(st_grp[0]['resources']) == 4
    assert len(st_grp[0]['items']) == 4

    summary = nv.summarize_validation_report(rep, safe_repair_counts={str(ep): 1})
    assert summary['totals']['warnings'] == o.warnings
    assert summary['safe_repair_total'] == 1
    assert summary['native_only'] is True
    assert 'does not claim full W3C EPUBCheck' in summary['text']

    # Exporting JSON/text still preserves every single original diagnostic
    parsed = json.loads(rep.to_json())
    assert sum(1 for d in parsed['outcomes'][0]['diagnostics'] if d['id'] == 'native.reference.stylesheet') == 4


def test_appearance_and_validation_gui_smoke(tmp_path):
    chapters = [
        (
            f'ch{i}.xhtml',
            '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Ch</title>'
            '<link rel="stylesheet" href="s.css"/></head><body><p>Line.</p></body></html>',
        )
        for i in range(1, 4)
    ]
    ep2 = _build_epub(tmp_path / 'gui2.epub', version='2.0', css_name='s.css', css_mt='text/plain', chapters=chapters)
    script = f"""
import sys, time
from pathlib import Path
sys.path.insert(0, {str(ROOT)!r})
import epub_metadata as em, gui, dialogs, appearance_dialog as ad

cfg = Path({str(tmp_path / 'cfg')!r})
em.configure_paths(config_dir_override=cfg)
app = gui.App(skip_wizard=True)
try:
    ep = Path({str(ep2)!r})
    app.load_paths([ep], async_load=False)
    app.update()

    # Appearance Editor Adaptive labeling, Preview as toggle, Sync scroll, zero-proposal refusal reason
    dlg = ad.open_appearance_editor(app, app.cur, parent=app)
    app.update()
    ast = dlg._appearance_state
    assert ast['sync_scroll_var'].get() is True
    ast['mode_var'].set('adaptive')
    app.update()
    assert ast['theme_lbl'].cget('text') == 'Light / Fallback Palette:'
    assert ast['dark_lbl'].cget('text') == 'Dark Palette:'
    ast['preview_tone_var'].set('Dark')
    app.update()
    ast['do_plan']()
    app.update()
    assert 'EPUB 3' in ast['elig_var'].get()
    assert 'Hypothetical preview only' in ast['elig_var'].get()
    assert '@media (prefers-color-scheme: dark)' in ast['state']['last_mode_css']
    dlg.destroy()

    # Validate Documents summary + Group repeated findings
    vd = dialogs.open_validate_documents(app, initial_scope='all', initial_engine='native')
    app.update()
    vd._start_validation()
    deadline = time.time() + 10
    while vd._validate_state['running'] and time.time() < deadline:
        app.update()
        time.sleep(0.02)
    app.update()
    assert 'Safe EPUB repairs available: 1' in vd._validate_state['summary_text']
    assert 'does not claim full W3C EPUBCheck' in vd._validate_state['summary_text']

    def tree_count(w):
        for c in w.winfo_children():
            if c.winfo_class() == 'Treeview':
                return len(c.get_children())
            n = tree_count(c)
            if n is not None:
                return n
        return None

    ungrouped_n = tree_count(vd)
    vd._validate_state['group_var'].set(True)
    app.update()
    grouped_n = tree_count(vd)
    assert grouped_n < ungrouped_n
    vd.destroy()
    print('RC1_GUI_SMOKE_OK')
finally:
    app.destroy()
"""
    cp = subprocess.run([sys.executable, '-c', script], capture_output=True, text=True, timeout=30, check=True)
    assert 'RC1_GUI_SMOKE_OK' in cp.stdout


def test_many_chapter_appearance_apply_exceeding_default_diag_cap(tmp_path):
    """Applying Adaptive Theme across >25 chapters emits >300 native.appearance.colors info advisories."""
    chapters = [
        (
            f'ch{i:02d}.xhtml',
            '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Ch</title>'
            '<link rel="stylesheet" href="book.css"/></head>'
            f'<body><h1>Chapter {i}</h1><p class="prose">Paragraph text.</p></body></html>',
        )
        for i in range(1, 29)
    ]
    ep = _build_epub(tmp_path / 'many_ch.epub', version='3.0', chapters=chapters)
    orig = _zip_members(ep)
    jdir = tmp_path / 'j'
    cfg = appsvc.build_config(mode='adaptive', theme='light', dark='dark')
    planned = appsvc.plan_appearance(ep, cfg, journal_dir=jdir)
    assert len(planned.plan.proposals) == 28
    res = appsvc.apply_appearance(
        planned, [p.id for p in planned.plan.proposals],
        backup=True, validate_native=True, journal_dir=jdir,
    )
    assert res.committed and res.backup_path is not None
    assert len(res.changed_paths) == 28
    rest = appsvc.restore_appearance(ep, jdir, backup=True, validate_native=True)
    assert rest.committed and _zip_members(ep) == orig

