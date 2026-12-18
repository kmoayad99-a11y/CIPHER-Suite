"""Pure NumPy + PIL Raster Table Detector & Cell-by-Cell Reconstructor for CIPHER Drop.

Zero OpenCV dependency (ultra-fast vectorized NumPy, works 100% inside standalone frozen EXE!).
Detects embedded RASTER TABLE IMAGES inside hybrid or scanned PDFs (like medical forms,
scanned spreadsheets, government forms where the table was pasted as an image inside a PDF!),
while strictly leaving genuine logos, stamps, icons, illustrations & coloring pages untouched!
"""

from __future__ import annotations

import os
import re
from typing import Any

import numpy as np
import pymupdf
from PIL import Image, ImageFilter, ImageOps

from .arabic_ocr import (
    _fix_rtl_punctuation,
    has_arabic,
    ocr_image_batch,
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


def _adaptive_threshold_inv(gray: np.ndarray, radius: int = 7, c_bias: float = 10.0) -> np.ndarray:
    """Fast vectorized O(H*W) adaptive mean threshold (dark lines/text -> True, light paper -> False)."""
    h, w = gray.shape
    pad = np.pad(gray.astype(np.float32), radius, mode="edge")
    # 2D integral image via cumulative sums
    cs = np.cumsum(np.cumsum(pad, axis=0), axis=1)
    cs = np.pad(cs, ((1, 0), (1, 0)), mode="constant", constant_values=0.0)
    k = 2 * radius + 1
    sums = cs[k : k + h, k : k + w] - cs[0:h, k : k + w] - cs[k : k + h, 0:w] + cs[0:h, 0:w]
    mean = sums / float(k * k)
    return gray.astype(np.float32) < (mean - c_bias)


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
    # Bridge tiny 1px anti-aliasing gaps along the line before measuring run length
    bridged = _dilate_1d_axis1(bw, 1)
    # Erosion by min_len via horizontal sliding sum == min_len
    cs = np.cumsum(bridged.astype(np.int32), axis=1)
    cs = np.pad(cs, ((0, 0), (1, 0)), mode="constant", constant_values=0)
    eroded_valid = (cs[:, min_len:] - cs[:, :-min_len]) == min_len  # shape (h, w - min_len + 1)
    # Dilate back to full run span using difference array!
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
    # Find row bands containing active line pixels
    row_has = np.any(mat, axis=1)
    if not np.any(row_has):
        return [], []

    # Group contiguous True rows into thin horizontal line bands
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
        # Extract contiguous True intervals along proj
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


def detect_raster_table_in_image(
    im_rgb: Image.Image,
    page_bbox: pymupdf.Rect,
    tmp_dir: str,
    tag: str = "rtbl",
) -> dict[str, Any] | None:
    """Analyze a single embedded raster image; if it contains a genuine ruled table, reconstruct its full grid + OCR text."""
    orig_w, orig_h = im_rgb.size
    if orig_w < 80 or orig_h < 60:
        return None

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

    # Reject dark photos / colorful illustrations: real tables/forms have mostly light paper background (>= 45% bright pixels)
    bright_ratio = float(np.mean(gray >= 185))
    if bright_ratio < 0.45:
        return None

    bw = _adaptive_threshold_inv(gray, radius=7, c_bias=10.0)

    # Pure-NumPy horizontal & vertical morphological line isolation:
    # Keep vertical kernel >= 44px (taller than any capital letter 'I'/'P'/'(' at 200 DPI!) so letters NEVER become fake columns!
    h_klen = max(50, min(110, int(W * 0.085)))
    v_klen = max(44, min(90, int(H * 0.085)))

    h_mask = _morph_open_1d_horizontal(bw, h_klen)
    h_mask = _dilate_rect(h_mask, rx=4, ry=1)

    v_mask = _morph_open_1d_horizontal(bw.T, v_klen).T
    v_mask = _dilate_rect(v_mask, rx=1, ry=4)

    # Require genuine grid intersections (proves it's a ruled table grid, NOT decorative underline/sidebar!)
    inter = h_mask & v_mask
    iy_all, ix_all = np.nonzero(inter)
    if len(ix_all) < 25:
        return None

    # Grid bounding box from actual intersections (immune to stray outer margins/headers!)
    gx0 = int(np.min(ix_all))
    gx1 = int(np.max(ix_all)) + 1
    gy0 = int(np.min(iy_all))
    gy1 = int(np.max(iy_all)) + 1
    gw = gx1 - gx0
    gh = gy1 - gy0

    # Rule A: A standalone raster table image must have the grid cover a substantial portion of the image
    # (prevents small checkered/quilt/window drawings inside a coloring page or illustration from destroying the artwork!)
    if gw < W * 0.52 or gh < H * 0.40 or (gw * gh) < (W * H * 0.38):
        return None

    # Count distinct clustered intersection grid points (must have >= 6 intersections)
    ix_cl = _cluster_1d(ix_all.astype(float).tolist(), tol=max(8.0, gw * 0.015))
    iy_cl = _cluster_1d(iy_all.astype(float).tolist(), tol=max(8.0, gh * 0.015))
    if len(ix_cl) < 3 or len(iy_cl) < 3:
        return None

    # Restrict masks strictly to table bounding box
    h_mask_t = np.zeros_like(h_mask)
    v_mask_t = np.zeros_like(v_mask)
    h_mask_t[gy0:gy1, gx0:gx1] = h_mask[gy0:gy1, gx0:gx1]
    v_mask_t[gy0:gy1, gx0:gx1] = v_mask[gy0:gy1, gx0:gx1]

    min_h_seg = max(48, int(gw * 0.14))
    min_v_seg = max(44, int(gh * 0.14))
    y_tol = max(6.0, gh * 0.008)
    x_tol = max(6.0, gw * 0.010)

    row_ys_px, h_segs_px = _extract_runs_1d(h_mask_t, axis=0, min_len_px=min_h_seg, tol=y_tol)
    col_xs_px, v_segs_px = _extract_runs_1d(v_mask_t, axis=1, min_len_px=min_v_seg, tol=x_tol)

    # Rule B: Require crisp straight full-span table lines (at least 2 horizontal lines >= 65% of table width
    # AND at least 2 vertical lines >= 65% of table height) -> rejects curved/wavy hand-drawn illustrations!
    long_h = sum(1 for (_y, x0s, x1s) in h_segs_px if (x1s - x0s) >= gw * 0.65)
    long_v = sum(1 for (_x, y0s, y1s) in v_segs_px if (y1s - y0s) >= gh * 0.65)
    if long_h < 2 or long_v < 2:
        return None

    # Ensure outer bounds are included if close to grid extremes
    if not row_ys_px or abs(row_ys_px[0] - gy0) > y_tol * 2:
        row_ys_px = [float(gy0)] + row_ys_px
    if abs(row_ys_px[-1] - gy1) > y_tol * 2:
        row_ys_px.append(float(gy1))
    if not col_xs_px or abs(col_xs_px[0] - gx0) > x_tol * 2:
        col_xs_px = [float(gx0)] + col_xs_px
    if abs(col_xs_px[-1] - gx1) > x_tol * 2:
        col_xs_px.append(float(gx1))

    # Drop accidental sliver rows/cols
    min_cw = max(14.0, gw * 0.022)
    min_rh = max(12.0, gh * 0.014)
    col_xs_px = [col_xs_px[0]] + [x for i, x in enumerate(col_xs_px[1:], 1) if (x - col_xs_px[i - 1]) >= min_cw]
    row_ys_px = [row_ys_px[0]] + [y for i, y in enumerate(row_ys_px[1:], 1) if (y - row_ys_px[i - 1]) >= min_rh]

    R = len(row_ys_px) - 1
    C = len(col_xs_px) - 1
    if R < 2 or C < 2 or R > 45 or C > 16:
        return None

    # Detect exact horizontal & vertical dividers directly from the binary line masks!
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
            has_h_div[r_i][c_i] = cov >= 0.42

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
            has_v_div[r_i][c_i] = cov >= 0.42

    # On solid dark header rows (e.g. navy/burgundy headers where dark gridlines blend into the dark fill),
    # inherit strong column dividers from the body rows below so header cells align 1-to-1 with body columns!
    if R >= 2:
        hy0 = int(round(row_ys_px[0] + 4))
        hy1 = int(round(row_ys_px[1] - 4))
        hx0 = int(round(col_xs_px[0] + 4))
        hx1 = int(round(col_xs_px[-1] - 4))
        if hy1 > hy0 and hx1 > hx0:
            hdr_med_lum = float(np.median(gray[hy0:hy1, hx0:hx1]))
            if hdr_med_lum < 115.0:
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

    # Estimate border color from grid line pixels
    grid_mask = h_mask_t | v_mask_t
    line_px = arr[grid_mask]
    if len(line_px) > 10:
        med_b = np.median(line_px, axis=0)
        border_hex = _rgb_to_hex(int(med_b[0]), int(med_b[1]), int(med_b[2]))
    else:
        border_hex = "666666"

    # Sample cell background fills & prepare OCR crops for all cells containing visible ink
    cell_fills: list[list[str | None]] = [[None for _ in range(C)] for _ in range(R)]
    ocr_jobs: list[tuple[int, int, int, int, str, bool, tuple[int, int, int, int]]] = []

    for idx_cell, (r0, c0, r_span, c_span) in enumerate(merged_cells):
        x0_p = int(round(col_xs_px[c0]))
        y0_p = int(round(row_ys_px[r0]))
        x1_p = int(round(col_xs_px[c0 + c_span]))
        y1_p = int(round(row_ys_px[r0 + r_span]))
        cw_p = x1_p - x0_p
        ch_p = y1_p - y0_p
        if cw_p < 8 or ch_p < 8:
            continue

        # Inset just past the 2-5px grid border line (NEVER percentage-of-width, which chops left-aligned English text!)
        ix = min(6, max(3, cw_p // 14))
        iy = min(6, max(3, ch_p // 14))
        cx0, cy0 = x0_p + ix, y0_p + iy
        cx1, cy1 = x1_p - ix, y1_p - iy
        if cx1 <= cx0 + 4 or cy1 <= cy0 + 4:
            continue

        patch = arr[cy0:cy1, cx0:cx1]
        patch_gray = gray[cy0:cy1, cx0:cx1]

        bg_r = int(np.percentile(patch[:, :, 0], 75))
        bg_g = int(np.percentile(patch[:, :, 1], 75))
        bg_b = int(np.percentile(patch[:, :, 2], 75))
        if min(bg_r, bg_g, bg_b) < 238 and (255 - min(bg_r, bg_g, bg_b)) > 16:
            fhex = _rgb_to_hex(bg_r, bg_g, bg_b)
            for rr in range(r0, r0 + r_span):
                for cc in range(c0, c0 + c_span):
                    cell_fills[rr][cc] = fhex

        bg_lum = int(np.percentile(patch_gray, 75))
        ink_mask = np.abs(patch_gray.astype(np.int16) - bg_lum) >= 38
        if int(np.sum(ink_mask)) < 14:
            continue

        cell_gray = Image.fromarray(patch_gray)
        if bg_lum < 120:
            cell_gray = ImageOps.invert(cell_gray)
        cell_pil = ImageOps.autocontrast(cell_gray, cutoff=1).convert("RGB")
        if cell_pil.height < 84 or cell_pil.width < 84:
            up = min(3.5, max(84.0 / max(1, cell_pil.height), 84.0 / max(1, cell_pil.width)))
            cell_pil = cell_pil.resize((int(cell_pil.width * up), int(cell_pil.height * up)), Image.Resampling.BICUBIC)
        cell_pil = ImageOps.expand(cell_pil, border=28, fill=(255, 255, 255))
        cp = os.path.join(tmp_dir, f"{tag}_c_{idx_cell}_h.png")
        cell_pil.save(cp, format="PNG")
        ocr_jobs.append((r0, c0, r_span, c_span, cp, False, (cx0, cy0, cx1, cy1)))

        if ch_p > cw_p * 1.9 and r_span >= 2:
            rot_g = Image.fromarray(patch_gray).rotate(-90, expand=True)
            if bg_lum < 120:
                rot_g = ImageOps.invert(rot_g)
            rot_im = ImageOps.autocontrast(rot_g, cutoff=1).convert("RGB")
            if rot_im.height < 84:
                up = min(3.5, 84.0 / max(1, rot_im.height))
                rot_im = rot_im.resize((int(rot_im.width * up), int(rot_im.height * up)), Image.Resampling.BICUBIC)
            rot_im = ImageOps.expand(rot_im, border=28, fill=(255, 255, 255))
            cp_rot = os.path.join(tmp_dir, f"{tag}_c_{idx_cell}_r.png")
            rot_im.save(cp_rot, format="PNG")
            ocr_jobs.append((r0, c0, r_span, c_span, cp_rot, True, (cx0, cy0, cx1, cy1)))

    # Dual-language OCR: batched ar-SA, then en-US on any non-Arabic / <=2 Arabic char cells!
    ocr_paths = [j[4] for j in ocr_jobs]
    ocr_texts_ar = ocr_image_batch(ocr_paths, lang_tag="ar-SA") if ocr_paths else []

    def _count_ar(s: str) -> int:
        return sum(1 for ch in s if "\u0600" <= ch <= "\u06FF")

    def _count_en(s: str) -> int:
        return sum(1 for ch in s if "a" <= ch.lower() <= "z")

    en_indices = [idx for idx, txt in enumerate(ocr_texts_ar) if _count_ar(txt or "") <= 2]
    ocr_texts_final = list(ocr_texts_ar)
    if en_indices:
        en_paths = [ocr_paths[i] for i in en_indices]
        en_results = ocr_image_batch(en_paths, lang_tag="en-US")
        for idx, en_txt in zip(en_indices, en_results):
            en_clean = sanitize_xml_text(en_txt or "").strip()
            ar_clean = sanitize_xml_text(ocr_texts_ar[idx] or "").strip()
            if en_clean and (_count_ar(ar_clean) == 0 or _count_en(en_clean) >= 2):
                ocr_texts_final[idx] = en_clean

    best_cell_txt: dict[tuple[int, int], tuple[str, tuple[int, int, int, int]]] = {}
    for job, raw_txt in zip(ocr_jobs, ocr_texts_final):
        r0, c0, _rs, _cs, _cp, is_rot, px_box = job
        cleaned = sanitize_xml_text(raw_txt or "").strip()
        if has_arabic(cleaned):
            cleaned = _fix_rtl_punctuation(cleaned).strip()
        else:
            cleaned = re.sub(r"\s{2,}", " ", cleaned)
            cleaned = re.sub(r"\(\s+", "(", cleaned)
            cleaned = re.sub(r"\s+\)", ")", cleaned)
        if not cleaned:
            continue
        key = (r0, c0)
        prev = best_cell_txt.get(key)
        if prev is None:
            best_cell_txt[key] = (cleaned, px_box)
        else:
            def _score(s: str) -> int:
                return sum(2 if "\u0600" <= ch <= "\u06FF" else (1 if ch.isalnum() else 0) for ch in s)

            if _score(cleaned) > _score(prev[0]) + (2 if is_rot else 0):
                best_cell_txt[key] = (cleaned, px_box)

    # Rule C: Require genuine text cells (>= 2 cells with real >= 2-letter words) unless it's a clean empty ruled form!
    real_word_cells = sum(
        1 for (txt_c, _bx) in best_cell_txt.values()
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
    for (r0, c0, r_span, c_span) in merged_cells:
        hit = best_cell_txt.get((r0, c0))
        if not hit:
            continue
        txt, px_box = hit
        x0_pt, x1_pt = col_xs_pt[c0], col_xs_pt[c0 + c_span]
        y0_pt, y1_pt = row_ys_pt[r0], row_ys_pt[r0 + r_span]
        cell_h_pt = max(10.0, y1_pt - y0_pt)
        col_int = sample_text_color_from_image(work_im, px_box)
        parts = [p.strip() for p in txt.splitlines() if p.strip()] or [txt]
        n_lns = len(parts)
        est_sz = max(7.5, min(12.5, (cell_h_pt / max(1, n_lns)) * 0.56))
        step_y = cell_h_pt / max(1, n_lns)
        lns_out: list[dict[str, Any]] = []
        ar_fb = pick_best_fallback_font(is_arabic=True)
        en_fb = pick_best_fallback_font(is_arabic=False)
        for pi_l, part in enumerate(parts):
            ly0 = y0_pt + pi_l * step_y + 1.5
            ly1 = min(y1_pt - 1.0, ly0 + step_y - 2.0)
            part_font = ar_fb if has_arabic(part) else en_fb
            lns_out.append(
                {
                    "bbox": [x0_pt + 2.0, ly0, x1_pt - 2.0, max(ly0 + 6.0, ly1)],
                    "spans": [
                        {
                            "text": part,
                            "size": est_sz,
                            "color": col_int,
                            "font": part_font,
                            "flags": 16 if r0 == 0 else 0,
                            "_rescued": True,
                        }
                    ],
                    "size": est_sz,
                    "color": col_int,
                    "font": part_font,
                    "flags": 16 if r0 == 0 else 0,
                }
            )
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


def detect_raster_tables_on_page(
    page: pymupdf.Page,
    doc: pymupdf.Document,
    tmp_dir: str,
    existing_tables: list[dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], list[pymupdf.Rect]]:
    """Scan embedded raster images on a PDF page and reconstruct any rasterized table images into true editable tables!"""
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
        if ir.is_empty or ir.width < 110.0 or ir.height < 70.0:
            continue
        if any((er & ir).get_area() > 0.45 * ir.get_area() for er in existing_rects):
            continue
        key = (int(round(ir.x0)), int(round(ir.y0)), int(round(ir.x1)), int(round(ir.y1)))
        if key in seen:
            continue
        seen.add(key)

        xref = int(info.get("xref") or 0)
        im_rgb: Image.Image | None = None
        if xref > 0:
            try:
                pix = pymupdf.Pixmap(doc, xref)
                if pix.n - pix.alpha > 3:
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

        rtbl = detect_raster_table_in_image(im_rgb, ir, tmp_dir, tag=f"p{page.number}_r{idx}")
        if rtbl is not None:
            found_tables.append(rtbl)
            suppressed_rects.append(ir)

    return found_tables, suppressed_rects
