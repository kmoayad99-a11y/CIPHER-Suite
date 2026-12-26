$ErrorActionPreference = "Stop"
$AppDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$PyExe = "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe"
if (-not (Test-Path $PyExe)) { $PyExe = "python" }

Push-Location $AppDir
try {
    Stop-Process -Name "CIPHER PDF Studio" -Force -ErrorAction SilentlyContinue
    Stop-Process -Name "PrintShop PDF Studio" -Force -ErrorAction SilentlyContinue
    Start-Sleep -Milliseconds 300

    Write-Output "=== 1. Verifying CIPHER PDF Studio Icons & Explorer Thumbnail DLL ==="
    if (-not (Test-Path (Join-Path $AppDir "assets\app_icon.ico"))) {
        & $PyExe (Join-Path $AppDir "build_icon.py")
        if ($LASTEXITCODE -ne 0) { throw "Failed to generate icons." }
    }
    & (Join-Path $AppDir "shell_ext\build_thumb_dll.ps1")
    if ($LASTEXITCODE -ne 0) { throw "Failed to build CipherPdfThumb.dll." }

    $CommonArgs = @(
        "--noconfirm",
        "--clean",
        "--onedir",
        "--noupx",
        "--windowed",
        "--name", "CIPHER PDF Studio",
        "--icon", "assets\app_icon.ico",
        "--version-file", "version_info.txt",
        "--add-data", "web;web",
        "--add-data", "assets;assets",
        "--add-data", "update_config.json;.",
        "--collect-binaries", "pymupdf",
        "--collect-submodules", "pymupdf",
        "--collect-binaries", "pikepdf",
        "--collect-data", "pikepdf",
        "--collect-submodules", "pikepdf",
        "--hidden-import", "PIL.ImageWin",
        "--hidden-import", "win32print",
        "--hidden-import", "win32ui",
        "--hidden-import", "win32gui",
        "--hidden-import", "win32con",
        "--hidden-import", "win32com.client",
        "--hidden-import", "win32com.propsys",
        "--hidden-import", "win32com.propsys.propsys",
        "--hidden-import", "win32com.propsys.pscon",
        "--hidden-import", "win32com.shell",
        "--hidden-import", "win32com.shell.shell",
        "--hidden-import", "pywintypes",
        "--hidden-import", "pythoncom",
        "--exclude-module", "tkinter",
        "--exclude-module", "_tkinter",
        "--exclude-module", "playwright",
        "--exclude-module", "unittest",
        "--exclude-module", "pytest",
        "--exclude-module", "test",
        "--exclude-module", "setuptools",
        "--exclude-module", "pip",
        "--exclude-module", "numpy",
        "--exclude-module", "scipy",
        "--exclude-module", "pandas",
        "--exclude-module", "matplotlib",
        "--exclude-module", "numba",
        "--exclude-module", "llvmlite",
        "--exclude-module", "cv2",
        "--exclude-module", "torch",
        "--exclude-module", "lxml",
        "--exclude-module", "cryptography",
        "--exclude-module", "OpenSSL",
        "--exclude-module", "certifi",
        "--exclude-module", "charset_normalizer",
        "--exclude-module", "PIL.AvifImagePlugin",
        "--exclude-module", "PIL._avif",
        "--exclude-module", "fontTools",
        "--exclude-module", "pathops",
        "--exclude-module", "uharfbuzz",
        "--exclude-module", "brotli",
        "--exclude-module", "_brotli",
        "--exclude-module", "pydoc",
        "--exclude-module", "doctest",
        "--exclude-module", "xmlrpc"
    )

    Write-Output "=== 2. Building Portable CIPHER PDF Studio (--onedir --noupx) ==="
    & $PyExe -m PyInstaller @CommonArgs "app.py"
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller --onedir build failed with exit code $LASTEXITCODE." }

    $OutDir = Join-Path $AppDir "dist\CIPHER PDF Studio"
    $OutExe = Join-Path $OutDir "CIPHER PDF Studio.exe"
    if (-not (Test-Path $OutExe)) { throw "Expected portable EXE not found: $OutExe" }

    # Clean ALL legacy single-file EXE duplicates, old specs, and temp build files
    foreach ($old in @(
        "dist\CIPHER PDF Studio.exe",
        "dist\PrintShop PDF Studio",
        "dist\PrintShop PDF Studio.exe",
        "PrintShop PDF Studio.spec",
        "build"
    )) {
        $op = Join-Path $AppDir $old
        if (Test-Path $op) { Remove-Item $op -Recurse -Force -ErrorAction SilentlyContinue }
    }

    $FolderMb = [Math]::Round(((Get-ChildItem $OutDir -Recurse -File | Measure-Object Length -Sum).Sum) / 1MB, 2)
    Write-Output "[OK] Built portable folder: $OutDir ($FolderMb MB)"

    Write-Output "=== 3. Registering PDF File Association & Desktop Shortcut ==="
    $regProc = Start-Process -FilePath $OutExe -ArgumentList "--register-pdf" -Wait -PassThru -NoNewWindow
    if ($regProc.ExitCode -ne 0) { throw "PDF association registration failed with exit code $($regProc.ExitCode)." }
    & (Join-Path $AppDir "create_shortcut.ps1")
}
finally {
    Pop-Location
}
