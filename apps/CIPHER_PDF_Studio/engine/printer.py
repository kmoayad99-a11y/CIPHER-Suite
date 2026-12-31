"""Real Windows GDI printer discovery, driver properties, Acrobat-style print imposition & GDI spooler."""

from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
import contextlib
import ctypes
from ctypes import wintypes as _wt
import io
import json
import math
import os
import re
import struct
import threading
import time
from typing import Any, Dict, List, Optional, Set, Tuple

import pymupdf
from PIL import Image, ImageWin
import win32con
import win32gui
import win32print
import win32ui

from .crop_marks import draw_crop_marks, draw_fold_marks, draw_page_frames
from .pdf_ops import _candidate_booklet_grids, _clip_for_placement, create_booklet
from .units import PT_PER_CM, PT_PER_MM, parse_range_list, resolve_single_page_expr

_CACHE_LOCK = threading.RLock()
_LIST_ENUM_LOCK = threading.Lock()
_PRINTER_LOCKS: Dict[str, threading.RLock] = {}
_DEVMODE_CACHE: Dict[str, Any] = {}
_APP_OVERRIDES_CACHE: Dict[str, Dict[str, Any]] = {}
_PRINTERS_CACHE: Optional[Dict[str, Any]] = None
_PRINTERS_CACHE_TS: float = 0.0
_PRINTERS_CACHE_TTL: float = 60.0
_PAPER_MAP_CACHE: Dict[str, Dict[int, Tuple[float, float, str]]] = {}
_SETTINGS_CACHE: Dict[str, Dict[str, Any]] = {}
_WARM_STARTED: bool = False

_PRINT_PREFS_FILE = os.path.join(
    os.path.expanduser("~"), ".printshop_pdf_studio", "print_prefs.json"
)
_PRINT_PREFS_LOADED_PATH: Optional[str] = None
_PRINT_PREFS_DATA: Dict[str, Any] = {"last_printer": "", "last_print_cfg": {}, "printers": {}}

_UI_CFG_PERSIST_KEYS = (
    "printer", "grayscale",
    "page_range_mode", "pages_expr", "subset", "reverse_pages",
    "handling_mode", "size_submode", "custom_scale_pct", "choose_paper_by_pdf_size",
    "tile_scale_pct", "overlap_pt", "poster_cut_marks",
    "pages_per_sheet", "multiple_cols", "multiple_rows", "page_order", "add_frames", "auto_rotate",
    "booklet_subset", "booklet_binding", "booklet_copies_per_sheet", "booklet_crop_marks",
    "duplex", "paper_id", "paper_w_mm", "paper_h_mm", "form_name",
    "from_driver_properties", "_doc_id",
)

DEFAULT_PAPER_MM = (210.0, 297.0)


def _serialize_devmode_snapshot(dm) -> Optional[Dict[str, Any]]:
    if dm is None:
        return None
    try:
        raw_extra = bytes(getattr(dm, "DriverData", b"") or b"")
        return {
            "driver_version": int(getattr(dm, "DriverVersion", 0) or 0),
            "driver_extra": int(getattr(dm, "DriverExtra", len(raw_extra)) or 0),
            "fields": int(getattr(dm, "Fields", 0) or 0),
            "copies": 1,
            "collate": int(getattr(dm, "Collate", 1) if getattr(dm, "Collate", None) is not None else 1),
            "color": int(getattr(dm, "Color", 2) or 2),
            "duplex": int(getattr(dm, "Duplex", 1) or 1),
            "orientation": int(getattr(dm, "Orientation", 1) or 1),
            "paper_size": int(getattr(dm, "PaperSize", 0) or 0),
            "paper_width": int(getattr(dm, "PaperWidth", 0) or 0),
            "paper_length": int(getattr(dm, "PaperLength", 0) or 0),
            "form_name": str(getattr(dm, "FormName", "") or "").strip("\x00\u200e "),
            "driver_data_b64": base64.b64encode(raw_extra).decode("ascii"),
        }
    except Exception:
        return None


def _restore_devmode_from_snapshot(
    hPrinter,
    printer_name: str,
    base_dm,
    snap: Optional[Dict[str, Any]],
    fallback_settings: Optional[Dict[str, Any]] = None,
) -> Any:
    dm = _clone_devmode_for_printer(hPrinter, printer_name, base_dm)
    if dm is None:
        return None
    restored = False
    if isinstance(snap, dict) and snap:
        try:
            raw_extra = base64.b64decode(str(snap.get("driver_data_b64") or ""))
            if (
                int(getattr(dm, "DriverExtra", 0) or 0) == len(raw_extra)
                and int(getattr(dm, "DriverVersion", -1) or -1) == int(snap.get("driver_version", -2))
            ):
                if raw_extra:
                    dm.DriverData = raw_extra
                dm.Fields = int(snap.get("fields", getattr(dm, "Fields", 0)) or 0)
                dm.Copies = 1
                dm.Collate = int(snap.get("collate", 1))
                dm.Color = int(snap.get("color", 2))
                dm.Duplex = int(snap.get("duplex", 1))
                dm.Orientation = int(snap.get("orientation", 1))
                dm.PaperSize = int(snap.get("paper_size", 0))
                dm.PaperWidth = int(snap.get("paper_width", 0))
                dm.PaperLength = int(snap.get("paper_length", 0))
                fname = str(snap.get("form_name") or "").strip()
                if fname:
                    dm.FormName = fname[:31]
                if not _is_fiery_printer(printer_name, dm):
                    win32print.DocumentProperties(
                        0,
                        hPrinter,
                        printer_name,
                        dm,
                        dm,
                        win32con.DM_IN_BUFFER | win32con.DM_OUT_BUFFER,
                    )
                restored = True
        except Exception:
            restored = False
    if not restored and isinstance(fallback_settings, dict) and fallback_settings:
        dm = _clone_devmode_for_printer(hPrinter, printer_name, base_dm) or dm
        try:
            fb_clean = dict(fallback_settings)
            fb_clean["copies"] = 1
            _apply_cfg_to_devmode(dm, fb_clean, changed_keys=None, printer_name=printer_name)
            if not _is_fiery_printer(printer_name, dm):
                win32print.DocumentProperties(
                    0,
                    hPrinter,
                    printer_name,
                    dm,
                    dm,
                    win32con.DM_IN_BUFFER | win32con.DM_OUT_BUFFER,
                )
        except Exception:
            pass
    return dm


def _load_print_prefs(force: bool = False) -> Dict[str, Any]:
    """Return session-only in-memory print settings (never reload stale settings from disk across restarts)."""
    global _PRINT_PREFS_LOADED_PATH, _PRINT_PREFS_DATA
    with _CACHE_LOCK:
        path = _PRINT_PREFS_FILE
        if force or _PRINT_PREFS_LOADED_PATH != path:
            _PRINT_PREFS_DATA = {"last_printer": "", "last_print_cfg": {}, "printers": {}}
            _PRINT_PREFS_LOADED_PATH = path
            if path and os.path.isfile(path):
                try:
                    os.remove(path)
                except Exception:
                    pass
        return _PRINT_PREFS_DATA


def _save_print_prefs_unlocked() -> None:
    """Session-only retention: intentionally do not write print settings to disk."""
    return


def reset_session_print_settings() -> None:
    """Reset all in-memory session printer settings & DEVMODE overrides back to driver defaults."""
    global _PRINT_PREFS_DATA
    with _CACHE_LOCK:
        _DEVMODE_CACHE.clear()
        _APP_OVERRIDES_CACHE.clear()
        _SETTINGS_CACHE.clear()
        _PRINT_PREFS_DATA = {"last_printer": "", "last_print_cfg": {}, "printers": {}}
        path = _PRINT_PREFS_FILE
    if path and os.path.isfile(path):
        try:
            os.remove(path)
        except Exception:
            pass


def _persist_printer_state(
    printer_name: str,
    dm,
    settings: Dict[str, Any],
    app_overrides: Optional[Dict[str, Any]] = None,
    ui_cfg: Optional[Dict[str, Any]] = None,
    set_as_last: bool = True,
    merge_ui_cfg: bool = False,
) -> None:
    prefs = _load_print_prefs()
    with _CACHE_LOCK:
        printers_map = prefs.setdefault("printers", {})
        prev_entry = printers_map.get(printer_name)
        entry: Dict[str, Any] = dict(prev_entry) if isinstance(prev_entry, dict) else {}
        if isinstance(settings, dict) and settings:
            s_clean = dict(settings)
            s_clean["copies"] = 1
            s_clean["orientation"] = "auto"
            s_clean["collate"] = True
            entry["settings"] = s_clean
        if app_overrides is not None:
            ov_clean = dict(app_overrides)
            ov_clean.pop("copies", None)
            ov_clean.pop("orientation", None)
            ov_clean.pop("collate", None)
            entry["app_overrides"] = ov_clean
        snap = _serialize_devmode_snapshot(dm)
        if snap is not None:
            entry["devmode"] = snap
        entry["updated_at"] = round(time.time(), 3)
        printers_map[printer_name] = entry

        if set_as_last and printer_name:
            prefs["last_printer"] = printer_name

        if isinstance(ui_cfg, dict):
            cur_lcfg = prefs.get("last_print_cfg")
            if merge_ui_cfg and isinstance(cur_lcfg, dict):
                kept: Dict[str, Any] = dict(cur_lcfg)
                if cur_lcfg.get("printer") and cur_lcfg.get("printer") != printer_name:
                    # Drop previous printer's hardware-specific fields when switching to another printer
                    for hw_k in ("grayscale", "duplex", "paper_id", "paper_w_mm", "paper_h_mm", "form_name", "from_driver_properties"):
                        kept.pop(hw_k, None)
            else:
                kept = {}
            for k in _UI_CFG_PERSIST_KEYS:
                if k in ui_cfg and ui_cfg[k] is not None:
                    kept[k] = ui_cfg[k]
            kept["printer"] = printer_name
            kept.pop("copies", None)
            kept.pop("orientation", None)
            kept.pop("collate", None)
            if isinstance(settings, dict) and settings:
                for sk, pk in (
                    ("grayscale", "grayscale"),
                    ("duplex", "duplex"),
                    ("paper_size_id", "paper_id"),
                    ("paper_w_mm", "paper_w_mm"),
                    ("paper_h_mm", "paper_h_mm"),
                    ("form_name", "form_name"),
                ):
                    if sk in settings and settings[sk] is not None:
                        kept[pk] = settings[sk]
            prefs["last_print_cfg"] = kept
        elif isinstance(settings, dict) and settings:
            cur_lcfg = prefs.get("last_print_cfg")
            updated_lcfg = dict(cur_lcfg) if isinstance(cur_lcfg, dict) else {}
            updated_lcfg["printer"] = printer_name
            updated_lcfg["from_driver_properties"] = True
            updated_lcfg.pop("copies", None)
            updated_lcfg.pop("orientation", None)
            updated_lcfg.pop("collate", None)
            for sk, pk in (
                ("grayscale", "grayscale"),
                ("duplex", "duplex"),
                ("paper_size_id", "paper_id"),
                ("paper_w_mm", "paper_w_mm"),
                ("paper_h_mm", "paper_h_mm"),
                ("form_name", "form_name"),
            ):
                if sk in settings and settings[sk] is not None:
                    updated_lcfg[pk] = settings[sk]
            prefs["last_print_cfg"] = updated_lcfg

        _save_print_prefs_unlocked()


def get_saved_print_prefs() -> Dict[str, Any]:
    """Return a snapshot of the persisted last printer and last print UI settings."""
    prefs = _load_print_prefs()
    with _CACHE_LOCK:
        return {
            "last_printer": str(prefs.get("last_printer") or ""),
            "last_print_cfg": dict(prefs.get("last_print_cfg") or {}),
        }


@contextlib.contextmanager
def _com_sta():
    """Initialize COM STA on the current HTTP worker thread for safe printer driver calls."""
    co_inited = False
    try:
        import pythoncom

        try:
            pythoncom.CoInitialize()
            co_inited = True
        except Exception:
            co_inited = False
        yield
    finally:
        if co_inited:
            try:
                import pythoncom

                pythoncom.CoUninitialize()
            except Exception:
                pass


def _get_printer_lock(printer_name: str) -> threading.RLock:
    with _CACHE_LOCK:
        lk = _PRINTER_LOCKS.get(printer_name)
        if lk is None:
            lk = threading.RLock()
            _PRINTER_LOCKS[printer_name] = lk
        return lk


def _safe_devcap(printer_name: str, port_name: str, cap: int, default=None):
    try:
        res = win32print.DeviceCapabilities(printer_name, port_name, cap)
        return res if res not in (-1, None) else default
    except Exception:
        return default


def list_printers(force_refresh: bool = False, include_cached_settings: bool = True) -> Dict[str, Any]:
    """Enumerate installed Windows printers (cached for 60s) with duplex support, paper sizes & saved prefs."""
    global _PRINTERS_CACHE, _PRINTERS_CACHE_TS
    prefs = _load_print_prefs()
    if not force_refresh:
        with _CACHE_LOCK:
            if _PRINTERS_CACHE is not None and (time.monotonic() - _PRINTERS_CACHE_TS) < _PRINTERS_CACHE_TTL:
                out = {
                    "default_printer": _PRINTERS_CACHE["default_printer"],
                    "printers": _PRINTERS_CACHE["printers"],
                    "last_printer": str(prefs.get("last_printer") or ""),
                    "last_print_cfg": dict(prefs.get("last_print_cfg") or {}),
                }
                if include_cached_settings:
                    out["cached_settings"] = {k: dict(v) for k, v in _SETTINGS_CACHE.items()}
                return out

    with _LIST_ENUM_LOCK:
        if not force_refresh:
            with _CACHE_LOCK:
                if _PRINTERS_CACHE is not None and (time.monotonic() - _PRINTERS_CACHE_TS) < _PRINTERS_CACHE_TTL:
                    out = {
                        "default_printer": _PRINTERS_CACHE["default_printer"],
                        "printers": _PRINTERS_CACHE["printers"],
                        "last_printer": str(prefs.get("last_printer") or ""),
                        "last_print_cfg": dict(prefs.get("last_print_cfg") or {}),
                    }
                    if include_cached_settings:
                        out["cached_settings"] = {k: dict(v) for k, v in _SETTINGS_CACHE.items()}
                    return out

        with _com_sta():
            try:
                default_name = win32print.GetDefaultPrinter()
            except Exception:
                default_name = ""

            flags = win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS
            try:
                raw_list = win32print.EnumPrinters(flags, None, 2)
            except Exception:
                raw_list = []

            printers: List[Dict[str, Any]] = []
            new_paper_maps: Dict[str, Dict[int, Tuple[float, float, str]]] = {}
            for p in raw_list:
                name = str(p.get("pPrinterName") or "")
                if not name:
                    continue
                port = str(p.get("pPortName") or "")
                driver = str(p.get("pDriverName") or "")
                dc_duplex = _safe_devcap(name, port, 7, 0)  # DC_DUPLEX
                names = _safe_devcap(name, port, 16, []) or []  # DC_PAPERNAMES
                ids = _safe_devcap(name, port, 2, []) or []  # DC_PAPERS
                sizes = _safe_devcap(name, port, 3, []) or []  # DC_PAPERSIZE (tenths of mm)

                papers: List[Dict[str, Any]] = []
                pmap: Dict[int, Tuple[float, float, str]] = {}
                seen = set()
                seen_name_dims: Dict[Tuple[str, int, int], int] = {}
                for idx, pname in enumerate(names):
                    pid = int(ids[idx]) if idx < len(ids) else 0
                    sz = sizes[idx] if idx < len(sizes) else None
                    if not isinstance(sz, dict):
                        continue
                    w_mm = round(float(sz.get("x", 0)) / 10.0, 1)
                    h_mm = round(float(sz.get("y", 0)) / 10.0, 1)
                    if w_mm < 20.0 or h_mm < 20.0:
                        continue
                    clean_pname = str(pname).strip()
                    if pid > 0 and pid not in pmap:
                        pmap[pid] = (w_mm, h_mm, clean_pname)
                    key = (pid, clean_pname, w_mm, h_mm)
                    if key in seen:
                        continue
                    seen.add(key)
                    nd_key = (clean_pname.lower(), int(round(w_mm)), int(round(h_mm)))
                    nd_cnt = seen_name_dims.get(nd_key, 0) + 1
                    seen_name_dims[nd_key] = nd_cnt
                    display_pname = clean_pname if nd_cnt == 1 else f"{clean_pname} (R / بديل)"
                    papers.append({
                        "id": pid,
                        "name": display_pname,
                        "w_mm": w_mm,
                        "h_mm": h_mm,
                    })

                # Ensure common studio sheet sizes exist as selectable entries even if driver omits them
                existing_dims = {(round(pp["w_mm"]), round(pp["h_mm"])) for pp in papers}
                for label, pid, w_mm, h_mm in (
                    ("A4 (210 × 297 مم)", 9, 210.0, 297.0),
                    ("A3 (297 × 420 مم)", 8, 297.0, 420.0),
                    ("SRA3 (320 × 450 مم)", 0, 320.0, 450.0),
                    ("شيت ديجيتال (330 × 487 مم)", 0, 330.0, 487.0),
                ):
                    if (round(w_mm), round(h_mm)) not in existing_dims:
                        papers.append({"id": pid, "name": label, "w_mm": w_mm, "h_mm": h_mm})
                        if pid > 0 and pid not in pmap:
                            pmap[pid] = (w_mm, h_mm, label)

                new_paper_maps[name] = pmap
                printers.append({
                    "name": name,
                    "driver": driver,
                    "port": port,
                    "is_default": name == default_name,
                    "supports_duplex": bool(dc_duplex),
                    "papers": papers,
                })

            if not default_name and printers:
                default_name = printers[0]["name"]

            with _CACHE_LOCK:
                _PAPER_MAP_CACHE.update(new_paper_maps)
                _PRINTERS_CACHE = {
                    "default_printer": default_name,
                    "printers": printers,
                }
                _PRINTERS_CACHE_TS = time.monotonic()
                out = {
                    "default_printer": default_name,
                    "printers": printers,
                    "last_printer": str(prefs.get("last_printer") or ""),
                    "last_print_cfg": dict(prefs.get("last_print_cfg") or {}),
                }
                if include_cached_settings:
                    out["cached_settings"] = {k: dict(v) for k, v in _SETTINGS_CACHE.items()}
                return out


def warm_printers_cache_async() -> None:
    """Pre-warm printer list and per-printer settings in a daemon thread once per process."""
    global _WARM_STARTED
    with _CACHE_LOCK:
        if _WARM_STARTED:
            return
        _WARM_STARTED = True

    def _worker() -> None:
        try:
            data = list_printers(force_refresh=True, include_cached_settings=False)
            last_name = str(data.get("last_printer") or "")
            def_name = str(data.get("default_printer") or "")
            names = [str(p.get("name") or "") for p in (data.get("printers") or []) if p.get("name")]
            ordered: List[str] = []
            for priority_name in (last_name, def_name):
                if priority_name and priority_name in names and priority_name not in ordered:
                    ordered.append(priority_name)
            for n in names:
                if n not in ordered:
                    ordered.append(n)
            for pname in ordered:
                try:
                    get_printer_settings(pname)
                except Exception:
                    pass
        except Exception:
            pass

    threading.Thread(target=_worker, name="printer-warm", daemon=True).start()


def _clone_devmode_for_printer(hPrinter, printer_name: str, src_dm) -> Any:
    if src_dm is None:
        return None
    if _is_fiery_printer(printer_name, src_dm):
        lossless = _copy_devmode_lossless(src_dm)
        if lossless is not None:
            return lossless
    try:
        import pywintypes

        extra = max(0, int(getattr(src_dm, "DriverExtra", 0) or 0))
        dm_copy = pywintypes.DEVMODEType(extra)
        rc = win32print.DocumentProperties(
            0,
            hPrinter,
            printer_name,
            dm_copy,
            src_dm,
            win32con.DM_IN_BUFFER | win32con.DM_OUT_BUFFER,
        )
        if rc == win32con.IDOK:
            return dm_copy
    except Exception:
        pass
    return src_dm


def _paper_dims_for_id(printer_name: str, port_name: str, paper_id: int) -> Tuple[float, float, str]:
    fallback_map = {
        9: (210.0, 297.0, "A4"),
        8: (297.0, 420.0, "A3"),
        11: (148.0, 210.0, "A5"),
        1: (215.9, 279.4, "Letter"),
        5: (215.9, 355.6, "Legal"),
        70: (105.0, 148.0, "A6"),
    }
    pid_int = int(paper_id or 0)
    if pid_int > 0 and printer_name:
        with _CACHE_LOCK:
            pmap = _PAPER_MAP_CACHE.get(printer_name)
        if pmap is None:
            ids = _safe_devcap(printer_name, port_name, 2, []) or []
            sizes = _safe_devcap(printer_name, port_name, 3, []) or []
            names = _safe_devcap(printer_name, port_name, 16, []) or []
            pmap = {}
            for idx, pid in enumerate(ids):
                p_i = int(pid or 0)
                sz = sizes[idx] if idx < len(sizes) else None
                pname = str(names[idx]).strip() if idx < len(names) else ""
                if p_i > 0 and isinstance(sz, dict):
                    wx = float(sz.get("x", 0) or 0)
                    wy = float(sz.get("y", 0) or 0)
                    if wx >= 200.0 and wy >= 200.0 and p_i not in pmap:
                        pmap[p_i] = (round(wx / 10.0, 1), round(wy / 10.0, 1), pname)
            with _CACHE_LOCK:
                _PAPER_MAP_CACHE.setdefault(printer_name, pmap)
        hit = pmap.get(pid_int)
        if hit is not None:
            return hit
    return fallback_map.get(pid_int, (DEFAULT_PAPER_MM[0], DEFAULT_PAPER_MM[1], ""))


def _query_devmode_physical_mm(printer_name: str, dm) -> Optional[Tuple[float, float]]:
    """Query the driver's real physical sheet dimensions (mm) via read-only CreateDC."""
    if not printer_name or dm is None:
        return None
    raw_hdc = 0
    dc = None
    try:
        raw_hdc = win32gui.CreateDC("WINSPOOL", printer_name, dm)
        if not raw_hdc:
            return None
        dc = win32ui.CreateDCFromHandle(raw_hdc)
        dpi_x = max(1, int(dc.GetDeviceCaps(win32con.LOGPIXELSX) or 0))
        dpi_y = max(1, int(dc.GetDeviceCaps(win32con.LOGPIXELSY) or 0))
        pw = int(dc.GetDeviceCaps(win32con.PHYSICALWIDTH) or 0)
        ph = int(dc.GetDeviceCaps(win32con.PHYSICALHEIGHT) or 0)
        if pw <= 0 or ph <= 0:
            pw = int(dc.GetDeviceCaps(win32con.HORZRES) or 0)
            ph = int(dc.GetDeviceCaps(win32con.VERTRES) or 0)
        if pw <= 0 or ph <= 0:
            return None
        w_mm = round(pw / dpi_x * 25.4, 1)
        h_mm = round(ph / dpi_y * 25.4, 1)
        if w_mm < 20.0 or h_mm < 20.0:
            return None
        return w_mm, h_mm
    except Exception:
        return None
    finally:
        if dc is not None:
            try:
                dc.DeleteDC()
            except Exception:
                pass
        elif raw_hdc:
            try:
                win32gui.DeleteDC(raw_hdc)
            except Exception:
                pass


class _DEVMODEW_HEAD(ctypes.Structure):
    _fields_ = [
        ("dmDeviceName", _wt.WCHAR * 32),
        ("dmSpecVersion", _wt.WORD),
        ("dmDriverVersion", _wt.WORD),
        ("dmSize", _wt.WORD),
        ("dmDriverExtra", _wt.WORD),
        ("dmFields", _wt.DWORD),
        ("dmOrientation", ctypes.c_short),
        ("dmPaperSize", ctypes.c_short),
        ("dmPaperLength", ctypes.c_short),
        ("dmPaperWidth", ctypes.c_short),
        ("dmScale", ctypes.c_short),
        ("dmCopies", ctypes.c_short),
        ("dmDefaultSource", ctypes.c_short),
        ("dmPrintQuality", ctypes.c_short),
        ("dmColor", ctypes.c_short),
        ("dmDuplex", ctypes.c_short),
        ("dmYResolution", ctypes.c_short),
        ("dmTTOption", ctypes.c_short),
        ("dmCollate", ctypes.c_short),
        ("dmFormName", _wt.WCHAR * 32),
        ("dmLogPixels", _wt.WORD),
        ("dmBitsPerPel", _wt.DWORD),
        ("dmPelsWidth", _wt.DWORD),
        ("dmPelsHeight", _wt.DWORD),
        ("dmDisplayFlags", _wt.DWORD),
        ("dmDisplayFrequency", _wt.DWORD),
        ("dmICMMethod", _wt.DWORD),
        ("dmICMIntent", _wt.DWORD),
        ("dmMediaType", _wt.DWORD),
        ("dmDitherType", _wt.DWORD),
        ("dmReserved1", _wt.DWORD),
        ("dmReserved2", _wt.DWORD),
        ("dmPanningWidth", _wt.DWORD),
        ("dmPanningHeight", _wt.DWORD),
    ]


_PRNTVPT_LOCK = threading.Lock()
_PRNTVPT_FUNCS: Optional[Tuple[Any, Any, Any]] = None

_DEVMODE_COPY_ATTRS = (
    "DeviceName",
    "SpecVersion",
    "DriverVersion",
    "Fields",
    "Orientation",
    "PaperSize",
    "PaperLength",
    "PaperWidth",
    "Scale",
    "Copies",
    "DefaultSource",
    "PrintQuality",
    "Color",
    "Duplex",
    "YResolution",
    "TTOption",
    "Collate",
    "FormName",
    "LogPixels",
    "BitsPerPel",
    "PelsWidth",
    "PelsHeight",
    "DisplayFlags",
    "DisplayFrequency",
    "ICMMethod",
    "ICMIntent",
    "MediaType",
    "DitherType",
)


def _is_fiery_printer(printer_name: str = "", dm: Any = None) -> bool:
    """Detect Canon/EFI Fiery PostScript printers whose duplex/media live in private DriverData."""
    pn = str(printer_name or "").lower()
    if "fiery" in pn or "ipr" in pn:
        return True
    if dm is not None:
        try:
            raw = bytes(getattr(dm, "DriverData", b"") or b"")
            if raw and (
                b"EFDuplex" in raw
                or b"EFPrintSize" in raw
                or b"EFMediaType" in raw
                or b"Fiery" in raw
            ):
                return True
        except Exception:
            pass
    return False


def _copy_devmode_lossless(src_dm: Any) -> Any:
    """Clone a PyDEVMODEW in memory without DocumentProperties wiping Canon Fiery's Job Properties block."""
    if src_dm is None:
        return None
    try:
        import pywintypes

        raw_extra = bytes(getattr(src_dm, "DriverData", b"") or b"")
        dm_copy = pywintypes.DEVMODEType(len(raw_extra))
        for attr in _DEVMODE_COPY_ATTRS:
            try:
                val = getattr(src_dm, attr)
                if attr in ("DeviceName", "FormName") and isinstance(val, str):
                    val = val[:31]
                setattr(dm_copy, attr, val)
            except Exception:
                pass
        if raw_extra:
            dm_copy.DriverData = raw_extra
        return dm_copy
    except Exception:
        return None


def _pydevmode_to_raw_bytes(dm: Any, force_paper_id: Optional[int] = None) -> bytes:
    """Serialize a PyDEVMODEW + private DriverData into a standard 220-byte DEVMODEW + extra buffer."""
    raw_extra = bytes(getattr(dm, "DriverData", b"") or b"")
    head = _DEVMODEW_HEAD()
    head.dmDeviceName = str(getattr(dm, "DeviceName", "") or "")[:31]
    head.dmSpecVersion = int(getattr(dm, "SpecVersion", 0) or 0) & 0xFFFF
    head.dmDriverVersion = int(getattr(dm, "DriverVersion", 0) or 0) & 0xFFFF
    head.dmSize = ctypes.sizeof(_DEVMODEW_HEAD)
    head.dmDriverExtra = len(raw_extra) & 0xFFFF
    fields = int(getattr(dm, "Fields", 0) or 0) & 0xFFFFFFFF
    head.dmOrientation = int(getattr(dm, "Orientation", 0) or 0)
    if force_paper_id is not None:
        head.dmPaperSize = int(force_paper_id)
        head.dmPaperLength = 0
        head.dmPaperWidth = 0
        fields = (fields & ~win32con.DM_PAPERWIDTH & ~win32con.DM_PAPERLENGTH) | win32con.DM_PAPERSIZE
    else:
        head.dmPaperSize = int(getattr(dm, "PaperSize", 0) or 0)
        head.dmPaperLength = int(getattr(dm, "PaperLength", 0) or 0)
        head.dmPaperWidth = int(getattr(dm, "PaperWidth", 0) or 0)
    head.dmFields = fields
    head.dmScale = int(getattr(dm, "Scale", 0) or 0)
    head.dmCopies = int(getattr(dm, "Copies", 0) or 0)
    head.dmDefaultSource = int(getattr(dm, "DefaultSource", 0) or 0)
    head.dmPrintQuality = int(getattr(dm, "PrintQuality", 0) or 0)
    head.dmColor = int(getattr(dm, "Color", 0) or 0)
    head.dmDuplex = int(getattr(dm, "Duplex", 0) or 0)
    head.dmYResolution = int(getattr(dm, "YResolution", 0) or 0)
    head.dmTTOption = int(getattr(dm, "TTOption", 0) or 0)
    head.dmCollate = int(getattr(dm, "Collate", 0) or 0)
    head.dmFormName = str(getattr(dm, "FormName", "") or "")[:31]
    head.dmLogPixels = int(getattr(dm, "LogPixels", 0) or 0) & 0xFFFF
    head.dmBitsPerPel = int(getattr(dm, "BitsPerPel", 0) or 0) & 0xFFFFFFFF
    head.dmPelsWidth = int(getattr(dm, "PelsWidth", 0) or 0) & 0xFFFFFFFF
    head.dmPelsHeight = int(getattr(dm, "PelsHeight", 0) or 0) & 0xFFFFFFFF
    head.dmDisplayFlags = int(getattr(dm, "DisplayFlags", 0) or 0) & 0xFFFFFFFF
    head.dmDisplayFrequency = int(getattr(dm, "DisplayFrequency", 0) or 0) & 0xFFFFFFFF
    head.dmICMMethod = int(getattr(dm, "ICMMethod", 0) or 0) & 0xFFFFFFFF
    head.dmICMIntent = int(getattr(dm, "ICMIntent", 0) or 0) & 0xFFFFFFFF
    head.dmMediaType = int(getattr(dm, "MediaType", 0) or 0) & 0xFFFFFFFF
    head.dmDitherType = int(getattr(dm, "DitherType", 0) or 0) & 0xFFFFFFFF
    return bytes(head) + raw_extra


def _get_prntvpt_libs() -> Tuple[Any, Any, Any]:
    global _PRNTVPT_FUNCS
    with _PRNTVPT_LOCK:
        if _PRNTVPT_FUNCS is not None:
            return _PRNTVPT_FUNCS
        ole32 = ctypes.WinDLL("ole32")
        kernel32 = ctypes.WinDLL("kernel32")
        prntvpt = ctypes.WinDLL("prntvpt")

        ole32.CreateStreamOnHGlobal.argtypes = [_wt.HGLOBAL, _wt.BOOL, ctypes.POINTER(ctypes.c_void_p)]
        ole32.CreateStreamOnHGlobal.restype = ctypes.c_long
        ole32.GetHGlobalFromStream.argtypes = [ctypes.c_void_p, ctypes.POINTER(_wt.HGLOBAL)]
        ole32.GetHGlobalFromStream.restype = ctypes.c_long

        kernel32.GlobalAlloc.argtypes = [_wt.UINT, ctypes.c_size_t]
        kernel32.GlobalAlloc.restype = _wt.HGLOBAL
        kernel32.GlobalLock.argtypes = [_wt.HGLOBAL]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [_wt.HGLOBAL]
        kernel32.GlobalUnlock.restype = _wt.BOOL
        kernel32.GlobalSize.argtypes = [_wt.HGLOBAL]
        kernel32.GlobalSize.restype = ctypes.c_size_t

        prntvpt.PTOpenProvider.argtypes = [_wt.LPCWSTR, _wt.DWORD, ctypes.POINTER(ctypes.c_void_p)]
        prntvpt.PTOpenProvider.restype = ctypes.c_long
        prntvpt.PTCloseProvider.argtypes = [ctypes.c_void_p]
        prntvpt.PTCloseProvider.restype = ctypes.c_long
        prntvpt.PTConvertDevModeToPrintTicket.argtypes = [
            ctypes.c_void_p,
            _wt.ULONG,
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_void_p,
        ]
        prntvpt.PTConvertDevModeToPrintTicket.restype = ctypes.c_long
        prntvpt.PTMergeAndValidatePrintTicket.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_wchar_p),
        ]
        prntvpt.PTMergeAndValidatePrintTicket.restype = ctypes.c_long
        prntvpt.PTConvertPrintTicketToDevMode.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.POINTER(_wt.ULONG),
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_wchar_p),
        ]
        prntvpt.PTConvertPrintTicketToDevMode.restype = ctypes.c_long
        prntvpt.PTReleaseMemory.argtypes = [ctypes.c_void_p]
        prntvpt.PTReleaseMemory.restype = ctypes.c_long

        _PRNTVPT_FUNCS = (ole32, kernel32, prntvpt)
        return _PRNTVPT_FUNCS


def _com_release_stream(stm_ptr: ctypes.c_void_p) -> None:
    if stm_ptr and stm_ptr.value:
        try:
            vtable = ctypes.cast(stm_ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
            ctypes.WINFUNCTYPE(_wt.ULONG, ctypes.c_void_p)(vtable[2])(stm_ptr)
        except Exception:
            pass


def _pt_bytes_to_stream(ole32: Any, kernel32: Any, data: bytes) -> ctypes.c_void_p:
    hglob = kernel32.GlobalAlloc(0x0002, max(1, len(data)))
    if not hglob:
        raise MemoryError("GlobalAlloc failed")
    ptr = kernel32.GlobalLock(hglob)
    if data and ptr:
        ctypes.memmove(ptr, data, len(data))
    kernel32.GlobalUnlock(hglob)
    stm = ctypes.c_void_p()
    hr = ole32.CreateStreamOnHGlobal(hglob, True, ctypes.byref(stm))
    if hr < 0:
        raise OSError(f"CreateStreamOnHGlobal failed: {hr:#x}")
    return stm


def _pt_stream_to_bytes(ole32: Any, kernel32: Any, stm: ctypes.c_void_p) -> bytes:
    hglob = _wt.HGLOBAL()
    hr = ole32.GetHGlobalFromStream(stm, ctypes.byref(hglob))
    if hr < 0:
        raise OSError(f"GetHGlobalFromStream failed: {hr:#x}")
    sz = int(kernel32.GlobalSize(hglob) or 0)
    if sz <= 0:
        return b""
    ptr = kernel32.GlobalLock(hglob)
    try:
        return ctypes.string_at(ptr, sz).rstrip(b"\x00")
    finally:
        kernel32.GlobalUnlock(hglob)


def _fiery_dm_to_print_ticket_xml(
    ole32: Any,
    kernel32: Any,
    prntvpt: Any,
    hprov: ctypes.c_void_p,
    dm: Any,
) -> Optional[str]:
    """Convert Fiery DEVMODE to PrintTicket XML, falling back to A4 header when custom PaperSize=256 is active."""
    for force_pid in (None, 9):
        raw = _pydevmode_to_raw_bytes(dm, force_paper_id=force_pid)
        stm = _pt_bytes_to_stream(ole32, kernel32, b"")
        try:
            hr = prntvpt.PTConvertDevModeToPrintTicket(hprov, len(raw), raw, 2, stm)
            if hr >= 0:
                return _pt_stream_to_bytes(ole32, kernel32, stm).decode("utf-8", errors="replace")
        finally:
            _com_release_stream(stm)
    return None


def _read_fiery_duplex(dm: Any, printer_name: str) -> Optional[str]:
    """Read authoritative Canon/EFI Fiery duplex (`ns0000:DocumentEFDuplex`) from private DriverData."""
    if dm is None or not printer_name or not _is_fiery_printer(printer_name, dm):
        return None
    try:
        raw_extra = bytes(getattr(dm, "DriverData", b"") or b"")
        if not raw_extra:
            return None
        ole32, kernel32, prntvpt = _get_prntvpt_libs()
        with _com_sta():
            hprov = ctypes.c_void_p()
            hr = prntvpt.PTOpenProvider(printer_name, 1, ctypes.byref(hprov))
            if hr < 0 or not hprov.value:
                return None
            try:
                xml = _fiery_dm_to_print_ticket_xml(ole32, kernel32, prntvpt, hprov, dm)
                if not xml:
                    return None
                m = re.search(
                    r'<psf:Feature\s+name="[^"]*:DocumentEFDuplex"[^>]*>.*?<psf:Option\s+name="[^"]*:([^"]+)"',
                    xml,
                    re.S,
                )
                if not m:
                    return None
                opt = m.group(1).strip().lower()
                if opt in ("longedge", "top-top", "toptop", "duplexnoTumble".lower()):
                    return "long_edge"
                if opt in ("shortedge", "top-bottom", "topbottom", "duplextumble"):
                    return "short_edge"
                if opt in ("false", "off", "none", "simplex"):
                    return "simplex"
                return None
            finally:
                prntvpt.PTCloseProvider(hprov)
    except Exception:
        return None


def _apply_fiery_duplex(dm: Any, printer_name: str, duplex_mode: str) -> bool:
    """Write Canon/EFI Fiery `ns0000:DocumentEFDuplex` into `dm.DriverData` while preserving Sheet paper size & media."""
    if dm is None or not printer_name or not _is_fiery_printer(printer_name, dm):
        return False
    dmod = str(duplex_mode or "simplex").strip().lower()
    if dmod == "long_edge":
        ef_val = "LongEdge"
    elif dmod == "short_edge":
        ef_val = "ShortEdge"
    else:
        ef_val = "False"
    try:
        raw_extra = bytes(getattr(dm, "DriverData", b"") or b"")
        if not raw_extra:
            return False
        ole32, kernel32, prntvpt = _get_prntvpt_libs()
        with _com_sta():
            hprov = ctypes.c_void_p()
            hr = prntvpt.PTOpenProvider(printer_name, 1, ctypes.byref(hprov))
            if hr < 0 or not hprov.value:
                return False
            try:
                base_xml = _fiery_dm_to_print_ticket_xml(ole32, kernel32, prntvpt, hprov, dm)
                if not base_xml:
                    return False
                ns_m = re.search(r'xmlns:ns0000="([^"]+)"', base_xml)
                ns0 = ns_m.group(1) if ns_m else "http://schemas.efi.com/printschema/2003/11"
                delta_xml = (
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<psf:PrintTicket xmlns:psf="http://schemas.microsoft.com/windows/2003/08/printing/printschemaframework" '
                    'xmlns:psk="http://schemas.microsoft.com/windows/2003/08/printing/printschemakeywords" '
                    f'xmlns:ns0000="{ns0}" version="1">'
                    f'<psf:Feature name="ns0000:DocumentEFDuplex"><psf:Option name="ns0000:{ef_val}"/></psf:Feature>'
                    '</psf:PrintTicket>'
                )
                # Always pass fresh rewound IStreams to PTMergeAndValidatePrintTicket & PTConvertPrintTicketToDevMode
                stm_base = _pt_bytes_to_stream(ole32, kernel32, base_xml.encode("utf-8"))
                stm_delta = _pt_bytes_to_stream(ole32, kernel32, delta_xml.encode("utf-8"))
                stm_res = _pt_bytes_to_stream(ole32, kernel32, b"")
                err_merge = ctypes.c_wchar_p()
                try:
                    hr2 = prntvpt.PTMergeAndValidatePrintTicket(
                        hprov, stm_base, stm_delta, 2, stm_res, ctypes.byref(err_merge)
                    )
                    if hr2 < 0:
                        return False
                    res_xml = _pt_stream_to_bytes(ole32, kernel32, stm_res).decode("utf-8", errors="replace")
                finally:
                    _com_release_stream(stm_base)
                    _com_release_stream(stm_delta)
                    _com_release_stream(stm_res)

                stm_r2 = _pt_bytes_to_stream(ole32, kernel32, res_xml.encode("utf-8"))
                dm_sz = _wt.ULONG(0)
                dm_ptr = ctypes.c_void_p()
                err_conv = ctypes.c_wchar_p()
                try:
                    hr3 = prntvpt.PTConvertPrintTicketToDevMode(
                        hprov, stm_r2, 1, 2, ctypes.byref(dm_sz), ctypes.byref(dm_ptr), ctypes.byref(err_conv)
                    )
                    if hr3 < 0 or not dm_ptr.value or dm_sz.value <= 220:
                        return False
                    new_bytes = ctypes.string_at(dm_ptr.value, dm_sz.value)
                    prntvpt.PTReleaseMemory(dm_ptr)
                finally:
                    _com_release_stream(stm_r2)

                new_extra = new_bytes[220:]
                if len(new_extra) == len(raw_extra):
                    dm.DriverData = new_extra
                    return True
                return False
            finally:
                prntvpt.PTCloseProvider(hprov)
    except Exception:
        return False


_FIERY_PRINT_SIZE_IGNORE = frozenset({
    "",
    "sameaspagesize",
    "sameasdocumentsize",
    "sameasinput",
    "custompagesize",
    "custom",
    "none",
    "default",
    "auto",
    "automatic",
    "printerdefault",
})

_FIERY_PRINT_SIZE_MM: Dict[str, Tuple[float, float]] = {
    "a3": (297.0, 420.0),
    "a3sef": (297.0, 420.0),
    "isoa3": (297.0, 420.0),
    "a4": (210.0, 297.0),
    "a4r": (210.0, 297.0),
    "a4lef": (210.0, 297.0),
    "a4sef": (210.0, 297.0),
    "isoa4": (210.0, 297.0),
    "a5": (148.0, 210.0),
    "a5r": (148.0, 210.0),
    "a5lef": (148.0, 210.0),
    "a5sef": (148.0, 210.0),
    "isoa5": (148.0, 210.0),
    "a6": (105.0, 148.0),
    "isoa6": (105.0, 148.0),
    "b4": (257.0, 364.0),
    "jisb4": (257.0, 364.0),
    "b4jis": (257.0, 364.0),
    "b5": (182.0, 257.0),
    "b5r": (182.0, 257.0),
    "b5lef": (182.0, 257.0),
    "b5sef": (182.0, 257.0),
    "jisb5": (182.0, 257.0),
    "b5jis": (182.0, 257.0),
    "sra3": (320.0, 450.0),
    "sra3sef": (320.0, 450.0),
    "sra4": (225.0, 320.0),
    "sra4r": (225.0, 320.0),
    "sra4lef": (225.0, 320.0),
    "sra4sef": (225.0, 320.0),
    "letter": (215.9, 279.4),
    "letterr": (215.9, 279.4),
    "letterlef": (215.9, 279.4),
    "lettersef": (215.9, 279.4),
    "naletter": (215.9, 279.4),
    "legal": (215.9, 355.6),
    "legalsef": (215.9, 355.6),
    "tabloid": (279.4, 431.8),
    "ledger": (279.4, 431.8),
    "11x17": (279.4, 431.8),
    "11x17sef": (279.4, 431.8),
    "tabloidextra": (304.8, 457.2),
    "12x18": (304.8, 457.2),
    "12x18sef": (304.8, 457.2),
    "archb": (304.8, 457.2),
    "13x19": (330.2, 482.6),
    "13x19sef": (330.2, 482.6),
    "superb": (330.2, 482.6),
    "statement": (139.7, 215.9),
    "statementr": (139.7, 215.9),
    "halfletter": (139.7, 215.9),
    "executive": (184.1, 266.7),
    "exec": (184.1, 266.7),
    "8k": (270.0, 390.0),
    "16k": (195.0, 270.0),
    "16kr": (195.0, 270.0),
    "folio": (215.9, 330.2),
    "foolscap": (215.9, 330.2),
}


def _extract_fiery_ef_print_size(
    dm,
    printer_name: str = "",
    port_name: str = "",
) -> Optional[Tuple[int, float, float, str]]:
    """Parse Canon/EFI Fiery private `EFPrintSize` from DEVMODE `DriverData`, if explicitly set."""
    if dm is None:
        return None
    try:
        raw = bytes(getattr(dm, "DriverData", b"") or b"")
    except Exception:
        return None
    if not raw:
        return None

    token = ""
    marker = b"EFPrintSize\x00"
    idx = raw.find(marker)
    if idx >= 0:
        start = idx + len(marker)
        end = raw.find(b"\x00", start, min(len(raw), start + 64))
        if end < 0:
            end = min(len(raw), start + 64)
        token = raw[start:end].decode("ascii", errors="ignore").strip()
    else:
        u_marker = "EFPrintSize\x00".encode("utf-16le")
        u_idx = raw.find(u_marker)
        if u_idx >= 0:
            start = u_idx + len(u_marker)
            chunk = raw[start : min(len(raw), start + 128)]
            chars: List[str] = []
            for pos in range(0, len(chunk) - 1, 2):
                pair = chunk[pos : pos + 2]
                if pair == b"\x00\x00":
                    break
                chars.append(pair.decode("utf-16le", errors="ignore"))
            token = "".join(chars).strip()

    if not token:
        return None
    norm = re.sub(r"[\s_\-]+", "", token).lower()
    if norm in _FIERY_PRINT_SIZE_IGNORE:
        return None

    user_pid = getattr(win32con, "DMPAPER_USER", 256)
    if printer_name:
        with _CACHE_LOCK:
            pmap = _PAPER_MAP_CACHE.get(printer_name)
        if pmap is None:
            _paper_dims_for_id(printer_name, port_name, 9)
            with _CACHE_LOCK:
                pmap = _PAPER_MAP_CACHE.get(printer_name) or {}
        best_hit: Optional[Tuple[Tuple[int, int], int, float, float, str]] = None
        for pid, (pw, ph, pname) in (pmap or {}).items():
            if pid <= 0 or (256 <= pid <= 266) or pid == user_pid or pid == 32767:
                continue
            p_norm = re.sub(r"[\s_\-]+", "", str(pname or "")).lower()
            if p_norm and p_norm == norm:
                score = (1 if pid >= 120 else 0, pid)
                if best_hit is None or score < best_hit[0]:
                    best_hit = (score, pid, round(min(pw, ph), 1), round(max(pw, ph), 1), pname or token)
        if best_hit is not None:
            return best_hit[1], best_hit[2], best_hit[3], best_hit[4]

    dims = _FIERY_PRINT_SIZE_MM.get(norm)
    if dims is None:
        m = re.match(r"^(\d+(?:\.\d+)?)x(\d+(?:\.\d+)?)(mm|cm|in)?$", norm)
        if m:
            v1 = float(m.group(1))
            v2 = float(m.group(2))
            unit = m.group(3)
            if unit == "cm":
                v1 *= 10.0
                v2 *= 10.0
            elif unit == "in" or (unit is None and v1 <= 30.0 and v2 <= 30.0):
                v1 *= 25.4
                v2 *= 25.4
            if min(v1, v2) >= 20.0 and max(v1, v2) <= 2000.0:
                dims = (round(min(v1, v2), 1), round(max(v1, v2), 1))
    if dims is None:
        return None

    w_mm, h_mm = dims
    matched_pid = _find_matching_driver_paper_id(printer_name, w_mm, h_mm, tol_mm=2.0) if printer_name else 0
    if matched_pid > 0:
        mw, mh, mname = _paper_dims_for_id(printer_name, port_name, matched_pid)
        return matched_pid, round(min(mw, mh), 1), round(max(mw, mh), 1), mname or token
    return 0, round(min(w_mm, h_mm), 1), round(max(w_mm, h_mm), 1), token


def _find_matching_driver_paper_id(printer_name: str, w_mm: float, h_mm: float, tol_mm: float = 1.5) -> int:
    """Find a native driver paper ID whose dimensions match `(w_mm, h_mm)` in either orientation."""
    if not printer_name or w_mm < 20.0 or h_mm < 20.0:
        return 0
    user_pid = getattr(win32con, "DMPAPER_USER", 256)
    with _CACHE_LOCK:
        pmap = _PAPER_MAP_CACHE.get(printer_name)
    if pmap is None:
        _paper_dims_for_id(printer_name, "", 9)
        with _CACHE_LOCK:
            pmap = _PAPER_MAP_CACHE.get(printer_name) or {}
    if not pmap:
        return 0
    t_short, t_long = min(float(w_mm), float(h_mm)), max(float(w_mm), float(h_mm))
    best_pid = 0
    best_score: Optional[Tuple[float, int, int]] = None
    for pid, (pw, ph, _pname) in pmap.items():
        if pid <= 0 or (256 <= pid <= 266) or pid == user_pid or pid == 32767:
            continue
        p_short, p_long = min(pw, ph), max(pw, ph)
        diff = max(abs(p_short - t_short), abs(p_long - t_long))
        if diff <= tol_mm:
            score = (round(diff, 3), 1 if pid >= 120 else 0, pid)
            if best_score is None or score < best_score:
                best_score = score
                best_pid = pid
    return best_pid


def _apply_cfg_to_devmode(
    dm,
    cfg: Dict[str, Any],
    orientation_fallback: Optional[str] = None,
    changed_keys: Optional[Set[str]] = None,
    printer_name: str = "",
) -> None:
    if dm is None or not cfg:
        return
    fields = int(getattr(dm, "Fields", 0) or 0)

    def _want(key: str) -> bool:
        return changed_keys is None or key in changed_keys

    if _want("copies") and cfg.get("copies") is not None:
        try:
            dm.Copies = max(1, min(999, int(cfg["copies"])))
            fields |= win32con.DM_COPIES
        except Exception:
            pass

    if _want("collate") and cfg.get("collate") is not None:
        try:
            dm.Collate = win32con.DMCOLLATE_TRUE if bool(cfg["collate"]) else win32con.DMCOLLATE_FALSE
            fields |= win32con.DM_COLLATE
        except Exception:
            pass

    if _want("duplex") and cfg.get("duplex") is not None:
        try:
            dmod = str(cfg["duplex"] or "simplex").strip().lower()
            if dmod == "long_edge":
                dm.Duplex = win32con.DMDUP_VERTICAL
            elif dmod == "short_edge":
                dm.Duplex = win32con.DMDUP_HORIZONTAL
            else:
                dm.Duplex = win32con.DMDUP_SIMPLEX
            fields |= win32con.DM_DUPLEX
            if printer_name and _is_fiery_printer(printer_name, dm):
                _apply_fiery_duplex(dm, printer_name, dmod)
        except Exception:
            pass

    if _want("grayscale") and cfg.get("grayscale") is not None:
        try:
            dm.Color = win32con.DMCOLOR_MONOCHROME if bool(cfg["grayscale"]) else win32con.DMCOLOR_COLOR
            fields |= win32con.DM_COLOR
        except Exception:
            pass

    if _want("orientation"):
        orient_raw = str(cfg.get("orientation") or "").strip().lower()
        eff_orient = orient_raw if orient_raw in ("portrait", "landscape") else (orientation_fallback or "")
        if eff_orient == "landscape":
            try:
                dm.Orientation = win32con.DMORIENT_LANDSCAPE
                fields |= win32con.DM_ORIENTATION
            except Exception:
                pass
        elif eff_orient == "portrait":
            try:
                dm.Orientation = win32con.DMORIENT_PORTRAIT
                fields |= win32con.DM_ORIENTATION
            except Exception:
                pass

    want_paper = changed_keys is None or bool({"paper", "paper_id", "paper_size_id", "paper_w_mm", "paper_h_mm"} & changed_keys)
    if want_paper:
        user_pid = getattr(win32con, "DMPAPER_USER", 256)
        paper_id = int(cfg.get("paper_id") or cfg.get("paper_size_id") or 0)
        if paper_id > 0 and paper_id not in (user_pid, 32767):
            try:
                dm.PaperSize = paper_id
                fields = (fields & ~win32con.DM_FORMNAME & ~win32con.DM_PAPERWIDTH & ~win32con.DM_PAPERLENGTH) | win32con.DM_PAPERSIZE
            except Exception:
                pass
        elif cfg.get("paper_w_mm") and cfg.get("paper_h_mm"):
            try:
                w_mm = max(20.0, float(cfg["paper_w_mm"]))
                h_mm = max(20.0, float(cfg["paper_h_mm"]))
                native_pid = _find_matching_driver_paper_id(printer_name, w_mm, h_mm, tol_mm=1.5) if printer_name else 0
                if native_pid > 0:
                    dm.PaperSize = native_pid
                    fields = (fields & ~win32con.DM_FORMNAME & ~win32con.DM_PAPERWIDTH & ~win32con.DM_PAPERLENGTH) | win32con.DM_PAPERSIZE
                else:
                    dm.PaperSize = user_pid
                    dm.PaperWidth = int(round(min(w_mm, h_mm) * 10.0))
                    dm.PaperLength = int(round(max(w_mm, h_mm) * 10.0))
                    fields = (fields & ~win32con.DM_FORMNAME) | win32con.DM_PAPERSIZE | win32con.DM_PAPERWIDTH | win32con.DM_PAPERLENGTH
            except Exception:
                pass

    dm.Fields = fields


def _extract_devmode_settings(
    dm,
    printer_name: str = "",
    port_name: str = "",
    query_dc: bool = False,
) -> Dict[str, Any]:
    if dm is None:
        return {
            "copies": 1,
            "collate": True,
            "grayscale": False,
            "orientation": "auto",
            "duplex": "simplex",
            "paper_size_id": 9,
            "paper_w_mm": DEFAULT_PAPER_MM[0],
            "paper_h_mm": DEFAULT_PAPER_MM[1],
            "form_name": "A4",
        }
    dup_raw = int(getattr(dm, "Duplex", 1) or 1)
    if dup_raw == win32con.DMDUP_VERTICAL:
        duplex_str = "long_edge"
    elif dup_raw == win32con.DMDUP_HORIZONTAL:
        duplex_str = "short_edge"
    else:
        duplex_str = "simplex"
    if printer_name and _is_fiery_printer(printer_name, dm):
        fiery_dup = _read_fiery_duplex(dm, printer_name)
        if fiery_dup in ("simplex", "long_edge", "short_edge"):
            duplex_str = fiery_dup

    raw_collate = getattr(dm, "Collate", None)
    collate_val = True if raw_collate is None else (int(raw_collate) == win32con.DMCOLLATE_TRUE)
    orient_str = "landscape" if int(getattr(dm, "Orientation", 1) or 1) == win32con.DMORIENT_LANDSCAPE else "portrait"

    user_pid = getattr(win32con, "DMPAPER_USER", 256)
    pid = int(getattr(dm, "PaperSize", 0) or 0)
    pw_tenth = int(getattr(dm, "PaperWidth", 0) or 0)
    ph_tenth = int(getattr(dm, "PaperLength", 0) or 0)
    fields = int(getattr(dm, "Fields", 0) or 0)
    form_name = str(getattr(dm, "FormName", "") or "").strip("\x00\u200e ")

    cap_w, cap_h, cap_name = (DEFAULT_PAPER_MM[0], DEFAULT_PAPER_MM[1], "")
    if pid > 0 and pid not in (user_pid, 32767):
        cap_w, cap_h, cap_name = _paper_dims_for_id(printer_name, port_name, pid)

    has_explicit_wl = (
        pw_tenth >= 200
        and ph_tenth >= 200
        and bool(fields & win32con.DM_PAPERWIDTH)
        and bool(fields & win32con.DM_PAPERLENGTH)
    )

    pid_out = pid
    if pid in (user_pid, 32767) and pw_tenth >= 200 and ph_tenth >= 200:
        w_mm = round(min(pw_tenth, ph_tenth) / 10.0, 1)
        h_mm = round(max(pw_tenth, ph_tenth) / 10.0, 1)
        pid_out = 0
        if form_name.upper() == "A4" and (abs(w_mm - 210.0) > 2.0 or abs(h_mm - 297.0) > 2.0):
            form_name = ""
    elif has_explicit_wl and (
        pid <= 0
        or abs(min(pw_tenth / 10.0, ph_tenth / 10.0) - min(cap_w, cap_h)) > 2.5
        or abs(max(pw_tenth / 10.0, ph_tenth / 10.0) - max(cap_w, cap_h)) > 2.5
    ):
        w_mm = round(min(pw_tenth, ph_tenth) / 10.0, 1)
        h_mm = round(max(pw_tenth, ph_tenth) / 10.0, 1)
        pid_out = 0
        if form_name.upper() == "A4" and (abs(w_mm - 210.0) > 2.0 or abs(h_mm - 297.0) > 2.0):
            form_name = ""
    elif pid > 0:
        w_mm, h_mm = min(cap_w, cap_h), max(cap_w, cap_h)
        form_name = cap_name or form_name
    elif pw_tenth >= 200 and ph_tenth >= 200:
        w_mm = round(min(pw_tenth, ph_tenth) / 10.0, 1)
        h_mm = round(max(pw_tenth, ph_tenth) / 10.0, 1)
        pid_out = 0
    else:
        w_mm, h_mm = DEFAULT_PAPER_MM

    if query_dc and printer_name:
        dc_dims = _query_devmode_physical_mm(printer_name, dm)
        if dc_dims is not None:
            dc_w_mm, dc_h_mm = dc_dims
            dc_short, dc_long = min(dc_w_mm, dc_h_mm), max(dc_w_mm, dc_h_mm)
            if abs(dc_w_mm - dc_h_mm) > 2.0:
                orient_from_dc = "landscape" if dc_w_mm > dc_h_mm + 1.0 else "portrait"
                if orient_from_dc != orient_str:
                    orient_str = orient_from_dc
            if abs(dc_short - min(w_mm, h_mm)) > 2.5 or abs(dc_long - max(w_mm, h_mm)) > 2.5:
                matched_pid = _find_matching_driver_paper_id(printer_name, dc_short, dc_long, tol_mm=1.5)
                if matched_pid > 0:
                    mw, mh, mname = _paper_dims_for_id(printer_name, port_name, matched_pid)
                    pid_out = matched_pid
                    w_mm, h_mm = min(mw, mh), max(mw, mh)
                    form_name = mname or form_name
                else:
                    w_mm, h_mm = dc_short, dc_long
                    pid_out = 0
                    if abs(dc_short - 330.0) <= 2.5 and abs(dc_long - 487.0) <= 2.5:
                        form_name = "شيت ديجيتال"
                    elif abs(dc_short - 320.0) <= 2.5 and abs(dc_long - 450.0) <= 2.5:
                        form_name = "SRA3"
                    else:
                        form_name = f"مقاس الطابعة ({dc_short:g} × {dc_long:g} مم)"

    w_base = round(min(w_mm, h_mm), 1)
    h_base = round(max(w_mm, h_mm), 1)
    return {
        "copies": max(1, int(getattr(dm, "Copies", 1) or 1)),
        "collate": collate_val,
        "grayscale": int(getattr(dm, "Color", 2) or 2) == win32con.DMCOLOR_MONOCHROME,
        "orientation": orient_str,
        "duplex": duplex_str,
        "paper_size_id": pid_out,
        "paper_w_mm": w_base,
        "paper_h_mm": h_base,
        "form_name": form_name,
    }


def _merge_with_app_overrides(printer_name: str, driver_settings: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(driver_settings)
    with _CACHE_LOCK:
        ov = dict(_APP_OVERRIDES_CACHE.get(printer_name) or {})
    if not ov:
        return out
    for k in ("copies", "collate", "grayscale", "duplex", "orientation"):
        if k in ov and ov[k] is not None:
            out[k] = ov[k]
    if "paper_size_id" in ov and ov.get("paper_w_mm") and ov.get("paper_h_mm"):
        out["paper_size_id"] = int(ov["paper_size_id"] or 0)
        out["paper_w_mm"] = float(ov["paper_w_mm"])
        out["paper_h_mm"] = float(ov["paper_h_mm"])
        if ov.get("form_name"):
            out["form_name"] = str(ov["form_name"])
    return out


def get_printer_settings(printer_name: str, force_refresh: bool = False) -> Dict[str, Any]:
    """Return effective synchronized settings for `printer_name` from cache, saved prefs, or driver defaults."""
    if not printer_name:
        raise ValueError("يرجى اختيار طابعة أولاً.")
    prefs = _load_print_prefs()
    if not force_refresh:
        with _CACHE_LOCK:
            cached_s = _SETTINGS_CACHE.get(printer_name)
            has_saved = isinstance((prefs.get("printers") or {}).get(printer_name), dict)
            if cached_s is not None and (printer_name in _DEVMODE_CACHE or not has_saved):
                return {"ok": True, "printer": printer_name, "settings": dict(cached_s)}

    plock = _get_printer_lock(printer_name)
    with plock, _com_sta():
        if not force_refresh:
            with _CACHE_LOCK:
                cached_s = _SETTINGS_CACHE.get(printer_name)
                has_saved = isinstance((prefs.get("printers") or {}).get(printer_name), dict)
                if cached_s is not None and (printer_name in _DEVMODE_CACHE or not has_saved):
                    return {"ok": True, "printer": printer_name, "settings": dict(cached_s)}
        h = win32print.OpenPrinter(printer_name)
        try:
            info = win32print.GetPrinter(h, 2)
            port = str(info.get("pPortName") or "")
            base_dm = info.get("pDevMode")
            with _CACHE_LOCK:
                cached = None if force_refresh else _DEVMODE_CACHE.get(printer_name)
                saved_entry = None if force_refresh else (prefs.get("printers") or {}).get(printer_name)
            if cached is not None:
                dm = _clone_devmode_for_printer(h, printer_name, cached)
            elif isinstance(saved_entry, dict):
                dm = _restore_devmode_from_snapshot(
                    h,
                    printer_name,
                    base_dm,
                    saved_entry.get("devmode"),
                    fallback_settings=saved_entry.get("settings"),
                )
                with _CACHE_LOCK:
                    saved_ov = saved_entry.get("app_overrides")
                    if isinstance(saved_ov, dict) and printer_name not in _APP_OVERRIDES_CACHE:
                        _APP_OVERRIDES_CACHE[printer_name] = dict(saved_ov)
            else:
                dm = _clone_devmode_for_printer(h, printer_name, base_dm)
            drv = _extract_devmode_settings(dm, printer_name, port, query_dc=True)
            settings = _merge_with_app_overrides(printer_name, drv)
            with _CACHE_LOCK:
                ov_cur = _APP_OVERRIDES_CACHE.get(printer_name) or {}
                has_orient_ov = "orientation" in ov_cur
                has_collate_ov = "collate" in ov_cur
            if not has_orient_ov:
                settings["orientation"] = "auto"
            if not has_collate_ov:
                settings["collate"] = True
            with _CACHE_LOCK:
                if dm is not None and (force_refresh or printer_name not in _DEVMODE_CACHE):
                    _DEVMODE_CACHE[printer_name] = dm
                _SETTINGS_CACHE[printer_name] = dict(settings)
            return {"ok": True, "printer": printer_name, "settings": settings}
        finally:
            win32print.ClosePrinter(h)


def sync_printer_settings(printer_name: str, cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Push app print UI settings into the cached printer DEVMODE safely and update session prefs."""
    if not printer_name:
        raise ValueError("يرجى اختيار طابعة أولاً.")
    prefs = _load_print_prefs()
    req = dict(cfg or {})
    if req.get("ui_only"):
        with _CACHE_LOCK:
            cur_s = dict(_SETTINGS_CACHE.get(printer_name) or {})
        _persist_printer_state(
            printer_name,
            None,
            cur_s,
            app_overrides=None,
            ui_cfg=req,
            set_as_last=True,
            merge_ui_cfg=True,
        )
        saved = get_saved_print_prefs()
        return {
            "ok": True,
            "printer": printer_name,
            "settings": cur_s,
            "last_printer": saved["last_printer"],
            "last_print_cfg": saved["last_print_cfg"],
        }

    cf_raw = req.get("changed_fields")
    changed_keys: Optional[Set[str]] = None
    if isinstance(cf_raw, (list, tuple, set)) and len(cf_raw) > 0:
        changed_keys = {str(k).strip() for k in cf_raw if k}

    def _track(field_name: str) -> bool:
        return changed_keys is None or field_name in changed_keys

    plock = _get_printer_lock(printer_name)
    with plock, _com_sta():
        h = win32print.OpenPrinter(printer_name)
        try:
            info = win32print.GetPrinter(h, 2)
            port = str(info.get("pPortName") or "")
            base_dm = info.get("pDevMode")
            paper_keys = {"paper", "paper_id", "paper_size_id", "paper_w_mm", "paper_h_mm"}
            if changed_keys is not None:
                paper_changed = bool(paper_keys & changed_keys)
            else:
                paper_changed = bool(paper_keys & set(req.keys()))

            with _CACHE_LOCK:
                cached = _DEVMODE_CACHE.get(printer_name)
                cached_s = dict(_SETTINGS_CACHE.get(printer_name) or {})
                saved_entry = (prefs.get("printers") or {}).get(printer_name)
            if cached is None and isinstance(saved_entry, dict):
                cached = _restore_devmode_from_snapshot(
                    h,
                    printer_name,
                    base_dm,
                    saved_entry.get("devmode"),
                    fallback_settings=saved_entry.get("settings"),
                )
                with _CACHE_LOCK:
                    saved_ov = saved_entry.get("app_overrides")
                    if isinstance(saved_ov, dict) and printer_name not in _APP_OVERRIDES_CACHE:
                        _APP_OVERRIDES_CACHE[printer_name] = dict(saved_ov)

            if paper_changed:
                # Rebuild from clean base_dm on paper transitions so Canon/Ricoh private DriverExtra resets cleanly.
                dm = _clone_devmode_for_printer(h, printer_name, base_dm)
                if dm is not None:
                    eff_req: Dict[str, Any] = {}
                    for k in ("copies", "collate", "grayscale", "duplex", "orientation"):
                        if k in cached_s and cached_s[k] is not None:
                            eff_req[k] = cached_s[k]
                    eff_req.update(req)
                    _apply_cfg_to_devmode(dm, eff_req, changed_keys=None, printer_name=printer_name)
                    if not _is_fiery_printer(printer_name, dm):
                        try:
                            win32print.DocumentProperties(
                                0, h, printer_name, dm, dm, win32con.DM_IN_BUFFER | win32con.DM_OUT_BUFFER
                            )
                        except Exception:
                            pass
            else:
                dm = _clone_devmode_for_printer(h, printer_name, cached or base_dm)
                if dm is not None:
                    _apply_cfg_to_devmode(dm, req, changed_keys=changed_keys, printer_name=printer_name)
                    if not _is_fiery_printer(printer_name, dm):
                        try:
                            win32print.DocumentProperties(
                                0, h, printer_name, dm, dm, win32con.DM_IN_BUFFER | win32con.DM_OUT_BUFFER
                            )
                        except Exception:
                            pass
            drv = _extract_devmode_settings(dm, printer_name, port, query_dc=paper_changed)
            with _CACHE_LOCK:
                ov = dict(_APP_OVERRIDES_CACHE.get(printer_name) or {})

            if _track("copies") and req.get("copies") is not None:
                ov["copies"] = max(1, min(999, int(req["copies"])))
            if _track("collate") and "collate" in req:
                ov["collate"] = bool(req["collate"])
            if _track("grayscale") and "grayscale" in req:
                ov["grayscale"] = bool(req["grayscale"])
            if _track("duplex") and req.get("duplex"):
                ov["duplex"] = str(req["duplex"]).strip().lower()
            if _track("orientation"):
                if req.get("orientation") == "auto":
                    ov["orientation"] = "auto"
                elif req.get("orientation") in ("portrait", "landscape"):
                    ov["orientation"] = req["orientation"]

            track_paper = changed_keys is None or bool({"paper", "paper_id", "paper_size_id", "paper_w_mm", "paper_h_mm"} & changed_keys)
            if track_paper:
                req_pid = int(req.get("paper_id") or req.get("paper_size_id") or 0)
                if req_pid in (0, 256, 32767) and req.get("paper_w_mm") and req.get("paper_h_mm"):
                    ov["paper_size_id"] = 0
                    ov["paper_w_mm"] = float(req["paper_w_mm"])
                    ov["paper_h_mm"] = float(req["paper_h_mm"])
                    ov.pop("form_name", None)
                elif req_pid > 0:
                    drv_pid = int(drv.get("paper_size_id") or 0)
                    if drv_pid != req_pid and req.get("paper_w_mm") and req.get("paper_h_mm"):
                        ov["paper_size_id"] = req_pid
                        ov["paper_w_mm"] = float(req["paper_w_mm"])
                        ov["paper_h_mm"] = float(req["paper_h_mm"])
                    else:
                        ov.pop("paper_size_id", None)
                        ov.pop("paper_w_mm", None)
                        ov.pop("paper_h_mm", None)
                        ov.pop("form_name", None)

            with _CACHE_LOCK:
                if dm is not None:
                    _DEVMODE_CACHE[printer_name] = dm
                _APP_OVERRIDES_CACHE[printer_name] = ov
            settings = _merge_with_app_overrides(printer_name, drv)
            with _CACHE_LOCK:
                _SETTINGS_CACHE[printer_name] = dict(settings)
            _persist_printer_state(
                printer_name,
                dm,
                settings,
                app_overrides=ov,
                ui_cfg=req,
                set_as_last=True,
                merge_ui_cfg=True,
            )
            saved = get_saved_print_prefs()
            return {
                "ok": True,
                "printer": printer_name,
                "settings": settings,
                "last_printer": saved["last_printer"],
                "last_print_cfg": saved["last_print_cfg"],
            }
        finally:
            win32print.ClosePrinter(h)


def open_printer_properties(printer_name: str, app_cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Open Windows printer driver properties on a same-thread COM-STA owner HWND and sync accepted changes."""
    if not printer_name:
        raise ValueError("يرجى اختيار طابعة أولاً.")
    prefs = _load_print_prefs()
    plock = _get_printer_lock(printer_name)
    with plock, _com_sta():
        h = win32print.OpenPrinter(printer_name)
        own_hwnd = 0
        try:
            info = win32print.GetPrinter(h, 2)
            port = str(info.get("pPortName") or "")
            base_dm = info.get("pDevMode")
            with _CACHE_LOCK:
                cached = _DEVMODE_CACHE.get(printer_name)
                ov_keys = set((_APP_OVERRIDES_CACHE.get(printer_name) or {}).keys())
                cached_settings = dict(_SETTINGS_CACHE.get(printer_name) or {})
                saved_entry = (prefs.get("printers") or {}).get(printer_name)

            if cached is not None:
                dm_in = _clone_devmode_for_printer(h, printer_name, cached)
            elif isinstance(saved_entry, dict):
                dm_in = _restore_devmode_from_snapshot(
                    h,
                    printer_name,
                    base_dm,
                    saved_entry.get("devmode"),
                    fallback_settings=saved_entry.get("settings"),
                )
            else:
                dm_in = _clone_devmode_for_printer(h, printer_name, base_dm)
            if dm_in is not None and app_cfg:
                base_ui = _extract_devmode_settings(dm_in, printer_name, port, query_dc=True)
                diff_keys: Set[str] = set()
                for k in ("copies", "collate", "grayscale", "duplex"):
                    if k in app_cfg and app_cfg[k] is not None and app_cfg[k] != base_ui.get(k):
                        diff_keys.add(k)
                req_orient = str(app_cfg.get("orientation") or "").strip().lower()
                if req_orient in ("portrait", "landscape") and req_orient != base_ui.get("orientation"):
                    diff_keys.add("orientation")
                req_pid = int(app_cfg.get("paper_id") or app_cfg.get("paper_size_id") or 0)
                req_w = float(app_cfg.get("paper_w_mm") or 0)
                req_h = float(app_cfg.get("paper_h_mm") or 0)
                base_pid = int(base_ui.get("paper_size_id") or 0)
                base_w = float(base_ui.get("paper_w_mm") or 0)
                base_h = float(base_ui.get("paper_h_mm") or 0)
                dim_differs = (
                    req_w >= 20
                    and req_h >= 20
                    and (
                        abs(min(req_w, req_h) - min(base_w, base_h)) > 2.0
                        or abs(max(req_w, req_h) - max(base_w, base_h)) > 2.0
                    )
                )
                pid_differs = (
                    (req_pid > 0 and base_pid > 0 and req_pid != base_pid)
                    or ((req_pid > 0) != (base_pid > 0) and dim_differs)
                )
                if pid_differs or dim_differs:
                    diff_keys.add("paper")
                dirty_raw = app_cfg.get("dirty_fields") or []
                for dk in dirty_raw:
                    diff_keys.add(str(dk))
                for ok in ov_keys:
                    diff_keys.add("paper" if ok.startswith("paper") else str(ok))
                if "paper" in diff_keys:
                    clean_dm_in = _clone_devmode_for_printer(h, printer_name, base_dm)
                    if clean_dm_in is not None:
                        dm_in = clean_dm_in
                    _apply_cfg_to_devmode(dm_in, app_cfg, changed_keys=None, printer_name=printer_name)
                    if not _is_fiery_printer(printer_name, dm_in):
                        try:
                            win32print.DocumentProperties(
                                0, h, printer_name, dm_in, dm_in, win32con.DM_IN_BUFFER | win32con.DM_OUT_BUFFER
                            )
                        except Exception:
                            pass
                elif diff_keys:
                    _apply_cfg_to_devmode(dm_in, app_cfg, changed_keys=diff_keys, printer_name=printer_name)

            ef_in = _extract_fiery_ef_print_size(dm_in, printer_name, port)
            dc_in_s = _extract_devmode_settings(dm_in, printer_name, port, query_dc=True)
            dm_out = _clone_devmode_for_printer(h, printer_name, dm_in) or dm_in

            cx, cy = 120, 120
            try:
                fg = win32gui.GetForegroundWindow()
                if fg:
                    l, t, r, b = win32gui.GetWindowRect(fg)
                    cx = max(0, l + max(0, (r - l - 460) // 2))
                    cy = max(0, t + max(0, (b - t - 420) // 2))
            except Exception:
                pass
            try:
                own_hwnd = win32gui.CreateWindowEx(
                    win32con.WS_EX_TOPMOST | win32con.WS_EX_TOOLWINDOW,
                    "STATIC",
                    "",
                    win32con.WS_POPUP,
                    cx,
                    cy,
                    0,
                    0,
                    0,
                    0,
                    0,
                    None,
                )
            except Exception:
                own_hwnd = 0

            flags = win32con.DM_IN_BUFFER | win32con.DM_OUT_BUFFER | win32con.DM_IN_PROMPT
            rc = win32print.DocumentProperties(own_hwnd, h, printer_name, dm_out, dm_in, flags)
            accepted = (rc == win32con.IDOK)
            if accepted:
                settings = _extract_devmode_settings(dm_out, printer_name, port, query_dc=True)
                ef_out = _extract_fiery_ef_print_size(dm_out, printer_name, port)
                if ef_out is not None:
                    ef_pid, ef_w, ef_h, ef_name = ef_out
                    ef_changed = (
                        ef_in is None
                        or abs(ef_w - ef_in[1]) > 2.5
                        or abs(ef_h - ef_in[2]) > 2.5
                    )
                    dc_changed = (
                        abs(settings["paper_w_mm"] - dc_in_s["paper_w_mm"]) > 2.5
                        or abs(settings["paper_h_mm"] - dc_in_s["paper_h_mm"]) > 2.5
                    )
                    ef_differs_from_dc = (
                        abs(ef_w - settings["paper_w_mm"]) > 2.5
                        or abs(ef_h - settings["paper_h_mm"]) > 2.5
                    )
                    if ef_differs_from_dc and (ef_changed or not dc_changed):
                        _apply_cfg_to_devmode(
                            dm_out,
                            {"paper_id": ef_pid, "paper_w_mm": ef_w, "paper_h_mm": ef_h},
                            changed_keys={"paper"},
                            printer_name=printer_name,
                        )
                        if not _is_fiery_printer(printer_name, dm_out):
                            try:
                                win32print.DocumentProperties(
                                    0,
                                    h,
                                    printer_name,
                                    dm_out,
                                    dm_out,
                                    win32con.DM_IN_BUFFER | win32con.DM_OUT_BUFFER,
                                )
                            except Exception:
                                pass
                        settings = _extract_devmode_settings(dm_out, printer_name, port, query_dc=True)
                        if abs(ef_w - settings["paper_w_mm"]) > 2.5 or abs(ef_h - settings["paper_h_mm"]) > 2.5:
                            settings["paper_size_id"] = ef_pid
                            settings["paper_w_mm"] = ef_w
                            settings["paper_h_mm"] = ef_h
                            if ef_name:
                                settings["form_name"] = ef_name
                settings["orientation"] = "auto"
                settings["collate"] = True
                with _CACHE_LOCK:
                    _DEVMODE_CACHE[printer_name] = dm_out
                    _APP_OVERRIDES_CACHE.pop(printer_name, None)
                    _SETTINGS_CACHE[printer_name] = dict(settings)
                props_ui_cfg = None
                if isinstance(app_cfg, dict) and app_cfg:
                    props_ui_cfg = dict(app_cfg)
                    props_ui_cfg["from_driver_properties"] = True
                _persist_printer_state(
                    printer_name,
                    dm_out,
                    settings,
                    app_overrides={},
                    ui_cfg=props_ui_cfg,
                    set_as_last=True,
                    merge_ui_cfg=True,
                )
            else:
                if cached_settings:
                    settings = cached_settings
                else:
                    settings = _merge_with_app_overrides(printer_name, _extract_devmode_settings(dm_in, printer_name, port))
            saved_lcfg = get_saved_print_prefs().get("last_print_cfg") if accepted else None
            return {
                "ok": True,
                "accepted": accepted,
                "printer": printer_name,
                "settings": settings,
                "summary": settings,
                "last_print_cfg": saved_lcfg,
            }
        finally:
            if own_hwnd:
                try:
                    win32gui.DestroyWindow(own_hwnd)
                except Exception:
                    pass
            win32print.ClosePrinter(h)


def _resolve_print_page_indices(total_pages: int, cfg: Dict) -> List[int]:
    if total_pages <= 0:
        return []
    range_mode = (cfg.get("page_range_mode") or "all").strip().lower()
    if range_mode == "current":
        cur = max(1, min(total_pages, int(cfg.get("current_page") or 1)))
        base = [cur - 1]
    elif range_mode == "pages":
        expr = str(cfg.get("pages_expr") or "").strip()
        base = parse_range_list(expr, total_pages) if expr else list(range(total_pages))
    else:
        base = list(range(total_pages))

    subset = (cfg.get("subset") or "all").strip().lower()
    if subset == "odd":
        base = [idx for idx in base if ((idx + 1) % 2 == 1)]
    elif subset == "even":
        base = [idx for idx in base if ((idx + 1) % 2 == 0)]

    if cfg.get("reverse_pages"):
        base = list(reversed(base))

    if not base:
        raise ValueError("نطاق الصفحات المحدد لا يحتوي على أي صفحات للطباعة.")
    return base


def _paper_dims_pt(cfg: Dict, content_w_pt: float, content_h_pt: float) -> Tuple[float, float]:
    w_mm = float(cfg.get("paper_w_mm") or DEFAULT_PAPER_MM[0])
    h_mm = float(cfg.get("paper_h_mm") or DEFAULT_PAPER_MM[1])
    raw_w = max(50.0, w_mm * PT_PER_MM)
    raw_h = max(50.0, h_mm * PT_PER_MM)
    short_s, long_s = min(raw_w, raw_h), max(raw_w, raw_h)

    orient = (cfg.get("orientation") or "auto").strip().lower()
    if orient == "portrait":
        return short_s, long_s
    if orient == "landscape":
        return long_s, short_s
    # Auto matches source orientation cleanly
    if content_w_pt > content_h_pt * 1.02:
        return long_s, short_s
    return short_s, long_s


def _compute_multiple_grid(count_req: int, cols_req: int, rows_req: int, sw: float, sh: float, item_w: float, item_h: float) -> Tuple[int, int]:
    if cols_req > 0 and rows_req > 0:
        return cols_req, rows_req
    map_counts = {
        2: [(2, 1), (1, 2)],
        4: [(2, 2)],
        6: [(3, 2), (2, 3)],
        9: [(3, 3)],
        16: [(4, 4)],
    }
    cands = map_counts.get(count_req)
    if not cands:
        c = max(1, math.ceil(math.sqrt(max(1, count_req))))
        r = max(1, math.ceil(max(1, count_req) / c))
        cands = [(c, r), (r, c)]
    best = None
    for (c, r) in cands:
        sc = min((sw / c) / max(1.0, item_w), (sh / r) / max(1.0, item_h))
        if best is None or sc > best[0]:
            best = (sc, c, r)
    return best[1], best[2]


def _extract_selected_subset_pdf(
    src_doc: pymupdf.Document,
    indices: List[int],
    *,
    fast_temp: bool = False,
    src_bytes: Optional[bytes] = None,
) -> bytes:
    if fast_temp and src_bytes is not None and indices == list(range(len(src_doc))):
        return src_bytes
    sub = pymupdf.open()
    for idx in indices:
        sub.insert_pdf(src_doc, from_page=idx, to_page=idx)
    b = sub.tobytes(garbage=0, deflate=False) if fast_temp else sub.tobytes(garbage=2, deflate=True)
    sub.close()
    return b


def prepare_print_pdf(
    pdf_bytes: bytes,
    opts: Optional[Dict] = None,
    *,
    fast_temp: bool = False,
) -> Tuple[bytes, Dict[str, Any]]:
    """Build exact Acrobat-imposed print PDF and rich preview metadata across Size/Poster/Multiple/Booklet."""
    cfg = opts or {}
    handling = (cfg.get("handling_mode") or "size").strip().lower()
    if handling not in ("size", "poster", "multiple", "booklet"):
        handling = "size"
    grayscale = bool(cfg.get("grayscale", False))

    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as src_doc:
        total_pages = len(src_doc)
        if total_pages == 0:
            raise ValueError("المستند فارغ.")
        indices = _resolve_print_page_indices(total_pages, cfg)

        if handling == "booklet":
            sub_bytes = _extract_selected_subset_pdf(src_doc, indices, fast_temp=fast_temp, src_bytes=pdf_bytes)
            paper_w_mm = float(cfg.get("paper_w_mm") or DEFAULT_PAPER_MM[0])
            paper_h_mm = float(cfg.get("paper_h_mm") or DEFAULT_PAPER_MM[1])
            orient_cfg = (cfg.get("orientation") or "auto").strip().lower()
            sheet_orient = "auto" if orient_cfg == "auto" else orient_cfg
            bk_copies = max(1, min(16, int(cfg.get("booklet_copies_per_sheet") or 1)))
            reading_dir = (cfg.get("booklet_binding") or cfg.get("reading_dir") or "rtl").strip().lower()
            bk_subset = (cfg.get("booklet_subset") or "both").strip().lower()

            bk_opts = {
                "size_mode": "custom_sheet",
                "sheet_w_pt": paper_w_mm * PT_PER_MM,
                "sheet_h_pt": paper_h_mm * PT_PER_MM,
                "sheet_orientation": sheet_orient,
                "reading_dir": reading_dir,
                "front_back_mode": "interleave_normal",
                "align_mode": "pull_to_spine",
                "copies_per_sheet": bk_copies,
                "scale_mode": "fit_sheet" if bk_copies == 1 else "actual_or_shrink",
                "add_crop_marks": bool(cfg.get("booklet_crop_marks", bk_copies > 1)),
                "add_fold_marks": bool(cfg.get("booklet_crop_marks", bk_copies > 1)),
                "edge_margin_pt": (0.8 * PT_PER_CM) if (bk_copies > 1 or cfg.get("booklet_crop_marks")) else 0.0,
                "copy_gap_pt": (0.8 * PT_PER_CM) if bk_copies > 1 else 0.0,
                "crop_width_pt": 0.5,
                "crop_length_pt": 8.0 * PT_PER_MM,
                "crop_style": "manual_extended",
            }
            docs_out, bk_meta = create_booklet(sub_bytes, bk_opts)
            imposed_bytes = docs_out[0][1]

            with pymupdf.open(stream=imposed_bytes, filetype="pdf") as bdoc:
                keep_sides = []
                for side_i in range(len(bdoc)):
                    is_front = (side_i % 2 == 0)
                    if bk_subset == "front_only" and not is_front:
                        continue
                    if bk_subset == "back_only" and is_front:
                        continue
                    keep_sides.append(side_i)
                final_doc = pymupdf.open()
                sheets_meta = []
                sw = float(bk_meta["sheet_w_pt"])
                sh = float(bk_meta["sheet_h_pt"])
                slots = bk_meta["slots"]
                for out_i, side_i in enumerate(keep_sides):
                    final_doc.insert_pdf(bdoc, from_page=side_i, to_page=side_i)
                    sh_idx = side_i // 2
                    pair = bk_meta["sheets"][sh_idx]["front" if (side_i % 2 == 0) else "back"]
                    cells = []
                    for sl in slots:
                        mid = (sl[0] + sl[2]) / 2.0
                        p_left = indices[pair[0] - 1] + 1 if pair[0] else None
                        p_right = indices[pair[1] - 1] + 1 if pair[1] else None
                        cells.append({"src_page": p_left, "rect": [round(sl[0], 2), round(sl[1], 2), round(mid, 2), round(sl[3], 2)], "rotate": 0})
                        cells.append({"src_page": p_right, "rect": [round(mid, 2), round(sl[1], 2), round(sl[2], 2), round(sl[3], 2)], "rotate": 0})
                    sheets_meta.append({
                        "sheet": out_i + 1,
                        "w_pt": round(sw, 2),
                        "h_pt": round(sh, 2),
                        "scale_pct": bk_meta["scale_pct"],
                        "cells": cells,
                        "add_crop_marks": bk_meta["add_crop_marks"],
                    })
                out_bytes = (
                    final_doc.tobytes(garbage=0, deflate=False)
                    if fast_temp
                    else final_doc.tobytes(garbage=3, deflate=True)
                )
                final_doc.close()

            return out_bytes, {
                "handling_mode": "booklet",
                "sheet_count": len(sheets_meta),
                "effective_pages_count": len(indices),
                "scale_pct": bk_meta["scale_pct"],
                "paper_w_cm": round(sw / PT_PER_CM, 2),
                "paper_h_cm": round(sh / PT_PER_CM, 2),
                "grayscale": grayscale,
                "sheets": sheets_meta,
            }

        out_doc = pymupdf.open()
        sheets_meta: List[Dict[str, Any]] = []

        if handling == "size":
            size_sub = (cfg.get("size_submode") or "fit").strip().lower()
            custom_sc = max(0.05, min(8.0, float(cfg.get("custom_scale_pct") or 100.0) / 100.0))
            by_pdf_size = bool(cfg.get("choose_paper_by_pdf_size", False))
            margin_pt = 8.5 if (size_sub == "fit" and bool(cfg.get("printable_margin", False))) else 0.0

            # Zero-copy fast path for direct printing when every page is already 1:1 with the target sheet
            if fast_temp and margin_pt == 0.0 and indices == list(range(total_pages)):
                can_passthrough = True
                fast_meta: List[Dict[str, Any]] = []
                for idx_p in range(total_pages):
                    src_pg = src_doc[idx_p]
                    if int(getattr(src_pg, "rotation", 0) or 0) != 0:
                        can_passthrough = False
                        break
                    mb = src_pg.mediabox
                    tr, *_ = _clip_for_placement(src_pg, allow_bleed=False)
                    if (
                        abs(tr.x0 - mb.x0) > 0.5
                        or abs(tr.y0 - mb.y0) > 0.5
                        or abs(tr.x1 - mb.x1) > 0.5
                        or abs(tr.y1 - mb.y1) > 0.5
                    ):
                        can_passthrough = False
                        break
                    pw, ph = max(1.0, float(tr.width)), max(1.0, float(tr.height))
                    sw, sh = (pw, ph) if by_pdf_size else _paper_dims_pt(cfg, pw, ph)
                    fit_sc = min(sw / pw, sh / ph)
                    if size_sub == "actual":
                        sc = 1.0
                    elif size_sub == "shrink":
                        sc = min(1.0, fit_sc)
                    elif size_sub == "custom":
                        sc = custom_sc
                    else:
                        sc = fit_sc
                    if abs(sw - pw) > 1.0 or abs(sh - ph) > 1.0 or abs(sc - 1.0) > 0.005:
                        can_passthrough = False
                        break
                    fast_meta.append({
                        "sheet": idx_p + 1,
                        "w_pt": round(sw, 2),
                        "h_pt": round(sh, 2),
                        "scale_pct": round(sc * 100.0, 1),
                        "cells": [{"src_page": idx_p + 1, "rect": [0.0, 0.0, round(pw, 2), round(ph, 2)], "rotate": 0}],
                    })
                if can_passthrough and fast_meta:
                    out_doc.close()
                    first_s = fast_meta[0]
                    return pdf_bytes, {
                        "handling_mode": "size",
                        "sheet_count": len(fast_meta),
                        "effective_pages_count": len(indices),
                        "scale_pct": first_s["scale_pct"],
                        "paper_w_cm": round(first_s["w_pt"] / PT_PER_CM, 2),
                        "paper_h_cm": round(first_s["h_pt"] / PT_PER_CM, 2),
                        "grayscale": grayscale,
                        "sheets": fast_meta,
                    }

            for out_idx, src_idx in enumerate(indices):
                src_pg = src_doc[src_idx]
                tr, *_ = _clip_for_placement(src_pg, allow_bleed=False)
                pw, ph = max(1.0, float(tr.width)), max(1.0, float(tr.height))
                if by_pdf_size:
                    sw, sh = pw, ph
                else:
                    sw, sh = _paper_dims_pt(cfg, pw, ph)
                avail_w, avail_h = max(10.0, sw - 2 * margin_pt), max(10.0, sh - 2 * margin_pt)
                fit_sc = min(avail_w / pw, avail_h / ph)
                if size_sub == "actual":
                    sc = 1.0
                elif size_sub == "shrink":
                    sc = min(1.0, fit_sc)
                elif size_sub == "custom":
                    sc = custom_sc
                else:
                    sc = fit_sc
                dw, dh = pw * sc, ph * sc
                x0 = (sw - dw) / 2.0
                y0 = (sh - dh) / 2.0
                dest_r = pymupdf.Rect(x0, y0, x0 + dw, y0 + dh)
                out_pg = out_doc.new_page(width=sw, height=sh)
                out_pg.show_pdf_page(dest_r, src_doc, src_idx, clip=tr)
                sheets_meta.append({
                    "sheet": out_idx + 1,
                    "w_pt": round(sw, 2),
                    "h_pt": round(sh, 2),
                    "scale_pct": round(sc * 100.0, 1),
                    "cells": [{
                        "src_page": src_idx + 1,
                        "rect": [round(x0, 2), round(y0, 2), round(x0 + dw, 2), round(y0 + dh, 2)],
                        "rotate": 0,
                    }],
                })

        elif handling == "poster":
            tile_sc = max(0.1, min(10.0, float(cfg.get("tile_scale_pct") or 100.0) / 100.0))
            overlap_pt = max(0.0, float(cfg.get("overlap_pt") or 0.0))
            cut_marks = bool(cfg.get("poster_cut_marks", True))
            sheet_counter = 0

            for src_idx in indices:
                src_pg = src_doc[src_idx]
                tr, *_ = _clip_for_placement(src_pg, allow_bleed=False)
                pw, ph = max(1.0, float(tr.width)), max(1.0, float(tr.height))
                sw, sh = _paper_dims_pt(cfg, pw, ph)
                total_w = pw * tile_sc
                total_h = ph * tile_sc
                step_x = max(20.0, sw - overlap_pt)
                step_y = max(20.0, sh - overlap_pt)
                cols = max(1, math.ceil(max(0.0, total_w - overlap_pt) / step_x)) if total_w > sw + 0.5 else 1
                rows = max(1, math.ceil(max(0.0, total_h - overlap_pt) / step_y)) if total_h > sh + 0.5 else 1

                for rr in range(rows):
                    for cc in range(cols):
                        sheet_counter += 1
                        tx0 = cc * step_x
                        ty0 = rr * step_y
                        tw_piece = min(sw, max(1.0, total_w - tx0))
                        th_piece = min(sh, max(1.0, total_h - ty0))
                        clip_r = pymupdf.Rect(
                            tr.x0 + tx0 / tile_sc,
                            tr.y0 + ty0 / tile_sc,
                            tr.x0 + (tx0 + tw_piece) / tile_sc,
                            tr.y0 + (ty0 + th_piece) / tile_sc,
                        )
                        out_pg = out_doc.new_page(width=sw, height=sh)
                        dx0 = (sw - tw_piece) / 2.0 if cols == 1 else 0.0
                        dy0 = (sh - th_piece) / 2.0 if rows == 1 else 0.0
                        dest_r = pymupdf.Rect(dx0, dy0, dx0 + tw_piece, dy0 + th_piece)
                        out_pg.show_pdf_page(dest_r, src_doc, src_idx, clip=clip_r)
                        if cut_marks and (cols > 1 or rows > 1):
                            draw_page_frames(out_pg, [(dx0, dy0, dx0 + tw_piece, dy0 + th_piece)], line_width_pt=0.1, color=(0.55, 0.55, 0.55))
                        sheets_meta.append({
                            "sheet": sheet_counter,
                            "w_pt": round(sw, 2),
                            "h_pt": round(sh, 2),
                            "scale_pct": round(tile_sc * 100.0, 1),
                            "poster_tile": [cc + 1, rr + 1, cols, rows],
                            "src_crop_norm": [
                                round((tx0 / max(1.0, total_w)), 4),
                                round((ty0 / max(1.0, total_h)), 4),
                                round(((tx0 + tw_piece) / max(1.0, total_w)), 4),
                                round(((ty0 + th_piece) / max(1.0, total_h)), 4),
                            ],
                            "cells": [{
                                "src_page": src_idx + 1,
                                "rect": [round(dx0, 2), round(dy0, 2), round(dx0 + tw_piece, 2), round(dy0 + th_piece, 2)],
                                "rotate": 0,
                            }],
                        })

        elif handling == "multiple":
            n_up_req = int(cfg.get("pages_per_sheet") or 4)
            cols_req = int(cfg.get("multiple_cols") or 0)
            rows_req = int(cfg.get("multiple_rows") or 0)
            order = (cfg.get("page_order") or "rtl_rows").strip().lower()
            add_frames = bool(cfg.get("add_frames", False))
            first_tr, *_ = _clip_for_placement(src_doc[indices[0]], allow_bleed=False)
            sw, sh = _paper_dims_pt(cfg, float(first_tr.width), float(first_tr.height))
            cols, rows = _compute_multiple_grid(n_up_req, cols_req, rows_req, sw, sh, float(first_tr.width), float(first_tr.height))
            per_sheet = cols * rows
            margin_pt = 10.0
            gap_pt = 6.0
            slot_w = max(8.0, (sw - 2 * margin_pt - max(0, cols - 1) * gap_pt) / cols)
            slot_h = max(8.0, (sh - 2 * margin_pt - max(0, rows - 1) * gap_pt) / rows)

            # Build ordered slot indices (c, r)
            slot_coords: List[Tuple[int, int]] = []
            if order == "ltr_rows":
                for r in range(rows):
                    for c in range(cols):
                        slot_coords.append((c, r))
            elif order == "top_to_bottom":
                for c in range(cols):
                    for r in range(rows):
                        slot_coords.append((c, r))
            elif order == "rtl_top_to_bottom":
                for c in range(cols - 1, -1, -1):
                    for r in range(rows):
                        slot_coords.append((c, r))
            else:  # rtl_rows
                for r in range(rows):
                    for c in range(cols - 1, -1, -1):
                        slot_coords.append((c, r))

            chunks = [indices[i : i + per_sheet] for i in range(0, len(indices), per_sheet)]
            for ch_idx, chunk in enumerate(chunks):
                out_pg = out_doc.new_page(width=sw, height=sh)
                cells_meta = []
                frame_rects = []
                eff_scale = 1.0
                for k_pos, src_idx in enumerate(chunk):
                    cc, rr = slot_coords[k_pos]
                    sx0 = margin_pt + cc * (slot_w + gap_pt)
                    sy0 = margin_pt + rr * (slot_h + gap_pt)
                    src_pg = src_doc[src_idx]
                    tr, *_ = _clip_for_placement(src_pg, allow_bleed=False)
                    pw, ph = max(1.0, float(tr.width)), max(1.0, float(tr.height))
                    rot = 0
                    sc = min(slot_w / pw, slot_h / ph)
                    if cfg.get("auto_rotate", True):
                        sc_r = min(slot_w / ph, slot_h / pw)
                        if sc_r > sc * 1.08:
                            rot = 90
                            sc = sc_r
                    eff_scale = sc
                    dw = (ph if rot == 90 else pw) * sc
                    dh = (pw if rot == 90 else ph) * sc
                    dx = sx0 + (slot_w - dw) / 2.0
                    dy = sy0 + (slot_h - dh) / 2.0
                    dest_r = pymupdf.Rect(dx, dy, dx + dw, dy + dh)
                    out_pg.show_pdf_page(dest_r, src_doc, src_idx, clip=tr, rotate=rot)
                    rect_list = [round(dx, 2), round(dy, 2), round(dx + dw, 2), round(dy + dh, 2)]
                    cells_meta.append({"src_page": src_idx + 1, "rect": rect_list, "rotate": rot})
                    frame_rects.append(tuple(rect_list))
                if add_frames and frame_rects:
                    draw_page_frames(out_pg, frame_rects, line_width_pt=0.1)
                sheets_meta.append({
                    "sheet": ch_idx + 1,
                    "w_pt": round(sw, 2),
                    "h_pt": round(sh, 2),
                    "scale_pct": round(eff_scale * 100.0, 1),
                    "cells": cells_meta,
                })

        out_bytes = (
            out_doc.tobytes(garbage=0, deflate=False)
            if fast_temp
            else out_doc.tobytes(garbage=3, deflate=True)
        )
        out_doc.close()

    first_s = sheets_meta[0] if sheets_meta else {"w_pt": 595.0, "h_pt": 842.0, "scale_pct": 100.0}
    return out_bytes, {
        "handling_mode": handling,
        "sheet_count": len(sheets_meta),
        "effective_pages_count": len(indices),
        "scale_pct": first_s["scale_pct"],
        "paper_w_cm": round(first_s["w_pt"] / PT_PER_CM, 2),
        "paper_h_cm": round(first_s["h_pt"] / PT_PER_CM, 2),
        "grayscale": grayscale,
        "sheets": sheets_meta,
    }


def compute_print_preview_from_dims(
    page_dims: List[Tuple[float, float]],
    opts: Optional[Dict] = None,
) -> Dict[str, Any]:
    """Pure-math Acrobat print preview layout from cached page trim dimensions (zero PDF rebuild)."""
    cfg = opts or {}
    handling = (cfg.get("handling_mode") or "size").strip().lower()
    if handling not in ("size", "poster", "multiple", "booklet"):
        handling = "size"
    grayscale = bool(cfg.get("grayscale", False))

    total_pages = len(page_dims)
    if total_pages == 0:
        raise ValueError("المستند فارغ.")
    indices = _resolve_print_page_indices(total_pages, cfg)

    if handling == "booklet":
        paper_w_mm = float(cfg.get("paper_w_mm") or DEFAULT_PAPER_MM[0])
        paper_h_mm = float(cfg.get("paper_h_mm") or DEFAULT_PAPER_MM[1])
        orient_cfg = (cfg.get("orientation") or "auto").strip().lower()
        sheet_orient = "auto" if orient_cfg == "auto" else orient_cfg
        bk_copies = max(1, min(16, int(cfg.get("booklet_copies_per_sheet") or 1)))
        reading_dir = (cfg.get("booklet_binding") or cfg.get("reading_dir") or "rtl").strip().lower()
        if reading_dir not in ("rtl", "ltr"):
            reading_dir = "rtl"
        bk_subset = (cfg.get("booklet_subset") or "both").strip().lower()
        add_crops = bool(cfg.get("booklet_crop_marks", bk_copies > 1))
        edge_margin_pt = (0.8 * PT_PER_CM) if (bk_copies > 1 or add_crops) else 0.0
        copy_gap_pt = (0.8 * PT_PER_CM) if bk_copies > 1 else 0.0
        scale_mode = "fit_sheet" if bk_copies == 1 else "actual_or_shrink"

        max_w = max(max(1.0, float(page_dims[idx][0])) for idx in indices)
        max_h = max(max(1.0, float(page_dims[idx][1])) for idx in indices)
        base_spread_w = max(1.0, 2.0 * max_w)
        base_spread_h = max(1.0, max_h)
        grids = _candidate_booklet_grids(bk_copies, "auto")

        base_w = paper_w_mm * PT_PER_MM
        base_h = paper_h_mm * PT_PER_MM
        short_s, long_s = min(base_w, base_h), max(base_w, base_h)
        if sheet_orient == "portrait":
            orients = [(short_s, long_s)]
        elif sheet_orient == "landscape":
            orients = [(long_s, short_s)]
        else:
            orients = [(short_s, long_s), (long_s, short_s)]

        best_score = None
        best_cfg = None
        for (cw, ch) in orients:
            for (c, r) in grids:
                avail_w = cw - 2.0 * edge_margin_pt - max(0, c - 1) * copy_gap_pt
                avail_h = ch - 2.0 * edge_margin_pt - max(0, r - 1) * copy_gap_pt
                if avail_w < 12.0 or avail_h < 12.0:
                    continue
                slot_max_w = avail_w / c
                slot_max_h = avail_h / r
                raw_sc = min(slot_max_w / base_spread_w, slot_max_h / base_spread_h)
                eff_sc = min(1.0, raw_sc) if scale_mode == "actual_or_shrink" else raw_sc
                score = (round(eff_sc, 6), round(min(raw_sc, 2.5), 6), 1 if cw < ch else 0)
                if best_score is None or score > best_score:
                    best_score = score
                    best_cfg = (cw, ch, c, r, eff_sc)
        if best_cfg is None:
            raise ValueError("مقاس الشيت لا يتسع للكتيّب مع الهوامش والفراغات المحددة.")
        raw_sw, raw_sh, grid_cols, grid_rows, scale = best_cfg
        sw = float(round(raw_sw, 2))
        sh = float(round(raw_sh, 2))
        scale_pct = round(scale * 100.0, 1)

        spread_w_pt = base_spread_w * scale
        spread_h_pt = base_spread_h * scale
        block_w = grid_cols * spread_w_pt + max(0, grid_cols - 1) * copy_gap_pt
        block_h = grid_rows * spread_h_pt + max(0, grid_rows - 1) * copy_gap_pt
        origin_x = (raw_sw - block_w) / 2.0
        origin_y = (raw_sh - block_h) / 2.0
        slots: List[List[float]] = []
        for idx_cp in range(bk_copies):
            row_i = idx_cp // grid_cols
            col_i = idx_cp % grid_cols
            sx0 = origin_x + col_i * (spread_w_pt + copy_gap_pt)
            sy0 = origin_y + row_i * (spread_h_pt + copy_gap_pt)
            slots.append([round(sx0, 2), round(sy0, 2), round(sx0 + spread_w_pt, 2), round(sy0 + spread_h_pt, 2)])

        n_orig = len(indices)
        padded_n = ((n_orig + 3) // 4) * 4
        sheet_count = max(1, padded_n // 4)
        bk_sheets = []
        for k in range(sheet_count):
            a = 2 * k + 1
            b = padded_n - 2 * k
            c = padded_n - 2 * k - 1
            d = 2 * k + 2
            if reading_dir == "rtl":
                front_pair = [a if a <= n_orig else None, b if b <= n_orig else None]
                back_pair = [c if c <= n_orig else None, d if d <= n_orig else None]
            else:
                front_pair = [b if b <= n_orig else None, a if a <= n_orig else None]
                back_pair = [d if d <= n_orig else None, c if c <= n_orig else None]
            bk_sheets.append({"front": front_pair, "back": back_pair})

        total_sides = sheet_count * 2
        keep_sides = []
        for side_i in range(total_sides):
            is_front = (side_i % 2 == 0)
            if bk_subset == "front_only" and not is_front:
                continue
            if bk_subset == "back_only" and is_front:
                continue
            keep_sides.append(side_i)

        sheets_meta: List[Dict[str, Any]] = []
        for out_i, side_i in enumerate(keep_sides):
            sh_idx = side_i // 2
            pair = bk_sheets[sh_idx]["front" if (side_i % 2 == 0) else "back"]
            cells = []
            for sl in slots:
                mid = (sl[0] + sl[2]) / 2.0
                p_left = indices[pair[0] - 1] + 1 if pair[0] else None
                p_right = indices[pair[1] - 1] + 1 if pair[1] else None
                cells.append({"src_page": p_left, "rect": [round(sl[0], 2), round(sl[1], 2), round(mid, 2), round(sl[3], 2)], "rotate": 0})
                cells.append({"src_page": p_right, "rect": [round(mid, 2), round(sl[1], 2), round(sl[2], 2), round(sl[3], 2)], "rotate": 0})
            sheets_meta.append({
                "sheet": out_i + 1,
                "w_pt": round(sw, 2),
                "h_pt": round(sh, 2),
                "scale_pct": scale_pct,
                "cells": cells,
                "add_crop_marks": add_crops,
            })

        return {
            "handling_mode": "booklet",
            "sheet_count": len(sheets_meta),
            "effective_pages_count": len(indices),
            "scale_pct": scale_pct,
            "paper_w_cm": round(sw / PT_PER_CM, 2),
            "paper_h_cm": round(sh / PT_PER_CM, 2),
            "grayscale": grayscale,
            "sheets": sheets_meta,
        }

    sheets_meta = []
    if handling == "size":
        size_sub = (cfg.get("size_submode") or "fit").strip().lower()
        custom_sc = max(0.05, min(8.0, float(cfg.get("custom_scale_pct") or 100.0) / 100.0))
        by_pdf_size = bool(cfg.get("choose_paper_by_pdf_size", False))
        margin_pt = 8.5 if (size_sub == "fit" and bool(cfg.get("printable_margin", False))) else 0.0

        for out_idx, src_idx in enumerate(indices):
            pw, ph = max(1.0, float(page_dims[src_idx][0])), max(1.0, float(page_dims[src_idx][1]))
            if by_pdf_size:
                sw, sh = pw, ph
            else:
                sw, sh = _paper_dims_pt(cfg, pw, ph)
            avail_w, avail_h = max(10.0, sw - 2 * margin_pt), max(10.0, sh - 2 * margin_pt)
            fit_sc = min(avail_w / pw, avail_h / ph)
            if size_sub == "actual":
                sc = 1.0
            elif size_sub == "shrink":
                sc = min(1.0, fit_sc)
            elif size_sub == "custom":
                sc = custom_sc
            else:
                sc = fit_sc
            dw, dh = pw * sc, ph * sc
            x0 = (sw - dw) / 2.0
            y0 = (sh - dh) / 2.0
            sheets_meta.append({
                "sheet": out_idx + 1,
                "w_pt": round(sw, 2),
                "h_pt": round(sh, 2),
                "scale_pct": round(sc * 100.0, 1),
                "cells": [{
                    "src_page": src_idx + 1,
                    "rect": [round(x0, 2), round(y0, 2), round(x0 + dw, 2), round(y0 + dh, 2)],
                    "rotate": 0,
                }],
            })

    elif handling == "poster":
        tile_sc = max(0.1, min(10.0, float(cfg.get("tile_scale_pct") or 100.0) / 100.0))
        overlap_pt = max(0.0, float(cfg.get("overlap_pt") or 0.0))
        sheet_counter = 0

        for src_idx in indices:
            pw, ph = max(1.0, float(page_dims[src_idx][0])), max(1.0, float(page_dims[src_idx][1]))
            sw, sh = _paper_dims_pt(cfg, pw, ph)
            total_w = pw * tile_sc
            total_h = ph * tile_sc
            step_x = max(20.0, sw - overlap_pt)
            step_y = max(20.0, sh - overlap_pt)
            cols = max(1, math.ceil(max(0.0, total_w - overlap_pt) / step_x)) if total_w > sw + 0.5 else 1
            rows = max(1, math.ceil(max(0.0, total_h - overlap_pt) / step_y)) if total_h > sh + 0.5 else 1

            for rr in range(rows):
                for cc in range(cols):
                    sheet_counter += 1
                    tx0 = cc * step_x
                    ty0 = rr * step_y
                    tw_piece = min(sw, max(1.0, total_w - tx0))
                    th_piece = min(sh, max(1.0, total_h - ty0))
                    dx0 = (sw - tw_piece) / 2.0 if cols == 1 else 0.0
                    dy0 = (sh - th_piece) / 2.0 if rows == 1 else 0.0
                    sheets_meta.append({
                        "sheet": sheet_counter,
                        "w_pt": round(sw, 2),
                        "h_pt": round(sh, 2),
                        "scale_pct": round(tile_sc * 100.0, 1),
                        "poster_tile": [cc + 1, rr + 1, cols, rows],
                        "src_crop_norm": [
                            round((tx0 / max(1.0, total_w)), 4),
                            round((ty0 / max(1.0, total_h)), 4),
                            round(((tx0 + tw_piece) / max(1.0, total_w)), 4),
                            round(((ty0 + th_piece) / max(1.0, total_h)), 4),
                        ],
                        "cells": [{
                            "src_page": src_idx + 1,
                            "rect": [round(dx0, 2), round(dy0, 2), round(dx0 + tw_piece, 2), round(dy0 + th_piece, 2)],
                            "rotate": 0,
                        }],
                    })

    elif handling == "multiple":
        n_up_req = int(cfg.get("pages_per_sheet") or 4)
        cols_req = int(cfg.get("multiple_cols") or 0)
        rows_req = int(cfg.get("multiple_rows") or 0)
        order = (cfg.get("page_order") or "rtl_rows").strip().lower()
        first_w = max(1.0, float(page_dims[indices[0]][0]))
        first_h = max(1.0, float(page_dims[indices[0]][1]))
        sw, sh = _paper_dims_pt(cfg, first_w, first_h)
        cols, rows = _compute_multiple_grid(n_up_req, cols_req, rows_req, sw, sh, first_w, first_h)
        per_sheet = cols * rows
        margin_pt = 10.0
        gap_pt = 6.0
        slot_w = max(8.0, (sw - 2 * margin_pt - max(0, cols - 1) * gap_pt) / cols)
        slot_h = max(8.0, (sh - 2 * margin_pt - max(0, rows - 1) * gap_pt) / rows)

        slot_coords: List[Tuple[int, int]] = []
        if order == "ltr_rows":
            for r in range(rows):
                for c in range(cols):
                    slot_coords.append((c, r))
        elif order == "top_to_bottom":
            for c in range(cols):
                for r in range(rows):
                    slot_coords.append((c, r))
        elif order == "rtl_top_to_bottom":
            for c in range(cols - 1, -1, -1):
                for r in range(rows):
                    slot_coords.append((c, r))
        else:
            for r in range(rows):
                for c in range(cols - 1, -1, -1):
                    slot_coords.append((c, r))

        chunks = [indices[i : i + per_sheet] for i in range(0, len(indices), per_sheet)]
        for ch_idx, chunk in enumerate(chunks):
            cells_meta = []
            eff_scale = 1.0
            for k_pos, src_idx in enumerate(chunk):
                cc, rr = slot_coords[k_pos]
                sx0 = margin_pt + cc * (slot_w + gap_pt)
                sy0 = margin_pt + rr * (slot_h + gap_pt)
                pw, ph = max(1.0, float(page_dims[src_idx][0])), max(1.0, float(page_dims[src_idx][1]))
                rot = 0
                sc = min(slot_w / pw, slot_h / ph)
                if cfg.get("auto_rotate", True):
                    sc_r = min(slot_w / ph, slot_h / pw)
                    if sc_r > sc * 1.08:
                        rot = 90
                        sc = sc_r
                eff_scale = sc
                dw = (ph if rot == 90 else pw) * sc
                dh = (pw if rot == 90 else ph) * sc
                dx = sx0 + (slot_w - dw) / 2.0
                dy = sy0 + (slot_h - dh) / 2.0
                cells_meta.append({
                    "src_page": src_idx + 1,
                    "rect": [round(dx, 2), round(dy, 2), round(dx + dw, 2), round(dy + dh, 2)],
                    "rotate": rot,
                })
            sheets_meta.append({
                "sheet": ch_idx + 1,
                "w_pt": round(sw, 2),
                "h_pt": round(sh, 2),
                "scale_pct": round(eff_scale * 100.0, 1),
                "cells": cells_meta,
            })

    first_s = sheets_meta[0] if sheets_meta else {"w_pt": 595.0, "h_pt": 842.0, "scale_pct": 100.0}
    return {
        "handling_mode": handling,
        "sheet_count": len(sheets_meta),
        "effective_pages_count": len(indices),
        "scale_pct": first_s["scale_pct"],
        "paper_w_cm": round(first_s["w_pt"] / PT_PER_CM, 2),
        "paper_h_cm": round(first_s["h_pt"] / PT_PER_CM, 2),
        "grayscale": grayscale,
        "sheets": sheets_meta,
    }


def compute_print_preview(pdf_bytes: bytes, opts: Optional[Dict] = None) -> Dict[str, Any]:
    """Return fast Adobe Acrobat-style print preview layout metadata."""
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as src_doc:
        dims: List[Tuple[float, float]] = []
        for pg in src_doc:
            tr, *_ = _clip_for_placement(pg, allow_bleed=False, normalize_rotation=False)
            dims.append((max(1.0, float(tr.width)), max(1.0, float(tr.height))))
    return compute_print_preview_from_dims(dims, opts)


def _compute_gdi_draw_rect(
    pg_w_pt: float,
    pg_h_pt: float,
    phys_w_px: int,
    phys_h_px: int,
    horz_res: int,
    vert_res: int,
    off_x: int,
    off_y: int,
    dpi_x: int,
    dpi_y: int,
    handling_mode: str = "size",
    size_submode: str = "fit",
) -> Tuple[Tuple[int, int, int, int], bool]:
    """Compute 1:1 physical-DPI GDI destination rect & orientation rotation for Windows spooler output."""
    dx = max(1, int(dpi_x))
    dy = max(1, int(dpi_y))
    pw_px = max(1, int(phys_w_px))
    ph_px = max(1, int(phys_h_px))
    hr_px = max(1, int(horz_res))
    vr_px = max(1, int(vert_res))

    w_pt = max(1.0, float(pg_w_pt))
    h_pt = max(1.0, float(pg_h_pt))
    pg_w_px_0 = (w_pt / 72.0) * dx
    pg_h_px_0 = (h_pt / 72.0) * dy
    fit_0 = min(pw_px / pg_w_px_0, ph_px / pg_h_px_0)
    fit_90 = min(pw_px / ((h_pt / 72.0) * dx), ph_px / ((w_pt / 72.0) * dy))
    if fit_90 > fit_0 * 1.05:
        rotate_90 = True
        eff_w = (h_pt / 72.0) * dx
        eff_h = (w_pt / 72.0) * dy
    else:
        rotate_90 = False
        eff_w = pg_w_px_0
        eff_h = pg_h_px_0

    hmode = (handling_mode or "size").strip().lower()
    smode = (size_submode or "fit").strip().lower()
    if hmode == "size" and smode == "fit" and (eff_w > hr_px + 2 or eff_h > vr_px + 2):
        sc = min(hr_px / max(1.0, eff_w), vr_px / max(1.0, eff_h))
        dw = max(1, int(round(eff_w * sc)))
        dh = max(1, int(round(eff_h * sc)))
        ox = (hr_px - dw) // 2
        oy = (vr_px - dh) // 2
    else:
        dw = max(1, int(round(eff_w)))
        dh = max(1, int(round(eff_h)))
        ox = (pw_px - dw) // 2 - int(off_x)
        oy = (ph_px - dh) // 2 - int(off_y)
    return (ox, oy, ox + dw, oy + dh), rotate_90


def _build_print_page_sequence(
    num_pages: int,
    copies: int = 1,
    collate: bool = True,
    is_duplex: bool = False,
) -> List[Optional[int]]:
    """Build ordered 0-based page indices for software-controlled multi-copy GDI spooling.

    `None` represents an intentional blank back page inserted between odd-page duplex
    copies so each new copy begins on the front of a fresh physical sheet.
    """
    n_pages = max(0, int(num_pages or 0))
    n_copies = max(1, min(999, int(copies or 1)))
    if n_pages <= 0:
        return []
    if n_copies == 1:
        return list(range(n_pages))

    seq: List[Optional[int]] = []
    if collate:
        pad_odd = bool(is_duplex and (n_pages % 2 == 1))
        for c in range(n_copies):
            seq.extend(range(n_pages))
            if pad_odd and c < n_copies - 1:
                seq.append(None)
    else:
        if is_duplex:
            for p0 in range(0, n_pages, 2):
                p1 = p0 + 1 if (p0 + 1) < n_pages else None
                if p1 is not None:
                    for _ in range(n_copies):
                        seq.append(p0)
                        seq.append(p1)
                else:
                    for c in range(n_copies):
                        seq.append(p0)
                        if c < n_copies - 1:
                            seq.append(None)
        else:
            for pno in range(n_pages):
                seq.extend([pno] * n_copies)
    return seq


_GDI32 = ctypes.WinDLL("gdi32") if os.name == "nt" else None
if _GDI32 is not None:
    _GDI32.GetObjectType.argtypes = [_wt.HGDIOBJ]
    _GDI32.GetObjectType.restype = _wt.DWORD
    _GDI32.ExtEscape.argtypes = [_wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
    _GDI32.ExtEscape.restype = ctypes.c_int
    _GDI32.StretchDIBits.argtypes = [
        _wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        ctypes.c_void_p, ctypes.c_void_p, _wt.UINT, _wt.DWORD,
    ]
    _GDI32.StretchDIBits.restype = ctypes.c_int


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", _wt.DWORD),
        ("biWidth", _wt.LONG),
        ("biHeight", _wt.LONG),
        ("biPlanes", _wt.WORD),
        ("biBitCount", _wt.WORD),
        ("biCompression", _wt.DWORD),
        ("biSizeImage", _wt.DWORD),
        ("biXPelsPerMeter", _wt.LONG),
        ("biYPelsPerMeter", _wt.LONG),
        ("biClrUsed", _wt.DWORD),
        ("biClrImportant", _wt.DWORD),
    ]


_GRAY8_PALETTE = b"".join(struct.pack("<BBBB", i, i, i, 0) for i in range(256))
_OBJ_DC = 3
_QUERYESCSUPPORT = 8
_CHECKJPEGFORMAT = 4119
_BI_RGB = 0
_BI_JPEG = 4
_DIB_RGB_COLORS = 0
_SRCCOPY = 0x00CC0020


def _is_real_gdi_dc(hdc_handle: Any) -> bool:
    if _GDI32 is None or not hdc_handle:
        return False
    try:
        return int(_GDI32.GetObjectType(int(hdc_handle))) == _OBJ_DC
    except Exception:
        return False


def _dc_supports_jpeg(hdc_handle: int) -> bool:
    """True when the Win32 printer DC natively accepts 3-component RGB BI_JPEG passthrough (e.g. Canon Fiery PSCRIPT5)."""
    if _GDI32 is None or not hdc_handle:
        return False
    try:
        esc_id = ctypes.c_int(_CHECKJPEGFORMAT)
        if _GDI32.ExtEscape(hdc_handle, _QUERYESCSUPPORT, 4, ctypes.byref(esc_id), 0, None) <= 0:
            return False
        probe_img = Image.new("RGB", (16, 16), (255, 255, 255))
        buf = io.BytesIO()
        probe_img.save(buf, format="JPEG", quality=88)
        jbytes = buf.getvalue()
        chk = ctypes.c_int(0)
        rc = _GDI32.ExtEscape(hdc_handle, _CHECKJPEGFORMAT, len(jbytes), jbytes, 4, ctypes.byref(chk))
        return rc > 0 and chk.value == 1
    except Exception:
        return False


def _pad_gray8_rows(raw: bytes, width: int, height: int) -> bytes:
    stride = (width + 3) & ~3
    if stride == width:
        return raw
    pad = b"\xff" * (stride - width)
    return b"".join(raw[r * width : (r + 1) * width] + pad for r in range(height))


def _draw_page_payload_to_dc(hdc: Any, payload: Tuple[Any, ...], draw_rect: Tuple[int, int, int, int]) -> None:
    """Draw a pre-rendered page payload ('jpeg' | 'gray8' | 'dib') onto the Win32 Printer DC."""
    kind = payload[0]
    h_out = hdc.GetHandleOutput()
    if kind == "dib":
        payload[1].draw(h_out, draw_rect)
        return
    ox, oy, x1, y1 = draw_rect
    dw = max(1, int(x1) - int(ox))
    dh = max(1, int(y1) - int(oy))
    if kind == "jpeg":
        _, w, h, jbytes = payload
        bmi = _BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.biWidth = w
        bmi.biHeight = h  # BI_JPEG requires positive biHeight (always top-down per MSDN)
        bmi.biPlanes = 1
        bmi.biBitCount = 0
        bmi.biCompression = _BI_JPEG
        bmi.biSizeImage = len(jbytes)
        rc = _GDI32.StretchDIBits(
            int(h_out), int(ox), int(oy), dw, dh, 0, 0, w, h,
            jbytes, ctypes.byref(bmi), _DIB_RGB_COLORS, _SRCCOPY,
        )
        if rc > 0:
            return
        # Safe fallback if a quirky driver ever rejects a specific JPEG frame
        fb_img = Image.open(io.BytesIO(jbytes)).convert("RGB")
        ImageWin.Dib(fb_img).draw(h_out, draw_rect)
        return
    if kind == "gray8":
        _, w, h, padded_raw = payload
        bmi_bytes = struct.pack(
            "<IiiHHIIiiII", 40, w, -h, 1, 8, _BI_RGB, len(padded_raw), 0, 0, 256, 256
        ) + _GRAY8_PALETTE
        rc = _GDI32.StretchDIBits(
            int(h_out), int(ox), int(oy), dw, dh, 0, 0, w, h,
            padded_raw, bmi_bytes, _DIB_RGB_COLORS, _SRCCOPY,
        )
        if rc > 0:
            return
        stride = (w + 3) & ~3
        fb_img = Image.frombytes("L", (w, h), padded_raw, "raw", "L", stride, 1).convert("RGB")
        ImageWin.Dib(fb_img).draw(h_out, draw_rect)


def _infer_auto_sheet_orientation(pdf_bytes: bytes, cfg: Dict[str, Any]) -> str:
    """Resolve effective sheet orientation ('portrait' or 'landscape') when UI orientation is 'auto'."""
    try:
        with pymupdf.open(stream=pdf_bytes, filetype="pdf") as src_doc:
            if len(src_doc) <= 0:
                return "portrait"
            indices = _resolve_print_page_indices(len(src_doc), cfg)
            first_idx = indices[0] if indices else 0
            tr, *_ = _clip_for_placement(src_doc[first_idx], allow_bleed=False, normalize_rotation=False)
            pw = max(1.0, float(tr.width))
            ph = max(1.0, float(tr.height))
            handling = (cfg.get("handling_mode") or "size").strip().lower()
            if handling == "booklet" and int(cfg.get("booklet_copies_per_sheet") or 1) == 1:
                return "landscape" if (2.0 * pw) >= ph else "portrait"
            sw, sh = _paper_dims_pt({**cfg, "orientation": "auto"}, pw, ph)
            return "landscape" if sw > sh + 1.0 else "portrait"
    except Exception:
        return "portrait"


def print_pdf_to_windows_printer(pdf_bytes: bytes, opts: Optional[Dict] = None) -> Dict[str, Any]:
    """Spool the Acrobat-imposed PDF directly onto a Windows printer via GDI without browser popups."""
    cfg = opts or {}
    printer_name = str(cfg.get("printer") or "").strip()
    if not printer_name:
        printer_name = win32print.GetDefaultPrinter()
    if not printer_name:
        raise ValueError("لا توجد طابعة افتراضية محددة.")

    job_title = str(cfg.get("job_name") or "PrintShop PDF Studio")
    copies = max(1, min(999, int(cfg.get("copies") or 1)))
    collate = bool(cfg.get("collate", True))
    grayscale = bool(cfg.get("grayscale", False))
    dirty_fields_raw = cfg.get("dirty_fields")
    has_dirty_fields = isinstance(dirty_fields_raw, (list, tuple, set))
    dirty_set: Set[str] = {str(k) for k in (dirty_fields_raw or []) if k} if has_dirty_fields else set()
    from_driver_props = bool(cfg.get("from_driver_properties", False))

    req_orient_top = str(cfg.get("orientation") or "auto").strip().lower()
    auto_orient_fallback: Optional[str] = None
    if req_orient_top == "auto":
        auto_orient_fallback = _infer_auto_sheet_orientation(pdf_bytes, cfg)

    prefs = _load_print_prefs()
    plock = _get_printer_lock(printer_name)
    final_settings: Dict[str, Any] = {}
    dm = None
    dm_job = None
    is_duplex = str(cfg.get("duplex") or "simplex").strip().lower() in ("long_edge", "short_edge")
    printer_is_color = True
    use_hardware_copies = False
    apply_keys: Set[str] = set()
    with plock, _com_sta():
        hPrinter = win32print.OpenPrinter(printer_name)
        try:
            pinfo = win32print.GetPrinter(hPrinter, 2)
            port = str(pinfo.get("pPortName") or "")
            base_dm = pinfo.get("pDevMode")
            with _CACHE_LOCK:
                cached = _DEVMODE_CACHE.get(printer_name)
                saved_entry = (prefs.get("printers") or {}).get(printer_name)
            if cached is not None:
                dm = _clone_devmode_for_printer(hPrinter, printer_name, cached)
            elif isinstance(saved_entry, dict):
                dm = _restore_devmode_from_snapshot(
                    hPrinter,
                    printer_name,
                    base_dm,
                    saved_entry.get("devmode"),
                    fallback_settings=saved_entry.get("settings"),
                )
                with _CACHE_LOCK:
                    saved_ov = saved_entry.get("app_overrides")
                    if isinstance(saved_ov, dict) and printer_name not in _APP_OVERRIDES_CACHE:
                        _APP_OVERRIDES_CACHE[printer_name] = dict(saved_ov)
            else:
                dm = _clone_devmode_for_printer(hPrinter, printer_name, base_dm)

            req_pid = int(cfg.get("paper_id") or cfg.get("paper_size_id") or 0)
            if dm is not None:
                if from_driver_props and has_dirty_fields and not dirty_set:
                    apply_keys = set()
                    if req_orient_top == "auto" and auto_orient_fallback in ("portrait", "landscape"):
                        dm_cur = _extract_devmode_settings(dm, printer_name, port, query_dc=True)
                        if auto_orient_fallback != dm_cur.get("orientation"):
                            apply_keys.add("orientation")
                else:
                    dm_cur = _extract_devmode_settings(dm, printer_name, port, query_dc=True)
                    diff_keys: Set[str] = set()
                    for k in ("copies", "collate", "grayscale", "duplex"):
                        if k == "collate" and from_driver_props and "collate" not in dirty_set:
                            continue
                        if k in cfg and cfg[k] is not None and cfg[k] != dm_cur.get(k):
                            diff_keys.add(k)
                    req_orient = str(cfg.get("orientation") or "").strip().lower()
                    eff_req_orient = req_orient if req_orient in ("portrait", "landscape") else (auto_orient_fallback or "")
                    if eff_req_orient in ("portrait", "landscape") and eff_req_orient != dm_cur.get("orientation"):
                        diff_keys.add("orientation")
                    req_w = float(cfg.get("paper_w_mm") or 0)
                    req_h = float(cfg.get("paper_h_mm") or 0)
                    cur_pid = int(dm_cur.get("paper_size_id") or 0)
                    cur_w = float(dm_cur.get("paper_w_mm") or 0)
                    cur_h = float(dm_cur.get("paper_h_mm") or 0)
                    dim_differs = (
                        req_w >= 20
                        and req_h >= 20
                        and (
                            abs(min(req_w, req_h) - min(cur_w, cur_h)) > 2.0
                            or abs(max(req_w, req_h) - max(cur_w, cur_h)) > 2.0
                        )
                    )
                    pid_differs = (
                        (req_pid > 0 and cur_pid > 0 and req_pid != cur_pid)
                        or ((req_pid > 0) != (cur_pid > 0) and dim_differs)
                    )
                    if (pid_differs or dim_differs) and not cfg.get("choose_paper_by_pdf_size") and not (from_driver_props and "paper" not in dirty_set):
                        diff_keys.add("paper")
                    apply_keys = diff_keys | set(dirty_set)
                    if cfg.get("choose_paper_by_pdf_size"):
                        apply_keys.discard("paper")

                if "paper" in apply_keys:
                    clean_dm = _clone_devmode_for_printer(hPrinter, printer_name, base_dm)
                    if clean_dm is not None:
                        dm = clean_dm
                    _apply_cfg_to_devmode(dm, cfg, orientation_fallback=auto_orient_fallback, changed_keys=None, printer_name=printer_name)
                    if not _is_fiery_printer(printer_name, dm):
                        try:
                            win32print.DocumentProperties(
                                0, hPrinter, printer_name, dm, dm, win32con.DM_IN_BUFFER | win32con.DM_OUT_BUFFER
                            )
                        except Exception:
                            pass
                elif apply_keys:
                    _apply_cfg_to_devmode(dm, cfg, orientation_fallback=auto_orient_fallback, changed_keys=apply_keys, printer_name=printer_name)
                    if not _is_fiery_printer(printer_name, dm):
                        try:
                            win32print.DocumentProperties(
                                0, hPrinter, printer_name, dm, dm, win32con.DM_IN_BUFFER | win32con.DM_OUT_BUFFER
                            )
                        except Exception:
                            pass

                with _CACHE_LOCK:
                    _DEVMODE_CACHE[printer_name] = dm
                    ov = dict(_APP_OVERRIDES_CACHE.get(printer_name) or {})
                    if "paper" in apply_keys:
                        if req_pid in (0, 256, 32767) and cfg.get("paper_w_mm") and cfg.get("paper_h_mm"):
                            ov["paper_size_id"] = 0
                            ov["paper_w_mm"] = float(cfg["paper_w_mm"])
                            ov["paper_h_mm"] = float(cfg["paper_h_mm"])
                            ov.pop("form_name", None)
                        elif req_pid > 0:
                            ov.pop("paper_size_id", None)
                            ov.pop("paper_w_mm", None)
                            ov.pop("paper_h_mm", None)
                            ov.pop("form_name", None)
                    for ok in ("copies", "collate", "grayscale", "duplex", "orientation"):
                        if ok in apply_keys and cfg.get(ok) is not None:
                            if ok != "orientation" or cfg.get(ok) in ("auto", "portrait", "landscape"):
                                ov[ok] = cfg.get(ok)
                    _APP_OVERRIDES_CACHE[printer_name] = ov

                final_settings = _merge_with_app_overrides(
                    printer_name,
                    _extract_devmode_settings(dm, printer_name, port, query_dc=True),
                )
                with _CACHE_LOCK:
                    _SETTINGS_CACHE[printer_name] = dict(final_settings)

                if from_driver_props and "copies" not in apply_keys and final_settings.get("copies"):
                    copies = max(1, min(999, int(final_settings.get("copies") or copies)))
                dup_raw = int(getattr(dm, "Duplex", win32con.DMDUP_SIMPLEX) or win32con.DMDUP_SIMPLEX)
                eff_duplex_str = str(final_settings.get("duplex") or "").strip().lower()
                is_duplex = (
                    eff_duplex_str in ("long_edge", "short_edge")
                    or dup_raw in (win32con.DMDUP_VERTICAL, win32con.DMDUP_HORIZONTAL)
                )

                # Always send ONE single print job!
                # Use native hardware Copies + Collate in DEVMODE whenever the printer supports DC_COPIES >= copies
                # (Canon Fiery, RICOH PCL 6, HP, Xerox, Konica, etc. -> 1 single spooler job, 7x faster, native stapling/sorting!).
                # Only fall back to software page repetition (still in 1 single job!) for virtual/dumb printers with DC_COPIES <= 1.
                try:
                    dc_max_copies = int(win32print.DeviceCapabilities(printer_name, port, win32con.DC_COPIES) or 1)
                except Exception:
                    dc_max_copies = 1
                try:
                    dc_color_dev = win32print.DeviceCapabilities(printer_name, port, 32)  # DC_COLORDEVICE
                    printer_is_color = (dc_color_dev != 0)
                except Exception:
                    printer_is_color = True
                use_hardware_copies = bool(copies > 1 and dc_max_copies >= copies)

                dm_job = dm
                if copies > 1:
                    dm_job = _clone_devmode_for_printer(hPrinter, printer_name, dm) or dm
                    try:
                        dm_job.Copies = copies if use_hardware_copies else 1
                        dm_job.Collate = win32con.DMCOLLATE_TRUE if collate else win32con.DMCOLLATE_FALSE
                        dm_job.Fields = int(getattr(dm_job, "Fields", 0) or 0) | win32con.DM_COPIES | win32con.DM_COLLATE
                        # Avoid calling DocumentProperties on Canon Fiery PS drivers (wipes private UI Job Properties block)
                        is_fiery_ps = ("fiery" in printer_name.lower()) or ("ipr" in printer_name.lower())
                        if not is_fiery_ps:
                            win32print.DocumentProperties(
                                0,
                                hPrinter,
                                printer_name,
                                dm_job,
                                dm_job,
                                win32con.DM_IN_BUFFER | win32con.DM_OUT_BUFFER,
                            )
                    except Exception:
                        pass
        finally:
            win32print.ClosePrinter(hPrinter)

    raw_hdc = win32gui.CreateDC("WINSPOOL", printer_name, dm_job)
    if not raw_hdc:
        raise RuntimeError(f"تعذر فتح قناة الطباعة للطابعة: {printer_name}")
    hdc: Any = win32ui.CreateDCFromHandle(raw_hdc)
    doc_started = False
    total_printed_pages = 0
    split_per_copy_jobs = False
    jobs_count = 1
    try:
        horz_res = max(100, hdc.GetDeviceCaps(win32con.HORZRES))
        vert_res = max(100, hdc.GetDeviceCaps(win32con.VERTRES))
        phys_w = max(horz_res, hdc.GetDeviceCaps(win32con.PHYSICALWIDTH) or horz_res)
        phys_h = max(vert_res, hdc.GetDeviceCaps(win32con.PHYSICALHEIGHT) or vert_res)
        off_x = max(0, hdc.GetDeviceCaps(win32con.PHYSICALOFFSETX) or 0)
        off_y = max(0, hdc.GetDeviceCaps(win32con.PHYSICALOFFSETY) or 0)
        dpi_x = max(72, hdc.GetDeviceCaps(win32con.LOGPIXELSX))
        dpi_y = max(72, hdc.GetDeviceCaps(win32con.LOGPIXELSY))

        dc_w_mm = round(phys_w / dpi_x * 25.4, 1)
        dc_h_mm = round(phys_h / dpi_y * 25.4, 1)
        dc_short, dc_long = min(dc_w_mm, dc_h_mm), max(dc_w_mm, dc_h_mm)

        eff_cfg = dict(cfg)
        if not eff_cfg.get("choose_paper_by_pdf_size") and dc_short >= 20.0 and dc_long >= 20.0:
            cfg_w = float(eff_cfg.get("paper_w_mm") or DEFAULT_PAPER_MM[0])
            cfg_h = float(eff_cfg.get("paper_h_mm") or DEFAULT_PAPER_MM[1])
            cfg_short, cfg_long = min(cfg_w, cfg_h), max(cfg_w, cfg_h)
            paper_is_dirty = ("paper" in dirty_set) or ("paper" in apply_keys)
            if (from_driver_props and not paper_is_dirty) or abs(dc_short - cfg_short) > 2.0 or abs(dc_long - cfg_long) > 2.0:
                eff_cfg["paper_w_mm"] = dc_short
                eff_cfg["paper_h_mm"] = dc_long
        if req_orient_top != "auto" and from_driver_props and "orientation" not in dirty_set and "orientation" not in apply_keys and abs(dc_w_mm - dc_h_mm) > 2.0:
            eff_cfg["orientation"] = "landscape" if dc_w_mm > dc_h_mm + 1.0 else "portrait"

        print_bytes, meta = prepare_print_pdf(pdf_bytes, eff_cfg, fast_temp=True)

        render_dpi = min(300, max(150, min(dpi_x, dpi_y)))
        render_gray = bool(grayscale or (not printer_is_color))
        cs = pymupdf.csGRAY if render_gray else pymupdf.csRGB
        handling_eff = (eff_cfg.get("handling_mode") or "size").strip().lower()
        size_sub_eff = (eff_cfg.get("size_submode") or "fit").strip().lower()
        out_file_opt = str(cfg.get("output_file") or "").strip() or None

        real_dc = _is_real_gdi_dc(raw_hdc)
        use_jpeg_gdi = bool(real_dc and _dc_supports_jpeg(int(raw_hdc)))
        use_gray8_gdi = bool(real_dc and (not use_jpeg_gdi) and render_gray)
        jpeg_quality = max(75, min(95, int(cfg.get("jpeg_quality") or 88)))
        mat_render = pymupdf.Matrix(render_dpi / 72.0, render_dpi / 72.0)

        def _render_page_from_doc(doc_handle: pymupdf.Document, page_idx: int) -> Tuple[Tuple[Any, ...], Tuple[int, int, int, int], int]:
            pg = doc_handle[page_idx]
            pix = pg.get_pixmap(matrix=mat_render, colorspace=cs, alpha=False)
            draw_rect, rotate_90 = _compute_gdi_draw_rect(
                float(pg.rect.width),
                float(pg.rect.height),
                phys_w,
                phys_h,
                horz_res,
                vert_res,
                off_x,
                off_y,
                dpi_x,
                dpi_y,
                handling_mode=handling_eff,
                size_submode=size_sub_eff,
            )
            if use_jpeg_gdi:
                pil_img = Image.frombytes("L" if render_gray else "RGB", (pix.width, pix.height), pix.samples)
                if rotate_90:
                    pil_img = pil_img.transpose(Image.Transpose.ROTATE_90)
                if render_gray:
                    # Windows BI_JPEG drivers require 3-component YCbCr/RGB JFIF (1-component L JPEG renders inverted!)
                    pil_img = pil_img.convert("RGB")
                jbuf = io.BytesIO()
                pil_img.save(jbuf, format="JPEG", quality=jpeg_quality)
                jbytes = jbuf.getvalue()
                return ("jpeg", pil_img.width, pil_img.height, jbytes), draw_rect, len(jbytes)
            if use_gray8_gdi:
                if rotate_90:
                    pil_img = Image.frombytes("L", (pix.width, pix.height), pix.samples).transpose(Image.Transpose.ROTATE_90)
                    w_g, h_g, raw_g = pil_img.width, pil_img.height, pil_img.tobytes()
                else:
                    w_g, h_g, raw_g = pix.width, pix.height, pix.samples
                padded = _pad_gray8_rows(raw_g, w_g, h_g)
                return ("gray8", w_g, h_g, padded), draw_rect, len(padded)
            pil_img = Image.frombytes("L" if render_gray else "RGB", (pix.width, pix.height), pix.samples)
            if rotate_90:
                pil_img = pil_img.transpose(Image.Transpose.ROTATE_90)
            if render_gray:
                pil_img = pil_img.convert("RGB")
            est_bytes = int(pil_img.width) * int(pil_img.height) * 3
            return ("dib", ImageWin.Dib(pil_img)), draw_rect, est_bytes

        with pymupdf.open(stream=print_bytes, filetype="pdf") as pdoc:
            num_pages = len(pdoc)
            split_per_copy_jobs = False
            jobs_count = 1

            if out_file_opt:
                hdc.StartDoc(job_title, out_file_opt)
            else:
                hdc.StartDoc(job_title)
            doc_started = True
            if use_hardware_copies:
                # Hardware copies in 1 single print job: transmit pages 0..num_pages-1 ONCE;
                # printer RIP/driver handles all `copies` + `collate` + finishing natively!
                page_seq: List[Optional[int]] = list(range(num_pages))
                total_printed_pages = num_pages * copies
            else:
                page_seq = _build_print_page_sequence(num_pages, copies=copies, collate=collate, is_duplex=is_duplex)
                total_printed_pages = len(page_seq)

            can_parallel = bool(
                real_dc
                and (use_hardware_copies or copies == 1)
                and num_pages >= 4
                and len(page_seq) == num_pages
            )
            if can_parallel:
                # Overlap multi-core MuPDF/JPEG rendering with Windows GDI driver spooling (bounded 6-page window)
                n_workers = min(4, max(2, os.cpu_count() or 2))
                prefetch_n = 6
                t_docs: Dict[int, pymupdf.Document] = {}
                t_lock = threading.Lock()

                def _worker_render(page_idx: int) -> Tuple[Tuple[Any, ...], Tuple[int, int, int, int]]:
                    tid = threading.get_ident()
                    tdoc = t_docs.get(tid)
                    if tdoc is None:
                        tdoc = pymupdf.open(stream=print_bytes, filetype="pdf")
                        with t_lock:
                            t_docs[tid] = tdoc
                    pl, dr, _ = _render_page_from_doc(tdoc, page_idx)
                    return pl, dr

                try:
                    with ThreadPoolExecutor(max_workers=n_workers) as ex:
                        in_flight: Dict[int, Any] = {}
                        for i_init in range(min(prefetch_n, num_pages)):
                            p_init = page_seq[i_init]
                            if p_init is not None:
                                in_flight[i_init] = ex.submit(_worker_render, p_init)
                        for seq_i, pno in enumerate(page_seq):
                            nxt_i = seq_i + prefetch_n
                            if nxt_i < num_pages:
                                p_nxt = page_seq[nxt_i]
                                if p_nxt is not None:
                                    in_flight[nxt_i] = ex.submit(_worker_render, p_nxt)
                            if pno is None:
                                hdc.StartPage()
                                hdc.EndPage()
                                continue
                            payload, draw_rect = in_flight.pop(seq_i).result()
                            hdc.StartPage()
                            try:
                                _draw_page_payload_to_dc(hdc, payload, draw_rect)
                            finally:
                                hdc.EndPage()
                finally:
                    for tdoc in t_docs.values():
                        try:
                            tdoc.close()
                        except Exception:
                            pass
            else:
                max_cache_bytes = 160 * 1024 * 1024
                page_cache: Dict[int, Tuple[Tuple[Any, ...], Tuple[int, int, int, int]]] = {}
                cached_bytes = 0
                last_rendered: Optional[Tuple[int, Tuple[Any, ...], Tuple[int, int, int, int]]] = None

                def _get_page_payload(page_idx: int) -> Tuple[Tuple[Any, ...], Tuple[int, int, int, int]]:
                    nonlocal cached_bytes, last_rendered
                    if page_idx in page_cache:
                        return page_cache[page_idx]
                    if last_rendered is not None and last_rendered[0] == page_idx:
                        return last_rendered[1], last_rendered[2]
                    payload, draw_rect, est_bytes = _render_page_from_doc(pdoc, page_idx)
                    if (not use_hardware_copies) and copies > 1 and (cached_bytes + est_bytes) <= max_cache_bytes:
                        page_cache[page_idx] = (payload, draw_rect)
                        cached_bytes += est_bytes
                    else:
                        last_rendered = (page_idx, payload, draw_rect)
                    return payload, draw_rect

                for pno in page_seq:
                    if pno is None:
                        hdc.StartPage()
                        hdc.EndPage()
                        continue
                    payload, draw_rect = _get_page_payload(pno)
                    hdc.StartPage()
                    try:
                        _draw_page_payload_to_dc(hdc, payload, draw_rect)
                    finally:
                        hdc.EndPage()
    finally:
        if doc_started and hdc is not None:
            try:
                hdc.EndDoc()
            except Exception:
                pass
        if hdc is not None:
            try:
                hdc.DeleteDC()
            except Exception:
                pass

    # Reset copies to 1, orientation to auto, and collate to True for the next print
    # while keeping all other printer & UI settings persisted (keep clean `dm`, never `dm_job` with baked Copies>1)
    dm_post = dm if dm is not None else dm_job
    if dm_post is not None:
        try:
            if int(getattr(dm_post, "Copies", 1) or 1) != 1:
                dm_post.Copies = 1
                dm_post.Fields = int(getattr(dm_post, "Fields", 0) or 0) | win32con.DM_COPIES
                if not _is_fiery_printer(printer_name, dm_post):
                    h_rst = win32print.OpenPrinter(printer_name)
                    try:
                        win32print.DocumentProperties(
                            0, h_rst, printer_name, dm_post, dm_post, win32con.DM_IN_BUFFER | win32con.DM_OUT_BUFFER
                        )
                    finally:
                        win32print.ClosePrinter(h_rst)
        except Exception:
            pass
    post_settings = dict(final_settings)
    if post_settings:
        post_settings["copies"] = 1
        post_settings["orientation"] = "auto"
        post_settings["collate"] = True

    persisted_cfg = dict(cfg)
    persisted_cfg.pop("copies", None)
    persisted_cfg.pop("orientation", None)
    persisted_cfg.pop("collate", None)
    persisted_cfg.update({
        "printer": printer_name,
        "grayscale": grayscale,
        "from_driver_properties": from_driver_props,
    })
    if post_settings:
        for sk, pk in (
            ("duplex", "duplex"),
            ("paper_size_id", "paper_id"),
            ("paper_w_mm", "paper_w_mm"),
            ("paper_h_mm", "paper_h_mm"),
            ("form_name", "form_name"),
        ):
            if post_settings.get(sk) is not None:
                persisted_cfg[pk] = post_settings[sk]
    with _CACHE_LOCK:
        if dm_post is not None:
            _DEVMODE_CACHE[printer_name] = dm_post
        ov_snapshot = dict(_APP_OVERRIDES_CACHE.get(printer_name) or {})
        ov_snapshot.pop("copies", None)
        ov_snapshot.pop("orientation", None)
        ov_snapshot.pop("collate", None)
        _APP_OVERRIDES_CACHE[printer_name] = ov_snapshot
        if post_settings:
            _SETTINGS_CACHE[printer_name] = dict(post_settings)
    _persist_printer_state(
        printer_name,
        dm_post,
        post_settings,
        app_overrides=ov_snapshot,
        ui_cfg=persisted_cfg,
        set_as_last=True,
    )
    saved_prefs = get_saved_print_prefs()

    return {
        "ok": True,
        "printer": printer_name,
        "sheet_count": meta["sheet_count"],
        "copies": copies,
        "collate": collate,
        "jobs_count": jobs_count,
        "split_per_copy_jobs": split_per_copy_jobs,
        "total_printed_pages": total_printed_pages,
        "settings": post_settings,
        "last_printer": saved_prefs["last_printer"],
        "last_print_cfg": saved_prefs["last_print_cfg"],
    }
