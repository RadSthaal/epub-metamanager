"""Build a clean, allowlisted independent code-review ZIP inside release/."""
import hashlib, re, sys, zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import app_info

EXCLUDED_DIRS = {
    '.venv', '.dev_tmp', '.dev_cache', '.test_config', '.test_data',
    '.pytest_cache', '__pycache__', 'build', 'dist', 'release', '.git',
    '.vscode', '.idea', 'data', '.tools', '.ruff_cache', '.epubcheck_reports',
    '.vt_reports',
}
REQUIRED_PACKAGES = ('archive_service', 'document_audit', 'epub_appearance', 'epub_audit', 'metadata_normalizer')
REQUIRED_NOTICES = (
    'LICENSE',
    'PRIVACY.md',
    'THIRD_PARTY_NOTICES.md',
    'LICENSES/MIT-EPUB-MetaManager.txt',
    'LICENSES/BSD-2-Clause-FictionBook.txt',
    'LICENSES/MIT-Anansi-ComicInfo.txt',
    'LICENSES/LICENSE-tinycss2.txt',
    'LICENSES/LICENSE-webencodings.txt',
    'LICENSES/MIT-truststore.txt',
    'LICENSES/MPL-2.0-certifi.txt',
)
EXCLUDED_FILES = {
    'credentials.enc', 'credentials.json', 'settings.json', 'genres.json',
    'metadata_cache.db', 'portable.flag', 'real.epub',
}
EXCLUDED_SUFFIXES = {'.epub', '.pdf', '.bak', '.tmp', '.log', '.pyc', '.pyo', '.db', '.cb7', '.cbr'}
SECRET_RX = re.compile(r'(AIza[0-9A-Za-z_\-]{20,}|ghp_[0-9A-Za-z]{20,}|BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY)', re.I)


def allowed_review_path(rel):
    if (rel.is_absolute() or '..' in rel.parts or not rel.parts or ':' in str(rel)
            or any(part.lower().startswith('.env') or '.bak' in part.lower() for part in rel.parts)):
        return False
    if len(rel.parts) == 1:
        return (rel.name in ('LICENSE', '.gitignore','icon.png') or
                rel.name.startswith('requirements') and rel.suffix == '.txt' or
                rel.suffix in ('.md','.py','.sh','.bat','.command'))
    allowed = {
        'archive_service': {'.py'},
        'document_audit': {'.py'},
        'epub_appearance': {'.py'},
        'epub_audit': {'.py'},
        'metadata_normalizer': {'.py'},
        'LICENSES': {'.txt'},
        'tests': {'.py'},
        'tools': {'.py'},
        '.github': {'.yml', '.yaml', '.md'},
        'docs': {'.md', '.jpg', '.png', '.jpeg'},
        'assets': {'.ico', '.png', '.icns', '.svg'},
        'packaging': {'.py', '.sh', '.spec', '.ps1'},
        'review_bundle': {'.md'},
    }
    return rel.suffix.lower() in allowed.get(rel.parts[0], set()) or rel.as_posix() == 'packaging/sbom.cdx.json'


def build_review_package(extra_files=None):
    out_dir = ROOT / 'release'
    out_dir.mkdir(parents=True, exist_ok=True)
    base = f'{app_info.APP_ARTIFACT_NAME}-{app_info.APP_VERSION}-review-package'
    zip_path = out_dir / f'{base}.zip'
    added = []

    with zipfile.ZipFile(zip_path, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(ROOT.rglob('*')):
            if p.is_symlink() or not p.is_file():
                continue
            rel = p.relative_to(ROOT)
            if any(part in EXCLUDED_DIRS for part in rel.parts):
                continue
            if not allowed_review_path(rel):
                continue
            lname = p.name.lower()
            if lname in EXCLUDED_FILES or p.suffix.lower() in EXCLUDED_SUFFIXES or '.bak' in lname:
                continue
            # Scan text files to ensure zero secrets leak into the review package
            if p.suffix.lower() not in ('.png', '.ico', '.icns', '.jpg', '.jpeg'):
                txt = p.read_text('utf-8', errors='ignore')
                if SECRET_RX.search(txt):
                    raise ValueError(f'Secret pattern detected in {rel}; aborting review package!')
            arc = f'{base}/{rel.as_posix()}'
            zf.write(p, arcname=arc)
            added.append(arc)

        for arc_rel, content_bytes in (extra_files or []):
            rel = Path(str(arc_rel).replace('\\', '/'))
            if (not allowed_review_path(rel) or SECRET_RX.search(content_bytes.decode('utf-8', errors='ignore'))
                    or f'{base}/{rel.as_posix()}' in added):
                raise ValueError(f'Unsafe review attachment: {rel}')
            arc = f'{base}/{rel.as_posix()}'
            zf.writestr(arc, content_bytes)
            added.append(arc)

    # Post-verification pass (hygiene + completeness)
    with zipfile.ZipFile(zip_path, 'r') as zf:
        names = zf.namelist()
        rel_set = {n.split('/', 1)[1] if '/' in n else n for n in names}
        for n in names:
            low = n.lower()
            if any(low.endswith(s) for s in ('.epub', '.pdf', '.fb2', '.fb2.bz2', '.fb2.xz', '.cbz', '.cbt', '.cb7', '.cbr', '.bak', 'credentials.enc', 'credentials.json', 'settings.json')):
                raise ValueError(f'Forbidden file found in review ZIP: {n}')
            if '/.venv/' in low or '/build/' in low or '/dist/' in low or '/.dev_tmp/' in low or '/.epubcheck_reports/' in low:
                raise ValueError(f'Forbidden directory found in review ZIP: {n}')
        missing_notices = [r for r in REQUIRED_NOTICES if r not in rel_set]
        if missing_notices:
            raise ValueError(f'Review ZIP missing required notice(s): {missing_notices}')
        for pkg in REQUIRED_PACKAGES:
            pkg_dir = ROOT / pkg
            if not pkg_dir.is_dir():
                raise ValueError(f'Required source package directory missing: {pkg}')
            expected_py = {p.relative_to(ROOT).as_posix() for p in pkg_dir.rglob('*.py') if '__pycache__' not in p.parts}
            missing_py = sorted(expected_py - rel_set)
            if missing_py:
                raise ValueError(f'Review ZIP missing source files from {pkg}: {missing_py}')

    sha = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    (zip_path.with_name(zip_path.name + '.sha256')).write_text(f'{sha}  {zip_path.name}\n', 'utf-8')
    print(f'Review package: {zip_path} ({len(added)} files, {zip_path.stat().st_size / 1024:.1f} KB)')
    print(f'SHA-256: {sha}')
    return zip_path, sha, added


if __name__ == '__main__':
    build_review_package()
