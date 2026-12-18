"""Sync all 7 CIPHER projects into the clean `CIPHER-Suite` GitHub monorepo,
build tiny SHA-256-verified auto-update ZIPs + `manifest.json`, commit/push,
and upload a GitHub Release with `gh`.

Usage:
    python publish_release.py --version 1.0.0 --full-installers
    python publish_release.py --version 1.0.1                 # fast code-only update (~20s!)
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

IDE_ROOT = Path(r"c:\Users\Dell\Desktop\JFM\IDE")
REPO_DIR = IDE_ROOT / "CIPHER-Suite"
DESKTOP = Path(os.path.expanduser("~")) / "Desktop"
REPO_NAME = "CIPHER-Suite"

GH_EXE = shutil.which("gh") or r"C:\Program Files\GitHub CLI\gh.exe"
GIT_EXE = shutil.which("git") or r"C:\Program Files\Git\cmd\git.exe"

SKIP_DIRS = {"build", "dist", "__pycache__", ".venv", "venv", "node_modules", ".git", ".pytest_cache"}
SKIP_EXTS = {".pyc", ".pyo", ".spec", ".log"}

DESKTOP_APPS = [
    {
        "id": "cipher-pdf-studio",
        "name": "CIPHER PDF Studio",
        "src": "PrintShop_PDF_Studio",
        "repo_rel": "apps/CIPHER_PDF_Studio",
        "update_items": ["app.py", "server.py", "build_icon.py", "cipher_updater.py", "update_config.json", "engine", "web", "assets"],
        "installer_zip": "CIPHER_PDF_Studio.zip",
        "desc_ar": "قارئ ومونتاج الـ PDF الاحترافي والطباعة السريعة (كتيّبات، شيتات، مزامنة كانون وريكو، سحب وإفلات الصور)",
    },
    {
        "id": "cipher-print",
        "name": "CIPHER Print",
        "src": "BatchPrint",
        "repo_rel": "apps/CIPHER_Print",
        "update_items": ["app.py", "api.py", "cipher_updater.py", "update_config.json", "engine", "web", "assets"],
        "installer_zip": "CIPHER_Print.zip",
        "desc_ar": "الطباعة الجماعية السريعة (PDF، Word، Excel، PowerPoint، صور) بأمر موحّد ومعاينة وتدوير مستقل وتصفير تلقائي للكانون",
    },
    {
        "id": "cipher-drop",
        "name": "CIPHER Drop",
        "src": "CIPHER_Drop",
        "repo_rel": "apps/CIPHER_Drop",
        "update_items": ["app.py", "api.py", "cipher_updater.py", "update_config.json", "engine", "web", "assets"],
        "installer_zip": "CIPHER_Drop.zip",
        "desc_ar": "رف عائم بالسحب والإفلات لتحويل وضغط ودمج الملفات بسرعة",
    },
]

PLUGINS = [
    {
        "id": "plugin-print-tools",
        "name": "CIPHER Print Tools",
        "src": "Illustrator_Print_Tools",
        "repo_rel": "plugins/Illustrator_Print_Tools",
        "bundle_id": "com.printshop.tools",
        "update_items": ["CSXS", ".debug", "index.html", "css", "js", "jsx", "python", "assets", "update_config.json"],
        "desc_ar": "أدوات تجهيز الطباعة والمونتاج داخل Adobe Illustrator",
    },
    {
        "id": "plugin-qr-barcode",
        "name": "CIPHER QR & Barcode",
        "src": "Illustrator_Vector_QR_Barcode",
        "repo_rel": "plugins/Illustrator_Vector_QR_Barcode",
        "bundle_id": "com.printshop.qrbarcode",
        "update_items": ["CSXS", ".debug", "index.html", "css", "js", "jsx", "assets", "update_config.json"],
        "desc_ar": "توليد رموز QR وباركود فيكتور مباشرة داخل Adobe Illustrator",
    },
    {
        "id": "plugin-bulk-names",
        "name": "CIPHER Bulk Names",
        "src": "Illustrator_Easy_BulkNames",
        "repo_rel": "plugins/Illustrator_Easy_BulkNames",
        "bundle_id": "com.printshop.bulknames",
        "update_items": ["CSXS", ".debug", "index.html", "css", "js", "jsx", "assets", "update_config.json"],
        "desc_ar": "تبديل وتوليد الأسماء الجماعي للشهادات والبطاقات بضغطة زر",
    },
    {
        "id": "plugin-photo-fix",
        "name": "CIPHER Photo Fix",
        "src": "Illustrator_WhatsApp_PhotoFix",
        "repo_rel": "plugins/Illustrator_WhatsApp_PhotoFix",
        "bundle_id": "com.printshop.photofix",
        "update_items": ["CSXS", ".debug", "index.html", "css", "js", "jsx", "python", "assets", "update_config.json"],
        "desc_ar": "تحسين ومعالجة صور واتساب تلقائياً لتصبح جاهزة للطباعة",
    },
]


def run(cmd: list[str], cwd: Path | None = None, check: bool = True, capture: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=str(cwd) if cwd else None, check=check, text=True, capture_output=capture)


def detect_owner(explicit: str) -> str:
    if explicit:
        return explicit.strip()
    r = run([GH_EXE, "api", "user", "--jq", ".login"], capture=True)
    login = r.stdout.strip()
    if not login:
        raise RuntimeError("Could not detect GitHub username. Run: gh auth login")
    return login


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest().lower()


def _should_skip(p: Path) -> bool:
    if p.suffix.lower() in SKIP_EXTS:
        return True
    return any(part in SKIP_DIRS for part in p.parts)


def copy_clean_tree(src: Path, dst: Path) -> None:
    if dst.exists():
        shutil.rmtree(dst)
    for root, dirs, files in os.walk(src):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        rel = Path(root).relative_to(src)
        out_dir = dst / rel
        out_dir.mkdir(parents=True, exist_ok=True)
        for fn in files:
            fp = Path(root) / fn
            if fp.suffix.lower() in SKIP_EXTS:
                continue
            shutil.copy2(fp, out_dir / fn)


def zip_items(src_root: Path, items: list[str], out_zip: Path) -> None:
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    if out_zip.exists():
        out_zip.unlink()
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for item in items:
            p = src_root / item
            if p.is_file():
                zf.write(p, p.name)
            elif p.is_dir():
                for sub in p.rglob("*"):
                    if sub.is_file() and not _should_skip(sub.relative_to(src_root)):
                        zf.write(sub, sub.relative_to(src_root).as_posix())


def build_plugins_installer_zip(out_zip: Path) -> None:
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    if out_zip.exists():
        out_zip.unlink()
    install_cmd = (
        "@echo off\r\n"
        "chcp 65001 >nul\r\n"
        "title CIPHER Illustrator Plugins - Install All\r\n"
        "set \"SRC=%~dp0\"\r\n"
        "echo === تثبيت جميع إضافات CIPHER لبرنامج Adobe Illustrator ===\r\n"
    )
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for plug in PLUGINS:
            src_root = IDE_ROOT / plug["src"]
            folder = plug["src"]
            for item in plug["update_items"] + ["install.ps1", "install.bat", "README_AR.md"]:
                p = src_root / item
                if p.is_file():
                    zf.write(p, f"{folder}/{p.name}")
                elif p.is_dir():
                    for sub in p.rglob("*"):
                        if sub.is_file() and not _should_skip(sub.relative_to(src_root)):
                            zf.write(sub, f"{folder}/{sub.relative_to(src_root).as_posix()}")
            install_cmd += f"powershell -NoProfile -ExecutionPolicy Bypass -File \"%SRC%{folder}\\install.ps1\"\r\n"
        install_cmd += (
            "echo.\r\n"
            "echo [OK] تم تثبيت جميع الإضافات بنجاح! أعد تشغيل Adobe Illustrator.\r\n"
            "echo ستصلك التحديثات القادمة تلقائياً داخل الإضافات عند فتحها.\r\n"
            "pause\r\n"
        )
        zf.writestr("Install_All_CIPHER_Plugins.cmd", install_cmd.encode("utf-8"))


def update_plugin_manifest_version(src_root: Path, version: str) -> None:
    mf = src_root / "CSXS" / "manifest.xml"
    if not mf.is_file():
        return
    txt = mf.read_text(encoding="utf-8")
    txt = re.sub(r'ExtensionBundleVersion="[^"]+"', f'ExtensionBundleVersion="{version}"', txt)
    txt = re.sub(r'(<Extension\s+Id="[^"]+"\s+Version=")[^"]+(")', rf'\g<1>{version}\g<2>', txt)
    mf.write_text(txt, encoding="utf-8", newline="\n")


def write_readme(owner: str, version: str) -> None:
    rel_base = f"https://github.com/{owner}/{REPO_NAME}/releases/latest/download"
    app_rows = "\n".join(
        f"| **{a['name']}** | {a['desc_ar']} | [تحميل `{a['installer_zip']}`]({rel_base}/{a['installer_zip']}) |"
        for a in DESKTOP_APPS
    )
    plug_rows = "\n".join(
        f"| **{p['name']}** | {p['desc_ar']} | [`{p['repo_rel']}`]({p['repo_rel']}) |"
        for p in PLUGINS
    )
    readme = f"""# CIPHER Suite — مجموعة أدوات المطبعة والتصميم

الإصدار الحالي: **`v{version}`** — جميع التطبيقات والإضافات مرتبطة بـ **تحديث تلقائي مباشر من GitHub** (بدون الحاجة لإعادة التحميل اليدوي بعد التثبيت الأول).

---

## 1) تطبيقات سطح المكتب (Windows)

> جميع حزم التثبيت **خالية من أي ملف EXE غير موقّع** (تعمل بمحرك Python الموقّع رسمياً من Python Software Foundation) لتجنب الحذف الخاطئ من Windows Defender.

| التطبيق | الوصف | التحميل (التثبيت الأول) |
|---|---|---|
{app_rows}

### طريقة التثبيت (مرة واحدة فقط)
1. حمّل الملف المضغوط (`.zip`) المطلوب من الجدول أعلاه.
2. فك الضغط بالكامل (**Extract All**).
3. شغّل ملف **`Install_*.cmd`** — سينسخ التطبيق إلى `%LOCALAPPDATA%\\CIPHER` وينشئ اختصاراً على سطح المكتب وقائمة ابدأ.

---

## 2) إضافات Adobe Illustrator (CEP Plugins)

| الإضافة | الوصف | المجلد |
|---|---|---|
{plug_rows}

### تحميل وتثبيت جميع الإضافات بضغطة واحدة
1. حمّل [**`CIPHER_Illustrator_Plugins.zip`**]({rel_base}/CIPHER_Illustrator_Plugins.zip).
2. فك الضغط وشغّل **`Install_All_CIPHER_Plugins.cmd`**.
3. أعد تشغيل Adobe Illustrator وافتح الإضافات من: `Window > Extensions (legacy)`.

---

## 3) كيف يعمل التحديث التلقائي؟

- **في تطبيقات سطح المكتب (PDF Studio / Print / Drop):**
  - عند فتح التطبيق، يتحقق تلقائياً في الخلفية من ملف `manifest.json` على GitHub.
  - عند وجود إصدار جديد، يحمّل التحديث الصغير فقط (يتحقق من بصمة `SHA-256`) ويعرض رسالة لتثبيته وإعادة فتح التطبيق فوراً (أو يطبّقه تلقائياً في الفتحة التالية).
  - يعمل بدون إنترنت بسلاسة (يتجاهل الفحص بصمت).
- **في إضافات Adobe Illustrator:**
  - عند فتح أي إضافة داخل إليستريتور، تتحقق تلقائياً في الخلفية من `manifest.json`.
  - عند وجود إصدار جديد، تحمّله وتتحقق من `SHA-256` وتحدّث ملفاتها تلقائياً ثم تعرض شريطاً أخضر أعلى الإضافة مع زر **«إعادة تحميل»** (بدون الحاجة لإغلاق إليستريتور).

---

## 4) نشر تحديث جديد (للمطوّر)

```powershell
# نشر تحديث كود سريع (ينزل تلقائياً لجميع الأجهزة خلال ثوانٍ)
python publish_release.py --version 1.0.1

# نشر تحديث + إعادة بناء حزم التثبيت الكاملة على سطح المكتب وGitHub Releases
python publish_release.py --version 1.0.1 --full-installers
```
"""
    (REPO_DIR / "README.md").write_text(readme, encoding="utf-8", newline="\n")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--version", required=True, help="Release version, e.g. 1.0.0")
    ap.add_argument("--owner", default="", help="GitHub username/org (auto-detected via gh if omitted)")
    ap.add_argument("--full-installers", action="store_true", help="Rebuild & upload full Defender-safe ZIP installers")
    ap.add_argument("--no-push", action="store_true", help="Stage files & manifest only without git push / gh release")
    ap.add_argument("--notes", default="", help="Optional release notes")
    args = ap.parse_args()

    version = args.version.strip().lstrip("vV")
    tag = f"v{version}"
    owner = detect_owner(args.owner) if (not args.no_push or args.owner) else "OWNER"
    repo_slug = f"{owner}/{REPO_NAME}"
    print(f"=== Publishing {repo_slug} @ {tag} ===")

    # 1. Stamp update_config.json (+ CSXS/manifest.xml for plugins)
    for item in DESKTOP_APPS:
        src_root = IDE_ROOT / item["src"]
        cfg = {"repo": repo_slug, "id": item["id"], "name": item["name"], "version": version}
        (src_root / "update_config.json").write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    for plug in PLUGINS:
        src_root = IDE_ROOT / plug["src"]
        cfg = {"repo": repo_slug, "id": plug["id"], "name": plug["name"], "version": version}
        (src_root / "update_config.json").write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        update_plugin_manifest_version(src_root, version)

    # Also update locally installed CEP plugins in %APPDATA%
    for plug in PLUGINS:
        src_root = IDE_ROOT / plug["src"]
        run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(src_root / "install.ps1")])

    # 2. Rebuild full Defender-safe installers if requested
    if args.full_installers:
        print("\n=== Building full Defender-safe desktop installers ===")
        run([sys.executable, str(IDE_ROOT / "package_defender_safe.py")])

    # 3. Sync clean repo folder
    REPO_DIR.mkdir(parents=True, exist_ok=True)
    for item in DESKTOP_APPS + PLUGINS:
        copy_clean_tree(IDE_ROOT / item["src"], REPO_DIR / item["repo_rel"])

    tools_dir = REPO_DIR / "tools"
    tools_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(IDE_ROOT / "package_defender_safe.py", tools_dir / "package_defender_safe.py")
    shutil.copy2(IDE_ROOT / "publish_release.py", tools_dir / "publish_release.py")

    (REPO_DIR / ".gitignore").write_text(
        "__pycache__/\n*.py[cod]\n*.spec\n*.log\nbuild/\ndist/\n_release_assets/\n.venv/\nvenv/\nnode_modules/\n.DS_Store\nThumbs.db\n",
        encoding="utf-8",
        newline="\n",
    )

    # 4. Build tiny update ZIPs + all-in-one plugins installer ZIP + manifest.json
    assets_dir = REPO_DIR / "_release_assets"
    if assets_dir.exists():
        shutil.rmtree(assets_dir)
    assets_dir.mkdir(parents=True, exist_ok=True)

    manifest_items: dict[str, dict] = {}
    release_files: list[Path] = []

    for item in DESKTOP_APPS + PLUGINS:
        zname = f"update-{item['id']}.zip"
        zpath = assets_dir / zname
        zip_items(IDE_ROOT / item["src"], item["update_items"], zpath)
        sha = sha256_file(zpath)
        dl_url = f"https://github.com/{repo_slug}/releases/download/{tag}/{zname}"
        manifest_items[item["id"]] = {
            "name": item["name"],
            "version": version,
            "update_url": dl_url,
            "sha256": sha,
            "size_bytes": zpath.stat().st_size,
        }
        release_files.append(zpath)
        print(f"  [ZIP] {zname} ({zpath.stat().st_size / 1024:.1f} KB) sha256={sha[:12]}...")

    plug_bundle = assets_dir / "CIPHER_Illustrator_Plugins.zip"
    build_plugins_installer_zip(plug_bundle)
    shutil.copy2(plug_bundle, DESKTOP / "CIPHER_Illustrator_Plugins.zip")
    release_files.append(plug_bundle)
    print(f"  [ZIP] CIPHER_Illustrator_Plugins.zip ({plug_bundle.stat().st_size / 1024:.1f} KB)")

    if args.full_installers:
        for app in DESKTOP_APPS:
            z = DESKTOP / app["installer_zip"]
            if z.is_file():
                release_files.append(z)
                print(f"  [INSTALLER] {z.name} ({z.stat().st_size / 1024 / 1024:.2f} MB)")

    manifest = {
        "repo": repo_slug,
        "release": tag,
        "updated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "items": manifest_items,
    }
    (REPO_DIR / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    write_readme(owner, version)

    if args.no_push:
        print("\n[OK] Staged cleanly (--no-push).")
        return 0

    # 5. Init / commit / push git repo
    if not (REPO_DIR / ".git").is_dir():
        run([GIT_EXE, "init", "-b", "main"], cwd=REPO_DIR)
        run([GIT_EXE, "config", "user.name", "Moayad"], cwd=REPO_DIR)
        run([GIT_EXE, "config", "user.email", "kmoayad99@gmail.com"], cwd=REPO_DIR)

    # Ensure GitHub repo exists (public)
    chk = run([GH_EXE, "repo", "view", repo_slug], check=False, capture=True)
    if chk.returncode != 0:
        print(f"\n=== Creating public GitHub repo: {repo_slug} ===")
        run([
            GH_EXE, "repo", "create", repo_slug,
            "--public",
            "--description", "CIPHER Suite — Printshop PDF Studio, BatchPrint, Drop & Adobe Illustrator CEP Plugins with auto-update",
        ])

    remote_url = f"https://github.com/{repo_slug}.git"
    rem = run([GIT_EXE, "remote"], cwd=REPO_DIR, capture=True).stdout.split()
    if "origin" not in rem:
        run([GIT_EXE, "remote", "add", "origin", remote_url], cwd=REPO_DIR)
    else:
        run([GIT_EXE, "remote", "set-url", "origin", remote_url], cwd=REPO_DIR)

    run([GH_EXE, "auth", "setup-git"], check=False)
    run([GIT_EXE, "add", "-A"], cwd=REPO_DIR)
    st = run([GIT_EXE, "status", "--porcelain"], cwd=REPO_DIR, capture=True).stdout.strip()
    if st:
        run([GIT_EXE, "commit", "-m", f"Release {tag}"], cwd=REPO_DIR)
    run([GIT_EXE, "push", "-u", "origin", "main"], cwd=REPO_DIR)

    # 6. Create or replace GitHub Release
    notes = args.notes or f"CIPHER Suite {tag} — تحديث التطبيقات والإضافات."
    ex = run([GH_EXE, "release", "view", tag, "--repo", repo_slug], check=False, capture=True)
    if ex.returncode == 0:
        run([GH_EXE, "release", "upload", tag, "--repo", repo_slug, "--clobber"] + [str(f) for f in release_files])
    else:
        run([
            GH_EXE, "release", "create", tag,
            "--repo", repo_slug,
            "--title", f"CIPHER Suite {tag}",
            "--notes", notes,
        ] + [str(f) for f in release_files])

    print(f"\n[DONE] Published https://github.com/{repo_slug}/releases/tag/{tag}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
