$ErrorActionPreference = "Stop"

$SourceDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$TargetDir = Join-Path $env:APPDATA "Adobe\CEP\extensions\com.printshop.qrbarcode"

Write-Host "=== Installing Vector QR & Barcode for Adobe Illustrator ===" -ForegroundColor Cyan

foreach ($ver in 9..13) {
    $regPath = "HKCU:\Software\Adobe\CSXS.$ver"
    if (-not (Test-Path $regPath)) {
        New-Item -Path $regPath -Force | Out-Null
    }
    Set-ItemProperty -Path $regPath -Name "PlayerDebugMode" -Value "1" -Type String
}
Write-Host "[OK] Enabled PlayerDebugMode in CSXS.9 - CSXS.13" -ForegroundColor Green

if (Test-Path $TargetDir) {
    Remove-Item -Path $TargetDir -Recurse -Force
}
New-Item -Path $TargetDir -ItemType Directory -Force | Out-Null

$ItemsToCopy = @("CSXS", ".debug", "index.html", "css", "js", "jsx", "assets", "update_config.json")
foreach ($item in $ItemsToCopy) {
    $src = Join-Path $SourceDir $item
    if (Test-Path $src) {
        Copy-Item -Path $src -Destination $TargetDir -Recurse -Force
    } else {
        throw "Missing required extension item: $src"
    }
}
Write-Host "[OK] Installed extension files to: $TargetDir" -ForegroundColor Green
Write-Host "Open in Illustrator: Window > Extensions (legacy) > Vector QR & Barcode" -ForegroundColor Yellow
