#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Image restoration and document/signature cleaner engine for WhatsApp Photo Fix.

Provides three CLI modes via UTF-8 JSON config/output files:
1. inspect: returns pixel dimensions and color mode (Pillow-safe for Unicode paths).
2. enhance: removes WhatsApp JPEG artifacts, safely upscales 1x-4x, sharpens edges
   without halos, and boosts tonal print clarity.
3. clean_doc: removes uneven mobile-camera shadows and yellow cast, deskews, trims,
   creates transparent signature/stamp cutouts or clean documents, and optionally
   traces filled vector contours.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import gc
import json
import math
import os
import sys
import threading
import urllib.request

import cv2
import numpy as np
from PIL import Image
from skimage import measure

_MODEL_DIR = os.path.join(os.path.expanduser("~"), ".printshop_models")
_SR_SESSIONS = {}
_SESSION_LOCK = threading.Lock()
_KEEP_SESSIONS_WARM = False

_SR_MODELS = {
    "deblur_nafnet": {
        "filename": "deblurring_nafnet_2025may.onnx",
        "scale": 1,
        "url": "https://huggingface.co/opencv/deblurring_nafnet/resolve/main/deblurring_nafnet_2025may.onnx",
        "min_bytes": 50_000_000,
    },
    "face_det_yunet": {
        "filename": "face_detection_yunet_2023mar.onnx",
        "scale": 1,
        "url": "https://github.com/opencv/opencv_zoo/raw/refs/heads/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx",
        "min_bytes": 150_000,
    },
    "face_gfpgan": {
        "filename": "gfpgan_1.4.onnx",
        "scale": 1,
        "url": "https://huggingface.co/facefusion/models-3.0.0/resolve/main/gfpgan_1.4.onnx",
        "min_bytes": 300_000_000,
    },
    "4x_ultrasharp": {
        "filename": "4x-UltraSharp-fp32-opset14.onnx",
        "scale": 4,
        "url": "https://huggingface.co/Kim2091/UltraSharp/resolve/main/ONNX/4x-UltraSharp-fp32-opset14.onnx",
        "min_bytes": 50_000_000,
    },
    "2x_photo": {
        "filename": "2xNomosUni_compact_otf_medium.onnx",
        "scale": 2,
        "url": "https://huggingface.co/huggingworld/onnx-image-models/resolve/main/2xNomosUni_compact_otf_medium.onnx",
        "min_bytes": 500_000,
    },
    "4x_photo": {
        "filename": "4xNomos8k_span_otf_strong_fp32_opset17.onnx",
        "scale": 4,
        "url": "https://huggingface.co/huggingworld/onnx-image-models/resolve/main/4xNomos8k_span_otf_strong_fp32_opset17.onnx",
        "min_bytes": 500_000,
    },
    "4x_graphic": {
        "filename": "realesr-general-x4v3.onnx",
        "scale": 4,
        "url": "https://huggingface.co/huggingworld/onnx-image-models/resolve/main/realesr-general-x4v3.onnx",
        "min_bytes": 500_000,
    },
}

_FFHQ_5PT_512 = np.array(
    [
        [192.98138, 239.94708],
        [318.90277, 240.19360],
        [256.63416, 314.01935],
        [201.26117, 371.41043],
        [313.08905, 371.15118],
    ],
    dtype=np.float32,
)


def _release_all_sessions():
    """Free cached ONNX Runtime sessions unless running in persistent warm worker mode."""
    with _SESSION_LOCK:
        if _KEEP_SESSIONS_WARM:
            return
        _SR_SESSIONS.clear()
        gc.collect()


def _ensure_model_file(model_key):
    """Download model file atomically if absent or truncated, returning local path or None."""
    spec = _SR_MODELS.get(model_key)
    if not spec:
        return None
    os.makedirs(_MODEL_DIR, exist_ok=True)
    fpath = os.path.join(_MODEL_DIR, spec["filename"])
    if os.path.exists(fpath) and os.path.getsize(fpath) >= spec["min_bytes"]:
        return fpath

    tmp_path = fpath + ".part"
    try:
        req = urllib.request.Request(spec["url"], headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=180) as resp, open(tmp_path, "wb") as out_f:
            while True:
                chunk = resp.read(1024 * 512)
                if not chunk:
                    break
                out_f.write(chunk)
        if os.path.getsize(tmp_path) >= spec["min_bytes"]:
            os.replace(tmp_path, fpath)
            return fpath
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except Exception:
            pass
    return None


def _tile_worker_config(model_key):
    """Return optimal (parallel_tile_workers, ort_intra_threads) saturating modern multi-core CPUs."""
    cpu_n = os.cpu_count() or 8
    if model_key in ("4x_photo", "4x_graphic", "deblur_nafnet") and cpu_n >= 16:
        return 4, max(4, min(6, cpu_n // 4))
    if model_key in ("4x_photo", "4x_graphic", "deblur_nafnet") and cpu_n >= 8:
        return 2, max(4, cpu_n // 2)
    return 1, min(16, max(4, cpu_n // 2))


def _get_sr_session(model_key):
    """Load and cache an ONNX Runtime session on CPU with corrupt-cache recovery."""
    with _SESSION_LOCK:
        if model_key in _SR_SESSIONS:
            return _SR_SESSIONS[model_key]

        spec = _SR_MODELS.get(model_key)
        if not spec:
            return None, None, 1

        try:
            import onnxruntime as ort
            # Silence C++ ONNX Runtime stderr warnings globally (NAFNet emits >100KB of warnings otherwise)
            ort.set_default_logger_severity(3)
        except Exception:
            return None, None, 1

        fpath = _ensure_model_file(model_key)
        if not fpath:
            return None, None, 1

        def _open_sess(model_path):
            _, intra_threads = _tile_worker_config(model_key)
            so = ort.SessionOptions()
            so.intra_op_num_threads = intra_threads
            so.inter_op_num_threads = 1
            so.log_severity_level = 3
            so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            return ort.InferenceSession(model_path, sess_options=so, providers=["CPUExecutionProvider"])

        try:
            sess = _open_sess(fpath)
        except Exception:
            # Recover automatically from a truncated or corrupted cached ONNX file
            try:
                if os.path.isfile(fpath):
                    os.remove(fpath)
            except Exception:
                pass
            fpath = _ensure_model_file(model_key)
            if not fpath:
                return None, None, 1
            try:
                sess = _open_sess(fpath)
            except Exception:
                return None, None, 1

        res = (sess, spec["filename"], int(spec["scale"]))
        _SR_SESSIONS[model_key] = res
        return res


def _run_onnx_sr_tiled(rgb_u8, sess, model_scale, tile_size=320, overlap=24, max_workers=1):
    """Run ONNX super-resolution inference with parallel multi-core tiling and seamless blending."""
    h, w, _ = rgb_u8.shape
    if h == 0 or w == 0:
        return rgb_u8.copy()

    in_name = sess.get_inputs()[0].name
    pad_h = max(0, 16 - h) if h < 16 else 0
    pad_w = max(0, 16 - w) if w < 16 else 0
    work = cv2.copyMakeBorder(rgb_u8, 0, pad_h, 0, pad_w, cv2.BORDER_REFLECT_101) if (pad_h or pad_w) else rgb_u8
    wh, ww, _ = work.shape

    def run_patch(patch_u8):
        arr = patch_u8.astype(np.float32) / 255.0
        inp = np.transpose(arr, (2, 0, 1))[None, ...]
        out = sess.run(None, {in_name: inp})[0]
        return np.transpose(np.clip(out[0], 0.0, 1.0), (1, 2, 0))

    if wh <= tile_size and ww <= tile_size:
        out_img = run_patch(work)
        res = np.clip(np.round(out_img * 255.0), 0, 255).astype(np.uint8)
        return res[: h * model_scale, : w * model_scale]

    out_acc = np.zeros((wh * model_scale, ww * model_scale, 3), dtype=np.float32)
    w_acc = np.zeros((wh * model_scale, ww * model_scale, 1), dtype=np.float32)
    step = max(32, tile_size - overlap)
    guard = min(4, overlap // 3) * model_scale
    ramp = max(1, (overlap * model_scale) - guard)

    def make_blend_weight(y0, y1, x0, x1):
        th = (y1 - y0) * model_scale
        tw = (x1 - x0) * model_scale
        wy = np.ones(th, dtype=np.float32)
        wx = np.ones(tw, dtype=np.float32)
        if y0 > 0 and th > guard + ramp:
            wy[:guard] = 0.001
            wy[guard : guard + ramp] = np.linspace(0.001, 1.0, ramp, dtype=np.float32)
        if y1 < wh and th > guard + ramp:
            wy[th - guard :] = 0.001
            wy[th - guard - ramp : th - guard] = np.linspace(1.0, 0.001, ramp, dtype=np.float32)
        if x0 > 0 and tw > guard + ramp:
            wx[:guard] = 0.001
            wx[guard : guard + ramp] = np.linspace(0.001, 1.0, ramp, dtype=np.float32)
        if x1 < ww and tw > guard + ramp:
            wx[tw - guard :] = 0.001
            wx[tw - guard - ramp : tw - guard] = np.linspace(1.0, 0.001, ramp, dtype=np.float32)
        return (wy[:, None] * wx[None, :])[:, :, None]

    y_starts = list(range(0, max(1, wh - tile_size + 1), step))
    if not y_starts or y_starts[-1] + tile_size < wh:
        y_starts.append(max(0, wh - tile_size))
    x_starts = list(range(0, max(1, ww - tile_size + 1), step))
    if not x_starts or x_starts[-1] + tile_size < ww:
        x_starts.append(max(0, ww - tile_size))

    coords = [(y0, min(wh, y0 + tile_size), x0, min(ww, x0 + tile_size)) for y0 in y_starts for x0 in x_starts]

    def _exec_tile(c):
        y0, y1, x0, x1 = c
        return c, run_patch(work[y0:y1, x0:x1])

    if max_workers > 1 and len(coords) > 1:
        with ThreadPoolExecutor(max_workers=min(max_workers, len(coords))) as ex:
            tile_results = list(ex.map(_exec_tile, coords))
    else:
        tile_results = [_exec_tile(c) for c in coords]

    for (y0, y1, x0, x1), out_tile in tile_results:
        oy0, oy1 = y0 * model_scale, y1 * model_scale
        ox0, ox1 = x0 * model_scale, x1 * model_scale
        wt = make_blend_weight(y0, y1, x0, x1)
        out_acc[oy0:oy1, ox0:ox1] += out_tile * wt
        w_acc[oy0:oy1, ox0:ox1] += wt

    blended = np.clip(out_acc / np.maximum(w_acc, 1e-6), 0.0, 1.0)
    res = np.clip(np.round(blended * 255.0), 0, 255).astype(np.uint8)
    return res[: h * model_scale, : w * model_scale]


def _bleed_rgb_into_transparent(rgb_u8, alpha_u8):
    """Fill fully/nearly transparent border pixels with nearest opaque color before filtering/SR."""
    solid = alpha_u8 >= 24
    if np.all(solid) or not np.any(solid):
        return rgb_u8
    out = rgb_u8.copy()
    _, lbls = cv2.distanceTransformWithLabels(
        (~solid).astype(np.uint8),
        cv2.DIST_L2,
        3,
        labelType=cv2.DIST_LABEL_PIXEL,
    )
    sy, sx = np.where(solid)
    fix = (~solid) & (lbls >= 1) & (lbls <= len(sy))
    if np.any(fix):
        idx = lbls[fix] - 1
        out[fix] = rgb_u8[sy[idx], sx[idx]]
    return out


def load_rgba(image_path):
    """Load an image via Pillow (safe for Arabic/Unicode paths on Windows) as RGBA uint8."""
    with Image.open(image_path) as im:
        return np.array(im.convert("RGBA"), dtype=np.uint8)


def save_rgba_png(rgba_array, out_path):
    """Save RGBA uint8 array as PNG via Pillow."""
    parent = os.path.dirname(out_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    Image.fromarray(rgba_array, mode="RGBA").save(out_path, format="PNG")


def save_rgb_png(rgb_array, out_path):
    """Save RGB uint8 array as opaque PNG via Pillow."""
    parent = os.path.dirname(out_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    Image.fromarray(rgb_array, mode="RGB").save(out_path, format="PNG")


def run_inspect_mode(cfg):
    """Return image pixel dimensions and mode without loading heavy CV buffers."""
    image_path = cfg["image_path"]
    with Image.open(image_path) as im:
        w, h = im.size
        mode = im.mode
    return {"ok": True, "width": int(w), "height": int(h), "mode": str(mode)}


def _multi_step_lanczos(arr, target_w, target_h):
    """Upscale or resize an image smoothly in <=2x steps with Lanczos4."""
    cur = arr
    ch, cw = cur.shape[:2]
    while cw * 2 < target_w and ch * 2 < target_h:
        cw *= 2
        ch *= 2
        cur = cv2.resize(cur, (cw, ch), interpolation=cv2.INTER_LANCZOS4)
    if cw != target_w or ch != target_h:
        interp = cv2.INTER_AREA if (target_w < cw and target_h < ch) else cv2.INTER_LANCZOS4
        cur = cv2.resize(cur, (target_w, target_h), interpolation=interp)
    return cur


def _safe_reflect_pad(arr, pad_top, pad_bot, pad_left, pad_right):
    """Reflect-pad an RGB/gray array safely for any padding size, even larger than dim."""
    if pad_top == 0 and pad_bot == 0 and pad_left == 0 and pad_right == 0:
        return arr
    h, w = arr.shape[:2]
    mode = "reflect" if (h > 1 and w > 1) else "edge"
    if arr.ndim == 2:
        return np.pad(arr, ((pad_top, pad_bot), (pad_left, pad_right)), mode=mode)
    return np.pad(arr, ((pad_top, pad_bot), (pad_left, pad_right), (0, 0)), mode=mode)


def _estimate_interior_laplacian(rgb_u8):
    """Measure interior optical focus sharpness while suppressing JPEG ringing and white borders."""
    h, w = rgb_u8.shape[:2]
    if h < 16 or w < 16:
        return 0.0
    y0, y1 = max(1, int(round(h * 0.06))), min(h, int(round(h * 0.94)))
    x0, x1 = max(1, int(round(w * 0.06))), min(w, int(round(w * 0.94)))
    sub = rgb_u8[y0:y1, x0:x1]
    if sub.size == 0:
        return 0.0
    gray = cv2.cvtColor(sub, cv2.COLOR_RGB2GRAY).astype(np.float32)
    # Light pre-smooth suppresses 1px JPEG ringing that otherwise inflates Laplacian variance on blurry photos
    gray = cv2.GaussianBlur(gray, (0, 0), sigmaX=1.0, sigmaY=1.0)
    lap = cv2.Laplacian(gray, cv2.CV_32F)
    non_white = (sub.min(axis=2) < 244)
    if int(np.count_nonzero(non_white)) >= 64:
        return float(np.var(lap[non_white]))
    return float(np.var(lap))


def _run_nafnet_deblur(rgb_u8, sess, max_workers=1):
    """Run NAFNet blind motion/defocus deblurring with parallel multi-core seamless tiling."""
    h, w, _ = rgb_u8.shape
    if h == 0 or w == 0:
        return rgb_u8.copy()

    in_name = sess.get_inputs()[0].name

    def run_patch(patch_u8):
        arr = patch_u8.astype(np.float32) / 255.0
        inp = np.transpose(arr, (2, 0, 1))[None, ...]
        out = sess.run(None, {in_name: inp})[0]
        return np.transpose(np.clip(out[0], 0.0, 1.0), (1, 2, 0))

    if max(h, w) <= 512:
        tw = max(384, ((w + 15) // 16) * 16)
        th = max(384, ((h + 15) // 16) * 16)
        work = _safe_reflect_pad(rgb_u8, 0, th - h, 0, tw - w)
        out_img = run_patch(work)
        res = np.clip(np.round(out_img * 255.0), 0, 255).astype(np.uint8)
        return res[:h, :w]

    tile_size = 384
    overlap = 32
    ww = max(tile_size, ((w + 15) // 16) * 16)
    wh = max(tile_size, ((h + 15) // 16) * 16)
    work = _safe_reflect_pad(rgb_u8, 0, wh - h, 0, ww - w)

    out_acc = np.zeros((wh, ww, 3), dtype=np.float32)
    w_acc = np.zeros((wh, ww, 1), dtype=np.float32)
    step = tile_size - overlap
    guard = 10
    ramp = overlap - guard

    def make_blend(y0, y1, x0, x1):
        wy = np.ones(tile_size, dtype=np.float32)
        wx = np.ones(tile_size, dtype=np.float32)
        if y0 > 0:
            wy[:guard] = 0.001
            wy[guard : guard + ramp] = np.linspace(0.001, 1.0, ramp, dtype=np.float32)
        if y1 < wh:
            wy[tile_size - guard :] = 0.001
            wy[tile_size - guard - ramp : tile_size - guard] = np.linspace(1.0, 0.001, ramp, dtype=np.float32)
        if x0 > 0:
            wx[:guard] = 0.001
            wx[guard : guard + ramp] = np.linspace(0.001, 1.0, ramp, dtype=np.float32)
        if x1 < ww:
            wx[tile_size - guard :] = 0.001
            wx[tile_size - guard - ramp : tile_size - guard] = np.linspace(1.0, 0.001, ramp, dtype=np.float32)
        return (wy[:, None] * wx[None, :])[:, :, None]

    y_starts = list(range(0, max(1, wh - tile_size + 1), step))
    if y_starts[-1] + tile_size < wh:
        y_starts.append(wh - tile_size)
    x_starts = list(range(0, max(1, ww - tile_size + 1), step))
    if x_starts[-1] + tile_size < ww:
        x_starts.append(ww - tile_size)

    coords = [(y0, y0 + tile_size, x0, x0 + tile_size) for y0 in y_starts for x0 in x_starts]

    def _exec_tile(c):
        y0, y1, x0, x1 = c
        return c, run_patch(work[y0:y1, x0:x1])

    if max_workers > 1 and len(coords) > 1:
        with ThreadPoolExecutor(max_workers=min(max_workers, len(coords))) as ex:
            tile_results = list(ex.map(_exec_tile, coords))
    else:
        tile_results = [_exec_tile(c) for c in coords]

    for (y0, y1, x0, x1), out_tile in tile_results:
        wt = make_blend(y0, y1, x0, x1)
        out_acc[y0:y1, x0:x1] += out_tile * wt
        w_acc[y0:y1, x0:x1] += wt

    blended = np.clip(out_acc / np.maximum(w_acc, 1e-6), 0.0, 1.0)
    res = np.clip(np.round(blended * 255.0), 0, 255).astype(np.uint8)
    return res[:h, :w]


def _match_face_tone(src_512, restored_512):
    """Align restored GFPGAN Lab chroma/tone gently to source lighting so pasted faces look native."""
    src_lab = cv2.cvtColor(src_512, cv2.COLOR_RGB2LAB).astype(np.float32)
    rst_lab = cv2.cvtColor(restored_512, cv2.COLOR_RGB2LAB).astype(np.float32)
    cy0, cy1, cx0, cx1 = 96, 416, 96, 416

    for ch, weight, max_shift in ((0, 0.35, 10.0), (1, 0.80, 9.0), (2, 0.80, 9.0)):
        s_patch = src_lab[cy0:cy1, cx0:cx1, ch]
        r_patch = rst_lab[cy0:cy1, cx0:cx1, ch]
        shift = float(np.clip(np.mean(s_patch) - np.mean(r_patch), -max_shift, max_shift))
        rst_lab[:, :, ch] = np.clip(rst_lab[:, :, ch] + shift * weight, 0.0, 255.0)

    return cv2.cvtColor(np.round(rst_lab).astype(np.uint8), cv2.COLOR_LAB2RGB)


def _restore_faces_gfpgan(rgb_u8, alpha_u8, has_alpha, sharpen):
    """Detect faces via YuNet and restore facial sharpness & identity using GFPGAN v1.4."""
    h, w = rgb_u8.shape[:2]
    if h < 48 or w < 48:
        return rgb_u8, 0

    yunet_path = _ensure_model_file("face_det_yunet")
    if not yunet_path or not hasattr(cv2, "FaceDetectorYN"):
        return rgb_u8, 0

    sess_gfp, _, _ = _get_sr_session("face_gfpgan")
    if sess_gfp is None:
        return rgb_u8, 0

    bgr = rgb_u8[:, :, ::-1]
    det_scale = 1.0
    det_img = bgr
    if max(h, w) > 1200:
        det_scale = 1200.0 / float(max(h, w))
        dw = max(32, int(round(w * det_scale)))
        dh = max(32, int(round(h * det_scale)))
        det_img = cv2.resize(bgr, (dw, dh), interpolation=cv2.INTER_AREA)

    dh, dw = det_img.shape[:2]
    detector = cv2.FaceDetectorYN.create(yunet_path, "", (dw, dh), 0.72, 0.30, 20)
    _, faces = detector.detect(det_img)

    used_det_scale = det_scale
    if (faces is None or len(faces) == 0) and min(dh, dw) >= 120:
        half_w = max(32, dw // 2)
        half_h = max(32, dh // 2)
        det_half = cv2.resize(det_img, (half_w, half_h), interpolation=cv2.INTER_AREA)
        det2 = cv2.FaceDetectorYN.create(yunet_path, "", (half_w, half_h), 0.68, 0.30, 20)
        _, faces = det2.detect(det_half)
        used_det_scale = det_scale * (float(half_w) / float(dw))

    if faces is None or len(faces) == 0:
        return rgb_u8, 0

    # Sort largest bounding boxes first, cap at 8 faces
    faces_sorted = sorted(list(faces), key=lambda f: float(f[2]) * float(f[3]), reverse=True)[:8]

    # Build dual-zone soft facial feature mask in 512x512 aligned canonical space
    # Focuses crispness strictly on eyes/brows/nose/lips; keeps original skin/cheek-paint/hair intact
    mask_512 = np.zeros((512, 512), dtype=np.float32)
    cv2.ellipse(mask_512, (256, 280), (145, 165), 0.0, 0.0, 360.0, 0.30, -1)
    cv2.ellipse(mask_512, (193, 232), (62, 42), 0.0, 0.0, 360.0, 1.0, -1)
    cv2.ellipse(mask_512, (319, 232), (62, 42), 0.0, 0.0, 360.0, 1.0, -1)
    cv2.ellipse(mask_512, (256, 305), (42, 34), 0.0, 0.0, 360.0, 0.50, -1)
    cv2.ellipse(mask_512, (256, 372), (52, 26), 0.0, 0.0, 360.0, 0.38, -1)
    mask_512 = cv2.GaussianBlur(mask_512, (0, 0), sigmaX=20.0, sigmaY=20.0)
    mask_512[:18, :] = 0.0
    mask_512[-18:, :] = 0.0
    mask_512[:, :18] = 0.0
    mask_512[:, -18:] = 0.0

    in_name = sess_gfp.get_inputs()[0].name
    face_weight = min(0.68, 0.35 + float(sharpen) * 0.065)
    out_acc = rgb_u8.astype(np.float32)
    alpha_gate = (alpha_u8.astype(np.float32) / 255.0) if has_alpha else None
    restored_count = 0

    for f in faces_sorted:
        score = float(f[14])
        bw = float(f[2]) / float(used_det_scale)
        bh = float(f[3]) / float(used_det_scale)
        if score < 0.68 or bw < 44.0 or bh < 44.0:
            continue

        src_5pt = (f[4:14].reshape(5, 2) / float(used_det_scale)).astype(np.float32)
        y_re, y_le = float(src_5pt[0, 1]), float(src_5pt[1, 1])
        y_nose = float(src_5pt[2, 1])
        y_rm, y_lm = float(src_5pt[3, 1]), float(src_5pt[4, 1])
        if not (max(y_re, y_le) < y_nose < min(y_rm, y_lm)):
            continue

        # Reject flat-shaded cartoon / vector faces before running GFPGAN
        fx0 = max(0, int(round(float(f[0]) / float(used_det_scale))))
        fy0 = max(0, int(round(float(f[1]) / float(used_det_scale))))
        fx1 = min(w, int(round((float(f[0]) + float(f[2])) / float(used_det_scale))))
        fy1 = min(h, int(round((float(f[1]) + float(f[3])) / float(used_det_scale))))
        if fx1 - fx0 < 16 or fy1 - fy0 < 16:
            continue
        crop_s = cv2.resize(rgb_u8[fy0:fy1, fx0:fx1], (64, 64), interpolation=cv2.INTER_AREA)
        q = (crop_s // 16).astype(np.int32)
        codes = q[:, :, 0] * 256 + q[:, :, 1] * 16 + q[:, :, 2]
        _, cnts = np.unique(codes, return_counts=True)
        top3_frac = float(np.sort(cnts)[-3:].sum()) / float(codes.size)
        gray_s = cv2.cvtColor(crop_s, cv2.COLOR_RGB2GRAY).astype(np.float32)
        gmag = np.hypot(
            cv2.Sobel(gray_s, cv2.CV_32F, 1, 0, ksize=3),
            cv2.Sobel(gray_s, cv2.CV_32F, 0, 1, ksize=3),
        )
        flat_frac = float(np.mean(gmag < 4.0))
        if top3_frac > 0.60 or flat_frac > 0.35:
            continue

        M, _ = cv2.estimateAffinePartial2D(src_5pt, _FFHQ_5PT_512, method=cv2.LMEDS)
        if M is None:
            continue

        crop_512 = cv2.warpAffine(
            rgb_u8, M, (512, 512), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REFLECT_101
        )
        arr_in = (crop_512.astype(np.float32) / 255.0 - 0.5) / 0.5
        inp = np.transpose(arr_in, (2, 0, 1))[None, ...]
        g_out = sess_gfp.run(None, {in_name: inp})[0][0]
        g_out = np.transpose(np.clip(g_out * 0.5 + 0.5, 0.0, 1.0), (1, 2, 0))
        rst_512 = np.clip(np.round(g_out * 255.0), 0, 255).astype(np.uint8)
        rst_512 = _match_face_tone(crop_512, rst_512)

        # Divergence guard suppresses GFPGAN wherever low-freq color/shape diverges (cheek paint, occlusions)
        blur_src = cv2.GaussianBlur(crop_512.astype(np.float32), (0, 0), sigmaX=5.0, sigmaY=5.0)
        blur_rst = cv2.GaussianBlur(rst_512.astype(np.float32), (0, 0), sigmaX=5.0, sigmaY=5.0)
        color_div = np.linalg.norm(blur_rst - blur_src, axis=2)
        div_gate = cv2.GaussianBlur(np.clip(1.0 - (color_div - 10.0) / 18.0, 0.0, 1.0), (0, 0), 5.0)

        # Frequency-split keeps 100% original identity/skin structure + injects crisp optical eye/lash focus
        lf_src = cv2.GaussianBlur(crop_512.astype(np.float32), (0, 0), sigmaX=8.0, sigmaY=8.0)
        lf_rst = cv2.GaussianBlur(rst_512.astype(np.float32), (0, 0), sigmaX=8.0, sigmaY=8.0)
        hf_rst = rst_512.astype(np.float32) - lf_rst
        fs_512 = np.clip(
            np.round(lf_src + hf_rst * 0.88 + (lf_rst - lf_src) * 0.25), 0, 255
        ).astype(np.uint8)

        warped_face = cv2.warpAffine(
            fs_512,
            M,
            (w, h),
            flags=cv2.WARP_INVERSE_MAP | cv2.INTER_CUBIC,
            borderMode=cv2.BORDER_REFLECT_101,
        ).astype(np.float32)
        warped_mask = cv2.warpAffine(
            mask_512 * div_gate,
            M,
            (w, h),
            flags=cv2.WARP_INVERSE_MAP | cv2.INTER_LINEAR,
            borderMode=cv2.BORDER_CONSTANT,
            borderValue=0.0,
        )
        w_eff = np.clip(warped_mask * face_weight, 0.0, 1.0)
        if alpha_gate is not None:
            w_eff *= alpha_gate
        w_eff = w_eff[:, :, None]

        out_acc = out_acc * (1.0 - w_eff) + warped_face * w_eff
        restored_count += 1

    return np.clip(np.round(out_acc), 0, 255).astype(np.uint8), restored_count


def run_enhance_mode(cfg):
    """Restore blurry/compressed WhatsApp images using NAFNet Deblur + AI SR + GFPGAN + crisp detail polish."""
    image_path = cfg["image_path"]
    output_path = cfg["output_path"]
    preset = str(cfg.get("preset", "photo"))
    upscale = int(round(float(cfg.get("upscale", 2))))
    upscale = max(1, min(4, upscale))
    dejpeg = max(0.0, min(10.0, float(cfg.get("dejpeg", 5.0))))
    sharpen = max(0.0, min(10.0, float(cfg.get("sharpen", 5.0))))
    color_boost = max(0.0, min(10.0, float(cfg.get("color_boost", 3.0))))

    rgba = load_rgba(image_path)
    orig_h, orig_w = rgba.shape[:2]
    rgb = rgba[:, :, :3].copy()
    alpha = rgba[:, :, 3].copy()
    has_alpha = bool(np.any(alpha < 252))

    if has_alpha:
        rgb = _bleed_rgb_into_transparent(rgb, alpha)

    max_orig = max(orig_w, orig_h)
    eff_scale = float(upscale)
    if max_orig * eff_scale > 4200.0:
        eff_scale = max(1.0, 4200.0 / float(max_orig))
    new_w = max(1, int(round(orig_w * eff_scale)))
    new_h = max(1, int(round(orig_h * eff_scale)))

    # 1. Progressive JPEG De-blocking & Chroma Cleanup (responsive across EVERY level 1..10, even with AI!)
    if dejpeg > 0.0 and float(np.std(rgb)) >= 1.5:
        ycrcb = cv2.cvtColor(rgb, cv2.COLOR_RGB2YCrCb)
        y_ch = ycrcb[:, :, 0]
        sigma_c = 6.0 + dejpeg * 3.4
        cr_clean = cv2.bilateralFilter(ycrcb[:, :, 1], 5, sigma_c, 6.0 + dejpeg * 1.6)
        cb_clean = cv2.bilateralFilter(ycrcb[:, :, 2], 5, sigma_c, 6.0 + dejpeg * 1.6)
        # Edge-preserving luminance macroblock smoothing scaled smoothly by dejpeg (never smears strong edges)
        if dejpeg >= 2.0:
            sigma_y = 4.0 + dejpeg * 2.6
            y_bil = cv2.bilateralFilter(y_ch, 5, sigma_y, 3.0 + dejpeg * 0.55)
            mix_y = min(0.58, (dejpeg - 1.0) * 0.062)
            y_ch = np.clip(
                np.round(y_ch.astype(np.float32) * (1.0 - mix_y) + y_bil.astype(np.float32) * mix_y),
                0,
                255,
            ).astype(np.uint8)
        if dejpeg >= 6.0 and max(orig_w, orig_h) <= 1600:
            # Stronger WhatsApp 8x8 block & mosquito-noise removal at high dejpeg levels (6..10)
            h_nlm = 2.0 + (dejpeg - 5.0) * 1.35
            y_nlm = cv2.fastNlMeansDenoising(y_ch, None, h=h_nlm, templateWindowSize=5, searchWindowSize=13)
            mix_n = min(0.65, (dejpeg - 5.0) * 0.13)
            y_ch = np.clip(
                np.round(y_ch.astype(np.float32) * (1.0 - mix_n) + y_nlm.astype(np.float32) * mix_n),
                0,
                255,
            ).astype(np.uint8)
        rgb = cv2.cvtColor(cv2.merge([y_ch, cr_clean, cb_clean]), cv2.COLOR_YCrCb2RGB)

    is_flat = float(np.std(rgb)) < 1.5
    lap_int = _estimate_interior_laplacian(rgb) if not is_flat else 0.0
    # Only skip heavy AI on flat solid colors or when user explicitly set 1x + dejpeg=0 + sharpen=0
    skip_heavy_ai = is_flat or (upscale <= 1 and dejpeg <= 0.0 and sharpen <= 0.0)

    # 2. Stage 1 — Adaptive Blind AI Motion & Out-of-Focus Deblurring (NAFNet)
    used_deblur = False
    needs_deblur = (sharpen >= 2.0) and (lap_int < 55.0 or sharpen >= 7.0)
    if needs_deblur and not skip_heavy_ai:
        sess_naf, _, _ = _get_sr_session("deblur_nafnet")
        if sess_naf is not None:
            try:
                naf_workers, _ = _tile_worker_config("deblur_nafnet")
                if max_orig > 768:
                    d_scale = 768.0 / float(max_orig)
                    dw = max(64, int(round(orig_w * d_scale)))
                    dh = max(64, int(round(orig_h * d_scale)))
                    naf_in = cv2.resize(rgb, (dw, dh), interpolation=cv2.INTER_AREA)
                    naf_small = _run_nafnet_deblur(naf_in, sess_naf, max_workers=naf_workers)
                    naf_out = cv2.resize(naf_small, (orig_w, orig_h), interpolation=cv2.INTER_LANCZOS4)
                else:
                    naf_out = _run_nafnet_deblur(rgb, sess_naf, max_workers=naf_workers)
                w_deb = max(0.0, min(1.0, (sharpen - 1.0) / 5.5))
                if w_deb >= 0.99:
                    rgb = naf_out
                elif w_deb > 0.0:
                    rgb = np.clip(
                        np.round(rgb.astype(np.float32) * (1.0 - w_deb) + naf_out.astype(np.float32) * w_deb),
                        0,
                        255,
                    ).astype(np.uint8)
                used_deblur = True
            except Exception:
                pass
        _release_all_sessions()

    naf_base = rgb.copy()

    # 3. Stage 2 — Blazing-Fast SOTA AI Super-Resolution (NTIRE-winning 4xNomos8k SPAN / 2xNomosUni / RealESR)
    engine_used = "classical_fallback"
    used_ai = False
    preferred_keys = []
    if not skip_heavy_ai and (upscale > 1 or sharpen > 0.0 or dejpeg > 0.0):
        if preset == "graphic":
            preferred_keys = ["4x_graphic", "4x_photo", "2x_photo"]
        elif upscale <= 2 and max_orig >= 520:
            # Native 2xNomosUni_compact_otf_medium runs in ~2.6s on 720x960 photos with crisp OTF de-JPEG!
            preferred_keys = ["2x_photo", "4x_photo"]
        else:
            # 4xNomos8k_span_otf_strong (2024 NTIRE SPAN) runs in ~3.3s on 28-core CPU (30x faster than RRDBNet!)
            preferred_keys = ["4x_photo", "2x_photo", "4x_graphic"]

    for mkey in preferred_keys:
        sess, mfile, mscale = _get_sr_session(mkey)
        if sess is not None:
            try:
                sr_workers, _ = _tile_worker_config(mkey)
                max_sr_in = 1080
                sr_src = rgb
                if max(sr_src.shape[:2]) > max_sr_in:
                    sc = float(max_sr_in) / float(max(sr_src.shape[:2]))
                    sr_w = max(32, int(round(sr_src.shape[1] * sc)))
                    sr_h = max(32, int(round(sr_src.shape[0] * sc)))
                    sr_src = cv2.resize(sr_src, (sr_w, sr_h), interpolation=cv2.INTER_AREA)

                sr_rgb = _run_onnx_sr_tiled(
                    sr_src, sess, mscale, tile_size=320, overlap=24, max_workers=sr_workers
                )
                sh_sr, sw_sr = sr_rgb.shape[:2]
                if sw_sr != new_w or sh_sr != new_h:
                    interp = cv2.INTER_AREA if (new_w <= sw_sr and new_h <= sh_sr) else cv2.INTER_LANCZOS4
                    sr_rgb = cv2.resize(sr_rgb, (new_w, new_h), interpolation=interp)

                if preset == "graphic":
                    rgb = sr_rgb
                else:
                    lan_base = _multi_step_lanczos(naf_base, new_w, new_h)
                    # Let the SOTA AI SR drive 60%..92% of the output cleanly scaled by dejpeg & sharpen
                    sr_w = min(0.92, 0.58 + 0.018 * dejpeg + 0.016 * sharpen)
                    rgb = np.clip(
                        np.round(lan_base.astype(np.float32) * (1.0 - sr_w) + sr_rgb.astype(np.float32) * sr_w),
                        0,
                        255,
                    ).astype(np.uint8)
                engine_used = f"onnx:{os.path.splitext(mfile)[0]}"
                used_ai = True
                break
            except Exception:
                pass
    _release_all_sessions()

    if not used_ai:
        if dejpeg >= 2.0 and not is_flat:
            ycrcb = cv2.cvtColor(rgb, cv2.COLOR_RGB2YCrCb)
            y_ch = ycrcb[:, :, 0]
            h_den = 2.0 + dejpeg * 0.55
            y_den = cv2.fastNlMeansDenoising(y_ch, None, h=h_den, templateWindowSize=5, searchWindowSize=15)
            mix_y = min(0.75, 0.25 + dejpeg * 0.05)
            y_clean = np.clip(np.round(y_ch.astype(np.float32) * (1.0 - mix_y) + y_den.astype(np.float32) * mix_y), 0, 255).astype(np.uint8)
            rgb = cv2.cvtColor(cv2.merge([y_clean, ycrcb[:, :, 1], ycrcb[:, :, 2]]), cv2.COLOR_YCrCb2RGB)
        if new_w != orig_w or new_h != orig_h:
            rgb = _multi_step_lanczos(rgb, new_w, new_h)

    if has_alpha and (new_w != orig_w or new_h != orig_h):
        alpha = _multi_step_lanczos(alpha, new_w, new_h)
        alpha = np.clip(np.round((alpha.astype(np.float32) - 128.0) * 1.06 + 128.0), 0, 255).astype(np.uint8)

    # 4. Stage 3 — Fidelity-Preserving Neural Eye/Feature Clarity (GFPGAN Frequency-Split)
    faces_restored = 0
    if preset in ("photo", "print_boost") and sharpen >= 2.0 and not skip_heavy_ai:
        try:
            rgb, faces_restored = _restore_faces_gfpgan(rgb, alpha, has_alpha, sharpen)
        except Exception:
            faces_restored = 0
        finally:
            _release_all_sessions()

    # 5. Stage 4 — Post-SR optical clarity + subtle organic sensor micro-texture on photos (prevents waxy plastic look)
    if sharpen > 0.0 and not is_flat:
        ycrcb = cv2.cvtColor(rgb, cv2.COLOR_RGB2YCrCb)
        y_f = ycrcb[:, :, 0].astype(np.float32)
        if preset == "graphic":
            b_fine = cv2.GaussianBlur(y_f, (0, 0), sigmaX=0.75, sigmaY=0.75)
            b_med = cv2.GaussianBlur(y_f, (0, 0), sigmaX=1.70, sigmaY=1.70)
            detail = 0.72 * (y_f - b_fine) + 0.28 * (y_f - b_med)
            if used_ai or used_deblur:
                gate = np.clip((np.abs(detail) - 1.8) / 3.2, 0.0, 1.0)
                amount = 0.22 + sharpen * 0.085
                max_delta = 46.0
            else:
                gate = np.clip((np.abs(detail) - 1.8) / 2.6, 0.0, 1.0)
                amount = 0.34 + sharpen * 0.16
                max_delta = 52.0
            delta = np.clip(detail * amount * gate, -max_delta, max_delta)
            ycrcb[:, :, 0] = np.clip(np.round(y_f + delta), 0, 255).astype(np.uint8)
        else:
            b_fine = cv2.GaussianBlur(y_f, (0, 0), sigmaX=0.85, sigmaY=0.85)
            b_med = cv2.GaussianBlur(y_f, (0, 0), sigmaX=2.0, sigmaY=2.0)
            detail = 0.65 * (y_f - b_fine) + 0.35 * (y_f - b_med)
            gate = np.clip((np.abs(detail) - 1.3) / 3.0, 0.0, 1.0)
            amount = (0.28 + sharpen * 0.09) if (used_ai or used_deblur) else (0.28 + sharpen * 0.14)
            max_delta = 34.0 if (used_ai or used_deblur) else 44.0
            y_out = y_f + np.clip(detail * amount * gate, -max_delta, max_delta)
            if sharpen >= 3.0:
                rng = np.random.default_rng(42)
                non_white = (rgb.min(axis=2) < 245).astype(np.float32)
                grain = cv2.GaussianBlur(
                    rng.normal(0.0, 1.10, y_f.shape).astype(np.float32),
                    (3, 3),
                    sigmaX=0.55,
                    sigmaY=0.55,
                ) * non_white
                y_out = y_out + grain
            ycrcb[:, :, 0] = np.clip(np.round(y_out), 0, 255).astype(np.uint8)
        rgb = cv2.cvtColor(ycrcb, cv2.COLOR_YCrCb2RGB)

    # 6. Print tone/color lift (subtle LAB CLAHE + HSV saturation boost)
    cb_eff = min(10.0, color_boost + (2.5 if preset == "print_boost" else 0.0))
    if cb_eff > 0.0 and not is_flat:
        lab = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB)
        l_ch, a_ch, b_ch = cv2.split(lab)
        clahe = cv2.createCLAHE(clipLimit=1.0 + cb_eff * 0.08, tileGridSize=(8, 8))
        l_eq = clahe.apply(l_ch)
        mix = min(0.28, 0.04 + cb_eff * 0.022)
        l_final = np.clip(
            np.round(l_ch.astype(np.float32) * (1.0 - mix) + l_eq.astype(np.float32) * mix),
            0,
            255,
        ).astype(np.uint8)
        rgb = cv2.cvtColor(cv2.merge([l_final, a_ch, b_ch]), cv2.COLOR_LAB2RGB)

        hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV).astype(np.float32)
        sat_mul = 1.0 + cb_eff * (0.028 if preset == "print_boost" else 0.018)
        hsv[:, :, 1] = np.clip(hsv[:, :, 1] * sat_mul, 0, 255)
        rgb = cv2.cvtColor(hsv.astype(np.uint8), cv2.COLOR_HSV2RGB)

    if has_alpha:
        out_rgba = np.dstack([rgb, alpha])
        save_rgba_png(out_rgba, output_path)
    else:
        save_rgb_png(rgb, output_path)

    return {
        "ok": True,
        "output_path": output_path.replace("\\", "/"),
        "orig_width": int(orig_w),
        "orig_height": int(orig_h),
        "new_width": int(new_w),
        "new_height": int(new_h),
        "engine": engine_used,
        "deblur_used": bool(used_deblur),
        "faces_restored": int(faces_restored),
    }


def _estimate_illumination_bg(rgb_u8):
    """Estimate smooth local paper/shadow background field per RGB channel."""
    h, w = rgb_u8.shape[:2]
    max_work = 420
    scale = min(1.0, float(max_work) / float(max(h, w)))
    if scale < 1.0:
        sw = max(16, int(round(w * scale)))
        sh = max(16, int(round(h * scale)))
        small = cv2.resize(rgb_u8, (sw, sh), interpolation=cv2.INTER_AREA)
    else:
        sw, sh = w, h
        small = rgb_u8

    k_dim = max(9, min(25, (min(sh, sw) // 16) | 1))
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k_dim, k_dim))
    closed = cv2.morphologyEx(small, cv2.MORPH_CLOSE, kernel)
    sigma = max(12.0, float(min(sh, sw)) / 12.0)
    bg_small = cv2.GaussianBlur(closed.astype(np.float32), (0, 0), sigmaX=sigma, sigmaY=sigma)
    if scale < 1.0:
        bg_full = cv2.resize(bg_small, (w, h), interpolation=cv2.INTER_LINEAR)
    else:
        bg_full = bg_small
    return np.maximum(bg_full, 12.0)


def _estimate_deskew_angle(norm_gray):
    """Estimate small skew angle in degrees within [-15, 15], or 0.0 if aligned."""
    h, w = norm_gray.shape
    ink = (norm_gray < 200).astype(np.uint8) * 255
    if int(np.count_nonzero(ink)) < 30:
        return 0.0

    # Try HoughLinesP on dilated ink blobs to align text lines or horizontal signatures
    dil_k = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 2))
    ink_lines = cv2.dilate(ink, dil_k)
    edges = cv2.Canny(ink_lines, 50, 150)
    min_len = max(18, min(h, w) // 14)
    lines = cv2.HoughLinesP(edges, 1, math.pi / 180.0, threshold=25, minLineLength=min_len, maxLineGap=10)

    angles = []
    weights = []
    if lines is not None:
        for row in np.asarray(lines).reshape(-1, 4):
            x1, y1, x2, y2 = row
            dx = float(x2 - x1)
            dy = float(y2 - y1)
            length = math.hypot(dx, dy)
            if length < min_len:
                continue
            ang = math.degrees(math.atan2(dy, dx))
            if ang > 90.0:
                ang -= 180.0
            elif ang < -90.0:
                ang += 180.0
            if -15.0 <= ang <= 15.0:
                angles.append(ang)
                weights.append(length)

    if len(angles) >= 2:
        order = np.argsort(angles)
        sorted_a = np.asarray(angles, dtype=np.float64)[order]
        sorted_w = np.asarray(weights, dtype=np.float64)[order]
        cum_w = np.cumsum(sorted_w)
        med_idx = int(np.searchsorted(cum_w, cum_w[-1] * 0.5))
        angle = float(sorted_a[min(med_idx, len(sorted_a) - 1)])
    else:
        ys, xs = np.where(ink > 0)
        if xs.size < 40:
            return 0.0
        pts = np.column_stack([xs.astype(np.float64), ys.astype(np.float64)])
        pts -= pts.mean(axis=0)
        cov = np.cov(pts, rowvar=False)
        eigvals, eigvecs = np.linalg.eigh(cov)
        if eigvals[1] <= eigvals[0] * 1.4:
            return 0.0
        v = eigvecs[:, 1]
        ang = math.degrees(math.atan2(v[1], v[0]))
        if ang > 45.0:
            ang -= 90.0
        elif ang < -45.0:
            ang += 90.0
        if abs(ang) > 15.0:
            return 0.0
        angle = ang

    if abs(angle) < 0.4:
        return 0.0
    return round(float(angle), 3)


def _trace_vector_paths(binary_fg_u8, smoothness=3.0):
    """Extract filled outer+hole vector polygons with Ramer-Douglas-Peucker simplification."""
    h, w = binary_fg_u8.shape
    if int(np.count_nonzero(binary_fg_u8)) == 0:
        return []

    pad = max(6, int(round(smoothness * 2)) + 6)
    padded = cv2.copyMakeBorder(binary_fg_u8, pad, pad, pad, pad, cv2.BORDER_CONSTANT, value=0)
    d_out = cv2.distanceTransform((padded == 0).astype(np.uint8), cv2.DIST_L2, 5)
    d_in = cv2.distanceTransform((padded > 0).astype(np.uint8), cv2.DIST_L2, 5)
    sdf = np.where(padded > 0, -(d_in - 0.5), d_out - 0.5).astype(np.float32)

    if smoothness > 0.0:
        sigma = 0.25 + float(smoothness) * 0.25
        sdf = cv2.GaussianBlur(sdf, (0, 0), sigmaX=sigma, sigmaY=sigma)

    raw_contours = measure.find_contours(sdf, level=0.0)
    min_area = max(9.0, float(w * h) * 0.00008)

    surviving = []
    eps = 0.35 + float(smoothness) * 0.14
    for c in raw_contours:
        if len(c) < 3:
            continue
        pts = np.column_stack([c[:, 1] - float(pad) + 0.5, c[:, 0] - float(pad) + 0.5]).astype(np.float64)
        approx = cv2.approxPolyDP(pts.reshape(-1, 1, 2).astype(np.float32), epsilon=eps, closed=True)
        sim_pts = approx.reshape(-1, 2).astype(np.float64)
        if len(sim_pts) < 3:
            continue
        x = sim_pts[:, 0]
        y = sim_pts[:, 1]
        area = 0.5 * abs(float(np.sum(x * np.roll(y, -1) - np.roll(x, -1) * y)))
        if area < min_area:
            continue
        surviving.append({
            "pts": sim_pts,
            "poly_f32": sim_pts.reshape(-1, 1, 2).astype(np.float32),
            "area": area,
            "parent_idx": -1,
            "depth": 0,
            "group_id": None,
        })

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

    next_gid = 1
    ordered = []
    for item in surviving:
        is_hole = (item["depth"] % 2 == 1)
        if not is_hole:
            item["group_id"] = next_gid
            item["is_hole"] = False
            next_gid += 1
            ordered.append(item)
        else:
            parent_item = surviving[item["parent_idx"]]
            if parent_item.get("group_id") is None:
                continue
            item["group_id"] = parent_item["group_id"]
            item["is_hole"] = True
            ordered.append(item)

    counts = {}
    for item in ordered:
        gid = item["group_id"]
        counts[gid] = counts.get(gid, 0) + 1

    paths_out = []
    for item in ordered:
        pts = item["pts"]
        norm_pts = [
            [round(float(px) / float(w), 6), round(float(py) / float(h), 6)]
            for px, py in pts
        ]
        gid = item["group_id"]
        paths_out.append({
            "groupId": gid,
            "isCompound": counts.get(gid, 1) > 1,
            "isHole": item["is_hole"],
            "points": norm_pts,
        })
    return paths_out


def run_clean_doc_mode(cfg):
    """Remove mobile shadows/yellowing, deskew, trim, and extract signature/stamp/doc."""
    image_path = cfg["image_path"]
    output_path = cfg["output_path"]
    doc_mode = str(cfg.get("doc_mode", "signature_transparent"))
    ink_color = str(cfg.get("ink_color", "original"))
    threshold_bias = max(-20.0, min(20.0, float(cfg.get("threshold_bias", 0.0))))
    auto_deskew = bool(cfg.get("auto_deskew", False))
    auto_trim = bool(cfg.get("auto_trim", True))
    vectorize = bool(cfg.get("vectorize", False))
    smoothness = max(0.0, min(10.0, float(cfg.get("smoothness", 3.0))))

    rgba = load_rgba(image_path)
    orig_h, orig_w = rgba.shape[:2]

    # Composite transparent regions onto pure white before illumination estimation
    alpha_orig = rgba[:, :, 3:4].astype(np.float32) / 255.0
    rgb_white = (
        rgba[:, :, :3].astype(np.float32) * alpha_orig
        + 255.0 * (1.0 - alpha_orig)
    ).clip(0, 255).astype(np.uint8)

    bg_rgb = _estimate_illumination_bg(rgb_white)
    norm_rgb = np.clip((rgb_white.astype(np.float32) / bg_rgb) * 255.0, 0, 255).astype(np.uint8)
    norm_gray = cv2.cvtColor(norm_rgb, cv2.COLOR_RGB2GRAY)

    deskew_angle = 0.0
    if auto_deskew:
        deskew_angle = _estimate_deskew_angle(norm_gray)
        if abs(deskew_angle) >= 0.4:
            rot_mat = cv2.getRotationMatrix2D((orig_w * 0.5, orig_h * 0.5), deskew_angle, 1.0)
            norm_rgb = cv2.warpAffine(
                norm_rgb,
                rot_mat,
                (orig_w, orig_h),
                flags=cv2.INTER_CUBIC,
                borderMode=cv2.BORDER_CONSTANT,
                borderValue=(255, 255, 255),
            )
            norm_gray = cv2.cvtColor(norm_rgb, cv2.COLOR_RGB2GRAY)

    vec_fg_mask = None
    if doc_mode == "paper_white":
        # Respect threshold_bias (-20..+20) cleanly in paper_white mode too!
        black_pt = float(np.clip(10.0 + threshold_bias * 0.75, 0.0, 42.0))
        white_pt = float(np.clip(235.0 - threshold_bias * 0.85, 200.0, 252.0))
        span = max(80.0, white_pt - black_pt)
        stretched = np.clip((norm_rgb.astype(np.float32) - black_pt) * (255.0 / span), 0, 255).astype(np.uint8)
        out_rgba = np.dstack([stretched, np.full((orig_h, orig_w), 255, dtype=np.uint8)])
        if auto_trim:
            content_mask = np.min(stretched, axis=2) < 245
        else:
            content_mask = None
        if vectorize:
            vec_thresh = float(np.clip(185.0 + threshold_bias * 1.5, 120.0, 235.0))
            vec_fg_mask = (cv2.cvtColor(stretched, cv2.COLOR_RGB2GRAY) < vec_thresh).astype(np.uint8) * 255
    elif doc_mode == "bw_print":
        block = max(15, (min(orig_h, orig_w) // 16) | 1)
        c_val = int(round(12.0 - threshold_bias * 0.35))
        bw_adapt = cv2.adaptiveThreshold(
            norm_gray,
            255,
            cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
            cv2.THRESH_BINARY,
            block,
            c_val,
        )
        dark_gate = (norm_gray < (205.0 + threshold_bias))
        bw_fg = (bw_adapt == 0) & dark_gate
        bw_val = np.where(bw_fg, np.uint8(0), np.uint8(255))
        bw_rgb = np.stack([bw_val, bw_val, bw_val], axis=-1)
        out_rgba = np.dstack([bw_rgb, np.full((orig_h, orig_w), 255, dtype=np.uint8)])
        content_mask = bw_fg if auto_trim else None
        if vectorize:
            vec_fg_mask = bw_fg.astype(np.uint8) * 255
    else:
        # signature_transparent: preserve shadows removed, isolate dark + chromatic stamp ink
        darkness = 255.0 - norm_gray.astype(np.float32)
        chroma = (
            np.max(norm_rgb, axis=2).astype(np.float32)
            - np.min(norm_rgb, axis=2).astype(np.float32)
        )
        ink_strength = np.maximum(darkness, chroma * 1.15)

        low_cut = max(8.0, 26.0 - threshold_bias * 0.8)
        high_cut = max(low_cut + 20.0, 96.0 - threshold_bias * 1.4)
        clean_alpha = np.clip(
            np.round((ink_strength - low_cut) * (255.0 / (high_cut - low_cut))),
            0,
            255,
        ).astype(np.uint8)

        # Remove tiny isolated 1-2px sensor noise while preserving thin strokes
        support = (clean_alpha > 20).astype(np.uint8)
        n_lbl, labels, stats, _ = cv2.connectedComponentsWithStats(support, connectivity=8)
        if n_lbl > 1:
            areas = stats[:, cv2.CC_STAT_AREA]
            noise_lut = np.ones(n_lbl, dtype=bool)
            noise_lut[0] = False
            for lbl in range(1, n_lbl):
                if int(areas[lbl]) <= 2:
                    noise_lut[lbl] = False
            clean_alpha = np.where(noise_lut[labels], clean_alpha, 0).astype(np.uint8)

        if ink_color == "black":
            ink_rgb = np.zeros((orig_h, orig_w, 3), dtype=np.uint8)
        elif ink_color == "stamp_blue":
            ink_rgb = np.full((orig_h, orig_w, 3), [18, 52, 168], dtype=np.uint8)
        else:
            # Darken faint background wash slightly so original stamp/ink color pops cleanly
            ink_rgb = np.clip((norm_rgb.astype(np.float32) - 18.0) * (255.0 / 237.0), 0, 255).astype(np.uint8)

        out_rgba = np.dstack([ink_rgb, clean_alpha])
        content_mask = (clean_alpha > 8) if auto_trim else None
        if vectorize:
            vec_fg_mask = (clean_alpha >= 96).astype(np.uint8) * 255

    norm_bounds = [0.0, 0.0, 1.0, 1.0]
    if auto_trim and content_mask is not None and np.any(content_mask):
        nz_y, nz_x = np.where(content_mask)
        cx0 = max(0, int(nz_x.min()) - 6)
        cy0 = max(0, int(nz_y.min()) - 6)
        cx1 = min(orig_w, int(nz_x.max()) + 7)
        cy1 = min(orig_h, int(nz_y.max()) + 7)
        out_rgba = out_rgba[cy0:cy1, cx0:cx1]
        if vec_fg_mask is not None:
            vec_fg_mask = vec_fg_mask[cy0:cy1, cx0:cx1]
        norm_bounds = [
            round(cx0 / float(orig_w), 6),
            round(cy0 / float(orig_h), 6),
            round(cx1 / float(orig_w), 6),
            round(cy1 / float(orig_h), 6),
        ]

    vector_paths = []
    if vectorize and vec_fg_mask is not None:
        vector_paths = _trace_vector_paths(vec_fg_mask, smoothness=smoothness)

    if doc_mode in ("paper_white", "bw_print"):
        save_rgb_png(out_rgba[:, :, :3], output_path)
    else:
        save_rgba_png(out_rgba, output_path)

    new_h, new_w = out_rgba.shape[:2]
    return {
        "ok": True,
        "output_path": output_path.replace("\\", "/"),
        "orig_width": int(orig_w),
        "orig_height": int(orig_h),
        "new_width": int(new_w),
        "new_height": int(new_h),
        "deskew_angle": deskew_angle,
        "norm_bounds": norm_bounds,
        "vector_paths": vector_paths,
    }


def _dispatch_cfg(cfg):
    mode = cfg.get("mode")
    if mode == "inspect":
        return run_inspect_mode(cfg)
    if mode == "enhance":
        return run_enhance_mode(cfg)
    if mode == "clean_doc":
        return run_clean_doc_mode(cfg)
    return {"ok": False, "error": f"Unknown mode: {mode}"}


def _run_persistent_worker():
    """Keep ONNX sessions warm in RAM and process JSON job lines over stdin/stdout without startup blocking."""
    global _KEEP_SESSIONS_WARM
    _KEEP_SESSIONS_WARM = True
    try:
        import onnxruntime as ort
        ort.set_default_logger_severity(3)
    except Exception:
        pass

    sys.stdout.write(json.dumps({"ready": True}, ensure_ascii=False) + "\n")
    sys.stdout.flush()

    def _bg_warm():
        for k in ("4x_photo", "2x_photo", "4x_graphic"):
            try:
                _get_sr_session(k)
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
    parser = argparse.ArgumentParser(description="WhatsApp Photo Fix Image Engine")
    parser.add_argument("--worker", action="store_true", help="Run persistent warm stdio JSON worker")
    parser.add_argument("--config", help="Path to UTF-8 JSON config")
    parser.add_argument("--out", help="Path to UTF-8 JSON result")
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
