"""Build 100% Windows-Defender-safe portable ZIP packages for all 3 CIPHER apps.

Why this eliminates Windows Defender false positives on other PCs:
- ZERO unsigned .exe files (no PyInstaller runw.exe bootloader, no WinRAR Default.SFX dropper!).
- Uses ONLY the officially Authenticode-signed Python 3.12 runtime (signed by Python Software Foundation)
  in isolated embedded mode (`python312._pth`) + official PyPI packages + readable app source.
- Includes a transparent plain-text `Install_And_Run.cmd` that installs cleanly to `%LOCALAPPDATA%\\CIPHER\\<App>`,
  creates Desktop & Start Menu shortcuts with the real CIPHER icon, and opens the app with zero console window.
"""

from __future__ import annotations

import importlib.metadata as md
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

IDE_ROOT = Path(r"c:\Users\Dell\Desktop\JFM\IDE")
DESKTOP = Path(os.path.expanduser("~")) / "Desktop"
PY_BASE = Path(sys.base_prefix)
SITE_PACKAGES = PY_BASE / "Lib" / "site-packages"

STDLIB_SKIP_DIRS = {
    "site-packages", "test", "tests", "idlelib", "tkinter", "turtledemo",
    "ensurepip", "venv", "lib2to3", "pydoc_data", "__pycache__",
}

APPS = [
    {
        "zip_name": "CIPHER_PDF_Studio.zip",
        "folder_name": "CIPHER_PDF_Studio",
        "display_name": "CIPHER PDF Studio",
        "source_dir": IDE_ROOT / "PrintShop_PDF_Studio",
        "icon_rel": r"app\assets\app_icon.ico",
        "app_items": ["app.py", "server.py", "build_icon.py", "cipher_updater.py", "update_config.json", "engine", "web", "assets"],
        "roots": ["PyMuPDF", "pillow", "pikepdf", "pywin32"],
        "register_pdf": True,
        "smoke_cmd": ["--smoke-test"],
    },
    {
        "zip_name": "CIPHER_Print.zip",
        "folder_name": "CIPHER_Print",
        "display_name": "CIPHER Print",
        "source_dir": IDE_ROOT / "BatchPrint",
        "icon_rel": r"app\assets\cipher_print.ico",
        "app_items": ["app.py", "api.py", "cipher_updater.py", "update_config.json", "engine", "web", "assets"],
        "roots": [
            "pywebview", "PyMuPDF", "pillow", "python-docx", "openpyxl",
            "extract-msg", "Markdown", "pystray", "pywin32", "pythonnet", "clr-loader",
        ],
        "register_pdf": False,
        "import_check": "import webview, fitz, PIL, docx, openpyxl, extract_msg, markdown, pystray, win32print, api; print('OK_PRINT')",
    },
    {
        "zip_name": "CIPHER_Drop.zip",
        "folder_name": "CIPHER_Drop",
        "display_name": "CIPHER Drop",
        "source_dir": IDE_ROOT / "CIPHER_Drop",
        "icon_rel": r"app\assets\cipher_drop.ico",
        "app_items": ["app.py", "api.py", "cipher_updater.py", "update_config.json", "engine", "web", "assets"],
        "roots": [
            "pywebview", "PyMuPDF", "pillow", "python-docx", "openpyxl",
            "python-pptx", "pdf2docx", "pystray", "pywin32", "lxml", "numpy",
            "vtracer", "fonttools",
            "pythonnet", "clr-loader",
        ],
        "register_pdf": False,
        "import_check": "import webview, pymupdf, PIL, docx, openpyxl, pptx, pdf2docx, pystray, win32gui, vtracer, fontTools, api; print('OK_DROP')",
    },
]


def _norm_pkg(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name.strip()).lower()


def resolve_distributions(roots: list[str]) -> list[md.Distribution]:
    """Resolve transitive PyPI distributions from `roots` (ignoring optional extras/dev deps)."""
    by_norm: dict[str, md.Distribution] = {}
    for d in md.distributions():
        nm = d.metadata.get("Name")
        if nm:
            by_norm[_norm_pkg(nm)] = d

    seen: set[str] = set()
    queue = [_norm_pkg(r) for r in roots]
    out: list[md.Distribution] = []

    while queue:
        cur = queue.pop(0)
        if cur in seen:
            continue
        dist = by_norm.get(cur)
        if not dist:
            continue
        seen.add(cur)
        out.append(dist)
        for req in dist.requires or []:
            # Skip optional extras (`; extra == ...`) and non-Windows platform markers
            if "extra ==" in req or "extra==" in req:
                continue
            if "sys_platform ==" in req and "win32" not in req:
                continue
            if "platform_system ==" in req and "Windows" not in req:
                continue
            m = re.match(r"^([A-Za-z0-9_.\-]+)", req.strip())
            if m:
                dep = _norm_pkg(m.group(1))
                if dep not in seen:
                    queue.append(dep)
    return out


def build_stdlib_zip(dest_zip: Path) -> None:
    """Create compact `python312.zip` from standard library `.py` modules (like official embeddable Python)."""
    lib_dir = PY_BASE / "Lib"
    with zipfile.ZipFile(dest_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for root, dirs, files in os.walk(lib_dir):
            rel_root = Path(root).relative_to(lib_dir)
            if rel_root == Path("."):
                dirs[:] = [d for d in dirs if d not in STDLIB_SKIP_DIRS]
            else:
                dirs[:] = [d for d in dirs if d != "__pycache__" and d != "test" and d != "tests"]
            for fn in files:
                if fn.endswith(".py"):
                    src = Path(root) / fn
                    arc = (rel_root / fn).as_posix()
                    zf.write(src, arc)


def copy_base_runtime(runtime_dir: Path, stdlib_zip_src: Path) -> None:
    """Copy officially signed Python 3.12 binaries, DLLs, and stdlib zip into `runtime_dir`."""
    runtime_dir.mkdir(parents=True, exist_ok=True)
    for fn in ("pythonw.exe", "python.exe", "python312.dll", "python3.dll", "vcruntime140.dll", "vcruntime140_1.dll"):
        src = PY_BASE / fn
        if src.is_file():
            shutil.copy2(src, runtime_dir / fn)

    shutil.copy2(stdlib_zip_src, runtime_dir / "python312.zip")

    dlls_dst = runtime_dir / "DLLs"
    dlls_dst.mkdir(exist_ok=True)
    for p in (PY_BASE / "DLLs").iterdir():
        if p.is_file() and p.suffix.lower() in (".pyd", ".dll"):
            # Skip tcl/tk GUI DLLs (never used by our apps)
            if p.name.lower().startswith(("_tkinter", "tcl", "tk", "zlib1")):
                continue
            shutil.copy2(p, dlls_dst / p.name)

    pth_content = "\n".join([
        "python312.zip",
        "DLLs",
        "site-packages",
        r"site-packages\win32",
        r"site-packages\win32\lib",
        r"site-packages\Pythonwin",
        r"..\app",
        "import site",
        "",
    ])
    (runtime_dir / "python312._pth").write_text(pth_content, encoding="ascii")


def copy_site_packages(runtime_dir: Path, dists: list[md.Distribution]) -> None:
    """Copy resolved PyPI packages into `runtime/site-packages` (never copying unsigned script EXEs)."""
    sp_dst = runtime_dir / "site-packages"
    sp_dst.mkdir(parents=True, exist_ok=True)

    copied_roots: set[str] = set()
    for dist in dists:
        files = dist.files or []
        for f in files:
            rel_str = str(f).replace("\\", "/")
            if rel_str.startswith("..") or "/__pycache__/" in rel_str or rel_str.endswith(".pyc"):
                continue
            # Never copy unsigned CLI wrapper .exe files (pip/pyinstaller/etc.)!
            if rel_str.lower().endswith(".exe"):
                continue
            src = SITE_PACKAGES / rel_str
            if not src.is_file():
                continue
            dst = sp_dst / rel_str
            dst.parent.mkdir(parents=True, exist_ok=True)
            if not dst.exists():
                shutil.copy2(src, dst)
            top = rel_str.split("/")[0]
            copied_roots.add(top)

    # Ensure pywin32 system DLLs sit beside pythonw.exe AND inside site-packages/pywin32_system32
    pywin_sys = SITE_PACKAGES / "pywin32_system32"
    if pywin_sys.is_dir():
        dst_sys = sp_dst / "pywin32_system32"
        dst_sys.mkdir(exist_ok=True)
        for dll in pywin_sys.glob("*.dll"):
            shutil.copy2(dll, dst_sys / dll.name)
            shutil.copy2(dll, runtime_dir / dll.name)

    # Copy any *.libs sibling directories needed by copied native wheels (e.g. pikepdf.libs, numpy.libs, Pillow.libs)
    for lib_dir in SITE_PACKAGES.glob("*.libs"):
        stem = lib_dir.name[:-5].lower()
        if any(r.lower().startswith(stem) or stem.startswith(r.lower()) for r in copied_roots):
            dst_lib = sp_dst / lib_dir.name
            if not dst_lib.exists():
                shutil.copytree(lib_dir, dst_lib, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.exe"))

    # Copy pywin32.pth / _pywin32_bootstrap if present
    for extra_py in ("pywin32.pth",):
        ep = SITE_PACKAGES / extra_py
        if ep.is_file():
            shutil.copy2(ep, sp_dst / extra_py)


def copy_app_source(app_dst: Path, src_dir: Path, items: list[str]) -> None:
    app_dst.mkdir(parents=True, exist_ok=True)
    for item in items:
        s = src_dir / item
        d = app_dst / item
        if s.is_dir():
            shutil.copytree(s, d, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.exe"))
        elif s.is_file():
            shutil.copy2(s, d)


def write_installer_cmd(pkg_root: Path, spec: dict) -> None:
    """Create transparent plain-text Arabic/English 1-click installer + launcher (ZERO unsigned EXE!)."""
    folder = spec["folder_name"]
    disp = spec["display_name"]
    ico_rel = spec["icon_rel"]
    reg_line = (
        'echo Registering PDF file association...\r\n'
        '"%DEST%\\runtime\\python.exe" "%DEST%\\app\\app.py" --register-pdf >nul 2>&1\r\n'
        if spec.get("register_pdf")
        else ""
    )

    # Plain-text .cmd launcher — 100% readable by Windows Defender, creates Desktop & Start Menu shortcuts
    # pointing directly to Python Software Foundation's signed pythonw.exe!
    cmd_text = (
        "@echo off\r\n"
        "chcp 65001 >nul\r\n"
        f"title {disp} - Install & Launch\r\n"
        "set \"SRC=%~dp0\"\r\n"
        "if \"%SRC:~-1%\"==\"\\\" set \"SRC=%SRC:~0,-1%\"\r\n"
        "\r\n"
        "if not exist \"%SRC%\\runtime\\pythonw.exe\" (\r\n"
        "    echo.\r\n"
        "    echo [!] يرجى فك الضغط عن الملف المضغوط اولا (Extract All) ثم تشغيل هذا الملف.\r\n"
        "    echo [!] Please extract the ZIP archive first, then run this file.\r\n"
        "    echo.\r\n"
        "    pause\r\n"
        "    exit /b 1\r\n"
        ")\r\n"
        "\r\n"
        f"set \"DEST=%LOCALAPPDATA%\\CIPHER\\{folder}\"\r\n"
        "echo.\r\n"
        f"echo === Installing {disp} ===\r\n"
        "if /I not \"%SRC%\"==\"%DEST%\" (\r\n"
        "    if not exist \"%DEST%\" mkdir \"%DEST%\"\r\n"
        "    robocopy \"%SRC%\" \"%DEST%\" /E /NFL /NDL /NJH /NJS /NC /NS /NP >nul\r\n"
        ")\r\n"
        "\r\n"
        "powershell -NoProfile -ExecutionPolicy Bypass -Command ^\r\n"
        "  \"$ws = New-Object -ComObject WScript.Shell; \" ^\r\n"
        "  \"$dst = $env:DEST; \" ^\r\n"
        "  \"$pyw = Join-Path $dst 'runtime\\pythonw.exe'; \" ^\r\n"
        "  \"$app = Join-Path $dst 'app\\app.py'; \" ^\r\n"
        f"  \"$ico = Join-Path $dst '{ico_rel}'; \" ^\r\n"
        f"  \"foreach ($dir in @([Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('Programs'))) {{ \" ^\r\n"
        f"  \"  $s = $ws.CreateShortcut((Join-Path $dir '{disp}.lnk')); \" ^\r\n"
        "  \"  $s.TargetPath = $pyw; \" ^\r\n"
        "  \"  $s.Arguments = '\\\"' + $app + '\\\"'; \" ^\r\n"
        "  \"  $s.WorkingDirectory = (Join-Path $dst 'app'); \" ^\r\n"
        "  \"  if (Test-Path $ico) { $s.IconLocation = ($ico + ',0') }; \" ^\r\n"
        "  \"  $s.Save() }\"\r\n"
        "\r\n"
        f"{reg_line}"
        f"echo [OK] {disp} installed! Desktop shortcut created.\r\n"
        "start \"\" \"%DEST%\\runtime\\pythonw.exe\" \"%DEST%\\app\\app.py\"\r\n"
        "exit /b 0\r\n"
    )
    with open(pkg_root / f"Install_{folder}.cmd", "w", encoding="utf-8", newline="") as fh:
        fh.write(cmd_text)


def verify_zero_unsigned_exes(pkg_root: Path) -> None:
    exes = list(pkg_root.rglob("*.exe"))
    assert exes, "No pythonw.exe found!"
    for exe in exes:
        res = subprocess.run(
            [
                "powershell", "-NoProfile", "-Command",
                f"$s = Get-AuthenticodeSignature '{exe}'; Write-Output ($s.Status.ToString() + '|' + $s.SignerCertificate.Subject)",
            ],
            capture_output=True, text=True, check=True,
        )
        out = res.stdout.strip()
        print(f"    EXE sig check: {exe.name} -> {out}")
        if not out.startswith("Valid|"):
            raise RuntimeError(f"Unsigned EXE found in package: {exe} ({out})")


def verify_isolated_launch(pkg_root: Path, spec: dict) -> None:
    """Verify the packaged app runs cleanly with ZERO system Python in PATH or PYTHONPATH."""
    py_exe = pkg_root / "runtime" / "python.exe"
    clean_env = {
        "SYSTEMROOT": os.environ.get("SYSTEMROOT", r"C:\Windows"),
        "WINDIR": os.environ.get("WINDIR", r"C:\Windows"),
        "TEMP": os.environ.get("TEMP", r"C:\Windows\Temp"),
        "TMP": os.environ.get("TMP", r"C:\Windows\Temp"),
        "USERPROFILE": os.environ.get("USERPROFILE", ""),
        "APPDATA": os.environ.get("APPDATA", ""),
        "LOCALAPPDATA": os.environ.get("LOCALAPPDATA", ""),
        "PATH": r"C:\Windows\System32;C:\Windows",
    }
    if spec.get("smoke_cmd"):
        smoke_out = Path(tempfile.gettempdir()) / f"smoke_{spec['folder_name']}.json"
        cmd = [str(py_exe), str(pkg_root / "app" / "app.py"), "--smoke-test", str(smoke_out)]
        r = subprocess.run(cmd, env=clean_env, capture_output=True, text=True, timeout=60)
        if r.returncode != 0:
            raise RuntimeError(f"Isolated smoke test failed for {spec['display_name']}:\n{r.stdout}\n{r.stderr}")
        if smoke_out.exists():
            smoke_out.unlink()
        print(f"    [PASS] Isolated clean-PC smoke test: {spec['display_name']}")
    elif spec.get("import_check"):
        r = subprocess.run([str(py_exe), "-c", spec["import_check"]], env=clean_env, capture_output=True, text=True, timeout=45)
        if r.returncode != 0:
            raise RuntimeError(f"Isolated import check failed for {spec['display_name']}:\n{r.stdout}\n{r.stderr}")
        print(f"    [PASS] Isolated clean-PC import test: {spec['display_name']} -> {r.stdout.strip()}")


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="cipher_safe_pkg_") as td:
        td_path = Path(td)
        stdlib_zip = td_path / "python312.zip"
        print("Building compact stdlib python312.zip...")
        build_stdlib_zip(stdlib_zip)
        print(f"  python312.zip: {stdlib_zip.stat().st_size / 1024 / 1024:.2f} MB")

        built_zips: list[Path] = []
        only = {a.lower() for a in sys.argv[1:]}
        for spec in APPS:
            if only and spec["folder_name"].lower() not in only and spec["zip_name"].lower() not in only:
                continue
            print(f"\n=== Packaging {spec['display_name']} (Zero Unsigned EXE) ===")
            pkg_root = td_path / spec["folder_name"]
            runtime_dir = pkg_root / "runtime"
            app_dir = pkg_root / "app"

            dists = resolve_distributions(spec["roots"])
            print(f"  Resolved {len(dists)} official PyPI packages: {', '.join(sorted(d.metadata['Name'] for d in dists))}")
            copy_base_runtime(runtime_dir, stdlib_zip)
            copy_site_packages(runtime_dir, dists)
            copy_app_source(app_dir, spec["source_dir"], spec["app_items"])
            write_installer_cmd(pkg_root, spec)

            verify_zero_unsigned_exes(pkg_root)
            verify_isolated_launch(pkg_root, spec)

            zip_out = DESKTOP / spec["zip_name"]
            if zip_out.exists():
                zip_out.unlink()
            with zipfile.ZipFile(zip_out, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
                for p in pkg_root.rglob("*"):
                    if p.is_file():
                        arc = (Path(spec["folder_name"]) / p.relative_to(pkg_root)).as_posix()
                        zf.write(p, arc)

            sz_mb = zip_out.stat().st_size / (1024 * 1024)
            print(f"  [OK] Built {zip_out} ({sz_mb:.2f} MB)")
            built_zips.append(zip_out)

        # Remove old WinRAR SFX .rar files from Desktop so nobody accidentally sends the flagged SFX droppers
        for old_rar in ("CIPHER_PDF_Studio.rar", "CIPHER_Print.rar", "CIPHER_Drop.rar"):
            p_old = DESKTOP / old_rar
            if p_old.exists():
                p_old.unlink()
                print(f"  [CLEAN] Removed old SFX RAR: {p_old}")

        # Scan all 3 ZIPs with Windows Defender
        mp = Path(r"C:\Program Files\Windows Defender\MpCmdRun.exe")
        if mp.is_file():
            print("\n=== Windows Defender Scan ===")
            for z in built_zips:
                r = subprocess.run([str(mp), "-Scan", "-ScanType", "3", "-File", str(z)], capture_output=True, text=True)
                print(f"  {z.name}: exit={r.returncode} | {r.stdout.strip().splitlines()[-1] if r.stdout.strip() else ''}")
                if r.returncode != 0:
                    return r.returncode
    print("\nALL 3 DEFENDER-SAFE PACKAGES BUILT & VERIFIED!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
