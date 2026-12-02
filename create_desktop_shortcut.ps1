# Creates or updates a Desktop .lnk that launches this app with pythonw (no console).
#
# This file is saved as UTF-8 with BOM. Windows PowerShell 5.1 reads a no-BOM
# script as the system ANSI code page (GBK on Chinese Windows). A previous
# version stored the Description as UTF-8 without a BOM, so the hover text
# became mojibake (e.g. "鍒涘缓..." / "鍥剧墖瀵煎嚭..."). All user-visible
# Chinese strings below are built from Unicode code points so they stay
# correct even if the BOM is ever stripped.
#
# If a shortcut that already points at this project exists (for example the
# user renamed it to PDF.lnk), it is updated in place and is NOT renamed.
# A new shortcut is created only when none exists.
#
# Usage: powershell -NoProfile -ExecutionPolicy Bypass -File .\create_desktop_shortcut.ps1

$ErrorActionPreference = "Stop"

function New-UnicodeString([int[]]$CodePoints) {
    -join ($CodePoints | ForEach-Object { [char]$_ })
}

# "图片转 PDF 工具箱"
$Description = New-UnicodeString @(
    0x56FE, 0x7247, 0x8F6C, 0x0020,
    0x0050, 0x0044, 0x0046, 0x0020,
    0x5DE5, 0x5177, 0x7BB1
)
# Default name for a brand-new shortcut: "PDF工具箱.lnk"
$DefaultName = (New-UnicodeString @(0x0050, 0x0044, 0x0046, 0x5DE5, 0x5177, 0x7BB1)) + ".lnk"

$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$MainPy = Join-Path $ProjectDir "main.py"
$IconPath = Join-Path $ProjectDir "assets\app.ico"

if (-not (Test-Path -LiteralPath $MainPy)) {
    Write-Error "main.py not found: $MainPy"
}

function Find-Pythonw {
    $candidates = @()
    if ($env:VIRTUAL_ENV) {
        $candidates += (Join-Path $env:VIRTUAL_ENV "Scripts\pythonw.exe")
    }
    try {
        $py = (Get-Command python -ErrorAction SilentlyContinue).Source
        if ($py) {
            $dir = Split-Path -Parent $py
            $candidates += (Join-Path $dir "pythonw.exe")
        }
    } catch {}
    $candidates += @(
        "$env:LOCALAPPDATA\Programs\Python\Python312\pythonw.exe",
        "$env:LOCALAPPDATA\Programs\Python\Python311\pythonw.exe",
        "$env:LOCALAPPDATA\Programs\Python\Python310\pythonw.exe",
        "C:\Python312\pythonw.exe",
        "C:\Python311\pythonw.exe"
    )
    foreach ($c in $candidates) {
        if ($c -and (Test-Path -LiteralPath $c)) { return (Resolve-Path -LiteralPath $c).Path }
    }
    $cmd = Get-Command pythonw -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $pyCmd = Get-Command python -ErrorAction SilentlyContinue
    if ($pyCmd) { return $pyCmd.Source }
    throw "pythonw.exe / python.exe not found. Install Python or activate the venv first."
}

function Get-DesktopDir {
    $desktop = [Environment]::GetFolderPath("Desktop")
    if ($desktop -and (Test-Path -LiteralPath $desktop)) { return $desktop }
    $fallback = Join-Path $env:USERPROFILE "Desktop"
    if (Test-Path -LiteralPath $fallback) { return $fallback }
    $one = Join-Path $env:USERPROFILE "OneDrive\Desktop"
    if (Test-Path -LiteralPath $one) { return $one }
    return $desktop
}

function Test-ShortcutPointsHere($Shortcut, $MainPy, $ProjectDir) {
    $args = ""
    if ($Shortcut.Arguments) { $args = [string]$Shortcut.Arguments }
    $work = ""
    if ($Shortcut.WorkingDirectory) { $work = [string]$Shortcut.WorkingDirectory }
    $main = [string]$MainPy
    $proj = [string]$ProjectDir
    if ($args.IndexOf($main, [StringComparison]::OrdinalIgnoreCase) -ge 0) {
        return $true
    }
    return $false
}

function Set-ShortcutAppearance($Shortcut, $Description, $IconPath) {
    $Shortcut.Description = $Description
    if ($IconPath -and (Test-Path -LiteralPath $IconPath)) {
        $Shortcut.IconLocation = "$IconPath,0"
    }
}

function Set-ShortcutTarget($Shortcut, $Pythonw, $MainPy, $ProjectDir) {
    $Shortcut.TargetPath = $Pythonw
    $Shortcut.Arguments = "`"$MainPy`""
    $Shortcut.WorkingDirectory = $ProjectDir
    $Shortcut.WindowStyle = 1
}

$Pythonw = Find-Pythonw
$Desktop = Get-DesktopDir
if (-not $Desktop) { throw "Desktop folder not found." }

$WshShell = New-Object -ComObject WScript.Shell
$existing = @()
Get-ChildItem -LiteralPath $Desktop -Filter *.lnk -ErrorAction SilentlyContinue | ForEach-Object {
    $s = $WshShell.CreateShortcut($_.FullName)
    if (Test-ShortcutPointsHere $s $MainPy $ProjectDir) {
        $existing += $_.FullName
    }
}

if ($existing.Count -gt 0) {
    foreach ($lnk in $existing) {
        $Shortcut = $WshShell.CreateShortcut($lnk)
        # Keep the filename the user chose. Refresh target + appearance.
        Set-ShortcutTarget $Shortcut $Pythonw $MainPy $ProjectDir
        Set-ShortcutAppearance $Shortcut $Description $IconPath
        $Shortcut.Save()
        Write-Host "Updated shortcut:"
        Write-Host "  $lnk"
    }
} else {
    $LnkPath = Join-Path $Desktop $DefaultName
    $Shortcut = $WshShell.CreateShortcut($LnkPath)
    Set-ShortcutTarget $Shortcut $Pythonw $MainPy $ProjectDir
    Set-ShortcutAppearance $Shortcut $Description $IconPath
    $Shortcut.Save()
    Write-Host "Created shortcut:"
    Write-Host "  $LnkPath"
}

Write-Host "Target: $Pythonw"
Write-Host "Args:   `"$MainPy`""
Write-Host "Start in: $ProjectDir"
