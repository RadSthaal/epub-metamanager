"""Create verified, allowlisted release archives with SHA-256 checksums inside release/."""
import argparse, hashlib, io, os, re, stat, sys, tarfile, zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import app_info

FORBIDDEN_NAMES = {
    'credentials.enc', 'credentials.json', 'settings.json', 'genres.json',
    'metadata_cache.db', 'portable.flag', '.env', '.epub-metamanager.lock',
}
_SECRET_PATTERNS = (
    ('JWT token', re.compile(rb'eyJ[A-Za-z0-9_-]{20,}\.eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{10,}')),
    ('Google API key', re.compile(rb'AIza[0-9A-Za-z_-]{30,}')),
)
FORBIDDEN_SUFFIXES = {'.epub', '.pdf', '.fb2', '.fbz', '.cbz', '.cbt', '.cb7', '.cbr', '.bak', '.tmp', '.log'}
FORBIDDEN_DIRS = {'.venv', '.dev_tmp', '.dev_cache', '.test_config', '.test_data', 'tests', '__pycache__', '.git'}
REQUIRED_ROOT_DOCS = ('LICENSE', 'PRIVACY.md', 'THIRD_PARTY_NOTICES.md')
REQUIRED_LICENSE_NOTICES = (
    'MIT-EPUB-MetaManager.txt',
    'BSD-2-Clause-FictionBook.txt',
    'MIT-Anansi-ComicInfo.txt',
    'MIT-truststore.txt',
    'MPL-2.0-certifi.txt',
)
_NOTICE_CONTENT_MARKERS = {
    'LICENSE': (b'MIT License', b'Permission is hereby granted'),
    'THIRD_PARTY_NOTICES.md': (b'FictionBook', b'ComicInfo', b'truststore', b'certifi'),
    'LICENSES/MIT-EPUB-MetaManager.txt': (b'MIT License',),
    'LICENSES/BSD-2-Clause-FictionBook.txt': (b'Redistribution and use', b'Dmitry Gribov'),
    'LICENSES/MIT-Anansi-ComicInfo.txt': (b'MIT License', b'Anansi'),
    'LICENSES/MIT-truststore.txt': (b'MIT License',),
    'LICENSES/MPL-2.0-certifi.txt': (b'Mozilla Public License',),
}

GETTING_STARTED = f"""{app_info.APP_NAME} {app_info.APP_VERSION}
{'=' * (len(app_info.APP_NAME) + len(app_info.APP_VERSION) + 1)}

Quick Start:
  Windows: Run "{app_info.APP_NAME}.exe"
  Linux:   Run "./{app_info.APP_NAME}" (or the AppImage if provided).
           Install the system C++ runtime (libstdc++.so.6) for the AVIF codec.
  macOS:   Move "{app_info.APP_NAME}.app" to Applications (right-click -> Open on first run if unsigned)

Portable Mode:
  Create an empty file named "portable.flag" beside the executable (or beside the .app bundle on macOS),
  or launch with "--portable". Settings, genres and any saved credentials use a local "data/" folder. The response cache stays in RAM.

Notes:
  - Supports EPUB 2/3, PDF, FB2/ZIP/FBZ/GZ/BZ2/XZ, CBZ, CBT, CB7 (read-only), and CBR (read-only).
  - Works completely offline; no account or API key is required.
  - Optional online providers (Hardcover, Open Library, Google Books) can be configured under Settings -> Providers.
  - Backups (.bak) are enabled by default before overwriting any file, and can be restored under Tools -> Restore Backup.
  - See LICENSE, PRIVACY.md, and THIRD_PARTY_NOTICES.md for license and privacy details.
"""


def check_release_entry(rel_path):
    """Ensure no developer credentials, EPUBs, PDFs, caches, or personal files ever enter a release archive."""
    parts = Path(rel_path).parts
    name = parts[-1].lower()
    if any(p in FORBIDDEN_DIRS for p in parts):
        raise ValueError(f'Forbidden directory in release archive: {rel_path}')
    if (
        name in FORBIDDEN_NAMES
        or Path(name).suffix.lower() in FORBIDDEN_SUFFIXES
        or name.endswith(('.fb2.zip', '.fb2.gz', '.fb2.bz2', '.fb2.xz'))
    ):
        raise ValueError(f'Forbidden file in release archive: {rel_path}')
    if '.bak' in name:
        raise ValueError(f'Forbidden backup file in release archive: {rel_path}')


def _update_combined_checksums(release_dir):
    lines = []
    for p in sorted(release_dir.iterdir()):
        if p.is_file() and p.suffix in ('.zip', '.gz', '.AppImage', '.dmg', '.json') and p.name != 'SHA256SUMS.txt':
            sha = hashlib.sha256(p.read_bytes()).hexdigest()
            lines.append(f'{sha}  {p.name}')
    (release_dir / 'SHA256SUMS.txt').write_text('\n'.join(lines) + ('\n' if lines else ''), 'utf-8')


def package_release(platform_tag, dist_dir=None, out_dir=None):
    dist_base = Path(dist_dir or (ROOT / 'dist')).resolve()
    release_dir = Path(out_dir or (ROOT / 'release')).resolve()
    release_dir.mkdir(parents=True, exist_ok=True)
    app_bundle = dist_base / (f'{app_info.APP_NAME}.app' if platform_tag.startswith('macOS') else app_info.APP_NAME)
    if not app_bundle.exists():
        raise FileNotFoundError(f'Built distribution not found: {app_bundle}')

    base_name = f'{app_info.APP_ARTIFACT_NAME}-{app_info.APP_VERSION}-{platform_tag}'
    extra_docs = [
        ('GETTING_STARTED.txt', GETTING_STARTED.encode('utf-8')),
        ('VERSION.txt', (app_info.APP_VERSION + '\n').encode('utf-8')),
    ]
    for doc_name in REQUIRED_ROOT_DOCS:
        dp = ROOT / doc_name
        if not dp.is_file() or dp.is_symlink():
            raise FileNotFoundError(f'Required release notice missing: {doc_name}')
        data = dp.read_bytes()
        if not data.strip():
            raise ValueError(f'Required release notice is empty: {doc_name}')
        extra_docs.append((doc_name, data))
    lic_dir = ROOT / 'LICENSES'
    if not lic_dir.is_dir():
        raise FileNotFoundError(f'Required LICENSES directory missing: {lic_dir}')
    for lic_name in REQUIRED_LICENSE_NOTICES:
        lp = lic_dir / lic_name
        if not lp.is_file() or lp.is_symlink():
            raise FileNotFoundError(f'Required license notice missing: LICENSES/{lic_name}')
        data = lp.read_bytes()
        if not data.strip():
            raise ValueError(f'Required license notice is empty: LICENSES/{lic_name}')
    for lp in sorted(lic_dir.iterdir()):
        if lp.is_file() and not lp.is_symlink():
            extra_docs.append((f'LICENSES/{lp.name}', lp.read_bytes()))
    sbom = ROOT / 'packaging' / 'sbom.cdx.json'
    if sbom.is_file():
        extra_docs.append(('sbom.cdx.json', sbom.read_bytes()))

    if platform_tag.startswith('Linux'):
        arch_path = release_dir / f'{base_name}.tar.gz'
        with tarfile.open(arch_path, 'w:gz') as tf:
            for p in sorted(app_bundle.rglob('*')):
                if p.is_symlink() or p.is_file():
                    rel = Path(base_name) / p.relative_to(dist_base)
                    check_release_entry(rel)
                    tf.add(p, arcname=rel.as_posix(), recursive=False)
            for fname, content in extra_docs:
                ti = tarfile.TarInfo(name=f'{base_name}/{fname}')
                ti.size = len(content)
                tf.addfile(ti, io.BytesIO(content))
    else:
        arch_path = release_dir / f'{base_name}.zip'
        preserve_posix = platform_tag.startswith('macOS')
        with zipfile.ZipFile(arch_path, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
            for p in sorted(app_bundle.rglob('*')):
                if p.is_symlink():
                    rel = Path(base_name) / p.relative_to(dist_base)
                    check_release_entry(rel)
                    zi = zipfile.ZipInfo(rel.as_posix())
                    zi.create_system = 3  # Unix
                    zi.external_attr = (stat.S_IFLNK | 0o777) << 16
                    zf.writestr(zi, os.readlink(p))
                elif p.is_file():
                    rel = Path(base_name) / p.relative_to(dist_base)
                    check_release_entry(rel)
                    if preserve_posix:
                        zi = zipfile.ZipInfo.from_file(p, arcname=rel.as_posix())
                        zi.create_system = 3
                        zi.external_attr = (p.stat().st_mode & 0xFFFF) << 16
                        zf.writestr(zi, p.read_bytes(), compress_type=zipfile.ZIP_DEFLATED)
                    else:
                        zf.write(p, arcname=rel.as_posix())
            for fname, content in extra_docs:
                zf.writestr(f'{base_name}/{fname}', content)

    verify_archive(arch_path)
    sha = hashlib.sha256(arch_path.read_bytes()).hexdigest()
    sha_file = arch_path.with_name(arch_path.name + '.sha256')
    sha_file.write_text(f'{sha}  {arch_path.name}\n', 'utf-8')
    _update_combined_checksums(release_dir)
    print(f'Release archive: {arch_path}')
    print(f'SHA-256: {sha}')
    return arch_path, sha


def _scan_bytes_for_secrets(entry_name, data):
    for label, pat in _SECRET_PATTERNS:
        if pat.search(data):
            raise ValueError(f'Potential secret ({label}) detected in release archive entry: {entry_name}')


def _verify_mandatory_notices(entry_bytes_map):
    """Fail closed if any mandatory root doc or LICENSES notice is missing, empty, or truncated."""
    by_suffix = {}
    for name, data in entry_bytes_map.items():
        norm = name.replace('\\', '/')
        # Strip top-level archive folder prefix (e.g. EPUB-MetaManager-1.0.0-beta.5-Linux-x64/...)
        rel = norm.split('/', 1)[1] if '/' in norm else norm
        by_suffix[rel] = data

    required_rels = list(REQUIRED_ROOT_DOCS) + [f'LICENSES/{n}' for n in REQUIRED_LICENSE_NOTICES]
    missing = [r for r in required_rels if r not in by_suffix]
    if missing:
        raise ValueError(f'Release archive missing mandatory license/notice file(s): {missing}')
    for rel in required_rels:
        data = by_suffix[rel]
        if not data or not data.strip():
            raise ValueError(f'Release archive mandatory notice is empty: {rel}')
        for marker in _NOTICE_CONTENT_MARKERS.get(rel, ()):
            if marker.lower() not in data.lower():
                raise ValueError(f'Release archive notice {rel} failed content verification (missing {marker!r})')


def verify_archive(arch_path):
    p = Path(arch_path)
    entry_bytes = {}
    if p.suffix == '.zip':
        with zipfile.ZipFile(p) as zf:
            names = zf.namelist()
            if not names:
                raise ValueError('Release archive is empty')
            for n in names:
                check_release_entry(n)
                if not n.endswith('/'):
                    data = zf.read(n)
                    _scan_bytes_for_secrets(n, data)
                    entry_bytes[n] = data
    else:
        with tarfile.open(p, 'r:gz') as tf:
            members = tf.getmembers()
            names = [m.name for m in members]
            if not names:
                raise ValueError('Release archive is empty')
            for m in members:
                check_release_entry(m.name)
                if m.isfile():
                    f = tf.extractfile(m)
                    if f is not None:
                        data = f.read()
                        _scan_bytes_for_secrets(m.name, data)
                        entry_bytes[m.name] = data
    _verify_mandatory_notices(entry_bytes)
    return names


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--platform', required=True, help='e.g. Windows-x64, Linux-x64, macOS-arm64, macOS-x64')
    args = ap.parse_args()
    package_release(args.platform)
