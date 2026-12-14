@echo off
setlocal
set "APP_DIR=%~dp0"
if exist "%APP_DIR%.venv\Scripts\pythonw.exe" (
    set "PY=%APP_DIR%.venv\Scripts\pythonw.exe"
) else if exist "%APP_DIR%.venv\Scripts\python.exe" (
    set "PY=%APP_DIR%.venv\Scripts\python.exe"
) else (
    where pythonw >nul 2>nul
    if %ERRORLEVEL%==0 (set "PY=pythonw") else (set "PY=python")
)
"%PY%" -c "import lxml, PIL, cryptography, pypdf" >nul 2>nul
if errorlevel 1 (
    echo Missing required Python dependencies ^(lxml, Pillow, cryptography, pypdf^).
    echo Run: packaging\setup_venv.ps1  or  pip install -r requirements.txt
    pause
    exit /b 1
)
"%PY%" "%APP_DIR%main.py" %*
