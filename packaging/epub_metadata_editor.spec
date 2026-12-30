# -*- mode: python ; coding: utf-8 -*-
import sys
from pathlib import Path

ROOT = Path(SPECPATH).resolve().parent
sys.path.insert(0, str(ROOT))
import app_info

if sys.platform == 'win32':
    ICON = ROOT / 'assets' / 'app_icon.ico'
elif sys.platform == 'darwin':
    ICON = ROOT / 'assets' / 'app_icon.icns'
else:
    ICON = ROOT / 'assets' / 'app_icon.png'

win_ver_file = None
if sys.platform == 'win32':
    sys.path.insert(0, str(ROOT / 'packaging'))
    from win_version_info import generate_win_version_file
    win_ver_file = generate_win_version_file(ROOT / 'build' / 'win_version_info.txt')

_runtime_assets = [ROOT / 'assets' / 'app_icon.png']
if sys.platform == 'win32':
    _runtime_assets.append(ROOT / 'assets' / 'app_icon.ico')
datas = []
for _asset in _runtime_assets:
    if not _asset.is_file() or not _asset.read_bytes().strip():
        raise FileNotFoundError(f'Required runtime asset missing or empty: {_asset}')
    datas.append((str(_asset), 'assets'))
_REQUIRED_LICENSES = (
    'MIT-EPUB-MetaManager.txt',
    'BSD-2-Clause-FictionBook.txt',
    'MIT-Anansi-ComicInfo.txt',
    'LICENSE-tinycss2.txt',
    'LICENSE-webencodings.txt',
    'MIT-truststore.txt',
    'MPL-2.0-certifi.txt',
)
_lic_dir = ROOT / 'LICENSES'
if not _lic_dir.is_dir():
    raise FileNotFoundError(f'Required LICENSES directory missing: {_lic_dir}')
for _lic_name in _REQUIRED_LICENSES:
    _lp = _lic_dir / _lic_name
    if not _lp.is_file() or not _lp.read_bytes().strip():
        raise FileNotFoundError(f'Required license notice missing or empty: {_lp}')
datas.append((str(_lic_dir), 'LICENSES'))
for doc_name in ('LICENSE', 'PRIVACY.md', 'THIRD_PARTY_NOTICES.md'):
    p = ROOT / doc_name
    if not p.is_file() or not p.read_bytes().strip():
        raise FileNotFoundError(f'Required root notice missing or empty: {p}')
    datas.append((str(p), '.'))

import certifi
_certifi_bundle = Path(certifi.where())
if not _certifi_bundle.is_file() or not _certifi_bundle.read_bytes().strip():
    raise FileNotFoundError(f'Required certifi CA bundle missing or empty: {_certifi_bundle}')
datas.append((str(_certifi_bundle), 'certifi'))

hiddenimports = [
    'app_info',
    'app_logging',
    'net_tls',
    'truststore',
    'certifi',
    'documents',
    'content_cleanup',
    'content_search',
    'content_editor',
    'epub_repair',
    'image_optimizer',
    'epub_modernizer',
    'batch_profiles',
    'batch_profile_dialog',
    'workspace_dialogs',
    'preview_widget',
    'native_validation',
    'archive_service',
    'archive_service.policy',
    'archive_service.model',
    'archive_service.backends',
    'archive_service._la_worker',
    'archive_service.converter',
    'archive_service.session',
    'document_protection',
    'operations',
    'document_preview',
    'appearance_service',
    'appearance_dialog',
    'epub_appearance',
    'epub_appearance._archive',
    'epub_appearance.accessibility',
    'epub_appearance.config',
    'epub_appearance.engine',
    'epub_appearance.inspect',
    'epub_appearance.report',
    'epub_appearance.source',
    'epub_appearance.styles',
    'epub_appearance.typography',
    'tinycss2',
    'webencodings',
    'normalization',
    'metadata_normalizer',
    'metadata_normalizer.collection',
    'metadata_normalizer.core',
    'metadata_normalizer.editorial',
    'metadata_normalizer.genres',
    'metadata_normalizer.profiles',
    'metadata_normalizer.rules',
    'metadata_normalizer.values',
    'document_audit',
    'document_audit.comics',
    'document_audit.fiction',
    'document_audit.genres',
    'epub_audit',
    'epub_audit.archive',
    'epub_audit.css',
    'epub_audit.documents',
    'epub_audit.metadata',
    'epub_audit.model',
    'epub_audit.package',
    'epub_audit.review',
    'epub_audit.structure',
    'epub_audit.urls',
    'epub_audit.xmlread',
    'pypdf',
    'lxml.etree',
    'lxml._elementpath',
    'PIL.ImageTk',
    'PIL._tkinter_finder',
    'cryptography.hazmat.primitives.ciphers.aead',
    'cryptography.hazmat.primitives.kdf.scrypt',
]

a = Analysis(
    [str(ROOT / 'main.py')],
    pathex=[str(ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['pytest', '_pytest', 'pip_audit', 'tkinterdnd2'],
    noarchive=False,
)
# Use the Linux system C++ runtime for Pillow's AVIF codec. A build-host
# libstdc++ can require a newer glibc and shadow system desktop libraries.
if sys.platform.startswith('linux'):
    a.binaries = [entry for entry in a.binaries if Path(entry[0]).name != 'libstdc++.so.6']
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=app_info.APP_NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon=str(ICON) if ICON.exists() else None,
    version=str(win_ver_file) if win_ver_file and win_ver_file.exists() else None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name=app_info.APP_NAME,
)

if sys.platform == 'darwin':
    mac_icon = ROOT / 'assets' / 'app_icon.icns'
    if not mac_icon.exists():
        mac_icon = ROOT / 'assets' / 'app_icon.png'
    app = BUNDLE(
        coll,
        name=f'{app_info.APP_NAME}.app',
        icon=str(mac_icon) if mac_icon.exists() else None,
        bundle_identifier=app_info.MACOS_BUNDLE_ID,
        info_plist={
            'CFBundleShortVersionString': app_info.APP_VERSION,
            'CFBundleVersion': app_info.APP_VERSION,
            'NSHighResolutionCapable': True,
        },
    )
