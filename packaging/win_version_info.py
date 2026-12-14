"""Generate a PyInstaller Windows VSVersionInfo resource file from app_info.py."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import app_info


def generate_win_version_file(output_path=None):
    out = Path(output_path or (ROOT / 'build' / 'win_version_info.txt'))
    out.parent.mkdir(parents=True, exist_ok=True)
    vt = app_info.win_version_tuple(app_info.APP_VERSION)
    legal = app_info.COPYRIGHT or f'{app_info.APP_NAME} Contributors'
    content = f"""# UTF-8
VSVersionInfo(
  ffi=FixedFileInfo(
    filevers={vt},
    prodvers={vt},
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo([
      StringTable(
        '040904B0',
        [
          StringStruct('CompanyName', {legal!r}),
          StringStruct('FileDescription', {app_info.APP_DESCRIPTION!r}),
          StringStruct('FileVersion', {app_info.APP_VERSION!r}),
          StringStruct('InternalName', {app_info.APP_ID!r}),
          StringStruct('LegalCopyright', {legal!r}),
          StringStruct('OriginalFilename', {app_info.APP_NAME + '.exe'!r}),
          StringStruct('ProductName', {app_info.APP_NAME!r}),
          StringStruct('ProductVersion', {app_info.APP_VERSION!r}),
        ]
      )
    ]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""
    out.write_text(content, encoding='utf-8')
    return out


if __name__ == '__main__':
    p = generate_win_version_file()
    print(f'Generated Windows version info: {p}')
