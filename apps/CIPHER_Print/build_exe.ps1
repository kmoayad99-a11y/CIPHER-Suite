# Build BatchPrint 100% Standalone Single-File Portable Windows Executable (.exe) + Desktop Shortcut
# Can be copied as ONE single file (BatchPrint.exe) to any Windows 10/11 PC — no Python or _internal folder needed!
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

Stop-Process -Name "BatchPrint" -Force -ErrorAction SilentlyContinue
Stop-Process -Name "CIPHER_Print" -Force -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 300

Write-Host "1/3 Verifying CIPHER Print brand icons..." -ForegroundColor Cyan
if (-not (Test-Path "$Root\assets\cipher_print.ico")) {
    python "$Root\assets\build_icon.py"
}

Write-Host "2/3 Packaging portable CIPHER_Print (--onedir --noupx, AV-safe & fast startup)..." -ForegroundColor Cyan
pyinstaller `
  --noconfirm `
  --clean `
  --onedir `
  --noupx `
  --windowed `
  --name "CIPHER_Print" `
  --icon "$Root\assets\cipher_print.ico" `
  --version-file "$Root\version_info.txt" `
  --add-data "$Root\web;web" `
  --add-data "$Root\assets;assets" `
  --hidden-import "win32timezone" `
  --hidden-import "win32print" `
  --hidden-import "win32ui" `
  --hidden-import "win32gui" `
  --hidden-import "win32con" `
  --hidden-import "win32clipboard" `
  --hidden-import "win32com.client" `
  --hidden-import "pythoncom" `
  --hidden-import "pystray._win32" `
  --hidden-import "extract_msg" `
  --hidden-import "markdown" `
  --hidden-import "openpyxl" `
  --hidden-import "docx" `
  --exclude-module "scipy" `
  --exclude-module "pandas" `
  --exclude-module "numpy" `
  --exclude-module "matplotlib" `
  --exclude-module "numba" `
  --exclude-module "llvmlite" `
  --exclude-module "torch" `
  --exclude-module "cv2" `
  --exclude-module "IPython" `
  --exclude-module "jupyter" `
  --exclude-module "pytest" `
  --exclude-module "tkinter" `
  --exclude-module "PyQt5" `
  --exclude-module "PyQt6" `
  --exclude-module "PySide6" `
  --exclude-module "wx" `
  "$Root\app.py"
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed with exit code $LASTEXITCODE" }

$AppFolder = Join-Path $Root "dist\CIPHER_Print"
$ExePath = Join-Path $AppFolder "CIPHER_Print.exe"
if (-not (Test-Path $ExePath)) {
    throw "Build failed: $ExePath not found"
}

# Remove any legacy single-file EXE duplicates or temp build folders
foreach ($old in @("dist\CIPHER_Print.exe", "dist\BatchPrint.exe", "dist\BatchPrint", "BatchPrint.spec", "build")) {
    $op = Join-Path $Root $old
    if (Test-Path $op) { Remove-Item $op -Recurse -Force -ErrorAction SilentlyContinue }
}

Write-Host "3/3 Updating Desktop shortcut (CIPHER Print)..." -ForegroundColor Cyan
$Desktop = [Environment]::GetFolderPath("Desktop")
$ShortcutPath = Join-Path $Desktop "CIPHER Print.lnk"
$WshShell = New-Object -ComObject WScript.Shell
$Shortcut = $WshShell.CreateShortcut($ShortcutPath)
$Shortcut.TargetPath = $ExePath
$Shortcut.WorkingDirectory = $AppFolder
$Shortcut.IconLocation = "$ExePath,0"
$Shortcut.Description = "CIPHER Print by CIPHER PRO - Batch Printing Studio"
$Shortcut.Save()
# Remove old BatchPrint.lnk if present so Desktop is clean
$OldLnk = Join-Path $Desktop "BatchPrint.lnk"
if (Test-Path $OldLnk) { Remove-Item $OldLnk -Force -ErrorAction SilentlyContinue }

$SizeMB = [math]::Round(((Get-ChildItem $AppFolder -Recurse -File | Measure-Object Length -Sum).Sum) / 1MB, 1)
Write-Host "DONE! Portable CIPHER Print folder: $AppFolder ($SizeMB MB)" -ForegroundColor Green
Write-Host "Desktop shortcut: $ShortcutPath" -ForegroundColor Green
