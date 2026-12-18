$ErrorActionPreference = "Stop"

$SourceDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$TargetDir = Join-Path $env:APPDATA "Adobe\CEP\extensions\com.printshop.photofix"

Write-Host "=== Installing WhatsApp Photo Fix for Adobe Illustrator ===" -ForegroundColor Cyan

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

$ItemsToCopy = @("CSXS", ".debug", "index.html", "css", "js", "jsx", "python", "assets", "update_config.json")
foreach ($item in $ItemsToCopy) {
    $src = Join-Path $SourceDir $item
    if (Test-Path $src) {
        Copy-Item -Path $src -Destination $TargetDir -Recurse -Force
    } else {
        throw "Missing required extension item: $src"
    }
}
Write-Host "[OK] Installed extension files to: $TargetDir" -ForegroundColor Green

$PyCandidates = @(
    "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe",
    "python",
    "py"
)
$PyOk = $false
foreach ($py in $PyCandidates) {
    try {
        if ($py -eq "py") {
            $out = & py -3 -c "import PIL, cv2, numpy, skimage; print('DEPS_OK')" 2>$null
        } else {
            $out = & $py -c "import PIL, cv2, numpy, skimage; print('DEPS_OK')" 2>$null
        }
        if ($out -match "DEPS_OK") {
            Write-Host "[OK] Python engine verified ($py): Pillow, OpenCV, NumPy, scikit-image ready." -ForegroundColor Green
            $PyOk = $true
            break
        }
    } catch {}
}

if (-not $PyOk) {
    Write-Warning "Python 3 with Pillow, opencv-python, numpy, and scikit-image was not detected."
}

Write-Host ""
Write-Host "Installation complete!" -ForegroundColor Cyan
Write-Host "Open in Illustrator: Window > Extensions (legacy) > WhatsApp Photo Fix" -ForegroundColor Yellow
