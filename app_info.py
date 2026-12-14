"""Single authoritative source of application identity, version, and release metadata.

Change values here to rename the product or update the version across the GUI, About dialog,
packaging scripts, PyInstaller spec, Windows version info, macOS Info.plist, and release artifacts.
"""
import re

APP_NAME = 'EPUB MetaManager'
APP_ID = 'epub-metamanager'
APP_ARTIFACT_NAME = 'EPUB-MetaManager'
APP_VERSION = '1.0.0-beta.1'
APP_DESCRIPTION = 'Lightweight, offline-first cross-platform desktop editor for EPUB and PDF metadata.'
CONFIG_DIR_NAME = 'EPUBMetaManager'
LEGACY_CONFIG_DIR_NAMES = ('EPUBMetadataEditor', 'EPUBMetaManager')
MACOS_BUNDLE_ID = 'io.github.radsthaal.epubmetamanager'
REPO_URL = 'https://github.com/RadSthaal/epub-metamanager'
RELEASES_URL = 'https://github.com/RadSthaal/epub-metamanager/releases'
LICENSE_NAME = 'MIT License'
COPYRIGHT = 'Copyright (c) 2026 RadSthaal'

_SEMVER_RE = re.compile(
    r'^(?P<major>0|[1-9]\d*)\.(?P<minor>0|[1-9]\d*)\.(?P<patch>0|[1-9]\d*)'
    r'(?:-(?P<pre>[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?'
    r'(?:\+(?P<build>[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$'
)


def parse_semver(version=APP_VERSION):
    """Parse and validate a Semantic Versioning 2.0.0 string (including prereleases like 1.0.0-beta.1)."""
    m = _SEMVER_RE.match(str(version or '').strip())
    if not m:
        raise ValueError(f'Invalid SemVer string: {version!r}')
    pre = m.group('pre') or ''
    return {
        'major': int(m.group('major')),
        'minor': int(m.group('minor')),
        'patch': int(m.group('patch')),
        'prerelease': pre,
        'build': m.group('build') or '',
        'is_prerelease': bool(pre),
    }


def compare_semver(v1, v2):
    """Return -1, 0, or 1 comparing two SemVer strings (stable > prerelease for same core tuple)."""
    a, b = parse_semver(v1), parse_semver(v2)
    ca, cb = (a['major'], a['minor'], a['patch']), (b['major'], b['minor'], b['patch'])
    if ca != cb:
        return -1 if ca < cb else 1
    pa, pb = a['prerelease'], b['prerelease']
    if pa == pb:
        return 0
    if not pa:
        return 1
    if not pb:
        return -1
    for xa, xb in zip(pa.split('.'), pb.split('.')):
        if xa == xb:
            continue
        if xa.isdigit() and xb.isdigit():
            return -1 if int(xa) < int(xb) else 1
        return -1 if xa < xb else 1
    return -1 if len(pa.split('.')) < len(pb.split('.')) else 1


def win_version_tuple(version=APP_VERSION):
    p = parse_semver(version)
    return (p['major'], p['minor'], p['patch'], 0)
