"""True Open-Source Multi-Color Vectorizer (VTracer) & Native Vector SVG -> PDF Engine for CIPHER Drop.

Pure vtracer + lxml + Pillow + NumPy + PyMuPDF (100% frozen-EXE safe, zero cv2 dependency).
"""

from __future__ import annotations

import base64
import io
import math
import os
import re
import tempfile
from typing import Any

import numpy as np
import pymupdf
import vtracer
from lxml import etree
from PIL import Image, ImageCms, ImageOps

from .arabic_ocr import has_arabic
from .font_registry import resolve_font_spec


_SENTINEL_CANDIDATES: tuple[tuple[int, int, int], ...] = (
    (255, 0, 255),
    (0, 255, 255),
    (1, 254, 2),
    (254, 1, 128),
    (2, 1, 254),
    (254, 254, 1),
)

_VTRACER_PRESETS: dict[str, dict[str, Any]] = {
    "logo_flat": {
        "colormode": "color",
        "hierarchical": "stacked",
        "mode": "spline",
        "filter_speckle": 4,
        "color_precision": 6,
        "layer_difference": 12,
        "corner_threshold": 55,
        "length_threshold": 3.5,
        "max_iterations": 10,
        "splice_threshold": 45,
        "path_precision": 3,
    },
    "photo": {
        "colormode": "color",
        "hierarchical": "stacked",
        "mode": "spline",
        "filter_speckle": 8,
        "color_precision": 7,
        "layer_difference": 14,
        "corner_threshold": 60,
        "length_threshold": 4.0,
        "max_iterations": 10,
        "splice_threshold": 45,
        "path_precision": 2,
    },
    "document": {
        "colormode": "color",
        "hierarchical": "stacked",
        "mode": "spline",
        "filter_speckle": 2,
        "color_precision": 6,
        "layer_difference": 16,
        "corner_threshold": 50,
        "length_threshold": 3.5,
        "max_iterations": 10,
        "splice_threshold": 45,
        "path_precision": 3,
    },
}

_CSS_NAMED_COLORS: dict[str, tuple[int, int, int]] = {
    "black": (0, 0, 0), "white": (255, 255, 255), "red": (255, 0, 0), "green": (0, 128, 0),
    "blue": (0, 0, 255), "yellow": (255, 255, 0), "cyan": (0, 255, 255), "aqua": (0, 255, 255),
    "magenta": (255, 0, 255), "fuchsia": (255, 0, 255), "gray": (128, 128, 128), "grey": (128, 128, 128),
    "silver": (192, 192, 192), "maroon": (128, 0, 0), "olive": (128, 128, 0), "lime": (0, 255, 0),
    "teal": (0, 128, 128), "navy": (0, 0, 128), "purple": (128, 0, 128), "orange": (255, 165, 0),
    "gold": (255, 215, 0), "pink": (255, 192, 203), "brown": (165, 42, 42), "coral": (255, 127, 80),
    "crimson": (220, 20, 60), "darkblue": (0, 0, 139), "darkcyan": (0, 139, 139), "darkgray": (169, 169, 169),
    "darkgrey": (169, 169, 169), "darkgreen": (0, 100, 0), "darkorange": (255, 140, 0),
    "darkred": (139, 0, 0), "deeppink": (255, 20, 147), "deepskyblue": (0, 191, 255),
    "dimgray": (105, 105, 105), "dodgerblue": (30, 144, 255), "firebrick": (178, 34, 34),
    "forestgreen": (34, 139, 34), "gainsboro": (220, 220, 220), "goldenrod": (218, 165, 32),
    "greenyellow": (173, 255, 47), "hotpink": (255, 105, 180), "indianred": (205, 92, 92),
    "indigo": (75, 0, 130), "ivory": (255, 255, 240), "khaki": (240, 230, 140),
    "lavender": (230, 230, 250), "lightblue": (173, 216, 230), "lightcoral": (240, 128, 128),
    "lightgray": (211, 211, 211), "lightgrey": (211, 211, 211), "lightgreen": (144, 238, 144),
    "lightpink": (255, 182, 193), "lightsalmon": (255, 160, 122), "lightseagreen": (32, 178, 170),
    "lightskyblue": (135, 206, 250), "lightslategray": (119, 136, 153), "lightyellow": (255, 255, 224),
    "limegreen": (50, 205, 50), "linen": (250, 240, 230), "mediumblue": (0, 0, 205),
    "mediumseagreen": (60, 179, 113), "midnightblue": (25, 25, 112), "mintcream": (245, 255, 250),
    "moccasin": (255, 228, 181), "oldlace": (253, 245, 230), "olivedrab": (107, 142, 35),
    "orangered": (255, 69, 0), "orchid": (218, 112, 214), "palegreen": (152, 251, 152),
    "paleturquoise": (175, 238, 238), "peru": (205, 133, 63), "plum": (221, 160, 221),
    "powderblue": (176, 224, 230), "rebeccapurple": (102, 51, 153), "rosybrown": (188, 143, 143),
    "royalblue": (65, 105, 225), "saddlebrown": (139, 69, 19), "salmon": (250, 128, 114),
    "sandybrown": (244, 164, 96), "seagreen": (46, 139, 87), "seashell": (255, 245, 238),
    "sienna": (160, 82, 45), "skyblue": (135, 206, 235), "slateblue": (106, 90, 205),
    "slategray": (112, 128, 144), "slategrey": (112, 128, 144), "snow": (255, 250, 250),
    "springgreen": (0, 255, 127), "steelblue": (70, 130, 180), "tan": (210, 180, 140),
    "thistle": (216, 191, 216), "tomato": (255, 99, 71), "turquoise": (64, 224, 208),
    "violet": (238, 130, 238), "wheat": (245, 222, 179), "whitesmoke": (245, 245, 245),
    "yellowgreen": (154, 205, 50),
}

_KAPPA = 0.5522847498307936
_SVG_NS = "http://www.w3.org/2000/svg"
_XLINK_HREF = "{http://www.w3.org/1999/xlink}href"
_NUM_TOKEN_RE = re.compile(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")
_TRANSFORM_RE = re.compile(r"([a-zA-Z]+)\s*\(([^)]*)\)")
_CSS_RULE_RE = re.compile(r"([^{}]+)\{([^{}]*)\}")
_URL_REF_RE = re.compile(r"url\(\s*['\"]?#([^)'\"\s]+)['\"]?\s*\)", re.IGNORECASE)


# ── Image Normalization & Classification ──────────────────────────────────────


def _parse_dpi(raw_dpi: Any) -> tuple[float, float] | None:
    if isinstance(raw_dpi, (tuple, list)) and len(raw_dpi) >= 2:
        try:
            dx, dy = float(raw_dpi[0]), float(raw_dpi[1])
            if 1.0 <= dx <= 2400.0 and 1.0 <= dy <= 2400.0:
                return (dx, dy)
        except (TypeError, ValueError):
            pass
    return None


def load_normalized_image(img_path: str) -> tuple[Image.Image, dict[str, Any]]:
    """Open any raster image format with EXIF transpose, CMYK->sRGB ICC conversion, and clean alpha handling."""
    with Image.open(img_path) as raw:
        orig_mode = raw.mode
        orig_format = raw.format or os.path.splitext(img_path)[1].lstrip(".").upper()
        dpi = _parse_dpi(raw.info.get("dpi"))
        icc_profile = raw.info.get("icc_profile") if isinstance(raw.info.get("icc_profile"), (bytes, bytearray)) else None
        has_palette_alpha = "transparency" in raw.info

        im = ImageOps.exif_transpose(raw)
        if im.mode == "CMYK":
            converted = None
            if icc_profile:
                try:
                    src_prof = ImageCms.ImageCmsProfile(io.BytesIO(bytes(icc_profile)))
                    dst_prof = ImageCms.createProfile("sRGB")
                    converted = ImageCms.profileToProfile(im, src_prof, dst_prof, outputMode="RGB")
                except Exception:
                    converted = None
            im = converted if converted is not None else im.convert("RGB")
            # Drop CMYK ICC profile after converting into sRGB space so downstream encoders never tag sRGB as CMYK
            icc_profile = None
        elif has_palette_alpha or ("A" in im.getbands()) or im.mode in ("RGBA", "LA", "PA", "RGBa"):
            im = im.convert("RGBA")
        else:
            im = im.convert("RGB")

        im.load()

    if dpi:
        im.info["dpi"] = dpi
    if icc_profile:
        im.info["icc_profile"] = bytes(icc_profile)

    meta: dict[str, Any] = {
        "width": im.width,
        "height": im.height,
        "mode": im.mode,
        "orig_mode": orig_mode,
        "orig_format": orig_format,
        "has_alpha": im.mode == "RGBA",
        "dpi": dpi,
        "icc_profile": bytes(icc_profile) if icc_profile else None,
    }
    return im, meta


def classify_image_type(im: Image.Image) -> str:
    """Fast pure-NumPy classifier returning 'logo_flat', 'document', or 'photo'."""
    w, h = im.size
    scale = min(1.0, 256.0 / max(w, h, 1))
    sw = max(1, int(round(w * scale)))
    sh = max(1, int(round(h * scale)))
    small = im.resize((sw, sh), Image.Resampling.BILINEAR) if scale < 1.0 else im

    if small.mode == "RGBA":
        rgba = np.array(small, dtype=np.uint8)
        alpha = rgba[:, :, 3]
        if float(np.mean(alpha < 250)) >= 0.02:
            fg = rgba[alpha >= 128, :3]
            if len(fg) == 0:
                return "logo_flat"
            q4 = (fg[:, 0].astype(np.int32) >> 4) * 256 + (fg[:, 1].astype(np.int32) >> 4) * 16 + (fg[:, 2].astype(np.int32) >> 4)
            unique_fg = len(np.unique(q4))
            rgb_for_grad = rgba[:, :, :3].astype(np.int16)
            dx = np.abs(rgb_for_grad[:, 1:, :] - rgb_for_grad[:, :-1, :]).sum(axis=2)
            flat_ratio = float(np.mean(dx <= 8)) if dx.size else 1.0
            if unique_fg <= 320 or flat_ratio >= 0.35:
                return "logo_flat"
            return "photo"
        arr = rgba[:, :, :3]
    else:
        arr = np.array(small.convert("RGB"), dtype=np.uint8)

    r = arr[:, :, 0].astype(np.int32)
    g = arr[:, :, 1].astype(np.int32)
    b = arr[:, :, 2].astype(np.int32)

    q4 = (r >> 4) * 256 + (g >> 4) * 16 + (b >> 4)
    unique_q4 = int(len(np.unique(q4)))

    arr_i = arr.astype(np.int16)
    dx = np.abs(arr_i[:, 1:, :] - arr_i[:, :-1, :]).sum(axis=2)
    dy = np.abs(arr_i[1:, :, :] - arr_i[:-1, :, :]).sum(axis=2)
    flat_h = float(np.mean(dx <= 9)) if dx.size else 1.0
    flat_v = float(np.mean(dy <= 9)) if dy.size else 1.0
    flat_ratio = 0.5 * (flat_h + flat_v)

    gray = (0.299 * r + 0.587 * g + 0.114 * b)
    sat = np.maximum(np.maximum(r, g), b) - np.minimum(np.minimum(r, g), b)
    paper_ratio = float(np.mean((gray >= 205.0) & (sat <= 28)))
    ink_ratio = float(np.mean(gray <= 135.0))

    if paper_ratio >= 0.58 and 0.003 <= ink_ratio <= 0.38 and unique_q4 <= 260:
        return "document"
    if unique_q4 <= 95 or (flat_ratio >= 0.68 and unique_q4 <= 200):
        return "logo_flat"
    return "photo"


# ── True Multi-Color Raster -> Editable Spline SVG (VTracer) ──────────────────


def _pick_sentinel_rgb(fg_rgb: np.ndarray) -> tuple[int, int, int]:
    """Choose a sentinel color maximally distant from all foreground RGB colors."""
    if len(fg_rgb) == 0:
        return _SENTINEL_CANDIDATES[0]
    # Quantize to 5-bit unique colors so Euclidean distance check is O(few hundred)
    q = (fg_rgb >> 3).astype(np.int32)
    packed = q[:, 0] * 1024 + q[:, 1] * 32 + q[:, 2]
    _, uniq_idx = np.unique(packed, return_index=True)
    sample = fg_rgb[uniq_idx].astype(np.float32)

    best_cand = _SENTINEL_CANDIDATES[0]
    best_min_dist = -1.0
    for cand in _SENTINEL_CANDIDATES:
        c_arr = np.array(cand, dtype=np.float32)
        dists = np.sqrt(np.sum((sample - c_arr) ** 2, axis=1))
        min_d = float(np.min(dists))
        if min_d > best_min_dist:
            best_min_dist = min_d
            best_cand = cand
    return best_cand


def _parse_hex_or_rgb(color_str: str) -> tuple[int, int, int] | None:
    c = (color_str or "").strip().lower()
    if not c or c in ("none", "transparent"):
        return None
    if c.startswith("#"):
        h = c[1:]
        if len(h) == 3:
            return (int(h[0] * 2, 16), int(h[1] * 2, 16), int(h[2] * 2, 16))
        if len(h) in (6, 8):
            return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
        return None
    if c.startswith("rgb"):
        nums = _NUM_TOKEN_RE.findall(c)
        if len(nums) >= 3:
            vals = []
            for tok in nums[:3]:
                v = float(tok)
                vals.append(max(0, min(255, int(round(v)))))
            return (vals[0], vals[1], vals[2])
    return _CSS_NAMED_COLORS.get(c)


def _rgb_dist(a: tuple[int, int, int], b: tuple[int, int, int]) -> float:
    return math.sqrt((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2)


def vectorize_image_to_svg(
    img_path: str,
    out_svg: str,
    mode: str = "auto",
    max_dim: int = 1600,
) -> dict[str, Any]:
    """Trace any raster image into 100% real editable cubic-Bezier SVG paths using VTracer."""
    im, _meta = load_normalized_image(img_path)
    orig_w, orig_h = im.size
    img_class = classify_image_type(im) if mode == "auto" else (mode if mode in _VTRACER_PRESETS else "logo_flat")
    preset = dict(_VTRACER_PRESETS.get(img_class, _VTRACER_PRESETS["logo_flat"]))

    cap = min(int(max_dim), 1200) if img_class == "photo" else int(max_dim)
    if max(orig_w, orig_h) > cap:
        sc = cap / float(max(orig_w, orig_h))
        work_im = im.resize(
            (max(1, int(round(orig_w * sc))), max(1, int(round(orig_h * sc)))),
            Image.Resampling.LANCZOS,
        )
    else:
        work_im = im

    traced_w, traced_h = work_im.size
    sentinel_rgb: tuple[int, int, int] | None = None

    with tempfile.TemporaryDirectory(prefix="cdrop_vtrace_") as td:
        tmp_png = os.path.join(td, "in.png")
        tmp_svg = os.path.join(td, "raw.svg")

        if work_im.mode == "RGBA":
            arr = np.array(work_im, dtype=np.uint8)
            alpha = arr[:, :, 3]
            if float(np.mean(alpha < 250)) >= 0.02:
                fg_mask = alpha >= 128
                if not np.any(fg_mask):
                    fg_mask = alpha >= 32
                sentinel_rgb = _pick_sentinel_rgb(arr[fg_mask, :3])
                # Hard-cutoff foreground onto sentinel avoids anti-aliased sentinel halo paths
                comp = np.empty((traced_h, traced_w, 3), dtype=np.uint8)
                comp[:, :] = sentinel_rgb
                comp[fg_mask] = arr[fg_mask, :3]
                Image.fromarray(comp, mode="RGB").save(tmp_png, format="PNG")
            else:
                bg = Image.new("RGB", (traced_w, traced_h), (255, 255, 255))
                bg.paste(work_im, mask=work_im.split()[3])
                bg.save(tmp_png, format="PNG")
        else:
            work_im.convert("RGB").save(tmp_png, format="PNG")

        vtracer.convert_image_to_svg_py(tmp_png, tmp_svg, **preset)

        parser = etree.XMLParser(remove_comments=True, huge_tree=True)
        raw_tree = etree.parse(tmp_svg, parser)
        raw_root = raw_tree.getroot()

    svg_root = etree.Element(
        f"{{{_SVG_NS}}}svg",
        nsmap={None: _SVG_NS},
        attrib={
            "version": "1.1",
            "width": str(orig_w),
            "height": str(orig_h),
            "viewBox": f"0 0 {traced_w} {traced_h}",
        },
    )
    artwork_g = etree.SubElement(svg_root, f"{{{_SVG_NS}}}g", attrib={"id": "Artwork"})

    n_paths = 0
    for elem in raw_root.iter():
        if etree.QName(elem).localname != "path":
            continue
        d_val = (elem.get("d") or "").strip()
        if not d_val:
            continue
        fill_val = (elem.get("fill") or "").strip()
        if sentinel_rgb is not None:
            fill_rgb = _parse_hex_or_rgb(fill_val)
            if fill_rgb is not None and _rgb_dist(fill_rgb, sentinel_rgb) <= 18.0:
                continue

        attrib: dict[str, str] = {"d": d_val}
        for k, v in elem.attrib.items():
            if k == "d":
                continue
            if k == "transform" and v.replace(" ", "") == "translate(0,0)":
                continue
            attrib[k] = v
        etree.SubElement(artwork_g, f"{{{_SVG_NS}}}path", attrib=attrib)
        n_paths += 1

    os.makedirs(os.path.dirname(os.path.abspath(out_svg)), exist_ok=True)
    xml_bytes = etree.tostring(svg_root, pretty_print=True, xml_declaration=True, encoding="UTF-8")
    with open(out_svg, "wb") as fh:
        fh.write(xml_bytes)

    return {
        "ok": True,
        "output_path": out_svg,
        "vector_shapes": n_paths,
        "engine": "vtracer_spline_svg",
        "image_class": img_class,
        "width": orig_w,
        "height": orig_h,
    }


# ── High-Fidelity Native Vector SVG -> PDF Renderer ───────────────────────────


def _localname(elem: etree._Element) -> str:
    tag = elem.tag
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _parse_length(val: str | None, ref: float = 100.0, to_pt: bool = False) -> float | None:
    if val is None:
        return None
    s = str(val).strip()
    if not s:
        return None
    m = re.match(r"^([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)\s*([a-zA-Z%]*)$", s)
    if not m:
        return None
    num = float(m.group(1))
    unit = m.group(2).lower()
    if unit == "%":
        return num * 0.01 * ref
    px_scale = 0.75 if to_pt else 1.0
    factors = {
        "": px_scale,
        "px": px_scale,
        "pt": 1.0 if to_pt else (96.0 / 72.0),
        "pc": 12.0 if to_pt else (12.0 * 96.0 / 72.0),
        "in": 72.0 if to_pt else 96.0,
        "cm": (72.0 / 2.54) if to_pt else (96.0 / 2.54),
        "mm": (72.0 / 25.4) if to_pt else (96.0 / 25.4),
        "em": 12.0 * px_scale,
        "rem": 12.0 * px_scale,
    }
    return num * factors.get(unit, px_scale)


def _mat_identity() -> tuple[float, float, float, float, float, float]:
    return (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def _mat_mul(
    m1: tuple[float, float, float, float, float, float],
    m2: tuple[float, float, float, float, float, float],
) -> tuple[float, float, float, float, float, float]:
    a1, b1, c1, d1, e1, f1 = m1
    a2, b2, c2, d2, e2, f2 = m2
    return (
        a1 * a2 + c1 * b2,
        b1 * a2 + d1 * b2,
        a1 * c2 + c1 * d2,
        b1 * c2 + d1 * d2,
        a1 * e2 + c1 * f2 + e1,
        b1 * e2 + d1 * f2 + f1,
    )


def _mat_apply(m: tuple[float, float, float, float, float, float], x: float, y: float) -> tuple[float, float]:
    a, b, c, d, e, f = m
    return (a * x + c * y + e, b * x + d * y + f)


def _mat_scale_factor(m: tuple[float, float, float, float, float, float]) -> float:
    det = abs(m[0] * m[3] - m[1] * m[2])
    return math.sqrt(det) if det > 1e-12 else 1.0


def _parse_transform(tf: str | None) -> tuple[float, float, float, float, float, float]:
    if not tf:
        return _mat_identity()
    cur = _mat_identity()
    for kind, args_str in _TRANSFORM_RE.findall(tf):
        nums = [float(x) for x in _NUM_TOKEN_RE.findall(args_str)]
        k = kind.lower()
        mat = _mat_identity()
        if k == "matrix" and len(nums) >= 6:
            mat = (nums[0], nums[1], nums[2], nums[3], nums[4], nums[5])
        elif k == "translate" and len(nums) >= 1:
            mat = (1.0, 0.0, 0.0, 1.0, nums[0], nums[1] if len(nums) >= 2 else 0.0)
        elif k == "scale" and len(nums) >= 1:
            sx = nums[0]
            sy = nums[1] if len(nums) >= 2 else sx
            mat = (sx, 0.0, 0.0, sy, 0.0, 0.0)
        elif k == "rotate" and len(nums) >= 1:
            ang = math.radians(nums[0])
            ca, sa = math.cos(ang), math.sin(ang)
            rot = (ca, sa, -sa, ca, 0.0, 0.0)
            if len(nums) >= 3:
                cx, cy = nums[1], nums[2]
                mat = _mat_mul(_mat_mul((1.0, 0.0, 0.0, 1.0, cx, cy), rot), (1.0, 0.0, 0.0, 1.0, -cx, -cy))
            else:
                mat = rot
        elif k == "skewx" and len(nums) >= 1:
            mat = (1.0, 0.0, math.tan(math.radians(nums[0])), 1.0, 0.0, 0.0)
        elif k == "skewy" and len(nums) >= 1:
            mat = (1.0, math.tan(math.radians(nums[0])), 0.0, 1.0, 0.0, 0.0)
        cur = _mat_mul(cur, mat)
    return cur


def _parse_color_rgba(val: str | None, current_color: tuple[float, float, float] = (0.0, 0.0, 0.0)) -> tuple[tuple[float, float, float], float] | None:
    if val is None:
        return None
    s = val.strip().lower()
    if not s or s in ("none", "transparent"):
        return None
    if s == "currentcolor":
        return (current_color, 1.0)
    if s.startswith("#"):
        h = s[1:]
        try:
            if len(h) == 3:
                return ((int(h[0] * 2, 16) / 255.0, int(h[1] * 2, 16) / 255.0, int(h[2] * 2, 16) / 255.0), 1.0)
            if len(h) == 4:
                return (
                    (int(h[0] * 2, 16) / 255.0, int(h[1] * 2, 16) / 255.0, int(h[2] * 2, 16) / 255.0),
                    int(h[3] * 2, 16) / 255.0,
                )
            if len(h) == 6:
                return ((int(h[0:2], 16) / 255.0, int(h[2:4], 16) / 255.0, int(h[4:6], 16) / 255.0), 1.0)
            if len(h) == 8:
                return (
                    (int(h[0:2], 16) / 255.0, int(h[2:4], 16) / 255.0, int(h[4:6], 16) / 255.0),
                    int(h[6:8], 16) / 255.0,
                )
        except ValueError:
            return None
    if s.startswith("rgb"):
        parts = re.findall(r"[+-]?(?:\d+\.?\d*|\.\d+)%?", s)
        if len(parts) >= 3:
            rgb: list[float] = []
            for p in parts[:3]:
                if p.endswith("%"):
                    rgb.append(max(0.0, min(1.0, float(p[:-1]) / 100.0)))
                else:
                    rgb.append(max(0.0, min(1.0, float(p) / 255.0)))
            alpha = 1.0
            if len(parts) >= 4:
                p4 = parts[3]
                alpha = float(p4[:-1]) / 100.0 if p4.endswith("%") else float(p4)
                alpha = max(0.0, min(1.0, alpha))
            return ((rgb[0], rgb[1], rgb[2]), alpha)
    named = _CSS_NAMED_COLORS.get(s)
    if named is not None:
        return ((named[0] / 255.0, named[1] / 255.0, named[2] / 255.0), 1.0)
    return None


def _parse_inline_style(style_str: str | None) -> dict[str, str]:
    out: dict[str, str] = {}
    if not style_str:
        return out
    for decl in style_str.split(";"):
        if ":" not in decl:
            continue
        k, v = decl.split(":", 1)
        k = k.strip().lower()
        v = v.strip()
        if k and v:
            out[k] = v
    return out


def _parse_css_stylesheets(root: etree._Element) -> dict[str, dict[str, str]]:
    """Collect simple CSS selectors (tag, .class, #id, tag.class) from all <style> elements."""
    rules: dict[str, dict[str, str]] = {}
    for el in root.iter():
        if _localname(el) != "style":
            continue
        css_txt = re.sub(r"/\*.*?\*/", "", (el.text or ""), flags=re.DOTALL)
        for sel_group, body in _CSS_RULE_RE.findall(css_txt):
            props = _parse_inline_style(body)
            if not props:
                continue
            for sel in sel_group.split(","):
                s = sel.strip()
                if s:
                    rules.setdefault(s, {}).update(props)
    return rules


def _arc_to_cubic_beziers(
    x1: float,
    y1: float,
    rx: float,
    ry: float,
    phi_deg: float,
    large_arc: int,
    sweep: int,
    x2: float,
    y2: float,
) -> list[tuple[tuple[float, float], tuple[float, float], tuple[float, float]]]:
    """Convert an SVG elliptical arc (W3C F.6.5/F.6.6) into exact cubic Bezier segments."""
    if abs(x1 - x2) < 1e-9 and abs(y1 - y2) < 1e-9:
        return []
    rx, ry = abs(rx), abs(ry)
    if rx < 1e-9 or ry < 1e-9:
        return [((x1, y1), (x2, y2), (x2, y2))]

    phi = math.radians(phi_deg % 360.0)
    c_phi, s_phi = math.cos(phi), math.sin(phi)
    dx2 = 0.5 * (x1 - x2)
    dy2 = 0.5 * (y1 - y2)
    x1p = c_phi * dx2 + s_phi * dy2
    y1p = -s_phi * dx2 + c_phi * dy2

    lam = (x1p * x1p) / (rx * rx) + (y1p * y1p) / (ry * ry)
    if lam > 1.0:
        s_lam = math.sqrt(lam)
        rx *= s_lam
        ry *= s_lam

    rx2, ry2 = rx * rx, ry * ry
    x1p2, y1p2 = x1p * x1p, y1p * y1p
    denom = rx2 * y1p2 + ry2 * x1p2
    num = max(0.0, rx2 * ry2 - denom)
    coef = math.sqrt(num / denom) if denom > 1e-12 else 0.0
    if large_arc == sweep:
        coef = -coef
    cxp = coef * (rx * y1p / ry)
    cyp = coef * (-ry * x1p / rx)

    cx = c_phi * cxp - s_phi * cyp + 0.5 * (x1 + x2)
    cy = s_phi * cxp + c_phi * cyp + 0.5 * (y1 + y2)

    def _vec_angle(ux: float, uy: float, vx: float, vy: float) -> float:
        dot = ux * vx + uy * vy
        mag = math.sqrt((ux * ux + uy * uy) * (vx * vx + vy * vy))
        cos_v = max(-1.0, min(1.0, dot / mag)) if mag > 1e-12 else 1.0
        ang = math.acos(cos_v)
        if ux * vy - uy * vx < 0.0:
            ang = -ang
        return ang

    ux, uy = (x1p - cxp) / rx, (y1p - cyp) / ry
    vx, vy = (-x1p - cxp) / rx, (-y1p - cyp) / ry
    theta1 = _vec_angle(1.0, 0.0, ux, uy)
    dtheta = _vec_angle(ux, uy, vx, vy)
    if not sweep and dtheta > 0.0:
        dtheta -= 2.0 * math.pi
    elif sweep and dtheta < 0.0:
        dtheta += 2.0 * math.pi

    n_segs = max(1, int(math.ceil(abs(dtheta) / (math.pi * 0.5))))
    delta = dtheta / n_segs
    alpha = (4.0 / 3.0) * math.tan(delta * 0.25)

    out: list[tuple[tuple[float, float], tuple[float, float], tuple[float, float]]] = []
    for i in range(n_segs):
        t1 = theta1 + i * delta
        t2 = t1 + delta
        ct1, st1 = math.cos(t1), math.sin(t1)
        ct2, st2 = math.cos(t2), math.sin(t2)

        p1x, p1y = ct1 - alpha * st1, st1 + alpha * ct1
        p2x, p2y = ct2 + alpha * st2, st2 - alpha * ct2
        ex, ey = ct2, st2

        def _map(px: float, py: float) -> tuple[float, float]:
            ex_l, ey_l = rx * px, ry * py
            return (c_phi * ex_l - s_phi * ey_l + cx, s_phi * ex_l + c_phi * ey_l + cy)

        out.append((_map(p1x, p1y), _map(p2x, p2y), _map(ex, ey)))
    return out


def _parse_svg_path_d(d: str) -> list[tuple[Any, ...]]:
    """Parse complete SVG path `d` string (including compressed arc flags) into M/L/C/Z commands."""
    cmds: list[tuple[Any, ...]] = []
    n = len(d)
    pos = 0

    def _skip_ws_comma() -> None:
        nonlocal pos
        while pos < n and d[pos] in " \t\r\n,":
            pos += 1

    def _read_num() -> float | None:
        nonlocal pos
        _skip_ws_comma()
        m = _NUM_TOKEN_RE.match(d, pos)
        if not m:
            return None
        pos = m.end()
        return float(m.group(0))

    def _read_flag() -> int | None:
        nonlocal pos
        _skip_ws_comma()
        if pos < n and d[pos] in "01":
            v = int(d[pos])
            pos += 1
            return v
        return None

    cx, cy = 0.0, 0.0
    sx, sy = 0.0, 0.0
    last_ctrl: tuple[float, float] | None = None
    last_cmd = ""
    cur_cmd = ""

    while pos < n:
        _skip_ws_comma()
        if pos >= n:
            break
        ch = d[pos]
        if ch.isalpha():
            cur_cmd = ch
            pos += 1
        elif not cur_cmd:
            break

        if cur_cmd in ("Z", "z"):
            cmds.append(("Z",))
            cx, cy = sx, sy
            last_ctrl = None
            last_cmd = cur_cmd
            cur_cmd = ""
            continue

        rel = cur_cmd.islower()
        uc = cur_cmd.upper()

        if uc == "M":
            x, y = _read_num(), _read_num()
            if x is None or y is None:
                break
            if rel:
                x += cx
                y += cy
            cx, cy = x, y
            sx, sy = x, y
            cmds.append(("M", (cx, cy)))
            last_ctrl = None
            last_cmd = cur_cmd
            cur_cmd = "l" if rel else "L"
        elif uc == "L":
            x, y = _read_num(), _read_num()
            if x is None or y is None:
                break
            if rel:
                x += cx
                y += cy
            cx, cy = x, y
            cmds.append(("L", (cx, cy)))
            last_ctrl = None
            last_cmd = cur_cmd
        elif uc == "H":
            x = _read_num()
            if x is None:
                break
            cx = (cx + x) if rel else x
            cmds.append(("L", (cx, cy)))
            last_ctrl = None
            last_cmd = cur_cmd
        elif uc == "V":
            y = _read_num()
            if y is None:
                break
            cy = (cy + y) if rel else y
            cmds.append(("L", (cx, cy)))
            last_ctrl = None
            last_cmd = cur_cmd
        elif uc == "C":
            vals = [_read_num() for _ in range(6)]
            if any(v is None for v in vals):
                break
            x1, y1, x2, y2, x, y = vals  # type: ignore[misc]
            if rel:
                x1 += cx; y1 += cy; x2 += cx; y2 += cy; x += cx; y += cy
            cmds.append(("C", (x1, y1), (x2, y2), (x, y)))
            last_ctrl = (x2, y2)
            cx, cy = x, y
            last_cmd = cur_cmd
        elif uc == "S":
            vals = [_read_num() for _ in range(4)]
            if any(v is None for v in vals):
                break
            x2, y2, x, y = vals  # type: ignore[misc]
            if rel:
                x2 += cx; y2 += cy; x += cx; y += cy
            if last_cmd.upper() in ("C", "S") and last_ctrl is not None:
                x1, y1 = 2.0 * cx - last_ctrl[0], 2.0 * cy - last_ctrl[1]
            else:
                x1, y1 = cx, cy
            cmds.append(("C", (x1, y1), (x2, y2), (x, y)))
            last_ctrl = (x2, y2)
            cx, cy = x, y
            last_cmd = cur_cmd
        elif uc == "Q":
            vals = [_read_num() for _ in range(4)]
            if any(v is None for v in vals):
                break
            qx, qy, x, y = vals  # type: ignore[misc]
            if rel:
                qx += cx; qy += cy; x += cx; y += cy
            c1 = (cx + (2.0 / 3.0) * (qx - cx), cy + (2.0 / 3.0) * (qy - cy))
            c2 = (x + (2.0 / 3.0) * (qx - x), y + (2.0 / 3.0) * (qy - y))
            cmds.append(("C", c1, c2, (x, y)))
            last_ctrl = (qx, qy)
            cx, cy = x, y
            last_cmd = cur_cmd
        elif uc == "T":
            x, y = _read_num(), _read_num()
            if x is None or y is None:
                break
            if rel:
                x += cx; y += cy
            if last_cmd.upper() in ("Q", "T") and last_ctrl is not None:
                qx, qy = 2.0 * cx - last_ctrl[0], 2.0 * cy - last_ctrl[1]
            else:
                qx, qy = cx, cy
            c1 = (cx + (2.0 / 3.0) * (qx - cx), cy + (2.0 / 3.0) * (qy - cy))
            c2 = (x + (2.0 / 3.0) * (qx - x), y + (2.0 / 3.0) * (qy - y))
            cmds.append(("C", c1, c2, (x, y)))
            last_ctrl = (qx, qy)
            cx, cy = x, y
            last_cmd = cur_cmd
        elif uc == "A":
            rx = _read_num()
            ry = _read_num()
            rot = _read_num()
            la = _read_flag()
            sw = _read_flag()
            x = _read_num()
            y = _read_num()
            if None in (rx, ry, rot, la, sw, x, y):
                break
            if rel:
                x += cx  # type: ignore[operator]
                y += cy  # type: ignore[operator]
            for c1, c2, ep in _arc_to_cubic_beziers(cx, cy, rx, ry, rot, la, sw, x, y):  # type: ignore[arg-type]
                cmds.append(("C", c1, c2, ep))
            cx, cy = x, y  # type: ignore[assignment]
            last_ctrl = None
            last_cmd = cur_cmd
        else:
            break
    return cmds


def _shape_elem_to_cmds(elem: etree._Element, ref_w: float, ref_h: float) -> list[tuple[Any, ...]]:
    tag = _localname(elem)
    if tag == "path":
        d = elem.get("d") or ""
        return _parse_svg_path_d(d) if d.strip() else []
    if tag == "rect":
        x = _parse_length(elem.get("x"), ref_w) or 0.0
        y = _parse_length(elem.get("y"), ref_h) or 0.0
        w = _parse_length(elem.get("width"), ref_w) or 0.0
        h = _parse_length(elem.get("height"), ref_h) or 0.0
        if w <= 0.0 or h <= 0.0:
            return []
        rx = _parse_length(elem.get("rx"), ref_w)
        ry = _parse_length(elem.get("ry"), ref_h)
        if rx is None and ry is None:
            return [("M", (x, y)), ("L", (x + w, y)), ("L", (x + w, y + h)), ("L", (x, y + h)), ("Z",)]
        if rx is None:
            rx = ry
        elif ry is None:
            ry = rx
        rx = min(max(0.0, rx or 0.0), w * 0.5)
        ry = min(max(0.0, ry or 0.0), h * 0.5)
        kx, ky = rx * _KAPPA, ry * _KAPPA
        return [
            ("M", (x + rx, y)),
            ("L", (x + w - rx, y)),
            ("C", (x + w - rx + kx, y), (x + w, y + ry - ky), (x + w, y + ry)),
            ("L", (x + w, y + h - ry)),
            ("C", (x + w, y + h - ry + ky), (x + w - rx + kx, y + h), (x + w - rx, y + h)),
            ("L", (x + rx, y + h)),
            ("C", (x + rx - kx, y + h), (x, y + h - ry + ky), (x, y + h - ry)),
            ("L", (x, y + ry)),
            ("C", (x, y + ry - ky), (x + rx - kx, y), (x + rx, y)),
            ("Z",),
        ]
    if tag == "circle":
        cx = _parse_length(elem.get("cx"), ref_w) or 0.0
        cy = _parse_length(elem.get("cy"), ref_h) or 0.0
        r = _parse_length(elem.get("r"), math.sqrt(0.5 * (ref_w * ref_w + ref_h * ref_h))) or 0.0
        if r <= 0.0:
            return []
        k = r * _KAPPA
        return [
            ("M", (cx + r, cy)),
            ("C", (cx + r, cy + k), (cx + k, cy + r), (cx, cy + r)),
            ("C", (cx - k, cy + r), (cx - r, cy + k), (cx - r, cy)),
            ("C", (cx - r, cy - k), (cx - k, cy - r), (cx, cy - r)),
            ("C", (cx + k, cy - r), (cx + r, cy - k), (cx + r, cy)),
            ("Z",),
        ]
    if tag == "ellipse":
        cx = _parse_length(elem.get("cx"), ref_w) or 0.0
        cy = _parse_length(elem.get("cy"), ref_h) or 0.0
        rx = _parse_length(elem.get("rx"), ref_w) or 0.0
        ry = _parse_length(elem.get("ry"), ref_h) or 0.0
        if rx <= 0.0 or ry <= 0.0:
            return []
        kx, ky = rx * _KAPPA, ry * _KAPPA
        return [
            ("M", (cx + rx, cy)),
            ("C", (cx + rx, cy + ky), (cx + kx, cy + ry), (cx, cy + ry)),
            ("C", (cx - kx, cy + ry), (cx - rx, cy + ky), (cx - rx, cy)),
            ("C", (cx - rx, cy - ky), (cx - kx, cy - ry), (cx, cy - ry)),
            ("C", (cx + kx, cy - ry), (cx + rx, cy - ky), (cx + rx, cy)),
            ("Z",),
        ]
    if tag in ("polygon", "polyline"):
        pts = [float(v) for v in _NUM_TOKEN_RE.findall(elem.get("points") or "")]
        if len(pts) < 4:
            return []
        cmds: list[tuple[Any, ...]] = [("M", (pts[0], pts[1]))]
        for i in range(2, len(pts) - 1, 2):
            cmds.append(("L", (pts[i], pts[i + 1])))
        if tag == "polygon":
            cmds.append(("Z",))
        return cmds
    if tag == "line":
        x1 = _parse_length(elem.get("x1"), ref_w) or 0.0
        y1 = _parse_length(elem.get("y1"), ref_h) or 0.0
        x2 = _parse_length(elem.get("x2"), ref_w) or 0.0
        y2 = _parse_length(elem.get("y2"), ref_h) or 0.0
        return [("M", (x1, y1)), ("L", (x2, y2))]
    return []


def _cmds_bbox(cmds: list[tuple[Any, ...]]) -> tuple[float, float, float, float] | None:
    xs: list[float] = []
    ys: list[float] = []
    for c in cmds:
        op = c[0]
        if op in ("M", "L"):
            xs.append(c[1][0]); ys.append(c[1][1])
        elif op == "C":
            for pt in c[1:4]:
                xs.append(pt[0]); ys.append(pt[1])
    if not xs:
        return None
    return (min(xs), min(ys), max(xs), max(ys))


def _cmds_to_pdf_path(
    cmds: list[tuple[Any, ...]],
    ctm: tuple[float, float, float, float, float, float],
    page_h: float,
) -> str:
    parts: list[str] = []
    for c in cmds:
        op = c[0]
        if op == "M":
            x, y = _mat_apply(ctm, c[1][0], c[1][1])
            parts.append(f"{x:.4f} {page_h - y:.4f} m")
        elif op == "L":
            x, y = _mat_apply(ctm, c[1][0], c[1][1])
            parts.append(f"{x:.4f} {page_h - y:.4f} l")
        elif op == "C":
            x1, y1 = _mat_apply(ctm, c[1][0], c[1][1])
            x2, y2 = _mat_apply(ctm, c[2][0], c[2][1])
            x3, y3 = _mat_apply(ctm, c[3][0], c[3][1])
            parts.append(
                f"{x1:.4f} {page_h - y1:.4f} {x2:.4f} {page_h - y2:.4f} {x3:.4f} {page_h - y3:.4f} c"
            )
        elif op == "Z":
            parts.append("h")
    return " ".join(parts)


class _SvgToPdfBuilder:
    """Walks an lxml SVG tree in painter's Z-order and emits native PDF vector paths, shadings, clips, text, and images."""

    _INHERITABLE = (
        "fill", "stroke", "stroke-width", "fill-opacity", "stroke-opacity",
        "fill-rule", "clip-rule", "stroke-linecap", "stroke-linejoin",
        "stroke-dasharray", "stroke-miterlimit", "color", "font-family",
        "font-size", "font-weight", "font-style", "text-anchor", "visibility",
    )

    def __init__(self, root: etree._Element, svg_dir: str) -> None:
        self.root = root
        self.svg_dir = svg_dir
        self.css_rules = _parse_css_stylesheets(root)
        self.by_id: dict[str, etree._Element] = {}
        self.gradients: dict[str, etree._Element] = {}
        self.clip_paths: dict[str, etree._Element] = {}
        self._index_defs(root)

        self.doc = pymupdf.open()
        self.page_w, self.page_h, self.root_ctm, self.vb_w, self.vb_h = self._setup_canvas()
        self.page = self.doc.new_page(width=self.page_w, height=self.page_h)

        self._stream_chunks: list[str] = []
        self._shading_count = 0
        self._gs_cache: dict[tuple[float, float], str] = {}
        self._font_cache: dict[str, str] = {}
        self.vector_shapes = 0

    def _index_defs(self, root: etree._Element) -> None:
        for el in root.iter():
            eid = el.get("id")
            if not eid:
                continue
            self.by_id[eid] = el
            tag = _localname(el)
            if tag in ("linearGradient", "radialGradient"):
                self.gradients[eid] = el
            elif tag == "clipPath":
                self.clip_paths[eid] = el

    def _setup_canvas(self) -> tuple[float, float, tuple[float, float, float, float, float, float], float, float]:
        vb_raw = self.root.get("viewBox")
        vb: tuple[float, float, float, float] | None = None
        if vb_raw:
            nums = [float(x) for x in _NUM_TOKEN_RE.findall(vb_raw)]
            if len(nums) >= 4 and nums[2] > 0.0 and nums[3] > 0.0:
                vb = (nums[0], nums[1], nums[2], nums[3])

        w_attr = self.root.get("width")
        h_attr = self.root.get("height")
        w_pt = _parse_length(w_attr, to_pt=True) if (w_attr and "%" not in w_attr) else None
        h_pt = _parse_length(h_attr, to_pt=True) if (h_attr and "%" not in h_attr) else None

        if w_pt and h_pt:
            page_w, page_h = w_pt, h_pt
        elif vb:
            if w_pt:
                page_w = w_pt
                page_h = w_pt * (vb[3] / vb[2])
            elif h_pt:
                page_h = h_pt
                page_w = h_pt * (vb[2] / vb[3])
            else:
                page_w = vb[2] * 0.75
                page_h = vb[3] * 0.75
        else:
            page_w = w_pt or 612.0
            page_h = h_pt or 792.0

        page_w = max(8.0, min(14400.0, page_w))
        page_h = max(8.0, min(14400.0, page_h))

        if vb:
            vx, vy, vw, vh = vb
            par = (self.root.get("preserveAspectRatio") or "xMidYMid meet").strip()
            if par.startswith("none"):
                sx, sy = page_w / vw, page_h / vh
                tx, ty = -vx * sx, -vy * sy
            else:
                sx = sy = min(page_w / vw, page_h / vh)
                tx = (page_w - vw * sx) * 0.5 - vx * sx
                ty = (page_h - vh * sy) * 0.5 - vy * sy
            ctm = (sx, 0.0, 0.0, sy, tx, ty)
            return page_w, page_h, ctm, vw, vh

        # No viewBox: user units are px -> 0.75 pt
        return page_w, page_h, (0.75, 0.0, 0.0, 0.75, 0.0, 0.0), page_w / 0.75, page_h / 0.75

    def _register_resource(self, kind: str, name: str, ref: str) -> None:
        rk = self.doc.xref_get_key(self.page.xref, "Resources")
        if rk[0] == "xref":
            res_xr = int(rk[1].split()[0])
            sub = self.doc.xref_get_key(res_xr, kind)
            if sub[0] == "xref":
                self.doc.xref_set_key(int(sub[1].split()[0]), name, ref)
            else:
                self.doc.xref_set_key(res_xr, f"{kind}/{name}", ref)
        else:
            self.doc.xref_set_key(self.page.xref, f"Resources/{kind}/{name}", ref)

    def _append_pdf_stream(self, data: bytes) -> None:
        if not data:
            return
        xr = self.doc.get_new_xref()
        self.doc.update_object(xr, "<<>>")
        self.doc.update_stream(xr, data)
        cur = self.doc.xref_get_key(self.page.xref, "Contents")
        if cur[0] == "null":
            self.doc.xref_set_key(self.page.xref, "Contents", f"[{xr} 0 R]")
        elif cur[0] == "xref":
            self.doc.xref_set_key(self.page.xref, "Contents", f"[{cur[1]} {xr} 0 R]")
        elif cur[0] == "array":
            inner = cur[1].strip()[1:-1].strip()
            self.doc.xref_set_key(self.page.xref, "Contents", f"[{inner} {xr} 0 R]")

    def _flush_vector_stream(self) -> None:
        if self._stream_chunks:
            payload = ("\n".join(self._stream_chunks) + "\n").encode("ascii", errors="ignore")
            self._append_pdf_stream(payload)
            self._stream_chunks.clear()

    def _get_ext_gstate(self, fill_alpha: float, stroke_alpha: float) -> str | None:
        fa = round(max(0.0, min(1.0, fill_alpha)), 3)
        sa = round(max(0.0, min(1.0, stroke_alpha)), 3)
        if fa >= 0.999 and sa >= 0.999:
            return None
        key = (fa, sa)
        if key not in self._gs_cache:
            name = f"GS{len(self._gs_cache) + 1}"
            xr = self.doc.get_new_xref()
            self.doc.update_object(xr, f"<</Type /ExtGState /ca {fa:.3f} /CA {sa:.3f}>>")
            self._register_resource("ExtGState", name, f"{xr} 0 R")
            self._gs_cache[key] = name
        return self._gs_cache[key]

    def _resolve_style(self, elem: etree._Element, parent_style: dict[str, str]) -> dict[str, str]:
        st = {k: parent_style[k] for k in self._INHERITABLE if k in parent_style}
        tag = _localname(elem)
        if tag in self.css_rules:
            st.update(self.css_rules[tag])
        for cls in (elem.get("class") or "").split():
            if f".{cls}" in self.css_rules:
                st.update(self.css_rules[f".{cls}"])
            if f"{tag}.{cls}" in self.css_rules:
                st.update(self.css_rules[f"{tag}.{cls}"])
        eid = elem.get("id")
        if eid and f"#{eid}" in self.css_rules:
            st.update(self.css_rules[f"#{eid}"])

        for attr in (
            "fill", "stroke", "stroke-width", "fill-opacity", "stroke-opacity", "opacity",
            "fill-rule", "clip-rule", "stroke-linecap", "stroke-linejoin", "stroke-dasharray",
            "stroke-miterlimit", "color", "font-family", "font-size", "font-weight",
            "font-style", "text-anchor", "clip-path", "display", "visibility",
        ):
            v = elem.get(attr)
            if v is not None:
                st[attr] = v.strip()

        inline = _parse_inline_style(elem.get("style"))
        if inline:
            st.update(inline)

        # Opacity multiplies down the hierarchy
        parent_op = float(parent_style.get("_acc_opacity", "1.0"))
        try:
            el_op = max(0.0, min(1.0, float(st.get("opacity", "1.0"))))
        except ValueError:
            el_op = 1.0
        st["_acc_opacity"] = str(parent_op * el_op)
        return st

    def _collect_gradient_def(self, grad_id: str) -> dict[str, Any] | None:
        visited: set[str] = set()
        chain: list[etree._Element] = []
        cur_id: str | None = grad_id
        while cur_id and cur_id not in visited and cur_id in self.gradients:
            visited.add(cur_id)
            el = self.gradients[cur_id]
            chain.append(el)
            href = el.get("href") or el.get(_XLINK_HREF) or ""
            cur_id = href[1:] if href.startswith("#") else None
        if not chain:
            return None

        merged_attr: dict[str, str] = {}
        stops: list[tuple[float, tuple[float, float, float], float]] = []
        for el in reversed(chain):
            for k, v in el.attrib.items():
                if k not in ("id", "href", _XLINK_HREF):
                    merged_attr[k] = v
            el_stops = [ch for ch in el if _localname(ch) == "stop"]
            if el_stops:
                stops = []
                for s_el in el_stops:
                    off_s = (s_el.get("offset") or "0").strip()
                    try:
                        off = float(off_s[:-1]) * 0.01 if off_s.endswith("%") else float(off_s)
                    except ValueError:
                        off = 0.0
                    off = max(0.0, min(1.0, off))
                    s_style = _parse_inline_style(s_el.get("style"))
                    sc_str = s_style.get("stop-color") or s_el.get("stop-color") or "#000000"
                    so_str = s_style.get("stop-opacity") or s_el.get("stop-opacity") or "1"
                    parsed = _parse_color_rgba(sc_str)
                    rgb = parsed[0] if parsed else (0.0, 0.0, 0.0)
                    ca = parsed[1] if parsed else 1.0
                    try:
                        so = max(0.0, min(1.0, float(so_str))) * ca
                    except ValueError:
                        so = ca
                    stops.append((off, rgb, so))

        return {
            "kind": _localname(chain[0]),
            "attrs": merged_attr,
            "stops": sorted(stops, key=lambda t: t[0]),
        }

    def _build_pdf_gradient_shading(
        self,
        grad_id: str,
        local_bbox: tuple[float, float, float, float],
        ctm: tuple[float, float, float, float, float, float],
    ) -> tuple[str, tuple[float, float, float, float, float, float], float] | None:
        gdef = self._collect_gradient_def(grad_id)
        if not gdef or not gdef["stops"]:
            return None

        raw_stops = gdef["stops"]
        stops: list[tuple[float, tuple[float, float, float], float]] = []
        for off, rgb, op in raw_stops:
            if stops and abs(off - stops[-1][0]) < 1e-4:
                stops[-1] = (off, rgb, op)
            else:
                stops.append((off, rgb, op))
        if stops[0][0] > 1e-4:
            stops.insert(0, (0.0, stops[0][1], stops[0][2]))
        if stops[-1][0] < 1.0 - 1e-4:
            stops.append((1.0, stops[-1][1], stops[-1][2]))

        avg_stop_op = sum(s[2] for s in stops) / max(1, len(stops))

        # Build Type 2 (2 stops) or Type 3 Stitching Function (N > 2 stops)
        if len(stops) == 1:
            c0 = stops[0][1]
            fn_xr = self.doc.get_new_xref()
            self.doc.update_object(
                fn_xr,
                f"<</FunctionType 2 /Domain [0 1] /C0 [{c0[0]:.4f} {c0[1]:.4f} {c0[2]:.4f}] "
                f"/C1 [{c0[0]:.4f} {c0[1]:.4f} {c0[2]:.4f}] /N 1>>",
            )
        elif len(stops) == 2:
            c0, c1 = stops[0][1], stops[1][1]
            fn_xr = self.doc.get_new_xref()
            self.doc.update_object(
                fn_xr,
                f"<</FunctionType 2 /Domain [0 1] /C0 [{c0[0]:.4f} {c0[1]:.4f} {c0[2]:.4f}] "
                f"/C1 [{c1[0]:.4f} {c1[1]:.4f} {c1[2]:.4f}] /N 1>>",
            )
        else:
            sub_fns: list[str] = []
            bounds: list[str] = []
            encodes: list[str] = []
            for i in range(len(stops) - 1):
                c0, c1 = stops[i][1], stops[i + 1][1]
                sf_xr = self.doc.get_new_xref()
                self.doc.update_object(
                    sf_xr,
                    f"<</FunctionType 2 /Domain [0 1] /C0 [{c0[0]:.4f} {c0[1]:.4f} {c0[2]:.4f}] "
                    f"/C1 [{c1[0]:.4f} {c1[1]:.4f} {c1[2]:.4f}] /N 1>>",
                )
                sub_fns.append(f"{sf_xr} 0 R")
                encodes.append("0 1")
                if i > 0:
                    bounds.append(f"{stops[i][0]:.5f}")
            fn_xr = self.doc.get_new_xref()
            self.doc.update_object(
                fn_xr,
                f"<</FunctionType 3 /Domain [0 1] /Functions [{' '.join(sub_fns)}] "
                f"/Bounds [{' '.join(bounds)}] /Encode [{' '.join(encodes)}]>>",
            )

        attrs = gdef["attrs"]
        units = (attrs.get("gradientUnits") or "objectBoundingBox").strip()
        gtf = _parse_transform(attrs.get("gradientTransform"))
        bx0, by0, bx1, by1 = local_bbox
        bw, bh = bx1 - bx0, by1 - by0

        if units == "objectBoundingBox":
            if bw < 1e-6 or bh < 1e-6:
                return None
            m_obb = (bw, 0.0, 0.0, bh, bx0, by0)
            m_grad = _mat_mul(_mat_mul(ctm, m_obb), gtf)
            ref_x, ref_y = 1.0, 1.0
        else:
            m_grad = _mat_mul(ctm, gtf)
            ref_x, ref_y = self.vb_w, self.vb_h

        # Flip Y into PDF bottom-up coordinates
        t_flip = (1.0, 0.0, 0.0, -1.0, 0.0, self.page_h)
        m_pdf = _mat_mul(t_flip, m_grad)
        if abs(m_pdf[0] * m_pdf[3] - m_pdf[1] * m_pdf[2]) < 1e-10:
            return None

        sh_xr = self.doc.get_new_xref()
        if gdef["kind"] == "linearGradient":
            x1 = _parse_length(attrs.get("x1"), ref_x)
            y1 = _parse_length(attrs.get("y1"), ref_y)
            x2 = _parse_length(attrs.get("x2"), ref_x)
            y2 = _parse_length(attrs.get("y2"), ref_y)
            x1 = 0.0 if x1 is None else x1
            y1 = 0.0 if y1 is None else y1
            x2 = ref_x if x2 is None else x2
            y2 = 0.0 if y2 is None else y2
            self.doc.update_object(
                sh_xr,
                f"<</ShadingType 2 /ColorSpace /DeviceRGB "
                f"/Coords [{x1:.5f} {y1:.5f} {x2:.5f} {y2:.5f}] "
                f"/Function {fn_xr} 0 R /Extend [true true]>>",
            )
        else:
            cx = _parse_length(attrs.get("cx"), ref_x)
            cy = _parse_length(attrs.get("cy"), ref_y)
            r = _parse_length(attrs.get("r"), ref_x)
            cx = (0.5 * ref_x) if cx is None else cx
            cy = (0.5 * ref_y) if cy is None else cy
            r = (0.5 * ref_x) if r is None else max(1e-5, r)
            fx = _parse_length(attrs.get("fx"), ref_x)
            fy = _parse_length(attrs.get("fy"), ref_y)
            fx = cx if fx is None else fx
            fy = cy if fy is None else fy
            # Clamp focal point strictly inside radius per SVG/PDF spec
            df = math.hypot(fx - cx, fy - cy)
            if df >= r * 0.99:
                sc = (r * 0.985) / df
                fx = cx + (fx - cx) * sc
                fy = cy + (fy - cy) * sc
            self.doc.update_object(
                sh_xr,
                f"<</ShadingType 3 /ColorSpace /DeviceRGB "
                f"/Coords [{fx:.5f} {fy:.5f} 0 {cx:.5f} {cy:.5f} {r:.5f}] "
                f"/Function {fn_xr} 0 R /Extend [true true]>>",
            )

        self._shading_count += 1
        sh_name = f"Sh{self._shading_count}"
        self._register_resource("Shading", sh_name, f"{sh_xr} 0 R")
        return (sh_name, m_pdf, avg_stop_op)

    def _build_clip_pdf_ops(
        self,
        clip_ref: str,
        elem_ctm: tuple[float, float, float, float, float, float],
        local_bbox: tuple[float, float, float, float] | None,
    ) -> str:
        m = _URL_REF_RE.search(clip_ref or "")
        if not m:
            return ""
        clip_el = self.clip_paths.get(m.group(1))
        if clip_el is None:
            return ""

        units = (clip_el.get("clipPathUnits") or "userSpaceOnUse").strip()
        base_ctm = elem_ctm
        if units == "objectBoundingBox" and local_bbox is not None:
            bx0, by0, bx1, by1 = local_bbox
            if (bx1 - bx0) > 1e-6 and (by1 - by0) > 1e-6:
                base_ctm = _mat_mul(elem_ctm, (bx1 - bx0, 0.0, 0.0, by1 - by0, bx0, by0))
        base_ctm = _mat_mul(base_ctm, _parse_transform(clip_el.get("transform")))

        path_parts: list[str] = []
        even_odd = False
        for child in clip_el:
            ctag = _localname(child)
            c_ctm = _mat_mul(base_ctm, _parse_transform(child.get("transform")))
            if ctag == "use":
                href = child.get("href") or child.get(_XLINK_HREF) or ""
                target = self.by_id.get(href[1:]) if href.startswith("#") else None
                if target is not None:
                    ux = _parse_length(child.get("x"), self.vb_w) or 0.0
                    uy = _parse_length(child.get("y"), self.vb_h) or 0.0
                    if ux or uy:
                        c_ctm = _mat_mul(c_ctm, (1.0, 0.0, 0.0, 1.0, ux, uy))
                    cmds = _shape_elem_to_cmds(target, self.vb_w, self.vb_h)
                    if cmds:
                        path_parts.append(_cmds_to_pdf_path(cmds, c_ctm, self.page_h))
            else:
                cmds = _shape_elem_to_cmds(child, self.vb_w, self.vb_h)
                if cmds:
                    path_parts.append(_cmds_to_pdf_path(cmds, c_ctm, self.page_h))
                if (child.get("clip-rule") or "").strip().lower() == "evenodd":
                    even_odd = True

        if not path_parts:
            return ""
        clip_op = "W* n" if even_odd else "W n"
        return " ".join(path_parts) + " " + clip_op

    def _emit_shape(
        self,
        cmds: list[tuple[Any, ...]],
        ctm: tuple[float, float, float, float, float, float],
        style: dict[str, str],
        clip_stack: list[str],
    ) -> None:
        if not cmds:
            return
        path_str = _cmds_to_pdf_path(cmds, ctm, self.page_h)
        if not path_str:
            return

        acc_op = float(style.get("_acc_opacity", "1.0"))
        cur_col_p = _parse_color_rgba(style.get("color"))
        cur_rgb = cur_col_p[0] if cur_col_p else (0.0, 0.0, 0.0)

        fill_raw = style.get("fill", "#000000").strip()
        stroke_raw = style.get("stroke", "none").strip()
        try:
            fill_op = max(0.0, min(1.0, float(style.get("fill-opacity", "1.0")))) * acc_op
        except ValueError:
            fill_op = acc_op
        try:
            stroke_op = max(0.0, min(1.0, float(style.get("stroke-opacity", "1.0")))) * acc_op
        except ValueError:
            stroke_op = acc_op

        even_odd = style.get("fill-rule", "nonzero").strip().lower() == "evenodd"

        grad_match = _URL_REF_RE.search(fill_raw)
        grad_id = grad_match.group(1) if grad_match else None
        fill_parsed = None if grad_id else _parse_color_rgba(fill_raw, cur_rgb)
        stroke_parsed = _parse_color_rgba(stroke_raw, cur_rgb)

        has_fill = bool(grad_id or fill_parsed) and fill_op > 1e-4
        has_stroke = bool(stroke_parsed) and stroke_op > 1e-4

        sw = _parse_length(style.get("stroke-width"), self.vb_w)
        sw = (1.0 if sw is None else sw) * _mat_scale_factor(ctm)
        if sw <= 1e-4:
            has_stroke = False

        if not has_fill and not has_stroke:
            return

        stroke_ops: list[str] = []
        if has_stroke and stroke_parsed:
            sr, sg, sb = stroke_parsed[0]
            stroke_op *= stroke_parsed[1]
            stroke_ops.append(f"{sr:.4f} {sg:.4f} {sb:.4f} RG")
            stroke_ops.append(f"{sw:.4f} w")
            cap_map = {"butt": 0, "round": 1, "square": 2}
            join_map = {"miter": 0, "round": 1, "bevel": 2}
            lc = cap_map.get(style.get("stroke-linecap", "").lower())
            if lc is not None:
                stroke_ops.append(f"{lc} J")
            lj = join_map.get(style.get("stroke-linejoin", "").lower())
            if lj is not None:
                stroke_ops.append(f"{lj} j")
            dash_raw = style.get("stroke-dasharray", "").strip()
            if dash_raw and dash_raw.lower() != "none":
                d_nums = [max(0.0, float(v) * _mat_scale_factor(ctm)) for v in _NUM_TOKEN_RE.findall(dash_raw)]
                if d_nums:
                    stroke_ops.append(f"[{' '.join(f'{v:.3f}' for v in d_nums)}] 0 d")

        clip_prefix = " ".join(c for c in clip_stack if c)

        # Case 1: Gradient fill (native PDF Shading XObject clipped strictly to vector path!)
        if grad_id and has_fill:
            lbox = _cmds_bbox(cmds)
            sh_res = self._build_pdf_gradient_shading(grad_id, lbox, ctm) if lbox else None
            if sh_res is not None:
                sh_name, m_pdf, stop_op = sh_res
                eff_fill_op = fill_op * stop_op
                gs_name = self._get_ext_gstate(eff_fill_op, stroke_op if has_stroke else 1.0)
                a, b, c, d, e, f = m_pdf
                clip_w = "W* n" if even_odd else "W n"
                chunk = ["q"]
                if clip_prefix:
                    chunk.append(clip_prefix)
                if gs_name:
                    chunk.append(f"/{gs_name} gs")
                chunk.append(f"{path_str} {clip_w}")
                chunk.append(f"{a:.5f} {b:.5f} {c:.5f} {d:.5f} {e:.4f} {f:.4f} cm /{sh_name} sh")
                chunk.append("Q")
                self._stream_chunks.append(" ".join(chunk))
                self.vector_shapes += 1
            else:
                # Fallback to first gradient stop color if degenerate zero-area bbox
                gdef = self._collect_gradient_def(grad_id)
                if gdef and gdef["stops"]:
                    fill_parsed = (gdef["stops"][0][1], gdef["stops"][0][2])
                    grad_id = None

            if has_stroke:
                gs_s = self._get_ext_gstate(1.0, stroke_op)
                chunk = ["q"]
                if clip_prefix:
                    chunk.append(clip_prefix)
                if gs_s:
                    chunk.append(f"/{gs_s} gs")
                chunk.extend(stroke_ops)
                chunk.append(f"{path_str} S Q")
                self._stream_chunks.append(" ".join(chunk))
                if not grad_id:
                    self.vector_shapes += 1
            if grad_id:
                return

        # Case 2: Solid fill and/or stroke
        eff_fill_op = fill_op * (fill_parsed[1] if fill_parsed else 1.0)
        gs_name = self._get_ext_gstate(eff_fill_op if has_fill else 1.0, stroke_op if has_stroke else 1.0)
        chunk = ["q"]
        if clip_prefix:
            chunk.append(clip_prefix)
        if gs_name:
            chunk.append(f"/{gs_name} gs")
        if has_fill and fill_parsed:
            fr, fg, fb = fill_parsed[0]
            chunk.append(f"{fr:.4f} {fg:.4f} {fb:.4f} rg")
        if has_stroke:
            chunk.extend(stroke_ops)

        if has_fill and has_stroke:
            paint_op = "B*" if even_odd else "B"
        elif has_fill:
            paint_op = "f*" if even_odd else "f"
        else:
            paint_op = "S"

        chunk.append(f"{path_str} {paint_op} Q")
        self._stream_chunks.append(" ".join(chunk))
        self.vector_shapes += 1

    def _pick_pdf_font(self, font_family: str, is_bold: bool, is_italic: bool, is_arabic: bool) -> tuple[str, pymupdf.Font | None]:
        primary = (font_family or "").split(",")[0].strip().strip("'\"")
        spec = resolve_font_spec(primary, is_arabic=is_arabic, is_bold=is_bold, is_italic=is_italic)
        fpath = spec.get("file_path") or ""
        if fpath and os.path.isfile(fpath) and fpath.lower().endswith((".ttf", ".otf")):
            key = fpath.lower()
            if key not in self._font_cache:
                fname = f"F{len(self._font_cache) + 1}"
                try:
                    self.page.insert_font(fontname=fname, fontfile=fpath)
                    self._font_cache[key] = fname
                except Exception:
                    self._font_cache[key] = ""
            if self._font_cache[key]:
                try:
                    return self._font_cache[key], pymupdf.Font(fontfile=fpath)
                except Exception:
                    return self._font_cache[key], None
        base = "hebo" if (is_bold and not is_italic) else ("hebi" if (is_bold and is_italic) else ("heit" if is_italic else "helv"))
        return base, None

    def _emit_text(
        self,
        elem: etree._Element,
        ctm: tuple[float, float, float, float, float, float],
        style: dict[str, str],
        clip_stack: list[str],
    ) -> None:
        base_x = _parse_length(elem.get("x"), self.vb_w) or 0.0
        base_y = _parse_length(elem.get("y"), self.vb_h) or 0.0
        base_dx = _parse_length(elem.get("dx"), self.vb_w) or 0.0
        base_dy = _parse_length(elem.get("dy"), self.vb_h) or 0.0
        cur_x, cur_y = base_x + base_dx, base_y + base_dy

        runs: list[tuple[str, float, float, dict[str, str]]] = []
        if elem.text and elem.text.strip():
            runs.append((elem.text.strip(), cur_x, cur_y, style))
        for child in elem:
            if _localname(child) == "tspan":
                c_style = self._resolve_style(child, style)
                tx = _parse_length(child.get("x"), self.vb_w)
                ty = _parse_length(child.get("y"), self.vb_h)
                tdx = _parse_length(child.get("dx"), self.vb_w) or 0.0
                tdy = _parse_length(child.get("dy"), self.vb_h) or 0.0
                if tx is not None:
                    cur_x = tx
                if ty is not None:
                    cur_y = ty
                cur_x += tdx
                cur_y += tdy
                txt = (child.text or "").strip()
                if txt:
                    runs.append((txt, cur_x, cur_y, c_style))
                if child.tail and child.tail.strip():
                    runs.append((child.tail.strip(), cur_x, cur_y, style))

        if not runs:
            return

        self._flush_vector_stream()
        clip_prefix = " ".join(c for c in clip_stack if c)
        if clip_prefix:
            self._append_pdf_stream(f"q {clip_prefix}\n".encode("ascii"))

        scale = _mat_scale_factor(ctm)
        for txt, rx, ry, rstyle in runs:
            fill_parsed = _parse_color_rgba(rstyle.get("fill", "#000000"))
            if fill_parsed is None:
                continue
            color = fill_parsed[0]
            fs_raw = _parse_length(rstyle.get("font-size"), self.vb_h) or 16.0
            fontsize = max(3.0, min(500.0, fs_raw * scale))
            fw = (rstyle.get("font-weight") or "").lower()
            is_bold = fw in ("bold", "bolder", "600", "700", "800", "900")
            is_italic = (rstyle.get("font-style") or "").lower() in ("italic", "oblique")
            is_ar = has_arabic(txt)
            fname, font_obj = self._pick_pdf_font(rstyle.get("font-family", ""), is_bold, is_italic, is_ar)

            px, py = _mat_apply(ctm, rx, ry)
            anchor = (rstyle.get("text-anchor") or "start").lower()
            if anchor in ("middle", "end"):
                try:
                    tw = font_obj.text_length(txt, fontsize=fontsize) if font_obj else pymupdf.get_text_length(txt, fontname=fname, fontsize=fontsize)
                except Exception:
                    tw = len(txt) * fontsize * 0.55
                if anchor == "middle":
                    px -= tw * 0.5
                elif anchor == "end":
                    px -= tw

            try:
                self.page.insert_text(
                    (px, py),
                    txt,
                    fontsize=fontsize,
                    fontname=fname,
                    color=color,
                    overlay=True,
                )
            except Exception:
                self.page.insert_text((px, py), txt, fontsize=fontsize, color=color, overlay=True)

        if clip_prefix:
            self._append_pdf_stream(b"Q\n")

    def _emit_image(
        self,
        elem: etree._Element,
        ctm: tuple[float, float, float, float, float, float],
        clip_stack: list[str],
    ) -> None:
        href = (elem.get("href") or elem.get(_XLINK_HREF) or "").strip()
        if not href:
            return
        raw_bytes: bytes | None = None
        if href.startswith("data:"):
            if "," in href:
                header, payload = href.split(",", 1)
                try:
                    raw_bytes = base64.b64decode(payload) if ";base64" in header.lower() else payload.encode("utf-8")
                except Exception:
                    return
        else:
            cand = href if os.path.isabs(href) else os.path.join(self.svg_dir, href)
            if os.path.isfile(cand):
                with open(cand, "rb") as fh:
                    raw_bytes = fh.read()
        if not raw_bytes:
            return

        try:
            with Image.open(io.BytesIO(raw_bytes)) as im:
                im = ImageOps.exif_transpose(im)
                out_im = im.convert("RGBA") if ("A" in im.getbands() or "transparency" in im.info) else im.convert("RGB")
                bio = io.BytesIO()
                out_im.save(bio, format="PNG")
                png_bytes = bio.getvalue()
        except Exception:
            return

        x = _parse_length(elem.get("x"), self.vb_w) or 0.0
        y = _parse_length(elem.get("y"), self.vb_h) or 0.0
        w = _parse_length(elem.get("width"), self.vb_w) or 0.0
        h = _parse_length(elem.get("height"), self.vb_h) or 0.0
        if w <= 0.0 or h <= 0.0:
            return

        corners = [_mat_apply(ctm, cx, cy) for cx, cy in ((x, y), (x + w, y), (x + w, y + h), (x, y + h))]
        rect = pymupdf.Rect(
            min(p[0] for p in corners),
            min(p[1] for p in corners),
            max(p[0] for p in corners),
            max(p[1] for p in corners),
        )
        if rect.is_empty:
            return

        self._flush_vector_stream()
        clip_prefix = " ".join(c for c in clip_stack if c)
        if clip_prefix:
            self._append_pdf_stream(f"q {clip_prefix}\n".encode("ascii"))
        self.page.insert_image(rect, stream=png_bytes, keep_proportion=False, overlay=True)
        if clip_prefix:
            self._append_pdf_stream(b"Q\n")

    def _walk(
        self,
        elem: etree._Element,
        parent_ctm: tuple[float, float, float, float, float, float],
        parent_style: dict[str, str],
        clip_stack: list[str],
        depth: int = 0,
    ) -> None:
        if depth > 64:
            return
        tag = _localname(elem)
        if tag in ("defs", "style", "title", "desc", "metadata", "clipPath", "linearGradient", "radialGradient", "mask", "filter", "script"):
            return

        style = self._resolve_style(elem, parent_style)
        if style.get("display", "").lower() == "none" or style.get("visibility", "").lower() == "hidden":
            return

        ctm = _mat_mul(parent_ctm, _parse_transform(elem.get("transform")))
        clip_ref = style.get("clip-path", "")

        if tag in ("path", "rect", "circle", "ellipse", "polygon", "polyline", "line"):
            cmds = _shape_elem_to_cmds(elem, self.vb_w, self.vb_h)
            if not cmds:
                return
            next_clips = clip_stack
            if clip_ref and clip_ref.lower() != "none":
                c_ops = self._build_clip_pdf_ops(clip_ref, ctm, _cmds_bbox(cmds))
                if c_ops:
                    next_clips = clip_stack + [c_ops]
            self._emit_shape(cmds, ctm, style, next_clips)
            return

        next_clips = clip_stack
        if clip_ref and clip_ref.lower() != "none":
            c_ops = self._build_clip_pdf_ops(clip_ref, ctm, None)
            if c_ops:
                next_clips = clip_stack + [c_ops]

        if tag == "text":
            self._emit_text(elem, ctm, style, next_clips)
            return
        if tag == "image":
            self._emit_image(elem, ctm, next_clips)
            return
        if tag == "use":
            href = elem.get("href") or elem.get(_XLINK_HREF) or ""
            target = self.by_id.get(href[1:]) if href.startswith("#") else None
            if target is not None:
                ux = _parse_length(elem.get("x"), self.vb_w) or 0.0
                uy = _parse_length(elem.get("y"), self.vb_h) or 0.0
                u_ctm = _mat_mul(ctm, (1.0, 0.0, 0.0, 1.0, ux, uy)) if (ux or uy) else ctm
                self._walk(target, u_ctm, style, next_clips, depth + 1)
            return

        if tag == "svg" and depth > 0:
            sx_off = _parse_length(elem.get("x"), self.vb_w) or 0.0
            sy_off = _parse_length(elem.get("y"), self.vb_h) or 0.0
            if sx_off or sy_off:
                ctm = _mat_mul(ctm, (1.0, 0.0, 0.0, 1.0, sx_off, sy_off))

        for child in elem:
            self._walk(child, ctm, style, next_clips, depth + 1)

    def build_and_save(self, out_pdf: str) -> dict[str, Any]:
        init_style: dict[str, str] = {"fill": "#000000", "stroke": "none", "_acc_opacity": "1.0"}
        root_style = self._resolve_style(self.root, init_style)
        for child in self.root:
            self._walk(child, self.root_ctm, root_style, [], depth=1)
        self._flush_vector_stream()

        os.makedirs(os.path.dirname(os.path.abspath(out_pdf)), exist_ok=True)
        try:
            self.doc.save(out_pdf, garbage=3, deflate=True)
        finally:
            self.doc.close()

        return {
            "ok": True,
            "output_path": out_pdf,
            "vector_shapes": self.vector_shapes,
            "engine": "lxml_vector_svg_pdf",
            "width_pt": self.page_w,
            "height_pt": self.page_h,
        }


def svg_to_vector_pdf(svg_path: str, out_pdf: str) -> dict[str, Any]:
    """Parse SVG with lxml and emit native PDF vector paths, gradients, clipPaths, text, and images."""
    parser = etree.XMLParser(remove_comments=True, recover=True, huge_tree=True)
    tree = etree.parse(svg_path, parser)
    root = tree.getroot()
    if root is None:
        raise ValueError(f"ملف SVG غير صالح: {svg_path}")
    builder = _SvgToPdfBuilder(root, os.path.dirname(os.path.abspath(svg_path)))
    return builder.build_and_save(out_pdf)
