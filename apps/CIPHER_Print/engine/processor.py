"""Page transformation pipeline: page ranges, N-up imposition, scaling, watermarks, headers/footers,
duplex front-side padding, separator sheets, test pages, and batch summary report PDFs."""

from __future__ import annotations

import datetime as dt
import math
import os
from typing import Any

import fitz  # PyMuPDF


PT_PER_CM = 72.0 / 2.54  # Exact PostScript points per centimeter (28.3464567)

PAPER_SIZES_PT: dict[str, tuple[float, float]] = {
    "auto": (595.28, 841.89),   # Fallback A4
    "a4": (595.28, 841.89),
    "letter": (612.0, 792.0),
    "legal": (612.0, 1008.0),
    "a3": (841.89, 1190.55),
    "a5": (419.53, 595.28),
    "b5": (498.90, 708.66),
    "executive": (521.86, 756.0),
}

NUP_GRIDS: dict[int, tuple[int, int]] = {
    1: (1, 1),
    2: (2, 1),
    4: (2, 2),
    6: (3, 2),
    9: (3, 3),
    16: (4, 4),
}


def parse_page_range(range_str: str, total_pages: int) -> list[int]:
    """Parse range expressions like '1-5, 8, 11-13, 15-' into 0-based page indices."""
    if total_pages <= 0:
        return []
    text = (range_str or "").strip()
    if not text:
        return list(range(total_pages))

    indices: list[int] = []
    seen: set[int] = set()
    for part in text.replace(";", ",").split(","):
        token = part.strip()
        if not token:
            continue
        if "-" in token:
            pieces = token.split("-", 1)
            left = pieces[0].strip()
            right = pieces[1].strip()
            try:
                start = int(left) if left else 1
                end = int(right) if right else total_pages
            except ValueError:
                continue
            step = 1 if start <= end else -1
            for p in range(start, end + step, step):
                if 1 <= p <= total_pages and (p - 1) not in seen:
                    seen.add(p - 1)
                    indices.append(p - 1)
        else:
            try:
                p = int(token)
                if 1 <= p <= total_pages and (p - 1) not in seen:
                    seen.add(p - 1)
                    indices.append(p - 1)
            except ValueError:
                continue
    return indices if indices else list(range(total_pages))


def resolve_effective_settings(global_settings: dict[str, Any], overrides: dict[str, Any] | None) -> dict[str, Any]:
    """Merge per-file overrides on top of global batch settings (empty/None inherits global)."""
    eff = dict(global_settings)
    if not overrides:
        return eff
    for k, v in overrides.items():
        if v is None:
            continue
        if isinstance(v, str) and v.strip() == "":
            continue
        eff[k] = v
    return eff


def estimate_item_sheets(item: dict[str, Any], global_settings: dict[str, Any]) -> dict[str, Any]:
    """Compute exact (or estimated) pages and physical sheets for one queued document."""
    pages = item.get("pages")
    if not pages or pages <= 0 or item.get("error"):
        return {"pages": 0, "sheets": 0, "color": 0, "bw": 0, "estimated": bool(item.get("estimated"))}

    eff = resolve_effective_settings(global_settings, item.get("overrides"))
    selected = parse_page_range(str(eff.get("page_range", "")), int(pages))

    subset = eff.get("page_subset", "all")
    if subset == "odd":
        selected = [p for i, p in enumerate(selected) if (i + 1) % 2 == 1]
    elif subset == "even":
        selected = [p for i, p in enumerate(selected) if (i + 1) % 2 == 0]

    sel_count = len(selected)
    if sel_count == 0:
        return {"pages": 0, "sheets": 0, "color": 0, "bw": 0, "estimated": bool(item.get("estimated"))}

    try:
        copies = max(1, int(eff.get("copies", 1)))
    except Exception:
        copies = 1
    try:
        nup = max(1, int(eff.get("pages_per_sheet", 1)))
    except Exception:
        nup = 1
    if nup not in NUP_GRIDS:
        nup = 1

    sides = math.ceil(sel_count / nup)
    two_sided = eff.get("two_sided", "one_sided")
    is_duplex = two_sided in ("long_edge", "short_edge", "manual")
    sheets_per_copy = math.ceil(sides / 2.0) if is_duplex else sides

    if eff.get("separator_sheet", False):
        sheets_per_copy += 1

    total_pages = sel_count * copies
    total_sheets = sheets_per_copy * copies

    # Scale color / b&w counts proportionally if page range reduced count
    orig_color = item.get("color_pages") or 0
    orig_bw = item.get("bw_pages") or 0
    if eff.get("color_mode", "auto") == "bw":
        color_out = 0
        bw_out = total_pages
    elif sel_count == pages:
        color_out = orig_color * copies
        bw_out = orig_bw * copies
    else:
        ratio = sel_count / float(pages)
        color_out = round(orig_color * ratio) * copies
        bw_out = max(0, total_pages - color_out)

    return {
        "pages": total_pages,
        "sheets": total_sheets,
        "color": color_out,
        "bw": bw_out,
        "estimated": bool(item.get("estimated")),
    }


def _hex_to_rgb01(hex_color: str) -> tuple[float, float, float]:
    h = (hex_color or "#888888").lstrip("#")
    if len(h) != 6:
        return (0.5, 0.5, 0.5)
    try:
        return (int(h[0:2], 16) / 255.0, int(h[2:4], 16) / 255.0, int(h[4:6], 16) / 255.0)
    except ValueError:
        return (0.5, 0.5, 0.5)


def _apply_watermark_and_hf(
    page: fitz.Page,
    eff: dict[str, Any],
    filename: str,
    page_num: int,
    total_pages: int,
) -> None:
    rect = page.rect
    now_str = dt.datetime.now().strftime("%Y-%m-%d %H:%M")

    if eff.get("watermark_enabled", False):
        raw_text = str(eff.get("watermark_text", "CONFIDENTIAL") or "").strip()
        if raw_text:
            text = (
                raw_text.replace("{filename}", filename)
                .replace("{date}", now_str)
                .replace("{page}", str(page_num))
                .replace("{pages}", str(total_pages))
            )
            fontsize = max(8, min(144, int(eff.get("watermark_size", 42) or 42)))
            opacity = max(0.05, min(1.0, float(eff.get("watermark_opacity", 25) or 25) / 100.0))
            color = _hex_to_rgb01(str(eff.get("watermark_color", "#64748b")))
            pos = str(eff.get("watermark_position", "diagonal"))

            # Approximate text width for placement
            tw = fitz.get_text_length(text, fontname="helv", fontsize=fontsize)
            if pos == "diagonal":
                cx, cy = rect.width / 2.0, rect.height / 2.0
                # Insert rotated text around page center using morph
                pivot = fitz.Point(cx, cy)
                start = fitz.Point(cx - tw / 2.0, cy + fontsize * 0.35)
                page.insert_text(
                    start,
                    text,
                    fontsize=fontsize,
                    fontname="helv",
                    color=color,
                    fill_opacity=opacity,
                    morph=(pivot, fitz.Matrix(45)),
                )
            elif pos == "center":
                start = fitz.Point((rect.width - tw) / 2.0, (rect.height + fontsize * 0.35) / 2.0)
                page.insert_text(start, text, fontsize=fontsize, fontname="helv", color=color, fill_opacity=opacity)
            elif pos == "top_left":
                page.insert_text(fitz.Point(24, 24 + fontsize), text, fontsize=fontsize, fontname="helv", color=color, fill_opacity=opacity)
            elif pos == "top_right":
                page.insert_text(fitz.Point(max(24, rect.width - tw - 24), 24 + fontsize), text, fontsize=fontsize, fontname="helv", color=color, fill_opacity=opacity)
            elif pos == "bottom_left":
                page.insert_text(fitz.Point(24, rect.height - 24), text, fontsize=fontsize, fontname="helv", color=color, fill_opacity=opacity)
            elif pos == "bottom_right":
                page.insert_text(fitz.Point(max(24, rect.width - tw - 24), rect.height - 24), text, fontsize=fontsize, fontname="helv", color=color, fill_opacity=opacity)

    if eff.get("header_footer_enabled", False):
        hf_color = (0.32, 0.36, 0.42)
        hf_size = 8.5
        # Header: filename (left) + date (right)
        page.insert_text(fitz.Point(24, 18), filename[:80], fontsize=hf_size, fontname="helv", color=hf_color)
        dt_w = fitz.get_text_length(now_str, fontname="helv", fontsize=hf_size)
        page.insert_text(fitz.Point(rect.width - dt_w - 24, 18), now_str, fontsize=hf_size, fontname="helv", color=hf_color)
        # Footer: Page X of Y centered
        pg_lbl = f"Page {page_num} of {total_pages}"
        pg_w = fitz.get_text_length(pg_lbl, fontname="helv", fontsize=hf_size)
        page.insert_text(fitz.Point((rect.width - pg_w) / 2.0, rect.height - 12), pg_lbl, fontsize=hf_size, fontname="helv", color=hf_color)


def _compute_usable_rect(
    sw: float,
    sh: float,
    margin_pt: float,
    gutter_pt: float,
    binding_edge: str,
    sheet_side_index: int,
    is_duplex: bool,
) -> tuple[fitz.Rect, str]:
    """Compute usable printable rect applying uniform margins + book binding gutter.

    In duplex book printing, mirrors Left <-> Right gutter automatically on back pages
    (odd side index: 1, 3, 5...) so front and back spines align physically!
    Returns (usable_rect, effective_gutter_side).
    """
    left = margin_pt
    right = margin_pt
    top = margin_pt
    bottom = margin_pt
    eff_side = "none"

    if gutter_pt > 0 and binding_edge in ("left", "right", "top"):
        eff_side = binding_edge
        is_back_side = is_duplex and (sheet_side_index % 2 == 1)
        if is_back_side:
            if binding_edge == "right":
                eff_side = "left"
            elif binding_edge == "left":
                eff_side = "right"
        if eff_side == "left":
            left += gutter_pt
        elif eff_side == "right":
            right += gutter_pt
        elif eff_side == "top":
            top += gutter_pt

    usable = fitz.Rect(left, top, sw - right, sh - bottom)
    if usable.width < 36 or usable.height < 36:
        usable = fitz.Rect(0, 0, sw, sh)
    return usable, eff_side


def _normalize_rotation(rot: Any) -> int:
    """Normalize clockwise user rotation degrees to one of {0, 90, 180, 270}."""
    try:
        r = int(round(float(rot or 0))) % 360
    except Exception:
        return 0
    return ((r + 45) // 90 * 90) % 360


def _get_rotated_page_size(sp: fitz.Page, user_rot_cw: int = 0) -> tuple[float, float]:
    """Return visual (width, height) in points of source page `sp` after clockwise `user_rot_cw`."""
    vis_w, vis_h = float(sp.rect.width), float(sp.rect.height)
    if _normalize_rotation(user_rot_cw) in (90, 270):
        return vis_h, vis_w
    return vis_w, vis_h


def _resolve_crop_clip(srect: fitz.Rect, crop_box: Any) -> fitz.Rect:
    """Apply normalized crop box {x0, y0, x1, y1} in [0..1] to a visual page rect."""
    if not isinstance(crop_box, dict):
        return srect
    try:
        x0 = max(0.0, min(0.95, float(crop_box.get("x0", 0.0))))
        y0 = max(0.0, min(0.95, float(crop_box.get("y0", 0.0))))
        x1 = max(x0 + 0.05, min(1.0, float(crop_box.get("x1", 1.0))))
        y1 = max(y0 + 0.05, min(1.0, float(crop_box.get("y1", 1.0))))
        if x0 <= 0.001 and y0 <= 0.001 and x1 >= 0.999 and y1 >= 0.999:
            return srect
        return fitz.Rect(
            srect.x0 + srect.width * x0,
            srect.y0 + srect.height * y0,
            srect.x0 + srect.width * x1,
            srect.y0 + srect.height * y1,
        )
    except Exception:
        return srect


def _get_cropped_visual_rect(sp: fitz.Page, user_rot_cw: int = 0, crop_box: Any = None) -> fitz.Rect:
    """Return visual cropped Rect in `(0, 0, rot_w, rot_h)` after clockwise `user_rot_cw` and `crop_box`."""
    rot_w, rot_h = _get_rotated_page_size(sp, user_rot_cw)
    return _resolve_crop_clip(fitz.Rect(0.0, 0.0, rot_w, rot_h), crop_box)


def _place_source_page(
    out_page: fitz.Page,
    target: fitz.Rect,
    src: fitz.Document,
    src_idx: int,
    user_rot_cw: int = 0,
    crop_box: Any = None,
    extra_ccw_rotate: int = 0,
    keep_proportion: bool = True,
) -> None:
    """Vector-accurate placement of `src[src_idx]` onto `out_page` inside `target`.

    Handles ALL PDF `/Rotate` values (0/90/180/270), non-zero `CropBox != MediaBox`,
    arbitrary user clockwise rotation (0/90/180/270), visual normalized `crop_box`,
    and optional extra counter-clockwise N-up auto-rotation with zero coordinate drift.
    """
    sp = src[src_idx]
    sp_rot = int(getattr(sp, "rotation", 0) or 0) % 360
    u_rot = _normalize_rotation(user_rot_cw)
    total_cw = (sp_rot + u_rot) % 360

    rot_w, rot_h = _get_rotated_page_size(sp, u_rot)
    c_rect = _resolve_crop_clip(fitz.Rect(0.0, 0.0, rot_w, rot_h), crop_box)
    has_crop = (
        abs(c_rect.x0) > 0.01
        or abs(c_rect.y0) > 0.01
        or abs(c_rect.width - rot_w) > 0.01
        or abs(c_rect.height - rot_h) > 0.01
    )

    cb = sp.cropbox
    mb = sp.mediabox
    is_clean_zero = (
        total_cw == 0
        and sp_rot == 0
        and abs(cb.x0 - mb.x0) < 0.01
        and abs(cb.y0 - mb.y0) < 0.01
        and abs(cb.width - mb.width) < 0.01
        and abs(cb.height - mb.height) < 0.01
    )
    if is_clean_zero:
        out_page.show_pdf_page(
            target,
            src,
            src_idx,
            rotate=int(extra_ccw_rotate or 0) % 360,
            keep_proportion=keep_proportion,
            clip=c_rect if has_crop else None,
        )
        return

    # Universal isolated 0-rotation normalization guarantees 100% accuracy on every PDF /Rotate & CropBox
    tmp_src = fitz.open()
    tmp_norm = fitz.open()
    try:
        tmp_src.insert_pdf(src, from_page=src_idx, to_page=src_idx)
        p0 = tmp_src[0]
        p0.set_rotation(0)
        cb0 = p0.cropbox
        tp = tmp_norm.new_page(width=rot_w, height=rot_h)
        tp.show_pdf_page(
            fitz.Rect(0.0, 0.0, rot_w, rot_h),
            tmp_src,
            0,
            rotate=(-total_cw) % 360,
            clip=cb0,
            keep_proportion=False,
        )
        out_page.show_pdf_page(
            target,
            tmp_norm,
            0,
            rotate=int(extra_ccw_rotate or 0) % 360,
            keep_proportion=keep_proportion,
            clip=c_rect if has_crop else None,
        )
    finally:
        tmp_norm.close()
        tmp_src.close()


def _compute_placement_rect(
    cell: fitz.Rect,
    eff_w: float,
    eff_h: float,
    eff: dict[str, Any],
    nup: int,
) -> tuple[fitz.Rect, bool]:
    """Compute exact destination Rect inside `cell` respecting scaling, uniform scale %,
    exact centimeter size (`target_width_cm` / `target_height_cm`), `lock_aspect`,
    centering, and exact centimeter offset (`offset_x_cm` / `offset_y_cm`).

    Returns (target_rect, keep_proportion).
    """
    scaling = str(eff.get("scaling", "fit") or "fit").lower()
    page_scale_pct = max(20.0, min(200.0, float(eff.get("page_scale_pct", 100) or 100)))
    scale_factor = page_scale_pct / 100.0
    lock_aspect = bool(eff.get("lock_aspect", True))

    tw_cm_raw = eff.get("target_width_cm")
    th_cm_raw = eff.get("target_height_cm")
    tw_cm = float(tw_cm_raw) if tw_cm_raw not in (None, "", 0, "0") else None
    th_cm = float(th_cm_raw) if th_cm_raw not in (None, "", 0, "0") else None

    keep_prop = True
    if nup == 1 and (tw_cm is not None or th_cm is not None):
        aspect = eff_w / max(eff_h, 1e-3)
        if tw_cm is not None and th_cm is not None and not lock_aspect:
            dw = max(14.0, tw_cm * PT_PER_CM)
            dh = max(14.0, th_cm * PT_PER_CM)
            keep_prop = False
        elif tw_cm is not None:
            dw = max(14.0, tw_cm * PT_PER_CM)
            dh = dw / max(aspect, 1e-3)
        else:
            dh = max(14.0, (th_cm or 10.0) * PT_PER_CM)
            dw = dh * aspect
    else:
        if scaling == "actual":
            base_scale = 1.0
        elif scaling == "shrink":
            base_scale = min(1.0, cell.width / max(eff_w, 1e-3), cell.height / max(eff_h, 1e-3))
        elif scaling == "fill":
            base_scale = max(cell.width / max(eff_w, 1e-3), cell.height / max(eff_h, 1e-3))
        else:
            base_scale = min(cell.width / max(eff_w, 1e-3), cell.height / max(eff_h, 1e-3))
        scale = base_scale * scale_factor
        dw = eff_w * scale
        dh = eff_h * scale

    if eff.get("center_content", True):
        tx0 = cell.x0 + (cell.width - dw) / 2.0
        ty0 = cell.y0 + (cell.height - dh) / 2.0
    else:
        tx0 = cell.x0
        ty0 = cell.y0

    if nup == 1:
        ox_cm = float(eff.get("offset_x_cm", 0) or 0)
        oy_cm = float(eff.get("offset_y_cm", 0) or 0)
        tx0 += ox_cm * PT_PER_CM
        ty0 += oy_cm * PT_PER_CM

    return fitz.Rect(tx0, ty0, tx0 + dw, ty0 + dh), keep_prop


def _resolve_sheet_size(
    src_page: fitz.Page,
    paper_key: str,
    orientation: str,
    nup: int,
    has_custom_transform: bool,
    crop_box: Any = None,
) -> tuple[float, float]:
    """Compute output sheet `(sw, sh)` independently of manual image/content `rotation`.
    Rotating an image inside Preview rotates ONLY the image while keeping the sheet orientation steady;
    sheet orientation is controlled strictly by `orientation` (`auto` / `portrait` / `landscape`)."""
    base_w, base_h = float(src_page.rect.width), float(src_page.rect.height)

    if paper_key == "auto" and nup == 1 and not has_custom_transform:
        sw, sh = base_w, base_h
    else:
        sw, sh = PAPER_SIZES_PT.get(paper_key, PAPER_SIZES_PT["a4"])
        if nup in (2, 6) and orientation == "auto":
            sw, sh = max(sw, sh), min(sw, sh)

    if orientation == "portrait" and sw > sh:
        sw, sh = sh, sw
    elif orientation == "landscape" and sh > sw:
        sw, sh = sh, sw
    elif orientation == "auto" and nup == 1:
        if (base_w > base_h) != (sw > sh):
            sw, sh = sh, sw
    return sw, sh


def _has_active_crop(crop_box: Any) -> bool:
    if not isinstance(crop_box, dict):
        return False
    try:
        x0 = max(0.0, min(0.95, float(crop_box.get("x0", 0.0))))
        y0 = max(0.0, min(0.95, float(crop_box.get("y0", 0.0))))
        x1 = max(x0 + 0.05, min(1.0, float(crop_box.get("x1", 1.0))))
        y1 = max(y0 + 0.05, min(1.0, float(crop_box.get("y1", 1.0))))
        return not (x0 <= 0.001 and y0 <= 0.001 and x1 >= 0.999 and y1 >= 0.999)
    except Exception:
        return False


def can_direct_passthrough_pdf(eff: dict[str, Any]) -> bool:
    """True when no layout/geometry/stamp rewrite is needed so the source PDF can stream directly to GDI."""
    nup = int(eff.get("pages_per_sheet", 1) or 1)
    if nup not in NUP_GRIDS:
        nup = 1
    if nup != 1:
        return False
    if eff.get("separator_sheet", False) or eff.get("watermark_enabled", False) or eff.get("header_footer_enabled", False):
        return False
    if float(eff.get("margins_mm", 0) or 0) > 0.01:
        return False
    gutter_mm = max(0.0, min(40.0, float(eff.get("gutter_mm", 0) or 0)))
    binding_edge = str(eff.get("binding_edge", "none") or "none").lower()
    if gutter_mm > 0.01 and binding_edge in ("left", "right", "top"):
        return False
    if _normalize_rotation(eff.get("rotation", 0)) != 0:
        return False
    if _has_active_crop(eff.get("crop_box")):
        return False
    page_scale_pct = max(40.0, min(150.0, float(eff.get("page_scale_pct", 100) or 100)))
    if abs(page_scale_pct - 100.0) > 0.01:
        return False
    if any(eff.get(k) not in (None, "", 0, "0") for k in ("target_width_cm", "target_height_cm", "offset_x_cm", "offset_y_cm")):
        return False
    if not bool(eff.get("center_content", True)):
        return False
    scaling = str(eff.get("scaling", "fit") or "fit").lower()
    if scaling != "fit":
        return False
    if not bool(eff.get("auto_rotate", True)):
        return False
    return True


def prepare_printable_source(
    src_pdf_path: str,
    out_pdf_path: str,
    eff: dict[str, Any],
    filename: str,
) -> dict[str, Any]:
    """Fast-path wrapper over `prepare_printable_pdf`: bypasses rewriting/resaving the PDF to disk
    whenever no layout/stamp transform is active (0 disk writes & <2ms even on 1,000+ page PDFs)."""
    if can_direct_passthrough_pdf(eff):
        src = fitz.open(src_pdf_path)
        try:
            indices = parse_page_range(str(eff.get("page_range", "")), src.page_count)
            subset = eff.get("page_subset", "all")
            if subset == "odd":
                indices = [p for i, p in enumerate(indices) if (i + 1) % 2 == 1]
            elif subset == "even":
                indices = [p for i, p in enumerate(indices) if (i + 1) % 2 == 0]
            if eff.get("page_order", "normal") == "reverse":
                indices = list(reversed(indices))
            if not indices:
                raise ValueError("Selected page range produced 0 pages")

            first_rect = src[indices[0]].rect
            first_landscape = bool(first_rect.width > first_rect.height)
            logical_pages = len(indices)
            page_indices: list[int | None] = list(indices)

            two_sided = str(eff.get("two_sided", "one_sided") or "one_sided")
            is_duplex = two_sided in ("long_edge", "short_edge", "manual")
            if is_duplex and eff.get("duplex_front_side", True) and len(page_indices) % 2 == 1:
                page_indices.append(None)

            return {
                "pdf_path": src_pdf_path,
                "page_indices": page_indices,
                "first_landscape": first_landscape,
                "logical_pages": logical_pages,
                "output_sides": len(page_indices),
                "passthrough": True,
            }
        finally:
            src.close()

    stats = prepare_printable_pdf(src_pdf_path, out_pdf_path, eff, filename, fast_temp=True)
    return {
        "pdf_path": out_pdf_path,
        "page_indices": None,
        "first_landscape": None,
        "logical_pages": stats["logical_pages"],
        "output_sides": stats["output_sides"],
        "passthrough": False,
    }


def prepare_printable_pdf(
    src_pdf_path: str,
    out_pdf_path: str,
    eff: dict[str, Any],
    filename: str,
    fast_temp: bool = False,
) -> dict[str, int]:
    """Build the final transformed PDF ready to send to the Windows printer.

    Handles: page range, odd/even subset, reverse order, N-up imposition (1/2/4/6/9/16),
    orientation, scaling, uniform page shrink %, book binding gutter (with auto duplex mirroring),
    non-destructive crop box, margins, watermarks, headers/footers, duplex front-side padding,
    and optional separator sheet.
    """
    src = fitz.open(src_pdf_path)
    out = fitz.open()
    try:
        total_src = src.page_count
        indices = parse_page_range(str(eff.get("page_range", "")), total_src)

        subset = eff.get("page_subset", "all")
        if subset == "odd":
            indices = [p for i, p in enumerate(indices) if (i + 1) % 2 == 1]
        elif subset == "even":
            indices = [p for i, p in enumerate(indices) if (i + 1) % 2 == 0]

        if eff.get("page_order", "normal") == "reverse":
            indices = list(reversed(indices))

        if not indices:
            raise ValueError("Selected page range produced 0 pages")

        nup = int(eff.get("pages_per_sheet", 1) or 1)
        if nup not in NUP_GRIDS:
            nup = 1
        cols, rows = NUP_GRIDS[nup]
        paper_key = str(eff.get("paper_size", "auto") or "auto").lower()
        orientation = str(eff.get("orientation", "auto") or "auto").lower()
        scaling = str(eff.get("scaling", "fit") or "fit").lower()
        margin_mm = float(eff.get("margins_mm", 0) or 0)
        margin_pt = max(0.0, margin_mm * 72.0 / 25.4)
        gutter_mm = max(0.0, min(40.0, float(eff.get("gutter_mm", 0) or 0)))
        gutter_pt = gutter_mm * 72.0 / 25.4
        binding_edge = str(eff.get("binding_edge", "none") or "none").lower()
        page_scale_pct = max(40.0, min(150.0, float(eff.get("page_scale_pct", 100) or 100)))
        scale_factor = page_scale_pct / 100.0
        user_rot = _normalize_rotation(eff.get("rotation", 0))
        crop_box = eff.get("crop_box")
        nup_order = str(eff.get("nup_order", "ltr_ttb") or "ltr_ttb")
        nup_borders = bool(eff.get("nup_borders", False))
        auto_rotate = bool(eff.get("auto_rotate", True))
        two_sided = str(eff.get("two_sided", "one_sided") or "one_sided")
        is_duplex = two_sided in ("long_edge", "short_edge", "manual")

        # Optional separator sheet at the start of the document
        if eff.get("separator_sheet", False):
            sep_w, sep_h = PAPER_SIZES_PT.get(paper_key, PAPER_SIZES_PT["a4"])
            sep_page = out.new_page(width=sep_w, height=sep_h)
            sep_page.draw_rect(fitz.Rect(36, 36, sep_w - 36, sep_h - 36), color=(0.18, 0.44, 0.70), width=1.5)
            sep_page.insert_text(fitz.Point(60, 120), "DOCUMENT SEPARATOR", fontsize=22, fontname="helv", color=(0.08, 0.45, 0.71))
            sep_page.insert_text(fitz.Point(60, 165), f"File: {filename}", fontsize=14, fontname="helv", color=(0.1, 0.1, 0.1))
            sep_page.insert_text(fitz.Point(60, 195), f"Pages: {len(indices)}   |   Copies: {eff.get('copies', 1)}", fontsize=11, fontname="helv", color=(0.3, 0.3, 0.3))
            sep_page.insert_text(fitz.Point(60, 220), f"Printed: {dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}", fontsize=10, fontname="helv", color=(0.4, 0.4, 0.4))
            if is_duplex:
                out.new_page(width=sep_w, height=sep_h)

        has_custom_transform = any(
            eff.get(k) not in (None, "", 0, "0")
            for k in ("target_width_cm", "target_height_cm", "offset_x_cm", "offset_y_cm")
        )
        # Build output sheets in chunks of `nup`
        total_out_sheets = math.ceil(len(indices) / nup)
        for sheet_idx in range(total_out_sheets):
            chunk = indices[sheet_idx * nup : (sheet_idx + 1) * nup]
            sw, sh = _resolve_sheet_size(
                src[chunk[0]], paper_key, orientation, nup, has_custom_transform, crop_box
            )

            out_page = out.new_page(width=sw, height=sh)
            usable, _ = _compute_usable_rect(sw, sh, margin_pt, gutter_pt, binding_edge, sheet_idx, is_duplex)

            gutter_grid = 6.0 if nup > 1 else 0.0
            cell_w = (usable.width - gutter_grid * (cols - 1)) / cols
            cell_h = (usable.height - gutter_grid * (rows - 1)) / rows

            for slot_i, src_idx in enumerate(chunk):
                if nup_order == "ttb_ltr":
                    c = slot_i // rows
                    r = slot_i % rows
                elif nup_order == "rtl_ttb":
                    r = slot_i // cols
                    c = (cols - 1) - (slot_i % cols)
                else:
                    r = slot_i // cols
                    c = slot_i % cols

                x0 = usable.x0 + c * (cell_w + gutter_grid)
                y0 = usable.y0 + r * (cell_h + gutter_grid)
                cell = fitz.Rect(x0, y0, x0 + cell_w, y0 + cell_h)

                sp = src[src_idx]
                srect = _get_cropped_visual_rect(sp, user_rot, crop_box)
                extra_rot = 0
                if auto_rotate:
                    if nup > 1:
                        if (srect.width > srect.height) != (cell.width > cell.height):
                            extra_rot = 90
                    elif user_rot == 0 and not crop_box and not has_custom_transform:
                        # Prevent landscape certificates from shrinking tiny in the middle of a portrait sheet,
                        # while NEVER undoing an explicit manual image rotation (`user_rot != 0`)!
                        if (srect.width > srect.height * 1.12 and cell.height > cell.width * 1.12) or (
                            srect.height > srect.width * 1.12 and cell.width > cell.height * 1.12
                        ):
                            extra_rot = 90

                eff_w = srect.height if extra_rot == 90 else srect.width
                eff_h = srect.width if extra_rot == 90 else srect.height

                target, keep_prop = _compute_placement_rect(cell, eff_w, eff_h, eff, nup)
                _place_source_page(
                    out_page,
                    target,
                    src,
                    src_idx,
                    user_rot_cw=user_rot,
                    crop_box=crop_box,
                    extra_ccw_rotate=extra_rot,
                    keep_proportion=keep_prop,
                )
                if nup_borders and nup > 1:
                    out_page.draw_rect(cell, color=(0.70, 0.75, 0.82), width=0.6)

            _apply_watermark_and_hf(out_page, eff, filename, sheet_idx + 1, total_out_sheets)

        if (
            is_duplex
            and eff.get("duplex_front_side", True)
            and out.page_count % 2 == 1
        ):
            last_r = out[-1].rect
            out.new_page(width=last_r.width, height=last_r.height)

        # Skip slow zlib stream recompression for transient print temp files
        out.save(out_pdf_path, deflate=not fast_temp)
        return {"logical_pages": len(indices), "output_sides": out.page_count}
    finally:
        out.close()
        src.close()


def render_single_preview_sheet(
    src_pdf_path: str,
    sheet_index: int,
    eff: dict[str, Any],
    filename: str,
    max_width_px: int = 960,
    ignore_crop: bool = False,
) -> dict[str, Any]:
    """Render ONLY the single requested output sheet in memory (with book gutter, page shrink %, & crop)."""
    src = fitz.open(src_pdf_path)
    out = fitz.open()
    try:
        total_src = src.page_count
        indices = parse_page_range(str(eff.get("page_range", "")), total_src)

        subset = eff.get("page_subset", "all")
        if subset == "odd":
            indices = [p for i, p in enumerate(indices) if (i + 1) % 2 == 1]
        elif subset == "even":
            indices = [p for i, p in enumerate(indices) if (i + 1) % 2 == 0]

        if eff.get("page_order", "normal") == "reverse":
            indices = list(reversed(indices))

        if not indices:
            raise ValueError("Selected page range produced 0 pages")

        nup = int(eff.get("pages_per_sheet", 1) or 1)
        if nup not in NUP_GRIDS:
            nup = 1
        cols, rows = NUP_GRIDS[nup]
        paper_key = str(eff.get("paper_size", "auto") or "auto").lower()
        orientation = str(eff.get("orientation", "auto") or "auto").lower()
        scaling = str(eff.get("scaling", "fit") or "fit").lower()
        margin_mm = float(eff.get("margins_mm", 0) or 0)
        margin_pt = max(0.0, margin_mm * 72.0 / 25.4)
        gutter_mm = max(0.0, min(40.0, float(eff.get("gutter_mm", 0) or 0)))
        gutter_pt = gutter_mm * 72.0 / 25.4
        binding_edge = str(eff.get("binding_edge", "none") or "none").lower()
        page_scale_pct = max(40.0, min(150.0, float(eff.get("page_scale_pct", 100) or 100)))
        scale_factor = page_scale_pct / 100.0
        user_rot = _normalize_rotation(eff.get("rotation", 0))
        crop_box = None if ignore_crop else eff.get("crop_box")
        nup_order = str(eff.get("nup_order", "ltr_ttb") or "ltr_ttb")
        nup_borders = bool(eff.get("nup_borders", False))
        auto_rotate = bool(eff.get("auto_rotate", True))
        two_sided = str(eff.get("two_sided", "one_sided") or "one_sided")
        is_duplex = two_sided in ("long_edge", "short_edge", "manual")
        has_sep = bool(eff.get("separator_sheet", False))

        sep_sides = (2 if is_duplex else 1) if has_sep else 0
        doc_sides = math.ceil(len(indices) / nup)
        total_sides = sep_sides + doc_sides
        has_pad_blank = is_duplex and bool(eff.get("duplex_front_side", True)) and (total_sides % 2 == 1)
        if has_pad_blank:
            total_sides += 1

        idx = max(0, min(total_sides - 1, int(sheet_index or 0)))
        eff_gutter_side = "none"
        gutter_ratio = 0.0
        placed_box_norm = {"x0": 0.0, "y0": 0.0, "x1": 1.0, "y1": 1.0}
        content_w_cm = 0.0
        content_h_cm = 0.0
        usable_center_cm = (0.0, 0.0)

        if has_sep and idx == 0:
            sw, sh = PAPER_SIZES_PT.get(paper_key, PAPER_SIZES_PT["a4"])
            sep_page = out.new_page(width=sw, height=sh)
            sep_page.draw_rect(fitz.Rect(36, 36, sw - 36, sh - 36), color=(0.18, 0.44, 0.70), width=1.5)
            sep_page.insert_text(fitz.Point(60, 120), "DOCUMENT SEPARATOR", fontsize=22, fontname="helv", color=(0.08, 0.45, 0.71))
            sep_page.insert_text(fitz.Point(60, 165), f"File: {filename}", fontsize=14, fontname="helv", color=(0.1, 0.1, 0.1))
            sep_page.insert_text(fitz.Point(60, 195), f"Pages: {len(indices)}   |   Copies: {eff.get('copies', 1)}", fontsize=11, fontname="helv", color=(0.3, 0.3, 0.3))
            out_page = sep_page
        elif (has_sep and is_duplex and idx == 1) or (has_pad_blank and idx == total_sides - 1):
            sw, sh = PAPER_SIZES_PT.get(paper_key, PAPER_SIZES_PT["a4"])
            out_page = out.new_page(width=sw, height=sh)
        else:
            doc_sheet_idx = idx - sep_sides
            chunk = indices[doc_sheet_idx * nup : (doc_sheet_idx + 1) * nup]
            rot0_w, rot0_h = _get_rotated_page_size(src[chunk[0]], user_rot)

            if ignore_crop:
                # Crop Mode: render the FULL uncropped (user-rotated) source page cleanly edge-to-edge [0..1]
                # with zero offset/margin/stretch distortion so the visual crop box maps 1:1 to exact coordinates!
                sw, sh = rot0_w, rot0_h
                out_page = out.new_page(width=sw, height=sh)
                target = fitz.Rect(0.0, 0.0, sw, sh)
                _place_source_page(
                    out_page,
                    target,
                    src,
                    chunk[0],
                    user_rot_cw=user_rot,
                    crop_box=None,
                    extra_ccw_rotate=0,
                    keep_proportion=True,
                )
                placed_box_norm = {"x0": 0.0, "y0": 0.0, "x1": 1.0, "y1": 1.0}
                content_w_cm = round(sw / PT_PER_CM, 2)
                content_h_cm = round(sh / PT_PER_CM, 2)
                usable_center_cm = (round((sw / 2.0) / PT_PER_CM, 3), round((sh / 2.0) / PT_PER_CM, 3))
            else:
                has_custom_transform = any(
                    eff.get(k) not in (None, "", 0, "0")
                    for k in ("target_width_cm", "target_height_cm", "offset_x_cm", "offset_y_cm")
                )
                sw, sh = _resolve_sheet_size(
                    src[chunk[0]], paper_key, orientation, nup, has_custom_transform, crop_box
                )

                out_page = out.new_page(width=sw, height=sh)
                usable, eff_gutter_side = _compute_usable_rect(
                    sw, sh, margin_pt, gutter_pt, binding_edge, doc_sheet_idx, is_duplex
                )
                if eff_gutter_side in ("left", "right"):
                    gutter_ratio = gutter_pt / max(sw, 1.0)
                elif eff_gutter_side == "top":
                    gutter_ratio = gutter_pt / max(sh, 1.0)

                gutter_grid = 6.0 if nup > 1 else 0.0
                cell_w = (usable.width - gutter_grid * (cols - 1)) / cols
                cell_h = (usable.height - gutter_grid * (rows - 1)) / rows

                for slot_i, src_idx in enumerate(chunk):
                    if nup_order == "ttb_ltr":
                        c, r = slot_i // rows, slot_i % rows
                    elif nup_order == "rtl_ttb":
                        r, c = slot_i // cols, (cols - 1) - (slot_i % cols)
                    else:
                        r, c = slot_i // cols, slot_i % cols

                    x0 = usable.x0 + c * (cell_w + gutter_grid)
                    y0 = usable.y0 + r * (cell_h + gutter_grid)
                    cell = fitz.Rect(x0, y0, x0 + cell_w, y0 + cell_h)

                    sp = src[src_idx]
                    srect = _get_cropped_visual_rect(sp, user_rot, crop_box)
                    extra_rot = 0
                    if auto_rotate:
                        if nup > 1:
                            if (srect.width > srect.height) != (cell.width > cell.height):
                                extra_rot = 90
                        elif user_rot == 0 and not crop_box and not has_custom_transform:
                            if (srect.width > srect.height * 1.12 and cell.height > cell.width * 1.12) or (
                                srect.height > srect.width * 1.12 and cell.width > cell.height * 1.12
                            ):
                                extra_rot = 90
                    eff_w = srect.height if extra_rot == 90 else srect.width
                    eff_h = srect.width if extra_rot == 90 else srect.height

                    target, keep_prop = _compute_placement_rect(cell, eff_w, eff_h, eff, nup)
                    _place_source_page(
                        out_page,
                        target,
                        src,
                        src_idx,
                        user_rot_cw=user_rot,
                        crop_box=crop_box,
                        extra_ccw_rotate=extra_rot,
                        keep_proportion=keep_prop,
                    )
                    if nup == 1 and slot_i == 0:
                        placed_box_norm = {
                            "x0": round(target.x0 / max(sw, 1.0), 5),
                            "y0": round(target.y0 / max(sh, 1.0), 5),
                            "x1": round(target.x1 / max(sw, 1.0), 5),
                            "y1": round(target.y1 / max(sh, 1.0), 5),
                        }
                        content_w_cm = round(target.width / PT_PER_CM, 2)
                        content_h_cm = round(target.height / PT_PER_CM, 2)
                        usable_center_cm = (
                            round(((cell.x0 + cell.x1) / 2.0) / PT_PER_CM, 3),
                            round(((cell.y0 + cell.y1) / 2.0) / PT_PER_CM, 3),
                        )
                    if nup_borders and nup > 1:
                        out_page.draw_rect(cell, color=(0.70, 0.75, 0.82), width=0.6)

                _apply_watermark_and_hf(out_page, eff, filename, doc_sheet_idx + 1, doc_sides)

        rect = out_page.rect
        px_scale = min(130.0 / 72.0, float(max_width_px) / max(rect.width, 1.0))
        grayscale = str(eff.get("color_mode", "auto") or "auto").lower() == "bw"
        cs = fitz.csGRAY if grayscale else fitz.csRGB
        pix = out_page.get_pixmap(matrix=fitz.Matrix(px_scale, px_scale), colorspace=cs, alpha=False)
        png_bytes = pix.tobytes("png")

        copies = max(1, int(eff.get("copies", 1) or 1))
        sheets_per_copy = (total_sides + 1) // 2 if is_duplex else total_sides
        paper_w_cm = round(rect.width / PT_PER_CM, 2)
        paper_h_cm = round(rect.height / PT_PER_CM, 2)
        if content_w_cm <= 0:
            content_w_cm = paper_w_cm
            content_h_cm = paper_h_cm
        return {
            "png_bytes": png_bytes,
            "page_index": idx,
            "total_pages": total_sides,
            "sheets": sheets_per_copy * copies,
            "width": pix.width,
            "height": pix.height,
            "is_landscape": pix.width > pix.height,
            "gutter_side": eff_gutter_side,
            "gutter_ratio": round(gutter_ratio, 4),
            "paper_w_cm": paper_w_cm,
            "paper_h_cm": paper_h_cm,
            "content_w_cm": content_w_cm,
            "content_h_cm": content_h_cm,
            "content_box_norm": placed_box_norm,
            "usable_center_cm": usable_center_cm,
        }
    finally:
        out.close()
        src.close()


def generate_test_page_pdf(printer_name: str, caps: dict[str, Any], out_pdf_path: str) -> str:
    """Create a crisp diagnostic BatchPrint test page PDF."""
    doc = fitz.open()
    page = doc.new_page(width=595.28, height=841.89)  # A4
    blue = (0.05, 0.45, 0.71)
    dark = (0.12, 0.16, 0.22)
    muted = (0.42, 0.47, 0.54)

    # Header banner
    page.draw_rect(fitz.Rect(0, 0, 595.28, 86), color=blue, fill=blue)
    page.insert_text(fitz.Point(40, 46), "BatchPrint - Printer Test Page", fontsize=22, fontname="helv", color=(1, 1, 1))
    page.insert_text(fitz.Point(40, 68), f"Printed on {dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}", fontsize=10, fontname="helv", color=(0.88, 0.94, 1.0))

    y = 124
    info_rows = [
        ("Printer Name", printer_name),
        ("Driver", str(caps.get("driver", "-"))),
        ("Port", str(caps.get("port", "-"))),
        ("Hardware Duplex", "Supported" if caps.get("duplex_supported") else "Manual only"),
        ("Color Capability", "Color" if caps.get("color_supported") else "Monochrome (B&W)"),
        ("Available Trays", ", ".join(b["name"] for b in caps.get("bins", [])[:8]) or "Default"),
    ]
    for label, val in info_rows:
        page.insert_text(fitz.Point(40, y), f"{label}:", fontsize=11, fontname="helv", color=muted)
        page.insert_text(fitz.Point(170, y), val[:65], fontsize=11, fontname="helv", color=dark)
        y += 24

    # Color & Grayscale calibration swatches
    y += 18
    page.insert_text(fitz.Point(40, y), "Color & Grayscale Calibration Bars", fontsize=12, fontname="helv", color=blue)
    y += 14
    swatches = [
        (0.0, 0.65, 0.92),  # Cyan
        (0.90, 0.12, 0.52), # Magenta
        (0.98, 0.82, 0.05), # Yellow
        (0.10, 0.10, 0.10), # Black
        (0.35, 0.35, 0.35),
        (0.60, 0.60, 0.60),
        (0.82, 0.82, 0.82),
    ]
    sw = 68
    for i, col in enumerate(swatches):
        x = 40 + i * (sw + 6)
        page.draw_rect(fitz.Rect(x, y, x + sw, y + 36), color=(0.8, 0.8, 0.8), fill=col)

    # Margin registration frame
    page.draw_rect(fitz.Rect(24, 24, 595.28 - 24, 841.89 - 24), color=(0.75, 0.80, 0.86), width=0.75)
    page.insert_text(fitz.Point(40, 795), "If this border and calibration bars print cleanly, your printer is ready for batch jobs.", fontsize=9.5, fontname="helv", color=muted)

    doc.save(out_pdf_path)
    doc.close()
    return out_pdf_path


def generate_report_pdf(report: dict[str, Any], out_pdf_path: str) -> str:
    """Generate a clean, printable Batch Print Summary Report PDF."""
    doc = fitz.open()
    page = doc.new_page(width=595.28, height=841.89)
    blue = (0.05, 0.45, 0.71)
    dark = (0.12, 0.16, 0.22)
    muted = (0.42, 0.47, 0.54)
    green = (0.11, 0.55, 0.33)
    red = (0.78, 0.18, 0.18)

    page.draw_rect(fitz.Rect(0, 0, 595.28, 72), color=blue, fill=blue)
    page.insert_text(fitz.Point(36, 38), "BatchPrint - Batch Summary Report", fontsize=19, fontname="helv", color=(1, 1, 1))
    page.insert_text(
        fitz.Point(36, 58),
        f"Printer: {report.get('printer', '')}   |   Completed: {report.get('completed_at', '')}",
        fontsize=9.5,
        fontname="helv",
        color=(0.88, 0.94, 1.0),
    )

    # 5 Summary Metric Cards matching the UI
    cards = [
        ("PRINTED", str(report.get("printed", 0))),
        ("SKIPPED", str(report.get("skipped", 0))),
        ("PAGES", str(report.get("pages", 0))),
        ("SHEETS", str(report.get("sheets", 0))),
        ("TIME", str(report.get("time_str", "0.0 s"))),
    ]
    cw = 98
    gap = 8
    y = 92
    for i, (lbl, val) in enumerate(cards):
        x = 36 + i * (cw + gap)
        page.draw_rect(fitz.Rect(x, y, x + cw, y + 54), color=(0.82, 0.86, 0.90), fill=(0.97, 0.98, 0.99), width=0.8)
        page.insert_text(fitz.Point(x + 10, y + 18), lbl, fontsize=8, fontname="helv", color=muted)
        page.insert_text(fitz.Point(x + 10, y + 42), val, fontsize=16, fontname="helv", color=dark)

    # Per-file table
    y = 172
    def _draw_table_header(p: fitz.Page, yy: float) -> float:
        p.draw_rect(fitz.Rect(36, yy, 559, yy + 22), color=(0.85, 0.89, 0.93), fill=(0.94, 0.96, 0.98))
        p.insert_text(fitz.Point(42, yy + 15), "#", fontsize=8.5, fontname="helv", color=muted)
        p.insert_text(fitz.Point(66, yy + 15), "FILE", fontsize=8.5, fontname="helv", color=muted)
        p.insert_text(fitz.Point(310, yy + 15), "PAGES", fontsize=8.5, fontname="helv", color=muted)
        p.insert_text(fitz.Point(355, yy + 15), "SHEETS", fontsize=8.5, fontname="helv", color=muted)
        p.insert_text(fitz.Point(405, yy + 15), "STATUS / DETAILS", fontsize=8.5, fontname="helv", color=muted)
        return yy + 26

    y = _draw_table_header(page, y)
    for idx, entry in enumerate(report.get("items", []), start=1):
        if y > 795:
            page = doc.new_page(width=595.28, height=841.89)
            y = _draw_table_header(page, 40)
        status = str(entry.get("status", ""))
        col = green if status == "Printed" else red
        detail = status if status == "Printed" else f"Skipped: {entry.get('reason', 'Error')}"
        page.insert_text(fitz.Point(42, y + 12), str(idx), fontsize=8.5, fontname="helv", color=muted)
        page.insert_text(fitz.Point(66, y + 12), str(entry.get("name", ""))[:44], fontsize=8.5, fontname="helv", color=dark)
        page.insert_text(fitz.Point(312, y + 12), str(entry.get("pages", "-")), fontsize=8.5, fontname="helv", color=dark)
        page.insert_text(fitz.Point(358, y + 12), str(entry.get("sheets", "-")), fontsize=8.5, fontname="helv", color=dark)
        page.insert_text(fitz.Point(405, y + 12), detail[:32], fontsize=8.5, fontname="helv", color=col)
        page.draw_line(fitz.Point(36, y + 18), fitz.Point(559, y + 18), color=(0.91, 0.93, 0.95), width=0.5)
        y += 20

    doc.save(out_pdf_path)
    doc.close()
    return out_pdf_path


def merge_pdfs_to_file(entries: list[dict[str, Any]], out_pdf_path: str) -> dict[str, Any]:
    """Merge multiple PDF documents into a single print-ready PDF preserving vector quality."""
    out_doc = fitz.open()
    total_pages = 0
    try:
        for entry in entries:
            pdf_path = entry["pdf_path"] if isinstance(entry, dict) else str(entry)
            page_range = str(entry.get("page_range", "") or "") if isinstance(entry, dict) else ""
            crop_box = entry.get("crop_box") if isinstance(entry, dict) else None
            user_rot = _normalize_rotation(entry.get("rotation", 0)) if isinstance(entry, dict) else 0
            src = fitz.open(pdf_path)
            try:
                if src.page_count == 0:
                    continue
                indices = parse_page_range(page_range, src.page_count)
                if not crop_box and user_rot == 0 and indices == list(range(src.page_count)):
                    out_doc.insert_pdf(src)
                    total_pages += src.page_count
                else:
                    for pno in indices:
                        sp = src[pno]
                        vis_r = _get_cropped_visual_rect(sp, user_rot, crop_box)
                        dst_page = out_doc.new_page(width=vis_r.width, height=vis_r.height)
                        _place_source_page(
                            dst_page,
                            fitz.Rect(0.0, 0.0, vis_r.width, vis_r.height),
                            src,
                            pno,
                            user_rot_cw=user_rot,
                            crop_box=crop_box,
                            keep_proportion=False,
                        )
                        total_pages += 1
            finally:
                src.close()

        if total_pages == 0:
            raise ValueError("No pages to merge")
        os.makedirs(os.path.dirname(os.path.abspath(out_pdf_path)), exist_ok=True)
        out_doc.save(out_pdf_path, garbage=3, deflate=True)
        return {"out_pdf": out_pdf_path, "pages": total_pages}
    finally:
        out_doc.close()


def render_composer_source_thumb(pdf_path: str, page_index: int = 0, max_dim: int = 900) -> dict[str, Any]:
    """Render one page of a converted PDF for the interactive Single-Page Composer canvas."""
    doc = fitz.open(pdf_path)
    try:
        total = max(1, doc.page_count)
        idx = max(0, min(total - 1, int(page_index or 0)))
        page = doc[idx]
        rect = page.rect
        w_pt = max(1.0, float(rect.width))
        h_pt = max(1.0, float(rect.height))
        scale = min(2.2, max(0.35, float(max_dim) / max(w_pt, h_pt)))
        pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), colorspace=fitz.csRGB, alpha=False)
        return {
            "png_bytes": pix.tobytes("png"),
            "page_index": idx,
            "total_pages": total,
            "width_cm": round(w_pt / PT_PER_CM, 2),
            "height_cm": round(h_pt / PT_PER_CM, 2),
            "aspect": round(w_pt / h_pt, 5),
        }
    finally:
        doc.close()


def compose_items_on_single_page(
    placements: list[dict[str, Any]],
    paper_size: str,
    orientation: str,
    out_pdf_path: str,
) -> dict[str, Any]:
    """Compose multiple images/documents onto ONE physical page with exact per-item cm coordinates & rotation."""
    pk = (paper_size or "a4").lower()
    if pk not in PAPER_SIZES_PT or pk == "auto":
        pk = "a4"
    base_w, base_h = PAPER_SIZES_PT[pk]
    ori = (orientation or "portrait").lower()
    if ori == "landscape":
        sw, sh = max(base_w, base_h), min(base_w, base_h)
    else:
        sw, sh = min(base_w, base_h), max(base_w, base_h)

    out_doc = fitz.open()
    try:
        page = out_doc.new_page(width=sw, height=sh)
        # Pure white paper background
        page.draw_rect(fitz.Rect(0, 0, sw, sh), color=None, fill=(1.0, 1.0, 1.0))

        placed = 0
        for pl in placements or []:
            pdf_path = pl.get("pdf_path")
            if not pdf_path or not os.path.isfile(pdf_path):
                continue
            x_cm = float(pl.get("x_cm", 0.0) or 0.0)
            y_cm = float(pl.get("y_cm", 0.0) or 0.0)
            w_cm = max(0.5, float(pl.get("w_cm", 8.56) or 8.56))
            h_cm = max(0.5, float(pl.get("h_cm", 5.4) or 5.4))
            rot = int(pl.get("rotation", 0) or 0) % 360
            if rot not in (0, 90, 180, 270):
                rot = 0
            pno = max(0, int(pl.get("page_index", 0) or 0))
            crop_box = pl.get("crop_box")

            dst_rect = fitz.Rect(
                x_cm * PT_PER_CM,
                y_cm * PT_PER_CM,
                (x_cm + w_cm) * PT_PER_CM,
                (y_cm + h_cm) * PT_PER_CM,
            )
            src = fitz.open(pdf_path)
            try:
                if src.page_count == 0:
                    continue
                pno = min(pno, src.page_count - 1)
                _place_source_page(
                    page,
                    dst_rect,
                    src,
                    pno,
                    user_rot_cw=rot,
                    crop_box=crop_box,
                    keep_proportion=False,
                )
                placed += 1
            finally:
                src.close()

        if placed == 0:
            raise ValueError("No items placed on the page")

        os.makedirs(os.path.dirname(os.path.abspath(out_pdf_path)), exist_ok=True)
        out_doc.save(out_pdf_path, garbage=3, deflate=True)
        return {
            "out_pdf": out_pdf_path,
            "paper_w_cm": round(sw / PT_PER_CM, 2),
            "paper_h_cm": round(sh / PT_PER_CM, 2),
            "items_count": placed,
        }
    finally:
        out_doc.close()
