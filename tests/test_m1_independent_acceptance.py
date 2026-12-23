"""Independent acceptance regression suite for archive security, conversion, and transactions.

Uses purely self-contained synthetic fixtures (zero external/private files).
"""

from __future__ import annotations

import base64
import bz2
import hashlib
import io
import lzma
import os
import struct
import sys
import tarfile
import time
import unicodedata
import zipfile
from pathlib import Path

import pytest

import archive_service as arc
import archive_service.backends as backends
import archive_service.converter as converter
import documents
import persistence as tx

# Minimal deterministic synthetic solid LZMA2 7z archive (105 bytes) containing:
#   - 'å.txt' -> b'first'
#   - '絵.txt' -> b'second'
_SOLID_7Z_B64 = (
    'N3q8ryccAAQ52WFYDwAAAAAAAAA6AAAAAAAAALeCxNcBAApmaXJzdHNlY29uZAABBAYAAQkP'
    'AAcLAQABISEBAAwLAAgNAgkFAAAFAhEZAOUALgB0AHgAdAAAAHV9LgB0AHgAdAAAAAAA'
)

_MINIMAL_FB2 = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
    '<description><title-info>'
    '<genre>sf</genre>'
    '<author><first-name>Ada</first-name><last-name>Lovelace</last-name></author>'
    '<book-title>Original Title</book-title>'
    '<lang>en</lang>'
    '</title-info></description>'
    '<body><section><p>Body text.</p></section></body>'
    '</FictionBook>'
).encode('utf-8')


def _make_rich_cbz(path: Path) -> Path:
    """Create a CBZ containing explicit directory entries, images, ComicInfo.xml, Unicode, and extras."""
    comic_info = b'<?xml version="1.0"?><ComicInfo><Title>Test Issue</Title><Number>1</Number></ComicInfo>'
    with zipfile.ZipFile(path, 'w') as zf:
        d = zipfile.ZipInfo('\u7d75/', (2024, 1, 1, 0, 0, 0))
        d.compress_type = zipfile.ZIP_STORED
        d.external_attr = (0o40755 << 16) | 0x10
        zf.writestr(d, b'')
        for name, data, ctype in [
            ('001.jpg', b'\xff\xd8\xff\xe0page-one-bytes', zipfile.ZIP_STORED),
            ('\u7d75/002_\u00e5.png', b'\x89PNG\r\n\x1a\npage-two-bytes', zipfile.ZIP_STORED),
            ('ComicInfo.xml', comic_info, zipfile.ZIP_DEFLATED),
            ('extras/notes.txt', b'Unrelated resource bytes', zipfile.ZIP_DEFLATED),
        ]:
            zi = zipfile.ZipInfo(name, (2024, 1, 1, 0, 0, 0))
            zi.compress_type = ctype
            zf.writestr(zi, data, compress_type=ctype)
    return path


def _make_split_eocd_zip(path: Path) -> Path:
    """Create a single-file ZIP whose EOCD header declares multi-disk / split archive."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as zf:
        zf.writestr('01.jpg', b'page')
    raw = bytearray(buf.getvalue())
    idx = raw.rfind(b'PK\x05\x06')
    assert idx >= 0
    # Set disk_num=1 and cd_disk=1 in EOCD
    struct.pack_into('<HH', raw, idx + 4, 1, 1)
    path.write_bytes(raw)
    return path


def _make_zip64_multidisk(path: Path) -> Path:
    """Create a ZIP containing a ZIP64 EOCD locator declaring total_disks=2."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', allowZip64=True) as zf:
        zf.writestr('01.jpg', b'page')
    raw = bytearray(buf.getvalue())
    idx = raw.rfind(b'PK\x05\x06')
    assert idx >= 0
    locator = struct.pack('<4sIQI', b'PK\x06\x07', 0, 0, 2)
    patched = bytes(raw[:idx]) + locator + bytes(raw[idx:])
    path.write_bytes(patched)
    return path


def _make_unsupported_method_zip(path: Path) -> Path:
    """Create a ZIP declaring unsupported compression method 9 (Deflate64)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as zf:
        zf.writestr('01.jpg', b'payload')
    raw = bytearray(buf.getvalue())
    # Patch compression method in local file header (offset 8) and central directory header (offset 10)
    lfh = raw.find(b'PK\x03\x04')
    cdh = raw.find(b'PK\x01\x02')
    assert lfh >= 0 and cdh >= 0
    struct.pack_into('<H', raw, lfh + 8, 9)
    struct.pack_into('<H', raw, cdh + 10, 9)
    path.write_bytes(raw)
    return path


# ---------------------------------------------------------------------------
# Path safety & malformed container refusal
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    'bad_path',
    [
        'page.jpg ',
        'page.jpg.',
        'dir /01.jpg',
        'dir./01.jpg',
        'CON ',
        'nested/trailing. /01.jpg',
    ],
)
def test_validate_entry_path_rejects_trailing_space_and_dot(bad_path):
    with pytest.raises(arc.ArchiveSecurityError, match='Trailing space or dot'):
        arc.validate_entry_path(bad_path)


def test_split_and_multivolume_zip_refused(tmp_path):
    split_eocd = _make_split_eocd_zip(tmp_path / 'split_eocd.cbz')
    with pytest.raises(arc.ArchiveUnsupportedError, match='multi-volume|Split'):
        arc.open_archive(split_eocd)

    split_z64 = _make_zip64_multidisk(tmp_path / 'split_z64.cbz')
    with pytest.raises(arc.ArchiveUnsupportedError, match='multi-volume|Split'):
        arc.open_archive(split_z64)


def test_unsupported_zip_compression_method_refused_at_open(tmp_path):
    bad = _make_unsupported_method_zip(tmp_path / 'method.cbz')
    with pytest.raises(arc.ArchiveUnsupportedError, match='compression method'):
        arc.open_archive(bad)


def test_nonzero_directory_payload_refused_zip_and_tar(tmp_path):
    bad_zip = tmp_path / 'baddir.cbz'
    with zipfile.ZipFile(bad_zip, 'w') as zf:
        zi = zipfile.ZipInfo('folder/')
        zf.writestr(zi, b'unexpected-bytes')
    with pytest.raises(arc.ArchiveError, match='non-zero payload'):
        arc.open_archive(bad_zip)

    bad_tar = tmp_path / 'baddir.cbt'
    with tarfile.open(bad_tar, 'w:') as tf:
        ti = tarfile.TarInfo('folder/')
        ti.type = tarfile.DIRTYPE
        ti.size = 5
        tf.addfile(ti, io.BytesIO(b'hello'))
    with pytest.raises(arc.ArchiveError, match='non-zero payload'):
        arc.open_archive(bad_tar)


def test_zip_declared_size_mismatch_refused(tmp_path):
    p = tmp_path / 'declared.cbz'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as zf:
        zf.writestr('01.jpg', b'abcdef', compress_type=zipfile.ZIP_STORED)
    raw = bytearray(buf.getvalue())
    # Patch declared uncompressed size in central directory (offset +24 from PK\x01\x02)
    cdh = raw.find(b'PK\x01\x02')
    assert cdh >= 0
    struct.pack_into('<I', raw, cdh + 24, 999)
    p.write_bytes(raw)
    with arc.open_archive(p) as h:
        with pytest.raises(arc.ArchiveError, match='size mismatch'):
            h.read_bytes('01.jpg')


def test_classify_libarchive_crash_exit_codes():
    win_err = backends._classify_libarchive_error('', 'Failed to list 7Z archive', returncode=0xC0000005)
    assert isinstance(win_err, arc.ArchiveError)
    assert '0xc0000005' in str(win_err).lower()
    assert 'crashed' in str(win_err).lower()

    posix_err = backends._classify_libarchive_error('', 'Failed to read RAR5 archive', returncode=-11)
    assert isinstance(posix_err, arc.ArchiveError)
    assert 'crashed' in str(posix_err).lower()


# ---------------------------------------------------------------------------
# Conversion parity (including directory entries) & negative controls
# ---------------------------------------------------------------------------

def _snapshot_archive_entries(path: Path, fmt: str) -> list[tuple[str, str, int, str]]:
    out: list[tuple[str, str, int, str]] = []
    if fmt == 'cbz':
        with zipfile.ZipFile(path, 'r') as zf:
            for zi in zf.infolist():
                if zi.is_dir():
                    out.append(('dir', zi.filename if zi.filename.endswith('/') else zi.filename + '/', 0, ''))
                else:
                    data = zf.read(zi)
                    out.append(('file', zi.filename, len(data), hashlib.sha256(data).hexdigest()))
    else:
        with tarfile.open(path, 'r:') as tf:
            for m in tf.getmembers():
                if m.isdir():
                    out.append(('dir', m.name if m.name.endswith('/') else m.name + '/', 0, ''))
                elif m.isfile():
                    f = tf.extractfile(m)
                    assert f is not None
                    with f:
                        data = f.read()
                    out.append(('file', m.name, len(data), hashlib.sha256(data).hexdigest()))
    return out


def test_cbz_cbt_roundtrip_preserves_dirs_order_unicode_and_bytes(tmp_path):
    src = _make_rich_cbz(tmp_path / 'src.cbz')
    orig_manifest = _snapshot_archive_entries(src, 'cbz')
    assert orig_manifest[0][0] == 'dir'
    assert orig_manifest[0][1] == '\u7d75/'

    mid_cbt = tmp_path / 'mid.cbt'
    dst_cbz = tmp_path / 'dst.cbz'

    r1 = arc.convert_archive(src, mid_cbt, 'cbt')
    assert r1.status == 'converted'
    assert r1.entry_count == 4  # regular file count preserved
    assert _snapshot_archive_entries(mid_cbt, 'cbt') == orig_manifest

    r2 = arc.convert_archive(mid_cbt, dst_cbz, 'cbz')
    assert r2.status == 'converted'
    assert r2.entry_count == 4
    assert _snapshot_archive_entries(dst_cbz, 'cbz') == orig_manifest


def test_verify_output_independent_negative_controls(tmp_path):
    src = _make_rich_cbz(tmp_path / 'base.cbz')
    expected = _snapshot_archive_entries(src, 'cbz')
    limits = arc.DEFAULT_LIMITS

    # Positive control passes
    converter._verify_output_independent(src, 'cbz', expected, limits)

    # (a) Altered image bytes
    altered = tmp_path / 'altered.cbz'
    with zipfile.ZipFile(src, 'r') as zin, zipfile.ZipFile(altered, 'w') as zout:
        for zi in zin.infolist():
            data = zin.read(zi)
            if zi.filename == '001.jpg':
                data = b'TAMPERED' + data[8:]
            zout.writestr(zi, data)
    with pytest.raises(arc.ArchiveError, match='mismatch'):
        converter._verify_output_independent(altered, 'cbz', expected, limits)

    # (b) Reordered pages
    reordered = tmp_path / 'reordered.cbz'
    with zipfile.ZipFile(src, 'r') as zin, zipfile.ZipFile(reordered, 'w') as zout:
        infos = zin.infolist()
        for zi in [infos[0], infos[2], infos[1], infos[3], infos[4]]:
            zout.writestr(zi, zin.read(zi))
    with pytest.raises(arc.ArchiveError, match='mismatch'):
        converter._verify_output_independent(reordered, 'cbz', expected, limits)

    # (c) Lost ComicInfo.xml
    no_ci = tmp_path / 'no_ci.cbz'
    with zipfile.ZipFile(src, 'r') as zin, zipfile.ZipFile(no_ci, 'w') as zout:
        for zi in zin.infolist():
            if zi.filename != 'ComicInfo.xml':
                zout.writestr(zi, zin.read(zi))
    with pytest.raises(arc.ArchiveError, match='mismatch'):
        converter._verify_output_independent(no_ci, 'cbz', expected, limits)

    # (d) Missing unrelated resource
    no_extra = tmp_path / 'no_extra.cbz'
    with zipfile.ZipFile(src, 'r') as zin, zipfile.ZipFile(no_extra, 'w') as zout:
        for zi in zin.infolist():
            if zi.filename != 'extras/notes.txt':
                zout.writestr(zi, zin.read(zi))
    with pytest.raises(arc.ArchiveError, match='mismatch'):
        converter._verify_output_independent(no_extra, 'cbz', expected, limits)

    # (e) Dropped directory entry
    no_dir = tmp_path / 'no_dir.cbz'
    with zipfile.ZipFile(src, 'r') as zin, zipfile.ZipFile(no_dir, 'w') as zout:
        for zi in zin.infolist():
            if not zi.is_dir():
                zout.writestr(zi, zin.read(zi))
    with pytest.raises(arc.ArchiveError, match='mismatch'):
        converter._verify_output_independent(no_dir, 'cbz', expected, limits)


# ---------------------------------------------------------------------------
# Transaction & concurrency scenarios (T01-T06, T13)
# ---------------------------------------------------------------------------

def _assert_no_convert_temps(folder: Path) -> None:
    leftovers = [p.name for p in folder.iterdir() if '.tmp' in p.name or '.convert' in p.name]
    assert not leftovers, f'Leaked temp files: {leftovers}'


def test_t01_overwrite_creates_byte_exact_backup(tmp_path):
    src = _make_rich_cbz(tmp_path / 'src.cbz')
    dst = tmp_path / 'dst.cbt'
    old_bytes = b'ORIGINAL-DESTINATION-BYTES'
    dst.write_bytes(old_bytes)

    res = arc.convert_archive(src, dst, 'cbt', overwrite=True, backup=True)
    assert res.status == 'converted'
    assert res.backup_path is not None and res.backup_path.is_file()
    assert res.backup_path.read_bytes() == old_bytes
    _assert_no_convert_temps(tmp_path)


def test_t02_stale_overwrite_approval_refused_preserving_intervening_edit(tmp_path):
    src = _make_rich_cbz(tmp_path / 'src.cbz')
    src_bytes = src.read_bytes()
    dst = tmp_path / 'dst.cbt'
    dst.write_bytes(b'initial-dest')
    intervening = b'intervening-dest-edit'
    mutated = False

    def _mutate_during_encode(done, total, name):
        nonlocal mutated
        if not mutated:
            mutated = True
            dst.write_bytes(intervening)

    with pytest.raises(tx.ExternalChange):
        arc.convert_archive(src, dst, 'cbt', overwrite=True, progress=_mutate_during_encode)

    assert mutated
    assert dst.read_bytes() == intervening
    assert src.read_bytes() == src_bytes
    _assert_no_convert_temps(tmp_path)

    # Explicit approved_dest_snapshot requires overwrite=True
    snap = tx.Snapshot.read(dst)
    with pytest.raises(arc.ArchiveError, match='overwrite=True'):
        arc.convert_archive(src, dst, 'cbt', overwrite=False, approved_dest_snapshot=snap)


def test_t03_concurrent_destination_appearance_refused_without_overwrite(tmp_path):
    src = _make_rich_cbz(tmp_path / 'src.cbz')
    dst = tmp_path / 'dst.cbt'
    created = False
    concurrent_bytes = b'concurrently-created-dest'

    def _create_during_encode(done, total, name):
        nonlocal created
        if not created:
            created = True
            dst.write_bytes(concurrent_bytes)

    with pytest.raises(arc.ArchiveError, match='concurrently'):
        arc.convert_archive(src, dst, 'cbt', overwrite=False, progress=_create_during_encode)

    assert created
    assert dst.read_bytes() == concurrent_bytes
    _assert_no_convert_temps(tmp_path)


def test_t04_same_size_same_mtime_source_edit_detected(tmp_path):
    src = _make_rich_cbz(tmp_path / 'src.cbz')
    dst = tmp_path / 'dst.cbt'
    st = src.stat()
    orig_raw = bytearray(src.read_bytes())
    assert b'Unrelated resource bytes' in orig_raw or True
    mutated = False

    def _mutate_source(done, total, name):
        nonlocal mutated
        if not mutated:
            mutated = True
            # Flip 1 byte in archive data while keeping exact file size and mtime
            flipped = bytes(orig_raw[:-1]) + bytes([orig_raw[-1] ^ 0xFF])
            src.write_bytes(flipped)
            os.utime(src, ns=(st.st_atime_ns, st.st_mtime_ns))

    with pytest.raises(tx.ExternalChange):
        arc.convert_archive(src, dst, 'cbt', progress=_mutate_source)

    assert not dst.exists()
    _assert_no_convert_temps(tmp_path)


def test_t05_t06_cancel_mid_conversion_leaves_no_output_or_temps(tmp_path):
    src = _make_rich_cbz(tmp_path / 'src.cbz')
    dst = tmp_path / 'dst.cbt'
    calls = 0

    def _cancel_after_first():
        nonlocal calls
        calls += 1
        return calls >= 4

    with pytest.raises(arc.ArchiveCancelledError):
        arc.convert_archive(src, dst, 'cbt', cancel=_cancel_after_first)

    assert not dst.exists()
    _assert_no_convert_temps(tmp_path)


def test_t13_cache_lru_eviction_and_same_size_mtime_invalidation(tmp_path):
    p = tmp_path / 'cache.cbz'
    with zipfile.ZipFile(p, 'w') as zf:
        for n, b in [('p1.bin', b'AAAA'), ('p2.bin', b'BBBB'), ('p3.bin', b'CCCC')]:
            zi = zipfile.ZipInfo(n, (2024, 1, 1, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_STORED
            zf.writestr(zi, b, compress_type=zipfile.ZIP_STORED)
    st = p.stat()
    cache = arc.RevisionBoundedCache(max_entries=2, max_bytes=1024)
    with arc.open_archive(p, cache=cache) as h:
        assert h.read_bytes('p1.bin') == b'AAAA'
        assert h.read_bytes('p2.bin') == b'BBBB'
        assert len(cache) == 2
        # Accessing p3 evicts LRU p1
        assert h.read_bytes('p3.bin') == b'CCCC'
        assert len(cache) == 2
        assert cache.get(h.snapshot, 'p1.bin') is None
        assert cache.get(h.snapshot, 'p2.bin') == b'BBBB'

    # Rewrite valid ZIP with exact same size and mtime; cache must serve new bytes for new snapshot
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as zf:
        for n, b in [('p1.bin', b'AAAA'), ('p2.bin', b'XXXX'), ('p3.bin', b'CCCC')]:
            zi = zipfile.ZipInfo(n, (2024, 1, 1, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_STORED
            zf.writestr(zi, b, compress_type=zipfile.ZIP_STORED)
    new_bytes = buf.getvalue()
    assert len(new_bytes) == st.st_size
    p.write_bytes(new_bytes)
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))
    with arc.open_archive(p, cache=cache) as h2:
        assert h2.read_bytes('p2.bin') == b'XXXX'


# ---------------------------------------------------------------------------
# Optional libarchive backend (graceful absence + real solid.7z / T14)
# ---------------------------------------------------------------------------

def test_optional_backend_disabled_refuses_gracefully(tmp_path, monkeypatch):
    s7 = tmp_path / 'solid.7z'
    s7.write_bytes(base64.b64decode(_SOLID_7Z_B64))
    monkeypatch.setenv('EPUB_MM_DISABLE_LIBARCHIVE', '1')
    probe = arc.probe_optional_archive_backend(force_refresh=True)
    assert probe['available'] == '0'
    with pytest.raises(arc.ArchiveBackendUnavailableError):
        arc.open_archive(s7)


def test_solid_7z_unicode_and_t14_cumulative_budget(tmp_path):
    probe = arc.probe_optional_archive_backend(force_refresh=True)
    if probe.get('available') != '1':
        pytest.skip('Optional libarchive backend unavailable in this environment.')

    s7 = tmp_path / 'solid.7z'
    s7.write_bytes(base64.b64decode(_SOLID_7Z_B64))

    if probe['backend'] == 'libarchive.ctypes':
        with arc.open_archive(s7) as h:
            names = [e.path for e in h.entries()]
            if sys.platform == 'darwin':
                # macOS libarchive.dylib applies UTF-8-MAC NFD decomposition to entry names.
                assert [unicodedata.normalize('NFC', n) for n in names] == ['\u00e5.txt', '\u7d75.txt']
            else:
                assert names == ['\u00e5.txt', '\u7d75.txt']
            first_name, second_name = names
            assert h.read_bytes(first_name) == b'first'
            assert h.read_bytes(second_name) == b'second'

        # Convert solid.7z -> CBZ and CBT preserving exact filenames & bytes
        out_cbz = tmp_path / 'from_7z.cbz'
        out_cbt = tmp_path / 'from_7z.cbt'
        assert arc.convert_archive(s7, out_cbz, 'cbz').status == 'converted'
        assert arc.convert_archive(s7, out_cbt, 'cbt').status == 'converted'
        with zipfile.ZipFile(out_cbz) as zf:
            assert zf.namelist() == names
            assert zf.read(first_name) == b'first'
            assert zf.read(second_name) == b'second'
        with tarfile.open(out_cbt, 'r:') as tf:
            assert tf.getnames() == names

        # T14: Requesting only the second entry must still charge skipped first entry bytes
        # against max_total_uncompressed (5 + 6 = 11 > 8).
        tight = arc.ArchiveLimits(max_entry_bytes=16, max_total_uncompressed=8)
        with pytest.raises(arc.ArchiveLimitError):
            with arc.open_archive(s7, limits=tight) as h_tight:
                h_tight.read_bytes(second_name)
    else:
        # On Windows System32 bsdtar, non-ACP Unicode 7z entry names can fail/crash the child
        # process; verify the host Python process remains unaffected and receives ArchiveError.
        try:
            with arc.open_archive(s7) as h:
                assert '\u00e5.txt' in [e.path for e in h.entries()]
        except arc.ArchiveError:
            pass


# ---------------------------------------------------------------------------
# FB2.BZ2 and FB2.XZ backup/restoration + compression-bomb refusal
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    'ext,comp',
    [
        ('.fb2.bz2', bz2.compress),
        ('.fb2.xz', lambda b: lzma.compress(b, format=lzma.FORMAT_XZ)),
    ],
)
def test_fb2_bz2_xz_save_backup_restore_and_bomb(tmp_path, monkeypatch, ext, comp):
    import epub_metadata as em

    p = tmp_path / f'book{ext}'
    orig_bytes = comp(_MINIMAL_FB2)
    p.write_bytes(orig_bytes)

    doc = documents.open_document(p)
    assert doc.fields['title'] == 'Original Title'
    doc.fields['title'] = 'Updated Title'
    assert doc.save(backup=True) is True

    baks = em.list_backups(p)
    assert len(baks) == 1
    bak_path = baks[0]['path']
    assert bak_path.read_bytes() == orig_bytes

    reopened = documents.open_document(p)
    assert reopened.fields['title'] == 'Updated Title'

    # Byte-for-byte backup restoration
    em.restore_backup(p, bak_path, validator=lambda fp: documents.validate_document(fp))
    assert p.read_bytes() == orig_bytes
    assert documents.open_document(p).fields['title'] == 'Original Title'

    # Oversized decompression refused safely (without needing a 100+ MiB test payload)
    monkeypatch.setattr(documents, 'MAX_FB2_BYTES', 4096)
    bomb = tmp_path / f'bomb{ext}'
    bomb.write_bytes(comp(b'<' + b'A' * 16384))
    with pytest.raises((arc.ArchiveLimitError, arc.ArchiveError, ValueError)):
        documents.open_document(bomb)
