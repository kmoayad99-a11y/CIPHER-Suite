#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Image processing engine for Illustrator PrintShop Tools.

Provides two modes invoked via JSON config/output files:
1. contour: extracts smooth cubic Bezier cut contours around raster artwork
   with configurable mm offset, smoothing, interior holes, and auto background removal.
2. split: separates multiple shapes from a single raster image into individual
   transparent PNG crops ordered in natural reading order.
"""

import argparse
import gc
import json
import math
import os
import sys
import threading

import cv2
import numpy as np
from PIL import Image, ImageOps
from scipy.spatial import cKDTree
from skimage import measure

PT_PER_MM = 2.83464567
_REMBG_SESSIONS = {}
_SESSION_LOCK = threading.Lock()
_KEEP_SESSIONS_WARM = False


def _rembg_cache_dirs():
    home = os.path.expanduser("~")
    dirs = [
        os.path.join(home, ".rembg", "models"),
        os.path.join(home, ".u2net"),
    ]
    u2net_home = os.environ.get("U2NET_HOME")
    if u2net_home:
        dirs.insert(0, u2net_home)
    return dirs


def _is_rembg_model_cached(model_name, min_bytes=50_000_000):
    fname = f"{model_name}.onnx"
    for d in _rembg_cache_dirs():
        p = os.path.join(d, fname)
        if os.path.isfile(p) and os.path.getsize(p) >= min_bytes:
            return True
    return False


def _remove_corrupt_rembg_cache(model_name):
    fname = f"{model_name}.onnx"
    removed = False
    for d in _rembg_cache_dirs():
        p = os.path.join(d, fname)
        if os.path.isfile(p):
            try:
                os.remove(p)
                removed = True
            except Exception:
                pass
    return removed


def _make_ort_sess_opts():
    """Create CPU-tuned ONNX Runtime SessionOptions tuned to the P-core sweet spot."""
    try:
        import onnxruntime as ort
        # Silence C++ ONNX Runtime stderr warnings globally to prevent Windows CEP pipe deadlocks
        ort.set_default_logger_severity(3)
        so = ort.SessionOptions()
        cpu_n = os.cpu_count() or 8
        so.intra_op_num_threads = min(12, max(4, cpu_n // 2))
        so.inter_op_num_threads = 1
        so.log_severity_level = 3
        so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        return so
    except Exception:
        return None


def _get_rembg_session(model_name):
    """Lazily initialize and cache a rembg segmentation session with corrupt-cache recovery."""
    with _SESSION_LOCK:
        if model_name in _REMBG_SESSIONS:
            return _REMBG_SESSIONS[model_name]
        import rembg
        so = _make_ort_sess_opts()
        try:
            sess = rembg.new_session(model_name, sess_opts=so) if so is not None else rembg.new_session(model_name)
        except Exception as exc:
            msg = str(exc).lower()
            if any(tok in msg for tok in ("protobuf", "invalid", "corrupt", "failed to load", "unexpected eof")):
                if _remove_corrupt_rembg_cache(model_name):
                    sess = rembg.new_session(model_name, sess_opts=so) if so is not None else rembg.new_session(model_name)
                else:
                    raise
            else:
                raise
        _REMBG_SESSIONS[model_name] = sess
        return sess


def _release_rembg_sessions(force=False):
    """Release cached ONNX sessions (keeps BiRefNet-Lite warm in persistent worker mode unless forced)."""
    with _SESSION_LOCK:
        if _KEEP_SESSIONS_WARM and not force:
            for heavy in ("birefnet-massive", "birefnet-general", "bria-rmbg"):
                _REMBG_SESSIONS.pop(heavy, None)
            gc.collect()
            return
        if _REMBG_SESSIONS:
            _REMBG_SESSIONS.clear()
            gc.collect()


def load_rgba(image_path):
    """Load an image via Pillow (safe for Arabic/Unicode paths on Windows) as RGBA uint8."""
    with Image.open(image_path) as im:
        im = ImageOps.exif_transpose(im)
        rgba = im.convert("RGBA")
        return np.array(rgba, dtype=np.uint8)


def save_rgba_png(rgba_array, out_path):
    """Save an RGBA uint8 numpy array to PNG via Pillow (safe for Unicode paths)."""
    parent = os.path.dirname(out_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    Image.fromarray(rgba_array, mode="RGBA").save(out_path, format="PNG")


def _flood_fill_border_bg(sub_rgb, sub_alpha, bg_color, bg_tolerance, alpha_thresh=20):
    """Identify uniform background pixels (any solid color) connected to the outer border."""
    h, w = sub_alpha.shape
    rgb_diff = np.max(np.abs(sub_rgb.astype(np.int16) - bg_color.astype(np.int16)), axis=2)

    sub_rgb_u8 = np.clip(sub_rgb, 0, 255).astype(np.uint8)
    bg_patch = np.clip(bg_color, 0, 255).astype(np.uint8).reshape(1, 1, 3)
    lab_img = cv2.cvtColor(sub_rgb_u8, cv2.COLOR_RGB2LAB).astype(np.float32)
    lab_bg = cv2.cvtColor(bg_patch, cv2.COLOR_RGB2LAB).astype(np.float32)[0, 0]
    lab_dist = np.linalg.norm(lab_img - lab_bg, axis=2)

    candidate = (
        ((rgb_diff <= bg_tolerance) & (lab_dist <= max(float(bg_tolerance) * 1.45, 20.0)))
        | (sub_alpha <= alpha_thresh)
    ).astype(np.uint8)

    # Use 4-connectivity so thin diagonal strokes seal off interior white/colored regions.
    num_labels, labels = cv2.connectedComponents(candidate, connectivity=4)

    border_labels = set()
    # Collect labels along the 4 edges only where pixels actually match candidate bg
    top_row = labels[0, :][candidate[0, :] > 0]
    bot_row = labels[h - 1, :][candidate[h - 1, :] > 0]
    left_col = labels[:, 0][candidate[:, 0] > 0]
    right_col = labels[:, w - 1][candidate[:, w - 1] > 0]
    for arr in (top_row, bot_row, left_col, right_col):
        if arr.size > 0:
            border_labels.update(int(x) for x in np.unique(arr) if x != 0)

    if not border_labels:
        return np.zeros((h, w), dtype=bool)

    bg_mask = np.isin(labels, list(border_labels))
    return bg_mask


def extract_foreground_mask(rgba, bg_tolerance=28, remove_bg=True, alpha_thresh=20):
    """Extract binary foreground mask (uint8 0/255) and return (fg_mask, had_alpha).

    Handles both transparent PNGs (including ones that still carry a solid white
    background inside a transparent scratch frame) and opaque images (JPG/PNG)
    using border-connected flood fill so interior white regions stay intact.
    """
    img_h, img_w = rgba.shape[:2]
    alpha = rgba[:, :, 3]
    rgb = rgba[:, :, :3].astype(np.int16)

    nz_y, nz_x = np.where(alpha > 10)
    if nz_y.size == 0:
        return np.zeros((img_h, img_w), dtype=np.uint8), False

    y0, y1 = int(nz_y.min()), int(nz_y.max()) + 1
    x0, x1 = int(nz_x.min()), int(nz_x.max()) + 1

    sub_alpha = alpha[y0:y1, x0:x1]
    sub_rgb = rgb[y0:y1, x0:x1]
    sh, sw = sub_alpha.shape

    trans_ratio = float(np.mean(sub_alpha < 250))
    had_alpha = trans_ratio > 0.02

    if had_alpha:
        fg_sub = sub_alpha > alpha_thresh
        if remove_bg and sh >= 2 and sw >= 2:
            ins = min(2, sh // 4, sw // 4)
            corners_a = [
                int(sub_alpha[ins, ins]),
                int(sub_alpha[ins, sw - 1 - ins]),
                int(sub_alpha[sh - 1 - ins, ins]),
                int(sub_alpha[sh - 1 - ins, sw - 1 - ins]),
            ]
            if all(a > 240 for a in corners_a):
                corners_rgb = np.array([
                    sub_rgb[ins, ins],
                    sub_rgb[ins, sw - 1 - ins],
                    sub_rgb[sh - 1 - ins, ins],
                    sub_rgb[sh - 1 - ins, sw - 1 - ins],
                ], dtype=np.int16)
                max_pair_diff = 0
                for i in range(4):
                    for j in range(i + 1, 4):
                        d = int(np.max(np.abs(corners_rgb[i] - corners_rgb[j])))
                        if d > max_pair_diff:
                            max_pair_diff = d
                if max_pair_diff < max(18, int(bg_tolerance)):
                    bg_color = np.median(corners_rgb, axis=0).astype(np.int16)
                    bg_mask = _flood_fill_border_bg(sub_rgb, sub_alpha, bg_color, bg_tolerance, alpha_thresh)
                    fg_sub = (~bg_mask) & (sub_alpha > alpha_thresh)
                    had_alpha = False
    else:
        if remove_bg and sh >= 2 and sw >= 2:
            ins = min(2, sh // 4, sw // 4)
            border_pixels = np.concatenate([
                sub_rgb[ins, :],
                sub_rgb[sh - 1 - ins, :],
                sub_rgb[:, ins],
                sub_rgb[:, sw - 1 - ins],
            ], axis=0)
            border_alpha = np.concatenate([
                sub_alpha[ins, :],
                sub_alpha[sh - 1 - ins, :],
                sub_alpha[:, ins],
                sub_alpha[:, sw - 1 - ins],
            ], axis=0)
            valid_border = border_pixels[border_alpha > 200]
            if valid_border.size == 0:
                valid_border = border_pixels[border_alpha > 10]
            if valid_border.size > 0:
                bg_color = np.median(valid_border, axis=0).astype(np.int16)
                bg_mask = _flood_fill_border_bg(sub_rgb, sub_alpha, bg_color, bg_tolerance, alpha_thresh)
                fg_sub = (~bg_mask) & (sub_alpha > alpha_thresh)
            else:
                fg_sub = sub_alpha > alpha_thresh
        else:
            fg_sub = sub_alpha > alpha_thresh

    fg_mask = np.zeros((img_h, img_w), dtype=np.uint8)
    fg_mask[y0:y1, x0:x1] = fg_sub.astype(np.uint8) * 255

    if not had_alpha:
        # Fill only tiny disconnected interior pinholes (area <= 6, not border-touching)
        # so external small concave corners are never bridged.
        inv = (fg_mask == 0).astype(np.uint8)
        n_holes, h_lbls, h_stats, _ = cv2.connectedComponentsWithStats(inv, connectivity=4)
        for hid in range(1, n_holes):
            if int(h_stats[hid, cv2.CC_STAT_AREA]) > 6:
                continue
            hx = int(h_stats[hid, cv2.CC_STAT_LEFT])
            hy = int(h_stats[hid, cv2.CC_STAT_TOP])
            hw = int(h_stats[hid, cv2.CC_STAT_WIDTH])
            hh = int(h_stats[hid, cv2.CC_STAT_HEIGHT])
            if hx <= 0 or hy <= 0 or (hx + hw) >= img_w or (hy + hh) >= img_h:
                continue
            fg_mask[h_lbls == hid] = 255

    return fg_mask, had_alpha


def _shoelace_area(pts):
    """Return signed polygon area for (N, 2) float64 vertices."""
    if len(pts) < 3:
        return 0.0
    x = pts[:, 0]
    y = pts[:, 1]
    return 0.5 * float(np.sum(x * np.roll(y, -1) - np.roll(x, -1) * y))


def _normalize_vec(v):
    """Return unit 2D vector, or [1.0, 0.0] if degenerate."""
    n = float(np.linalg.norm(v))
    if n < 1e-12:
        return np.array([1.0, 0.0], dtype=np.float64)
    return v / n


def _resample_closed_polyline(pts):
    """Deduplicate and uniformly resample a closed polyline by arc length."""
    if len(pts) < 3:
        return pts
    cleaned = [pts[0]]
    for i in range(1, len(pts)):
        if float(np.linalg.norm(pts[i] - cleaned[-1])) > 1e-4:
            cleaned.append(pts[i])
    if len(cleaned) >= 2 and float(np.linalg.norm(cleaned[-1] - cleaned[0])) <= 1e-4:
        cleaned.pop()
    if len(cleaned) < 3:
        return np.asarray(cleaned, dtype=np.float64)

    arr = np.asarray(cleaned, dtype=np.float64)
    closed = np.vstack([arr, arr[0:1]])
    diffs = np.diff(closed, axis=0)
    seglens = np.linalg.norm(diffs, axis=1)
    total_len = float(np.sum(seglens))
    if total_len < 1e-6:
        return arr

    cum = np.concatenate([[0.0], np.cumsum(seglens)])
    step = max(0.75, min(1.0, total_len / 120.0))
    n_samples = min(12000, max(12, int(round(total_len / step))))
    s_grid = np.linspace(0.0, total_len, n_samples, endpoint=False)
    rx = np.interp(s_grid, cum, closed[:, 0])
    ry = np.interp(s_grid, cum, closed[:, 1])
    return np.column_stack([rx, ry])


def _detect_corners(pts, win_small=3, win_med=7, corner_thresh_deg=42.0):
    """Vectorized multi-scale corner detector with scale-aware NMS (10x faster than Python loops)."""
    m = len(pts)
    if m < 2 * win_small + 3:
        return []

    def _turn_angles(win):
        v_in = pts - np.roll(pts, win, axis=0)
        v_out = np.roll(pts, -win, axis=0) - pts
        l_in = np.linalg.norm(v_in, axis=1)
        l_out = np.linalg.norm(v_out, axis=1)
        valid = (l_in > 1e-9) & (l_out > 1e-9)
        safe_den = np.where(valid, l_in * l_out, 1.0)
        dot = np.clip(np.sum(v_in * v_out, axis=1) / safe_den, -1.0, 1.0)
        return np.where(valid, np.degrees(np.arccos(dot)), 0.0)

    ang_s = _turn_angles(win_small)
    ang_m = _turn_angles(win_med) if (win_med > win_small and m >= 2 * win_med + 3) else ang_s

    is_peak_s = (ang_s >= np.roll(ang_s, 1)) & (ang_s >= np.roll(ang_s, -1))
    is_peak_m = (ang_m >= np.roll(ang_m, 1)) & (ang_m >= np.roll(ang_m, -1))

    cand_s = np.where((ang_s > corner_thresh_deg) & is_peak_s)[0]
    cand_m = np.where(
        (~((ang_s > corner_thresh_deg) & is_peak_s))
        & (ang_m > corner_thresh_deg)
        & is_peak_m
        & (ang_s > corner_thresh_deg * 0.55)
        & (ang_s >= ang_m * 0.68)
    )[0]

    candidates = []
    rad_s = max(3, int(win_small))
    rad_m = max(5, int(win_med))
    for idx in cand_s:
        candidates.append((float(ang_s[idx]), int(idx), rad_s))
    for idx in cand_m:
        candidates.append((float(ang_m[idx]) * 0.9, int(idx), rad_m))

    candidates.sort(key=lambda item: item[0], reverse=True)

    selected = []
    suppressed = np.zeros(m, dtype=bool)
    for _score, idx, rad in candidates:
        if suppressed[idx]:
            continue
        selected.append(idx)
        for offset in range(-rad, rad + 1):
            suppressed[(idx + offset) % m] = True

    selected.sort()
    return selected


def _eval_cubic(p0, c1, c2, p3, u):
    """Evaluate cubic Bezier curve at parameter vector u in [0, 1]."""
    one_u = 1.0 - u
    return (
        ((one_u ** 3)[:, None] * p0)
        + ((3.0 * u * (one_u ** 2))[:, None] * c1)
        + ((3.0 * (u ** 2) * one_u)[:, None] * c2)
        + ((u ** 3)[:, None] * p3)
    )


def _reparameterize_newton(d, u, p0, c1, c2, p3):
    """One Newton-Raphson step refining parameter u along cubic Bezier Q(u)."""
    one_u = 1.0 - u
    q = _eval_cubic(p0, c1, c2, p3, u)
    q1 = (
        ((3.0 * (one_u ** 2))[:, None] * (c1 - p0))
        + ((6.0 * one_u * u)[:, None] * (c2 - c1))
        + ((3.0 * (u ** 2))[:, None] * (p3 - c2))
    )
    q2 = (
        ((6.0 * one_u)[:, None] * (c2 - 2.0 * c1 + p0))
        + ((6.0 * u)[:, None] * (p3 - 2.0 * c2 + c1))
    )
    diff = q - d
    num = np.sum(diff * q1, axis=1)
    den = np.sum(q1 * q1, axis=1) + np.sum(diff * q2, axis=1)
    safe_den = np.where(np.abs(den) > 1e-12, den, 1.0)
    delta = np.where(np.abs(den) > 1e-12, num / safe_den, 0.0)
    u_new = np.clip(u - delta, 0.0, 1.0)
    u_new[0] = 0.0
    u_new[-1] = 1.0
    return u_new


def _fit_single_cubic(d, u, t_hat1, t_hat2):
    """Schneider least-squares fit of one cubic Bezier segment with Wu/Barsky guard."""
    p0 = d[0]
    p3 = d[-1]
    chord = p3 - p0
    chord_len = float(np.linalg.norm(chord))
    if len(d) <= 2 or chord_len < 1e-9:
        return p0 + chord / 3.0, p3 - chord / 3.0

    seg_len = float(np.sum(np.linalg.norm(np.diff(d, axis=0), axis=1)))
    one_u = 1.0 - u
    b0 = one_u ** 3
    b1 = 3.0 * u * (one_u ** 2)
    b2 = 3.0 * (u ** 2) * one_u
    b3 = u ** 3

    a1 = b1[:, None] * t_hat1
    a2 = b2[:, None] * t_hat2
    x = d - (((b0 + b1)[:, None] * p0) + ((b2 + b3)[:, None] * p3))

    c00 = float(np.sum(a1 * a1))
    c01 = float(np.sum(a1 * a2))
    c11 = float(np.sum(a2 * a2))
    x0 = float(np.sum(x * a1))
    x1 = float(np.sum(x * a2))

    det = c00 * c11 - c01 * c01
    if abs(det) > 1e-12:
        alpha1 = (x0 * c11 - x1 * c01) / det
        alpha2 = (c00 * x1 - c01 * x0) / det
    else:
        alpha1 = chord_len / 3.0
        alpha2 = chord_len / 3.0

    eps_alpha = 1e-6 * chord_len
    max_alpha = min(seg_len * 0.85, chord_len * 1.35) if chord_len > 1e-6 else seg_len * 0.85
    if alpha1 < eps_alpha or alpha2 < eps_alpha or alpha1 > max_alpha or alpha2 > max_alpha:
        dist_fb = min(chord_len / 3.0, seg_len / 3.0)
        return p0 + t_hat1 * dist_fb, p3 + t_hat2 * dist_fb

    return p0 + t_hat1 * alpha1, p3 + t_hat2 * alpha2


def _chord_length_params(d):
    """Compute normalized chord-length parameter array u in [0, 1] for polyline d."""
    if len(d) <= 1:
        return np.zeros(len(d), dtype=np.float64)
    dists = np.linalg.norm(np.diff(d, axis=0), axis=1)
    cum = np.concatenate([[0.0], np.cumsum(dists)])
    total = float(cum[-1])
    if total < 1e-12:
        return np.linspace(0.0, 1.0, len(d))
    u = cum / total
    u[0] = 0.0
    u[-1] = 1.0
    return u


def _fit_cubic_chain(d, t_hat1, t_hat2, max_err, depth=0, start_corner=False, end_corner=False):
    """Recursively fit cubic Bezier segments (p0, c1, c2, p3, starts_at_corner) to open polyline d."""
    n = len(d)
    p0 = d[0]
    p3 = d[-1]
    if n == 2:
        chord = p3 - p0
        return [(p0, p0 + chord / 3.0, p3 - chord / 3.0, p3, False)]

    chord = p3 - p0
    chord_len = float(np.linalg.norm(chord))
    if chord_len > 1e-6:
        u_dir = chord / chord_len
        rel = d[1:-1] - p0
        proj = rel @ u_dir
        perp = np.abs(rel[:, 0] * (-u_dir[1]) + rel[:, 1] * u_dir[0])
        t1_ok = start_corner or (float(np.dot(t_hat1, u_dir)) >= 0.985)
        t2_ok = end_corner or (float(np.dot(-t_hat2, u_dir)) >= 0.985)
        if (
            t1_ok
            and t2_ok
            and float(np.max(perp)) <= min(0.55, max_err * 0.85)
            and float(np.min(proj)) >= -0.35
            and float(np.max(proj)) <= chord_len + 0.35
        ):
            return [(p0, p0 + chord / 3.0, p3 - chord / 3.0, p3, False)]

    u = _chord_length_params(d)
    c1, c2 = _fit_single_cubic(d, u, t_hat1, t_hat2)
    err_sq = np.sum((_eval_cubic(p0, c1, c2, p3, u) - d) ** 2, axis=1)
    max_d = float(np.sqrt(np.max(err_sq)))
    split_idx = int(np.argmax(err_sq))

    if max_d <= max_err:
        return [(p0, c1, c2, p3, False)]

    if max_d <= max_err * 4.0:
        for _ in range(2):
            u = _reparameterize_newton(d, u, p0, c1, c2, p3)
            c1, c2 = _fit_single_cubic(d, u, t_hat1, t_hat2)
            err_sq = np.sum((_eval_cubic(p0, c1, c2, p3, u) - d) ** 2, axis=1)
            max_d = float(np.sqrt(np.max(err_sq)))
            split_idx = int(np.argmax(err_sq))
            if max_d <= max_err:
                return [(p0, c1, c2, p3, False)]

    if depth >= 14 or n <= 2:
        return [(p0, c1, c2, p3, False)]

    split_idx = max(1, min(n - 2, split_idx))
    k_l = min(3, split_idx)
    k_r = min(3, n - 1 - split_idx)
    u_in = _normalize_vec(d[split_idx] - d[split_idx - k_l])
    u_out = _normalize_vec(d[split_idx + k_r] - d[split_idx])
    turn_deg = math.degrees(math.acos(float(np.clip(np.dot(u_in, u_out), -1.0, 1.0))))

    if turn_deg > 32.0:
        d_left_len = float(np.linalg.norm(d[split_idx] - p0))
        d_right_len = float(np.linalg.norm(p3 - d[split_idx]))
        if (not start_corner or d_left_len > 3.2) and (not end_corner or d_right_len > 3.2):
            left_segs = _fit_cubic_chain(
                d[: split_idx + 1], t_hat1, -u_in, max_err, depth + 1, start_corner=start_corner, end_corner=True
            )
            right_segs = _fit_cubic_chain(
                d[split_idx:], u_out, t_hat2, max_err, depth + 1, start_corner=True, end_corner=end_corner
            )
            rp0, rc1, rc2, rp3, _ = right_segs[0]
            right_segs[0] = (rp0, rc1, rc2, rp3, True)
            return left_segs + right_segs

    v_sum = u_in + u_out
    if float(np.linalg.norm(v_sum)) > 1e-6:
        t_center = _normalize_vec(v_sum)
    else:
        t_center = _normalize_vec(d[split_idx + k_r] - d[split_idx - k_l])
    left_segs = _fit_cubic_chain(
        d[: split_idx + 1], t_hat1, -t_center, max_err, depth + 1, start_corner=start_corner, end_corner=False
    )
    right_segs = _fit_cubic_chain(
        d[split_idx:], t_center, t_hat2, max_err, depth + 1, start_corner=False, end_corner=end_corner
    )
    return left_segs + right_segs


def fit_schneider_closed_bezier(pts, img_w, img_h, smoothness=4.0):
    """Fit a closed polyline into smooth Schneider cubic Bezier PathPoints."""
    resampled = _resample_closed_polyline(pts)
    m = len(resampled)
    if m < 3:
        return []

    max_err = 0.25 if smoothness <= 0 else (0.32 + float(smoothness) * 0.14)
    win_small = 3
    win_med = max(6, min(9, m // 24))
    corner_thresh = max(36.0, min(52.0, 38.0 + float(smoothness) * 2.0))
    corners = _detect_corners(
        resampled,
        win_small=win_small,
        win_med=win_med,
        corner_thresh_deg=corner_thresh,
    )
    tang_k = 3

    all_segs = []
    corner_flags = []

    if len(corners) >= 2:
        num_c = len(corners)
        for ci in range(num_c):
            idx_a = corners[ci]
            idx_b = corners[(ci + 1) % num_c]
            if idx_b > idx_a:
                chain = resampled[idx_a : idx_b + 1]
            else:
                chain = np.vstack([resampled[idx_a:], resampled[: idx_b + 1]])

            if len(chain) < 2:
                continue
            bevel_skip = 1 if len(chain) >= 6 else 0
            k_loc = min(2 if len(chain) <= 8 else tang_k, len(chain) - 1 - bevel_skip)
            t1 = _normalize_vec(chain[bevel_skip + k_loc] - chain[bevel_skip])
            t2 = _normalize_vec(chain[-1 - bevel_skip - k_loc] - chain[-1 - bevel_skip])
            segs = _fit_cubic_chain(chain, t1, t2, max_err=max_err, start_corner=True, end_corner=True)
            for si, (p0, c1, c2, p3, seg_is_corner) in enumerate(segs):
                all_segs.append((p0, c1, c2, p3))
                corner_flags.append((si == 0) or seg_is_corner)
    elif len(corners) == 1:
        c0 = corners[0]
        ordered = np.vstack([resampled[c0:], resampled[: c0 + 1]])
        bevel_skip = 1 if len(ordered) >= 6 else 0
        k_loc = min(2 if len(ordered) <= 8 else tang_k, len(ordered) - 1 - bevel_skip)
        t1 = _normalize_vec(ordered[bevel_skip + k_loc] - ordered[bevel_skip])
        t2 = _normalize_vec(ordered[-1 - bevel_skip - k_loc] - ordered[-1 - bevel_skip])
        segs = _fit_cubic_chain(ordered, t1, t2, max_err=max_err, start_corner=True, end_corner=True)
        for si, (p0, c1, c2, p3, seg_is_corner) in enumerate(segs):
            all_segs.append((p0, c1, c2, p3))
            corner_flags.append((si == 0) or seg_is_corner)
    else:
        qk = max(4, min(10, m // 32))
        q_idx = [0, m // 4, m // 2, (3 * m) // 4]
        tangents = [
            _normalize_vec(resampled[(idx + qk) % m] - resampled[(idx - qk) % m])
            for idx in q_idx
        ]
        for qi in range(4):
            a = q_idx[qi]
            b = q_idx[(qi + 1) % 4]
            if b > a:
                chain = resampled[a : b + 1]
            else:
                chain = np.vstack([resampled[a:], resampled[: b + 1]])
            if len(chain) < 2:
                continue
            t1 = tangents[qi]
            t2 = -tangents[(qi + 1) % 4]
            segs = _fit_cubic_chain(chain, t1, t2, max_err=max_err)
            for (p0, c1, c2, p3, seg_is_corner) in segs:
                all_segs.append((p0, c1, c2, p3))
                corner_flags.append(seg_is_corner)

    num_segs = len(all_segs)
    if num_segs < 2:
        return []

    points_out = []
    for s in range(num_segs):
        p0, c1, _, _ = all_segs[s]
        _, _, prev_c2, _ = all_segs[(s - 1) % num_segs]
        is_smooth = not corner_flags[s]
        if is_smooth:
            v_left = prev_c2 - p0
            v_right = c1 - p0
            l_left = float(np.linalg.norm(v_left))
            l_right = float(np.linalg.norm(v_right))
            if l_left > 0.15 and l_right > 0.15:
                cos_align = float(np.clip(np.dot(-v_left / l_left, v_right / l_right), -1.0, 1.0))
                if cos_align < 0.990:
                    is_smooth = False
        points_out.append({
            "anchor": [round(float(p0[0]) / img_w, 6), round(float(p0[1]) / img_h, 6)],
            "left": [round(float(prev_c2[0]) / img_w, 6), round(float(prev_c2[1]) / img_h, 6)],
            "right": [round(float(c1[0]) / img_w, 6), round(float(c1[1]) / img_h, 6)],
            "smooth": is_smooth,
        })

    return points_out


def _detect_outer_uniform_frame(sub_rgb_u8):
    """Detect outer picture border/Polaroid/letterbox frame if present, else None.

    Returns (fx0, fy0, fx1, fy1) of the inner photo when >=2 opposite sides have
    >=4px uniform frame AND an abrupt color step (>=18) occurs right inside that frame.
    """
    h, w = sub_rgb_u8.shape[:2]
    if h < 48 or w < 48:
        return None

    max_y = max(4, int(round(h * 0.15)))
    max_x = max(4, int(round(w * 0.15)))
    m_x0, m_x1 = max(1, int(w * 0.12)), max(2, int(w * 0.88))
    m_y0, m_y1 = max(1, int(h * 0.12)), max(2, int(h * 0.88))

    def scan_rows(indices):
        seed_idx = indices[min(2, len(indices) - 1)]
        seed = sub_rgb_u8[seed_idx, m_x0:m_x1].astype(np.float32)
        if float(np.max(np.std(seed, axis=0))) > 7.5:
            return 0, None
        ref = np.median(seed, axis=0)
        thickness = 0
        for r in indices:
            line = sub_rgb_u8[r, m_x0:m_x1].astype(np.float32)
            diff = np.max(np.abs(line - ref), axis=1)
            if float(np.max(np.std(line, axis=0))) <= 7.5 and float(np.mean(diff <= 18.0)) >= 0.90:
                thickness += 1
            else:
                break
        return thickness, ref

    def scan_cols(indices):
        seed_idx = indices[min(2, len(indices) - 1)]
        seed = sub_rgb_u8[m_y0:m_y1, seed_idx].astype(np.float32)
        if float(np.max(np.std(seed, axis=0))) > 7.5:
            return 0, None
        ref = np.median(seed, axis=0)
        thickness = 0
        for c in indices:
            line = sub_rgb_u8[m_y0:m_y1, c].astype(np.float32)
            diff = np.max(np.abs(line - ref), axis=1)
            if float(np.max(np.std(line, axis=0))) <= 7.5 and float(np.mean(diff <= 18.0)) >= 0.90:
                thickness += 1
            else:
                break
        return thickness, ref

    top_t, top_col = scan_rows(list(range(0, max_y)))
    bot_t, bot_col = scan_rows(list(range(h - 1, h - 1 - max_y, -1)))
    left_t, left_col = scan_cols(list(range(0, max_x)))
    right_t, right_col = scan_cols(list(range(w - 1, w - 1 - max_x, -1)))

    has_tb = (top_t >= 4 and bot_t >= 4)
    has_lr = (left_t >= 4 and right_t >= 4)
    if not (has_tb or has_lr):
        return None

    fy0 = top_t if top_t >= 4 else 0
    fy1 = (h - bot_t) if bot_t >= 4 else h
    fx0 = left_t if left_t >= 4 else 0
    fx1 = (w - right_t) if right_t >= 4 else w
    if (fy1 - fy0) < h * 0.50 or (fx1 - fx0) < w * 0.50:
        return None

    # Verify sharp color step right inside stripped frame boundaries (prevents false crops on plain white stickers)
    step_diffs = []
    ring = 4
    if fy0 >= 4 and top_col is not None and fy0 + ring < fy1:
        strip_in = sub_rgb_u8[fy0 : fy0 + ring, fx0 + 4 : max(fx0 + 5, fx1 - 4)].astype(np.float32)
        step_diffs.append(float(np.median(np.max(np.abs(strip_in - top_col), axis=2))))
    if bot_t >= 4 and bot_col is not None and fy1 - ring > fy0:
        strip_in = sub_rgb_u8[fy1 - ring : fy1, fx0 + 4 : max(fx0 + 5, fx1 - 4)].astype(np.float32)
        step_diffs.append(float(np.median(np.max(np.abs(strip_in - bot_col), axis=2))))
    if fx0 >= 4 and left_col is not None and fx0 + ring < fx1:
        strip_in = sub_rgb_u8[fy0 + 4 : max(fy0 + 5, fy1 - 4), fx0 : fx0 + ring].astype(np.float32)
        step_diffs.append(float(np.median(np.max(np.abs(strip_in - left_col), axis=2))))
    if right_t >= 4 and right_col is not None and fx1 - ring > fx0:
        strip_in = sub_rgb_u8[fy0 + 4 : max(fy0 + 5, fy1 - 4), fx1 - ring : fx1].astype(np.float32)
        step_diffs.append(float(np.median(np.max(np.abs(strip_in - right_col), axis=2))))

    if not step_diffs or max(step_diffs) < 18.0:
        return None

    return (fx0, fy0, fx1, fy1)


def _guided_filter_alpha(rgb_u8, alpha_u8):
    """Snap soft bilinearly-upscaled AI boundary alpha tightly to full-res RGB edges."""
    h, w = alpha_u8.shape
    if h < 16 or w < 16:
        return alpha_u8
    band = (alpha_u8 > 8) & (alpha_u8 < 248)
    if not np.any(band):
        return alpha_u8

    band_dil = cv2.dilate(band.astype(np.uint8), cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))) > 0
    guide = cv2.cvtColor(rgb_u8, cv2.COLOR_RGB2GRAY).astype(np.float32) / 255.0
    p = alpha_u8.astype(np.float32) / 255.0

    r = max(3, min(7, min(h, w) // 220))
    ksize = (2 * r + 1, 2 * r + 1)
    eps = 1e-3

    mean_i = cv2.boxFilter(guide, cv2.CV_32F, ksize)
    mean_p = cv2.boxFilter(p, cv2.CV_32F, ksize)
    corr_i = cv2.boxFilter(guide * guide, cv2.CV_32F, ksize)
    corr_ip = cv2.boxFilter(guide * p, cv2.CV_32F, ksize)

    var_i = corr_i - mean_i * mean_i
    cov_ip = corr_ip - mean_i * mean_p
    a = cov_ip / (var_i + eps)
    b = mean_p - a * mean_i

    mean_a = cv2.boxFilter(a, cv2.CV_32F, ksize)
    mean_b = cv2.boxFilter(b, cv2.CV_32F, ksize)
    q = np.clip(mean_a * guide + mean_b, 0.0, 1.0)

    blended = np.where(band_dil, np.clip(0.65 * q + 0.35 * p, 0.0, 1.0), p)
    return np.clip(np.round(blended * 255.0), 0, 255).astype(np.uint8)


def _run_single_rembg_mask(pil_img, model_name):
    """Execute rembg prediction safely for one model and validate output range."""
    import rembg
    sess = _get_rembg_session(model_name)
    mask_pil = rembg.remove(pil_img, session=sess, only_mask=True)
    arr = np.array(mask_pil.convert("L"), dtype=np.uint8)
    return arr


def _rescue_detached_solid_bg_parts(work_rgba, work_mask):
    """Rescue crisp solid-BG foreground parts (detached icons, attached text, white sticker borders) missed by AI."""
    wh, ww = work_rgba.shape[:2]
    empty_rescued = np.zeros((wh, ww), dtype=np.uint8)
    if wh < 6 or ww < 6:
        return work_mask, empty_rescued

    work_alpha = work_rgba[:, :, 3]
    border_ring = np.zeros((wh, ww), dtype=bool)
    border_ring[:2, :] = True
    border_ring[-2:, :] = True
    border_ring[:, :2] = True
    border_ring[:, -2:] = True

    opaque_border = border_ring & (work_alpha > 200)
    if int(np.count_nonzero(opaque_border)) < 16:
        return work_mask, empty_rescued

    work_rgb = work_rgba[:, :, :3]
    border_rgb = work_rgb[opaque_border].astype(np.float32)
    bg_col = np.median(border_rgb, axis=0)
    max_diff = np.max(np.abs(border_rgb - bg_col), axis=1)
    uniform_mask = max_diff <= 14.0
    uniform_frac = float(np.mean(uniform_mask))
    ins_c = min(2, wh // 4, ww // 4)
    corner_rgbs = [
        work_rgb[ins_c, ins_c].astype(np.float32),
        work_rgb[ins_c, ww - 1 - ins_c].astype(np.float32),
        work_rgb[wh - 1 - ins_c, ins_c].astype(np.float32),
        work_rgb[wh - 1 - ins_c, ww - 1 - ins_c].astype(np.float32),
    ]
    corners_matching_bg = sum(1 for c_rgb in corner_rgbs if float(np.max(np.abs(c_rgb - bg_col))) <= 16.0)
    if uniform_frac < 0.65 or (uniform_frac < 0.90 and corners_matching_bg < 2):
        return work_mask, empty_rescued
    raw_std = float(np.max(np.std(border_rgb, axis=0)))
    inlier_std = float(np.max(np.std(border_rgb[uniform_mask], axis=0)))
    if raw_std > 6.5 and not (inlier_std <= 4.5 and (uniform_frac >= 0.90 or corners_matching_bg >= 2)):
        return work_mask, empty_rescued

    # Adaptive tolerance: tight (10..15) on clean solid digital borders to preserve subtle sticker drop-shadows & pastels
    adaptive_tol = int(np.clip(round(max(10.0, 4.0 * inlier_std + 6.0)), 10, 22))
    solid_bg = _flood_fill_border_bg(
        work_rgb,
        work_alpha,
        bg_col.astype(np.int16),
        bg_tolerance=adaptive_tol,
        alpha_thresh=16,
    )
    solid_fg = ((~solid_bg) & (work_alpha > 16)).astype(np.uint8)
    diff_map = np.max(np.abs(work_rgb.astype(np.float32) - bg_col), axis=2)

    rescued = work_mask.copy()
    rescued_only = np.zeros((wh, ww), dtype=np.uint8)
    adj_kernel = np.ones((5, 5), dtype=np.uint8)
    ai_core = work_mask >= 128

    # Trim only soft/uncertain AI spill halo into pure border-connected background (never carve solid >=190 AI foreground)
    ai_area = int(np.count_nonzero(ai_core))
    if ai_area > 0:
        overlap = int(np.count_nonzero(ai_core & (solid_fg > 0)))
        if overlap >= 0.70 * ai_area:
            pure_bg_spill = (
                solid_bg
                & (diff_map <= float(adaptive_tol))
                & (work_mask < 190)
            )
            rescued[pure_bg_spill] = 0

    uncovered = ((solid_fg > 0) & (rescued < 80)).astype(np.uint8)
    num_lbl, labels, stats, _ = cv2.connectedComponentsWithStats(uncovered, connectivity=8)
    min_area = min(80, max(8, int(round(0.000018 * wh * ww))))
    ai_core_dil = cv2.dilate(ai_core.astype(np.uint8), adj_kernel) > 0

    for cid in range(1, num_lbl):
        area = int(stats[cid, cv2.CC_STAT_AREA])
        if area < 4:
            continue
        x = int(stats[cid, cv2.CC_STAT_LEFT])
        y = int(stats[cid, cv2.CC_STAT_TOP])
        bw = int(stats[cid, cv2.CC_STAT_WIDTH])
        bh = int(stats[cid, cv2.CC_STAT_HEIGHT])
        touches_l = (x <= 1)
        touches_t = (y <= 1)
        touches_r = (x + bw >= ww - 1)
        touches_b = (y + bh >= wh - 1)
        n_edges = int(touches_l) + int(touches_t) + int(touches_r) + int(touches_b)
        if n_edges >= 2:
            continue
        comp = (labels == cid)
        adj_ai = bool(np.any(comp & ai_core_dil))
        comp_diffs = diff_map[comp]
        mean_c = float(np.mean(comp_diffs))
        p85_c = float(np.percentile(comp_diffs, 85))
        p95_c = float(np.percentile(comp_diffs, 95))
        if n_edges == 1:
            edge_span = (bw / float(ww)) if (touches_t or touches_b) else (bh / float(wh))
            if adj_ai:
                if edge_span > 0.75:
                    continue
            else:
                if edge_span > 0.45 or mean_c < 22.0 or p95_c < 36.0:
                    continue

        if adj_ai:
            # Physically connected to the AI subject (pastel limb, light ear, hair tip, ribbon, outline)
            if area < min_area:
                if p95_c < max(18.0, float(adaptive_tol) + 4.0):
                    continue
            else:
                if p85_c < float(adaptive_tol) + 2.0 and mean_c < float(adaptive_tol) + 1.0:
                    continue
        else:
            if area < min_area:
                continue
            is_vivid = (mean_c >= 16.0 and p95_c >= 26.0)
            is_outlined_or_bordered = (p95_c >= 34.0 and p85_c >= float(adaptive_tol) + 3.0)
            if not (is_vivid or is_outlined_or_bordered):
                continue
        rescued[comp] = 255
        rescued_only[comp] = 255

    return rescued, rescued_only


def _score_ai_mask_quality(mask_u8):
    """Score AI alpha matte coherence (higher = cleaner, more confident, less fragmented)."""
    fg = mask_u8 >= 128
    fg_frac = float(np.mean(fg))
    if fg_frac < 0.005:
        return -1.0, fg_frac, 1.0, 0.0, 0
    unc = float(np.mean((mask_u8 > 25) & (mask_u8 < 230)))
    hi_conf = float(np.mean(mask_u8[fg] >= 220))
    n_cc, _, stats, _ = cv2.connectedComponentsWithStats(fg.astype(np.uint8), connectivity=8)
    min_big = max(20, int(round(0.005 * mask_u8.size)))
    big_cc = sum(1 for i in range(1, n_cc) if int(stats[i, cv2.CC_STAT_AREA]) >= min_big)
    score = hi_conf - 1.6 * unc - 0.12 * max(0, big_cc - 1) + 0.16 * min(fg_frac, 0.85)
    return score, fg_frac, unc, hi_conf, big_cc


def _run_rembg_at_rotation(work_rgba, mname, cw_steps):
    """Run rembg after cw_steps * 90deg clockwise rotation, then rotate the mask back losslessly."""
    steps = int(cw_steps) % 4
    if steps == 0:
        return _run_single_rembg_mask(Image.fromarray(work_rgba, mode="RGBA"), mname)
    rot_rgba = np.ascontiguousarray(np.rot90(work_rgba, k=-steps))
    m_rot = _run_single_rembg_mask(Image.fromarray(rot_rgba, mode="RGBA"), mname)
    return np.ascontiguousarray(np.rot90(m_rot, k=steps))


def _extract_ai_alpha_mask(rgba, high_precision=False, matrix_angle_deg=0.0):
    """Extract subject alpha matte (uint8 0..255) using SOTA BiRefNet/BRIA with frame strip & guided refinement."""
    img_h, img_w = rgba.shape[:2]
    alpha = rgba[:, :, 3]

    nz_y, nz_x = np.where(alpha > 10)
    if nz_y.size == 0:
        return np.zeros((img_h, img_w), dtype=np.uint8), "empty"

    y0, y1 = int(nz_y.min()), int(nz_y.max()) + 1
    x0, x1 = int(nz_x.min()), int(nz_x.max()) + 1
    sub_rgba = rgba[y0:y1, x0:x1]
    sub_alpha = alpha[y0:y1, x0:x1]
    sh, sw = sub_alpha.shape

    # Skip AI if the artwork already has genuine transparent background cutouts (including rounded-rect badges)
    trans_ratio = float(np.mean(sub_alpha < 250))
    if trans_ratio > 0.004 and sh >= 2 and sw >= 2:
        ins = min(2, sh // 4, sw // 4)
        corners_a = [
            int(sub_alpha[ins, ins]),
            int(sub_alpha[ins, sw - 1 - ins]),
            int(sub_alpha[sh - 1 - ins, ins]),
            int(sub_alpha[sh - 1 - ins, sw - 1 - ins]),
        ]
        if not all(a > 240 for a in corners_a):
            opaque_u8 = (sub_alpha > 20).astype(np.uint8)
            nz_pts = cv2.findNonZero(opaque_u8)
            if nz_pts is not None:
                (_, (rw, rh), rect_ang) = cv2.minAreaRect(nz_pts)
                box_area = float(rw * rh)
                opaque_area = float(np.count_nonzero(opaque_u8))
                fill_ratio = (opaque_area / box_area) if box_area > 1.0 else 1.0
                ang_mod = abs(float(rect_ang)) % 90.0
                tilt_deg = min(ang_mod, 90.0 - ang_mod)
                ins_deep = min(max(4, min(sh, sw) // 45), max(2, sh // 4), max(2, sw // 4))
                corners_deep = [
                    int(sub_alpha[ins_deep, ins_deep]),
                    int(sub_alpha[ins_deep, sw - 1 - ins_deep]),
                    int(sub_alpha[sh - 1 - ins_deep, ins_deep]),
                    int(sub_alpha[sh - 1 - ins_deep, sw - 1 - ins_deep]),
                ]
                edge_mids = [
                    int(sub_alpha[min(1, sh - 1), sw // 2]),
                    int(sub_alpha[max(0, sh - 2), sw // 2]),
                    int(sub_alpha[sh // 2, min(1, sw - 1)]),
                    int(sub_alpha[sh // 2, max(0, sw - 2)]),
                ]
                is_axis_aligned_cutout = (
                    tilt_deg <= 0.35
                    and trans_ratio > 0.008
                    and all(a > 200 for a in edge_mids)
                    and (
                        all(a <= 20 for a in corners_deep)
                        or (any(a <= 20 for a in corners_deep) and trans_ratio > 0.015)
                    )
                )
                if fill_ratio < 0.965 or is_axis_aligned_cutout:
                    return alpha.copy(), "alpha"
            else:
                return alpha.copy(), "alpha"

    # Strip artificial picture/Polaroid frame if present before AI inference
    frame_rect = _detect_outer_uniform_frame(sub_rgba[:, :, :3])
    if frame_rect is not None:
        fx0, fy0, fx1, fy1 = frame_rect
        work_rgba = sub_rgba[fy0:fy1, fx0:fx1]
    else:
        fx0, fy0, fx1, fy1 = 0, 0, sw, sh
        work_rgba = sub_rgba

    wh, ww = work_rgba.shape[:2]
    work_mask = None
    engine_used = "grabcut"
    best_cw_steps = 0

    try:
        ang_norm = ((float(matrix_angle_deg or 0.0) + 180.0) % 360.0) - 180.0
        primary_ok = False
        primary_name = ""
        m_biref = None

        if high_precision:
            model_order = (
                "birefnet-massive",
                "birefnet-general",
                "bria-rmbg",
                "birefnet-general-lite",
                "isnet-general-use",
                "u2net",
            )
        else:
            # Always start with SOTA BiRefNet-General-Lite (far cleaner contour edges than legacy ISNet)
            model_order = (
                "birefnet-general-lite",
                "birefnet-massive",
                "bria-rmbg",
                "isnet-general-use",
                "u2net",
            )

        if not primary_ok:
            for mname in model_order:
                try:
                    if 65.0 <= abs(ang_norm) <= 115.0:
                        pref_step = 1 if ang_norm > 0 else 3
                        m_cw = _run_rembg_at_rotation(work_rgba, mname, 1)
                        m_ccw = _run_rembg_at_rotation(work_rgba, mname, 3)
                        s_cw = _score_ai_mask_quality(m_cw)[0] + (0.03 if pref_step == 1 else 0.0)
                        s_ccw = _score_ai_mask_quality(m_ccw)[0] + (0.03 if pref_step == 3 else 0.0)
                        if s_cw >= s_ccw:
                            m_biref = m_cw
                            best_cw_steps = 1
                        else:
                            m_biref = m_ccw
                            best_cw_steps = 3
                    elif abs(ang_norm) >= 155.0:
                        m_180 = _run_rembg_at_rotation(work_rgba, mname, 2)
                        s180, _fg180, unc180, hi180, _cc180 = _score_ai_mask_quality(m_180)
                        if unc180 > 0.075 or hi180 < 0.84:
                            m_0 = _run_rembg_at_rotation(work_rgba, mname, 0)
                            s0 = _score_ai_mask_quality(m_0)[0]
                            if s0 > s180 + 0.08:
                                m_biref = m_0
                                best_cw_steps = 0
                            else:
                                m_biref = m_180
                                best_cw_steps = 2
                        else:
                            m_biref = m_180
                            best_cw_steps = 2
                    else:
                        m_0 = _run_rembg_at_rotation(work_rgba, mname, 0)
                        s0, fg0, unc0, hi0, cc0 = _score_ai_mask_quality(m_0)
                        m_biref = m_0
                        best_cw_steps = 0
                        looks_shattered = (unc0 > 0.095) or (hi0 < 0.78) or (fg0 < 0.02)
                        if looks_shattered:
                            m_cw = _run_rembg_at_rotation(work_rgba, mname, 1)
                            m_ccw = _run_rembg_at_rotation(work_rgba, mname, 3)
                            s_cw = _score_ai_mask_quality(m_cw)[0]
                            s_ccw = _score_ai_mask_quality(m_ccw)[0]
                            if s_cw >= s_ccw and s_cw >= s0 + 0.12:
                                m_biref = m_cw
                                best_cw_steps = 1
                            elif s_ccw > s_cw and s_ccw >= s0 + 0.12:
                                m_biref = m_ccw
                                best_cw_steps = 3

                    work_mask = m_biref
                    primary_name = mname
                    engine_used = f"rembg:{mname}"
                    primary_ok = True
                    break
                except Exception:
                    continue

        # Auto-escalate uncertain/fragmented BiRefNet-Lite masks to cached BiRefNet-Massive
        if (not high_precision) and primary_ok and primary_name == "birefnet-general-lite":
            s_cur, fg_cur, unc_cur, hi_cur, cc_cur = _score_ai_mask_quality(work_mask)
            needs_upgrade = (unc_cur > 0.026) or (hi_cur < 0.935) or (fg_cur < 0.025) or (cc_cur >= 3)
            if needs_upgrade and _is_rembg_model_cached("birefnet-massive"):
                try:
                    m_up = _run_rembg_at_rotation(work_rgba, "birefnet-massive", best_cw_steps)
                    s_up = _score_ai_mask_quality(m_up)[0]
                    if s_up > s_cur + 0.01:
                        work_mask = m_up
                        m_biref = m_up
                        primary_name = "birefnet-massive"
                        engine_used = "rembg:birefnet-massive"
                except Exception:
                    pass
                finally:
                    _release_rembg_sessions()

        # Run dual flagship BRIA RMBG-2.0 consensus when high_precision (ai_hd) is requested
        if high_precision and primary_ok and primary_name != "bria-rmbg":
            # Free ~1GB primary BiRefNet session before loading ~1GB BRIA-RMBG-2.0 to prevent Windows memory spikes
            _release_rembg_sessions(force=True)
            try:
                m_bria = _run_rembg_at_rotation(work_rgba, "bria-rmbg", best_cw_steps)
                _release_rembg_sessions(force=True)
                fg_biref = float(np.mean(m_biref >= 128))
                fg_bria = float(np.mean(m_bria >= 128))
                is_outlier = (
                    (fg_bria > 0.88 and fg_biref < 0.62)
                    or (fg_bria < 0.008 and fg_biref > 0.05)
                    or int(m_bria.max()) == int(m_bria.min())
                )
                if not is_outlier:
                    strong_fg = (m_biref >= 200) & (m_bria >= 200)
                    strong_bg = (m_biref <= 42) & (m_bria <= 42)
                    blended = np.round(
                        0.56 * m_biref.astype(np.float32) + 0.44 * m_bria.astype(np.float32)
                    ).astype(np.uint8)
                    work_mask = np.where(
                        strong_fg,
                        np.maximum(m_biref, m_bria),
                        np.where(strong_bg, np.uint8(0), blended),
                    )
                    engine_used = f"rembg:{primary_name}+bria-rmbg"
            except Exception:
                _release_rembg_sessions(force=True)
        elif primary_name in ("birefnet-massive", "birefnet-general", "bria-rmbg"):
            _release_rembg_sessions()

        if not primary_ok:
            raise RuntimeError("No rembg model succeeded")
    except Exception:
        # Offline fallback: OpenCV GrabCut seeded with outer 5% border rectangle
        bgr = cv2.cvtColor(work_rgba[:, :, :3], cv2.COLOR_RGB2BGR)
        gc_mask = np.zeros((wh, ww), dtype=np.uint8)
        margin_x = max(2, int(round(ww * 0.05)))
        margin_y = max(2, int(round(wh * 0.05)))
        rect = (
            margin_x,
            margin_y,
            max(1, ww - 2 * margin_x),
            max(1, wh - 2 * margin_y),
        )
        bg_model = np.zeros((1, 65), np.float64)
        fg_model = np.zeros((1, 65), np.float64)
        cv2.grabCut(bgr, gc_mask, rect, bg_model, fg_model, 5, cv2.GC_INIT_WITH_RECT)
        work_mask = ((gc_mask == cv2.GC_FGD) | (gc_mask == cv2.GC_PR_FGD)).astype(np.uint8) * 255
        engine_used = "grabcut"

    # Snap AI mask to crisp high-resolution RGB edges BEFORE solid-BG trim/rescue so box filter never re-blurs corners
    work_mask = _guided_filter_alpha(work_rgba[:, :, :3], work_mask)

    work_rescued_only = np.zeros((wh, ww), dtype=np.uint8)
    if frame_rect is None:
        work_mask, work_rescued_only = _rescue_detached_solid_bg_parts(work_rgba, work_mask)

    sub_mask = np.zeros((sh, sw), dtype=np.uint8)
    sub_mask[fy0:fy1, fx0:fx1] = np.minimum(work_mask, work_rgba[:, :, 3])
    sub_mask = np.minimum(sub_mask, sub_alpha)

    sub_rescued = np.zeros((sh, sw), dtype=np.uint8)
    sub_rescued[fy0:fy1, fx0:fx1] = work_rescued_only

    # Smart fragment filter: keep small crisp parts (stars/text/Arabic dots) while removing weak clutter ghosts
    support = (sub_mask >= 80).astype(np.uint8)
    num_lbl, labels, stats, _ = cv2.connectedComponentsWithStats(support, connectivity=8)
    min_keep_area = min(220, max(16, int(round(0.00005 * sh * sw))))
    clutter_max_area = max(min_keep_area + 1, int(round(0.004 * sh * sw)))
    keep_support = np.zeros((sh, sw), dtype=np.uint8)
    for lbl in range(1, num_lbl):
        area = int(stats[lbl, cv2.CC_STAT_AREA])
        comp = (labels == lbl)
        if not bool(np.any(sub_rescued[comp] > 0)):
            if area < min_keep_area:
                continue
            if area < clutter_max_area:
                peak_a = int(sub_mask[comp].max())
                mean_a = float(sub_mask[comp].mean())
                if peak_a < 165 or mean_a < 120.0:
                    continue
        keep_support[comp] = 255

    if np.count_nonzero(keep_support) > 0:
        dil_k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
        soft_region = cv2.dilate(keep_support, dil_k) > 0
        sub_mask = np.where(soft_region, sub_mask, 0).astype(np.uint8)

    full_mask = np.zeros((img_h, img_w), dtype=np.uint8)
    full_mask[y0:y1, x0:x1] = sub_mask
    return full_mask, engine_used


def _decontaminate_and_clean_cutout(orig_rgba, raw_alpha):
    """Clean haze, synchronize foreground mask, and decontaminate semi-transparent edge RGB."""
    clean_alpha = np.clip(
        np.round((raw_alpha.astype(np.float32) - 16.0) * (255.0 / 220.0)),
        0,
        255,
    ).astype(np.uint8)
    clean_alpha = np.minimum(orig_rgba[:, :, 3], clean_alpha)

    # Separate crisp contour core (>=112, ~44% opacity) from feathered PNG cutout alpha
    # so faint AI shadow/hair haze never bulges or spikes vector CutContour lines.
    fg_mask = (clean_alpha >= 112).astype(np.uint8) * 255
    inv_fg = (fg_mask == 0).astype(np.uint8)
    n_h, h_lbl, h_st, _ = cv2.connectedComponentsWithStats(inv_fg, connectivity=4)
    ih, iw = fg_mask.shape
    for hid in range(1, n_h):
        if int(h_st[hid, cv2.CC_STAT_AREA]) > 12:
            continue
        hx = int(h_st[hid, cv2.CC_STAT_LEFT])
        hy = int(h_st[hid, cv2.CC_STAT_TOP])
        hw = int(h_st[hid, cv2.CC_STAT_WIDTH])
        hh = int(h_st[hid, cv2.CC_STAT_HEIGHT])
        if hx <= 0 or hy <= 0 or (hx + hw) >= iw or (hy + hh) >= ih:
            continue
        fg_mask[h_lbl == hid] = 255

    dil_k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    halo_keep = cv2.dilate(fg_mask, dil_k) > 0
    clean_alpha = np.where(halo_keep, clean_alpha, 0).astype(np.uint8)

    out_rgba = orig_rgba.copy()
    out_rgba[:, :, 3] = clean_alpha

    solid = clean_alpha >= 235
    edge = (clean_alpha > 0) & (~solid)
    if np.any(solid) and np.any(edge):
        dist, lbls = cv2.distanceTransformWithLabels(
            (~solid).astype(np.uint8),
            cv2.DIST_L2,
            3,
            labelType=cv2.DIST_LABEL_PIXEL,
        )
        sy, sx = np.where(solid)
        fix_mask = edge & (dist <= 8.0) & (lbls >= 1) & (lbls <= len(sy))
        if np.any(fix_mask):
            nearest_idx = lbls[fix_mask] - 1
            fg_rgb = orig_rgba[sy[nearest_idx], sx[nearest_idx], :3].astype(np.float32)
            src_rgb = orig_rgba[fix_mask, :3].astype(np.float32)
            w = np.clip(1.0 - (clean_alpha[fix_mask].astype(np.float32) / 235.0), 0.0, 1.0) ** 0.7
            blended_rgb = np.clip(
                np.round(src_rgb * (1.0 - w[:, None]) + fg_rgb * w[:, None]),
                0,
                255,
            ).astype(np.uint8)
            out_rgba[fix_mask, :3] = blended_rgb

    return fg_mask, clean_alpha, out_rgba


def _extract_white_alpha_mask(rgba, bg_tolerance=22, alpha_thresh=16):
    """Extract solid/white-border foreground mask and feathered cutout alpha."""
    fg_mask, had_alpha = extract_foreground_mask(
        rgba,
        bg_tolerance=bg_tolerance,
        remove_bg=True,
        alpha_thresh=alpha_thresh,
    )
    if had_alpha:
        dil_k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
        keep = cv2.dilate(fg_mask, dil_k) > 0
        cutout_alpha = np.where(keep, rgba[:, :, 3], 0).astype(np.uint8)
        return fg_mask, cutout_alpha, "alpha"

    feathered = cv2.GaussianBlur(fg_mask.astype(np.float32), (3, 3), 0.75)
    cutout_alpha = np.where(
        fg_mask > 0,
        np.clip(np.round(feathered), 0, 255),
        0,
    ).astype(np.uint8)
    cutout_alpha = np.minimum(rgba[:, :, 3], cutout_alpha)
    return fg_mask, cutout_alpha, "white_floodfill"


def _compute_sdf_raw(fg_u8):
    """Compute exact L2 signed distance field (negative inside, positive outside)."""
    d_out = cv2.distanceTransform((fg_u8 == 0).astype(np.uint8), cv2.DIST_L2, 5)
    d_in = cv2.distanceTransform((fg_u8 > 0).astype(np.uint8), cv2.DIST_L2, 5)
    return np.where(fg_u8 > 0, -(d_in - 0.5), d_out - 0.5).astype(np.float32)


def _find_valid_component_mst(padded_fg, sdf_raw, offset_px, min_area, include_holes):
    """Find valid level-set components and build Prim's Euclidean MST across them."""
    ph, pw = padded_fg.shape
    level_mask = (sdf_raw <= float(offset_px)).astype(np.uint8) * 255
    if not include_holes:
        ext_cnts, _ = cv2.findContours(level_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        level_mask = np.zeros((ph, pw), dtype=np.uint8)
        if ext_cnts:
            cv2.drawContours(level_mask, ext_cnts, -1, 255, cv2.FILLED)

    n_cl, cl_map, cl_stats, _ = cv2.connectedComponentsWithStats(level_mask, connectivity=8)
    valid_cids = [
        cid for cid in range(1, n_cl) if float(cl_stats[cid, cv2.CC_STAT_AREA]) >= min_area
    ]

    merged_fg = padded_fg.copy()
    filled_changed = False
    if not include_holes:
        pf_ext, _ = cv2.findContours(merged_fg, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        padded_filled = np.zeros((ph, pw), dtype=np.uint8)
        if pf_ext:
            cv2.drawContours(padded_filled, pf_ext, -1, 255, cv2.FILLED)
        filled_changed = not np.array_equal(padded_filled, merged_fg)
        merged_fg = padded_filled

    if len(valid_cids) <= 1:
        return merged_fg, filled_changed, valid_cids, [], [], []

    pts_list = []
    equiv_rs = []
    trees = []
    max_pts = 1200 if len(valid_cids) <= 25 else 350
    cnt_mode = cv2.RETR_LIST if include_holes else cv2.RETR_EXTERNAL

    for cid in valid_cids:
        if offset_px >= 0:
            c_mask = ((merged_fg > 0) & (cl_map == cid)).astype(np.uint8) * 255
            if np.count_nonzero(c_mask) == 0:
                c_mask = (cl_map == cid).astype(np.uint8) * 255
        else:
            c_mask = (cl_map == cid).astype(np.uint8) * 255

        cnts, _ = cv2.findContours(c_mask, cnt_mode, cv2.CHAIN_APPROX_NONE)
        if not cnts:
            ys, xs = np.where(c_mask > 0)
            if ys.size == 0:
                continue
            pts = np.column_stack([xs, ys]).astype(np.float64)
        else:
            pts = np.vstack([c.reshape(-1, 2) for c in cnts]).astype(np.float64)

        if len(pts) > max_pts:
            stride = np.linspace(0, len(pts) - 1, max_pts, dtype=np.int32)
            pts = pts[stride]

        nz = max(1.0, float(np.count_nonzero(c_mask)))
        equiv_rs.append(math.sqrt(nz / math.pi))
        pts_list.append(pts)
        trees.append(cKDTree(pts))

    k_comp = len(pts_list)
    if k_comp <= 1:
        return merged_fg, filled_changed, valid_cids, pts_list, equiv_rs, []

    # Prim's Euclidean MST across all valid components using exact boundary cKDTrees
    remaining = set(range(1, k_comp))
    best_edge = {}
    for v in remaining:
        dists, idxs = trees[0].query(pts_list[v], k=1)
        best_v = int(np.argmin(dists))
        p_u = pts_list[0][int(idxs[best_v])]
        p_v = pts_list[v][best_v]
        best_edge[v] = (float(dists[best_v]), 0, p_u, p_v)

    mst_edges = []
    while remaining:
        v_pick = min(remaining, key=lambda v: best_edge[v][0])
        gap, u_pick, p_u, p_v = best_edge.pop(v_pick)
        mst_edges.append((u_pick, v_pick, p_u, p_v, gap))
        remaining.remove(v_pick)
        for v in remaining:
            dists, idxs = trees[v_pick].query(pts_list[v], k=1)
            d_min_i = int(np.argmin(dists))
            d_val = float(dists[d_min_i])
            if d_val < best_edge[v][0]:
                best_edge[v] = (d_val, v_pick, pts_list[v_pick][int(idxs[d_min_i])], pts_list[v][d_min_i])

    return merged_fg, filled_changed, valid_cids, pts_list, equiv_rs, mst_edges


def _merge_disconnected_mask_components(
    padded_fg, sdf_raw, offset_px, min_area, include_holes, img_w, img_h, extra_neck=0.0
):
    """Bridge disconnected foreground components into 1 cluster via Euclidean MST + corridor fillets."""
    ph, pw = padded_fg.shape
    merged_fg, filled_changed, _valid_cids, pts_list, equiv_rs, mst_edges = _find_valid_component_mst(
        padded_fg, sdf_raw, offset_px, min_area, include_holes
    )
    if len(pts_list) <= 1 or not mst_edges:
        return merged_fg, filled_changed

    base_scale = float(max(img_w, img_h))
    for u, v, p_u, p_v, gap in mst_edges:
        r_small = min(equiv_rs[u], equiv_rs[v])
        target_final_half = min(
            0.65 * r_small,
            max(3.0, min(18.0, 0.28 * r_small, 0.018 * base_scale)),
        )
        if offset_px >= 0:
            half_neck = max(1.5, target_final_half - float(offset_px)) + float(extra_neck)
        else:
            half_neck = max(target_final_half, abs(float(offset_px)) + 3.0) + float(extra_neck)

        anchor_in = min(half_neck * 0.85, r_small * 0.45)
        vec = p_v - p_u
        d_uv = max(1e-6, float(np.linalg.norm(vec)))
        u_dir = vec / d_uv

        q_u = np.clip(p_u - u_dir * anchor_in, [0.0, 0.0], [float(pw - 1), float(ph - 1)])
        q_v = np.clip(p_v + u_dir * anchor_in, [0.0, 0.0], [float(pw - 1), float(ph - 1)])

        spine_thick = max(3, int(round(2.0 * half_neck)))
        cv2.line(
            merged_fg,
            (int(round(q_u[0])), int(round(q_u[1]))),
            (int(round(q_v[0])), int(round(q_v[1]))),
            255,
            thickness=spine_thick,
            lineType=cv2.LINE_8,
        )

        r_fillet = min(44.0, max(6.0, 0.45 * gap + half_neck))
        if offset_px > 0:
            r_fillet = max(4.0, r_fillet - 0.5 * float(offset_px))

        roi_pad = int(math.ceil(r_fillet + half_neck)) + 8
        rx0 = max(0, int(math.floor(min(p_u[0], p_v[0]))) - roi_pad)
        ry0 = max(0, int(math.floor(min(p_u[1], p_v[1]))) - roi_pad)
        rx1 = min(pw, int(math.ceil(max(p_u[0], p_v[0]))) + roi_pad + 1)
        ry1 = min(ph, int(math.ceil(max(p_u[1], p_v[1]))) + roi_pad + 1)
        if rx1 - rx0 < 4 or ry1 - ry0 < 4:
            continue

        roi = merged_fg[ry0:ry1, rx0:rx1]
        corridor_mask = np.zeros_like(roi)
        corr_thick = max(5, int(round(2.0 * (half_neck + r_fillet * 1.15))))
        cv2.line(
            corridor_mask,
            (int(round(p_u[0] - rx0)), int(round(p_u[1] - ry0))),
            (int(round(p_v[0] - rx0)), int(round(p_v[1] - ry0))),
            255,
            thickness=corr_thick,
            lineType=cv2.LINE_8,
        )

        ep = int(math.ceil(r_fillet)) + 2
        roi_p = cv2.copyMakeBorder(roi, ep, ep, ep, ep, cv2.BORDER_CONSTANT, value=0)
        d_dil = cv2.distanceTransform((roi_p == 0).astype(np.uint8), cv2.DIST_L2, 5)
        dilated = (d_dil <= float(r_fillet)).astype(np.uint8)
        d_ero = cv2.distanceTransform(dilated, cv2.DIST_L2, 5)
        closed_roi = ((d_ero >= float(r_fillet))[ep:-ep, ep:-ep]).astype(np.uint8) * 255
        merged_fg[ry0:ry1, rx0:rx1] = np.where(
            corridor_mask > 0, np.maximum(roi, closed_roi), roi
        )

    return merged_fg, True


def _build_smooth_outer_envelope(
    padded_fg, sdf_raw, offset_px, min_area, include_holes, img_w, img_h
):
    """Wrap disconnected parts inside ONE smooth die-cut outer envelope using Euclidean rolling-ball closing."""
    ph, pw = padded_fg.shape
    merged_fg, filled_changed, valid_cids, _pts, _rs, mst_edges = _find_valid_component_mst(
        padded_fg, sdf_raw, offset_px, min_area, include_holes
    )
    if len(valid_cids) <= 1 or not mst_edges:
        return merged_fg, filled_changed, None

    max_gap = max(edge[4] for edge in mst_edges)
    base_dim = float(max(img_w, img_h))
    r_cap = max(140.0, 0.28 * base_dim)
    r_env = max(22.0, min(r_cap, max_gap * 0.92 + 18.0))

    ep = int(math.ceil(r_env)) + 16
    work_bin = cv2.copyMakeBorder(merged_fg, ep, ep, ep, ep, cv2.BORDER_CONSTANT, value=0)
    d_dil = cv2.distanceTransform((work_bin == 0).astype(np.uint8), cv2.DIST_L2, 5)
    dilated = (d_dil <= float(r_env)).astype(np.uint8)
    d_ero = cv2.distanceTransform(dilated, cv2.DIST_L2, 5)
    closed = ((d_ero >= float(r_env))[ep:-ep, ep:-ep]).astype(np.uint8) * 255

    closed_filled = closed
    if not include_holes:
        ext_cnts, _ = cv2.findContours(closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        closed_filled = np.zeros((ph, pw), dtype=np.uint8)
        if ext_cnts:
            cv2.drawContours(closed_filled, ext_cnts, -1, 255, cv2.FILLED)

    env_fg = np.maximum(merged_fg, closed_filled)
    sdf_env = _compute_sdf_raw(env_fg)

    for _pass in range(2):
        lvl = (sdf_env <= float(offset_px)).astype(np.uint8) * 255
        ext_c, _ = cv2.findContours(lvl, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        lvl_ext = np.zeros((ph, pw), dtype=np.uint8)
        if ext_c:
            cv2.drawContours(lvl_ext, ext_c, -1, 255, cv2.FILLED)

        n_c, _cm, c_stats, _ = cv2.connectedComponentsWithStats(lvl_ext, connectivity=8)
        outer_valid = [
            cid for cid in range(1, n_c) if float(c_stats[cid, cv2.CC_STAT_AREA]) >= min_area
        ]
        if len(outer_valid) <= 1:
            break

        env_fg2, changed2 = _merge_disconnected_mask_components(
            env_fg,
            sdf_env,
            offset_px,
            min_area,
            include_holes,
            img_w,
            img_h,
            extra_neck=max(6.0, abs(min(0.0, offset_px)) + 4.0) * (1.0 + 0.5 * _pass),
        )
        if not changed2:
            break
        env_fg = env_fg2
        sdf_env = _compute_sdf_raw(env_fg)

    bridge_added = (env_fg > 0) & (padded_fg == 0)
    return env_fg, True, bridge_added


def run_contour_mode(cfg):
    """Generate sub-pixel smooth Bezier cut contours using SDF + Marching Squares."""
    image_path = cfg["image_path"]
    px_per_pt = float(cfg.get("px_per_pt", 1.0))
    offset_mm = float(cfg.get("offset_mm", 2.0))
    smoothness = float(cfg.get("smoothness", 4.0))
    bg_tolerance = int(cfg.get("bg_tolerance", 22))
    include_holes = bool(cfg.get("include_holes", False))
    merge_mode = cfg.get("merge_mode")
    if not merge_mode:
        merge_mode = "unified" if bool(cfg.get("merge_shapes", False)) else "separate"
    merge_mode = str(merge_mode).strip().lower()
    if merge_mode not in ("separate", "unified", "envelope"):
        merge_mode = "separate"
    min_area_ratio = float(cfg.get("min_area_ratio", 0.00012))
    save_cutout_path = cfg.get("save_cutout_path")

    is_pure_vector = bool(cfg.get("is_pure_vector", False))
    bg_mode = cfg.get("bg_mode")
    if bg_mode is None:
        bg_mode = "white" if bool(cfg.get("remove_bg", True)) else "none"

    orig_rgba = load_rgba(image_path)
    orig_h, orig_w = orig_rgba.shape[:2]

    cutout_alpha = None
    cutout_rgba_clean = None
    engine_used = "none"
    if is_pure_vector and bg_mode != "none":
        # Pure Illustrator vector export already carries an exact transparent alpha silhouette
        cutout_alpha = orig_rgba[:, :, 3].copy()
        fg_mask_orig = (cutout_alpha >= 16).astype(np.uint8) * 255
        engine_used = "vector_alpha"
    elif bg_mode in ("ai", "ai_hd"):
        matrix_angle_deg = float(cfg.get("matrix_angle_deg", 0.0) or 0.0)
        raw_alpha, engine_used = _extract_ai_alpha_mask(
            orig_rgba,
            high_precision=(bg_mode == "ai_hd"),
            matrix_angle_deg=matrix_angle_deg,
        )
        if engine_used == "alpha":
            cutout_alpha = raw_alpha
            fg_mask_orig = (cutout_alpha >= 16).astype(np.uint8) * 255
        else:
            fg_mask_orig, cutout_alpha, cutout_rgba_clean = _decontaminate_and_clean_cutout(
                orig_rgba, raw_alpha
            )
    elif bg_mode == "white":
        fg_mask_orig, cutout_alpha, engine_used = _extract_white_alpha_mask(
            orig_rgba,
            bg_tolerance=bg_tolerance,
            alpha_thresh=16,
        )
    else:
        fg_mask_orig, _ = extract_foreground_mask(
            orig_rgba,
            bg_tolerance=bg_tolerance,
            remove_bg=False,
            alpha_thresh=16,
        )

    saved_cutout = None
    cutout_norm_bounds = None
    if save_cutout_path and bg_mode != "none" and cutout_alpha is not None:
        if cutout_rgba_clean is not None:
            cutout_rgba = cutout_rgba_clean
        else:
            cutout_rgba = orig_rgba.copy()
            cutout_rgba[:, :, 3] = np.minimum(orig_rgba[:, :, 3], cutout_alpha)
        nz_y, nz_x = np.where(cutout_rgba[:, :, 3] > 0)
        if nz_y.size > 0:
            cx0 = max(0, int(nz_x.min()) - 2)
            cy0 = max(0, int(nz_y.min()) - 2)
            cx1 = min(orig_w, int(nz_x.max()) + 3)
            cy1 = min(orig_h, int(nz_y.max()) + 3)
            save_rgba_png(cutout_rgba[cy0:cy1, cx0:cx1], save_cutout_path)
            saved_cutout = save_cutout_path.replace("\\", "/")
            cutout_norm_bounds = [
                round(cx0 / orig_w, 6),
                round(cy0 / orig_h, 6),
                round(cx1 / orig_w, 6),
                round(cy1 / orig_h, 6),
            ]

    fg_mask = fg_mask_orig
    img_h, img_w = orig_h, orig_w
    if cfg.get("w_pt") and cfg.get("h_pt"):
        w_pt = float(cfg["w_pt"])
        h_pt = float(cfg["h_pt"])
        if w_pt > 0 and h_pt > 0:
            ratio_x = float(orig_w) / w_pt
            ratio_y = float(orig_h) / h_pt
            aspect_diff = abs(ratio_x - ratio_y) / max(ratio_x, ratio_y)
            if max(orig_w, orig_h) > 2400 or aspect_diff > 0.02:
                scale_pt = min(max(ratio_x, ratio_y), 2400.0 / max(w_pt, h_pt))
                new_w = max(16, int(round(w_pt * scale_pt)))
                new_h = max(16, int(round(h_pt * scale_pt)))
                interp = cv2.INTER_AREA if (new_w < orig_w and new_h < orig_h) else cv2.INTER_LINEAR
                resized = cv2.resize(fg_mask_orig, (new_w, new_h), interpolation=interp)
                thresh_val = 64 if interp == cv2.INTER_AREA else 128
                fg_mask = (resized >= thresh_val).astype(np.uint8) * 255
                img_h, img_w = fg_mask.shape[:2]
            px_per_pt = float(img_w) / w_pt
    elif cfg.get("w_pt"):
        w_pt = float(cfg["w_pt"])
        if w_pt > 0:
            px_per_pt = float(img_w) / w_pt
    if px_per_pt <= 0:
        px_per_pt = 1.0

    if np.count_nonzero(fg_mask) == 0:
        return {
            "ok": True,
            "width": img_w,
            "height": img_h,
            "count": 0,
            "paths": [],
            "bg_engine": engine_used,
            "cutout_path": saved_cutout,
            "cutout_norm_bounds": cutout_norm_bounds,
        }

    offset_px = offset_mm * PT_PER_MM * px_per_pt
    smooth_pad = max(8, int(round(smoothness * 4)) + 8) if smoothness > 0 else 8
    pad = max(smooth_pad, int(math.ceil(max(0.0, offset_px))) + smooth_pad)

    max_dim = max(img_w + 2 * pad, img_h + 2 * pad)
    if max_dim > 3400:
        shrink = 3200.0 / float(max_dim)
        new_w = max(16, int(round(img_w * shrink)))
        new_h = max(16, int(round(img_h * shrink)))
        resized_fg = cv2.resize(fg_mask, (new_w, new_h), interpolation=cv2.INTER_AREA)
        fg_mask = (resized_fg >= 64).astype(np.uint8) * 255
        scale_x = float(new_w) / float(img_w)
        img_h, img_w = fg_mask.shape[:2]
        px_per_pt *= scale_x
        offset_px = offset_mm * PT_PER_MM * px_per_pt
        pad = max(smooth_pad, int(math.ceil(max(0.0, offset_px))) + smooth_pad)

    if np.count_nonzero(fg_mask) == 0:
        return {
            "ok": True,
            "width": img_w,
            "height": img_h,
            "count": 0,
            "paths": [],
            "bg_engine": engine_used,
            "cutout_path": saved_cutout,
            "cutout_norm_bounds": cutout_norm_bounds,
        }

    padded_fg = cv2.copyMakeBorder(fg_mask, pad, pad, pad, pad, cv2.BORDER_CONSTANT, value=0)
    sdf_raw = _compute_sdf_raw(padded_fg)

    min_area = min(180.0, max(12.0, float(img_w * img_h) * min_area_ratio))
    merge_min_area = min(64.0, max(10.0, float(img_w * img_h) * min(min_area_ratio, 0.00003)))
    if merge_mode == "envelope":
        padded_fg, env_changed, envelope_bridge_mask = _build_smooth_outer_envelope(
            padded_fg, sdf_raw, offset_px, merge_min_area, include_holes, img_w, img_h
        )
        if env_changed:
            sdf_raw = _compute_sdf_raw(padded_fg)
        if envelope_bridge_mask is not None and np.any(envelope_bridge_mask):
            k7 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
            bridge_zone = cv2.dilate(envelope_bridge_mask.astype(np.uint8) * 255, k7) > 0
            sdf_bridge = cv2.GaussianBlur(sdf_raw, (0, 0), sigmaX=2.2, sigmaY=2.2)
            sdf_raw = np.where(bridge_zone, np.minimum(sdf_bridge, sdf_raw + 0.35), sdf_raw)
    elif merge_mode == "unified":
        padded_fg, merged_changed = _merge_disconnected_mask_components(
            padded_fg, sdf_raw, offset_px, merge_min_area, include_holes, img_w, img_h
        )
        if merged_changed:
            sdf_raw = _compute_sdf_raw(padded_fg)
            padded_fg2, changed2 = _merge_disconnected_mask_components(
                padded_fg,
                sdf_raw,
                offset_px,
                merge_min_area,
                include_holes,
                img_w,
                img_h,
                extra_neck=max(4.0, abs(min(0.0, offset_px)) + 3.0),
            )
            if changed2:
                padded_fg = padded_fg2
                sdf_raw = _compute_sdf_raw(padded_fg)

    if smoothness > 0:
        if smoothness <= 4.0:
            if offset_mm > 0 and offset_px > 2.0:
                sigma_sdf = min(offset_px * 0.35, 0.5 + float(smoothness) * 1.1)
                sdf_blur = cv2.GaussianBlur(sdf_raw, (0, 0), sigmaX=sigma_sdf, sigmaY=sigma_sdf)
                max_fill = min(offset_px * 0.35, float(smoothness) * 1.6)
                max_intrude = min(0.25, offset_px * 0.15)
                sdf = np.clip(sdf_blur, sdf_raw - max_fill, sdf_raw + max_intrude)
            else:
                sigma_sdf = 0.18 + float(smoothness) * 0.14
                sdf_blur = cv2.GaussianBlur(sdf_raw, (0, 0), sigmaX=sigma_sdf, sigmaY=sigma_sdf)
                if offset_mm >= 0:
                    # Strictly prevent cutting into pointed tips at 0mm (max_intrude=0)
                    # AND cap concave valley filling (max_fill) so narrow V-notches never bridge.
                    max_fill = 0.08 + float(smoothness) * 0.05
                    max_intrude = min(0.25, max(0.0, offset_px) * 0.15)
                    sdf = np.clip(sdf_blur, sdf_raw - max_fill, sdf_raw + max_intrude)
                else:
                    sdf = sdf_blur
        else:
            sigma_sdf = 0.74 + (float(smoothness) - 4.0) * 1.05
            sdf_blur = cv2.GaussianBlur(sdf_raw, (0, 0), sigmaX=sigma_sdf, sigmaY=sigma_sdf)
            if offset_mm >= 0:
                # Higher smoothness (5..10): smooth rough/jagged rims cleanly
                max_intrude = min(1.0, (float(smoothness) - 4.0) * 0.65)
                sdf = np.minimum(sdf_blur, sdf_raw + max_intrude)
            else:
                sdf = sdf_blur
    else:
        sdf = sdf_raw

    raw_contours = measure.find_contours(sdf, level=offset_px)

    surviving = []
    for c in raw_contours:
        if len(c) < 3:
            continue
        pts = np.column_stack([c[:, 1] - float(pad) + 0.5, c[:, 0] - float(pad) + 0.5]).astype(np.float64)
        if np.allclose(pts[0], pts[-1]):
            pts = pts[:-1]
        if len(pts) < 3:
            continue
        area = abs(_shoelace_area(pts))
        if area < min_area:
            continue
        surviving.append({
            "pts": pts,
            "poly_f32": pts.reshape(-1, 1, 2).astype(np.float32),
            "area": area,
            "parent_idx": -1,
            "depth": 0,
            "group_id": None,
        })

    # Sort largest-to-smallest area so the first containing contour is the immediate parent
    surviving.sort(key=lambda item: item["area"], reverse=True)
    for i in range(len(surviving)):
        test_pt = (float(surviving[i]["pts"][0, 0]), float(surviving[i]["pts"][0, 1]))
        for j in range(i - 1, -1, -1):
            if cv2.pointPolygonTest(surviving[j]["poly_f32"], test_pt, False) > 0:
                surviving[i]["parent_idx"] = j
                break

    for i in range(len(surviving)):
        d = 0
        p = surviving[i]["parent_idx"]
        while p != -1:
            d += 1
            p = surviving[p]["parent_idx"]
        surviving[i]["depth"] = d

    next_group_id = 1
    filtered_items = []
    for item in surviving:
        is_hole = (item["depth"] % 2 == 1)
        if not include_holes and is_hole:
            continue
        if not is_hole:
            item["group_id"] = next_group_id
            item["is_hole"] = False
            next_group_id += 1
            filtered_items.append(item)
        else:
            parent_item = surviving[item["parent_idx"]]
            if parent_item.get("group_id") is None:
                continue
            item["group_id"] = parent_item["group_id"]
            item["is_hole"] = True
            filtered_items.append(item)

    group_counts = {}
    for item in filtered_items:
        gid = item["group_id"]
        group_counts[gid] = group_counts.get(gid, 0) + 1

    paths_out = []
    for item in filtered_items:
        bezier_pts = fit_schneider_closed_bezier(item["pts"], img_w, img_h, smoothness=smoothness)
        if len(bezier_pts) < 3:
            continue
        gid = item["group_id"]
        paths_out.append({
            "groupId": gid,
            "isCompound": group_counts.get(gid, 1) > 1,
            "isHole": item["is_hole"],
            "points": bezier_pts,
        })

    return {
        "ok": True,
        "width": img_w,
        "height": img_h,
        "count": len(paths_out),
        "paths": paths_out,
        "bg_engine": engine_used,
        "cutout_path": saved_cutout,
        "cutout_norm_bounds": cutout_norm_bounds,
    }


def _sort_reading_order(candidates, rtl_order=True):
    """Group candidate shape dicts into visual rows and sort top-to-bottom, RTL or LTR."""
    if not candidates:
        return []
    heights = [c["bbox"][3] - c["bbox"][1] for c in candidates]
    med_h = float(np.median(heights)) if heights else 1.0
    row_thresh = max(10.0, 0.5 * med_h)

    by_y = sorted(candidates, key=lambda c: (c["bbox"][1] + c["bbox"][3]) * 0.5)
    rows = []
    for item in by_y:
        cy = (item["bbox"][1] + item["bbox"][3]) * 0.5
        if not rows:
            rows.append([item])
        else:
            row_cy = sum((x["bbox"][1] + x["bbox"][3]) * 0.5 for x in rows[-1]) / len(rows[-1])
            if abs(cy - row_cy) <= row_thresh:
                rows[-1].append(item)
            else:
                rows.append([item])

    ordered = []
    for row in rows:
        row.sort(key=lambda c: (c["bbox"][0] + c["bbox"][2]) * 0.5, reverse=bool(rtl_order))
        ordered.extend(row)
    return ordered


def run_split_mode(cfg):
    """Detect separate shapes in a raster image and export each as a clean transparent PNG."""
    image_path = cfg["image_path"]
    output_dir = cfg["output_dir"]
    px_per_pt = float(cfg.get("px_per_pt", 1.0))
    merge_gap_mm = float(cfg.get("merge_gap_mm", 2.5))
    bg_tolerance = int(cfg.get("bg_tolerance", 28))
    bg_mode = cfg.get("bg_mode")
    if bg_mode is None:
        bg_mode = "white" if bool(cfg.get("remove_bg", True)) else "none"
    min_area_ratio = float(cfg.get("min_area_ratio", 0.0012))
    padding_px = int(cfg.get("padding_px", 4))
    rtl_order = bool(cfg.get("rtl_order", True))

    os.makedirs(output_dir, exist_ok=True)
    rgba = load_rgba(image_path)
    img_h, img_w = rgba.shape[:2]

    px_per_pt_x = px_per_pt
    px_per_pt_y = px_per_pt
    if cfg.get("w_pt"):
        w_pt = float(cfg["w_pt"])
        if w_pt > 0:
            px_per_pt_x = float(img_w) / w_pt
    if cfg.get("h_pt"):
        h_pt = float(cfg["h_pt"])
        if h_pt > 0:
            px_per_pt_y = float(img_h) / h_pt
    if px_per_pt_x <= 0:
        px_per_pt_x = px_per_pt if px_per_pt > 0 else 1.0
    if px_per_pt_y <= 0:
        px_per_pt_y = px_per_pt_x

    engine_used = "none"
    if bg_mode in ("ai", "ai_hd"):
        matrix_angle_deg = float(cfg.get("matrix_angle_deg", 0.0) or 0.0)
        raw_alpha, engine_used = _extract_ai_alpha_mask(
            rgba,
            high_precision=(bg_mode == "ai_hd"),
            matrix_angle_deg=matrix_angle_deg,
        )
        if engine_used == "alpha":
            fg_mask = (raw_alpha >= 96).astype(np.uint8) * 255
            had_alpha = True
        else:
            fg_mask, _, rgba = _decontaminate_and_clean_cutout(rgba, raw_alpha)
            had_alpha = True
    elif bg_mode == "white":
        fg_mask, had_alpha = extract_foreground_mask(rgba, bg_tolerance=bg_tolerance, remove_bg=True)
        engine_used = "alpha" if had_alpha else "white_floodfill"
    else:
        fg_mask, had_alpha = extract_foreground_mask(rgba, bg_tolerance=bg_tolerance, remove_bg=False)
        engine_used = "none"

    if np.count_nonzero(fg_mask) == 0:
        return {
            "ok": True,
            "width": img_w,
            "height": img_h,
            "count": 0,
            "shapes": [],
            "bg_engine": engine_used,
        }

    if merge_gap_mm > 0:
        merge_px_x = max(1, int(round(merge_gap_mm * PT_PER_MM * px_per_pt_x)))
        merge_px_y = max(1, int(round(merge_gap_mm * PT_PER_MM * px_per_pt_y)))
        kx = merge_px_x | 1
        ky = merge_px_y | 1
    else:
        kx = 1
        ky = 1
    if kx > 1 or ky > 1:
        merge_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (kx, ky))
        merged_mask = cv2.dilate(fg_mask, merge_kernel)
    else:
        merged_mask = fg_mask

    num_labels, labels = cv2.connectedComponents(merged_mask, connectivity=8)
    min_pixels = max(50, int(round(float(img_w * img_h) * min_area_ratio)))

    candidates = []
    aa_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))

    for lbl in range(1, num_labels):
        comp_fg = (labels == lbl) & (fg_mask > 0)
        area = int(np.count_nonzero(comp_fg))
        if area < min_pixels:
            continue

        ys, xs = np.where(comp_fg)
        x0, y0 = int(xs.min()), int(ys.min())
        x1, y1 = int(xs.max()) + 1, int(ys.max()) + 1

        cx0 = max(0, x0 - padding_px)
        cy0 = max(0, y0 - padding_px)
        cx1 = min(img_w, x1 + padding_px)
        cy1 = min(img_h, y1 + padding_px)

        crop_rgba = rgba[cy0:cy1, cx0:cx1].copy()
        crop_fg = comp_fg[cy0:cy1, cx0:cx1].astype(np.uint8) * 255
        other_fg = (fg_mask[cy0:cy1, cx0:cx1] > 0) & (~comp_fg[cy0:cy1, cx0:cx1])

        if had_alpha:
            # Dilate by 1px to retain smooth anti-aliased edge pixels while isolating other shapes.
            dilated_fg = cv2.dilate(crop_fg, aa_kernel)
            keep_mask = (dilated_fg > 0) & (~other_fg)
            crop_rgba[:, :, 3] = np.where(keep_mask, crop_rgba[:, :, 3], 0)
        else:
            # Soften the 1px stair-step border inside the binary mask without bleeding onto bg.
            feathered = cv2.GaussianBlur(crop_fg.astype(np.float32), (3, 3), 0.75)
            new_alpha = np.where(crop_fg > 0, np.clip(np.round(feathered), 0, 255), 0).astype(np.uint8)
            crop_rgba[:, :, 3] = np.minimum(crop_rgba[:, :, 3], new_alpha)

        candidates.append({
            "bbox": [x0, y0, x1, y1],
            "crop_bbox": [cx0, cy0, cx1, cy1],
            "rgba": crop_rgba,
        })

    ordered = _sort_reading_order(candidates, rtl_order=rtl_order)
    pad_digits = max(2, len(str(len(ordered))))

    shapes_out = []
    for idx, item in enumerate(ordered, start=1):
        fname = f"shape_{idx:0{pad_digits}d}.png"
        out_path = os.path.join(output_dir, fname)
        save_rgba_png(item["rgba"], out_path)

        cx0, cy0, cx1, cy1 = item["crop_bbox"]
        x0, y0, x1, y1 = item["bbox"]
        shapes_out.append({
            "index": idx,
            "file": out_path.replace("\\", "/"),
            "norm_bounds": [
                round(cx0 / img_w, 6),
                round(cy0 / img_h, 6),
                round(cx1 / img_w, 6),
                round(cy1 / img_h, 6),
            ],
            "tight_norm_bounds": [
                round(x0 / img_w, 6),
                round(y0 / img_h, 6),
                round(x1 / img_w, 6),
                round(y1 / img_h, 6),
            ],
            "px_width": int(cx1 - cx0),
            "px_height": int(cy1 - cy0),
        })

    return {
        "ok": True,
        "width": img_w,
        "height": img_h,
        "count": len(shapes_out),
        "shapes": shapes_out,
        "bg_engine": engine_used,
    }


def run_remove_bg_mode(cfg):
    """Remove background cleanly WITHOUT generating any contour paths (fast flagship AI cutout)."""
    image_path = cfg["image_path"]
    save_cutout_path = cfg.get("save_cutout_path") or cfg.get("output_path")
    if not save_cutout_path:
        return {"ok": False, "error": "Missing save_cutout_path for remove_bg mode"}

    bg_mode = str(cfg.get("bg_mode") or "ai").strip().lower()
    if bg_mode == "none":
        bg_mode = "ai"
    bg_tolerance = int(cfg.get("bg_tolerance", 18))
    matrix_angle_deg = float(cfg.get("matrix_angle_deg", 0.0) or 0.0)
    trim_to_subject = bool(cfg.get("trim_to_subject", True))

    orig_rgba = load_rgba(image_path)
    orig_h, orig_w = orig_rgba.shape[:2]

    cutout_rgba_clean = None
    cutout_alpha = None
    engine_used = "none"

    if bg_mode in ("ai", "ai_hd"):
        raw_alpha, engine_used = _extract_ai_alpha_mask(
            orig_rgba,
            high_precision=(bg_mode == "ai_hd"),
            matrix_angle_deg=matrix_angle_deg,
        )
        if engine_used == "alpha":
            cutout_alpha = raw_alpha
        else:
            _, cutout_alpha, cutout_rgba_clean = _decontaminate_and_clean_cutout(orig_rgba, raw_alpha)
    else:
        _, cutout_alpha, engine_used = _extract_white_alpha_mask(
            orig_rgba,
            bg_tolerance=bg_tolerance,
            alpha_thresh=16,
        )

    if cutout_rgba_clean is not None:
        cutout_rgba = cutout_rgba_clean
    else:
        cutout_rgba = orig_rgba.copy()
        cutout_rgba[:, :, 3] = np.minimum(orig_rgba[:, :, 3], cutout_alpha)

    nz_y, nz_x = np.where(cutout_rgba[:, :, 3] > 0)
    if nz_y.size == 0:
        return {
            "ok": False,
            "error": "لم يتم العثور على عنصر واضح داخل الصورة بعد عزل الخلفية.",
            "bg_engine": engine_used,
        }

    if trim_to_subject:
        cx0 = max(0, int(nz_x.min()) - 2)
        cy0 = max(0, int(nz_y.min()) - 2)
        cx1 = min(orig_w, int(nz_x.max()) + 3)
        cy1 = min(orig_h, int(nz_y.max()) + 3)
        save_rgba_png(cutout_rgba[cy0:cy1, cx0:cx1], save_cutout_path)
        cutout_norm_bounds = [
            round(cx0 / orig_w, 6),
            round(cy0 / orig_h, 6),
            round(cx1 / orig_w, 6),
            round(cy1 / orig_h, 6),
        ]
    else:
        save_rgba_png(cutout_rgba, save_cutout_path)
        cutout_norm_bounds = [0.0, 0.0, 1.0, 1.0]

    return {
        "ok": True,
        "width": orig_w,
        "height": orig_h,
        "bg_engine": engine_used,
        "cutout_path": save_cutout_path.replace("\\", "/"),
        "cutout_norm_bounds": cutout_norm_bounds,
    }


def _dispatch_cfg(cfg):
    mode = cfg.get("mode")
    if mode == "contour":
        return run_contour_mode(cfg)
    if mode == "remove_bg":
        return run_remove_bg_mode(cfg)
    if mode == "split":
        return run_split_mode(cfg)
    return {"ok": False, "error": f"Unknown mode: {mode}"}


def _run_persistent_worker():
    """Keep BiRefNet-Lite warm in RAM and process JSON jobs over stdio without startup blocking."""
    global _KEEP_SESSIONS_WARM
    _KEEP_SESSIONS_WARM = True
    try:
        import onnxruntime as ort
        ort.set_default_logger_severity(3)
    except Exception:
        pass

    # Signal ready immediately so CEP never hits startup timeouts during AV scans or disk cold loads
    sys.stdout.write(json.dumps({"ready": True}, ensure_ascii=False) + "\n")
    sys.stdout.flush()

    def _bg_warm():
        try:
            _get_rembg_session("birefnet-general-lite")
        except Exception:
            pass

    threading.Thread(target=_bg_warm, daemon=True).start()

    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        if line == "__EXIT__":
            break
        req_id = None
        try:
            req = json.loads(line)
            req_id = req.get("id")
            cfg = req.get("config") or {}
            out_path = req.get("out_path")
            result = _dispatch_cfg(cfg)
            if out_path:
                out_dir = os.path.dirname(out_path)
                if out_dir:
                    os.makedirs(out_dir, exist_ok=True)
                with open(out_path, "w", encoding="utf-8") as f:
                    json.dump(result, f, ensure_ascii=False)
        except Exception as exc:
            result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        sys.stdout.write(json.dumps({"id": req_id, "result": result}, ensure_ascii=False) + "\n")
        sys.stdout.flush()


def main():
    parser = argparse.ArgumentParser(description="PrintShop Tools Python Image Engine")
    parser.add_argument("--worker", action="store_true", help="Run persistent warm stdio JSON worker")
    parser.add_argument("--config", help="Path to UTF-8 JSON config file")
    parser.add_argument("--out", help="Path to UTF-8 JSON output file")
    args = parser.parse_args()

    if args.worker:
        _run_persistent_worker()
        return

    if not args.config or not args.out:
        parser.error("--config and --out are required unless --worker is set")

    try:
        with open(args.config, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        result = _dispatch_cfg(cfg)
    except Exception as exc:
        result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    out_dir = os.path.dirname(args.out)
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False)

    if not result.get("ok"):
        sys.exit(1)


if __name__ == "__main__":
    main()
