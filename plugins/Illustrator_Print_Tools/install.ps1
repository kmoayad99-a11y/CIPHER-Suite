$ErrorActionPreference = "Stop"

$SourceDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$TargetDir = Join-Path $env:APPDATA "Adobe\CEP\extensions\com.printshop.tools"

Write-Host "=== Installing PrintShop Tools for Adobe Illustrator ===" -ForegroundColor Cyan

# 1. Enable CEP debug mode for unsigned extensions across CSXS 9..17 (Illustrator 2020-2026+)
foreach ($ver in 9..17) {
    $regPath = "HKCU:\Software\Adobe\CSXS.$ver"
    if (-not (Test-Path $regPath)) {
        New-Item -Path $regPath -Force | Out-Null
    }
    Set-ItemProperty -Path $regPath -Name "PlayerDebugMode" -Value "1" -Type String
}
Write-Host "[OK] Enabled PlayerDebugMode in CSXS.9 - CSXS.17" -ForegroundColor Green

# 2. Clean and recreate target extension directory
if (Test-Path $TargetDir) {
    Remove-Item -Path $TargetDir -Recurse -Force
}
New-Item -Path $TargetDir -ItemType Directory -Force | Out-Null

# 3. Copy runtime extension files (excluding tests/ and installer scripts)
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

# 4. Verify Python + required packages
$PyCandidates = @(
    "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe",
    "$env:LOCALAPPDATA\Programs\Python\Python311\python.exe",
    "$env:LOCALAPPDATA\Programs\Python\Python313\python.exe",
    "$env:LOCALAPPDATA\Programs\Python\Python310\python.exe",
    "C:\Program Files\Python312\python.exe",
    "C:\Program Files\Python311\python.exe",
    "python",
    "py"
)
$PyOk = $false
foreach ($py in $PyCandidates) {
    if ($py -match "\\" -and -not (Test-Path $py)) { continue }
    try {
        if ($py -eq "py") {
            $out = & py -3 -c "import PIL, cv2, numpy, skimage, scipy, rembg, onnxruntime; print('DEPS_OK')" 2>$null
        } else {
            $out = & $py -c "import PIL, cv2, numpy, skimage, scipy, rembg, onnxruntime; print('DEPS_OK')" 2>$null
        }
        if ($out -match "DEPS_OK") {
            Write-Host "[OK] Python AI engine verified ($py): Pillow, OpenCV, NumPy, SciPy, scikit-image, rembg, onnxruntime ready." -ForegroundColor Green
            $PyOk = $true
            break
        }
    } catch {}
}

if (-not $PyOk) {
    Write-Warning "Python 3 with Pillow, opencv-python, and numpy was not detected in PATH."
}

Write-Host ""
Write-Host "Installation complete!" -ForegroundColor Cyan
Write-Host "Restart Adobe Illustrator, then open: Window > Extensions (legacy) > PrintShop Tools" -ForegroundColor Yellow
