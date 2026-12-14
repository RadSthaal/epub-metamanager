# Build Windows x64 standalone distribution using project-local .venv and PyInstaller
$ErrorActionPreference = 'Stop'
$Root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$VenvPy = Join-Path $Root '.venv\Scripts\python.exe'
if (-not (Test-Path $VenvPy)) {
    & (Join-Path $PSScriptRoot 'setup_venv.ps1')
}
$env:PIP_CACHE_DIR = Join-Path $Root '.dev_cache\pip'
$env:PYINSTALLER_CONFIG_DIR = Join-Path $Root '.dev_cache\pyinstaller'
$env:TMP = Join-Path $Root '.dev_tmp'
$env:TEMP = Join-Path $Root '.dev_tmp'
New-Item -ItemType Directory -Force $env:PYINSTALLER_CONFIG_DIR, $env:TMP | Out-Null
& $VenvPy -m pip install pyinstaller
Set-Location $Root
& $VenvPy -m PyInstaller --noconfirm --clean --workpath (Join-Path $Root 'build') --distpath (Join-Path $Root 'dist') (Join-Path $Root 'packaging\epub_metadata_editor.spec')
& $VenvPy (Join-Path $Root 'packaging\package_release.py') --platform Windows-x64
