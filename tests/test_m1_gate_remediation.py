"""Comprehensive regression tests for batch protection, publication commit boundaries,
revision-pinned caching, caller resource limits, blocked subprocess termination,
backend stream consistency, and conversion audit ledger verification.

All fixtures are purely self-contained and synthetic.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import struct
import subprocess
import sys
import tarfile
import threading
import time
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest

import archive_service as arc
import archive_service.backends as backends
import archive_service.converter as converter
import persistence as tx
from tools import comic_corpus_audit as ca

# Minimal synthetic solid 7z archive containing 'å.txt' -> b'first' and '絵.txt' -> b'second'.
_SOLID_7Z_B64 = (
    'N3q8ryccAAQ52WFYDwAAAAAAAAA6AAAAAAAAALeCxNcBAApmaXJzdHNlY29uZAABBAYAAQkP'
    'AAcLAQABISEBAAwLAAgNAgkFAAAFAhEZAOUALgB0AHgAdAAAAHV9LgB0AHgAdAAAAAAA'
)


def _make_cbz(path: Path, files: list[tuple[str, bytes]], *, dirs: tuple[str, ...] = ()) -> Path:
    with zipfile.ZipFile(path, 'w') as zf:
        for d in dirs:
            dn = d if d.endswith('/') else d + '/'
            zi = zipfile.ZipInfo(dn, (2024, 1, 1, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_STORED
            zi.external_attr = (0o40755 << 16) | 0x10
            zf.writestr(zi, b'')
        for name, data in files:
            zi = zipfile.ZipInfo(name, (2024, 1, 1, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_STORED
            zf.writestr(zi, data, compress_type=zipfile.ZIP_STORED)
    return path


def _make_cbt(path: Path, files: list[tuple[str, bytes]], *, dirs: tuple[str, ...] = ()) -> Path:
    with tarfile.open(path, 'w:') as tf:
        for d in dirs:
            dn = d if d.endswith('/') else d + '/'
            ti = tarfile.TarInfo(name=dn)
            ti.type = tarfile.DIRTYPE
            ti.mode = 0o755
            ti.size = 0
            tf.addfile(ti)
        for name, data in files:
            ti = tarfile.TarInfo(name=name)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
    return path


def _make_fake_libarchive_handle(tmp_path: Path, entries: list[tuple[str, bytes]]) -> tuple[Path, backends.LibArchiveHandle]:
    """Create a synthetic CBT-backed handle exercising LibArchiveHandle's worker & bsdtar pipelines."""
    p = _make_cbt(tmp_path / 'sample.cbt', entries)
    snap = tx.Snapshot.read(p)
    caps = arc.ArchiveCapabilities(
        container_kind='7z',
        backend_name='libarchive.bsdtar',
        backend_version='synthetic',
        random_access=False,
        selective_read=True,
        writable=False,
        convertible_targets=('cbz', 'cbt'),
        is_solid=True,
    )
    h = object.__new__(backends.LibArchiveHandle)
    arc.ArchiveHandle.__init__(h, p, snap, '7z', caps, arc.DEFAULT_LIMITS, None)
    h._backend = 'libarchive.bsdtar'
    h._exe = 'synthetic'
    h._is_solid = True
    idx_entries = tuple(
        arc.ArchiveEntry(
            raw_name=n,
            path=n,
            is_dir=False,
            size=len(b),
            packed_size=-1,
            entry_type='file',
            mtime=None,
            index=i,
        )
        for i, (n, b) in enumerate(entries)
    )
    h._entries = idx_entries
    h._by_path = {e.path: e for e in idx_entries}
    return p, h


def _frame(tag: bytes, meta: dict, payload: bytes = b'') -> bytes:
    mb = json.dumps(meta, ensure_ascii=False).encode('utf-8')
    return tag + struct.pack('<IQ', len(mb), len(payload)) + mb + payload


# ---------------------------------------------------------------------------
# Batch source protection, aliasing, and approval scope
# ---------------------------------------------------------------------------

def test_batch_rejects_overlapping_sources_different_extensions_and_aliases(tmp_path):
    p_cbz = _make_cbz(tmp_path / 't.cbz', [('01.jpg', b'from-cbz')])
    p_cbt = _make_cbt(tmp_path / 't.cbt', [('unique.txt', b'original-cbt')])
    orig_cbt = p_cbt.read_bytes()
    out_other = tmp_path / 't_converted.cbt'

    plan = arc.plan_archive_batch([(p_cbz, p_cbt), (p_cbt, out_other)], 'cbt', overwrite=True)
    assert not plan.ok and plan.conflicts

    rows = arc.convert_archive_batch([(p_cbz, p_cbt), (p_cbt, out_other)], 'cbt', overwrite=True, backup=False)
    assert all(r.status == 'refused' for r in rows)
    assert p_cbt.read_bytes() == orig_cbt
    assert not out_other.exists()

    # Duplicate destination collision refused before any writes
    a = _make_cbz(tmp_path / 'a.cbz', [('1.jpg', b'a')])
    b = _make_cbz(tmp_path / 'b.cbz', [('2.jpg', b'b')])
    dup_dst = tmp_path / 'same.cbt'
    rows_dup = arc.convert_archive_batch([(a, dup_dst), (b, dup_dst)], 'cbt', overwrite=True)
    assert all(r.status == 'refused' for r in rows_dup)
    assert not dup_dst.exists()

    # Hard-link alias between destination and another source refused
    hl = tmp_path / 'hardlink.cbt'
    try:
        os.link(a, hl)
    except OSError:
        pass
    else:
        rows_hl = arc.convert_archive_batch([(b, hl), (a, tmp_path / 'a_out.cbt')], 'cbt', overwrite=True)
        assert all(r.status == 'refused' for r in rows_hl)
        assert not (tmp_path / 'a_out.cbt').exists()

    # Case-insensitive collision between destinations refused
    rows_case = arc.convert_archive_batch(
        [(a, tmp_path / 'Out.cbt'), (b, tmp_path / 'out.cbt')], 'cbt', overwrite=True
    )
    assert all(r.status == 'refused' for r in rows_case)
    assert not (tmp_path / 'Out.cbt').exists()


def test_batch_rejects_mismatched_approval_snapshot_and_preserves_intervening_dest(tmp_path):
    src = _make_cbz(tmp_path / 'src.cbz', [('01.jpg', b'page')])
    real = tmp_path / 'real.cbt'
    real.write_bytes(b'real-data')
    other = tmp_path / 'other.cbt'
    other.write_bytes(b'other-data')

    with pytest.raises(arc.ArchiveError, match='mismatch'):
        arc.convert_archive(src, real, 'cbt', overwrite=True, approved_dest_snapshot=tx.Snapshot.read(other))
    assert real.read_bytes() == b'real-data'

    # Global overwrite=True does not refresh stale or absent approval mid-batch
    d1 = tmp_path / 'd1.cbt'
    d2 = tmp_path / 'd2.cbt'
    d2.write_bytes(b'approved-v1')

    def _during(i, *_):
        if i == 2:
            d2.write_bytes(b'intervening-v2')

    rows = arc.convert_archive_batch([(src, d1), (src, d2)], 'cbt', overwrite=True, progress=_during)
    assert rows[0].status == 'converted' and rows[0].committed is True
    assert rows[1].status != 'converted' and rows[1].committed is False
    assert d2.read_bytes() == b'intervening-v2'


# ---------------------------------------------------------------------------
# Post-backup rechecks & committed-write reporting
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('fault', ['dest', 'source', 'cancel'])
def test_post_backup_recheck_blocks_publication(tmp_path, fault):
    src = _make_cbz(tmp_path / 'src.cbz', [('01.jpg', b'page')])
    dst = tmp_path / 'old.cbt'
    dst.write_bytes(b'original')
    orig_backup = tx.publish_backup
    triggered = False

    def _inject(*args):
        nonlocal triggered
        res = orig_backup(*args)
        if fault == 'dest':
            dst.write_bytes(b'intervening')
        elif fault == 'source':
            src.write_bytes(b'changed-source')
        triggered = True
        return res

    with patch.object(tx, 'publish_backup', _inject):
        with pytest.raises((arc.ArchiveCancelledError, tx.ExternalChange)):
            arc.convert_archive(src, dst, 'cbt', overwrite=True, cancel=lambda: triggered and fault == 'cancel')
    assert triggered
    assert dst.read_bytes() == (b'intervening' if fault == 'dest' else b'original')


def test_committed_sync_failure_reports_committed_warning_with_destination(tmp_path):
    src = _make_cbz(tmp_path / 'src.cbz', [('01.jpg', b'page')])
    dst_new = tmp_path / 'new.cbt'
    with patch.object(tx, '_sync_dir', side_effect=OSError('simulated dir sync failure')):
        res = arc.convert_archive_batch([(src, dst_new)], 'cbt')[0]
    assert res.status == 'converted'
    assert res.committed is True
    assert res.destination == dst_new
    assert dst_new.is_file()
    assert 'sync' in res.warning.lower() and 'sync' in res.message.lower()

    dst_ovw = tmp_path / 'ovw.cbt'
    dst_ovw.write_bytes(b'old')
    with patch.object(tx, '_sync_dir', side_effect=OSError('simulated ovw sync failure')):
        res2 = arc.convert_archive(src, dst_ovw, 'cbt', overwrite=True, backup=False)
    assert res2.committed is True and res2.destination == dst_ovw
    assert 'sync' in res2.warning.lower()


# ---------------------------------------------------------------------------
# Revision pinning & cache integrity (ZIP, TAR, LibArchive)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('fmt', ['cbz', 'cbt'])
def test_stale_handle_refuses_warm_and_cold_reads_and_never_poisons_cache(tmp_path, fmt):
    p = tmp_path / f'v.{fmt}'
    maker = _make_cbz if fmt == 'cbz' else _make_cbt
    cache = arc.RevisionBoundedCache()

    maker(p, [('p', b'A'), ('q', b'A')])
    with arc.open_archive(p, cache=cache) as h:
        assert h.read_bytes('p') == b'A'
        # Same-size in-place rewrite to B
        maker(p, [('p', b'B'), ('q', b'B')])
        with pytest.raises(tx.ExternalChange):
            h.read_bytes('p')  # warm cache must NOT serve stale A
        with pytest.raises(tx.ExternalChange):
            h.read_bytes('q')  # cold miss must NOT return B

    # Restore original A; fresh handle must read A cleanly
    maker(p, [('p', b'A'), ('q', b'A')])
    with arc.open_archive(p, cache=cache) as fresh:
        assert fresh.read_bytes('p') == b'A'
        assert fresh.read_bytes('q') == b'A'


def test_concurrent_readers_on_stable_archive_share_cache_safely(tmp_path):
    p = _make_cbz(tmp_path / 'shared.cbz', [('p1', b'1111'), ('p2', b'2222')])
    cache = arc.RevisionBoundedCache()
    errors: list[Exception] = []

    def _reader():
        try:
            with arc.open_archive(p, cache=cache) as h:
                for _ in range(10):
                    assert h.read_bytes('p1') == b'1111'
                    assert h.read_bytes('p2') == b'2222'
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=_reader) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors


# ---------------------------------------------------------------------------
# Caller resource limits & cache opt-out
# ---------------------------------------------------------------------------

def test_cache_opt_out_tighter_budget_and_warm_preload_limits(tmp_path):
    src = _make_cbz(tmp_path / 'src.cbz', [('a.txt', b'123456'), ('b.txt', b'abcdef')])
    arc.DEFAULT_CACHE.clear()

    # Cache opt-out
    with arc.open_archive(src, limits=arc.ArchiveLimits(max_cache_entries=0, max_cache_bytes=0)) as h:
        assert h.read_bytes('a.txt') == b'123456'
        assert arc.DEFAULT_CACHE.total_bytes == 0

    # Tighter caller limit does not populate global DEFAULT_CACHE
    with arc.open_archive(src, limits=arc.ArchiveLimits(max_cache_entries=1, max_cache_bytes=4)) as h2:
        assert h2.read_bytes('a.txt') == b'123456'
        assert arc.DEFAULT_CACHE.total_bytes == 0

    # Warm preload enforces tighter max_entry_bytes and cancellation
    cache = arc.RevisionBoundedCache()
    with arc.open_archive(src, cache=cache) as h3:
        assert h3.read_bytes('a.txt') == b'123456'
        with pytest.raises(arc.ArchiveLimitError):
            h3.preload_entries(['a.txt'], max_entry_bytes=2)
        with pytest.raises(arc.ArchiveCancelledError):
            h3.preload_entries(['a.txt'], cancel=lambda: True)


@pytest.mark.parametrize('tgt', ['cbz', 'cbt'])
def test_max_temp_bytes_enforced_with_cleanup(tmp_path, tgt):
    src = _make_cbz(tmp_path / 'src.cbz', [('01.jpg', b'X' * 2048)])
    dst = tmp_path / f'out.{tgt}'
    with pytest.raises(arc.ArchiveLimitError):
        arc.convert_archive(src, dst, tgt, limits=arc.ArchiveLimits(max_temp_bytes=512))
    assert not dst.exists()
    leftovers = [p.name for p in tmp_path.iterdir() if '.convert' in p.name or '.tmp' in p.name]
    assert not leftovers


# ---------------------------------------------------------------------------
# Blocked subprocess cancellation/deadline & bounded stderr
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('backend_kind', ['libarchive.bsdtar', 'libarchive.ctypes'])
@pytest.mark.parametrize('mode', ['deadline', 'cancel', 'stderr_flood'])
def test_blocked_or_noisy_worker_terminated_and_reaped(tmp_path, backend_kind, mode):
    _p, h = _make_fake_libarchive_handle(tmp_path, [('a.txt', b'first')])
    h._backend = backend_kind
    h.limits = arc.ArchiveLimits(max_subprocess_timeout_s=0.15 if mode == 'deadline' else 5.0)
    real_popen = subprocess.Popen
    children: list[subprocess.Popen] = []

    if mode == 'stderr_flood':
        script = 'import sys; sys.stderr.buffer.write(b"E" * 200000); sys.stderr.buffer.flush(); sys.exit(3)'
    else:
        script = 'import time; time.sleep(2.0)'

    def _spawn(cmd, **kw):
        c = real_popen([sys.executable, '-c', script], **kw)
        children.append(c)
        return c

    t0 = time.monotonic()
    with patch.object(backends.subprocess, 'Popen', side_effect=_spawn):
        if mode == 'cancel':
            with pytest.raises(arc.ArchiveCancelledError):
                list(h.iter_entries_bytes(cancel=lambda: time.monotonic() - t0 > 0.12))
        elif mode == 'deadline':
            with pytest.raises(arc.ArchiveLimitError):
                list(h.iter_entries_bytes())
        else:
            with pytest.raises(arc.ArchiveError, match='truncated'):
                list(h.iter_entries_bytes())
    elapsed = time.monotonic() - t0
    assert len(children) == 1 and children[0].poll() is not None
    assert children[0].stdout.closed and children[0].stderr.closed
    if mode in ('deadline', 'cancel'):
        assert elapsed < 1.2


# ---------------------------------------------------------------------------
# Backend payload consistency (both bsdtar and ctypes worker paths)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('variant', ['short', 'excess', 'unexpected', 'reordered', 'missing', 'duplicate', 'nonzero_exit'])
def test_bsdtar_stream_consistency_rejections(tmp_path, variant):
    src_entries = [('a.txt', b'first'), ('b.txt', b'second')]
    src_path, h = _make_fake_libarchive_handle(tmp_path, src_entries)
    stream_tar = tmp_path / 'fake.tar'
    if variant == 'short':
        _make_cbt(stream_tar, [('a.txt', b'fir'), ('b.txt', b'second')])
    elif variant == 'excess':
        _make_cbt(stream_tar, [('a.txt', b'firstXX'), ('b.txt', b'second')])
    elif variant == 'unexpected':
        _make_cbt(stream_tar, [('a.txt', b'first'), ('other.txt', b'second')])
    elif variant == 'reordered':
        _make_cbt(stream_tar, [('b.txt', b'second'), ('a.txt', b'first')])
    elif variant == 'missing':
        _make_cbt(stream_tar, [('a.txt', b'first')])
    elif variant == 'duplicate':
        _make_cbt(stream_tar, [('a.txt', b'first'), ('a.txt', b'first')])
    else:
        _make_cbt(stream_tar, src_entries)

    rc = 7 if variant == 'nonzero_exit' else 0
    real_popen = subprocess.Popen
    children: list[subprocess.Popen] = []

    def _spawn(cmd, **kw):
        code = 'import sys; sys.stdout.buffer.write(open(sys.argv[1],"rb").read()); sys.exit(int(sys.argv[2]))'
        c = real_popen([sys.executable, '-c', code, str(stream_tar), str(rc)], **kw)
        children.append(c)
        return c

    dst = tmp_path / 'out.cbz'
    with patch.object(converter, 'open_archive', return_value=h), patch.object(backends.subprocess, 'Popen', side_effect=_spawn):
        with pytest.raises(arc.ArchiveError):
            arc.convert_archive(src_path, dst, 'cbz')
    assert not dst.exists()
    assert len(children) == 1 and children[0].poll() is not None


@pytest.mark.parametrize('variant', ['short', 'reordered', 'missing', 'unexpected', 'duplicate', 'wrong_type', 'nonzero_exit'])
def test_ctypes_worker_stream_consistency_rejections(tmp_path, variant):
    src_entries = [('a.txt', b'first'), ('b.txt', b'second')]
    src_path, h = _make_fake_libarchive_handle(tmp_path, src_entries)
    h._backend = 'libarchive.ctypes'

    buf = bytearray()
    if variant == 'short':
        buf += _frame(b'FILE', {'name': 'a.txt', 'type': 'file'}, b'fir')
        buf += _frame(b'FILE', {'name': 'b.txt', 'type': 'file'}, b'second')
    elif variant == 'reordered':
        buf += _frame(b'FILE', {'name': 'b.txt', 'type': 'file'}, b'second')
        buf += _frame(b'FILE', {'name': 'a.txt', 'type': 'file'}, b'first')
    elif variant == 'missing':
        buf += _frame(b'FILE', {'name': 'a.txt', 'type': 'file'}, b'first')
    elif variant == 'unexpected':
        buf += _frame(b'FILE', {'name': 'a.txt', 'type': 'file'}, b'first')
        buf += _frame(b'FILE', {'name': 'extra.txt', 'type': 'file'}, b'second')
    elif variant == 'duplicate':
        buf += _frame(b'FILE', {'name': 'a.txt', 'type': 'file'}, b'first')
        buf += _frame(b'FILE', {'name': 'a.txt', 'type': 'file'}, b'first')
    elif variant == 'wrong_type':
        buf += _frame(b'DIR ', {'name': 'a.txt', 'type': 'dir'})
    else:
        buf += _frame(b'FILE', {'name': 'a.txt', 'type': 'file'}, b'first')
        buf += _frame(b'FILE', {'name': 'b.txt', 'type': 'file'}, b'second')
    buf += _frame(b'END ', {'ok': True})

    raw_file = tmp_path / 'worker.bin'
    raw_file.write_bytes(buf)
    rc = 5 if variant == 'nonzero_exit' else 0
    real_popen = subprocess.Popen

    def _spawn(cmd, **kw):
        code = 'import sys; sys.stdout.buffer.write(open(sys.argv[1],"rb").read()); sys.exit(int(sys.argv[2]))'
        return real_popen([sys.executable, '-c', code, str(raw_file), str(rc)], **kw)

    dst = tmp_path / 'out.cbz'
    with patch.object(converter, 'open_archive', return_value=h), patch.object(backends.subprocess, 'Popen', side_effect=_spawn):
        with pytest.raises(arc.ArchiveError):
            arc.convert_archive(src_path, dst, 'cbz')
    assert not dst.exists()


# ---------------------------------------------------------------------------
# Conversion audit ledger & checkpoint safety
# ---------------------------------------------------------------------------

def test_audit_runner_rejects_reordered_missing_dir_and_stale_checkpoint(tmp_path):
    cbz_dir = tmp_path / 'CBZ'
    cbz_dir.mkdir()
    src = _make_cbz(cbz_dir / 'book.cbz', [('01.jpg', b'one'), ('02.jpg', b'two')], dirs=('empty/',))

    # Reordered CBT output must fail verification
    orig_conv = arc.convert_archive
    def _reorder(s, d, *a, **kw):
        r = orig_conv(s, d, *a, **kw)
        _make_cbt(d, [('02.jpg', b'two'), ('01.jpg', b'one')], dirs=('empty/',))
        return r
    with patch.object(ca.arc, 'convert_archive', _reorder):
        row = ca.audit_one(src, 'CBZ', tmp_path)
    assert row['convert_status'] == 'converted'
    assert row['convert_verified'] is False

    # Dropped directory must fail verification
    def _drop_dir(s, d, *a, **kw):
        r = orig_conv(s, d, *a, **kw)
        _make_cbt(d, [('01.jpg', b'one'), ('02.jpg', b'two')], dirs=())
        return r
    with patch.object(ca.arc, 'convert_archive', _drop_dir):
        row2 = ca.audit_one(src, 'CBZ', tmp_path)
    assert row2['convert_verified'] is False

    # Normal run exits 0; corrupted input on --resume is re-audited and exits 1
    out_dir = tmp_path / 'out'
    r_ok = subprocess.run(
        [sys.executable, ca.__file__, '--formats', 'CBZ', '--corpus-dir', str(tmp_path), '--output-dir', str(out_dir)],
        capture_output=True, text=True, timeout=30,
    )
    assert r_ok.returncode == 0, r_ok.stderr
    src.write_bytes(b'corrupted-input')
    r_res = subprocess.run(
        [sys.executable, ca.__file__, '--formats', 'CBZ', '--corpus-dir', str(tmp_path), '--output-dir', str(out_dir), '--resume'],
        capture_output=True, text=True, timeout=30,
    )
    assert r_res.returncode == 1
    last = json.loads((out_dir / 'results.jsonl').read_text('utf-8').splitlines()[-1])
    assert last['convert_verified'] is False
    assert last['sha256_before'] == hashlib.sha256(b'corrupted-input').hexdigest()


def test_bsdtar_index_preserves_true_archive_order_over_sorted_mtree(tmp_path):
    """bsdtar --format=mtree sorts lexicographically and may synthesize dirs; -tf restores true order."""
    src = _make_cbt(tmp_path / 'ord.cbt', [('a.jpg', b'1'), ('B.jpg', b'2')])
    snap = tx.Snapshot.read(src)
    caps = arc.ArchiveCapabilities(
        container_kind='rar5',
        backend_name='libarchive.bsdtar',
        backend_version='synthetic',
        random_access=False,
        selective_read=True,
        writable=False,
        convertible_targets=('cbz', 'cbt'),
        is_solid=False,
    )
    h = object.__new__(backends.LibArchiveHandle)
    arc.ArchiveHandle.__init__(h, src, snap, 'rar5', caps, arc.DEFAULT_LIMITS, None)
    h._backend = 'libarchive.bsdtar'
    h._exe = 'synthetic'
    h._is_solid = False

    mtree_out = (
        b'#mtree\n'
        b'./B.jpg type=file size=1\n'
        b'./a.jpg type=file size=1\n'
        b'./phantom_dir type=dir\n'
    )
    tf_out = b'a.jpg\nB.jpg\n'

    def _fake_run(cmd, **kw):
        if '--format=mtree' in cmd:
            return subprocess.CompletedProcess(cmd, 0, mtree_out, b'')
        if '-tf' in cmd:
            return subprocess.CompletedProcess(cmd, 0, tf_out, b'')
        raise AssertionError(f'Unexpected cmd: {cmd}')

    with patch.object(backends.subprocess, 'run', side_effect=_fake_run):
        h._index()
    assert [e.path for e in h.entries()] == ['a.jpg', 'B.jpg']
    assert [e.index for e in h.entries()] == [0, 1]


# ---------------------------------------------------------------------------
# Destination namespace binding & verified candidate publication invariants
# ---------------------------------------------------------------------------

def test_redirected_dangling_symlink_refused_after_plan(tmp_path):
    src = _make_cbz(tmp_path / 'source.cbz', [('page.jpg', b'original')])
    dst = tmp_path / 'dest.cbz'
    other = tmp_path / 'unapproved.cbz'
    src_bytes = src.read_bytes()

    items = [(src, dst)]
    plan = arc.plan_archive_batch(items, 'cbz')

    def _inject_symlink(*_args):
        try:
            dst.symlink_to(other)
        except OSError as exc:
            pytest.skip(f'Symlink creation unavailable on this platform: {exc}')

    results = arc.convert_archive_batch(items, 'cbz', plan=plan, progress=_inject_symlink)
    assert len(results) == 1
    assert results[0].status == 'refused'
    assert results[0].committed is False
    assert src.read_bytes() == src_bytes
    assert dst.is_symlink()
    assert not other.exists()


def test_live_symlink_destination_refused_even_with_overwrite(tmp_path):
    src = _make_cbz(tmp_path / 'source.cbz', [('page.jpg', b'original')])
    real = tmp_path / 'real_target.cbz'
    _make_cbz(real, [('page.jpg', b'keep-me')])
    real_before = real.read_bytes()
    link = tmp_path / 'dest.cbz'
    try:
        link.symlink_to(real)
    except OSError as exc:
        pytest.skip(f'Symlink creation unavailable on this platform: {exc}')

    with pytest.raises(arc.ArchiveSecurityError):
        arc.convert_archive(src, link, 'cbz', overwrite=True)
    assert real.read_bytes() == real_before
    assert link.is_symlink()


def test_parent_directory_substitution_refused(tmp_path):
    src = _make_cbz(tmp_path / 'source.cbz', [('page.jpg', b'original')])
    out_dir = tmp_path / 'out'
    out_dir.mkdir()
    dst = out_dir / 'dest.cbz'

    with pytest.raises(tx.ExternalChange, match='parent directory'):
        arc.convert_archive(src, dst, 'cbz', approved_dest_parent_id=(0, 0))
    assert not dst.exists()


def test_changed_temp_during_backup_refused_before_replace(tmp_path):
    src = _make_cbz(tmp_path / 'source.cbz', [('page.jpg', b'original')])
    dst = tmp_path / 'dest.cbz'
    _make_cbz(dst, [('page.jpg', b'previous')])
    src_before = src.read_bytes()
    dst_before = dst.read_bytes()
    orig_backup = tx.publish_backup

    def _tamper(*args, **kw):
        res = orig_backup(*args, **kw)
        cands = [p for p in tmp_path.iterdir() if 'convert' in p.name and p.is_file()]
        assert len(cands) == 1
        _make_cbz(cands[0], [('page.jpg', b'changed!')])
        return res

    with patch.object(tx, 'publish_backup', _tamper):
        with pytest.raises(tx.ExternalChange):
            arc.convert_archive(src, dst, 'cbz', overwrite=True)

    assert src.read_bytes() == src_before
    assert dst.read_bytes() == dst_before
    assert not [p for p in tmp_path.iterdir() if 'convert' in p.name]


def test_changed_temp_before_no_replace_refused(tmp_path):
    src = _make_cbz(tmp_path / 'source.cbz', [('page.jpg', b'original')])
    dst = tmp_path / 'new.cbz'
    src_before = src.read_bytes()
    orig_verify = converter._verify_output_independent

    def _verify_then_tamper(tmp_p, *args, **kw):
        orig_verify(tmp_p, *args, **kw)
        _make_cbz(tmp_p, [('page.jpg', b'changed!')])

    with patch.object(converter, '_verify_output_independent', _verify_then_tamper):
        with pytest.raises(tx.ExternalChange):
            arc.convert_archive(src, dst, 'cbz', overwrite=False)

    assert src.read_bytes() == src_before
    assert not dst.exists()
    assert not [p for p in tmp_path.iterdir() if 'convert' in p.name]


