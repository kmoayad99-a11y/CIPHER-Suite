"""Flagship 100% Human-Editable ANY File -> Adobe Illustrator (.ai) Engine.

Builds GENUINE 100% EDITABLE Adobe Illustrator (.ai) documents with:
1. ZERO page-level clipping masks (every object is directly clickable & editable!)
2. Pure-NumPy Raster-Table Detection & Reconstruction: ANY embedded raster table image inside a PDF or standalone
   image is automatically detected and rebuilt as crisp editable vector table cells + live editable text boxes.
3. Native Adobe Illustrator ExtendScript (JSX) Builder (when Illustrator is running):
   - Preserves lossless paths, gradients, masks & live text for clean vector PDFs & SVGs
   - Builds 2D artboard grids (max 5 cols) with 3 clean layers for repaired/OCR scenes
4. Open-Source Vectorization & Clean Vector PDF-Compatible .ai Fallback (when Illustrator is not running):
   - Traces raster images into multi-color cubic-Bezier vectors (never wraps flat bitmaps!)
   - Preserves SVG gradients, clipPaths, evenodd cutouts, lineCap/lineJoin/dashes, and painter Z-order.
"""

from __future__ import annotations

import html as html_mod
import io
import json
import os
import re
import shutil
import sys
import tempfile
from typing import Any

import numpy as np
import pymupdf
from PIL import Image

from .arabic_ocr import (
    apply_docx_arabic_fix_map,
    has_arabic,
    is_garbled_text,
    ocr_image_bilingual_lines,
    sanitize_xml_text,
)
from .font_registry import resolve_font_spec
from .image_to_editable import build_tight_text_erase_mask, inpaint_text_regions
from .raster_table import detect_raster_tables_in_image, detect_raster_tables_on_page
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
from .vectorize import load_normalized_image, svg_to_vector_pdf, vectorize_image_to_svg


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
    txt_joined = "".join(str(sp.get("text") or "") for sp in g[0].get("spans") or []).strip()
    is_short_badge = bool(
        txt_joined
        and len(txt_joined) <= 4
        and any(ch.isdigit() for ch in txt_joined)
        and not any(ch.isalpha() for ch in txt_joined)
    )
    if abs(blk_cx - page_cx) < float(pr.width) * 0.06 or is_short_badge:
        return "center"
    return "right" if is_rtl else "left"


def _table_merged_cells_list(tinfo: dict[str, Any]) -> list[tuple[int, int, int, int]]:
    """Return list of (r0, c0, r_span, c_span) for both vector tables and raster tables."""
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


def _build_table_spec(
    tinfo: dict[str, Any],
    visual_lines: list[dict[str, Any]],
    consumed_line_indices: set[int],
    origin_x: float,
    origin_y: float,
) -> dict[str, Any] | None:
    tb = tinfo["bbox"]
    col_xs = tinfo["col_xs"]
    row_ys = tinfo["row_ys"]
    R, C = int(tinfo["rows"]), int(tinfo["cols"])
    cell_fills = tinfo["cell_fills"]
    vmerge = tinfo["vmerge"]
    b_rgb = _hex_to_rgb255(tinfo.get("border_hex")) or [100, 100, 100]
    b_pt = round(float(tinfo.get("border_pt") or 0.85), 2)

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
        cx0 = float(col_xs[c0] - origin_x)
        cy0 = float(row_ys[r0] - origin_y)
        cw = max(6.0, float(col_xs[c0 + c_span] - col_xs[c0]))
        ch = max(6.0, float(row_ys[r0 + r_span] - row_ys[r0]))
        fhex = cell_fills[r0][c0]
        f_rgb = _hex_to_rgb255(fhex)
        bg_lum = (0.299 * f_rgb[0] + 0.587 * f_rgb[1] + 0.114 * f_rgb[2]) if f_rgb else 255.0
        is_dark = bool(f_rgb and bg_lum < 120.0)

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
            is_ocr_cell = bool(tinfo.get("is_raster_table")) or any(
                sp.get("_rescued") for ln in lns for sp in (ln.get("spans") or [])
            )
            sz_scale = 0.95 if is_ocr_cell else 1.0
            font_sz = max(6.5, min(20.0, float(lns[0].get("size") or 9.5) * sz_scale))
            flags0 = int(lns[0].get("flags") or 0)
            is_bold = is_bold or bool(flags0 & 16 or "bold" in str(lns[0].get("font", "")).lower())

            sampled_rgb = _int_to_rgb255(int(lns[0].get("color") if lns[0].get("color") is not None else 0x231F20))
            text_lum = 0.299 * sampled_rgb[0] + 0.587 * sampled_rgb[1] + 0.114 * sampled_rgb[2]
            if is_dark and abs(text_lum - bg_lum) < 40.0:
                t_rgb = [255, 255, 255]
            else:
                t_rgb = sampled_rgb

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

    return {"cells": cells_spec} if cells_spec else None


def _build_textbox_specs(remaining_lines: list[dict[str, Any]], pr: pymupdf.Rect) -> list[dict[str, Any]]:
    groups = _group_lines_into_textboxes(remaining_lines)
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

        is_ocr_grp = any(sp.get("_rescued") for ln in g for sp in (ln.get("spans") or []))
        sz_scale = 0.95 if is_ocr_grp else 1.0
        first_sz = max(6.0, float(g[0].get("size") or 12.0))
        sz_pt = max(6.0, min(120.0, first_sz * sz_scale))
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
            rh = max(18.0, raw_h * 1.24 + 10.0)
            leading = round(max(sz_pt * 1.15, avg_step * 0.98), 1)

        raw_tf = str(g[0].get("font") or "")
        fspec_t = resolve_font_spec(raw_tf, is_arabic=is_rtl, is_bold=is_bold)
        texts_out.append(
            {
                "x": round(float(rx0 - pr.x0), 2),
                "y": round(float(ry0 - pr.y0), 2),
                "w": round(max(20.0, float(rw)), 2),
                "h": round(max(14.0, float(rh)), 2),
                "raw_x0": round(float(bx0 - pr.x0), 2),
                "raw_x1": round(float(bx1 - pr.x0), 2),
                "raw_y0": round(float(by0 - pr.y0), 2),
                "raw_y1": round(float(by1 - pr.y0), 2),
                "single": len(g) == 1,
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
    return texts_out


def _inpaint_pdf_image_regions(
    pil_rgb: Image.Image,
    img_rect: pymupdf.Rect,
    ocr_lines: list[dict[str, Any]],
    table_rects: list[pymupdf.Rect],
) -> Image.Image:
    """Erase extracted OCR text and partial table regions from a rich raster background image."""
    if img_rect.width <= 0 or img_rect.height <= 0:
        return pil_rgb
    W, H = pil_rgb.size
    sx = float(W) / float(img_rect.width)
    sy = float(H) / float(img_rect.height)

    ocr_px: list[dict[str, Any]] = []
    for ln in ocr_lines:
        lb = pymupdf.Rect(ln["bbox"]) & img_rect
        if lb.is_empty:
            continue
        bx0 = int(round((lb.x0 - img_rect.x0) * sx))
        by0 = int(round((lb.y0 - img_rect.y0) * sy))
        bx1 = int(round((lb.x1 - img_rect.x0) * sx))
        by1 = int(round((lb.y1 - img_rect.y0) * sy))
        if bx1 > bx0 + 1 and by1 > by0 + 1:
            ocr_px.append({"bbox_px": (bx0, by0, bx1, by1)})

    tbl_px: list[tuple[int, int, int, int]] = []
    for tr in table_rects:
        tb = tr & img_rect
        if tb.is_empty:
            continue
        tx0 = int(round((tb.x0 - img_rect.x0) * sx))
        ty0 = int(round((tb.y0 - img_rect.y0) * sy))
        tx1 = int(round((tb.x1 - img_rect.x0) * sx))
        ty1 = int(round((tb.y1 - img_rect.y0) * sy))
        if tx1 > tx0 + 2 and ty1 > ty0 + 2:
            tbl_px.append((tx0, ty0, tx1, ty1))

    if not ocr_px and not tbl_px:
        return pil_rgb
    mask = build_tight_text_erase_mask(pil_rgb, ocr_px, tbl_px)
    return inpaint_text_regions(pil_rgb, mask)


def _is_light_paper_scan(pil_rgb: Image.Image) -> bool:
    arr = np.array(pil_rgb, dtype=np.uint8)
    if arr.size == 0:
        return False
    gray = 0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]
    mean_lum = float(np.mean(gray))
    light_ratio = float(np.mean(gray >= 180.0))
    b = max(2, min(8, min(arr.shape[0], arr.shape[1]) // 20))
    border_lum = float(
        np.mean(
            np.concatenate([
                gray[:b, :].ravel(),
                gray[-b:, :].ravel(),
                gray[:, :b].ravel(),
                gray[:, -b:].ravel(),
            ])
        )
    )
    return (mean_lum >= 180.0 or light_ratio >= 0.55) and (border_lum >= 180.0 or light_ratio >= 0.65)


def _rect_is_axis_aligned_box(items: list[Any], rect: pymupdf.Rect) -> bool:
    if len(items) == 1 and items[0][0] == "qu":
        q = items[0][1]
        pts = [(q.ul.x, q.ul.y), (q.ur.x, q.ur.y), (q.lr.x, q.lr.y), (q.ll.x, q.ll.y)]
        return all(
            (abs(px - rect.x0) < 1.0 or abs(px - rect.x1) < 1.0)
            and (abs(py - rect.y0) < 1.0 or abs(py - rect.y1) < 1.0)
            for px, py in pts
        )
    if 3 <= len(items) <= 5 and all(it[0] == "l" for it in items):
        for it in items:
            p1, p2 = it[1], it[2]
            if not (abs(p1.x - p2.x) < 0.8 or abs(p1.y - p2.y) < 0.8):
                return False
            for pt in (p1, p2):
                if not (
                    (abs(pt.x - rect.x0) < 1.0 or abs(pt.x - rect.x1) < 1.0)
                    and (abs(pt.y - rect.y0) < 1.0 or abs(pt.y - rect.y1) < 1.0)
                ):
                    return False
        return True
    return False


def _match_image_seqno(
    ir: pymupdf.Rect,
    img_log: list[tuple[int, pymupdf.Rect]],
    used_log_indices: set[int],
    fallback: int,
) -> int:
    best_idx = -1
    best_score = 0.0
    for idx_l, (seq_idx, lr) in enumerate(img_log):
        if idx_l in used_log_indices:
            continue
        inter = ir & lr
        if inter.is_empty:
            continue
        union_area = ir.get_area() + lr.get_area() - inter.get_area()
        iou = (inter.get_area() / union_area) if union_area > 0 else 0.0
        if iou > best_score:
            best_score = iou
            best_idx = idx_l
    if best_idx >= 0 and best_score >= 0.25:
        used_log_indices.add(best_idx)
        return img_log[best_idx][0]
    return fallback


def _crop_bleed_image_bytes(bio_bytes: bytes, raw_ir: pymupdf.Rect, clipped_ir: pymupdf.Rect) -> bytes:
    """When a PDF image bleeds past the page edge, crop the hidden overhang pixels so placement isn't squished."""
    if raw_ir.width <= 1.0 or raw_ir.height <= 1.0:
        return bio_bytes
    l_f = max(0.0, (clipped_ir.x0 - raw_ir.x0) / raw_ir.width)
    r_f = max(0.0, (raw_ir.x1 - clipped_ir.x1) / raw_ir.width)
    t_f = max(0.0, (clipped_ir.y0 - raw_ir.y0) / raw_ir.height)
    b_f = max(0.0, (raw_ir.y1 - clipped_ir.y1) / raw_ir.height)
    if max(l_f, r_f, t_f, b_f) < 0.01:
        return bio_bytes
    try:
        with Image.open(io.BytesIO(bio_bytes)) as im:
            W, H = im.size
            cx0 = max(0, min(W - 2, int(round(l_f * W))))
            cy0 = max(0, min(H - 2, int(round(t_f * H))))
            cx1 = max(cx0 + 2, min(W, int(round((1.0 - r_f) * W))))
            cy1 = max(cy0 + 2, min(H, int(round((1.0 - b_f) * H))))
            cropped = im.crop((cx0, cy0, cx1, cy1))
            out = io.BytesIO()
            fmt = "JPEG" if (bio_bytes[:2] == b"\xff\xd8" and cropped.mode == "RGB") else "PNG"
            if fmt == "JPEG":
                cropped.save(out, format="JPEG", quality=88, subsampling=0, optimize=True)
            else:
                cropped.save(out, format="PNG", optimize=True)
            return out.getvalue()
    except Exception:
        return bio_bytes


def _extract_structured_scene(
    pdf_path: str,
    tmp_dir: str,
    docx_fix_map: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Decompose ANY PDF into clean, unclipped, 100% human-editable layers:
    - Vector shapes (clipped strictly via PDF clip stack, zero outer bleed artifacts)
    - Genuine logos/icons/photos (raster table images & light-paper scans stripped; rich scanned posters inpainted!)
    - Editable Tables (vector tables + reconstructed raster tables with merged cells & OCR cell text)
    - Editable TextBoxes (clean Unicode Arabic & English text, zero broken CMap)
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
        saved_img_files: dict[int, str] = {}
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

            tdict = page.get_text("dict") or {}
            raw_lines = _flatten_and_merge_row_lines(tdict.get("blocks") or [])
            is_scanned_page = (len(raw_lines) == 0) and bool(page.get_image_info(xrefs=False))
            visual_lines = _rescue_garbled_lines_on_page(page, raw_lines, tmp_dir, doc=doc)
            if docx_fix_map:
                for ln in visual_lines:
                    for sp in ln.get("spans") or []:
                        st = str(sp.get("text") or "")
                        if st:
                            sp["text"] = apply_docx_arabic_fix_map(st, docx_fix_map)

            raw_drawings = page.get_drawings(extended=True) or []
            vec_tables = _detect_real_tables(page, raw_drawings)
            raster_tables, suppressed_img_rects = detect_raster_tables_on_page(
                page, doc, tmp_dir, existing_tables=vec_tables
            )
            all_tables = vec_tables + raster_tables

            suppressed_draw_indices: set[int] = set()
            for tinfo in vec_tables:
                suppressed_draw_indices.update(tinfo["drawing_indices"])

            # Maintain PDF clip stack using level-indexed extended drawings
            clip_stack: list[tuple[int, pymupdf.Rect]] = []
            active_drawings: list[tuple[dict[str, Any], pymupdf.Rect]] = []
            for idx_d, d in enumerate(raw_drawings):
                lvl = int(d.get("level") or 0)
                while clip_stack and clip_stack[-1][0] >= lvl:
                    clip_stack.pop()
                if d.get("type") == "clip":
                    cr = d.get("scissor") or d.get("rect")
                    if cr is not None:
                        clip_stack.append((lvl, pymupdf.Rect(cr) & pr))
                    continue
                if idx_d in suppressed_draw_indices:
                    continue
                eff_clip = pymupdf.Rect(pr)
                for _, cr in clip_stack:
                    eff_clip = eff_clip & cr
                if eff_clip.is_empty or eff_clip.width < 0.2 or eff_clip.height < 0.2:
                    continue
                rect = d.get("rect")
                items = d.get("items") or []
                if not rect or not items or not rect.intersects(eff_clip):
                    continue
                active_drawings.append((d, eff_clip))

            if len(active_drawings) > 15000:
                indexed = list(enumerate(active_drawings))
                indexed.sort(
                    key=lambda kv: (kv[1][0]["rect"].width * kv[1][0]["rect"].height) if kv[1][0].get("rect") else 0.0,
                    reverse=True,
                )
                keep = {kv[0] for kv in indexed[:15000]}
                active_drawings = [pair for i, pair in enumerate(active_drawings) if i in keep]

            shapes_out: list[dict[str, Any]] = []
            for idx_s, (d, eff_clip) in enumerate(active_drawings):
                rect = d["rect"]
                items = d["items"]
                dtype = str(d.get("type") or "")
                has_fill = ("f" in dtype) if dtype else (d.get("fill") is not None)
                has_stroke = ("s" in dtype) if dtype else (d.get("color") is not None)
                fill_hex = _rgb_tuple_to_hex(d.get("fill")) if has_fill else None
                stroke_hex = _rgb_tuple_to_hex(d.get("color")) if has_stroke else None
                fill_op = float(d.get("fill_opacity") if d.get("fill_opacity") is not None else 1.0)
                stroke_op = float(d.get("stroke_opacity") if d.get("stroke_opacity") is not None else 1.0)
                raw_sw = d.get("width")
                # PDF 0-width stroke is a device hairline (~0.35pt)
                stroke_w = (0.35 if (raw_sw is None or float(raw_sw) <= 0.0) else max(0.25, float(raw_sw))) if has_stroke else 0.0
                if (not fill_hex or fill_op <= 0.01) and (not stroke_hex or stroke_w <= 0.0 or stroke_op <= 0.01):
                    continue

                cap_raw = d.get("lineCap")
                cap = int(cap_raw[0] if isinstance(cap_raw, (tuple, list)) and cap_raw else (cap_raw or 0))
                cap = cap if cap in (0, 1, 2) else 0
                join_raw = d.get("lineJoin")
                join = int(join_raw) if join_raw is not None else 0
                join = join if join in (0, 1, 2) else 0

                dashes_raw = str(d.get("dashes") or "").strip()
                dashes_list: list[float] = []
                if dashes_raw and "[" in dashes_raw and "]" in dashes_raw:
                    inner_d = dashes_raw[dashes_raw.find("[") + 1 : dashes_raw.find("]")]
                    for tok in inner_d.split():
                        try:
                            v = float(tok)
                            if v > 0.0:
                                dashes_list.append(round(v, 2))
                        except ValueError:
                            pass
                dashes_str = dashes_raw if dashes_list else None

                seqno = int(d.get("seqno") if d.get("seqno") is not None else idx_s)
                even_odd = bool(d.get("even_odd"))
                fill_rgb = _hex_to_rgb255(fill_hex) if fill_op > 0.01 else None
                stroke_rgb = _hex_to_rgb255(stroke_hex) if (stroke_w > 0.0 and stroke_op > 0.01) else None
                common_props = {
                    "fill": fill_rgb,
                    "stroke": stroke_rgb,
                    "sw": round(stroke_w, 2),
                    "op": round(min(100.0, max(fill_op, stroke_op) * 100.0), 1),
                    "fill_op": round(max(0.0, min(1.0, fill_op)), 3),
                    "stroke_op": round(max(0.0, min(1.0, stroke_op)), 3),
                    "cap": cap,
                    "join": join,
                    "dashes": dashes_list,
                    "dashes_str": dashes_str,
                    "even_odd": even_odd,
                    "seqno": seqno,
                }

                if len(items) == 1 and items[0][0] == "re":
                    clipped = items[0][1] & eff_clip
                    if clipped.is_empty or clipped.width < 0.6 or clipped.height < 0.6:
                        continue
                    shapes_out.append(
                        {
                            "kind": "rect",
                            "x": round(float(clipped.x0 - pr.x0), 2),
                            "y": round(float(clipped.y0 - pr.y0), 2),
                            "w": round(float(clipped.width), 2),
                            "h": round(float(clipped.height), 2),
                            **common_props,
                        }
                    )
                    continue

                x0, y0, x1, y1 = _compute_items_bounds(items, rect)
                max_ov = max(
                    max(0.0, eff_clip.x0 - x0),
                    max(0.0, x1 - eff_clip.x1),
                    max(0.0, eff_clip.y0 - y0),
                    max(0.0, y1 - eff_clip.y1),
                )
                if max_ov > max(24.0, 0.08 * min(eff_clip.width, eff_clip.height)):
                    if _rect_is_axis_aligned_box(items, rect):
                        clipped = rect & eff_clip
                        if clipped.is_empty or clipped.width < 0.6 or clipped.height < 0.6:
                            continue
                        shapes_out.append(
                            {
                                "kind": "rect",
                                "x": round(float(clipped.x0 - pr.x0), 2),
                                "y": round(float(clipped.y0 - pr.y0), 2),
                                "w": round(float(clipped.width), 2),
                                "h": round(float(clipped.height), 2),
                                **common_props,
                            }
                        )
                        continue
                    scissor = d.get("scissor")
                    if scissor is not None and (scissor.width < (x1 - x0) * 0.92 or scissor.height < (y1 - y0) * 0.92):
                        continue
                    if (not fill_hex) and max_ov > 0.40 * min(pw, ph):
                        continue
                if (x1 - x0) < 0.7 and (y1 - y0) < 0.7 and not stroke_hex:
                    continue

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
                        r = it[1] & eff_clip
                        if not r.is_empty:
                            cmds.append(["re", round(r.x0 - pr.x0, 2), round(r.y0 - pr.y0, 2), round(r.width, 2), round(r.height, 2)])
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
                            **common_props,
                        }
                    )

            # 4. Genuine Logos / Icons / Photos & Rich Scanned Backgrounds (with true seqno Z-order)
            bboxlog = page.get_bboxlog() or []
            img_log = [(seq_i, pymupdf.Rect(rb)) for seq_i, (op_t, rb) in enumerate(bboxlog) if op_t == "fill-image"]
            used_img_log: set[int] = set()

            images_out: list[dict[str, Any]] = []
            img_infos = page.get_image_info(xrefs=True) or []
            seen_img: set[tuple[int, int, int, int, int]] = set()
            inline_rects: list[tuple[pymupdf.Rect, int]] = []

            def _process_raster_image(bio_bytes: bytes, ir: pymupdf.Rect, seq_idx: int) -> None:
                is_full_scan = is_scanned_page and (visual_lines or raster_tables) and ir.width >= pw * 0.75 and ir.height >= ph * 0.75
                partial_tbls = [sr for sr in suppressed_img_rects if not (ir & sr).is_empty]
                needs_inpaint = False

                if is_full_scan or partial_tbls:
                    try:
                        with Image.open(io.BytesIO(bio_bytes)) as raw_pil:
                            pil_rgb = raw_pil.convert("RGB")
                        if is_full_scan and _is_light_paper_scan(pil_rgb) and (len(visual_lines) >= 3 or len(raster_tables) >= 1):
                            return
                        if is_full_scan or partial_tbls:
                            tbl_rects_inpaint = [t["bbox"] for t in all_tables] if is_full_scan else partial_tbls
                            lines_inpaint = visual_lines if is_full_scan else []
                            cleaned = _inpaint_pdf_image_regions(pil_rgb, ir, lines_inpaint, tbl_rects_inpaint)
                            out_bio = io.BytesIO()
                            cleaned.save(out_bio, format="PNG", optimize=True)
                            bio_bytes = out_bio.getvalue()
                            needs_inpaint = True
                    except Exception:
                        if is_full_scan:
                            return

                fp = _save_temp_img(bio_bytes)
                # Scanned/inpainted backdrops belong behind extracted vector/text overlays if no earlier seqno
                eff_seq = 0 if (is_full_scan and needs_inpaint and seq_idx == 0) else seq_idx
                images_out.append(
                    {
                        "path": fp.replace("\\", "/"),
                        "x": round(float(ir.x0 - pr.x0), 2),
                        "y": round(float(ir.y0 - pr.y0), 2),
                        "w": round(float(ir.width), 2),
                        "h": round(float(ir.height), 2),
                        "seqno": eff_seq,
                    }
                )

            for idx_inf, info in enumerate(img_infos):
                xref = int(info.get("xref") or 0)
                bbox = info.get("bbox")
                if not bbox:
                    continue
                raw_ir = pymupdf.Rect(bbox)
                ir = raw_ir & pr
                if ir.is_empty or ir.width < 2.0 or ir.height < 2.0:
                    continue
                if any(
                    not (ir & sr).is_empty and (ir & sr).get_area() >= 0.65 * ir.get_area()
                    for sr in suppressed_img_rects
                ):
                    continue
                seq_idx = _match_image_seqno(ir, img_log, used_img_log, len(bboxlog) + idx_inf)
                if xref <= 0:
                    inline_rects.append((ir, seq_idx))
                    continue
                key = (xref, int(round(ir.x0)), int(round(ir.y0)), int(round(ir.x1)), int(round(ir.y1)))
                if key in seen_img:
                    continue
                seen_img.add(key)
                bio = _extract_image_stream(
                    doc,
                    xref,
                    display_w_pt=float(raw_ir.width),
                    display_h_pt=float(raw_ir.height),
                    cache=img_cache,
                    transform=info.get("transform"),
                )
                if bio is None:
                    continue
                img_bytes = _crop_bleed_image_bytes(bio.getvalue(), raw_ir, ir)
                _process_raster_image(img_bytes, ir, seq_idx)

            if inline_rects:
                merged_inline: list[tuple[pymupdf.Rect, int]] = []
                for ir, seq_idx in sorted(inline_rects, key=lambda pair: (pair[0].y0, pair[0].x0)):
                    placed = False
                    for idx_m, (mr, mseq) in enumerate(merged_inline):
                        if pymupdf.Rect(mr.x0 - 3, mr.y0 - 3, mr.x1 + 3, mr.y1 + 3).intersects(ir):
                            merged_inline[idx_m] = (mr | ir, min(mseq, seq_idx))
                            placed = True
                            break
                    if not placed:
                        merged_inline.append((ir, seq_idx))
                for mr, mseq in merged_inline:
                    if any(
                        not (mr & sr).is_empty and (mr & sr).get_area() >= 0.65 * mr.get_area()
                        for sr in suppressed_img_rects
                    ):
                        continue
                    bio = _extract_inline_graphic_stream(page, mr, dpi=220)
                    if bio is None:
                        continue
                    _process_raster_image(bio.getvalue(), mr, mseq)

            # 5. Structured Editable Tables
            consumed_line_indices: set[int] = set()
            tables_out: list[dict[str, Any]] = []
            for tinfo in all_tables:
                tspec = _build_table_spec(tinfo, visual_lines, consumed_line_indices, float(pr.x0), float(pr.y0))
                if tspec:
                    tables_out.append(tspec)

            # 6. Remaining Editable Non-Table TextBoxes
            remaining = [ln for i, ln in enumerate(visual_lines) if i not in consumed_line_indices]
            texts_out = _build_textbox_specs(remaining, pr)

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

function _applyStyle(item, fillArr, strokeArr, sw, fillOp, strokeOp, cap, join, dashesArr) {
    var hasF = Boolean(fillArr && (fillOp === undefined || fillOp > 0.01));
    var hasS = Boolean(strokeArr && sw > 0 && (strokeOp === undefined || strokeOp > 0.01));
    if (hasF) { item.filled = true; item.fillColor = _rgb(fillArr); } else { item.filled = false; }
    if (hasS) {
        item.stroked = true;
        item.strokeColor = _rgb(strokeArr);
        item.strokeWidth = sw;
        try {
            if (cap === 1) item.strokeCap = StrokeCap.ROUNDENDCAP;
            else if (cap === 2) item.strokeCap = StrokeCap.PROJECTINGENDCAP;
            else item.strokeCap = StrokeCap.BUTTENDCAP;
        } catch (e) {}
        try {
            if (join === 1) item.strokeJoin = StrokeJoin.ROUNDENDJOIN;
            else if (join === 2) item.strokeJoin = StrokeJoin.BEVELENDJOIN;
            else item.strokeJoin = StrokeJoin.MITERENDJOIN;
        } catch (e) {}
        if (dashesArr && dashesArr.length > 0) {
            try { item.strokeDashes = dashesArr; } catch (e) {}
        }
    } else {
        item.stroked = false;
    }
    var effOp = 100;
    if (hasF && !hasS && fillOp !== undefined) effOp = fillOp * 100;
    else if (hasS && !hasF && strokeOp !== undefined) effOp = strokeOp * 100;
    else if (hasF && hasS && (fillOp !== undefined || strokeOp !== undefined)) {
        effOp = Math.max(fillOp !== undefined ? fillOp : 1, strokeOp !== undefined ? strokeOp : 1) * 100;
    }
    if (effOp < 99.5) { try { item.opacity = Math.max(0, Math.min(100, effOp)); } catch (e) {} }
}

var _RTL_PSTYLES = {};

function _initRtlParagraphStyles(doc) {
    _RTL_PSTYLES = {};
    if (typeof ParagraphDirectionType === 'undefined' || ParagraphDirectionType.RIGHT_TO_LEFT_DIRECTION === undefined) {
        return;
    }
    var specs = [
        ['right', 'CIPHER_RTL_Right', Justification.RIGHT],
        ['center', 'CIPHER_RTL_Center', Justification.CENTER],
        ['left', 'CIPHER_RTL_Left', Justification.LEFT]
    ];
    for (var i = 0; i < specs.length; i++) {
        try {
            var ps = doc.paragraphStyles.add(specs[i][1]);
            // Illustrator ignores direct paragraphDirection writes on TextRange; applying a ParagraphStyle works reliably
            ps.paragraphAttributes.paragraphDirection = ParagraphDirectionType.RIGHT_TO_LEFT_DIRECTION;
            ps.paragraphAttributes.justification = specs[i][2];
            try { ps.paragraphAttributes.everyLineComposer = true; } catch (e) {}
            _RTL_PSTYLES[specs[i][0]] = ps;
        } catch (e) {}
    }
}

function _applyTextStyle(tf, sz, leading, isBold, colArr, align, isRtl, fontPs, fontFamily, txt) {
    var just = Justification.LEFT;
    if (align === 'center') just = Justification.CENTER;
    else if (align === 'right') just = Justification.RIGHT;
    // Apply RTL ParagraphStyle FIRST (before characterAttributes) so clearOverrides never wipes font/size/color
    if (isRtl) {
        var psKey = (align === 'center') ? 'center' : ((align === 'left') ? 'left' : 'right');
        var rtlPs = _RTL_PSTYLES[psKey];
        if (rtlPs) {
            try { rtlPs.applyTo(tf.textRange, true); } catch (e) {}
        }
    }
    try {
        var rng = tf.textRange;
        var ca = rng.characterAttributes;
        ca.size = Math.max(5.5, sz || 10);
        ca.textFont = _resolveJsxFont(fontPs, fontFamily, isRtl, isBold);
        if (colArr) { ca.fillColor = _rgb(colArr); }
        if (leading && leading > 4) {
            try { ca.autoLeading = false; ca.leading = leading; } catch (e) {}
        }
        if (isRtl) {
            try {
                if (typeof LanguageType !== 'undefined' && LanguageType.ARABIC !== undefined) {
                    ca.language = LanguageType.ARABIC;
                }
            } catch (e) {}
            try {
                if (typeof DigitSetType !== 'undefined') {
                    var sTxt = String(txt || '');
                    var hasAsc = /[0-9]/.test(sTxt);
                    var hasHin = /[\u0660-\u0669]/.test(sTxt);
                    if (hasAsc && !hasHin && DigitSetType.ARABIC_DIGITS !== undefined) {
                        ca.digitSet = DigitSetType.ARABIC_DIGITS;
                    } else if (hasHin && !hasAsc && DigitSetType.HINDI_DIGITS !== undefined) {
                        ca.digitSet = DigitSetType.HINDI_DIGITS;
                    }
                }
            } catch (e) {}
        }
    } catch (e) {}
    try {
        tf.textRange.paragraphAttributes.justification = just;
    } catch (e) {}
}

function _addAreaText(layer, ax, ay, pw, ph, x, y, w, h, txt, sz, leading, isBold, colArr, align, isRtl, fontPs, fontFamily) {
    var top = ay + (ph - y);
    var left = ax + x;
    var rect = layer.pathItems.rectangle(top, left, Math.max(12, w), Math.max(10, h));
    rect.filled = false;
    rect.stroked = false;
    var tf = layer.textFrames.areaText(rect);
    tf.contents = String(txt || '').replace(/\r\n/g, '\r').replace(/\n/g, '\r');
    _applyTextStyle(tf, sz, leading, isBold, colArr, align, isRtl, fontPs, fontFamily, txt);
    return tf;
}

function _addPointText(layer, ax, ay, pw, ph, t) {
    var rx0 = (t.raw_x0 !== undefined) ? t.raw_x0 : t.x;
    var rx1 = (t.raw_x1 !== undefined) ? t.raw_x1 : (t.x + t.w);
    var ry0 = (t.raw_y0 !== undefined) ? t.raw_y0 : t.y;
    var ry1 = (t.raw_y1 !== undefined) ? t.raw_y1 : (t.y + t.h);
    var anchorX = ax + rx0;
    if (t.align === 'right') anchorX = ax + rx1;
    else if (t.align === 'center') anchorX = ax + (rx0 + rx1) * 0.5;
    // Cap effective line box height so deep Arabic descenders never push baseline into the next line
    var boxH = Math.min(ry1 - ry0, Math.max(8, (t.sz || 12) * 1.22));
    var baseY = ay + (ph - (ry0 + boxH * 0.80));
    var tf = layer.textFrames.pointText([anchorX, baseY]);
    tf.contents = String(t.text || '').replace(/\r\n/g, ' ').replace(/\n/g, ' ');
    _applyTextStyle(tf, t.sz, t.leading, t.bold, t.color, t.align, t.rtl, t.font_ps, t.font_family, t.text);
    return tf;
}

function _buildShapeOnLayer(lyrArt, ax, ay, ph, s) {
    var fOp = (s.fill_op !== undefined) ? s.fill_op : ((s.op !== undefined) ? s.op / 100.0 : 1.0);
    var sOp = (s.stroke_op !== undefined) ? s.stroke_op : ((s.op !== undefined) ? s.op / 100.0 : 1.0);
    if (s.kind === 'rect') {
        var r = lyrArt.pathItems.rectangle(ay + (ph - s.y), ax + s.x, s.w, s.h);
        _applyStyle(r, s.fill, s.stroke, s.sw, fOp, sOp, s.cap, s.join, s.dashes);
        return;
    }
    if (s.kind === 'path' && s.cmds && s.cmds.length > 0) {
        var builtPaths = [];
        var subPts = [];
        var subAutoClosed = false;

        var flushSub = function(closedFlag) {
            if (subPts.length < 2) { subPts = []; subAutoClosed = false; return; }
            var isClosed = !!(closedFlag || subAutoClosed);
            if (subPts.length > 2) {
                var f0 = subPts[0];
                var l0 = subPts[subPts.length - 1];
                if (Math.abs(l0.a[0] - f0.a[0]) <= 0.5 && Math.abs(l0.a[1] - f0.a[1]) <= 0.5) {
                    f0.l = l0.l;
                    subPts.pop();
                    isClosed = true;
                }
            }
            if (subPts.length < 2) { subPts = []; subAutoClosed = false; return; }
            var pItem = lyrArt.pathItems.add();
            pItem.closed = isClosed;
            for (var k = 0; k < subPts.length; k++) {
                var sp = subPts[k];
                var pt = pItem.pathPoints.add();
                pt.anchor = sp.a;
                var hasH = (Math.abs(sp.l[0] - sp.a[0]) > 0.05 || Math.abs(sp.l[1] - sp.a[1]) > 0.05 ||
                            Math.abs(sp.r[0] - sp.a[0]) > 0.05 || Math.abs(sp.r[1] - sp.a[1]) > 0.05);
                pt.pointType = hasH ? PointType.SMOOTH : PointType.CORNER;
                pt.leftDirection = sp.l;
                pt.rightDirection = sp.r;
            }
            builtPaths.push(pItem);
            subPts = [];
            subAutoClosed = false;
        };

        for (var ci = 0; ci < s.cmds.length; ci++) {
            var cmd = s.cmds[ci];
            var op = cmd[0];
            if (op === 're') {
                flushSub(s.closed);
                var rr = lyrArt.pathItems.rectangle(ay + (ph - cmd[2]), ax + cmd[1], cmd[3], cmd[4]);
                builtPaths.push(rr);
            } else if (op === 'l') {
                if (subAutoClosed) flushSub(true);
                var p1 = [ax + cmd[1], ay + (ph - cmd[2])];
                var p2 = [ax + cmd[3], ay + (ph - cmd[4])];
                if (subPts.length === 0 || Math.abs(subPts[subPts.length - 1].a[0] - p1[0]) > 0.5 || Math.abs(subPts[subPts.length - 1].a[1] - p1[1]) > 0.5) {
                    flushSub(s.closed);
                    subPts.push({a: p1, l: p1, r: p1});
                }
                if (subPts.length >= 2 && Math.abs(p2[0] - subPts[0].a[0]) <= 0.5 && Math.abs(p2[1] - subPts[0].a[1]) <= 0.5) {
                    subPts[0].l = p2;
                    subAutoClosed = true;
                } else {
                    subPts.push({a: p2, l: p2, r: p2});
                }
            } else if (op === 'c') {
                if (subAutoClosed) flushSub(true);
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
                if (subPts.length >= 2 && Math.abs(c4[0] - subPts[0].a[0]) <= 0.5 && Math.abs(c4[1] - subPts[0].a[1]) <= 0.5) {
                    subPts[0].l = c3;
                    subAutoClosed = true;
                } else {
                    subPts.push({a: c4, l: c3, r: c4});
                }
            }
        }
        flushSub(s.closed);

        if (builtPaths.length === 1) {
            _applyStyle(builtPaths[0], s.fill, s.stroke, s.sw, fOp, sOp, s.cap, s.join, s.dashes);
            try { if (s.even_odd) builtPaths[0].evenodd = true; } catch (e) {}
        } else if (builtPaths.length > 1) {
            var comp = lyrArt.compoundPathItems.add();
            for (var bi = 0; bi < builtPaths.length; bi++) {
                builtPaths[bi].move(comp, ElementPlacement.PLACEATEND);
                _applyStyle(builtPaths[bi], s.fill, s.stroke, s.sw, s.fill ? 1.0 : 0.0, s.stroke ? 1.0 : 0.0, s.cap, s.join, s.dashes);
                try { builtPaths[bi].evenodd = !!s.even_odd; } catch (e) {}
            }
            var compOp = Math.max(s.fill ? fOp : 0.0, s.stroke ? sOp : 0.0) * 100.0;
            if (compOp > 0 && compOp < 99.5) { try { comp.opacity = compOp; } catch (e) {} }
        }
    }
}

function _placeImageOnLayer(doc, lyrArt, ax, ay, ph, im) {
    var f = new File(im.path);
    if (!f.exists) return;
    doc.activeLayer = lyrArt;
    var tgtLeft = ax + im.x;
    var tgtTop = ay + (ph - im.y);
    var tgtW = im.w;
    var tgtH = im.h;
    var prevR = lyrArt.rasterItems.length;
    var prevG = lyrArt.groupItems.length;
    var pl = lyrArt.placedItems.add();
    pl.file = f;
    pl.left = tgtLeft;
    pl.top = tgtTop;
    pl.width = tgtW;
    pl.height = tgtH;
    pl.move(lyrArt, ElementPlacement.PLACEATEND);
    pl.embed();
    var emb = null;
    if (lyrArt.rasterItems.length > prevR) {
        var rTail = lyrArt.rasterItems[lyrArt.rasterItems.length - 1];
        var rHead = lyrArt.rasterItems[0];
        emb = (lyrArt.pageItems.length > 0 && lyrArt.pageItems[lyrArt.pageItems.length - 1] === rTail) ? rTail : rHead;
    } else if (lyrArt.groupItems.length > prevG) {
        var gTail = lyrArt.groupItems[lyrArt.groupItems.length - 1];
        var gHead = lyrArt.groupItems[0];
        emb = (lyrArt.pageItems.length > 0 && lyrArt.pageItems[lyrArt.pageItems.length - 1] === gTail) ? gTail : gHead;
    }
    if (emb) {
        emb.left = tgtLeft;
        emb.top = tgtTop;
        emb.width = tgtW;
        emb.height = tgtH;
        // Restore painter Z-order front position matching shape insertion order
        try { emb.move(lyrArt, ElementPlacement.PLACEATBEGINNING); } catch (e) {}
    }
}

function _buildFromScene(scene, outPath) {
    var doc = null;
    try {
        var pages = scene.pages;
        if (!pages || pages.length === 0) return 'NO_PAGES';

        var preset = new DocumentPreset();
        preset.colorMode = DocumentColorSpace.RGB;
        preset.width = pages[0].w;
        preset.height = pages[0].h;
        preset.numArtboards = 1;
        doc = app.documents.addDocument(DocumentColorSpace.RGB, preset);
        _initRtlParagraphStyles(doc);

        // Adaptive centered 2D Artboard Grid fits 500+ A4 artboards inside Illustrator's [-8191, +8191] canvas
        var nPages = pages.length;
        var GAP = nPages > 160 ? 14 : (nPages > 40 ? 24 : 48);
        var avgW = 0, avgH = 0;
        for (var gi = 0; gi < nPages; gi++) {
            avgW += Math.max(10, pages[gi].w);
            avgH += Math.max(10, pages[gi].h);
        }
        avgW /= nPages;
        avgH /= nPages;
        var COLS = Math.max(1, Math.min(nPages, Math.ceil(Math.sqrt(nPages * (avgH / avgW)))));

        var rowHeights = [];
        var totalH = 0;
        var maxRowW = 0;
        for (var rStart = 0; rStart < nPages; rStart += COLS) {
            var rEnd = Math.min(nPages, rStart + COLS);
            var rw = 0, rh = 0;
            for (var j = rStart; j < rEnd; j++) {
                rw += pages[j].w + (j > rStart ? GAP : 0);
                if (pages[j].h > rh) rh = pages[j].h;
            }
            rowHeights.push(rh);
            if (rw > maxRowW) maxRowW = rw;
            totalH += rh + (rowHeights.length > 1 ? GAP : 0);
        }

        var startX = -maxRowW * 0.5;
        var curYTop = totalH * 0.5;
        var rowIdx = 0;
        for (var rStart2 = 0; rStart2 < nPages; rStart2 += COLS) {
            var rEnd2 = Math.min(nPages, rStart2 + COLS);
            var rowMaxH = rowHeights[rowIdx++];
            var curX = startX;
            for (var j2 = rStart2; j2 < rEnd2; j2++) {
                var pgAb = pages[j2];
                var abRect = [curX, curYTop, curX + pgAb.w, curYTop - pgAb.h];
                if (j2 < doc.artboards.length) {
                    doc.artboards[j2].artboardRect = abRect;
                } else {
                    doc.artboards.add(abRect);
                }
                curX += pgAb.w + GAP;
            }
            curYTop -= (rowMaxH + GAP);
        }

        var lyrArt = doc.layers[0];
        lyrArt.name = 'Artwork & Logos';
        var lyrTbl = doc.layers.add();
        lyrTbl.name = 'Editable Tables';
        var lyrTxt = doc.layers.add();
        lyrTxt.name = 'Editable Text';

        for (var pi = 0; pi < pages.length; pi++) {
            var pg = pages[pi];
            var ab = doc.artboards[pi].artboardRect;
            var ax = ab[0];
            var ay = ab[3];
            var pw = pg.w;
            var ph = pg.h;

            // 1. Interleave Vector Shapes & Raster Images in true painter Z-order via seqno
            var artQueue = [];
            var shapes = pg.shapes || [];
            for (var si = 0; si < shapes.length; si++) {
                var sh = shapes[si];
                artQueue.push({kind: 's', seq: (sh.seqno !== undefined ? sh.seqno : si), idx: si, data: sh});
            }
            var imgs = pg.images || [];
            for (var ii = 0; ii < imgs.length; ii++) {
                var im = imgs[ii];
                artQueue.push({kind: 'i', seq: (im.seqno !== undefined ? im.seqno : (100000 + ii)), idx: 100000 + ii, data: im});
            }
            artQueue.sort(function(a, b) {
                return (a.seq !== b.seq) ? (a.seq - b.seq) : (a.idx - b.idx);
            });
            for (var ai = 0; ai < artQueue.length; ai++) {
                var item = artQueue[ai];
                try {
                    if (item.kind === 's') _buildShapeOnLayer(lyrArt, ax, ay, ph, item.data);
                    else _placeImageOnLayer(doc, lyrArt, ax, ay, ph, item.data);
                } catch (e) {}
            }

            // 2. Editable Tables
            var tbls = pg.tables || [];
            for (var ti = 0; ti < tbls.length; ti++) {
                var grp = lyrTbl.groupItems.add();
                grp.name = 'Table_' + (pi + 1) + '_' + (ti + 1);
                var cells = tbls[ti].cells || [];
                for (var ci = 0; ci < cells.length; ci++) {
                    var c = cells[ci];
                    try {
                        var cr = grp.pathItems.rectangle(ay + (ph - c.y), ax + c.x, c.w, c.h);
                        _applyStyle(cr, c.fill, c.stroke, c.sw || 0.85, 1.0, 1.0, 0, 0, null);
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

            // 3. Native Editable TextBoxes (pointText for single-line headings/labels -> zero unintended wrap!)
            var txts = pg.texts || [];
            for (var xi = 0; xi < txts.length; xi++) {
                var t = txts[xi];
                try {
                    if (t.single) {
                        _addPointText(lyrTxt, ax, ay, pw, ph, t);
                    } else {
                        _addAreaText(
                            lyrTxt, ax, ay, pw, ph,
                            t.x, t.y, t.w, t.h,
                            t.text, t.sz, t.leading, t.bold, t.color, t.align, t.rtl, t.font_ps, t.font_family
                        );
                    }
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
        doc = null;
        return 'OK';
    } catch (e) {
        if (doc) {
            try { doc.close(SaveOptions.DONOTSAVECHANGES); } catch (ce) {}
        }
        return 'ERR:' + e.message;
    }
}
"""


_ILLUSTRATOR_OPEN_SAVE_JSX = r"""
#target illustrator
function _isFullPageRect(item, abRects) {
    try {
        var b = item.geometricBounds;
        var w = Math.abs(b[2] - b[0]);
        var h = Math.abs(b[1] - b[3]);
        for (var i = 0; i < abRects.length; i++) {
            var ab = abRects[i];
            var abW = Math.abs(ab[2] - ab[0]);
            var abH = Math.abs(ab[1] - ab[3]);
            if (w >= abW * 0.92 && h >= abH * 0.92) return true;
        }
    } catch (e) {}
    return false;
}
function _releaseOuterClipsIn(container, abRects, depth) {
    if (depth > 6) return;
    try {
        var grps = container.groupItems;
        for (var i = grps.length - 1; i >= 0; i--) {
            var g = grps[i];
            if (g.clipped) {
                var maskItem = null;
                try {
                    for (var j = 0; j < g.pageItems.length; j++) {
                        var pi = g.pageItems[j];
                        if (pi.clipping) { maskItem = pi; break; }
                        if (pi.typename === 'CompoundPathItem' && pi.pathItems.length > 0 && pi.pathItems[0].clipping) {
                            maskItem = pi; break;
                        }
                    }
                } catch (e) {}
                if (maskItem && _isFullPageRect(maskItem, abRects)) {
                    g.clipped = false;
                    try {
                        if (maskItem.typename === 'CompoundPathItem') {
                            for (var k = 0; k < maskItem.pathItems.length; k++) maskItem.pathItems[k].clipping = false;
                        } else {
                            maskItem.clipping = false;
                            if (!maskItem.filled && !maskItem.stroked) maskItem.remove();
                        }
                    } catch (e) {}
                }
            }
            _releaseOuterClipsIn(g, abRects, depth + 1);
        }
    } catch (e) {}
}
function _openAndSaveAsAi(srcPath, outPath, releaseOuterClips) {
    var doc = null;
    try {
        var srcFile = new File(srcPath);
        if (!srcFile.exists) return 'ERR:missing source';
        doc = app.open(srcFile);
        if (releaseOuterClips) {
            var abRects = [];
            for (var ai = 0; ai < doc.artboards.length; ai++) {
                abRects.push(doc.artboards[ai].artboardRect);
            }
            for (var li = 0; li < doc.layers.length; li++) {
                _releaseOuterClipsIn(doc.layers[li], abRects, 0);
            }
        }
        var saveFile = new File(outPath);
        var opts = new IllustratorSaveOptions();
        opts.pdfCompatible = true;
        opts.compressed = true;
        opts.embedICCProfile = true;
        doc.saveAs(saveFile, opts);
        doc.close(SaveOptions.DONOTSAVECHANGES);
        doc = null;
        return 'OK';
    } catch (e) {
        if (doc) {
            try { doc.close(SaveOptions.DONOTSAVECHANGES); } catch (ce) {}
        }
        return 'ERR:' + e.message;
    }
}
"""


def _execute_illustrator_jsx_file(
    runner_jsx: str,
    out_ai: str,
    stage_dir: str,
    timeout_s: float,
    allow_launch: bool = False,
) -> bool:
    """Drive Adobe Illustrator via COM inside a bounded thread and clean stage_dir safely."""
    try:
        import threading
        import pythoncom
        import win32com.client
    except Exception:
        shutil.rmtree(stage_dir, ignore_errors=True)
        return False

    ok_box = [False]

    def _worker() -> None:
        pythoncom.CoInitialize()
        ai = None
        prev_uil = None
        try:
            launched = False
            try:
                ai = win32com.client.GetActiveObject("Illustrator.Application")
            except Exception:
                if not allow_launch:
                    ok_box[0] = False
                    return
                ai = win32com.client.Dispatch("Illustrator.Application")
                launched = True
            try:
                prev_uil = ai.UserInteractionLevel
                ai.UserInteractionLevel = -1
            except Exception:
                prev_uil = None
            os.makedirs(os.path.dirname(os.path.abspath(out_ai)), exist_ok=True)
            if os.path.isfile(out_ai):
                try:
                    os.remove(out_ai)
                except OSError:
                    pass
            res = None
            attempts = 4 if launched else 1
            for attempt in range(attempts):
                try:
                    res = ai.DoJavaScriptFile(os.path.abspath(runner_jsx))
                    break
                except Exception:
                    if attempt + 1 >= attempts:
                        raise
                    import time as _t
                    _t.sleep(2.0)
            ok_box[0] = str(res).strip() == "OK" and os.path.isfile(out_ai) and os.path.getsize(out_ai) > 500
        except Exception:
            ok_box[0] = False
        finally:
            if ai is not None and prev_uil is not None:
                try:
                    ai.UserInteractionLevel = prev_uil
                except Exception:
                    pass
            pythoncom.CoUninitialize()
            shutil.rmtree(stage_dir, ignore_errors=True)

    t = threading.Thread(target=_worker, daemon=True, name="CipherDropAiJsx")
    t.start()
    t.join(timeout=timeout_s)
    return ok_box[0]


def _stage_scene_for_jsx(scene: dict[str, Any], stage_dir: str) -> dict[str, Any]:
    """Copy referenced temp images into stage_dir so a JSX timeout never races with caller temp cleanup."""
    copied: dict[str, str] = {}
    pages_copy: list[dict[str, Any]] = []
    for pg in scene.get("pages") or []:
        imgs_copy: list[dict[str, Any]] = []
        for idx, im in enumerate(pg.get("images") or []):
            src_p = str(im.get("path") or "")
            dst_p = src_p
            if src_p and os.path.isfile(src_p):
                if src_p not in copied:
                    ext = os.path.splitext(src_p)[1] or ".png"
                    local_dst = os.path.join(stage_dir, f"st_img_{len(copied) + 1}{ext}")
                    shutil.copy2(src_p, local_dst)
                    copied[src_p] = local_dst.replace("\\", "/")
                dst_p = copied[src_p]
            im_c = dict(im)
            im_c["path"] = dst_p
            imgs_copy.append(im_c)
        pg_c = dict(pg)
        pg_c["images"] = imgs_copy
        pages_copy.append(pg_c)
    return {"pages": pages_copy}


def _build_native_ai_via_illustrator_jsx(
    scene: dict[str, Any],
    out_ai: str,
    tmp_dir: str,
    timeout_s: float | None = None,
    allow_launch: bool = True,
) -> bool:
    """Drive Adobe Illustrator via COM + ExtendScript JSX to create a 100% NATIVE editable .ai file."""
    n_pages = len(scene.get("pages") or [])
    eff_timeout = float(timeout_s) if timeout_s is not None else max(45.0, min(600.0, 25.0 + n_pages * 2.5))
    stage_dir = tempfile.mkdtemp(prefix="cdrop_jsx_")
    data_js = os.path.join(stage_dir, "scene_data.js")
    runner_jsx = os.path.join(stage_dir, "build_ai.jsx")
    data_js_posix = os.path.abspath(data_js).replace("\\", "/")
    out_posix = os.path.abspath(out_ai).replace("\\", "/")

    try:
        jsx_scene = _stage_scene_for_jsx(scene, stage_dir)
        scene_json = json.dumps(jsx_scene, ensure_ascii=True)
        with open(data_js, "w", encoding="ascii") as fh:
            fh.write("var __SCENE__ = ")
            fh.write(scene_json)
            fh.write(";\n")
        with open(runner_jsx, "w", encoding="ascii") as fh:
            fh.write(_ILLUSTRATOR_JSX_BUILDER)
            fh.write(f"\n$.evalFile({json.dumps(data_js_posix, ensure_ascii=True)});\n")
            fh.write(f"_buildFromScene(__SCENE__, {json.dumps(out_posix, ensure_ascii=True)});\n")
    except Exception:
        shutil.rmtree(stage_dir, ignore_errors=True)
        return False

    return _execute_illustrator_jsx_file(runner_jsx, out_ai, stage_dir, timeout_s=eff_timeout, allow_launch=allow_launch)


def _open_and_save_ai_via_illustrator_jsx(
    src_path: str,
    out_ai: str,
    release_outer_clips: bool = False,
    timeout_s: float = 18.0,
) -> bool:
    """Open a clean vector SVG/PDF natively in a running Illustrator session and save as native .ai."""
    stage_dir = tempfile.mkdtemp(prefix="cdrop_aiopen_")
    runner_jsx = os.path.join(stage_dir, "open_save_ai.jsx")
    src_posix = os.path.abspath(src_path).replace("\\", "/")
    out_posix = os.path.abspath(out_ai).replace("\\", "/")

    try:
        with open(runner_jsx, "w", encoding="ascii") as fh:
            fh.write(_ILLUSTRATOR_OPEN_SAVE_JSX)
            rel_flag = "true" if release_outer_clips else "false"
            fh.write(
                f"\n_openAndSaveAsAi({json.dumps(src_posix, ensure_ascii=True)}, "
                f"{json.dumps(out_posix, ensure_ascii=True)}, {rel_flag});\n"
            )
    except Exception:
        shutil.rmtree(stage_dir, ignore_errors=True)
        return False

    return _execute_illustrator_jsx_file(runner_jsx, out_ai, stage_dir, timeout_s=timeout_s)


def _build_clean_unclipped_vector_pdf_from_scene(scene: dict[str, Any], out_pdf: str) -> bool:
    """Pure-Python fallback (when Illustrator is not running): builds a clean zero-clip-mask vector PDF-compatible .ai."""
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

            # 1. Interleave Vector Shapes & Images in true painter Z-order via seqno
            art_items: list[tuple[int, int, str, dict[str, Any]]] = []
            for idx_s, s in enumerate(pg.get("shapes") or []):
                art_items.append((int(s.get("seqno") if s.get("seqno") is not None else idx_s), idx_s, "shape", s))
            for idx_i, im in enumerate(pg.get("images") or []):
                art_items.append((int(im.get("seqno") if im.get("seqno") is not None else (100000 + idx_i)), 100000 + idx_i, "image", im))
            art_items.sort(key=lambda it: (it[0], it[1]))

            for _, _, kind, obj in art_items:
                if kind == "image":
                    if os.path.isfile(obj["path"]):
                        page.insert_image(
                            pymupdf.Rect(obj["x"], obj["y"], obj["x"] + obj["w"], obj["y"] + obj["h"]),
                            filename=obj["path"],
                        )
                    continue

                shp = page.new_shape()
                f01 = _rgb01(obj.get("fill"))
                s01 = _rgb01(obj.get("stroke"))
                sw = float(obj.get("sw") or 0.75)
                op_fallback = float(obj.get("op") or 100.0) / 100.0
                f_op = float(obj.get("fill_op") if obj.get("fill_op") is not None else op_fallback)
                s_op = float(obj.get("stroke_op") if obj.get("stroke_op") is not None else op_fallback)
                if obj["kind"] == "rect":
                    shp.draw_rect(pymupdf.Rect(obj["x"], obj["y"], obj["x"] + obj["w"], obj["y"] + obj["h"]))
                else:
                    for cmd in obj.get("cmds") or []:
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
                    fill_opacity=f_op if f01 else 1.0,
                    stroke_opacity=s_op if s01 else 1.0,
                    lineCap=int(obj.get("cap") or 0),
                    lineJoin=int(obj.get("join") or 0),
                    dashes=obj.get("dashes_str") or None,
                    even_odd=bool(obj.get("even_odd")),
                    closePath=bool(obj.get("closed")),
                )
                shp.commit()

            # 2. Editable Vector Table Grids + Cell Text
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
                        css = (
                            f"{font_face_css}* {{ font-family: {c_fam}; direction: {dir_a}; text-align: {c['align']}; "
                            f"margin: 0; padding: 0; color: {_hex_rgb(c.get('color'))}; font-size: {c['sz']}pt; "
                            f"font-weight: {wt}; line-height: 1.15; }}"
                        )
                        lines_h = "".join(f"<div>{html_mod.escape(ln)}</div>" for ln in str(c["text"]).splitlines())
                        box = pymupdf.Rect(c["x"] + 2.0, c["y"] + 1.5, c["x"] + c["w"] - 2.0, c["y"] + c["h"] - 1.5)
                        if box.width > 4 and box.height > 4:
                            try:
                                page.insert_htmlbox(box, f'<div dir="{dir_a}">{lines_h}</div>', css=css, archive=archive, scale_low=0.65)
                            except Exception:
                                pass

            # 3. Live Editable TextBoxes
            for t in pg.get("texts") or []:
                dir_a = "rtl" if t.get("rtl") else "ltr"
                wt = "700" if t.get("bold") else "400"
                t_fam = t.get("_css_fam") or base_fam
                css = (
                    f"{font_face_css}* {{ font-family: {t_fam}; direction: {dir_a}; text-align: {t['align']}; "
                    f"margin: 0; padding: 0; color: {_hex_rgb(t.get('color'))}; font-size: {t['sz']}pt; "
                    f"font-weight: {wt}; line-height: {t['leading']}pt; }}"
                )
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


def is_clean_vector_pdf(pdf_path: str) -> bool:
    """Return True ONLY for single-page non-Office, non-Arabic vector artwork safe for direct Illustrator open.

    Multi-page PDFs, Microsoft Office PDFs (subsetted Arabic CID fonts), and Arabic PDFs MUST go through
    Path B so Illustrator builds real native multi-artboard documents with live editable Arabic TextFrames
    (avoiding Illustrator's 'Import PDF pages as links' uneditable-image trap and CID font outlining).
    """
    doc = pymupdf.open(pdf_path)
    try:
        if doc.is_encrypted:
            try:
                doc.authenticate("")
            except Exception:
                pass
        if doc.page_count <= 0:
            return False

        # Multi-page PDFs without native Illustrator data trigger 'Import as links' (uneditable images!) in Illustrator
        if doc.page_count > 1:
            return False

        meta = doc.metadata or {}
        creator_prod = f"{meta.get('creator') or ''} {meta.get('producer') or ''}".lower()
        if any(tok in creator_prod for tok in ("word", "powerpoint", "excel", "office", "writer", "impress", "wps")):
            return False

        page = doc[0]
        pr = page.rect
        txt = page.get_text("text") or ""
        if is_garbled_text(txt) or has_arabic(txt):
            return False

        img_infos = page.get_image_info(xrefs=False) or []
        if not txt.strip():
            has_fullpage_img = any(
                (pymupdf.Rect(inf["bbox"]) & pr).width >= pr.width * 0.70
                and (pymupdf.Rect(inf["bbox"]) & pr).height >= pr.height * 0.70
                for inf in img_infos
                if inf.get("bbox")
            )
            if has_fullpage_img and len(page.get_drawings()) <= 4:
                return False

        for inf in img_infos:
            bbox = inf.get("bbox")
            if not bbox:
                continue
            ir = pymupdf.Rect(bbox) & pr
            if ir.width >= 110.0 and ir.height >= 60.0:
                with tempfile.TemporaryDirectory(prefix="cdrop_chk_") as tmp:
                    rtables, _ = detect_raster_tables_on_page(page, doc, tmp, existing_tables=None)
                    if rtables:
                        return False
                break

        return True
    finally:
        doc.close()


def repair_pdf_for_vector_edit(pdf_path: str, out_pdf: str) -> tuple[str, str]:
    """Produce a clean, unclipped, 100% live-editable vector PDF (used for .svg & fallback .ai exports)."""
    with tempfile.TemporaryDirectory(prefix="cdrop_vec_rep_") as tmp:
        scene = _extract_structured_scene(pdf_path, tmp)
        if _build_clean_unclipped_vector_pdf_from_scene(scene, out_pdf):
            return out_pdf, "clean_unclipped_vector"
        shutil.copy2(pdf_path, out_pdf)
        return out_pdf, "direct_copy"


def convert_pdf_to_ai(
    pdf_path: str,
    out_ai: str,
    docx_fix_map: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Convert ANY PDF into a 100% Human-Editable .ai via two-path smart routing:
    - Path A (Single-page clean Latin/graphic Vector PDF): preserves native gradients, shading & compound paths
    - Path B (Multi-page / Office / Arabic / Broken-CMap / Raster-Table / Scanned PDF): builds a TRUE NATIVE
      multi-artboard Illustrator .ai with real layers, live editable Arabic/English areaText, and vector tables!
    """
    os.makedirs(os.path.dirname(os.path.abspath(out_ai)), exist_ok=True)

    # Path A: Single-page clean vector artwork
    if not docx_fix_map and is_clean_vector_pdf(pdf_path):
        doc_probe = pymupdf.open(pdf_path)
        page_count = doc_probe.page_count
        doc_probe.close()

        if _open_and_save_ai_via_illustrator_jsx(pdf_path, out_ai, release_outer_clips=True):
            return {
                "ok": True,
                "output_path": out_ai,
                "engine": "illustrator_native_open_ai",
                "mode": "native_illustrator_open",
                "pages": page_count,
                "tables": 0,
            }

        doc = pymupdf.open(pdf_path)
        try:
            if doc.is_encrypted:
                try:
                    doc.authenticate("")
                except Exception:
                    pass
            doc.save(out_ai, garbage=3, deflate=True, clean=True)
            return {
                "ok": True,
                "output_path": out_ai,
                "engine": "clean_vector_pdf_ai",
                "mode": "clean_vector_pdf",
                "pages": page_count,
                "tables": 0,
            }
        finally:
            doc.close()

    # Path B: Multi-page / Office / Arabic / Broken-CMap / Raster-Table / Scanned PDF -> TRUE NATIVE .ai!
    with tempfile.TemporaryDirectory(prefix="cdrop_pdf2ai_") as tmp:
        scene = _extract_structured_scene(pdf_path, tmp, docx_fix_map=docx_fix_map)
        n_pages = len(scene["pages"])
        n_tables = sum(len(p["tables"]) for p in scene["pages"])

        if _build_native_ai_via_illustrator_jsx(scene, out_ai, tmp):
            return {
                "ok": True,
                "output_path": out_ai,
                "engine": "illustrator_native_jsx_editable",
                "mode": "native_illustrator_jsx",
                "pages": n_pages,
                "tables": n_tables,
            }

        if _build_clean_unclipped_vector_pdf_from_scene(scene, out_ai):
            return {
                "ok": True,
                "output_path": out_ai,
                "engine": "clean_unclipped_vector_ai",
                "mode": "clean_unclipped_vector",
                "pages": n_pages,
                "tables": n_tables,
            }

        shutil.copy2(pdf_path, out_ai)
        return {"ok": True, "output_path": out_ai, "engine": "pdf_compatible_ai", "mode": "direct_copy", "pages": n_pages, "tables": n_tables}


def convert_svg_to_ai(svg_path: str, out_ai: str) -> dict[str, Any]:
    """Convert SVG directly into 100% lossless native vector .ai (preserving gradients, clipPaths & evenodd)."""
    os.makedirs(os.path.dirname(os.path.abspath(out_ai)), exist_ok=True)

    # Step 1: Running Adobe Illustrator native open -> saveAs .ai
    if _open_and_save_ai_via_illustrator_jsx(svg_path, out_ai, release_outer_clips=False):
        return {
            "ok": True,
            "output_path": out_ai,
            "engine": "illustrator_native_svg_ai",
            "mode": "native_illustrator_svg",
            "pages": 1,
            "tables": 0,
        }

    # Step 2: Lossless pure-vector SVG -> PDF-compatible .ai (preserves gradients, clipPaths & evenodd!)
    try:
        res = svg_to_vector_pdf(svg_path, out_ai)
        return {
            "ok": True,
            "output_path": out_ai,
            "engine": "clean_vector_svg_ai",
            "mode": "clean_vector_svg",
            "vector_shapes": int(res.get("vector_shapes") or 0),
            "pages": 1,
            "tables": 0,
        }
    except Exception:
        with tempfile.TemporaryDirectory(prefix="cdrop_svg2ai_") as tmp:
            svg_doc = pymupdf.open(svg_path)
            pdf_bytes = svg_doc.convert_to_pdf()
            svg_doc.close()
            tmp_pdf = os.path.join(tmp, "from_svg.pdf")
            with open(tmp_pdf, "wb") as f:
                f.write(pdf_bytes)
            return convert_pdf_to_ai(tmp_pdf, out_ai)


def _ocr_lines_to_page_lines(
    ocr_lines: list[dict[str, Any]],
    im_rgb: Image.Image,
    px_to_pt_x: float,
    px_to_pt_y: float,
) -> list[dict[str, Any]]:
    """Convert WinRT OCR image lines into page-space line dicts compatible with _build_textbox_specs."""
    from .arabic_ocr import sample_text_color_from_image
    from .font_registry import pick_best_fallback_font

    ar_fb = pick_best_fallback_font(is_arabic=True)
    en_fb = pick_best_fallback_font(is_arabic=False)
    out: list[dict[str, Any]] = []
    for ln in ocr_lines:
        x0, y0, x1, y1 = ln["bbox_px"]
        h_pt = max(6.0, (y1 - y0) * px_to_pt_y)
        est_sz = max(7.0, min(72.0, h_pt * 0.92))
        col_int = sample_text_color_from_image(im_rgb, (int(x0), int(y0), int(x1), int(y1)))
        is_rtl = bool(ln.get("is_rtl"))
        fn = ar_fb if is_rtl else en_fb
        txt = sanitize_xml_text(str(ln.get("text") or "")).strip()
        if not txt:
            continue
        out.append(
            {
                "bbox": [x0 * px_to_pt_x, y0 * px_to_pt_y, x1 * px_to_pt_x, y1 * px_to_pt_y],
                "spans": [
                    {
                        "text": txt,
                        "size": est_sz,
                        "color": col_int,
                        "font": fn,
                        "flags": 16 if est_sz >= 15.0 else 0,
                        "_rescued": True,
                    }
                ],
                "size": est_sz,
                "color": col_int,
                "font": fn,
                "flags": 16 if est_sz >= 15.0 else 0,
            }
        )
    return out


def convert_image_to_ai(img_path: str, out_ai: str) -> dict[str, Any]:
    """Convert ANY raster image into 100% open-source editable vector .ai (NEVER wraps a flat bitmap!)."""
    os.makedirs(os.path.dirname(os.path.abspath(out_ai)), exist_ok=True)
    im_norm, meta = load_normalized_image(img_path)
    if im_norm.mode == "RGBA":
        im_rgb = Image.new("RGB", im_norm.size, (255, 255, 255))
        im_rgb.paste(im_norm, mask=im_norm.split()[3])
    else:
        im_rgb = im_norm.convert("RGB")

    dpi = meta.get("dpi")
    eff_dpi = float(dpi[0]) if isinstance(dpi, (tuple, list)) and len(dpi) >= 2 and 50.0 <= float(dpi[0]) <= 600.0 else 150.0
    w_pt = max(1.0, im_norm.width * 72.0 / eff_dpi)
    h_pt = max(1.0, im_norm.height * 72.0 / eff_dpi)
    page_bbox = pymupdf.Rect(0.0, 0.0, w_pt, h_pt)

    with tempfile.TemporaryDirectory(prefix="cdrop_img2ai_") as tmp:
        tables = detect_raster_tables_in_image(im_rgb, page_bbox, tmp, tag="imgtbl", allow_partial_page=True)
        if tables:
            px_to_pt_x = w_pt / float(im_rgb.width)
            px_to_pt_y = h_pt / float(im_rgb.height)
            tbl_boxes_px = [
                (
                    int(round(t["bbox"].x0 / px_to_pt_x)),
                    int(round(t["bbox"].y0 / px_to_pt_y)),
                    int(round(t["bbox"].x1 / px_to_pt_x)),
                    int(round(t["bbox"].y1 / px_to_pt_y)),
                )
                for t in tables
            ]
            all_ocr = ocr_image_bilingual_lines(im_rgb)
            non_tbl_ocr = []
            for ln in all_ocr:
                bx0, by0, bx1, by1 = ln["bbox_px"]
                cx, cy = (bx0 + bx1) * 0.5, (by0 + by1) * 0.5
                if not any(tx0 - 4 <= cx <= tx1 + 4 and ty0 - 4 <= cy <= ty1 + 4 for tx0, ty0, tx1, ty1 in tbl_boxes_px):
                    non_tbl_ocr.append(ln)

            # Vectorize any non-table artwork after erasing text & table pixels
            nontbl_shapes: list[dict[str, Any]] = []
            erase_mask = build_tight_text_erase_mask(im_rgb, non_tbl_ocr, tbl_boxes_px)
            clean_bg = inpaint_text_regions(im_rgb, erase_mask)
            bg_arr = np.array(clean_bg, dtype=np.uint8)
            border_px = np.concatenate([bg_arr[0, :], bg_arr[-1, :], bg_arr[:, 0], bg_arr[:, -1]], axis=0)
            bg_med = np.median(border_px, axis=0)
            for tx0, ty0, tx1, ty1 in tbl_boxes_px:
                bg_arr[max(0, ty0) : min(bg_arr.shape[0], ty1), max(0, tx0) : min(bg_arr.shape[1], tx1)] = bg_med.astype(np.uint8)
            fg_dist = np.sqrt(np.sum((bg_arr.astype(np.float32) - bg_med[None, None, :]) ** 2, axis=2))
            if float(np.mean(fg_dist >= 24.0)) >= 0.003:
                nontbl_png = os.path.join(tmp, "nontbl.png")
                nontbl_svg = os.path.join(tmp, "nontbl.svg")
                nontbl_pdf = os.path.join(tmp, "nontbl.pdf")
                Image.fromarray(bg_arr, mode="RGB").save(nontbl_png, format="PNG")
                vectorize_image_to_svg(nontbl_png, nontbl_svg, mode="logo_flat")
                svg_to_vector_pdf(nontbl_svg, nontbl_pdf)
                nt_scene = _extract_structured_scene(nontbl_pdf, tmp)
                if nt_scene["pages"]:
                    sx_p = w_pt / max(1.0, float(nt_scene["pages"][0]["w"]))
                    sy_p = h_pt / max(1.0, float(nt_scene["pages"][0]["h"]))
                    for sh in nt_scene["pages"][0]["shapes"]:
                        if sh["kind"] == "rect" and sh["w"] >= nt_scene["pages"][0]["w"] * 0.92 and sh["h"] >= nt_scene["pages"][0]["h"] * 0.92:
                            continue
                        if sh["kind"] == "rect":
                            sh["x"] = round(sh["x"] * sx_p, 2)
                            sh["y"] = round(sh["y"] * sy_p, 2)
                            sh["w"] = round(sh["w"] * sx_p, 2)
                            sh["h"] = round(sh["h"] * sy_p, 2)
                        elif sh["kind"] == "path":
                            for cmd in sh["cmds"]:
                                if cmd[0] == "re":
                                    cmd[1] = round(cmd[1] * sx_p, 2)
                                    cmd[2] = round(cmd[2] * sy_p, 2)
                                    cmd[3] = round(cmd[3] * sx_p, 2)
                                    cmd[4] = round(cmd[4] * sy_p, 2)
                                else:
                                    for ci in range(1, len(cmd), 2):
                                        cmd[ci] = round(cmd[ci] * sx_p, 2)
                                        cmd[ci + 1] = round(cmd[ci + 1] * sy_p, 2)
                        nontbl_shapes.append(sh)

            consumed: set[int] = set()
            tables_out = [
                ts for tinfo in tables
                if (ts := _build_table_spec(tinfo, [], consumed, 0.0, 0.0)) is not None
            ]
            page_lines = _ocr_lines_to_page_lines(non_tbl_ocr, im_rgb, px_to_pt_x, px_to_pt_y)
            texts_out = _build_textbox_specs(page_lines, page_bbox)
            scene = {
                "pages": [
                    {
                        "w": round(w_pt, 2),
                        "h": round(h_pt, 2),
                        "shapes": nontbl_shapes,
                        "images": [],
                        "tables": tables_out,
                        "texts": texts_out,
                        "has_raster_tables": True,
                        "is_scanned": False,
                    }
                ]
            }

            if _build_native_ai_via_illustrator_jsx(scene, out_ai, tmp):
                engine = "illustrator_native_table_vector_ai"
                mode = "native_illustrator_jsx"
            elif _build_clean_unclipped_vector_pdf_from_scene(scene, out_ai):
                engine = "clean_vector_table_ai"
                mode = "clean_unclipped_vector"
            else:
                raise RuntimeError("Failed to build editable table .ai document")

            n_shapes = len(nontbl_shapes) + sum(len(t["cells"]) for t in tables_out)
            return {
                "ok": True,
                "output_path": out_ai,
                "vectorized": True,
                "vector_shapes": n_shapes,
                "tables": len(tables_out),
                "pages": 1,
                "engine": engine,
                "mode": mode,
            }

        # Non-table image: trace via VTracer into true cubic-Bezier SVG, then convert directly to lossless vector .ai
        tmp_svg = os.path.join(tmp, "traced.svg")
        vec_res = vectorize_image_to_svg(img_path, tmp_svg)
        svg_res = convert_svg_to_ai(tmp_svg, out_ai)

        n_vec_shapes = int(svg_res.get("vector_shapes") or vec_res.get("vector_shapes") or 0)
        try:
            probe = pymupdf.open(out_ai)
            if probe.page_count > 0:
                n_vec_shapes = max(n_vec_shapes, len(probe[0].get_drawings()))
            probe.close()
        except Exception:
            pass

        return {
            "ok": True,
            "output_path": out_ai,
            "vectorized": True,
            "vector_shapes": n_vec_shapes,
            "engine": svg_res.get("engine") or "clean_vector_svg_ai",
            "mode": svg_res.get("mode") or "vtracer_vector_ai",
            "image_class": vec_res.get("image_class"),
            "pages": int(svg_res.get("pages") or 1),
            "tables": 0,
        }
