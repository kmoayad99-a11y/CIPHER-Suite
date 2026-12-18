"""BatchPrint Desktop Application Launcher (pywebview + Edge WebView2 + System Tray + Native Drag & Drop)."""

from __future__ import annotations

import os
import sys
import threading

import webview
from webview.dom import _dnd_state

from api import BatchPrintAPI
from engine.converter import prewarm_word_engine


def _resource_path(rel_path: str) -> str:
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, rel_path)


def main() -> None:
    try:
        import cipher_updater
        _base_dir = os.path.dirname(os.path.abspath(__file__))
        cipher_updater.apply_pending_update(_base_dir)
        cipher_updater.start_background_update_check(_base_dir, delay_sec=4.0)
    except Exception:
        pass

    cli_paths = [os.path.abspath(a) for a in sys.argv[1:] if not a.startswith("--") and os.path.exists(a)]
    start_minimized = "--minimized" in sys.argv[1:]

    tray_icon_holder: dict = {"icon": None}

    def _minimize_to_tray():
        if window:
            window.hide()
        _ensure_tray_icon()

    def _restore_from_tray(_icon=None, _item=None):
        if window:
            window.show()
            try:
                window.restore()
            except Exception:
                pass

    def _quit_from_tray(_icon=None, _item=None):
        ico = tray_icon_holder.get("icon")
        if ico:
            try:
                ico.stop()
            except Exception:
                pass
        if window:
            window.destroy()

    def _ensure_tray_icon():
        if tray_icon_holder.get("icon") is not None:
            return
        try:
            import pystray
            from PIL import Image

            png_path = _resource_path(os.path.join("assets", "batchprint.png"))
            if os.path.isfile(png_path):
                img = Image.open(png_path)
            else:
                img = Image.new("RGB", (64, 64), (10, 157, 108))
            menu = pystray.Menu(
                pystray.MenuItem("Open CIPHER Print", _restore_from_tray, default=True),
                pystray.MenuItem("Exit", _quit_from_tray),
            )
            icon = pystray.Icon("CIPHER Print", img, "CIPHER Print", menu)
            tray_icon_holder["icon"] = icon
            threading.Thread(target=icon.run, daemon=True).start()
        except Exception:
            pass

    api = BatchPrintAPI(on_tray_minimize=_minimize_to_tray)
    html_path = _resource_path(os.path.join("web", "index.html"))
    ico_path = _resource_path(os.path.join("assets", "batchprint.ico"))

    window = webview.create_window(
        title="CIPHER Print",
        url=html_path,
        js_api=api,
        width=1160,
        height=720,
        min_size=(920, 580),
        frameless=True,
        easy_drag=False,
        background_color="#0f0f0e",
        hidden=start_minimized,
    )
    api.attach_window(window)

    def _on_loaded():
        # Enable WebView2 native CoreWebView2File path capture WITHOUT slow DOMEventHandler dragover/drop serialization!
        _dnd_state["num_listeners"] = max(1, _dnd_state.get("num_listeners", 0) + 1)
        # Set native Windows taskbar/window icon
        try:
            import win32con
            import win32gui

            if os.path.isfile(ico_path):
                hwnd = win32gui.FindWindow(None, "CIPHER Print")
                if hwnd:
                    hicon_big = win32gui.LoadImage(0, ico_path, win32con.IMAGE_ICON, 48, 48, win32con.LR_LOADFROMFILE)
                    hicon_sm = win32gui.LoadImage(0, ico_path, win32con.IMAGE_ICON, 16, 16, win32con.LR_LOADFROMFILE)
                    win32gui.SendMessage(hwnd, win32con.WM_SETICON, win32con.ICON_BIG, hicon_big)
                    win32gui.SendMessage(hwnd, win32con.WM_SETICON, win32con.ICON_SMALL, hicon_sm)
        except Exception:
            pass

        if cli_paths:
            api.add_paths(cli_paths)
        if start_minimized:
            _ensure_tray_icon()

        # Pre-warm hidden Word COM engine quietly 0.6s after UI is visible so the very first Word file previews fast!
        t_warm = threading.Timer(0.6, prewarm_word_engine)
        t_warm.daemon = True
        t_warm.start()

    window.events.loaded += _on_loaded
    webview.start(gui="edgechromium", debug=False)

    ico = tray_icon_holder.get("icon")
    if ico:
        try:
            ico.stop()
        except Exception:
            pass


if __name__ == "__main__":
    main()
