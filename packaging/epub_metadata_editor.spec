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

datas = [
    (str(ROOT / 'assets'), 'assets'),
]
if (ROOT / 'LICENSES').is_dir():
    datas.append((str(ROOT / 'LICENSES'), 'LICENSES'))
for doc_name in ('LICENSE', 'PRIVACY.md', 'THIRD_PARTY_NOTICES.md'):
    p = ROOT / doc_name
    if p.is_file():
        datas.append((str(p), '.'))

hiddenimports = [
    'app_info',
    'app_logging',
    'documents',
    'content_cleanup',
    'preview_widget',
    'native_validation',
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
