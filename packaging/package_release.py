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
FORBIDDEN_SUFFIXES = {'.epub', '.pdf', '.fb2', '.fbz', '.cbz', '.cbt', '.bak', '.tmp', '.log'}
FORBIDDEN_DIRS = {'.venv', '.dev_tmp', '.dev_cache', '.test_config', '.test_data', 'tests', '__pycache__', '.git'}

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
  - Supports EPUB 2/3, PDF, FB2, FB2.ZIP, FBZ, FB2.GZ, CBZ, and CBT metadata editing.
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
        or name.endswith(('.fb2.zip', '.fb2.gz'))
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
    for doc_name in ('LICENSE', 'PRIVACY.md', 'THIRD_PARTY_NOTICES.md'):
        dp = ROOT / doc_name
        if dp.is_file():
            extra_docs.append((doc_name, dp.read_bytes()))
    lic_dir = ROOT / 'LICENSES'
    if lic_dir.is_dir():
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


def verify_archive(arch_path):
    p = Path(arch_path)
    if p.suffix == '.zip':
        with zipfile.ZipFile(p) as zf:
            names = zf.namelist()
            if not names:
                raise ValueError('Release archive is empty')
            for n in names:
                check_release_entry(n)
                if not n.endswith('/'):
                    _scan_bytes_for_secrets(n, zf.read(n))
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
                        _scan_bytes_for_secrets(m.name, f.read())
    return names


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--platform', required=True, help='e.g. Windows-x64, Linux-x64, macOS-arm64, macOS-x64')
    args = ap.parse_args()
    package_release(args.platform)
