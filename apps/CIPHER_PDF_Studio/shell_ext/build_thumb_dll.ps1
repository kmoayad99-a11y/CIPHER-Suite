$ErrorActionPreference = "Stop"
$AppDir = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$SrcCs = Join-Path $AppDir "shell_ext\CipherPdfThumb.cs"
$LogoPng = Join-Path $AppDir "assets\cipher_logo_dark.png"
$OutDll = Join-Path $AppDir "assets\CipherPdfThumb.dll"

$NetDir = "C:\Windows\Microsoft.NET\Framework64\v4.0.30319"
$Csc = Join-Path $NetDir "csc.exe"
$WinMeta = "C:\Windows\System32\WinMetadata"

if (-not (Test-Path $Csc)) { throw "csc.exe not found at $Csc" }
if (-not (Test-Path $LogoPng)) { throw "Logo not found at $LogoPng" }

& $Csc /nologo /target:library /platform:x64 /optimize+ `
    /out:$OutDll `
    /r:"$NetDir\System.dll" `
    /r:"$NetDir\System.Drawing.dll" `
    /r:"$NetDir\System.Runtime.dll" `
    /r:"$NetDir\System.Runtime.WindowsRuntime.dll" `
    /r:"$WinMeta\Windows.Data.winmd" `
    /r:"$WinMeta\Windows.Graphics.winmd" `
    /r:"$WinMeta\Windows.Storage.winmd" `
    /r:"$WinMeta\Windows.Foundation.winmd" `
    /resource:"$LogoPng,cipher_logo_dark.png" `
    $SrcCs

if ($LASTEXITCODE -ne 0) { throw "CipherPdfThumb.dll compilation failed ($LASTEXITCODE)" }
$kb = [Math]::Round((Get-Item $OutDll).Length / 1KB, 1)
Write-Output "[OK] Built $OutDll ($kb KB)"
