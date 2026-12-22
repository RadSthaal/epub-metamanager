"""Lossless comic archive conversion tests, independent verification, and negative controls."""

from __future__ import annotations

import hashlib
import io
import tarfile
import zipfile
from pathlib import Path

import pytest

import archive_service as arc
import documents

_JPG_HDR = b'\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00'
_PNG_HDR = b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR'
_SAMPLE_COMICINFO = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<ComicInfo>'
    '<Title>ÅÄÖ Test Issue</Title>'
    '<Series>Space Saga</Series>'
    '<Number>3</Number>'
    '<Volume>1</Volume>'
    '<Writer>Jane Doe</Writer>'
    '<Publisher>Indy Press</Publisher>'
    '<Genre>Sci-Fi</Genre>'
    '</ComicInfo>'
).encode('utf-8')


def _sha256_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _make_sample_cbz(path: Path) -> tuple[Path, list[tuple[str, bytes]]]:
    entries = [
        ('ComicInfo.xml', _SAMPLE_COMICINFO),
        ('Chapter 1/001 — cover.jpg', _JPG_HDR + b'cover-pixels-12345'),
        ('Chapter 1/002 — 日本語.png', _PNG_HDR + b'page-two-pixels-67890'),
        ('notes.txt', b'Extra unrelated metadata note\n'),
    ]
    with zipfile.ZipFile(path, 'w') as zf:
        for name, data in entries:
            zf.writestr(name, data, compress_type=zipfile.ZIP_DEFLATED)
    return path, entries


def _make_sample_cbt(path: Path) -> tuple[Path, list[tuple[str, bytes]]]:
    entries = [
        ('ComicInfo.xml', _SAMPLE_COMICINFO),
        ('pages/01.jpg', _JPG_HDR + b'tar-page-1'),
        ('pages/02 — café.png', _PNG_HDR + b'tar-page-2'),
        ('readme.txt', b'Keep me byte exact\n'),
    ]
    with tarfile.open(path, 'w:', format=tarfile.PAX_FORMAT) as tf:
        for name, data in entries:
            ti = tarfile.TarInfo(name=name)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
    return path, entries


def _read_independent_manifest(path: Path, fmt: str) -> list[tuple[str, str]]:
    out = []
    if fmt == 'cbz':
        with zipfile.ZipFile(path, 'r') as zf:
            for zi in zf.infolist():
                if not zi.is_dir():
                    out.append((zi.filename, hashlib.sha256(zf.read(zi)).hexdigest()))
    else:
        with tarfile.open(path, 'r:') as tf:
            for m in tf.getmembers():
                if m.isfile():
                    with tf.extractfile(m) as f:
                        out.append((m.name, hashlib.sha256(f.read()).hexdigest()))
    return out


def test_convert_cbz_to_cbt_preserves_bytes_order_unicode_and_source(tmp_path):
    src, entries = _make_sample_cbz(tmp_path / 'issue.cbz')
    orig_hash = _sha256_file(src)
    dst = tmp_path / 'out' / 'issue.cbt'

    res = arc.convert_archive(src, dst, 'cbt')
    assert res.status == 'converted'
    assert res.source_unchanged is True
    assert res.entry_count == len(entries)
    assert _sha256_file(src) == orig_hash

    expected = [(n, hashlib.sha256(d).hexdigest()) for n, d in entries]
    assert _read_independent_manifest(dst, 'cbt') == expected

    # Open converted CBT via document adapter and verify metadata + post-conversion edit/save!
    doc = documents.open_document(dst)
    assert doc.fields['title'] == 'ÅÄÖ Test Issue'
    assert doc.fields['series'] == 'Space Saga'
    assert doc.fields['authors'] == ['Jane Doe']
    doc.fields['title'] = 'Edited After Conversion'
    assert doc.save(backup=True) is True
    reopened = documents.open_document(dst)
    assert reopened.fields['title'] == 'Edited After Conversion'


def test_convert_cbt_to_cbz_preserves_bytes_order_unicode_and_source(tmp_path):
    src, entries = _make_sample_cbt(tmp_path / 'issue.cbt')
    orig_hash = _sha256_file(src)
    dst = tmp_path / 'issue.cbz'

    res = arc.convert_archive(src, dst, 'cbz')
    assert res.status == 'converted'
    assert _sha256_file(src) == orig_hash
    expected = [(n, hashlib.sha256(d).hexdigest()) for n, d in entries]
    assert _read_independent_manifest(dst, 'cbz') == expected


def test_convert_refuses_cbr_cb7_targets_and_same_path(tmp_path):
    src, _ = _make_sample_cbz(tmp_path / 'src.cbz')
    with pytest.raises(arc.ArchiveUnsupportedError, match='RAR'):
        arc.convert_archive(src, tmp_path / 'out.cbr', 'cbr')
    with pytest.raises(arc.ArchiveUnsupportedError, match='CB7'):
        arc.convert_archive(src, tmp_path / 'out.cb7', 'cb7')
    with pytest.raises(arc.ArchiveError, match='differ'):
        arc.convert_archive(src, src, 'cbz')


def test_convert_overwrite_policy_and_verified_backup(tmp_path):
    src, _ = _make_sample_cbz(tmp_path / 'src.cbz')
    dst = tmp_path / 'existing.cbt'
    dst.write_bytes(b'old-important-content')
    old_hash = _sha256_file(dst)

    # Default overwrite=False refuses silently overwriting destination
    with pytest.raises(arc.ArchiveError, match='overwrite'):
        arc.convert_archive(src, dst, 'cbt', overwrite=False)
    assert _sha256_file(dst) == old_hash

    # Explicit overwrite=True with backup=True preserves old bytes in .bak
    res = arc.convert_archive(src, dst, 'cbt', overwrite=True, backup=True)
    assert res.status == 'converted'
    assert res.backup_path is not None and res.backup_path.is_file()
    assert _sha256_file(res.backup_path) == old_hash


def test_independent_verification_negative_controls(tmp_path):
    from archive_service.converter import _verify_output_independent

    src, entries = _make_sample_cbz(tmp_path / 'orig.cbz')
    exp = [('file', n, len(d), hashlib.sha256(d).hexdigest()) for n, d in entries]

    # Changed image byte detected
    tampered_byte = tmp_path / 'byte.cbz'
    with zipfile.ZipFile(tampered_byte, 'w') as zf:
        for i, (n, d) in enumerate(entries):
            zf.writestr(n, (d + b'!') if i == 1 else d)
    with pytest.raises(arc.ArchiveError, match='mismatch'):
        _verify_output_independent(tampered_byte, 'cbz', exp, arc.DEFAULT_LIMITS)

    # Reordered pages detected
    reordered = tmp_path / 'order.cbz'
    with zipfile.ZipFile(reordered, 'w') as zf:
        for n, d in reversed(entries):
            zf.writestr(n, d)
    with pytest.raises(arc.ArchiveError, match='mismatch'):
        _verify_output_independent(reordered, 'cbz', exp, arc.DEFAULT_LIMITS)

    # Dropped resource detected
    dropped = tmp_path / 'drop.cbz'
    with zipfile.ZipFile(dropped, 'w') as zf:
        for n, d in entries[:-1]:
            zf.writestr(n, d)
    with pytest.raises(arc.ArchiveError, match='count mismatch'):
        _verify_output_independent(dropped, 'cbz', exp, arc.DEFAULT_LIMITS)


def test_convert_batch_reports_per_file_outcomes_and_cancel(tmp_path):
    good1, _ = _make_sample_cbz(tmp_path / 'a.cbz')
    good2, _ = _make_sample_cbz(tmp_path / 'b.cbz')
    bad = tmp_path / 'bad.cbz'
    bad.write_bytes(b'not a zip archive')

    res = arc.convert_archive_batch(
        [
            (good1, tmp_path / 'out' / 'a.cbt'),
            (bad, tmp_path / 'out' / 'bad.cbt'),
            (good2, tmp_path / 'out' / 'b.cbt'),
        ],
        'cbt',
    )
    assert [r.status for r in res] == ['converted', 'refused', 'converted']
    assert not (tmp_path / 'out' / 'bad.cbt').exists()


def test_real_backend_cb7_cbr_if_available(tmp_path):
    """Test real-world CB7/CBR reading and conversion if optional backend is present and corpus exists."""
    probe = arc.probe_optional_archive_backend()
    corpus = Path(r'c:\dev\Google Antimatter\Ebook metadata\Fildatabas\EPUB-MetaManager-RealWorld-Corpus')
    if probe.get('available') != '1' or not (corpus / 'CB7').is_dir():
        pytest.skip('Optional libarchive backend or real-world corpus unavailable')
    cb7 = sorted((corpus / 'CB7').iterdir())[0]
    cbr = sorted((corpus / 'CBR').iterdir())[0]
    for src, expected_fid in ((cb7, 'cb7'), (cbr, 'cbr')):
        before = _sha256_file(src)
        doc = documents.open_document(src)
        assert doc.format_id == expected_fid
        assert doc.capabilities.is_read_only is True
        assert doc.dirty is False
        assert doc.has_cover is True
        assert doc.cover_bytes()
        with pytest.raises(documents.EpubError, match='read-only'):
            doc.save()
        out_cbz = tmp_path / f'{expected_fid}_conv.cbz'
        conv = arc.convert_archive(src, out_cbz, 'cbz')
        assert conv.status == 'converted'
        assert _sha256_file(src) == before
        reopened = documents.open_document(out_cbz)
        assert reopened.format_id == 'cbz'
        assert reopened.has_cover is True
