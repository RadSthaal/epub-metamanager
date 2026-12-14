# OPTIONAL user-run script to create a Windows Desktop and/or Start Menu shortcut.
# Does NOT modify the Windows Registry or file associations. Run only if desired.
param(
    [switch]$Desktop = $true,
    [switch]$StartMenu = $false
)
$ErrorActionPreference = 'Stop'
$Root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$Exe = Join-Path $Root 'dist\EPUB MetaManager\EPUB MetaManager.exe'
$Target = if (Test-Path $Exe) { $Exe } else { Join-Path $Root 'start.bat' }
$Icon = Join-Path $Root 'assets\app_icon.ico'
$Shell = New-Object -ComObject WScript.Shell
function New-Lnk($Dest) {
    $s = $Shell.CreateShortcut($Dest)
    $s.TargetPath = $Target
    $s.WorkingDirectory = Split-Path $Target
    if (Test-Path $Icon) { $s.IconLocation = $Icon }
    $s.Description = 'EPUB MetaManager'
    $s.Save()
    Write-Output "Created shortcut: $Dest -> $Target"
}
if ($Desktop) { New-Lnk (Join-Path ([Environment]::GetFolderPath('Desktop')) 'EPUB MetaManager.lnk') }
if ($StartMenu) { New-Lnk (Join-Path ([Environment]::GetFolderPath('Programs')) 'EPUB MetaManager.lnk') }
