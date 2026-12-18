"""CIPHER Drop — Floating Dropover-Style Shelf & 100% Editable Universal Converter for Windows.

Ways to summon the Floating Shelf:
1. Drag any file and shake the mouse left-right (Dropover-style!) — shelf pops right beside your cursor.
2. Global Keyboard Shortcut: Ctrl+Shift+D or Alt+Shift+Space.
3. System Tray icon (near clock) or Desktop shortcut.
"""

from __future__ import annotations

import ctypes
import os
import sys
import threading

import webview
from webview.dom import _dnd_state

from api import CipherDropAPI, set_windows_autostart
from engine.hooks import (
    GlobalHotkeyListener,
    MouseShakeDetector,
    get_cursor_pos,
    get_screen_size,
)
from engine.router import SUPPORTED_EXTENSIONS


SHELF_W = 438
SHELF_H = 620
WINDOW_TITLE = "CIPHER Drop"


def _resource_path(rel_path: str) -> str:
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, rel_path)


def _get_window_hwnd(window: webview.Window | None, title: str) -> int:
    """Get exact Win32 HWND directly from pywebview's WinForms native Handle (works even when hidden!)."""
    if window is not None:
        try:
            native = getattr(window, "native", None)
            if native is not None and hasattr(native, "Handle"):
                h = int(native.Handle.ToInt32())
                if h:
                    return h
        except Exception:
            pass
    try:
        import win32gui

        return int(win32gui.FindWindow(None, title) or 0)
    except Exception:
        return 0


def _invoke_on_ui(window: webview.Window | None, fn) -> bool:
    """Safely invoke a callback on pywebview's WinForms UI thread."""
    if window is None:
        return False
    native = getattr(window, "native", None)
    if native is None:
        return False
    try:
        from System import Action

        if getattr(native, "InvokeRequired", False):
            native.Invoke(Action(fn))
        else:
            fn()
        return True
    except Exception:
        return False


def _bring_window_front(
    window: webview.Window | None,
    title: str,
    on_top: bool = True,
    no_activate: bool = False,
    pos: tuple[int, int] | None = None,
) -> None:
    """Show & position the floating shelf reliably from any thread.

    When no_activate=True (mid-drag summon), uses WinForms UI-thread SW_SHOWNOACTIVATE + HWND_TOPMOST
    so Windows File Explorer's active OLE Drag-and-Drop is NEVER broken!
    """
    try:
        import win32con
        import win32gui

        hwnd = _get_window_hwnd(window, title)
        if not hwnd:
            return

        def _do_show() -> None:
            native = getattr(window, "native", None) if window is not None else None
            flags = win32con.SWP_NOSIZE | win32con.SWP_SHOWWINDOW
            if no_activate:
                flags |= win32con.SWP_NOACTIVATE
            if pos is None:
                flags |= win32con.SWP_NOMOVE
                x, y = 0, 0
            else:
                x, y = int(pos[0]), int(pos[1])

            if no_activate:
                # Reveal window & WebView2 cleanly WITHOUT stealing focus from Explorer's drag session!
                win32gui.ShowWindow(hwnd, win32con.SW_SHOWNOACTIVATE)
                win32gui.SetWindowPos(hwnd, win32con.HWND_TOPMOST, x, y, 0, 0, flags)
                if native is not None:
                    try:
                        native.TopMost = True
                        native.Invalidate(True)
                    except Exception:
                        pass
                return

            if native is not None:
                try:
                    native.TopMost = on_top
                    native.Show()
                except Exception:
                    pass
            # Position cleanly BEFORE/WITH showing so it never flashes off-screen
            win32gui.ShowWindow(hwnd, win32con.SW_SHOW)
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            z_order = win32con.HWND_TOPMOST if on_top else win32con.HWND_NOTOPMOST
            win32gui.SetWindowPos(hwnd, z_order, x, y, 0, 0, flags)
            # Reliably bring to foreground even when summoned via hotkey from another app
            try:
                fg = win32gui.GetForegroundWindow()
                cur_tid = ctypes.windll.kernel32.GetCurrentThreadId()
                fg_tid = ctypes.windll.user32.GetWindowThreadProcessId(fg, None) if fg else 0
                attached = False
                if fg_tid and fg_tid != cur_tid:
                    attached = bool(ctypes.windll.user32.AttachThreadInput(fg_tid, cur_tid, True))
                try:
                    win32gui.BringWindowToTop(hwnd)
                    win32gui.SetForegroundWindow(hwnd)
                    if native is not None:
                        native.Activate()
                finally:
                    if attached:
                        ctypes.windll.user32.AttachThreadInput(fg_tid, cur_tid, False)
            except Exception:
                try:
                    win32gui.SetForegroundWindow(hwnd)
                except Exception:
                    pass

        if not _invoke_on_ui(window, _do_show):
            _do_show()
    except Exception:
        pass


def _set_window_topmost(window: webview.Window | None, title: str, on_top: bool) -> None:
    try:
        import win32con
        import win32gui

        hwnd = _get_window_hwnd(window, title)
        if not hwnd:
            return

        def _do():
            native = getattr(window, "native", None) if window is not None else None
            if native is not None:
                try:
                    native.TopMost = on_top
                except Exception:
                    pass
            z_order = win32con.HWND_TOPMOST if on_top else win32con.HWND_NOTOPMOST
            win32gui.SetWindowPos(
                hwnd,
                z_order,
                0,
                0,
                0,
                0,
                win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE,
            )

        if not _invoke_on_ui(window, _do):
            _do()
    except Exception:
        pass


def _apply_native_icon(window: webview.Window | None, title: str, ico_path: str) -> None:
    if not os.path.isfile(ico_path):
        return
    try:
        import win32con
        import win32gui

        hwnd = _get_window_hwnd(window, title)
        if not hwnd:
            return
        hicon_big = win32gui.LoadImage(0, ico_path, win32con.IMAGE_ICON, 48, 48, win32con.LR_LOADFROMFILE)
        hicon_sm = win32gui.LoadImage(0, ico_path, win32con.IMAGE_ICON, 16, 16, win32con.LR_LOADFROMFILE)
        win32gui.SendMessage(hwnd, win32con.WM_SETICON, win32con.ICON_BIG, hicon_big)
        win32gui.SendMessage(hwnd, win32con.WM_SETICON, win32con.ICON_SMALL, hicon_sm)
    except Exception:
        pass


def _clamp_shelf_pos(cx: int, cy: int) -> tuple[int, int]:
    sw, sh = get_screen_size()
    # Center the Drop Zone itself right beneath the cursor so user can simply release mouse to drop!
    x = cx - SHELF_W // 2
    y = cy - 115
    x = max(18, min(sw - SHELF_W - 18, x))
    y = max(18, min(sh - SHELF_H - 54, y))
    return int(x), int(y)


def _ensure_bundled_fonts_installed() -> None:
    """Install bundled Arabic & English fonts with true OpenType names and warm the live Windows System Font index."""
    try:
        from engine.font_registry import ensure_bundled_fonts_installed, get_font_index

        ensure_bundled_fonts_installed()
        get_font_index()
    except Exception:
        pass


def _acquire_single_instance(cli_paths: list[str], start_minimized: bool):
    """Ensure only ONE CIPHER Drop background daemon runs at a time.

    If already running in the background and user opens CIPHER Drop again (without --minimized),
    signal the running instance to pop up the shelf immediately (and load any CLI files) and exit!
    """
    import json
    import time
    from api import APP_DATA_DIR

    ERROR_ALREADY_EXISTS = 183
    mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\CIPHER_Drop_SingleInstance_v1")
    last_err = ctypes.windll.kernel32.GetLastError()
    if last_err == ERROR_ALREADY_EXISTS:
        if (not start_minimized) or cli_paths:
            try:
                os.makedirs(APP_DATA_DIR, exist_ok=True)
                wake_file = os.path.join(APP_DATA_DIR, "wake_signal.json")
                with open(wake_file, "w", encoding="utf-8") as fh:
                    json.dump({"ts": time.time(), "paths": cli_paths}, fh, ensure_ascii=False)
            except Exception:
                pass
        if mutex:
            ctypes.windll.kernel32.CloseHandle(mutex)
        return None
    return mutex


def main() -> None:
    # Ensure crisp DPI rendering on Windows 10/11
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass

    cli_paths = [os.path.abspath(a) for a in sys.argv[1:] if not a.startswith("--") and os.path.exists(a)]
    start_minimized = "--minimized" in sys.argv[1:]

    instance_mutex = _acquire_single_instance(cli_paths, start_minimized)
    try:
        import cipher_updater
        _base_dir = os.path.dirname(os.path.abspath(__file__))
        cipher_updater.apply_pending_update(_base_dir)
        cipher_updater.start_background_update_check(_base_dir, delay_sec=4.0)
    except Exception:
        pass
    if instance_mutex is None:
        return

    threading.Thread(target=_ensure_bundled_fonts_installed, daemon=True, name="CipherDropFontSync").start()

    state = {"visible": not start_minimized, "tray": None, "quitting": False}
    wake_stop = threading.Event()
    window_ref: list[webview.Window] = []
    shake_ref: list[MouseShakeDetector] = []
    hotkey_ref: list[GlobalHotkeyListener] = []

    def _show_shelf(
        near_cursor: bool = False,
        cursor_xy: tuple[int, int] | None = None,
        for_drag: bool = False,
    ) -> None:
        if not window_ref:
            return
        w = window_ref[0]
        pos: tuple[int, int] | None = None
        if near_cursor:
            cx, cy = cursor_xy if cursor_xy else get_cursor_pos()
            pos = _clamp_shelf_pos(cx, cy)
            if not for_drag:
                try:
                    w.move(pos[0], pos[1])
                except Exception:
                    pass
        if for_drag:
            # Show non-activating topmost right beneath cursor on WinForms UI thread so OLE drag stays 100% unbroken!
            _bring_window_front(w, WINDOW_TITLE, on_top=True, no_activate=True, pos=pos)
            state["visible"] = True
            api.notify_drag_summoned()
            return
        state["visible"] = True
        _bring_window_front(
            w,
            WINDOW_TITLE,
            on_top=bool(api.get_state()["settings"].get("on_top", True)),
            no_activate=False,
            pos=pos,
        )

    def _hide_shelf() -> None:
        if not window_ref:
            return
        w = window_ref[0]
        try:
            import win32con
            import win32gui

            hwnd = _get_window_hwnd(w, WINDOW_TITLE)
            if hwnd:
                def _do_hide():
                    win32gui.ShowWindow(hwnd, win32con.SW_HIDE)

                if not _invoke_on_ui(w, _do_hide):
                    _do_hide()
            else:
                w.hide()
        except Exception:
            try:
                w.hide()
            except Exception:
                pass
        state["visible"] = False

    def _toggle_shelf() -> None:
        if state["visible"]:
            _hide_shelf()
        else:
            _show_shelf(near_cursor=True)

    def _on_mouse_shake(cx: int, cy: int) -> None:
        _show_shelf(near_cursor=True, cursor_xy=(cx, cy), for_drag=True)

    def _quit_all(_icon=None, _item=None) -> None:
        state["quitting"] = True
        wake_stop.set()
        if shake_ref:
            shake_ref[0].stop()
        if hotkey_ref:
            hotkey_ref[0].stop()
        ico = state.get("tray")
        if ico:
            try:
                ico.stop()
            except Exception:
                pass
        if window_ref:
            try:
                window_ref[0].destroy()
            except Exception:
                pass

    def _start_tray() -> None:
        if state.get("tray") is not None:
            return
        try:
            import pystray
            from PIL import Image

            png_path = _resource_path(os.path.join("assets", "cipher_drop.png"))
            if os.path.isfile(png_path):
                img = Image.open(png_path)
            else:
                img = Image.new("RGB", (64, 64), (10, 157, 108))

            def _toggle_autostart(_icon, _item):
                cur = bool(api.get_state()["settings"].get("start_with_windows", True))
                api.set_autostart(not cur)

            menu = pystray.Menu(
                pystray.MenuItem("فتح الرفّ العائم (CIPHER Drop)", lambda _i, _it: _show_shelf(near_cursor=True), default=True),
                pystray.MenuItem("إخفاء الرفّ", lambda _i, _it: _hide_shelf()),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem(
                    "التشغيل تلقائياً مع الويندوز",
                    _toggle_autostart,
                    checked=lambda _item: bool(api.get_state()["settings"].get("start_with_windows", True)),
                ),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("إنهاء التطبيق", _quit_all),
            )
            icon = pystray.Icon("CIPHER Drop", img, "CIPHER Drop — Ctrl+Shift+D", menu)
            state["tray"] = icon
            threading.Thread(target=icon.run, daemon=True, name="CipherDropTray").start()
        except Exception:
            pass

    def _on_shake_toggle(enabled: bool) -> None:
        if shake_ref:
            shake_ref[0].enabled = enabled

    def _on_modifier_change(mod: str) -> None:
        if shake_ref:
            shake_ref[0].drag_modifier = mod

    def _on_top_toggle(enabled: bool) -> None:
        if window_ref:
            try:
                window_ref[0].on_top = enabled
            except Exception:
                pass
            _set_window_topmost(window_ref[0], WINDOW_TITLE, enabled)

    def _start_window_drag() -> None:
        """Reliable OS-level window drag via ReleaseCapture + WM_NCLBUTTONDOWN(HTCAPTION) on UI thread."""
        if not window_ref:
            return
        w = window_ref[0]
        hwnd = _get_window_hwnd(w, WINDOW_TITLE)
        if not hwnd:
            return

        def _do_drag():
            import win32con
            import win32gui

            try:
                win32gui.SetForegroundWindow(hwnd)
            except Exception:
                pass
            cx, cy = get_cursor_pos()
            lparam = ((cy & 0xFFFF) << 16) | (cx & 0xFFFF)
            win32gui.ReleaseCapture()
            win32gui.PostMessage(hwnd, win32con.WM_NCLBUTTONDOWN, win32con.HTCAPTION, lparam)

        if not _invoke_on_ui(w, _do_drag):
            _do_drag()

    def _activate_window() -> None:
        """Cleanly focus/activate shelf right after an OLE file drop."""
        if not window_ref:
            return
        w = window_ref[0]
        hwnd = _get_window_hwnd(w, WINDOW_TITLE)
        if not hwnd:
            return

        def _do_act():
            import win32gui

            try:
                win32gui.SetForegroundWindow(hwnd)
            except Exception:
                pass

        if not _invoke_on_ui(w, _do_act):
            _do_act()

    def _is_point_in_self(cx: int, cy: int) -> bool:
        """True if cursor (cx, cy) is inside CIPHER Drop's visible window rect."""
        if not window_ref or not state.get("visible"):
            return False
        try:
            import win32gui

            hwnd = _get_window_hwnd(window_ref[0], WINDOW_TITLE)
            if not hwnd or not win32gui.IsWindowVisible(hwnd):
                return False
            l, t, r, b = win32gui.GetWindowRect(hwnd)
            return l <= cx <= r and t <= cy <= b
        except Exception:
            return False

    api = CipherDropAPI(
        on_hide_to_tray=_hide_shelf,
        on_quit=_quit_all,
        on_shake_toggle=_on_shake_toggle,
        on_modifier_change=_on_modifier_change,
        on_top_toggle=_on_top_toggle,
        on_start_drag=_start_window_drag,
        on_activate=_activate_window,
    )

    init_cfg = api.get_state()["settings"]
    # Keep Windows Startup registry in sync automatically when running as EXE
    if getattr(sys, "frozen", False):
        set_windows_autostart(bool(init_cfg.get("start_with_windows", True)))

    html_path = _resource_path(os.path.join("web", "index.html"))
    ico_path = _resource_path(os.path.join("assets", "cipher_drop.ico"))

    # Position initially near right edge of screen (or offscreen when --minimized so WebView2 warms silently with zero flash!)
    sw, sh = get_screen_size()
    init_x = -3200 if start_minimized else max(24, sw - SHELF_W - 36)
    init_y = -3200 if start_minimized else max(36, (sh - SHELF_H) // 2)

    window = webview.create_window(
        title=WINDOW_TITLE,
        url=html_path,
        js_api=api,
        width=SHELF_W,
        height=SHELF_H,
        x=init_x,
        y=init_y,
        min_size=(380, 480),
        frameless=True,
        easy_drag=False,
        on_top=bool(init_cfg.get("on_top", True)),
        background_color="#0f0f0e",
        hidden=False,
    )
    window_ref.append(window)
    api.attach_window(window)

    def _on_closing() -> bool:
        # Clicking X or Alt+F4 ALWAYS hides CIPHER Drop to background tray so hotkeys & drag triggers stay active 24/7!
        if state.get("quitting"):
            return True
        _hide_shelf()
        return False

    def _watch_wake_signal() -> None:
        import json
        import time
        from api import APP_DATA_DIR

        wake_file = os.path.join(APP_DATA_DIR, "wake_signal.json")
        while not wake_stop.is_set():
            time.sleep(0.18)
            if not os.path.isfile(wake_file):
                continue
            try:
                with open(wake_file, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
                try:
                    os.remove(wake_file)
                except OSError:
                    pass
                paths = data.get("paths") or []
                if paths:
                    api.add_paths(paths)
                _show_shelf(near_cursor=True)
            except Exception:
                try:
                    os.remove(wake_file)
                except OSError:
                    pass

    def _on_loaded() -> None:
        # Enable zero-lag native WebView2 file path drop capture
        _dnd_state["num_listeners"] = max(1, _dnd_state.get("num_listeners", 0) + 1)
        _apply_native_icon(window, WINDOW_TITLE, ico_path)
        _start_tray()

        if start_minimized:
            # Hide via SW_HIDE after WebView2 is fully warm so first Ctrl+Shift+D or Shift/Alt+Drag pops instantaneously!
            _hide_shelf()

        # Start Dropover Modifier+Drag & Mouse-Shake detector (strictly filtered to supported file extensions!)
        shaker = MouseShakeDetector(
            on_shake=_on_mouse_shake,
            enabled=bool(init_cfg.get("shake_enabled", True)),
            drag_modifier=str(init_cfg.get("drag_modifier", "any")),
            is_point_in_self=_is_point_in_self,
            supported_extensions=SUPPORTED_EXTENSIONS,
        )
        shake_ref.append(shaker)
        shaker.start()

        hotkeys = GlobalHotkeyListener(
            on_toggle=_toggle_shelf,
            supported_extensions=SUPPORTED_EXTENSIONS,
        )
        hotkey_ref.append(hotkeys)
        hotkeys.start()

        threading.Thread(target=_watch_wake_signal, daemon=True, name="CipherDropWakeWatch").start()

        if cli_paths:
            api.add_paths(cli_paths)

    window.events.closing += _on_closing
    window.events.loaded += _on_loaded
    webview.start(gui="edgechromium", debug=False)


if __name__ == "__main__":
    main()
