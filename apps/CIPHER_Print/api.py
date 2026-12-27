"""Python <-> JavaScript Bridge API for BatchPrint desktop application.

Upgraded with:
- Instant lightweight file ingestion + batched analysis updates (10x faster drop/load)
- Per-file Printer & Hardware Stapling overrides + Bulk multi-file override updates
- Live Microsoft-style Print Preview rendering (cached per document + settings)
- Fixed Add Files Windows dialog filter
"""

from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
import csv
import datetime as dt
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import winreg
from typing import Any

import fitz
import webview

from engine.analyzer import analyze_file, quick_stat_file
from engine.converter import (
    ConversionError,
    _pdf_page_count,
    convert_to_pdf,
    convert_word_page_fast,
    expand_zip_archive,
    prewarm_powerpoint_engine,
    prewarm_word_engine,
    shutdown_converters,
)
from engine.formats import build_file_dialog_filters, get_format_group, is_office_lock_file, is_supported, win_long_path
from engine.printer import (
    _parse_devmode_to_app_settings,
    clear_synced_devmode,
    get_printer_capabilities,
    is_canon_printer,
    list_printers,
    open_printer_properties_and_sync,
    print_batch_to_windows_printer,
    print_pdf_to_windows_printer,
    read_printer_driver_settings,
)
from engine.processor import (
    compose_items_on_single_page,
    estimate_item_sheets,
    generate_report_pdf,
    generate_test_page_pdf,
    merge_pdfs_to_file,
    prepare_printable_pdf,
    prepare_printable_source,
    render_composer_source_thumb,
    render_single_preview_sheet,
    resolve_effective_settings,
)

APP_DATA_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "BatchPrint")
SETTINGS_FILE = os.path.join(APP_DATA_DIR, "settings.json")
PDF_DISK_CACHE_DIR = os.path.join(os.environ.get("LOCALAPPDATA", APP_DATA_DIR), "BatchPrint", "pdf_cache")
MERGED_OUTPUT_DIR = os.path.join(APP_DATA_DIR, "merged")

DEFAULT_SETTINGS: dict[str, Any] = {
    # General
    "printer": "",
    "copies": 1,
    "collation": "sets",            # "sets" | "pages"
    "repeat_batch": 1,
    "page_range": "",
    "orientation": "auto",          # "auto" | "portrait" | "landscape"
    "two_sided": "one_sided",       # "one_sided" | "long_edge" | "short_edge" | "manual"
    "staple": "none",               # "none" | "top_left" | "top_right" | "dual_left" | "dual_right" | "dual_top" | "saddle"
    "color_mode": "auto",           # "auto" | "color" | "bw"
    "tray": "",
    "paper_size": "auto",           # "auto" | "a4" | "letter" | "legal" | "a3" | "a5" | "b5"
    # Pages
    "scaling": "fit",               # "fit" | "shrink" | "actual" | "fill"
    "page_scale_pct": 100,          # 40..150% uniform shrink/scale from all 4 sides
    "binding_edge": "none",         # "none" | "right" (Arabic books) | "left" (English books) | "top"
    "gutter_mm": 0,                 # 0..40mm book binding gutter (auto-mirrors on duplex back pages!)
    "center_content": True,
    "page_order": "normal",         # "normal" | "reverse"
    "page_subset": "all",           # "all" | "odd" | "even"
    "auto_rotate": True,
    "margins_mm": 0,
    # Sheets
    "pages_per_sheet": 1,           # 1, 2, 4, 6, 9, 16
    "nup_order": "ltr_ttb",         # "ltr_ttb" | "ttb_ltr" | "rtl_ttb"
    "nup_borders": False,
    "duplex_front_side": True,
    "separator_sheet": False,
    # Stamps
    "watermark_enabled": False,
    "watermark_text": "CONFIDENTIAL",
    "watermark_position": "diagonal",
    "watermark_size": 42,
    "watermark_opacity": 25,
    "watermark_color": "#64748b",
    "header_footer_enabled": False,
    # Files
    "include_subfolders": True,
    "extract_zip": True,
    "print_email_attachments": True,
    "skip_hidden_sheets": True,
    "on_error": "skip",             # "skip" | "stop"
    "pdf_password": "",
    "print_dpi": 300,               # 150 | 300 | 600
    # Reports
    "show_report": True,
    "auto_print_report": False,
    "auto_save_report": False,
    "report_folder": os.path.join(os.path.expanduser("~"), "Documents", "BatchPrint Reports"),
    # Program
    "language": "en",
    "theme": "dark",
    "minimize_to_tray": False,
    "start_with_windows": False,
    "remember_settings": True,
}


def _set_windows_autostart(enabled: bool) -> None:
    key_path = r"Software\Microsoft\Windows\CurrentVersion\Run"
    app_name = "BatchPrint"
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE)
        try:
            if enabled:
                if getattr(sys, "frozen", False):
                    cmd = f'"{sys.executable}" --minimized'
                else:
                    script = os.path.abspath(os.path.join(os.path.dirname(__file__), "app.py"))
                    cmd = f'"{sys.executable}" "{script}" --minimized'
                winreg.SetValueEx(key, app_name, 0, winreg.REG_SZ, cmd)
            else:
                try:
                    winreg.DeleteValue(key, app_name)
                except FileNotFoundError:
                    pass
        finally:
            winreg.CloseKey(key)
    except Exception:
        pass


class BatchPrintAPI:
    """Exposed to the WebView frontend as `window.pywebview.api`."""

    def __init__(self, on_tray_minimize=None):
        self._window: webview.Window | None = None
        self._on_tray_minimize = on_tray_minimize
        self._lock = threading.RLock()
        self._settings: dict[str, Any] = self._load_settings()
        self._queue: list[dict[str, Any]] = []
        # Per-file native Windows Printer DEVMODE snapshots: item_id -> (printer_name, raw_devmode_bytes)
        self._item_devmodes: dict[str, tuple[str, bytes]] = {}
        self._analyzer_pool = ThreadPoolExecutor(max_workers=6)
        self._word_preconv_pool = ThreadPoolExecutor(max_workers=1)
        self._pending_updates: dict[str, dict[str, Any]] = {}
        self._flush_timer: threading.Timer | None = None
        self._printing = False
        self._cancel_event = threading.Event()
        self._pause_event = threading.Event()
        self._pause_event.set()
        self._last_report: dict[str, Any] | None = None
        self._manual_duplex_wait = threading.Event()
        self._manual_duplex_result = True
        self._is_maximized = False
        # Preview cache directory (kept alive while app runs) + persistent disk cache for instant Word reopening
        self._preview_dir = tempfile.mkdtemp(prefix="bp_preview_")
        self._preview_cache: dict[str, str] = {}
        self._preview_page_cache: dict[str, str] = {}
        self._conv_lock = threading.Lock()
        self._inflight_conv: dict[str, threading.Event] = {}
        self._inflight_page_conv: dict[str, threading.Event] = {}
        self._last_preview_ts: float = 0.0
        try:
            os.makedirs(PDF_DISK_CACHE_DIR, exist_ok=True)
        except Exception:
            pass

    def attach_window(self, window: webview.Window) -> None:
        self._window = window

    def _emit(self, event_name: str, payload: Any) -> None:
        if not self._window:
            return
        try:
            data = json.dumps(payload, ensure_ascii=False)
            self._window.evaluate_js(
                f"window.__onBackendEvent && window.__onBackendEvent({json.dumps(event_name)}, {data});"
            )
        except Exception:
            pass

    def _queue_analysis_emit(self, item_snapshot: dict[str, Any]) -> None:
        """Batch analysis updates every 120ms so dropping 200+ files keeps the UI silky smooth."""
        with self._lock:
            self._pending_updates[item_snapshot["id"]] = item_snapshot
            if self._flush_timer is None:
                self._flush_timer = threading.Timer(0.12, self._flush_analysis_updates)
                self._flush_timer.daemon = True
                self._flush_timer.start()

    def _flush_analysis_updates(self) -> None:
        with self._lock:
            self._flush_timer = None
            if not self._pending_updates:
                return
            items = list(self._pending_updates.values())
            self._pending_updates.clear()
            totals = self._compute_totals()
        self._emit("items_analyzed_batch", {"items": items, "totals": totals})

    # ── Settings Persistence ──────────────────────────────────────────────────

    def _load_settings(self) -> dict[str, Any]:
        cfg = dict(DEFAULT_SETTINGS)
        try:
            if os.path.isfile(SETTINGS_FILE):
                with open(SETTINGS_FILE, "r", encoding="utf-8") as fh:
                    saved = json.load(fh)
                if isinstance(saved, dict):
                    cfg.update(saved)
        except Exception:
            pass
        return cfg

    def _save_settings(self) -> None:
        if not self._settings.get("remember_settings", True):
            return
        try:
            os.makedirs(APP_DATA_DIR, exist_ok=True)
            with open(SETTINGS_FILE, "w", encoding="utf-8") as fh:
                json.dump(self._settings, fh, indent=2, ensure_ascii=False)
        except Exception:
            pass

    def get_initial_state(self) -> dict[str, Any]:
        printer_info = list_printers()
        printers = printer_info["printers"]
        printer_names = [p["name"] for p in printers]
        if not self._settings.get("printer") or self._settings["printer"] not in printer_names:
            self._settings["printer"] = printer_info["default"]
        return {
            "settings": dict(self._settings),
            "printers": printers,
            "queue": self._get_queue_snapshot(),
            "totals": self._compute_totals(),
            "printing": self._printing,
        }

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            old_autostart = bool(self._settings.get("start_with_windows", False))
            old_pw = self._settings.get("pdf_password", "")
            old_hidden = self._settings.get("skip_hidden_sheets", True)
            self._settings.update(patch or {})
            new_autostart = bool(self._settings.get("start_with_windows", False))
            if new_autostart != old_autostart:
                _set_windows_autostart(new_autostart)
            self._save_settings()
            if self._settings.get("pdf_password", "") != old_pw or self._settings.get("skip_hidden_sheets", True) != old_hidden:
                for item in self._queue:
                    if item.get("error") or item.get("group") == "excel":
                        self._schedule_analysis(item["id"], item["path"])
        return {"settings": dict(self._settings), "totals": self._compute_totals()}

    def reset_settings(self) -> dict[str, Any]:
        with self._lock:
            cur_printer = self._settings.get("printer", "")
            self._settings = dict(DEFAULT_SETTINGS)
            self._settings["printer"] = cur_printer
            _set_windows_autostart(False)
            self._save_settings()
        if cur_printer:
            clear_synced_devmode(cur_printer)
        return {"settings": dict(self._settings), "totals": self._compute_totals()}

    # ── Window Controls ───────────────────────────────────────────────────────

    def win_minimize(self) -> None:
        if self._window:
            self._window.minimize()

    def win_toggle_maximize(self) -> bool:
        if not self._window:
            return False
        if self._is_maximized:
            self._window.restore()
            self._is_maximized = False
        else:
            self._window.maximize()
            self._is_maximized = True
        return self._is_maximized

    def win_close(self) -> None:
        if self._settings.get("minimize_to_tray", False) and self._on_tray_minimize:
            self._on_tray_minimize()
            return
        self._cancel_event.set()
        shutdown_converters()
        if self._window:
            self._window.destroy()

    # ── Printers ──────────────────────────────────────────────────────────────

    def refresh_printers(self) -> dict[str, Any]:
        info = list_printers()
        return {"printers": info["printers"], "default": info["default"]}

    def get_printer_status(self, printer_name: str) -> dict[str, Any]:
        return get_printer_capabilities(printer_name, include_pt=False)

    def select_printer(self, printer_name: str = "") -> dict[str, Any]:
        """Switch active printer while preserving the user's chosen batch settings (staple, duplex, copies, etc.)."""
        target = str(printer_name or "").strip()
        if not target:
            return {"ok": False, "error": "No printer selected"}
        p_caps = get_printer_capabilities(target, include_pt=True)
        valid_bins = {b["name"].lower() for b in p_caps.get("bins", [])}
        avail_staples = set(p_caps.get("staple_options") or ["none"])
        with self._lock:
            self._settings["printer"] = target
            cur_tray = str(self._settings.get("tray", "") or "").strip()
            if cur_tray and valid_bins and cur_tray.lower() not in valid_bins:
                self._settings["tray"] = ""
            cur_staple = str(self._settings.get("staple", "none") or "none").lower()
            if cur_staple != "none":
                if not p_caps.get("staple_supported") or (avail_staples and cur_staple not in avail_staples):
                    self._settings["staple"] = "none"
            self._save_settings()
        return {
            "ok": True,
            "settings": dict(self._settings),
            "totals": self._compute_totals(),
            "printer_caps": p_caps,
        }

    def sync_from_printer(self, printer_name: str = "") -> dict[str, Any]:
        """Pull live defaults (1-sided/2-sided, staple, orientation, paper size, tray, color) from the Windows printer driver."""
        target = printer_name or self._settings.get("printer", "")
        if not target:
            return {"ok": False, "error": "No printer selected"}
        driver_vals = read_printer_driver_settings(target)
        p_caps = get_printer_capabilities(target, include_pt=True)
        valid_bins = {b["name"].lower() for b in p_caps.get("bins", [])}
        with self._lock:
            self._settings["printer"] = target
            for k in ("two_sided", "staple", "color_mode", "paper_size", "tray"):
                if k in driver_vals:
                    self._settings[k] = driver_vals[k]
            if driver_vals.get("orientation") == "landscape":
                self._settings["orientation"] = "landscape"
            elif self._settings.get("orientation") not in ("auto", "portrait", "landscape"):
                self._settings["orientation"] = "auto"
            # Clear stale tray name from another printer if it does not exist on this printer
            cur_tray = str(self._settings.get("tray", "") or "").strip()
            if cur_tray and valid_bins and cur_tray.lower() not in valid_bins:
                self._settings["tray"] = ""
            self._save_settings()
        return {
            "ok": True,
            "synced": driver_vals,
            "settings": dict(self._settings),
            "totals": self._compute_totals(),
            "printer_caps": p_caps,
        }

    def open_printer_settings(self, printer_name: str = "") -> dict[str, Any]:
        """Open native Windows Printer Preferences pre-synced with App settings, then sync OK changes back to App!"""
        target = printer_name or self._settings.get("printer", "")
        if not target:
            return {"ok": False, "error": "No printer selected"}
        hwnd = 0
        try:
            import win32gui
            hwnd = win32gui.FindWindow(None, "CIPHER Print") or win32gui.FindWindow(None, "BatchPrint") or 0
        except Exception:
            hwnd = 0

        res = open_printer_properties_and_sync(target, dict(self._settings), parent_hwnd=hwnd)
        if res.get("ok") and res.get("accepted"):
            synced = res.get("synced") or {}
            with self._lock:
                self._settings["printer"] = target
                for k, v in synced.items():
                    if k in self._settings:
                        self._settings[k] = v
                self._save_settings()
            return {
                "ok": True,
                "accepted": True,
                "synced": synced,
                "settings": dict(self._settings),
                "totals": self._compute_totals(),
                "printer_caps": get_printer_capabilities(target, include_pt=True),
            }
        return res

    def reset_printer_driver_sync(self, printer_name: str = "") -> dict[str, Any]:
        target = printer_name or self._settings.get("printer", "")
        if target:
            clear_synced_devmode(target)
        return self.sync_from_printer(target)

    @staticmethod
    def _build_driver_profile_summary(printer_name: str, synced: dict[str, Any]) -> dict[str, Any]:
        media = str(synced.get("media_type", "") or "").strip()
        tray = str(synced.get("tray", "") or "").strip()
        booklet = bool(synced.get("driver_booklet", False))
        generic_media = {"", "any", "plain", "standard_recycled", "auto", "unknown", "none"}
        generic_tray = {"", "auto", "auto select", "auto tray select", "automatically select", "autoselect"}
        parts: list[str] = []
        if media and media.lower() not in generic_media:
            parts.append(media)
        if tray and tray.lower() not in generic_tray:
            parts.append(tray)
        if booklet:
            parts.append("Booklet")
        label = " · ".join(parts) if parts else (media if media else "Custom")
        return {
            "printer": printer_name,
            "media_type": media,
            "tray": tray,
            "label": label[:32],
        }

    def open_item_printer_settings(self, item_ids: list[str], printer_name: str = "") -> dict[str, Any]:
        """Open native Windows Printer Preferences scoped ONLY to the selected file(s),
        preserving their full binary DEVMODE (Heavy Cardstock / Paper Catalog / Fuser / Bypass Tray)
        independently of all other files in the queue and global batch defaults."""
        ids = [i for i in (item_ids or []) if i]
        if not ids:
            return {"ok": False, "error": "No documents selected"}

        with self._lock:
            first_item = next((it for it in self._queue if it["id"] == ids[0]), None)
            if not first_item:
                return {"ok": False, "error": "Document not found"}
            first_ov = dict(first_item.get("overrides", {}))
            global_printer = str(self._settings.get("printer", "") or "")
            target = str(printer_name or first_ov.get("printer", "") or global_printer).strip()
            if not target:
                return {"ok": False, "error": "No printer selected"}
            eff = dict(self._settings)
            for k, v in first_ov.items():
                if v is not None and v != "":
                    eff[k] = v
            eff["printer"] = target
            dm_entry = self._item_devmodes.get(ids[0])
            existing_dm = dm_entry[1] if (dm_entry and dm_entry[0] == target) else None

        hwnd = 0
        try:
            import win32gui
            hwnd = win32gui.FindWindow(None, "CIPHER Print") or win32gui.FindWindow(None, "BatchPrint") or 0
        except Exception:
            hwnd = 0

        res = open_printer_properties_and_sync(
            target,
            eff,
            parent_hwnd=hwnd,
            base_dm_override=existing_dm,
            save_global=False,
        )
        if not (res.get("ok") and res.get("accepted")):
            return res

        new_dm: bytes | None = res.pop("devmode_bytes", None)
        synced = res.get("synced") or {}
        profile = self._build_driver_profile_summary(target, synced)

        id_set = set(ids)
        with self._lock:
            global_printer = str(self._settings.get("printer", "") or "")
            for it in self._queue:
                if it["id"] in id_set:
                    if new_dm:
                        self._item_devmodes[it["id"]] = (target, new_dm)
                    cur = dict(it.get("overrides", {}))
                    if target and target != global_printer:
                        cur["printer"] = target
                    for k in ("two_sided", "staple", "orientation", "color_mode", "paper_size", "tray"):
                        if k in synced and synced[k] is not None and synced[k] != "":
                            cur[k] = synced[k]
                    it["overrides"] = cur
                    it["driver_profile"] = dict(profile)

        return {
            "ok": True,
            "accepted": True,
            "synced": synced,
            "driver_profile": profile,
            "count": len(ids),
            "queue": self._get_queue_snapshot(),
            "totals": self._compute_totals(),
        }

    def clear_item_printer_settings(self, item_ids: list[str]) -> dict[str, Any]:
        """Clear per-file custom printer driver DEVMODE so the file(s) fall back to the printer default."""
        id_set = set(item_ids or [])
        with self._lock:
            for it in self._queue:
                if it["id"] in id_set:
                    self._item_devmodes.pop(it["id"], None)
                    it.pop("driver_profile", None)
        return {"ok": True, "queue": self._get_queue_snapshot(), "totals": self._compute_totals()}

    def print_test_page(self, printer_name: str) -> dict[str, Any]:
        target = printer_name or self._settings.get("printer", "")
        if not target:
            return {"ok": False, "error": "No printer selected"}
        try:
            caps = get_printer_capabilities(target, include_pt=True)
            with tempfile.TemporaryDirectory(prefix="bp_test_") as td:
                pdf_path = os.path.join(td, "test_page.pdf")
                generate_test_page_pdf(target, caps, pdf_path)
                eff = {
                    "copies": 1,
                    "collation": "sets",
                    "two_sided": "one_sided",
                    "staple": "none",
                    "orientation": "portrait",
                    "color_mode": "auto",
                    "tray": self._settings.get("tray", ""),
                    "paper_size": "a4",
                    "print_dpi": 300,
                }
                print_pdf_to_windows_printer(pdf_path, target, eff, "BatchPrint Test Page")
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    # ── File / Folder Picking & Fast Queue Ingestion ──────────────────────────

    def pick_files(self) -> dict[str, Any]:
        if not self._window:
            return {"added": 0}
        start_dir = os.path.expanduser("~")
        result = self._window.create_file_dialog(
            webview.FileDialog.OPEN,
            directory=start_dir,
            allow_multiple=True,
            file_types=build_file_dialog_filters(),
        )
        if not result:
            return {"added": 0}
        return self.add_paths(list(result))

    def pick_folder(self) -> dict[str, Any]:
        if not self._window:
            return {"added": 0}
        start_dir = os.path.expanduser("~")
        result = self._window.create_file_dialog(
            webview.FileDialog.FOLDER,
            directory=start_dir,
        )
        if not result:
            return {"added": 0}
        folder = result[0] if isinstance(result, (list, tuple)) else str(result)
        return self.add_paths([folder])

    def _expand_dropped_zip(self, zip_path: str) -> list[str]:
        """Extract all images & printable files from a dropped ZIP into a session folder (so the ZIP itself is NEVER queued)."""
        try:
            st = os.stat(zip_path)
            sig = hashlib.sha1(f"{zip_path.lower()}|{st.st_size}|{st.st_mtime_ns}".encode("utf-8")).hexdigest()[:10]
            stem = os.path.splitext(os.path.basename(zip_path))[0][:40]
            out_dir = os.path.join(self._preview_dir, "zip_drop", f"{stem}_{sig}")
            extract_root = os.path.join(out_dir, "zip_extract")
            if os.path.isdir(extract_root):
                # Already extracted during this session — reuse exact extracted files cleanly
                existing: list[str] = []
                for root, _dirs, files in os.walk(extract_root):
                    files.sort(key=str.lower)
                    for f in files:
                        fp = os.path.join(root, f)
                        if is_supported(fp) and not fp.lower().endswith(".zip"):
                            existing.append(fp)
                if existing:
                    return existing
            return expand_zip_archive(zip_path, out_dir)
        except Exception:
            return []

    def _collect_paths(self, paths: list[str]) -> list[str]:
        include_sub = bool(self._settings.get("include_subfolders", True))
        extract_zip = bool(self._settings.get("extract_zip", True))
        collected: list[str] = []

        def _ingest_file(fp: str) -> None:
            if is_office_lock_file(fp) or not is_supported(fp):
                return
            if fp.lower().endswith(".zip"):
                if extract_zip:
                    collected.extend(self._expand_dropped_zip(fp))
                return
            collected.append(fp)

        for p in paths:
            if not p:
                continue
            abs_p = os.path.abspath(p)
            io_p = win_long_path(abs_p)
            if os.path.isfile(io_p):
                _ingest_file(abs_p)
            elif os.path.isdir(io_p):
                if include_sub:
                    for root, _dirs, files in os.walk(io_p):
                        files.sort(key=str.lower)
                        for f in files:
                            full = os.path.join(root, f)
                            if full.startswith("\\\\?\\") and not full.startswith("\\\\?\\UNC\\"):
                                full = full[4:]
                            _ingest_file(full)
                else:
                    for f in sorted(os.listdir(io_p), key=str.lower):
                        fp = os.path.join(abs_p, f)
                        if os.path.isfile(win_long_path(fp)):
                            _ingest_file(fp)
        return collected

    def consume_dropped_files(self) -> dict[str, Any]:
        """Instant zero-lag handler for files/folders dropped from Windows File Explorer via WebView2."""
        from webview.dom import _dnd_state

        paths: list[str] = []
        # Wait briefly (up to 60ms) in case WebView2 delivers FilesDropped asynchronously
        for _ in range(12):
            raw = _dnd_state.get("paths")
            if raw:
                paths = [p[1] if isinstance(p, (list, tuple)) and len(p) > 1 else str(p) for p in raw]
                _dnd_state["paths"] = []
                break
            time.sleep(0.005)
        if not paths:
            return {"added": 0}
        return self.add_paths(paths)

    def add_paths(self, paths: list[str]) -> dict[str, Any]:
        """Ultra-fast instant ingestion: appends rows via os.stat() in <5ms, analyzes pages & colour in background."""
        files = self._collect_paths(paths)
        added_items: list[dict[str, Any]] = []
        # For small drops (<=8 files), grab instant PDF page count inline; for big drops do pure os.stat (<1ms!)
        fast_pdf_count = len(files) <= 8
        with self._lock:
            existing_paths = {it["path"].lower() for it in self._queue}
            for fp in files:
                if fp.lower() in existing_paths:
                    continue
                existing_paths.add(fp.lower())
                item_id = uuid.uuid4().hex[:12]
                if fast_pdf_count:
                    qs = quick_stat_file(fp)
                else:
                    norm_path = os.path.abspath(fp)
                    st = os.stat(win_long_path(norm_path))
                    from engine.formats import format_file_size, get_extension, get_type_label
                    qs = {
                        "path": norm_path,
                        "name": os.path.basename(norm_path),
                        "ext": get_extension(norm_path),
                        "group": get_format_group(norm_path),
                        "type": get_type_label(norm_path),
                        "size_bytes": st.st_size,
                        "size_str": format_file_size(st.st_size),
                        "modified_ts": st.st_mtime,
                        "modified_str": dt.datetime.fromtimestamp(st.st_mtime).strftime("%m/%d/%y, %I:%M %p"),
                        "pages": None,
                        "color_pages": None,
                        "bw_pages": None,
                        "estimated": False,
                        "error": "File is empty (0 bytes)" if st.st_size == 0 else None,
                    }
                item: dict[str, Any] = {
                    "id": item_id,
                    "path": qs["path"],
                    "name": qs["name"],
                    "ext": qs["ext"],
                    "group": qs["group"],
                    "type": qs["type"],
                    "checked": True,
                    "pages": qs["pages"],
                    "color_pages": qs["color_pages"],
                    "bw_pages": qs["bw_pages"],
                    "estimated": qs["estimated"],
                    "analyzing": qs["error"] is None,
                    "size_bytes": qs["size_bytes"],
                    "size_str": qs["size_str"],
                    "modified_ts": qs["modified_ts"],
                    "modified_str": qs["modified_str"],
                    "error": qs["error"],
                    "status": "queued",
                    "status_detail": "",
                    "overrides": {},
                }
                self._queue.append(item)
                added_items.append(item)
                if item["analyzing"]:
                    self._schedule_analysis(item_id, qs["path"])

        if added_items:
            # Ensure Word COM is warm, then run two-phase background pre-conversion:
            # Phase A (fast): pre-cache Page 1 (or full doc if <=3 pages) so clicking ANY Word file is instant!
            # Phase B (idle): quietly build full print-ready PDFs into disk cache without ever blocking interactive Preview!
            word_items = [it for it in added_items if it.get("group") == "word" and not it.get("error")]
            if word_items:
                prewarm_word_engine()
                targets = [(wi["id"], wi["path"], int(wi.get("pages") or 0)) for wi in word_items[:20]]

                def _kick_word_preconvert():
                    cfg = dict(self._settings)
                    # Phase A: fast page-1 pre-cache (skips anything already on disk/RAM)
                    for wid, wpath, wpages in targets:
                        if self._get_cached_pdf_if_ready(wpath, cfg):
                            continue
                        if 1 <= wpages <= 3:
                            self._schedule_word_preconvert(wid, wpath, priority=8)
                        else:
                            self._schedule_word_page1_prewarm(wpath)
                    # Phase B: full PDF conversion in background once user isn't actively opening previews
                    for wid, wpath, wpages in targets:
                        if not (1 <= wpages <= 3):
                            self._schedule_word_preconvert(wid, wpath, priority=15, wait_idle=True)

                t_pre = threading.Timer(0.50, _kick_word_preconvert)
                t_pre.daemon = True
                t_pre.start()
            # Also quietly pre-convert dropped PowerPoint files so legacy .ppt gets exact slide counts & instant preview/print
            ppt_items = [it for it in added_items if it.get("group") == "powerpoint" and not it.get("error")]
            if ppt_items:
                prewarm_powerpoint_engine()
                ppt_targets = [(pi["id"], pi["path"]) for pi in ppt_items[:20]]

                def _kick_ppt_preconvert():
                    for pid, ppath in ppt_targets:
                        self._schedule_word_preconvert(pid, ppath, priority=14, wait_idle=True)

                t_ppt = threading.Timer(0.65, _kick_ppt_preconvert)
                t_ppt.daemon = True
                t_ppt.start()

            snap = self._get_queue_snapshot()
            totals = self._compute_totals()
            self._emit("queue_updated", {"queue": snap, "totals": totals})
            return {"added": len(added_items), "queue": snap, "totals": totals}
        return {"added": 0, "queue": self._get_queue_snapshot(), "totals": self._compute_totals()}

    def _cache_key(self, path: str, global_cfg: dict[str, Any]) -> str:
        abs_p = os.path.abspath(path)
        try:
            st = os.stat(win_long_path(abs_p))
            sig = f"{abs_p.lower()}|{st.st_mtime_ns}|{st.st_size}"
        except OSError:
            sig = abs_p.lower()
        return hashlib.md5(
            f"{sig}|{global_cfg.get('skip_hidden_sheets')}|{global_cfg.get('pdf_password')}".encode()
        ).hexdigest()

    def _get_cached_pdf_if_ready(self, path: str, global_cfg: dict[str, Any]) -> str | None:
        """Zero-latency check of in-memory + persistent disk PDF cache (rejects corrupt/0-page PDFs)."""
        src_key = self._cache_key(path, global_cfg)
        cached = self._preview_cache.get(src_key)
        if cached and _pdf_page_count(cached) > 0:
            return cached
        if cached:
            self._preview_cache.pop(src_key, None)
        disk_pdf = os.path.join(PDF_DISK_CACHE_DIR, f"{src_key}.pdf")
        if os.path.isfile(disk_pdf):
            if _pdf_page_count(disk_pdf) > 0:
                self._preview_cache[src_key] = disk_pdf
                return disk_pdf
            try:
                os.remove(disk_pdf)
            except OSError:
                pass
        return None

    def _prune_disk_cache(self, max_files: int = 150) -> None:
        try:
            entries = [
                os.path.join(PDF_DISK_CACHE_DIR, f)
                for f in os.listdir(PDF_DISK_CACHE_DIR)
                if f.endswith(".pdf")
            ]
            if len(entries) <= max_files:
                return
            entries.sort(key=lambda p: os.path.getmtime(p))
            for old in entries[: len(entries) - max_files]:
                try:
                    os.remove(old)
                except OSError:
                    pass
        except Exception:
            pass

    def _get_or_convert_cached_pdf(
        self, path: str, global_cfg: dict[str, Any], priority: int = 2
    ) -> str:
        """Convert (or return already pre-converted RAM/Disk cached PDF) with strict per-file deduplication."""
        src_key = self._cache_key(path, global_cfg)
        ready = self._get_cached_pdf_if_ready(path, global_cfg)
        if ready:
            return ready

        # Deduplicate concurrent conversions for the exact same file (prevents 2x-3x redundant Word COM runs!)
        with self._conv_lock:
            ready = self._get_cached_pdf_if_ready(path, global_cfg)
            if ready:
                return ready
            existing_ev = self._inflight_conv.get(src_key)
            if existing_ev is None:
                my_ev = threading.Event()
                self._inflight_conv[src_key] = my_ev
                is_owner = True
            else:
                my_ev = existing_ev
                is_owner = False

        if not is_owner:
            my_ev.wait(timeout=65.0)
            ready = self._get_cached_pdf_if_ready(path, global_cfg)
            if ready:
                return ready
            # Owner failed or timed out — fall through and try once directly

        try:
            grp = get_format_group(path)
            conv_dir = os.path.join(self._preview_dir, "src_" + src_key[:12])
            os.makedirs(conv_dir, exist_ok=True)
            if grp == "archive":
                extracted = expand_zip_archive(path, conv_dir)
                pdf_out, _ = convert_to_pdf(
                    extracted[0], conv_dir,
                    password=str(global_cfg.get("pdf_password", "") or ""),
                    skip_hidden_sheets=bool(global_cfg.get("skip_hidden_sheets", True)),
                    print_email_attachments=False,
                    priority=priority,
                )
            else:
                pdf_out, _ = convert_to_pdf(
                    path, conv_dir,
                    password=str(global_cfg.get("pdf_password", "") or ""),
                    skip_hidden_sheets=bool(global_cfg.get("skip_hidden_sheets", True)),
                    print_email_attachments=False,
                    priority=priority,
                )

            # Persist Word/Office conversions to disk cache only when PDF actually has pages
            if grp in ("word", "excel", "powerpoint") and _pdf_page_count(pdf_out) > 0:
                try:
                    os.makedirs(PDF_DISK_CACHE_DIR, exist_ok=True)
                    disk_pdf = os.path.join(PDF_DISK_CACHE_DIR, f"{src_key}.pdf")
                    tmp_disk = f"{disk_pdf}.{threading.get_ident()}.tmp"
                    import shutil
                    shutil.copy2(pdf_out, tmp_disk)
                    os.replace(tmp_disk, disk_pdf)
                    pdf_out = disk_pdf
                    self._prune_disk_cache()
                except Exception:
                    pass

            self._preview_cache[src_key] = pdf_out
            return pdf_out
        finally:
            if is_owner:
                with self._conv_lock:
                    ev = self._inflight_conv.pop(src_key, None)
                    if ev is not None:
                        ev.set()

    def _get_or_convert_word_single_page(
        self, path: str, global_cfg: dict[str, Any], page_index: int, priority: int = 0
    ) -> str | None:
        """Ultra-fast Stage-1 single-page Word PDF export (Priority 0) for instant preview of large docs."""
        src_key = self._cache_key(path, global_cfg)
        pg_key = f"{src_key}_p{page_index}"
        cached = self._preview_page_cache.get(pg_key)
        if cached and os.path.isfile(cached):
            return cached

        with self._conv_lock:
            cached = self._preview_page_cache.get(pg_key)
            if cached and os.path.isfile(cached):
                return cached
            existing_ev = self._inflight_page_conv.get(pg_key)
            if existing_ev is None:
                my_ev = threading.Event()
                self._inflight_page_conv[pg_key] = my_ev
                is_owner = True
            else:
                my_ev = existing_ev
                is_owner = False

        if not is_owner:
            my_ev.wait(timeout=32.0)
            cached = self._preview_page_cache.get(pg_key)
            if cached and os.path.isfile(cached):
                return cached
            return None

        try:
            conv_dir = os.path.join(self._preview_dir, "pg_" + src_key[:10])
            os.makedirs(conv_dir, exist_ok=True)
            out_pdf = os.path.join(conv_dir, f"page_{page_index + 1}.pdf")
            if convert_word_page_fast(
                path, out_pdf, page_num_1based=page_index + 1, priority=priority,
                password=str(global_cfg.get("pdf_password", "") or ""),
            ):
                self._preview_page_cache[pg_key] = out_pdf
                return out_pdf
            return None
        finally:
            if is_owner:
                with self._conv_lock:
                    ev = self._inflight_page_conv.pop(pg_key, None)
                    if ev is not None:
                        ev.set()

    def _schedule_word_page1_prewarm(self, path: str) -> None:
        """Quietly pre-render Page 1 of a dropped multi-page Word file so clicking Preview is instant!"""
        cfg = dict(self._settings)

        def _bg_p1():
            try:
                if self._get_cached_pdf_if_ready(path, cfg):
                    return
                self._get_or_convert_word_single_page(path, cfg, 0, priority=6)
            except Exception:
                pass

        self._word_preconv_pool.submit(_bg_p1)

    def _schedule_word_preconvert(
        self, item_id: str, path: str, priority: int = 15, wait_idle: bool = False
    ) -> None:
        """Pre-convert dropped Word files sequentially in background so interactive Preview always wins!"""
        cfg = dict(self._settings)

        def _bg():
            try:
                if wait_idle:
                    # Wait until 1.8s after the user's last interactive preview request so a large
                    # full-book export NEVER blocks the user clicking through files!
                    while True:
                        since = time.monotonic() - self._last_preview_ts
                        if since >= 1.8:
                            break
                        time.sleep(min(0.4, 1.8 - since))
                pdf_out = self._get_or_convert_cached_pdf(path, cfg, priority=priority)
                # Update exact page & color count now that we have the real rendered PDF (never overwrite with 0/None!)
                res = analyze_file(pdf_out)
                if not res.get("pages") or int(res["pages"]) <= 0:
                    return
                with self._lock:
                    target = next((x for x in self._queue if x["id"] == item_id), None)
                    if target is None:
                        return
                    target.update({
                        "pages": res["pages"],
                        "color_pages": res["color_pages"],
                        "bw_pages": res["bw_pages"],
                        "estimated": False,
                        "analyzing": False,
                        "error": None,
                    })
                    snap = dict(target)
                self._queue_analysis_emit(snap)
            except Exception:
                pass

        self._word_preconv_pool.submit(_bg)

    def _schedule_analysis(self, item_id: str, path: str) -> None:
        pw = str(self._settings.get("pdf_password", "") or "")
        skip_hidden = bool(self._settings.get("skip_hidden_sheets", True))

        def _worker():
            res = analyze_file(path, password=pw, skip_hidden_sheets=skip_hidden)
            with self._lock:
                target = next((x for x in self._queue if x["id"] == item_id), None)
                if target is None:
                    return
                target.update({
                    "type": res["type"],
                    "size_bytes": res["size_bytes"],
                    "size_str": res["size_str"],
                    "modified_ts": res["modified_ts"],
                    "modified_str": res["modified_str"],
                    "pages": res["pages"],
                    "color_pages": res["color_pages"],
                    "bw_pages": res["bw_pages"],
                    "estimated": res["estimated"],
                    "error": res["error"],
                    "analyzing": False,
                })
                snapshot = dict(target)
            self._queue_analysis_emit(snapshot)

        self._analyzer_pool.submit(_worker)

    def _get_queue_snapshot(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(it, overrides=dict(it.get("overrides", {}))) for it in self._queue]

    def _compute_totals(self) -> dict[str, Any]:
        with self._lock:
            total_files = len(self._queue)
            checked_items = [it for it in self._queue if it.get("checked", True)]
            checked_count = len(checked_items)
            repeat = max(1, int(self._settings.get("repeat_batch", 1) or 1))
            total_pages = 0
            total_sheets = 0
            total_color = 0
            total_bw = 0
            any_estimated = False
            counted_files = 0
            analyzing_count = 0

            for it in checked_items:
                if it.get("analyzing"):
                    analyzing_count += 1
                if it.get("error"):
                    continue
                est = estimate_item_sheets(it, self._settings)
                if est["pages"] > 0:
                    counted_files += 1
                total_pages += est["pages"]
                total_sheets += est["sheets"]
                total_color += est["color"]
                total_bw += est["bw"]
                if est["estimated"]:
                    any_estimated = True

            return {
                "total_files": total_files,
                "checked_files": checked_count,
                "counted_files": counted_files,
                "analyzing_count": analyzing_count,
                "pages": total_pages * repeat,
                "sheets": total_sheets * repeat,
                "color": total_color * repeat,
                "bw": total_bw * repeat,
                "estimated": any_estimated,
                "repeat_batch": repeat,
            }

    def toggle_item(self, item_id: str, checked: bool) -> dict[str, Any]:
        with self._lock:
            for it in self._queue:
                if it["id"] == item_id:
                    it["checked"] = bool(checked)
                    break
        return {"totals": self._compute_totals()}

    def toggle_items_bulk(self, item_ids: list[str], checked: bool) -> dict[str, Any]:
        id_set = set(item_ids or [])
        with self._lock:
            for it in self._queue:
                if it["id"] in id_set:
                    it["checked"] = bool(checked)
        return {"queue": self._get_queue_snapshot(), "totals": self._compute_totals()}

    def toggle_all(self, checked: bool) -> dict[str, Any]:
        with self._lock:
            for it in self._queue:
                it["checked"] = bool(checked)
        return {"queue": self._get_queue_snapshot(), "totals": self._compute_totals()}

    def update_item_overrides(self, item_id: str, overrides: dict[str, Any]) -> dict[str, Any]:
        return self.update_items_overrides_bulk([item_id], overrides)

    def update_items_overrides_bulk(self, item_ids: list[str], overrides: dict[str, Any]) -> dict[str, Any]:
        """Update per-file settings for ONE or MANY selected files at once."""
        id_set = set(item_ids or [])
        with self._lock:
            for it in self._queue:
                if it["id"] in id_set:
                    cur = dict(it.get("overrides", {}))
                    for k, v in (overrides or {}).items():
                        # "__KEEP__" sentinel allows bulk modal to leave mixed fields untouched
                        if v == "__KEEP__":
                            continue
                        if v is None or (isinstance(v, str) and v.strip() == ""):
                            cur.pop(k, None)
                        else:
                            cur[k] = v
                    # If printer changed, clear incompatible tray unless tray was also explicitly set,
                    # and clear any per-file driver DEVMODE saved for a DIFFERENT printer
                    if "printer" in (overrides or {}) and (overrides or {}).get("printer") != "__KEEP__":
                        if "tray" not in (overrides or {}):
                            cur.pop("tray", None)
                        new_eff_printer = str(cur.get("printer", "") or self._settings.get("printer", "") or "")
                        dm_entry = self._item_devmodes.get(it["id"])
                        if dm_entry and dm_entry[0] != new_eff_printer:
                            self._item_devmodes.pop(it["id"], None)
                            it.pop("driver_profile", None)
                    it["overrides"] = cur
        return {"queue": self._get_queue_snapshot(), "totals": self._compute_totals()}

    def reset_item_overrides(self, item_id: str) -> dict[str, Any]:
        return self.reset_items_overrides_bulk([item_id])

    def reset_items_overrides_bulk(self, item_ids: list[str]) -> dict[str, Any]:
        id_set = set(item_ids or [])
        with self._lock:
            for it in self._queue:
                if it["id"] in id_set:
                    it["overrides"] = {}
                    it.pop("driver_profile", None)
                    self._item_devmodes.pop(it["id"], None)
        return {"queue": self._get_queue_snapshot(), "totals": self._compute_totals()}

    def restore_items_overrides(self, overrides_by_id: dict[str, dict[str, Any]]) -> dict[str, Any]:
        """Atomically restore exact per-item overrides snapshots (for Ctrl+Z Undo / Ctrl+Y Redo)."""
        mapping = overrides_by_id or {}
        with self._lock:
            for it in self._queue:
                if it["id"] in mapping:
                    snap = mapping[it["id"]]
                    it["overrides"] = dict(snap) if isinstance(snap, dict) else {}
        return {"queue": self._get_queue_snapshot(), "totals": self._compute_totals()}

    def remove_items(self, item_ids: list[str]) -> dict[str, Any]:
        id_set = set(item_ids or [])
        with self._lock:
            self._queue = [it for it in self._queue if it["id"] not in id_set]
            for iid in id_set:
                self._item_devmodes.pop(iid, None)
        return {"queue": self._get_queue_snapshot(), "totals": self._compute_totals()}

    def clear_queue(self) -> dict[str, Any]:
        with self._lock:
            self._queue = []
            self._item_devmodes.clear()
        return {"queue": [], "totals": self._compute_totals()}

    def move_item(self, item_id: str, direction: str) -> dict[str, Any]:
        with self._lock:
            idx = next((i for i, it in enumerate(self._queue) if it["id"] == item_id), -1)
            if idx < 0:
                return {"queue": self._get_queue_snapshot()}
            item = self._queue.pop(idx)
            if direction == "up":
                self._queue.insert(max(0, idx - 1), item)
            elif direction == "down":
                self._queue.insert(min(len(self._queue), idx + 1), item)
            elif direction == "top":
                self._queue.insert(0, item)
            elif direction == "bottom":
                self._queue.append(item)
        return {"queue": self._get_queue_snapshot()}

    def sort_queue(self, column: str, ascending: bool = True) -> dict[str, Any]:
        key_map = {
            "name": lambda x: (x.get("name") or "").lower(),
            "type": lambda x: (x.get("type") or "").lower(),
            "pages": lambda x: x.get("pages") if x.get("pages") is not None else -1,
            "color_pages": lambda x: x.get("color_pages") if x.get("color_pages") is not None else -1,
            "bw_pages": lambda x: x.get("bw_pages") if x.get("bw_pages") is not None else -1,
            "size_bytes": lambda x: x.get("size_bytes") or 0,
            "modified_ts": lambda x: x.get("modified_ts") or 0,
        }
        key_fn = key_map.get(column, key_map["name"])
        with self._lock:
            self._queue.sort(key=key_fn, reverse=not ascending)
        return {"queue": self._get_queue_snapshot()}

    def open_item_file(self, path: str) -> None:
        if path and os.path.isfile(path):
            os.startfile(path)

    def reveal_in_explorer(self, path: str) -> None:
        if path and os.path.exists(path):
            subprocess.Popen(["explorer.exe", "/select,", os.path.abspath(path)])

    def paste_from_clipboard(self) -> dict[str, Any]:
        """Paste copied images (screenshots / WhatsApp / browser / Paint) or copied files/folders
        from the Windows clipboard directly into the main print queue (Ctrl+V)."""
        import datetime as _dt
        import io as _io
        from PIL import Image, ImageGrab
        import win32clipboard

        pasted_dir = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "BatchPrint", "pasted")

        # 1. Try PIL ImageGrab first (handles both CF_HDROP file lists and CF_DIB / CF_DIBV5 images!)
        clip_obj = None
        try:
            clip_obj = ImageGrab.grabclipboard()
        except Exception:
            clip_obj = None

        if isinstance(clip_obj, list) and clip_obj:
            valid_paths = [os.path.abspath(str(p)) for p in clip_obj if p and os.path.exists(str(p))]
            if valid_paths:
                res = self.add_paths(valid_paths)
                return {
                    "ok": True,
                    "kind": "files",
                    "added": int(res.get("added", 0)),
                    "total_clip": len(valid_paths),
                    "queue": res.get("queue", self._get_queue_snapshot()),
                    "totals": res.get("totals", self._compute_totals()),
                }

        if isinstance(clip_obj, Image.Image):
            os.makedirs(pasted_dir, exist_ok=True)
            stamp = _dt.datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:19]
            out_path = os.path.join(pasted_dir, f"Pasted_Image_{stamp}.png")
            img = clip_obj
            if img.mode not in ("RGB", "RGBA", "L"):
                img = img.convert("RGB")
            img.save(out_path, format="PNG")
            res = self.add_paths([out_path])
            q = res.get("queue", self._get_queue_snapshot())
            new_id = next((it["id"] for it in q if it.get("path", "").lower() == out_path.lower()), None)
            return {
                "ok": True,
                "kind": "image",
                "added": int(res.get("added", 0)),
                "item_id": new_id,
                "filename": os.path.basename(out_path),
                "queue": q,
                "totals": res.get("totals", self._compute_totals()),
            }

        # 2. Fallback via Win32 clipboard: custom "PNG" format, CF_HDROP, or copied local file path text
        try:
            win32clipboard.OpenClipboard()
            try:
                if win32clipboard.IsClipboardFormatAvailable(win32clipboard.CF_HDROP):
                    raw_paths = win32clipboard.GetClipboardData(win32clipboard.CF_HDROP)
                    valid_paths = [os.path.abspath(str(p)) for p in (raw_paths or []) if p and os.path.exists(str(p))]
                    if valid_paths:
                        win32clipboard.CloseClipboard()
                        res = self.add_paths(valid_paths)
                        return {
                            "ok": True,
                            "kind": "files",
                            "added": int(res.get("added", 0)),
                            "total_clip": len(valid_paths),
                            "queue": res.get("queue", self._get_queue_snapshot()),
                            "totals": res.get("totals", self._compute_totals()),
                        }

                png_fmt = win32clipboard.RegisterClipboardFormat("PNG")
                if win32clipboard.IsClipboardFormatAvailable(png_fmt):
                    png_bytes = win32clipboard.GetClipboardData(png_fmt)
                    if png_bytes:
                        img = Image.open(_io.BytesIO(bytes(png_bytes)))
                        img.load()
                        win32clipboard.CloseClipboard()
                        os.makedirs(pasted_dir, exist_ok=True)
                        stamp = _dt.datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:19]
                        out_path = os.path.join(pasted_dir, f"Pasted_Image_{stamp}.png")
                        img.save(out_path, format="PNG")
                        res = self.add_paths([out_path])
                        q = res.get("queue", self._get_queue_snapshot())
                        new_id = next((it["id"] for it in q if it.get("path", "").lower() == out_path.lower()), None)
                        return {
                            "ok": True,
                            "kind": "image",
                            "added": int(res.get("added", 0)),
                            "item_id": new_id,
                            "filename": os.path.basename(out_path),
                            "queue": q,
                            "totals": res.get("totals", self._compute_totals()),
                        }

                if win32clipboard.IsClipboardFormatAvailable(win32clipboard.CF_UNICODETEXT):
                    txt = str(win32clipboard.GetClipboardData(win32clipboard.CF_UNICODETEXT) or "").strip()
                    cand_paths = []
                    for line in txt.splitlines():
                        p = line.strip().strip('"').strip("'")
                        if p and os.path.exists(p):
                            cand_paths.append(os.path.abspath(p))
                    if cand_paths:
                        win32clipboard.CloseClipboard()
                        res = self.add_paths(cand_paths)
                        return {
                            "ok": True,
                            "kind": "files",
                            "added": int(res.get("added", 0)),
                            "total_clip": len(cand_paths),
                            "queue": res.get("queue", self._get_queue_snapshot()),
                            "totals": res.get("totals", self._compute_totals()),
                        }
            finally:
                try:
                    win32clipboard.CloseClipboard()
                except Exception:
                    pass
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

        return {"ok": False, "empty": True}

    def copy_items_to_clipboard(self, item_ids: list[str]) -> dict[str, Any]:
        """Copy selected queue file(s) to the Windows clipboard (CF_HDROP for Explorer/Apps,
        plus CF_DIB bitmap when a single image is selected so Ctrl+V works in WhatsApp/Paint/Word too!)."""
        import io as _io
        import struct as _struct
        from PIL import Image
        import win32clipboard

        id_set = set(item_ids or [])
        if not id_set:
            return {"ok": False, "error": "No files selected"}

        with self._lock:
            paths = [
                os.path.abspath(it["path"])
                for it in self._queue
                if it["id"] in id_set and it.get("path") and os.path.isfile(it["path"])
            ]
        if not paths:
            return {"ok": False, "error": "Selected file(s) not found on disk"}

        # DROPFILES header (20 bytes): pFiles=20, pt=(0,0), fNC=0, fWide=1 (UTF-16LE)
        drop_header = _struct.pack("<IiiII", 20, 0, 0, 0, 1)
        drop_body = ("\0".join(paths) + "\0\0").encode("utf-16le")
        drop_data = drop_header + drop_body

        dib_bytes: bytes | None = None
        if len(paths) == 1:
            ext = os.path.splitext(paths[0])[1].lower()
            if ext in (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff", ".gif"):
                try:
                    with Image.open(paths[0]) as im:
                        rgb = im.convert("RGB")
                        buf = _io.BytesIO()
                        rgb.save(buf, format="BMP")
                        raw_bmp = buf.getvalue()
                        if len(raw_bmp) > 14:
                            dib_bytes = raw_bmp[14:]
                except Exception:
                    dib_bytes = None

        try:
            win32clipboard.OpenClipboard()
            try:
                win32clipboard.EmptyClipboard()
                win32clipboard.SetClipboardData(win32clipboard.CF_HDROP, drop_data)
                if dib_bytes:
                    win32clipboard.SetClipboardData(win32clipboard.CF_DIB, dib_bytes)
            finally:
                win32clipboard.CloseClipboard()
            return {
                "ok": True,
                "count": len(paths),
                "has_image": bool(dib_bytes),
                "names": [os.path.basename(p) for p in paths],
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    # ── Microsoft-Style Live Print Preview ────────────────────────────────────

    def render_preview_page(
        self,
        item_id: str,
        page_index: int = 0,
        overrides: dict[str, Any] | None = None,
        ignore_crop: bool = False,
    ) -> dict[str, Any]:
        """Render a live, print-accurate preview PNG of a document reflecting current settings (incl. gutter, scale %, crop)."""
        with self._lock:
            item = next((dict(x) for x in self._queue if x["id"] == item_id), None)
            global_cfg = dict(self._settings)

        if not item:
            return {"ok": False, "error": "Document not found"}

        path = item["path"]
        name = item["name"]
        eff = resolve_effective_settings(global_cfg, overrides if overrides is not None else item.get("overrides"))

        try:
            self._last_preview_ts = time.monotonic()
            req_idx = max(0, int(page_index or 0))
            src_pdf = self._get_cached_pdf_if_ready(path, global_cfg)
            used_fast_page = False
            known_pages = int(item.get("pages") or 0)

            # Two-Stage Instant Word Preview:
            # For any non-tiny Word doc (>=18KB or >2 pages) whose full PDF is not cached yet, export ONLY
            # the requested page at Priority 0 (3x-6x faster!), while Stage-2 builds full PDF quietly when idle!
            # (Note: many .docx files from templates/Google Docs have stale <Pages>1</Pages> in docProps/app.xml,
            #  so file size check guarantees large docs ALWAYS get the fast single-page preview!)
            try:
                io_p = win_long_path(path)
                file_size = os.path.getsize(io_p) if os.path.isfile(io_p) else 0
            except OSError:
                file_size = 0
            can_fast_page = (
                src_pdf is None
                and item.get("group") == "word"
                and (known_pages > 2 or known_pages == 0 or file_size >= 18_000)
                and int(eff.get("pages_per_sheet") or 1) == 1
                and not str(eff.get("page_range") or "").strip()
                and str(eff.get("page_subset") or "all") == "all"
                and str(eff.get("page_order") or "normal") == "normal"
            )
            if can_fast_page:
                fast_pdf = self._get_or_convert_word_single_page(path, global_cfg, req_idx, priority=0)
                if fast_pdf:
                    src_pdf = fast_pdf
                    used_fast_page = True
                    # Ensure full PDF builds quietly once user isn't actively opening previews
                    self._schedule_word_preconvert(item_id, path, priority=15, wait_idle=True)

            if src_pdf is None:
                src_pdf = self._get_or_convert_cached_pdf(path, global_cfg, priority=1)

            rendered = render_single_preview_sheet(
                src_pdf, 0 if used_fast_page else req_idx, eff, name, ignore_crop=bool(ignore_crop)
            )
            b64 = base64.b64encode(rendered["png_bytes"]).decode("ascii")
            out_page_idx = req_idx if used_fast_page else rendered["page_index"]
            out_total = max(known_pages, req_idx + 1) if used_fast_page else rendered["total_pages"]
            is_duplex = str(eff.get("two_sided", "one_sided")) in ("long_edge", "short_edge", "manual")
            out_sheets = ((out_total + 1) // 2 if is_duplex else out_total) if used_fast_page else rendered["sheets"]
            return {
                "ok": True,
                "image": "data:image/png;base64," + b64,
                "page_index": out_page_idx,
                "total_pages": out_total,
                "sheets": out_sheets,
                "width": rendered["width"],
                "height": rendered["height"],
                "is_landscape": rendered["is_landscape"],
                "staple": eff.get("staple", "none"),
                "gutter_side": rendered.get("gutter_side", "none"),
                "gutter_ratio": rendered.get("gutter_ratio", 0.0),
                "has_crop": bool(eff.get("crop_box")),
                "paper_w_cm": rendered.get("paper_w_cm", 21.0),
                "paper_h_cm": rendered.get("paper_h_cm", 29.7),
                "content_w_cm": rendered.get("content_w_cm", 21.0),
                "content_h_cm": rendered.get("content_h_cm", 29.7),
                "content_box_norm": rendered.get("content_box_norm", {"x0": 0, "y0": 0, "x1": 1, "y1": 1}),
                "usable_center_cm": rendered.get("usable_center_cm", (10.5, 14.85)),
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def print_single_item_now(self, item_id: str, overrides: dict[str, Any] | None = None) -> dict[str, Any]:
        """Print one specific document immediately (from the Microsoft-style Print Preview panel)."""
        if overrides is not None:
            self.update_item_overrides(item_id, overrides)
        with self._lock:
            if self._printing:
                return {"ok": False, "error": "A print job is already running"}
            target = next((dict(it, overrides=dict(it.get("overrides", {}))) for it in self._queue if it["id"] == item_id), None)
            if not target:
                return {"ok": False, "error": "Document not found"}
            self._printing = True
            self._cancel_event.clear()
            self._pause_event.set()
            settings_snapshot = dict(self._settings)
            settings_snapshot["repeat_batch"] = 1

        t = threading.Thread(target=self._run_batch_worker, args=([target], settings_snapshot), daemon=True)
        t.start()
        return {"ok": True}

    def print_selected_items_now(self, item_ids: list[str], overrides: dict[str, Any] | None = None) -> dict[str, Any]:
        """Print a specific set of selected documents immediately (from Multi-File Preview)."""
        id_set = set(item_ids or [])
        if not id_set:
            return {"ok": False, "error": "No documents selected"}
        if overrides is not None:
            self.update_items_overrides_bulk(list(id_set), overrides)
        with self._lock:
            if self._printing:
                return {"ok": False, "error": "A print job is already running"}
            targets = [
                dict(it, overrides=dict(it.get("overrides", {})))
                for it in self._queue
                if it["id"] in id_set and not it.get("error")
            ]
            if not targets:
                return {"ok": False, "error": "No printable documents in selection"}
            self._printing = True
            self._cancel_event.clear()
            self._pause_event.set()
            settings_snapshot = dict(self._settings)
            settings_snapshot["repeat_batch"] = 1

        t = threading.Thread(target=self._run_batch_worker, args=(targets, settings_snapshot), daemon=True)
        t.start()
        return {"ok": True}

    # ── Merge Multiple Files into 1 PDF & Compose Multiple Items on 1 Page ───

    def _insert_generated_pdf_into_queue(
        self,
        pdf_path: str,
        uncheck_ids: list[str] | None = None,
        remove_ids: list[str] | None = None,
        initial_overrides: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Insert a newly merged/composed PDF right at the top of the source items, analyzed immediately."""
        res = analyze_file(pdf_path)
        item_id = uuid.uuid4().hex[:12]
        new_item: dict[str, Any] = {
            "id": item_id,
            "path": res["path"],
            "name": res["name"],
            "ext": res["ext"],
            "group": res["group"],
            "type": res["type"],
            "checked": True,
            "pages": res["pages"],
            "color_pages": res["color_pages"],
            "bw_pages": res["bw_pages"],
            "estimated": res["estimated"],
            "analyzing": False,
            "size_bytes": res["size_bytes"],
            "size_str": res["size_str"],
            "modified_ts": res["modified_ts"],
            "modified_str": res["modified_str"],
            "error": res["error"],
            "status": "queued",
            "status_detail": "",
            "overrides": dict(initial_overrides or {}),
        }
        uncheck_set = set(uncheck_ids or [])
        remove_set = set(remove_ids or [])
        with self._lock:
            insert_idx = len(self._queue)
            for idx, it in enumerate(self._queue):
                if it["id"] in uncheck_set or it["id"] in remove_set:
                    insert_idx = min(insert_idx, idx)
                    if it["id"] in uncheck_set:
                        it["checked"] = False
            if remove_set:
                self._queue = [it for it in self._queue if it["id"] not in remove_set]
                insert_idx = min(insert_idx, len(self._queue))
            self._queue.insert(insert_idx, new_item)
            # Also quietly pre-convert dropped PowerPoint files so legacy .ppt gets exact slide counts & instant preview/print
            ppt_items = [it for it in added_items if it.get("group") == "powerpoint" and not it.get("error")]
            if ppt_items:
                prewarm_powerpoint_engine()
                ppt_targets = [(pi["id"], pi["path"]) for pi in ppt_items[:20]]

                def _kick_ppt_preconvert():
                    for pid, ppath in ppt_targets:
                        self._schedule_word_preconvert(pid, ppath, priority=14, wait_idle=True)

                t_ppt = threading.Timer(0.65, _kick_ppt_preconvert)
                t_ppt.daemon = True
                t_ppt.start()

            snap = self._get_queue_snapshot()
            totals = self._compute_totals()
        self._emit("queue_updated", {"queue": snap, "totals": totals})
        return {"item": new_item, "queue": snap, "totals": totals}

    def merge_items_to_single_file(
        self,
        item_ids: list[str],
        remove_originals: bool = False,
        save_as: bool = False,
    ) -> dict[str, Any]:
        """Merge 2+ queued documents (PDF, Word, Images, Excel, etc.) in order into ONE combined PDF file."""
        id_set = set(item_ids or [])
        with self._lock:
            # Preserve exact queue order
            sources = [dict(it, overrides=dict(it.get("overrides", {}))) for it in self._queue if it["id"] in id_set]
            global_cfg = dict(self._settings)

        if len(sources) < 2:
            return {"ok": False, "error": "Select at least 2 files to merge"}

        try:
            entries: list[dict[str, Any]] = []
            for src in sources:
                pdf_src = self._get_or_convert_cached_pdf(src["path"], global_cfg, priority=1)
                ov = src.get("overrides") or {}
                entries.append({
                    "pdf_path": pdf_src,
                    "page_range": ov.get("page_range", ""),
                    "crop_box": ov.get("crop_box"),
                    "rotation": ov.get("rotation", 0),
                })

            os.makedirs(MERGED_OUTPUT_DIR, exist_ok=True)
            stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
            default_name = f"Merged_{len(sources)}_files_{stamp}.pdf"
            out_pdf = os.path.join(MERGED_OUTPUT_DIR, default_name)

            if save_as and self._window:
                chosen = self._window.create_file_dialog(
                    webview.FileDialog.SAVE,
                    directory=os.path.expanduser("~"),
                    save_filename=default_name,
                    file_types=("PDF Document (*.pdf)",),
                )
                if not chosen:
                    return {"ok": False, "cancelled": True}
                out_pdf = chosen[0] if isinstance(chosen, (list, tuple)) else str(chosen)
                if not out_pdf.lower().endswith(".pdf"):
                    out_pdf += ".pdf"

            info = merge_pdfs_to_file(entries, out_pdf)
            src_ids = [s["id"] for s in sources]
            # Inherit printer/duplex/staple override if source files had one
            inherited_ov: dict[str, Any] = {}
            for k in ("printer", "two_sided", "staple", "color_mode", "tray"):
                vals = [s.get("overrides", {}).get(k) for s in sources if s.get("overrides", {}).get(k)]
                if vals and len(set(vals)) == 1:
                    inherited_ov[k] = vals[0]
            ins = self._insert_generated_pdf_into_queue(
                out_pdf,
                uncheck_ids=None if remove_originals else src_ids,
                remove_ids=src_ids if remove_originals else None,
                initial_overrides=inherited_ov,
            )
            return {
                "ok": True,
                "path": out_pdf,
                "pages": info["pages"],
                "item_id": ins["item"]["id"],
                "queue": ins["queue"],
                "totals": ins["totals"],
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def _build_composer_item_payload(self, path: str, name: str, item_id: str, page_index: int = 0) -> dict[str, Any]:
        with self._lock:
            global_cfg = dict(self._settings)
        pdf_src = self._get_or_convert_cached_pdf(path, global_cfg, priority=1)
        thumb = render_composer_source_thumb(pdf_src, page_index=page_index, max_dim=900)
        b64 = base64.b64encode(thumb["png_bytes"]).decode("ascii")
        return {
            "source_id": item_id,
            "path": path,
            "name": name,
            "page_index": thumb["page_index"],
            "total_pages": thumb["total_pages"],
            "width_cm": thumb["width_cm"],
            "height_cm": thumb["height_cm"],
            "aspect": thumb["aspect"],
            "image": "data:image/png;base64," + b64,
        }

    def get_composer_items(self, item_ids: list[str]) -> dict[str, Any]:
        """Prepare crisp canvas thumbnails & natural aspect ratios for the Single-Page Composer modal."""
        id_set = set(item_ids or [])
        with self._lock:
            sources = [dict(it) for it in self._queue if it["id"] in id_set and not it.get("error")]
        if not sources:
            return {"ok": False, "error": "No valid files selected"}

        out: list[dict[str, Any]] = []
        for s in sources:
            try:
                out.append(self._build_composer_item_payload(s["path"], s["name"], s["id"], page_index=0))
            except Exception:
                continue
        if not out:
            return {"ok": False, "error": "Could not render selected files"}
        return {"ok": True, "items": out}

    def get_composer_item_page(self, path: str, name: str, source_id: str, page_index: int = 0) -> dict[str, Any]:
        """Switch the page rendered for one item inside the Single-Page Composer."""
        try:
            payload = self._build_composer_item_payload(path, name, source_id, page_index=int(page_index or 0))
            return {"ok": True, "item": payload}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def pick_files_for_composer(self) -> dict[str, Any]:
        """Pick one or more extra images/documents from disk directly into the Single-Page Composer."""
        if not self._window:
            return {"ok": False}
        result = self._window.create_file_dialog(
            webview.FileDialog.OPEN,
            directory=os.path.expanduser("~"),
            allow_multiple=True,
            file_types=build_file_dialog_filters(),
        )
        if not result:
            return {"ok": False, "cancelled": True}
        out: list[dict[str, Any]] = []
        for fp in list(result):
            if os.path.isfile(fp) and is_supported(fp):
                try:
                    out.append(
                        self._build_composer_item_payload(fp, os.path.basename(fp), "ext_" + uuid.uuid4().hex[:8], 0)
                    )
                except Exception:
                    continue
        return {"ok": True, "items": out}

    def compose_single_page(
        self,
        paper_size: str,
        orientation: str,
        placements: list[dict[str, Any]],
        action: str = "queue",
        source_item_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        """Render all placed items onto ONE exact-cm PDF page, then add to queue, save PDF, or print now!"""
        if not placements:
            return {"ok": False, "error": "Add at least one image or file to the page"}
        with self._lock:
            global_cfg = dict(self._settings)

        try:
            resolved: list[dict[str, Any]] = []
            for pl in placements:
                src_path = pl.get("path", "")
                if not src_path or not os.path.isfile(src_path):
                    continue
                pdf_src = self._get_or_convert_cached_pdf(src_path, global_cfg, priority=1)
                resolved.append({
                    "pdf_path": pdf_src,
                    "page_index": int(pl.get("page_index", 0) or 0),
                    "x_cm": float(pl.get("x_cm", 0) or 0),
                    "y_cm": float(pl.get("y_cm", 0) or 0),
                    "w_cm": float(pl.get("w_cm", 8.56) or 8.56),
                    "h_cm": float(pl.get("h_cm", 5.4) or 5.4),
                    "rotation": int(pl.get("rotation", 0) or 0),
                    "crop_box": pl.get("crop_box"),
                })

            os.makedirs(MERGED_OUTPUT_DIR, exist_ok=True)
            stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
            default_name = f"Combined_Page_{stamp}.pdf"
            out_pdf = os.path.join(MERGED_OUTPUT_DIR, default_name)

            if action == "save" and self._window:
                chosen = self._window.create_file_dialog(
                    webview.FileDialog.SAVE,
                    directory=os.path.expanduser("~"),
                    save_filename=default_name,
                    file_types=("PDF Document (*.pdf)",),
                )
                if not chosen:
                    return {"ok": False, "cancelled": True}
                out_pdf = chosen[0] if isinstance(chosen, (list, tuple)) else str(chosen)
                if not out_pdf.lower().endswith(".pdf"):
                    out_pdf += ".pdf"

            info = compose_items_on_single_page(resolved, paper_size, orientation, out_pdf)

            if action == "save":
                return {"ok": True, "path": out_pdf, "info": info}

            # Preserve printer override from source files so Print Now uses the file's chosen printer!
            inherited_ov: dict[str, Any] = {}
            if source_item_ids:
                src_set = set(source_item_ids)
                with self._lock:
                    src_items = [it for it in self._queue if it["id"] in src_set]
                for k in ("printer", "color_mode", "tray"):
                    vals = [it.get("overrides", {}).get(k) for it in src_items if it.get("overrides", {}).get(k)]
                    if vals:
                        inherited_ov[k] = vals[0]

            ins = self._insert_generated_pdf_into_queue(
                out_pdf,
                uncheck_ids=source_item_ids or [],
                initial_overrides=inherited_ov,
            )
            new_id = ins["item"]["id"]
            if action == "print":
                pr_ov = dict(inherited_ov)
                pr_ov.update({"paper_size": paper_size, "orientation": orientation, "scaling": "actual"})
                pr = self.print_single_item_now(
                    new_id,
                    overrides=pr_ov,
                )
                if not pr.get("ok"):
                    return {"ok": False, "error": pr.get("error", "Print failed"), "queue": ins["queue"], "totals": ins["totals"]}

            return {
                "ok": True,
                "path": out_pdf,
                "item_id": new_id,
                "info": info,
                "queue": ins["queue"],
                "totals": ins["totals"],
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    # ── Save / Load Queue Lists ───────────────────────────────────────────────

    def save_queue_dialog(self) -> dict[str, Any]:
        if not self._window:
            return {"ok": False}
        result = self._window.create_file_dialog(
            webview.FileDialog.SAVE,
            directory=os.path.expanduser("~"),
            save_filename="print-queue.bplist.json",
            file_types=("BatchPrint List (*.bplist.json;*.json)", "All files (*.*)"),
        )
        if not result:
            return {"ok": False}
        out_path = result[0] if isinstance(result, (list, tuple)) else str(result)
        payload = {
            "version": 1,
            "saved_at": dt.datetime.now().isoformat(),
            "items": [
                {"path": it["path"], "checked": it.get("checked", True), "overrides": it.get("overrides", {})}
                for it in self._get_queue_snapshot()
            ],
        }
        with open(out_path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, ensure_ascii=False)
        return {"ok": True, "path": out_path}

    def load_queue_dialog(self) -> dict[str, Any]:
        if not self._window:
            return {"ok": False}
        result = self._window.create_file_dialog(
            webview.FileDialog.OPEN,
            directory=os.path.expanduser("~"),
            allow_multiple=False,
            file_types=("BatchPrint List (*.bplist.json;*.json)", "All files (*.*)"),
        )
        if not result:
            return {"ok": False}
        in_path = result[0] if isinstance(result, (list, tuple)) else str(result)
        try:
            with open(in_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            items = data.get("items", []) if isinstance(data, dict) else []
            paths = [x["path"] for x in items if isinstance(x, dict) and x.get("path") and os.path.isfile(x["path"])]
            self.add_paths(paths)
            by_path = {os.path.abspath(x["path"]).lower(): x for x in items if isinstance(x, dict) and x.get("path")}
            with self._lock:
                for it in self._queue:
                    saved = by_path.get(it["path"].lower())
                    if saved:
                        it["checked"] = bool(saved.get("checked", True))
                        it["overrides"] = dict(saved.get("overrides", {}))
            # Also quietly pre-convert dropped PowerPoint files so legacy .ppt gets exact slide counts & instant preview/print
            ppt_items = [it for it in added_items if it.get("group") == "powerpoint" and not it.get("error")]
            if ppt_items:
                prewarm_powerpoint_engine()
                ppt_targets = [(pi["id"], pi["path"]) for pi in ppt_items[:20]]

                def _kick_ppt_preconvert():
                    for pid, ppath in ppt_targets:
                        self._schedule_word_preconvert(pid, ppath, priority=14, wait_idle=True)

                t_ppt = threading.Timer(0.65, _kick_ppt_preconvert)
                t_ppt.daemon = True
                t_ppt.start()

            snap = self._get_queue_snapshot()
            totals = self._compute_totals()
            self._emit("queue_updated", {"queue": snap, "totals": totals})
            return {"ok": True, "loaded": len(paths), "queue": snap, "totals": totals}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    # ── Batch Printing Execution (Per-File Printer + Hardware Stapling!) ──────

    def start_batch_print(self, printer_name: str = "") -> dict[str, Any]:
        with self._lock:
            if self._printing:
                return {"ok": False, "error": "A batch print job is already running"}
            target_printer = printer_name or self._settings.get("printer", "")
            if not target_printer:
                return {"ok": False, "error": "Please select a printer first"}
            to_print = [dict(it, overrides=dict(it.get("overrides", {}))) for it in self._queue if it.get("checked", True)]
            if not to_print:
                return {"ok": False, "error": "No documents selected to print"}
            self._printing = True
            self._cancel_event.clear()
            self._pause_event.set()
            settings_snapshot = dict(self._settings)
            settings_snapshot["printer"] = target_printer

        t = threading.Thread(target=self._run_batch_worker, args=(to_print, settings_snapshot), daemon=True)
        t.start()
        return {"ok": True}

    def cancel_batch_print(self) -> dict[str, Any]:
        self._cancel_event.set()
        self._pause_event.set()
        self._manual_duplex_result = False
        self._manual_duplex_wait.set()
        return {"ok": True}

    def toggle_pause_print(self) -> dict[str, Any]:
        if self._pause_event.is_set():
            self._pause_event.clear()
            paused = True
        else:
            self._pause_event.set()
            paused = False
        self._emit("print_paused", {"paused": paused})
        return {"paused": paused}

    def respond_manual_duplex(self, continue_printing: bool) -> None:
        self._manual_duplex_result = bool(continue_printing)
        self._manual_duplex_wait.set()

    def _prompt_manual_duplex(self, message: str) -> bool:
        self._manual_duplex_wait.clear()
        self._manual_duplex_result = False
        self._emit("manual_duplex_prompt", {"message": message})
        self._manual_duplex_wait.wait()
        return self._manual_duplex_result

    def _update_item_status(self, item_id: str, status: str, detail: str = "") -> None:
        with self._lock:
            for it in self._queue:
                if it["id"] == item_id:
                    it["status"] = status
                    it["status_detail"] = detail
                    break
        self._emit("item_status", {"id": item_id, "status": status, "detail": detail})

    def _run_batch_worker(self, items: list[dict[str, Any]], settings: dict[str, Any]) -> None:
        t0 = time.perf_counter()
        default_printer = settings["printer"]
        repeat_batch = max(1, int(settings.get("repeat_batch", 1) or 1))
        total_runs = len(items) * repeat_batch
        done_runs = 0

        printed_count = 0
        skipped_count = 0
        total_pages = 0
        total_sheets = 0
        report_items: list[dict[str, Any]] = []
        cancelled = False

        self._emit("print_started", {"total": total_runs, "printer": default_printer})
        canon_printed_printers: set[str] = set()
        canon_printed_item_ids: set[str] = set()

        for it in items:
            self._update_item_status(it["id"], "queued", "")

        try:
            with tempfile.TemporaryDirectory(prefix="bp_batch_") as batch_td:
                # Phase 1: Prepare every file once (in order), grouped by target printer so each printer gets 1 SINGLE Job!
                prepared_cache: dict[str, dict[str, Any]] = {}
                printer_order: list[str] = []
                printer_groups: dict[str, list[dict[str, Any]]] = {}
                caps_cache: dict[tuple[str, bool], dict[str, Any]] = {}
                stop_on_err = False
                last_phase1_emit = 0.0

                def _cached_caps(pname: str, include_pt: bool) -> dict[str, Any]:
                    ck = (pname, include_pt)
                    hit = caps_cache.get(ck)
                    if hit is None:
                        if not include_pt and (pname, True) in caps_cache:
                            return caps_cache[(pname, True)]
                        hit = get_printer_capabilities(pname, include_pt=include_pt)
                        caps_cache[ck] = hit
                    return hit

                for item_idx, item in enumerate(items):
                    self._pause_event.wait()
                    if self._cancel_event.is_set():
                        cancelled = True
                        break

                    item_id = item["id"]
                    name = item["name"]
                    path = item["path"]
                    eff = resolve_effective_settings(settings, item.get("overrides"))
                    ov_dict = item.get("overrides") or {}
                    ov_printer = str(ov_dict.get("printer") or "").strip()
                    item_printer = ov_printer if ov_printer else str(eff.get("printer") or default_printer)
                    eff["printer"] = item_printer
                    if ov_printer:
                        p_caps = _cached_caps(item_printer, include_pt=False)
                        if not str(ov_dict.get("tray") or "").strip():
                            valid_bins = {b["name"].lower() for b in p_caps.get("bins", [])}
                            cur_tray = str(eff.get("tray") or "").strip()
                            if cur_tray and valid_bins and cur_tray.lower() not in valid_bins:
                                eff["tray"] = ""
                        if not str(ov_dict.get("color_mode") or "").strip():
                            if p_caps.get("color_supported", False):
                                eff["color_mode"] = "auto"

                    now_ts = time.perf_counter()
                    if item_idx == 0 or item_idx == len(items) - 1 or (now_ts - last_phase1_emit) >= 0.15:
                        last_phase1_emit = now_ts
                        self._update_item_status(item_id, "printing", f"Preparing → {item_printer[:18]}")
                        self._emit("print_progress", {
                            "current": item_idx + 1,
                            "total": total_runs,
                            "file": name,
                            "printer": item_printer,
                            "round": 1,
                            "rounds": repeat_batch,
                        })

                    try:
                        item_td = os.path.join(batch_td, f"item_{item_idx:04d}")
                        if get_format_group(path) == "archive" and settings.get("extract_zip", True):
                            os.makedirs(item_td, exist_ok=True)
                            sub_files = expand_zip_archive(path, item_td)
                        else:
                            sub_files = [path]

                        item_printed_pages = 0
                        item_printed_sheets = 0
                        copies = max(1, int(eff.get("copies", 1) or 1))
                        is_duplex = str(eff.get("two_sided", "one_sided")) in ("long_edge", "short_edge", "manual")

                        with self._lock:
                            dm_entry = self._item_devmodes.get(item_id)
                        item_dm_bytes = dm_entry[1] if (dm_entry and dm_entry[0] == item_printer) else None

                        print_eff = dict(eff)
                        if item_dm_bytes:
                            dm_caps = _cached_caps(item_printer, include_pt=True)
                            dm_vals = _parse_devmode_to_app_settings(item_printer, item_dm_bytes, dm_caps)
                            for dk in ("tray", "paper_size", "two_sided", "staple", "color_mode"):
                                if not str(ov_dict.get(dk) or "").strip():
                                    dv = dm_vals.get(dk)
                                    # Never let an unstapled per-file DEVMODE (saved for tray/cardstock) wipe an active Global Staple!
                                    if dk == "staple" and str(dv or "none").lower() == "none" and str(print_eff.get("staple") or "none").lower() != "none":
                                        continue
                                    if dv not in (None, ""):
                                        print_eff[dk] = dv
                                    elif dk == "tray":
                                        print_eff["tray"] = ""

                        sub_entries: list[dict[str, Any]] = []
                        idx_sub = 0
                        while idx_sub < len(sub_files):
                            sub_path = sub_files[idx_sub]
                            idx_sub += 1
                            sub_td = os.path.join(item_td, f"sub_{idx_sub:04d}")
                            extra_attachments = []
                            cached_pdf = None
                            sub_group = get_format_group(sub_path)
                            if sub_group in ("word", "excel", "powerpoint"):
                                cached_pdf = self._get_cached_pdf_if_ready(sub_path, settings)
                            if cached_pdf:
                                pdf_src = cached_pdf
                            else:
                                os.makedirs(sub_td, exist_ok=True)
                                pdf_src, extra_attachments = convert_to_pdf(
                                    sub_path,
                                    sub_td,
                                    password=str(settings.get("pdf_password", "") or ""),
                                    skip_hidden_sheets=bool(settings.get("skip_hidden_sheets", True)),
                                    print_email_attachments=bool(settings.get("print_email_attachments", True)),
                                    priority=1,
                                )
                            if extra_attachments:
                                sub_files[idx_sub:idx_sub] = extra_attachments

                            prepared_pdf = os.path.join(sub_td, "prepared.pdf")
                            if not os.path.isdir(sub_td):
                                os.makedirs(sub_td, exist_ok=True)
                            prep = prepare_printable_source(pdf_src, prepared_pdf, print_eff, os.path.basename(sub_path))
                            logical_pages = prep["logical_pages"]
                            output_sides = prep["output_sides"]
                            sheets_this = (output_sides + 1) // 2 if is_duplex else output_sides
                            item_printed_pages += logical_pages * copies
                            item_printed_sheets += sheets_this * copies

                            sub_entry: dict[str, Any] = {
                                "pdf_path": prep["pdf_path"],
                                "eff": print_eff,
                                "job_title": os.path.basename(sub_path),
                                "base_dm_override": item_dm_bytes,
                                "item_id": item_id,
                            }
                            if prep["page_indices"] is not None:
                                sub_entry["page_indices"] = prep["page_indices"]
                                sub_entry["first_landscape"] = prep["first_landscape"]
                            sub_entries.append(sub_entry)

                        prepared_cache[item_id] = {
                            "item_id": item_id,
                            "name": name,
                            "path": path,
                            "printer": item_printer,
                            "staple": print_eff.get("staple", "none"),
                            "copies": copies,
                            "pages_per_round": item_printed_pages,
                            "sheets_per_round": item_printed_sheets,
                            "entries": sub_entries,
                        }
                    except InterruptedError:
                        cancelled = True
                        self._update_item_status(item_id, "skipped", "Cancelled")
                        report_items.append({
                            "name": name, "path": path, "printer": item_printer, "staple": eff.get("staple", "none"),
                            "status": "Skipped", "pages": 0, "sheets": 0, "copies": 0, "reason": "Cancelled by user",
                        })
                        break
                    except (ConversionError, Exception) as exc:
                        reason = str(exc) or "Unknown error"
                        skipped_count += 1
                        self._update_item_status(item_id, "skipped", reason)
                        report_items.append({
                            "name": name, "path": path, "printer": item_printer, "staple": eff.get("staple", "none"),
                            "status": "Skipped", "pages": 0, "sheets": 0, "copies": 0, "reason": reason,
                        })
                        if settings.get("on_error") == "stop":
                            stop_on_err = True
                            break

                # Assemble round order per target printer so EVERY printer receives ONE SINGLE Spooler Job!
                if not cancelled and not (stop_on_err and not prepared_cache):
                    for batch_round in range(1, repeat_batch + 1):
                        for item in items:
                            rec = prepared_cache.get(item["id"])
                            if not rec:
                                continue
                            p_name = rec["printer"]
                            if p_name not in printer_groups:
                                printer_order.append(p_name)
                                printer_groups[p_name] = []
                            printer_groups[p_name].append((batch_round, rec))

                # Phase 2: Send 1 SINGLE unified Windows Spooler Job per printer (with per-file stapling/settings intact!)
                for p_name in printer_order:
                    self._pause_event.wait()
                    group_runs = printer_groups[p_name]
                    unique_recs: list[dict[str, Any]] = []
                    seen_ids: set[str] = set()
                    spool_entries: list[dict[str, Any]] = []
                    for _rnd, rec in group_runs:
                        spool_entries.extend(rec["entries"])
                        if rec["item_id"] not in seen_ids:
                            seen_ids.add(rec["item_id"])
                            unique_recs.append(rec)

                    if self._cancel_event.is_set():
                        cancelled = True
                        for rec in unique_recs:
                            self._update_item_status(rec["item_id"], "skipped", "Cancelled")
                            report_items.append({
                                "name": rec["name"], "path": rec["path"], "printer": p_name, "staple": rec["staple"],
                                "status": "Skipped", "pages": 0, "sheets": 0, "copies": 0, "reason": "Cancelled by user",
                            })
                        break

                    n_files = len(unique_recs)
                    batch_title = unique_recs[0]["name"] if (n_files == 1 and repeat_batch == 1) else f"CIPHER Print ({n_files} files)"
                    for rec in unique_recs:
                        self._update_item_status(
                            rec["item_id"], "printing",
                            f"1 Job ({n_files} files) → {p_name[:16]}" if n_files > 1 else f"Printing → {p_name[:18]}"
                        )
                    self._emit("print_progress", {
                        "current": min(total_runs, done_runs + len(group_runs)),
                        "total": total_runs,
                        "file": batch_title,
                        "printer": p_name,
                        "round": repeat_batch,
                        "rounds": repeat_batch,
                    })

                    try:
                        if is_canon_printer(p_name):
                            canon_printed_printers.add(p_name)
                            for rec in unique_recs:
                                canon_printed_item_ids.add(rec["item_id"])

                        last_page_emit = [0.0]
                        prog_lock = threading.Lock()
                        prog_inflight = [False]

                        def _on_spool_progress(sent_pg: int, tot_pg: int) -> None:
                            now_p = time.perf_counter()
                            if sent_pg != 1 and sent_pg != tot_pg and (now_p - last_page_emit[0]) < 0.35:
                                return
                            # Never block the GDI print loop on pywebview EdgeChrome.evaluate_js (which blocks on a semaphore
                            # when the window is minimized or occluded!)
                            with prog_lock:
                                if prog_inflight[0]:
                                    return
                                prog_inflight[0] = True
                                last_page_emit[0] = now_p
                            payload_p = {
                                "current": sent_pg,
                                "total": max(1, tot_pg),
                                "file": f"{batch_title} → {p_name[:22]}",
                                "printer": p_name,
                                "round": repeat_batch,
                                "rounds": repeat_batch,
                            }

                            def _send_async() -> None:
                                try:
                                    self._emit("print_progress", payload_p)
                                finally:
                                    with prog_lock:
                                        prog_inflight[0] = False

                            threading.Thread(target=_send_async, daemon=True).start()

                        print_batch_to_windows_printer(
                            spool_entries,
                            p_name,
                            batch_title=batch_title,
                            cancel_event=self._cancel_event,
                            manual_duplex_prompt=self._prompt_manual_duplex,
                            on_progress=_on_spool_progress,
                            caps_override=_cached_caps(p_name, include_pt=True),
                        )
                        for _rnd, rec in group_runs:
                            printed_count += 1
                            total_pages += rec["pages_per_round"]
                            total_sheets += rec["sheets_per_round"]
                            done_runs += 1
                            report_items.append({
                                "name": rec["name"],
                                "path": rec["path"],
                                "printer": p_name,
                                "staple": rec["staple"],
                                "status": "Printed",
                                "pages": rec["pages_per_round"],
                                "sheets": rec["sheets_per_round"],
                                "copies": rec["copies"],
                                "reason": "",
                            })
                        for rec in unique_recs:
                            tot_sh = rec["sheets_per_round"] * repeat_batch
                            self._update_item_status(rec["item_id"], "printed", f"{tot_sh} sheet(s)")
                    except InterruptedError:
                        cancelled = True
                        for rec in unique_recs:
                            self._update_item_status(rec["item_id"], "skipped", "Cancelled")
                            report_items.append({
                                "name": rec["name"], "path": rec["path"], "printer": p_name, "staple": rec["staple"],
                                "status": "Skipped", "pages": 0, "sheets": 0, "copies": 0, "reason": "Cancelled by user",
                            })
                        break
                    except Exception as exc:
                        reason = str(exc) or "Unknown error"
                        for rec in unique_recs:
                            skipped_count += 1
                            self._update_item_status(rec["item_id"], "skipped", reason)
                            report_items.append({
                                "name": rec["name"], "path": rec["path"], "printer": p_name, "staple": rec["staple"],
                                "status": "Skipped", "pages": 0, "sheets": 0, "copies": 0, "reason": reason,
                            })
                        if settings.get("on_error") == "stop":
                            break
        finally:
            elapsed = time.perf_counter() - t0
            time_str = f"{elapsed:.1f} s" if elapsed < 60 else f"{int(elapsed // 60)}m {elapsed % 60:.0f}s"
            report = {
                "printer": default_printer,
                "completed_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "printed": printed_count,
                "skipped": skipped_count,
                "pages": total_pages,
                "sheets": total_sheets,
                "time_sec": round(elapsed, 2),
                "time_str": time_str,
                "cancelled": cancelled,
                "items": report_items,
            }
            self._last_report = report

            if settings.get("auto_save_report", False):
                self._auto_save_report(report, settings.get("report_folder", ""))

            if settings.get("auto_print_report", False) and not cancelled:
                try:
                    self.print_last_report()
                except Exception:
                    pass

            canon_reset_payload = self._reset_canon_after_print(canon_printed_printers, canon_printed_item_ids)

            with self._lock:
                self._printing = False
            fin_payload: dict[str, Any] = {
                "report": report,
                "show_report": bool(settings.get("show_report", True)),
            }
            if canon_reset_payload:
                fin_payload.update(canon_reset_payload)
            self._emit("print_finished", fin_payload)

    def _reset_canon_after_print(
        self,
        canon_printers: set[str],
        canon_item_ids: set[str],
    ) -> dict[str, Any] | None:
        """Reset all Canon printer driver DEVMODEs & print settings back to clean defaults after every print batch
        so cardstock (Heavy7), custom trays, stapling, duplex, or copies NEVER stick to the next job."""
        if not canon_printers:
            return None
        for p_name in canon_printers:
            clear_synced_devmode(p_name)

        _RESET_KEYS = (
            "copies", "collation", "repeat_batch", "page_range",
            "orientation", "two_sided", "staple", "color_mode",
            "tray", "paper_size", "scaling", "page_scale_pct",
            "binding_edge", "gutter_mm", "pages_per_sheet",
        )
        cur_printer = ""
        with self._lock:
            for iid in canon_item_ids:
                self._item_devmodes.pop(iid, None)
            if canon_item_ids:
                for it in self._queue:
                    if it["id"] in canon_item_ids:
                        it.pop("driver_profile", None)
                        ov = it.get("overrides")
                        if isinstance(ov, dict):
                            for k in _RESET_KEYS:
                                ov.pop(k, None)
            cur_printer = str(self._settings.get("printer", "") or "")
            if cur_printer in canon_printers:
                for k in _RESET_KEYS:
                    self._settings[k] = DEFAULT_SETTINGS[k]
                self._save_settings()
            snap_settings = dict(self._settings)
            snap_queue = self._get_queue_snapshot()

        p_caps = get_printer_capabilities(cur_printer, include_pt=True) if cur_printer in canon_printers else None
        return {
            "canon_reset": True,
            "settings": snap_settings,
            "totals": self._compute_totals(),
            "queue": snap_queue,
            "printer_caps": p_caps,
        }

    def _auto_save_report(self, report: dict[str, Any], folder: str) -> None:
        try:
            target_dir = folder or os.path.join(os.path.expanduser("~"), "Documents", "BatchPrint Reports")
            os.makedirs(target_dir, exist_ok=True)
            stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
            csv_path = os.path.join(target_dir, f"BatchPrint_Report_{stamp}.csv")
            with open(csv_path, "w", newline="", encoding="utf-8-sig") as fh:
                w = csv.writer(fh)
                w.writerow(["#", "File", "Printer", "Staple", "Status", "Pages", "Sheets", "Copies", "Reason", "Path"])
                for idx, r in enumerate(report.get("items", []), start=1):
                    w.writerow([idx, r["name"], r.get("printer", ""), r.get("staple", "none"), r["status"], r["pages"], r["sheets"], r["copies"], r["reason"], r["path"]])
        except Exception:
            pass

    def print_last_report(self) -> dict[str, Any]:
        if not self._last_report:
            return {"ok": False, "error": "No report available"}
        target = self._last_report.get("printer") or self._settings.get("printer", "")
        if not target:
            return {"ok": False, "error": "No printer selected"}
        try:
            with tempfile.TemporaryDirectory(prefix="bp_rep_") as td:
                pdf_path = os.path.join(td, "batch_report.pdf")
                generate_report_pdf(self._last_report, pdf_path)
                eff = {
                    "copies": 1, "collation": "sets", "two_sided": "one_sided", "staple": "none",
                    "orientation": "portrait", "color_mode": "auto", "tray": self._settings.get("tray", ""),
                    "paper_size": "a4", "print_dpi": 300,
                }
                print_pdf_to_windows_printer(pdf_path, target, eff, "BatchPrint Summary Report")
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def export_report_csv(self) -> dict[str, Any]:
        if not self._last_report or not self._window:
            return {"ok": False}
        stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
        result = self._window.create_file_dialog(
            webview.FileDialog.SAVE,
            directory=os.path.expanduser("~"),
            save_filename=f"BatchPrint_Report_{stamp}.csv",
            file_types=("CSV Report (*.csv)", "All files (*.*)"),
        )
        if not result:
            return {"ok": False}
        out_path = result[0] if isinstance(result, (list, tuple)) else str(result)
        with open(out_path, "w", newline="", encoding="utf-8-sig") as fh:
            w = csv.writer(fh)
            w.writerow(["#", "File", "Printer", "Staple", "Status", "Pages", "Sheets", "Copies", "Reason", "Path"])
            for idx, r in enumerate(self._last_report.get("items", []), start=1):
                w.writerow([idx, r["name"], r.get("printer", ""), r.get("staple", "none"), r["status"], r["pages"], r["sheets"], r["copies"], r["reason"], r["path"]])
        return {"ok": True, "path": out_path}
