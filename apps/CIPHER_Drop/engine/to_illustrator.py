"""Flagship 100% Human-Editable ANY File -> Adobe Illustrator (.ai) Engine.

Builds GENUINE 100% EDITABLE Adobe Illustrator (.ai) documents with:
1. ZERO page-level clipping masks (every object is directly clickable & editable!)
2. OpenCV Raster-Table Detection & Reconstruction: ANY embedded raster table image inside a PDF
   is automatically detected, its flat picture is removed, and it is rebuilt as crisp editable
   vector table cells + live editable text boxes inside EVERY cell (including empty cells ready to type!).
3. Native Adobe Illustrator ExtendScript (JSX) Builder (when Illustrator is installed):
   - Creates exact Artboards per page and 3 clean layers:
     (1) Artwork & Logos  (live vector Bezier paths + genuine logos/icons only)
     (2) Editable Tables  (crisp editable vector cell grids & borders grouped per table)
     (3) Editable Text    (TRUE native Illustrator areaText boxes with real Unicode Arabic/English,
                           installed Alexandria/Arial fonts, exact colors & alignments!)
4. Clean Zero-Clip-Mask Pure-Python Fallback (when Illustrator is not installed on another PC):
   - Rebuilds a brand-new clean vector PDF-compatible .ai from scratch (NO copied clipping masks,
     NO flat raster table screenshots, crisp vector table grids + live HarfBuzz Unicode text!).
"""

from __future__ import annotations

import html as html_mod
import json
import os
import shutil
import sys
import tempfile
from typing import Any

import pymupdf
from PIL import Image

from .arabic_ocr import has_arabic, is_garbled_text, sanitize_xml_text
from .font_registry import resolve_font_spec
from .raster_table import detect_raster_tables_on_page
from .vector_to_docx import _detect_real_tables
from .vector_to_pptx import (
    _compute_items_bounds,
    _extract_image_stream,
    _extract_inline_graphic_stream,
    _flatten_and_merge_row_lines,
    _group_lines_into_textboxes,
    _rescue_garbled_lines_on_page,
    _rgb_tuple_to_hex,
)


def _locate_fonts_dir() -> str | None:
    """Locate bundled CIPHER Drop fonts directory (Alexandria/Almarai TTFs) in dev or frozen PyInstaller mode."""
    candidates = []
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        candidates.append(os.path.join(sys._MEIPASS, "assets", "fonts"))
    root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    candidates.append(os.path.join(root_dir, "assets", "fonts"))
    candidates.append(os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Windows\Fonts"))
    candidates.append(r"C:\Windows\Fonts")
    for c in candidates:
        if os.path.isdir(c) and (
            os.path.isfile(os.path.join(c, "Alexandria-Regular.ttf"))
            or os.path.isfile(os.path.join(c, "Almarai-Regular.ttf"))
            or os.path.isfile(os.path.join(c, "arial.ttf"))
        ):
            return c
    return None


def _pick_ttf_pair(font_dir: str) -> tuple[str, str]:
    pairs = (
        ("Alexandria-Regular.ttf", "Alexandria-Bold.ttf"),
        ("Almarai-Regular.ttf", "Almarai-Bold.ttf"),
        ("ReadexPro-Regular.ttf", "ReadexPro-Bold.ttf"),
        ("Rubik-Regular.ttf", "Rubik-Bold.ttf"),
        ("arial.ttf", "arialbd.ttf"),
    )
    for reg, bld in pairs:
        r_ok = os.path.isfile(os.path.join(font_dir, reg))
        b_ok = os.path.isfile(os.path.join(font_dir, bld))
        if r_ok and b_ok:
            return reg, bld
        if r_ok:
            return reg, reg
    return "", ""


def _hex_to_rgb255(h: str | None) -> list[int] | None:
    if not h or len(h) != 6:
        return None
    try:
        return [int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)]
    except Exception:
        return None


def _int_to_rgb255(c: int) -> list[int]:
    return [(c >> 16) & 0xFF, (c >> 8) & 0xFF, c & 0xFF]


def _decide_group_align(g: list[dict[str, Any]], pr: pymupdf.Rect, is_rtl: bool) -> str:
    bx0 = min(ln["bbox"][0] for ln in g)
    bx1 = max(ln["bbox"][2] for ln in g)
    raw_w = max(14.0, bx1 - bx0)
    if len(g) >= 2:
        rights = [ln["bbox"][2] for ln in g]
        lefts = [ln["bbox"][0] for ln in g]
        cxs = [(ln["bbox"][0] + ln["bbox"][2]) * 0.5 for ln in g]
        r_sp = max(rights) - min(rights)
        l_sp = max(lefts) - min(lefts)
        c_sp = max(cxs) - min(cxs)
        body_r = rights[:-1] if len(rights) >= 3 else rights
        body_r_sp = max(body_r) - min(body_r)
        if c_sp <= 10.0 and c_sp < (body_r_sp - 2.0):
            return "center"
        if is_rtl and (r_sp <= 16.0 or (len(g) >= 3 and body_r_sp <= 14.0 and raw_w >= 145.0)):
            return "right"
        if (not is_rtl) and l_sp <= 16.0:
            return "left"
        return "center" if c_sp <= min(r_sp, l_sp) else ("right" if is_rtl else "left")
    page_cx = (float(pr.x0) + float(pr.x1)) * 0.5
    blk_cx = (bx0 + bx1) * 0.5
    if abs(blk_cx - page_cx) < float(pr.width) * 0.06 or raw_w < 115.0:
        return "center"
    return "right" if is_rtl else "left"


def _table_merged_cells_list(tinfo: dict[str, Any]) -> list[tuple[int, int, int, int]]:
    """Return list of (r0, c0, r_span, c_span) for both vector tables and OpenCV raster tables."""
    if tinfo.get("merged_cells"):
        return list(tinfo["merged_cells"])
    R, C = int(tinfo["rows"]), int(tinfo["cols"])
    vmerge = tinfo["vmerge"]
    hmerge = tinfo.get("hmerge")
    cells: list[tuple[int, int, int, int]] = []
    for r_i in range(R):
        for c_i in range(C):
            if vmerge[r_i][c_i] == "continue":
                continue
            c_span = int(hmerge[r_i][c_i]) if hmerge else 1
            if c_span <= 0:
                continue
            r_end = r_i + 1
            while r_end < R and vmerge[r_end][c_i] == "continue":
                r_end += 1
            cells.append((r_i, c_i, r_end - r_i, c_span))
    return cells


def _extract_structured_scene(pdf_path: str, tmp_dir: str) -> dict[str, Any]:
    """Decompose ANY PDF into clean, unclipped, 100% human-editable layers:
    - Vector shapes (zero outer clipping masks)
    - Genuine logos/icons/photos (raster table images & full-page scans stripped!)
    - Editable Tables (vector tables + OpenCV reconstructed raster tables with merged cells & OCR cell text!)
    - Editable TextBoxes (clean Unicode Arabic & English text, zero broken CMap!)
    """
    doc = pymupdf.open(pdf_path)
    try:
        if doc.is_encrypted:
            try:
                doc.authenticate("")
            except Exception:
                pass

        pages_data: list[dict[str, Any]] = []
        img_cache: dict[tuple[int, int, int], bytes] = {}
        saved_img_files: dict[int, str] = {}  # hash(bytes) -> filepath in tmp_dir
        img_file_counter = 0

        def _save_temp_img(bio_bytes: bytes) -> str:
            nonlocal img_file_counter
            h = hash(bio_bytes)
            if h in saved_img_files:
                return saved_img_files[h]
            img_file_counter += 1
            ext = ".jpg" if bio_bytes[:2] == b"\xff\xd8" else ".png"
            fp = os.path.join(tmp_dir, f"asset_{img_file_counter}{ext}")
            with open(fp, "wb") as fh:
                fh.write(bio_bytes)
            saved_img_files[h] = fp
            return fp

        for pi in range(doc.page_count):
            page = doc[pi]
            pr = page.rect
            pw, ph = float(pr.width), float(pr.height)

            # 1. Extract & rescue all text lines (broken-CMap rescue + visual-LTR fix + scanned-page OCR)
            tdict = page.get_text("dict") or {}
            raw_lines = _flatten_and_merge_row_lines(tdict.get("blocks") or [])
            is_scanned_page = (len(raw_lines) == 0) and bool(page.get_image_info(xrefs=False))
            visual_lines = _rescue_garbled_lines_on_page(page, raw_lines, tmp_dir, doc=doc)

            # 2. Detect vector tables + OpenCV raster tables!
            drawings = page.get_drawings() or []
            vec_tables = _detect_real_tables(page, drawings)
            raster_tables, suppressed_img_rects = detect_raster_tables_on_page(
                page, doc, tmp_dir, existing_tables=vec_tables
            )
            all_tables = vec_tables + raster_tables

            suppressed_draw_indices: set[int] = set()
            for tinfo in vec_tables:
                suppressed_draw_indices.update(tinfo["drawing_indices"])

            # 3. Clean Vector Shapes (ZERO clipping masks, cap extreme decorative dust at 900)
            filtered_drawings = [d for i, d in enumerate(drawings) if i not in suppressed_draw_indices and d.get("type") != "clip"]
            if len(filtered_drawings) > 900:
                indexed = list(enumerate(filtered_drawings))
                indexed.sort(
                    key=lambda kv: (kv[1]["rect"].width * kv[1]["rect"].height) if kv[1].get("rect") else 0.0,
                    reverse=True,
                )
                keep = {kv[0] for kv in indexed[:900]}
                filtered_drawings = [d for i, d in enumerate(filtered_drawings) if i in keep]

            shapes_out: list[dict[str, Any]] = []
            for d in filtered_drawings:
                rect = d.get("rect")
                items = d.get("items") or []
                if not rect or not items or not rect.intersects(pr):
                    continue
                dtype = str(d.get("type") or "")
                has_fill = ("f" in dtype) if dtype else (d.get("fill") is not None)
                has_stroke = ("s" in dtype) if dtype else (d.get("color") is not None)
                fill_hex = _rgb_tuple_to_hex(d.get("fill")) if has_fill else None
                stroke_hex = _rgb_tuple_to_hex(d.get("color")) if has_stroke else None
                fill_op = float(d.get("fill_opacity") if d.get("fill_opacity") is not None else 1.0)
                stroke_op = float(d.get("stroke_opacity") if d.get("stroke_opacity") is not None else 1.0)
                stroke_w = float(d.get("width") or 0.0)
                if (not fill_hex or fill_op <= 0.01) and (not stroke_hex or stroke_w <= 0.0 or stroke_op <= 0.01):
                    continue

                if len(items) == 1 and items[0][0] == "re":
                    clipped = items[0][1] & pr
                    if clipped.is_empty or clipped.width < 0.6 or clipped.height < 0.6:
                        continue
                    shapes_out.append(
                        {
                            "kind": "rect",
                            "x": round(float(clipped.x0 - pr.x0), 2),
                            "y": round(float(clipped.y0 - pr.y0), 2),
                            "w": round(float(clipped.width), 2),
                            "h": round(float(clipped.height), 2),
                            "fill": _hex_to_rgb255(fill_hex) if fill_op > 0.01 else None,
                            "stroke": _hex_to_rgb255(stroke_hex) if (stroke_w > 0 and stroke_op > 0.01) else None,
                            "sw": round(max(0.25, stroke_w), 2),
                            "op": round(min(100.0, max(fill_op, stroke_op) * 100.0), 1),
                        }
                    )
                    continue

                x0, y0, x1, y1 = _compute_items_bounds(items, rect)
                max_ov = max(max(0.0, pr.x0 - x0), max(0.0, x1 - pr.x1), max(0.0, pr.y0 - y0), max(0.0, y1 - pr.y1))
                if max_ov > max(28.0, 0.08 * min(pw, ph)):
                    scissor = d.get("scissor")
                    if scissor is not None and (scissor.width < (x1 - x0) * 0.92 or scissor.height < (y1 - y0) * 0.92):
                        continue
                    if (not fill_hex) and max_ov > 0.40 * min(pw, ph):
                        continue
                if (x1 - x0) < 0.7 and (y1 - y0) < 0.7 and not stroke_hex:
                    continue

                # Convert items into clean subpaths of segments: ('l', x1, y1, x2, y2) or ('c', x1, y1, x2, y2, x3, y3, x4, y4)
                cmds: list[list[Any]] = []
                for it in items:
                    op = it[0]
                    if op == "l":
                        p1, p2 = it[1], it[2]
                        cmds.append(["l", round(p1.x - pr.x0, 2), round(p1.y - pr.y0, 2), round(p2.x - pr.x0, 2), round(p2.y - pr.y0, 2)])
                    elif op == "c":
                        p1, p2, p3, p4 = it[1], it[2], it[3], it[4]
                        cmds.append([
                            "c",
                            round(p1.x - pr.x0, 2), round(p1.y - pr.y0, 2),
                            round(p2.x - pr.x0, 2), round(p2.y - pr.y0, 2),
                            round(p3.x - pr.x0, 2), round(p3.y - pr.y0, 2),
                            round(p4.x - pr.x0, 2), round(p4.y - pr.y0, 2),
                        ])
                    elif op == "re":
                        r = it[1]
                        rx0, ry0, rx1, ry1 = r.x0 - pr.x0, r.y0 - pr.y0, r.x1 - pr.x0, r.y1 - pr.y0
                        cmds.append(["re", round(rx0, 2), round(ry0, 2), round(rx1 - rx0, 2), round(ry1 - ry0, 2)])
                    elif op == "qu":
                        q = it[1]
                        pts = [(q.ul, q.ur), (q.ur, q.lr), (q.lr, q.ll), (q.ll, q.ul)]
                        for p1, p2 in pts:
                            cmds.append(["l", round(p1.x - pr.x0, 2), round(p1.y - pr.y0, 2), round(p2.x - pr.x0, 2), round(p2.y - pr.y0, 2)])
                if cmds:
                    shapes_out.append(
                        {
                            "kind": "path",
                            "cmds": cmds,
                            "closed": bool(d.get("closePath")),
                            "fill": _hex_to_rgb255(fill_hex) if fill_op > 0.01 else None,
                            "stroke": _hex_to_rgb255(stroke_hex) if (stroke_w > 0 and stroke_op > 0.01) else None,
                            "sw": round(max(0.25, stroke_w), 2),
                            "op": round(min(100.0, max(fill_op, stroke_op) * 100.0), 1),
                        }
                    )

            # 4. Genuine Logos / Icons / Photos (strictly EXCLUDING reconstructed raster table images & full-page text scans!)
            images_out: list[dict[str, Any]] = []
            img_infos = page.get_image_info(xrefs=True) or []
            seen_img: set[tuple[int, int, int, int, int]] = set()
            inline_rects: list[pymupdf.Rect] = []

            def _is_suppressed_img(ir: pymupdf.Rect) -> bool:
                for sr in suppressed_img_rects:
                    inter = ir & sr
                    if not inter.is_empty and inter.get_area() >= 0.45 * min(ir.get_area(), sr.get_area()):
                        return True
                # If this was a full-page scan and we extracted live text/tables from it, don't paste a giant blurry scan on top!
                if is_scanned_page and (visual_lines or raster_tables) and ir.width >= pw * 0.75 and ir.height >= ph * 0.75:
                    return True
                return False

            for info in img_infos:
                xref = int(info.get("xref") or 0)
                bbox = info.get("bbox")
                if not bbox:
                    continue
                ir = pymupdf.Rect(bbox) & pr
                if ir.is_empty or ir.width < 2.0 or ir.height < 2.0:
                    continue
                if _is_suppressed_img(ir):
                    continue
                if xref <= 0:
                    inline_rects.append(ir)
                    continue
                key = (xref, int(round(ir.x0)), int(round(ir.y0)), int(round(ir.x1)), int(round(ir.y1)))
                if key in seen_img:
                    continue
                seen_img.add(key)
                bio = _extract_image_stream(doc, xref, display_w_pt=float(ir.width), display_h_pt=float(ir.height), cache=img_cache)
                if bio is None:
                    continue
                fp = _save_temp_img(bio.getvalue())
                images_out.append(
                    {
                        "path": fp.replace("\\", "/"),
                        "x": round(float(ir.x0 - pr.x0), 2),
                        "y": round(float(ir.y0 - pr.y0), 2),
                        "w": round(float(ir.width), 2),
                        "h": round(float(ir.height), 2),
                    }
                )

            if inline_rects:
                merged_inline: list[pymupdf.Rect] = []
                for ir in sorted(inline_rects, key=lambda r: (r.y0, r.x0)):
                    placed = False
                    for idx_m, mr in enumerate(merged_inline):
                        if pymupdf.Rect(mr.x0 - 3, mr.y0 - 3, mr.x1 + 3, mr.y1 + 3).intersects(ir):
                            merged_inline[idx_m] = mr | ir
                            placed = True
                            break
                    if not placed:
                        merged_inline.append(ir)
                for mr in merged_inline:
                    if _is_suppressed_img(mr):
                        continue
                    bio = _extract_inline_graphic_stream(page, mr, dpi=220)
                    if bio is None:
                        continue
                    fp = _save_temp_img(bio.getvalue())
                    images_out.append(
                        {
                            "path": fp.replace("\\", "/"),
                            "x": round(float(mr.x0 - pr.x0), 2),
                            "y": round(float(mr.y0 - pr.y0), 2),
                            "w": round(float(mr.width), 2),
                            "h": round(float(mr.height), 2),
                        }
                    )

            # 5. Structured Editable Tables (vector tables + OpenCV reconstructed raster tables!)
            consumed_line_indices: set[int] = set()
            tables_out: list[dict[str, Any]] = []
            for tinfo in all_tables:
                tb = tinfo["bbox"]
                col_xs = tinfo["col_xs"]
                row_ys = tinfo["row_ys"]
                R, C = int(tinfo["rows"]), int(tinfo["cols"])
                cell_fills = tinfo["cell_fills"]
                vmerge = tinfo["vmerge"]
                b_rgb = _hex_to_rgb255(tinfo.get("border_hex")) or [100, 100, 100]
                b_pt = round(float(tinfo.get("border_pt") or 0.85), 2)

                # Gather text lines belonging to each table cell
                cell_lines: dict[tuple[int, int], list[dict[str, Any]]] = {}
                if tinfo.get("is_raster_table") and tinfo.get("raster_cell_lines"):
                    for k, v in tinfo["raster_cell_lines"].items():
                        cell_lines[k] = list(v)

                for li, ln in enumerate(visual_lines):
                    if li in consumed_line_indices:
                        continue
                    lx0, ly0, lx1, ly1 = ln["bbox"]
                    lcx, lcy = (lx0 + lx1) * 0.5, (ly0 + ly1) * 0.5
                    if (tb.x0 - 3.0) <= lcx <= (tb.x1 + 3.0) and (tb.y0 - 3.0) <= lcy <= (tb.y1 + 3.0):
                        r_hit = min(R - 1, max(0, next((i for i in range(R) if row_ys[i] - 2.0 <= lcy <= row_ys[i + 1] + 2.0), 0)))
                        c_hit = min(C - 1, max(0, next((j for j in range(C) if col_xs[j] - 2.0 <= lcx <= col_xs[j + 1] + 2.0), 0)))
                        while r_hit > 0 and vmerge[r_hit][c_hit] == "continue":
                            r_hit -= 1
                        hmerge = tinfo.get("hmerge")
                        if hmerge:
                            while c_hit > 0 and hmerge[r_hit][c_hit] == 0:
                                c_hit -= 1
                        if not tinfo.get("is_raster_table"):
                            cell_lines.setdefault((r_hit, c_hit), []).append(ln)
                        consumed_line_indices.add(li)

                table_is_rtl = any(
                    has_arabic("".join(str(sp.get("text") or "") for sp in ln["spans"]))
                    for lns_c in cell_lines.values()
                    for ln in lns_c
                )
                cells_spec: list[dict[str, Any]] = []
                for (r0, c0, r_span, c_span) in _table_merged_cells_list(tinfo):
                    cx0 = float(col_xs[c0] - pr.x0)
                    cy0 = float(row_ys[r0] - pr.y0)
                    cw = max(6.0, float(col_xs[c0 + c_span] - col_xs[c0]))
                    ch = max(6.0, float(row_ys[r0 + r_span] - row_ys[r0]))
                    fhex = cell_fills[r0][c0]
                    f_rgb = _hex_to_rgb255(fhex)
                    is_dark = bool(f_rgb and (0.299 * f_rgb[0] + 0.587 * f_rgb[1] + 0.114 * f_rgb[2]) < 120.0)

                    lns = sorted(cell_lines.get((r0, c0), []), key=lambda l: l["bbox"][1])
                    txt_parts = []
                    font_sz = 9.5
                    is_bold = (r0 == 0)
                    t_rgb = [255, 255, 255] if is_dark else [35, 31, 32]
                    if lns:
                        for ln in lns:
                            s = sanitize_xml_text("".join(str(sp.get("text") or "") for sp in ln["spans"])).strip()
                            if s:
                                txt_parts.append(s)
                        font_sz = max(6.5, min(20.0, float(lns[0].get("size") or 9.5) * 0.90))
                        flags0 = int(lns[0].get("flags") or 0)
                        is_bold = is_bold or bool(flags0 & 16 or "bold" in str(lns[0].get("font", "")).lower())
                        if not is_dark:
                            t_rgb = _int_to_rgb255(int(lns[0].get("color") if lns[0].get("color") is not None else 0x231F20))

                    cell_text = "\n".join(txt_parts)
                    is_rtl_cell = has_arabic(cell_text) if cell_text else table_is_rtl
                    c_align = "center" if (r0 == 0 or cw <= 65.0 or r_span > 1 or c_span > 1) else ("right" if is_rtl_cell else "left")
                    raw_cf = str(lns[0].get("font") or "") if lns else ""
                    fspec_c = resolve_font_spec(raw_cf, is_arabic=is_rtl_cell, is_bold=is_bold)

                    cells_spec.append(
                        {
                            "x": round(cx0, 2),
                            "y": round(cy0, 2),
                            "w": round(cw, 2),
                            "h": round(ch, 2),
                            "fill": f_rgb,
                            "stroke": b_rgb,
                            "sw": b_pt,
                            "text": cell_text,
                            "sz": round(font_sz, 1),
                            "bold": is_bold,
                            "color": t_rgb,
                            "align": c_align,
                            "rtl": is_rtl_cell,
                            "font_family": fspec_c["family"],
                            "font_ps": fspec_c["ps_name"],
                            "font_file": fspec_c["file_path"],
                        }
                    )

                if cells_spec:
                    tables_out.append({"cells": cells_spec})

            # 6. Remaining Editable Non-Table TextBoxes!
            remaining = [ln for i, ln in enumerate(visual_lines) if i not in consumed_line_indices]
            groups = _group_lines_into_textboxes(remaining)
            texts_out: list[dict[str, Any]] = []
            for g in groups:
                bx0 = min(ln["bbox"][0] for ln in g)
                by0 = min(ln["bbox"][1] for ln in g)
                bx1 = max(ln["bbox"][2] for ln in g)
                by1 = max(ln["bbox"][3] for ln in g)
                raw_w = max(14.0, bx1 - bx0)
                raw_h = max(10.0, by1 - by0)
                txt_lines = []
                for ln in g:
                    t = sanitize_xml_text("".join(str(s.get("text") or "") for s in ln["spans"])).strip()
                    if t:
                        txt_lines.append(t)
                if not txt_lines:
                    continue
                full_t = "\n".join(txt_lines)
                is_rtl = has_arabic(full_t)
                align = _decide_group_align(g, pr, is_rtl)

                first_sz = max(6.0, float(g[0].get("size") or 12.0))
                sz_pt = max(6.0, min(120.0, first_sz * 0.90))
                flags0 = int(g[0].get("flags") or 0)
                is_bold = bool(flags0 & 16 or "bold" in str(g[0].get("font", "")).lower())
                col_rgb = _int_to_rgb255(int(g[0].get("color") if g[0].get("color") is not None else 0x231F20))

                pad_w = min(30.0, raw_w * 0.18 + 10.0)
                if align == "center":
                    rx0 = max(pr.x0, bx0 - pad_w * 0.5)
                    rw = min(pr.x1 - rx0, raw_w + pad_w)
                elif align == "right":
                    rx0 = max(pr.x0, bx0 - pad_w)
                    rw = min(pr.x1 - rx0, raw_w + pad_w)
                else:
                    rx0 = bx0
                    rw = min(pr.x1 - rx0, raw_w + pad_w)

                if len(g) == 1:
                    cy = (by0 + by1) * 0.5
                    rh = max(raw_h * 1.45, sz_pt * 1.55, 16.0)
                    ry0 = max(pr.y0, cy - rh * 0.5)
                    leading = round(sz_pt * 1.25, 1)
                else:
                    steps = [
                        g[i + 1]["bbox"][1] - g[i]["bbox"][1]
                        for i in range(len(g) - 1)
                        if (g[i + 1]["bbox"][1] - g[i]["bbox"][1]) > 4.0
                    ]
                    avg_step = (sum(steps) / len(steps)) if steps else (first_sz * 1.32)
                    ry0 = max(pr.y0, by0 - min(4.0, first_sz * 0.12))
                    rh = max(18.0, raw_h * 1.18 + 8.0)
                    leading = round(max(sz_pt * 1.15, avg_step * 0.98), 1)

                raw_tf = str(g[0].get("font") or "")
                fspec_t = resolve_font_spec(raw_tf, is_arabic=is_rtl, is_bold=is_bold)
                texts_out.append(
                    {
                        "x": round(float(rx0 - pr.x0), 2),
                        "y": round(float(ry0 - pr.y0), 2),
                        "w": round(max(20.0, float(rw)), 2),
                        "h": round(max(14.0, float(rh)), 2),
                        "text": full_t,
                        "sz": round(sz_pt, 1),
                        "leading": leading,
                        "bold": is_bold,
                        "color": col_rgb,
                        "align": align,
                        "rtl": is_rtl,
                        "font_family": fspec_t["family"],
                        "font_ps": fspec_t["ps_name"],
                        "font_file": fspec_t["file_path"],
                    }
                )

            pages_data.append(
                {
                    "w": round(pw, 2),
                    "h": round(ph, 2),
                    "shapes": shapes_out,
                    "images": images_out,
                    "tables": tables_out,
                    "texts": texts_out,
                    "has_raster_tables": len(raster_tables) > 0,
                    "is_scanned": is_scanned_page,
                }
            )

        return {"pages": pages_data}
    finally:
        doc.close()


_ILLUSTRATOR_JSX_BUILDER = r"""
#target illustrator
function _rgb(arr) {
    var c = new RGBColor();
    c.red = Math.max(0, Math.min(255, Math.round(arr[0])));
    c.green = Math.max(0, Math.min(255, Math.round(arr[1])));
    c.blue = Math.max(0, Math.min(255, Math.round(arr[2])));
    return c;
}
function _findFont(names) {
    for (var i = 0; i < names.length; i++) {
        try { return app.textFonts.getByName(names[i]); } catch (e) {}
    }
    return app.textFonts[0];
}
var F_AR_BOLD = _findFont(['Alexandria-Bold', 'Almarai-Bold', 'Cairo-Bold', 'Arial-BoldMT', 'ArialMT']);
var F_AR_REG  = _findFont(['Alexandria-Regular', 'Almarai-Regular', 'Cairo-Regular', 'ArialMT']);
var F_EN_BOLD = _findFont(['Arial-BoldMT', 'Alexandria-Bold', 'Helvetica-Bold', 'ArialMT']);
var F_EN_REG  = _findFont(['ArialMT', 'Alexandria-Regular', 'Helvetica']);
var _FONT_LOOKUP_CACHE = {};

function _resolveJsxFont(fontPs, fontFamily, isRtl, isBold) {
    var key = (fontPs || '') + '|' + (fontFamily || '') + '|' + (isRtl ? '1' : '0') + '|' + (isBold ? '1' : '0');
    if (_FONT_LOOKUP_CACHE[key]) return _FONT_LOOKUP_CACHE[key];
    var found = null;
    if (fontPs) {
        try { found = app.textFonts.getByName(fontPs); } catch (e) {}
    }
    if (!found && fontFamily) {
        var famLow = String(fontFamily).toLowerCase();
        var fallbackFam = null;
        try {
            var nFonts = app.textFonts.length;
            for (var fi = 0; fi < nFonts; fi++) {
                var tfObj = app.textFonts[fi];
                if (String(tfObj.family || '').toLowerCase() === famLow) {
                    var stLow = String(tfObj.style || '').toLowerCase();
                    var stBold = (stLow.indexOf('bold') >= 0 || stLow.indexOf('black') >= 0 || stLow.indexOf('heavy') >= 0);
                    if (stBold === Boolean(isBold)) {
                        found = tfObj;
                        break;
                    }
                    if (!fallbackFam) fallbackFam = tfObj;
                }
            }
        } catch (e) {}
        if (!found && fallbackFam) found = fallbackFam;
    }
    if (!found) {
        found = isRtl ? (isBold ? F_AR_BOLD : F_AR_REG) : (isBold ? F_EN_BOLD : F_EN_REG);
    }
    _FONT_LOOKUP_CACHE[key] = found;
    return found;
}

function _applyStyle(item, fillArr, strokeArr, sw, op) {
    if (fillArr) { item.filled = true; item.fillColor = _rgb(fillArr); } else { item.filled = false; }
    if (strokeArr && sw > 0) { item.stroked = true; item.strokeColor = _rgb(strokeArr); item.strokeWidth = sw; } else { item.stroked = false; }
    if (op !== undefined && op < 99.5) { try { item.opacity = op; } catch(e) {} }
}

function _addAreaText(layer, ax, ay, pw, ph, x, y, w, h, txt, sz, leading, isBold, colArr, align, isRtl, fontPs, fontFamily) {
    var top = ay + (ph - y);
    var left = ax + x;
    var rect = layer.pathItems.rectangle(top, left, Math.max(12, w), Math.max(10, h));
    rect.filled = false;
    rect.stroked = false;
    var tf = layer.textFrames.areaText(rect);
    tf.contents = txt || '';
    var rng = tf.textRange;
    var ca = rng.characterAttributes;
    ca.size = Math.max(5.5, sz || 10);
    ca.textFont = _resolveJsxFont(fontPs, fontFamily, isRtl, isBold);
    if (colArr) { ca.fillColor = _rgb(colArr); }
    if (leading && leading > 4) {
        try { ca.autoLeading = false; ca.leading = leading; } catch(e) {}
    }
    var just = Justification.LEFT;
    if (align === 'center') just = Justification.CENTER;
    else if (align === 'right') just = Justification.RIGHT;
    try {
        for (var pi = 0; pi < tf.paragraphs.length; pi++) {
            var pa = tf.paragraphs[pi].paragraphAttributes;
            pa.justification = just;
            if (isRtl) {
                try { pa.composerEngine = ComposerEngine.optycaComposer; } catch(e) {}
                try { pa.everyLineComposer = true; } catch(e) {}
            }
        }
    } catch (e) {}
    return tf;
}

function _buildFromScene(scene, outPath) {
    var pages = scene.pages;
    if (!pages || pages.length === 0) return 'NO_PAGES';

    var preset = new DocumentPreset();
    preset.colorMode = DocumentColorSpace.RGB;
    preset.width = pages[0].w;
    preset.height = pages[0].h;
    preset.numArtboards = pages.length;
    preset.artboardLayout = DocumentArtboardLayout.Row;
    preset.artboardSpacing = 48;
    var doc = app.documents.addDocument(DocumentColorSpace.RGB, preset);

    // Ensure exact per-page artboard sizes
    var curX = 0;
    for (var i = 0; i < pages.length; i++) {
        var pg = pages[i];
        var abRect = [curX, pg.h, curX + pg.w, 0];
        if (i < doc.artboards.length) {
            doc.artboards[i].artboardRect = abRect;
        } else {
            doc.artboards.add(abRect);
        }
        curX += pg.w + 48;
    }

    var lyrArt = doc.layers[0];
    lyrArt.name = 'Artwork & Logos';
    var lyrTbl = doc.layers.add();
    lyrTbl.name = 'Editable Tables';
    var lyrTxt = doc.layers.add();
    lyrTxt.name = 'Editable Text';

    for (var pi = 0; pi < pages.length; pi++) {
        var pg = pages[pi];
        var ab = doc.artboards[pi].artboardRect; // [left, top, right, bottom]
        var ax = ab[0];
        var ay = ab[3];
        var pw = pg.w;
        var ph = pg.h;

        // 1. Vector Shapes
        var shapes = pg.shapes || [];
        for (var si = 0; si < shapes.length; si++) {
            var s = shapes[si];
            try {
                if (s.kind === 'rect') {
                    var r = lyrArt.pathItems.rectangle(ay + (ph - s.y), ax + s.x, s.w, s.h);
                    _applyStyle(r, s.fill, s.stroke, s.sw, s.op);
                } else if (s.kind === 'path' && s.cmds && s.cmds.length > 0) {
                    // Build clean path(s) per subpath
                    var subPts = [];
                    var flushSub = function(closedFlag) {
                        if (subPts.length < 2) { subPts = []; return; }
                        var pItem = lyrArt.pathItems.add();
                        pItem.closed = !!closedFlag;
                        for (var k = 0; k < subPts.length; k++) {
                            var pt = pItem.pathPoints.add();
                            pt.anchor = subPts[k].a;
                            pt.leftDirection = subPts[k].l;
                            pt.rightDirection = subPts[k].r;
                            pt.pointType = PointType.CORNER;
                        }
                        _applyStyle(pItem, s.fill, s.stroke, s.sw, s.op);
                        subPts = [];
                    };
                    for (var ci = 0; ci < s.cmds.length; ci++) {
                        var cmd = s.cmds[ci];
                        var op = cmd[0];
                        if (op === 're') {
                            flushSub(s.closed);
                            var rr = lyrArt.pathItems.rectangle(ay + (ph - cmd[2]), ax + cmd[1], cmd[3], cmd[4]);
                            _applyStyle(rr, s.fill, s.stroke, s.sw, s.op);
                        } else if (op === 'l') {
                            var p1 = [ax + cmd[1], ay + (ph - cmd[2])];
                            var p2 = [ax + cmd[3], ay + (ph - cmd[4])];
                            if (subPts.length === 0 || Math.abs(subPts[subPts.length - 1].a[0] - p1[0]) > 0.5 || Math.abs(subPts[subPts.length - 1].a[1] - p1[1]) > 0.5) {
                                flushSub(s.closed);
                                subPts.push({a: p1, l: p1, r: p1});
                            }
                            subPts.push({a: p2, l: p2, r: p2});
                        } else if (op === 'c') {
                            var c1 = [ax + cmd[1], ay + (ph - cmd[2])];
                            var c2 = [ax + cmd[3], ay + (ph - cmd[4])];
                            var c3 = [ax + cmd[5], ay + (ph - cmd[6])];
                            var c4 = [ax + cmd[7], ay + (ph - cmd[8])];
                            if (subPts.length === 0 || Math.abs(subPts[subPts.length - 1].a[0] - c1[0]) > 0.5 || Math.abs(subPts[subPts.length - 1].a[1] - c1[1]) > 0.5) {
                                flushSub(s.closed);
                                subPts.push({a: c1, l: c1, r: c2});
                            } else {
                                subPts[subPts.length - 1].r = c2;
                            }
                            subPts.push({a: c4, l: c3, r: c4});
                        }
                    }
                    flushSub(s.closed);
                }
            } catch (e) {}
        }

        // 2. Genuine Logos & Images (embedded directly, ZERO rasterized tables!)
        var imgs = pg.images || [];
        for (var ii = 0; ii < imgs.length; ii++) {
            var im = imgs[ii];
            try {
                var f = new File(im.path);
                if (f.exists) {
                    var pl = lyrArt.placedItems.add();
                    pl.file = f;
                    pl.width = im.w;
                    pl.height = im.h;
                    pl.position = [ax + im.x, ay + (ph - im.y)];
                    pl.embed();
                }
            } catch (e) {}
        }

        // 3. Editable Tables: crisp vector grid cells + native editable areaText inside EVERY cell!
        var tbls = pg.tables || [];
        for (var ti = 0; ti < tbls.length; ti++) {
            var grp = lyrTbl.groupItems.add();
            grp.name = 'Table_' + (pi + 1) + '_' + (ti + 1);
            var cells = tbls[ti].cells || [];
            for (var ci = 0; ci < cells.length; ci++) {
                var c = cells[ci];
                try {
                    var cr = grp.pathItems.rectangle(ay + (ph - c.y), ax + c.x, c.w, c.h);
                    _applyStyle(cr, c.fill, c.stroke, c.sw || 0.85, 100);
                    // Put an editable areaText box inside EVERY cell (filled OR empty for immediate human typing!)
                    var padX = Math.min(3.0, c.w * 0.08);
                    var padY = Math.min(2.0, c.h * 0.10);
                    _addAreaText(
                        lyrTxt, ax, ay, pw, ph,
                        c.x + padX, c.y + padY,
                        Math.max(8, c.w - padX * 2), Math.max(8, c.h - padY * 2),
                        c.text, c.sz, c.sz * 1.18, c.bold, c.color, c.align, c.rtl, c.font_ps, c.font_family
                    );
                } catch (e) {}
            }
        }

        // 4. Native Editable TextBoxes!
        var txts = pg.texts || [];
        for (var xi = 0; xi < txts.length; xi++) {
            var t = txts[xi];
            try {
                _addAreaText(
                    lyrTxt, ax, ay, pw, ph,
                    t.x, t.y, t.w, t.h,
                    t.text, t.sz, t.leading, t.bold, t.color, t.align, t.rtl, t.font_ps, t.font_family
                );
            } catch (e) {}
        }
    }

    var saveFile = new File(outPath);
    var opts = new IllustratorSaveOptions();
    opts.pdfCompatible = true;
    opts.compressed = true;
    opts.embedICCProfile = true;
    doc.saveAs(saveFile, opts);
    doc.close(SaveOptions.DONOTSAVECHANGES);
    return 'OK';
}
"""


def _build_native_ai_via_illustrator_jsx(scene: dict[str, Any], out_ai: str, tmp_dir: str, timeout_s: float = 18.0) -> bool:
    """Drive an ALREADY-RUNNING Adobe Illustrator session via COM + ExtendScript JSX to create a 100% NATIVE .ai file!

    Uses GetActiveObject ONLY (never cold-spawns duplicate headless Illustrator processes!) inside a strict timeout
    thread so CIPHER Drop can never hang even if Illustrator is busy or has a modal dialog open.
    """
    try:
        import threading
        import pythoncom
        import win32com.client
    except Exception:
        return False

    data_js = os.path.join(tmp_dir, "scene_data.js")
    runner_jsx = os.path.join(tmp_dir, "build_ai.jsx")
    out_posix = os.path.abspath(out_ai).replace("\\", "/")

    # ensure_ascii=True guarantees 100% lossless Unicode Arabic (\u06xx) inside ExtendScript ES3!
    scene_json = json.dumps(scene, ensure_ascii=True)
    with open(data_js, "w", encoding="ascii") as fh:
        fh.write("var __SCENE__ = ")
        fh.write(scene_json)
        fh.write(";\n")

    with open(runner_jsx, "w", encoding="ascii") as fh:
        fh.write(_ILLUSTRATOR_JSX_BUILDER)
        fh.write(f'\n$.evalFile("{data_js.replace(chr(92), "/")}");\n')
        fh.write(f'_buildFromScene(__SCENE__, "{out_posix}");\n')

    ok_box = [False]

    def _worker() -> None:
        pythoncom.CoInitialize()
        try:
            # Attach ONLY to an already-open Illustrator session (instant, zero splash screen, zero orphaned /Automation process!)
            ai = win32com.client.GetActiveObject("Illustrator.Application")
            try:
                ai.UserInteractionLevel = -1  # aiDontDisplayAlerts
            except Exception:
                pass
            os.makedirs(os.path.dirname(os.path.abspath(out_ai)), exist_ok=True)
            if os.path.isfile(out_ai):
                try:
                    os.remove(out_ai)
                except OSError:
                    pass
            res = ai.DoJavaScriptFile(os.path.abspath(runner_jsx))
            ok_box[0] = str(res).strip() == "OK" and os.path.isfile(out_ai) and os.path.getsize(out_ai) > 500
        except Exception:
            ok_box[0] = False
        finally:
            pythoncom.CoUninitialize()

    t = threading.Thread(target=_worker, daemon=True, name="CipherDropAiJsx")
    t.start()
    t.join(timeout=timeout_s)
    return ok_box[0]


def _build_clean_unclipped_vector_pdf_from_scene(scene: dict[str, Any], out_pdf: str) -> bool:
    """Pure-Python fallback (when Illustrator is not installed): builds a BRAND-NEW zero-clip-mask vector PDF-compatible .ai!

    Dynamically stages & embeds the EXACT matched Windows System / Bundled .ttf/.otf font files used on the pages!
    """
    font_dir = _locate_fonts_dir()
    reg_ttf, bld_ttf = _pick_ttf_pair(font_dir) if font_dir else ("", "")

    font_stage_dir = tempfile.mkdtemp(prefix="cdrop_fstage_")
    staged_map: dict[str, str] = {}
    font_face_rules: list[str] = []

    def _stage_font_file(src_path: str, css_name: str, weight: str = "normal") -> str | None:
        if not src_path or not os.path.isfile(src_path) or not src_path.lower().endswith((".ttf", ".otf")):
            return None
        ext = os.path.splitext(src_path)[1].lower()
        dst_name = f"{css_name}_{weight}{ext}"
        dst_path = os.path.join(font_stage_dir, dst_name)
        if not os.path.isfile(dst_path):
            try:
                shutil.copy2(src_path, dst_path)
            except Exception:
                return None
        return dst_name

    base_fam = "sans-serif"
    if font_dir and reg_ttf:
        r_dst = _stage_font_file(os.path.join(font_dir, reg_ttf), "CipherBase", "400")
        b_dst = _stage_font_file(os.path.join(font_dir, bld_ttf or reg_ttf), "CipherBase", "700")
        if r_dst:
            font_face_rules.append(f'@font-face {{ font-family: "CipherBase"; font-weight: 400; src: url("{r_dst}"); }}')
            font_face_rules.append(f'@font-face {{ font-family: "CipherBase"; font-weight: 700; src: url("{b_dst or r_dst}"); }}')
            base_fam = '"CipherBase", sans-serif'

    def _register_item_font(item: dict[str, Any]) -> str:
        fp = str(item.get("font_file") or "")
        if not fp or not os.path.isfile(fp) or not fp.lower().endswith((".ttf", ".otf")):
            return base_fam
        key = fp.lower()
        if key not in staged_map:
            idx_n = len(staged_map)
            css_fam = f"SysF_{idx_n}"
            staged_fn = _stage_font_file(fp, css_fam, "all")
            if not staged_fn:
                return base_fam
            font_face_rules.append(f'@font-face {{ font-family: "{css_fam}"; font-weight: 400; src: url("{staged_fn}"); }}')
            font_face_rules.append(f'@font-face {{ font-family: "{css_fam}"; font-weight: 700; src: url("{staged_fn}"); }}')
            staged_map[key] = f'"{css_fam}", {base_fam}'
        return staged_map[key]

    for pg in scene.get("pages") or []:
        for tbl in pg.get("tables") or []:
            for c in tbl.get("cells") or []:
                c["_css_fam"] = _register_item_font(c)
        for t in pg.get("texts") or []:
            t["_css_fam"] = _register_item_font(t)

    font_face_css = ("\n".join(font_face_rules) + "\n") if font_face_rules else ""
    archive = pymupdf.Archive(font_stage_dir) if font_face_rules else None

    def _rgb01(arr: list[int] | None) -> tuple[float, float, float] | None:
        if not arr:
            return None
        return (arr[0] / 255.0, arr[1] / 255.0, arr[2] / 255.0)

    def _hex_rgb(arr: list[int] | None) -> str:
        if not arr:
            return "#231F20"
        return f"#{arr[0]:02X}{arr[1]:02X}{arr[2]:02X}"

    doc = pymupdf.open()
    try:
        for pg in scene.get("pages") or []:
            page = doc.new_page(width=float(pg["w"]), height=float(pg["h"]))

            # 1. Clean Vector Shapes (ZERO clipping masks!)
            for s in pg.get("shapes") or []:
                shp = page.new_shape()
                f01 = _rgb01(s.get("fill"))
                s01 = _rgb01(s.get("stroke"))
                sw = float(s.get("sw") or 0.75)
                op = float(s.get("op") or 100.0) / 100.0
                if s["kind"] == "rect":
                    shp.draw_rect(pymupdf.Rect(s["x"], s["y"], s["x"] + s["w"], s["y"] + s["h"]))
                else:
                    for cmd in s.get("cmds") or []:
                        cop = cmd[0]
                        if cop == "re":
                            shp.draw_rect(pymupdf.Rect(cmd[1], cmd[2], cmd[1] + cmd[3], cmd[2] + cmd[4]))
                        elif cop == "l":
                            shp.draw_line(pymupdf.Point(cmd[1], cmd[2]), pymupdf.Point(cmd[3], cmd[4]))
                        elif cop == "c":
                            shp.draw_bezier(
                                pymupdf.Point(cmd[1], cmd[2]),
                                pymupdf.Point(cmd[3], cmd[4]),
                                pymupdf.Point(cmd[5], cmd[6]),
                                pymupdf.Point(cmd[7], cmd[8]),
                            )
                shp.finish(
                    color=s01,
                    fill=f01,
                    width=sw,
                    fill_opacity=op if f01 else 1.0,
                    stroke_opacity=op if s01 else 1.0,
                    closePath=bool(s.get("closed")),
                )
                shp.commit()

            # 2. Genuine Logos & Icons
            for im in pg.get("images") or []:
                if os.path.isfile(im["path"]):
                    page.insert_image(
                        pymupdf.Rect(im["x"], im["y"], im["x"] + im["w"], im["y"] + im["h"]),
                        filename=im["path"],
                    )

            # 3. Editable Vector Table Grids + Cell Text
            for tbl in pg.get("tables") or []:
                for c in tbl.get("cells") or []:
                    shp = page.new_shape()
                    r_cell = pymupdf.Rect(c["x"], c["y"], c["x"] + c["w"], c["y"] + c["h"])
                    shp.draw_rect(r_cell)
                    shp.finish(color=_rgb01(c.get("stroke")), fill=_rgb01(c.get("fill")), width=float(c.get("sw") or 0.85))
                    shp.commit()
                    if c.get("text"):
                        dir_a = "rtl" if c.get("rtl") else "ltr"
                        wt = "700" if c.get("bold") else "400"
                        c_fam = c.get("_css_fam") or base_fam
                        css = f"{font_face_css}* {{ font-family: {c_fam}; direction: {dir_a}; text-align: {c['align']}; margin: 0; padding: 0; color: {_hex_rgb(c.get('color'))}; font-size: {c['sz']}pt; font-weight: {wt}; line-height: 1.15; }}"
                        lines_h = "".join(f"<div>{html_mod.escape(ln)}</div>" for ln in str(c["text"]).splitlines())
                        box = pymupdf.Rect(c["x"] + 2.0, c["y"] + 1.5, c["x"] + c["w"] - 2.0, c["y"] + c["h"] - 1.5)
                        if box.width > 4 and box.height > 4:
                            try:
                                page.insert_htmlbox(box, f'<div dir="{dir_a}">{lines_h}</div>', css=css, archive=archive, scale_low=0.65)
                            except Exception:
                                pass

            # 4. Live Editable TextBoxes
            for t in pg.get("texts") or []:
                dir_a = "rtl" if t.get("rtl") else "ltr"
                wt = "700" if t.get("bold") else "400"
                t_fam = t.get("_css_fam") or base_fam
                css = f"{font_face_css}* {{ font-family: {t_fam}; direction: {dir_a}; text-align: {t['align']}; margin: 0; padding: 0; color: {_hex_rgb(t.get('color'))}; font-size: {t['sz']}pt; font-weight: {wt}; line-height: {t['leading']}pt; }}"
                lines_h = "".join(f'<div style="white-space:nowrap;">{html_mod.escape(ln)}</div>' for ln in str(t["text"]).splitlines())
                box = pymupdf.Rect(t["x"], t["y"], t["x"] + t["w"], t["y"] + t["h"])
                try:
                    page.insert_htmlbox(box, f'<div dir="{dir_a}">{lines_h}</div>', css=css, archive=archive, scale_low=0.72)
                except Exception:
                    pass

        os.makedirs(os.path.dirname(os.path.abspath(out_pdf)), exist_ok=True)
        doc.save(out_pdf, garbage=4, deflate=True, deflate_images=True, deflate_fonts=True, clean=True)
        return os.path.isfile(out_pdf) and os.path.getsize(out_pdf) > 500
    finally:
        doc.close()
        shutil.rmtree(font_stage_dir, ignore_errors=True)


def repair_pdf_for_vector_edit(pdf_path: str, out_pdf: str) -> tuple[str, str]:
    """Produce a clean, unclipped, 100% live-editable vector PDF (used for .svg & fallback .ai exports)."""
    with tempfile.TemporaryDirectory(prefix="cdrop_vec_rep_") as tmp:
        scene = _extract_structured_scene(pdf_path, tmp)
        if _build_clean_unclipped_vector_pdf_from_scene(scene, out_pdf):
            return out_pdf, "clean_unclipped_vector"
        shutil.copy2(pdf_path, out_pdf)
        return out_pdf, "direct_copy"


def convert_pdf_to_ai(pdf_path: str, out_ai: str) -> dict[str, Any]:
    """Convert ANY PDF (clean, broken-CMap, hybrid with raster tables, or scanned!) into a 100% Human-Editable .ai!

    - Zero page clipping masks
    - Every rasterized table image reconstructed into crisp vector cells + live editable text boxes
    - Every text heading, label & cell created as a TRUE native Illustrator areaText box!
    """
    os.makedirs(os.path.dirname(os.path.abspath(out_ai)), exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="cdrop_pdf2ai_") as tmp:
        scene = _extract_structured_scene(pdf_path, tmp)
        # 1. Primary: Build TRUE NATIVE .ai via installed Adobe Illustrator ExtendScript JSX!
        if _build_native_ai_via_illustrator_jsx(scene, out_ai, tmp):
            return {
                "ok": True,
                "output_path": out_ai,
                "engine": "illustrator_native_jsx_editable",
                "mode": "native_illustrator_jsx",
                "pages": len(scene["pages"]),
                "tables": sum(len(p["tables"]) for p in scene["pages"]),
            }

        # 2. Fallback (if Illustrator is not installed on this PC): clean unclipped vector PDF-compatible .ai!
        if _build_clean_unclipped_vector_pdf_from_scene(scene, out_ai):
            return {
                "ok": True,
                "output_path": out_ai,
                "engine": "clean_unclipped_vector_ai",
                "mode": "clean_unclipped_vector",
                "pages": len(scene["pages"]),
                "tables": sum(len(p["tables"]) for p in scene["pages"]),
            }

        shutil.copy2(pdf_path, out_ai)
        return {"ok": True, "output_path": out_ai, "engine": "pdf_compatible_ai", "mode": "direct_copy"}


def convert_svg_to_ai(svg_path: str, out_ai: str) -> dict[str, Any]:
    """Convert SVG directly into 100% editable vector .ai."""
    with tempfile.TemporaryDirectory(prefix="cdrop_svg2ai_") as tmp:
        svg_doc = pymupdf.open(svg_path)
        pdf_bytes = svg_doc.convert_to_pdf()
        svg_doc.close()
        tmp_pdf = os.path.join(tmp, "from_svg.pdf")
        with open(tmp_pdf, "wb") as f:
            f.write(pdf_bytes)
        return convert_pdf_to_ai(tmp_pdf, out_ai)


def convert_image_to_ai(img_path: str, out_ai: str) -> dict[str, Any]:
    """Wrap an image (or reconstruct if it contains a raster table/document!) into an editable .ai document."""
    with tempfile.TemporaryDirectory(prefix="cdrop_img2ai_") as tmp:
        with Image.open(img_path) as im:
            w_px, h_px = im.size
        w_pt = max(72.0, min(2000.0, w_px * 72.0 / 150.0))
        h_pt = max(72.0, min(2000.0, h_px * 72.0 / 150.0))
        doc = pymupdf.open()
        page = doc.new_page(width=w_pt, height=h_pt)
        page.insert_image(pymupdf.Rect(0, 0, w_pt, h_pt), filename=img_path)
        tmp_pdf = os.path.join(tmp, "img_artboard.pdf")
        doc.save(tmp_pdf, deflate=True)
        doc.close()
        return convert_pdf_to_ai(tmp_pdf, out_ai)
