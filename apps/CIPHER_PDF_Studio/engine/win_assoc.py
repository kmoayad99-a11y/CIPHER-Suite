"""Windows per-user (HKCU) PDF file association and Default Apps registration helpers."""

from __future__ import annotations

import ctypes
import hashlib
import os
import shutil
import subprocess
import sys
from typing import Dict, Optional

PROG_ID = "PrintShopPDFStudio.PDF"
APP_NAME = "PrintShop PDF Studio"
APP_DISPLAY_NAME = "CIPHER PDF Studio"
APP_USER_MODEL_ID = "CIPHER.PDFStudio"
APP_DESC = "قارئ ومونتاج PDF للمطابع — PrintShop PDF Studio"
CAP_SUBKEY = r"Software\PrintShopPDFStudio\Capabilities"
USER_CHOICE_SUBKEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\.pdf\UserChoice"
USER_CHOICE_LATEST_SUBKEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\.pdf\UserChoiceLatest\ProgId"
LEGACY_APP_EXE_NAMES = ("CIPHER PDF Studio.exe", "PrintShop PDF Studio.exe")

THUMB_CLSID = "{7F9B3A12-5C4E-4D89-B2E1-C1F3E7A90D42}"
THUMB_SHELLEX_GUID = "{e357fccd-a995-4576-b01f-234630154e96}"
THUMB_ASSEMBLY = "CipherPdfThumb, Version=1.0.0.0, Culture=neutral, PublicKeyToken=null"
THUMB_CLASS = "CipherPdfThumb.PdfThumbnailHandler"

_SHCNE_ASSOCCHANGED = 0x08000000
_SHCNF_IDLIST = 0x0000


def resolve_app_exe_path(explicit_exe: Optional[str] = None) -> Optional[str]:
    """Return an existing standalone CIPHER/PrintShop PDF Studio.exe path, or None if unavailable."""
    if explicit_exe:
        cand = os.path.abspath(explicit_exe)
        if os.path.isfile(cand):
            return cand
    if getattr(sys, "frozen", False):
        exe = os.path.abspath(sys.executable)
        if os.path.isfile(exe):
            return exe
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for folder_name in ("CIPHER PDF Studio", APP_NAME):
        onedir_exe = os.path.join(root, "dist", folder_name, f"{folder_name}.exe")
        if os.path.isfile(onedir_exe):
            return os.path.abspath(onedir_exe)
        dist_exe = os.path.join(root, "dist", f"{folder_name}.exe")
        if os.path.isfile(dist_exe):
            return os.path.abspath(dist_exe)
    return None


def _notify_shell_assoc_changed(refresh_cache: bool = False) -> None:
    try:
        ctypes.windll.shell32.SHChangeNotify(_SHCNE_ASSOCCHANGED, _SHCNF_IDLIST, None, None)
    except Exception:
        pass
    if refresh_cache and os.name == "nt":
        try:
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            subprocess.Popen(["ie4uinit.exe", "-show"], creationflags=flags, close_fds=True)
        except Exception:
            pass


def _get_shell_ext_dir() -> str:
    local_app = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    shell_dir = os.path.join(local_app, "CIPHER", "ShellExt")
    os.makedirs(shell_dir, exist_ok=True)
    return shell_dir


def _grant_shell_ext_acl(shell_dir: str) -> None:
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.run(
            ["icacls", shell_dir, "/grant", "*S-1-15-2-1:(OI)(CI)RX"],
            capture_output=True, timeout=8, creationflags=flags,
        )
    except Exception:
        pass


def _install_permanent_app_icon(exe_path: Optional[str] = None) -> str:
    """Copy app_icon.ico into %LOCALAPPDATA%\\CIPHER\\ShellExt\\cipher_pdf.ico and return '\"path\",0'."""
    app_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ico_candidates = []
    if getattr(sys, "frozen", False):
        ed = os.path.dirname(os.path.abspath(sys.executable))
        ico_candidates.extend([
            os.path.join(ed, "_internal", "assets", "app_icon.ico"),
            os.path.join(ed, "assets", "app_icon.ico"),
        ])
    if exe_path:
        ed2 = os.path.dirname(os.path.abspath(exe_path))
        ico_candidates.extend([
            os.path.join(ed2, "_internal", "assets", "app_icon.ico"),
            os.path.join(ed2, "assets", "app_icon.ico"),
        ])
    ico_candidates.append(os.path.join(app_root, "assets", "app_icon.ico"))
    src_ico = next((os.path.abspath(p) for p in ico_candidates if os.path.isfile(p)), "")
    if not src_ico:
        return ""
    try:
        shell_dir = _get_shell_ext_dir()
        dst_ico = os.path.join(shell_dir, "cipher_pdf.ico")
        if (not os.path.isfile(dst_ico)) or _file_sha8(src_ico) != _file_sha8(dst_ico):
            tmp_ico = dst_ico + ".tmp"
            shutil.copy2(src_ico, tmp_ico)
            os.replace(tmp_ico, dst_ico)
        return f'"{os.path.abspath(dst_ico)}",0'
    except Exception:
        return f'"{src_ico}",0'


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
    perm_icon = _install_permanent_app_icon(exe)
    icon_val = perm_icon if perm_icon else f'"{exe}",0'
    cmd_val = f'"{exe}" "{app_script}" "%1"' if use_pythonw else f'"{exe}" "%1"'

    # 1. ProgID definition
    _reg_set(hkcu, rf"Software\Classes\{PROG_ID}", "", winreg.REG_SZ, "CIPHER PDF Studio Document")
    _reg_set(hkcu, rf"Software\Classes\{PROG_ID}", "FriendlyTypeName", winreg.REG_SZ, f"مستند PDF — {APP_DISPLAY_NAME}")
    _reg_set(hkcu, rf"Software\Classes\{PROG_ID}\DefaultIcon", "", winreg.REG_SZ, icon_val)
    _reg_set(hkcu, rf"Software\Classes\{PROG_ID}\shell\open", "", winreg.REG_SZ, f"فتح بواسطة {APP_DISPLAY_NAME}")
    _reg_set(hkcu, rf"Software\Classes\{PROG_ID}\shell\open", "FriendlyAppName", winreg.REG_SZ, APP_DISPLAY_NAME)
    _reg_set(hkcu, rf"Software\Classes\{PROG_ID}\shell\open", "Icon", winreg.REG_SZ, icon_val)
    _reg_delete_value_if_exists(hkcu, rf"Software\Classes\{PROG_ID}\shell\open\command", "DelegateExecute")
    _reg_set(hkcu, rf"Software\Classes\{PROG_ID}\shell\open\command", "", winreg.REG_SZ, cmd_val)

    # 2. Extension OpenWithProgids
    _reg_set(hkcu, r"Software\Classes\.pdf\OpenWithProgids", PROG_ID, winreg.REG_NONE, b"")

    # 3. Applications\<exe_name> (required for "Open with -> Choose another app on this PC")
    app_key = rf"Software\Classes\Applications\{exe_name}"
    _reg_delete_value_if_exists(hkcu, app_key, "NoOpenWith")
    _reg_set(hkcu, app_key, "FriendlyAppName", winreg.REG_SZ, APP_DISPLAY_NAME)
    _reg_set(hkcu, rf"{app_key}\DefaultIcon", "", winreg.REG_SZ, icon_val)
    _reg_set(hkcu, rf"{app_key}\SupportedTypes", ".pdf", winreg.REG_SZ, "")
    _reg_set(hkcu, rf"{app_key}\shell\open", "FriendlyAppName", winreg.REG_SZ, APP_DISPLAY_NAME)
    _reg_delete_value_if_exists(hkcu, rf"{app_key}\shell\open\command", "DelegateExecute")
    _reg_set(hkcu, rf"{app_key}\shell\open\command", "", winreg.REG_SZ, cmd_val)

    # 4. Default Apps / Capabilities & RegisteredApplications
    _reg_set(hkcu, CAP_SUBKEY, "ApplicationName", winreg.REG_SZ, APP_DISPLAY_NAME)
    _reg_set(hkcu, CAP_SUBKEY, "ApplicationDescription", winreg.REG_SZ, APP_DESC)
    _reg_set(hkcu, CAP_SUBKEY, "ApplicationIcon", winreg.REG_SZ, icon_val)
    _reg_set(hkcu, rf"{CAP_SUBKEY}\FileAssociations", ".pdf", winreg.REG_SZ, PROG_ID)
    _reg_set(hkcu, r"Software\RegisteredApplications", APP_NAME, winreg.REG_SZ, CAP_SUBKEY)

    # 5. Per-user App Paths
    app_paths_key = rf"Software\Microsoft\Windows\CurrentVersion\App Paths\{exe_name}"
    _reg_set(hkcu, app_paths_key, "", winreg.REG_SZ, exe)
    _reg_set(hkcu, app_paths_key, "Path", winreg.REG_SZ, os.path.dirname(exe))

    # 6. Register Windows Explorer PDF Thumbnail Preview Handler (Page 1 + CIPHER PRO seal)
    thumb_res = register_pdf_thumbnail_handler(exe_path=exe, notify=False)
    aumid_res = ensure_shortcuts_aumid()

    _notify_shell_assoc_changed(refresh_cache=True)
    return {
        "ok": True,
        "exe_path": exe,
        "exe_name": exe_name,
        "prog_id": PROG_ID,
        "thumbnail_handler": thumb_res,
        "shortcuts_aumid": aumid_res,
    }


def _resolve_relaunch_and_icon(exe_path: Optional[str] = None) -> tuple[str, str, str]:
    """Return `(relaunch_command, icon_resource_unquoted, raw_ico_path)` for taskbar pinning."""
    exe = resolve_app_exe_path(exe_path)
    app_script = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app.py")
    if exe:
        relaunch_cmd = f'"{exe}"'
    elif os.path.isfile(app_script):
        py_cand = os.path.abspath(sys.executable)
        pyw_cand = os.path.join(os.path.dirname(py_cand), "pythonw.exe")
        py_bin = pyw_cand if os.path.isfile(pyw_cand) else py_cand
        relaunch_cmd = f'"{py_bin}" "{app_script}"'
    else:
        relaunch_cmd = ""

    perm_icon = _install_permanent_app_icon(exe)
    raw_ico = ""
    if perm_icon:
        # perm_icon is '"C:\...\cipher_pdf.ico",0' -> strip quotes for RelaunchIconResource & LoadImageW
        path_part = perm_icon.rsplit(",", 1)[0].strip().strip('"')
        if os.path.isfile(path_part):
            raw_ico = path_part
            icon_res = f"{raw_ico},0"
        else:
            icon_res = perm_icon.replace('"', "")
    elif exe:
        icon_res = f"{exe},0"
    else:
        icon_res = ""
    return relaunch_cmd, icon_res, raw_ico


def stamp_shortcut_aumid(lnk_path: str, aumid: str = APP_USER_MODEL_ID) -> bool:
    """Stamp System.AppUserModel.ID onto an existing .lnk shortcut so Windows groups the running app under it."""
    if os.name != "nt" or not lnk_path or not os.path.isfile(lnk_path):
        return False
    co_inited = False
    sl = pf = ps = None
    try:
        import pythoncom
        from win32com.propsys import propsys, pscon
        from win32com.shell import shell

        try:
            pythoncom.CoInitialize()
            co_inited = True
        except Exception:
            co_inited = False

        sl = pythoncom.CoCreateInstance(
            shell.CLSID_ShellLink, None, pythoncom.CLSCTX_INPROC_SERVER, shell.IID_IShellLink
        )
        pf = sl.QueryInterface(pythoncom.IID_IPersistFile)
        pf.Load(os.path.abspath(lnk_path), 0x00000002)  # STGM_READWRITE
        ps = sl.QueryInterface(propsys.IID_IPropertyStore)
        try:
            cur_val = ps.GetValue(pscon.PKEY_AppUserModel_ID).GetValue()
        except Exception:
            cur_val = None
        if cur_val == aumid:
            return False
        ps.SetValue(pscon.PKEY_AppUserModel_ID, propsys.PROPVARIANTType(aumid))
        ps.Commit()
        abs_lnk = os.path.abspath(lnk_path)
        pf.Save(abs_lnk, True)
        try:
            ctypes.windll.shell32.SHChangeNotify(0x00002000, 0x0005, ctypes.c_wchar_p(abs_lnk), None)
        except Exception:
            pass
        return True
    except Exception:
        return False
    finally:
        ps = pf = sl = None
        if co_inited:
            try:
                import pythoncom
                pythoncom.CoUninitialize()
            except Exception:
                pass


def ensure_shortcuts_aumid() -> Dict:
    """Stamp our AppUserModelID onto Desktop, Start Menu, and already-pinned Taskbar CIPHER PDF Studio shortcuts."""
    if os.name != "nt":
        return {"ok": False, "updated": []}
    home = os.path.expanduser("~")
    appdata = os.environ.get("APPDATA") or ""
    candidates = [
        os.path.join(home, "Desktop", f"{APP_DISPLAY_NAME}.lnk"),
        os.path.join(home, "OneDrive", "Desktop", f"{APP_DISPLAY_NAME}.lnk"),
    ]
    if appdata:
        candidates.extend([
            os.path.join(appdata, "Microsoft", "Windows", "Start Menu", "Programs", f"{APP_DISPLAY_NAME}.lnk"),
            os.path.join(appdata, "Microsoft", "Internet Explorer", "Quick Launch", "User Pinned", "TaskBar", f"{APP_DISPLAY_NAME}.lnk"),
        ])
    updated = []
    seen = set()
    for p in candidates:
        norm = os.path.normcase(os.path.abspath(p))
        if norm in seen or not os.path.isfile(p):
            continue
        seen.add(norm)
        if stamp_shortcut_aumid(p, APP_USER_MODEL_ID):
            updated.append(p)
    return {"ok": True, "updated": updated}


def stamp_window_taskbar_identity(hwnd: int, exe_path: Optional[str] = None) -> bool:
    """Bind the running Edge --app HWND to CIPHER PDF Studio's AUMID, icon & relaunch command for proper taskbar pinning."""
    if os.name != "nt" or not hwnd:
        return False
    co_inited = False
    store = tb = None
    try:
        import pythoncom
        from win32com.propsys import propsys, pscon

        try:
            pythoncom.CoInitialize()
            co_inited = True
        except Exception:
            co_inited = False

        relaunch_cmd, icon_res, raw_ico = _resolve_relaunch_and_icon(exe_path)
        if not relaunch_cmd:
            return False

        store = propsys.SHGetPropertyStoreForWindow(int(hwnd), propsys.IID_IPropertyStore)
        try:
            cur_id = store.GetValue(pscon.PKEY_AppUserModel_ID).GetValue()
            cur_cmd = store.GetValue(pscon.PKEY_AppUserModel_RelaunchCommand).GetValue()
        except Exception:
            cur_id, cur_cmd = None, None
        if cur_id == APP_USER_MODEL_ID and cur_cmd == relaunch_cmd:
            return True

        store.SetValue(pscon.PKEY_AppUserModel_ID, propsys.PROPVARIANTType(APP_USER_MODEL_ID))
        store.SetValue(pscon.PKEY_AppUserModel_RelaunchCommand, propsys.PROPVARIANTType(relaunch_cmd))
        if icon_res:
            store.SetValue(pscon.PKEY_AppUserModel_RelaunchIconResource, propsys.PROPVARIANTType(icon_res))
        store.SetValue(pscon.PKEY_AppUserModel_RelaunchDisplayNameResource, propsys.PROPVARIANTType(APP_DISPLAY_NAME))
        store.Commit()

        if raw_ico and os.path.isfile(raw_ico):
            try:
                from ctypes import wintypes

                user32 = ctypes.windll.user32
                user32.LoadImageW.argtypes = [
                    wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
                    ctypes.c_int, ctypes.c_int, wintypes.UINT,
                ]
                user32.LoadImageW.restype = wintypes.HANDLE
                user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
                user32.SendMessageW.restype = ctypes.c_ssize_t
                IMAGE_ICON = 1
                LR_LOADFROMFILE = 0x0010
                WM_SETICON = 0x0080
                h_big = user32.LoadImageW(None, raw_ico, IMAGE_ICON, 48, 48, LR_LOADFROMFILE)
                h_small = user32.LoadImageW(None, raw_ico, IMAGE_ICON, 16, 16, LR_LOADFROMFILE)
                if h_big:
                    user32.SendMessageW(int(hwnd), WM_SETICON, 1, int(h_big))
                if h_small:
                    user32.SendMessageW(int(hwnd), WM_SETICON, 0, int(h_small))
            except Exception:
                pass

        # Force Windows Taskbar to re-read our new AUMID & Relaunch properties and regroup under the pinned icon
        try:
            from win32com.shell import shell

            tb = pythoncom.CoCreateInstance(
                shell.CLSID_TaskbarList, None, pythoncom.CLSCTX_INPROC_SERVER, shell.IID_ITaskbarList
            )
            tb.HrInit()
            tb.DeleteTab(int(hwnd))
            tb.AddTab(int(hwnd))
            if int(ctypes.windll.user32.GetForegroundWindow()) == int(hwnd):
                tb.ActivateTab(int(hwnd))
        except Exception:
            pass
        return True
    except Exception:
        return False
    finally:
        tb = store = None
        if co_inited:
            try:
                import pythoncom
                pythoncom.CoUninitialize()
            except Exception:
                pass


def _get_pdf_user_choice_prog_ids() -> list[str]:
    import winreg

    hkcu = winreg.HKEY_CURRENT_USER
    out: list[str] = []
    for subkey in (USER_CHOICE_LATEST_SUBKEY, USER_CHOICE_SUBKEY):
        pid = _read_reg_str(hkcu, subkey, "ProgId").strip()
        if pid and pid.lower() not in {x.lower() for x in out}:
            out.append(pid)
    return out


def _extract_cmd_exe_path(cmd: str) -> str:
    s = (cmd or "").strip()
    if not s:
        return ""
    if s.startswith('"'):
        end = s.find('"', 1)
        return s[1:end] if end > 1 else ""
    return s.split()[0]


def ensure_pdf_open_command() -> Dict:
    """Ensure our HKCU shell open commands always pass '"%1"' and point to this live installation."""
    if os.name != "nt":
        return {"ok": False, "changed": False}
    try:
        import winreg

        exe = resolve_app_exe_path(None)
        app_script = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app.py")
        use_pythonw = False
        if not exe and os.path.isfile(app_script):
            py_cand = os.path.abspath(sys.executable)
            pyw_cand = os.path.join(os.path.dirname(py_cand), "pythonw.exe")
            exe = pyw_cand if os.path.isfile(pyw_cand) else py_cand
            use_pythonw = True
        if not exe:
            return {"ok": False, "changed": False}

        want_cmd = f'"{exe}" "{app_script}" "%1"' if use_pythonw else f'"{exe}" "%1"'
        hkcu = winreg.HKEY_CURRENT_USER
        exe_name = os.path.basename(exe)
        changed = False

        # If base ProgID or Default Apps registration is missing, run full registration first
        prog_cmd_key = rf"Software\Classes\{PROG_ID}\shell\open\command"
        cur_prog_cmd = _read_reg_str(hkcu, prog_cmd_key, "")
        cap_prog = _read_reg_str(hkcu, rf"{CAP_SUBKEY}\FileAssociations", ".pdf")
        if (not cur_prog_cmd) or (cap_prog != PROG_ID):
            register_pdf_association(None if use_pythonw else exe)
            cur_prog_cmd = _read_reg_str(hkcu, prog_cmd_key, "")
            changed = True

        # Repair PrintShopPDFStudio.PDF command if stale or missing "%1"
        if cur_prog_cmd != want_cmd:
            _reg_delete_value_if_exists(hkcu, prog_cmd_key, "DelegateExecute")
            _reg_set(hkcu, prog_cmd_key, "", winreg.REG_SZ, want_cmd)
            changed = True

        user_choices = _get_pdf_user_choice_prog_ids()
        uc_lows = {u.lower() for u in user_choices}

        # Repair Applications\<exe_name> whenever it belongs to our app OR Windows UserChoice points to it
        app_key = rf"Software\Classes\Applications\{exe_name}"
        app_cmd_key = rf"{app_key}\shell\open\command"
        cur_app_cmd = _read_reg_str(hkcu, app_cmd_key, "")
        is_our_app_cmd = (
            not cur_app_cmd
            or "app.py" in cur_app_cmd.lower()
            or "cipher" in cur_app_cmd.lower()
            or "printshop" in cur_app_cmd.lower()
            or f"applications\\{exe_name.lower()}" in uc_lows
        )
        if is_our_app_cmd and cur_app_cmd != want_cmd:
            _reg_delete_value_if_exists(hkcu, app_key, "NoOpenWith")
            _reg_delete_value_if_exists(hkcu, app_cmd_key, "DelegateExecute")
            _reg_set(hkcu, app_key, "FriendlyAppName", winreg.REG_SZ, APP_DISPLAY_NAME)
            _reg_set(hkcu, rf"{app_key}\SupportedTypes", ".pdf", winreg.REG_SZ, "")
            _reg_set(hkcu, app_cmd_key, "", winreg.REG_SZ, want_cmd)
            changed = True

        # Repair any active UserChoice ProgID that belongs to us (e.g. user migrated from .exe to Defender-safe ZIP)
        for uc in user_choices:
            if not _is_our_prog_id(uc):
                continue
            uc_cmd_key = rf"Software\Classes\{uc}\shell\open\command"
            cur_uc_cmd = _read_reg_str(hkcu, uc_cmd_key, "")
            if cur_uc_cmd != want_cmd:
                _reg_delete_value_if_exists(hkcu, rf"Software\Classes\{uc}", "NoOpenWith")
                _reg_delete_value_if_exists(hkcu, uc_cmd_key, "DelegateExecute")
                _reg_set(hkcu, uc_cmd_key, "", winreg.REG_SZ, want_cmd)
                changed = True

        # If a team PC had a legacy .exe Applications key whose EXE was removed, redirect it to this live install
        for legacy_exe in LEGACY_APP_EXE_NAMES:
            if legacy_exe.lower() == exe_name.lower():
                continue
            leg_cmd_key = rf"Software\Classes\Applications\{legacy_exe}\shell\open\command"
            cur_leg_cmd = _read_reg_str(hkcu, leg_cmd_key, "")
            if cur_leg_cmd and cur_leg_cmd != want_cmd:
                leg_target = _extract_cmd_exe_path(cur_leg_cmd)
                if (not leg_target) or (not os.path.isfile(leg_target)):
                    _reg_delete_value_if_exists(hkcu, leg_cmd_key, "DelegateExecute")
                    _reg_set(hkcu, leg_cmd_key, "", winreg.REG_SZ, want_cmd)
                    changed = True

        if changed:
            _notify_shell_assoc_changed(refresh_cache=False)
        return {"ok": True, "changed": changed, "command": want_cmd}
    except Exception as exc:
        return {"ok": False, "changed": False, "error": str(exc)}


def _find_bundled_thumb_dll(exe_path: Optional[str] = None) -> str:
    app_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    candidates = []
    if getattr(sys, "frozen", False):
        exe_dir = os.path.dirname(os.path.abspath(sys.executable))
        candidates.extend([
            os.path.join(exe_dir, "_internal", "assets", "CipherPdfThumb.dll"),
            os.path.join(exe_dir, "assets", "CipherPdfThumb.dll"),
        ])
    if exe_path:
        ed = os.path.dirname(os.path.abspath(exe_path))
        candidates.extend([
            os.path.join(ed, "_internal", "assets", "CipherPdfThumb.dll"),
            os.path.join(ed, "assets", "CipherPdfThumb.dll"),
        ])
    candidates.append(os.path.join(app_root, "assets", "CipherPdfThumb.dll"))
    for p in candidates:
        if os.path.isfile(p):
            return os.path.abspath(p)
    return ""


def _compile_thumb_dll_fallback(out_dll: str) -> bool:
    """Compile CipherPdfThumb.cs using Windows' built-in .NET 4 csc.exe if prebuilt DLL is absent."""
    app_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    src_cs = os.path.join(app_root, "shell_ext", "CipherPdfThumb.cs")
    logo_png = os.path.join(app_root, "assets", "cipher_logo_dark.png")
    net_dir = r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319"
    csc = os.path.join(net_dir, "csc.exe")
    winmeta = r"C:\Windows\System32\WinMetadata"
    if not (os.path.isfile(src_cs) and os.path.isfile(logo_png) and os.path.isfile(csc)):
        return False
    cmd = [
        csc, "/nologo", "/target:library", "/platform:x64", "/optimize+",
        f"/out:{out_dll}",
        f"/r:{net_dir}\\System.dll",
        f"/r:{net_dir}\\System.Drawing.dll",
        f"/r:{net_dir}\\System.Runtime.dll",
        f"/r:{net_dir}\\System.Runtime.WindowsRuntime.dll",
        f"/r:{winmeta}\\Windows.Data.winmd",
        f"/r:{winmeta}\\Windows.Graphics.winmd",
        f"/r:{winmeta}\\Windows.Storage.winmd",
        f"/r:{winmeta}\\Windows.Foundation.winmd",
        f"/resource:{logo_png},cipher_logo_dark.png",
        src_cs,
    ]
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=30, creationflags=flags)
    return r.returncode == 0 and os.path.isfile(out_dll)


def _file_sha8(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()[:8]


def _reg_value_exists(root_key, subkey: str, name: str) -> bool:
    import winreg

    try:
        with winreg.OpenKey(root_key, subkey, 0, winreg.KEY_READ) as key:
            winreg.QueryValueEx(key, name)
            return True
    except Exception:
        return False


def _is_our_prog_id(prog_id: str) -> bool:
    low = (prog_id or "").strip().lower()
    if not low:
        return False
    return any(tok in low for tok in ("printshoppdfstudio", "cipher", "pythonw.exe", "python.exe"))


def register_pdf_thumbnail_handler(exe_path: Optional[str] = None, notify: bool = True) -> Dict:
    """Install & register the isolated per-user (HKCU) Windows Explorer PDF thumbnail handler & icons."""
    if os.name != "nt":
        return {"ok": False, "error": "Windows only"}

    try:
        import winreg

        shell_dir = _get_shell_ext_dir()

        src_dll = _find_bundled_thumb_dll(exe_path)
        if not src_dll:
            fallback_dll = os.path.join(shell_dir, "CipherPdfThumb_local.dll")
            if _compile_thumb_dll_fallback(fallback_dll):
                src_dll = fallback_dll
        if not src_dll or not os.path.isfile(src_dll):
            return {"ok": False, "error": "CipherPdfThumb.dll not found"}

        # Hash-versioned filename avoids Explorer file-lock errors during auto-updates
        sha8 = _file_sha8(src_dll)
        dst_dll = os.path.join(shell_dir, f"CipherPdfThumb_{sha8}.dll")
        if not os.path.isfile(dst_dll):
            tmp_dll = dst_dll + ".tmp"
            shutil.copy2(src_dll, tmp_dll)
            os.replace(tmp_dll, dst_dll)

        # Clean older unused DLL versions best-effort (skip any currently held by dllhost/Explorer)
        for fn in os.listdir(shell_dir):
            if fn.lower().startswith("cipherpdfthumb") and fn.lower().endswith(".dll"):
                fp = os.path.join(shell_dir, fn)
                if os.path.normcase(fp) != os.path.normcase(dst_dll):
                    try:
                        os.remove(fp)
                    except OSError:
                        pass

        icon_val = _install_permanent_app_icon(exe_path)
        _grant_shell_ext_acl(shell_dir)

        hkcu = winreg.HKEY_CURRENT_USER
        codebase = "file:///" + os.path.abspath(dst_dll).replace("\\", "/")
        clsid_key = rf"Software\Classes\CLSID\{THUMB_CLSID}"
        inproc_key = rf"{clsid_key}\InprocServer32"

        user_choice = _read_reg_str(hkcu, USER_CHOICE_SUBKEY, "ProgId").strip()
        running_via_pythonw = (not getattr(sys, "frozen", False)) and (
            os.path.basename(sys.executable).lower() in ("pythonw.exe", "python.exe")
        )

        # Attach thumbnail provider + empty TypeOverlay to our ProgID, .pdf, SystemFileAssociations, pythonw, & UserChoice
        shell_targets = [
            rf"Software\Classes\{PROG_ID}",
            r"Software\Classes\.pdf",
            r"Software\Classes\SystemFileAssociations\.pdf",
        ]
        if running_via_pythonw or _read_reg_str(hkcu, r"Software\Classes\Applications\pythonw.exe", "FriendlyAppName"):
            shell_targets.append(r"Software\Classes\Applications\pythonw.exe")
        if user_choice:
            uc_key = rf"Software\Classes\{user_choice}"
            if uc_key.lower() not in {t.lower() for t in shell_targets}:
                shell_targets.append(uc_key)

        icon_targets = [
            rf"Software\Classes\{PROG_ID}",
            r"Software\Classes\.pdf",
            r"Software\Classes\SystemFileAssociations\.pdf",
        ]
        if running_via_pythonw or _read_reg_str(hkcu, r"Software\Classes\Applications\pythonw.exe", "FriendlyAppName"):
            icon_targets.append(r"Software\Classes\Applications\pythonw.exe")
        if user_choice and _is_our_prog_id(user_choice):
            uc_key = rf"Software\Classes\{user_choice}"
            if uc_key.lower() not in {t.lower() for t in icon_targets}:
                icon_targets.append(uc_key)

        already_current = (
            _read_reg_str(hkcu, inproc_key, "CodeBase").lower() == codebase.lower()
            and _read_reg_str(hkcu, inproc_key, "Assembly") == THUMB_ASSEMBLY
            and _read_reg_str(hkcu, inproc_key, "ThreadingModel") == "Free"
            and (not _reg_value_exists(hkcu, clsid_key, "DisableProcessIsolation"))
            and all(
                _read_reg_str(hkcu, rf"{bk}\ShellEx\{THUMB_SHELLEX_GUID}", "") == THUMB_CLSID
                and _reg_value_exists(hkcu, bk, "TypeOverlay")
                and _read_reg_str(hkcu, bk, "TypeOverlay") == ""
                for bk in shell_targets
            )
            and (
                (not icon_val)
                or all(_read_reg_str(hkcu, rf"{ik}\DefaultIcon", "") == icon_val for ik in icon_targets)
            )
        )
        if already_current:
            return {"ok": True, "changed": False, "dll_path": dst_dll, "clsid": THUMB_CLSID}

        _reg_set(hkcu, clsid_key, "", winreg.REG_SZ, "CIPHER PDF Studio Thumbnail Handler")
        # Run safely out-of-process in Windows' isolated dllhost.exe surrogate (never in explorer.exe)
        _reg_delete_value_if_exists(hkcu, clsid_key, "DisableProcessIsolation")
        _reg_set(hkcu, inproc_key, "", winreg.REG_SZ, "mscoree.dll")
        # Pure MTA avoids COM STA re-entrancy inside dllhost.exe when Explorer extracts many thumbnails concurrently
        _reg_set(hkcu, inproc_key, "ThreadingModel", winreg.REG_SZ, "Free")
        _reg_set(hkcu, inproc_key, "Class", winreg.REG_SZ, THUMB_CLASS)
        _reg_set(hkcu, inproc_key, "Assembly", winreg.REG_SZ, THUMB_ASSEMBLY)
        _reg_set(hkcu, inproc_key, "RuntimeVersion", winreg.REG_SZ, "v4.0.30319")
        _reg_set(hkcu, inproc_key, "CodeBase", winreg.REG_SZ, codebase)

        for base_key in shell_targets:
            _reg_set(hkcu, rf"{base_key}\ShellEx\{THUMB_SHELLEX_GUID}", "", winreg.REG_SZ, THUMB_CLSID)
            # Suppress Explorer's default app overlay (which would stamp pythonw.exe's icon over our CP seal!)
            _reg_set(hkcu, base_key, "TypeOverlay", winreg.REG_SZ, "")
            _reg_set(hkcu, base_key, "Treatment", winreg.REG_DWORD, 0)

        if icon_val:
            for ik in icon_targets:
                _reg_set(hkcu, rf"{ik}\DefaultIcon", "", winreg.REG_SZ, icon_val)
                if _read_reg_str(hkcu, rf"{ik}\shell\open\command", ""):
                    _reg_set(hkcu, rf"{ik}\shell\open", "Icon", winreg.REG_SZ, icon_val)
            _reg_set(hkcu, rf"Software\Classes\{PROG_ID}\Application", "ApplicationName", winreg.REG_SZ, APP_DISPLAY_NAME)
            _reg_set(hkcu, rf"Software\Classes\{PROG_ID}\Application", "ApplicationIcon", winreg.REG_SZ, icon_val)
            if _read_reg_str(hkcu, CAP_SUBKEY, "ApplicationName"):
                _reg_set(hkcu, CAP_SUBKEY, "ApplicationIcon", winreg.REG_SZ, icon_val)

        if notify:
            _notify_shell_assoc_changed(refresh_cache=True)
        return {"ok": True, "changed": True, "dll_path": dst_dll, "clsid": THUMB_CLSID, "icon": icon_val}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def ensure_pdf_thumbnail_handler() -> Dict:
    """Fast idempotent startup check so auto-updated installations immediately activate Explorer PDF previews."""
    return register_pdf_thumbnail_handler(notify=True)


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
    user_choices = _get_pdf_user_choice_prog_ids()
    user_choice = user_choices[0] if user_choices else ""
    registered = (cap_prog == PROG_ID) and bool(cmd_val)
    return {
        "registered": registered,
        "is_default": any(_is_our_prog_id(u) for u in user_choices),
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
