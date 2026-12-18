"""Universal Microsoft Office 100% Editable Bridge (.docx <-> .pptx <-> .xlsx <-> .pdf <-> .svg).

Uses hardened Word / PowerPoint / Excel COM (MOTW-safe staging, timeout guard, non-destructive
singleton handling) for vector-exact PDF/legacy upgrades, plus rich native openpyxl / python-docx /
python-pptx / PyMuPDF / OCR builders so EVERY conversion produces 100% editable native files.
"""

from __future__ import annotations

import csv
import datetime
import gc
import io
import os
import re
import shutil
import tempfile
import threading
from typing import Any

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.styles.colors import COLOR_INDEX
from openpyxl.utils import get_column_letter
import pymupdf
from docx import Document as DocxDocument
from docx.enum.section import WD_ORIENT, WD_SECTION
from docx.oxml import OxmlElement
from docx.oxml.ns import qn as docx_qn
from docx.shared import Inches
from lxml import etree
from pptx import Presentation
from pptx.dml.color import RGBColor as PptxRGB
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.oxml.ns import qn as pptx_qn
from pptx.util import Emu, Inches as PptxInches, Pt as PptxPt

from .arabic_ocr import has_arabic, is_garbled_text, ocr_image_bilingual_lines, sanitize_xml_text
from .font_registry import resolve_font_spec


_NS_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_NS_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_NS_SVG = "http://www.w3.org/2000/svg"
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}

_DEFAULT_THEME_HEX = [
    "FFFFFF", "000000", "E7E6E6", "44546A",
    "4472C4", "ED7D31", "A5A5A5", "FFC000",
    "5B9BD5", "70AD47",
]

_CORP_HDR_FILL = "1E3A5F"
_CORP_HDR_TEXT = "FFFFFF"
_CORP_BORDER_HEX = "D1D5DB"
_CORP_BODY_TEXT = "1F2937"

_ARABIC_CHAR_RE = re.compile(r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\uFB50-\uFDFF\uFE70-\uFEFF]")
_ARABIC_RUN_SPLIT_RE = re.compile(r"([\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\uFB50-\uFDFF\uFE70-\uFEFF]+)")
_SUBSET_FONT_RE = re.compile(r"\b[A-Z]{6}\+([A-Za-z0-9_\- ]+)")
_AR_DIGIT_TRANS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹٫٬٪−", "01234567890123456789.,%-")


def _arabic_ratio(text: str) -> float:
    if not text:
        return 0.0
    ar = len(_ARABIC_CHAR_RE.findall(text))
    en = sum(1 for ch in text if ("a" <= ch <= "z") or ("A" <= ch <= "Z"))
    tot = ar + en
    return (ar / tot) if tot > 0 else 0.0


def _is_rtl_text(text: str) -> bool:
    if not text:
        return False
    ar = len(_ARABIC_CHAR_RE.findall(text))
    if ar == 0:
        return False
    en = sum(1 for ch in text if ("a" <= ch <= "z") or ("A" <= ch <= "Z"))
    if en == 0:
        return True
    return ar >= 2 and (ar / (ar + en)) >= 0.20


def _safe_hex6(val: str | None) -> str | None:
    if not val:
        return None
    s = str(val).strip().lstrip("#").upper()
    if len(s) == 8:
        s = s[2:]
    if len(s) == 6 and all(c in "0123456789ABCDEF" for c in s):
        return s
    return None


def _luminance_hex(hex6: str | None) -> float:
    h = _safe_hex6(hex6)
    if not h:
        return 255.0
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return 0.299 * r + 0.587 * g + 0.114 * b


def _resolve_office_font(
    raw_font: str | None,
    is_arabic: bool = False,
    bold: bool = False,
    italic: bool = False,
) -> str:
    spec = resolve_font_spec(
        raw_font or ("Tahoma" if is_arabic else "Segoe UI"),
        is_arabic=is_arabic,
        is_bold=bold,
        is_italic=italic,
    )
    return str(spec.get("office_family") or spec.get("family") or ("Tahoma" if is_arabic else "Segoe UI"))


def _split_bidi_runs(text: str) -> list[tuple[str, bool]]:
    """Split text into (segment, is_arabic_script) so <w:rtl/> applies ONLY to Arabic runs."""
    if not text:
        return []
    out: list[tuple[str, bool]] = []
    for part in _ARABIC_RUN_SPLIT_RE.split(text):
        if not part:
            continue
        is_ar = bool(_ARABIC_CHAR_RE.search(part))
        if out and out[-1][1] == is_ar:
            out[-1] = (out[-1][0] + part, is_ar)
        elif not is_ar and part.isspace() and out and out[-1][1]:
            # Keep single space inside Arabic phrase attached to Arabic run for cleaner Word shaping
            out[-1] = (out[-1][0] + part, True)
        else:
            out.append((part, is_ar))
    return out


def _decode_text_bytes(raw: bytes) -> str:
    if not raw:
        return ""
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig", errors="replace")
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", errors="replace")
    if b"\x00" in raw[:256]:
        for enc in ("utf-16", "utf-16-le", "utf-16-be"):
            try:
                return raw.decode(enc)
            except UnicodeDecodeError:
                pass
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        pass
    try:
        txt_1256 = raw.decode("cp1256")
        if re.search(r"[\u0621-\u064A]{2,}", txt_1256):
            return txt_1256
    except UnicodeDecodeError:
        pass
    try:
        return raw.decode("cp1252")
    except UnicodeDecodeError:
        return raw.decode("utf-8", errors="replace")


def _read_text_auto(path: str) -> str:
    with open(path, "rb") as f:
        return _decode_text_bytes(f.read())


def _sniff_csv_delimiter(text: str, ext: str = ".csv") -> str:
    lines = [ln for ln in text.splitlines() if ln.strip()][:25]
    if not lines:
        return "\t" if ext == ".tsv" else ","
    sample = "\n".join(lines)
    candidates = ("\t", ";", ",", "|") if ext == ".tsv" else (",", ";", "\t", "|")
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        if dialect.delimiter in candidates:
            # Verify the sniffed delimiter actually splits multiple lines consistently
            counts = [ln.count(dialect.delimiter) for ln in lines[:10]]
            if max(counts, default=0) >= 1 and sum(1 for c in counts if c >= 1) >= max(1, len(counts) // 2):
                return dialect.delimiter
    except Exception:
        pass

    best_delim = "\t" if ext == ".tsv" else ","
    best_score = (-1, 0.0)
    for d in candidates:
        counts = []
        for ln in lines[:15]:
            in_q = False
            cnt = 0
            for ch in ln:
                if ch == '"':
                    in_q = not in_q
                elif ch == d and not in_q:
                    cnt += 1
            counts.append(cnt)
        nonzero = sum(1 for c in counts if c > 0)
        if nonzero == 0:
            continue
        consistent = sum(1 for c in counts if c == counts[0]) if counts[0] > 0 else 0
        avg_cnt = sum(counts) / len(counts)
        score = (consistent * 3 + nonzero, avg_cnt)
        if score > best_score:
            best_score = score
            best_delim = d
    return best_delim


def _coerce_excel_value(text: str) -> tuple[Any, str | None, bool]:
    """Parse numeric/percent text safely into Excel native values while blocking formula injection."""
    s = sanitize_xml_text(text or "").strip()
    if not s:
        return "", None, False

    if s[0] in ("=", "+", "-", "@"):
        norm_num = s.translate(_AR_DIGIT_TRANS).replace(",", "").replace(" ", "")
        if re.fullmatch(r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)%?", norm_num):
            # Signed numeric literal like -123.45 or +45% is safe as a number
            pass
        else:
            # Store formula-like text strictly as literal string to neutralize injection
            return s, None, True

    norm = s.translate(_AR_DIGIT_TRANS).strip()
    has_pct = norm.endswith("%")
    core = norm[:-1].strip() if has_pct else norm
    had_comma = "," in core
    core_nc = core.replace(",", "")

    if not re.fullmatch(r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)", core_nc):
        return s, None, False

    unsigned = core_nc.lstrip("+-")
    # Preserve leading-zero identifiers / phone numbers (e.g. 0501234567, 00123) as text
    if not has_pct and not had_comma and "." not in unsigned and len(unsigned) > 1 and unsigned.startswith("0"):
        return s, None, True

    try:
        val_f = float(core_nc)
    except ValueError:
        return s, None, False

    dec_places = len(unsigned.split(".")[1]) if "." in unsigned else 0
    if has_pct:
        fmt = "0%" if dec_places == 0 else f"0.{'0' * min(4, dec_places)}%"
        return val_f / 100.0, fmt, False

    if dec_places == 0 and abs(val_f) <= 1e15:
        fmt = "#,##0" if had_comma else None
        return int(round(val_f)), fmt, False

    fmt = ("#,##0." if had_comma else "0.") + ("0" * min(4, max(1, dec_places)))
    return val_f, fmt, False


# ---------------------------------------------------------------------------
# Hardened Office COM & Legacy Upgrade Helpers
# ---------------------------------------------------------------------------


def _stage_unblocked_copy(src_path: str, tmp_dir: str, ext_override: str | None = None) -> str:
    """Stream bytes to a fresh temp path so NTFS Zone.Identifier (MOTW) never triggers Protected View."""
    os.makedirs(tmp_dir, exist_ok=True)
    ext = ext_override if ext_override is not None else os.path.splitext(src_path)[1]
    staged = os.path.join(tmp_dir, f"staged_input{ext}")
    with open(src_path, "rb") as sf, open(staged, "wb") as df:
        shutil.copyfileobj(sf, df, 1024 * 1024)
    try:
        ads = staged + ":Zone.Identifier"
        if os.path.exists(ads):
            os.remove(ads)
    except Exception:
        pass
    return staged


def _run_com_with_timeout(fn, timeout_sec: float = 90.0):
    """Execute COM automation inside a dedicated STA thread with bounded wait."""
    import pythoncom

    box: dict[str, Any] = {}

    def _worker():
        pythoncom.CoInitialize()
        try:
            box["result"] = fn()
        except BaseException as exc:
            box["error"] = exc
        finally:
            gc.collect()
            pythoncom.CoUninitialize()

    t = threading.Thread(target=_worker, daemon=True)
    t.start()
    t.join(timeout=timeout_sec)
    if t.is_alive():
        raise TimeoutError(f"انتهت مهلة استجابة برنامج Office ({int(timeout_sec)}ث).")
    if "error" in box:
        raise box["error"]
    return box.get("result")


def word_to_pdf(src_path: str, out_pdf: str) -> str:
    """Convert .docx / .doc / .rtf / .txt / .md to crisp 100% vector PDF via Microsoft Word COM."""
    import win32com.client

    out_abs = os.path.abspath(out_pdf)
    os.makedirs(os.path.dirname(out_abs), exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="cdrop_w2pdf_") as tmp:
        ext = os.path.splitext(src_path)[1].lower()
        staged = _stage_unblocked_copy(src_path, tmp)
        open_path = staged
        if ext in (".txt", ".md"):
            txt = _read_text_auto(staged)
            open_path = os.path.join(tmp, "utf8_bom_input.txt")
            with open(open_path, "w", encoding="utf-8-sig", newline="\r\n") as f:
                f.write(txt)

        def _task():
            word = None
            doc = None
            try:
                word = win32com.client.DispatchEx("Word.Application")
                word.Visible = False
                word.DisplayAlerts = 0
                try:
                    word.AutomationSecurity = 3
                except Exception:
                    pass
                doc = word.Documents.Open(
                    os.path.abspath(open_path),
                    ConfirmConversions=False,
                    ReadOnly=True,
                    AddToRecentFiles=False,
                    PasswordDocument="",
                    NoEncodingDialog=True,
                )
                # 17 = wdFormatPDF
                doc.SaveAs2(out_abs, FileFormat=17)
                if not os.path.isfile(out_abs):
                    raise RuntimeError("Word لم يُنشئ ملف PDF.")
                return out_pdf
            finally:
                if doc is not None:
                    try:
                        doc.Close(False)
                    except Exception:
                        pass
                    del doc
                if word is not None:
                    try:
                        word.Quit(False)
                    except Exception:
                        pass
                    del word
                gc.collect()

        return _run_com_with_timeout(_task, timeout_sec=90.0)


def pptx_to_pdf(src_path: str, out_pdf: str) -> str:
    """Convert .pptx / .ppt to crisp 100% vector PDF via Microsoft PowerPoint COM without closing user decks."""
    import win32com.client

    out_abs = os.path.abspath(out_pdf)
    os.makedirs(os.path.dirname(out_abs), exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="cdrop_p2pdf_") as tmp:
        staged = _stage_unblocked_copy(src_path, tmp)

        def _task():
            ppt = None
            pres = None
            launched_fresh = False
            existing_count = 0
            try:
                try:
                    ppt = win32com.client.GetActiveObject("PowerPoint.Application")
                    existing_count = int(ppt.Presentations.Count)
                except Exception:
                    ppt = win32com.client.DispatchEx("PowerPoint.Application")
                    launched_fresh = True
                    existing_count = 0
                try:
                    ppt.DisplayAlerts = 0
                except Exception:
                    pass
                try:
                    ppt.AutomationSecurity = 3
                except Exception:
                    pass
                # WithWindow=False keeps conversion invisible
                pres = ppt.Presentations.Open(
                    os.path.abspath(staged),
                    ReadOnly=True,
                    Untitled=False,
                    WithWindow=False,
                )
                # 32 = ppSaveAsPDF
                pres.SaveAs(out_abs, 32)
                if not os.path.isfile(out_abs):
                    raise RuntimeError("PowerPoint لم يُنشئ ملف PDF.")
                return out_pdf
            finally:
                if pres is not None:
                    try:
                        pres.Close()
                    except Exception:
                        pass
                    del pres
                gc.collect()
                if ppt is not None:
                    try:
                        if launched_fresh and existing_count == 0 and int(ppt.Presentations.Count) == 0:
                            ppt.Quit()
                    except Exception:
                        pass
                    del ppt
                gc.collect()

        return _run_com_with_timeout(_task, timeout_sec=90.0)


def _save_sheets_to_clean_xlsx(sheets: list[dict[str, Any]], out_xlsx: str) -> None:
    wb = openpyxl.Workbook()
    ws0 = wb.active
    for idx, sh in enumerate(sheets):
        name = "".join(c for c in str(sh["name"]) if c not in r"[]:*?/\\")[:30] or f"Sheet{idx + 1}"
        ws = ws0 if idx == 0 else wb.create_sheet(title=name)
        if idx == 0:
            ws.title = name
        if sh.get("is_rtl"):
            ws.views.sheetView[0].rightToLeft = True
        rows = sh.get("rows") or []
        max_cols = max((len(r) for r in rows), default=1)
        col_lens = [10.0] * max_cols
        for ri, row in enumerate(rows, start=1):
            for ci in range(1, max_cols + 1):
                cdict = row[ci - 1] if (ci - 1) < len(row) else {}
                txt = str(cdict.get("text") or "")
                val, num_fmt, is_lit = _coerce_excel_value(txt)
                cell = ws.cell(row=ri, column=ci)
                cell.value = val
                if is_lit:
                    cell.data_type = "s"
                if num_fmt:
                    cell.number_format = num_fmt
                if ri == 1:
                    cell.font = Font(name="Tahoma" if sh.get("is_rtl") else "Segoe UI", bold=True, size=11)
                else:
                    cell.font = Font(name="Tahoma" if sh.get("is_rtl") else "Segoe UI", size=11)
                cell.alignment = Alignment(
                    horizontal=("right" if sh.get("is_rtl") else "left"),
                    vertical="center",
                    wrap_text=True,
                )
                if txt:
                    longest = max((len(p) for p in txt.splitlines()), default=len(txt))
                    col_lens[ci - 1] = max(col_lens[ci - 1], min(52.0, float(longest) + 4.0))
        for ci, w_ch in enumerate(col_lens, start=1):
            ws.column_dimensions[get_column_letter(ci)].width = w_ch
    wb.save(out_xlsx)


def excel_to_pdf(src_path: str, out_pdf: str) -> str:
    """Convert .xlsx / .xlsm / .xls / .csv / .tsv to crisp 100% vector PDF via Microsoft Excel COM."""
    import win32com.client

    out_abs = os.path.abspath(out_pdf)
    os.makedirs(os.path.dirname(out_abs), exist_ok=True)
    ext = os.path.splitext(src_path)[1].lower()

    with tempfile.TemporaryDirectory(prefix="cdrop_x2pdf_") as tmp:
        if ext in (".csv", ".tsv"):
            sheets = _read_spreadsheet_sheets(src_path)
            open_path = os.path.join(tmp, "csv_clean.xlsx")
            _save_sheets_to_clean_xlsx(sheets, open_path)
        else:
            open_path = _stage_unblocked_copy(src_path, tmp)

        def _task():
            xl = None
            wb = None
            try:
                xl = win32com.client.DispatchEx("Excel.Application")
                xl.Visible = False
                xl.DisplayAlerts = False
                for attr, val in (("EnableEvents", False), ("AskToUpdateLinks", False), ("AutomationSecurity", 3)):
                    try:
                        setattr(xl, attr, val)
                    except Exception:
                        pass
                wb = xl.Workbooks.Open(os.path.abspath(open_path), UpdateLinks=0, ReadOnly=True)
                for ws in wb.Worksheets:
                    try:
                        ws.PageSetup.Zoom = False
                        ws.PageSetup.FitToPagesWide = 1
                        ws.PageSetup.FitToPagesTall = False
                        try:
                            if int(ws.UsedRange.Columns.Count) >= 7:
                                ws.PageSetup.Orientation = 2  # xlLandscape
                        except Exception:
                            pass
                    except Exception:
                        pass
                # 0 = xlTypePDF
                wb.ExportAsFixedFormat(0, out_abs)
                if not os.path.isfile(out_abs):
                    raise RuntimeError("Excel لم يُنشئ ملف PDF.")
                return out_pdf
            finally:
                if wb is not None:
                    try:
                        wb.Close(False)
                    except Exception:
                        pass
                    del wb
                if xl is not None:
                    try:
                        xl.Quit()
                    except Exception:
                        pass
                    del xl
                gc.collect()

        return _run_com_with_timeout(_task, timeout_sec=90.0)


def legacy_office_to_modern(src_path: str, out_path: str) -> str:
    """Upgrade legacy Office files (.doc/.rtf -> .docx, .ppt -> .pptx, .xls -> .xlsx) via COM."""
    import win32com.client

    ext = os.path.splitext(src_path)[1].lower()
    out_abs = os.path.abspath(out_path)
    os.makedirs(os.path.dirname(out_abs), exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="cdrop_leg_") as tmp:
        staged = _stage_unblocked_copy(src_path, tmp)

        if ext in (".doc", ".rtf"):
            def _word_up():
                word = None
                doc = None
                try:
                    word = win32com.client.DispatchEx("Word.Application")
                    word.Visible = False
                    word.DisplayAlerts = 0
                    try:
                        word.AutomationSecurity = 3
                    except Exception:
                        pass
                    doc = word.Documents.Open(
                        os.path.abspath(staged),
                        ConfirmConversions=False,
                        ReadOnly=True,
                        AddToRecentFiles=False,
                        PasswordDocument="",
                        NoEncodingDialog=True,
                    )
                    # 16 = wdFormatDocumentDefault (.docx)
                    doc.SaveAs2(out_abs, FileFormat=16)
                    if not os.path.isfile(out_abs):
                        raise RuntimeError("تعذر تحويل الملف إلى DOCX عبر Word.")
                    return out_path
                finally:
                    if doc is not None:
                        try:
                            doc.Close(False)
                        except Exception:
                            pass
                        del doc
                    if word is not None:
                        try:
                            word.Quit(False)
                        except Exception:
                            pass
                        del word
                    gc.collect()

            return _run_com_with_timeout(_word_up, timeout_sec=90.0)

        if ext == ".ppt":
            def _ppt_up():
                ppt = None
                pres = None
                launched_fresh = False
                existing_count = 0
                try:
                    try:
                        ppt = win32com.client.GetActiveObject("PowerPoint.Application")
                        existing_count = int(ppt.Presentations.Count)
                    except Exception:
                        ppt = win32com.client.DispatchEx("PowerPoint.Application")
                        launched_fresh = True
                        existing_count = 0
                    try:
                        ppt.DisplayAlerts = 0
                    except Exception:
                        pass
                    try:
                        ppt.AutomationSecurity = 3
                    except Exception:
                        pass
                    pres = ppt.Presentations.Open(
                        os.path.abspath(staged),
                        ReadOnly=True,
                        Untitled=False,
                        WithWindow=False,
                    )
                    # 24 = ppSaveAsOpenXMLPresentation (.pptx)
                    pres.SaveAs(out_abs, 24)
                    if not os.path.isfile(out_abs):
                        raise RuntimeError("تعذر تحويل الملف إلى PPTX عبر PowerPoint.")
                    return out_path
                finally:
                    if pres is not None:
                        try:
                            pres.Close()
                        except Exception:
                            pass
                        del pres
                    gc.collect()
                    if ppt is not None:
                        try:
                            if launched_fresh and existing_count == 0 and int(ppt.Presentations.Count) == 0:
                                ppt.Quit()
                        except Exception:
                            pass
                        del ppt
                    gc.collect()

            return _run_com_with_timeout(_ppt_up, timeout_sec=90.0)

        if ext == ".xls":
            def _xl_up():
                xl = None
                wb = None
                try:
                    xl = win32com.client.DispatchEx("Excel.Application")
                    xl.Visible = False
                    xl.DisplayAlerts = False
                    for attr, val in (("EnableEvents", False), ("AskToUpdateLinks", False), ("AutomationSecurity", 3)):
                        try:
                            setattr(xl, attr, val)
                        except Exception:
                            pass
                    wb = xl.Workbooks.Open(os.path.abspath(staged), UpdateLinks=0, ReadOnly=True)
                    # 51 = xlOpenXMLWorkbook (.xlsx)
                    wb.SaveAs(out_abs, FileFormat=51)
                    if not os.path.isfile(out_abs):
                        raise RuntimeError("تعذر تحويل الملف إلى XLSX عبر Excel.")
                    return out_path
                finally:
                    if wb is not None:
                        try:
                            wb.Close(False)
                        except Exception:
                            pass
                        del wb
                    if xl is not None:
                        try:
                            xl.Quit()
                        except Exception:
                            pass
                        del xl
                    gc.collect()

            return _run_com_with_timeout(_xl_up, timeout_sec=90.0)

        raise ValueError(f"صيغة غير مدعومة للترقية: {ext}")


# ---------------------------------------------------------------------------
# Rich Styled Spreadsheet Reader
# ---------------------------------------------------------------------------


def _extract_theme_palette(wb: openpyxl.Workbook) -> list[str]:
    palette = list(_DEFAULT_THEME_HEX)
    try:
        theme_bytes = getattr(wb, "loaded_theme", None)
        if not theme_bytes:
            return palette
        root = etree.fromstring(theme_bytes)
        scheme = root.find(f".//{{{_NS_A}}}clrScheme")
        if scheme is None:
            return palette
        tag_order = ["lt1", "dk1", "lt2", "dk2", "accent1", "accent2", "accent3", "accent4", "accent5", "accent6"]
        for idx, tname in enumerate(tag_order):
            node = scheme.find(f"{{{_NS_A}}}{tname}")
            if node is None:
                continue
            srgb = node.find(f"{{{_NS_A}}}srgbClr")
            sys_c = node.find(f"{{{_NS_A}}}sysClr")
            val = srgb.get("val") if srgb is not None else (sys_c.get("lastClr") if sys_c is not None else None)
            hx = _safe_hex6(val)
            if hx:
                palette[idx] = hx
    except Exception:
        pass
    return palette


def _apply_tint(hex6: str, tint: float) -> str:
    if not hex6 or abs(tint) < 1e-4:
        return hex6
    r, g, b = int(hex6[0:2], 16), int(hex6[2:4], 16), int(hex6[4:6], 16)
    if tint > 0:
        r = int(round(r + (255 - r) * tint))
        g = int(round(g + (255 - g) * tint))
        b = int(round(b + (255 - b) * tint))
    else:
        f = 1.0 + tint
        r = int(round(r * f))
        g = int(round(g * f))
        b = int(round(b * f))
    return f"{max(0, min(255, r)):02X}{max(0, min(255, g)):02X}{max(0, min(255, b)):02X}"


def _openpyxl_color_to_hex(color_obj: Any, theme_palette: list[str], is_fill: bool = False) -> str | None:
    if color_obj is None:
        return None
    ctype = getattr(color_obj, "type", None)
    if ctype == "rgb":
        raw = str(getattr(color_obj, "rgb", "") or "")
        if raw in ("00000000", "") and is_fill:
            return None
        return _safe_hex6(raw)
    if ctype == "theme":
        idx = getattr(color_obj, "theme", None)
        if isinstance(idx, int) and 0 <= idx < len(theme_palette):
            base = theme_palette[idx]
            tint = float(getattr(color_obj, "tint", 0.0) or 0.0)
            return _apply_tint(base, tint)
    if ctype == "indexed":
        idx = getattr(color_obj, "indexed", None)
        if isinstance(idx, int) and 0 <= idx < len(COLOR_INDEX):
            return _safe_hex6(COLOR_INDEX[idx])
    return None


def _format_excel_cell_value(val: Any, num_fmt: str | None) -> str:
    if val is None:
        return ""
    if isinstance(val, bool):
        return "TRUE" if val else "FALSE"
    if isinstance(val, datetime.datetime):
        if val.hour == 0 and val.minute == 0 and val.second == 0:
            return val.strftime("%Y-%m-%d")
        return val.strftime("%Y-%m-%d %H:%M")
    if isinstance(val, datetime.date):
        return val.strftime("%Y-%m-%d")
    if isinstance(val, datetime.time):
        return val.strftime("%H:%M:%S")
    if isinstance(val, (int, float)):
        nf = str(num_fmt or "")
        if "%" in nf and not isinstance(val, bool):
            pct = float(val) * 100.0
            return f"{int(round(pct))}%" if abs(pct - round(pct)) < 1e-6 else f"{pct:.2f}".rstrip("0").rstrip(".") + "%"
        if isinstance(val, float):
            if abs(val - round(val)) < 1e-9:
                v_str = str(int(round(val)))
            else:
                v_str = f"{val:.6f}".rstrip("0").rstrip(".")
            if "#,##0" in nf:
                try:
                    parts = v_str.split(".")
                    parts[0] = f"{int(parts[0]):,}"
                    return ".".join(parts)
                except Exception:
                    pass
            return v_str
        if "#,##0" in nf:
            try:
                return f"{int(val):,}"
            except Exception:
                pass
    return str(val)


def _make_cell_dict(
    text: str = "",
    raw_val: Any = None,
    num_fmt: str | None = None,
    bold: bool = False,
    italic: bool = False,
    font_name: str | None = None,
    font_size: float | None = None,
    font_color: str | None = None,
    fill_color: str | None = None,
    h_align: str | None = None,
    v_align: str | None = None,
    border_color: str | None = None,
    is_formula: bool = False,
) -> dict[str, Any]:
    return {
        "text": sanitize_xml_text(text),
        "raw_val": raw_val,
        "num_fmt": num_fmt,
        "bold": bool(bold),
        "italic": bool(italic),
        "font_name": font_name,
        "font_size": font_size,
        "font_color": _safe_hex6(font_color),
        "fill_color": _safe_hex6(fill_color),
        "h_align": h_align,
        "v_align": v_align,
        "border_color": _safe_hex6(border_color),
        "is_formula": bool(is_formula),
    }


def _read_spreadsheet_sheets(src_path: str) -> list[dict[str, Any]]:
    """Read .csv / .tsv / .xls / .xlsx / .xlsm into rich styled sheet models."""
    ext = os.path.splitext(src_path)[1].lower()
    if ext in (".csv", ".tsv"):
        raw_text = _read_text_auto(src_path)
        delim = _sniff_csv_delimiter(raw_text, ext)
        parsed_rows: list[list[str]] = []
        reader = csv.reader(io.StringIO(raw_text), delimiter=delim)
        for row in reader:
            if any(c.strip() for c in row):
                parsed_rows.append([c.strip() for c in row])
        max_cols = max((len(r) for r in parsed_rows), default=1)
        col_widths = [12.0] * max_cols
        rich_rows: list[list[dict[str, Any]]] = []
        sample_txt: list[str] = []
        for ri, row in enumerate(parsed_rows):
            r_cells: list[dict[str, Any]] = []
            for ci in range(max_cols):
                txt = sanitize_xml_text(row[ci] if ci < len(row) else "")
                if txt and ri < 25:
                    sample_txt.append(txt)
                if txt:
                    longest = max((len(p) for p in txt.splitlines()), default=len(txt))
                    col_widths[ci] = max(col_widths[ci], min(52.0, float(longest) + 4.0))
                r_cells.append(_make_cell_dict(text=txt, raw_val=None, bold=(ri == 0)))
            rich_rows.append(r_cells)
        sheet_name = os.path.splitext(os.path.basename(src_path))[0] or "Sheet1"
        is_rtl = _is_rtl_text(" ".join(sample_txt) + " " + sheet_name)
        return [{
            "name": sheet_name,
            "rows": rich_rows,
            "merges": [],
            "col_widths": col_widths,
            "row_heights": [20.0] * len(rich_rows),
            "is_rtl": is_rtl,
        }]

    if ext == ".xls":
        with tempfile.TemporaryDirectory(prefix="cdrop_xls_") as tmp:
            modern_xlsx = os.path.join(tmp, "converted.xlsx")
            legacy_office_to_modern(src_path, modern_xlsx)
            return _read_spreadsheet_sheets(modern_xlsx)

    wb_val = openpyxl.load_workbook(src_path, data_only=True)
    wb_fml = openpyxl.load_workbook(src_path, data_only=False)
    try:
        theme_palette = _extract_theme_palette(wb_val)
        visible_names = [n for n in wb_val.sheetnames if wb_val[n].sheet_state == "visible"]
        target_names = visible_names if visible_names else list(wb_val.sheetnames)
        sheets: list[dict[str, Any]] = []

        for name in target_names:
            ws_v = wb_val[name]
            ws_f = wb_fml[name]
            max_r = ws_v.max_row or 0
            max_c = ws_v.max_column or 0
            if max_r == 0 or max_c == 0:
                continue

            raw_merges = [
                (mr.min_row - 1, mr.min_col - 1, mr.max_row - 1, mr.max_col - 1)
                for mr in ws_v.merged_cells.ranges
            ]
            merged_coords: set[tuple[int, int]] = set()
            for (r0, c0, r1, c1) in raw_merges:
                for rr in range(r0, r1 + 1):
                    for cc in range(c0, c1 + 1):
                        merged_coords.add((rr, cc))

            grid: list[list[dict[str, Any]]] = []
            last_used_r = -1
            last_used_c = -1
            sample_txt: list[str] = []

            for r_idx in range(1, max_r + 1):
                row_cells: list[dict[str, Any]] = []
                row_has_content = False
                for c_idx in range(1, max_c + 1):
                    cv = ws_v.cell(r_idx, c_idx)
                    cf = ws_f.cell(r_idx, c_idx)
                    eff_val = cv.value if cv.value is not None else cf.value
                    num_fmt = cv.number_format
                    txt = sanitize_xml_text(_format_excel_cell_value(eff_val, num_fmt))

                    fnt = cv.font
                    fill = cv.fill
                    al = cv.alignment
                    brd = cv.border

                    fill_hex = None
                    if fill and getattr(fill, "fill_type", None) not in (None, "none"):
                        fill_hex = _openpyxl_color_to_hex(fill.start_color, theme_palette, is_fill=True)

                    font_hex = _openpyxl_color_to_hex(fnt.color, theme_palette, is_fill=False) if fnt else None
                    brd_hex = None
                    if brd:
                        for side_name in ("top", "bottom", "left", "right"):
                            side = getattr(brd, side_name, None)
                            if side and getattr(side, "style", None):
                                brd_hex = _openpyxl_color_to_hex(side.color, theme_palette, is_fill=False)
                                if brd_hex:
                                    break

                    is_fml = bool(cv.value is None and isinstance(cf.value, str) and cf.value.startswith("="))
                    cdict = _make_cell_dict(
                        text=txt,
                        raw_val=eff_val,
                        num_fmt=num_fmt,
                        bold=bool(fnt.bold) if fnt else False,
                        italic=bool(fnt.italic) if fnt else False,
                        font_name=(fnt.name if fnt and fnt.name else None),
                        font_size=(float(fnt.size) if fnt and fnt.size else None),
                        font_color=font_hex,
                        fill_color=fill_hex,
                        h_align=(al.horizontal if al else None),
                        v_align=(al.vertical if al else None),
                        border_color=brd_hex,
                        is_formula=is_fml,
                    )
                    row_cells.append(cdict)

                    if txt.strip() or fill_hex or ((r_idx - 1, c_idx - 1) in merged_coords):
                        row_has_content = True
                        last_used_c = max(last_used_c, c_idx - 1)
                        if txt.strip() and r_idx <= 30:
                            sample_txt.append(txt.strip())

                grid.append(row_cells)
                if row_has_content:
                    last_used_r = r_idx - 1

            if last_used_r < 0 or last_used_c < 0:
                continue

            trimmed_rows = [r[: last_used_c + 1] for r in grid[: last_used_r + 1]]
            n_rows = len(trimmed_rows)
            n_cols = last_used_c + 1

            merges: list[tuple[int, int, int, int]] = []
            for (r0, c0, r1, c1) in raw_merges:
                if r0 < n_rows and c0 < n_cols:
                    merges.append((r0, c0, min(r1, n_rows - 1), min(c1, n_cols - 1)))

            col_widths: list[float] = []
            for ci in range(n_cols):
                w_dim = ws_v.column_dimensions[get_column_letter(ci + 1)].width
                if w_dim is not None and float(w_dim) > 0:
                    col_widths.append(max(5.0, min(60.0, float(w_dim))))
                else:
                    max_len = max((len(trimmed_rows[ri][ci]["text"]) for ri in range(n_rows)), default=8)
                    col_widths.append(max(8.0, min(42.0, float(max_len) + 3.0)))

            row_heights: list[float] = []
            for ri in range(n_rows):
                h_dim = ws_v.row_dimensions[ri + 1].height
                row_heights.append(max(14.0, float(h_dim)) if h_dim else 18.0)

            explicit_rtl = False
            try:
                if ws_v.views and ws_v.views.sheetView:
                    explicit_rtl = bool(ws_v.views.sheetView[0].rightToLeft)
            except Exception:
                pass
            is_rtl = explicit_rtl or _is_rtl_text(" ".join(sample_txt) + " " + name)

            sheets.append({
                "name": name,
                "rows": trimmed_rows,
                "merges": merges,
                "col_widths": col_widths,
                "row_heights": row_heights,
                "is_rtl": is_rtl,
            })
        return sheets
    finally:
        wb_val.close()
        wb_fml.close()


# ---------------------------------------------------------------------------
# Spreadsheet -> DOCX & PPTX
# ---------------------------------------------------------------------------


def _build_merge_maps(merges: list[tuple[int, int, int, int]], n_rows: int, n_cols: int):
    hspan: dict[tuple[int, int], int] = {}
    vmerge: dict[tuple[int, int], str] = {}
    skip: set[tuple[int, int]] = set()
    master_of: dict[tuple[int, int], tuple[int, int]] = {}
    for (r0, c0, r1, c1) in merges:
        if r0 < 0 or c0 < 0 or r0 >= n_rows or c0 >= n_cols:
            continue
        r1 = min(n_rows - 1, r1)
        c1 = min(n_cols - 1, c1)
        rs = r1 - r0 + 1
        cs = c1 - c0 + 1
        if rs == 1 and cs == 1:
            continue
        for rr in range(r0, r1 + 1):
            if cs > 1:
                hspan[(rr, c0)] = cs
            if rs > 1:
                vmerge[(rr, c0)] = "restart" if rr == r0 else "continue"
            for cc in range(c0, c1 + 1):
                master_of[(rr, cc)] = (r0, c0)
                if cc > c0:
                    skip.add((rr, cc))
    return hspan, vmerge, skip, master_of


def _map_h_align_docx(h_align: str | None, is_rtl_cell: bool, is_header: bool) -> str:
    if h_align in ("center", "centerContinuous"):
        return "center"
    if h_align == "left":
        return "end" if is_rtl_cell else "left"
    if h_align == "right":
        return "start" if is_rtl_cell else "right"
    if is_header:
        return "center"
    return "start" if is_rtl_cell else "left"


def _append_docx_styled_runs(
    p_el: etree._Element,
    text: str,
    cdict: dict[str, Any],
    is_rtl_cell: bool,
    h_align: str,
    default_font_ar: str,
    default_font_en: str,
    force_color_hex: str | None = None,
    force_bold: bool = False,
) -> None:
    pPr = etree.SubElement(p_el, f"{{{_NS_W}}}pPr")
    if is_rtl_cell:
        etree.SubElement(pPr, f"{{{_NS_W}}}bidi")
    etree.SubElement(pPr, f"{{{_NS_W}}}spacing", **{f"{{{_NS_W}}}before": "0", f"{{{_NS_W}}}after": "0"})
    etree.SubElement(pPr, f"{{{_NS_W}}}jc", **{f"{{{_NS_W}}}val": h_align})

    if not text:
        return

    src_font = cdict.get("font_name")
    bold = bool(cdict.get("bold") or force_bold)
    italic = bool(cdict.get("italic"))
    sz_pt = float(cdict.get("font_size") or 10.5)
    sz_half = str(max(14, min(48, int(round(sz_pt * 2.0)))))
    color_hex = force_color_hex or cdict.get("font_color")

    for seg, is_ar_seg in _split_bidi_runs(text):
        r = etree.SubElement(p_el, f"{{{_NS_W}}}r")
        rPr = etree.SubElement(r, f"{{{_NS_W}}}rPr")
        ar_fam = _resolve_office_font(src_font, is_arabic=True, bold=bold, italic=italic) if src_font else default_font_ar
        en_fam = _resolve_office_font(src_font, is_arabic=False, bold=bold, italic=italic) if src_font else default_font_en
        etree.SubElement(
            rPr,
            f"{{{_NS_W}}}rFonts",
            **{
                f"{{{_NS_W}}}ascii": en_fam,
                f"{{{_NS_W}}}hAnsi": en_fam,
                f"{{{_NS_W}}}cs": ar_fam,
            },
        )
        if is_ar_seg:
            # <w:rtl/> ONLY on Arabic runs so Latin/number tokens inside RTL cells never reverse
            etree.SubElement(rPr, f"{{{_NS_W}}}rtl")
        if bold:
            etree.SubElement(rPr, f"{{{_NS_W}}}b")
            etree.SubElement(rPr, f"{{{_NS_W}}}bCs")
        if italic:
            etree.SubElement(rPr, f"{{{_NS_W}}}i")
            etree.SubElement(rPr, f"{{{_NS_W}}}iCs")
        if color_hex and len(color_hex) == 6:
            etree.SubElement(rPr, f"{{{_NS_W}}}color", **{f"{{{_NS_W}}}val": color_hex})
        etree.SubElement(rPr, f"{{{_NS_W}}}sz", **{f"{{{_NS_W}}}val": sz_half})
        etree.SubElement(rPr, f"{{{_NS_W}}}szCs", **{f"{{{_NS_W}}}val": sz_half})

        t_el = etree.SubElement(r, f"{{{_NS_W}}}t")
        if seg.startswith(" ") or seg.endswith(" ") or "  " in seg:
            t_el.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
        t_el.text = seg


def _configure_docx_section(sec, landscape: bool) -> None:
    base_w, base_h = min(sec.page_width, sec.page_height), max(sec.page_width, sec.page_height)
    if landscape:
        sec.orientation = WD_ORIENT.LANDSCAPE
        sec.page_width = base_h
        sec.page_height = base_w
    else:
        sec.orientation = WD_ORIENT.PORTRAIT
        sec.page_width = base_w
        sec.page_height = base_h
    sec.top_margin = Inches(0.55)
    sec.bottom_margin = Inches(0.55)
    sec.left_margin = Inches(0.55)
    sec.right_margin = Inches(0.55)


def spreadsheet_to_docx(src_path: str, out_docx: str) -> dict[str, Any]:
    """Convert .xlsx / .xls / .csv / .tsv to 100% editable Word (.docx) preserving merges, fills & RTL typography."""
    from .vector_to_pptx import _recompress_ooxml_zip

    sheets = _read_spreadsheet_sheets(src_path)
    doc = DocxDocument()
    ar_font = _resolve_office_font("Tahoma", is_arabic=True)
    en_font = _resolve_office_font("Segoe UI", is_arabic=False)
    total_rows = 0

    for idx, sh in enumerate(sheets):
        rows = sh["rows"]
        max_cols = max((len(r) for r in rows), default=1)
        want_landscape = max_cols >= 7
        if idx == 0:
            sec = doc.sections[0]
            _configure_docx_section(sec, want_landscape)
        else:
            prev_land = doc.sections[-1].orientation == WD_ORIENT.LANDSCAPE
            if want_landscape != prev_land:
                sec = doc.add_section(WD_SECTION.NEW_PAGE)
                _configure_docx_section(sec, want_landscape)
            else:
                sec = doc.sections[-1]
                doc.add_page_break()

        is_rtl_sheet = bool(sh.get("is_rtl"))
        h = doc.add_heading("", level=2)
        _append_docx_styled_runs(
            h._p,
            sanitize_xml_text(sh["name"]),
            _make_cell_dict(text=sh["name"], bold=True, font_size=14, font_color="0A9D6C"),
            is_rtl_cell=_is_rtl_text(sh["name"]) or is_rtl_sheet,
            h_align=("start" if (_is_rtl_text(sh["name"]) or is_rtl_sheet) else "left"),
            default_font_ar=ar_font,
            default_font_en=en_font,
            force_color_hex="0A9D6C",
            force_bold=True,
        )
        if not rows:
            continue

        avail_w_in = (sec.page_width - sec.left_margin - sec.right_margin) / 914400.0
        total_w_twips = max(2000, int(round(avail_w_in * 1440.0)))
        raw_widths = sh.get("col_widths") or [12.0] * max_cols
        w_sum = max(1.0, sum(raw_widths[:max_cols]))
        col_twips = [max(480, int(round((w / w_sum) * total_w_twips))) for w in raw_widths[:max_cols]]
        diff_tw = total_w_twips - sum(col_twips)
        if col_twips:
            col_twips[-1] = max(480, col_twips[-1] + diff_tw)

        has_any_fill = any(c.get("fill_color") for r in rows[:3] for c in r)
        border_hex = next((c["border_color"] for r in rows[:5] for c in r if c.get("border_color")), _CORP_BORDER_HEX)

        tbl_el = etree.Element(f"{{{_NS_W}}}tbl")
        tblPr = etree.SubElement(tbl_el, f"{{{_NS_W}}}tblPr")
        if is_rtl_sheet:
            etree.SubElement(tblPr, f"{{{_NS_W}}}bidiVisual")
        etree.SubElement(tblPr, f"{{{_NS_W}}}tblW", **{f"{{{_NS_W}}}w": str(total_w_twips), f"{{{_NS_W}}}type": "dxa"})
        etree.SubElement(tblPr, f"{{{_NS_W}}}tblLayout", **{f"{{{_NS_W}}}type": "fixed"})

        tblBorders = etree.SubElement(tblPr, f"{{{_NS_W}}}tblBorders")
        for side in ("top", "bottom", "left", "right", "insideH", "insideV"):
            etree.SubElement(
                tblBorders,
                f"{{{_NS_W}}}{side}",
                **{
                    f"{{{_NS_W}}}val": "single",
                    f"{{{_NS_W}}}sz": "6",
                    f"{{{_NS_W}}}space": "0",
                    f"{{{_NS_W}}}color": border_hex,
                },
            )
        tblCellMar = etree.SubElement(tblPr, f"{{{_NS_W}}}tblCellMar")
        for side, mar in (("top", "50"), ("bottom", "50"), ("left", "80"), ("right", "80")):
            etree.SubElement(tblCellMar, f"{{{_NS_W}}}{side}", **{f"{{{_NS_W}}}w": mar, f"{{{_NS_W}}}type": "dxa"})

        tblGrid = etree.SubElement(tbl_el, f"{{{_NS_W}}}tblGrid")
        for wt in col_twips:
            etree.SubElement(tblGrid, f"{{{_NS_W}}}gridCol", **{f"{{{_NS_W}}}w": str(wt)})

        hspan, vmerge, skip_cells, master_of = _build_merge_maps(sh.get("merges") or [], len(rows), max_cols)
        row_heights = sh.get("row_heights") or [18.0] * len(rows)

        for ri, row in enumerate(rows):
            tr = etree.SubElement(tbl_el, f"{{{_NS_W}}}tr")
            trPr = etree.SubElement(tr, f"{{{_NS_W}}}trPr")
            rh_tw = max(300, int(round(float(row_heights[ri] if ri < len(row_heights) else 18.0) * 20.0)))
            etree.SubElement(trPr, f"{{{_NS_W}}}trHeight", **{f"{{{_NS_W}}}val": str(rh_tw), f"{{{_NS_W}}}hRule": "atLeast"})
            etree.SubElement(trPr, f"{{{_NS_W}}}cantSplit")
            if ri == 0:
                etree.SubElement(trPr, f"{{{_NS_W}}}tblHeader")

            for ci in range(max_cols):
                if (ri, ci) in skip_cells:
                    continue
                gspan = hspan.get((ri, ci), 1)
                vm = vmerge.get((ri, ci))
                mr, mc = master_of.get((ri, ci), (ri, ci))
                cdict = row[ci] if ci < len(row) else _make_cell_dict()
                master_cdict = rows[mr][mc] if (mr < len(rows) and mc < len(rows[mr])) else cdict

                span_w_tw = sum(col_twips[ci : ci + gspan])
                tc = etree.SubElement(tr, f"{{{_NS_W}}}tc")
                tcPr = etree.SubElement(tc, f"{{{_NS_W}}}tcPr")
                etree.SubElement(tcPr, f"{{{_NS_W}}}tcW", **{f"{{{_NS_W}}}w": str(span_w_tw), f"{{{_NS_W}}}type": "dxa"})
                if gspan > 1:
                    etree.SubElement(tcPr, f"{{{_NS_W}}}gridSpan", **{f"{{{_NS_W}}}val": str(gspan)})
                if vm == "restart":
                    etree.SubElement(tcPr, f"{{{_NS_W}}}vMerge", **{f"{{{_NS_W}}}val": "restart"})
                elif vm == "continue":
                    etree.SubElement(tcPr, f"{{{_NS_W}}}vMerge")

                fill_hex = master_cdict.get("fill_color")
                force_txt_hex = None
                force_bold = False
                if not fill_hex and not has_any_fill and ri == 0:
                    fill_hex = _CORP_HDR_FILL
                    force_txt_hex = _CORP_HDR_TEXT
                    force_bold = True
                if fill_hex:
                    etree.SubElement(
                        tcPr,
                        f"{{{_NS_W}}}shd",
                        **{f"{{{_NS_W}}}val": "clear", f"{{{_NS_W}}}color": "auto", f"{{{_NS_W}}}fill": fill_hex},
                    )
                    if not master_cdict.get("font_color") and _luminance_hex(fill_hex) < 120.0:
                        force_txt_hex = "FFFFFF"

                va = master_cdict.get("v_align")
                w_va = "top" if va == "top" else ("bottom" if va == "bottom" else "center")
                etree.SubElement(tcPr, f"{{{_NS_W}}}vAlign", **{f"{{{_NS_W}}}val": w_va})

                txt = "" if vm == "continue" else sanitize_xml_text(cdict.get("text") or "")
                lines = txt.splitlines() or [""]
                cell_rtl = _is_rtl_text(txt) or (is_rtl_sheet and not any("a" <= ch.lower() <= "z" for ch in txt))
                jc = _map_h_align_docx(master_cdict.get("h_align"), cell_rtl, ri == 0)

                for ln_txt in lines:
                    p = etree.SubElement(tc, f"{{{_NS_W}}}p")
                    _append_docx_styled_runs(
                        p,
                        ln_txt,
                        cdict,
                        is_rtl_cell=cell_rtl,
                        h_align=jc,
                        default_font_ar=ar_font,
                        default_font_en=en_font,
                        force_color_hex=force_txt_hex,
                        force_bold=force_bold or (ri == 0),
                    )

        doc._body._body.append(tbl_el)
        total_rows += len(rows)

    os.makedirs(os.path.dirname(os.path.abspath(out_docx)), exist_ok=True)
    doc.save(out_docx)
    _recompress_ooxml_zip(out_docx)
    return {"ok": True, "output_path": out_docx, "sheets": len(sheets), "rows": total_rows}


def _estimate_pptx_row_height_in(row: list[dict[str, Any]], col_indices: list[int], col_widths_in: list[float]) -> float:
    max_lines = 1
    for pos, ci in enumerate(col_indices):
        txt = (row[ci]["text"] if ci < len(row) else "") or ""
        if not txt:
            continue
        w_in = max(0.45, col_widths_in[pos] - 0.14)
        chars_per_line = max(6, int(w_in * 9.5))
        lns = 0
        for part in txt.splitlines():
            lns += max(1, (len(part) + chars_per_line - 1) // chars_per_line)
        max_lines = max(max_lines, lns)
    return max(0.32, min(1.85, 0.16 + max_lines * 0.21))


def _set_pptx_run_fonts(rPr: etree._Element, latin_fam: str, cs_fam: str | None = None) -> None:
    """Update or insert <a:latin> and <a:cs> without ever duplicating schema elements."""
    lat = rPr.find(pptx_qn("a:latin"))
    if lat is None:
        lat = etree.SubElement(rPr, pptx_qn("a:latin"))
    lat.set("typeface", latin_fam)
    if cs_fam:
        cs = rPr.find(pptx_qn("a:cs"))
        if cs is None:
            cs = etree.SubElement(rPr, pptx_qn("a:cs"))
        cs.set("typeface", cs_fam)


def _set_pptx_cell_borders(cell, hex6: str, emu_w: int = 9525) -> None:
    tcPr = cell._tc.get_or_add_tcPr()
    for tag in ("a:lnL", "a:lnR", "a:lnT", "a:lnB"):
        for old in tcPr.findall(pptx_qn(tag)):
            tcPr.remove(old)
        ln = etree.SubElement(tcPr, pptx_qn(tag), w=str(emu_w), cap="flat", cmpd="sng", algn="ctr")
        sf = etree.SubElement(ln, pptx_qn("a:solidFill"))
        etree.SubElement(sf, pptx_qn("a:srgbClr"), val=hex6)
        etree.SubElement(ln, pptx_qn("a:prstDash"), val="solid")


def spreadsheet_to_pptx(src_path: str, out_pptx: str) -> dict[str, Any]:
    """Convert .xlsx / .xls / .csv / .tsv to 100% editable PowerPoint (.pptx) with horizontal col splits & RTL."""
    from .vector_to_pptx import _recompress_ooxml_zip

    sheets = _read_spreadsheet_sheets(src_path)
    prs = Presentation()
    prs.slide_width = PptxInches(13.333)
    prs.slide_height = PptxInches(7.5)
    blank = prs.slide_layouts[6]

    ar_font = _resolve_office_font("Tahoma", is_arabic=True)
    en_font = _resolve_office_font("Segoe UI", is_arabic=False)
    slide_count = 0

    for sh in sheets:
        rows = sh["rows"]
        if not rows:
            continue
        sheet_name = sh["name"]
        is_rtl_sheet = bool(sh.get("is_rtl"))
        total_cols = max(len(r) for r in rows)
        has_any_fill = any(c.get("fill_color") for r in rows[:3] for c in r)
        border_hex = next((c["border_color"] for r in rows[:5] for c in r if c.get("border_color")), _CORP_BORDER_HEX)

        # Split columns horizontally if > 14; repeat col 0 as row label when helpful
        col_chunks: list[tuple[list[int], str]] = []
        if total_cols <= 14:
            col_chunks.append((list(range(total_cols)), ""))
        else:
            col_chunks.append((list(range(14)), f"Cols 1-14"))
            repeat_c0 = any((r[0]["text"].strip() if r else "") for r in rows[1:min(10, len(rows))])
            step = 13 if repeat_c0 else 14
            c_start = 14
            while c_start < total_cols:
                c_end = min(total_cols, c_start + step)
                cols = ([0] + list(range(c_start, c_end))) if repeat_c0 else list(range(c_start, c_end))
                col_chunks.append((cols, f"Cols {c_start + 1}-{c_end}"))
                c_start = c_end

        raw_widths = sh.get("col_widths") or [12.0] * total_cols
        header_row = rows[0]
        body_rows = rows[1:] if len(rows) > 1 else []
        merges = sh.get("merges") or []

        for col_slice, col_tag in col_chunks:
            n_c = len(col_slice)
            w_slice = [raw_widths[c] if c < len(raw_widths) else 12.0 for c in col_slice]
            w_sum = max(1.0, sum(w_slice))
            col_widths_in = [max(0.55, (w / w_sum) * 12.3) for w in w_slice]
            scale_fix = 12.3 / max(0.1, sum(col_widths_in))
            col_widths_in = [w * scale_fix for w in col_widths_in]

            hdr_h = _estimate_pptx_row_height_in(header_row, col_slice, col_widths_in)
            row_chunks: list[list[tuple[int, list[dict[str, Any]]]]] = []
            if not body_rows:
                row_chunks.append([])
            else:
                cur: list[tuple[int, list[dict[str, Any]]]] = []
                cur_h = hdr_h
                for r_orig_idx, r_data in enumerate(body_rows, start=1):
                    rh = _estimate_pptx_row_height_in(r_data, col_slice, col_widths_in)
                    if cur and (cur_h + rh > 5.85 or len(cur) >= 14):
                        row_chunks.append(cur)
                        cur = [(r_orig_idx, r_data)]
                        cur_h = hdr_h + rh
                    else:
                        cur.append((r_orig_idx, r_data))
                        cur_h += rh
                if cur:
                    row_chunks.append(cur)

            for p_idx, r_chunk in enumerate(row_chunks):
                slide = prs.slides.add_slide(blank)
                slide_count += 1
                title_box = slide.shapes.add_textbox(PptxInches(0.5), PptxInches(0.28), PptxInches(12.3), PptxInches(0.58))
                tp = title_box.text_frame.paragraphs[0]
                title_rtl = _is_rtl_text(sheet_name) or is_rtl_sheet
                if title_rtl:
                    tp._p.get_or_add_pPr().set("rtl", "1")
                tr = tp.add_run()
                suffix_parts = [p for p in (col_tag, f"{p_idx + 1}/{len(row_chunks)}" if len(row_chunks) > 1 else "") if p]
                tr.text = sheet_name + (f" ({', '.join(suffix_parts)})" if suffix_parts else "")
                tr.font.size = PptxPt(19)
                tr.font.bold = True
                tr.font.name = ar_font if title_rtl else en_font
                tr.font.color.rgb = PptxRGB(10, 157, 108)
                if title_rtl:
                    rPr = tr._r.get_or_add_rPr()
                    rPr.set("lang", "ar-SA")
                    _set_pptx_run_fonts(rPr, ar_font, cs_fam=ar_font)

                orig_row_indices = [0] + [ri_orig for ri_orig, _ in r_chunk]
                page_rows = [header_row] + [rdata for _, rdata in r_chunk]
                row_heights_in = [_estimate_pptx_row_height_in(r_d, col_slice, col_widths_in) for r_d in page_rows]
                tbl_h_in = min(5.95, max(0.8, sum(row_heights_in)))

                tbl_shape = slide.shapes.add_table(
                    len(page_rows), n_c, PptxInches(0.5), PptxInches(1.0), PptxInches(12.3), PptxInches(tbl_h_in)
                )
                tbl = tbl_shape.table
                tblPr = tbl._tbl.tblPr
                tblPr.set("rtl", "1" if is_rtl_sheet else "0")
                tblPr.set("firstRow", "0")
                tblPr.set("bandRow", "0")
                for sid in list(tblPr.findall(pptx_qn("a:tableStyleId"))):
                    tblPr.remove(sid)

                for pos, w_in in enumerate(col_widths_in):
                    tbl.columns[pos].width = PptxInches(w_in)
                for r_local, rh_in in enumerate(row_heights_in):
                    tbl.rows[r_local].height = PptxInches(rh_in)

                orig_r_to_local = {orig_r: idx_l for idx_l, orig_r in enumerate(orig_row_indices)}
                orig_c_to_local = {orig_c: idx_l for idx_l, orig_c in enumerate(col_slice)}
                merged_skip: set[tuple[int, int]] = set()
                for (mr0, mc0, mr1, mc1) in merges:
                    r_locs = [orig_r_to_local[r] for r in range(mr0, mr1 + 1) if r in orig_r_to_local]
                    c_locs = [orig_c_to_local[c] for c in range(mc0, mc1 + 1) if c in orig_c_to_local]
                    if not r_locs or not c_locs:
                        continue
                    lr0, lr1 = min(r_locs), max(r_locs)
                    lc0, lc1 = min(c_locs), max(c_locs)
                    if (lr1 > lr0 or lc1 > lc0) and (lr1 - lr0 + 1) * (lc1 - lc0 + 1) == len(r_locs) * len(c_locs):
                        try:
                            tbl.cell(lr0, lc0).merge(tbl.cell(lr1, lc1))
                            for rr in range(lr0, lr1 + 1):
                                for cc in range(lc0, lc1 + 1):
                                    if (rr, cc) != (lr0, lc0):
                                        merged_skip.add((rr, cc))
                        except Exception:
                            pass

                for r_local, row_data in enumerate(page_rows):
                    for c_local, c_orig in enumerate(col_slice):
                        cell = tbl.cell(r_local, c_local)
                        _set_pptx_cell_borders(cell, border_hex)
                        cdict = row_data[c_orig] if c_orig < len(row_data) else _make_cell_dict()

                        fill_hex = cdict.get("fill_color")
                        force_txt_hex = None
                        if not fill_hex and not has_any_fill and r_local == 0:
                            fill_hex = _CORP_HDR_FILL
                            force_txt_hex = _CORP_HDR_TEXT
                        if fill_hex and len(fill_hex) == 6:
                            cell.fill.solid()
                            cell.fill.fore_color.rgb = PptxRGB(
                                int(fill_hex[0:2], 16), int(fill_hex[2:4], 16), int(fill_hex[4:6], 16)
                            )
                            if not cdict.get("font_color") and _luminance_hex(fill_hex) < 120.0:
                                force_txt_hex = "FFFFFF"
                        else:
                            cell.fill.background()

                        if (r_local, c_local) in merged_skip:
                            continue

                        cell.vertical_anchor = MSO_ANCHOR.MIDDLE
                        cell.margin_left = Emu(38100)
                        cell.margin_right = Emu(38100)
                        cell.margin_top = Emu(19050)
                        cell.margin_bottom = Emu(19050)

                        txt = sanitize_xml_text(cdict.get("text") or "")
                        tf = cell.text_frame
                        tf.word_wrap = True
                        tf.clear()
                        cell_rtl = _is_rtl_text(txt) or (is_rtl_sheet and not any("a" <= ch.lower() <= "z" for ch in txt))
                        ha = cdict.get("h_align")
                        if ha in ("center", "centerContinuous") or (ha is None and r_local == 0):
                            pp_al = PP_ALIGN.CENTER
                        elif ha == "left":
                            pp_al = PP_ALIGN.LEFT
                        elif ha == "right":
                            pp_al = PP_ALIGN.RIGHT
                        else:
                            pp_al = PP_ALIGN.RIGHT if cell_rtl else PP_ALIGN.LEFT

                        bold = bool(cdict.get("bold") or r_local == 0)
                        italic = bool(cdict.get("italic"))
                        fsize = max(8.5, min(14.0, float(cdict.get("font_size") or (11.5 if r_local == 0 else 10.5))))
                        fcolor = force_txt_hex or cdict.get("font_color") or _CORP_BODY_TEXT
                        src_font = cdict.get("font_name")
                        ar_fam = _resolve_office_font(src_font, True, bold, italic) if src_font else ar_font
                        en_fam = _resolve_office_font(src_font, False, bold, italic) if src_font else en_font

                        lines = txt.splitlines() or [""]
                        for l_i, l_str in enumerate(lines):
                            p = tf.paragraphs[0] if l_i == 0 else tf.add_paragraph()
                            p.alignment = pp_al
                            if cell_rtl:
                                p._p.get_or_add_pPr().set("rtl", "1")
                            if not l_str:
                                continue
                            for seg, is_ar_seg in _split_bidi_runs(l_str):
                                run = p.add_run()
                                run.text = seg
                                run.font.size = PptxPt(fsize)
                                run.font.bold = bold
                                run.font.italic = italic
                                run.font.name = ar_fam if is_ar_seg else en_fam
                                if len(fcolor) == 6:
                                    run.font.color.rgb = PptxRGB(
                                        int(fcolor[0:2], 16), int(fcolor[2:4], 16), int(fcolor[4:6], 16)
                                    )
                                rPr = run._r.get_or_add_rPr()
                                if is_ar_seg:
                                    rPr.set("lang", "ar-SA")
                                    _set_pptx_run_fonts(rPr, en_fam, cs_fam=ar_font)
                                else:
                                    _set_pptx_run_fonts(rPr, en_fam)

    if slide_count == 0:
        slide = prs.slides.add_slide(blank)
        slide_count = 1
        tb = slide.shapes.add_textbox(PptxInches(1.0), PptxInches(3.0), PptxInches(11.3), PptxInches(1.2))
        p = tb.text_frame.paragraphs[0]
        p.alignment = PP_ALIGN.CENTER
        p._p.get_or_add_pPr().set("rtl", "1")
        r = p.add_run()
        r.text = "لا توجد بيانات في الجدول"
        r.font.size = PptxPt(24)
        r.font.name = ar_font

    os.makedirs(os.path.dirname(os.path.abspath(out_pptx)), exist_ok=True)
    prs.save(out_pptx)
    _recompress_ooxml_zip(out_pptx)
    return {"ok": True, "output_path": out_pptx, "slides": slide_count}


# ---------------------------------------------------------------------------
# Universal Document / Image / PDF -> Editable XLSX
# ---------------------------------------------------------------------------


def _table_info_to_merges(tinfo: dict[str, Any]) -> list[tuple[int, int, int, int]]:
    R = int(tinfo["rows"])
    C = int(tinfo["cols"])
    merged_cells = tinfo.get("merged_cells")
    if merged_cells:
        out: list[tuple[int, int, int, int]] = []
        for (r0, c0, rs, cs) in merged_cells:
            if rs > 1 or cs > 1:
                out.append((r0, c0, min(R - 1, r0 + rs - 1), min(C - 1, c0 + cs - 1)))
        return out

    vmerge = tinfo.get("vmerge") or [[None] * C for _ in range(R)]
    hmerge = tinfo.get("hmerge")
    out = []
    covered: set[tuple[int, int]] = set()
    for r in range(R):
        for c in range(C):
            if (r, c) in covered:
                continue
            cs = int(hmerge[r][c]) if (hmerge and hmerge[r][c] and hmerge[r][c] > 1) else 1
            rs = 1
            if vmerge[r][c] == "restart":
                while (r + rs) < R and vmerge[r + rs][c] == "continue":
                    rs += 1
            if rs > 1 or cs > 1:
                out.append((r, c, min(R - 1, r + rs - 1), min(C - 1, c + cs - 1)))
                for rr in range(r, min(R, r + rs)):
                    for cc in range(c, min(C, c + cs)):
                        covered.add((rr, cc))
    return out


def _extract_docx_tables_and_text(src_path: str) -> list[dict[str, Any]]:
    """Extract body AND textbox (<wps:txbx>/<w:txbxContent>) Word tables without double-counting."""
    d = DocxDocument(src_path)
    all_tbls = d.element.body.xpath(".//w:tbl")
    top_tbls = [t for t in all_tbls if not t.xpath("ancestor::w:tbl")]

    results: list[dict[str, Any]] = []
    for ti, tbl_el in enumerate(top_tbls):
        tblPr = tbl_el.find(f"{{{_NS_W}}}tblPr")
        is_bidi_tbl = tblPr is not None and tblPr.find(f"{{{_NS_W}}}bidiVisual") is not None
        trs = tbl_el.findall(f"{{{_NS_W}}}tr")
        if not trs:
            continue

        parsed_rows: list[list[dict[str, Any]]] = []
        raw_vmerge: list[list[str | None]] = []
        raw_hspan: list[list[int]] = []
        any_fill = False

        for r_idx, tr in enumerate(trs):
            row_cells: list[dict[str, Any]] = []
            row_vm: list[str | None] = []
            row_hs: list[int] = []
            for tc in tr.findall(f"{{{_NS_W}}}tc"):
                tcPr = tc.find(f"{{{_NS_W}}}tcPr")
                gspan = 1
                vm_val = None
                fill_hex = None
                if tcPr is not None:
                    gs_el = tcPr.find(f"{{{_NS_W}}}gridSpan")
                    if gs_el is not None:
                        try:
                            gspan = max(1, int(gs_el.get(f"{{{_NS_W}}}val") or 1))
                        except ValueError:
                            gspan = 1
                    vm_el = tcPr.find(f"{{{_NS_W}}}vMerge")
                    if vm_el is not None:
                        vm_val = vm_el.get(f"{{{_NS_W}}}val") or "continue"
                    shd_el = tcPr.find(f"{{{_NS_W}}}shd")
                    if shd_el is not None:
                        f_raw = shd_el.get(f"{{{_NS_W}}}fill")
                        if f_raw and f_raw.lower() not in ("auto", "none", "clear"):
                            fill_hex = _safe_hex6(f_raw)
                            if fill_hex:
                                any_fill = True

                paras = tc.findall(f"{{{_NS_W}}}p")
                p_texts: list[str] = []
                cell_bold = False
                cell_color = None
                for p in paras:
                    t_parts = [t.text or "" for t in p.xpath(".//w:t")]
                    ptxt = sanitize_xml_text("".join(t_parts)).strip()
                    if ptxt:
                        p_texts.append(ptxt)
                    for rPr in p.xpath(".//w:rPr"):
                        if rPr.find(f"{{{_NS_W}}}b") is not None:
                            cell_bold = True
                        col_el = rPr.find(f"{{{_NS_W}}}color")
                        if col_el is not None and not cell_color:
                            cell_color = _safe_hex6(col_el.get(f"{{{_NS_W}}}val"))

                full_txt = "\n".join(p_texts)
                cdict = _make_cell_dict(
                    text=full_txt,
                    bold=cell_bold,
                    font_color=cell_color,
                    fill_color=fill_hex,
                )
                row_cells.append(cdict)
                row_vm.append(vm_val)
                row_hs.append(gspan)
                for _ in range(gspan - 1):
                    row_cells.append(_make_cell_dict())
                    row_vm.append(vm_val)
                    row_hs.append(0)

            parsed_rows.append(row_cells)
            raw_vmerge.append(row_vm)
            raw_hspan.append(row_hs)

        n_rows = len(parsed_rows)
        n_cols = max((len(r) for r in parsed_rows), default=0)
        if n_rows == 0 or n_cols == 0:
            continue
        for r in parsed_rows:
            while len(r) < n_cols:
                r.append(_make_cell_dict())
        for vm in raw_vmerge:
            while len(vm) < n_cols:
                vm.append(None)
        for hs in raw_hspan:
            while len(hs) < n_cols:
                hs.append(1)

        merges = _table_info_to_merges({
            "rows": n_rows,
            "cols": n_cols,
            "vmerge": raw_vmerge,
            "hmerge": raw_hspan,
        })
        all_txt = " ".join(c["text"] for r in parsed_rows[:25] for c in r if c["text"])
        is_rtl = is_bidi_tbl or _is_rtl_text(all_txt)
        results.append({
            "title": f"Table_{ti + 1}",
            "rows": parsed_rows,
            "merges": merges,
            "is_rtl": is_rtl,
            "has_styled_cells": any_fill,
            "border_hex": None,
            "col_count": n_cols,
            "can_stitch": False,
        })

    if not results:
        lines = [
            [_make_cell_dict(text=sanitize_xml_text(p.text).strip())]
            for p in d.paragraphs
            if sanitize_xml_text(p.text).strip()
        ]
        if lines:
            all_txt = " ".join(r[0]["text"] for r in lines[:25])
            is_rtl = _is_rtl_text(all_txt)
            hdr = [[_make_cell_dict(text=("المحتوى" if is_rtl else "Content"), bold=True)]]
            results.append({
                "title": "Content",
                "rows": hdr + lines,
                "merges": [],
                "is_rtl": is_rtl,
                "has_styled_cells": False,
                "border_hex": None,
                "col_count": 1,
                "can_stitch": False,
            })
    return results


def _iter_pptx_shapes_recursive(shapes):
    for sh in shapes:
        if getattr(sh, "shape_type", None) == 6 or hasattr(sh, "shapes"):
            yield from _iter_pptx_shapes_recursive(sh.shapes)
        else:
            yield sh


def _extract_pptx_tables_and_text(src_path: str) -> list[dict[str, Any]]:
    prs = Presentation(src_path)
    results: list[dict[str, Any]] = []

    for si, sl in enumerate(prs.slides, start=1):
        t_idx = 0
        slide_lines: list[list[dict[str, Any]]] = []
        for sh in _iter_pptx_shapes_recursive(sl.shapes):
            if getattr(sh, "has_table", False):
                t_idx += 1
                tbl = sh.table
                tblPr = tbl._tbl.tblPr
                is_rtl_tbl = (tblPr is not None and tblPr.get("rtl") == "1")
                n_rows = len(tbl.rows)
                n_cols = len(tbl.columns)
                rows_grid: list[list[dict[str, Any]]] = []
                merges: list[tuple[int, int, int, int]] = []
                any_fill = False

                for r_i in range(n_rows):
                    row_cells: list[dict[str, Any]] = []
                    for c_i in range(n_cols):
                        cell = tbl.cell(r_i, c_i)
                        if getattr(cell, "is_merge_origin", False):
                            rs = max(1, int(getattr(cell, "span_height", 1) or 1))
                            cs = max(1, int(getattr(cell, "span_width", 1) or 1))
                            if rs > 1 or cs > 1:
                                merges.append((r_i, c_i, min(n_rows - 1, r_i + rs - 1), min(n_cols - 1, c_i + cs - 1)))

                        fill_hex = None
                        try:
                            if cell.fill.type == 1:  # MSO_FILL.SOLID
                                rgb = cell.fill.fore_color.rgb
                                if rgb:
                                    fill_hex = str(rgb)
                                    any_fill = True
                        except Exception:
                            pass

                        txt = "" if getattr(cell, "is_spanned", False) else sanitize_xml_text(cell.text).strip()
                        bold = False
                        fcolor = None
                        if not getattr(cell, "is_spanned", False) and cell.text_frame:
                            for p in cell.text_frame.paragraphs:
                                for run in p.runs:
                                    if run.font.bold:
                                        bold = True
                                    try:
                                        if run.font.color and run.font.color.rgb and not fcolor:
                                            fcolor = str(run.font.color.rgb)
                                    except Exception:
                                        pass
                        row_cells.append(_make_cell_dict(text=txt, bold=bold, font_color=fcolor, fill_color=fill_hex))
                    rows_grid.append(row_cells)

                if rows_grid:
                    all_txt = " ".join(c["text"] for r in rows_grid[:25] for c in r if c["text"])
                    is_rtl = is_rtl_tbl or _is_rtl_text(all_txt)
                    results.append({
                        "title": f"Slide{si}_T{t_idx}",
                        "rows": rows_grid,
                        "merges": merges,
                        "is_rtl": is_rtl,
                        "has_styled_cells": any_fill,
                        "border_hex": None,
                        "col_count": n_cols,
                        "can_stitch": False,
                    })
            elif getattr(sh, "has_text_frame", False):
                txt = sanitize_xml_text(sh.text_frame.text).strip()
                if txt:
                    slide_lines.append([_make_cell_dict(text=f"{si}"), _make_cell_dict(text=txt)])

        if t_idx == 0 and slide_lines:
            all_txt = " ".join(r[1]["text"] for r in slide_lines[:25])
            is_rtl = _is_rtl_text(all_txt)
            hdr = [
                _make_cell_dict(text=("الشريحة" if is_rtl else "Slide"), bold=True),
                _make_cell_dict(text=("المحتوى" if is_rtl else "Content"), bold=True),
            ]
            results.append({
                "title": f"Slide_{si}",
                "rows": [hdr] + slide_lines,
                "merges": [],
                "is_rtl": is_rtl,
                "has_styled_cells": False,
                "border_hex": None,
                "col_count": 2,
                "can_stitch": False,
            })
    return results


def _tinfo_to_sheet_dict(
    tinfo: dict[str, Any],
    visual_lines: list[dict[str, Any]],
    title: str,
) -> dict[str, Any]:
    tb = tinfo["bbox"]
    col_xs = tinfo["col_xs"]
    row_ys = tinfo["row_ys"]
    R = int(tinfo["rows"])
    C = int(tinfo["cols"])
    vmerge = tinfo["vmerge"]
    hmerge = tinfo.get("hmerge")
    cell_fills = tinfo.get("cell_fills") or [[None] * C for _ in range(R)]
    border_hex = _safe_hex6(tinfo.get("border_hex"))

    cell_entries: dict[tuple[int, int], list[tuple[float, str, bool, str | None]]] = {}
    sample_texts: list[str] = []

    if tinfo.get("is_raster_table") and tinfo.get("raster_cell_lines"):
        for (rk, ck), lns_r in tinfo["raster_cell_lines"].items():
            for ln in lns_r:
                spans = ln.get("spans") or []
                t_str = sanitize_xml_text("".join(str(s.get("text") or "") for s in spans)).strip()
                if not t_str:
                    continue
                sample_texts.append(t_str)
                sp0 = spans[0] if spans else {}
                bold = bool((int(sp0.get("flags") or 0) & 16) or "bold" in str(sp0.get("font") or "").lower())
                col_int = sp0.get("color")
                fcolor = f"{int(col_int):06X}" if isinstance(col_int, int) else None
                cell_entries.setdefault((rk, ck), []).append((float(ln["bbox"][1]), t_str, bold, fcolor))
    else:
        for ln in visual_lines:
            lx0, ly0, lx1, ly1 = ln["bbox"]
            lcx = (lx0 + lx1) * 0.5
            lcy = (ly0 + ly1) * 0.5
            if (tb.x0 - 3.0) <= lcx <= (tb.x1 + 3.0) and (tb.y0 - 3.0) <= lcy <= (tb.y1 + 3.0):
                r_hit = min(R - 1, max(0, next((i for i in range(R) if row_ys[i] - 2.0 <= lcy <= row_ys[i + 1] + 2.0), 0)))
                c_hit = min(C - 1, max(0, next((j for j in range(C) if col_xs[j] - 2.0 <= lcx <= col_xs[j + 1] + 2.0), 0)))
                while r_hit > 0 and vmerge[r_hit][c_hit] == "continue":
                    r_hit -= 1
                if hmerge:
                    while c_hit > 0 and hmerge[r_hit][c_hit] == 0:
                        c_hit -= 1
                spans = ln.get("spans") or []
                t_str = sanitize_xml_text("".join(str(s.get("text") or "") for s in spans)).strip()
                if not t_str:
                    continue
                sample_texts.append(t_str)
                sp0 = spans[0] if spans else {}
                bold = bool((int(sp0.get("flags") or 0) & 16) or "bold" in str(sp0.get("font") or "").lower())
                col_int = sp0.get("color")
                fcolor = f"{int(col_int):06X}" if isinstance(col_int, int) else None
                cell_entries.setdefault((r_hit, c_hit), []).append((float(ly0), t_str, bold, fcolor))

    is_rtl = _is_rtl_text(" ".join(sample_texts))
    col_order = list(range(C - 1, -1, -1)) if is_rtl else list(range(C))
    has_any_fill = any(cell_fills[r][c] for r in range(R) for c in range(C))

    rows_grid: list[list[dict[str, Any]]] = []
    for r_i in range(R):
        row_cells: list[dict[str, Any]] = []
        for c_i in col_order:
            fill_hex = _safe_hex6(cell_fills[r_i][c_i]) if r_i < len(cell_fills) and c_i < len(cell_fills[r_i]) else None
            if vmerge[r_i][c_i] == "continue" or (hmerge and hmerge[r_i][c_i] == 0):
                row_cells.append(_make_cell_dict(fill_color=fill_hex))
                continue
            entries = sorted(cell_entries.get((r_i, c_i), []), key=lambda x: x[0])
            txt = "\n".join(e[1] for e in entries)
            bold = any(e[2] for e in entries) or (r_i == 0)
            fcolor = next((e[3] for e in entries if e[3]), None)
            row_cells.append(_make_cell_dict(text=txt, bold=bold, font_color=fcolor, fill_color=fill_hex))
        rows_grid.append(row_cells)

    raw_merges = _table_info_to_merges(tinfo)
    mapped_merges: list[tuple[int, int, int, int]] = []
    for (r0, c0, r1, c1) in raw_merges:
        if is_rtl:
            mc0 = C - 1 - c1
            mc1 = C - 1 - c0
        else:
            mc0, mc1 = c0, c1
        mapped_merges.append((r0, mc0, r1, mc1))

    return {
        "title": title,
        "rows": rows_grid,
        "merges": mapped_merges,
        "is_rtl": is_rtl,
        "has_styled_cells": has_any_fill,
        "border_hex": border_hex,
        "col_count": C,
        "can_stitch": True,
    }


def _borderless_pymupdf_tables(page: pymupdf.Page, existing_tables: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Fallback borderless text-grid table detector when ruled table detection finds nothing."""
    pr = page.rect
    existing_rects = [t["bbox"] for t in existing_tables]
    out: list[dict[str, Any]] = []
    try:
        tf = page.find_tables(vertical_strategy="text", horizontal_strategy="text")
        raw_tables = tf.tables if tf else []
    except Exception:
        return []

    for tbl in raw_tables:
        tb = pymupdf.Rect(tbl.bbox)
        n_rows = len(tbl.rows)
        n_cols = int(getattr(tbl, "col_count", 0) or 0)
        if n_rows < 2 or n_cols < 2:
            continue
        if tb.width > pr.width * 0.94 and tb.height > pr.height * 0.92:
            continue
        if tb.width < 60.0 or tb.height < 35.0:
            continue
        if any((er & tb).get_area() > 0.35 * tb.get_area() for er in existing_rects):
            continue

        extracted = tbl.extract() or []
        non_empty = sum(1 for row in extracted for cell in row if (cell or "").strip())
        if non_empty < max(4, int(n_rows * n_cols * 0.50)):
            continue

        xs: list[float] = [float(tb.x0), float(tb.x1)]
        ys: list[float] = [float(tb.y0), float(tb.y1)]
        for row in tbl.rows:
            rb = row.bbox
            ys.extend((float(rb[1]), float(rb[3])))
            for c in row.cells:
                if c is not None:
                    xs.extend((float(c[0]), float(c[2])))
                    ys.extend((float(c[1]), float(c[3])))

        xs.sort()
        ys.sort()
        col_xs = [xs[0]]
        for x in xs[1:]:
            if x - col_xs[-1] >= 8.0:
                col_xs.append(x)
        row_ys = [ys[0]]
        for y in ys[1:]:
            if y - row_ys[-1] >= 8.0:
                row_ys.append(y)
        if len(col_xs) < 3 or len(row_ys) < 3:
            continue

        R = len(row_ys) - 1
        C = len(col_xs) - 1
        out.append({
            "bbox": tb,
            "col_xs": col_xs,
            "row_ys": row_ys,
            "rows": R,
            "cols": C,
            "cell_fills": [[None] * C for _ in range(R)],
            "vmerge": [[None] * C for _ in range(R)],
            "hmerge": None,
            "border_hex": None,
        })
    return out


def _stitch_consecutive_tables(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge consecutive multi-page tables that share identical column count & matching header or continuation."""
    if len(items) <= 1:
        return items
    stitched: list[dict[str, Any]] = []
    for item in items:
        if not stitched:
            stitched.append(item)
            continue
        prev = stitched[-1]
        if (
            prev.get("can_stitch")
            and item.get("can_stitch")
            and prev["col_count"] == item["col_count"]
            and prev["col_count"] >= 2
            and prev.get("_page_idx") is not None
            and item.get("_page_idx") == prev.get("_page_idx") + 1
            and item.get("_is_first_on_page")
            and prev.get("_is_last_on_page")
            and not prev.get("_page_had_trailing_text")
        ):
            prev_hdr = [c["text"].strip() for c in prev["rows"][0]]
            cur_hdr = [c["text"].strip() for c in item["rows"][0]]
            same_hdr = any(prev_hdr) and prev_hdr == cur_hdr
            row_offset = len(prev["rows"])
            if same_hdr:
                add_rows = item["rows"][1:]
                adj_merges = [
                    (r0 + row_offset - 1, c0, r1 + row_offset - 1, c1)
                    for (r0, c0, r1, c1) in item["merges"]
                    if r0 >= 1
                ]
            else:
                add_rows = item["rows"]
                adj_merges = [
                    (r0 + row_offset, c0, r1 + row_offset, c1)
                    for (r0, c0, r1, c1) in item["merges"]
                ]
            prev["rows"].extend(add_rows)
            prev["merges"].extend(adj_merges)
            prev["_page_idx"] = item["_page_idx"]
            prev["_is_last_on_page"] = item["_is_last_on_page"]
            prev["_page_had_trailing_text"] = item["_page_had_trailing_text"]
        else:
            stitched.append(item)
    return stitched


def _ocr_lines_to_sheet(ocr_lines: list[dict[str, Any]], title: str = "Extracted_OCR") -> dict[str, Any]:
    """Cluster bilingual OCR word boxes by Y-rows and X-columns into real multi-column Excel rows."""
    if not ocr_lines:
        return {
            "title": title,
            "rows": [[_make_cell_dict(text="لا توجد بيانات")]],
            "merges": [],
            "is_rtl": True,
            "has_styled_cells": False,
            "border_hex": None,
            "col_count": 1,
            "can_stitch": False,
        }

    all_txt = " ".join(str(ln.get("text") or "") for ln in ocr_lines)
    is_rtl = _is_rtl_text(all_txt)

    # Split each OCR line into horizontal cell segments when word gaps exceed column spacing
    segments: list[tuple[float, float, float, str]] = []  # (y_mid, x0, x1, text)
    for ln in ocr_lines:
        words = sorted(ln.get("words") or [], key=lambda w: float(w.get("x", 0.0)))
        bx0, by0, bx1, by1 = ln.get("bbox_px", (0.0, 0.0, 0.0, 0.0))
        y_mid = (float(by0) + float(by1)) * 0.5
        if len(words) <= 1:
            txt = sanitize_xml_text(str(ln.get("text") or "")).strip()
            if txt:
                segments.append((y_mid, float(bx0), float(bx1), txt))
            continue

        med_h = max(10.0, sorted(float(w.get("h", 14.0)) for w in words)[len(words) // 2])
        gap_thresh = max(18.0, med_h * 1.45)
        groups: list[list[dict[str, Any]]] = [[words[0]]]
        for w in words[1:]:
            prev_w = groups[-1][-1]
            gap = float(w["x"]) - (float(prev_w["x"]) + float(prev_w["w"]))
            if gap > gap_thresh:
                groups.append([w])
            else:
                groups[-1].append(w)

        for grp in groups:
            gx0 = min(float(w["x"]) for w in grp)
            gx1 = max(float(w["x"]) + float(w["w"]) for w in grp)
            if is_rtl:
                # Re-order visual LTR words back to logical RTL inside multi-word Arabic cell
                from .arabic_ocr import _fix_rtl_punctuation, order_bidi_words

                ordered = order_bidi_words(grp)
                gtxt = _fix_rtl_punctuation(" ".join(w["t"] for w in ordered), is_ocr=True)
            else:
                gtxt = " ".join(w["t"] for w in grp)
            gtxt = sanitize_xml_text(gtxt).strip()
            if gtxt:
                segments.append((y_mid, gx0, gx1, gtxt))

    if not segments:
        return _ocr_lines_to_sheet([], title=title)

    # Group segments into Y-rows
    segments.sort(key=lambda s: s[0])
    row_groups: list[list[tuple[float, float, float, str]]] = [[segments[0]]]
    for seg in segments[1:]:
        avg_y = sum(s[0] for s in row_groups[-1]) / len(row_groups[-1])
        if abs(seg[0] - avg_y) <= 14.0:
            row_groups[-1].append(seg)
        else:
            row_groups.append([seg])

    multi_seg_rows = sum(1 for rg in row_groups if len(rg) >= 2)
    if multi_seg_rows >= 2:
        # Cluster segment X-centers into stable column bins
        x_centers = sorted((s[1] + s[2]) * 0.5 for rg in row_groups for s in rg)
        col_centers: list[list[float]] = [[x_centers[0]]]
        for xc in x_centers[1:]:
            if xc - (sum(col_centers[-1]) / len(col_centers[-1])) <= 48.0:
                col_centers[-1].append(xc)
            else:
                col_centers.append([xc])
        bins = [sum(c) / len(c) for c in col_centers]
        if is_rtl:
            bins.sort(reverse=True)
        n_cols = len(bins)
        grid: list[list[dict[str, Any]]] = []
        for rg in row_groups:
            row_buckets: list[list[str]] = [[] for _ in range(n_cols)]
            for _ym, x0, x1, txt in rg:
                xc = (x0 + x1) * 0.5
                best_ci = min(range(n_cols), key=lambda ci: abs(xc - bins[ci]))
                row_buckets[best_ci].append(txt)
            grid.append([_make_cell_dict(text=" ".join(b).strip()) for b in row_buckets])
    else:
        n_cols = 1
        grid = []
        for rg in row_groups:
            rg_sorted = sorted(rg, key=lambda s: -s[1] if is_rtl else s[1])
            txt = " ".join(s[3] for s in rg_sorted).strip()
            if txt:
                grid.append([_make_cell_dict(text=txt)])

    return {
        "title": title,
        "rows": grid,
        "merges": [],
        "is_rtl": is_rtl,
        "has_styled_cells": False,
        "border_hex": None,
        "col_count": n_cols,
        "can_stitch": False,
    }


def _extract_text_file_tables(src_path: str) -> list[dict[str, Any]]:
    raw = _read_text_auto(src_path)
    lines = [ln.rstrip() for ln in raw.splitlines()]
    non_empty = [ln for ln in lines if ln.strip()]
    if not non_empty:
        return []

    is_rtl = _is_rtl_text("\n".join(non_empty[:40]))

    # Check Markdown pipe tables or tab/multi-space tabular rows
    pipe_rows: list[list[str]] = []
    for ln in non_empty:
        s = ln.strip()
        if s.startswith("|") and s.endswith("|") and s.count("|") >= 2:
            cells = [c.strip() for c in s.strip("|").split("|")]
            if all(re.fullmatch(r":?-{2,}:?", c or "") for c in cells):
                continue
            pipe_rows.append(cells)

    if len(pipe_rows) >= 2:
        n_cols = max(len(r) for r in pipe_rows)
        grid = [
            [_make_cell_dict(text=(r[c] if c < len(r) else ""), bold=(ri == 0)) for c in range(n_cols)]
            for ri, r in enumerate(pipe_rows)
        ]
        return [{
            "title": os.path.splitext(os.path.basename(src_path))[0] or "Table",
            "rows": grid,
            "merges": [],
            "is_rtl": is_rtl,
            "has_styled_cells": False,
            "border_hex": None,
            "col_count": n_cols,
            "can_stitch": False,
        }]

    tab_lines = [ln for ln in non_empty if "\t" in ln]
    if len(tab_lines) >= max(2, len(non_empty) // 2):
        split_rows = [[c.strip() for c in ln.split("\t")] for ln in non_empty]
    elif sum(1 for ln in non_empty if re.search(r"\S\s{2,}\S", ln)) >= max(2, len(non_empty) // 2):
        split_rows = [[c.strip() for c in re.split(r"\s{2,}", ln.strip())] for ln in non_empty]
    else:
        hdr = ["المحتوى" if is_rtl else "Content"]
        split_rows = [hdr] + [[ln.strip()] for ln in non_empty]

    n_cols = max(len(r) for r in split_rows)
    grid = [
        [_make_cell_dict(text=(r[c] if c < len(r) else ""), bold=(ri == 0)) for c in range(n_cols)]
        for ri, r in enumerate(split_rows)
    ]
    return [{
        "title": os.path.splitext(os.path.basename(src_path))[0] or "Content",
        "rows": grid,
        "merges": [],
        "is_rtl": is_rtl,
        "has_styled_cells": False,
        "border_hex": None,
        "col_count": n_cols,
        "can_stitch": False,
    }]


def document_to_xlsx(src_path: str, out_xlsx: str) -> dict[str, Any]:
    """Extract tables or structured data from ANY document/spreadsheet/vector/image into 100% editable Excel (.xlsx)."""
    ext = os.path.splitext(src_path)[1].lower()
    wb = openpyxl.Workbook()
    ws_default = wb.active
    added_sheets = 0
    used_sheet_names: set[str] = set()

    ar_font_name = _resolve_office_font("Tahoma", is_arabic=True)
    en_font_name = _resolve_office_font("Segoe UI", is_arabic=False)

    def _unique_sheet_name(raw_title: str) -> str:
        base = "".join(ch for ch in (raw_title or "") if ch not in r"[]:*?/\\").strip() or f"Sheet{added_sheets + 1}"
        cand = base[:31]
        if cand.lower() not in used_sheet_names:
            used_sheet_names.add(cand.lower())
            return cand
        n = 2
        while True:
            suffix = f"_{n}"
            cand = base[: 31 - len(suffix)] + suffix
            if cand.lower() not in used_sheet_names:
                used_sheet_names.add(cand.lower())
                return cand
            n += 1

    def _write_rich_sheet(sh: dict[str, Any]):
        nonlocal added_sheets
        safe = _unique_sheet_name(sh.get("title") or sh.get("name") or f"Sheet{added_sheets + 1}")
        ws = ws_default if added_sheets == 0 else wb.create_sheet(title=safe)
        if added_sheets == 0:
            ws.title = safe
        added_sheets += 1

        rows = sh.get("rows") or []
        if not rows:
            rows = [[_make_cell_dict(text="لا توجد بيانات")]]
        max_cols = max((len(r) for r in rows), default=1)
        sample_txt = " ".join(
            str(c.get("text") or "")
            for r in rows[:30]
            for c in r
            if isinstance(c, dict) and c.get("text")
        )
        is_rtl = bool(sh.get("is_rtl")) or _is_rtl_text(sample_txt)
        if is_rtl:
            ws.views.sheetView[0].rightToLeft = True

        has_styled = bool(sh.get("has_styled_cells"))
        brd_hex = _safe_hex6(sh.get("border_hex")) or _CORP_BORDER_HEX
        thin_side = Side(style="thin", color=brd_hex)
        cell_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

        col_lens = [10.0] * max_cols
        src_col_widths = sh.get("col_widths")
        if src_col_widths:
            for ci in range(min(max_cols, len(src_col_widths))):
                col_lens[ci] = max(8.0, min(54.0, float(src_col_widths[ci])))

        # Track text per cell for explicit wrapped row heights after column widths are finalized
        cell_texts_for_h: list[list[str]] = []

        for ri, row in enumerate(rows, start=1):
            row_txts: list[str] = []
            for ci in range(1, max_cols + 1):
                cdict = row[ci - 1] if (ci - 1) < len(row) else _make_cell_dict()
                txt = sanitize_xml_text(str(cdict.get("text") or "")).strip()
                row_txts.append(txt)

                raw_val = cdict.get("raw_val")
                cell = ws.cell(row=ri, column=ci)
                if raw_val is not None and not isinstance(raw_val, str):
                    cell.value = raw_val
                    if cdict.get("num_fmt"):
                        cell.number_format = cdict["num_fmt"]
                elif cdict.get("is_formula") and isinstance(raw_val, str) and raw_val.startswith("="):
                    cell.value = raw_val
                else:
                    val, num_fmt, is_lit = _coerce_excel_value(txt)
                    cell.value = val
                    if is_lit:
                        cell.data_type = "s"
                    if num_fmt:
                        cell.number_format = num_fmt

                cell.border = cell_border

                fill_hex = _safe_hex6(cdict.get("fill_color"))
                fcolor = _safe_hex6(cdict.get("font_color"))
                is_bold = bool(cdict.get("bold"))
                is_italic = bool(cdict.get("italic"))

                if not has_styled and not fill_hex and ri == 1:
                    fill_hex = _CORP_HDR_FILL
                    fcolor = fcolor or _CORP_HDR_TEXT
                    is_bold = True
                if fill_hex:
                    cell.fill = PatternFill(start_color=fill_hex, end_color=fill_hex, fill_type="solid")
                    if not fcolor and _luminance_hex(fill_hex) < 120.0:
                        fcolor = "FFFFFF"

                cell_rtl = _is_rtl_text(txt) or (is_rtl and not any("a" <= ch.lower() <= "z" for ch in txt))
                fname = ar_font_name if cell_rtl else en_font_name
                if cdict.get("font_name"):
                    fname = _resolve_office_font(cdict["font_name"], is_arabic=cell_rtl, bold=is_bold, italic=is_italic)
                fsize = float(cdict.get("font_size") or 11.0)
                cell.font = Font(
                    name=fname,
                    bold=is_bold,
                    italic=is_italic,
                    color=(fcolor or _CORP_BODY_TEXT),
                    size=max(8.0, min(22.0, fsize)),
                )

                ha = cdict.get("h_align")
                if ha not in ("left", "center", "right", "justify"):
                    ha = "center" if (ri == 1) else ("right" if cell_rtl else "left")
                va = cdict.get("v_align")
                if va not in ("top", "center", "bottom"):
                    va = "center"
                cell.alignment = Alignment(horizontal=ha, vertical=va, wrap_text=True)

                if txt and not src_col_widths:
                    longest = max((len(p) for p in txt.splitlines()), default=len(txt))
                    col_lens[ci - 1] = max(col_lens[ci - 1], min(54.0, float(longest) + 4.0))
            cell_texts_for_h.append(row_txts)

        for ci, w_ch in enumerate(col_lens, start=1):
            ws.column_dimensions[get_column_letter(ci)].width = float(w_ch)

        src_row_heights = sh.get("row_heights")
        for ri, row_txts in enumerate(cell_texts_for_h, start=1):
            max_wrapped_lines = 1
            for ci, txt in enumerate(row_txts):
                if not txt:
                    continue
                eff_w = max(8.0, col_lens[ci] - 2.0)
                lns = 0
                for part in txt.splitlines():
                    lns += max(1, int((len(part) + eff_w - 1) // eff_w))
                max_wrapped_lines = max(max_wrapped_lines, lns)
            calc_h = max(20.0, 6.0 + max_wrapped_lines * 16.5)
            if src_row_heights and (ri - 1) < len(src_row_heights):
                calc_h = max(calc_h, float(src_row_heights[ri - 1]))
            ws.row_dimensions[ri].height = min(320.0, calc_h)

        for (r0, c0, r1, c1) in (sh.get("merges") or []):
            if r1 > r0 or c1 > c0:
                try:
                    ws.merge_cells(start_row=r0 + 1, start_column=c0 + 1, end_row=r1 + 1, end_column=c1 + 1)
                except Exception:
                    pass

    if ext in (".csv", ".tsv", ".xls", ".xlsx", ".xlsm"):
        for sh in _read_spreadsheet_sheets(src_path):
            _write_rich_sheet(sh)
    elif ext in (".doc", ".rtf"):
        with tempfile.TemporaryDirectory(prefix="cdrop_doc2xl_") as tmp:
            modern_docx = os.path.join(tmp, "converted.docx")
            legacy_office_to_modern(src_path, modern_docx)
            for sh in _extract_docx_tables_and_text(modern_docx):
                _write_rich_sheet(sh)
    elif ext == ".docx":
        for sh in _extract_docx_tables_and_text(src_path):
            _write_rich_sheet(sh)
    elif ext == ".ppt":
        with tempfile.TemporaryDirectory(prefix="cdrop_ppt2xl_") as tmp:
            modern_pptx = os.path.join(tmp, "converted.pptx")
            legacy_office_to_modern(src_path, modern_pptx)
            for sh in _extract_pptx_tables_and_text(modern_pptx):
                _write_rich_sheet(sh)
    elif ext == ".pptx":
        for sh in _extract_pptx_tables_and_text(src_path):
            _write_rich_sheet(sh)
    elif ext in _IMAGE_EXTS:
        from .raster_table import detect_tables_in_image_file

        rtables = detect_tables_in_image_file(src_path)
        if rtables:
            for ti, tinfo in enumerate(rtables):
                _write_rich_sheet(_tinfo_to_sheet_dict(tinfo, [], f"Table_{ti + 1}"))
        else:
            ocr_lines = ocr_image_bilingual_lines(src_path)
            _write_rich_sheet(_ocr_lines_to_sheet(ocr_lines, title="Image_Data"))
    elif ext in (".txt", ".md"):
        for sh in _extract_text_file_tables(src_path):
            _write_rich_sheet(sh)
    else:
        from .raster_table import detect_raster_tables_on_page
        from .vector_to_docx import _detect_real_tables
        from .vector_to_pptx import (
            _flatten_and_merge_row_lines,
            _rescue_garbled_lines_on_page,
            open_as_vector_pdf,
        )

        extracted_sheets: list[dict[str, Any]] = []
        with tempfile.TemporaryDirectory(prefix="cdrop_to_xl_") as tmp:
            doc = open_as_vector_pdf(src_path, tmp)
            try:
                for pi in range(doc.page_count):
                    page = doc[pi]
                    tdict = page.get_text("dict") or {}
                    raw_lines = _flatten_and_merge_row_lines(tdict.get("blocks") or [])
                    visual_lines = _rescue_garbled_lines_on_page(page, raw_lines, tmp, doc=doc)
                    drawings = page.get_drawings() or []

                    tables = _detect_real_tables(page, drawings)
                    raster_tables, _ = detect_raster_tables_on_page(page, doc, tmp, existing_tables=tables)
                    tables.extend(raster_tables)
                    if not tables and len(visual_lines) >= 4:
                        tables.extend(_borderless_pymupdf_tables(page, tables))

                    if tables:
                        tables.sort(key=lambda t: (float(t["bbox"].y0), float(t["bbox"].x0)))
                        last_tbl_y1 = max(float(t["bbox"].y1) for t in tables)
                        had_trailing_txt = any(
                            float(ln["bbox"][1]) > last_tbl_y1 + 12.0
                            and sanitize_xml_text("".join(str(s.get("text") or "") for s in ln["spans"])).strip()
                            for ln in visual_lines
                        )
                        for ti, tinfo in enumerate(tables):
                            sh_dict = _tinfo_to_sheet_dict(tinfo, visual_lines, f"Page{pi + 1}_T{ti + 1}")
                            sh_dict["_page_idx"] = pi
                            sh_dict["_is_first_on_page"] = (ti == 0)
                            sh_dict["_is_last_on_page"] = (ti == len(tables) - 1)
                            sh_dict["_page_had_trailing_text"] = had_trailing_txt
                            extracted_sheets.append(sh_dict)
                    elif visual_lines:
                        sorted_lns = sorted(visual_lines, key=lambda l: (round(l["bbox"][1], 1), -l["bbox"][2]))
                        lines_out: list[list[dict[str, Any]]] = []
                        for ln in sorted_lns:
                            t_str = sanitize_xml_text("".join(str(s.get("text") or "") for s in ln["spans"])).strip()
                            if t_str:
                                lines_out.append([_make_cell_dict(text=t_str)])
                        if lines_out:
                            all_txt = " ".join(r[0]["text"] for r in lines_out[:25])
                            is_rtl = _is_rtl_text(all_txt)
                            hdr = [[_make_cell_dict(text=("المحتوى" if is_rtl else "Content"), bold=True)]]
                            extracted_sheets.append({
                                "title": f"Page_{pi + 1}",
                                "rows": hdr + lines_out,
                                "merges": [],
                                "is_rtl": is_rtl,
                                "has_styled_cells": False,
                                "border_hex": None,
                                "col_count": 1,
                                "can_stitch": False,
                            })
            finally:
                doc.close()

        for sh in _stitch_consecutive_tables(extracted_sheets):
            _write_rich_sheet(sh)

    if added_sheets == 0:
        _write_rich_sheet({"title": "Sheet1", "rows": [[_make_cell_dict(text="لا توجد بيانات")]], "is_rtl": True})

    os.makedirs(os.path.dirname(os.path.abspath(out_xlsx)), exist_ok=True)
    wb.save(out_xlsx)
    return {"ok": True, "output_path": out_xlsx, "sheets": added_sheets}


# ---------------------------------------------------------------------------
# Multi-Page Lossless Vector SVG Export
# ---------------------------------------------------------------------------


def _postprocess_svg_xml(svg_text: str) -> bytes:
    """Clean subset font prefixes (ABCDEE+Font -> Font) and ensure valid UTF-8 XML."""
    def _strip_subset(val: str) -> str:
        return _SUBSET_FONT_RE.sub(r"\1", val)

    try:
        parser = etree.XMLParser(remove_blank_text=False, recover=True, huge_tree=True)
        root = etree.fromstring(svg_text.encode("utf-8"), parser=parser)
        if root is not None:
            for el in root.iter():
                ff = el.get("font-family")
                if ff and "+" in ff:
                    el.set("font-family", _strip_subset(ff))
                st = el.get("style")
                if st and "+" in st:
                    el.set("style", _strip_subset(st))
                if el.tag == f"{{{_NS_SVG}}}style" and el.text and "+" in el.text:
                    el.text = _strip_subset(el.text)
            return etree.tostring(root, encoding="utf-8", xml_declaration=True, pretty_print=False)
    except Exception:
        pass
    cleaned = _strip_subset(svg_text)
    return cleaned.encode("utf-8")


def _try_running_illustrator_svg(src_path: str, out_svg: str, page_count: int) -> list[str] | None:
    """Use already-running Adobe Illustrator (never cold-launch) for native multi-artboard SVG export."""
    if page_count != 1:
        return None
    try:
        import pythoncom
        import win32com.client
    except Exception:
        return None

    pythoncom.CoInitialize()
    try:
        try:
            ai = win32com.client.GetActiveObject("Illustrator.Application")
        except Exception:
            return None
        doc = ai.Open(os.path.abspath(src_path))
        try:
            svg_opts = win32com.client.Dispatch("Illustrator.ExportOptionsSVG")
            try:
                svg_opts.EmbedRasterImages = True
                svg_opts.FontSubsetting = 0
            except Exception:
                pass
            # 6 = aiSVG
            doc.Export(os.path.abspath(out_svg), 6, svg_opts)
        finally:
            try:
                doc.Close(2)
            except Exception:
                pass
        if os.path.isfile(out_svg) and os.path.getsize(out_svg) > 80:
            raw = _read_text_auto(out_svg)
            cleaned = _postprocess_svg_xml(raw)
            with open(out_svg, "wb") as f:
                f.write(cleaned)
            return [out_svg]
    except Exception:
        return None
    finally:
        gc.collect()
        pythoncom.CoUninitialize()
    return None


def pdf_or_vector_to_svg(src_path: str, out_svg: str) -> dict[str, Any]:
    """Export ALL pages of .ai / .eps / .svg / .pdf as crisp 100% editable vector SVGs with repaired Arabic text."""
    from .to_illustrator import repair_pdf_for_vector_edit
    from .vector_to_pptx import open_as_vector_pdf

    ext = os.path.splitext(src_path)[1].lower()
    out_abs = os.path.abspath(out_svg)
    out_dir = os.path.dirname(out_abs)
    out_stem, out_ext = os.path.splitext(os.path.basename(out_abs))
    os.makedirs(out_dir, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="cdrop_svg_") as tmp:
        # Open source ONCE cleanly (no double-opening .ai files!)
        doc = open_as_vector_pdf(src_path, tmp)
        owns_doc = True
        try:
            page_count = doc.page_count
            if ext in (".ai", ".eps") and page_count == 1:
                ai_paths = _try_running_illustrator_svg(src_path, out_abs, page_count)
                if ai_paths:
                    return {
                        "ok": True,
                        "output_path": out_svg,
                        "output_paths": ai_paths,
                        "pages": page_count,
                    }

            needs_repair = (ext in (".ai", ".eps")) or any(
                is_garbled_text(doc[pi].get_text("text") or "") for pi in range(page_count)
            )
            render_doc = doc
            if needs_repair:
                tmp_in = os.path.join(tmp, "in.pdf")
                doc.save(tmp_in, deflate=True)
                doc.close()
                owns_doc = False
                rep_pdf = os.path.join(tmp, "repaired.pdf")
                try:
                    svg_src, _ = repair_pdf_for_vector_edit(tmp_in, rep_pdf)
                except Exception:
                    svg_src = tmp_in
                render_doc = pymupdf.open(svg_src)
                owns_doc = True

            output_paths: list[str] = []
            for pi in range(render_doc.page_count):
                target_svg = (
                    out_abs
                    if pi == 0
                    else os.path.join(out_dir, f"{out_stem} - p{pi + 1}{out_ext or '.svg'}")
                )
                svg_txt = render_doc[pi].get_svg_image(text_as_path=False)
                svg_bytes = _postprocess_svg_xml(svg_txt)
                with open(target_svg, "wb") as f:
                    f.write(svg_bytes)
                output_paths.append(out_svg if pi == 0 else target_svg)

            return {
                "ok": True,
                "output_path": out_svg,
                "output_paths": output_paths,
                "pages": render_doc.page_count,
            }
        finally:
            if owns_doc:
                try:
                    render_doc.close()
                except Exception:
                    try:
                        doc.close()
                    except Exception:
                        pass
