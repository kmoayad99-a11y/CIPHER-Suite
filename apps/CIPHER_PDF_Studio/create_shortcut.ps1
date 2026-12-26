$ErrorActionPreference = "Stop"
$AppDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$PyExe = "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe"
if (-not (Test-Path $PyExe)) { $PyExe = "python" }

Write-Output "=== Setting up CIPHER PDF Studio ==="
if (-not (Test-Path (Join-Path $AppDir "assets\app_icon.ico"))) {
    & $PyExe (Join-Path $AppDir "build_icon.py")
    if ($LASTEXITCODE -ne 0) { throw "Failed to generate icon." }
}

$Desktop = [Environment]::GetFolderPath("Desktop")
$LinkPath = Join-Path $Desktop "CIPHER PDF Studio.lnk"
$OnedirExe = Join-Path $AppDir "dist\CIPHER PDF Studio\CIPHER PDF Studio.exe"
$OnefileExe = Join-Path $AppDir "dist\CIPHER PDF Studio.exe"
$ExePath = if (Test-Path $OnedirExe) { $OnedirExe } elseif (Test-Path $OnefileExe) { $OnefileExe } else { $null }
$Wsh = New-Object -ComObject WScript.Shell
$Sc = $Wsh.CreateShortcut($LinkPath)
if ($ExePath) {
    $Sc.TargetPath = $ExePath
    $Sc.Arguments = ""
    $Sc.WorkingDirectory = Split-Path -Parent $ExePath
    $Sc.IconLocation = "$ExePath,0"
} else {
    $Sc.TargetPath = "wscript.exe"
    $Sc.Arguments = "`"" + (Join-Path $AppDir "launch.vbs") + "`""
    $Sc.WorkingDirectory = $AppDir
    $Sc.IconLocation = (Join-Path $AppDir "assets\app_icon.ico") + ",0"
}
$Sc.Description = "CIPHER PDF Studio by CIPHER PRO — قارئ ومونتاج PDF للمطابع"
$Sc.Save()
$StartMenu = [Environment]::GetFolderPath("Programs")
if ($StartMenu -and (Test-Path $StartMenu)) {
    $SmLink = Join-Path $StartMenu "CIPHER PDF Studio.lnk"
    $SmSc = $Wsh.CreateShortcut($SmLink)
    $SmSc.TargetPath = $Sc.TargetPath
    $SmSc.Arguments = $Sc.Arguments
    $SmSc.WorkingDirectory = $Sc.WorkingDirectory
    $SmSc.IconLocation = $Sc.IconLocation
    $SmSc.Description = $Sc.Description
    $SmSc.Save()
}
if ($ExePath) {
    & $ExePath --register-pdf | Out-Null
}
$OldLink = Join-Path $Desktop "PrintShop PDF Studio.lnk"
if (Test-Path $OldLink) { Remove-Item $OldLink -Force -ErrorAction SilentlyContinue }

# Flush Windows Explorer icon cache so the icon refreshes immediately
$ShellCode = @"
using System;
using System.Runtime.InteropServices;
public class ShellIconNotify {
    [DllImport("shell32.dll")]
    public static extern void SHChangeNotify(uint wEventId, uint uFlags, IntPtr dwItem1, IntPtr dwItem2);
}
"@
Add-Type -TypeDefinition $ShellCode -ErrorAction SilentlyContinue
[ShellIconNotify]::SHChangeNotify(0x08000000, 0x0000, [IntPtr]::Zero, [IntPtr]::Zero)
Start-Process "ie4uinit.exe" -ArgumentList "-show" -NoNewWindow -ErrorAction SilentlyContinue

Write-Output "[OK] Desktop & Start Menu shortcuts updated: $LinkPath"
