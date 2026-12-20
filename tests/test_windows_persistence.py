"""Windows and cross-platform regression tests for persistence.py and mutations.py."""
from __future__ import annotations

import base64
import gzip
import hashlib
import io
import os
import stat
import subprocess
import sys
import tarfile
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pypdf
import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import documents
import epub_metadata as em
import persistence as tx


def _png(color=(30, 120, 200)):
    buf = io.BytesIO()
    Image.new('RGB', (48, 64), color).save(buf, format='PNG')
    return buf.getvalue()


def _make_all_format_fixtures(root: Path):
    """Create minimal valid synthetic fixtures for all 8 supported formats."""
    cov = _png()
    out = {}

    # 1. EPUB 3
    ep = root / 'sample.epub'
    opf = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
        '<dc:identifier id="uid">urn:uuid:11111111-2222-3333-4444-555555555555</dc:identifier>'
        '<dc:title>Sample EPUB</dc:title><dc:creator>Ada Lovelace</dc:creator>'
        '<dc:language>en</dc:language><meta property="dcterms:modified">2026-01-01T00:00:00Z</meta>'
        '</metadata>'
        '<manifest><item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
        '<item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/>'
        '<item id="cov" href="cover.png" media-type="image/png" properties="cover-image"/></manifest>'
        '<spine><itemref idref="ch1"/></spine></package>'
    )
    nav = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
        '<head><title>TOC</title></head><body><nav epub:type="toc"><ol><li><a href="ch1.xhtml">1</a></li></ol></nav></body></html>'
    )
    ch1 = '<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml"><head><title>1</title></head><body><p>Hello</p></body></html>'
    cont = (
        '<?xml version="1.0" encoding="utf-8"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
        '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>'
    )
    with zipfile.ZipFile(ep, 'w') as zf:
        zf.writestr('mimetype', 'application/epub+zip', compress_type=zipfile.ZIP_STORED)
        zf.writestr('META-INF/container.xml', cont, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr('OEBPS/content.opf', opf, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr('OEBPS/nav.xhtml', nav, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr('OEBPS/ch1.xhtml', ch1, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr('OEBPS/cover.png', cov, compress_type=zipfile.ZIP_DEFLATED)
    out['epub'] = ep

    # 2. PDF
    pf = root / 'sample.pdf'
    w = pypdf.PdfWriter()
    w.add_blank_page(width=300, height=400)
    w.add_metadata({'/Title': 'Sample PDF', '/Author': 'Ada Lovelace'})
    with open(pf, 'wb') as f:
        w.write(f)
    out['pdf'] = pf

    # 3-6. FB2 / FB2.ZIP / FBZ / FB2.GZ
    b64 = base64.b64encode(cov).decode('ascii')
    fb2_xml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" xmlns:l="http://www.w3.org/1999/xlink">'
        '<description><title-info><genre>sf</genre>'
        '<author><first-name>Ada</first-name><last-name>Lovelace</last-name></author>'
        '<book-title>Sample FB2</book-title><coverpage><image l:href="#cover.png"/></coverpage>'
        '<lang>en</lang></title-info></description>'
        f'<body><section><p>Text</p></section></body><binary id="cover.png" content-type="image/png">{b64}</binary>'
        '</FictionBook>'
    ).encode('utf-8')
    fb2 = root / 'sample.fb2'
    fb2.write_bytes(fb2_xml)
    out['fb2'] = fb2

    fb2z = root / 'sample.fb2.zip'
    with zipfile.ZipFile(fb2z, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('sample.fb2', fb2_xml)
    out['fb2.zip'] = fb2z

    fbz = root / 'sample.fbz'
    with zipfile.ZipFile(fbz, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('sample.fb2', fb2_xml)
    out['fbz'] = fbz

    fb2gz = root / 'sample.fb2.gz'
    fb2gz.write_bytes(gzip.compress(fb2_xml))
    out['fb2.gz'] = fb2gz

    # 7-8. CBZ / CBT
    ci = b'<?xml version="1.0" encoding="utf-8"?><ComicInfo><Title>Sample Comic</Title><Writer>Ada Lovelace</Writer></ComicInfo>'
    cbz = root / 'sample.cbz'
    with zipfile.ZipFile(cbz, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('001.png', cov)
        zf.writestr('ComicInfo.xml', ci)
    out['cbz'] = cbz

    cbt = root / 'sample.cbt'
    with tarfile.open(cbt, 'w') as tf:
        for name, data in (('001.png', cov), ('ComicInfo.xml', ci)):
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
    out['cbt'] = cbt
    return out


def test_windows_lstat_vs_fstat_ctime_divergence_and_all_formats_roundtrip(tmp_path, monkeypatch):
    """P0 regression: on Windows (CPython 3.12+), lstat().st_ctime_ns (CreationTime) differs
    from fstat().st_ctime_ns (NTFS ChangeTime) on any modified/existing file. Snapshot.read()
    must succeed for unchanged files while still detecting every real external modification."""
    fixtures = _make_all_format_fixtures(tmp_path)

    # On native Windows, force genuine NTFS CreationTime != ChangeTime by modifying mtime/content after a short pause
    if os.name == 'nt':
        ep = fixtures['epub']
        orig_bytes = ep.read_bytes()
        time.sleep(0.05)
        # Rewriting content updates NTFS ChangeTime while preserving original CreationTime (birthtime)
        with ep.open('r+b') as f:
            f.seek(0)
            f.write(orig_bytes)
        ls = ep.lstat()
        with ep.open('rb') as f:
            fs = os.fstat(f.fileno())
        if hasattr(ls, 'st_birthtime_ns') and hasattr(fs, 'st_birthtime_ns'):
            assert ls.st_birthtime_ns == fs.st_birthtime_ns
            # Confirm we reproduced the exact observed Windows ctime divergence!
            assert ls.st_ctime_ns != fs.st_ctime_ns

    # Also test synthetic divergence explicitly on all platforms when os.name == 'nt'
    if os.name == 'nt':
        st_l = SimpleNamespace(st_dev=1, st_ino=2, st_size=100, st_mtime_ns=500, st_ctime_ns=100, st_birthtime_ns=100)
        st_f = SimpleNamespace(st_dev=1, st_ino=2, st_size=100, st_mtime_ns=500, st_ctime_ns=999, st_birthtime_ns=100)
        assert tx._identity(st_l) == tx._identity(st_f)

    # Open, edit, save with backup, reopen, and restore byte-identically across ALL 8 formats!
    for fmt, fp in fixtures.items():
        orig_sha = hashlib.sha256(fp.read_bytes()).hexdigest()
        bk = documents.open_document(fp)
        bk.fields['title'] = f'Updated {fmt}'
        assert bk.save(backup=True) is True
        reopened = documents.open_document(fp)
        assert reopened.fields['title'] == f'Updated {fmt}'
        baks = em.list_backups(fp)
        assert len(baks) == 1
        em.restore_backup(fp, baks[0]['path'], validator=documents.validate_document, expected=reopened.snapshot)
        assert hashlib.sha256(fp.read_bytes()).hexdigest() == orig_sha


def test_external_modifications_equal_size_mtime_and_replacement_detected(tmp_path):
    """Verify unchanged passes, external edit fails, equal-size/equal-mtime fails, and replacement fails."""
    p = tmp_path / 'doc.bin'
    p.write_bytes(b'AAAA1111')
    snap = tx.Snapshot.read(p)
    snap.verify()  # unchanged succeeds

    # 1. Equal-size AND equal-mtime content change MUST still raise ExternalChange via SHA-256!
    st0 = p.stat()
    p.write_bytes(b'BBBB1111')
    os.utime(p, ns=(st0.st_atime_ns, st0.st_mtime_ns))
    with pytest.raises(tx.ExternalChange):
        snap.verify()

    # 2. Fresh snapshot after change verifies cleanly
    snap2 = tx.Snapshot.read(p)
    snap2.verify()

    # 3. Atomic file replacement with identical bytes changes inode -> detected
    other = tmp_path / 'replacement.bin'
    other.write_bytes(b'BBBB1111')
    os.replace(other, p)
    with pytest.raises(tx.ExternalChange):
        snap2.verify()


def test_readonly_failed_commit_cleans_up_temp_files_and_preserves_original(tmp_path):
    """On Windows, shutil.copymode copies read-only bits onto the candidate; failed commit must not leak .tmp."""
    p = tmp_path / 'ro.txt'
    p.write_bytes(b'original content')
    snap = tx.Snapshot.read(p)
    os.chmod(p, stat.S_IREAD)
    try:
        plan = tx.Approval(snap, 'save', (('title', 'new'),))

        def _write(tmp):
            tmp.write_bytes(b'updated content')

        def _validate(tmp):
            assert tmp.read_bytes() == b'updated content'

        if os.name == 'nt':
            with pytest.raises(PermissionError):
                tx.commit(plan, _write, _validate, backup=False)
            assert p.read_bytes() == b'original content'
            leftovers = [x.name for x in tmp_path.iterdir() if x.name.startswith('.candidate-')]
            assert leftovers == [], f'Orphaned read-only candidate temp files: {leftovers}'
    finally:
        os.chmod(p, stat.S_IWRITE | stat.S_IREAD)


def test_cross_process_directory_lock_contention_and_release(tmp_path):
    """Verify two separate Python processes serialize on directory_lock and release on exit."""
    ready = tmp_path / 'ready.flag'
    release = tmp_path / 'release.flag'
    holder_script = (
        f'import sys, time; from pathlib import Path; sys.path.insert(0, {str(ROOT)!r}); '
        f'import persistence as tx\n'
        f'with tx.directory_lock(Path({str(tmp_path)!r})):\n'
        f'    Path({str(ready)!r}).write_text("1")\n'
        f'    for _ in range(200):\n'
        f'        if Path({str(release)!r}).exists(): break\n'
        f'        time.sleep(0.05)\n'
    )
    proc = subprocess.Popen([sys.executable, '-c', holder_script], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        deadline = time.time() + 10
        while not ready.exists() and time.time() < deadline:
            time.sleep(0.05)
        assert ready.exists(), f'Child failed to acquire lock: {proc.stderr.read()}'

        # Second process MUST fail non-blockingly while child holds lock
        with pytest.raises(BlockingIOError):
            with tx.directory_lock(tmp_path):
                pass

        release.write_text('go')
        proc.wait(timeout=10)
        assert proc.returncode == 0

        # Lock MUST be immediately acquirable after child exits
        with tx.directory_lock(tmp_path):
            pass
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def test_smoke_test_missing_input_and_packaging_guards(tmp_path, monkeypatch):
    """Verify --gui-smoke-test fails fast on missing files, release packager rejects lockfiles, and ABI check rejects bundled libstdc++."""
    import importlib.util
    import gui
    from tools import check_linux_abi

    spec = importlib.util.spec_from_file_location('package_release_mod', ROOT / 'packaging' / 'package_release.py')
    package_release = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(package_release)

    with pytest.raises(FileNotFoundError):
        gui.run_gui_smoke_test([tmp_path / 'does_not_exist.epub'])

    with pytest.raises(ValueError, match='Forbidden file'):
        package_release.check_release_entry('pkg/.epub-metamanager.lock')

    fake_tree = tmp_path / 'linux_pkg'
    fake_tree.mkdir()
    (fake_tree / 'app').write_bytes(b'\x7fELFdummy')
    (fake_tree / 'libstdc++.so.6').write_bytes(b'\x7fELFdummy')

    class _CP:
        stdout = 'GLIBC_2.34'

    monkeypatch.setattr(check_linux_abi.subprocess, 'run', lambda *a, **kw: _CP())
    with pytest.raises(ValueError, match='libstdc\\+\\+\\.so\\.6'):
        check_linux_abi.check(fake_tree)
