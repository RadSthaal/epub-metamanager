# Project-local virtual environment setup (does NOT install packages globally)
$ErrorActionPreference = 'Stop'
$Root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$Venv = Join-Path $Root '.venv'
$Cache = Join-Path $Root '.dev_cache\pip'
New-Item -ItemType Directory -Force $Cache | Out-Null
$env:PIP_CACHE_DIR = $Cache
if (-not (Test-Path $Venv)) {
    python -m venv $Venv
}
& (Join-Path $Venv 'Scripts\python.exe') -m pip install --upgrade pip
& (Join-Path $Venv 'Scripts\python.exe') -m pip install -r (Join-Path $Root 'requirements.txt')
Write-Output "Local virtual environment ready at: $Venv"
