"""Local ThreadingHTTPServer backend powering PrintShop PDF Studio."""

from __future__ import annotations

import base64
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import mimetypes
import os
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Dict, Optional, Tuple
from urllib.parse import unquote, urlparse, parse_qs
import uuid
import zipfile

import pymupdf

from engine import pdf_ops, printer, win_assoc
from engine.doc_store import DocumentStore
from engine.units import (
    delete_custom_sheet,
    get_ui_prefs,
    list_sheet_presets,
    save_custom_sheet,
    save_ui_prefs,
)

if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
    APP_DIR = os.path.abspath(sys._MEIPASS)
else:
    APP_DIR = os.path.dirname(os.path.abspath(__file__))
WEB_DIR = os.path.join(APP_DIR, "web")
DIALOG_HELPER = os.path.join(APP_DIR, "dialog_helper.py")


class StudioHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 64

    def __init__(
        self,
        server_address,
        RequestHandlerClass,
        store: DocumentStore,
        on_shutdown: Optional[Callable[[], None]] = None,
    ) -> None:
        self.store = store
        self.on_shutdown = on_shutdown
        self.started_at = time.time()
        self.last_heartbeat = self.started_at
        self.has_client_ping = False
        self.external_open_seq: int = 0
        self.external_open_doc_id: Optional[str] = None
        self.startup_warnings: list[str] = []
        self.dialog_open_count: int = 0
        self.jobs: Dict[str, Dict[str, Any]] = {}
        self.jobs_lock = threading.Lock()
        super().__init__(server_address, RequestHandlerClass)

    def server_close(self) -> None:
        try:
            self.store.shutdown()
        finally:
            super().server_close()


def _safe_subpath(root_dir: str, rel_path: str) -> Optional[str]:
    clean = unquote(rel_path or "").lstrip("/\\")
    if not clean:
        return None
    root = os.path.abspath(root_dir)
    full = os.path.abspath(os.path.join(root, clean))
    try:
        if os.path.commonpath([root, full]) != root:
            return None
    except ValueError:
        return None
    if not os.path.isfile(full):
        return None
    return full


def _win32_file_dialog(mode: str, title: str, default_name: str = "output.pdf") -> Dict:
    """Native Win32 Explorer Open / Save / Folder dialog via comdlg32.dll & shell32.dll.

    Uses a dedicated same-thread invisible topmost owner HWND (never cross-process Edge HWND!)
    and strict 64-bit ctypes signatures so GetOpenFileNameW / GetSaveFileNameW / SHBrowseForFolderW
    ALWAYS appear on top of the app window and never fail with ERROR_INVALID_WINDOW_HANDLE.
    """
    import ctypes
    from ctypes import wintypes

    class OPENFILENAMEW(ctypes.Structure):
        _fields_ = [
            ("lStructSize", wintypes.DWORD),
            ("hwndOwner", wintypes.HWND),
            ("hInstance", wintypes.HINSTANCE),
            ("lpstrFilter", ctypes.c_void_p),
            ("lpstrCustomFilter", ctypes.c_void_p),
            ("nMaxCustFilter", wintypes.DWORD),
            ("nFilterIndex", wintypes.DWORD),
            ("lpstrFile", ctypes.c_void_p),
            ("nMaxFile", wintypes.DWORD),
            ("lpstrFileTitle", ctypes.c_void_p),
            ("nMaxFileTitle", wintypes.DWORD),
            ("lpstrInitialDir", ctypes.c_void_p),
            ("lpstrTitle", ctypes.c_void_p),
            ("Flags", wintypes.DWORD),
            ("nFileOffset", wintypes.WORD),
            ("nFileExtension", wintypes.WORD),
            ("lpstrDefExt", ctypes.c_void_p),
            ("lCustData", ctypes.c_void_p),
            ("lpfnHook", ctypes.c_void_p),
            ("lpTemplateName", ctypes.c_void_p),
            ("pvReserved", ctypes.c_void_p),
            ("dwReserved", wintypes.DWORD),
            ("FlagsEx", wintypes.DWORD),
        ]

    class BROWSEINFOW(ctypes.Structure):
        _fields_ = [
            ("hwndOwner", wintypes.HWND),
            ("pidlRoot", ctypes.c_void_p),
            ("pszDisplayName", ctypes.c_void_p),
            ("lpszTitle", ctypes.c_void_p),
            ("ulFlags", wintypes.UINT),
            ("lpfn", ctypes.c_void_p),
            ("lParam", ctypes.c_void_p),
            ("iImage", ctypes.c_int),
        ]

    comdlg32 = ctypes.WinDLL("comdlg32", use_last_error=True)
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    ole32 = ctypes.WinDLL("ole32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)

    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    ole32.CoInitializeEx.restype = ctypes.c_long
    ole32.CoUninitialize.argtypes = []
    ole32.CoUninitialize.restype = None
    ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    ole32.CoTaskMemFree.restype = None

    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p,
    ]
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.DestroyWindow.argtypes = [wintypes.HWND]
    user32.DestroyWindow.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.BringWindowToTop.argtypes = [wintypes.HWND]
    user32.BringWindowToTop.restype = wintypes.BOOL
    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
    user32.AttachThreadInput.restype = wintypes.BOOL
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentThreadId.argtypes = []
    kernel32.GetCurrentThreadId.restype = wintypes.DWORD

    comdlg32.GetOpenFileNameW.argtypes = [ctypes.c_void_p]
    comdlg32.GetOpenFileNameW.restype = wintypes.BOOL
    comdlg32.GetSaveFileNameW.argtypes = [ctypes.c_void_p]
    comdlg32.GetSaveFileNameW.restype = wintypes.BOOL
    comdlg32.CommDlgExtendedError.argtypes = []
    comdlg32.CommDlgExtendedError.restype = wintypes.DWORD

    shell32.SHBrowseForFolderW.argtypes = [ctypes.c_void_p]
    shell32.SHBrowseForFolderW.restype = ctypes.c_void_p
    shell32.SHGetPathFromIDListW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    shell32.SHGetPathFromIDListW.restype = wintypes.BOOL

    co_hr = ole32.CoInitializeEx(None, 0x2)  # COINIT_APARTMENTTHREADED
    owner_hwnd = None
    try:
        # Same-thread invisible topmost owner HWND + brief AttachThreadInput to Edge's foreground thread
        # guarantees the Explorer Open/Save/Folder dialog ALWAYS opens ON TOP of Edge with focus!
        WS_EX_TOPMOST = 0x00000008
        WS_EX_TOOLWINDOW = 0x00000080
        WS_POPUP = 0x80000000
        owner_hwnd = user32.CreateWindowExW(
            WS_EX_TOPMOST | WS_EX_TOOLWINDOW,
            "STATIC",
            "",
            WS_POPUP,
            0, 0, 0, 0,
            None, None, None, None,
        )
        if owner_hwnd:
            fg_hwnd = user32.GetForegroundWindow()
            cur_tid = kernel32.GetCurrentThreadId()
            fg_tid = user32.GetWindowThreadProcessId(fg_hwnd, None) if fg_hwnd else 0
            attached = False
            if fg_tid and fg_tid != cur_tid:
                attached = bool(user32.AttachThreadInput(fg_tid, cur_tid, True))
            try:
                user32.BringWindowToTop(owner_hwnd)
                user32.SetForegroundWindow(owner_hwnd)
            finally:
                if attached:
                    user32.AttachThreadInput(fg_tid, cur_tid, False)

        if mode == "folder":
            disp_buf = ctypes.create_unicode_buffer(260)
            path_buf = ctypes.create_unicode_buffer(4096)
            title_buf = ctypes.create_unicode_buffer(str(title or "اختر مجلد الحفظ"))
            bi = BROWSEINFOW()
            bi.hwndOwner = owner_hwnd
            bi.pszDisplayName = ctypes.addressof(disp_buf)
            bi.lpszTitle = ctypes.addressof(title_buf)
            bi.ulFlags = 0x0001 | 0x0040  # BIF_RETURNONLYFSDIRS | BIF_NEWDIALOGSTYLE
            pidl = shell32.SHBrowseForFolderW(ctypes.byref(bi))
            if not pidl:
                return {"cancelled": True, "paths": [], "path": ""}
            try:
                if shell32.SHGetPathFromIDListW(pidl, ctypes.addressof(path_buf)):
                    chosen_dir = path_buf.value.strip()
                    if chosen_dir:
                        return {"cancelled": False, "paths": [chosen_dir], "path": chosen_dir}
            finally:
                ole32.CoTaskMemFree(pidl)
            return {"cancelled": True, "paths": [], "path": ""}

        buf_size = 65536
        file_buf = ctypes.create_unicode_buffer(buf_size)
        if mode == "save" and default_name:
            clean_def = os.path.basename(str(default_name))[:240]
            file_buf.value = clean_def

        if mode == "save":
            filter_buf = ctypes.create_unicode_buffer("PDF Files (*.pdf)\0*.pdf\0All Files (*.*)\0*.*\0\0")
        else:
            filter_buf = ctypes.create_unicode_buffer(
                "PDF & Images (*.pdf;*.png;*.jpg;*.jpeg;*.webp;*.bmp;*.tif;*.tiff;*.gif)\0"
                "*.pdf;*.png;*.jpg;*.jpeg;*.webp;*.bmp;*.tif;*.tiff;*.gif\0"
                "PDF Files (*.pdf)\0*.pdf\0"
                "Images (*.png;*.jpg;*.jpeg;*.webp;*.bmp;*.tif;*.tiff;*.gif)\0"
                "*.png;*.jpg;*.jpeg;*.webp;*.bmp;*.tif;*.tiff;*.gif\0"
                "All Files (*.*)\0*.*\0\0"
            )
        title_buf = ctypes.create_unicode_buffer(
            str(title or ("حفظ ملف PDF باسم" if mode == "save" else "اختر ملف PDF أو صورة"))
        )
        def_ext_buf = ctypes.create_unicode_buffer("pdf")

        ofn = OPENFILENAMEW()
        ofn.lStructSize = ctypes.sizeof(OPENFILENAMEW)
        ofn.hwndOwner = owner_hwnd
        ofn.lpstrFilter = ctypes.addressof(filter_buf)
        ofn.nFilterIndex = 1
        ofn.lpstrFile = ctypes.addressof(file_buf)
        ofn.nMaxFile = buf_size
        ofn.lpstrTitle = ctypes.addressof(title_buf)
        ofn.lpstrDefExt = ctypes.addressof(def_ext_buf)

        OFN_EXPLORER = 0x00080000
        OFN_ALLOWMULTISELECT = 0x00000200
        OFN_FILEMUSTEXIST = 0x00001000
        OFN_PATHMUSTEXIST = 0x00000800
        OFN_OVERWRITEPROMPT = 0x00000002
        OFN_NOCHANGEDIR = 0x00000008

        if mode == "save":
            ofn.Flags = OFN_EXPLORER | OFN_PATHMUSTEXIST | OFN_OVERWRITEPROMPT | OFN_NOCHANGEDIR
            ok = bool(comdlg32.GetSaveFileNameW(ctypes.byref(ofn)))
            if not ok:
                err = int(comdlg32.CommDlgExtendedError() or 0)
                if err != 0:
                    return {"cancelled": True, "paths": [], "path": "", "unsupported": True, "error": f"comdlg32 0x{err:x}"}
                return {"cancelled": True, "paths": [], "path": ""}
            chosen = file_buf.value.strip()
            if chosen and not chosen.lower().endswith(".pdf"):
                chosen += ".pdf"
            return {"cancelled": not bool(chosen), "paths": [chosen] if chosen else [], "path": chosen}

        # Open mode (single or multi-select)
        ofn.Flags = OFN_EXPLORER | OFN_ALLOWMULTISELECT | OFN_FILEMUSTEXIST | OFN_PATHMUSTEXIST | OFN_NOCHANGEDIR
        ok = bool(comdlg32.GetOpenFileNameW(ctypes.byref(ofn)))
        if not ok:
            err = int(comdlg32.CommDlgExtendedError() or 0)
            if err != 0:
                return {"cancelled": True, "paths": [], "path": "", "unsupported": True, "error": f"comdlg32 0x{err:x}"}
            return {"cancelled": True, "paths": [], "path": ""}

        # Parse double-null-terminated multi-select buffer:
        # Single file: "C:\dir\a.pdf\0\0"
        # Multi-file:  "C:\dir\0a.pdf\0b.pdf\0\0"
        raw_txt = ctypes.wstring_at(file_buf, buf_size)
        end_idx = raw_txt.find("\0\0")
        if end_idx >= 0:
            raw_txt = raw_txt[:end_idx]
        parts = [p for p in raw_txt.split("\0") if p]
        if not parts:
            return {"cancelled": True, "paths": [], "path": ""}
        if len(parts) == 1:
            paths = [parts[0]]
        else:
            base_dir = parts[0]
            paths = [os.path.join(base_dir, fn) for fn in parts[1:]]
        def _exists_file(p: str) -> bool:
            if os.path.isfile(p):
                return True
            if os.name == "nt" and len(p) >= 240:
                lp = ("\\\\?\\UNC\\" + p[2:]) if p.startswith("\\\\") else ("\\\\?\\" + os.path.abspath(p))
                return os.path.isfile(lp)
            return False

        paths = [os.path.abspath(p) for p in paths if _exists_file(p)]
        if not paths:
            return {"cancelled": True, "paths": [], "path": ""}
        return {"cancelled": False, "paths": paths, "path": paths[0]}
    finally:
        if owner_hwnd:
            try:
                user32.DestroyWindow(owner_hwnd)
            except Exception:
                pass
        if co_hr in (0, 1):
            ole32.CoUninitialize()


def _run_native_dialog(mode: str, title: str, default_name: str = "output.pdf") -> Dict:
    if mode in ("open", "save", "folder") and os.name == "nt":
        try:
            return _win32_file_dialog(mode, title, default_name)
        except Exception:
            pass
    if getattr(sys, "frozen", False) or not os.path.isfile(DIALOG_HELPER):
        return {"cancelled": True, "paths": [], "path": "", "unsupported": True}
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    cmd = [
        sys.executable,
        DIALOG_HELPER,
        "--mode",
        mode,
        "--title",
        title,
        "--default-name",
        default_name,
    ]
    res = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        creationflags=flags,
        timeout=300,
    )
    if res.returncode != 0 or not res.stdout.strip():
        return {"cancelled": True, "paths": [], "path": ""}
    return json.loads(res.stdout.strip())


def _safe_filename(base: str, suffix: str) -> str:
    stem = str(base or "document").removesuffix(".pdf").removesuffix(".PDF")
    return f"{stem}_{suffix}.pdf"


class StudioRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _drain_unread_body(self) -> None:
        if getattr(self, "_body_consumed", False) or self.command not in ("POST", "PUT", "PATCH"):
            return
        try:
            rem = int(self.headers.get("Content-Length", "0") or 0)
        except Exception:
            rem = 0
        if 0 < rem <= 1024 * 1024:
            try:
                self.rfile.read(rem)
            except Exception:
                self.close_connection = True
        elif rem > 1024 * 1024:
            self.close_connection = True
        self._body_consumed = True

    def _send_bytes(self, status: int, content_type: str, data: bytes, extra_headers: Optional[Dict[str, str]] = None) -> None:
        self._drain_unread_body()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        has_cc = extra_headers and any(k.lower() == "cache-control" for k in extra_headers)
        if not has_cc:
            self.send_header("Cache-Control", "no-store")
        if self.close_connection:
            self.send_header("Connection", "close")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _send_json(self, status: int, obj: Any) -> None:
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, "application/json; charset=utf-8", raw)

    def _read_uploaded_pdf(self) -> Tuple[str, bytes]:
        ct = (self.headers.get("Content-Type") or "").lower()
        if "application/json" in ct:
            body = self._read_json()
            name = body.get("name") or "uploaded.pdf"
            raw = base64.b64decode(body.get("data_base64") or "")
        else:
            raw = self._read_body()
            name = unquote(self.headers.get("X-Filename") or "uploaded.pdf")
        return name, raw

    def _read_body(self, max_bytes: int = 250 * 1024 * 1024) -> bytes:
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length <= 0:
            self._body_consumed = True
            return b""
        if length > max_bytes:
            raise ValueError("حجم الطلب يتجاوز الحد الأقصى المسموح.")
        data = self.rfile.read(length)
        self._body_consumed = True
        return data

    def _read_json(self) -> Dict:
        raw = self._read_body(25 * 1024 * 1024)
        if not raw:
            return {}
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else {}

    def _serve_static(self, rel_path: str) -> None:
        clean = unquote(rel_path or "").lstrip("/\\")
        if not clean:
            clean = "index.html"
        full_path = _safe_subpath(WEB_DIR, clean)
        if not full_path:
            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "الملف غير موجود."})
            return
        mime, _ = mimetypes.guess_type(full_path)
        if not mime:
            if full_path.endswith(".js"):
                mime = "application/javascript; charset=utf-8"
            elif full_path.endswith(".css"):
                mime = "text/css; charset=utf-8"
            elif full_path.endswith(".html"):
                mime = "text/html; charset=utf-8"
            else:
                mime = "application/octet-stream"
        elif mime.startswith("text/") or "javascript" in mime:
            mime = f"{mime}; charset=utf-8"
        with open(full_path, "rb") as f:
            data = f.read()
        if clean.lower() == "index.html":
            try:
                saved_theme = get_ui_prefs().get("theme", "dark")
                if saved_theme == "light":
                    html_txt = data.decode("utf-8")
                    html_txt = html_txt.replace('data-theme="dark"', 'data-theme="light"', 1)
                    html_txt = html_txt.replace(
                        'id="btn-theme-toggle" class="tb-icon-btn" title="تبديل المظهر (داكن / فاتح)">☀️',
                        'id="btn-theme-toggle" class="tb-icon-btn" title="تبديل المظهر (داكن / فاتح)">🌙',
                        1,
                    )
                    data = html_txt.encode("utf-8")
            except Exception:
                pass
        self._send_bytes(HTTPStatus.OK, mime, data)

    def do_GET(self) -> None:
        self._body_consumed = False
        try:
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)
            store: DocumentStore = self.server.store

            if path == "/api/health":
                now_t = time.time()
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "docs_count": len(store.list_docs()),
                        "has_client_ping": bool(self.server.has_client_ping),
                        "last_heartbeat_age": round(max(0.0, now_t - self.server.last_heartbeat), 2),
                        "uptime_sec": round(max(0.0, now_t - getattr(self.server, "started_at", now_t)), 2),
                    },
                )
                return

            if path == "/api/prefs/ui":
                self._send_json(HTTPStatus.OK, {"ok": True, "prefs": get_ui_prefs()})
                return

            if path == "/api/presets/sheets":
                self._send_json(HTTPStatus.OK, {"ok": True, "presets": list_sheet_presets()})
                return

            if path == "/api/printers":
                refresh = (qs.get("refresh") or ["0"])[0].strip().lower() in ("1", "true", "yes")
                self._send_json(
                    HTTPStatus.OK,
                    {"ok": True, **printer.list_printers(force_refresh=refresh, include_cached_settings=True)},
                )
                return

            if path == "/api/printers/settings":
                pname = unquote((qs.get("printer") or [""])[0]).strip()
                refresh = (qs.get("refresh") or ["0"])[0].strip().lower() in ("1", "true", "yes")
                self._send_json(HTTPStatus.OK, printer.get_printer_settings(pname, force_refresh=refresh))
                return

            if path == "/api/system/default-pdf-status":
                self._send_json(HTTPStatus.OK, {"ok": True, **win_assoc.get_pdf_association_status()})
                return

            if path == "/api/docs":
                warnings = list(self.server.startup_warnings)
                self.server.startup_warnings.clear()
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "docs": store.list_docs(),
                        "recent": store.list_recent_files(),
                        "warnings": warnings,
                    },
                )
                return

            parts = [p for p in path.split("/") if p]
            if len(parts) == 3 and parts[0] == "api" and parts[1] == "jobs":
                job_id = parts[2]
                with self.server.jobs_lock:
                    job = self.server.jobs.get(job_id)
                    snap = None if job is None else {
                        "job_id": job["job_id"],
                        "status": job["status"],
                        "percent": job["percent"],
                        "stage": job["stage"],
                        "processed": job["processed"],
                        "total": job["total"],
                        "error": job["error"],
                        "result": job["result"],
                    }
                if snap is None:
                    self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "المهمة غير موجودة."})
                else:
                    self._send_json(HTTPStatus.OK, {"ok": True, "job": snap})
                return

            # /api/docs/<id>/info | /pdf | /page/<pno>.png | /thumb/<pno>.png
            if len(parts) >= 4 and parts[0] == "api" and parts[1] == "docs":
                doc_id = parts[2]
                sub = parts[3]
                if sub == "info":
                    self._send_json(HTTPStatus.OK, {"ok": True, "doc": store.get_doc_info(doc_id)})
                    return
                if sub == "pdf":
                    pdf_bytes = store.get_bytes(doc_id)
                    self._send_bytes(
                        HTTPStatus.OK,
                        "application/pdf",
                        pdf_bytes,
                        {"Content-Disposition": "inline"},
                    )
                    return
                if sub in ("page", "thumb") and len(parts) >= 5:
                    file_part = parts[4]
                    ext = file_part.rsplit(".", 1)[-1].lower() if "." in file_part else "png"
                    fmt_q = (qs.get("fmt") or [ext])[0].lower()
                    is_jpg = fmt_q in ("jpg", "jpeg")
                    p_str = unquote(file_part.split(".")[0]).strip()
                    scale = float((qs.get("scale") or ["1.5"])[0])
                    if p_str.isdigit():
                        img = store.render_page_image(
                            doc_id,
                            max(1, int(p_str)),
                            scale=scale,
                            is_thumb=(sub == "thumb"),
                            fmt="jpg" if is_jpg else "png",
                        )
                        cc_hdr = {"Cache-Control": "private, max-age=86400, immutable"} if qs.get("rev") else None
                    else:
                        img = store.render_page_image(
                            doc_id,
                            1,
                            scale=scale,
                            is_thumb=(sub == "thumb"),
                            fmt="jpg" if is_jpg else "png",
                            page_key=p_str,
                        )
                        cc_hdr = {"Cache-Control": "private, max-age=86400, immutable"}
                    self._send_bytes(
                        HTTPStatus.OK,
                        "image/jpeg" if is_jpg else "image/png",
                        img,
                        cc_hdr,
                    )
                    return

            if path.startswith("/assets/"):
                asset_path = _safe_subpath(os.path.join(APP_DIR, "assets"), path[len("/assets/"):])
                if asset_path:
                    mime, _ = mimetypes.guess_type(asset_path)
                    with open(asset_path, "rb") as f:
                        self._send_bytes(HTTPStatus.OK, mime or "application/octet-stream", f.read())
                    return
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "الملف غير موجود."})
                return

            self._serve_static(path if path != "/" else "index.html")
        except KeyError as e:
            self.close_connection = True
            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": str(e)})
        except Exception as e:
            self.close_connection = True
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(e)})

    def do_DELETE(self) -> None:
        self._body_consumed = False
        try:
            path = urlparse(self.path).path
            parts = [p for p in path.split("/") if p]
            store: DocumentStore = self.server.store
            if len(parts) == 3 and parts[0] == "api" and parts[1] == "docs":
                closed = store.close_doc(parts[2])
                remaining = store.list_docs()
                printer_reset = False
                if not remaining:
                    printer.reset_session_print_settings()
                    printer_reset = True
                self._send_json(
                    HTTPStatus.OK,
                    {"ok": closed, "docs": remaining, "printer_reset": printer_reset},
                )
                return
            if len(parts) == 4 and parts[0] == "api" and parts[1] == "presets" and parts[2] == "sheets":
                removed = delete_custom_sheet(parts[3])
                self._send_json(HTTPStatus.OK, {"ok": removed, "presets": list_sheet_presets()})
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "المسار غير موجود."})
        except Exception as e:
            self.close_connection = True
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(e)})

    def do_POST(self) -> None:
        self._body_consumed = False
        try:
            path = urlparse(self.path).path
            parts = [p for p in path.split("/") if p]
            store: DocumentStore = self.server.store

            if path == "/api/heartbeat":
                self.server.last_heartbeat = time.time()
                self.server.has_client_ping = True
                warnings = list(self.server.startup_warnings)
                if warnings:
                    self.server.startup_warnings.clear()
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "external_open_seq": self.server.external_open_seq,
                        "external_open_doc_id": self.server.external_open_doc_id,
                        "doc_ids": [d["doc_id"] for d in store.list_docs()],
                        "warnings": warnings,
                    },
                )
                return

            if path == "/api/prefs/ui":
                body = self._read_json()
                saved = save_ui_prefs(body)
                self._send_json(HTTPStatus.OK, {"ok": True, "prefs": saved})
                return

            if path == "/api/system/set-default-pdf":
                body = self._read_json()
                res = win_assoc.open_windows_default_apps_ui(open_settings=bool(body.get("open_settings", True)))
                self._send_json(HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST, res)
                return

            if path == "/api/shutdown":
                self._send_json(HTTPStatus.OK, {"ok": True})
                if self.server.on_shutdown:
                    threading.Thread(target=self.server.on_shutdown, daemon=True).start()
                return

            if path == "/api/presets/sheets":
                body = self._read_json()
                entry = save_custom_sheet(
                    name=body.get("name", ""),
                    w_cm=float(body.get("w_cm", 0)),
                    h_cm=float(body.get("h_cm", 0)),
                )
                self._send_json(HTTPStatus.OK, {"ok": True, "preset": entry, "presets": list_sheet_presets()})
                return

            if path == "/api/printers/properties":
                body = self._read_json()
                res = printer.open_printer_properties(body.get("printer", ""), app_cfg=body)
                self._send_json(HTTPStatus.OK, res)
                return

            if path == "/api/printers/sync":
                body = self._read_json()
                res = printer.sync_printer_settings(body.get("printer", ""), body)
                self._send_json(HTTPStatus.OK, res)
                return

            if len(parts) == 4 and parts[0] == "api" and parts[1] == "jobs" and parts[3] == "cancel":
                self._drain_unread_body()
                job_id = parts[2]
                with self.server.jobs_lock:
                    job = self.server.jobs.get(job_id)
                    if job is not None:
                        job["cancel_event"].set()
                self._send_json(HTTPStatus.OK, {"ok": True})
                return

            if path == "/api/dialog/open":
                body = self._read_json()
                self.server.dialog_open_count += 1
                try:
                    dlg = _run_native_dialog("open", body.get("title", "اختر ملف PDF أو أكثر"))
                finally:
                    self.server.dialog_open_count = max(0, self.server.dialog_open_count - 1)
                    self.server.last_heartbeat = time.time()
                if dlg.get("unsupported"):
                    self._send_json(HTTPStatus.OK, {"ok": True, "cancelled": True, "unsupported": True, "docs": []})
                    return
                if dlg.get("cancelled"):
                    self._send_json(HTTPStatus.OK, {"ok": True, "cancelled": True, "docs": []})
                    return
                opened = []
                temps = []
                if body.get("load_as_temp"):
                    for fp in dlg["paths"]:
                        fname = os.path.basename(fp)
                        with open(fp, "rb") as fh:
                            raw = fh.read()
                        if pdf_ops.is_image_filename(fname):
                            raw, _pc = pdf_ops.image_bytes_to_pdf_bytes(raw, fname)
                            fname = (os.path.splitext(fname)[0] or "image") + ".pdf"
                        temps.append(store.put_temp_file(fname, raw))
                elif body.get("auto_open", True):
                    for fp in dlg["paths"]:
                        opened.append(store.open_file(fp))
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "cancelled": False,
                        "paths": dlg["paths"],
                        "docs": opened,
                        "temps": temps,
                        "all_docs": store.list_docs(),
                    },
                )
                return

            if path == "/api/dialog/save":
                body = self._read_json()
                self.server.dialog_open_count += 1
                try:
                    dlg = _run_native_dialog(
                        "save",
                        body.get("title", "حفظ ملف PDF باسم"),
                        body.get("default_name", "document.pdf"),
                    )
                finally:
                    self.server.dialog_open_count = max(0, self.server.dialog_open_count - 1)
                    self.server.last_heartbeat = time.time()
                self._send_json(HTTPStatus.OK, {"ok": True, **dlg})
                return

            if path == "/api/dialog/folder":
                body = self._read_json()
                self.server.dialog_open_count += 1
                try:
                    dlg = _run_native_dialog("folder", body.get("title", "اختر مجلد الحفظ"))
                finally:
                    self.server.dialog_open_count = max(0, self.server.dialog_open_count - 1)
                    self.server.last_heartbeat = time.time()
                self._send_json(HTTPStatus.OK, {"ok": True, **dlg})
                return

            if path == "/api/docs/open-path":
                body = self._read_json()
                paths = body.get("paths") or ([body["path"]] if body.get("path") else [])
                is_ext = bool(body.get("external"))
                opened = []
                errors = []
                for p in paths:
                    if not p:
                        continue
                    try:
                        opened.append(store.open_file(p))
                    except Exception as exc:
                        if not is_ext:
                            raise
                        errors.append(f"تعذر فتح «{os.path.basename(str(p))}»: {exc}")
                if is_ext and errors:
                    self.server.startup_warnings.extend(errors)
                if is_ext and opened:
                    self.server.external_open_seq += 1
                    self.server.external_open_doc_id = opened[-1]["doc_id"]
                self._send_json(
                    HTTPStatus.OK,
                    {"ok": True, "docs": opened, "errors": errors, "all_docs": store.list_docs()},
                )
                return

            if path == "/api/docs/upload":
                name, raw = self._read_uploaded_pdf()
                if pdf_ops.is_image_filename(name):
                    pdf_raw, _pc = pdf_ops.image_bytes_to_pdf_bytes(raw, name)
                    stem = os.path.splitext(name)[0] or "image"
                    info = store.create_from_bytes(f"{stem}.pdf", pdf_raw, source_path=None, dirty=True)
                else:
                    info = store.create_from_bytes(name, raw, source_path=None, dirty=False)
                self._send_json(HTTPStatus.OK, {"ok": True, "doc": info, "all_docs": store.list_docs()})
                return

            if path == "/api/docs/reorder":
                body = self._read_json()
                order = [str(x) for x in (body.get("order") or []) if x]
                self._send_json(HTTPStatus.OK, {"ok": True, "all_docs": store.reorder_docs(order)})
                return

            if path == "/api/temp-upload":
                name, raw = self._read_uploaded_pdf()
                tinfo = store.put_temp_file(name, raw)
                self._send_json(HTTPStatus.OK, {"ok": True, "temp": tinfo})
                return

            if path == "/api/ops/merge":
                body = self._read_json()
                items = body.get("items") or []
                buffers = []
                origin_doc_id = None
                origin_src_bytes = None
                origin_src_name = ""
                if items:
                    for item in items:
                        itype = (item.get("type") or "").strip()
                        if itype == "doc" and item.get("doc_id"):
                            b = store.get_bytes(item["doc_id"])
                            if origin_doc_id is None:
                                origin_doc_id = item["doc_id"]
                                origin_src_bytes = b
                                origin_src_name = store.get_name(item["doc_id"])
                            buffers.append(b)
                        elif itype == "temp" and item.get("temp_id"):
                            buffers.append(store.get_temp_file(item["temp_id"])[1])
                        elif itype == "path" and item.get("path"):
                            with open(item["path"], "rb") as f:
                                buffers.append(f.read())
                else:
                    doc_ids = body.get("doc_ids") or []
                    file_paths = body.get("file_paths") or []
                    for did in doc_ids:
                        b = store.get_bytes(did)
                        if origin_doc_id is None:
                            origin_doc_id = did
                            origin_src_bytes = b
                            origin_src_name = store.get_name(did)
                        buffers.append(b)
                    for fp in file_paths:
                        with open(fp, "rb") as f:
                            buffers.append(f.read())
                if len(buffers) < 2:
                    raise ValueError("أضف ملفين على الأقل لتنفيذ الدمج.")
                merged_bytes, meta = pdf_ops.merge_pdfs(buffers)
                info = store.create_from_bytes(
                    body.get("output_name") or "مستند_مدمج.pdf",
                    merged_bytes,
                    dirty=True,
                    origin_doc_id=origin_doc_id,
                    origin_action_label="دمج ملفات PDF",
                    origin_source_bytes=origin_src_bytes,
                    origin_source_name=origin_src_name,
                )
                self._send_json(HTTPStatus.OK, {"ok": True, "doc": info, "meta": meta, "all_docs": store.list_docs()})
                return

            # Document-scoped endpoints: /api/docs/<id>/...
            if len(parts) >= 4 and parts[0] == "api" and parts[1] == "docs":
                doc_id = parts[2]
                sub = parts[3]

                if sub == "search":
                    body = self._read_json()
                    self._send_json(HTTPStatus.OK, {"ok": True, **store.search_text(doc_id, body.get("query", ""))})
                    return

                if sub == "undo":
                    info = store.undo(doc_id)
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "ok": True,
                            "doc": info if info.get("doc_id") else None,
                            "all_docs": store.list_docs(),
                            "undone_label": info.get("undone_label", ""),
                            "closed_doc_ids": info.get("closed_doc_ids", []),
                        },
                    )
                    return

                if sub == "redo":
                    info = store.redo(doc_id)
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "ok": True,
                            "doc": info,
                            "all_docs": store.list_docs(),
                            "redone_label": info.get("redone_label", ""),
                        },
                    )
                    return

                if sub == "save":
                    body = self._read_json()
                    info = store.save_doc(doc_id, body.get("path"))
                    self._send_json(HTTPStatus.OK, {"ok": True, "doc": info})
                    return

                if sub == "mark-clean":
                    body = self._read_json()
                    info = store.mark_clean(doc_id, body.get("name"))
                    self._send_json(HTTPStatus.OK, {"ok": True, "doc": info})
                    return

                if sub == "ops" and len(parts) >= 5 and parts[4] == "insert-image":
                    qs = parse_qs(urlparse(self.path).query)
                    where = (qs.get("where", ["after_current"])[0] or "after_current").strip().lower()
                    cur_p = max(1, int((qs.get("current_page", ["1"])[0] or "1")))
                    match_sz = (qs.get("match_page_size", ["1"])[0] or "1").strip().lower() not in ("0", "false", "no")
                    img_name, img_raw = self._read_uploaded_pdf()

                    cur_info = store.get_doc_info(doc_id)
                    n_main = max(1, int(cur_info.get("page_count") or 1))
                    target_rect = store.get_page_rect(doc_id, cur_p) if match_sz else None

                    img_pdf_bytes, added_n = pdf_ops.image_bytes_to_pdf_bytes(
                        img_raw, img_name, target_page_rect=target_rect
                    )
                    upd, meta = store.apply_insert_pages_fast(
                        doc_id,
                        {
                            "insert_type": "from_file",
                            "where": where,
                            "current_page": min(n_main, cur_p),
                            "count": 1,
                        },
                        source_pdf_bytes=img_pdf_bytes,
                        action_label=f"إضافة صورة: {img_name}",
                    )
                    if where in ("end", "after_last"):
                        inserted_page = n_main + 1
                    elif where in ("start", "before_first"):
                        inserted_page = 1
                    elif where == "before_current":
                        inserted_page = min(n_main, cur_p)
                    else:
                        inserted_page = min(n_main, cur_p) + 1
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "ok": True,
                            "updated_doc": upd,
                            "inserted_page": inserted_page,
                            "added_count": added_n,
                            "meta": meta,
                            "all_docs": store.list_docs(),
                        },
                    )
                    return

                if sub == "ops" and len(parts) >= 5 and parts[4] == "insert-images":
                    body_imgs = self._read_json()
                    images_list = body_imgs.get("images") or []
                    if not images_list:
                        raise ValueError("لم يتم إرسال أي صور للإضافة.")
                    where = str(body_imgs.get("where") or "after_current").strip().lower()
                    cur_p = max(1, int(body_imgs.get("current_page") or 1))
                    match_sz = bool(body_imgs.get("match_page_size", True))

                    cur_info = store.get_doc_info(doc_id)
                    n_main = max(1, int(cur_info.get("page_count") or 1))
                    target_rect = store.get_page_rect(doc_id, cur_p) if match_sz else None

                    merged_imgs = pymupdf.open()
                    added_total = 0
                    first_name = ""
                    try:
                        for item in images_list:
                            iname = str(item.get("name") or "image.png")
                            if not first_name:
                                first_name = iname
                            raw_img = base64.b64decode(item.get("data_base64") or "")
                            if not raw_img:
                                continue
                            one_pdf, cnt = pdf_ops.image_bytes_to_pdf_bytes(
                                raw_img, iname, target_page_rect=target_rect
                            )
                            with pymupdf.open(stream=one_pdf, filetype="pdf") as one_doc:
                                merged_imgs.insert_pdf(one_doc)
                            added_total += cnt
                        if len(merged_imgs) == 0:
                            raise ValueError("تعذر قراءة الصور المرسلة.")
                        batch_pdf_bytes = merged_imgs.tobytes(garbage=0)
                    finally:
                        merged_imgs.close()

                    lbl = f"إضافة صورة: {first_name}" if added_total == 1 else f"إضافة {added_total} صور"
                    upd, meta = store.apply_insert_pages_fast(
                        doc_id,
                        {
                            "insert_type": "from_file",
                            "where": where,
                            "current_page": min(n_main, cur_p),
                            "count": 1,
                        },
                        source_pdf_bytes=batch_pdf_bytes,
                        action_label=lbl,
                    )
                    if where in ("end", "after_last"):
                        inserted_page = n_main + 1
                    elif where in ("start", "before_first"):
                        inserted_page = 1
                    elif where == "before_current":
                        inserted_page = min(n_main, cur_p)
                    else:
                        inserted_page = min(n_main, cur_p) + 1
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "ok": True,
                            "updated_doc": upd,
                            "inserted_page": inserted_page,
                            "added_count": added_total,
                            "meta": meta,
                            "all_docs": store.list_docs(),
                        },
                    )
                    return

                body = self._read_json()
                src_name = store.get_name(doc_id)
                _src_bytes_box: list[Optional[bytes]] = [None]

                def get_src_bytes() -> bytes:
                    if _src_bytes_box[0] is None:
                        _src_bytes_box[0] = store.get_bytes(doc_id)
                    return _src_bytes_box[0]

                if sub == "preview" and len(parts) >= 5:
                    kind = parts[4]
                    if kind == "booklet":
                        self._send_json(HTTPStatus.OK, {"ok": True, "preview": pdf_ops.compute_booklet_preview(get_src_bytes(), body)})
                        return
                    if kind == "grid":
                        self._send_json(
                            HTTPStatus.OK,
                            {"ok": True, "preview": pdf_ops.compute_grid_layout(get_src_bytes(), mode=body.get("mode", "step_repeat"), opts=body)},
                        )
                        return
                    if kind == "trim-shift":
                        self._send_json(HTTPStatus.OK, {"ok": True, "preview": pdf_ops.compute_trim_shift_preview(get_src_bytes(), body)})
                        return
                    if kind == "print":
                        dims = store.get_page_trim_dims(doc_id)
                        self._send_json(HTTPStatus.OK, {"ok": True, "preview": printer.compute_print_preview_from_dims(dims, body)})
                        return
                    if kind == "slides":
                        self._send_json(HTTPStatus.OK, {"ok": True, "preview": pdf_ops.compute_slides_layout(get_src_bytes(), body)})
                        return
                    if kind == "resize-place":
                        self._send_json(HTTPStatus.OK, {"ok": True, "preview": pdf_ops.compute_resize_place_layout(get_src_bytes(), body)})
                        return
                    if kind == "compress":
                        self._send_json(HTTPStatus.OK, {"ok": True, "preview": pdf_ops.inspect_compress_potential(get_src_bytes(), body)})
                        return

                if sub == "clipboard" and len(parts) >= 5 and parts[4] == "copy":
                    pages = [int(p) for p in (body.get("pages") or [])]
                    if not pages and body.get("page"):
                        pages = [int(body["page"])]
                    ext_b = store.extract_pages_fast(doc_id, pages)
                    tinfo = store.put_temp_file(f"clipboard_{src_name}", ext_b)
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "ok": True,
                            "clipboard": {
                                "temp_id": tinfo["temp_id"],
                                "source_doc_id": doc_id,
                                "source_name": src_name,
                                "pages": pages,
                                "page_count": tinfo["page_count"],
                            },
                        },
                    )
                    return

                if sub == "ops" and len(parts) >= 5:
                    op = parts[4]
                    if op == "page-tools":
                        upd, meta = store.apply_page_tools_fast(doc_id, body)
                        self._send_json(HTTPStatus.OK, {"ok": True, "updated_doc": upd, "meta": meta, "all_docs": store.list_docs()})
                        return

                    if op == "transfer-pages":
                        pages = [int(p) for p in (body.get("pages") or [])]
                        if not pages:
                            raise ValueError("لم يتم تحديد صفحات للنقل.")
                        ext_b = store.extract_pages_fast(doc_id, pages)
                        create_new = bool(body.get("create_new", False))
                        target_doc_id = str(body.get("target_doc_id") or "").strip()
                        if create_new or not target_doc_id:
                            new_name = _safe_filename(src_name, f"صفحة_{pages[0]}" if len(pages) == 1 else f"{len(pages)}_صفحات")
                            new_info = store.create_from_bytes(new_name, ext_b, source_path=None, dirty=True)
                            self._send_json(
                                HTTPStatus.OK,
                                {
                                    "ok": True,
                                    "created_docs": [new_info],
                                    "added_count": len(pages),
                                    "all_docs": store.list_docs(),
                                },
                            )
                            return
                        dst_info = store.get_doc_info(target_doc_id)
                        dst_prev_n = max(1, int(dst_info.get("page_count") or 1))
                        lbl = f"إضافة {len(pages)} صفحة من {src_name}"
                        upd, meta = store.apply_insert_pages_fast(
                            target_doc_id,
                            {
                                "insert_type": "from_file",
                                "where": "after_last",
                                "current_page": dst_prev_n,
                                "count": 1,
                            },
                            source_pdf_bytes=ext_b,
                            action_label=lbl,
                        )
                        self._send_json(
                            HTTPStatus.OK,
                            {
                                "ok": True,
                                "updated_doc": upd,
                                "inserted_page": dst_prev_n + 1,
                                "added_count": len(pages),
                                "meta": meta,
                                "all_docs": store.list_docs(),
                            },
                        )
                        return

                    if op == "insert-pages":
                        ext_bytes = None
                        if body.get("source_temp_id"):
                            _tname, ext_bytes = store.get_temp_file(body["source_temp_id"])
                        elif body.get("source_doc_id"):
                            ext_bytes = store.get_bytes(body["source_doc_id"])
                        elif body.get("source_file_path"):
                            with open(body["source_file_path"], "rb") as f:
                                ext_bytes = f.read()
                        where_norm = str(body.get("where") or "after_current").strip().lower()
                        if where_norm != "as_new_doc" and not body.get("create_new", False):
                            upd, meta = store.apply_insert_pages_fast(
                                doc_id, body, source_pdf_bytes=ext_bytes, action_label="إدراج صفحات"
                            )
                            self._send_json(HTTPStatus.OK, {"ok": True, "updated_doc": upd, "meta": meta, "all_docs": store.list_docs()})
                            return
                        src_bytes = get_src_bytes()
                        out_b, meta = pdf_ops.insert_pages(src_bytes, body, source_pdf_bytes=ext_bytes)
                        created = store.create_derived_batch(
                            [(_safe_filename(src_name, "صفحات_مدرجة"), out_b)],
                            origin_doc_id=doc_id,
                            action_label="إدراج صفحات",
                            origin_source_bytes=src_bytes,
                            origin_source_name=src_name,
                        )
                        self._send_json(HTTPStatus.OK, {"ok": True, "created_docs": created, "meta": meta, "all_docs": store.list_docs()})
                        return

                    src_bytes = get_src_bytes()
                    if op == "slides":
                        out_b, meta = pdf_ops.create_slides_handout(src_bytes, body)
                        lbl = f"سلايدات ({meta['slides_per_sheet']})"
                        if body.get("create_new", True):
                            created = store.create_derived_batch(
                                [(_safe_filename(src_name, f"سلايدات_{meta['slides_per_sheet']}"), out_b)],
                                origin_doc_id=doc_id,
                                action_label=lbl,
                                origin_source_bytes=src_bytes,
                                origin_source_name=src_name,
                            )
                            self._send_json(HTTPStatus.OK, {"ok": True, "created_docs": created, "meta": meta, "all_docs": store.list_docs()})
                        else:
                            upd = store.commit_mutation(doc_id, out_b, lbl)
                            self._send_json(HTTPStatus.OK, {"ok": True, "updated_doc": upd, "meta": meta, "all_docs": store.list_docs()})
                        return
                    if op == "resize-place":
                        out_b, meta = pdf_ops.resize_and_place_on_page(src_bytes, body)
                        if body.get("create_new", True):
                            created = store.create_derived_batch(
                                [(_safe_filename(src_name, "تعديل_مقاس"), out_b)],
                                origin_doc_id=doc_id,
                                action_label="تعديل مقاس التصميم والصفحة",
                                origin_source_bytes=src_bytes,
                                origin_source_name=src_name,
                            )
                            self._send_json(HTTPStatus.OK, {"ok": True, "created_docs": created, "meta": meta, "all_docs": store.list_docs()})
                        else:
                            upd = store.commit_mutation(doc_id, out_b, "تعديل مقاس التصميم والصفحة")
                            self._send_json(HTTPStatus.OK, {"ok": True, "updated_doc": upd, "meta": meta, "all_docs": store.list_docs()})
                        return
                    if op == "compress":
                        out_b, meta = pdf_ops.compress_pdf_resolution(src_bytes, body)
                        tag = f"مضغوط_{int(meta['target_dpi'])}dpi"
                        lbl = f"ضغط PDF ({int(meta['target_dpi'])} DPI)"
                        if body.get("create_new", True):
                            created = store.create_derived_batch(
                                [(_safe_filename(src_name, tag), out_b)],
                                origin_doc_id=doc_id,
                                action_label=lbl,
                                origin_source_bytes=src_bytes,
                                origin_source_name=src_name,
                            )
                            self._send_json(HTTPStatus.OK, {"ok": True, "created_docs": created, "meta": meta, "all_docs": store.list_docs()})
                        else:
                            upd = store.commit_mutation(doc_id, out_b, lbl)
                            self._send_json(HTTPStatus.OK, {"ok": True, "updated_doc": upd, "meta": meta, "all_docs": store.list_docs()})
                        return
                    if op == "compress-start":
                        job_id = uuid.uuid4().hex[:12]
                        cancel_ev = threading.Event()
                        now_ts = time.time()
                        with self.server.jobs_lock:
                            stale = [
                                k for k, v in self.server.jobs.items()
                                if v["status"] != "running" and (now_ts - v["updated_at"]) > 600.0
                            ]
                            for k in stale:
                                self.server.jobs.pop(k, None)
                            self.server.jobs[job_id] = {
                                "job_id": job_id,
                                "status": "running",
                                "percent": 1,
                                "stage": "جاري بدء فحص الملف...",
                                "processed": 0,
                                "total": 0,
                                "error": "",
                                "result": None,
                                "cancel_event": cancel_ev,
                                "updated_at": now_ts,
                            }

                        req_body = dict(body)
                        srv_ref = self.server

                        def _on_prog(pct: int, stage_txt: str, proc_n: int, tot_n: int) -> None:
                            with srv_ref.jobs_lock:
                                jb = srv_ref.jobs.get(job_id)
                                if jb is not None and jb["status"] == "running":
                                    jb["percent"] = max(jb["percent"], min(99, int(pct)))
                                    jb["stage"] = stage_txt
                                    jb["processed"] = int(proc_n)
                                    jb["total"] = int(tot_n)
                                    jb["updated_at"] = time.time()

                        def _worker() -> None:
                            try:
                                out_b, meta = pdf_ops.compress_pdf_resolution(
                                    src_bytes,
                                    req_body,
                                    progress_cb=_on_prog,
                                    cancel_check=cancel_ev.is_set,
                                )
                                if cancel_ev.is_set():
                                    raise InterruptedError("تم إيقاف عملية الضغط.")
                                _on_prog(98, "جاري فتح الملف المضغوط...", meta["images_total"], meta["images_total"])
                                tag = f"مضغوط_{int(meta['target_dpi'])}dpi"
                                lbl = f"ضغط PDF ({int(meta['target_dpi'])} DPI)"
                                if req_body.get("create_new", True):
                                    created = store.create_derived_batch(
                                        [(_safe_filename(src_name, tag), out_b)],
                                        origin_doc_id=doc_id,
                                        action_label=lbl,
                                        origin_source_bytes=src_bytes,
                                        origin_source_name=src_name,
                                    )
                                    res_payload = {"ok": True, "created_docs": created, "meta": meta, "all_docs": store.list_docs()}
                                else:
                                    upd = store.commit_mutation(doc_id, out_b, lbl)
                                    res_payload = {"ok": True, "updated_doc": upd, "meta": meta, "all_docs": store.list_docs()}
                                with srv_ref.jobs_lock:
                                    jb = srv_ref.jobs.get(job_id)
                                    if jb is not None:
                                        jb["status"] = "done"
                                        jb["percent"] = 100
                                        jb["stage"] = "اكتمل الضغط بنجاح!"
                                        jb["result"] = res_payload
                                        jb["updated_at"] = time.time()
                            except InterruptedError as exc:
                                with srv_ref.jobs_lock:
                                    jb = srv_ref.jobs.get(job_id)
                                    if jb is not None:
                                        jb["status"] = "cancelled"
                                        jb["stage"] = str(exc) or "تم إيقاف الضغط."
                                        jb["updated_at"] = time.time()
                            except Exception as exc:
                                with srv_ref.jobs_lock:
                                    jb = srv_ref.jobs.get(job_id)
                                    if jb is not None:
                                        jb["status"] = "error"
                                        jb["error"] = str(exc)
                                        jb["stage"] = "تعذر إتمام الضغط"
                                        jb["updated_at"] = time.time()

                        threading.Thread(target=_worker, daemon=True).start()
                        self._send_json(HTTPStatus.OK, {"ok": True, "job_id": job_id})
                        return
                    if op == "print":
                        res = printer.print_pdf_to_windows_printer(src_bytes, {**body, "job_name": src_name})
                        self._send_json(HTTPStatus.OK, res)
                        return
                    if op == "booklet":
                        out_list, meta = pdf_ops.create_booklet(src_bytes, body)
                        created = store.create_derived_batch(
                            [
                                (_safe_filename(src_name, fname.removesuffix(".pdf")), out_b)
                                for (fname, out_b) in out_list
                            ],
                            origin_doc_id=doc_id,
                            action_label="إنشاء كتيّب",
                            origin_source_bytes=src_bytes,
                            origin_source_name=src_name,
                        )
                        self._send_json(HTTPStatus.OK, {"ok": True, "created_docs": created, "meta": meta, "all_docs": store.list_docs()})
                        return

                    if op in ("step-repeat", "n-up"):
                        fn = pdf_ops.step_and_repeat if op == "step-repeat" else pdf_ops.make_n_up
                        tag = "تكرار_شيت" if op == "step-repeat" else "توزيع_صفحات"
                        lbl = "تكرار شيت" if op == "step-repeat" else "توزيع صفحات"
                        out_b, meta = fn(src_bytes, body)
                        if body.get("create_new", True):
                            created = store.create_derived_batch(
                                [(_safe_filename(src_name, tag), out_b)],
                                origin_doc_id=doc_id,
                                action_label=lbl,
                                origin_source_bytes=src_bytes,
                                origin_source_name=src_name,
                            )
                            self._send_json(HTTPStatus.OK, {"ok": True, "created_docs": created, "meta": meta, "all_docs": store.list_docs()})
                        else:
                            upd = store.commit_mutation(doc_id, out_b, lbl)
                            self._send_json(HTTPStatus.OK, {"ok": True, "updated_doc": upd, "meta": meta, "all_docs": store.list_docs()})
                        return

                    if op == "trim-shift":
                        out_b, meta = pdf_ops.trim_and_shift(src_bytes, body)
                        if body.get("create_new", True):
                            created = store.create_derived_batch(
                                [(_safe_filename(src_name, "قص_وإزاحة"), out_b)],
                                origin_doc_id=doc_id,
                                action_label="قص وإزاحة",
                                origin_source_bytes=src_bytes,
                                origin_source_name=src_name,
                            )
                            self._send_json(HTTPStatus.OK, {"ok": True, "created_docs": created, "meta": meta, "all_docs": store.list_docs()})
                        else:
                            upd = store.commit_mutation(doc_id, out_b, "قص وإزاحة")
                            self._send_json(HTTPStatus.OK, {"ok": True, "updated_doc": upd, "meta": meta, "all_docs": store.list_docs()})
                        return

                    if op == "bleed":
                        out_b, meta = pdf_ops.define_bleed(src_bytes, body)
                        upd = store.commit_mutation(
                            doc_id,
                            out_b,
                            "تعديل البليد",
                            invalidated_indices=meta.get("affected_indices"),
                        )
                        self._send_json(HTTPStatus.OK, {"ok": True, "updated_doc": upd, "meta": meta, "all_docs": store.list_docs()})
                        return

                    if op == "split":
                        cfg = dict(body)
                        base_stem = src_name.removesuffix(".pdf").removesuffix(".PDF")
                        cfg.setdefault("base_name", base_stem)
                        parts_out, meta = pdf_ops.split_pdf(src_bytes, cfg)
                        dest_mode = (cfg.get("output_mode") or "tabs").strip().lower()
                        if dest_mode == "buffers":
                            self._send_json(
                                HTTPStatus.OK,
                                {
                                    "ok": True,
                                    "files": [
                                        {"name": fn, "data_base64": base64.b64encode(pb).decode("ascii")}
                                        for (fn, pb) in parts_out
                                    ],
                                    "meta": meta,
                                },
                            )
                        elif dest_mode == "zip":
                            zbuf = io.BytesIO()
                            with zipfile.ZipFile(zbuf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                                for fn, pb in parts_out:
                                    zf.writestr(fn, pb)
                            self._send_json(
                                HTTPStatus.OK,
                                {
                                    "ok": True,
                                    "zip_name": f"{base_stem}_split.zip",
                                    "zip_base64": base64.b64encode(zbuf.getvalue()).decode("ascii"),
                                    "count": len(parts_out),
                                    "meta": meta,
                                },
                            )
                        elif dest_mode == "folder" and cfg.get("output_dir"):
                            out_dir = cfg["output_dir"]
                            os.makedirs(out_dir, exist_ok=True)
                            saved = []
                            for fn, pb in parts_out:
                                fp = os.path.join(out_dir, fn)
                                with open(fp, "wb") as f:
                                    f.write(pb)
                                saved.append(fp)
                            self._send_json(HTTPStatus.OK, {"ok": True, "saved_files": saved, "meta": meta})
                        else:
                            created = store.create_derived_batch(
                                parts_out,
                                origin_doc_id=doc_id,
                                action_label="تقسيم PDF",
                                origin_source_bytes=src_bytes,
                                origin_source_name=src_name,
                            )
                            self._send_json(HTTPStatus.OK, {"ok": True, "created_docs": created, "meta": meta, "all_docs": store.list_docs()})
                        return

            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "نقطة النهاية غير موجودة."})
        except KeyError as e:
            self.close_connection = True
            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": str(e)})
        except Exception as e:
            self.close_connection = True
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(e)})


def create_server(host: str = "127.0.0.1", port: int = 0, on_shutdown: Optional[Callable[[], None]] = None) -> StudioHTTPServer:
    store = DocumentStore()
    srv = StudioHTTPServer((host, port), StudioRequestHandler, store=store, on_shutdown=on_shutdown)
    printer.warm_printers_cache_async()
    return srv
