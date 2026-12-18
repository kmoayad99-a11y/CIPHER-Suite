"""Windows native hooks & shell integration for CIPHER Drop:
- Mouse-Shake-While-Dragging detector (Dropover-style!) via lightweight Win32 polling/hook
- Global Hotkey listener (Alt+Space & Ctrl+Shift+D) via RegisterHotKey
- Native Windows Clipboard CF_HDROP file copy (paste straight into WhatsApp/Office/Explorer with Ctrl+V!)
- Native Windows File Drag-Out helper via Shell / OLE
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import struct
import threading
import time
from typing import Callable


user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.GetAsyncKeyState.restype = ctypes.c_short


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


VK_LBUTTON = 0x01
VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12  # Alt key
VK_LSHIFT = 0xA0
VK_RSHIFT = 0xA1
VK_LCONTROL = 0xA2
VK_RCONTROL = 0xA3
VK_LMENU = 0xA4
VK_RMENU = 0xA5
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
VK_D = 0x44
VK_SPACE = 0x20


def _is_key_down(vk: int) -> bool:
    return bool(user32.GetAsyncKeyState(vk) & 0x8000)


def _is_alt_down() -> bool:
    return _is_key_down(VK_MENU) or _is_key_down(VK_LMENU) or _is_key_down(VK_RMENU)


def _is_shift_down() -> bool:
    return _is_key_down(VK_SHIFT) or _is_key_down(VK_LSHIFT) or _is_key_down(VK_RSHIFT)


def _is_ctrl_down() -> bool:
    return _is_key_down(VK_CONTROL) or _is_key_down(VK_LCONTROL) or _is_key_down(VK_RCONTROL)


def _is_drag_modifier_down(mode: str) -> bool:
    m = (mode or "any").lower()
    if m == "off":
        return False
    if m == "alt":
        return _is_alt_down()
    if m == "shift":
        return _is_shift_down()
    if m == "ctrl":
        return _is_ctrl_down()
    if m == "any":
        return _is_alt_down() or _is_shift_down() or _is_ctrl_down()
    return False


GA_ROOT = 2
SWC_DESKTOP = 8
SWFO_NEEDDISPATCH = 1
_EXPLORER_ROOT_CLASSES = {"CabinetWClass", "ExploreWClass"}
_DESKTOP_ROOT_CLASSES = {"Progman", "WorkerW"}


def _get_window_class(hwnd: int) -> str:
    if not hwnd:
        return ""
    buf = ctypes.create_unicode_buffer(128)
    n = user32.GetClassNameW(hwnd, buf, 128)
    return buf.value if n > 0 else ""


def _find_shell_file_view_ancestors(hwnd: int, root_hwnd: int) -> tuple[bool, int]:
    """Return (is_inside_file_view, shell_tab_hwnd).

    Ensures the drag started inside the actual Desktop or File Explorer file list
    (SHELLDLL_DefView) — NOT on the Explorer titlebar, address bar, ribbon, tabs, or scrollbar!
    """
    if not hwnd or hwnd == root_hwnd:
        return False, 0
    if _get_window_class(hwnd) == "ScrollBar":
        return False, 0

    in_defview = False
    tab_hwnd = 0
    cur = hwnd
    for _ in range(16):
        if not cur:
            break
        cls = _get_window_class(cur)
        if cls == "SHELLDLL_DefView":
            in_defview = True
        elif cls == "ShellTabWindowClass" and not tab_hwnd:
            tab_hwnd = cur
        if cur == root_hwnd:
            break
        nxt = int(user32.GetParent(cur) or 0)
        if not nxt or nxt == cur:
            break
        cur = nxt
    return in_defview, tab_hwnd


def _get_drag_selected_paths(drag_start_x: int, drag_start_y: int) -> list[str] | None:
    """Return the exact Windows file path(s) currently selected when a drag starts in Desktop or File Explorer.

    Returns:
      - None if the drag did NOT start inside Windows File Explorer or Desktop file view
        (e.g. dragging an app window, Explorer titlebar, browser tab, Illustrator layer, or UI control).
      - list[str] of selected paths if started on Desktop or File Explorer file view
        (empty list if dragging empty space).
    """
    try:
        hwnd = int(user32.WindowFromPoint(POINT(int(drag_start_x), int(drag_start_y))) or 0)
        if not hwnd:
            return None
        root_hwnd = int(user32.GetAncestor(hwnd, GA_ROOT) or hwnd)
        root_cls = _get_window_class(root_hwnd)
        if root_cls not in _EXPLORER_ROOT_CLASSES and root_cls not in _DESKTOP_ROOT_CLASSES:
            return None

        in_file_view, tab_hwnd = _find_shell_file_view_ancestors(hwnd, root_hwnd)
        if not in_file_view:
            return None

        import pythoncom
        import win32com.client

        shell = win32com.client.Dispatch("Shell.Application")
        wins = shell.Windows()
        paths: list[str] = []

        if root_cls in _DESKTOP_ROOT_CLASSES:
            v_empty = win32com.client.VARIANT(pythoncom.VT_EMPTY, None)
            desktop = wins.FindWindowSW(v_empty, v_empty, SWC_DESKTOP, 0, SWFO_NEEDDISPATCH)
            if desktop is not None:
                sel = desktop.Document.SelectedItems()
                for j in range(sel.Count):
                    p = str(sel.Item(j).Path or "")
                    if p:
                        paths.append(p)
            return paths

        # File Explorer (handles Windows 11 multi-tab Explorer precisely when ShellTabWindowClass is present)
        found_active_tab = False
        matched_tab_paths: list[str] = []
        fallback_paths: list[str] = []
        for i in range(wins.Count):
            w = wins.Item(i)
            if w is None:
                continue
            try:
                if int(w.HWND) != root_hwnd:
                    continue
                sel = w.Document.SelectedItems()
                cur_paths = [str(sel.Item(j).Path or "") for j in range(sel.Count) if str(sel.Item(j).Path or "")]
                if tab_hwnd:
                    try:
                        from win32com.shell import shell as win32shell

                        sp = w._oleobj_.QueryInterface(pythoncom.IID_IServiceProvider)
                        sb = sp.QueryService(win32shell.SID_STopLevelBrowser, win32shell.IID_IShellBrowser)
                        if int(sb.GetWindow()) == tab_hwnd:
                            found_active_tab = True
                            matched_tab_paths = cur_paths
                            break
                    except Exception:
                        pass
                fallback_paths.extend(cur_paths)
            except Exception:
                continue
        return matched_tab_paths if found_active_tab else fallback_paths
    except Exception:
        return None


def _has_supported_drag_file(drag_start_x: int, drag_start_y: int, supported_exts: frozenset[str] | set[str]) -> bool:
    """True ONLY when dragging at least one real file whose extension is supported by CIPHER Drop.

    Strictly ignores apps (.exe), shortcuts (.lnk/.url), folders, unsupported archives, and non-Explorer drags!
    """
    paths = _get_drag_selected_paths(drag_start_x, drag_start_y)
    if not paths:
        return False
    for p in paths:
        ext = os.path.splitext(p)[1].lower()
        if ext in supported_exts and os.path.isfile(p):
            return True
    return False


class MouseShakeDetector:
    """Dropover-style drag-summon detector supporting BOTH:
    1. macOS-style Modifier + Drag (e.g., hold Alt / Shift / Ctrl while dragging a supported file!)
    2. Shake-while-dragging (shake cursor left-right while holding left mouse button on a supported file).

    Strictly filters via Windows Shell so dragging apps (.exe), shortcuts (.lnk), folders, windows,
    or unsupported file types NEVER falsely triggers CIPHER Drop!
    """

    def __init__(
        self,
        on_shake: Callable[[int, int], None],
        enabled: bool = True,
        drag_modifier: str = "any",
        is_point_in_self: Callable[[int, int], bool] | None = None,
        supported_extensions: frozenset[str] | set[str] | None = None,
    ) -> None:
        self._on_shake = on_shake
        self.enabled = enabled
        self.drag_modifier = drag_modifier
        self._is_point_in_self = is_point_in_self
        self._supported_exts = frozenset(e.lower() for e in (supported_extensions or ()))
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_trigger = 0.0

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name="CipherDropMouseShake")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        try:
            import pythoncom

            pythoncom.CoInitialize()
            com_init = True
        except Exception:
            com_init = False

        pt = POINT()
        last_x: int | None = None
        last_dir = 0
        reversals: list[float] = []
        drag_start_x = 0
        drag_start_y = 0
        was_down = False
        moved_dist = 0.0
        triggered_this_drag = False
        started_in_self = False
        drag_is_supported: bool | None = None

        try:
            while not self._stop.is_set():
                time.sleep(0.014)
                mod_mode = (self.drag_modifier or "any").lower()
                if not self.enabled and mod_mode == "off":
                    was_down = False
                    reversals.clear()
                    triggered_this_drag = False
                    started_in_self = False
                    drag_is_supported = None
                    continue

                down = _is_key_down(VK_LBUTTON)
                if not down:
                    was_down = False
                    last_x = None
                    last_dir = 0
                    reversals.clear()
                    moved_dist = 0.0
                    triggered_this_drag = False
                    started_in_self = False
                    drag_is_supported = None
                    continue

                if not user32.GetCursorPos(ctypes.byref(pt)):
                    continue
                cx, cy = int(pt.x), int(pt.y)

                if not was_down:
                    was_down = True
                    last_x = cx
                    drag_start_x, drag_start_y = cx, cy
                    last_dir = 0
                    reversals.clear()
                    moved_dist = 0.0
                    triggered_this_drag = False
                    started_in_self = False
                    drag_is_supported = None
                    if self._is_point_in_self is not None:
                        try:
                            started_in_self = bool(self._is_point_in_self(cx, cy))
                        except Exception:
                            started_in_self = False
                    continue

                # Never interfere when user is dragging or clicking inside CIPHER Drop's own window!
                if started_in_self:
                    continue

                # Compute displacement from drag start so ordinary modifier+clicks NEVER trigger!
                dist_from_start = ((cx - drag_start_x) ** 2 + (cy - drag_start_y) ** 2) ** 0.5
                now = time.monotonic()

                def _check_supported_once() -> bool:
                    nonlocal drag_is_supported
                    if drag_is_supported is None:
                        if self._supported_exts:
                            drag_is_supported = _has_supported_drag_file(
                                drag_start_x, drag_start_y, self._supported_exts
                            )
                        else:
                            drag_is_supported = True
                    return drag_is_supported

                # 1. macOS Dropover-style Modifier + Drag trigger (Alt / Shift / Ctrl + Drag >= 18px)
                if (
                    not triggered_this_drag
                    and mod_mode != "off"
                    and dist_from_start >= 18.0
                    and _is_drag_modifier_down(mod_mode)
                    and (now - self._last_trigger) > 0.75
                ):
                    if not _check_supported_once():
                        triggered_this_drag = True
                        continue
                    self._last_trigger = now
                    triggered_this_drag = True
                    reversals.clear()
                    moved_dist = 0.0
                    try:
                        self._on_shake(cx, cy)
                    except Exception:
                        pass
                    continue

                # 2. Classic Dropover Mouse-Shake trigger
                if not self.enabled:
                    continue

                if last_x is None:
                    last_x = cx
                    continue

                dx = cx - last_x
                if abs(dx) < 14:
                    continue

                moved_dist += abs(dx)
                cur_dir = 1 if dx > 0 else -1
                last_x = cx

                if last_dir != 0 and cur_dir != last_dir:
                    reversals.append(now)
                    # Keep reversals within the last 520ms
                    reversals = [t for t in reversals if now - t <= 0.52]
                    # Require 3 quick horizontal direction flips + total travel >= 140px
                    if len(reversals) >= 3 and moved_dist >= 140.0 and (now - self._last_trigger) > 1.2:
                        if not _check_supported_once():
                            triggered_this_drag = True
                            reversals.clear()
                            moved_dist = 0.0
                            continue
                        self._last_trigger = now
                        triggered_this_drag = True
                        reversals.clear()
                        moved_dist = 0.0
                        try:
                            self._on_shake(cx, cy)
                        except Exception:
                            pass
                last_dir = cur_dir
        finally:
            if com_init:
                try:
                    import pythoncom

                    pythoncom.CoUninitialize()
                except Exception:
                    pass


class GlobalHotkeyListener:
    """Registers global Windows hotkeys (Ctrl+Shift+D, Alt+Shift+D, Alt+Shift+Space) to toggle CIPHER Drop shelf.

    Includes an automatic GetAsyncKeyState edge-trigger fallback if another app already claimed RegisterHotKey(Ctrl+Shift+D),
    so Ctrl+Shift+D ALWAYS works from the background!
    When the user is actively grabbing/dragging something (left mouse button down), strictly verifies
    that the grabbed item is a supported file extension before triggering.
    """

    def __init__(
        self,
        on_toggle: Callable[[], None],
        supported_extensions: frozenset[str] | set[str] | None = None,
    ) -> None:
        self._on_toggle = on_toggle
        self._supported_exts = frozenset(e.lower() for e in (supported_extensions or ()))
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._fallback_thread: threading.Thread | None = None
        self._tid: int = 0
        self._last_fire = 0.0

    def _fire_debounced(self) -> None:
        now = time.monotonic()
        if now - self._last_fire < 0.30:
            return
        # If user is actively holding/dragging something with LBUTTON, only trigger for supported files!
        if self._supported_exts and _is_key_down(VK_LBUTTON):
            cx, cy = get_cursor_pos()
            if not _has_supported_drag_file(cx, cy, self._supported_exts):
                return
        self._last_fire = now
        try:
            self._on_toggle()
        except Exception:
            pass

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name="CipherDropHotkeys")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._tid:
            try:
                user32.PostThreadMessageW(self._tid, 0x0012, 0, 0)  # WM_QUIT
            except Exception:
                pass

    def _run_fallback_poll(self) -> None:
        com_init = False
        try:
            import pythoncom

            pythoncom.CoInitialize()
            com_init = True
        except Exception:
            pass
        was_combo = False
        try:
            while not self._stop.is_set():
                time.sleep(0.025)
                combo = _is_ctrl_down() and _is_shift_down() and _is_key_down(VK_D) and (not _is_alt_down())
                if combo and not was_combo:
                    self._fire_debounced()
                was_combo = combo
        finally:
            if com_init:
                try:
                    import pythoncom

                    pythoncom.CoUninitialize()
                except Exception:
                    pass

    def _run(self) -> None:
        com_init = False
        try:
            import pythoncom

            pythoncom.CoInitialize()
            com_init = True
        except Exception:
            pass
        self._tid = kernel32.GetCurrentThreadId()
        # ID 1: Ctrl+Shift+D | ID 2: Alt+Shift+Space | ID 3: Alt+Shift+D
        reg1 = user32.RegisterHotKey(None, 1, MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT, VK_D)
        reg2 = user32.RegisterHotKey(None, 2, MOD_ALT | MOD_SHIFT | MOD_NOREPEAT, VK_SPACE)
        reg3 = user32.RegisterHotKey(None, 3, MOD_ALT | MOD_SHIFT | MOD_NOREPEAT, VK_D)
        if not reg1:
            self._fallback_thread = threading.Thread(
                target=self._run_fallback_poll, daemon=True, name="CipherDropHotkeyFallback"
            )
            self._fallback_thread.start()
        msg = wt.MSG()
        try:
            while not self._stop.is_set():
                ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret <= 0:
                    break
                if msg.message == WM_HOTKEY:
                    self._fire_debounced()
        finally:
            if reg1:
                user32.UnregisterHotKey(None, 1)
            if reg2:
                user32.UnregisterHotKey(None, 2)
            if reg3:
                user32.UnregisterHotKey(None, 3)
            if com_init:
                try:
                    import pythoncom

                    pythoncom.CoUninitialize()
                except Exception:
                    pass


def copy_files_to_clipboard(paths: list[str]) -> bool:
    """Copy actual Windows file objects (CF_HDROP) to Clipboard so Ctrl+V pastes them into WhatsApp, Explorer, Office, or Illustrator."""
    valid = [os.path.abspath(p) for p in paths if p and os.path.exists(p)]
    if not valid:
        return False
    import win32clipboard
    import win32con

    # DROPFILES struct: pFiles(DWORD=20), pt.x(LONG=0), pt.y(LONG=0), fNC(BOOL=0), fWide(BOOL=1)
    header = struct.pack("<IiiiI", 20, 0, 0, 0, 1)
    body = ("\0".join(valid) + "\0\0").encode("utf-16le")
    data = header + body

    win32clipboard.OpenClipboard()
    try:
        win32clipboard.EmptyClipboard()
        win32clipboard.SetClipboardData(win32con.CF_HDROP, data)
        return True
    finally:
        win32clipboard.CloseClipboard()


def get_cursor_pos() -> tuple[int, int]:
    pt = POINT()
    if user32.GetCursorPos(ctypes.byref(pt)):
        return int(pt.x), int(pt.y)
    return 400, 300


def get_screen_size() -> tuple[int, int]:
    return int(user32.GetSystemMetrics(0)), int(user32.GetSystemMetrics(1))
