"""Universal Microsoft Office 100% Editable Bridge (.docx <-> .pptx <-> .xlsx <-> .pdf <-> .svg).

Uses installed Microsoft Word / PowerPoint / Excel COM for vector-exact PDF export,
plus native openpyxl / python-docx / python-pptx / PyMuPDF table & shape builders so EVERY
conversion produces 100% editable native Office files!
"""

from __future__ import annotations

import csv
import os
import tempfile
from typing import Any

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
import pymupdf
from docx import Document as DocxDocument
from docx.oxml import OxmlElement
from docx.oxml.ns import qn as docx_qn
from docx.shared import Inches, Pt, RGBColor as DocxRGB
from pptx import Presentation
from pptx.dml.color import RGBColor as PptxRGB
from pptx.oxml.ns import qn as pptx_qn
from pptx.util import Inches as PptxInches, Pt as PptxPt

from .arabic_ocr import has_arabic, sanitize_xml_text


def word_to_pdf(src_path: str, out_pdf: str) -> str:
    """Convert .docx / .doc / .rtf / .txt to crisp 100% vector PDF via Microsoft Word COM."""
    import pythoncom
    import win32com.client

    pythoncom.CoInitialize()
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
        doc = word.Documents.Open(os.path.abspath(src_path), ReadOnly=True, AddToRecentFiles=False)
        os.makedirs(os.path.dirname(os.path.abspath(out_pdf)), exist_ok=True)
        # 17 = wdFormatPDF
        doc.SaveAs2(os.path.abspath(out_pdf), FileFormat=17)
        if not os.path.isfile(out_pdf):
            raise RuntimeError("Word لم يُنشئ ملف PDF.")
        return out_pdf
    finally:
        if doc is not None:
            try:
                doc.Close(False)
            except Exception:
                pass
        if word is not None:
            try:
                word.Quit(False)
            except Exception:
                pass
        pythoncom.CoUninitialize()


def pptx_to_pdf(src_path: str, out_pdf: str) -> str:
    """Convert .pptx / .ppt to crisp 100% vector PDF via Microsoft PowerPoint COM."""
    import pythoncom
    import win32com.client

    pythoncom.CoInitialize()
    ppt = None
    pres = None
    try:
        ppt = win32com.client.DispatchEx("PowerPoint.Application")
        try:
            ppt.DisplayAlerts = 0
        except Exception:
            pass
        # WithWindow=False keeps PowerPoint completely invisible!
        pres = ppt.Presentations.Open(os.path.abspath(src_path), ReadOnly=True, Untitled=False, WithWindow=False)
        os.makedirs(os.path.dirname(os.path.abspath(out_pdf)), exist_ok=True)
        # 32 = ppSaveAsPDF
        pres.SaveAs(os.path.abspath(out_pdf), 32)
        if not os.path.isfile(out_pdf):
            raise RuntimeError("PowerPoint لم يُنشئ ملف PDF.")
        return out_pdf
    finally:
        if pres is not None:
            try:
                pres.Close()
            except Exception:
                pass
        if ppt is not None:
            try:
                ppt.Quit()
            except Exception:
                pass
        pythoncom.CoUninitialize()


def excel_to_pdf(src_path: str, out_pdf: str) -> str:
    """Convert .xlsx / .xls / .csv to crisp 100% vector PDF via Microsoft Excel COM."""
    import pythoncom
    import win32com.client

    pythoncom.CoInitialize()
    xl = None
    wb = None
    try:
        xl = win32com.client.DispatchEx("Excel.Application")
        xl.Visible = False
        xl.DisplayAlerts = False
        wb = xl.Workbooks.Open(os.path.abspath(src_path), ReadOnly=True)
        # Fit columns cleanly to 1 page wide per worksheet so tables never split awkwardly
        for ws in wb.Worksheets:
            try:
                ws.PageSetup.Zoom = False
                ws.PageSetup.FitToPagesWide = 1
                ws.PageSetup.FitToPagesTall = False
            except Exception:
                pass
        os.makedirs(os.path.dirname(os.path.abspath(out_pdf)), exist_ok=True)
        # 0 = xlTypePDF
        wb.ExportAsFixedFormat(0, os.path.abspath(out_pdf))
        if not os.path.isfile(out_pdf):
            raise RuntimeError("Excel لم يُنشئ ملف PDF.")
        return out_pdf
    finally:
        if wb is not None:
            try:
                wb.Close(False)
            except Exception:
                pass
        if xl is not None:
            try:
                xl.Quit()
            except Exception:
                pass
        pythoncom.CoUninitialize()


def _read_spreadsheet_sheets(src_path: str) -> list[tuple[str, list[list[str]]]]:
    """Read .xlsx or .csv into [(sheet_name, rows_of_strings), ...]."""
    ext = os.path.splitext(src_path)[1].lower()
    if ext in (".csv", ".tsv"):
        delim = "\t" if ext == ".tsv" else ","
        rows: list[list[str]] = []
        with open(src_path, "r", encoding="utf-8-sig", errors="replace", newline="") as f:
            reader = csv.reader(f, delimiter=delim)
            for row in reader:
                if any(c.strip() for c in row):
                    rows.append([c.strip() for c in row])
        return [(os.path.splitext(os.path.basename(src_path))[0], rows)]

    wb = openpyxl.load_workbook(src_path, data_only=True)
    sheets: list[tuple[str, list[list[str]]]] = []
    for name in wb.sheetnames:
        ws = wb[name]
        rows = []
        for r in ws.iter_rows(values_only=True):
            vals = ["" if v is None else str(v) for v in r]
            if any(v.strip() for v in vals):
                rows.append(vals)
        if rows:
            sheets.append((name, rows))
    wb.close()
    return sheets


def spreadsheet_to_docx(src_path: str, out_docx: str) -> dict[str, Any]:
    """Convert .xlsx / .csv to 100% editable Word (.docx) with RTL-aware styled native Word tables."""
    from .vector_to_pptx import _pick_best_fallback_font, _recompress_ooxml_zip

    sheets = _read_spreadsheet_sheets(src_path)
    doc = DocxDocument()
    for sec in doc.sections:
        sec.top_margin = Inches(0.6)
        sec.bottom_margin = Inches(0.6)
        sec.left_margin = Inches(0.6)
        sec.right_margin = Inches(0.6)

    ar_font = _pick_best_fallback_font(is_arabic=True)
    total_rows = 0
    for idx, (sheet_name, rows) in enumerate(sheets):
        if idx > 0:
            doc.add_page_break()
        is_rtl_sheet = has_arabic(sheet_name) or any(has_arabic(c) for r in rows[:20] for c in r)
        h = doc.add_heading(sheet_name, level=2)
        if is_rtl_sheet:
            pPr = h._p.get_or_add_pPr()
            pPr.append(OxmlElement("w:bidi"))
        if h.runs:
            h.runs[0].font.color.rgb = DocxRGB(10, 157, 108)
            h.runs[0].font.name = ar_font if is_rtl_sheet else "Segoe UI"
        if not rows:
            continue
        max_cols = max(len(r) for r in rows)
        tbl = doc.add_table(rows=len(rows), cols=max_cols)
        tbl.style = "Table Grid"
        if is_rtl_sheet:
            tbl._tbl.tblPr.append(OxmlElement("w:bidiVisual"))
        for ri, row in enumerate(rows):
            for ci in range(max_cols):
                cell = tbl.cell(ri, ci)
                txt = sanitize_xml_text(row[ci] if ci < len(row) else "")
                cell.text = txt
                for p in cell.paragraphs:
                    if is_rtl_sheet:
                        p._p.get_or_add_pPr().append(OxmlElement("w:bidi"))
                    for run in p.runs:
                        run.font.name = ar_font if is_rtl_sheet else "Segoe UI"
                        if ri == 0:
                            run.bold = True
        total_rows += len(rows)

    os.makedirs(os.path.dirname(os.path.abspath(out_docx)), exist_ok=True)
    doc.save(out_docx)
    _recompress_ooxml_zip(out_docx)
    return {"ok": True, "output_path": out_docx, "sheets": len(sheets), "rows": total_rows}


def spreadsheet_to_pptx(src_path: str, out_pptx: str) -> dict[str, Any]:
    """Convert .xlsx / .csv to 100% editable PowerPoint (.pptx) with RTL-aware native editable tables."""
    from .vector_to_pptx import _pick_best_fallback_font, _recompress_ooxml_zip

    sheets = _read_spreadsheet_sheets(src_path)
    prs = Presentation()
    prs.slide_width = PptxInches(13.333)
    prs.slide_height = PptxInches(7.5)
    blank = prs.slide_layouts[6]

    ar_font = _pick_best_fallback_font(is_arabic=True)
    rows_per_slide = 14
    slide_count = 0

    for sheet_name, rows in sheets:
        if not rows:
            continue
        is_rtl_sheet = has_arabic(sheet_name) or any(has_arabic(c) for r in rows[:20] for c in r)
        max_cols = min(14, max(len(r) for r in rows))
        header = rows[0][:max_cols]
        body = rows[1:] if len(rows) > 1 else []
        chunks = [body[i : i + rows_per_slide] for i in range(0, max(1, len(body)), rows_per_slide)] if body else [[]]

        for ci_page, chunk in enumerate(chunks):
            slide = prs.slides.add_slide(blank)
            slide_count += 1
            title_box = slide.shapes.add_textbox(PptxInches(0.5), PptxInches(0.3), PptxInches(12.3), PptxInches(0.6))
            tp = title_box.text_frame.paragraphs[0]
            if is_rtl_sheet:
                tp._p.get_or_add_pPr().set("rtl", "1")
            tr = tp.add_run()
            tr.text = sheet_name + (f" ({ci_page + 1}/{len(chunks)})" if len(chunks) > 1 else "")
            tr.font.size = PptxPt(20)
            tr.font.bold = True
            tr.font.name = ar_font if is_rtl_sheet else "Segoe UI"
            tr.font.color.rgb = PptxRGB(10, 157, 108)
            if is_rtl_sheet:
                tr._r.get_or_add_rPr().set("lang", "ar-SA")

            page_rows = [header] + chunk
            tbl_shape = slide.shapes.add_table(
                len(page_rows), max_cols, PptxInches(0.5), PptxInches(1.05), PptxInches(12.3), PptxInches(5.9)
            )
            tbl = tbl_shape.table
            for r_idx, row in enumerate(page_rows):
                for c_idx in range(max_cols):
                    dst_c = (max_cols - 1 - c_idx) if is_rtl_sheet else c_idx
                    cell = tbl.cell(r_idx, dst_c)
                    cell.text = sanitize_xml_text(row[c_idx] if c_idx < len(row) else "")
                    for p in cell.text_frame.paragraphs:
                        if is_rtl_sheet:
                            p._p.get_or_add_pPr().set("rtl", "1")
                        for run in p.runs:
                            run.font.size = PptxPt(11 if r_idx > 0 else 12)
                            run.font.name = ar_font if is_rtl_sheet else "Segoe UI"
                            if is_rtl_sheet:
                                run._r.get_or_add_rPr().set("lang", "ar-SA")
                            if r_idx == 0:
                                run.font.bold = True

    os.makedirs(os.path.dirname(os.path.abspath(out_pptx)), exist_ok=True)
    prs.save(out_pptx)
    _recompress_ooxml_zip(out_pptx)
    return {"ok": True, "output_path": out_pptx, "slides": slide_count}


def document_to_xlsx(src_path: str, out_xlsx: str) -> dict[str, Any]:
    """Extract tables (or structured text lines) from .docx / .pptx / .pdf / .ai / .csv into 100% editable RTL-aware Excel (.xlsx)."""
    from .vector_to_pptx import _pick_best_fallback_font

    ext = os.path.splitext(src_path)[1].lower()
    wb = openpyxl.Workbook()
    ws_default = wb.active
    added_sheets = 0

    ar_font_name = _pick_best_fallback_font(is_arabic=True)
    hdr_fill = PatternFill(start_color="7B182C", end_color="7B182C", fill_type="solid")
    hdr_font = Font(name=ar_font_name, bold=True, color="FFFFFF", size=11)
    body_font = Font(name=ar_font_name, bold=False, color="1F1F1F", size=11)
    thin_side = Side(style="thin", color="D4AF37")
    cell_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

    def _write_sheet(
        title: str,
        rows: list[list[str]],
        rtl: bool = False,
        vmerges: list[tuple[int, int, int]] | None = None,
    ):
        nonlocal added_sheets
        safe = "".join(ch for ch in title if ch not in r"[]:*?/\\")[:30] or f"Sheet{added_sheets + 1}"
        ws = ws_default if added_sheets == 0 else wb.create_sheet(title=safe)
        if added_sheets == 0:
            ws.title = safe
        added_sheets += 1
        is_rtl = rtl or any(has_arabic(c) for r in rows[:25] for c in r)
        if is_rtl:
            ws.views.sheetView[0].rightToLeft = True
        sheet_hdr_font = hdr_font if is_rtl else Font(name="Segoe UI", bold=True, color="FFFFFF", size=11)
        sheet_body_font = body_font if is_rtl else Font(name="Segoe UI", bold=False, color="1F1F1F", size=11)

        max_cols = max((len(r) for r in rows), default=1)
        col_lens = [10] * max_cols
        for ri, row in enumerate(rows, start=1):
            for ci in range(1, max_cols + 1):
                raw_val = row[ci - 1] if (ci - 1) < len(row) else ""
                val = sanitize_xml_text(str(raw_val or "")).strip()
                cell = ws.cell(row=ri, column=ci, value=val)
                cell.border = cell_border
                if ri == 1:
                    cell.fill = hdr_fill
                    cell.font = sheet_hdr_font
                    cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
                else:
                    cell.font = sheet_body_font
                    cell.alignment = Alignment(
                        horizontal=("right" if is_rtl else "left"),
                        vertical="center",
                        wrap_text=True,
                    )
                if val:
                    longest_line = max((len(part) for part in val.splitlines()), default=len(val))
                    col_lens[ci - 1] = max(col_lens[ci - 1], min(54, longest_line + 4))

        for ci, w_ch in enumerate(col_lens, start=1):
            ws.column_dimensions[get_column_letter(ci)].width = float(w_ch)

        for (r_start, r_end, col_idx) in (vmerges or []):
            if r_end > r_start:
                try:
                    ws.merge_cells(start_row=r_start, start_column=col_idx, end_row=r_end, end_column=col_idx)
                except Exception:
                    pass

    if ext in (".csv", ".tsv"):
        for name, rows in _read_spreadsheet_sheets(src_path):
            _write_sheet(name, rows)
    elif ext == ".docx":
        d = DocxDocument(src_path)
        for ti, tbl in enumerate(d.tables):
            rows = [[sanitize_xml_text(c.text).strip() for c in r.cells] for r in tbl.rows]
            if rows:
                _write_sheet(f"Table_{ti + 1}", rows)
        if added_sheets == 0:
            lines = [[sanitize_xml_text(p.text).strip()] for p in d.paragraphs if sanitize_xml_text(p.text).strip()]
            _write_sheet("Content", [["المحتوى"]] + lines)
    elif ext == ".pptx":
        prs = Presentation(src_path)
        for si, sl in enumerate(prs.slides, start=1):
            t_idx = 0
            slide_lines = []
            for sh in sl.shapes:
                if sh.has_table:
                    t_idx += 1
                    rows = [[sanitize_xml_text(c.text).strip() for c in r.cells] for r in sh.table.rows]
                    if rows:
                        _write_sheet(f"Slide{si}_T{t_idx}", rows)
                elif sh.has_text_frame:
                    txt = sanitize_xml_text(sh.text_frame.text).strip()
                    if txt:
                        slide_lines.append([f"شريحة {si}", txt])
            if t_idx == 0 and slide_lines:
                _write_sheet(f"Slide_{si}", [["الشريحة", "المحتوى"]] + slide_lines)
    else:
        # PDF / AI / SVG: use our full Arabic OCR rescue + genuine vector & OpenCV raster table detector!
        from .raster_table import detect_raster_tables_on_page
        from .vector_to_docx import _detect_real_tables
        from .vector_to_pptx import (
            _flatten_and_merge_row_lines,
            _rescue_garbled_lines_on_page,
            open_as_vector_pdf,
        )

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

                    found_any = False
                    for ti, tinfo in enumerate(tables):
                        tb = tinfo["bbox"]
                        col_xs = tinfo["col_xs"]
                        row_ys = tinfo["row_ys"]
                        R = tinfo["rows"]
                        C = tinfo["cols"]
                        vmerge = tinfo["vmerge"]
                        hmerge = tinfo.get("hmerge")

                        cell_texts: dict[tuple[int, int], list[tuple[float, str]]] = {}
                        any_ar = False
                        if tinfo.get("is_raster_table") and tinfo.get("raster_cell_lines"):
                            for (rk, ck), lns_r in tinfo["raster_cell_lines"].items():
                                for ln in lns_r:
                                    t_str = sanitize_xml_text("".join(str(s.get("text") or "") for s in ln["spans"])).strip()
                                    if t_str:
                                        if has_arabic(t_str):
                                            any_ar = True
                                        cell_texts.setdefault((rk, ck), []).append((ln["bbox"][1], t_str))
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
                                if not tinfo.get("is_raster_table"):
                                    t_str = sanitize_xml_text("".join(str(s.get("text") or "") for s in ln["spans"])).strip()
                                    if t_str:
                                        if has_arabic(t_str):
                                            any_ar = True
                                        cell_texts.setdefault((r_hit, c_hit), []).append((ly0, t_str))

                        # RTL Arabic tables: rightmost PDF column -> Excel Column A (with rightToLeft=True sheet view!)
                        col_order = list(range(C - 1, -1, -1)) if any_ar else list(range(C))
                        rows_grid: list[list[str]] = []
                        excel_merges: list[tuple[int, int, int]] = []
                        for r_i in range(R):
                            row_vals: list[str] = []
                            for pos_c, c_i in enumerate(col_order):
                                if vmerge[r_i][c_i] == "continue":
                                    row_vals.append("")
                                else:
                                    parts = [txt for _y, txt in sorted(cell_texts.get((r_i, c_i), []), key=lambda x: x[0])]
                                    row_vals.append("\n".join(parts))
                                    if vmerge[r_i][c_i] == "restart":
                                        r_end = r_i + 1
                                        while r_end < R and vmerge[r_end][c_i] == "continue":
                                            r_end += 1
                                        excel_merges.append((r_i + 1, r_end, pos_c + 1))
                            rows_grid.append(row_vals)

                        _write_sheet(f"Page{pi + 1}_T{ti + 1}", rows_grid, rtl=any_ar, vmerges=excel_merges)
                        found_any = True

                    if not found_any and visual_lines:
                        sorted_lns = sorted(visual_lines, key=lambda l: (round(l["bbox"][1], 1), -l["bbox"][2]))
                        lines_out = []
                        for ln in sorted_lns:
                            t_str = sanitize_xml_text("".join(str(s.get("text") or "") for s in ln["spans"])).strip()
                            if t_str:
                                lines_out.append([t_str])
                        if lines_out:
                            _write_sheet(f"Page_{pi + 1}", [["المحتوى"]] + lines_out)
            finally:
                doc.close()

    if added_sheets == 0:
        _write_sheet("Sheet1", [["لا توجد بيانات"]])

    os.makedirs(os.path.dirname(os.path.abspath(out_xlsx)), exist_ok=True)
    wb.save(out_xlsx)
    return {"ok": True, "output_path": out_xlsx, "sheets": added_sheets}


def pdf_or_vector_to_svg(src_path: str, out_svg: str) -> dict[str, Any]:
    """Export page 1 of .ai / .pdf / Office-PDF as crisp 100% editable vector SVG (with repaired Arabic Unicode text!)."""
    from .to_illustrator import repair_pdf_for_vector_edit
    from .vector_to_pptx import open_as_vector_pdf

    with tempfile.TemporaryDirectory(prefix="cdrop_svg_") as tmp:
        doc = open_as_vector_pdf(src_path, tmp)
        page_count = doc.page_count
        p0_txt = doc[0].get_text("text") or ""
        doc.close()

        svg_src = src_path
        if os.path.splitext(src_path)[1].lower() != ".pdf" or (
            any(ord(c) < 32 and c not in "\t\n\r" for c in p0_txt)
        ):
            tmp_in = os.path.join(tmp, "in.pdf")
            d_tmp = open_as_vector_pdf(src_path, tmp)
            d_tmp.save(tmp_in, deflate=True)
            d_tmp.close()
            rep_pdf = os.path.join(tmp, "repaired.pdf")
            try:
                svg_src, _ = repair_pdf_for_vector_edit(tmp_in, rep_pdf)
            except Exception:
                svg_src = tmp_in

        doc2 = pymupdf.open(svg_src)
        try:
            svg_txt = doc2[0].get_svg_image(text_as_path=False)
            os.makedirs(os.path.dirname(os.path.abspath(out_svg)), exist_ok=True)
            with open(out_svg, "w", encoding="utf-8") as f:
                f.write(svg_txt)
            return {"ok": True, "output_path": out_svg, "pages": page_count}
        finally:
            doc2.close()
