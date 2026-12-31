"""Lightweight, zero-dependency GitHub auto-updater for CIPHER desktop apps.

Works with Defender-safe installs (`<root>/runtime/pythonw.exe` + `<root>/app/`).
Never overwrites the developer workspace (requires sibling `runtime/pythonw.exe`).
Verifies SHA-256 before staging/applying updates; fails silently when offline.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from urllib.request import Request, urlopen


def _parse_ver(v: str) -> tuple[int, ...]:
    parts: list[int] = []
    for tok in str(v or "0").strip().lstrip("vV").split("."):
        try:
            parts.append(int(tok))
        except ValueError:
            parts.append(0)
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


def _is_installed_copy(app_dir: str) -> bool:
    if getattr(sys, "frozen", False):
        return False
    if os.path.exists(os.path.join(app_dir, ".no_autoupdate")):
        return False
    parent = os.path.dirname(os.path.abspath(app_dir))
    return os.path.isfile(os.path.join(parent, "runtime", "pythonw.exe"))


def _read_config(app_dir: str) -> dict | None:
    cfg_path = os.path.join(app_dir, "update_config.json")
    if not os.path.isfile(cfg_path):
        return None
    try:
        with open(cfg_path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if data.get("repo") and data.get("id") and data.get("version"):
            return data
    except Exception:
        pass
    return None


def _staging_dir(item_id: str) -> str:
    base = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
    return os.path.join(base, "CIPHER", "_staging", item_id)


def _copy_tree(src: str, dst: str) -> None:
    for root, _dirs, files in os.walk(src):
        rel = os.path.relpath(root, src)
        target_dir = dst if rel == "." else os.path.join(dst, rel)
        os.makedirs(target_dir, exist_ok=True)
        for fn in files:
            shutil.copy2(os.path.join(root, fn), os.path.join(target_dir, fn))


def apply_pending_update(app_dir: str) -> None:
    """Apply a previously downloaded & verified update before the app UI starts."""
    if not _is_installed_copy(app_dir):
        return
    cfg = _read_config(app_dir)
    if not cfg:
        return
    stage = _staging_dir(cfg["id"])
    flag = os.path.join(stage, ".ready")
    payload = os.path.join(stage, "payload")
    if not (os.path.isfile(flag) and os.path.isdir(payload)):
        return
    try:
        _copy_tree(payload, app_dir)
    except Exception:
        return
    try:
        shutil.rmtree(stage, ignore_errors=True)
    except Exception:
        pass


def _download_with_sha256(url: str, dest_path: str, timeout: int = 45) -> str:
    req = Request(url, headers={"User-Agent": "CIPHER-Updater/1.0"})
    h = hashlib.sha256()
    with urlopen(req, timeout=timeout) as resp, open(dest_path, "wb") as out:
        while True:
            chunk = resp.read(65536)
            if not chunk:
                break
            h.update(chunk)
            out.write(chunk)
    return h.hexdigest().lower()


def _prompt_and_relaunch(app_dir: str, app_name: str, new_ver: str, stage: str) -> None:
    try:
        import ctypes
        MB_YESNO = 0x04
        MB_ICONINFORMATION = 0x40
        MB_TOPMOST = 0x40000
        MB_RIGHT = 0x80000
        MB_RTLREADING = 0x100000
        IDYES = 6
        msg = (
            f"تم تحميل تحديث جديد لتطبيق {app_name} (الإصدار {new_ver}).\n\n"
            "هل تريد تثبيته وإعادة فتح التطبيق الآن؟\n"
            "(إذا اخترت لا، سيتم تطبيقه تلقائياً عند فتح التطبيق في المرة القادمة.)"
        )
        rc = ctypes.windll.user32.MessageBoxW(
            0, msg, f"تحديث {app_name}", MB_YESNO | MB_ICONINFORMATION | MB_TOPMOST | MB_RIGHT | MB_RTLREADING
        )
        if rc != IDYES:
            return
    except Exception:
        return

    parent = os.path.dirname(os.path.abspath(app_dir))
    pyw = os.path.join(parent, "runtime", "pythonw.exe")
    app_py = os.path.join(app_dir, "app.py")
    payload = os.path.join(stage, "payload")
    # Preserve any CLI file arguments (e.g. double-clicked PDF) across the update relaunch
    fwd_args = " ".join(f'"{a}"' for a in sys.argv[1:] if a and not str(a).startswith("--") and os.path.isfile(str(a)))
    launch_line = f'start "" "{pyw}" "{app_py}"' + (f" {fwd_args}" if fwd_args else "")
    cmd_path = os.path.join(tempfile.gettempdir(), f"cipher_apply_{os.getpid()}.cmd")
    script = (
        "@echo off\r\n"
        "chcp 65001 >nul\r\n"
        f"set PID={os.getpid()}\r\n"
        ":wait\r\n"
        "tasklist /FI \"PID eq %PID%\" 2>NUL | find /I \"%PID%\" >NUL\r\n"
        "if not errorlevel 1 (timeout /t 1 /nobreak >NUL & goto wait)\r\n"
        f"robocopy \"{payload}\" \"{app_dir}\" /E /IS /IT /NFL /NDL /NJH /NJS /NC /NS /NP >NUL\r\n"
        f"rmdir /S /Q \"{stage}\" 2>NUL\r\n"
        f"{launch_line}\r\n"
        "del /F /Q \"%~f0\" 2>NUL\r\n"
    )
    with open(cmd_path, "w", encoding="utf-8", newline="") as fh:
        fh.write(script)
    # Remove own instance.json before abrupt os._exit(0) so relaunched process starts cleanly
    try:
        inst_p = os.path.join(os.path.expanduser("~"), ".printshop_pdf_studio", "instance.json")
        if os.path.isfile(inst_p):
            with open(inst_p, "r", encoding="utf-8") as inf:
                if int(json.load(inf).get("pid") or -1) == os.getpid():
                    os.remove(inst_p)
    except Exception:
        pass
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
    subprocess.Popen(["cmd.exe", "/c", cmd_path], creationflags=flags, close_fds=True)
    os._exit(0)


def _check_worker(app_dir: str, delay_sec: float) -> None:
    if delay_sec > 0:
        time.sleep(delay_sec)
    cfg = _read_config(app_dir)
    if not cfg:
        return
    repo = cfg["repo"].strip().strip("/")
    item_id = cfg["id"].strip()
    local_ver = cfg["version"].strip()
    app_name = cfg.get("name") or item_id
    if (repo.startswith("<") or repo.startswith("OWNER/")) or "/" not in repo:
        return

    manifest_url = f"https://raw.githubusercontent.com/{repo}/main/manifest.json?t={int(time.time())}"
    try:
        req = Request(manifest_url, headers={"User-Agent": "CIPHER-Updater/1.0"})
        with urlopen(req, timeout=6) as resp:
            manifest = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return

    entry = (manifest.get("items") or {}).get(item_id)
    if not isinstance(entry, dict):
        return
    remote_ver = str(entry.get("version") or "").strip()
    dl_url = str(entry.get("update_url") or "").strip()
    expected_sha = str(entry.get("sha256") or "").strip().lower()
    if not remote_ver or not dl_url or _parse_ver(remote_ver) <= _parse_ver(local_ver):
        return

    stage = _staging_dir(item_id)
    try:
        if os.path.isdir(stage):
            shutil.rmtree(stage, ignore_errors=True)
        os.makedirs(stage, exist_ok=True)
        zip_path = os.path.join(stage, "update.zip")
        actual_sha = _download_with_sha256(dl_url, zip_path)
        if expected_sha and actual_sha != expected_sha:
            shutil.rmtree(stage, ignore_errors=True)
            return
        payload = os.path.join(stage, "payload")
        with zipfile.ZipFile(zip_path, "r") as zf:
            zf.extractall(payload)
        try:
            os.remove(zip_path)
        except OSError:
            pass
        if not os.path.isfile(os.path.join(payload, "app.py")):
            shutil.rmtree(stage, ignore_errors=True)
            return
        with open(os.path.join(stage, ".ready"), "w", encoding="utf-8") as fh:
            fh.write(remote_ver)
    except Exception:
        shutil.rmtree(stage, ignore_errors=True)
        return

    _prompt_and_relaunch(app_dir, app_name, remote_ver, stage)


def start_background_update_check(app_dir: str, delay_sec: float = 4.0) -> None:
    """Start a silent daemon thread checking GitHub for a newer version of this app."""
    if not _is_installed_copy(app_dir):
        return
    t = threading.Thread(target=_check_worker, args=(os.path.abspath(app_dir), delay_sec), daemon=True, name="CipherUpdater")
    t.start()
