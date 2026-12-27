"""Real Windows Win32 printing engine with:
- Full PrintTicket XML -> DEVMODE conversion for EVERY job (fixes hardware 1-sided / 2-sided duplex on RICOH PCL6 & Canon Fiery PS!)
- Hardware Stapling (RICOH psk:JobStapleAllDocuments & Canon ns0000:DocumentEFStapler)
- Full Two-Way Sync between App Settings <-> Native Windows Printer Preferences dialog (DocumentPropertiesW)
- PyMuPDF high-DPI GDI printing
"""

from __future__ import annotations

from collections import OrderedDict
import ctypes
import ctypes.wintypes as wt
import hashlib
import io
import os
import queue
import re
import struct
import tempfile
import threading
import xml.etree.ElementTree as ET
from typing import Any, Callable

import fitz  # PyMuPDF
from PIL import Image, ImageOps, ImageWin
import win32con
import win32gui
import win32print
import win32ui

# ── Win32 PrintTicket (prntvpt.dll), winspool.drv, & GDI ctypes bindings (64-bit safe) ──
_prntvpt = ctypes.windll.prntvpt
_ole32 = ctypes.windll.ole32
_k32 = ctypes.windll.kernel32
_gdi32 = ctypes.windll.gdi32
_winspool = ctypes.WinDLL("winspool.drv")

_k32.GlobalAlloc.argtypes = [wt.UINT, ctypes.c_size_t]
_k32.GlobalAlloc.restype = ctypes.c_void_p
_k32.GlobalSize.argtypes = [ctypes.c_void_p]
_k32.GlobalSize.restype = ctypes.c_size_t
_k32.GlobalLock.argtypes = [ctypes.c_void_p]
_k32.GlobalLock.restype = ctypes.c_void_p
_k32.GlobalUnlock.argtypes = [ctypes.c_void_p]
_k32.GlobalUnlock.restype = wt.BOOL

_ole32.CreateStreamOnHGlobal.argtypes = [ctypes.c_void_p, wt.BOOL, ctypes.POINTER(ctypes.c_void_p)]
_ole32.CreateStreamOnHGlobal.restype = ctypes.c_long
_ole32.GetHGlobalFromStream.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
_ole32.GetHGlobalFromStream.restype = ctypes.c_long

_prntvpt.PTOpenProvider.argtypes = [wt.LPCWSTR, wt.DWORD, ctypes.POINTER(ctypes.c_void_p)]
_prntvpt.PTOpenProvider.restype = ctypes.c_long
_prntvpt.PTCloseProvider.argtypes = [ctypes.c_void_p]
_prntvpt.PTCloseProvider.restype = ctypes.c_long
_prntvpt.PTGetPrintCapabilities.argtypes = [
    ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
]
_prntvpt.PTGetPrintCapabilities.restype = ctypes.c_long
_prntvpt.PTConvertPrintTicketToDevMode.argtypes = [
    ctypes.c_void_p, ctypes.c_void_p, wt.DWORD, wt.DWORD,
    ctypes.POINTER(wt.ULONG), ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p),
]
_prntvpt.PTConvertPrintTicketToDevMode.restype = ctypes.c_long
_prntvpt.PTConvertDevModeToPrintTicket.argtypes = [
    ctypes.c_void_p, wt.ULONG, ctypes.c_void_p, wt.DWORD, ctypes.c_void_p,
]
_prntvpt.PTConvertDevModeToPrintTicket.restype = ctypes.c_long
_prntvpt.PTMergeAndValidatePrintTicket.argtypes = [
    ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, wt.DWORD,
    ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
]
_prntvpt.PTMergeAndValidatePrintTicket.restype = ctypes.c_long
_prntvpt.PTReleaseMemory.argtypes = [ctypes.c_void_p]

_winspool.DocumentPropertiesW.argtypes = [
    wt.HWND, wt.HANDLE, wt.LPCWSTR, ctypes.c_void_p, ctypes.c_void_p, wt.DWORD,
]
_winspool.DocumentPropertiesW.restype = ctypes.c_long

_gdi32.CreateDCW.argtypes = [wt.LPCWSTR, wt.LPCWSTR, wt.LPCWSTR, ctypes.c_void_p]
_gdi32.CreateDCW.restype = ctypes.c_void_p
_gdi32.GetObjectType.argtypes = [ctypes.c_void_p]
_gdi32.GetObjectType.restype = wt.DWORD
_gdi32.ExtEscape.argtypes = [
    ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p,
]
_gdi32.ExtEscape.restype = ctypes.c_int
_gdi32.StretchDIBits.argtypes = [
    ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    ctypes.c_void_p, ctypes.c_void_p, wt.UINT, wt.DWORD,
]
_gdi32.StretchDIBits.restype = ctypes.c_int


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wt.DWORD),
        ("biWidth", wt.LONG),
        ("biHeight", wt.LONG),
        ("biPlanes", wt.WORD),
        ("biBitCount", wt.WORD),
        ("biCompression", wt.DWORD),
        ("biSizeImage", wt.DWORD),
        ("biXPelsPerMeter", wt.LONG),
        ("biYPelsPerMeter", wt.LONG),
        ("biClrUsed", wt.DWORD),
        ("biClrImportant", wt.DWORD),
    ]


_GRAY8_PALETTE = b"".join(struct.pack("<BBBB", i, i, i, 0) for i in range(256))
_MONO1_PALETTE = struct.pack("<BBBBBBBB", 0, 0, 0, 0, 255, 255, 255, 0)
_LUT_1BIT = [0 if x < 185 else 255 for x in range(256)]
_OBJ_DC = 3
_QUERYESCSUPPORT = 8
_CHECKJPEGFORMAT = 4119
_BI_RGB = 0
_BI_JPEG = 4
_DIB_RGB_COLORS = 0
_SRCCOPY = 0x00CC0020
_DM_CACHE_LOCK = threading.Lock()
_DEVMODE_PARSE_CACHE: dict[tuple[str, bool, bytes], dict[str, Any]] = {}
_FINISHING_CACHE: dict[tuple[str, bytes], bool] = {}


PAPER_NAME_TO_DMPAPER: dict[str, int] = {
    "a4": win32con.DMPAPER_A4,
    "letter": win32con.DMPAPER_LETTER,
    "legal": win32con.DMPAPER_LEGAL,
    "a3": win32con.DMPAPER_A3,
    "a5": win32con.DMPAPER_A5,
    "b5": win32con.DMPAPER_B5,
    "executive": win32con.DMPAPER_EXECUTIVE,
}

_DMPAPER_TO_KEY: dict[int, str] = {v: k for k, v in PAPER_NAME_TO_DMPAPER.items()}

_PAPER_KEY_TO_PSK: dict[str, str] = {
    "a4": "psk:ISOA4",
    "a3": "psk:ISOA3",
    "a5": "psk:ISOA5",
    "letter": "psk:NorthAmericaLetter",
    "legal": "psk:NorthAmericaLegal",
    "b5": "psk:JISB5",
    "executive": "psk:NorthAmericaExecutive",
}

_PSK_STAPLE_MAP = {
    "none": "psk:None",
    "top_left": "psk:StapleTopLeft",
    "top_right": "psk:StapleTopRight",
    "dual_left": "psk:StapleDualLeft",
    "dual_right": "psk:StapleDualRight",
    "dual_top": "psk:StapleDualTop",
    "saddle": "psk:SaddleStitch",
}
_PSK_STAPLE_REV = {
    **{v: k for k, v in _PSK_STAPLE_MAP.items()},
    # RICOH PCL 6 native UI defaults to Slant corner staples
    "ns0000:TopLeftSlant": "top_left",
    "ns0000:TopRightSlant": "top_right",
}

_RICOH_PJL_STAPLE_MAP = {
    "top_left": "LEFTTOP",
    "top_right": "RIGHTTOP",
    "dual_left": "LEFT2PORT",
    "dual_right": "RIGHT2PORT",
    "dual_top": "TOP2PORT",
    "saddle": "CENTERTWO",
}

_EF_STAPLE_MAP = {
    "none": "ns0000:False",
    "top_left": "ns0000:_1UpLeftS",
    "top_right": "ns0000:_1UpRightS",
    "dual_left": "ns0000:_2Left",
    "dual_right": "ns0000:_2Right",
    "dual_top": "ns0000:_2Up",
    "saddle": "ns0000:Stitch",
}
_EF_STAPLE_REV = {v: k for k, v in _EF_STAPLE_MAP.items()}

_STATUS_FLAGS = [
    (win32print.PRINTER_STATUS_OFFLINE, "Offline", "error"),
    (win32print.PRINTER_STATUS_ERROR, "Error", "error"),
    (win32print.PRINTER_STATUS_PAPER_JAM, "Paper jam", "error"),
    (win32print.PRINTER_STATUS_PAPER_OUT, "Out of paper", "error"),
    (win32print.PRINTER_STATUS_NO_TONER, "No toner", "error"),
    (win32print.PRINTER_STATUS_DOOR_OPEN, "Door open", "error"),
    (win32print.PRINTER_STATUS_PAUSED, "Paused", "warn"),
    (win32print.PRINTER_STATUS_PRINTING, "Printing", "info"),
    (win32print.PRINTER_STATUS_BUSY, "Busy", "info"),
    (win32print.PRINTER_STATUS_WARMING_UP, "Warming up", "info"),
]

_PT_CAPS_CACHE: dict[str, dict[str, Any]] = {}
# Stores custom DEVMODE snapshots captured from native Printer Properties dialog per printer (also persisted to disk!)
_SYNCED_DEVMODES: dict[str, bytes] = {}
_DEVMODE_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "BatchPrint", "driver_devmodes")


def _devmode_disk_path(printer_name: str) -> str:
    h = hashlib.md5(printer_name.strip().lower().encode("utf-8", errors="ignore")).hexdigest()[:16]
    return os.path.join(_DEVMODE_DIR, f"dm_{h}.bin")


def _devmode_winhash_path(printer_name: str) -> str:
    h = hashlib.md5(printer_name.strip().lower().encode("utf-8", errors="ignore")).hexdigest()[:16]
    return os.path.join(_DEVMODE_DIR, f"dm_{h}.winhash")


def _load_synced_devmode(printer_name: str) -> bytes | None:
    if printer_name in _SYNCED_DEVMODES:
        return _SYNCED_DEVMODES[printer_name]
    p = _devmode_disk_path(printer_name)
    if os.path.isfile(p):
        try:
            # If the user changed this printer's Windows Printing Preferences externally in Control Panel,
            # automatically adopt the fresh Windows settings instead of a stale disk snapshot!
            wh_path = _devmode_winhash_path(printer_name)
            if os.path.isfile(wh_path):
                with open(wh_path, "r", encoding="utf-8") as fh:
                    saved_wh = fh.read().strip()
                live_win = _get_raw_driver_devmode(printer_name)
                if live_win and saved_wh and hashlib.md5(live_win).hexdigest() != saved_wh:
                    return None
            with open(p, "rb") as fh:
                raw = fh.read()
            if len(raw) >= 220:
                _SYNCED_DEVMODES[printer_name] = raw
                return raw
        except OSError:
            pass
    return None


def _save_synced_devmode(printer_name: str, raw_dm: bytes) -> None:
    _SYNCED_DEVMODES[printer_name] = raw_dm
    try:
        os.makedirs(_DEVMODE_DIR, exist_ok=True)
        with open(_devmode_disk_path(printer_name), "wb") as fh:
            fh.write(raw_dm)
        live_win = _get_raw_driver_devmode(printer_name)
        if live_win:
            with open(_devmode_winhash_path(printer_name), "w", encoding="utf-8") as fh:
                fh.write(hashlib.md5(live_win).hexdigest())
    except OSError:
        pass


def _reconcile_devmode_with_driver(printer_name: str, raw_dm: bytes) -> bytes:
    """Ask the printer driver via DocumentPropertiesW(DM_IN_BUFFER | DM_OUT_BUFFER) to synchronize
    public DEVMODE fields cleanly into the driver's private dmDriverExtra (essential for RICOH PCL6 & Canon Fiery!)."""
    if not raw_dm or len(raw_dm) < 220:
        return raw_dm
    h = None
    try:
        h = win32print.OpenPrinter(printer_name)
        sz = _winspool.DocumentPropertiesW(0, int(h), printer_name, None, None, 0)
        if sz <= 0 or sz < 220:
            return raw_dm
        in_buf = ctypes.create_string_buffer(raw_dm[:sz], sz)
        out_buf = ctypes.create_string_buffer(sz)
        # DM_IN_BUFFER (8) | DM_OUT_BUFFER (2) = 10
        rc = _winspool.DocumentPropertiesW(0, int(h), printer_name, out_buf, in_buf, 10)
        if rc == 1:
            return bytes(out_buf.raw)
    except Exception:
        pass
    finally:
        if h is not None:
            try:
                win32print.ClosePrinter(h)
            except Exception:
                pass
    return raw_dm


def _stream_to_str(stream: ctypes.c_void_p) -> str:
    hg = ctypes.c_void_p()
    _ole32.GetHGlobalFromStream(stream, ctypes.byref(hg))
    sz = _k32.GlobalSize(hg)
    ptr = _k32.GlobalLock(hg)
    raw = ctypes.string_at(ptr, sz)
    _k32.GlobalUnlock(hg)
    return raw.decode("utf-8", errors="ignore").rstrip("\x00")


def _str_to_stream(text: str) -> ctypes.c_void_p:
    raw = text.encode("utf-8")
    hm = _k32.GlobalAlloc(0x0002, len(raw))
    ptr = _k32.GlobalLock(hm)
    ctypes.memmove(ptr, raw, len(raw))
    _k32.GlobalUnlock(hm)
    st = ctypes.c_void_p()
    _ole32.CreateStreamOnHGlobal(hm, True, ctypes.byref(st))
    return st


def is_fiery_ps_printer(printer_name: str, caps: dict[str, Any] | None = None) -> bool:
    """True for Canon Fiery / EFI PSCRIPT5 drivers (pure PostScript without @PJL job framing)."""
    c = caps or {}
    return (
        c.get("pt_duplex_schema") == "ef"
        or bool(c.get("pt_has_ef_orient"))
        or "fiery" in str(c.get("driver", "")).lower()
        or "ipr" in str(printer_name or "").lower()
    )


def is_canon_printer(printer_name: str, caps: dict[str, Any] | None = None) -> bool:
    """True for Canon printers (Canon iPR / Fiery / imageRUNNER)."""
    c = caps or {}
    return (
        "canon" in str(printer_name or "").lower()
        or "canon" in str(c.get("driver", "")).lower()
        or is_fiery_ps_printer(printer_name, c)
    )


def _decode_status(status_bits: int, attributes: int = 0) -> tuple[str, str]:
    if attributes & win32print.PRINTER_ATTRIBUTE_WORK_OFFLINE:
        return "Offline", "error"
    for bit, label, level in _STATUS_FLAGS:
        if status_bits & bit:
            return label, level
    return "Ready", "ready"


def _probe_printticket_capabilities(printer_name: str) -> dict[str, Any]:
    """Probe PrintCapabilities XML to detect exact hardware Duplex & Staple schemas (RICOH, Canon Fiery, standard)."""
    if printer_name in _PT_CAPS_CACHE:
        return _PT_CAPS_CACHE[printer_name]

    res: dict[str, Any] = {
        "pt_ns0000": "",
        "pt_duplex_schema": "none",  # "ricoh" | "ef" | "psk" | "none"
        "pt_duplex_supported": False,
        "pt_has_ef_orient": False,
        "pt_has_ef_color": False,
        "staple_supported": False,
        "staple_schema": "none",     # "psk" | "ef" | "none"
        "staple_feature": "",
        "staple_options": ["none"],
    }
    hpt = ctypes.c_void_p()
    probed_ok = False
    try:
        if _prntvpt.PTOpenProvider(printer_name, 1, ctypes.byref(hpt)) != 0:
            return res
        st = ctypes.c_void_p()
        if _ole32.CreateStreamOnHGlobal(None, True, ctypes.byref(st)) != 0:
            return res
        err = ctypes.c_void_p()
        if _prntvpt.PTGetPrintCapabilities(hpt, None, st, ctypes.byref(err)) != 0:
            return res
        xml_txt = _stream_to_str(st)
        m_ns = re.search(r'xmlns:ns0000="([^"]+)"', xml_txt[:1500])
        res["pt_ns0000"] = m_ns.group(1) if m_ns else ""

        root = ET.fromstring(xml_txt)
        probed_ok = True
        has_ricoh_dir = False
        has_psk_duplex = False
        has_ef_duplex = False

        for feat in root.iter():
            fname = feat.attrib.get("name", "")
            opts = {ch.attrib.get("name", "") for ch in feat if ch.tag.endswith("Option")}

            if fname == "psk:JobDuplexAllDocumentsContiguously" and len(opts) > 1:
                has_psk_duplex = True
            elif fname == "ns0000:JobDuplexAllDocumentsDirection" and len(opts) > 1:
                has_ricoh_dir = True
            elif fname == "ns0000:DocumentEFDuplex" and len(opts) > 1:
                has_ef_duplex = True
            elif fname == "ns0000:DocumentEFDrvOrientation":
                res["pt_has_ef_orient"] = True
            elif fname == "ns0000:DocumentEFColorMode":
                res["pt_has_ef_color"] = True
            elif fname in ("psk:JobStapleAllDocuments", "psk:DocumentStaple") and not res["staple_supported"]:
                avail = [k for k, v in _PSK_STAPLE_MAP.items() if v in opts]
                if len(avail) > 1:
                    res["staple_supported"] = True
                    res["staple_schema"] = "psk"
                    res["staple_feature"] = fname
                    res["staple_options"] = avail
            elif fname == "ns0000:DocumentEFStapler" and not res["staple_supported"]:
                avail = [k for k, v in _EF_STAPLE_MAP.items() if v in opts]
                if len(avail) > 1:
                    res["staple_supported"] = True
                    res["staple_schema"] = "ef"
                    res["staple_feature"] = fname
                    res["staple_options"] = avail

        if has_ef_duplex:
            res["pt_duplex_schema"] = "ef"
            res["pt_duplex_supported"] = True
        elif has_psk_duplex and has_ricoh_dir:
            res["pt_duplex_schema"] = "ricoh"
            res["pt_duplex_supported"] = True
        elif has_psk_duplex:
            res["pt_duplex_schema"] = "psk"
            res["pt_duplex_supported"] = True
    except Exception:
        pass
    finally:
        if hpt.value:
            try:
                _prntvpt.PTCloseProvider(hpt)
            except Exception:
                pass

    if probed_ok:
        _PT_CAPS_CACHE[printer_name] = res
    return res


def _get_raw_driver_devmode(printer_name: str) -> bytes | None:
    """Read raw full-size DEVMODEW bytes (public + private dmDriverExtra) from Windows printer driver."""
    h = None
    try:
        h = win32print.OpenPrinter(printer_name)
        sz = _winspool.DocumentPropertiesW(0, int(h), printer_name, None, None, 0)
        if sz <= 0:
            return None
        buf = ctypes.create_string_buffer(sz)
        rc = _winspool.DocumentPropertiesW(0, int(h), printer_name, buf, None, 2)  # DM_OUT_BUFFER=2
        if rc == 1:
            return bytes(buf.raw)
    except Exception:
        return None
    finally:
        if h is not None:
            try:
                win32print.ClosePrinter(h)
            except Exception:
                pass
    return None


def _parse_devmode_to_app_settings(printer_name: str, raw_dm: bytes, caps: dict[str, Any]) -> dict[str, Any]:
    """Decode raw DEVMODEW + PrintTicket XML into clean App settings dict (for two-way Printer -> App sync)."""
    parsed: dict[str, Any] = {}
    if not raw_dm or len(raw_dm) < 100:
        return parsed

    cache_key = (printer_name, bool(caps.get("color_supported", False)), hashlib.md5(raw_dm).digest())
    with _DM_CACHE_LOCK:
        cached = _DEVMODE_PARSE_CACHE.get(cache_key)
    if cached is not None:
        return dict(cached)

    # 1. Read standard DEVMODEW public fields
    dm_fields = struct.unpack_from("<I", raw_dm, 72)[0]
    dm_orient = struct.unpack_from("<h", raw_dm, 76)[0]
    dm_paper = struct.unpack_from("<h", raw_dm, 78)[0]
    dm_copies = struct.unpack_from("<h", raw_dm, 86)[0]
    dm_source = struct.unpack_from("<h", raw_dm, 88)[0]
    dm_color = struct.unpack_from("<h", raw_dm, 92)[0]
    dm_duplex = struct.unpack_from("<h", raw_dm, 94)[0]

    if dm_fields & win32con.DM_COPIES and 1 <= dm_copies <= 999:
        parsed["copies"] = int(dm_copies)
    if dm_fields & win32con.DM_ORIENTATION:
        parsed["orientation"] = "landscape" if dm_orient == win32con.DMORIENT_LANDSCAPE else "auto"
    if dm_fields & win32con.DM_PAPERSIZE:
        # If user chose a special driver size (e.g. SRA3, B4, Tabloid, Custom) not in the simple dropdown,
        # keep paper_size="auto" so BatchPrint NEVER forces it back to A4!
        parsed["paper_size"] = _DMPAPER_TO_KEY.get(dm_paper, "auto")
    if dm_fields & win32con.DM_DEFAULTSOURCE:
        for b in caps.get("bins", []):
            if b["id"] == dm_source:
                parsed["tray"] = b["name"]
                break
    if dm_fields & win32con.DM_COLOR:
        parsed["color_mode"] = "bw" if dm_color == win32con.DMCOLOR_MONOCHROME else "auto"
    if dm_fields & win32con.DM_DUPLEX:
        if dm_duplex == win32con.DMDUP_VERTICAL:
            parsed["two_sided"] = "long_edge"
        elif dm_duplex == win32con.DMDUP_HORIZONTAL:
            parsed["two_sided"] = "short_edge"
        elif dm_duplex == win32con.DMDUP_SIMPLEX:
            parsed["two_sided"] = "one_sided"

    # 2. Decode OEM Private DEVMODE via PTConvertDevModeToPrintTicket (authoritative for RICOH & Canon Fiery!)
    hpt = ctypes.c_void_p()
    try:
        if _prntvpt.PTOpenProvider(printer_name, 1, ctypes.byref(hpt)) == 0:
            buf = ctypes.create_string_buffer(raw_dm)
            tstream = ctypes.c_void_p()
            _ole32.CreateStreamOnHGlobal(None, True, ctypes.byref(tstream))
            if _prntvpt.PTConvertDevModeToPrintTicket(hpt, len(raw_dm), buf, 2, tstream) == 0:
                xml_txt = _stream_to_str(tstream)
                root = ET.fromstring(xml_txt)
                for feat in root.iter():
                    fname = feat.attrib.get("name", "")
                    if fname == "psk:JobNUpAllDocumentsContiguously":
                        for sp in feat.iter():
                            if sp.tag.endswith("ScoredProperty") and sp.attrib.get("name") == "psk:PagesPerSheet":
                                val_el = next((v for v in sp if v.tag.endswith("Value") and v.text), None)
                                if val_el is not None:
                                    try:
                                        parsed["driver_nup"] = max(1, int(val_el.text.strip()))
                                    except ValueError:
                                        pass
                                break
                        continue

                    opt = next((c.attrib.get("name", "") for c in feat if c.tag.endswith("Option")), "")
                    if not opt:
                        continue

                    # Canon Fiery N-up / PPT Slide / Booklet + RICOH Booklet detection
                    if fname == "ns0000:DocumentEFNUpOption":
                        m_nup = re.search(r"_(\d+)", opt)
                        if m_nup:
                            parsed["driver_nup"] = max(1, int(m_nup.group(1)))
                        continue
                    elif fname == "ns0000:DocumentEFPPTSlide":
                        if opt.endswith(":True") or opt.endswith(":On"):
                            parsed["driver_ppt_slide"] = True
                        continue
                    elif fname == "ns0000:JobBooklet":
                        if opt.endswith(":Booklet"):
                            parsed["driver_booklet"] = True
                        continue
                    elif fname == "ns0000:DocumentEFRIPBooklet":
                        if not (opt.endswith(":False") or opt.endswith(":Off") or opt.endswith(":None")):
                            parsed["driver_booklet"] = True
                        continue

                    # Duplex (RICOH + Standard + Canon Fiery)
                    if fname == "ns0000:DocumentEFDuplex":
                        if opt.endswith(":False") or opt.endswith(":Off"):
                            parsed["two_sided"] = "one_sided"
                        elif "LongEdge" in opt:
                            parsed["two_sided"] = "long_edge"
                        elif "ShortEdge" in opt:
                            parsed["two_sided"] = "short_edge"
                    elif fname == "psk:JobDuplexAllDocumentsContiguously":
                        if "OneSided" in opt:
                            parsed["two_sided"] = "one_sided"
                        elif "TwoSidedLongEdge" in opt:
                            parsed["two_sided"] = "long_edge"
                        elif "TwoSidedShortEdge" in opt:
                            parsed["two_sided"] = "short_edge"

                    # Staple (RICOH + Canon Fiery — also record unrecognized non-off driver options like 1LowLeftS / StapleFree!)
                    elif fname in ("psk:JobStapleAllDocuments", "psk:DocumentStaple"):
                        if opt in _PSK_STAPLE_REV:
                            parsed["staple"] = _PSK_STAPLE_REV[opt]
                        opt_tail = opt.split(":")[-1].strip().lower()
                        if opt_tail and opt_tail not in ("none", "false", "off", "no"):
                            parsed["driver_staple_raw"] = opt
                    elif fname == "ns0000:DocumentEFStapler":
                        if opt in _EF_STAPLE_REV:
                            parsed["staple"] = _EF_STAPLE_REV[opt]
                        opt_tail = opt.split(":")[-1].strip().lower()
                        if opt_tail and opt_tail not in ("none", "false", "off", "no"):
                            parsed["driver_staple_raw"] = opt

                    # Color (Standard + Canon Fiery DocumentEFColorMode)
                    elif fname == "psk:PageOutputColor":
                        parsed["color_mode"] = "bw" if "Monochrome" in opt else "auto"
                    elif fname == "ns0000:DocumentEFColorMode":
                        parsed["color_mode"] = "bw" if "Grayscale" in opt else "auto"

                    # Orientation: NEVER let a driver's default "Portrait" overwrite BatchPrint's smart "auto" orientation!
                    # (Otherwise syncing tray/duplex/color from Canon/RICOH locks every landscape file to Portrait!)
                    elif fname == "psk:PageOrientation":
                        if "Landscape" in opt:
                            parsed["orientation"] = "landscape"
                        elif "Portrait" in opt:
                            parsed["orientation"] = "auto"

                    # Paper Size (preserve "auto" for special sizes like SRA3/Custom so driver keeps exact size!)
                    elif fname == "psk:PageMediaSize":
                        matched_pk = None
                        for pk, psk_name in _PAPER_KEY_TO_PSK.items():
                            if opt == psk_name or opt.endswith(":" + pk.upper()):
                                matched_pk = pk
                                break
                        parsed["paper_size"] = matched_pk if matched_pk else "auto"

                    # Media Type (Canon Fiery Heavy1..7 / Coated / Glossy or RICOH Thick/Plain)
                    elif fname in ("ns0000:DocumentEFMediaType", "psk:PageMediaType"):
                        parsed["media_type"] = opt.split(":")[-1]

                    # Input Bin / Tray (fallback when public dmDefaultSource wasn't matched)
                    elif fname == "psk:JobInputBin" and "tray" not in parsed:
                        opt_clean = opt.split(":")[-1].lower()
                        for b in caps.get("bins", []):
                            b_low = b["name"].lower().replace(" ", "")
                            if opt_clean == b_low or (opt_clean == "manualfeed" and ("bypass" in b_low or "manual" in b_low)) or (opt_clean in ("auto", "autoselect") and "auto" in b_low):
                                parsed["tray"] = b["name"]
                                break
    except Exception:
        pass
    finally:
        if hpt.value:
            try:
                _prntvpt.PTCloseProvider(hpt)
            except Exception:
                pass

    # Never let a monochrome-only printer (e.g. RICOH Pro 8310S) poison global color_mode to "bw"
    # so routing a file to a Color printer (e.g. Canon iPR Svr P400) always defaults to COLOR!
    if not caps.get("color_supported", False):
        parsed["color_mode"] = "auto"

    with _DM_CACHE_LOCK:
        if len(_DEVMODE_PARSE_CACHE) >= 128:
            _DEVMODE_PARSE_CACHE.clear()
        _DEVMODE_PARSE_CACHE[cache_key] = dict(parsed)
    return parsed


def read_printer_driver_settings(printer_name: str) -> dict[str, Any]:
    """Read live current settings directly from the Windows printer driver (or persisted synced DEVMODE)."""
    caps = get_printer_capabilities(printer_name, include_pt=True)
    raw = _load_synced_devmode(printer_name) or _get_raw_driver_devmode(printer_name)
    if not raw:
        return {}
    return _parse_devmode_to_app_settings(printer_name, raw, caps)


def get_printer_capabilities(printer_name: str, include_pt: bool = True) -> dict[str, Any]:
    """Query live status, trays/bins, paper sizes, hardware duplex (incl. Canon Fiery!), color, and stapler."""
    caps: dict[str, Any] = {
        "name": printer_name,
        "driver": "",
        "port": "",
        "status": "Ready",
        "status_level": "ready",
        "jobs": 0,
        "duplex_supported": False,
        "color_supported": True,
        "max_copies": 1,
        "staple_supported": False,
        "staple_schema": "none",
        "staple_feature": "",
        "staple_options": ["none"],
        "pt_ns0000": "",
        "pt_duplex_schema": "none",
        "pt_has_ef_orient": False,
        "pt_has_ef_color": False,
        "has_custom_devmode": _load_synced_devmode(printer_name) is not None,
        "bins": [],
        "papers": [],
    }
    h = None
    try:
        h = win32print.OpenPrinter(printer_name)
        info = win32print.GetPrinter(h, 2)
        port = info.get("pPortName") or ""
        caps["driver"] = info.get("pDriverName") or ""
        caps["port"] = port
        caps["jobs"] = int(info.get("cJobs") or 0)
        st, lvl = _decode_status(int(info.get("Status") or 0), int(info.get("Attributes") or 0))
        caps["status"] = st
        caps["status_level"] = lvl

        try:
            duplex = win32print.DeviceCapabilities(printer_name, port, win32con.DC_DUPLEX)
            caps["duplex_supported"] = bool(duplex and duplex > 0)
        except Exception:
            pass

        try:
            color = win32print.DeviceCapabilities(printer_name, port, win32con.DC_COLORDEVICE)
            caps["color_supported"] = bool(color and color > 0)
        except Exception:
            pass

        try:
            mc = int(win32print.DeviceCapabilities(printer_name, port, win32con.DC_COPIES) or 1)
            caps["max_copies"] = max(1, mc)
        except Exception:
            pass

        try:
            bin_names = win32print.DeviceCapabilities(printer_name, port, win32con.DC_BINNAMES) or []
            bin_ids = win32print.DeviceCapabilities(printer_name, port, win32con.DC_BINS) or []
            seen: set[str] = set()
            bins: list[dict[str, Any]] = []
            for idx, bname in enumerate(bin_names):
                clean = str(bname).strip("\x00 ").strip()
                if not clean or clean in seen:
                    continue
                seen.add(clean)
                bid = int(bin_ids[idx]) if idx < len(bin_ids) else 0
                bins.append({"id": bid, "name": clean})
            caps["bins"] = bins
        except Exception:
            pass

        try:
            paper_names = win32print.DeviceCapabilities(printer_name, port, win32con.DC_PAPERNAMES) or []
            paper_ids = win32print.DeviceCapabilities(printer_name, port, win32con.DC_PAPERS) or []
            seen_p: set[str] = set()
            papers: list[dict[str, Any]] = []
            for idx, pname in enumerate(paper_names):
                clean = str(pname).strip("\x00 ").strip()
                if not clean or clean in seen_p:
                    continue
                seen_p.add(clean)
                pid = int(paper_ids[idx]) if idx < len(paper_ids) else 0
                papers.append({"id": pid, "name": clean})
            caps["papers"] = papers[:40]
        except Exception:
            pass

        if include_pt:
            pt_caps = _probe_printticket_capabilities(printer_name)
            caps.update(pt_caps)
            # Canon Fiery PS reports DC_DUPLEX=0 even though it has real hardware duplex via DocumentEFDuplex!
            if pt_caps.get("pt_duplex_supported"):
                caps["duplex_supported"] = True
    except Exception as exc:
        caps["status"] = "Unavailable"
        caps["status_level"] = "error"
        caps["error"] = str(exc)
    finally:
        if h is not None:
            try:
                win32print.ClosePrinter(h)
            except Exception:
                pass
    return caps


def list_printers() -> dict[str, Any]:
    """Return all installed Windows printers with their live capabilities and default name."""
    try:
        default_name = win32print.GetDefaultPrinter()
    except Exception:
        default_name = ""

    raw = win32print.EnumPrinters(win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS)
    printers: list[dict[str, Any]] = []
    for _flags, _desc, name, _comment in raw:
        caps = get_printer_capabilities(name, include_pt=True)
        caps["is_default"] = (name == default_name)
        printers.append(caps)

    printers.sort(key=lambda p: (not p["is_default"], p["name"].lower()))
    return {"default": default_name or (printers[0]["name"] if printers else ""), "printers": printers}


def build_synced_devmode_bytes(
    printer_name: str,
    eff: dict[str, Any],
    caps: dict[str, Any],
    first_page_landscape: bool = False,
    force_simplex: bool = False,
    for_dialog_copies: int | None = None,
    base_dm_override: bytes | None = None,
    hardware_copies: int | None = None,
) -> bytes | None:
    """Build an authoritative full DEVMODEW buffer that preserves 100% of Canon Fiery & RICOH private
    driver settings (Heavy Cardstock / 300gsm / Coated / Paper Catalog / Fuser Heat / ColorWise / Bypass Tray).

    1. Direct zero-loss binary pass-through when Duplex/Staple/EF-Color already match `base_dm` (0 private bytes lost!).
    2. Properly rewound COM `IStream` PrintTicket merge (`PTMergeAndValidatePrintTicket` -> `PTConvertPrintTicketToDevMode`)
       ONLY when a private OEM feature (Duplex/Staple/EF-Color) was changed in BatchPrint, followed by
       `DocumentPropertiesW(DM_IN_BUFFER | DM_OUT_BUFFER)` reconciliation!
    """
    if base_dm_override and len(base_dm_override) >= 220:
        base_dm = base_dm_override
    else:
        base_dm = _load_synced_devmode(printer_name) or _get_raw_driver_devmode(printer_name)
    base_parsed = _parse_devmode_to_app_settings(printer_name, base_dm, caps) if base_dm else {}

    two_sided = str(eff.get("two_sided", "one_sided") or "one_sided").lower()
    effective_two_sided = "one_sided" if force_simplex or two_sided == "manual" else two_sided
    staple = str(eff.get("staple", "none") or "none").lower()
    orient = str(eff.get("orientation", "auto") or "auto").lower()
    is_land = (orient == "landscape") or (orient == "auto" and first_page_landscape)
    paper_size = str(eff.get("paper_size", "auto") or "auto").lower()
    tray_name = str(eff.get("tray", "") or "").strip()
    color_mode = str(eff.get("color_mode", "auto") or "auto").lower()
    if for_dialog_copies is not None:
        copies_val = for_dialog_copies
    elif hardware_copies is not None:
        copies_val = hardware_copies
    else:
        copies_val = 1

    base_is_bw = base_parsed.get("color_mode") == "bw"
    if not base_is_bw and base_dm and len(base_dm) >= 94:
        try:
            bf = struct.unpack_from("<I", base_dm, 72)[0]
            bc = struct.unpack_from("<h", base_dm, 92)[0]
            if (bf & win32con.DM_COLOR) and bc == win32con.DMCOLOR_MONOCHROME:
                base_is_bw = True
        except Exception:
            pass
    want_bw = (color_mode == "bw") or (color_mode == "auto" and base_is_bw and caps.get("color_supported", True))

    base_two_sided = str(base_parsed.get("two_sided", "one_sided") or "one_sided").lower()
    base_staple = str(base_parsed.get("staple", "none") or "none").lower()
    base_driver_staple_raw = str(base_parsed.get("driver_staple_raw", "") or "")
    # If the user requested stapling but cached caps missed stapler detection (e.g. brief offline startup), probe fresh once.
    if staple != "none" and not caps.get("staple_supported"):
        _PT_CAPS_CACHE.pop(printer_name, None)
        fresh_pt = _probe_printticket_capabilities(printer_name)
        if fresh_pt.get("staple_supported"):
            caps = dict(caps)
            caps.update(fresh_pt)
    # Preserve Canon-specific stapler modes chosen in Printer Preferences (e.g. 1LowLeftS, 2Low, StapleFree)
    # when the App dropdown only shows "none" because those modes are not in the 6-item UI list.
    preserve_unmapped_driver_staple = bool(base_driver_staple_raw) and (staple == "none") and (base_staple == "none")
    base_paper = str(base_parsed.get("paper_size", "auto") or "auto").lower()
    base_tray = str(base_parsed.get("tray", "") or "").strip()
    base_dm_orient = struct.unpack_from("<h", base_dm, 76)[0] if (base_dm and len(base_dm) >= 78) else win32con.DMORIENT_PORTRAIT
    want_dm_orient = win32con.DMORIENT_LANDSCAPE if is_land else win32con.DMORIENT_PORTRAIT

    dup_changed = effective_two_sided != base_two_sided
    staple_changed = bool(caps.get("staple_supported")) and (not preserve_unmapped_driver_staple) and (staple != base_staple)
    ef_color_changed = bool(caps.get("pt_has_ef_color")) and (want_bw != base_is_bw)
    # BatchPrint's prepare_printable_pdf ALREADY handles Pages-Per-Sheet (N-up).
    # If the printer driver DEVMODE has N-up (2-in-1 / 4-in-1 Slides) or PPT Slide mode stuck ON,
    # force it back to 1-up when printing so BatchPrint's `Pages per sheet = 1` is ALWAYS respected (and never double-N-ups)!
    base_driver_nup = int(base_parsed.get("driver_nup", 1) or 1)
    base_ppt_slide = bool(base_parsed.get("driver_ppt_slide", False))
    driver_nup_stuck = (for_dialog_copies is None) and (base_driver_nup > 1 or base_ppt_slide)

    # ── PATH 1: ZERO-LOSS DIRECT BINARY DEVMODE (Preserves 100% of Canon Fiery 23KB Heavy Cardstock / Paper Catalog / Fuser!) ──
    if base_dm and len(base_dm) >= 220 and not (dup_changed or staple_changed or ef_color_changed or driver_nup_stuck):
        raw = bytearray(base_dm)
        dm_fields = struct.unpack_from("<I", raw, 72)[0]
        public_changed = False

        want_copies = max(1, min(999, int(copies_val)))
        cur_copies = struct.unpack_from("<h", raw, 86)[0]
        if want_copies != cur_copies:
            struct.pack_into("<h", raw, 86, want_copies)
            dm_fields |= win32con.DM_COPIES
            public_changed = True
        if want_copies > 1 and len(raw) >= 102:
            cur_collate = struct.unpack_from("<h", raw, 100)[0]
            if cur_collate != win32con.DMCOLLATE_TRUE:
                struct.pack_into("<h", raw, 100, win32con.DMCOLLATE_TRUE)
                dm_fields |= win32con.DM_COLLATE
                public_changed = True

        if want_dm_orient != base_dm_orient:
            struct.pack_into("<h", raw, 76, want_dm_orient)
            dm_fields |= win32con.DM_ORIENTATION
            public_changed = True

        if paper_size in PAPER_NAME_TO_DMPAPER and paper_size != base_paper:
            struct.pack_into("<h", raw, 78, int(PAPER_NAME_TO_DMPAPER[paper_size]))
            dm_fields |= win32con.DM_PAPERSIZE
            public_changed = True

        if tray_name and tray_name.lower() != base_tray.lower():
            t_low = tray_name.lower()
            for b in caps.get("bins", []):
                if b["name"].lower() == t_low and b["id"]:
                    struct.pack_into("<h", raw, 88, int(b["id"]))
                    dm_fields |= win32con.DM_DEFAULTSOURCE
                    public_changed = True
                    break

        if want_bw and not base_is_bw:
            struct.pack_into("<h", raw, 92, win32con.DMCOLOR_MONOCHROME)
            dm_fields |= win32con.DM_COLOR
            public_changed = True
        elif (not want_bw) and base_is_bw and caps.get("color_supported", True):
            struct.pack_into("<h", raw, 92, win32con.DMCOLOR_COLOR)
            dm_fields |= win32con.DM_COLOR
            public_changed = True

        if not public_changed:
            # 0 bytes changed: return VERBATIM so Canon Fiery's 2,735-byte private Job Properties block is NEVER touched!
            return bytes(raw)

        struct.pack_into("<I", raw, 72, dm_fields)
        # CRITICAL: Canon Fiery PSCRIPT5 drivers WIPE 2,735 bytes of private UI Job Properties (bytes 992..3727:
        # Heavy7 / ManualFeed / BestQuality / EFPureBlack) if DocumentPropertiesW(DM_IN_BUFFER|DM_OUT_BUFFER) is called!
        # Only reconcile non-Fiery drivers when paper/tray changed; CreateDCW already honors public dmOrientation/dmCopies natively!
        if is_fiery_ps_printer(printer_name, caps):
            return bytes(raw)
        return _reconcile_devmode_with_driver(printer_name, bytes(raw))

    # ── PATH 2: PROPERLY REWOUND PRINTTICKET MERGE (when Duplex, Staple, or Canon Fiery Color changed in BatchPrint!) ──
    hpt = ctypes.c_void_p()
    dm_ptr = ctypes.c_void_p()
    try:
        if _prntvpt.PTOpenProvider(printer_name, 1, ctypes.byref(hpt)) != 0:
            return _reconcile_devmode_with_driver(printer_name, base_dm) if base_dm else None

        base_ticket_stream = None
        has_base = False
        if base_dm:
            tmp_st = ctypes.c_void_p()
            _ole32.CreateStreamOnHGlobal(None, True, ctypes.byref(tmp_st))
            dm_buf = ctypes.create_string_buffer(base_dm)
            if _prntvpt.PTConvertDevModeToPrintTicket(hpt, len(base_dm), dm_buf, 2, tmp_st) == 0:
                bxml = _stream_to_str(tmp_st)
                if bxml and "<psf:PrintTicket" in bxml:
                    # CRITICAL: PTConvertDevModeToPrintTicket leaves IStream at EOF!
                    # Create a fresh stream at byte 0 so PTMergeAndValidatePrintTicket actually reads base_dm!
                    base_ticket_stream = _str_to_stream(bxml)
                    has_base = True
                    if "psk:Monochrome" in bxml or "ns0000:Grayscale" in bxml:
                        base_is_bw = True
                        want_bw = (color_mode == "bw") or (color_mode == "auto" and base_is_bw and caps.get("color_supported", True))

        # Build delta PrintTicket XML ONLY for the features that need to be set (preserving MediaType, PaperCatalog, Tray, etc.!)
        features: list[str] = []

        # 1. DUPLEX
        dup_schema = caps.get("pt_duplex_schema", "none")
        if dup_schema == "ricoh":
            if effective_two_sided == "long_edge":
                features.append('<psf:Feature name="psk:JobDuplexAllDocumentsContiguously"><psf:Option name="psk:TwoSidedLongEdge"/></psf:Feature>')
                features.append('<psf:Feature name="ns0000:JobDuplexAllDocumentsDirection"><psf:Option name="ns0000:LongEdgeLeftOrTop"/></psf:Feature>')
            elif effective_two_sided == "short_edge":
                features.append('<psf:Feature name="psk:JobDuplexAllDocumentsContiguously"><psf:Option name="psk:TwoSidedShortEdge"/></psf:Feature>')
                features.append('<psf:Feature name="ns0000:JobDuplexAllDocumentsDirection"><psf:Option name="ns0000:ShortEdgeTopOrLeft"/></psf:Feature>')
            else:
                features.append('<psf:Feature name="psk:JobDuplexAllDocumentsContiguously"><psf:Option name="psk:OneSided"/></psf:Feature>')
                features.append('<psf:Feature name="ns0000:JobDuplexAllDocumentsDirection"><psf:Option name="ns0000:Off"/></psf:Feature>')
        elif dup_schema == "ef":
            # Canon Fiery PPD forbids *EFDuplex False with *EFStapler Stitch; auto-enable ShortEdge for saddle stitch.
            ef_dup = effective_two_sided
            if staple == "saddle" and ef_dup == "one_sided":
                ef_dup = "short_edge"
            if ef_dup == "long_edge":
                features.append('<psf:Feature name="ns0000:DocumentEFDuplex"><psf:Option name="ns0000:LongEdge"/></psf:Feature>')
            elif ef_dup == "short_edge":
                features.append('<psf:Feature name="ns0000:DocumentEFDuplex"><psf:Option name="ns0000:ShortEdge"/></psf:Feature>')
            else:
                features.append('<psf:Feature name="ns0000:DocumentEFDuplex"><psf:Option name="ns0000:False"/></psf:Feature>')
        elif dup_schema == "psk":
            if effective_two_sided == "long_edge":
                features.append('<psf:Feature name="psk:JobDuplexAllDocumentsContiguously"><psf:Option name="psk:TwoSidedLongEdge"/></psf:Feature>')
            elif effective_two_sided == "short_edge":
                features.append('<psf:Feature name="psk:JobDuplexAllDocumentsContiguously"><psf:Option name="psk:TwoSidedShortEdge"/></psf:Feature>')
            else:
                features.append('<psf:Feature name="psk:JobDuplexAllDocumentsContiguously"><psf:Option name="psk:OneSided"/></psf:Feature>')

        # 2. STAPLE
        if caps.get("staple_supported") and not preserve_unmapped_driver_staple:
            s_schema = caps.get("staple_schema", "none")
            s_feat = caps.get("staple_feature", "")
            s_map = _PSK_STAPLE_MAP if s_schema == "psk" else _EF_STAPLE_MAP
            s_opt = s_map.get(staple, s_map["none"])
            if s_feat and s_opt:
                features.append(f'<psf:Feature name="{s_feat}"><psf:Option name="{s_opt}"/></psf:Feature>')
                if s_schema == "ef" and staple != "none":
                    # Canon Fiery requires collated sorting (not Group) for stapled sets
                    if str(eff.get("collation", "sets") or "sets").lower() != "pages":
                        features.append('<psf:Feature name="ns0000:DocumentEFSort"><psf:Option name="ns0000:Collate"/></psf:Feature>')
                    if staple == "saddle":
                        # Canon Fiery PPD requires *EFFold Crease (Saddle fold) whenever *EFStapler Stitch is selected
                        features.append('<psf:Feature name="ns0000:DocumentEFFold"><psf:Option name="ns0000:Crease"/></psf:Feature>')

        # 3. ORIENTATION
        orient_opt = "psk:Landscape" if is_land else "psk:Portrait"
        features.append(f'<psf:Feature name="psk:PageOrientation"><psf:Option name="{orient_opt}"/></psf:Feature>')
        if caps.get("pt_has_ef_orient"):
            ef_o = "ns0000:Landscape" if is_land else "ns0000:Portrait"
            features.append(f'<psf:Feature name="ns0000:DocumentEFDrvOrientation"><psf:Option name="{ef_o}"/></psf:Feature>')

        # 4. COLOR MODE
        if want_bw:
            features.append('<psf:Feature name="psk:PageOutputColor"><psf:Option name="psk:Monochrome"/></psf:Feature>')
            if caps.get("pt_has_ef_color"):
                features.append('<psf:Feature name="ns0000:DocumentEFColorMode"><psf:Option name="ns0000:Grayscale"/></psf:Feature>')
        elif caps.get("color_supported", True):
            features.append('<psf:Feature name="psk:PageOutputColor"><psf:Option name="psk:Color"/></psf:Feature>')
            if caps.get("pt_has_ef_color"):
                features.append('<psf:Feature name="ns0000:DocumentEFColorMode"><psf:Option name="ns0000:CMYK"/></psf:Feature>')

        # 5. PAPER SIZE (only when explicitly changed from driver base, so SRA3/Custom/Paper Catalog stays untouched!)
        if paper_size in _PAPER_KEY_TO_PSK and (not has_base or paper_size != base_paper):
            features.append(f'<psf:Feature name="psk:PageMediaSize"><psf:Option name="{_PAPER_KEY_TO_PSK[paper_size]}"/></psf:Feature>')

        # 6. DRIVER N-UP / SLIDES RESET (BatchPrint's prepare_printable_pdf ALREADY performs N-up!
        # Always force driver N-up back to 1-up when stuck > 1 on RICOH or Canon Fiery so files never secretly print as slides!)
        if driver_nup_stuck:
            if dup_schema == "ricoh":
                features.append(
                    '<psf:Feature name="psk:JobNUpAllDocumentsContiguously">'
                    '<psf:Option><psf:ScoredProperty name="psk:PagesPerSheet"><psf:Value xsi:type="xsd:integer">1</psf:Value></psf:ScoredProperty></psf:Option>'
                    '<psf:Feature name="psk:PresentationDirection"><psf:Option name="ns0000:None"/></psf:Feature>'
                    '</psf:Feature>'
                )
            else:
                features.append(
                    '<psf:Feature name="psk:JobNUpAllDocumentsContiguously">'
                    '<psf:Option><psf:ScoredProperty name="psk:PagesPerSheet"><psf:Value xsi:type="xsd:integer">1</psf:Value></psf:ScoredProperty></psf:Option>'
                    '</psf:Feature>'
                )
            if dup_schema == "ef" or caps.get("pt_has_ef_orient"):
                features.append('<psf:Feature name="ns0000:DocumentEFNUpOption"><psf:Option name="ns0000:_1UP"/></psf:Feature>')
                if base_ppt_slide:
                    features.append('<psf:Feature name="ns0000:DocumentEFPPTSlide"><psf:Option name="ns0000:False"/></psf:Feature>')

        ns_uri = caps.get("pt_ns0000", "")
        ns_decl = f'xmlns:ns0000="{ns_uri}"' if ns_uri else ""
        delta_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<psf:PrintTicket xmlns:psf="http://schemas.microsoft.com/windows/2003/08/printing/printschemaframework" '
            'xmlns:psk="http://schemas.microsoft.com/windows/2003/08/printing/printschemakeywords" '
            'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
            'xmlns:xsd="http://www.w3.org/2001/XMLSchema" '
            f'{ns_decl} version="1">'
            + "".join(features)
            + "</psf:PrintTicket>"
        )
        delta_stream = _str_to_stream(delta_xml)

        # Merge delta into rewound base ticket so MediaType (Heavy Cardstock!), PaperCatalog, Tray, Punch, Fold stay 100% intact!
        final_stream = delta_stream
        if has_base and base_ticket_stream is not None:
            merged_stream = ctypes.c_void_p()
            _ole32.CreateStreamOnHGlobal(None, True, ctypes.byref(merged_stream))
            err_m = ctypes.c_void_p()
            hr_m = _prntvpt.PTMergeAndValidatePrintTicket(
                hpt, base_ticket_stream, delta_stream, 2, merged_stream, ctypes.byref(err_m)
            )
            if hr_m >= 0:  # S_OK or S_PT_NO_CONFLICT (0x40001) or S_PT_CONFLICT_RESOLVED (0x40002)
                merged_xml = _stream_to_str(merged_stream)
                if merged_xml and "<psf:PrintTicket" in merged_xml:
                    # CRITICAL: Rewind merged_stream to byte 0 before PTConvertPrintTicketToDevMode!
                    final_stream = _str_to_stream(merged_xml)

        dm_size = wt.ULONG(0)
        err = ctypes.c_void_p()
        hr = _prntvpt.PTConvertPrintTicketToDevMode(
            hpt, final_stream, 0, 2, ctypes.byref(dm_size), ctypes.byref(dm_ptr), ctypes.byref(err)
        )
        if hr != 0 or not dm_ptr.value or dm_size.value < 220:
            return _reconcile_devmode_with_driver(printer_name, base_dm) if base_dm else None

        raw = bytearray(ctypes.string_at(dm_ptr.value, dm_size.value))
        dm_fields = struct.unpack_from("<I", raw, 72)[0]

        struct.pack_into("<h", raw, 76, want_dm_orient)
        dm_fields |= win32con.DM_ORIENTATION

        want_copies_p2 = max(1, min(999, int(copies_val)))
        struct.pack_into("<h", raw, 86, want_copies_p2)
        dm_fields |= win32con.DM_COPIES
        if want_copies_p2 > 1 and len(raw) >= 102:
            struct.pack_into("<h", raw, 100, win32con.DMCOLLATE_TRUE)
            dm_fields |= win32con.DM_COLLATE

        if effective_two_sided == "long_edge":
            struct.pack_into("<h", raw, 94, win32con.DMDUP_VERTICAL)
        elif effective_two_sided == "short_edge":
            struct.pack_into("<h", raw, 94, win32con.DMDUP_HORIZONTAL)
        else:
            struct.pack_into("<h", raw, 94, win32con.DMDUP_SIMPLEX)
        dm_fields |= win32con.DM_DUPLEX

        if want_bw:
            struct.pack_into("<h", raw, 92, win32con.DMCOLOR_MONOCHROME)
            dm_fields |= win32con.DM_COLOR
        elif caps.get("color_supported", True):
            struct.pack_into("<h", raw, 92, win32con.DMCOLOR_COLOR)
            dm_fields |= win32con.DM_COLOR

        # Only override Tray if explicitly different from the driver's base tray (preserves Bypass/ManualFeed!)
        if tray_name and tray_name.lower() != base_tray.lower():
            t_low = tray_name.lower()
            for b in caps.get("bins", []):
                if b["name"].lower() == t_low and b["id"]:
                    struct.pack_into("<h", raw, 88, int(b["id"]))
                    dm_fields |= win32con.DM_DEFAULTSOURCE
                    break

        if paper_size in PAPER_NAME_TO_DMPAPER and (not has_base or paper_size != base_paper):
            struct.pack_into("<h", raw, 78, int(PAPER_NAME_TO_DMPAPER[paper_size]))
            dm_fields |= win32con.DM_PAPERSIZE

        struct.pack_into("<I", raw, 72, dm_fields)
        if is_fiery_ps_printer(printer_name, caps):
            return bytes(raw)
        return _reconcile_devmode_with_driver(printer_name, bytes(raw))
    except Exception:
        return _reconcile_devmode_with_driver(printer_name, base_dm) if base_dm else None
    finally:
        if dm_ptr.value:
            try:
                _prntvpt.PTReleaseMemory(dm_ptr)
            except Exception:
                pass
        if hpt.value:
            try:
                _prntvpt.PTCloseProvider(hpt)
            except Exception:
                pass


def open_printer_properties_and_sync(
    printer_name: str,
    current_eff: dict[str, Any],
    parent_hwnd: int = 0,
    base_dm_override: bytes | None = None,
    save_global: bool = True,
) -> dict[str, Any]:
    """Open the native Windows Printer Preferences dialog pre-filled with App (or per-file) settings,
    then capture & sync ALL changes the user makes right back!
    When `save_global=False` (per-file mode), returns `devmode_bytes` without modifying global printer defaults."""
    if not printer_name:
        return {"ok": False, "error": "No printer selected"}

    caps = get_printer_capabilities(printer_name, include_pt=True)
    h = None
    try:
        h = win32print.OpenPrinter(printer_name)
        dm_size = _winspool.DocumentPropertiesW(parent_hwnd, int(h), printer_name, None, None, 0)
        if dm_size <= 0:
            return {"ok": False, "error": "Printer driver did not return DEVMODE size"}

        # Pre-populate input DEVMODE with current App/file settings!
        dm_in_bytes = build_synced_devmode_bytes(
            printer_name,
            current_eff,
            caps,
            first_page_landscape=(current_eff.get("orientation") == "landscape"),
            for_dialog_copies=max(1, int(current_eff.get("copies", 1) or 1)),
            base_dm_override=base_dm_override,
        )
        if not dm_in_bytes or len(dm_in_bytes) != dm_size:
            dm_in_bytes = (
                base_dm_override
                if (base_dm_override and len(base_dm_override) == dm_size)
                else _get_raw_driver_devmode(printer_name)
            )

        dm_in_buf = ctypes.create_string_buffer(dm_in_bytes, dm_size) if dm_in_bytes else None
        dm_out_buf = ctypes.create_string_buffer(dm_size)

        # DM_IN_PROMPT (4) | DM_OUT_BUFFER (2) | DM_IN_BUFFER (8) = 14
        flags = (4 | 2 | 8) if dm_in_buf is not None else (4 | 2)
        rc = _winspool.DocumentPropertiesW(parent_hwnd, int(h), printer_name, dm_out_buf, dm_in_buf, flags)
        if rc == 1:  # IDOK
            new_dm = bytes(dm_out_buf.raw)
            if save_global:
                _save_synced_devmode(printer_name, new_dm)
            synced = _parse_devmode_to_app_settings(printer_name, new_dm, caps)
            # Only overwrite app orientation or staple if user explicitly changed them inside the dialog
            try:
                if dm_in_bytes:
                    old_parsed = _parse_devmode_to_app_settings(printer_name, dm_in_bytes, caps)
                    if old_parsed.get("staple", "none") == synced.get("staple", "none") and old_parsed.get("driver_staple_raw") == synced.get("driver_staple_raw"):
                        synced.pop("staple", None)
                old_orient_dm = struct.unpack_from("<h", dm_in_bytes, 76)[0] if dm_in_bytes and len(dm_in_bytes) >= 78 else None
                new_orient_dm = struct.unpack_from("<h", new_dm, 76)[0] if len(new_dm) >= 78 else None
                if old_orient_dm is not None and new_orient_dm == old_orient_dm:
                    synced.pop("orientation", None)
                elif new_orient_dm == win32con.DMORIENT_LANDSCAPE:
                    synced["orientation"] = "landscape"
                elif new_orient_dm == win32con.DMORIENT_PORTRAIT:
                    synced["orientation"] = "portrait"
            except Exception:
                pass
            res: dict[str, Any] = {"ok": True, "accepted": True, "synced": synced}
            if not save_global:
                res["devmode_bytes"] = new_dm
            return res
        return {"ok": True, "accepted": False, "synced": {}}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    finally:
        if h is not None:
            try:
                win32print.ClosePrinter(h)
            except Exception:
                pass


def clear_synced_devmode(printer_name: str) -> None:
    _SYNCED_DEVMODES.pop(printer_name, None)
    for p in (_devmode_disk_path(printer_name), _devmode_winhash_path(printer_name)):
        try:
            if os.path.isfile(p):
                os.remove(p)
        except OSError:
            pass


def _configure_fallback_devmode(
    printer_name: str,
    eff: dict[str, Any],
    caps: dict[str, Any],
    first_page_landscape: bool,
    force_simplex: bool = False,
):
    """Fallback win32print DEVMODE for virtual printers without PrintTicket providers."""
    h = win32print.OpenPrinter(printer_name)
    try:
        info = win32print.GetPrinter(h, 2)
        devmode = info["pDevMode"]
        if devmode is None:
            devmode = win32print.DocumentProperties(0, h, printer_name, None, None, 0)

        devmode.Copies = 1
        devmode.Fields |= win32con.DM_COPIES

        orient = str(eff.get("orientation", "auto") or "auto").lower()
        if orient == "landscape" or (orient == "auto" and first_page_landscape):
            devmode.Orientation = win32con.DMORIENT_LANDSCAPE
        else:
            devmode.Orientation = win32con.DMORIENT_PORTRAIT
        devmode.Fields |= win32con.DM_ORIENTATION

        two_sided = str(eff.get("two_sided", "one_sided") or "one_sided").lower()
        if force_simplex or two_sided in ("one_sided", "manual"):
            devmode.Duplex = win32con.DMDUP_SIMPLEX
        elif two_sided == "long_edge":
            devmode.Duplex = win32con.DMDUP_VERTICAL
        elif two_sided == "short_edge":
            devmode.Duplex = win32con.DMDUP_HORIZONTAL
        devmode.Fields |= win32con.DM_DUPLEX

        color_mode = str(eff.get("color_mode", "auto") or "auto").lower()
        if color_mode == "bw":
            devmode.Color = win32con.DMCOLOR_MONOCHROME
            devmode.Fields |= win32con.DM_COLOR
        elif caps.get("color_supported", True):
            devmode.Color = win32con.DMCOLOR_COLOR
            devmode.Fields |= win32con.DM_COLOR

        tray_name = str(eff.get("tray", "") or "").strip()
        if tray_name:
            for b in caps.get("bins", []):
                if b["name"] == tray_name and b["id"]:
                    devmode.DefaultSource = int(b["id"])
                    devmode.Fields |= win32con.DM_DEFAULTSOURCE
                    break

        paper_size = str(eff.get("paper_size", "auto") or "auto").lower()
        if paper_size in PAPER_NAME_TO_DMPAPER:
            devmode.PaperSize = PAPER_NAME_TO_DMPAPER[paper_size]
            devmode.Fields |= win32con.DM_PAPERSIZE

        try:
            win32print.DocumentProperties(
                0, h, printer_name, devmode, devmode, win32con.DM_IN_BUFFER | win32con.DM_OUT_BUFFER
            )
        except Exception:
            pass
        return devmode
    finally:
        win32print.ClosePrinter(h)


def _supports_raw_multi_doc_spool(printer_name: str, caps: dict[str, Any] | None = None) -> bool:
    """True when `printer_name` is a real physical/network RAW printer (not a virtual PDF/OneNote/XPS driver)."""
    pn_low = str(printer_name or "").lower()
    if any(tok in pn_low for tok in ("microsoft print to pdf", "onenote", "xps document", "fax", "pdfcreator", "foxit")):
        return False
    h = None
    try:
        h = win32print.OpenPrinter(printer_name)
        info = win32print.GetPrinter(h, 2)
        port = str(info.get("pPortName") or "").strip().upper()
        drv = str(info.get("pDriverName") or "").strip().lower()
        dtype = str(info.get("pDatatype") or "").strip().upper()
        if port in ("PORTPROMPT:", "FILE:", "NUL:", "SHRFAX:") or port.startswith("PORTPROMPT") or port.startswith("NUL:"):
            return False
        if any(tok in drv for tok in ("microsoft print to pdf", "onenote", "xps", "fax")):
            return False
        if dtype and dtype != "RAW":
            return False
        return True
    except Exception:
        return False
    finally:
        if h is not None:
            try:
                win32print.ClosePrinter(h)
            except Exception:
                pass


def _has_finishing_boundary(
    printer_name: str,
    eff: dict[str, Any],
    raw_dm: bytes | None,
    caps: dict[str, Any],
) -> bool:
    """True when the file has hardware finishing (Staple / Punch / Fold / Booklet) that must stay isolated per file."""
    if str(eff.get("staple", "none") or "none").strip().lower() != "none":
        return True
    if not raw_dm:
        return False
    fin_key = (printer_name, hashlib.md5(raw_dm).digest())
    with _DM_CACHE_LOCK:
        fin_cached = _FINISHING_CACHE.get(fin_key)
    if fin_cached is not None:
        return fin_cached

    result = False
    try:
        parsed = _parse_devmode_to_app_settings(printer_name, raw_dm, caps)
        if str(parsed.get("staple", "none") or "none").lower() != "none":
            result = True
        elif parsed.get("driver_staple_raw"):
            result = True
        elif parsed.get("driver_booklet"):
            result = True
    except Exception:
        pass
    # Also inspect raw PrintTicket for driver-set Hole Punch or Fold (e.g. enabled inside Printer Preferences)
    if not result:
        hpt = ctypes.c_void_p()
        try:
            if _prntvpt.PTOpenProvider(printer_name, 1, ctypes.byref(hpt)) == 0:
                st = ctypes.c_void_p()
                _ole32.CreateStreamOnHGlobal(None, True, ctypes.byref(st))
                dm_buf = ctypes.create_string_buffer(raw_dm)
                if _prntvpt.PTConvertDevModeToPrintTicket(hpt, len(raw_dm), dm_buf, 2, st) == 0:
                    xml = _stream_to_str(st)
                    if xml:
                        for feat_pat in (
                            r'(?:psk|ns0000):(?:JobHolePunch|DocumentHolePunch|DocumentEFHolePunch|DocumentEFPunchEdge)',
                            r'(?:psk|ns0000):(?:JobFold|DocumentFold|DocumentEFFold|DocumentEFRIPBooklet|JobBooklet)',
                        ):
                            for m in re.finditer(
                                rf'<psf:Feature[^>]+name="{feat_pat}"[^>]*>.*?<psf:Option[^>]+name="([^"]+)"',
                                xml,
                                re.S,
                            ):
                                opt_val = m.group(1).split(":")[-1].strip().lower()
                                if opt_val and opt_val not in ("none", "false", "off", "no", "disabled", "_none"):
                                    result = True
                                    break
                            if result:
                                break
        except Exception:
            pass
        finally:
            if hpt.value:
                try:
                    _prntvpt.PTCloseProvider(hpt)
                except Exception:
                    pass
    with _DM_CACHE_LOCK:
        if len(_FINISHING_CACHE) >= 128:
            _FINISHING_CACHE.clear()
        _FINISHING_CACHE[fin_key] = result
    return result


def _is_real_gdi_dc(hdc_handle: Any) -> bool:
    if not hdc_handle:
        return False
    try:
        return int(_gdi32.GetObjectType(int(hdc_handle))) == _OBJ_DC
    except Exception:
        return False


def _dc_supports_jpeg(hdc_handle: int) -> bool:
    """True when the Win32 printer DC natively accepts 3-component RGB BI_JPEG passthrough (e.g. Canon Fiery PSCRIPT5)."""
    if not hdc_handle:
        return False
    try:
        esc_id = ctypes.c_int(_CHECKJPEGFORMAT)
        if _gdi32.ExtEscape(hdc_handle, _QUERYESCSUPPORT, 4, ctypes.byref(esc_id), 0, None) <= 0:
            return False
        probe_img = Image.new("RGB", (16, 16), (255, 255, 255))
        buf = io.BytesIO()
        probe_img.save(buf, format="JPEG", quality=88)
        jbytes = buf.getvalue()
        chk = ctypes.c_int(0)
        rc = _gdi32.ExtEscape(hdc_handle, _CHECKJPEGFORMAT, len(jbytes), jbytes, 4, ctypes.byref(chk))
        return rc > 0 and chk.value == 1
    except Exception:
        return False


def _pad_gray8_rows(raw: bytes, width: int, height: int) -> bytes:
    stride = (width + 3) & ~3
    if stride == width:
        return raw
    pad = b"\xff" * (stride - width)
    return b"".join(raw[r * width : (r + 1) * width] + pad for r in range(height))


def _draw_page_payload_to_dc(dc: Any, payload: tuple[Any, ...], draw_rect: tuple[int, int, int, int]) -> None:
    """Draw a pre-rendered page payload ('blank' | 'jpeg' | 'gray8' | 'dib') onto the Win32 Printer DC."""
    kind = payload[0]
    if kind == "blank":
        return
    h_out = dc.GetHandleOutput()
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
        rc = _gdi32.StretchDIBits(
            int(h_out), int(ox), int(oy), dw, dh, 0, 0, w, h,
            jbytes, ctypes.byref(bmi), _DIB_RGB_COLORS, _SRCCOPY,
        )
        if rc > 0:
            return
        fb_img = Image.open(io.BytesIO(jbytes)).convert("RGB")
        ImageWin.Dib(fb_img).draw(h_out, draw_rect)
        return
    if kind == "mono1":
        _, w, h, raw1 = payload
        bmi_bytes = struct.pack(
            "<IiiHHIIiiII", 40, w, -h, 1, 1, _BI_RGB, len(raw1), 0, 0, 2, 2
        ) + _MONO1_PALETTE
        rc = _gdi32.StretchDIBits(
            int(h_out), int(ox), int(oy), dw, dh, 0, 0, w, h,
            raw1, bmi_bytes, _DIB_RGB_COLORS, _SRCCOPY,
        )
        if rc > 0:
            return
        fb_img = Image.frombytes("1", (w, h), raw1).convert("RGB")
        ImageWin.Dib(fb_img).draw(h_out, draw_rect)
        return
    if kind == "gray8":
        _, w, h, padded_raw = payload
        bmi_bytes = struct.pack(
            "<IiiHHIIiiII", 40, w, -h, 1, 8, _BI_RGB, len(padded_raw), 0, 0, 256, 256
        ) + _GRAY8_PALETTE
        rc = _gdi32.StretchDIBits(
            int(h_out), int(ox), int(oy), dw, dh, 0, 0, w, h,
            padded_raw, bmi_bytes, _DIB_RGB_COLORS, _SRCCOPY,
        )
        if rc > 0:
            return
        stride = (w + 3) & ~3
        fb_img = Image.frombytes("L", (w, h), padded_raw, "raw", "L", stride, 1).convert("RGB")
        ImageWin.Dib(fb_img).draw(h_out, draw_rect)


def _send_page_sources_to_gdi(
    page_sources: list[tuple[str | fitz.Document, list[int | None]]],
    printer_name: str,
    devmode,
    job_title: str,
    dpi: int,
    grayscale: bool,
    cancel_event: threading.Event | None = None,
    output_file: str | None = None,
    raw_devmode_bytes: bytes | None = None,
    on_progress: Callable[[int, int], None] | None = None,
    progress_offset: int = 0,
    progress_total: int = 0,
) -> None:
    """Render pages from one or more PDF sources into ONE continuous Windows GDI StartDoc..EndDoc stream.
    Uses BI_JPEG passthrough (Canon Fiery), cropped 8-bit Grayscale (RICOH/B&W), multi-core bounded prefetch,
    and per-page payload caching for software-repeated copies."""
    if not page_sources or not any(seq for _, seq in page_sources):
        return

    if raw_devmode_bytes:
        buf = ctypes.create_string_buffer(raw_devmode_bytes)
        hdc = _gdi32.CreateDCW("WINSPOOL", printer_name, None, ctypes.byref(buf))
        if not hdc:
            hdc = win32gui.CreateDC("WINSPOOL", printer_name, devmode)
    else:
        hdc = win32gui.CreateDC("WINSPOOL", printer_name, devmode)

    dc = win32ui.CreateDCFromHandle(hdc)
    started_doc = False
    try:
        HORZRES = 8
        VERTRES = 10
        LOGPIXELSX = 88
        LOGPIXELSY = 90
        printable_w = max(100, dc.GetDeviceCaps(HORZRES))
        printable_h = max(100, dc.GetDeviceCaps(VERTRES))
        printer_dpi_x = max(72, dc.GetDeviceCaps(LOGPIXELSX) or dpi)
        printer_dpi_y = max(72, dc.GetDeviceCaps(LOGPIXELSY) or dpi)

        # Cap GDI bitmap rasterization at 300 DPI (4x faster on 600 DPI Canon Fiery/RICOH with identical print sharpness)
        eff_dpi = min(300, max(120, int(dpi)), max(printer_dpi_x, printer_dpi_y, 300))
        target_paper_w = printable_w * (eff_dpi / float(printer_dpi_x))
        target_paper_h = printable_h * (eff_dpi / float(printer_dpi_y))
        cs = fitz.csGRAY if grayscale else fitz.csRGB

        # Query driver JPEG support BEFORE StartDoc (matches PrintShop PDF Studio & avoids mid-job ExtEscape on PSCRIPT5)
        real_dc = _is_real_gdi_dc(hdc)
        use_jpeg_gdi = bool(real_dc and _dc_supports_jpeg(int(hdc)))
        use_gray8_gdi = bool(real_dc and (not use_jpeg_gdi) and grayscale)

        if output_file:
            dc.StartDoc(job_title, output_file)
        else:
            dc.StartDoc(job_title)
        started_doc = True

        def _render_one(doc_obj: fitz.Document, p_idx: int) -> tuple[tuple[Any, ...], tuple[int, int, int, int], int]:
            page = doc_obj[p_idx]
            pw_pt = max(1.0, float(page.rect.width))
            ph_pt = max(1.0, float(page.rect.height))
            rotate_90 = (pw_pt > ph_pt) != (printable_w > printable_h)
            eff_pt_w, eff_pt_h = (ph_pt, pw_pt) if rotate_90 else (pw_pt, ph_pt)
            # Fit directly to the target paper pixels at eff_dpi so giant posters / 72-DPI Canva PDFs
            # never blow up to 100-200 MP bitmaps in zero-copy passthrough (keeps Canon Fiery RIP instant!)
            fit_scale = min(target_paper_w / eff_pt_w, target_paper_h / eff_pt_h)
            fit_scale = max(0.05, min(fit_scale, (eff_dpi / 72.0) * 4.0))
            pix = page.get_pixmap(matrix=fitz.Matrix(fit_scale, fit_scale), colorspace=cs, alpha=False)
            w, h = pix.width, pix.height
            eff_w, eff_h = (h, w) if rotate_90 else (w, h)
            ratio = min(printable_w / max(eff_w, 1), printable_h / max(eff_h, 1))
            dst_w = int(round(eff_w * ratio))
            dst_h = int(round(eff_h * ratio))
            x0 = (printable_w - dst_w) // 2
            y0 = (printable_h - dst_h) // 2
            draw_rect = (x0, y0, x0 + dst_w, y0 + dst_h)

            if use_jpeg_gdi:
                pil_img = Image.frombuffer("L" if grayscale else "RGB", (w, h), pix.samples, "raw", "L" if grayscale else "RGB", 0, 1)
                if rotate_90:
                    pil_img = pil_img.transpose(Image.Transpose.ROTATE_90)
                if grayscale:
                    # Windows BI_JPEG requires 3-component JFIF (1-component L JPEG renders inverted on PSCRIPT5)
                    pil_img = pil_img.convert("RGB")
                jbytes = pil_img.tobytes("jpeg", "RGB", 84)
                return ("jpeg", pil_img.width, pil_img.height, jbytes), draw_rect, len(jbytes)

            if use_gray8_gdi:
                im_g = Image.frombuffer("L", (w, h), pix.samples, "raw", "L", 0, 1)
                if rotate_90:
                    im_g = im_g.transpose(Image.Transpose.ROTATE_90)
                bbox = ImageOps.invert(im_g).getbbox()
                if bbox is None:
                    return ("blank",), draw_rect, 0
                bx0, by0, bx1, by1 = bbox
                cw, ch = bx1 - bx0, by1 - by0
                # Auto-detect pure B&W text/line pages (no gray shading/photos) -> 1-bit DIB (4x faster & laser-crisp on RICOH)
                hist = im_g.histogram()
                tot_px = max(1, eff_w * eff_h)
                mid_band = hist[30:242]
                is_pure_bilevel = (sum(mid_band) < int(tot_px * 0.03)) and (max(mid_band) < int(tot_px * 0.004))
                if is_pure_bilevel and eff_w >= 32:
                    rem32 = cw & 31
                    if rem32:
                        pad32 = 32 - rem32
                        add_r = min(pad32, eff_w - bx1)
                        bx1 += add_r
                        rem32_2 = pad32 - add_r
                        if rem32_2:
                            bx0 = max(0, bx0 - rem32_2)
                        cw = bx1 - bx0
                    if cw >= 32 and (cw & 31) == 0:
                        c1 = im_g.crop((bx0, by0, bx1, by1)).point(_LUT_1BIT, "1")
                        raw1 = c1.tobytes()
                        sx = dst_w / max(eff_w, 1)
                        sy = dst_h / max(eff_h, 1)
                        dx0 = x0 + int(round(bx0 * sx))
                        dy0 = y0 + int(round(by0 * sy))
                        dx1 = max(dx0 + 1, x0 + int(round(bx1 * sx)))
                        dy1 = max(dy0 + 1, y0 + int(round(by1 * sy)))
                        return ("mono1", cw, ch, raw1), (dx0, dy0, dx1, dy1), len(raw1)
                # Align crop width to 4-byte DIB row stride so _pad_gray8_rows becomes a zero-copy no-op
                rem = cw & 3
                if rem and eff_w >= 4:
                    pad_w = 4 - rem
                    add_r = min(pad_w, eff_w - bx1)
                    bx1 += add_r
                    rem2 = pad_w - add_r
                    if rem2:
                        bx0 = max(0, bx0 - rem2)
                    cw = bx1 - bx0
                if (cw * ch) < int(eff_w * eff_h * 0.92):
                    crop_im = im_g.crop((bx0, by0, bx1, by1))
                    padded = _pad_gray8_rows(crop_im.tobytes(), cw, ch)
                    sx = dst_w / max(eff_w, 1)
                    sy = dst_h / max(eff_h, 1)
                    dx0 = x0 + int(round(bx0 * sx))
                    dy0 = y0 + int(round(by0 * sy))
                    dx1 = max(dx0 + 1, x0 + int(round(bx1 * sx)))
                    dy1 = max(dy0 + 1, y0 + int(round(by1 * sy)))
                    return ("gray8", cw, ch, padded), (dx0, dy0, dx1, dy1), len(padded)
                raw_g = im_g.tobytes() if rotate_90 else pix.samples
                padded = _pad_gray8_rows(raw_g, eff_w, eff_h)
                return ("gray8", eff_w, eff_h, padded), draw_rect, len(padded)

            pil_img = Image.frombuffer("L" if grayscale else "RGB", (w, h), pix.samples, "raw", "L" if grayscale else "RGB", 0, 1)
            if rotate_90:
                pil_img = pil_img.transpose(Image.Transpose.ROTATE_90)
            if grayscale:
                pil_img = pil_img.convert("RGB")
            est_bytes = int(pil_img.width) * int(pil_img.height) * 3
            return ("dib", ImageWin.Dib(pil_img)), draw_rect, est_bytes

        flat_items: list[tuple[int, int | None]] = []
        for s_idx, (_src, seq) in enumerate(page_sources):
            for p_idx in seq:
                flat_items.append((s_idx, p_idx))

        total_flat = len(flat_items)
        prog_tot = progress_total or total_flat
        non_none_keys = [it for it in flat_items if it[1] is not None]
        has_repeats = len(set(non_none_keys)) < len(non_none_keys)
        all_paths = all(isinstance(src, str) for src, _ in page_sources)
        # Single producer thread keeps PyMuPDF 100% single-threaded and avoids Pillow GIL contention
        # while overlapping page rendering cleanly with Win32 GDI StretchDIBits/EndPage on the main thread.
        use_async_producer = bool(real_dc and all_paths and len(non_none_keys) >= 3)

        if use_async_producer:
            src_paths = [str(src) for src, _ in page_sources]
            q: queue.Queue = queue.Queue(maxsize=4)
            stop_prod = threading.Event()

            def _producer() -> None:
                open_docs: OrderedDict[int, fitz.Document] = OrderedDict()
                max_cache_bytes = 160 * 1024 * 1024
                page_cache: dict[tuple[int, int], tuple[tuple[Any, ...], tuple[int, int, int, int]]] = {}
                cached_bytes = 0
                try:
                    for seq_i, (s_i, p_i) in enumerate(flat_items):
                        if stop_prod.is_set() or (cancel_event and cancel_event.is_set()):
                            return
                        if p_i is None:
                            item_out = ("page", seq_i, None, None)
                        else:
                            ckey = (s_i, p_i)
                            hit_pl = page_cache.get(ckey)
                            if hit_pl is not None:
                                payload, draw_rect = hit_pl
                            else:
                                tdoc = open_docs.get(s_i)
                                if tdoc is None:
                                    if len(open_docs) >= 4:
                                        _, old_d = open_docs.popitem(last=False)
                                        try:
                                            old_d.close()
                                        except Exception:
                                            pass
                                    tdoc = fitz.open(src_paths[s_i])
                                    open_docs[s_i] = tdoc
                                else:
                                    open_docs.move_to_end(s_i)
                                payload, draw_rect, est_b = _render_one(tdoc, p_i)
                                if has_repeats and (cached_bytes + est_b) <= max_cache_bytes:
                                    page_cache[ckey] = (payload, draw_rect)
                                    cached_bytes += est_b
                            item_out = ("page", seq_i, payload, draw_rect)
                        while not stop_prod.is_set():
                            try:
                                q.put(item_out, timeout=0.05)
                                break
                            except queue.Full:
                                if cancel_event and cancel_event.is_set():
                                    return
                except BaseException as exc:
                    while not stop_prod.is_set():
                        try:
                            q.put(("error", -1, exc, None), timeout=0.05)
                            break
                        except queue.Full:
                            break
                finally:
                    for tdoc in open_docs.values():
                        try:
                            tdoc.close()
                        except Exception:
                            pass

            prod_thread = threading.Thread(target=_producer, name="BP_RenderProducer", daemon=True)
            prod_thread.start()
            try:
                for seq_i in range(total_flat):
                    if cancel_event and cancel_event.is_set():
                        raise InterruptedError("Print job cancelled by user")
                    while True:
                        if cancel_event and cancel_event.is_set():
                            raise InterruptedError("Print job cancelled by user")
                        try:
                            tag, _idx, payload, draw_rect = q.get(timeout=0.05)
                            break
                        except queue.Empty:
                            if not prod_thread.is_alive():
                                raise InterruptedError("Print render worker stopped")
                    if tag == "error":
                        raise payload
                    if payload is None:
                        dc.StartPage()
                        dc.EndPage()
                    else:
                        dc.StartPage()
                        try:
                            _draw_page_payload_to_dc(dc, payload, draw_rect)
                        finally:
                            dc.EndPage()
                    if on_progress is not None:
                        on_progress(progress_offset + seq_i + 1, prog_tot)
            finally:
                stop_prod.set()
                while not q.empty():
                    try:
                        q.get_nowait()
                    except queue.Empty:
                        break
                prod_thread.join(timeout=2.0)
        else:
            max_cache_bytes = 160 * 1024 * 1024
            page_cache_s: dict[tuple[int, int], tuple[tuple[Any, ...], tuple[int, int, int, int]]] = {}
            cached_bytes = 0
            open_docs_s: OrderedDict[int, tuple[fitz.Document, bool]] = OrderedDict()

            def _get_doc(s_idx: int) -> fitz.Document:
                hit = open_docs_s.get(s_idx)
                if hit is not None:
                    open_docs_s.move_to_end(s_idx)
                    return hit[0]
                if len(open_docs_s) >= 4:
                    _, (old_d, old_owned) = open_docs_s.popitem(last=False)
                    if old_owned:
                        try:
                            old_d.close()
                        except Exception:
                            pass
                src = page_sources[s_idx][0]
                owned = isinstance(src, str)
                d_obj = fitz.open(src) if owned else src
                open_docs_s[s_idx] = (d_obj, owned)
                return d_obj

            try:
                for seq_i, (s_i, p_i) in enumerate(flat_items):
                    if cancel_event and cancel_event.is_set():
                        raise InterruptedError("Print job cancelled by user")

                    if p_i is None:
                        dc.StartPage()
                        dc.EndPage()
                    else:
                        ckey = (s_i, p_i)
                        hit_pl = page_cache_s.get(ckey)
                        if hit_pl is not None:
                            payload, draw_rect = hit_pl
                        else:
                            payload, draw_rect, est_b = _render_one(_get_doc(s_i), p_i)
                            if has_repeats and (cached_bytes + est_b) <= max_cache_bytes:
                                page_cache_s[ckey] = (payload, draw_rect)
                                cached_bytes += est_b
                        dc.StartPage()
                        try:
                            _draw_page_payload_to_dc(dc, payload, draw_rect)
                        finally:
                            dc.EndPage()

                    if on_progress is not None:
                        on_progress(progress_offset + seq_i + 1, prog_tot)
            finally:
                for old_d, old_owned in open_docs_s.values():
                    if old_owned:
                        try:
                            old_d.close()
                        except Exception:
                            pass

        dc.EndDoc()
        started_doc = False
    except Exception:
        if started_doc:
            try:
                dc.AbortDoc()
            except Exception:
                pass
        raise
    finally:
        try:
            dc.DeleteDC()
        except Exception:
            pass


def _send_pages_to_gdi(
    doc: fitz.Document,
    page_sequence: list[int],
    printer_name: str,
    devmode,
    job_title: str,
    dpi: int,
    grayscale: bool,
    cancel_event: threading.Event | None = None,
    output_file: str | None = None,
    raw_devmode_bytes: bytes | None = None,
) -> None:
    """Render each PDF page in `page_sequence` and send it directly to the Windows Printer DC."""
    _send_page_sources_to_gdi(
        [(doc, list(page_sequence))],
        printer_name,
        devmode,
        job_title,
        dpi=dpi,
        grayscale=grayscale,
        cancel_event=cancel_event,
        output_file=output_file,
        raw_devmode_bytes=raw_devmode_bytes,
    )


def _stream_prn_into_handle(
    h_printer: Any,
    prn_path: str,
    cancel_event: threading.Event | None = None,
) -> None:
    with open(prn_path, "rb") as fh:
        while True:
            if cancel_event and cancel_event.is_set():
                raise InterruptedError("Print job cancelled by user")
            chunk = fh.read(262144)
            if not chunk:
                break
            win32print.WritePrinter(h_printer, chunk)


def _spool_raw_files_as_single_job(
    printer_name: str,
    prn_files: list[str],
    job_title: str,
    cancel_event: threading.Event | None = None,
) -> None:
    """Transmit multiple driver-rendered .prn sub-documents inside ONE SINGLE Windows Spooler RAW job.
    Each sub-document keeps its own PJL/PostScript boundary (@PJL JOB..EOJ / %%EOF+EOT) so stapling,
    duplex, tray, media weight, and copies stay 100% independent per file."""
    if not prn_files:
        return
    h = win32print.OpenPrinter(printer_name)
    doc_started = False
    page_started = False
    try:
        win32print.StartDocPrinter(h, 1, (job_title, None, "RAW"))
        doc_started = True
        win32print.StartPagePrinter(h)
        page_started = True
        for prn_path in prn_files:
            _stream_prn_into_handle(h, prn_path, cancel_event=cancel_event)
        win32print.EndPagePrinter(h)
        page_started = False
        win32print.EndDocPrinter(h)
        doc_started = False
    except Exception:
        if page_started:
            try:
                win32print.EndPagePrinter(h)
            except Exception:
                pass
        if doc_started:
            try:
                win32print.AbortPrinter(h)
            except Exception:
                pass
        raise
    finally:
        try:
            win32print.ClosePrinter(h)
        except Exception:
            pass


def _resolve_ricoh_pjl_staple_fallback(
    printer_name: str,
    staple: str,
    raw_dm: bytes | None,
    caps: dict[str, Any],
) -> str | None:
    """RICOH PCL 6's PrintTicket validator lacks a right-binding duplex option and silently resets
    `dual_right` (with 2-sided) and `saddle` back to `@PJL SET STAPLE = OFF`. Detect that silent drop
    so we can patch the PJL header directly before streaming RAW to the printer."""
    st = str(staple or "none").strip().lower()
    if st == "none" or not raw_dm or caps.get("pt_duplex_schema") != "ricoh":
        return None
    actual = str(_parse_devmode_to_app_settings(printer_name, raw_dm, caps).get("staple", "none") or "none").lower()
    if actual == st:
        return None
    return _RICOH_PJL_STAPLE_MAP.get(st)


def _patch_ricoh_pjl_staple(prn_path: str, pjl_token: str) -> bool:
    """Patch `@PJL SET STAPLE = ...` inside the ASCII PJL header (strictly before `@PJL ENTER LANGUAGE`)."""
    if not pjl_token or not os.path.isfile(prn_path):
        return False
    try:
        with open(prn_path, "rb") as fh:
            head = fh.read(32768)
        enter_idx = head.find(b"@PJL ENTER LANGUAGE")
        if enter_idx < 0:
            return False
        hdr = head[:enter_idx]
        repl = f"@PJL SET STAPLE = {pjl_token}".encode("ascii")
        new_hdr, n_sub = re.subn(rb"(?im)^@PJL\s+SET\s+STAPLE\s*=[^\r\n]*", repl, hdr, count=1)
        if n_sub == 0:
            new_hdr = hdr + repl + b"\r\n"
        if pjl_token == "CENTERTWO" and not re.search(rb"(?im)^@PJL\s+SET\s+OUTBIN\s*=", new_hdr):
            new_hdr = new_hdr + b"@PJL SET OUTBIN = FINISHERBOOKLET\r\n"
        if new_hdr == hdr:
            return False
        tmp_path = prn_path + ".patched"
        with open(prn_path, "rb") as src_fh, open(tmp_path, "wb") as dst_fh:
            dst_fh.write(new_hdr)
            src_fh.seek(enter_idx)
            while True:
                chunk = src_fh.read(262144)
                if not chunk:
                    break
                dst_fh.write(chunk)
        os.replace(tmp_path, prn_path)
        return True
    except Exception:
        return False


def _log_print_devmode_debug(
    printer_name: str,
    job_title: str,
    eff: dict[str, Any],
    raw_dm: bytes | None,
    caps: dict[str, Any],
    has_item_dm: bool,
    pjl_staple_override: str | None = None,
) -> None:
    """Append a concise 1-line diagnostic record to %APPDATA%\\BatchPrint\\last_print_debug.log (max 60 lines)."""
    try:
        from datetime import datetime
        log_dir = os.path.dirname(_DEVMODE_DIR)
        os.makedirs(log_dir, exist_ok=True)
        log_path = os.path.join(log_dir, "last_print_debug.log")
        parsed = _parse_devmode_to_app_settings(printer_name, raw_dm, caps) if raw_dm else {}
        dm_orient = struct.unpack_from("<h", raw_dm, 76)[0] if (raw_dm and len(raw_dm) >= 78) else 0
        dm_src = struct.unpack_from("<h", raw_dm, 88)[0] if (raw_dm and len(raw_dm) >= 90) else 0
        line = (
            f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} | job={job_title!r} | printer={printer_name!r} | "
            f"src={'ITEM_DM' if has_item_dm else 'GLOBAL_DM'} | dm_len={len(raw_dm) if raw_dm else 0} | "
            f"dm_orient={dm_orient} dm_src={dm_src} | "
            f"dm_parsed={{media={parsed.get('media_type')}, tray={parsed.get('tray')}, dup={parsed.get('two_sided')}, staple={parsed.get('staple')}, paper={parsed.get('paper_size')}, nup={parsed.get('driver_nup', 1)}, booklet={parsed.get('driver_booklet', False)}}} | "
            f"eff={{tray={eff.get('tray')}, dup={eff.get('two_sided')}, staple={eff.get('staple')}, pjl_fix={pjl_staple_override}, orient={eff.get('orientation')}, paper={eff.get('paper_size')}, nup={eff.get('pages_per_sheet', 1)}}}\n"
        )
        prev: list[str] = []
        if os.path.isfile(log_path):
            with open(log_path, "r", encoding="utf-8", errors="ignore") as fh:
                prev = fh.readlines()[-59:]
        prev.append(line)
        with open(log_path, "w", encoding="utf-8") as fh:
            fh.writelines(prev)
    except Exception:
        pass


def _build_entry_segments(
    entry: dict[str, Any],
    printer_name: str,
    caps: dict[str, Any],
    output_file: str | None = None,
    allow_hw_copies_plain: bool = False,
    isolate_hw_copies_plain: bool = False,
) -> list[dict[str, Any]]:
    """Build 1 or more hardware-faithful print segments for a single prepared PDF entry."""
    pdf_path = str(entry["pdf_path"])
    eff = dict(entry.get("eff") or {})
    job_title = str(entry.get("job_title") or os.path.basename(pdf_path))
    base_dm_override = entry.get("base_dm_override")

    explicit_indices = entry.get("page_indices")
    explicit_first_land = entry.get("first_landscape")
    if explicit_indices is not None and explicit_first_land is not None:
        base_pages: list[int | None] = list(explicit_indices)
        if not base_pages:
            raise ValueError(f"Prepared PDF '{job_title}' has 0 pages")
        first_landscape = bool(explicit_first_land)
    else:
        doc = fitz.open(pdf_path)
        try:
            if doc.page_count == 0:
                raise ValueError(f"Prepared PDF '{job_title}' has 0 pages")
            base_pages = list(explicit_indices) if explicit_indices is not None else list(range(doc.page_count))
            first_idx = next((p for p in base_pages if p is not None), 0)
            first_rect = doc[first_idx].rect
            first_landscape = first_rect.width > first_rect.height
        finally:
            doc.close()

    copies = max(1, int(eff.get("copies", 1) or 1))
    collation = str(eff.get("collation", "sets") or "sets").lower()
    two_sided = str(eff.get("two_sided", "one_sided") or "one_sided").lower()
    staple = str(eff.get("staple", "none") or "none").lower()
    orient = str(eff.get("orientation", "auto") or "auto").lower()
    dpi = int(eff.get("print_dpi", 300) or 300)
    grayscale = (str(eff.get("color_mode", "auto") or "auto").lower() == "bw") or (not caps.get("color_supported", True))

    use_manual_duplex = two_sided == "manual" or (
        two_sided in ("long_edge", "short_edge") and not caps.get("duplex_supported", False)
    )

    dm_first_landscape = first_landscape
    if orient == "auto" and two_sided == "one_sided" and staple == "none":
        dm_first_landscape = False

    raw_dm = build_synced_devmode_bytes(
        printer_name,
        eff,
        caps,
        first_page_landscape=dm_first_landscape,
        force_simplex=use_manual_duplex,
        base_dm_override=base_dm_override,
    )
    pjl_staple_fix = _resolve_ricoh_pjl_staple_fallback(printer_name, staple, raw_dm, caps)
    if not output_file:
        _log_print_devmode_debug(
            printer_name, job_title, eff, raw_dm, caps,
            has_item_dm=bool(base_dm_override), pjl_staple_override=pjl_staple_fix,
        )

    if not grayscale and str(eff.get("color_mode", "auto") or "auto").lower() == "auto" and raw_dm and len(raw_dm) >= 94:
        try:
            dm_f = struct.unpack_from("<I", raw_dm, 72)[0]
            dm_c = struct.unpack_from("<h", raw_dm, 92)[0]
            if (dm_f & win32con.DM_COLOR) and dm_c == win32con.DMCOLOR_MONOCHROME:
                grayscale = True
        except Exception:
            pass

    devmode = None if raw_dm else _configure_fallback_devmode(printer_name, eff, caps, dm_first_landscape, force_simplex=use_manual_duplex)
    has_finishing = _has_finishing_boundary(printer_name, eff, raw_dm, caps)

    eff_duplex = (two_sided in ("long_edge", "short_edge")) and not use_manual_duplex
    if not eff_duplex and not use_manual_duplex and raw_dm:
        try:
            dm_dup = _parse_devmode_to_app_settings(printer_name, raw_dm, caps).get("two_sided", "one_sided")
            if dm_dup in ("long_edge", "short_edge"):
                eff_duplex = True
        except Exception:
            pass

    dc_max_copies = max(1, int(caps.get("max_copies", 1) or 1))
    # Both Canon Fiery & RICOH PCL6 natively honor hardware copies + collated sets + stapling in 1 pass;
    # uncollated ("pages") stays software-expanded because drivers override DMCOLLATE_FALSE with private Collate=On.
    can_hw_copies = bool(copies > 1 and collation != "pages" and not use_manual_duplex and dc_max_copies >= copies)

    # Isolated finishing (Staple / Punch / Fold / Booklet): each file/copy stays on its own boundary
    if has_finishing and not use_manual_duplex:
        if can_hw_copies:
            raw_dm_copies = build_synced_devmode_bytes(
                printer_name,
                eff,
                caps,
                first_page_landscape=dm_first_landscape,
                force_simplex=use_manual_duplex,
                hardware_copies=copies,
                base_dm_override=base_dm_override,
            )
            devmode_copies = None
            if not raw_dm_copies:
                devmode_copies = _configure_fallback_devmode(printer_name, eff, caps, dm_first_landscape, force_simplex=use_manual_duplex)
                devmode_copies.Copies = max(1, min(999, int(copies)))
            pjl_staple_copies = _resolve_ricoh_pjl_staple_fallback(printer_name, staple, raw_dm_copies, caps) or pjl_staple_fix
            return [{
                "page_sources": [(pdf_path, list(base_pages))],
                "page_count_emitted": len(base_pages),
                "job_title": job_title,
                "raw_dm": raw_dm_copies,
                "devmode": devmode_copies,
                "dpi": dpi,
                "grayscale": grayscale,
                "is_duplex": eff_duplex,
                "isolated": True,
                "manual_duplex": False,
                "merge_key": None,
                "pjl_staple_override": pjl_staple_copies,
            }]
        segs: list[dict[str, Any]] = []
        for c_idx in range(1, copies + 1):
            sub_title = f"{job_title} ({c_idx}/{copies})" if copies > 1 else job_title
            segs.append({
                "page_sources": [(pdf_path, list(base_pages))],
                "page_count_emitted": len(base_pages),
                "job_title": sub_title,
                "raw_dm": raw_dm,
                "devmode": devmode,
                "dpi": dpi,
                "grayscale": grayscale,
                "is_duplex": eff_duplex,
                "isolated": True,
                "manual_duplex": False,
                "merge_key": None,
                "pjl_staple_override": pjl_staple_fix,
            })
        return segs

    # Non-finishing fast hardware copies (single-file batch on any printer, or multi-file batch on RAW PJL printer like RICOH)
    if can_hw_copies and allow_hw_copies_plain:
        raw_dm_copies = build_synced_devmode_bytes(
            printer_name,
            eff,
            caps,
            first_page_landscape=dm_first_landscape,
            force_simplex=use_manual_duplex,
            hardware_copies=copies,
            base_dm_override=base_dm_override,
        )
        devmode_copies = None
        if not raw_dm_copies:
            devmode_copies = _configure_fallback_devmode(printer_name, eff, caps, dm_first_landscape, force_simplex=use_manual_duplex)
            devmode_copies.Copies = max(1, min(999, int(copies)))
        return [{
            "page_sources": [(pdf_path, list(base_pages))],
            "page_count_emitted": len(base_pages),
            "job_title": job_title,
            "raw_dm": raw_dm_copies,
            "devmode": devmode_copies,
            "dpi": dpi,
            "grayscale": grayscale,
            "is_duplex": eff_duplex,
            "isolated": isolate_hw_copies_plain,
            "manual_duplex": False,
            "merge_key": None if isolate_hw_copies_plain else ((raw_dm_copies, grayscale, dpi, eff_duplex) if raw_dm_copies else None),
        }]

    # Non-finishing software sequence (with clean blank back-page padding between collated duplex copies if odd pages)
    if collation == "pages" and not use_manual_duplex and not eff_duplex:
        full_seq: list[int | None] = []
        for p in base_pages:
            full_seq.extend([p] * copies)
    else:
        full_seq = []
        for c_idx in range(copies):
            if c_idx > 0 and eff_duplex and (len(full_seq) % 2 == 1):
                full_seq.append(None)
            full_seq.extend(base_pages)

    if use_manual_duplex and len(full_seq) > 1:
        return [{
            "page_sources": [(pdf_path, full_seq)],
            "page_count_emitted": len(full_seq),
            "job_title": job_title,
            "raw_dm": raw_dm,
            "devmode": devmode,
            "dpi": dpi,
            "grayscale": grayscale,
            "is_duplex": False,
            "isolated": True,
            "manual_duplex": True,
            "merge_key": None,
        }]

    merge_key = (raw_dm, grayscale, dpi, eff_duplex) if raw_dm is not None else None
    return [{
        "page_sources": [(pdf_path, full_seq)],
        "page_count_emitted": len(full_seq),
        "job_title": job_title,
        "raw_dm": raw_dm,
        "devmode": devmode,
        "dpi": dpi,
        "grayscale": grayscale,
        "is_duplex": eff_duplex,
        "isolated": False,
        "manual_duplex": False,
        "merge_key": merge_key,
    }]


def _coalesce_batch_segments(raw_segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge consecutive non-isolated segments with identical hardware DEVMODE/DPI/color into 1 continuous stream.
    In duplex mode, automatically inserts a blank back-side separator if the previous file ended on an odd page
    so every file still starts on a fresh front sheet."""
    merged: list[dict[str, Any]] = []
    for seg in raw_segments:
        if (
            merged
            and not seg["isolated"]
            and not merged[-1]["isolated"]
            and seg["merge_key"] is not None
            and seg["merge_key"] == merged[-1]["merge_key"]
        ):
            prev = merged[-1]
            if prev["is_duplex"] and (prev["page_count_emitted"] % 2 == 1):
                last_src, last_seq = prev["page_sources"][-1]
                last_seq.append(None)
                prev["page_count_emitted"] += 1
            prev["page_sources"].extend(seg["page_sources"])
            prev["page_count_emitted"] += seg["page_count_emitted"]
        else:
            merged.append({
                "page_sources": [(src, list(seq)) for src, seq in seg["page_sources"]],
                "page_count_emitted": seg["page_count_emitted"],
                "job_title": seg["job_title"],
                "raw_dm": seg["raw_dm"],
                "devmode": seg["devmode"],
                "dpi": seg["dpi"],
                "grayscale": seg["grayscale"],
                "is_duplex": seg["is_duplex"],
                "isolated": seg["isolated"],
                "manual_duplex": seg["manual_duplex"],
                "merge_key": seg["merge_key"],
                "pjl_staple_override": seg.get("pjl_staple_override"),
            })
    return merged


def print_batch_to_windows_printer(
    entries: list[dict[str, Any]],
    printer_name: str,
    batch_title: str = "CIPHER Batch Print",
    cancel_event: threading.Event | None = None,
    manual_duplex_prompt: Callable[[str], bool] | None = None,
    output_file: str | None = None,
    on_progress: Callable[[int, int], None] | None = None,
    caps_override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Print multiple prepared PDFs/images to `printer_name` inside ONE SINGLE Windows Spooler Job while
    keeping per-file boundaries intact (stapling, punch, fold, tray, cardstock, duplex, color, copies):
    - Identical unstapled consecutive files/images merge into 1 continuous GDI stream (max printer speed!).
    - Stapled/finished or different-setting files each get their own isolated driver-rendered sub-document
      (@PJL JOB..EOJ on RICOH) streamed immediately into ONE SINGLE RAW Spooler Job."""
    if not entries:
        return {"ok": True, "spool_jobs": 0, "segments": 0, "mode": "empty"}

    caps = caps_override if caps_override is not None else get_printer_capabilities(printer_name, include_pt=True)
    is_fiery = is_fiery_ps_printer(printer_name, caps)
    supports_raw_multi = (not is_fiery) and _supports_raw_multi_doc_spool(printer_name, caps)
    single_entry = len(entries) == 1
    allow_hw_plain = single_entry or supports_raw_multi
    isolate_hw_plain = not single_entry

    raw_segments: list[dict[str, Any]] = []
    for entry in entries:
        if cancel_event and cancel_event.is_set():
            raise InterruptedError("Print job cancelled by user")
        raw_segments.extend(
            _build_entry_segments(
                entry,
                printer_name,
                caps,
                output_file=output_file,
                allow_hw_copies_plain=allow_hw_plain,
                isolate_hw_copies_plain=isolate_hw_plain,
            )
        )

    segments = _coalesce_batch_segments(raw_segments)
    has_manual = any(s["manual_duplex"] for s in segments)
    needs_pjl_patch = any(s.get("pjl_staple_override") for s in segments)
    total_emitted = sum(int(s.get("page_count_emitted", 0)) for s in segments)

    # Case 1: Entire batch collapsed into ONE continuous segment (e.g. 1,000-page PDF, 200 images, or 10 A4 files)
    if len(segments) == 1 and not has_manual and not (needs_pjl_patch and supports_raw_multi):
        seg = segments[0]
        _send_page_sources_to_gdi(
            seg["page_sources"],
            printer_name,
            seg["devmode"],
            batch_title if len(entries) > 1 else seg["job_title"],
            dpi=seg["dpi"],
            grayscale=seg["grayscale"],
            cancel_event=cancel_event,
            output_file=output_file,
            raw_devmode_bytes=seg["raw_dm"],
            on_progress=on_progress,
            progress_offset=0,
            progress_total=total_emitted,
        )
        return {"ok": True, "spool_jobs": 1, "segments": 1, "mode": "single_gdi"}

    # Case 2: Multiple distinct segments on PJL-capable RAW printers (RICOH PCL6) — stream each segment into
    # ONE open RAW Spooler Job immediately as it renders so Segment 0 starts printing without waiting for Segment N!
    can_raw = supports_raw_multi and (not has_manual)
    if can_raw:
        with tempfile.TemporaryDirectory(prefix="bp_raw_seg_") as seg_td:
            if output_file:
                sent_offset = 0
                with open(output_file, "wb") as out_fh:
                    for idx, seg in enumerate(segments):
                        if cancel_event and cancel_event.is_set():
                            raise InterruptedError("Print job cancelled by user")
                        seg_prn = os.path.join(seg_td, f"seg_{idx:04d}.prn")
                        _send_page_sources_to_gdi(
                            seg["page_sources"],
                            printer_name,
                            seg["devmode"],
                            seg["job_title"],
                            dpi=seg["dpi"],
                            grayscale=seg["grayscale"],
                            cancel_event=cancel_event,
                            output_file=seg_prn,
                            raw_devmode_bytes=seg["raw_dm"],
                            on_progress=on_progress,
                            progress_offset=sent_offset,
                            progress_total=total_emitted,
                        )
                        sent_offset += int(seg.get("page_count_emitted", 0))
                        if seg.get("pjl_staple_override") and os.path.isfile(seg_prn):
                            _patch_ricoh_pjl_staple(seg_prn, seg["pjl_staple_override"])
                        if os.path.isfile(seg_prn) and os.path.getsize(seg_prn) > 0:
                            with open(seg_prn, "rb") as in_fh:
                                while True:
                                    chunk = in_fh.read(262144)
                                    if not chunk:
                                        break
                                    out_fh.write(chunk)
                        try:
                            if os.path.isfile(seg_prn):
                                os.remove(seg_prn)
                        except OSError:
                            pass
            else:
                h = win32print.OpenPrinter(printer_name)
                doc_started = False
                page_started = False
                sent_offset = 0
                try:
                    win32print.StartDocPrinter(h, 1, (batch_title, None, "RAW"))
                    doc_started = True
                    win32print.StartPagePrinter(h)
                    page_started = True
                    for idx, seg in enumerate(segments):
                        if cancel_event and cancel_event.is_set():
                            raise InterruptedError("Print job cancelled by user")
                        seg_prn = os.path.join(seg_td, f"seg_{idx:04d}.prn")
                        _send_page_sources_to_gdi(
                            seg["page_sources"],
                            printer_name,
                            seg["devmode"],
                            seg["job_title"],
                            dpi=seg["dpi"],
                            grayscale=seg["grayscale"],
                            cancel_event=cancel_event,
                            output_file=seg_prn,
                            raw_devmode_bytes=seg["raw_dm"],
                            on_progress=on_progress,
                            progress_offset=sent_offset,
                            progress_total=total_emitted,
                        )
                        sent_offset += int(seg.get("page_count_emitted", 0))
                        if seg.get("pjl_staple_override") and os.path.isfile(seg_prn):
                            _patch_ricoh_pjl_staple(seg_prn, seg["pjl_staple_override"])
                        if os.path.isfile(seg_prn) and os.path.getsize(seg_prn) > 0:
                            _stream_prn_into_handle(h, seg_prn, cancel_event=cancel_event)
                        try:
                            if os.path.isfile(seg_prn):
                                os.remove(seg_prn)
                        except OSError:
                            pass
                    win32print.EndPagePrinter(h)
                    page_started = False
                    win32print.EndDocPrinter(h)
                    doc_started = False
                except Exception:
                    if page_started:
                        try:
                            win32print.EndPagePrinter(h)
                        except Exception:
                            pass
                    if doc_started:
                        try:
                            win32print.AbortPrinter(h)
                        except Exception:
                            pass
                    raise
                finally:
                    try:
                        win32print.ClosePrinter(h)
                    except Exception:
                        pass
        return {"ok": True, "spool_jobs": 1, "segments": len(segments), "mode": "single_raw_multi_seg"}

    # Case 3: Isolated GDI jobs (Canon Fiery multi-segment finishing/media, virtual non-RAW printers, or Manual Duplex)
    jobs_sent = 0
    sent_offset = 0
    for idx, seg in enumerate(segments):
        if cancel_event and cancel_event.is_set():
            raise InterruptedError("Print job cancelled by user")
        seg_out = output_file
        if output_file and len(segments) > 1 and idx > 0:
            stem, ext = os.path.splitext(output_file)
            seg_out = f"{stem}_seg{idx}{ext}"
        if seg["manual_duplex"]:
            src, full_seq = seg["page_sources"][0]
            fronts = [p for i, p in enumerate(full_seq) if i % 2 == 0]
            backs = [p for i, p in enumerate(full_seq) if i % 2 == 1]
            _send_page_sources_to_gdi(
                [(src, fronts)], printer_name, seg["devmode"], f"{seg['job_title']} (Front sides)",
                dpi=seg["dpi"], grayscale=seg["grayscale"], cancel_event=cancel_event,
                output_file=seg_out, raw_devmode_bytes=seg["raw_dm"],
                on_progress=on_progress, progress_offset=sent_offset, progress_total=total_emitted,
            )
            sent_offset += len(fronts)
            jobs_sent += 1
            if backs:
                proceed = True
                if manual_duplex_prompt is not None:
                    proceed = manual_duplex_prompt(
                        f"Front sides of '{seg['job_title']}' finished printing ({len(fronts)} sheet(s)).\n"
                        "Please flip the printed stack and reinsert it into the paper tray, then click Continue to print the back sides."
                    )
                if not proceed:
                    raise InterruptedError("Manual duplex cancelled by user")
                _send_page_sources_to_gdi(
                    [(src, backs)], printer_name, seg["devmode"], f"{seg['job_title']} (Back sides)",
                    dpi=seg["dpi"], grayscale=seg["grayscale"], cancel_event=cancel_event,
                    output_file=seg_out, raw_devmode_bytes=seg["raw_dm"],
                    on_progress=on_progress, progress_offset=sent_offset, progress_total=total_emitted,
                )
                sent_offset += len(backs)
                jobs_sent += 1
        else:
            _send_page_sources_to_gdi(
                seg["page_sources"], printer_name, seg["devmode"], seg["job_title"],
                dpi=seg["dpi"], grayscale=seg["grayscale"], cancel_event=cancel_event,
                output_file=seg_out, raw_devmode_bytes=seg["raw_dm"],
                on_progress=on_progress, progress_offset=sent_offset, progress_total=total_emitted,
            )
            sent_offset += int(seg.get("page_count_emitted", 0))
            jobs_sent += 1
    return {
        "ok": True,
        "spool_jobs": jobs_sent,
        "segments": len(segments),
        "mode": "fiery_isolated_gdi" if is_fiery else "gdi_fallback",
    }


def print_pdf_to_windows_printer(
    pdf_path: str,
    printer_name: str,
    eff: dict[str, Any],
    job_title: str,
    cancel_event: threading.Event | None = None,
    manual_duplex_prompt: Callable[[str], bool] | None = None,
    output_file: str | None = None,
    base_dm_override: bytes | None = None,
) -> None:
    """Print a prepared PDF using authoritative PrintTicket DEVMODE (true 1-sided/2-sided & stapling on RICOH & Canon)."""
    print_batch_to_windows_printer(
        [{
            "pdf_path": pdf_path,
            "eff": eff,
            "job_title": job_title,
            "base_dm_override": base_dm_override,
        }],
        printer_name=printer_name,
        batch_title=job_title,
        cancel_event=cancel_event,
        manual_duplex_prompt=manual_duplex_prompt,
        output_file=output_file,
    )
