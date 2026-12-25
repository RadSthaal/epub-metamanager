"""Stage A regression tests: revision-pinned ArchiveSession, Document Protection Analysis, and shared operations."""

from __future__ import annotations

import hashlib
import io
import os
import subprocess
import sys
import tarfile
import threading
import time
import zipfile
from pathlib import Path
from unittest import mock

import pytest

import archive_service
import document_protection as dp
import documents
import epub_metadata as em
import native_validation as nv
import operations as ops
import persistence as tx


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_cbz(path: Path, pages: dict[str, bytes] | None = None, *, comic_info: bytes | None = None) -> Path:
    pages = pages or {f'{i:03d}.jpg': (f'PAGE-{i}-'.encode() * 200) for i in range(1, 7)}
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as zf:
        for name, data in pages.items():
            zf.writestr(name, data)
        if comic_info is not None:
            zf.writestr('ComicInfo.xml', comic_info)
    return path


def _make_cbt(path: Path, pages: dict[str, bytes] | None = None) -> Path:
    pages = pages or {f'{i:03d}.jpg': (f'TARPAGE-{i}-'.encode() * 200) for i in range(1, 6)}
    with tarfile.open(path, 'w:') as tf:
        for name, data in pages.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return path


def _set_zip_encrypted_flag(path: Path) -> None:
    """Set general-purpose bit 0 (encrypted) in both local and central directory ZIP headers."""
    data = bytearray(path.read_bytes())
    pos = 0
    while True:
        idx = data.find(b'PK\x03\x04', pos)
        if idx < 0:
            break
        data[idx + 6] |= 1
        pos = idx + 4
    pos = 0
    while True:
        idx = data.find(b'PK\x01\x02', pos)
        if idx < 0:
            break
        data[idx + 8] |= 1
        pos = idx + 4
    path.write_bytes(data)


def _make_epub(
    path: Path,
    *,
    title: str = 'The Test Book',
    authors: tuple[str, ...] = ('Jane Doe',),
    extra_files: dict[str, bytes] | None = None,
    encrypted_entry: str | None = None,
) -> Path:
    author_xml = ''.join(f'<dc:creator>{a}</dc:creator>' for a in authors)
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
            '<?xml version="1.0" encoding="utf-8"?><package version="3.0" '
            'unique-identifier="id" xmlns="http://www.idpf.org/2007/opf">'
            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
            '<dc:identifier id="id">urn:uuid:11111111-1111-1111-1111-111111111111</dc:identifier>'
            f'<dc:title>{title}</dc:title><dc:language>en</dc:language>'
            f'{author_xml}</metadata>'
            '<manifest><item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/></manifest>'
            '<spine><itemref idref="nav"/></spine></package>',
        )
        zf.writestr(
            'OEBPS/nav.xhtml',
            '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Nav</title></head>'
            '<body><nav><h1>TOC</h1></nav></body></html>',
        )
        for name, data in (extra_files or {}).items():
            zf.writestr(name, data)
        if encrypted_entry:
            zf.writestr(encrypted_entry, b'encrypted-payload')
    if encrypted_entry:
        _set_zip_encrypted_flag(path)
    return path


def _make_pdf(path: Path, *, password: str | None = None, signed: bool = False) -> Path:
    from pypdf import PdfWriter
    from pypdf.generic import DictionaryObject, NameObject

    w = PdfWriter()
    w.add_blank_page(width=200, height=200)
    w.add_metadata({'/Title': 'Sample PDF', '/Author': 'Alice Smith'})
    if signed:
        sig_field = DictionaryObject({
            NameObject('/FT'): NameObject('/Sig'),
            NameObject('/T'): NameObject('/Sig1'),
            NameObject('/V'): DictionaryObject({NameObject('/Type'): NameObject('/Sig')}),
        })
        w._root_object[NameObject('/AcroForm')] = DictionaryObject({
            NameObject('/Fields'): w._add_object(sig_field),
            NameObject('/SigFlags'): w._add_object(sig_field),
        })
        from pypdf.generic import ArrayObject
        w._root_object[NameObject('/AcroForm')][NameObject('/Fields')] = ArrayObject([w._add_object(sig_field)])
    if password:
        w.encrypt(password)
    with path.open('wb') as f:
        w.write(f)
    return path


def _make_fb2(path: Path) -> Path:
    xml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
        '<description><title-info>'
        '<genre>sf</genre><author><first-name>Ada</first-name><last-name>Lovelace</last-name></author>'
        '<book-title>Analytical Notes</book-title><lang>en</lang>'
        '</title-info></description>'
        '<body><section><p>Hello.</p></section></body></FictionBook>'
    )
    path.write_bytes(xml.encode('utf-8'))
    return path


# ---------------------------------------------------------------------------
# 1. Revision-pinned ArchiveSession
# ---------------------------------------------------------------------------

def test_archive_session_cbz_and_cbt_warm_reads_avoid_full_rehash(tmp_path):
    pages = {f'{i:03d}.jpg': bytes([i % 256]) * 4096 for i in range(1, 11)}
    cbz = _make_cbz(tmp_path / 'book.cbz', pages)
    cbt = _make_cbt(tmp_path / 'book.cbt', pages)

    for arch in (cbz, cbt):
        cache = archive_service.RevisionBoundedCache(max_entries=16, max_bytes=1024 * 1024)
        with archive_service.open_archive_session(arch, cache=cache) as sess:
            for name, expected in pages.items():
                assert sess.read_bytes(name) == expected
            assert sess.stats.cache_misses == len(pages)
            assert sess.stats.cache_hits == 0
            if sess._fast_verify_supported:
                assert sess.stats.full_hash_verifications == 0
                # Warm repeated reads must hit cache without full-archive SHA-256 re-hashing
                for name, expected in pages.items():
                    assert sess.read_bytes(name) == expected
                assert sess.stats.cache_hits == len(pages)
                assert sess.stats.full_hash_verifications == 0
                assert sess.stats.pinned_verifications >= len(pages) * 2
                sess.verify_full()
                assert sess.stats.full_hash_verifications == 1
            else:
                for name, expected in pages.items():
                    assert sess.read_bytes(name) == expected
                assert sess.stats.cache_hits == len(pages)
                before_full = sess.stats.full_hash_verifications
                assert before_full >= len(pages) * 2
                sess.verify_full()
                assert sess.stats.full_hash_verifications == before_full + 1


def test_archive_session_respects_cache_bounds_and_evicts(tmp_path):
    pages = {f'{i:03d}.jpg': (f'P{i}'.encode() * 1024) for i in range(1, 9)}
    cbz = _make_cbz(tmp_path / 'bounded.cbz', pages)
    limits = archive_service.ArchiveLimits(max_cache_entries=3, max_cache_bytes=10 * 1024)
    cache = archive_service.RevisionBoundedCache(max_entries=3, max_bytes=10 * 1024)
    with archive_service.open_archive_session(cbz, limits=limits, cache=cache) as sess:
        for name in pages:
            assert sess.read_bytes(name) == pages[name]
        assert len(cache) <= 3
        assert cache.total_bytes <= 10 * 1024


def test_archive_session_detects_replacement_and_same_size_restored_mtime_overwrite(tmp_path):
    pages = {'001.jpg': b'A' * 4096, '002.jpg': b'B' * 4096}
    cbz = _make_cbz(tmp_path / 'mutable.cbz', pages)
    cache = archive_service.RevisionBoundedCache()

    # File replacement (rename) — Windows refuses os.replace over an open read-only FD (good lock hint);
    # test live replacement on POSIX, and verify pinned handle rejects replacement when closed/re-bound on Windows.
    if os.name != 'nt':
        with archive_service.open_archive_session(cbz, cache=cache) as sess:
            assert sess.read_bytes('001.jpg') == pages['001.jpg']
            replacement = _make_cbz(tmp_path / 'rep.cbz', {'001.jpg': b'Z' * 4096, '002.jpg': b'Y' * 4096})
            os.replace(replacement, cbz)
            with pytest.raises(tx.ExternalChange):
                sess.read_bytes('001.jpg')
            assert sess.is_stale
            assert len(cache) == 0
    else:
        with archive_service.open_archive_session(cbz, cache=cache) as sess:
            assert sess.read_bytes('001.jpg') == pages['001.jpg']
            assert (sess.stats.pinned_verifications >= 2 if sess._fast_verify_supported else sess.stats.full_hash_verifications >= 2)
        replacement = _make_cbz(tmp_path / 'rep.cbz', {'001.jpg': b'Z' * 4096, '002.jpg': b'Y' * 4096})
        os.replace(replacement, cbz)
        with archive_service.open_archive_session(cbz, cache=cache) as sess2:
            assert sess2.read_bytes('001.jpg') == b'Z' * 4096

    # Same-size in-place overwrite with restored atime/mtime
    cbz2 = _make_cbz(tmp_path / 'inplace.cbz', pages)
    cache2 = archive_service.RevisionBoundedCache()
    with archive_service.open_archive_session(cbz2, cache=cache2) as sess:
        assert sess.read_bytes('001.jpg') == pages['001.jpg']
        st0 = cbz2.stat()
        time.sleep(0.05)
        with cbz2.open('r+b') as f:
            buf = bytearray(f.read())
            buf[-1] ^= 0xFF
            f.seek(0)
            f.write(buf)
        os.utime(cbz2, ns=(st0.st_atime_ns, st0.st_mtime_ns))
        with pytest.raises(tx.ExternalChange):
            sess.read_bytes('001.jpg')
        assert sess.is_stale
        assert len(cache2) == 0


def test_archive_session_strict_mode_and_fallback_when_ctime_unavailable(tmp_path):
    cbz = _make_cbz(tmp_path / 'strict.cbz')
    with archive_service.open_archive_session(cbz, verify_mode='strict') as sess:
        assert sess.read_bytes('001.jpg').startswith(b'PAGE-1-')
        assert sess.stats.full_hash_verifications >= 2

    with archive_service.open_archive_session(cbz) as sess:
        sess._fast_verify_supported = False
        assert sess.read_bytes('001.jpg').startswith(b'PAGE-1-')
        assert sess.stats.full_hash_verifications >= 1


def test_archive_session_preload_window_cancel_and_closed(tmp_path):
    pages = {f'{i:03d}.jpg': bytes([i]) * 512 for i in range(1, 11)}
    names = list(pages.keys())
    cbz = _make_cbz(tmp_path / 'window.cbz', pages)
    cache = archive_service.RevisionBoundedCache()
    sess = archive_service.open_archive_session(cbz, cache=cache)
    res = sess.preload_window(names, center_index=5, ahead=2, behind=1)
    assert set(res.keys()) == {'005.jpg', '006.jpg', '007.jpg', '008.jpg'}
    with pytest.raises(archive_service.ArchiveCancelledError):
        sess.preload_window(names, center_index=0, ahead=3, cancel=lambda: True)
    sess.close()
    assert sess.is_closed
    with pytest.raises(archive_service.ArchiveError):
        sess.read_bytes('001.jpg')


# ---------------------------------------------------------------------------
# 2. Document Protection Analysis
# ---------------------------------------------------------------------------

def test_protection_analysis_epub_states(tmp_path):
    clean = _make_epub(tmp_path / 'clean.epub')
    r = dp.analyze_protection(clean)
    assert (r.status, r.confidence, r.editable) == (dp.PROTECTION_NONE, 'confirmed', True)

    obf_xml = (
        '<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container" '
        'xmlns:enc="http://www.w3.org/2001/04/xmlenc#">'
        '<enc:EncryptedData><enc:EncryptionMethod Algorithm="http://www.idpf.org/2008/embedding"/>'
        '<enc:CipherData><enc:CipherReference URI="OEBPS/font.otf"/></enc:CipherData></enc:EncryptedData>'
        '</encryption>'
    ).encode('utf-8')
    obf = _make_epub(
        tmp_path / 'font_obf.epub',
        extra_files={'META-INF/encryption.xml': obf_xml, 'OEBPS/font.otf': b'obfuscated-font-bytes'},
    )
    r_obf = dp.analyze_protection(obf)
    assert (r_obf.status, r_obf.confidence, r_obf.editable) == (dp.PROTECTION_FONT_OBFUSCATION, 'confirmed', True)
    assert not r_obf.is_protected
    obf_missing = _make_epub(tmp_path / 'font_obf_missing.epub', extra_files={'META-INF/encryption.xml': obf_xml})
    r_obf_missing = dp.analyze_protection(obf_missing)
    assert (r_obf_missing.status, r_obf_missing.confidence, r_obf_missing.editable) == (
        dp.PROTECTION_FONT_OBFUSCATION, 'inconclusive', True,
    )
    assert 'OEBPS/font.otf' in ' '.join(r_obf_missing.notes)

    for marker_name in ('META-INF/sinf.xml', 'META-INF/license.lcpl'):
        drm = _make_epub(tmp_path / (marker_name.split('/')[-1] + '.epub'), extra_files={marker_name: b'<r/>'})
        before = _sha256(drm)
        rd = dp.analyze_protection(drm)
        assert (rd.status, rd.confidence, rd.editable) == (dp.PROTECTION_DRM, 'confirmed', False)
        assert _sha256(drm) == before

    # Generic rights.xml without ADEPT namespace is an inconclusive indicator (still read-only/refused)
    gen_rights = _make_epub(tmp_path / 'rights_generic.epub', extra_files={'META-INF/rights.xml': b'<rights/>'})
    rg = dp.analyze_protection(gen_rights)
    assert (rg.status, rg.confidence, rg.editable) == (dp.PROTECTION_UNKNOWN_ENCRYPTION, 'inconclusive', False)

    # Adobe ADEPT rights.xml is confirmed DRM
    adept_rights = _make_epub(
        tmp_path / 'rights_adept.epub',
        extra_files={'META-INF/rights.xml': b'<rights xmlns="http://ns.adobe.com/adept"><licenseToken/></rights>'},
    )
    ra_drm = dp.analyze_protection(adept_rights)
    assert (ra_drm.status, ra_drm.confidence, ra_drm.editable) == (dp.PROTECTION_DRM, 'confirmed', False)

    aes_xml = (
        '<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container" '
        'xmlns:enc="http://www.w3.org/2001/04/xmlenc#">'
        '<enc:EncryptedData><enc:EncryptionMethod Algorithm="http://www.w3.org/2001/04/xmlenc#aes128-cbc"/>'
        '<enc:CipherData><enc:CipherReference URI="OEBPS/ch1.xhtml"/></enc:CipherData></enc:EncryptedData>'
        '</encryption>'
    ).encode('utf-8')
    drm_aes = _make_epub(tmp_path / 'aes.epub', extra_files={'META-INF/encryption.xml': aes_xml})
    ra = dp.analyze_protection(drm_aes)
    assert ra.status == dp.PROTECTION_DRM and ra.editable is False
    assert 'OEBPS/ch1.xhtml' in ra.encrypted_resources

    unk_xml = (
        '<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container" '
        'xmlns:enc="http://www.w3.org/2001/04/xmlenc#">'
        '<enc:EncryptedData><enc:EncryptionMethod Algorithm="https://example.invalid/custom-cipher"/>'
        '<enc:CipherData><enc:CipherReference URI="OEBPS/ch1.xhtml"/></enc:CipherData></enc:EncryptedData>'
        '</encryption>'
    ).encode('utf-8')
    unk = _make_epub(tmp_path / 'unk.epub', extra_files={'META-INF/encryption.xml': unk_xml})
    ru = dp.analyze_protection(unk)
    assert ru.status == dp.PROTECTION_UNKNOWN_ENCRYPTION and ru.editable is False

    enc_zip = _make_epub(tmp_path / 'zip_enc.epub', encrypted_entry='OEBPS/secret.xhtml')
    rz = dp.analyze_protection(enc_zip)
    assert rz.status == dp.PROTECTION_ENCRYPTED_ARCHIVE and rz.editable is False


def test_protection_analysis_pdf_comic_fb2_and_inconclusive(tmp_path):
    pdf_clean = _make_pdf(tmp_path / 'plain.pdf')
    assert dp.analyze_protection(pdf_clean).status == dp.PROTECTION_NONE

    pdf_pw = _make_pdf(tmp_path / 'locked.pdf', password='secret')
    before = _sha256(pdf_pw)
    rpw = dp.analyze_protection(pdf_pw)
    assert (rpw.status, rpw.editable) == (dp.PROTECTION_PASSWORD_PDF, False)
    assert _sha256(pdf_pw) == before

    pdf_sig = _make_pdf(tmp_path / 'signed.pdf', signed=True)
    rsig = dp.analyze_protection(pdf_sig)
    assert rsig.status == dp.PROTECTION_SIGNED_PDF
    assert rsig.editable is True and rsig.requires_confirmation is True

    bad_pdf = tmp_path / 'corrupt.pdf'
    bad_pdf.write_bytes(b'%PDF-1.7\ngarbage')
    assert dp.analyze_protection(bad_pdf).status == dp.PROTECTION_INCONCLUSIVE

    cbz = _make_cbz(tmp_path / 'ok.cbz')
    assert dp.analyze_protection(cbz).status == dp.PROTECTION_NONE

    enc_cbz = tmp_path / 'enc.cbz'
    with zipfile.ZipFile(enc_cbz, 'w') as zf:
        zf.writestr('001.jpg', b'secret')
    _set_zip_encrypted_flag(enc_cbz)
    assert dp.analyze_protection(enc_cbz).status == dp.PROTECTION_ENCRYPTED_ARCHIVE

    cbt = _make_cbt(tmp_path / 'ok.cbt')
    assert dp.analyze_protection(cbt).status == dp.PROTECTION_NONE

    fb2 = _make_fb2(tmp_path / 'ok.fb2')
    assert dp.analyze_protection(fb2).status == dp.PROTECTION_NONE

    # RAR5 encrypted header vs unflagged RAR without libarchive
    rar_enc = tmp_path / 'enc.cbr'
    rar_enc.write_bytes(bytes.fromhex('526172211a070100000000000a0400'))
    assert dp.analyze_protection(rar_enc).status == dp.PROTECTION_ENCRYPTED_ARCHIVE

    rar_unflagged = tmp_path / 'plain.cbr'
    rar_unflagged.write_bytes(bytes.fromhex('526172211a070100000000000a0000'))
    with mock.patch.object(archive_service, 'probe_optional_archive_backend', return_value={'available': '0'}):
        r_rar = dp.analyze_protection(rar_unflagged)
        assert r_rar.status == dp.PROTECTION_INCONCLUSIVE
        assert r_rar.confidence == 'inconclusive'

    mobi = tmp_path / 'sample.mobi'
    mobi.write_bytes(b'BOOKMOBI' + b'\x00' * 100)
    assert dp.analyze_protection(mobi).status == dp.PROTECTION_INCONCLUSIVE
    assert dp.analyze_protection(tmp_path / 'missing.epub').status == dp.PROTECTION_INCONCLUSIVE


def test_protection_exposed_on_documents_validation_and_gui(tmp_path):
    epub = _make_epub(tmp_path / 'book.epub')
    pdf = _make_pdf(tmp_path / 'doc.pdf')
    fb2 = _make_fb2(tmp_path / 'story.fb2')
    cbz = _make_cbz(tmp_path / 'comic.cbz')

    for p in (epub, pdf, fb2, cbz):
        doc = documents.open_document(p)
        assert doc.protection is not None
        assert doc.protection.status == dp.PROTECTION_NONE

    rep = nv.validate_documents([epub, pdf], engine='native')
    assert all(o.protection is not None for o in rep.outcomes)
    assert 'Protection:' in rep.to_text()
    as_dict = rep.to_dict()
    assert all('protection' in o for o in as_dict['outcomes'])


# ---------------------------------------------------------------------------
# 3. GUI-Independent Operation Interface
# ---------------------------------------------------------------------------

def test_stage_a_modules_are_gui_independent():
    code = (
        "import sys; "
        "import archive_service.session, document_protection, operations; "
        "assert 'tkinter' not in sys.modules, 'tkinter was imported!'"
    )
    proc = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr or proc.stdout


def test_operations_capability_checks_and_dry_run_vs_apply(tmp_path):
    epub = _make_epub(tmp_path / 'sample.epub', title='The Great Novel', authors=('Jane Doe',))
    book = em.Book(epub)
    reg = ops.DEFAULT_OPERATION_REGISTRY
    assert {'metadata.edit', 'metadata.author_sort', 'metadata.title_sort',
            'analysis.protection', 'validation.native', 'archive.convert'}.issubset(set(reg.ids()))

    # Dry run leaves file and fields untouched
    meta_op = reg.get('metadata.edit')
    ctx_dry = ops.OperationContext(dry_run=True)
    plan = meta_op.plan(book, {'rules': [{'field': 'publisher', 'op': 'set', 'a': 'Acme Press'}], 'commit': True}, ctx_dry)
    assert not plan.is_noop
    before_hash = _sha256(epub)
    r_dry = meta_op.apply(book, plan, ctx_dry)
    assert r_dry.status == 'dry_run' and not r_dry.committed
    assert _sha256(epub) == before_hash
    assert book.fields['publisher'] == ''

    # Apply + commit persists to disk
    ctx_live = ops.OperationContext(dry_run=False, backup=True)
    r_live = meta_op.apply(book, plan, ctx_live)
    assert r_live.status == 'applied' and r_live.committed and r_live.backup_path is not None
    assert em.Book(epub).fields['publisher'] == 'Acme Press'

    # Author sort & Title sort
    as_op = reg.get('metadata.author_sort')
    as_plan = as_op.plan(book, {'format': 'Lastname, Firstname', 'commit': False}, ctx_live)
    assert as_op.apply(book, as_plan, ctx_live).status == 'applied'
    assert book.fields['author_sort'] == 'Doe, Jane'

    ts_op = reg.get('metadata.title_sort')
    ts_plan = ts_op.plan(book, {'commit': False}, ctx_live)
    assert ts_op.apply(book, ts_plan, ctx_live).status == 'applied'
    assert book.fields['title_sort'] == 'Great Novel, The'

    # Stale snapshot rejection
    book2 = em.Book(epub)
    stale_plan = meta_op.plan(book2, {'rules': [{'field': 'publisher', 'op': 'set', 'a': 'Other'}], 'commit': True}, ctx_live)
    time.sleep(0.05)
    # Modify on disk externally
    book_ext = em.Book(epub)
    book_ext.fields['publisher'] = 'External'
    book_ext.save(backup=False)
    r_stale = meta_op.apply(book2, stale_plan, ctx_live)
    assert r_stale.status == 'refused' and not r_stale.committed

    # Cancellation
    ev = threading.Event()
    ev.set()
    r_cancel = meta_op.apply(book2, stale_plan, ops.OperationContext(cancel_event=ev))
    assert r_cancel.status == 'cancelled' and not r_cancel.committed

    # DRM refused for mutating op, allowed for protection analysis
    drm_epub = _make_epub(tmp_path / 'drm.epub', extra_files={'META-INF/rights.xml': b'<r/>'})
    assert not meta_op.check_capability(drm_epub).allowed
    assert reg.get('analysis.protection').check_capability(drm_epub).allowed

    # Signed PDF requires confirmation
    sig_pdf = _make_pdf(tmp_path / 'sig.pdf', signed=True)
    chk_no = meta_op.check_capability(sig_pdf, allow_signed_pdf=False)
    assert not chk_no.allowed and chk_no.requires_confirmation
    chk_yes = meta_op.check_capability(sig_pdf, allow_signed_pdf=True)
    assert chk_yes.allowed

    # Read-only CB7 refused for metadata.edit
    fake_cb7 = tmp_path / 'issue.cb7'
    fake_cb7.write_bytes(b"7z\xbc\xaf'\x1c" + b'\x00' * 32)
    assert not meta_op.check_capability(fake_cb7).allowed

    # Archive convert dry-run + live
    cbz = _make_cbz(tmp_path / 'in.cbz')
    conv_op = reg.get('archive.convert')
    cbt_out = tmp_path / 'out.cbt'
    cplan = conv_op.plan(cbz, {'target_format': 'cbt', 'destination': cbt_out}, ctx_dry)
    assert conv_op.apply(cbz, cplan, ctx_dry).status == 'dry_run'
    assert not cbt_out.exists()
    cres = conv_op.apply(cbz, cplan, ctx_live)
    assert cres.status == 'applied' and cres.committed and cbt_out.exists()

    # Protection + native validation operations
    prot_op = reg.get('analysis.protection')
    pplan = prot_op.plan(epub, {}, ctx_live)
    assert prot_op.apply(epub, pplan, ctx_live).data['protection']['status'] == dp.PROTECTION_NONE
    val_op = reg.get('validation.native')
    vplan = val_op.plan(epub, {'engine': 'native'}, ctx_live)
    assert val_op.apply(epub, vplan, ctx_live).status == 'applied'
