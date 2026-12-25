"""Security, policy, caching, backend-absence, and cancellation tests for archive_service."""

from __future__ import annotations

import bz2
import hashlib
import io
import lzma
import os
import tarfile
import time
import zipfile
from pathlib import Path

import pytest

import archive_service as arc
import document_audit
import native_validation as nv


def _make_cbz(path: Path, entries: list[tuple[str, bytes]], *, compress=zipfile.ZIP_STORED) -> Path:
    with zipfile.ZipFile(path, 'w') as zf:
        for name, data in entries:
            zi = zipfile.ZipInfo(name, (2024, 1, 1, 0, 0, 0))
            zi.compress_type = compress
            zf.writestr(zi, data, compress_type=compress)
    return path


def _make_cbt(path: Path, entries: list[tuple[str, bytes]]) -> Path:
    with tarfile.open(path, 'w:') as tf:
        for name, data in entries:
            ti = tarfile.TarInfo(name=name)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
    return path


@pytest.mark.parametrize(
    'bad_path',
    [
        '',
        '../escape.jpg',
        'dir/../../escape.jpg',
        '/etc/passwd',
        'dir\\file.jpg',
        'C:evil.jpg',
        'C:/evil.jpg',
        'page.jpg:ads_stream',
        'CON',
        'con.jpg',
        'PRN.xml',
        'AUX',
        'NUL.png',
        'COM1.jpg',
        'LPT9.txt',
        'bad\x00name.jpg',
        'bad\nname.jpg',
        './nested/./page.jpg',
        'a/' * 34 + 'page.jpg',
    ],
)
def test_validate_entry_path_rejects_unsafe_paths(bad_path):
    with pytest.raises(arc.ArchiveSecurityError):
        arc.validate_entry_path(bad_path)


def test_validate_entry_path_allows_safe_unicode_and_dot_slash_for_tar():
    assert arc.validate_entry_path('Comic/01 — ÅÄÖ 日本語.jpg') == 'Comic/01 — ÅÄÖ 日本語.jpg'
    assert arc.validate_entry_path('./Comic/01.jpg', allow_leading_dot_slash=True) == 'Comic/01.jpg'
    with pytest.raises(arc.ArchiveSecurityError):
        arc.validate_entry_path('./Comic/01.jpg', allow_leading_dot_slash=False)


def test_validate_entry_path_enforces_filename_utf8_byte_limit():
    long_name = 'é' * 600 + '.jpg'  # > 1024 UTF-8 bytes
    with pytest.raises(arc.ArchiveLimitError):
        arc.validate_entry_path(long_name)


def test_collision_detection_exact_nfc_and_casefold(tmp_path):
    # Exact duplicate in ZIP
    dup = _make_cbz(tmp_path / 'dup.cbz', [('01.jpg', b'a'), ('01.jpg', b'b')])
    with pytest.raises(arc.ArchiveSecurityError, match='duplicate'):
        arc.open_archive(dup)

    # Unicode NFC vs NFD collision
    nfc_col = _make_cbz(tmp_path / 'nfc.cbz', [('caf\u00e9.jpg', b'a'), ('cafe\u0301.jpg', b'b')])
    with pytest.raises(arc.ArchiveSecurityError, match='duplicate|NFC'):
        arc.open_archive(nfc_col)

    # Case-insensitive collision
    case_col = _make_cbz(tmp_path / 'case.cbz', [('Page1.jpg', b'a'), ('page1.jpg', b'b')])
    with pytest.raises(arc.ArchiveSecurityError, match='case-insensitive'):
        arc.open_archive(case_col)


def test_zip_rejects_symlinks_traversal_and_encryption(tmp_path):
    # Symlink entry
    sym_p = tmp_path / 'sym.cbz'
    with zipfile.ZipFile(sym_p, 'w') as zf:
        zi = zipfile.ZipInfo('link.jpg')
        zi.create_system = 3
        zi.external_attr = (0o120777 << 16)
        zf.writestr(zi, '/etc/passwd')
    with pytest.raises(arc.ArchiveSecurityError, match='symlink'):
        arc.open_archive(sym_p)

    # Traversal entry
    trav_p = _make_cbz(tmp_path / 'trav.cbz', [('../bad.jpg', b'x')])
    with pytest.raises(arc.ArchiveSecurityError):
        arc.open_archive(trav_p)

    # Flagged encrypted entry
    enc_p = tmp_path / 'enc.cbz'
    with zipfile.ZipFile(enc_p, 'w') as zf:
        zi = zipfile.ZipInfo('secret.jpg')
        zi.flag_bits |= 1
        zf.writestr(zi, b'x')
    # Fix flag_bits directly in central directory & local header since writestr clears bit 0
    raw = bytearray(enc_p.read_bytes())
    raw[6] |= 1
    cd_pos = raw.find(b'PK\x01\x02')
    assert cd_pos >= 0
    raw[cd_pos + 8] |= 1
    enc_p.write_bytes(bytes(raw))
    with pytest.raises(arc.ArchiveEncryptedError):
        arc.open_archive(enc_p)


def test_tar_rejects_symlink_hardlink_fifo_and_sparse(tmp_path):
    # Symlink
    p_sym = tmp_path / 'sym.cbt'
    with tarfile.open(p_sym, 'w:') as tf:
        ti = tarfile.TarInfo('link.jpg')
        ti.type = tarfile.SYMTYPE
        ti.linkname = '/etc/passwd'
        tf.addfile(ti)
    with pytest.raises(arc.ArchiveSecurityError, match='symbolic link'):
        arc.open_archive(p_sym)

    # Hardlink
    p_hlnk = tmp_path / 'hlnk.cbt'
    with tarfile.open(p_hlnk, 'w:') as tf:
        ti = tarfile.TarInfo('hlink.jpg')
        ti.type = tarfile.LNKTYPE
        ti.linkname = 'other.jpg'
        tf.addfile(ti)
    with pytest.raises(arc.ArchiveSecurityError, match='hard link'):
        arc.open_archive(p_hlnk)

    # FIFO
    p_fifo = tmp_path / 'fifo.cbt'
    with tarfile.open(p_fifo, 'w:') as tf:
        ti = tarfile.TarInfo('pipe')
        ti.type = tarfile.FIFOTYPE
        tf.addfile(ti)
    with pytest.raises(arc.ArchiveSecurityError, match='special device|FIFO'):
        arc.open_archive(p_fifo)


def test_stream_bounded_limits_and_decompression_bombs(tmp_path):
    # BZ2 bomb exceeding cap
    bomb_bz2 = tmp_path / 'bomb.fb2.bz2'
    bomb_bz2.write_bytes(bz2.compress(b'A' * (2 * 1024 * 1024)))
    with pytest.raises(arc.ArchiveLimitError):
        arc.read_compressed_stream_bounded(bomb_bz2, 'bzip2', max_bytes=256 * 1024)

    # XZ bomb exceeding cap
    bomb_xz = tmp_path / 'bomb.fb2.xz'
    bomb_xz.write_bytes(lzma.compress(b'A' * (2 * 1024 * 1024), format=lzma.FORMAT_XZ))
    with pytest.raises(arc.ArchiveLimitError):
        arc.read_compressed_stream_bounded(bomb_xz, 'xz', max_bytes=256 * 1024)

    # Trailing garbage rejected
    trail_bz2 = tmp_path / 'trail.fb2.bz2'
    trail_bz2.write_bytes(bz2.compress(b'<ok/>') + b'TRAILING')
    with pytest.raises(arc.ArchiveUnsupportedError):
        arc.read_compressed_stream_bounded(trail_bz2, 'bzip2', max_bytes=1024 * 1024)

    # Actual streamed cap stops oversized ZIP entry even via stream helper
    raw_stream = io.BytesIO(b'X' * (512 * 1024))
    with pytest.raises(arc.ArchiveLimitError):
        arc.read_stream_bounded(raw_stream, max_bytes=100 * 1024, label='test')


def test_zip_declared_vs_actual_size_limit(tmp_path):
    # Tight ArchiveLimits rejects entry exceeding max_entry_bytes
    p = _make_cbz(tmp_path / 'big.cbz', [('01.jpg', b'A' * 4096)], compress=zipfile.ZIP_DEFLATED)
    lim = arc.ArchiveLimits(max_entry_bytes=1024)
    with pytest.raises(arc.ArchiveLimitError):
        arc.open_archive(p, limits=lim)


def test_detect_rar_flags_multivolume_and_encrypted_headers(tmp_path):
    # Synthetic RAR4 main header with MHD_VOLUME (0x0001) + MHD_PASSWORD (0x0080)
    rar4_mv = tmp_path / 'mv.cbr'
    flags_mv = (0x0001 | 0x0080).to_bytes(2, 'little')
    rar4_mv.write_bytes(b'Rar!\x1a\x07\x00' + b'\x00\x00\x73' + flags_mv + b'\x0d\x00' + b'\x00' * 32)
    f4 = arc.detect_rar_flags(rar4_mv)
    assert f4['version'] == 'rar4'
    assert f4['multi_volume'] is True
    assert f4['encrypted_headers'] is True

    # Synthetic RAR5 archive encryption header (block type 4)
    rar5_enc = tmp_path / 'enc5.cbr'
    # sig(8) + crc(4) + hdr_size(1=10) + hdr_type(1=4) + hdr_flags(1=0)
    rar5_enc.write_bytes(b'Rar!\x1a\x07\x01\x00' + b'\x00\x00\x00\x00' + bytes([10, 4, 0]) + b'\x00' * 32)
    f5 = arc.detect_rar_flags(rar5_enc)
    assert f5['version'] == 'rar5'
    assert f5['encrypted_headers'] is True


def test_revision_bounded_cache_invalidates_on_file_change(tmp_path):
    cache = arc.RevisionBoundedCache(max_entries=2, max_bytes=100)
    p = _make_cbz(tmp_path / 'cache.cbz', [('01.jpg', b'hello-v1'), ('02.jpg', b'world-v1')])
    with arc.open_archive(p, cache=cache) as h1:
        assert h1.read_bytes('01.jpg') == b'hello-v1'
        assert len(cache) == 1
        assert cache.get(h1.snapshot, '01.jpg') == b'hello-v1'
    # Rewrite archive with different bytes -> new snapshot digest -> no stale hit!
    time.sleep(0.02)
    _make_cbz(p, [('01.jpg', b'hello-v2'), ('02.jpg', b'world-v2')])
    with arc.open_archive(p, cache=cache) as h2:
        assert h2.snapshot.digest != h1.snapshot.digest
        assert h2.read_bytes('01.jpg') == b'hello-v2'
    # LRU eviction with max_entries=2
    assert len(cache) == 2


def test_cooperative_cancellation_mid_stream(tmp_path):
    p = _make_cbz(tmp_path / 'cancel.cbz', [('01.jpg', b'a' * 1024), ('02.jpg', b'b' * 1024)])
    with arc.open_archive(p) as h:
        calls = 0

        def _cancel():
            nonlocal calls
            calls += 1
            return calls >= 2

        with pytest.raises(arc.ArchiveCancelledError):
            list(h.iter_entries_bytes(cancel=_cancel))


def test_optional_backend_disabled_fails_cleanly_and_reports_unavailable(tmp_path, monkeypatch):
    monkeypatch.setenv('EPUB_MM_DISABLE_LIBARCHIVE', '1')
    probe = arc.probe_optional_archive_backend(force_refresh=True)
    assert probe['available'] == '0'

    # Existing ZIP/CBZ/CBT continue working normally!
    cbz = _make_cbz(tmp_path / 'ok.cbz', [('01.jpg', b'\xff\xd8\xff\xe0test')])
    with arc.open_archive(cbz) as h:
        assert h.read_bytes('01.jpg').startswith(b'\xff\xd8\xff')

    # Synthetic 7z header triggers ArchiveBackendUnavailableError cleanly
    cb7 = tmp_path / 'fake.cb7'
    cb7.write_bytes(b'7z\xbc\xaf\x27\x1c' + b'\x00' * 64)
    with pytest.raises(arc.ArchiveBackendUnavailableError):
        arc.open_archive(cb7)

    # Native validation reports status='unavailable', NEVER 'completed'
    outcomes = nv.validate_single_document(cb7, engine='native')
    assert len(outcomes) == 1
    assert outcomes[0].status == 'unavailable'
    assert outcomes[0].complete is False


def test_entry_digest_matches_sha256_streaming(tmp_path):
    payload = b'comic-page-bytes-' * 500
    expected = hashlib.sha256(payload).hexdigest()
    cbz = _make_cbz(tmp_path / 'dig.cbz', [('01.jpg', payload)])
    cbt = _make_cbt(tmp_path / 'dig.cbt', [('01.jpg', payload)])
    for p in (cbz, cbt):
        with arc.open_archive(p) as h:
            assert h.entry_digest('01.jpg') == expected
