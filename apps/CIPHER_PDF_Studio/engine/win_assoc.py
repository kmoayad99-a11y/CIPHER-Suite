"""Windows per-user (HKCU) PDF file association and Default Apps registration helpers."""

from __future__ import annotations

import ctypes
import os
import sys
from typing import Dict, Optional

PROG_ID = "PrintShopPDFStudio.PDF"
APP_NAME = "PrintShop PDF Studio"
APP_DESC = "قارئ ومونتاج PDF للمطابع — PrintShop PDF Studio"
CAP_SUBKEY = r"Software\PrintShopPDFStudio\Capabilities"
USER_CHOICE_SUBKEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\.pdf\UserChoice"

_SHCNE_ASSOCCHANGED = 0x08000000
_SHCNF_IDLIST = 0x0000


def resolve_app_exe_path(explicit_exe: Optional[str] = None) -> Optional[str]:
    """Return an existing standalone PrintShop PDF Studio.exe path, or None if unavailable."""
    if explicit_exe:
        cand = os.path.abspath(explicit_exe)
        if os.path.isfile(cand):
            return cand
    if getattr(sys, "frozen", False):
        exe = os.path.abspath(sys.executable)
        if os.path.isfile(exe):
            return exe
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    onedir_exe = os.path.join(root, "dist", APP_NAME, f"{APP_NAME}.exe")
    if os.path.isfile(onedir_exe):
        return os.path.abspath(onedir_exe)
    dist_exe = os.path.join(root, "dist", f"{APP_NAME}.exe")
    if os.path.isfile(dist_exe):
        return os.path.abspath(dist_exe)
    return None


def _notify_shell_assoc_changed() -> None:
    try:
        ctypes.windll.shell32.SHChangeNotify(_SHCNE_ASSOCCHANGED, _SHCNF_IDLIST, None, None)
    except Exception:
        pass


def _reg_set(root_key, subkey: str, name: str, reg_type: int, value) -> None:
    import winreg

    with winreg.CreateKeyEx(root_key, subkey, 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, name, 0, reg_type, value)


def _reg_delete_value_if_exists(root_key, subkey: str, name: str) -> None:
    import winreg

    try:
        with winreg.OpenKey(root_key, subkey, 0, winreg.KEY_SET_VALUE) as key:
            try:
                winreg.DeleteValue(key, name)
            except FileNotFoundError:
                pass
    except FileNotFoundError:
        pass


def register_pdf_association(exe_path: Optional[str] = None) -> Dict:
    """Register HKCU ProgID, OpenWithProgids, Applications, and Capabilities for .pdf."""
    if os.name != "nt":
        return {"ok": False, "error": "التسجيل متاح على نظام Windows فقط."}

    exe = resolve_app_exe_path(exe_path)
    app_script = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app.py")
    use_pythonw = False
    if not exe and os.path.isfile(app_script):
        py_cand = os.path.abspath(sys.executable)
        pyw_cand = os.path.join(os.path.dirname(py_cand), "pythonw.exe")
        exe = pyw_cand if os.path.isfile(pyw_cand) else py_cand
        use_pythonw = True
    if not exe:
        return {"ok": False, "error": f"لم يتم العثور على ملف {APP_NAME}.exe للتسجيل."}

    import winreg

    hkcu = winreg.HKEY_CURRENT_USER
    exe_name = os.path.basename(exe)
    exe_dir = os.path.dirname(exe)
    app_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ico_candidates = [
        os.path.join(exe_dir, "_internal", "assets", "app_icon.ico"),
        os.path.join(exe_dir, "assets", "app_icon.ico"),
        os.path.join(app_root, "assets", "app_icon.ico"),
    ]
    ico_file = next((p for p in ico_candidates if os.path.isfile(p)), "")
    icon_val = ico_file if ico_file else f'"{exe}",0'
    cmd_val = f'"{exe}" "{app_script}" "%1"' if use_pythonw else f'"{exe}" "%1"'

    # 1. ProgID definition
    _reg_set(hkcu, rf"Software\Classes\{PROG_ID}", "", winreg.REG_SZ, "PrintShop PDF Studio Document")
    _reg_set(hkcu, rf"Software\Classes\{PROG_ID}", "FriendlyTypeName", winreg.REG_SZ, "مستند PDF — PrintShop PDF Studio")
    _reg_set(hkcu, rf"Software\Classes\{PROG_ID}\DefaultIcon", "", winreg.REG_SZ, icon_val)
    _reg_set(hkcu, rf"Software\Classes\{PROG_ID}\shell\open", "", winreg.REG_SZ, f"فتح بواسطة {APP_NAME}")
    _reg_set(hkcu, rf"Software\Classes\{PROG_ID}\shell\open", "FriendlyAppName", winreg.REG_SZ, APP_NAME)
    _reg_set(hkcu, rf"Software\Classes\{PROG_ID}\shell\open", "Icon", winreg.REG_SZ, icon_val)
    _reg_set(hkcu, rf"Software\Classes\{PROG_ID}\shell\open\command", "", winreg.REG_SZ, cmd_val)

    # 2. Extension OpenWithProgids
    _reg_set(hkcu, r"Software\Classes\.pdf\OpenWithProgids", PROG_ID, winreg.REG_NONE, b"")

    # 3. Applications\<exe_name> (required for "Open with -> Choose another app on this PC")
    app_key = rf"Software\Classes\Applications\{exe_name}"
    _reg_delete_value_if_exists(hkcu, app_key, "NoOpenWith")
    _reg_set(hkcu, app_key, "FriendlyAppName", winreg.REG_SZ, APP_NAME)
    _reg_set(hkcu, rf"{app_key}\DefaultIcon", "", winreg.REG_SZ, icon_val)
    _reg_set(hkcu, rf"{app_key}\SupportedTypes", ".pdf", winreg.REG_SZ, "")
    _reg_set(hkcu, rf"{app_key}\shell\open", "FriendlyAppName", winreg.REG_SZ, APP_NAME)
    _reg_set(hkcu, rf"{app_key}\shell\open\command", "", winreg.REG_SZ, cmd_val)

    # 4. Default Apps / Capabilities & RegisteredApplications
    _reg_set(hkcu, CAP_SUBKEY, "ApplicationName", winreg.REG_SZ, APP_NAME)
    _reg_set(hkcu, CAP_SUBKEY, "ApplicationDescription", winreg.REG_SZ, APP_DESC)
    _reg_set(hkcu, CAP_SUBKEY, "ApplicationIcon", winreg.REG_SZ, icon_val)
    _reg_set(hkcu, rf"{CAP_SUBKEY}\FileAssociations", ".pdf", winreg.REG_SZ, PROG_ID)
    _reg_set(hkcu, r"Software\RegisteredApplications", APP_NAME, winreg.REG_SZ, CAP_SUBKEY)

    # 5. Per-user App Paths
    app_paths_key = rf"Software\Microsoft\Windows\CurrentVersion\App Paths\{exe_name}"
    _reg_set(hkcu, app_paths_key, "", winreg.REG_SZ, exe)
    _reg_set(hkcu, app_paths_key, "Path", winreg.REG_SZ, os.path.dirname(exe))

    _notify_shell_assoc_changed()
    return {
        "ok": True,
        "exe_path": exe,
        "exe_name": exe_name,
        "prog_id": PROG_ID,
    }


def _read_reg_str(root_key, subkey: str, name: str = "") -> str:
    import winreg

    try:
        with winreg.OpenKey(root_key, subkey, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, name)
            return str(val or "")
    except Exception:
        return ""


def get_pdf_association_status(exe_path: Optional[str] = None) -> Dict:
    """Return whether PrintShop PDF Studio is registered and currently set as Windows default for .pdf."""
    if os.name != "nt":
        return {"registered": False, "is_default": False, "prog_id": PROG_ID, "exe_path": None}

    import winreg

    hkcu = winreg.HKEY_CURRENT_USER
    exe = resolve_app_exe_path(exe_path)
    cap_prog = _read_reg_str(hkcu, rf"{CAP_SUBKEY}\FileAssociations", ".pdf")
    cmd_val = _read_reg_str(hkcu, rf"Software\Classes\{PROG_ID}\shell\open\command", "")
    user_choice = _read_reg_str(hkcu, USER_CHOICE_SUBKEY, "ProgId")
    registered = (cap_prog == PROG_ID) and bool(cmd_val)
    return {
        "registered": registered,
        "is_default": user_choice == PROG_ID,
        "current_default_prog_id": user_choice,
        "prog_id": PROG_ID,
        "exe_path": exe,
        "command": cmd_val,
    }


def open_windows_default_apps_ui(exe_path: Optional[str] = None, open_settings: bool = True) -> Dict:
    """Ensure registry entries exist and optionally open Windows Default Apps settings for PrintShop PDF Studio."""
    reg = register_pdf_association(exe_path)
    if not reg.get("ok"):
        return reg

    settings_opened = False
    if open_settings and os.name == "nt":
        try:
            os.startfile("ms-settings:defaultapps?registeredAppUser=PrintShop%20PDF%20Studio")
            settings_opened = True
        except Exception:
            try:
                os.startfile("ms-settings:defaultapps")
                settings_opened = True
            except Exception:
                settings_opened = False

    status = get_pdf_association_status(reg.get("exe_path"))
    return {
        "ok": True,
        "settings_opened": settings_opened,
        **status,
    }
