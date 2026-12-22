"""Single authoritative source of application identity, version, and release metadata.

Change values here to rename the product or update the version across the GUI, About dialog,
packaging scripts, PyInstaller spec, Windows version info, macOS Info.plist, and release artifacts.
"""
import os, platform, re, sys
from pathlib import Path

APP_NAME = 'EPUB MetaManager'
APP_ID = 'epub-metamanager'
APP_ARTIFACT_NAME = 'EPUB-MetaManager'
APP_VERSION = '1.0.0-dev.1'
APP_DESCRIPTION = 'Lightweight, offline-first cross-platform desktop editor for EPUB, PDF, FB2, CBZ, CBT, CB7, and CBR metadata.'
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


def _detect_wsl():
    if sys.platform != 'linux':
        return False
    try:
        txt = Path('/proc/version').read_text('utf-8', errors='ignore').lower()
        return 'microsoft' in txt or 'wsl' in txt
    except OSError:
        return bool(os.environ.get('WSL_DISTRO_NAME') or os.environ.get('WSL_INTEROP'))


def _parse_linux_os_release(path='/etc/os-release'):
    info = {}
    try:
        for line in Path(path).read_text('utf-8', errors='ignore').splitlines():
            line = line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            k, v = line.split('=', 1)
            info[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    return info


def get_os_info():
    """Detect concise and detailed privacy-safe OS/platform details with graceful fallbacks."""
    arch = (platform.machine() or '').strip() or 'unknown'
    sys_name = platform.system() or sys.platform
    info = {
        'name': sys_name,
        'version': '',
        'build': '',
        'arch': arch,
        'glibc': '',
        'wsl': False,
        'python': sys.version.split()[0],
        'summary': sys_name,
    }
    try:
        if sys.platform == 'win32':
            build = ''
            display_ver = ''
            try:
                wv = sys.getwindowsversion()
                build = str(getattr(wv, 'build', '') or '')
            except Exception:
                pass
            try:
                import winreg
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\Microsoft\Windows NT\CurrentVersion') as k:
                    try:
                        display_ver = str(winreg.QueryValueEx(k, 'DisplayVersion')[0] or '').strip()
                    except OSError:
                        try:
                            display_ver = str(winreg.QueryValueEx(k, 'ReleaseId')[0] or '').strip()
                        except OSError:
                            pass
                    if not build:
                        try:
                            build = str(winreg.QueryValueEx(k, 'CurrentBuildNumber')[0] or '').strip()
                        except OSError:
                            pass
            except Exception:
                pass
            bnum = int(build) if build.isdigit() else 0
            win_major = '11' if bnum >= 22000 else (platform.release() or '10')
            info['name'] = f'Windows {win_major}'
            info['version'] = display_ver or platform.release() or ''
            info['build'] = build
            info['summary'] = f'Windows {win_major} {display_ver}'.strip() if display_ver else f'Windows {win_major}'
        elif sys.platform == 'darwin':
            mac_ver = (platform.mac_ver()[0] or '').strip()
            short_ver = '.'.join(mac_ver.split('.')[:2]) if mac_ver else (platform.release() or '')
            short_arch = 'arm64' if 'arm' in arch.lower() else ('x64' if arch.lower() in ('x86_64', 'amd64') else arch)
            info['name'] = 'macOS'
            info['version'] = mac_ver or short_ver
            info['build'] = platform.release() or ''
            info['summary'] = f'macOS {short_ver} {short_arch}'.strip()
        elif sys.platform == 'linux':
            osr = _parse_linux_os_release()
            dname = (osr.get('NAME') or '').strip()
            dver = (osr.get('VERSION_ID') or '').strip()
            pretty = (osr.get('PRETTY_NAME') or '').strip()
            if dname and dver:
                summary = f'{dname} {dver}'
            elif pretty:
                summary = pretty
            else:
                summary = f'Linux {platform.release()}'.strip()
            info['name'] = dname or 'Linux'
            info['version'] = dver or platform.release() or ''
            info['build'] = platform.release() or ''
            info['wsl'] = _detect_wsl()
            try:
                libc_name, libc_ver = platform.libc_ver()
                if libc_name and libc_ver:
                    info['glibc'] = f'{libc_name} {libc_ver}'
            except Exception:
                pass
            info['summary'] = summary
        else:
            rel = (platform.release() or '').strip()
            info['version'] = rel
            info['summary'] = f'{sys_name} {rel}'.strip()
    except Exception:
        info['summary'] = sys_name
    return info
