"""Desktop application launcher for PrintShop PDF Studio."""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from urllib.error import HTTPError
from urllib.parse import quote, unquote, urlparse
from urllib.request import ProxyHandler, Request, build_opener, urlopen
import webbrowser

PROFILE_DIR = os.path.join(os.path.expanduser("~"), ".printshop_pdf_studio", "browser_profile")
INSTANCE_FILE = os.path.join(os.path.expanduser("~"), ".printshop_pdf_studio", "instance.json")
LAUNCH_LOG_FILE = os.path.join(os.path.expanduser("~"), ".printshop_pdf_studio", "launch.log")

_SUPPORTED_CLI_EXTS = (".pdf", ".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff", ".gif")
_BROWSER_PROC_NAMES = ("msedge.exe", "chrome.exe", "brave.exe", "opera.exe", "firefox.exe", "vivaldi.exe")
# Bypass any Windows VPN/system proxy when talking to our local 127.0.0.1 server
_LOCAL_OPENER = build_opener(ProxyHandler({}))


def _log_launch(msg: str) -> None:
    try:
        os.makedirs(os.path.dirname(LAUNCH_LOG_FILE), exist_ok=True)
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(LAUNCH_LOG_FILE, "a", encoding="utf-8") as fh:
            fh.write(f"[{ts}] pid={os.getpid()} {msg}\n")
    except Exception:
        pass


def _win_long_path(path: str) -> str:
    if os.name != "nt" or not path:
        return path
    abs_p = os.path.abspath(path)
    if abs_p.startswith("\\\\?\\") or len(abs_p) < 240:
        return abs_p
    if abs_p.startswith("\\\\"):
        return "\\\\?\\UNC\\" + abs_p[2:]
    return "\\\\?\\" + abs_p


def _is_supported_file(path: str) -> bool:
    if not path:
        return False
    low = path.lower()
    if not low.endswith(_SUPPORTED_CLI_EXTS):
        return False
    return os.path.isfile(path) or os.path.isfile(_win_long_path(path))


def _normalize_cli_candidate(raw: str) -> str:
    clean = str(raw or "").strip()
    while len(clean) >= 2 and clean[0] == clean[-1] and clean[0] in ('"', "'"):
        clean = clean[1:-1].strip()
    low = clean.lower()
    if low.startswith("file:///"):
        clean = unquote(urlparse(clean).path).lstrip("/").replace("/", "\\")
    elif low.startswith("file://"):
        parsed = urlparse(clean)
        host = unquote(parsed.netloc or "")
        path_part = unquote(parsed.path or "").replace("/", "\\")
        if host:
            clean = f"\\\\{host}{path_part}"
        else:
            clean = path_part.lstrip("\\")
    return clean


def _extract_cli_file_paths(args: list[str]) -> list[str]:
    """Parse PDF/image paths from CLI args, handling quotes, file:// URIs, >260-char paths, and unquoted spaces."""
    out: list[str] = []
    unmatched: list[str] = []
    for raw_arg in args:
        if str(raw_arg or "").startswith("--"):
            continue
        cand = _normalize_cli_candidate(raw_arg)
        if _is_supported_file(cand):
            ap = os.path.abspath(cand)
            if ap not in out:
                out.append(ap)
        elif cand:
            unmatched.append(cand)
    # Recover paths split on spaces if an external shell command invoked us with unquoted %1
    if unmatched:
        joined = _normalize_cli_candidate(" ".join(unmatched))
        if _is_supported_file(joined):
            ap = os.path.abspath(joined)
            if ap not in out:
                out.append(ap)
    return out


def _hwnd_process_basename(hwnd: int) -> str:
    try:
        import ctypes
        from ctypes import wintypes

        pid = wintypes.DWORD(0)
        ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return ""
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        hproc = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if not hproc:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(512)
            size = wintypes.DWORD(512)
            if ctypes.windll.kernel32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(size)):
                return os.path.basename(buf.value).lower()
        finally:
            ctypes.windll.kernel32.CloseHandle(hproc)
    except Exception:
        pass
    return ""


def _find_app_window_hwnd() -> int:
    try:
        import ctypes

        user32 = ctypes.windll.user32
        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        buf = ctypes.create_unicode_buffer(512)
        found: list[int] = [0]

        def _enum_cb(hwnd, _lp):
            try:
                if not user32.IsWindowVisible(hwnd) and not user32.IsIconic(hwnd):
                    return True
                n = user32.GetWindowTextW(hwnd, buf, 512)
                if n > 0:
                    title = buf.value
                    # Match the exact app window title so unrelated browser tabs mentioning the name never match
                    if (
                        title.startswith("CIPHER PDF Studio —")
                        or title == "CIPHER PDF Studio"
                        or "PrintShop PDF Studio" in title
                    ):
                        proc_nm = _hwnd_process_basename(int(hwnd))
                        if (not proc_nm) or (proc_nm in _BROWSER_PROC_NAMES):
                            found[0] = int(hwnd)
                            return False
            except Exception:
                pass
            return True

        user32.EnumWindows(WNDENUMPROC(_enum_cb), 0)
        return found[0]
    except Exception:
        return 0


def _has_visible_app_window() -> bool:
    return bool(_find_app_window_hwnd())


def _focus_existing_window() -> bool:
    hwnd = _find_app_window_hwnd()
    if not hwnd:
        return False
    try:
        import ctypes
        import win32con
        import win32gui

        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        fg = user32.GetForegroundWindow()
        cur_tid = kernel32.GetCurrentThreadId()
        fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
        attached = False
        if fg_tid and fg_tid != cur_tid:
            attached = bool(user32.AttachThreadInput(fg_tid, cur_tid, True))
        try:
            user32.BringWindowToTop(hwnd)
            win32gui.SetForegroundWindow(hwnd)
        finally:
            if attached:
                user32.AttachThreadInput(fg_tid, cur_tid, False)
    except Exception:
        pass
    return True


def _acquire_startup_mutex(timeout_ms: int = 8000):
    """Serialize concurrent launches (e.g. double-clicking multiple PDFs) so only one server owns instance.json."""
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel32.WaitForSingleObject.restype = wintypes.DWORD
        h = kernel32.CreateMutexW(None, False, "Local\\CIPHER_PDF_Studio_Startup_Lock")
        if not h:
            return None
        WAIT_OBJECT_0 = 0x00000000
        WAIT_ABANDONED = 0x00000080
        rc = kernel32.WaitForSingleObject(h, int(timeout_ms))
        if rc in (WAIT_OBJECT_0, WAIT_ABANDONED):
            return h
        kernel32.CloseHandle(h)
        return None
    except Exception:
        return None


def _release_startup_mutex(handle) -> None:
    if not handle or os.name != "nt":
        return
    try:
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.ReleaseMutex(handle)
        kernel32.CloseHandle(handle)
    except Exception:
        pass


def _cleanup_dead_instance(base_url: str = "") -> None:
    if base_url:
        try:
            req = Request(base_url + "/api/shutdown", data=b"{}", headers={"Content-Type": "application/json"}, method="POST")
            with _LOCAL_OPENER.open(req, timeout=0.6) as r:
                r.read()
        except Exception:
            pass
    try:
        if os.path.isfile(INSTANCE_FILE):
            os.remove(INSTANCE_FILE)
    except Exception:
        pass


def _try_forward_to_running_instance(pdf_paths: list[str]) -> bool:
    """If an instance is genuinely alive (or just finishing startup), forward CLI PDF paths and focus it."""
    if not os.path.isfile(INSTANCE_FILE):
        return False
    base = ""
    try:
        with open(INSTANCE_FILE, "r", encoding="utf-8") as f:
            info = json.load(f)
        port = int(info.get("port") or 0)
        if port <= 0:
            _cleanup_dead_instance("")
            return False
        base = f"http://127.0.0.1:{port}"
        health = None
        last_exc = None
        for attempt in range(2):
            try:
                with _LOCAL_OPENER.open(Request(base + "/api/health", method="GET"), timeout=2.5) as resp:
                    if resp.status == 200:
                        health = json.loads(resp.read().decode("utf-8"))
                        break
            except Exception as exc:
                last_exc = exc
                if attempt == 0:
                    time.sleep(0.15)
        if not isinstance(health, dict) or not health.get("ok"):
            if last_exc is not None:
                raise last_exc
            _cleanup_dead_instance("")
            return False

        has_window = _has_visible_app_window()
        hb_age = float(health.get("last_heartbeat_age", 999.0))
        uptime = float(health.get("uptime_sec", 999.0))
        has_ping = bool(health.get("has_client_ping", False))
        # Active client pings every 1.5s; also wait briefly if browser window is mid-startup (<12s)
        client_alive = has_ping and hb_age <= 4.5
        just_started = (not has_ping) and uptime < 12.0
        if not has_window and not just_started:
            # Never forward a double-clicked PDF into a windowless server that is shutting down after user closed X
            if client_alive:
                for _ in range(4):
                    time.sleep(0.1)
                    if _has_visible_app_window():
                        has_window = True
                        break
            if not has_window:
                _cleanup_dead_instance(base)
                return False

        if pdf_paths:
            payload = json.dumps({"paths": pdf_paths, "external": True}, ensure_ascii=False).encode("utf-8")
            req = Request(
                base + "/api/docs/open-path",
                data=payload,
                headers={"Content-Type": "application/json; charset=utf-8"},
                method="POST",
            )
            try:
                with _LOCAL_OPENER.open(req, timeout=45.0) as open_resp:
                    res_data = json.loads(open_resp.read().decode("utf-8") or "{}")
                    if res_data.get("errors"):
                        _log_launch(f"Forward open-path partial/errors: {res_data.get('errors')}")
            except HTTPError as he:
                _log_launch(f"Forward open-path HTTP {he.code} for {pdf_paths}")
                if has_window:
                    _focus_existing_window()
                    return True
                return False

        if just_started and not has_window:
            for _ in range(20):
                if _focus_existing_window():
                    return True
                time.sleep(0.15)
            return True
        if _focus_existing_window():
            return True
        _cleanup_dead_instance(base)
        return False
    except Exception as exc:
        _log_launch(f"Forward check failed ({exc}); launching fresh instance")
        _cleanup_dead_instance("")
        return False


def _write_instance_file(port: int) -> None:
    tmp_path = f"{INSTANCE_FILE}.tmp.{os.getpid()}.{threading.get_ident()}"
    try:
        os.makedirs(os.path.dirname(INSTANCE_FILE), exist_ok=True)
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump({"port": port, "pid": os.getpid()}, f)
            f.flush()
        os.replace(tmp_path, INSTANCE_FILE)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass


def _remove_own_instance_file() -> None:
    try:
        if not os.path.isfile(INSTANCE_FILE):
            return
        with open(INSTANCE_FILE, "r", encoding="utf-8") as f:
            info = json.load(f)
        if int(info.get("pid") or -1) == os.getpid():
            os.remove(INSTANCE_FILE)
    except Exception:
        pass


def _find_app_browser() -> str | None:
    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ]
    for p in candidates:
        if os.path.isfile(p):
            return p
    for name in ("msedge", "chrome"):
        found = shutil.which(name)
        if found:
            return found
    return None


def _run_smoke_test(out_json_path: str) -> int:
    """Self-test headless endpoints & PDF engines (for compiled EXE verification)."""
    import pymupdf
    from PIL import Image, ImageDraw
    from engine.units import PT_PER_CM
    from server import create_server

    srv = create_server("127.0.0.1", 0)
    port = srv.server_address[1]
    base = f"http://127.0.0.1:{port}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    report: dict = {"ok": False}
    try:
        def _req(method: str, path: str, payload=None, raw: bytes | None = None, hdrs=None):
            h = dict(hdrs or {})
            data = raw
            if payload is not None:
                data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                h.setdefault("Content-Type", "application/json; charset=utf-8")
            with urlopen(Request(base + path, data=data, headers=h, method=method), timeout=20) as resp:
                return resp.status, resp.read()

        _, hb = _req("GET", "/api/health")
        assert json.loads(hb.decode("utf-8"))["ok"] is True

        st_idx, idx_b = _req("GET", "/")
        st_js, js_b = _req("GET", "/js/app.js")
        st_css, css_b = _req("GET", "/css/style.css")
        st_ico, ico_b = _req("GET", "/assets/app_icon.png")
        static_ok = (
            st_idx == 200 and b"CIPHER PDF Studio" in idx_b
            and st_js == 200 and len(js_b) > 1000
            and st_css == 200 and len(css_b) > 1000
            and st_ico == 200 and ico_b.startswith(b"\x89PNG")
        )
        assert static_ok, "Static assets check failed"

        _, pr_b = _req("GET", "/api/printers")
        printers_json = json.loads(pr_b.decode("utf-8"))
        printers_ok = bool(printers_json.get("ok")) and isinstance(printers_json.get("printers"), list)
        assert printers_ok, "Printers listing failed"

        # Generate sample PDF with 600 DPI RGB + 400 DPI CMYK images + vector text
        rgb = Image.new("RGB", (1800, 1200), (40, 120, 200))
        ImageDraw.Draw(rgb).rectangle((150, 150, 1650, 1050), fill=(220, 140, 50))
        rgb_buf = io.BytesIO()
        rgb.save(rgb_buf, format="PNG")

        cmyk = Image.new("CMYK", (1200, 900), (70, 20, 10, 0))
        ImageDraw.Draw(cmyk).rectangle((100, 100, 1100, 800), fill=(10, 90, 80, 10))
        cmyk_buf = io.BytesIO()
        cmyk.save(cmyk_buf, format="JPEG", quality=96)

        doc = pymupdf.open()
        for pno in range(1, 5):
            pg = doc.new_page(width=14.8 * PT_PER_CM, height=21.0 * PT_PER_CM)
            pg.insert_image(pymupdf.Rect(40, 40, 256, 184), stream=rgb_buf.getvalue())
            pg.insert_image(pymupdf.Rect(40, 220, 256, 382), stream=cmyk_buf.getvalue())
            pg.insert_text(pymupdf.Point(40, 440), f"SMOKE_{pno}", fontsize=18)
        sample_pdf = doc.tobytes()
        doc.close()

        _, up_b = _req("POST", "/api/docs/upload", raw=sample_pdf, hdrs={"X-Filename": quote("smoke_test.pdf")})
        did = json.loads(up_b.decode("utf-8"))["doc"]["doc_id"]

        _, bk_b = _req("POST", f"/api/docs/{did}/ops/booklet", {"reading_dir": "rtl", "size_mode": "double_largest"})
        booklet_ok = len(json.loads(bk_b.decode("utf-8")).get("created_docs", [])) == 1
        assert booklet_ok, "Booklet op failed"

        _, rp_b = _req("POST", f"/api/docs/{did}/ops/resize-place", {
            "design_mode": "custom", "design_w_pt": 10 * PT_PER_CM, "design_h_pt": 15 * PT_PER_CM,
            "page_size_mode": "preset", "page_w_pt": 21 * PT_PER_CM, "page_h_pt": 29.7 * PT_PER_CM,
            "add_crop_marks": True, "crop_width_pt": 0.1,
        })
        resize_ok = len(json.loads(rp_b.decode("utf-8")).get("created_docs", [])) == 1
        assert resize_ok, "Resize-place op failed"

        _, bl_b = _req("POST", f"/api/docs/{did}/ops/bleed", {
            "bleed_mode": "fixed_all", "bleed_pt": 8.5, "bleed_outside_visible": True,
        })
        bleed_ok = bool(json.loads(bl_b.decode("utf-8"))["updated_doc"]["has_any_bleed"])
        assert bleed_ok, "Bleed (pikepdf) op failed"

        _, st_b = _req("POST", f"/api/docs/{did}/ops/compress-start", {
            "target_dpi": 180, "jpeg_quality": 82, "create_new": True,
        })
        job_id = json.loads(st_b.decode("utf-8"))["job_id"]
        job_data = None
        for _ in range(200):
            _, jb_b = _req("GET", f"/api/jobs/{job_id}")
            job_data = json.loads(jb_b.decode("utf-8"))["job"]
            if job_data["status"] != "running":
                break
            time.sleep(0.05)
        assert job_data and job_data["status"] == "done" and job_data["percent"] == 100, f"Compress failed: {job_data}"
        saved_pct = float(job_data["result"]["meta"]["saved_pct"])
        assert saved_pct > 50.0, f"Expected >50% compression savings, got {saved_pct}%"

        report = {
            "ok": True,
            "static_ok": static_ok,
            "printers_ok": printers_ok,
            "booklet_ok": booklet_ok,
            "resize_ok": resize_ok,
            "bleed_ok": bleed_ok,
            "compress_ok": True,
            "compress_saved_pct": saved_pct,
            "compress_percent": job_data["percent"],
        }
        code = 0
    except Exception as exc:
        report = {"ok": False, "error": str(exc)}
        code = 1
    finally:
        try:
            with open(out_json_path, "w", encoding="utf-8") as f:
                json.dump(report, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        srv.shutdown()
        srv.server_close()
    return code


def main() -> int:
    args = list(sys.argv[1:])
    if "--smoke-test" in args:
        idx = args.index("--smoke-test")
        out_path = args[idx + 1] if idx + 1 < len(args) else os.path.join(os.path.expanduser("~"), "printshop_smoke.json")
        return _run_smoke_test(out_path)

    if "--register-pdf" in args:
        from engine import win_assoc

        idx = args.index("--register-pdf")
        explicit = args[idx + 1] if idx + 1 < len(args) and not args[idx + 1].startswith("--") else None
        res = win_assoc.register_pdf_association(explicit)
        print(json.dumps(res, ensure_ascii=False))
        return 0 if res.get("ok") else 1

    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("CIPHER.PDFStudio")
    except Exception:
        pass

    # Apply any staged GitHub update BEFORE importing engine/server so modules never mix old & new versions
    try:
        import cipher_updater
        _base_dir = os.path.dirname(os.path.abspath(__file__))
        cipher_updater.apply_pending_update(_base_dir)
    except Exception:
        pass

    pdf_paths = _extract_cli_file_paths(args)
    raw_non_flags = [a for a in args if a and not str(a).startswith("--")]
    if raw_non_flags and not pdf_paths:
        _log_launch(f"Unresolved CLI file args: {raw_non_flags!r} (cwd={os.getcwd()!r})")

    startup_mutex = _acquire_startup_mutex()
    try:
        if pdf_paths and _try_forward_to_running_instance(pdf_paths):
            return 0

        try:
            import cipher_updater
            _base_dir = os.path.dirname(os.path.abspath(__file__))
            cipher_updater.start_background_update_check(_base_dir, delay_sec=4.0)
        except Exception:
            pass

        # Keep Windows Explorer shell open command ("%1"), taskbar shortcut AUMID & PDF thumbnail handler intact
        def _ensure_shell_hooks() -> None:
            try:
                from engine import win_assoc as _wa
                _wa.ensure_pdf_open_command()
                _wa.ensure_shortcuts_aumid()
                _wa.ensure_pdf_thumbnail_handler()
            except Exception:
                pass

        threading.Thread(target=_ensure_shell_hooks, daemon=True, name="CipherPdfShellReg").start()

        from build_icon import generate_app_icons
        from server import APP_DIR, create_server

        assets_dir = os.path.join(APP_DIR, "assets")
        if not os.path.isfile(os.path.join(assets_dir, "app_icon.png")):
            try:
                generate_app_icons(assets_dir)
            except Exception:
                pass

        stop_event = threading.Event()
        server = create_server("127.0.0.1", 0, on_shutdown=stop_event.set)
        port = server.server_address[1]

        # Pre-open any PDF/image files passed via double-click or Open With BEFORE writing instance.json & launching UI
        for fp in pdf_paths:
            try:
                server.store.open_file(fp)
            except Exception as exc:
                err_msg = f"تعذر فتح «{os.path.basename(fp)}»: {exc}"
                server.startup_warnings.append(err_msg)
                _log_launch(f"Startup open_file failed for {fp}: {exc}")

        srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
        srv_thread.start()
        _write_instance_file(port)
    finally:
        _release_startup_mutex(startup_mutex)

    url = f"http://127.0.0.1:{port}/"
    browser_exe = _find_app_browser()
    os.makedirs(PROFILE_DIR, exist_ok=True)
    proc = None
    if browser_exe:
        try:
            proc = subprocess.Popen(
                [
                    browser_exe,
                    "--new-window",
                    f"--app={url}",
                    f"--user-data-dir={PROFILE_DIR}",
                    "--window-size=1460,920",
                    "--no-first-run",
                    "--no-default-browser-check",
                    "--noerrdialogs",
                    "--disable-session-crashed-bubble",
                    "--disable-background-timer-throttling",
                    "--disable-renderer-backgrounding",
                    "--disable-backgrounding-occluded-windows",
                ],
                close_fds=True,
            )
        except Exception:
            proc = None

    if proc is None:
        webbrowser.open(url)

    from engine import win_assoc as _wa_win

    def _fast_stamp_window() -> None:
        for _ in range(45):
            if stop_event.is_set():
                return
            hw = _find_app_window_hwnd()
            if hw:
                _wa_win.stamp_window_taskbar_identity(hw)
                # Re-verify briefly after Edge finishes initial page load so Edge cannot overwrite AUMID
                time.sleep(0.8)
                hw2 = _find_app_window_hwnd()
                if hw2:
                    _wa_win.stamp_window_taskbar_identity(hw2)
                return
            time.sleep(0.15)

    threading.Thread(target=_fast_stamp_window, daemon=True, name="CipherTaskbarStamp").start()

    start_ts = time.time()
    try:
        # Stay alive while the app window is open, a dialog is active, or heartbeating (never die on minimize/dialog/F5)
        while not stop_event.is_set():
            time.sleep(1.0)
            hwnd_cur = _find_app_window_hwnd()
            if hwnd_cur:
                _wa_win.stamp_window_taskbar_identity(hwnd_cur)
            since_ping = time.time() - server.last_heartbeat
            browser_alive = (proc is not None and proc.poll() is None)
            dialog_active = getattr(server, "dialog_open_count", 0) > 0
            if dialog_active:
                continue
            win_open = bool(hwnd_cur)
            if server.has_client_ping:
                # Exit promptly after window closes and heartbeats stop, even if Edge keeps a background process alive
                if (not win_open) and since_ping > 6.0:
                    break
            else:
                if (not browser_alive) and (not win_open) and (time.time() - start_ts) > 25.0:
                    break
                if (not win_open) and (time.time() - start_ts) > 90.0:
                    break
    except KeyboardInterrupt:
        pass
    finally:
        _remove_own_instance_file()
        server.shutdown()
        server.server_close()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
