"""Vector-lossless PDF print-shop imposition, trim/shift, insert, bleed, page tools, merge & split."""

from __future__ import annotations

import io
import math
import os
from typing import Callable, Dict, List, Optional, Tuple

from PIL import Image
import pymupdf

from .crop_marks import draw_crop_marks, draw_fold_marks, draw_page_frames
from .units import (
    PT_PER_CM,
    PT_PER_IN,
    PT_PER_MM,
    get_page_visual_boxes,
    parse_range_list,
    resolve_page_indices,
    resolve_single_page_expr,
)


def _normalize_page_rotation(src_page: pymupdf.Page) -> None:
    """Bake any PDF /Rotate (90/180/270) into the content stream while preserving exact Crop/Trim/Bleed boxes."""
    rot = int(getattr(src_page, "rotation", 0) or 0) % 360
    if rot == 0:
        return
    rot_m = src_page.rotation_matrix
    v_mb = src_page.mediabox * rot_m
    ox, oy = float(v_mb.x0), float(v_mb.y0)

    def _to_new_mb(r: pymupdf.Rect) -> pymupdf.Rect:
        vr = r * rot_m
        return pymupdf.Rect(vr.x0 - ox, vr.y0 - oy, vr.x1 - ox, vr.y1 - oy)

    new_cb = _to_new_mb(src_page.cropbox)
    new_tb = _to_new_mb(src_page.trimbox)
    new_bb = _to_new_mb(src_page.bleedbox)
    # Expand cropbox to mediabox before remove_rotation so content rotates around mediabox cleanly.
    src_page.set_cropbox(src_page.mediabox)
    src_page.remove_rotation()
    src_page.set_cropbox(new_cb)
    try:
        src_page.set_trimbox(new_tb)
    except Exception:
        pass
    try:
        src_page.set_bleedbox(new_bb)
    except Exception:
        pass


def _clip_for_placement(
    src_page: pymupdf.Page,
    allow_bleed: bool = False,
    normalize_rotation: bool = True,
) -> Tuple[pymupdf.Rect, float, float, float, float]:
    """Return `(base_trim_rect, bleed_left, bleed_top, bleed_right, bleed_bottom)` in visual page coords."""
    if normalize_rotation:
        _normalize_page_rotation(src_page)
    vb = get_page_visual_boxes(src_page)
    tb = vb["trim_vis"]
    trim_rect = pymupdf.Rect(tb[0], tb[1], tb[2], tb[3])
    if trim_rect.width < 1.0 or trim_rect.height < 1.0:
        trim_rect = pymupdf.Rect(src_page.rect)
    if not allow_bleed:
        return trim_rect, 0.0, 0.0, 0.0, 0.0
    m = vb["bleed_margins_pt"]
    return trim_rect, m["left"], m["top"], m["right"], m["bottom"]


# ---------------------------------------------------------------------------
# 1. Create Booklet (Saddle-Stitched RTL / LTR)
# ---------------------------------------------------------------------------

def _candidate_booklet_grids(n_copies: int, repeat_layout: str) -> List[Tuple[int, int]]:
    n = max(1, min(16, int(n_copies)))
    rl = (repeat_layout or "auto").strip().lower()
    if rl == "stack_v":
        return [(1, n)]
    if rl == "side_h":
        return [(n, 1)]
    # "auto" or "grid": all valid c x r layouts without empty trailing columns/rows
    pairs: List[Tuple[int, int]] = []
    for c in range(1, n + 1):
        r = math.ceil(n / c)
        if (c - 1) * r < n and (c, r) not in pairs:
            pairs.append((c, r))
    return pairs


def compute_booklet_preview(pdf_bytes: bytes, opts: Optional[Dict] = None) -> Dict:
    """Compute booklet geometry, multi-copy press-sheet slots, crop/fold marks, and page maps."""
    cfg = opts or {}
    size_mode = (cfg.get("size_mode") or "double_largest").strip().lower()
    reading_dir = (cfg.get("reading_dir") or "rtl").strip().lower()
    if reading_dir not in ("rtl", "ltr"):
        reading_dir = "rtl"
    front_back_mode = (cfg.get("front_back_mode") or "interleave_normal").strip().lower()
    align_mode = (cfg.get("align_mode") or "center_half").strip().lower()

    copies_per_sheet = max(1, min(16, int(cfg.get("copies_per_sheet") or 1)))
    repeat_layout = (cfg.get("repeat_layout") or "auto").strip().lower()
    req_orient = cfg.get("sheet_orientation")
    sheet_orient = (req_orient or ("auto" if copies_per_sheet > 1 else "landscape")).strip().lower()

    add_crop_marks = bool(cfg.get("add_crop_marks", False))
    add_fold_marks = bool(cfg.get("add_fold_marks", False))
    crop_length_pt = float(cfg.get("crop_length_pt") or (8.0 * PT_PER_MM))
    crop_offset_pt = float(cfg.get("crop_offset_pt") or (1.5 * PT_PER_MM))
    crop_width_pt = float(cfg.get("crop_width_pt") or 0.5)
    crop_style = (cfg.get("crop_style") or "manual_extended").strip().lower()

    default_gap = (0.8 * PT_PER_CM) if copies_per_sheet > 1 else 0.0
    default_margin = (0.8 * PT_PER_CM) if (copies_per_sheet > 1 or add_crop_marks) else 0.0
    copy_gap_pt = max(0.0, float(cfg["copy_gap_pt"]) if cfg.get("copy_gap_pt") is not None else default_gap)
    edge_margin_pt = max(0.0, float(cfg["edge_margin_pt"]) if cfg.get("edge_margin_pt") is not None else default_margin)

    req_scale_mode = cfg.get("scale_mode")
    if req_scale_mode in ("actual_or_shrink", "fit_sheet"):
        scale_mode = req_scale_mode
    else:
        scale_mode = "actual_or_shrink" if copies_per_sheet > 1 else "fit_sheet"

    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        n_orig = len(doc)
        if n_orig == 0:
            raise ValueError("المستند فارغ.")
        max_w = 0.0
        max_h = 0.0
        for pno in range(n_orig):
            tb, *_ = _clip_for_placement(doc[pno], allow_bleed=False)
            max_w = max(max_w, float(tb.width))
            max_h = max(max_h, float(tb.height))

    base_spread_w = max(1.0, 2.0 * max_w)
    base_spread_h = max(1.0, max_h)
    grids = _candidate_booklet_grids(copies_per_sheet, repeat_layout)

    if size_mode == "double_largest":
        # Pick the grid that makes the self-sized sheet cleanest (default stack_v/grid best aspect)
        best_choice = None
        for (c, r) in grids:
            sp_w = base_spread_w
            sp_h = base_spread_h
            sw = c * sp_w + max(0, c - 1) * copy_gap_pt + 2.0 * edge_margin_pt
            sh = r * sp_h + max(0, r - 1) * copy_gap_pt + 2.0 * edge_margin_pt
            aspect_penalty = abs(math.log(max(1.0, sw) / max(1.0, sh)))
            cand = (-aspect_penalty, sw, sh, c, r, 1.0, 1.0)
            if best_choice is None or cand[0] > best_choice[0]:
                best_choice = cand
        _, sheet_w_pt, sheet_h_pt, grid_cols, grid_rows, scale, _raw_sc = best_choice
    else:
        if size_mode == "letter_landscape":
            base_w, base_h = 11.0 * PT_PER_IN, 8.5 * PT_PER_IN
        elif size_mode == "a4_landscape":
            base_w, base_h = 297.0 * PT_PER_MM, 210.0 * PT_PER_MM
        else:
            base_w = float(cfg.get("sheet_w_pt") or (33.0 * PT_PER_CM))
            base_h = float(cfg.get("sheet_h_pt") or (48.7 * PT_PER_CM))
        if base_w < 14.0 or base_h < 14.0:
            raise ValueError("أبعاد الشيت المخصص غير صالحة.")
        short_s, long_s = min(base_w, base_h), max(base_w, base_h)
        if sheet_orient == "portrait":
            orients = [(short_s, long_s)]
        elif sheet_orient == "landscape":
            orients = [(long_s, short_s)]
        else:
            orients = [(short_s, long_s), (long_s, short_s)]

        best_score = None
        best_cfg = None
        for (sw, sh) in orients:
            for (c, r) in grids:
                avail_w = sw - 2.0 * edge_margin_pt - max(0, c - 1) * copy_gap_pt
                avail_h = sh - 2.0 * edge_margin_pt - max(0, r - 1) * copy_gap_pt
                if avail_w < 12.0 or avail_h < 12.0:
                    continue
                slot_max_w = avail_w / c
                slot_max_h = avail_h / r
                raw_sc = min(slot_max_w / base_spread_w, slot_max_h / base_spread_h)
                eff_sc = min(1.0, raw_sc) if scale_mode == "actual_or_shrink" else raw_sc
                score = (round(eff_sc, 6), round(min(raw_sc, 2.5), 6), 1 if sw < sh else 0)
                if best_score is None or score > best_score:
                    best_score = score
                    best_cfg = (sw, sh, c, r, eff_sc)
        if best_cfg is None:
            raise ValueError("مقاس الشيت لا يتسع للكتيّب مع الهوامش والفراغات المحددة.")
        sheet_w_pt, sheet_h_pt, grid_cols, grid_rows, scale = best_cfg

    spread_w_pt = base_spread_w * scale
    spread_h_pt = base_spread_h * scale
    block_w = grid_cols * spread_w_pt + max(0, grid_cols - 1) * copy_gap_pt
    block_h = grid_rows * spread_h_pt + max(0, grid_rows - 1) * copy_gap_pt
    origin_x = (sheet_w_pt - block_w) / 2.0
    origin_y = (sheet_h_pt - block_h) / 2.0

    slots: List[List[float]] = []
    for idx in range(copies_per_sheet):
        row_i = idx // grid_cols
        col_i = idx % grid_cols
        sx0 = origin_x + col_i * (spread_w_pt + copy_gap_pt)
        sy0 = origin_y + row_i * (spread_h_pt + copy_gap_pt)
        slots.append([round(sx0, 2), round(sy0, 2), round(sx0 + spread_w_pt, 2), round(sy0 + spread_h_pt, 2)])

    padded_n = ((n_orig + 3) // 4) * 4
    sheet_count = max(1, padded_n // 4)
    sheets_map = []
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
        sheets_map.append({
            "sheet": k + 1,
            "front": front_pair,
            "back": back_pair,
        })

    return {
        "original_pages": n_orig,
        "padded_pages": padded_n,
        "blank_added": padded_n - n_orig,
        "sheet_count": sheet_count,
        "sheet_w_pt": round(sheet_w_pt, 2),
        "sheet_h_pt": round(sheet_h_pt, 2),
        "sheet_w_cm": round(sheet_w_pt / PT_PER_CM, 2),
        "sheet_h_cm": round(sheet_h_pt / PT_PER_CM, 2),
        "largest_w_cm": round(max_w / PT_PER_CM, 2),
        "largest_h_cm": round(max_h / PT_PER_CM, 2),
        "spread_w_pt": round(spread_w_pt, 2),
        "spread_h_pt": round(spread_h_pt, 2),
        "scale_exact": float(scale),
        "scale_pct": round(scale * 100.0, 1),
        "scale_mode": scale_mode,
        "reading_dir": reading_dir,
        "front_back_mode": front_back_mode,
        "align_mode": align_mode,
        "copies_per_sheet": copies_per_sheet,
        "repeat_layout": repeat_layout,
        "sheet_orientation": "portrait" if sheet_h_pt > sheet_w_pt else "landscape",
        "grid_cols": grid_cols,
        "grid_rows": grid_rows,
        "copy_gap_pt": round(copy_gap_pt, 2),
        "edge_margin_pt": round(edge_margin_pt, 2),
        "slots": slots,
        "add_crop_marks": add_crop_marks,
        "add_fold_marks": add_fold_marks,
        "crop_length_pt": round(crop_length_pt, 2),
        "crop_offset_pt": round(crop_offset_pt, 2),
        "crop_width_pt": round(crop_width_pt, 3),
        "crop_style": crop_style,
        "sheets": sheets_map,
    }


def _place_booklet_half(
    out_page: pymupdf.Page,
    src_doc: pymupdf.Document,
    pno_1based: Optional[int],
    is_left_half: bool,
    slot_rect: Tuple[float, float, float, float],
    sheet_w: float,
    sheet_h: float,
    scale: float,
    align_mode: str,
    rotate_deg: int = 0,
) -> None:
    if pno_1based is None or pno_1based < 1 or pno_1based > len(src_doc):
        return
    sx0, sy0, sx1, sy1 = [float(v) for v in slot_rect]
    slot_w = sx1 - sx0
    slot_h = sy1 - sy0

    src_idx = pno_1based - 1
    src_pg = src_doc[src_idx]
    trim_rect, bl, bt, br, bb = _clip_for_placement(src_pg, allow_bleed=True)

    pw = float(trim_rect.width) * scale
    ph = float(trim_rect.height) * scale
    half_w = slot_w / 2.0
    mid_x = sx0 + half_w

    if align_mode == "pull_to_spine":
        tx = (mid_x - pw) if is_left_half else mid_x
    else:
        base_x = sx0 if is_left_half else mid_x
        tx = base_x + (half_w - pw) / 2.0
    ty = sy0 + (slot_h - ph) / 2.0

    # Expand placement & clip cleanly by bleed on non-spine sides only
    if is_left_half:
        eff_bl, eff_br = bl, 0.0
    else:
        eff_bl, eff_br = 0.0, br

    clip_rect = pymupdf.Rect(
        trim_rect.x0 - eff_bl,
        trim_rect.y0 - bt,
        trim_rect.x1 + eff_br,
        trim_rect.y1 + bb,
    )
    dest_rect = pymupdf.Rect(
        tx - eff_bl * scale,
        ty - bt * scale,
        tx + pw + eff_br * scale,
        ty + ph + bb * scale,
    )
    if rotate_deg == 180:
        dest_rect = pymupdf.Rect(
            sheet_w - dest_rect.x1,
            sheet_h - dest_rect.y1,
            sheet_w - dest_rect.x0,
            sheet_h - dest_rect.y0,
        )
    out_page.show_pdf_page(dest_rect, src_doc, src_idx, clip=clip_rect, rotate=rotate_deg)


def create_booklet(pdf_bytes: bytes, opts: Optional[Dict] = None) -> Tuple[List[Tuple[str, bytes]], Dict]:
    """Generate 1 or 2 saddle-stitched booklet PDF documents (supports multi-copy on sheet & crop/fold marks)."""
    cfg = opts or {}
    meta = compute_booklet_preview(pdf_bytes, cfg)
    sheet_w = float(meta["sheet_w_pt"])
    sheet_h = float(meta["sheet_h_pt"])
    scale = float(meta.get("scale_exact") or (float(meta["scale_pct"]) / 100.0))
    align_mode = meta["align_mode"]
    fb_mode = meta["front_back_mode"]
    slots: List[Tuple[float, float, float, float]] = [tuple(float(v) for v in s) for s in meta["slots"]]

    add_crops = bool(meta["add_crop_marks"])
    add_folds = bool(meta["add_fold_marks"])
    crop_len_pt = float(meta["crop_length_pt"])
    crop_off_pt = float(meta["crop_offset_pt"])
    crop_w_pt = float(meta["crop_width_pt"])
    crop_style = str(meta["crop_style"])

    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as src_doc:

        def build_doc(sides: List[Tuple[List[Optional[int]], int]]) -> bytes:
            out_doc = pymupdf.open()
            for pair, rot_deg in sides:
                pg = out_doc.new_page(width=sheet_w, height=sheet_h)
                drawn_slots = []
                for sl in slots:
                    _place_booklet_half(pg, src_doc, pair[0], True, sl, sheet_w, sheet_h, scale, align_mode, rot_deg)
                    _place_booklet_half(pg, src_doc, pair[1], False, sl, sheet_w, sheet_h, scale, align_mode, rot_deg)
                    if rot_deg == 180:
                        drawn_slots.append((sheet_w - sl[2], sheet_h - sl[3], sheet_w - sl[0], sheet_h - sl[1]))
                    else:
                        drawn_slots.append(sl)
                if add_crops and drawn_slots:
                    draw_crop_marks(
                        pg,
                        drawn_slots,
                        length_pt=crop_len_pt,
                        offset_pt=crop_off_pt,
                        line_width_pt=crop_w_pt,
                        style=crop_style,
                    )
                if add_folds and drawn_slots:
                    draw_fold_marks(
                        pg,
                        drawn_slots,
                        length_pt=min(crop_len_pt, 14.0),
                        offset_pt=crop_off_pt,
                        line_width_pt=crop_w_pt,
                    )
            return out_doc.tobytes(garbage=3, deflate=True)

        sheets = meta["sheets"]
        if fb_mode == "interleave_flip_backs":
            seq = []
            for s in sheets:
                seq.append((s["front"], 0))
                seq.append((s["back"], 180))
            return [("كتيب_وجه_وقفا_مقلوب.pdf", build_doc(seq))], meta

        if fb_mode == "fronts_then_backs_normal":
            seq = [(s["front"], 0) for s in sheets] + [(s["back"], 0) for s in sheets]
            return [("كتيب_الوجوه_ثم_الظهور.pdf", build_doc(seq))], meta

        if fb_mode == "fronts_then_backs_reverse":
            seq = [(s["front"], 0) for s in sheets] + [(s["back"], 0) for s in reversed(sheets)]
            return [("كتيب_الوجوه_ثم_الظهور_معكوس.pdf", build_doc(seq))], meta

        if fb_mode in ("two_docs_normal", "two_docs_reverse"):
            fronts = [(s["front"], 0) for s in sheets]
            backs_src = list(reversed(sheets)) if fb_mode == "two_docs_reverse" else sheets
            backs = [(s["back"], 0) for s in backs_src]
            return [
                ("كتيب_الوجوه.pdf", build_doc(fronts)),
                ("كتيب_الظهور.pdf", build_doc(backs)),
            ], meta

        # Default: interleave_normal
        seq = []
        for s in sheets:
            seq.append((s["front"], 0))
            seq.append((s["back"], 0))
        return [("كتيب.pdf", build_doc(seq))], meta


# ---------------------------------------------------------------------------
# 2 & 3. Step & Repeat + Make N-Up Shared Grid Solver & Renderer
# ---------------------------------------------------------------------------

def _normalize_item_rotate(cfg: Dict) -> int:
    raw = cfg.get("item_rotate")
    if raw is None:
        return 90 if cfg.get("rotate_item_90") else 0
    try:
        snapped = int(round(float(raw) / 90.0) * 90) % 360
    except (TypeError, ValueError):
        return 0
    return snapped if snapped in (0, 90, 180, 270) else 0


def _resolve_grid_sheet_and_margins(
    item_w: float, item_h: float, cfg: Dict, repeat_count: int = 0
) -> Tuple[float, float, float, float, float, float, float, float]:
    raw_sw = cfg.get("sheet_w_pt")
    raw_sh = cfg.get("sheet_h_pt")
    if (raw_sw is not None and float(raw_sw) <= 10.0) or (raw_sh is not None and float(raw_sh) <= 10.0):
        raise ValueError("أبعاد الشيت يجب أن تكون أكبر من صفر.")
    base_w = float(raw_sw if raw_sw is not None else (33.0 * PT_PER_CM))
    base_h = float(raw_sh if raw_sh is not None else (48.7 * PT_PER_CM))
    short_s, long_s = min(base_w, base_h), max(base_w, base_h)

    use_margins = bool(cfg.get("use_margins", True))
    if use_margins:
        if cfg.get("advanced_margins"):
            m_top = max(0.0, float(cfg.get("margin_top_pt", 0.0)))
            m_bot = max(0.0, float(cfg.get("margin_bottom_pt", 0.0)))
            m_left = max(0.0, float(cfg.get("margin_left_pt", 0.0)))
            m_right = max(0.0, float(cfg.get("margin_right_pt", 0.0)))
            gap_h = max(0.0, float(cfg.get("gap_h_pt", cfg.get("gap_pt", 0.0))))
            gap_v = max(0.0, float(cfg.get("gap_v_pt", cfg.get("gap_pt", 0.0))))
        else:
            edge = max(0.0, float(cfg.get("edge_margin_pt", 0.0)))
            m_top = m_bot = m_left = m_right = edge
            g = max(0.0, float(cfg.get("gap_pt", 0.0)))
            gap_h = gap_v = g
    else:
        m_top = m_bot = m_left = m_right = 0.0
        gap_h = gap_v = 0.0

    orient = (cfg.get("orientation") or "wide").strip().lower()
    max_cols_req = max(0, int(cfg.get("max_cols") or 0))
    max_rows_req = max(0, int(cfg.get("max_rows") or 0))
    allow_scale = bool(cfg.get("allow_scale", False))

    if orient == "tall":
        return short_s, long_s, m_top, m_bot, m_left, m_right, gap_h, gap_v
    if orient == "wide":
        return long_s, short_s, m_top, m_bot, m_left, m_right, gap_h, gap_v

    # "best_fit": compare tall vs wide capacity (or single-piece fit ratio when repeat_count == 1)
    def eval_orient(sw: float, sh: float):
        aw = max(1.0, sw - m_left - m_right)
        ah = max(1.0, sh - m_top - m_bot)
        if repeat_count == 1:
            ratio = min(aw / max(1.0, item_w), ah / max(1.0, item_h))
            fits = 1 if (allow_scale or ratio >= 1.0 - 1e-4) else 0
            return (fits, ratio, sw, sh)
        if allow_scale:
            c = max_cols_req if max_cols_req > 0 else max(1, int(math.floor((aw + gap_h + 1e-4) / max(1.0, item_w + gap_h))))
            r = max_rows_req if max_rows_req > 0 else max(1, int(math.floor((ah + gap_v + 1e-4) / max(1.0, item_h + gap_v))))
            sc = min((aw - (c - 1) * gap_h) / max(1.0, c * item_w), (ah - (r - 1) * gap_v) / max(1.0, r * item_h))
            return (c * r, sc, sw, sh)
        c_fit = max(0, int(math.floor((aw + gap_h + 1e-4) / max(1.0, item_w + gap_h))))
        r_fit = max(0, int(math.floor((ah + gap_v + 1e-4) / max(1.0, item_h + gap_v))))
        if max_cols_req > 0:
            c_fit = min(c_fit, max_cols_req)
        if max_rows_req > 0:
            r_fit = min(r_fit, max_rows_req)
        return (c_fit * r_fit, 1.0, sw, sh)

    t_res = eval_orient(short_s, long_s)
    w_res = eval_orient(long_s, short_s)
    chosen = w_res if (w_res[0], w_res[1]) >= (t_res[0], t_res[1]) else t_res
    return chosen[2], chosen[3], m_top, m_bot, m_left, m_right, gap_h, gap_v


def compute_grid_layout(pdf_bytes: bytes, mode: str = "step_repeat", opts: Optional[Dict] = None) -> Dict:
    """Compute exact Step & Repeat or Make N-Up sheet layout for live preview & vector generation."""
    cfg = opts or {}
    gmode = "n_up" if (mode or "").strip().lower() == "n_up" else "step_repeat"

    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        n_pages = len(doc)
        if n_pages == 0:
            raise ValueError("المستند فارغ.")
        page_boxes = []
        for idx in range(n_pages):
            tb, *_ = _clip_for_placement(doc[idx], allow_bleed=False)
            page_boxes.append((float(tb.width), float(tb.height)))

    ref_w = max(w for w, _ in page_boxes)
    ref_h = max(h for _, h in page_boxes)

    item_rotate = _normalize_item_rotate(cfg)
    rotate_item_90 = item_rotate in (90, 270)
    if rotate_item_90:
        eff_item_w, eff_item_h = ref_h, ref_w
    else:
        eff_item_w, eff_item_h = ref_w, ref_h

    repeat_count = 0
    if gmode == "step_repeat":
        try:
            repeat_count = max(0, int(cfg.get("repeat_count") or 0))
        except (TypeError, ValueError):
            repeat_count = 0

    sw, sh, m_top, m_bot, m_left, m_right, gap_h, gap_v = _resolve_grid_sheet_and_margins(
        eff_item_w, eff_item_h, cfg, repeat_count=repeat_count
    )
    avail_w = max(1.0, sw - m_left - m_right)
    avail_h = max(1.0, sh - m_top - m_bot)

    allow_scale = bool(cfg.get("allow_scale", False))
    max_cols_req = max(0, int(cfg.get("max_cols") or 0))
    max_rows_req = max(0, int(cfg.get("max_rows") or 0))
    flow = (cfg.get("flow") or "center").strip().lower()

    if allow_scale:
        if gmode == "step_repeat" and repeat_count > 0:
            max_c_lim = max_cols_req if max_cols_req > 0 else repeat_count
            max_r_lim = max_rows_req if max_rows_req > 0 else repeat_count
            target_count = min(repeat_count, max_c_lim * max_r_lim)
            best_choice = None
            for cand_c in range(1, min(max_c_lim, target_count) + 1):
                cand_r = math.ceil(target_count / cand_c)
                if cand_r > max_r_lim:
                    continue
                cmw = max(1.0, (avail_w - max(0, cand_c - 1) * gap_h) / cand_c)
                cmh = max(1.0, (avail_h - max(0, cand_r - 1) * gap_v) / cand_r)
                cand_sc = min(cmw / max(1.0, eff_item_w), cmh / max(1.0, eff_item_h))
                key = (cand_sc, -(cand_c * cand_r - target_count))
                if best_choice is None or key > best_choice[0]:
                    best_choice = (key, cand_c, cand_r, cand_sc)
            _, cols, rows, scale = best_choice
            cap_total = target_count
        else:
            cols = max_cols_req if max_cols_req > 0 else max(1, int(math.floor((avail_w + gap_h + 1e-4) / max(1.0, eff_item_w + gap_h))))
            rows = max_rows_req if max_rows_req > 0 else max(1, int(math.floor((avail_h + gap_v + 1e-4) / max(1.0, eff_item_h + gap_v))))
            cell_max_w = max(1.0, (avail_w - max(0, cols - 1) * gap_h) / cols)
            cell_max_h = max(1.0, (avail_h - max(0, rows - 1) * gap_v) / rows)
            scale = min(cell_max_w / max(1.0, eff_item_w), cell_max_h / max(1.0, eff_item_h))
            cap_total = cols * rows
            target_count = cap_total
        cell_w = eff_item_w * scale
        cell_h = eff_item_h * scale
    else:
        scale = 1.0
        cols_fit = int(math.floor((avail_w + gap_h + 1e-4) / max(1.0, eff_item_w + gap_h)))
        rows_fit = int(math.floor((avail_h + gap_v + 1e-4) / max(1.0, eff_item_h + gap_v)))
        cap_cols = max(0, cols_fit if max_cols_req == 0 else min(cols_fit, max_cols_req))
        cap_rows = max(0, rows_fit if max_rows_req == 0 else min(rows_fit, max_rows_req))
        if cap_cols == 0 or cap_rows == 0:
            raise ValueError("مقاس الشيت المختار أصغر من مقاس الصفحة الحالية بدون تصغير (Scale).")
        cap_total = cap_cols * cap_rows
        if gmode == "step_repeat" and repeat_count > 0:
            target_count = min(repeat_count, cap_total)
            if flow == "top_to_bottom":
                rows = min(cap_rows, target_count)
                cols = min(cap_cols, math.ceil(target_count / rows))
            else:
                cols = min(cap_cols, target_count)
                rows = min(cap_rows, math.ceil(target_count / cols))
        else:
            cols, rows = cap_cols, cap_rows
            target_count = cap_total
        cell_w = eff_item_w
        cell_h = eff_item_h

    if cols == 0 or rows == 0:
        raise ValueError("مقاس الشيت المختار أصغر من مقاس الصفحة الحالية بدون تصغير (Scale).")

    grid_w = cols * cell_w + max(0, cols - 1) * gap_h
    grid_h = rows * cell_h + max(0, rows - 1) * gap_v

    align = (cfg.get("align") or "center").strip().lower()
    if align in ("top_left", "bottom_left"):
        gx0 = m_left
    elif align in ("top_right", "bottom_right"):
        gx0 = m_left + max(0.0, avail_w - grid_w)
    else:
        gx0 = m_left + (avail_w - grid_w) / 2.0

    if align in ("top_left", "top_right"):
        gy0 = m_top
    elif align in ("bottom_left", "bottom_right"):
        gy0 = m_top + max(0.0, avail_h - grid_h)
    else:
        gy0 = m_top + (avail_h - grid_h) / 2.0

    trim_unused = bool(cfg.get("trim_unused", False))
    scope_indices: List[int] = []
    if gmode == "n_up":
        scope_indices = resolve_page_indices(
            n_pages,
            scope=cfg.get("scope", "all"),
            current_page=int(cfg.get("current_page", 1)),
            start_page=int(cfg.get("start_page", 1)),
            end_page=cfg.get("end_page"),
            subset=cfg.get("subset", "all"),
            custom_expr=cfg.get("custom_expr"),
        )
        if not scope_indices:
            scope_indices = list(range(n_pages))

    max_sheet_items = target_count if gmode == "step_repeat" else min(len(scope_indices), cols * rows)
    if flow == "center" and max_sheet_items > 0:
        eff_cols = min(cols, max_sheet_items)
        eff_rows = math.ceil(max_sheet_items / eff_cols)
        trim_grid_w = eff_cols * cell_w + max(0, eff_cols - 1) * gap_h
        trim_grid_h = eff_rows * cell_h + max(0, eff_rows - 1) * gap_v
    else:
        trim_grid_w = grid_w
        trim_grid_h = grid_h

    if trim_unused:
        out_sw = trim_grid_w + m_left + m_right
        out_sh = trim_grid_h + m_top + m_bot
        gx0 = m_left
        gy0 = m_top
    else:
        out_sw = sw
        out_sh = sh

    def build_centered_coords(item_count: int) -> List[Tuple[int, int, float, float]]:
        n_items = max(0, min(cols * rows, item_count))
        if n_items == 0:
            return []
        used_rows = math.ceil(n_items / cols)
        used_h = used_rows * cell_h + max(0, used_rows - 1) * gap_v
        if trim_unused:
            s_gy0 = m_top
        elif align in ("top_left", "top_right"):
            s_gy0 = m_top
        elif align in ("bottom_left", "bottom_right"):
            s_gy0 = m_top + max(0.0, avail_h - used_h)
        else:
            s_gy0 = m_top + (avail_h - used_h) / 2.0

        out_coords: List[Tuple[int, int, float, float]] = []
        placed = 0
        for r in range(used_rows):
            row_n = min(cols, n_items - placed)
            row_w = row_n * cell_w + max(0, row_n - 1) * gap_h
            if trim_unused:
                row_gx0 = m_left + (trim_grid_w - row_w) / 2.0
            elif align in ("top_left", "bottom_left"):
                row_gx0 = m_left
            elif align in ("top_right", "bottom_right"):
                row_gx0 = m_left + max(0.0, avail_w - row_w)
            else:
                row_gx0 = m_left + (avail_w - row_w) / 2.0
            for c_vis in range(row_n - 1, -1, -1):
                out_coords.append((r, c_vis, row_gx0 + c_vis * (cell_w + gap_h), s_gy0 + r * (cell_h + gap_v)))
                placed += 1
        return out_coords

    def build_slot_coords(is_back_sheet: bool = False) -> List[Tuple[int, int, float, float]]:
        slots = []
        if flow == "top_to_bottom":
            for c in range(cols):
                for r in range(rows):
                    slots.append((r, c))
        else:
            for r in range(rows):
                col_seq = range(cols - 1, -1, -1) if flow == "rtl_rows" else range(cols)
                if is_back_sheet and flow == "duplex_mirror":
                    col_seq = list(reversed(list(col_seq)))
                for c in col_seq:
                    slots.append((r, c))
        return [(r, c, gx0 + c * (cell_w + gap_h), gy0 + r * (cell_h + gap_v)) for r, c in slots]

    pages_per_sheet = target_count if gmode == "step_repeat" else (cols * rows)
    sheets_out: List[Dict] = []

    if gmode == "step_repeat":
        for src_idx in range(n_pages):
            coords = build_centered_coords(target_count) if flow == "center" else build_slot_coords(False)[:target_count]
            cells = [
                {
                    "row": r,
                    "col": c,
                    "src_page": src_idx + 1,
                    "rect": [round(x, 3), round(y, 3), round(x + cell_w, 3), round(y + cell_h, 3)],
                }
                for (r, c, x, y) in coords
            ]
            sheets_out.append({"sheet": src_idx + 1, "cells": cells})
    else:
        num_sheets = max(1, math.ceil(len(scope_indices) / pages_per_sheet))

        for s_i in range(num_sheets):
            if flow == "center":
                start_i = s_i * pages_per_sheet
                chunk = scope_indices[start_i : start_i + pages_per_sheet]
                coords = build_centered_coords(len(chunk))
                cells = [
                    {
                        "row": r,
                        "col": c,
                        "src_page": chunk[slot_i] + 1,
                        "rect": [round(x, 3), round(y, 3), round(x + cell_w, 3), round(y + cell_h, 3)],
                    }
                    for slot_i, (r, c, x, y) in enumerate(coords)
                ]
            else:
                coords = build_slot_coords(is_back_sheet=(s_i % 2 == 1))
                cells = []
                for slot_i, (r, c, x, y) in enumerate(coords):
                    if flow == "cut_and_stack":
                        src_pos = slot_i * num_sheets + s_i
                    else:
                        src_pos = s_i * pages_per_sheet + slot_i
                    if src_pos >= len(scope_indices):
                        continue
                    src_idx = scope_indices[src_pos]
                    cells.append({
                        "row": r,
                        "col": c,
                        "src_page": src_idx + 1,
                        "rect": [round(x, 3), round(y, 3), round(x + cell_w, 3), round(y + cell_h, 3)],
                    })
            if cells:
                sheets_out.append({"sheet": s_i + 1, "cells": cells})

    total_placed = sum(len(s["cells"]) for s in sheets_out)
    if gmode == "step_repeat" and pages_per_sheet == 1:
        layout_label = "حبة واحدة (1×1)"
    elif len(sheets_out) == 1:
        layout_label = f"شيت واحد ({cols}×{rows})"
    else:
        layout_label = f"{cols} أعمدة × {rows} صفوف"
    return {
        "mode": gmode,
        "sheet_w_pt": round(out_sw, 3),
        "sheet_h_pt": round(out_sh, 3),
        "sheet_w_cm": round(out_sw / PT_PER_CM, 2),
        "sheet_h_cm": round(out_sh / PT_PER_CM, 2),
        "cols": cols,
        "rows": rows,
        "pages_per_sheet": pages_per_sheet,
        "capacity_per_sheet": cap_total,
        "repeat_count": repeat_count,
        "total_placed": total_placed,
        "total_sheets": len(sheets_out),
        "scale_pct": round(scale * 100.0, 1),
        "item_rotate": item_rotate,
        "rotate_item_90": rotate_item_90,
        "cell_w_pt": round(cell_w, 3),
        "cell_h_pt": round(cell_h, 3),
        "gap_h_pt": round(gap_h, 3),
        "gap_v_pt": round(gap_v, 3),
        "margins_pt": {"top": m_top, "bottom": m_bot, "left": m_left, "right": m_right},
        "layout_label": layout_label,
        "original_pages": n_pages,
        "sheets": sheets_out,
    }


def _render_grid_pdf(pdf_bytes: bytes, layout: Dict, opts: Dict) -> bytes:
    gap_h = float(layout["gap_h_pt"])
    gap_v = float(layout["gap_v_pt"])
    m = layout["margins_pt"]
    sw = float(layout["sheet_w_pt"])
    sh = float(layout["sheet_h_pt"])
    cols = int(layout["cols"])
    rows = int(layout["rows"])
    item_rotate = int(layout.get("item_rotate", 90 if layout.get("rotate_item_90") else 0)) % 360
    # PyMuPDF show_pdf_page rotates CCW, whereas item_rotate is visual CW matching Canvas ctx.rotate
    pymupdf_rot = (-item_rotate) % 360

    add_crops = bool(opts.get("add_crop_marks", False))
    add_frames = bool(opts.get("add_frames", False))
    crop_len_pt = float(opts.get("crop_length_pt") or (8.0 * PT_PER_MM))
    crop_off_pt = float(opts.get("crop_offset_pt") or (1.5 * PT_PER_MM))
    crop_w_pt = float(opts.get("crop_width_pt") or 0.5)
    crop_style = opts.get("crop_style") or "manual_extended"

    out_doc = pymupdf.open()
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as src_doc:
        for s_info in layout["sheets"]:
            out_pg = out_doc.new_page(width=sw, height=sh)
            cell_rects: List[Tuple[float, float, float, float]] = []
            row_max_col: Dict[int, int] = {}
            sheet_max_row = 0
            for c_item in s_info["cells"]:
                rr_i = int(c_item["row"])
                cc_i = int(c_item["col"])
                if rr_i > sheet_max_row:
                    sheet_max_row = rr_i
                if cc_i > row_max_col.get(rr_i, -1):
                    row_max_col[rr_i] = cc_i
            for cell in s_info["cells"]:
                src_idx = int(cell["src_page"]) - 1
                src_pg = src_doc[src_idx]
                x0, y0, x1, y1 = [float(v) for v in cell["rect"]]
                r_idx = int(cell["row"])
                c_idx = int(cell["col"])
                cell_rects.append((x0, y0, x1, y1))

                trim_rect, bl, bt, br, bb = _clip_for_placement(src_pg, allow_bleed=True)
                cw = x1 - x0
                ch = y1 - y0
                if item_rotate in (90, 270):
                    eff_sc = min(cw / max(1.0, float(trim_rect.height)), ch / max(1.0, float(trim_rect.width)))
                else:
                    eff_sc = min(cw / max(1.0, float(trim_rect.width)), ch / max(1.0, float(trim_rect.height)))

                room_l = max(m["left"], x0) if c_idx == 0 else gap_h / 2.0
                room_r = max(m["right"], sw - x1) if c_idx >= row_max_col.get(r_idx, cols - 1) else gap_h / 2.0
                room_t = max(m["top"], y0) if r_idx == 0 else gap_v / 2.0
                room_b = max(m["bottom"], sh - y1) if r_idx >= sheet_max_row else gap_v / 2.0
                inv_sc = 1.0 / max(1e-4, eff_sc)

                if item_rotate == 90:
                    eb_b = min(bb, room_l * inv_sc)
                    eb_l = min(bl, room_t * inv_sc)
                    eb_t = min(bt, room_r * inv_sc)
                    eb_r = min(br, room_b * inv_sc)
                    dest_r = pymupdf.Rect(x0 - eb_b * eff_sc, y0 - eb_l * eff_sc, x1 + eb_t * eff_sc, y1 + eb_r * eff_sc)
                elif item_rotate == 180:
                    eb_r = min(br, room_l * inv_sc)
                    eb_b = min(bb, room_t * inv_sc)
                    eb_l = min(bl, room_r * inv_sc)
                    eb_t = min(bt, room_b * inv_sc)
                    dest_r = pymupdf.Rect(x0 - eb_r * eff_sc, y0 - eb_b * eff_sc, x1 + eb_l * eff_sc, y1 + eb_t * eff_sc)
                elif item_rotate == 270:
                    eb_t = min(bt, room_l * inv_sc)
                    eb_r = min(br, room_t * inv_sc)
                    eb_b = min(bb, room_r * inv_sc)
                    eb_l = min(bl, room_b * inv_sc)
                    dest_r = pymupdf.Rect(x0 - eb_t * eff_sc, y0 - eb_r * eff_sc, x1 + eb_b * eff_sc, y1 + eb_l * eff_sc)
                else:
                    eb_l = min(bl, room_l * inv_sc)
                    eb_t = min(bt, room_t * inv_sc)
                    eb_r = min(br, room_r * inv_sc)
                    eb_b = min(bb, room_b * inv_sc)
                    dest_r = pymupdf.Rect(x0 - eb_l * eff_sc, y0 - eb_t * eff_sc, x1 + eb_r * eff_sc, y1 + eb_b * eff_sc)
                clip_r = pymupdf.Rect(trim_rect.x0 - eb_l, trim_rect.y0 - eb_t, trim_rect.x1 + eb_r, trim_rect.y1 + eb_b)

                out_pg.show_pdf_page(dest_r, src_doc, src_idx, clip=clip_r, rotate=pymupdf_rot)

            if add_frames and cell_rects:
                draw_page_frames(out_pg, cell_rects, line_width_pt=0.45)
            if add_crops and cell_rects:
                draw_crop_marks(
                    out_pg,
                    cell_rects,
                    length_pt=crop_len_pt,
                    offset_pt=crop_off_pt,
                    line_width_pt=crop_w_pt,
                    style=crop_style,
                )

    return out_doc.tobytes(garbage=3, deflate=True)


def step_and_repeat(pdf_bytes: bytes, opts: Optional[Dict] = None) -> Tuple[bytes, Dict]:
    """Perform Step & Repeat tiling onto sheets (vector lossless)."""
    cfg = opts or {}
    layout = compute_grid_layout(pdf_bytes, mode="step_repeat", opts=cfg)
    out_bytes = _render_grid_pdf(pdf_bytes, layout, cfg)
    return out_bytes, layout


def make_n_up(pdf_bytes: bytes, opts: Optional[Dict] = None) -> Tuple[bytes, Dict]:
    """Perform Make N-Up imposition across sheets (vector lossless)."""
    cfg = opts or {}
    layout = compute_grid_layout(pdf_bytes, mode="n_up", opts=cfg)
    out_bytes = _render_grid_pdf(pdf_bytes, layout, cfg)
    return out_bytes, layout


# ---------------------------------------------------------------------------
# 4. Trim & Shift / Creep
# ---------------------------------------------------------------------------

def _suggest_creep_pt(paper_gsm: float, total_pages: int) -> float:
    folded_sheets = max(1, math.ceil(max(1, total_pages) / 4))
    caliper_mm = max(0.05, float(paper_gsm or 100.0) * 0.00105)
    total_mm = max(0.0, (folded_sheets - 1) * caliper_mm * 0.85)
    return total_mm * PT_PER_MM


def compute_trim_shift_preview(pdf_bytes: bytes, opts: Optional[Dict] = None) -> Dict:
    """Calculate new page dimensions and content shift offsets per selected page."""
    cfg = opts or {}
    trim_mode = (cfg.get("trim_mode") or "unchanged").strip().lower()
    edge = (cfg.get("edge") or "bottom").strip().lower()
    amount_pt = max(0.0, float(cfg.get("amount_pt") or 0.0))
    shift_mode = (cfg.get("shift_mode") or "none").strip().lower()

    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        n_pages = len(doc)
        if n_pages == 0:
            raise ValueError("المستند فارغ.")
        indices = resolve_page_indices(
            n_pages,
            scope=cfg.get("scope", "all"),
            current_page=int(cfg.get("current_page", 1)),
            start_page=int(cfg.get("start_page", 1)),
            end_page=cfg.get("end_page"),
            subset=cfg.get("subset", "all"),
            custom_expr=cfg.get("custom_expr"),
        )
        index_set = set(indices)
        cur_idx = max(0, min(n_pages - 1, int(cfg.get("current_page", 1)) - 1))

        first_r = doc[cur_idx].rect
        target_w = float(cfg.get("target_w_pt") or first_r.width)
        target_h = float(cfg.get("target_h_pt") or first_r.height)

        # Compute deltas for preview page (`cur_idx`, or first affected page)
        ref_idx = cur_idx if cur_idx in index_set else (indices[0] if indices else cur_idx)
        r = doc[ref_idx].rect
        orig_w, orig_h = float(r.width), float(r.height)

    d_top = d_bot = d_left = d_right = 0.0
    if trim_mode == "crop":
        if edge == "top":
            d_top = -amount_pt
        elif edge == "bottom":
            d_bot = -amount_pt
        elif edge == "left":
            d_left = -amount_pt
        elif edge == "right":
            d_right = -amount_pt
        else:
            d_top = d_bot = d_left = d_right = -amount_pt
    elif trim_mode == "add_space":
        if edge == "top":
            d_top = amount_pt
        elif edge == "bottom":
            d_bot = amount_pt
        elif edge == "left":
            d_left = amount_pt
        elif edge == "right":
            d_right = amount_pt
        else:
            d_top = d_bot = d_left = d_right = amount_pt
    elif trim_mode == "make_same_size":
        dw = target_w - orig_w
        dh = target_h - orig_h
        d_left = dw / 2.0
        d_right = dw / 2.0
        d_top = dh / 2.0
        d_bot = dh / 2.0

    new_w = max(8.0, orig_w + d_left + d_right)
    new_h = max(8.0, orig_h + d_top + d_bot)

    dx_shift = 0.0
    dy_shift = 0.0
    if shift_mode == "fixed":
        dx_shift = float(cfg.get("shift_dx_pt") or 0.0)
        dy_shift = float(cfg.get("shift_dy_pt") or 0.0)
    elif shift_mode == "variable":
        dx_shift = float(cfg.get("var_start_dx_pt") or 0.0)
        dy_shift = float(cfg.get("var_start_dy_pt") or 0.0)
    elif shift_mode == "creep":
        total_creep = float(cfg.get("creep_total_pt") or 0.0)
        if total_creep <= 0 and cfg.get("paper_gsm"):
            total_creep = _suggest_creep_pt(float(cfg["paper_gsm"]), n_pages)
        dx_shift = round(total_creep * 0.5, 2)

    return {
        "affected_count": len(indices),
        "total_pages": n_pages,
        "preview_page": ref_idx + 1,
        "orig_w_pt": round(orig_w, 2),
        "orig_h_pt": round(orig_h, 2),
        "new_w_pt": round(new_w, 2),
        "new_h_pt": round(new_h, 2),
        "orig_w_cm": round(orig_w / PT_PER_CM, 2),
        "orig_h_cm": round(orig_h / PT_PER_CM, 2),
        "new_w_cm": round(new_w / PT_PER_CM, 2),
        "new_h_cm": round(new_h / PT_PER_CM, 2),
        "d_top_pt": round(d_top, 2),
        "d_bottom_pt": round(d_bot, 2),
        "d_left_pt": round(d_left, 2),
        "d_right_pt": round(d_right, 2),
        "shift_dx_pt": round(dx_shift, 2),
        "shift_dy_pt": round(dy_shift, 2),
        "suggested_creep_mm": round(_suggest_creep_pt(float(cfg.get("paper_gsm") or 100.0), n_pages) / PT_PER_MM, 2),
    }


def trim_and_shift(pdf_bytes: bytes, opts: Optional[Dict] = None) -> Tuple[bytes, Dict]:
    """Crop, pad space, normalize page sizes, and/or shift contents (fixed/variable/creep)."""
    cfg = opts or {}
    trim_mode = (cfg.get("trim_mode") or "unchanged").strip().lower()
    edge = (cfg.get("edge") or "bottom").strip().lower()
    amount_pt = max(0.0, float(cfg.get("amount_pt") or 0.0))
    shift_mode = (cfg.get("shift_mode") or "none").strip().lower()

    out_doc = pymupdf.open()
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as src_doc:
        n_pages = len(src_doc)
        if n_pages == 0:
            raise ValueError("المستند فارغ.")
        indices = resolve_page_indices(
            n_pages,
            scope=cfg.get("scope", "all"),
            current_page=int(cfg.get("current_page", 1)),
            start_page=int(cfg.get("start_page", 1)),
            end_page=cfg.get("end_page"),
            subset=cfg.get("subset", "all"),
            custom_expr=cfg.get("custom_expr"),
        )
        index_set = set(indices)
        cur_idx = max(0, min(n_pages - 1, int(cfg.get("current_page", 1)) - 1))
        first_r = src_doc[cur_idx].rect
        target_w = float(cfg.get("target_w_pt") or first_r.width)
        target_h = float(cfg.get("target_h_pt") or first_r.height)

        total_creep = float(cfg.get("creep_total_pt") or 0.0)
        if shift_mode == "creep" and total_creep <= 0 and cfg.get("paper_gsm"):
            total_creep = _suggest_creep_pt(float(cfg["paper_gsm"]), n_pages)
        creep_dir = (cfg.get("reading_dir") or "rtl").strip().lower()

        pos_in_sel = {idx: pos for pos, idx in enumerate(indices)}
        sel_denom = max(1, len(indices) - 1)

        for idx in range(n_pages):
            if idx not in index_set:
                out_doc.insert_pdf(src_doc, from_page=idx, to_page=idx)
                continue

            _normalize_page_rotation(src_doc[idx])
            sr = src_doc[idx].rect
            ow, oh = float(sr.width), float(sr.height)

            d_top = d_bot = d_left = d_right = 0.0
            if trim_mode == "crop":
                if edge == "top":
                    d_top = -amount_pt
                elif edge == "bottom":
                    d_bot = -amount_pt
                elif edge == "left":
                    d_left = -amount_pt
                elif edge == "right":
                    d_right = -amount_pt
                else:
                    d_top = d_bot = d_left = d_right = -amount_pt
            elif trim_mode == "add_space":
                if edge == "top":
                    d_top = amount_pt
                elif edge == "bottom":
                    d_bot = amount_pt
                elif edge == "left":
                    d_left = amount_pt
                elif edge == "right":
                    d_right = amount_pt
                else:
                    d_top = d_bot = d_left = d_right = amount_pt
            elif trim_mode == "make_same_size":
                d_left = d_right = (target_w - ow) / 2.0
                d_top = d_bot = (target_h - oh) / 2.0

            nw = max(8.0, ow + d_left + d_right)
            nh = max(8.0, oh + d_top + d_bot)

            # Shift in user coords: +dx right, +dy up (so y_down subtracts dy)
            sx = 0.0
            sy = 0.0
            if shift_mode == "fixed":
                sx = float(cfg.get("shift_dx_pt") or 0.0)
                sy = float(cfg.get("shift_dy_pt") or 0.0)
            elif shift_mode == "variable":
                t = float(pos_in_sel[idx]) / float(sel_denom) if len(indices) > 1 else 0.0
                x0s = float(cfg.get("var_start_dx_pt") or 0.0)
                x1s = float(cfg.get("var_end_dx_pt") or 0.0)
                y0s = float(cfg.get("var_start_dy_pt") or 0.0)
                y1s = float(cfg.get("var_end_dy_pt") or 0.0)
                sx = x0s + (x1s - x0s) * t
                sy = y0s + (y1s - y0s) * t
            elif shift_mode == "creep":
                # Folded booklet saddle creep: outer sheets=0, innermost sheet=total_creep toward spine
                num_folded = max(1, math.ceil(n_pages / 4))
                fold_idx = min(idx, n_pages - 1 - idx) // 2
                frac = float(fold_idx) / float(max(1, num_folded - 1)) if num_folded > 1 else 0.0
                mag = total_creep * frac
                is_odd = ((idx + 1) % 2 == 1)
                if creep_dir == "rtl":
                    # RTL: odd pages have spine on right (+sx), even on left (-sx)
                    sx = mag if is_odd else -mag
                else:
                    sx = -mag if is_odd else mag

            out_pg = out_doc.new_page(width=nw, height=nh)
            # Notice top-left of original sits at (d_left + sx, d_top - sy) inside new page
            dest_r = pymupdf.Rect(
                d_left + sx,
                d_top - sy,
                d_left + sx + ow,
                d_top - sy + oh,
            )
            out_pg.show_pdf_page(dest_r, src_doc, idx, clip=sr)

    info = compute_trim_shift_preview(pdf_bytes, cfg)
    return out_doc.tobytes(garbage=3, deflate=True), info


# ---------------------------------------------------------------------------
# 5. Insert Pages (Blank or From File + At Intervals + LAST-1)
# ---------------------------------------------------------------------------

_IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff", ".gif"})


def is_image_filename(filename: str) -> bool:
    """Return True if `filename` has a supported raster image extension."""
    ext = os.path.splitext(str(filename or "").strip())[1].lower()
    return ext in _IMAGE_EXTENSIONS


def image_bytes_to_pdf_bytes(
    img_bytes: bytes,
    filename: str = "",
    target_page_rect: Optional[Tuple[float, float]] = None,
) -> Tuple[bytes, int]:
    """Convert raw image bytes (PNG/JPG/WEBP/BMP/GIF/multi-page TIFF) into crisp print-ready PDF bytes.

    - Applies EXIF orientation automatically so phone/WhatsApp images are never sideways.
    - When `target_page_rect=(w_pt, h_pt)` is given (adding into an open PDF), creates page(s) of that exact
      size and fits the image centered with aspect ratio preserved.
    - When `target_page_rect is None` (opening image directly as a new PDF), uses exact embedded DPI physical
      dimensions when valid (72..600 DPI, 20..1200 mm), otherwise fits longest edge cleanly to A4 (841.89 pt).
    Returns `(pdf_bytes, page_count)`.
    """
    import io
    from PIL import Image, ImageOps

    if not img_bytes:
        raise ValueError("ملف الصورة فارغ.")

    out_doc = pymupdf.open()
    try:
        with Image.open(io.BytesIO(img_bytes)) as im:
            n_frames = max(1, int(getattr(im, "n_frames", 1) or 1))
            orig_fmt = (im.format or "").upper()

            for frame_idx in range(n_frames):
                if n_frames > 1:
                    im.seek(frame_idx)
                frame = ImageOps.exif_transpose(im.copy())
                px_w, px_h = frame.size
                if px_w <= 0 or px_h <= 0:
                    continue

                # Determine page size in PDF points
                if target_page_rect and target_page_rect[0] >= 20.0 and target_page_rect[1] >= 20.0:
                    pg_w, pg_h = float(target_page_rect[0]), float(target_page_rect[1])
                else:
                    dpi_info = frame.info.get("dpi") or im.info.get("dpi")
                    pg_w = pg_h = 0.0
                    if isinstance(dpi_info, (tuple, list)) and len(dpi_info) >= 2:
                        try:
                            dx, dy = float(dpi_info[0]), float(dpi_info[1])
                            if 72.0 <= dx <= 600.0 and 72.0 <= dy <= 600.0:
                                cand_w = (px_w / dx) * 72.0
                                cand_h = (px_h / dy) * 72.0
                                if 56.0 <= min(cand_w, cand_h) and max(cand_w, cand_h) <= 3400.0:
                                    pg_w, pg_h = cand_w, cand_h
                        except Exception:
                            pg_w = pg_h = 0.0
                    if pg_w <= 0.0 or pg_h <= 0.0:
                        # Scale longest side to A4 long edge (297 mm = 841.89 pt) preserving exact aspect ratio
                        long_pt = 841.89
                        if px_w >= px_h:
                            pg_w = long_pt
                            pg_h = max(36.0, long_pt * (px_h / float(px_w)))
                        else:
                            pg_h = long_pt
                            pg_w = max(36.0, long_pt * (px_w / float(px_h)))

                # Encode image bytes safely (preserve original JPEG stream when untouched for zero quality loss)
                can_reuse_jpeg = (
                    n_frames == 1
                    and orig_fmt == "JPEG"
                    and frame.size == im.size
                    and (im.getexif().get(274, 1) == 1)
                    and frame.mode in ("RGB", "L", "CMYK")
                )
                if can_reuse_jpeg:
                    stream_bytes = img_bytes
                else:
                    buf = io.BytesIO()
                    if frame.mode in ("RGBA", "LA") or (frame.mode == "P" and "transparency" in frame.info):
                        rgba = frame.convert("RGBA")
                        bg = Image.new("RGB", rgba.size, (255, 255, 255))
                        bg.paste(rgba, mask=rgba.split()[-1])
                        bg.save(buf, format="PNG", optimize=False)
                    elif frame.mode == "CMYK":
                        frame.save(buf, format="JPEG", quality=95, subsampling=0)
                    else:
                        rgb = frame.convert("RGB") if frame.mode not in ("RGB", "L") else frame
                        if orig_fmt == "JPEG":
                            rgb.save(buf, format="JPEG", quality=95, subsampling=0)
                        else:
                            rgb.save(buf, format="PNG", optimize=False)
                    stream_bytes = buf.getvalue()

                pg = out_doc.new_page(width=pg_w, height=pg_h)
                # Fit image cleanly inside page rect with aspect ratio preserved and centered
                scale = min(pg_w / float(px_w), pg_h / float(px_h))
                dw = px_w * scale
                dh = px_h * scale
                x0 = (pg_w - dw) / 2.0
                y0 = (pg_h - dh) / 2.0
                pg.insert_image(pymupdf.Rect(x0, y0, x0 + dw, y0 + dh), stream=stream_bytes, keep_proportion=True)

        if len(out_doc) == 0:
            raise ValueError(f"تعذر قراءة الصورة: {filename or 'image'}")
        return out_doc.tobytes(garbage=0), len(out_doc)
    finally:
        out_doc.close()


def insert_pages(
    pdf_bytes: bytes, opts: Optional[Dict] = None, source_pdf_bytes: Optional[bytes] = None
) -> Tuple[bytes, Dict]:
    """Insert blank pages or pages from another PDF before/after/between pages."""
    cfg = opts or {}
    insert_type = (cfg.get("insert_type") or "blank").strip().lower()
    where = (cfg.get("where") or "after_current").strip().lower()
    if where == "end":
        where = "after_last"
    elif where == "start":
        where = "before_first"
    at_intervals = bool(cfg.get("at_intervals", False))
    interval_every = max(1, int(cfg.get("interval_every") or 1))
    count = max(1, min(500, int(cfg.get("count") or 1)))
    cur_page = max(1, int(cfg.get("current_page") or 1))

    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as main_doc:
        n_main = len(main_doc)
        if n_main == 0:
            raise ValueError("المستند فارغ.")
        cur_idx = min(n_main - 1, cur_page - 1)

        src_doc = None
        if insert_type == "from_file":
            if not source_pdf_bytes:
                raise ValueError("الرجاء اختيار ملف PDF مصدر لإدراج صفحاته.")
            src_doc = pymupdf.open(stream=source_pdf_bytes, filetype="pdf")
            if len(src_doc) == 0:
                src_doc.close()
                raise ValueError("ملف PDF المصدر لا يحتوي على صفحات.")
            src_range = str(cfg.get("source_range") or "").strip()
            src_indices = parse_range_list(src_range, len(src_doc)) if src_range else list(range(len(src_doc)))
            if not src_indices:
                src_indices = list(range(len(src_doc)))
        else:
            size_mode = (cfg.get("size_mode") or "same_as_current").strip().lower()
            if size_mode == "same_as_page":
                ref_p = max(1, min(n_main, resolve_single_page_expr(cfg.get("ref_page") or 1, n_main)))
                rr = main_doc[ref_p - 1].rect
                bw, bh = float(rr.width), float(rr.height)
            elif size_mode == "custom_sheet":
                raw_bw = cfg.get("sheet_w_pt")
                raw_bh = cfg.get("sheet_h_pt")
                bw = float(raw_bw if raw_bw is not None else main_doc[cur_idx].rect.width)
                bh = float(raw_bh if raw_bh is not None else main_doc[cur_idx].rect.height)
                if bw < 10.0 or bh < 10.0:
                    raise ValueError("أبعاد الصفحة الفارغة المخصصة يجب أن تكون أكبر من صفر.")
            else:
                rr = main_doc[cur_idx].rect
                bw, bh = float(rr.width), float(rr.height)
            src_indices = []

        def _contiguous_runs(idxs: List[int]) -> List[Tuple[int, int]]:
            if not idxs:
                return []
            runs: List[Tuple[int, int]] = []
            s = e = idxs[0]
            for v in idxs[1:]:
                if v == e + 1:
                    e = v
                else:
                    runs.append((s, e))
                    s = e = v
            runs.append((s, e))
            return runs

        def _insert_into(target_doc: pymupdf.Document, start_at: int) -> int:
            added = 0
            pos_cur = start_at
            if insert_type == "from_file" and src_doc is not None:
                reps = count if cfg.get("repeat_source", False) else 1
                runs = _contiguous_runs(src_indices)
                for _ in range(reps):
                    for r0, r1 in runs:
                        target_doc.insert_pdf(src_doc, from_page=r0, to_page=r1, start_at=pos_cur)
                        span = (r1 - r0) + 1
                        pos_cur += span
                        added += span
            else:
                for _ in range(count):
                    target_doc.new_page(pno=pos_cur, width=bw, height=bh)
                    pos_cur += 1
                    added += 1
            return added

        try:
            inserted_total = 0
            source_order: Optional[List[Optional[int]]] = None

            # Fast in-place insertion avoids copying all existing pages & duplicating shared PDF XObjects
            if where != "as_new_doc" and not at_intervals:
                if where == "before_first":
                    insert_at = 0
                elif where == "after_last":
                    insert_at = n_main
                elif where == "before_current":
                    insert_at = cur_idx
                elif where == "after_current":
                    insert_at = cur_idx + 1
                elif where == "after_page":
                    target_p = resolve_single_page_expr(cfg.get("after_page_expr") or 1, n_main)
                    insert_at = 0 if target_p <= 0 else min(n_main, target_p)
                else:
                    insert_at = cur_idx + 1

                inserted_total = _insert_into(main_doc, insert_at)
                out_bytes = main_doc.tobytes(garbage=0)
                out_count = len(main_doc)
                source_order = list(range(0, insert_at)) + [None] * inserted_total + list(range(insert_at, n_main))
                return out_bytes, {
                    "inserted_count": inserted_total,
                    "new_page_count": out_count,
                    "as_new_doc": False,
                    "source_order": source_order,
                }

            out_doc = pymupdf.open()
            try:
                if where == "as_new_doc":
                    inserted_total += _insert_into(out_doc, 0)
                else:
                    # at_intervals: copy main_doc in contiguous chunks between insertion points
                    source_order = []
                    is_before = where in ("before_current", "before_first")
                    idx = 0
                    while idx < n_main:
                        if is_before and (idx % interval_every == 0):
                            added = _insert_into(out_doc, len(out_doc))
                            inserted_total += added
                            source_order.extend([None] * added)
                        chunk_end = min(n_main - 1, idx + interval_every - 1)
                        out_doc.insert_pdf(main_doc, from_page=idx, to_page=chunk_end)
                        source_order.extend(range(idx, chunk_end + 1))
                        if (not is_before) and ((chunk_end + 1) % interval_every == 0):
                            added = _insert_into(out_doc, len(out_doc))
                            inserted_total += added
                            source_order.extend([None] * added)
                        idx = chunk_end + 1

                out_bytes = out_doc.tobytes(garbage=1)
                out_count = len(out_doc)
            finally:
                out_doc.close()

            meta_out: Dict = {
                "inserted_count": inserted_total,
                "new_page_count": out_count,
                "as_new_doc": (where == "as_new_doc"),
            }
            if source_order is not None:
                meta_out["source_order"] = source_order
            return out_bytes, meta_out
        finally:
            if src_doc is not None:
                src_doc.close()


# ---------------------------------------------------------------------------
# 6. Define / Remove Bleed Information (Real PDF TrimBox & BleedBox via pikepdf)
# ---------------------------------------------------------------------------

def _visual_rect_to_pdf_box(vis_rect: pymupdf.Rect, fitz_page: pymupdf.Page, media_h: float) -> List[float]:
    unrot = vis_rect * fitz_page.derotation_matrix
    return [
        round(float(unrot.x0), 3),
        round(media_h - float(unrot.y1), 3),
        round(float(unrot.x1), 3),
        round(media_h - float(unrot.y0), 3),
    ]


def define_bleed(pdf_bytes: bytes, opts: Optional[Dict] = None) -> Tuple[bytes, Dict]:
    """Write or clear real PDF TrimBox & BleedBox metadata cleanly via pikepdf + PyMuPDF."""
    cfg = opts or {}
    mode = (cfg.get("bleed_mode") or "fixed_all").strip().lower()
    outside = bool(cfg.get("bleed_outside_visible", False))
    fold_side = (cfg.get("fold_side") or "right").strip().lower()

    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as pm_doc:
        n_pages = len(pm_doc)
        if n_pages == 0:
            raise ValueError("المستند فارغ.")
        indices = resolve_page_indices(
            n_pages,
            scope=cfg.get("scope", "all"),
            current_page=int(cfg.get("current_page", 1)),
            start_page=int(cfg.get("start_page", 1)),
            end_page=cfg.get("end_page"),
            subset=cfg.get("subset", "all"),
            custom_expr=cfg.get("custom_expr"),
        )
        index_set = set(indices)

        import pikepdf

        pk = pikepdf.open(io.BytesIO(pdf_bytes))
        try:
            for idx in indices:
                pm_pg = pm_doc[idx]
                pk_pg = pk.pages[idx]
                mb = pm_pg.mediabox
                media_h = float(mb.y1)
                vr = pm_pg.rect
                vw, vh = float(vr.width), float(vr.height)

                # Need origin relative to CropBox top-left in visual coordinates
                rot_m = pm_pg.rotation_matrix
                v_cb = pm_pg.cropbox * rot_m
                ox, oy = float(v_cb.x0), float(v_cb.y0)

                def to_rot_space(rx0: float, ry0: float, rx1: float, ry1: float) -> pymupdf.Rect:
                    return pymupdf.Rect(rx0 + ox, ry0 + oy, rx1 + ox, ry1 + oy)

                if mode == "remove":
                    cb_arr = [float(x) for x in pk_pg.cropbox]
                    pk_pg.TrimBox = list(cb_arr)
                    pk_pg.BleedBox = list(cb_arr)
                    continue

                if mode == "from_crop_and_media":
                    pk_pg.TrimBox = [float(x) for x in pk_pg.cropbox]
                    pk_pg.BleedBox = [float(x) for x in pk_pg.mediabox]
                    continue

                if mode == "fixed_all":
                    amt = max(0.0, float(cfg.get("bleed_pt") or 0.0))
                    bt = bb = bl = br = amt
                elif mode == "three_except_fold":
                    amt = max(0.0, float(cfg.get("bleed_pt") or 0.0))
                    bt = bb = bl = br = amt
                    is_odd = ((idx + 1) % 2 == 1)
                    if fold_side == "right":
                        if is_odd:
                            br = 0.0
                        else:
                            bl = 0.0
                    else:
                        if is_odd:
                            bl = 0.0
                        else:
                            br = 0.0
                else:
                    # four_separate
                    bt = max(0.0, float(cfg.get("top_pt") or 0.0))
                    bb = max(0.0, float(cfg.get("bottom_pt") or 0.0))
                    bl = max(0.0, float(cfg.get("left_pt") or 0.0))
                    br = max(0.0, float(cfg.get("right_pt") or 0.0))

                if outside:
                    # TrimBox = current visible box; BleedBox expands outward; MediaBox & CropBox expand so bleed is visible
                    v_trim = to_rot_space(0.0, 0.0, vw, vh)
                    v_bleed = to_rot_space(-bl, -bt, vw + br, vh + bb)
                    tb_pdf = _visual_rect_to_pdf_box(v_trim, pm_pg, media_h)
                    bb_pdf = _visual_rect_to_pdf_box(v_bleed, pm_pg, media_h)
                    pk_pg.TrimBox = tb_pdf
                    pk_pg.BleedBox = bb_pdf
                    cur_mb = [float(x) for x in pk_pg.mediabox]
                    new_mb = [
                        min(cur_mb[0], bb_pdf[0]),
                        min(cur_mb[1], bb_pdf[1]),
                        max(cur_mb[2], bb_pdf[2]),
                        max(cur_mb[3], bb_pdf[3]),
                    ]
                    pk_pg.MediaBox = new_mb
                    pk_pg.CropBox = bb_pdf
                else:
                    # BleedBox = current visible box; TrimBox insets inward
                    if (bl + br) >= vw - 2.0 or (bt + bb) >= vh - 2.0:
                        raise ValueError("قيمة البليد أكبر من أبعاد الصفحة.")
                    v_bleed = to_rot_space(0.0, 0.0, vw, vh)
                    v_trim = to_rot_space(bl, bt, vw - br, vh - bb)
                    pk_pg.BleedBox = _visual_rect_to_pdf_box(v_bleed, pm_pg, media_h)
                    pk_pg.TrimBox = _visual_rect_to_pdf_box(v_trim, pm_pg, media_h)

            out_buf = io.BytesIO()
            pk.save(out_buf)
            return out_buf.getvalue(), {
                "affected_count": len(index_set),
                "affected_indices": sorted(index_set),
                "bleed_mode": mode,
            }
        finally:
            pk.close()


# ---------------------------------------------------------------------------
# 7. Page Tools (Duplicate, Move, Delete, Rotate)
# ---------------------------------------------------------------------------

def page_tools(pdf_bytes: bytes, opts: Optional[Dict] = None) -> Tuple[bytes, Dict]:
    """Run Duplicate (collate/uncollate), Move, Delete, or Rotate pages."""
    cfg = opts or {}
    action = (cfg.get("action") or "duplicate").strip().lower()

    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as src_doc:
        n_pages = len(src_doc)
        if n_pages == 0:
            raise ValueError("المستند فارغ.")
        indices = resolve_page_indices(
            n_pages,
            scope=cfg.get("scope", "all"),
            current_page=int(cfg.get("current_page", 1)),
            start_page=int(cfg.get("start_page", 1)),
            end_page=cfg.get("end_page"),
            subset=cfg.get("subset", "all"),
            custom_expr=cfg.get("custom_expr"),
        )
        if not indices and action not in ("reorder", "copy_to"):
            raise ValueError("لم يتم تحديد أي صفحات مطابقة للعملية.")

        new_order: Optional[List[int]] = None

        if action == "duplicate":
            copies = max(1, min(500, int(cfg.get("copies") or 2)))
            collate = bool(cfg.get("collate", True))
            index_set = set(indices)
            if collate and indices == list(range(n_pages)):
                new_order = list(range(n_pages)) * copies
            elif collate:
                ins_pos = max(indices) + 1
                new_order = list(range(ins_pos)) + list(indices) * (copies - 1) + list(range(ins_pos, n_pages))
            else:
                new_order = []
                for idx in range(n_pages):
                    rep = copies if idx in index_set else 1
                    new_order.extend([idx] * rep)

        elif action == "move":
            move_set = set(indices)
            pos_mode = (cfg.get("position") or "after").strip().lower()
            if pos_mode == "start":
                target_idx = 0
                pos_mode = "before"
            elif pos_mode == "end":
                target_idx = n_pages - 1
                pos_mode = "after"
            else:
                target_p = max(1, min(n_pages, resolve_single_page_expr(cfg.get("target_page") or 1, n_pages)))
                target_idx = target_p - 1

            new_order = []
            if target_idx in move_set:
                # Place relative to remaining items closest to target
                remaining = [i for i in range(n_pages) if i not in move_set]
                if not remaining:
                    new_order = list(range(n_pages))
                else:
                    ins = 0 if pos_mode == "before" else len(remaining)
                    new_order = remaining[:ins] + list(indices) + remaining[ins:]
            else:
                for i in range(n_pages):
                    if i in move_set:
                        continue
                    if i == target_idx and pos_mode == "before":
                        new_order.extend(indices)
                    new_order.append(i)
                    if i == target_idx and pos_mode == "after":
                        new_order.extend(indices)

        elif action == "reorder":
            order = [int(x) - 1 for x in (cfg.get("order") or []) if 1 <= int(x) <= n_pages]
            if len(order) != n_pages or len(set(order)) != n_pages:
                raise ValueError("ترتيب الصفحات غير مكتمل أو يحتوي على تكرار.")
            new_order = order

        elif action == "copy_to":
            raw_src_pages = cfg.get("src_pages")
            if isinstance(raw_src_pages, list) and raw_src_pages:
                src_idxs = [int(p) - 1 for p in raw_src_pages if 1 <= int(p) <= n_pages]
            else:
                src_p = max(1, min(n_pages, int(cfg.get("src_page") or cfg.get("current_page") or 1)))
                src_idxs = [src_p - 1]
            if not src_idxs:
                raise ValueError("لم يتم تحديد صفحات صالحة للنسخ.")
            ins_idx = max(0, min(n_pages, int(cfg.get("insert_index") if cfg.get("insert_index") is not None else (src_idxs[-1] + 1))))
            new_order = list(range(n_pages))
            new_order[ins_idx:ins_idx] = src_idxs

        elif action == "delete":
            del_set = set(indices)
            new_order = [i for i in range(n_pages) if i not in del_set]
            if not new_order:
                raise ValueError("لا يمكن حذف جميع صفحات المستند.")

        elif action == "rotate":
            rot_mode = str(cfg.get("angle") or "90").strip().lower()
            index_set = set(indices)
            for idx in index_set:
                pg = src_doc[idx]
                cur_rot = int(pg.rotation) % 360
                vr = pg.rect
                if rot_mode == "auto_portrait":
                    if vr.width > vr.height:
                        pg.set_rotation((cur_rot + 90) % 360)
                elif rot_mode == "auto_landscape":
                    if vr.height > vr.width:
                        pg.set_rotation((cur_rot + 90) % 360)
                else:
                    delta = int(float(rot_mode))
                    if delta % 90 != 0:
                        raise ValueError("زاوية التدوير يجب أن تكون من مضاعفات 90°.")
                    pg.set_rotation((cur_rot + delta) % 360)
            out_bytes = src_doc.tobytes(garbage=1)
            out_count = len(src_doc)
            return out_bytes, {
                "action": action,
                "new_page_count": out_count,
                "affected_count": len(indices),
                "rotated_indices": sorted(index_set),
            }
        elif action == "rotate_content":
            rot_mode = str(cfg.get("angle") or "90").strip().lower()
            delta = int(float(rot_mode))
            if delta % 90 != 0:
                raise ValueError("زاوية التدوير يجب أن تكون من مضاعفات 90°.")
            eff_delta = delta % 360
            index_set = set(indices)
            if eff_delta == 0:
                return pdf_bytes, {
                    "action": action,
                    "new_page_count": n_pages,
                    "affected_count": len(indices),
                    "rotated_indices": [],
                }
            pymupdf_rot = (-eff_delta) % 360
            out_doc = pymupdf.open()
            try:
                for idx in range(n_pages):
                    if idx not in index_set:
                        out_doc.insert_pdf(src_doc, from_page=idx, to_page=idx)
                    else:
                        pg = src_doc[idx]
                        vr = pg.rect
                        pw, ph = max(1.0, float(vr.width)), max(1.0, float(vr.height))
                        rw, rh = (ph, pw) if eff_delta in (90, 270) else (pw, ph)
                        sc = min(pw / rw, ph / rh)
                        dw, dh = rw * sc, rh * sc
                        dx0, dy0 = (pw - dw) / 2.0, (ph - dh) / 2.0
                        op = out_doc.new_page(width=pw, height=ph)
                        op.show_pdf_page(
                            pymupdf.Rect(dx0, dy0, dx0 + dw, dy0 + dh),
                            src_doc,
                            idx,
                            clip=vr,
                            rotate=pymupdf_rot,
                        )
                out_bytes = out_doc.tobytes(garbage=1)
                out_count = len(out_doc)
            finally:
                out_doc.close()
            return out_bytes, {
                "action": action,
                "new_page_count": out_count,
                "affected_count": len(indices),
                "rotated_indices": sorted(index_set),
            }
        else:
            raise ValueError(f"أمر أدوات الصفحات غير معروف: {action}")

        if len(set(new_order)) == len(new_order):
            src_doc.select(new_order)
            out_bytes = src_doc.tobytes(garbage=1)
            out_count = len(src_doc)
        else:
            out_doc = pymupdf.open()
            try:
                i = 0
                n_ord = len(new_order)
                while i < n_ord:
                    start_p = new_order[i]
                    end_p = start_p
                    while i + 1 < n_ord and new_order[i + 1] == end_p + 1:
                        i += 1
                        end_p = new_order[i]
                    out_doc.insert_pdf(src_doc, from_page=start_p, to_page=end_p)
                    i += 1
                out_bytes = out_doc.tobytes(garbage=1)
                out_count = len(out_doc)
            finally:
                out_doc.close()
        return out_bytes, {
            "action": action,
            "new_page_count": out_count,
            "affected_count": len(indices),
            "source_order": list(new_order),
        }


# ---------------------------------------------------------------------------
# 8. Merge & Split PDFs (Bonus Studio Tool)
# ---------------------------------------------------------------------------

def merge_pdfs(pdf_bytes_list: List[bytes]) -> Tuple[bytes, Dict]:
    """Merge multiple PDF byte buffers into a single lossless PDF document."""
    if not pdf_bytes_list or len(pdf_bytes_list) < 2:
        raise ValueError("اختر ملفين على الأقل للدمج.")
    out_doc = pymupdf.open()
    for b in pdf_bytes_list:
        with pymupdf.open(stream=b, filetype="pdf") as d:
            out_doc.insert_pdf(d)
    total = len(out_doc)
    out_bytes = out_doc.tobytes(garbage=3, deflate=True)
    out_doc.close()
    return out_bytes, {"merged_files": len(pdf_bytes_list), "total_pages": total}


def split_pdf(pdf_bytes: bytes, opts: Optional[Dict] = None) -> Tuple[List[Tuple[str, bytes]], Dict]:
    """Split a PDF into equal parts ('equal_parts'), by page count ('every_n'), custom ranges ('ranges'), or single pages ('all_single')."""
    cfg = opts or {}
    split_mode = (cfg.get("split_mode") or "every_n").strip().lower()
    base_name = str(cfg.get("base_name") or "ملف").removesuffix(".pdf").removesuffix(".PDF").strip() or "ملف"
    outputs: List[Tuple[str, bytes]] = []
    parts_meta: List[Dict] = []

    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as src_doc:
        n_pages = len(src_doc)
        if n_pages == 0:
            raise ValueError("المستند فارغ.")

        groups: List[List[int]] = []
        if split_mode == "equal_parts":
            if n_pages < 2:
                raise ValueError("الملف يحتوي على صفحة واحدة فقط ولا يمكن تقسيمه.")
            req_parts = max(2, int(cfg.get("num_parts") or 2))
            k = min(req_parts, n_pages)
            q, rem = divmod(n_pages, k)
            pos = 0
            for i in range(k):
                sz = q + (1 if i < rem else 0)
                groups.append(list(range(pos, pos + sz)))
                pos += sz
        elif split_mode == "all_single":
            groups = [[i] for i in range(n_pages)]
        elif split_mode == "ranges":
            raw_groups = [g.strip() for g in str(cfg.get("ranges") or "").split(";") if g.strip()]
            for g in raw_groups:
                idxs = parse_range_list(g, n_pages)
                if idxs:
                    groups.append(idxs)
            if not groups:
                raise ValueError("أدخل نطاقات صفحات صالحة مفصولة بفاصلة منقوطة (مثال: 1-3; 4-6).")
        else:
            step = max(1, int(cfg.get("every_n") or 1))
            for start in range(0, n_pages, step):
                groups.append(list(range(start, min(n_pages, start + step))))

        for gi, g_indices in enumerate(groups, start=1):
            if not g_indices:
                continue
            part_doc = pymupdf.open()
            run_start = run_end = g_indices[0]
            for idx in g_indices[1:]:
                if idx == run_end + 1:
                    run_end = idx
                else:
                    part_doc.insert_pdf(src_doc, from_page=run_start, to_page=run_end)
                    run_start = run_end = idx
            part_doc.insert_pdf(src_doc, from_page=run_start, to_page=run_end)
            part_name = f"{base_name} جزء {gi}.pdf"
            outputs.append((part_name, part_doc.tobytes(garbage=2, deflate=True)))
            parts_meta.append({
                "part": gi,
                "name": part_name,
                "page_count": len(g_indices),
                "from_page": g_indices[0] + 1,
                "to_page": g_indices[-1] + 1,
            })
            part_doc.close()

    return outputs, {"parts_count": len(outputs), "parts": parts_meta}


def extract_pages_pdf(pdf_bytes: bytes, pages_1based: List[int]) -> bytes:
    """Extract specific 1-based page numbers into a new lossless PDF (clipboard helper)."""
    if not pages_1based:
        raise ValueError("حدد صفحة واحدة على الأقل للنسخ.")
    out_doc = pymupdf.open()
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as src_doc:
        n_pages = len(src_doc)
        if n_pages == 0:
            raise ValueError("المستند فارغ.")
        for pno in pages_1based:
            idx = int(pno) - 1
            if idx < 0 or idx >= n_pages:
                raise ValueError(f"رقم الصفحة خارج النطاق: {pno}")
            out_doc.insert_pdf(src_doc, from_page=idx, to_page=idx)
    out_bytes = out_doc.tobytes(garbage=3, deflate=True)
    out_doc.close()
    return out_bytes


# ---------------------------------------------------------------------------
# 9. Slides / Handouts Imposition (2, 4, 6, 8, 9 Slides per Sheet + Notes)
# ---------------------------------------------------------------------------

def _slides_grid_candidates(per_sheet: int) -> List[Tuple[int, int]]:
    mapping = {
        2: [(1, 2), (2, 1)],
        4: [(2, 2), (1, 4)],
        6: [(2, 3), (3, 2)],
        8: [(2, 4), (4, 2)],
        9: [(3, 3)],
    }
    return mapping.get(per_sheet, [(2, 2)])


def compute_slides_layout(pdf_bytes: bytes, opts: Optional[Dict] = None) -> Dict:
    """Compute exact 2/4/6/8/9 slides-per-sheet imposition layout (with optional ruled notes areas)."""
    cfg = opts or {}
    per_sheet_req = int(cfg.get("slides_per_sheet") or 4)
    if per_sheet_req not in (2, 4, 6, 8, 9):
        per_sheet_req = 4

    raw_sw = cfg.get("sheet_w_pt")
    raw_sh = cfg.get("sheet_h_pt")
    if (raw_sw is not None and float(raw_sw) <= 10.0) or (raw_sh is not None and float(raw_sh) <= 10.0):
        raise ValueError("أبعاد الشيت يجب أن تكون أكبر من صفر.")
    base_w = float(raw_sw if raw_sw is not None else (210.0 * PT_PER_MM))
    base_h = float(raw_sh if raw_sh is not None else (297.0 * PT_PER_MM))
    short_s, long_s = min(base_w, base_h), max(base_w, base_h)

    orient = (cfg.get("orientation") or "auto").strip().lower()
    if orient == "portrait":
        orients = [(short_s, long_s)]
    elif orient == "landscape":
        orients = [(long_s, short_s)]
    else:
        orients = [(short_s, long_s), (long_s, short_s)]

    flow = (cfg.get("flow") or "ltr_rows").strip().lower()
    margin_pt = max(0.0, float(cfg["margin_pt"]) if cfg.get("margin_pt") is not None else (0.8 * PT_PER_CM))
    gap_pt = max(0.0, float(cfg["gap_pt"]) if cfg.get("gap_pt") is not None else (0.5 * PT_PER_CM))
    add_frames = bool(cfg.get("add_frames", True))
    notes_lines = bool(cfg.get("notes_lines", False))
    add_page_numbers = bool(cfg.get("add_page_numbers", True))
    add_crop_marks = bool(cfg.get("add_crop_marks", False))

    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as src_doc:
        n_pages = len(src_doc)
        if n_pages == 0:
            raise ValueError("المستند فارغ.")
        indices = resolve_page_indices(
            n_pages,
            scope=cfg.get("scope", "all"),
            current_page=int(cfg.get("current_page", 1)),
            start_page=int(cfg.get("start_page", 1)),
            end_page=cfg.get("end_page"),
            subset=cfg.get("subset", "all"),
            custom_expr=cfg.get("custom_expr"),
        )
        if not indices:
            raise ValueError("النطاق المحدد لا يحتوي على صفحات.")
        first_tr, *_ = _clip_for_placement(src_doc[indices[0]], allow_bleed=False)
        item_w = max(1.0, float(first_tr.width))
        item_h = max(1.0, float(first_tr.height))
        slide_aspect = item_w / item_h

    bot_margin = margin_pt + (16.0 if add_page_numbers else 0.0)
    grid_cands = _slides_grid_candidates(per_sheet_req)

    def slot_fit(slot_w: float, slot_h: float) -> Tuple[float, str]:
        if not notes_lines:
            return min(slot_w / item_w, slot_h / item_h), "none"
        if slot_w / max(1.0, slot_h) >= slide_aspect * 1.35:
            # Side-by-side slide (54%) + ruled notes (42%)
            sc_h = min((slot_w * 0.54) / item_w, slot_h / item_h)
            return sc_h, "horizontal"
        # Slide on top (62%) + ruled notes below (34%)
        sc_b = min(slot_w / item_w, (slot_h * 0.62) / item_h)
        return sc_b, "below"

    best_score = None
    chosen = None
    for (sw, sh) in orients:
        avail_w = sw - 2.0 * margin_pt
        avail_h = sh - margin_pt - bot_margin
        for (cols, rows) in grid_cands:
            if cols * rows != per_sheet_req and not (per_sheet_req == 4 and cols == 1 and notes_lines):
                continue
            slot_w = (avail_w - max(0, cols - 1) * gap_pt) / cols
            slot_h = (avail_h - max(0, rows - 1) * gap_pt) / rows
            if slot_w < 16.0 or slot_h < 16.0:
                continue
            sc, n_mode = slot_fit(slot_w, slot_h)
            # Slight preference for classic 2x2 over 1x4 when 4 without notes
            score = (round(sc, 6), 1 if (cols > 1 or per_sheet_req != 4 or notes_lines) else 0)
            if best_score is None or score > best_score:
                best_score = score
                chosen = (sw, sh, cols, rows, slot_w, slot_h, sc, n_mode)

    if chosen is None:
        raise ValueError("مقاس الورقة أصغر من اللازم لعدد السلايدات والهوامش المحددة.")

    sheet_w_pt, sheet_h_pt, cols, rows, slot_w, slot_h, eff_scale, notes_layout = chosen

    slot_coords: List[Tuple[int, int]] = []
    if flow == "rtl_rows":
        for r in range(rows):
            for c in range(cols - 1, -1, -1):
                slot_coords.append((c, r))
    elif flow == "top_to_bottom":
        for c in range(cols):
            for r in range(rows):
                slot_coords.append((c, r))
    else:  # ltr_rows
        for r in range(rows):
            for c in range(cols):
                slot_coords.append((c, r))

    chunks = [indices[i : i + per_sheet_req] for i in range(0, len(indices), per_sheet_req)]
    sheets_out: List[Dict] = []

    for sh_i, chunk in enumerate(chunks, start=1):
        cells = []
        for k_pos, src_idx in enumerate(chunk):
            cc, rr = slot_coords[k_pos]
            sx0 = margin_pt + cc * (slot_w + gap_pt)
            sy0 = margin_pt + rr * (slot_h + gap_pt)

            notes_rect = None
            if notes_lines and notes_layout == "horizontal":
                box_w = slot_w * 0.54
                n_gap = slot_w * 0.04
                if flow == "rtl_rows":
                    # Slide on right, notes lines on left
                    slide_box = (sx0 + (slot_w - box_w), sy0, box_w, slot_h)
                    notes_rect = [round(sx0, 2), round(sy0 + 4.0, 2), round(sx0 + slot_w - box_w - n_gap, 2), round(sy0 + slot_h - 4.0, 2)]
                else:
                    # Slide on left, notes lines on right
                    slide_box = (sx0, sy0, box_w, slot_h)
                    notes_rect = [round(sx0 + box_w + n_gap, 2), round(sy0 + 4.0, 2), round(sx0 + slot_w, 2), round(sy0 + slot_h - 4.0, 2)]
            elif notes_lines and notes_layout == "below":
                box_h = slot_h * 0.62
                n_gap = slot_h * 0.04
                slide_box = (sx0, sy0, slot_w, box_h)
                notes_rect = [round(sx0 + 2.0, 2), round(sy0 + box_h + n_gap, 2), round(sx0 + slot_w - 2.0, 2), round(sy0 + slot_h - 2.0, 2)]
            else:
                slide_box = (sx0, sy0, slot_w, slot_h)

            sc_cell = min(slide_box[2] / item_w, slide_box[3] / item_h)
            dw = item_w * sc_cell
            dh = item_h * sc_cell
            dx = slide_box[0] + (slide_box[2] - dw) / 2.0
            dy = slide_box[1] + (slide_box[3] - dh) / 2.0
            cells.append({
                "src_page": src_idx + 1,
                "rect": [round(dx, 2), round(dy, 2), round(dx + dw, 2), round(dy + dh, 2)],
                "slot_rect": [round(sx0, 2), round(sy0, 2), round(sx0 + slot_w, 2), round(sy0 + slot_h, 2)],
                "notes_rect": notes_rect,
            })
        sheets_out.append({"sheet": sh_i, "cells": cells})

    return {
        "slides_per_sheet": per_sheet_req,
        "cols": cols,
        "rows": rows,
        "sheet_w_pt": round(sheet_w_pt, 2),
        "sheet_h_pt": round(sheet_h_pt, 2),
        "sheet_w_cm": round(sheet_w_pt / PT_PER_CM, 2),
        "sheet_h_cm": round(sheet_h_pt / PT_PER_CM, 2),
        "orientation": "landscape" if sheet_w_pt > sheet_h_pt else "portrait",
        "flow": flow,
        "margin_pt": round(margin_pt, 2),
        "gap_pt": round(gap_pt, 2),
        "scale_pct": round(eff_scale * 100.0, 1),
        "total_slides": len(indices),
        "total_sheets": len(sheets_out),
        "add_frames": add_frames,
        "notes_lines": notes_lines,
        "add_page_numbers": add_page_numbers,
        "add_crop_marks": add_crop_marks,
        "sheets": sheets_out,
    }


def create_slides_handout(pdf_bytes: bytes, opts: Optional[Dict] = None) -> Tuple[bytes, Dict]:
    """Generate vector-lossless Slides/Handout PDF (2/4/6/8/9 slides per page + frames/notes/numbers)."""
    cfg = opts or {}
    layout = compute_slides_layout(pdf_bytes, cfg)
    sw = float(layout["sheet_w_pt"])
    sh = float(layout["sheet_h_pt"])
    total_sheets = int(layout["total_sheets"])
    add_frames = bool(layout["add_frames"])
    notes_lines = bool(layout["notes_lines"])
    add_page_numbers = bool(layout["add_page_numbers"])
    add_crop_marks = bool(layout["add_crop_marks"])

    out_doc = pymupdf.open()
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as src_doc:
        for s_info in layout["sheets"]:
            out_pg = out_doc.new_page(width=sw, height=sh)
            frame_rects = []
            for cell in s_info["cells"]:
                src_idx = int(cell["src_page"]) - 1
                tr, *_ = _clip_for_placement(src_doc[src_idx], allow_bleed=False)
                r = cell["rect"]
                dest_r = pymupdf.Rect(r[0], r[1], r[2], r[3])
                out_pg.show_pdf_page(dest_r, src_doc, src_idx, clip=tr)
                frame_rects.append((r[0], r[1], r[2], r[3]))

                nr = cell.get("notes_rect")
                if notes_lines and nr and (nr[3] - nr[1] >= 24.0):
                    nx0, ny0, nx1, ny1 = [float(v) for v in nr]
                    n_lines = max(3, min(8, int((ny1 - ny0) // 16.0)))
                    step = (ny1 - ny0) / float(n_lines + 0.5)
                    shape = out_pg.new_shape()
                    for li in range(1, n_lines + 1):
                        ly = ny0 + li * step
                        if ly <= ny1 - 2.0:
                            shape.draw_line(pymupdf.Point(nx0, ly), pymupdf.Point(nx1, ly))
                    shape.finish(color=(0.65, 0.68, 0.74), width=0.35)
                    shape.commit(overlay=True)

            if add_frames and frame_rects:
                draw_page_frames(out_pg, frame_rects, line_width_pt=0.25, color=(0.35, 0.35, 0.35))
            if add_crop_marks and frame_rects:
                draw_crop_marks(out_pg, frame_rects, length_pt=8.0 * PT_PER_MM, offset_pt=1.5 * PT_PER_MM, line_width_pt=0.5, style="manual_extended")
            if add_page_numbers:
                lbl = f"{s_info['sheet']} / {total_sheets}"
                tw = len(lbl) * 5.0
                out_pg.insert_text(
                    pymupdf.Point(max(8.0, sw / 2.0 - tw / 2.0), sh - 7.0),
                    lbl,
                    fontsize=9,
                    color=(0.35, 0.38, 0.45),
                )

    out_bytes = out_doc.tobytes(garbage=3, deflate=True)
    out_doc.close()
    return out_bytes, layout


# ---------------------------------------------------------------------------
# 10. Design Resize & Target Page Placement with Crop Marks
# ---------------------------------------------------------------------------

def compute_resize_place_layout(pdf_bytes: bytes, opts: Optional[Dict] = None) -> Dict:
    """Compute per-page resized design bounds, target page size, crop marks, and overflow state."""
    cfg = opts or {}
    design_mode = (cfg.get("design_mode") or "custom").strip().lower()
    if design_mode not in ("custom", "keep_original", "scale_pct"):
        design_mode = "custom"
    scale_pct_req = max(1.0, min(1000.0, float(cfg.get("scale_pct") or 100.0)))
    fit_mode = (cfg.get("fit_mode") or "fit").strip().lower()
    if fit_mode not in ("fit", "fill", "stretch"):
        fit_mode = "fit"
    auto_orient_per_page = bool(cfg.get("auto_orient_per_page", True))

    rot_raw = int(round(float(cfg.get("design_rotate") or 0) / 90.0) * 90) % 360
    design_rotate = rot_raw if rot_raw in (0, 90, 180, 270) else 0

    page_size_mode = (cfg.get("page_size_mode") or "preset").strip().lower()
    if bool(cfg.get("sync_page_with_design")):
        page_size_mode = "same_as_design"
    if page_size_mode not in ("preset", "custom", "design_plus_margin", "same_as_design"):
        page_size_mode = "preset"
    page_orient = (cfg.get("page_orientation") or "auto").strip().lower()
    if page_orient not in ("auto", "portrait", "landscape"):
        page_orient = "auto"
    page_margin_pt = max(0.0, float(cfg["page_margin_pt"]) if cfg.get("page_margin_pt") is not None else (2.0 * PT_PER_CM))

    align = (cfg.get("align") or "center").strip().lower()
    offset_x_pt = float(cfg.get("offset_x_pt") or 0.0)
    offset_y_pt = float(cfg.get("offset_y_pt") or 0.0)
    bleed_pt = max(0.0, float(cfg.get("bleed_pt") or 0.0))

    add_crop_marks = bool(cfg.get("add_crop_marks", True))
    crop_length_pt = float(cfg.get("crop_length_pt") or (8.0 * PT_PER_MM))
    crop_offset_pt = float(cfg.get("crop_offset_pt") if cfg.get("crop_offset_pt") is not None else (1.5 * PT_PER_MM))
    crop_width_pt = float(cfg.get("crop_width_pt") or 0.5)
    crop_style = (cfg.get("crop_style") or "manual_extended").strip().lower()
    add_frame = bool(cfg.get("add_frame", False))

    raw_pw = max(20.0, float(cfg.get("page_w_pt") or (21.0 * PT_PER_CM)))
    raw_ph = max(20.0, float(cfg.get("page_h_pt") or (29.7 * PT_PER_CM)))

    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        total = len(doc)
        if total == 0:
            raise ValueError("المستند فارغ.")
        indices = resolve_page_indices(
            total,
            scope=cfg.get("scope", "all"),
            current_page=int(cfg.get("current_page", 1)),
            start_page=int(cfg.get("start_page", 1)),
            end_page=cfg.get("end_page"),
            subset=cfg.get("subset", "all"),
            custom_expr=cfg.get("custom_expr"),
        )
        if not indices:
            raise ValueError("لم يتم تحديد أي صفحات صالحة.")

        first_tr, *_ = _clip_for_placement(doc[indices[0]], allow_bleed=False)
        fallback_w = float(first_tr.height if design_rotate in (90, 270) else first_tr.width)
        fallback_h = float(first_tr.width if design_rotate in (90, 270) else first_tr.height)
        req_dw = max(14.0, float(cfg.get("design_w_pt") or fallback_w))
        req_dh = max(14.0, float(cfg.get("design_h_pt") or fallback_h))

        pages_out: List[Dict] = []
        edge_pad = max(crop_offset_pt + crop_length_pt + 4.0, bleed_pt + 4.0, 14.0) if add_crop_marks else bleed_pt

        for out_num, src_idx in enumerate(indices, start=1):
            tr, *_ = _clip_for_placement(doc[src_idx], allow_bleed=False)
            if design_rotate in (90, 270):
                orig_w, orig_h = max(1.0, float(tr.height)), max(1.0, float(tr.width))
            else:
                orig_w, orig_h = max(1.0, float(tr.width)), max(1.0, float(tr.height))

            if design_mode == "keep_original":
                dw, dh = orig_w, orig_h
            elif design_mode == "scale_pct":
                dw = max(14.0, orig_w * scale_pct_req / 100.0)
                dh = max(14.0, orig_h * scale_pct_req / 100.0)
            else:
                if auto_orient_per_page and abs(orig_w - orig_h) > 1.0 and abs(req_dw - req_dh) > 1.0:
                    d_lo, d_hi = min(req_dw, req_dh), max(req_dw, req_dh)
                    dw, dh = (d_lo, d_hi) if orig_h > orig_w else (d_hi, d_lo)
                else:
                    dw, dh = req_dw, req_dh

            if page_size_mode == "same_as_design":
                pw, ph = dw, dh
                dx0, dy0 = 0.0, 0.0
                dx1, dy1 = dw, dh
            else:
                if page_size_mode == "design_plus_margin":
                    pw = dw + 2.0 * page_margin_pt
                    ph = dh + 2.0 * page_margin_pt
                else:
                    lo, hi = min(raw_pw, raw_ph), max(raw_pw, raw_ph)
                    if page_orient == "portrait":
                        pw, ph = lo, hi
                    elif page_orient == "landscape":
                        pw, ph = hi, lo
                    else:
                        sc_p = min(lo / dw, hi / dh)
                        sc_l = min(hi / dw, lo / dh)
                        pw, ph = (lo, hi) if sc_p >= sc_l else (hi, lo)

                pad_x = min(edge_pad, max(0.0, (pw - dw) * 0.5))
                pad_y = min(edge_pad, max(0.0, (ph - dh) * 0.5))
                if "right" in align:
                    dx0 = pw - dw - pad_x
                elif "left" in align:
                    dx0 = pad_x
                else:
                    dx0 = (pw - dw) * 0.5

                if "top" in align:
                    dy0 = pad_y
                elif "bottom" in align:
                    dy0 = ph - dh - pad_y
                else:
                    dy0 = (ph - dh) * 0.5

                dx0 += offset_x_pt
                dy0 += offset_y_pt
                dx1 = dx0 + dw
                dy1 = dy0 + dh

            if design_mode == "custom":
                if fit_mode == "fit":
                    sc = min(dw / orig_w, dh / orig_h)
                    aw, ah = orig_w * sc, orig_h * sc
                    ax0 = dx0 + (dw - aw) * 0.5
                    ay0 = dy0 + (dh - ah) * 0.5
                    art_rect = [round(ax0, 2), round(ay0, 2), round(ax0 + aw, 2), round(ay0 + ah, 2)]
                    src_clip_norm = [0.0, 0.0, 1.0, 1.0]
                    eff_scale = sc * 100.0
                elif fit_mode == "fill":
                    sc = max(dw / orig_w, dh / orig_h)
                    art_rect = [round(dx0, 2), round(dy0, 2), round(dx1, 2), round(dy1, 2)]
                    vis_u = min(1.0, (dw / sc) / orig_w)
                    vis_v = min(1.0, (dh / sc) / orig_h)
                    src_u = vis_v if design_rotate in (90, 270) else vis_u
                    src_v = vis_u if design_rotate in (90, 270) else vis_v
                    src_clip_norm = [
                        round((1.0 - src_u) * 0.5, 5),
                        round((1.0 - src_v) * 0.5, 5),
                        round((1.0 + src_u) * 0.5, 5),
                        round((1.0 + src_v) * 0.5, 5),
                    ]
                    eff_scale = sc * 100.0
                else:
                    art_rect = [round(dx0, 2), round(dy0, 2), round(dx1, 2), round(dy1, 2)]
                    src_clip_norm = [0.0, 0.0, 1.0, 1.0]
                    eff_scale = math.sqrt((dw * dh) / max(1.0, orig_w * orig_h)) * 100.0
            else:
                art_rect = [round(dx0, 2), round(dy0, 2), round(dx1, 2), round(dy1, 2)]
                src_clip_norm = [0.0, 0.0, 1.0, 1.0]
                eff_scale = (dw / orig_w) * 100.0

            overflows = False if page_size_mode == "same_as_design" else bool(dx0 < -0.5 or dy0 < -0.5 or dx1 > pw + 0.5 or dy1 > ph + 0.5)
            pages_out.append({
                "page_num": out_num,
                "src_page": src_idx + 1,
                "page_w_pt": round(pw, 2),
                "page_h_pt": round(ph, 2),
                "design_rect": [round(dx0, 2), round(dy0, 2), round(dx1, 2), round(dy1, 2)],
                "art_rect": art_rect,
                "src_clip_norm": src_clip_norm,
                "orig_w_pt": round(orig_w, 2),
                "orig_h_pt": round(orig_h, 2),
                "design_w_pt": round(dw, 2),
                "design_h_pt": round(dh, 2),
                "scale_pct": round(eff_scale, 1),
                "overflows": overflows,
            })

    p0 = pages_out[0]
    return {
        "total_pages": len(pages_out),
        "page_w_pt": p0["page_w_pt"],
        "page_h_pt": p0["page_h_pt"],
        "design_w_pt": p0["design_w_pt"],
        "design_h_pt": p0["design_h_pt"],
        "scale_pct": p0["scale_pct"],
        "any_overflow": any(p["overflows"] for p in pages_out),
        "design_mode": design_mode,
        "fit_mode": fit_mode,
        "auto_orient_per_page": auto_orient_per_page,
        "design_rotate": design_rotate,
        "bleed_pt": round(bleed_pt, 2),
        "add_crop_marks": add_crop_marks,
        "crop_length_pt": round(crop_length_pt, 2),
        "crop_offset_pt": round(crop_offset_pt, 2),
        "crop_width_pt": round(crop_width_pt, 3),
        "crop_style": crop_style,
        "add_frame": add_frame,
        "pages": pages_out,
    }


def resize_and_place_on_page(pdf_bytes: bytes, opts: Optional[Dict] = None) -> Tuple[bytes, Dict]:
    """Resize designs and place vector-losslessly onto target pages with TrimBox & crop marks."""
    layout = compute_resize_place_layout(pdf_bytes, opts)
    design_mode = layout["design_mode"]
    fit_mode = layout["fit_mode"]
    design_rotate = int(layout["design_rotate"])
    bleed_pt = float(layout["bleed_pt"])
    add_crop_marks = bool(layout["add_crop_marks"])
    crop_len = float(layout["crop_length_pt"])
    crop_off = float(layout["crop_offset_pt"])
    crop_w = float(layout["crop_width_pt"])
    crop_style = layout["crop_style"]
    add_frame = bool(layout["add_frame"])

    out_doc = pymupdf.open()
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as src_doc:
        for p_info in layout["pages"]:
            src_idx = int(p_info["src_page"]) - 1
            pw = float(p_info["page_w_pt"])
            ph = float(p_info["page_h_pt"])
            d_rect = p_info["design_rect"]
            a_rect = p_info["art_rect"]
            u0, v0, u1, v1 = p_info["src_clip_norm"]

            out_pg = out_doc.new_page(width=pw, height=ph)
            src_pg = src_doc[src_idx]
            tr, *_ = _clip_for_placement(src_pg, allow_bleed=False)
            clip_r = pymupdf.Rect(
                tr.x0 + u0 * tr.width,
                tr.y0 + v0 * tr.height,
                tr.x0 + u1 * tr.width,
                tr.y0 + v1 * tr.height,
            )
            dest_r = pymupdf.Rect(a_rect[0], a_rect[1], a_rect[2], a_rect[3])

            if bleed_pt > 0.0 and design_mode == "custom" and fit_mode == "fill" and clip_r.width > 1.0 and clip_r.height > 1.0:
                if design_rotate in (90, 270):
                    sc_x = dest_r.width / clip_r.height
                    sc_y = dest_r.height / clip_r.width
                    src_pad_x = bleed_pt / max(0.01, sc_y)
                    src_pad_y = bleed_pt / max(0.01, sc_x)
                else:
                    sc_x = dest_r.width / clip_r.width
                    sc_y = dest_r.height / clip_r.height
                    src_pad_x = bleed_pt / max(0.01, sc_x)
                    src_pad_y = bleed_pt / max(0.01, sc_y)
                sr_full = src_pg.rect
                exp_clip = pymupdf.Rect(
                    max(sr_full.x0, clip_r.x0 - src_pad_x),
                    max(sr_full.y0, clip_r.y0 - src_pad_y),
                    min(sr_full.x1, clip_r.x1 + src_pad_x),
                    min(sr_full.y1, clip_r.y1 + src_pad_y),
                )
                d_left = clip_r.x0 - exp_clip.x0
                d_right = exp_clip.x1 - clip_r.x1
                d_top = clip_r.y0 - exp_clip.y0
                d_bot = exp_clip.y1 - clip_r.y1
                if design_rotate == 90:
                    sx_r = dest_r.width / clip_r.height
                    sy_r = dest_r.height / clip_r.width
                    dest_r = pymupdf.Rect(
                        dest_r.x0 - d_bot * sx_r,
                        dest_r.y0 - d_left * sy_r,
                        dest_r.x1 + d_top * sx_r,
                        dest_r.y1 + d_right * sy_r,
                    )
                elif design_rotate == 270:
                    sx_r = dest_r.width / clip_r.height
                    sy_r = dest_r.height / clip_r.width
                    dest_r = pymupdf.Rect(
                        dest_r.x0 - d_top * sx_r,
                        dest_r.y0 - d_right * sy_r,
                        dest_r.x1 + d_bot * sx_r,
                        dest_r.y1 + d_left * sy_r,
                    )
                elif design_rotate == 180:
                    dest_r = pymupdf.Rect(
                        dest_r.x0 - d_right * sc_x,
                        dest_r.y0 - d_bot * sc_y,
                        dest_r.x1 + d_left * sc_x,
                        dest_r.y1 + d_top * sc_y,
                    )
                else:
                    dest_r = pymupdf.Rect(
                        dest_r.x0 - d_left * sc_x,
                        dest_r.y0 - d_top * sc_y,
                        dest_r.x1 + d_right * sc_x,
                        dest_r.y1 + d_bot * sc_y,
                    )
                clip_r = exp_clip

            out_pg.show_pdf_page(
                dest_r,
                src_doc,
                src_idx,
                clip=clip_r,
                rotate=design_rotate,
                keep_proportion=(design_mode == "custom" and fit_mode == "fit"),
            )

            if add_frame:
                draw_page_frames(out_pg, [tuple(d_rect)], line_width_pt=0.25, color=(0.35, 0.35, 0.35))
            if add_crop_marks:
                draw_crop_marks(
                    out_pg,
                    [tuple(d_rect)],
                    length_pt=crop_len,
                    offset_pt=max(crop_off, bleed_pt),
                    line_width_pt=crop_w,
                    style=crop_style,
                )

            mb = out_pg.mediabox
            tb_r = pymupdf.Rect(
                max(float(mb.x0), float(d_rect[0])),
                max(float(mb.y0), float(d_rect[1])),
                min(float(mb.x1), float(d_rect[2])),
                min(float(mb.y1), float(d_rect[3])),
            )
            tb_r.intersect(mb)
            if tb_r.width > 1.0 and tb_r.height > 1.0:
                if not (tb_r in mb):
                    tb_r = pymupdf.Rect(mb)
                if bleed_pt > 0.0:
                    bb_r = pymupdf.Rect(
                        max(float(mb.x0), float(d_rect[0]) - bleed_pt),
                        max(float(mb.y0), float(d_rect[1]) - bleed_pt),
                        min(float(mb.x1), float(d_rect[2]) + bleed_pt),
                        min(float(mb.y1), float(d_rect[3]) + bleed_pt),
                    )
                    bb_r.intersect(mb)
                    if not (bb_r in mb):
                        bb_r = pymupdf.Rect(mb)
                    out_pg.set_bleedbox(bb_r)
                else:
                    out_pg.set_bleedbox(tb_r)
                out_pg.set_trimbox(tb_r)

    out_bytes = out_doc.tobytes(garbage=3, deflate=True)
    out_doc.close()
    return out_bytes, layout


# ---------------------------------------------------------------------------
# 11. Print-Safe PDF Resolution & Image Compression
# ---------------------------------------------------------------------------

def _is_spot_colorspace(doc: pymupdf.Document, xref: int) -> bool:
    """Return True if an image XObject uses a Separation or DeviceN spot colorspace."""
    try:
        cs_type, cs_val = doc.xref_get_key(xref, "ColorSpace")
        text = cs_val or ""
        if cs_type == "xref":
            ref_id = int(text.split()[0])
            text = doc.xref_object(ref_id) or ""
        return ("/Separation" in text) or ("/DeviceN" in text)
    except Exception:
        return False


def _is_cmyk_colorspace(doc: pymupdf.Document, xref: int, cs_label: str) -> bool:
    """Detect CMYK (DeviceCMYK or 4-channel ICCBased) cheaply from PDF dicts without decoding pixels."""
    if "CMYK" in (cs_label or "").upper():
        return True
    try:
        import re
        cs_type, cs_val = doc.xref_get_key(xref, "ColorSpace")
        text = cs_val or ""
        if cs_type == "xref" and text:
            ref_id = int(text.split()[0])
            text = doc.xref_object(ref_id) or ""
        if "DeviceCMYK" in text or "CMYK" in text.upper():
            return True
        if "/ICCBased" in text:
            m = re.search(r"(\d+)\s+0\s+R", text)
            if m:
                n_t, n_v = doc.xref_get_key(int(m.group(1)), "N")
                if n_t in ("int", "real", "number") and int(float(n_v)) == 4:
                    return True
    except Exception:
        pass
    return False


def _collect_image_usage(
    doc: pymupdf.Document,
    progress_cb: Optional[Callable[[int, str, int, int], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> Tuple[Dict[int, Dict], Dict[int, int]]:
    """Gather placed image sizes, effective DPI, stream sizes, and SMask ref counts without decoding images."""
    usage: Dict[int, Dict] = {}
    total_pages = len(doc)
    last_pct = -1

    for p_idx, pg in enumerate(doc):
        if cancel_check and cancel_check():
            raise InterruptedError("تم إيقاف عملية الضغط.")
        if progress_cb and total_pages > 0:
            pct = 2 + int(12 * (p_idx + 1) / total_pages)
            if pct != last_pct or p_idx == total_pages - 1:
                last_pct = pct
                progress_cb(pct, f"جاري فحص الصفحات ({p_idx + 1} / {total_pages})...", 0, 0)

        pg_rect = pg.rect
        pg_w_in = max(0.05, float(pg_rect.width) / 72.0)
        pg_h_in = max(0.05, float(pg_rect.height) / 72.0)

        try:
            imgs = pg.get_images(full=True)
        except Exception:
            imgs = []

        for im in imgs:
            xr = int(im[0] or 0)
            if xr <= 0:
                continue
            smask_xr = int(im[1] or 0)
            w_px = int(im[2] or 0)
            h_px = int(im[3] or 0)
            bpc = int(im[4] or 8)
            cs_label = str(im[5] or "")
            name = str(im[7] or "")
            flt = str(im[8] or "")
            ref_xr = int(im[9] or 0)

            w_in, h_in = pg_w_in, pg_h_in
            if name and ref_xr == 0:
                try:
                    bb = pg.get_image_bbox(name)
                    if bb is not None and not bb.is_empty and not bb.is_infinite and bb.width > 1.0 and bb.height > 1.0:
                        w_in = max(0.05, float(bb.width) / 72.0)
                        h_in = max(0.05, float(bb.height) / 72.0)
                except Exception:
                    pass

            entry = usage.get(xr)
            if entry is None:
                usage[xr] = {
                    "xref": xr,
                    "smask_xref": smask_xr,
                    "max_w_in": w_in,
                    "max_h_in": h_in,
                    "width": w_px,
                    "height": h_px,
                    "bpc": bpc,
                    "colorspace": cs_label,
                    "filter": flt,
                }
            else:
                entry["max_w_in"] = max(entry["max_w_in"], w_in)
                entry["max_h_in"] = max(entry["max_h_in"], h_in)
                if w_px > entry["width"]:
                    entry["width"] = w_px
                if h_px > entry["height"]:
                    entry["height"] = h_px
                if smask_xr > 0 and entry["smask_xref"] == 0:
                    entry["smask_xref"] = smask_xr

    smask_refs: Dict[int, int] = {}
    for xr, entry in usage.items():
        if entry["smask_xref"] <= 0:
            try:
                st, sv = doc.xref_get_key(xr, "SMask")
                if st == "xref" and sv:
                    entry["smask_xref"] = int(sv.split()[0])
            except Exception:
                pass
        sx = entry["smask_xref"]
        if sx > 0:
            smask_refs[sx] = smask_refs.get(sx, 0) + 1

        try:
            raw_stream = doc.xref_stream_raw(xr)
            entry["raw_len"] = len(raw_stream) if raw_stream is not None else 0
        except Exception:
            entry["raw_len"] = 0
        if entry["width"] <= 0:
            try:
                _, wv = doc.xref_get_key(xr, "Width")
                _, hv = doc.xref_get_key(xr, "Height")
                entry["width"] = int(wv or 0)
                entry["height"] = int(hv or 0)
            except Exception:
                pass
        entry["eff_dpi"] = max(
            entry["width"] / entry["max_w_in"],
            entry["height"] / entry["max_h_in"],
        ) if entry["width"] > 0 and entry["height"] > 0 else 0.0

        _, im_v = doc.xref_get_key(xr, "ImageMask")
        km_t, _ = doc.xref_get_key(xr, "Mask")
        flt_str = entry["filter"]
        if not flt_str:
            _, flt_v = doc.xref_get_key(xr, "Filter")
            flt_str = str(flt_v or "")
        entry["is_image_mask"] = str(im_v).lower() == "true"
        entry["has_key_mask"] = km_t not in ("null", "")
        entry["is_lossless"] = "DCTDecode" not in flt_str
        entry["is_spot"] = _is_spot_colorspace(doc, xr)
        entry["is_cmyk"] = _is_cmyk_colorspace(doc, xr, entry["colorspace"])

    return usage, smask_refs


def inspect_compress_potential(pdf_bytes: bytes, opts: Optional[Dict] = None) -> Dict:
    """Analyze embedded images and estimate resolution/size reduction without mutating PDF."""
    cfg = opts or {}
    target_dpi = max(72.0, min(600.0, float(cfg.get("target_dpi") or 200.0)))
    quality = max(35, min(98, int(cfg.get("jpeg_quality") or 84)))
    orig_bytes = len(pdf_bytes)

    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        page_count = len(doc)
        usage, _ = _collect_image_usage(doc)

    images_total = len(usage)
    images_eligible = 0
    images_over_dpi = 0
    max_dpi = 0.0
    image_bytes_total = 0
    est_image_bytes = 0
    has_cmyk = False
    has_alpha = False

    for entry in usage.values():
        raw_len = entry["raw_len"]
        image_bytes_total += raw_len
        max_dpi = max(max_dpi, entry["eff_dpi"])
        if entry["is_cmyk"]:
            has_cmyk = True
        if entry["smask_xref"] > 0:
            has_alpha = True

        can_process = (
            not entry["is_image_mask"]
            and entry["bpc"] > 1
            and not entry["has_key_mask"]
            and not entry["is_spot"]
            and max(entry["width"], entry["height"]) >= 48
        )
        over_dpi = entry["eff_dpi"] > target_dpi * 1.04
        if over_dpi:
            images_over_dpi += 1
        if can_process and (over_dpi or raw_len >= 24576):
            images_eligible += 1
            sc = min(1.0, target_dpi / max(1.0, entry["eff_dpi"])) if over_dpi else 1.0
            if sc < 1.0:
                est_sz = int(raw_len * (sc ** 2) * (0.62 if entry["is_lossless"] else 0.90) * (quality / 85.0))
                est_image_bytes += min(raw_len, max(1536, est_sz))
            elif entry["is_lossless"] and raw_len >= 24576:
                est_image_bytes += min(raw_len, max(2048, int(raw_len * 0.38)))
            else:
                est_image_bytes += min(raw_len, int(raw_len * (0.94 if quality >= 82 else 0.74)))
        else:
            est_image_bytes += raw_len

    non_image_bytes = max(0, orig_bytes - image_bytes_total)
    est_total = min(orig_bytes, int(non_image_bytes * 0.92) + est_image_bytes)
    est_saved_pct = round(max(0.0, (1.0 - est_total / max(1, orig_bytes)) * 100.0), 1)
    return {
        "orig_bytes": orig_bytes,
        "page_count": page_count,
        "target_dpi": target_dpi,
        "jpeg_quality": quality,
        "images_total": images_total,
        "images_eligible": images_eligible,
        "images_over_dpi": images_over_dpi,
        "max_dpi": round(max_dpi, 1),
        "image_bytes_total": image_bytes_total,
        "non_image_bytes": non_image_bytes,
        "has_cmyk_images": has_cmyk,
        "has_alpha_images": has_alpha,
        "estimated_bytes": est_total,
        "estimated_saved_pct": est_saved_pct,
    }


def compress_pdf_resolution(
    pdf_bytes: bytes,
    opts: Optional[Dict] = None,
    progress_cb: Optional[Callable[[int, str, int, int], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> Tuple[bytes, Dict]:
    """Compress PDF raster image resolution cleanly while preserving vectors, text, alpha, and CMYK colors."""
    cfg = opts or {}
    target_dpi = max(72.0, min(600.0, float(cfg.get("target_dpi") or 200.0)))
    quality = max(35, min(98, int(cfg.get("jpeg_quality") or 84)))
    preserve_cmyk = bool(cfg.get("preserve_cmyk", True))
    convert_gray = bool(cfg.get("convert_gray", False))
    subset_fonts = bool(cfg.get("subset_fonts", False))
    clean_metadata = bool(cfg.get("clean_metadata", True))

    orig_bytes = len(pdf_bytes)
    images_downsampled = 0
    images_recompressed = 0
    images_skipped = 0
    max_dpi_before = 0.0

    def emit(pct: int, stage: str, proc: int = 0, tot: int = 0) -> None:
        if progress_cb:
            progress_cb(max(0, min(99, int(pct))), stage, proc, tot)

    emit(1, "جاري قراءة هيكل الملف...", 0, 0)

    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        usage, smask_refs = _collect_image_usage(doc, progress_cb=progress_cb, cancel_check=cancel_check)
        images_total = len(usage)
        items = list(usage.items())

        for idx, (xr, entry) in enumerate(items, start=1):
            if cancel_check and cancel_check():
                raise InterruptedError("تم إيقاف عملية الضغط.")
            emit(
                15 + int(71 * idx / max(1, images_total)),
                f"جاري معالجة الصورة {idx} من {images_total}...",
                idx,
                images_total,
            )

            max_dpi_before = max(max_dpi_before, entry["eff_dpi"])
            can_process = (
                not entry["is_image_mask"]
                and entry["bpc"] > 1
                and not entry["has_key_mask"]
                and not entry["is_spot"]
                and max(entry["width"], entry["height"]) >= 48
            )
            over_dpi = entry["eff_dpi"] > target_dpi * 1.04
            if not can_process or (not over_dpi and entry["raw_len"] < 24576 and not convert_gray):
                images_skipped += 1
                continue

            try:
                pix = pymupdf.Pixmap(doc, xr)
                if pix.colorspace is None:
                    images_skipped += 1
                    continue
                if pix.alpha:
                    pix = pymupdf.Pixmap(pix, 0)

                scale = min(1.0, target_dpi / max(1.0, entry["eff_dpi"])) if over_dpi else 1.0
                nw = max(16, int(round(pix.width * scale)))
                nh = max(16, int(round(pix.height * scale)))
                sub = 0 if quality >= 82 else 2
                buf = io.BytesIO()

                if convert_gray:
                    if pix.colorspace.n != 1:
                        pix = pymupdf.Pixmap(pymupdf.csGRAY, pix)
                    im = Image.frombytes("L", (pix.width, pix.height), pix.samples)
                    if scale < 1.0:
                        im = im.resize((nw, nh), Image.Resampling.LANCZOS)
                    im.save(buf, format="JPEG", quality=quality, optimize=True)
                    cs_pdf = "/DeviceGray"
                    decode_pdf = "null"
                elif pix.colorspace.n == 4 and preserve_cmyk:
                    im = Image.frombytes("CMYK", (pix.width, pix.height), pix.samples)
                    if scale < 1.0:
                        im = im.resize((nw, nh), Image.Resampling.LANCZOS)
                    im.save(buf, format="JPEG", quality=quality, subsampling=0)
                    cs_pdf = "/DeviceCMYK"
                    decode_pdf = "[1 0 1 0 1 0 1 0]"
                elif pix.colorspace.n == 1:
                    im = Image.frombytes("L", (pix.width, pix.height), pix.samples)
                    if scale < 1.0:
                        im = im.resize((nw, nh), Image.Resampling.LANCZOS)
                    im.save(buf, format="JPEG", quality=quality, optimize=True)
                    cs_pdf = "/DeviceGray"
                    decode_pdf = "null"
                else:
                    if pix.colorspace.n != 3:
                        pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
                    im = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                    if scale < 1.0:
                        im = im.resize((nw, nh), Image.Resampling.LANCZOS)
                    im.save(buf, format="JPEG", quality=quality, subsampling=sub, optimize=True)
                    cs_pdf = "/DeviceRGB"
                    decode_pdf = "null"

                jb = buf.getvalue()
                raw_len = entry["raw_len"]
                if raw_len > 0 and ((scale >= 1.0 and len(jb) >= raw_len * 0.96) or (len(jb) >= raw_len)):
                    images_skipped += 1
                    continue

                doc.update_stream(xr, jb, compress=False)
                doc.xref_set_key(xr, "Filter", "/DCTDecode")
                doc.xref_set_key(xr, "DecodeParms", "null")
                doc.xref_set_key(xr, "Width", str(nw))
                doc.xref_set_key(xr, "Height", str(nh))
                doc.xref_set_key(xr, "BitsPerComponent", "8")
                doc.xref_set_key(xr, "ColorSpace", cs_pdf)
                doc.xref_set_key(xr, "Decode", decode_pdf)

                if scale < 1.0:
                    images_downsampled += 1
                    sx = entry["smask_xref"]
                    if sx > 0 and smask_refs.get(sx, 0) == 1:
                        try:
                            spix = pymupdf.Pixmap(doc, sx)
                            if spix.n == 1:
                                sim = Image.frombytes("L", (spix.width, spix.height), spix.samples).resize(
                                    (nw, nh), Image.Resampling.LANCZOS
                                )
                                doc.update_stream(sx, sim.tobytes(), compress=True)
                                doc.xref_set_key(sx, "Filter", "/FlateDecode")
                                doc.xref_set_key(sx, "DecodeParms", "null")
                                doc.xref_set_key(sx, "Width", str(nw))
                                doc.xref_set_key(sx, "Height", str(nh))
                                doc.xref_set_key(sx, "BitsPerComponent", "8")
                                doc.xref_set_key(sx, "ColorSpace", "/DeviceGray")
                                doc.xref_set_key(sx, "Decode", "null")
                        except Exception:
                            pass
                else:
                    images_recompressed += 1
            except Exception:
                images_skipped += 1
                continue

        if cancel_check and cancel_check():
            raise InterruptedError("تم إيقاف عملية الضغط.")

        emit(88, "جاري تنظيف البيانات وتحسين البنية...", images_total, images_total)

        if subset_fonts:
            try:
                doc.subset_fonts()
            except Exception:
                pass

        if clean_metadata:
            try:
                doc.scrub(
                    attached_files=False,
                    clean_pages=False,
                    embedded_files=False,
                    hidden_text=False,
                    javascript=False,
                    metadata=True,
                    redactions=False,
                    remove_links=False,
                    reset_fields=False,
                    reset_responses=False,
                    thumbnails=True,
                    xml_metadata=True,
                )
            except Exception:
                pass

        emit(92, "جاري حفظ الملف المضغوط...", images_total, images_total)
        out_bytes = doc.tobytes(garbage=3, deflate=True)

    emit(98, "تم تجهيز الملف المضغوط...", images_total, images_total)

    if len(out_bytes) > orig_bytes and images_downsampled == 0 and images_recompressed == 0:
        out_bytes = pdf_bytes

    new_bytes = len(out_bytes)
    saved_bytes = orig_bytes - new_bytes
    saved_pct = round((saved_bytes / max(1, orig_bytes)) * 100.0, 1)
    return out_bytes, {
        "orig_bytes": orig_bytes,
        "new_bytes": new_bytes,
        "saved_bytes": saved_bytes,
        "saved_pct": saved_pct,
        "target_dpi": target_dpi,
        "jpeg_quality": quality,
        "images_total": images_total,
        "images_downsampled": images_downsampled,
        "images_recompressed": images_recompressed,
        "images_skipped": images_skipped,
        "max_dpi_before": round(max_dpi_before, 1),
    }
