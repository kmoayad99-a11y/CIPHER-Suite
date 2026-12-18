# Build CIPHER Drop Standalone Windows Executable (.exe) + Desktop Shortcut
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

Stop-Process -Name "CIPHER_Drop" -Force -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 300

Write-Host "1/3 Verifying CIPHER Drop icon..." -ForegroundColor Cyan
if (-not (Test-Path "$Root\assets\cipher_drop.ico")) {
    python "$Root\assets\build_icon.py"
    if ($LASTEXITCODE -ne 0) { throw "Icon generation failed" }
}

Write-Host "2/3 Packaging portable CIPHER_Drop (--onedir --noupx, AV-safe & fast startup)..." -ForegroundColor Cyan
pyinstaller `
  --noconfirm `
  --clean `
  --onedir `
  --noupx `
  --windowed `
  --name "CIPHER_Drop" `
  --icon "$Root\assets\cipher_drop.ico" `
  --version-file "$Root\version_info.txt" `
  --add-data "$Root\web;web" `
  --add-data "$Root\assets;assets" `
  --add-data "$Root\update_config.json;." `
  --hidden-import "win32timezone" `
  --hidden-import "win32gui" `
  --hidden-import "win32con" `
  --hidden-import "win32clipboard" `
  --hidden-import "win32com.client" `
  --hidden-import "pythoncom" `
  --hidden-import "pystray._win32" `
  --hidden-import "pptx" `
  --hidden-import "docx" `
  --hidden-import "openpyxl" `
  --hidden-import "lxml.etree" `
  --hidden-import "pymupdf" `
  --hidden-import "vtracer" `
  --hidden-import "fontTools" `
  --collect-binaries "vtracer" `
  --exclude-module "torch" `
  --exclude-module "scipy" `
  --exclude-module "pandas" `
  --exclude-module "matplotlib" `
  --exclude-module "numba" `
  --exclude-module "llvmlite" `
  --exclude-module "cv2" `
  --exclude-module "rembg" `
  --exclude-module "onnxruntime" `
  --exclude-module "IPython" `
  --exclude-module "jupyter" `
  --exclude-module "pytest" `
  --exclude-module "tkinter" `
  --exclude-module "PyQt5" `
  --exclude-module "PyQt6" `
  --exclude-module "PySide6" `
  --exclude-module "wx" `
  "$Root\app.py"
if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed" }

$AppFolder = Join-Path $Root "dist\CIPHER_Drop"
$ExePath = Join-Path $AppFolder "CIPHER_Drop.exe"
if (-not (Test-Path $ExePath)) {
    throw "Build failed: $ExePath not found"
}

Write-Host "3/3 Creating Desktop shortcut (CIPHER Drop) & cleaning temp build files..." -ForegroundColor Cyan
foreach ($old in @("dist\CIPHER_Drop.exe", "build")) {
    $op = Join-Path $Root $old
    if (Test-Path $op) { Remove-Item $op -Recurse -Force -ErrorAction SilentlyContinue }
}

$Desktop = [Environment]::GetFolderPath("Desktop")
$ShortcutPath = Join-Path $Desktop "CIPHER Drop.lnk"
$WshShell = New-Object -ComObject WScript.Shell
$Shortcut = $WshShell.CreateShortcut($ShortcutPath)
$Shortcut.TargetPath = $ExePath
$Shortcut.WorkingDirectory = $AppFolder
$Shortcut.IconLocation = "$ExePath,0"
$Shortcut.Description = "CIPHER Drop by CIPHER PRO - Floating Shelf & 100% Editable Converter"
$Shortcut.Save()

# Refresh Windows Explorer icon cache immediately
$ShellCode = @"
using System;
using System.Runtime.InteropServices;
public class ShellNotify {
    [DllImport("shell32.dll")]
    public static extern void SHChangeNotify(uint wEventId, uint uFlags, IntPtr dwItem1, IntPtr dwItem2);
}
"@
Add-Type -TypeDefinition $ShellCode -ErrorAction SilentlyContinue
[ShellNotify]::SHChangeNotify(0x08000000, 0x0000, [IntPtr]::Zero, [IntPtr]::Zero)

$SizeMB = [math]::Round(((Get-ChildItem $AppFolder -Recurse -File | Measure-Object Length -Sum).Sum) / 1MB, 1)
Write-Host "DONE! Portable CIPHER Drop folder: $AppFolder ($SizeMB MB)" -ForegroundColor Green
Write-Host "Desktop shortcut: $ShortcutPath" -ForegroundColor Green
