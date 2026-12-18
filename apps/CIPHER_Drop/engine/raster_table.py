"""Pure NumPy + PIL Raster Table Detector & Cell-by-Cell Reconstructor for CIPHER Drop.

Zero OpenCV dependency (ultra-fast vectorized NumPy, works 100% inside standalone frozen EXE!).
Detects single or MULTIPLE embedded/partial-page RASTER TABLE IMAGES inside hybrid/scanned PDFs and standalone images,
supporting dark headers with white text/borders, merged cells (hmerge + vmerge), multi-line cells, rotated headers,
and grayscale/rotated scans — while leaving genuine logos, stamps, icons & illustrations untouched!
"""

from __future__ import annotations

from collections import deque
import os
import re
import tempfile
from typing import Any

import numpy as np
import pymupdf
from PIL import Image, ImageFilter, ImageOps

from .arabic_ocr import (
    _fix_rtl_punctuation,
    _reconstruct_ocr_line,
    has_arabic,
    ocr_pages_with_word_boxes,
    sample_text_color_from_image,
    sanitize_xml_text,
)
from .font_registry import pick_best_fallback_font


def _cluster_1d(vals: list[float], tol: float) -> list[float]:
    if not vals:
        return []
    sv = sorted(vals)
    clusters: list[list[float]] = [[sv[0]]]
    for v in sv[1:]:
        if v - clusters[-1][-1] <= tol:
            clusters[-1].append(v)
        else:
            clusters.append([v])
    return [sum(c) / len(c) for c in clusters]


def _adaptive_threshold_dual(gray: np.ndarray, radius: int = 7, dark_bias: float = 9.0, bright_bias: float = 15.0) -> tuple[np.ndarray, np.ndarray]:
    """Fast vectorized O(H*W) adaptive mean threshold returning (dark_lines_mask, bright_lines_mask)."""
    h, w = gray.shape
    gf = gray.astype(np.float32)
    pad = np.pad(gf, radius, mode="edge")
    cs = np.cumsum(np.cumsum(pad, axis=0), axis=1)
    cs = np.pad(cs, ((1, 0), (1, 0)), mode="constant", constant_values=0.0)
    k = 2 * radius + 1
    sums = cs[k : k + h, k : k + w] - cs[0:h, k : k + w] - cs[k : k + h, 0:w] + cs[0:h, 0:w]
    mean = sums / float(k * k)
    dark_mask = gf < (mean - dark_bias)
    # Bright/white gridlines on dark/colored headers (local mean < 175)
    bright_mask = (gf > (mean + bright_bias)) & (mean < 185.0)
    return dark_mask, bright_mask


def _dilate_1d_axis1(mask: np.ndarray, radius: int) -> np.ndarray:
    if radius <= 0:
        return mask
    h, w = mask.shape
    pad = np.pad(mask.astype(np.int32), ((0, 0), (radius, radius)), mode="constant", constant_values=0)
    cs = np.cumsum(pad, axis=1)
    cs = np.pad(cs, ((0, 0), (1, 0)), mode="constant", constant_values=0)
    k = 2 * radius + 1
    return (cs[:, k : k + w] - cs[:, 0:w]) > 0


def _dilate_rect(mask: np.ndarray, rx: int, ry: int) -> np.ndarray:
    out = _dilate_1d_axis1(mask, rx)
    out = _dilate_1d_axis1(out.T, ry).T
    return out


def _morph_open_1d_horizontal(bw: np.ndarray, min_len: int) -> np.ndarray:
    """Keep ONLY horizontal runs of True pixels whose continuous length >= min_len (vectorized O(H*W)!)."""
    h, w = bw.shape
    if min_len <= 1 or w < min_len:
        return np.zeros_like(bw, dtype=bool)
    bridged = _dilate_1d_axis1(bw, 1)
    cs = np.cumsum(bridged.astype(np.int32), axis=1)
    cs = np.pad(cs, ((0, 0), (1, 0)), mode="constant", constant_values=0)
    eroded_valid = (cs[:, min_len:] - cs[:, :-min_len]) == min_len
    ew = eroded_valid.shape[1]
    diff = np.zeros((h, w + 1), dtype=np.int32)
    diff[:, :ew] += eroded_valid.astype(np.int32)
    diff[:, min_len : min_len + ew] -= eroded_valid.astype(np.int32)
    opened = np.cumsum(diff[:, :w], axis=1) > 0
    return opened & bridged


def _extract_runs_1d(mask: np.ndarray, axis: int, min_len_px: int, tol: float) -> tuple[list[float], list[tuple[float, float, float]]]:
    """Extract clustered line positions and (pos, start, end) segments from horizontal (axis=0) or vertical (axis=1) mask."""
    mat = mask if axis == 0 else mask.T
    nrows, ncols = mat.shape
    row_has = np.any(mat, axis=1)
    if not np.any(row_has):
        return [], []

    idx = np.flatnonzero(row_has)
    splits = np.where(np.diff(idx) > 2)[0] + 1
    bands = np.split(idx, splits)

    raw_coords: list[float] = []
    segs: list[tuple[float, float, float]] = []
    for band in bands:
        if len(band) > max(18, int(ncols * 0.12)):
            continue
        yc = float(band[0] + band[-1]) * 0.5
        proj = np.any(mat[band[0] : band[-1] + 1, :], axis=0)
        padded = np.concatenate(([False], proj, [False]))
        starts = np.flatnonzero(padded[1:] & ~padded[:-1])
        ends = np.flatnonzero(~padded[1:] & padded[:-1])
        for s0, e0 in zip(starts, ends):
            if (e0 - s0) >= min_len_px:
                raw_coords.append(yc)
                segs.append((yc, float(s0), float(e0)))

    coords = _cluster_1d(raw_coords, tol=tol)
    return coords, segs


def _rgb_to_hex(r: int, g: int, b: int) -> str:
    return f"{max(0, min(255, int(r))):02X}{max(0, min(255, int(g))):02X}{max(0, min(255, int(b))):02X}"


def _find_grid_components(grid_mask: np.ndarray, min_w: int, min_h: int) -> list[tuple[int, int, int, int]]:
    """Fast pure-NumPy coarse-grid connected component segmentation to isolate 1 or multiple tables on a page."""
    H, W = grid_mask.shape
    step = 4
    ch = (H + step - 1) // step
    cw = (W + step - 1) // step
    pad_h = ch * step - H
    pad_w = cw * step - W
    m_pad = np.pad(grid_mask, ((0, pad_h), (0, pad_w)), mode="constant", constant_values=False)
    coarse = m_pad.reshape(ch, step, cw, step).any(axis=(1, 3))
    # Dilate coarse grid by 1 cell (~4px) to bridge tiny line corner breaks within a single table
    coarse_d = _dilate_rect(coarse, rx=1, ry=1)

    visited = np.zeros_like(coarse_d, dtype=bool)
    ys_all, xs_all = np.nonzero(coarse_d)
    boxes: list[tuple[int, int, int, int]] = []

    for sy, sx in zip(ys_all.tolist(), xs_all.tolist()):
        if visited[sy, sx]:
            continue
        q = deque([(sy, sx)])
        visited[sy, sx] = True
        x0 = x1 = sx
        y0 = y1 = sy
        while q:
            cy, cx = q.popleft()
            if cx < x0:
                x0 = cx
            if cx > x1:
                x1 = cx
            if cy < y0:
                y0 = cy
            if cy > y1:
                y1 = cy
            for ny, nx in ((cy - 1, cx), (cy + 1, cx), (cy, cx - 1), (cy, cx + 1)):
                if 0 <= ny < ch and 0 <= nx < cw and coarse_d[ny, nx] and not visited[ny, nx]:
                    visited[ny, nx] = True
                    q.append((ny, nx))
        px0 = max(0, x0 * step - 4)
        py0 = max(0, y0 * step - 4)
        px1 = min(W, (x1 + 1) * step + 4)
        py1 = min(H, (y1 + 1) * step + 4)
        if (px1 - px0) >= min_w and (py1 - py0) >= min_h:
            boxes.append((px0, py0, px1, py1))

    boxes.sort(key=lambda b: (b[1], b[0]))
    return boxes


def _sample_cell_bg_rgb_and_lum(patch: np.ndarray, patch_gray: np.ndarray) -> tuple[int, int, int, int]:
    """Sample cell background color from the outer interior border ring + median (robust on dark headers with bold white text!)."""
    ph, pw = patch_gray.shape
    if ph >= 10 and pw >= 10:
        ring_mask = np.zeros((ph, pw), dtype=bool)
        b = min(4, max(2, min(ph, pw) // 6))
        ring_mask[:b, :] = True
        ring_mask[-b:, :] = True
        ring_mask[:, :b] = True
        ring_mask[:, -b:] = True
        ring_rgb = patch[ring_mask]
        ring_g = patch_gray[ring_mask]
        if len(ring_g) >= 12:
            bg_r = int(np.median(ring_rgb[:, 0]))
            bg_g = int(np.median(ring_rgb[:, 1]))
            bg_b = int(np.median(ring_rgb[:, 2]))
            bg_lum = int(np.median(ring_g))
            return bg_r, bg_g, bg_b, bg_lum
    bg_r = int(np.median(patch[:, :, 0]))
    bg_g = int(np.median(patch[:, :, 1]))
    bg_b = int(np.median(patch[:, :, 2]))
    bg_lum = int(np.median(patch_gray))
    return bg_r, bg_g, bg_b, bg_lum


def _reconstruct_single_table_component(
    work_im: Image.Image,
    arr: np.ndarray,
    gray: np.ndarray,
    h_mask: np.ndarray,
    v_mask: np.ndarray,
    comp_box: tuple[int, int, int, int],
    page_bbox: pymupdf.Rect,
    tmp_dir: str,
    tag: str,
    min_area_frac: float = 0.04,
) -> dict[str, Any] | None:
    """Reconstruct one isolated ruled table component inside `(cx0, cy0, cx1, cy1)`."""
    H, W = arr.shape[:2]
    bx0, by0, bx1, by1 = comp_box

    sub_h = h_mask[by0:by1, bx0:bx1]
    sub_v = v_mask[by0:by1, bx0:bx1]
    inter = sub_h & sub_v
    iy_rel, ix_rel = np.nonzero(inter)
    if len(ix_rel) < 16:
        return None

    gx0 = bx0 + int(np.min(ix_rel))
    gx1 = bx0 + int(np.max(ix_rel)) + 1
    gy0 = by0 + int(np.min(iy_rel))
    gy1 = by0 + int(np.max(iy_rel)) + 1
    gw = gx1 - gx0
    gh = gy1 - gy0

    if gw < max(120, int(W * 0.22)) or gh < max(60, int(H * 0.08)):
        return None
    if (gw * gh) < (W * H * min_area_frac):
        return None

    ix_cl = _cluster_1d((bx0 + ix_rel).astype(float).tolist(), tol=max(8.0, gw * 0.015))
    iy_cl = _cluster_1d((by0 + iy_rel).astype(float).tolist(), tol=max(8.0, gh * 0.015))
    if len(ix_cl) < 3 or len(iy_cl) < 3:
        return None

    h_mask_t = np.zeros_like(h_mask)
    v_mask_t = np.zeros_like(v_mask)
    h_mask_t[gy0:gy1, gx0:gx1] = h_mask[gy0:gy1, gx0:gx1]
    v_mask_t[gy0:gy1, gx0:gx1] = v_mask[gy0:gy1, gx0:gx1]

    min_h_seg = max(40, int(gw * 0.12))
    min_v_seg = max(32, int(gh * 0.12))
    y_tol = max(6.0, gh * 0.008)
    x_tol = max(6.0, gw * 0.010)

    row_ys_px, h_segs_px = _extract_runs_1d(h_mask_t, axis=0, min_len_px=min_h_seg, tol=y_tol)
    col_xs_px, v_segs_px = _extract_runs_1d(v_mask_t, axis=1, min_len_px=min_v_seg, tol=x_tol)

    long_h = sum(1 for (_y, x0s, x1s) in h_segs_px if (x1s - x0s) >= gw * 0.62)
    long_v = sum(1 for (_x, y0s, y1s) in v_segs_px if (y1s - y0s) >= gh * 0.62)
    if long_h < 2 or long_v < 2:
        return None

    if not row_ys_px or abs(row_ys_px[0] - gy0) > y_tol * 2:
        row_ys_px = [float(gy0)] + row_ys_px
    if abs(row_ys_px[-1] - gy1) > y_tol * 2:
        row_ys_px.append(float(gy1))
    if not col_xs_px or abs(col_xs_px[0] - gx0) > x_tol * 2:
        col_xs_px = [float(gx0)] + col_xs_px
    if abs(col_xs_px[-1] - gx1) > x_tol * 2:
        col_xs_px.append(float(gx1))

    min_cw = max(14.0, gw * 0.020)
    min_rh = max(12.0, gh * 0.012)
    col_xs_px = [col_xs_px[0]] + [x for i, x in enumerate(col_xs_px[1:], 1) if (x - col_xs_px[i - 1]) >= min_cw]
    row_ys_px = [row_ys_px[0]] + [y for i, y in enumerate(row_ys_px[1:], 1) if (y - row_ys_px[i - 1]) >= min_rh]

    R = len(row_ys_px) - 1
    C = len(col_xs_px) - 1
    if R < 2 or C < 2 or R > 180 or C > 30:
        return None

    # Detect exact horizontal & vertical dividers directly from dual-polarity binary line masks
    has_h_div = [[True for _ in range(C)] for _ in range(R)]
    for r_i in range(1, R):
        yb = int(round(row_ys_px[r_i]))
        y_lo = max(0, yb - 6)
        y_hi = min(H, yb + 7)
        for c_i in range(C):
            x_lo = int(round(col_xs_px[c_i] + max(3.0, (col_xs_px[c_i + 1] - col_xs_px[c_i]) * 0.14)))
            x_hi = int(round(col_xs_px[c_i + 1] - max(3.0, (col_xs_px[c_i + 1] - col_xs_px[c_i]) * 0.14)))
            if x_hi <= x_lo:
                continue
            band = h_mask_t[y_lo:y_hi, x_lo:x_hi]
            cov = float(np.mean(np.any(band, axis=0)))
            has_h_div[r_i][c_i] = cov >= 0.40

    has_v_div = [[True for _ in range(C)] for _ in range(R)]
    for r_i in range(R):
        y_lo = int(round(row_ys_px[r_i] + max(3.0, (row_ys_px[r_i + 1] - row_ys_px[r_i]) * 0.14)))
        y_hi = int(round(row_ys_px[r_i + 1] - max(3.0, (row_ys_px[r_i + 1] - row_ys_px[r_i]) * 0.14)))
        if y_hi <= y_lo:
            continue
        for c_i in range(1, C):
            xb = int(round(col_xs_px[c_i]))
            x_lo = max(0, xb - 6)
            x_hi = min(W, xb + 7)
            band = v_mask_t[y_lo:y_hi, x_lo:x_hi]
            cov = float(np.mean(np.any(band, axis=1)))
            has_v_div[r_i][c_i] = cov >= 0.40

    # Inherit strong body column dividers into solid dark header rows if dividers were hidden inside dark fill
    if R >= 2:
        hy0 = int(round(row_ys_px[0] + 4))
        hy1 = int(round(row_ys_px[1] - 4))
        hx0 = int(round(col_xs_px[0] + 4))
        hx1 = int(round(col_xs_px[-1] - 4))
        if hy1 > hy0 and hx1 > hx0:
            hdr_med_lum = float(np.median(gray[hy0:hy1, hx0:hx1]))
            if hdr_med_lum < 125.0:
                for c_i in range(1, C):
                    if not has_v_div[0][c_i]:
                        body_votes = sum(1 for rr in range(1, R) if has_v_div[rr][c_i])
                        if body_votes >= max(1, int((R - 1) * 0.65)):
                            has_v_div[0][c_i] = True

    # Build clean non-overlapping rectangular merged cell spans
    covered = [[False for _ in range(C)] for _ in range(R)]
    merged_cells: list[tuple[int, int, int, int]] = []
    vmerge: list[list[str | None]] = [[None for _ in range(C)] for _ in range(R)]
    hmerge: list[list[int]] = [[1 for _ in range(C)] for _ in range(R)]

    for r_i in range(R):
        for c_i in range(C):
            if covered[r_i][c_i]:
                continue
            c_end = c_i + 1
            while c_end < C and (not covered[r_i][c_end]) and (not has_v_div[r_i][c_end]):
                c_end += 1
            r_end = r_i + 1
            while r_end < R:
                ok_row = True
                for cc in range(c_i, c_end):
                    if covered[r_end][cc] or has_h_div[r_end][cc]:
                        ok_row = False
                        break
                if ok_row:
                    for cc in range(c_i + 1, c_end):
                        if has_v_div[r_end][cc]:
                            ok_row = False
                            break
                if not ok_row:
                    break
                r_end += 1

            r_span = r_end - r_i
            c_span = c_end - c_i
            merged_cells.append((r_i, c_i, r_span, c_span))
            for rr in range(r_i, r_end):
                for cc in range(c_i, c_end):
                    covered[rr][cc] = True
                    hmerge[rr][cc] = c_span if cc == c_i else 0
                    if r_span > 1:
                        vmerge[rr][cc] = "restart" if rr == r_i else "continue"

    # Estimate border color from dark grid line pixels
    grid_mask = h_mask_t | v_mask_t
    line_px = arr[grid_mask]
    if len(line_px) > 10:
        med_b = np.median(line_px, axis=0)
        border_hex = _rgb_to_hex(int(med_b[0]), int(med_b[1]), int(med_b[2]))
    else:
        border_hex = "666666"

    # Sample cell fills (border-ring median!) & prepare OCR crops
    cell_fills: list[list[str | None]] = [[None for _ in range(C)] for _ in range(R)]
    # tuple: (r0, c0, r_span, c_span, img_path, is_rot, px_box, crop_scale)
    ocr_jobs: list[tuple[int, int, int, int, str, bool, tuple[int, int, int, int], float]] = []

    for idx_cell, (r0, c0, r_span, c_span) in enumerate(merged_cells):
        x0_p = int(round(col_xs_px[c0]))
        y0_p = int(round(row_ys_px[r0]))
        x1_p = int(round(col_xs_px[c0 + c_span]))
        y1_p = int(round(row_ys_px[r0 + r_span]))
        cw_p = x1_p - x0_p
        ch_p = y1_p - y0_p
        if cw_p < 8 or ch_p < 8:
            continue

        ix = min(6, max(3, cw_p // 14))
        iy = min(6, max(3, ch_p // 14))
        cx0, cy0 = x0_p + ix, y0_p + iy
        cx1, cy1 = x1_p - ix, y1_p - iy
        if cx1 <= cx0 + 4 or cy1 <= cy0 + 4:
            continue

        patch = arr[cy0:cy1, cx0:cx1]
        patch_gray = gray[cy0:cy1, cx0:cx1]

        bg_r, bg_g, bg_b, bg_lum = _sample_cell_bg_rgb_and_lum(patch, patch_gray)
        if min(bg_r, bg_g, bg_b) < 238 and (255 - min(bg_r, bg_g, bg_b)) > 16:
            fhex = _rgb_to_hex(bg_r, bg_g, bg_b)
            for rr in range(r0, r0 + r_span):
                for cc in range(c0, c0 + c_span):
                    cell_fills[rr][cc] = fhex

        ink_mask = np.abs(patch_gray.astype(np.int16) - bg_lum) >= 36
        if int(np.sum(ink_mask)) < 14:
            continue

        cell_gray = Image.fromarray(patch_gray)
        if bg_lum < 128:
            cell_gray = ImageOps.invert(cell_gray)
        cell_pil = ImageOps.autocontrast(cell_gray, cutoff=1).convert("RGB")
        up = 1.0
        if cell_pil.height < 84 or cell_pil.width < 84:
            up = min(3.5, max(84.0 / max(1, cell_pil.height), 84.0 / max(1, cell_pil.width)))
            cell_pil = cell_pil.resize((int(cell_pil.width * up), int(cell_pil.height * up)), Image.Resampling.BICUBIC)
        cell_pil = ImageOps.expand(cell_pil, border=28, fill=(255, 255, 255))
        cp = os.path.join(tmp_dir, f"{tag}_c_{idx_cell}_h.png")
        cell_pil.save(cp, format="PNG")
        ocr_jobs.append((r0, c0, r_span, c_span, cp, False, (cx0, cy0, cx1, cy1), up))

        # Test BOTH -90° and +90° for tall narrow merged vertical header cells!
        if ch_p > cw_p * 1.9 and r_span >= 2:
            for deg_tag, deg in (("rn90", -90), ("rp90", 90)):
                rot_g = Image.fromarray(patch_gray).rotate(deg, expand=True)
                if bg_lum < 128:
                    rot_g = ImageOps.invert(rot_g)
                rot_im = ImageOps.autocontrast(rot_g, cutoff=1).convert("RGB")
                r_up = 1.0
                if rot_im.height < 84:
                    r_up = min(3.5, 84.0 / max(1, rot_im.height))
                    rot_im = rot_im.resize((int(rot_im.width * r_up), int(rot_im.height * r_up)), Image.Resampling.BICUBIC)
                rot_im = ImageOps.expand(rot_im, border=28, fill=(255, 255, 255))
                cp_rot = os.path.join(tmp_dir, f"{tag}_c_{idx_cell}_{deg_tag}.png")
                rot_im.save(cp_rot, format="PNG")
                ocr_jobs.append((r0, c0, r_span, c_span, cp_rot, True, (cx0, cy0, cx1, cy1), r_up))

    # Dual-language batched OCR returning structured line+word boxes (preserves multi-line cells & real word heights!)
    ocr_paths = [j[4] for j in ocr_jobs]
    pages_ar = ocr_pages_with_word_boxes(ocr_paths, lang_tag="ar-SA") if ocr_paths else []

    def _lines_to_text_and_h(line_list: list[dict], scale_used: float) -> tuple[str, float]:
        txt_lines: list[str] = []
        word_hs: list[float] = []
        for ln in line_list:
            lt = _reconstruct_ocr_line(ln)
            if lt:
                txt_lines.append(lt)
            for w in ln.get("words") or []:
                wh = float(w.get("h", 0.0))
                if wh > 2.0:
                    word_hs.append(wh / max(0.5, scale_used))
        med_h = float(np.median(word_hs)) if word_hs else 0.0
        return "\n".join(txt_lines).strip(), med_h

    def _count_ar(s: str) -> int:
        return sum(1 for ch in s if "\u0600" <= ch <= "\u06FF")

    def _count_en(s: str) -> int:
        return sum(1 for ch in s if "a" <= ch.lower() <= "z")

    ar_parsed = [_lines_to_text_and_h(pl, ocr_jobs[i][7]) for i, pl in enumerate(pages_ar)]
    en_indices = [idx for idx, (txt, _mh) in enumerate(ar_parsed) if _count_ar(txt) <= 2]
    final_parsed = list(ar_parsed)
    if en_indices:
        en_paths = [ocr_paths[i] for i in en_indices]
        pages_en = ocr_pages_with_word_boxes(en_paths, lang_tag="en-US")
        for idx, pl_en in zip(en_indices, pages_en):
            en_txt, en_mh = _lines_to_text_and_h(pl_en, ocr_jobs[idx][7])
            ar_txt = ar_parsed[idx][0]
            if en_txt and (_count_ar(ar_txt) == 0 or _count_en(en_txt) >= 2):
                final_parsed[idx] = (en_txt, en_mh)

    best_cell_txt: dict[tuple[int, int], tuple[str, tuple[int, int, int, int], float]] = {}
    for job, (raw_txt, med_word_h_px) in zip(ocr_jobs, final_parsed):
        r0, c0, _rs, _cs, _cp, is_rot, px_box, _up = job
        cleaned_lines: list[str] = []
        for ln_part in (raw_txt or "").splitlines():
            p = sanitize_xml_text(ln_part).strip()
            if not p:
                continue
            if has_arabic(p):
                p = _fix_rtl_punctuation(p, is_ocr=True).strip()
            else:
                p = re.sub(r"\s{2,}", " ", p)
                p = re.sub(r"\(\s+", "(", p)
                p = re.sub(r"\s+\)", ")", p)
            if p:
                cleaned_lines.append(p)
        cleaned = "\n".join(cleaned_lines).strip()
        if not cleaned:
            continue
        key = (r0, c0)
        prev = best_cell_txt.get(key)
        if prev is None:
            best_cell_txt[key] = (cleaned, px_box, med_word_h_px)
        else:
            def _score(s: str) -> int:
                return sum(2 if "\u0600" <= ch <= "\u06FF" else (1 if ch.isalnum() else 0) for ch in s)

            if _score(cleaned) > _score(prev[0]) + (2 if is_rot else 0):
                best_cell_txt[key] = (cleaned, px_box, med_word_h_px)

    real_word_cells = sum(
        1 for (txt_c, _bx, _mh) in best_cell_txt.values()
        if sum(1 for ch in txt_c if ch.isalpha()) >= 2
    )
    if real_word_cells < 2 and len(ocr_jobs) >= 4:
        return None

    sx = float(page_bbox.width) / float(W)
    sy = float(page_bbox.height) / float(H)
    col_xs_pt = [float(page_bbox.x0) + x * sx for x in col_xs_px]
    row_ys_pt = [float(page_bbox.y0) + y * sy for y in row_ys_px]
    tb_pt = pymupdf.Rect(col_xs_pt[0], row_ys_pt[0], col_xs_pt[-1], row_ys_pt[-1])

    cell_lines: dict[tuple[int, int], list[dict[str, Any]]] = {}
    ar_fb = pick_best_fallback_font(is_arabic=True)
    en_fb = pick_best_fallback_font(is_arabic=False)

    for (r0, c0, r_span, c_span) in merged_cells:
        hit = best_cell_txt.get((r0, c0))
        if not hit:
            continue
        txt, px_box, med_word_h_px = hit
        x0_pt, x1_pt = col_xs_pt[c0], col_xs_pt[c0 + c_span]
        y0_pt, y1_pt = row_ys_pt[r0], row_ys_pt[r0 + r_span]
        cell_h_pt = max(10.0, y1_pt - y0_pt)
        col_int = sample_text_color_from_image(work_im, px_box)
        parts = [p.strip() for p in txt.splitlines() if p.strip()] or [txt]
        n_lns = len(parts)
        if med_word_h_px > 2.0:
            est_sz = max(7.0, min(18.0, med_word_h_px * sy * 0.82))
        else:
            est_sz = max(7.5, min(13.0, (cell_h_pt / max(1, n_lns)) * 0.56))
        step_y = cell_h_pt / max(1, n_lns)
        lns_out: list[dict[str, Any]] = []
        for pi_l, part in enumerate(parts):
            ly0 = y0_pt + pi_l * step_y + 1.5
            ly1 = min(y1_pt - 1.0, ly0 + step_y - 2.0)
            part_font = ar_fb if has_arabic(part) else en_fb
            lns_out.append({
                "bbox": [x0_pt + 2.0, ly0, x1_pt - 2.0, max(ly0 + 6.0, ly1)],
                "spans": [{
                    "text": part,
                    "size": est_sz,
                    "color": col_int,
                    "font": part_font,
                    "flags": 16 if r0 == 0 else 0,
                    "_rescued": True,
                }],
                "size": est_sz,
                "color": col_int,
                "font": part_font,
                "flags": 16 if r0 == 0 else 0,
            })
        cell_lines[(r0, c0)] = lns_out

    return {
        "bbox": tb_pt,
        "col_xs": col_xs_pt,
        "row_ys": row_ys_pt,
        "rows": R,
        "cols": C,
        "cell_fills": cell_fills,
        "vmerge": vmerge,
        "hmerge": hmerge,
        "merged_cells": merged_cells,
        "border_hex": border_hex,
        "border_pt": 0.85,
        "outer_border_pt": 1.2,
        "drawing_indices": set(),
        "buildable": True,
        "is_raster_table": True,
        "raster_cell_lines": cell_lines,
        "source_image_rect": page_bbox,
    }


def detect_raster_tables_in_image(
    im_rgb: Image.Image,
    page_bbox: pymupdf.Rect,
    tmp_dir: str,
    tag: str = "rtbl",
    allow_partial_page: bool = True,
) -> list[dict[str, Any]]:
    """Detect ALL genuine ruled tables inside a raster image (single full-page OR multiple partial-page tables)."""
    orig_w, orig_h = im_rgb.size
    if orig_w < 80 or orig_h < 60:
        return []

    scale_up = 1.0
    if max(orig_w, orig_h) < 1100:
        scale_up = min(2.5, 1400.0 / max(orig_w, orig_h))
    elif max(orig_w, orig_h) > 2600:
        scale_up = 2200.0 / max(orig_w, orig_h)

    if abs(scale_up - 1.0) > 0.05:
        work_im = im_rgb.resize(
            (max(1, int(round(orig_w * scale_up))), max(1, int(round(orig_h * scale_up)))),
            Image.Resampling.LANCZOS,
        )
    else:
        work_im = im_rgb

    arr = np.array(work_im, dtype=np.uint8)
    H, W = arr.shape[:2]
    gray_pil = work_im.convert("L").filter(ImageFilter.GaussianBlur(radius=0.6))
    gray = np.array(gray_pil, dtype=np.uint8)

    bright_ratio = float(np.mean(gray >= 180))
    if bright_ratio < 0.35:
        return []

    dark_bw, bright_bw = _adaptive_threshold_dual(gray, radius=7, dark_bias=9.0, bright_bias=15.0)

    h_klen = max(46, min(100, int(W * 0.075)))
    v_klen = max(36, min(80, int(H * 0.065)))

    # Dual-polarity morph open: finds both dark borders AND white borders on dark/colored headers!
    h_dark = _morph_open_1d_horizontal(dark_bw, h_klen)
    h_bright = _morph_open_1d_horizontal(bright_bw, h_klen)
    h_mask = _dilate_rect(h_dark | h_bright, rx=4, ry=1)

    v_dark = _morph_open_1d_horizontal(dark_bw.T, v_klen).T
    v_bright = _morph_open_1d_horizontal(bright_bw.T, max(24, v_klen // 2)).T
    v_mask = _dilate_rect(v_dark | v_bright, rx=1, ry=4)

    inter = h_mask & v_mask
    if int(np.count_nonzero(inter)) < 16:
        return []

    grid_union = h_mask | v_mask
    if allow_partial_page:
        comps = _find_grid_components(
            grid_union,
            min_w=max(120, int(W * 0.22)),
            min_h=max(60, int(H * 0.08)),
        )
        min_area = 0.04
    else:
        comps = [(0, 0, W, H)]
        min_area = 0.25

    tables: list[dict[str, Any]] = []
    for ci, comp in enumerate(comps):
        rtbl = _reconstruct_single_table_component(
            work_im, arr, gray, h_mask, v_mask, comp, page_bbox, tmp_dir,
            tag=f"{tag}_t{ci}", min_area_frac=min_area,
        )
        if rtbl is not None:
            tables.append(rtbl)

    return tables


def detect_raster_table_in_image(
    im_rgb: Image.Image,
    page_bbox: pymupdf.Rect,
    tmp_dir: str,
    tag: str = "rtbl",
) -> dict[str, Any] | None:
    """Backward-compatible helper returning the primary detected raster table (or None)."""
    tables = detect_raster_tables_in_image(im_rgb, page_bbox, tmp_dir, tag=tag, allow_partial_page=True)
    return tables[0] if tables else None


def detect_tables_in_image_file(img_path: str) -> list[dict[str, Any]]:
    """Standalone helper: EXIF-normalize any image file and detect all editable raster tables inside it."""
    with Image.open(img_path) as raw_im:
        im = ImageOps.exif_transpose(raw_im)
        if "A" in im.getbands() or (im.mode == "P" and "transparency" in im.info):
            rgba = im.convert("RGBA")
            bg = Image.new("RGB", rgba.size, (255, 255, 255))
            bg.paste(rgba, mask=rgba.split()[3])
            im_rgb = bg
        else:
            im_rgb = im.convert("RGB")
        dpi = raw_im.info.get("dpi")
        eff_dpi = float(dpi[0]) if isinstance(dpi, (tuple, list)) and len(dpi) >= 2 and 50.0 <= float(dpi[0]) <= 600.0 else 150.0
        w_pt = im_rgb.width * 72.0 / eff_dpi
        h_pt = im_rgb.height * 72.0 / eff_dpi
        page_bbox = pymupdf.Rect(0.0, 0.0, w_pt, h_pt)

    with tempfile.TemporaryDirectory(prefix="cdrop_imgtbl_") as td:
        return detect_raster_tables_in_image(im_rgb, page_bbox, td, tag="imgtbl", allow_partial_page=True)


def _has_non_trivial_transform(info: dict) -> bool:
    tr = info.get("transform")
    if not tr or len(tr) < 4:
        return False
    a, b, c, d = float(tr[0]), float(tr[1]), float(tr[2]), float(tr[3])
    # Rotated or flipped if off-diagonals non-zero or diagonals negative
    return abs(b) > 1e-3 or abs(c) > 1e-3 or a < 0 or d < 0


def detect_raster_tables_on_page(
    page: pymupdf.Page,
    doc: pymupdf.Document,
    tmp_dir: str,
    existing_tables: list[dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], list[pymupdf.Rect]]:
    """Scan embedded raster images on a PDF page and reconstruct ALL rasterized tables into true editable tables."""
    pr = page.rect
    existing_rects = [t["bbox"] for t in (existing_tables or [])]
    img_infos = page.get_image_info(xrefs=True) or []
    found_tables: list[dict[str, Any]] = []
    suppressed_rects: list[pymupdf.Rect] = []
    seen: set[tuple[int, int, int, int]] = set()

    for idx, info in enumerate(img_infos):
        bbox = info.get("bbox")
        if not bbox:
            continue
        ir = pymupdf.Rect(bbox) & pr
        if ir.is_empty or ir.width < 110.0 or ir.height < 60.0:
            continue
        if any((er & ir).get_area() > 0.45 * ir.get_area() for er in existing_rects):
            continue
        key = (int(round(ir.x0)), int(round(ir.y0)), int(round(ir.x1)), int(round(ir.y1)))
        if key in seen:
            continue
        seen.add(key)

        xref = int(info.get("xref") or 0)
        im_rgb: Image.Image | None = None
        use_visual_crop = _has_non_trivial_transform(info) or (xref <= 0)
        if not use_visual_crop:
            try:
                im_meta = doc.extract_image(xref)
                if im_meta and int(im_meta.get("smask") or 0) > 0:
                    use_visual_crop = True
            except Exception:
                pass

        if not use_visual_crop and xref > 0:
            try:
                pix = pymupdf.Pixmap(doc, xref)
                if pix.n - pix.alpha != 3:
                    pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
                if pix.alpha:
                    bg = Image.new("RGB", (pix.width, pix.height), (255, 255, 255))
                    rgba = Image.frombytes("RGBA", [pix.width, pix.height], pix.samples)
                    bg.paste(rgba, mask=rgba.split()[3])
                    im_rgb = bg
                else:
                    im_rgb = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
            except Exception:
                im_rgb = None

        if im_rgb is None:
            try:
                pix = page.get_pixmap(clip=ir, dpi=220, alpha=False)
                im_rgb = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
            except Exception:
                continue

        rtables = detect_raster_tables_in_image(im_rgb, ir, tmp_dir, tag=f"p{page.number}_r{idx}", allow_partial_page=True)
        for rtbl in rtables:
            found_tables.append(rtbl)
            # Suppress ONLY the exact table bbox (or whole image if table covers >=80% of it)
            if rtbl["bbox"].get_area() >= ir.get_area() * 0.80:
                suppressed_rects.append(ir)
            else:
                suppressed_rects.append(rtbl["bbox"])

    return found_tables, suppressed_rects
