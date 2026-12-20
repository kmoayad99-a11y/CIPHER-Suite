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
from urllib.parse import quote
from urllib.request import Request, urlopen
import webbrowser

PROFILE_DIR = os.path.join(os.path.expanduser("~"), ".printshop_pdf_studio", "browser_profile")
INSTANCE_FILE = os.path.join(os.path.expanduser("~"), ".printshop_pdf_studio", "instance.json")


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
                    if "CIPHER PDF Studio" in title or "PrintShop PDF Studio" in title:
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
        import win32con
        import win32gui

        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        win32gui.SetForegroundWindow(hwnd)
    except Exception:
        pass
    return True


def _cleanup_dead_instance(base_url: str = "") -> None:
    if base_url:
        try:
            req = Request(base_url + "/api/shutdown", data=b"{}", headers={"Content-Type": "application/json"}, method="POST")
            with urlopen(req, timeout=0.4) as r:
                r.read()
        except Exception:
            pass
    try:
        if os.path.isfile(INSTANCE_FILE):
            os.remove(INSTANCE_FILE)
    except Exception:
        pass


def _try_forward_to_running_instance(pdf_paths: list[str]) -> bool:
    """If an instance is genuinely alive with a visible window, forward CLI PDF paths and focus it."""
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
        with urlopen(Request(base + "/api/health", method="GET"), timeout=0.8) as resp:
            if resp.status != 200:
                _cleanup_dead_instance("")
                return False
            health = json.loads(resp.read().decode("utf-8"))
            if not health.get("ok"):
                _cleanup_dead_instance("")
                return False

        has_window = _has_visible_app_window()
        hb_age = float(health.get("last_heartbeat_age", 999.0))
        client_alive = bool(health.get("has_client_ping", False)) and hb_age <= 120.0
        if not (has_window or client_alive):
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
            with urlopen(req, timeout=5.0) as open_resp:
                open_resp.read()
        if not _focus_existing_window():
            _cleanup_dead_instance(base)
            return False
        return True
    except Exception:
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

    from engine.pdf_ops import is_image_filename

    pdf_paths: list[str] = []
    for raw_arg in args:
        clean = str(raw_arg or "").strip().strip('"')
        if clean and (clean.lower().endswith(".pdf") or is_image_filename(clean)) and os.path.isfile(clean):
            pdf_paths.append(os.path.abspath(clean))

    if pdf_paths and _try_forward_to_running_instance(pdf_paths):
        return 0

    try:
        import cipher_updater
        _base_dir = os.path.dirname(os.path.abspath(__file__))
        cipher_updater.apply_pending_update(_base_dir)
        cipher_updater.start_background_update_check(_base_dir, delay_sec=4.0)
    except Exception:
        pass

    # Ensure Windows Explorer PDF thumbnail preview handler stays registered after installs/auto-updates
    try:
        from engine import win_assoc as _wa
        threading.Thread(target=_wa.ensure_pdf_thumbnail_handler, daemon=True, name="CipherPdfThumbReg").start()
    except Exception:
        pass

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
    _write_instance_file(port)

    # Pre-open any PDF files passed via command line or Open With
    for fp in pdf_paths:
        try:
            server.store.open_file(fp)
        except Exception:
            pass

    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()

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

    start_ts = time.time()
    try:
        # Stay alive while the app window is open, a dialog is active, or heartbeating (never die on minimize/dialog/F5)
        while not stop_event.is_set():
            time.sleep(1.0)
            since_ping = time.time() - server.last_heartbeat
            browser_alive = (proc is not None and proc.poll() is None)
            dialog_active = getattr(server, "dialog_open_count", 0) > 0
            if dialog_active:
                continue
            win_open = _has_visible_app_window()
            if server.has_client_ping:
                if since_ping > 18.0 and (not browser_alive) and (not win_open):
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
