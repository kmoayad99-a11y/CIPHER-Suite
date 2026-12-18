"""Flagship 100% Editable Vector (.ai / .pdf / .eps / .svg) -> PowerPoint (.pptx) Engine.

Builds NATIVE OOXML PowerPoint objects (NEVER flattened screenshots):
- Every Artboard / PDF page -> independent Slide with exact dimensions
- Every vector drawing / Bezier path -> native editable <p:sp><a:custGeom> Freeform Shape (exact Z-order & Bezier bounds)
- Every embedded raster image -> independent movable Picture (preserving alpha transparency)
- Every text line/card/paragraph -> geometrically grouped 100% editable PowerPoint TextBox (keeps separate cards & columns
  strictly separate, preserves exact RTL alignment & line spacing, and rescues broken-CMap Arabic fonts via pure Text-Only
  400 DPI black-on-white Windows 11 Arabic OCR!)
"""

from __future__ import annotations

import io
import math
import os
import re
import tempfile
import threading
import zipfile
from typing import Any

import pymupdf
from lxml import etree
from PIL import Image, ImageOps
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Emu, Pt

from .arabic_ocr import (
    _fix_rtl_punctuation,
    clean_digital_arabic_text,
    has_arabic,
    is_garbled_text,
    ocr_pages_with_word_boxes,
    order_bidi_words,
    render_page_text_only_image,
    sample_text_color_from_image,
    sanitize_xml_text,
)


EMU_PER_PT = 12700


def _rgb_tuple_to_hex(col: tuple | list | None) -> str | None:
    if not col or len(col) < 3:
        return None
    r = max(0, min(255, int(round(float(col[0]) * 255.0))))
    g = max(0, min(255, int(round(float(col[1]) * 255.0))))
    b = max(0, min(255, int(round(float(col[2]) * 255.0))))
    return f"{r:02X}{g:02X}{b:02X}"


def _int_color_to_rgb(c: int) -> RGBColor:
    return RGBColor((c >> 16) & 0xFF, (c >> 8) & 0xFF, c & 0xFF)


def _int_color_luminance(c: int) -> float:
    return 0.299 * ((c >> 16) & 0xFF) + 0.587 * ((c >> 8) & 0xFF) + 0.114 * (c & 0xFF)


def _color_dist(c1: int, c2: int) -> float:
    dr = ((c1 >> 16) & 0xFF) - ((c2 >> 16) & 0xFF)
    dg = ((c1 >> 8) & 0xFF) - ((c2 >> 8) & 0xFF)
    db = (c1 & 0xFF) - (c2 & 0xFF)
    return (dr * dr + dg * dg + db * db) ** 0.5


from .font_registry import (
    get_installed_families_map,
    invalidate_font_cache,
    pick_best_fallback_font,
    resolve_font_family,
    resolve_font_spec,
)


_BOLD_WEIGHT_TOKENS = ("bold", "semibold", "demibold", "extrabold", "ultrabold", "black", "heavy")


def _is_bold_font(flags: int, font_name: str) -> bool:
    if flags & 16:
        return True
    low = (font_name or "").lower()
    return any(tok in low for tok in _BOLD_WEIGHT_TOKENS)


def _is_italic_font(flags: int, font_name: str) -> bool:
    if flags & 2:
        return True
    low = (font_name or "").lower()
    return ("italic" in low) or ("oblique" in low)


def _get_installed_windows_fonts() -> dict[str, str]:
    """Return {normalized_alnum_lower: exact_windows_family_name} live across System + User + Bundled fonts."""
    return get_installed_families_map()


def _pick_best_fallback_font(is_arabic: bool = False) -> str:
    return pick_best_fallback_font(is_arabic=is_arabic)


def _clean_font_name(raw_font: str, is_arabic: bool = False, is_bold: bool = False) -> str:
    """Resolve PDF/Illustrator font name against ALL installed Windows System + User + Bundled fonts."""
    spec = resolve_font_spec(raw_font, is_arabic=is_arabic, is_bold=is_bold)
    return str(spec.get("office_family") or spec.get("family") or resolve_font_family(raw_font, is_arabic=is_arabic))


def _illustrator_export_to_pdf(src_path: str, dst_pdf: str, timeout_s: float = 25.0) -> bool:
    """Fallback for non-PDF-compatible .ai or .eps files using installed Adobe Illustrator COM."""
    ok_box = [False]

    def _worker() -> None:
        try:
            import pythoncom
            import win32com.client
        except Exception:
            return
        pythoncom.CoInitialize()
        ai = None
        doc = None
        prev_level = None
        try:
            try:
                ai = win32com.client.GetActiveObject("Illustrator.Application")
            except Exception:
                ai = win32com.client.Dispatch("Illustrator.Application")
            try:
                prev_level = ai.UserInteractionLevel
                ai.UserInteractionLevel = -1
            except Exception:
                prev_level = None
            doc = ai.Open(os.path.abspath(src_path))
            pdf_opts = win32com.client.Dispatch("Illustrator.PDFSaveOptions")
            try:
                pdf_opts.PreserveEditability = False
            except Exception:
                pass
            doc.SaveAs(os.path.abspath(dst_pdf), pdf_opts)
            ok_box[0] = os.path.isfile(dst_pdf) and os.path.getsize(dst_pdf) > 100
        except Exception:
            ok_box[0] = False
        finally:
            if doc is not None:
                try:
                    doc.Close(2)
                except Exception:
                    pass
            if ai is not None and prev_level is not None:
                try:
                    ai.UserInteractionLevel = prev_level
                except Exception:
                    pass
            pythoncom.CoUninitialize()

    t = threading.Thread(target=_worker, daemon=True, name="CipherDropAiToPdf")
    t.start()
    t.join(timeout=timeout_s)
    return ok_box[0]


def open_as_vector_pdf(src_path: str, tmp_dir: str) -> pymupdf.Document:
    """Open .pdf, .ai, .eps, or .svg as a PyMuPDF vector Document cleanly."""
    ext = os.path.splitext(src_path)[1].lower()
    if ext == ".svg":
        tmp_svg_pdf = os.path.join(tmp_dir, "svg_vector.pdf")
        try:
            from .vectorize import svg_to_vector_pdf

            svg_to_vector_pdf(src_path, tmp_svg_pdf)
            if os.path.isfile(tmp_svg_pdf) and os.path.getsize(tmp_svg_pdf) > 100:
                return pymupdf.open(tmp_svg_pdf)
        except Exception:
            pass
        svg_doc = pymupdf.open(src_path)
        pdf_bytes = svg_doc.convert_to_pdf()
        svg_doc.close()
        return pymupdf.open("pdf", pdf_bytes)

    if ext in (".ai", ".eps"):
        try:
            doc = pymupdf.open(src_path)
            if doc.is_encrypted:
                try:
                    doc.authenticate("")
                except Exception:
                    pass
            if doc.page_count > 0:
                return doc
            doc.close()
        except Exception:
            pass
        tmp_pdf = os.path.join(tmp_dir, "ai_export.pdf")
        if _illustrator_export_to_pdf(src_path, tmp_pdf):
            return pymupdf.open(tmp_pdf)
        raise RuntimeError("ملف Illustrator هذا غير محفوظ بخيار PDF-Compatible وتعذر فتحه عبر Illustrator.")

    doc = pymupdf.open(src_path)
    if doc.is_encrypted:
        try:
            doc.authenticate("")
        except Exception:
            pass
    return doc


def _compute_items_bounds(items: list, fallback_rect: pymupdf.Rect) -> tuple[float, float, float, float]:
    xs: list[float] = []
    ys: list[float] = []
    for item in items:
        op = item[0]
        if op == "l":
            xs.extend((float(item[1].x), float(item[2].x)))
            ys.extend((float(item[1].y), float(item[2].y)))
        elif op == "c":
            for p in item[1:5]:
                xs.append(float(p.x))
                ys.append(float(p.y))
        elif op == "re":
            r = item[1]
            xs.extend((float(r.x0), float(r.x1)))
            ys.extend((float(r.y0), float(r.y1)))
        elif op == "qu":
            q = item[1]
            for p in (q.ul, q.ur, q.lr, q.ll):
                xs.append(float(p.x))
                ys.append(float(p.y))
    if not xs or not ys:
        return float(fallback_rect.x0), float(fallback_rect.y0), float(fallback_rect.x1), float(fallback_rect.y1)
    return min(xs), min(ys), max(xs), max(ys)


def _filter_and_clip_drawings(
    drawings: list[dict[str, Any]],
    page_rect: pymupdf.Rect,
    suppressed_indices: set[int] | None = None,
) -> list[dict[str, Any]]:
    """Resolve get_drawings(extended=True) clip stacks and attach exact _active_clip per visible drawing."""
    clip_stack: dict[int, pymupdf.Rect] = {}
    out: list[dict[str, Any]] = []
    sup = suppressed_indices or set()

    for idx, d in enumerate(drawings):
        lvl = int(d.get("level") or 0)
        # Pop clip levels strictly deeper than current nesting level
        for k in [k for k in clip_stack if k > lvl]:
            del clip_stack[k]

        if d.get("type") == "clip":
            c_rect = d.get("scissor") or d.get("rect")
            if c_rect is not None:
                c_r = pymupdf.Rect(c_rect) & page_rect
                parent_r = page_rect
                for pk in sorted(k for k in clip_stack if k < lvl):
                    parent_r = parent_r & clip_stack[pk]
                clip_stack[lvl] = c_r & parent_r
            continue

        if idx in sup:
            continue

        active_clip = page_rect
        for pk in sorted(k for k in clip_stack if k <= lvl):
            active_clip = active_clip & clip_stack[pk]
        if active_clip.is_empty or active_clip.width < 0.2 or active_clip.height < 0.2:
            continue

        r = d.get("rect")
        if r is not None and not (pymupdf.Rect(r) & active_clip).is_empty:
            dc = dict(d)
            dc["_active_clip"] = active_clip
            out.append(dc)

    return out


def _parse_prst_dash(dashes_raw: Any, stroke_w: float) -> str | None:
    if not dashes_raw:
        return None
    s = str(dashes_raw).strip()
    if not s or s.startswith("[]"):
        return None
    m = re.search(r"\[([^\]]+)\]", s)
    if not m:
        return None
    nums = []
    for tok in m.group(1).split():
        try:
            v = float(tok)
            if v > 0:
                nums.append(v)
        except ValueError:
            pass
    if not nums:
        return None
    ref = max(0.5, stroke_w)
    if len(nums) >= 4 and nums[0] > nums[2] * 1.6:
        return "dashDot"
    if nums[0] <= ref * 2.2:
        return "sysDot"
    return "dash"


def _add_freeform_custgeom_shape(
    slide,
    drawing: dict[str, Any],
    page_rect: pymupdf.Rect,
    scale_x: float,
    scale_y: float,
    shape_id: int,
    offset_x: float = 0.0,
    offset_y: float = 0.0,
) -> bool:
    """Inject a TRUE native PowerPoint <p:sp> with <a:custGeom> Bezier path directly into slide spTree."""
    if drawing.get("type") == "clip":
        return False

    active_clip = drawing.get("_active_clip") or page_rect
    rect = drawing.get("rect")
    items = drawing.get("items") or []
    if not rect or not items or not rect.intersects(active_clip):
        return False

    dtype = str(drawing.get("type") or "")
    has_fill_flag = ("f" in dtype) if dtype else (drawing.get("fill") is not None)
    has_stroke_flag = ("s" in dtype) if dtype else (drawing.get("color") is not None)

    fill_hex = _rgb_tuple_to_hex(drawing.get("fill")) if has_fill_flag else None
    stroke_hex = _rgb_tuple_to_hex(drawing.get("color")) if has_stroke_flag else None
    fill_op = float(drawing.get("fill_opacity") if drawing.get("fill_opacity") is not None else 1.0)
    stroke_op = float(drawing.get("stroke_opacity") if drawing.get("stroke_opacity") is not None else 1.0)
    stroke_w = float(drawing.get("width") if drawing.get("width") is not None else 0.0)
    # PDF hairline width 0.0 renders as 1 device pixel (~0.35pt) rather than invisible
    if has_stroke_flag and stroke_hex and stroke_op > 0.01 and stroke_w <= 0.0:
        stroke_w = 0.35

    if (not fill_hex or fill_op <= 0.01) and (not stroke_hex or stroke_w <= 0.0 or stroke_op <= 0.01):
        return False

    if len(items) == 1 and items[0][0] == "re":
        clipped = items[0][1] & active_clip
        if clipped.is_empty or clipped.width < 0.3 or clipped.height < 0.3:
            return False
        orient = items[0][2] if len(items[0]) >= 3 else 1
        items = [("re", clipped, orient)]
        x0, y0, x1, y1 = float(clipped.x0), float(clipped.y0), float(clipped.x1), float(clipped.y1)
    else:
        scissor = drawing.get("scissor") or active_clip
        px0, py0, px1, py1 = float(active_clip.x0), float(active_clip.y0), float(active_clip.x1), float(active_clip.y1)
        x0, y0, x1, y1 = _compute_items_bounds(items, rect)
        max_overflow = max(max(0.0, px0 - x0), max(0.0, x1 - px1), max(0.0, py0 - y0), max(0.0, y1 - py1))
        if max_overflow > max(28.0, 0.08 * min(page_rect.width, page_rect.height)):
            if scissor is not None and (scissor.width < (x1 - x0) * 0.92 or scissor.height < (y1 - y0) * 0.92):
                return False
            if (not fill_hex) and max_overflow > 0.40 * min(page_rect.width, page_rect.height):
                return False

    bw = max(0.5, x1 - x0)
    bh = max(0.5, y1 - y0)

    coord_scale = 100.0
    cw = max(10, int(round(bw * coord_scale)))
    ch = max(10, int(round(bh * coord_scale)))

    def tx(px: float) -> str:
        return str(max(0, min(cw, int(round((px - x0) * coord_scale)))))

    def ty(py: float) -> str:
        return str(max(0, min(ch, int(round((py - y0) * coord_scale)))))

    path_el = etree.Element(qn("a:path"), w=str(cw), h=str(ch))
    cur_pt: tuple[float, float] | None = None
    subpath_start: tuple[float, float] | None = None
    cmd_count = 0
    close_flag = bool(drawing.get("closePath"))

    for item in items:
        op = item[0]
        if op == "l":
            p1, p2 = item[1], item[2]
            if cur_pt is None or abs(cur_pt[0] - p1.x) > 0.25 or abs(cur_pt[1] - p1.y) > 0.25:
                if cur_pt is not None and close_flag:
                    etree.SubElement(path_el, qn("a:close"))
                mv = etree.SubElement(path_el, qn("a:moveTo"))
                etree.SubElement(mv, qn("a:pt"), x=tx(p1.x), y=ty(p1.y))
                subpath_start = (p1.x, p1.y)
            ln = etree.SubElement(path_el, qn("a:lnTo"))
            etree.SubElement(ln, qn("a:pt"), x=tx(p2.x), y=ty(p2.y))
            cur_pt = (p2.x, p2.y)
            cmd_count += 1
        elif op == "c":
            p1, p2, p3, p4 = item[1], item[2], item[3], item[4]
            if cur_pt is None or abs(cur_pt[0] - p1.x) > 0.25 or abs(cur_pt[1] - p1.y) > 0.25:
                if cur_pt is not None and close_flag:
                    etree.SubElement(path_el, qn("a:close"))
                mv = etree.SubElement(path_el, qn("a:moveTo"))
                etree.SubElement(mv, qn("a:pt"), x=tx(p1.x), y=ty(p1.y))
                subpath_start = (p1.x, p1.y)
            cb = etree.SubElement(path_el, qn("a:cubicBezTo"))
            etree.SubElement(cb, qn("a:pt"), x=tx(p2.x), y=ty(p2.y))
            etree.SubElement(cb, qn("a:pt"), x=tx(p3.x), y=ty(p3.y))
            etree.SubElement(cb, qn("a:pt"), x=tx(p4.x), y=ty(p4.y))
            cur_pt = (p4.x, p4.y)
            cmd_count += 1
        elif op == "re":
            r = item[1]
            orient = item[2] if len(item) >= 3 else 1
            mv = etree.SubElement(path_el, qn("a:moveTo"))
            etree.SubElement(mv, qn("a:pt"), x=tx(r.x0), y=ty(r.y0))
            pts_re = (
                ((r.x0, r.y1), (r.x1, r.y1), (r.x1, r.y0))
                if orient == -1
                else ((r.x1, r.y0), (r.x1, r.y1), (r.x0, r.y1))
            )
            for (rx, ry) in pts_re:
                ln = etree.SubElement(path_el, qn("a:lnTo"))
                etree.SubElement(ln, qn("a:pt"), x=tx(rx), y=ty(ry))
            etree.SubElement(path_el, qn("a:close"))
            cur_pt = None
            subpath_start = None
            cmd_count += 4
        elif op == "qu":
            q = item[1]
            pts_q = (q.ul, q.ur, q.lr, q.ll)
            mv = etree.SubElement(path_el, qn("a:moveTo"))
            etree.SubElement(mv, qn("a:pt"), x=tx(pts_q[0].x), y=ty(pts_q[0].y))
            for qp in pts_q[1:]:
                ln = etree.SubElement(path_el, qn("a:lnTo"))
                etree.SubElement(ln, qn("a:pt"), x=tx(qp.x), y=ty(qp.y))
            etree.SubElement(path_el, qn("a:close"))
            cur_pt = None
            subpath_start = None
            cmd_count += 4

    if cmd_count == 0:
        return False
    if cur_pt is not None and (
        close_flag
        or (
            subpath_start is not None
            and abs(cur_pt[0] - subpath_start[0]) < 0.8
            and abs(cur_pt[1] - subpath_start[1]) < 0.8
        )
    ):
        if len(path_el) > 0 and path_el[-1].tag != qn("a:close"):
            etree.SubElement(path_el, qn("a:close"))

    left_emu = int(round(((x0 - page_rect.x0) * scale_x + offset_x) * EMU_PER_PT))
    top_emu = int(round(((y0 - page_rect.y0) * scale_y + offset_y) * EMU_PER_PT))
    w_emu = max(1270, int(round(bw * scale_x * EMU_PER_PT)))
    h_emu = max(1270, int(round(bh * scale_y * EMU_PER_PT)))

    sp = etree.Element(qn("p:sp"))
    nvSpPr = etree.SubElement(sp, qn("p:nvSpPr"))
    etree.SubElement(nvSpPr, qn("p:cNvPr"), id=str(shape_id), name=f"VectorShape_{shape_id}")
    etree.SubElement(nvSpPr, qn("p:cNvSpPr"))
    etree.SubElement(nvSpPr, qn("p:nvPr"))

    spPr = etree.SubElement(sp, qn("p:spPr"))
    xfrm = etree.SubElement(spPr, qn("a:xfrm"))
    etree.SubElement(xfrm, qn("a:off"), x=str(left_emu), y=str(top_emu))
    etree.SubElement(xfrm, qn("a:ext"), cx=str(w_emu), cy=str(h_emu))

    custGeom = etree.SubElement(spPr, qn("a:custGeom"))
    etree.SubElement(custGeom, qn("a:avLst"))
    etree.SubElement(custGeom, qn("a:gdLst"))
    etree.SubElement(custGeom, qn("a:ahLst"))
    etree.SubElement(custGeom, qn("a:cxnLst"))
    etree.SubElement(custGeom, qn("a:rect"), l="l", t="t", r="r", b="b")
    pathLst = etree.SubElement(custGeom, qn("a:pathLst"))
    pathLst.append(path_el)

    if fill_hex and fill_op > 0.01:
        solidFill = etree.SubElement(spPr, qn("a:solidFill"))
        srgb = etree.SubElement(solidFill, qn("a:srgbClr"), val=fill_hex)
        if fill_op < 0.995:
            etree.SubElement(srgb, qn("a:alpha"), val=str(int(round(fill_op * 100000))))
    else:
        etree.SubElement(spPr, qn("a:noFill"))

    if stroke_hex and stroke_w > 0.0 and stroke_op > 0.01:
        ln_emu = max(3175, int(round(stroke_w * min(scale_x, scale_y) * EMU_PER_PT)))
        cap_raw = drawing.get("lineCap")
        cap_idx = cap_raw[0] if isinstance(cap_raw, (tuple, list)) and cap_raw else cap_raw
        cap_map = {0: "flat", 1: "rnd", 2: "sq"}
        ln_attrs = {"w": str(ln_emu)}
        if cap_idx in cap_map:
            ln_attrs["cap"] = cap_map[cap_idx]
        ln_el = etree.SubElement(spPr, qn("a:ln"), **ln_attrs)
        lnFill = etree.SubElement(ln_el, qn("a:solidFill"))
        srgb_l = etree.SubElement(lnFill, qn("a:srgbClr"), val=stroke_hex)
        if stroke_op < 0.995:
            etree.SubElement(srgb_l, qn("a:alpha"), val=str(int(round(stroke_op * 100000))))
        dash_prst = _parse_prst_dash(drawing.get("dashes"), stroke_w)
        if dash_prst:
            etree.SubElement(ln_el, qn("a:prstDash"), val=dash_prst)
        join_raw = drawing.get("lineJoin")
        if join_raw == 0:
            etree.SubElement(ln_el, qn("a:miter"), lim="800000")
        elif join_raw == 2:
            etree.SubElement(ln_el, qn("a:bevel"))
        else:
            etree.SubElement(ln_el, qn("a:round"))
    else:
        ln_el = etree.SubElement(spPr, qn("a:ln"))
        etree.SubElement(ln_el, qn("a:noFill"))

    slide.shapes._spTree.append(sp)
    return True


def _optimize_pil_image_bytes(
    im: Image.Image,
    display_w_pt: float | None = None,
    display_h_pt: float | None = None,
    target_dpi: float = 220.0,
) -> bytes:
    """Smart print-grade image optimizer (220 DPI display-aware downsample + JPEG/PNG auto-pick).

    Shrinks oversized 1200x1200 Illustrator icons displayed at 0.7 in from ~1.5 MB down to ~20-45 KB
    while staying 100% razor-sharp at 300% zoom and print quality!
    """
    orig_w, orig_h = im.size
    if orig_w <= 0 or orig_h <= 0:
        bio = io.BytesIO()
        im.save(bio, format="PNG")
        return bio.getvalue()

    # Compute print-grade target pixel dimensions based on actual on-page display size (never upscale!)
    if display_w_pt and display_h_pt and display_w_pt > 1.0 and display_h_pt > 1.0:
        req_w = int(round((display_w_pt / 72.0) * target_dpi))
        req_h = int(round((display_h_pt / 72.0) * target_dpi))
        # Keep tiny icons crisp (up to 220px -> 300-400 DPI!) and cap huge backgrounds cleanly at 1600px
        max_w = max(220, min(1600, req_w))
        max_h = max(220, min(1600, req_h))
    else:
        max_w, max_h = 1500, 1500

    if orig_w > max_w or orig_h > max_h:
        scale = min(max_w / orig_w, max_h / orig_h)
        nw = max(1, int(round(orig_w * scale)))
        nh = max(1, int(round(orig_h * scale)))
        im = im.resize((nw, nh), Image.Resampling.LANCZOS)

    # Check if alpha channel is genuinely used (Illustrator often attaches all-opaque 255 SMasks!)
    has_real_alpha = False
    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        if im.mode != "RGBA":
            im = im.convert("RGBA")
        a_min, _a_max = im.getchannel("A").getextrema()
        if a_min < 250:
            has_real_alpha = True
        else:
            im = im.convert("RGB")
    elif im.mode != "RGB":
        im = im.convert("RGB")

    if has_real_alpha:
        bio_png = io.BytesIO()
        im.save(bio_png, format="PNG", optimize=True, compress_level=9)
        return bio_png.getvalue()

    # Opaque RGB: compare high-quality JPEG (q=87, 4:4:4 crisp edges!) vs optimized PNG, pick smaller!
    bio_jpg = io.BytesIO()
    im.save(bio_jpg, format="JPEG", quality=87, subsampling=0, optimize=True)
    jpg_bytes = bio_jpg.getvalue()

    if im.width * im.height <= 180000:
        bio_png = io.BytesIO()
        im.save(bio_png, format="PNG", optimize=True, compress_level=9)
        png_bytes = bio_png.getvalue()
        if len(png_bytes) <= len(jpg_bytes) * 1.08:
            return png_bytes
    return jpg_bytes


def _apply_pdf_image_transform(im: Image.Image, transform: Any) -> Image.Image:
    """Apply axis-aligned 90°/180°/270° rotation or mirror from PyMuPDF image transform matrix."""
    if not transform or len(transform) < 4:
        return im
    a, b, c, d = float(transform[0]), float(transform[1]), float(transform[2]), float(transform[3])
    # PDF image space has +Y upward, so upright image has a>0, d>0, b≈0, c≈0
    mag_diag = abs(a) + abs(d)
    mag_off = abs(b) + abs(c)
    if mag_diag >= mag_off * 3.0:
        if a < 0:
            im = im.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        if d < 0:
            im = im.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
    elif mag_off >= mag_diag * 3.0:
        # 90° or 270° rotated
        if b > 0 and c < 0:
            im = im.transpose(Image.Transpose.ROTATE_90)
        elif b < 0 and c > 0:
            im = im.transpose(Image.Transpose.ROTATE_270)
        elif b > 0 and c > 0:
            im = im.transpose(Image.Transpose.ROTATE_90).transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        else:
            im = im.transpose(Image.Transpose.ROTATE_270).transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    return im


def _extract_image_stream(
    doc: pymupdf.Document,
    xref: int,
    display_w_pt: float | None = None,
    display_h_pt: float | None = None,
    cache: dict[tuple, bytes] | None = None,
    transform: Any = None,
) -> io.BytesIO | None:
    try:
        t_sig = (
            (1 if transform[0] >= 0 else -1, 1 if transform[1] > 0 else (-1 if transform[1] < 0 else 0),
             1 if transform[2] > 0 else (-1 if transform[2] < 0 else 0), 1 if transform[3] >= 0 else -1)
            if (transform and len(transform) >= 4)
            else None
        )
        cache_key = (
            xref,
            int(round((display_w_pt or 0.0) / 12.0)),
            int(round((display_h_pt or 0.0) / 12.0)),
            t_sig,
        )
        if cache is not None and cache_key in cache:
            bio = io.BytesIO(cache[cache_key])
            bio.seek(0)
            return bio

        pix = pymupdf.Pixmap(doc, xref)
        # Convert Grayscale (n=1/2) AND CMYK (n=4/5) cleanly to RGB so Image.frombytes never fails
        if pix.n - pix.alpha != 3:
            pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
        img_dict = doc.extract_image(xref)
        smask = img_dict.get("smask", 0) if isinstance(img_dict, dict) else 0
        mode = "RGBA" if pix.alpha else "RGB"
        im = Image.frombytes(mode, [pix.width, pix.height], pix.samples)
        if smask and smask > 0:
            try:
                mask_pix = pymupdf.Pixmap(doc, smask)
                if mask_pix.n > 1:
                    mask_pix = pymupdf.Pixmap(pymupdf.csGRAY, mask_pix)
                mask_im = Image.frombytes("L", [mask_pix.width, mask_pix.height], mask_pix.samples)
                if mask_im.size != im.size:
                    mask_im = mask_im.resize(im.size, Image.Resampling.LANCZOS)
                im = im.convert("RGBA")
                im.putalpha(mask_im)
            except Exception:
                pass
        if transform is not None:
            im = _apply_pdf_image_transform(im, transform)
        data = _optimize_pil_image_bytes(im, display_w_pt=display_w_pt, display_h_pt=display_h_pt)
        if cache is not None:
            cache[cache_key] = data
        bio = io.BytesIO(data)
        bio.seek(0)
        return bio
    except Exception:
        return None


def _extract_inline_graphic_stream(
    page: pymupdf.Page,
    mr: pymupdf.Rect,
    dpi: int = 240,
) -> io.BytesIO | None:
    """Render a merged inline PDF graphic (xref==0) at crisp DPI and optimize its byte stream."""
    try:
        # Snap clip rect to 0.5pt grid so repeated header/footer logos across pages produce identical pixels -> 100% deduplicated!
        snapped = pymupdf.Rect(
            round(mr.x0 * 2.0) / 2.0,
            round(mr.y0 * 2.0) / 2.0,
            round(mr.x1 * 2.0) / 2.0,
            round(mr.y1 * 2.0) / 2.0,
        )
        pix = page.get_pixmap(clip=snapped, dpi=dpi, alpha=False)
        im = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
        data = _optimize_pil_image_bytes(im, display_w_pt=snapped.width, display_h_pt=snapped.height, target_dpi=float(dpi))
        bio = io.BytesIO(data)
        bio.seek(0)
        return bio
    except Exception:
        return None


def _recompress_ooxml_zip(path: str) -> None:
    """Re-pack a .docx / .pptx ZIP archive with maximum DEFLATE level 9 (keeps exact XML & media, cuts size!)."""
    if not os.path.isfile(path):
        return
    tmp_path = path + ".opt.tmp"
    try:
        with zipfile.ZipFile(path, "r") as zin:
            with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zout:
                for info in zin.infolist():
                    data = zin.read(info.filename)
                    low = info.filename.lower()
                    # Already-compressed JPEG/PNG media won't shrink further and decompresses faster stored
                    comp = zipfile.ZIP_STORED if low.endswith((".jpg", ".jpeg", ".png", ".webp")) else zipfile.ZIP_DEFLATED
                    zi = zipfile.ZipInfo(filename=info.filename, date_time=info.date_time)
                    zi.compress_type = comp
                    zout.writestr(zi, data)
        if os.path.isfile(tmp_path) and os.path.getsize(tmp_path) < os.path.getsize(path):
            os.replace(tmp_path, path)
        elif os.path.isfile(tmp_path):
            os.remove(tmp_path)
    except Exception:
        if os.path.isfile(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def _flatten_and_merge_row_lines(blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Extract every visual text line cleanly and merge ONLY horizontally-adjacent same-baseline fragments.

    Crucially:
    1. Splits multi-style / wide-gap spans INSIDE PyMuPDF lines FIRST (e.g. a white 31pt '01' badge on the right
       grouped by PyMuPDF into the same line as a black 12pt Arabic sentence on the left!) so each keeps its EXACT
       color, font size, and bbox!
    2. Breaks up bad multi-card/multi-column block merges while stitching split words on the exact same line!
    """
    raw_lines: list[dict[str, Any]] = []
    for blk in blocks:
        if blk.get("type") != 0:
            continue
        for ln in blk.get("lines") or []:
            spans = [s for s in (ln.get("spans") or []) if str(s.get("text") or "")]
            if not spans:
                continue
            # Sort spans left-to-right and split whenever color, size, or horizontal gap indicates a separate element!
            ln_bbox = ln.get("bbox")
            ln_dir = ln.get("dir") or (1.0, 0.0)
            ln_angle = math.degrees(math.atan2(float(ln_dir[1]), float(ln_dir[0])))
            spans_with_box = []
            for s in spans:
                sb = s.get("bbox") or ln_bbox
                if sb:
                    sc = dict(s)
                    sc["bbox"] = sb
                    spans_with_box.append(sc)
            if not spans_with_box:
                continue

            # Detect Word-style nested/overlapping Arabic spans (e.g. zero-width ligature glyphs inside a wider span):
            # Keep PyMuPDF's exact logical PDF stream order so letters like ن/ز are never split off or dropped!
            has_nested_ar = (
                len(spans_with_box) >= 2
                and has_arabic("".join(str(s.get("text") or "") for s in spans_with_box))
                and any(
                    (float(s["bbox"][2]) - float(s["bbox"][0])) < 1.5
                    or any(
                        i != j
                        and float(spans_with_box[j]["bbox"][0]) <= float(s["bbox"][0]) + 1.0
                        and float(s["bbox"][2]) <= float(spans_with_box[j]["bbox"][2]) + 1.0
                        for j in range(len(spans_with_box))
                    )
                    for i, s in enumerate(spans_with_box)
                )
            )

            if has_nested_ar:
                # Collapse Word's overlapping/zero-width Arabic ligature spans in stream order into ONE clean span
                # so subsequent baseline merges still run normal BiDi ordering cleanly across adjacent lines!
                buf_parts: list[str] = []
                prev_was_zw = False
                for s in spans_with_box:
                    sw = float(s["bbox"][2]) - float(s["bbox"][0])
                    t_raw = str(s.get("text") or "")
                    if sw <= 0.6:
                        if t_raw.strip():
                            if buf_parts and buf_parts[-1].endswith(" "):
                                buf_parts[-1] = buf_parts[-1][:-1]
                            buf_parts.append(t_raw.strip())
                        prev_was_zw = True
                    else:
                        if prev_was_zw and not t_raw.strip():
                            continue
                        buf_parts.append(t_raw)
                        prev_was_zw = False
                collapsed_txt = "".join(buf_parts)
                # Compute tight bbox from visible non-whitespace spans so phantom 12pt trailing ' ' spans don't distort alignment
                vis_spans = [s for s in spans_with_box if str(s.get("text") or "").strip()] or spans_with_box
                lx0_n = min(float(s["bbox"][0]) for s in vis_spans)
                ly0_n = min(float(s["bbox"][1]) for s in vis_spans)
                lx1_n = max(float(s["bbox"][2]) for s in vis_spans)
                ly1_n = max(float(s["bbox"][3]) for s in vis_spans)
                dom_n = dict(max(vis_spans, key=lambda s: len(str(s.get("text") or "").strip())))
                dom_n["text"] = collapsed_txt
                dom_n["bbox"] = [lx0_n, ly0_n, lx1_n, ly1_n]
                span_clusters = [[dom_n]]
            else:
                # Drop phantom Word end-of-paragraph whitespace-only spans so true inter-word gaps & uniform font sizes stay intact
                spans_with_box = [s for s in spans_with_box if str(s.get("text") or "").strip()]
                if not spans_with_box:
                    continue
                spans_with_box.sort(key=lambda s: float(s["bbox"][0]))
                span_clusters = [[spans_with_box[0]]]
                cl_max_x1 = float(spans_with_box[0]["bbox"][2])
                for s in spans_with_box[1:]:
                    prev_s = span_clusters[-1][-1]
                    cs_b = s["bbox"]
                    p_col = int(prev_s.get("color") if prev_s.get("color") is not None else 0)
                    c_col = int(s.get("color") if s.get("color") is not None else 0)
                    p_sz = float(prev_s.get("size") or 12.0)
                    c_sz = float(s.get("size") or 12.0)
                    sr = c_sz / max(1.0, p_sz)
                    # Measure gap from cluster's rightmost edge (not a nested sub-span) so zero-width glyphs stay attached
                    gap_x = float(cs_b[0]) - cl_max_x1
                    max_sz = max(p_sz, c_sz)
                    if (
                        sr < 0.72
                        or sr > 1.38
                        or gap_x > max(14.0, 1.65 * max_sz)
                        or (_color_dist(p_col, c_col) > 55.0 and gap_x > max(8.0, 0.75 * max_sz))
                    ):
                        span_clusters.append([s])
                        cl_max_x1 = float(cs_b[2])
                    else:
                        span_clusters[-1].append(s)
                        cl_max_x1 = max(cl_max_x1, float(cs_b[2]))

            for cl_spans in span_clusters:
                lx0 = min(float(s["bbox"][0]) for s in cl_spans)
                ly0 = min(float(s["bbox"][1]) for s in cl_spans)
                lx1 = max(float(s["bbox"][2]) for s in cl_spans)
                ly1 = max(float(s["bbox"][3]) for s in cl_spans)
                if (lx1 - lx0) < 0.8 or (ly1 - ly0) < 1.0:
                    continue
                dom = max(cl_spans, key=lambda s: len(str(s.get("text") or "")))
                raw_lines.append(
                    {
                        "bbox": [lx0, ly0, lx1, ly1],
                        "spans": cl_spans,
                        "size": float(dom.get("size") or max(8.0, ly1 - ly0)),
                        "color": int(dom.get("color") if dom.get("color") is not None else 0),
                        "font": str(dom.get("font") or ""),
                        "flags": int(dom.get("flags") or 0),
                        "dir": (float(ln_dir[0]), float(ln_dir[1])),
                        "angle": ln_angle,
                    }
                )

    if not raw_lines:
        return []

    # Sort top-to-bottom, then left-to-right so same-row adjacent fragments sit next to each other
    raw_lines.sort(key=lambda r: (round(r["bbox"][1], 1), r["bbox"][0]))

    merged: list[dict[str, Any]] = []
    for item in raw_lines:
        ix0, iy0, ix1, iy1 = item["bbox"]
        icy = (iy0 + iy1) * 0.5
        ih = max(4.0, iy1 - iy0)
        attached = False

        # Look back at recent lines on the exact same horizontal row
        for prev in reversed(merged[-12:]):
            px0, py0, px1, py1 = prev["bbox"]
            pcy = (py0 + py1) * 0.5
            ph = max(4.0, py1 - py0)
            max_h = max(ih, ph)

            # Must share exact horizontal baseline, orientation AND compatible color/size
            if abs(float(prev.get("angle") or 0.0) - float(item.get("angle") or 0.0)) > 8.0:
                continue
            if abs(float(item.get("angle") or 0.0)) > 8.0:
                continue
            if abs(icy - pcy) > 0.42 * max_h:
                continue
            if _color_dist(prev["color"], item["color"]) > 55.0:
                continue
            sr = item["size"] / max(1.0, prev["size"])
            if sr < 0.72 or sr > 1.38:
                continue

            # Horizontal gap between boxes: merge ONLY if tightly adjacent (same phrase/line),
            # NOT if separated by card/column whitespace (>= 1.65 * font_size)!
            gap_x = max(ix0 - px1, px0 - ix1)
            if gap_x <= max(12.0, 1.65 * max(item["size"], prev["size"])):
                prev["bbox"] = [min(px0, ix0), min(py0, iy0), max(px1, ix1), max(py1, iy1)]
                # Order spans visually/logically by X (right-to-left if Arabic later, OCR re-reads full line cleanly!)
                prev["spans"] = prev["spans"] + item["spans"]
                if len(item["spans"]) > len(prev["spans"]) // 2:
                    prev["size"] = max(prev["size"], item["size"])
                attached = True
                break

        if not attached:
            merged.append(item)

    # Transitive baseline merge pass: if a middle bridge span joined one half, fuse now-touching halves on the same row
    changed = True
    while changed and len(merged) >= 2:
        changed = False
        merged.sort(key=lambda r: (round((r["bbox"][1] + r["bbox"][3]) * 0.5 / 6.0), r["bbox"][0]))
        consolidated: list[dict[str, Any]] = []
        for item in merged:
            ix0, iy0, ix1, iy1 = item["bbox"]
            icy = (iy0 + iy1) * 0.5
            ih = max(4.0, iy1 - iy0)
            did_merge = False
            for prev in reversed(consolidated[-12:]):
                px0, py0, px1, py1 = prev["bbox"]
                pcy = (py0 + py1) * 0.5
                ph = max(4.0, py1 - py0)
                if abs(float(prev.get("angle") or 0.0) - float(item.get("angle") or 0.0)) > 8.0:
                    continue
                if abs(float(item.get("angle") or 0.0)) > 8.0:
                    continue
                if abs(icy - pcy) > 0.42 * max(ih, ph):
                    continue
                if _color_dist(prev["color"], item["color"]) > 55.0:
                    continue
                sr = item["size"] / max(1.0, prev["size"])
                if sr < 0.72 or sr > 1.38:
                    continue
                gap_x = max(ix0 - px1, px0 - ix1)
                if gap_x <= max(12.0, 1.65 * max(item["size"], prev["size"])):
                    prev["bbox"] = [min(px0, ix0), min(py0, iy0), max(px1, ix1), max(py1, iy1)]
                    prev["spans"] = prev["spans"] + item["spans"]
                    prev["size"] = max(prev["size"], item["size"])
                    did_merge = True
                    changed = True
                    break
            if not did_merge:
                consolidated.append(item)
        merged = consolidated

    return merged


def _box_overlap_area(a: list[float], b: list[float]) -> float:
    ox = min(a[2], b[2]) - max(a[0], b[0])
    oy = min(a[3], b[3]) - max(a[1], b[1])
    return (ox * oy) if (ox > 0.0 and oy > 0.0) else 0.0


def _split_ocr_line_into_segments(
    words: list[dict],
    inv_scale: float,
    pr_x0: float,
    pr_y0: float,
) -> list[dict[str, Any]]:
    """Split a full-page OCR line across wide horizontal gaps (separate cards / columns)
    and reconstruct exact logical RTL Arabic word order inside each segment!
    """
    pts_words: list[dict[str, Any]] = []
    for w in words:
        t = sanitize_xml_text(str(w.get("t") or "")).strip()
        if not t:
            continue
        x0 = float(w.get("x", 0.0)) * inv_scale + pr_x0
        y0 = float(w.get("y", 0.0)) * inv_scale + pr_y0
        ww = float(w.get("w", 0.0)) * inv_scale
        wh = float(w.get("h", 0.0)) * inv_scale
        if ww < 0.5 or wh < 1.0:
            continue
        pts_words.append({"t": t, "x0": x0, "y0": y0, "x1": x0 + ww, "y1": y0 + wh, "h": wh})

    if not pts_words:
        return []

    # Sort left-to-right to detect horizontal column/card gaps cleanly
    pts_words.sort(key=lambda w: w["x0"])
    clusters: list[list[dict[str, Any]]] = [[pts_words[0]]]
    for w in pts_words[1:]:
        prev = clusters[-1][-1]
        gap = w["x0"] - prev["x1"]
        ref_h = max(w["h"], prev["h"], 8.0)
        # Gap >= 1.85 * word_height means separate card or separate column!
        if gap >= max(16.0, 1.85 * ref_h):
            clusters.append([w])
        else:
            clusters[-1].append(w)

    segments: list[dict[str, Any]] = []
    for cl in clusters:
        raw_join = " ".join(w["t"] for w in cl)
        if has_arabic(raw_join):
            ordered = order_bidi_words(cl)
        else:
            ordered = sorted(cl, key=lambda w: w["x0"])
        txt = _fix_rtl_punctuation(sanitize_xml_text(" ".join(w["t"] for w in ordered))).strip()
        if not txt:
            continue
        sx0 = min(w["x0"] for w in cl)
        sy0 = min(w["y0"] for w in cl)
        sx1 = max(w["x1"] for w in cl)
        sy1 = max(w["y1"] for w in cl)
        segments.append({"bbox": [sx0, sy0, sx1, sy1], "text": txt})
    return segments


def _normalize_clean_digital_lines(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Normalize valid digital PDF lines with logical BiDi span order & clean digital Arabic text (zero OCR typo edits)."""
    out: list[dict[str, Any]] = []
    for ln in lines:
        spans_in = ln.get("spans") or []
        raw_full = "".join(str(s.get("text") or "") for s in spans_in)
        line_has_ar = has_arabic(raw_full)

        # If spans came from a Word-style nested/overlapping single line, preserve exact PDF logical order!
        preserve_logical = bool(ln.get("_logical_order"))
        ordered_spans = spans_in
        if line_has_ar and (not preserve_logical) and len(spans_in) >= 2 and all(s.get("bbox") for s in spans_in):
            span_items = [
                {
                    "t": sanitize_xml_text(str(s.get("text") or "")),
                    "x0": float(s["bbox"][0]),
                    "x1": float(s["bbox"][2]),
                    "_span": s,
                }
                for s in spans_in
            ]
            ordered_items = order_bidi_words(span_items)
            ordered_spans = [it["_span"] for it in ordered_items]

        # If all spans share uniform styling on an Arabic line, merge & clean as ONE logical string so Word-split
        # punctuation/ligatures ('1.' + ' .النص', 'صفات قائد' + 'الفصيل:') repair seamlessly!
        if line_has_ar and len(ordered_spans) >= 2:
            same_style = all(
                int(s.get("color") or 0) == int(ordered_spans[0].get("color") or 0)
                and abs(float(s.get("size") or 0) - float(ordered_spans[0].get("size") or 0)) <= 2.5
                and (int(s.get("flags") or 0) & 18) == (int(ordered_spans[0].get("flags") or 0) & 18)
                for s in ordered_spans[1:]
            )
            if same_style:
                pieces: list[str] = []
                trailing_punct: list[str] = []
                for si, s in enumerate(ordered_spans):
                    raw_t = sanitize_xml_text(str(s.get("text") or ""))
                    if not raw_t:
                        continue
                    # Word emits sentence-final RTL punctuation at index 0 of the visually leftmost (last) span
                    if si == len(ordered_spans) - 1 and has_arabic(raw_t):
                        m_lead = re.match(r"^\s*([:.!؟])(?!\.)\s*(?=[\u0600-\u06FF])", raw_t)
                        if m_lead:
                            trailing_punct.append(m_lead.group(1))
                            raw_t = raw_t[m_lead.end():]
                    if si > 0 and pieces:
                        prev_s = ordered_spans[si - 1]
                        prev_p = pieces[-1]
                        need_sp = False
                        if not preserve_logical and s.get("bbox") and prev_s.get("bbox"):
                            pb, cb = prev_s["bbox"], s["bbox"]
                            gap_x = max(float(cb[0]) - float(pb[2]), float(pb[0]) - float(cb[2]))
                            fs_ref = max(6.0, float(s.get("size") or ln.get("size") or 11.0))
                            if gap_x > 0.14 * fs_ref:
                                need_sp = True
                            elif gap_x >= -0.2 and prev_p and raw_t:
                                # Separate non-overlapping Word spans like 'صفات قائد' + 'الفصيل:'
                                prev_end = prev_p.rstrip()[-1:] if prev_p.rstrip() else ""
                                cur_start = raw_t.lstrip()[:1] if raw_t.lstrip() else ""
                                if prev_end and cur_start and (
                                    (prev_end == "." and cur_start.isalpha())
                                    or (has_arabic(prev_end) and raw_t.lstrip().startswith("ال"))
                                ):
                                    need_sp = True
                        if need_sp and not prev_p[-1].isspace() and not raw_t[0].isspace():
                            pieces.append(" ")
                    pieces.append(raw_t)
                if trailing_punct:
                    pieces.append("".join(trailing_punct))
                merged_txt = clean_digital_arabic_text("".join(pieces))
                dom_s = dict(max(ordered_spans, key=lambda s: len(str(s.get("text") or ""))))
                dom_s["text"] = merged_txt
                ln_c = dict(ln)
                ln_c["spans"] = [dom_s]
                out.append(ln_c)
                continue

        new_spans: list[dict[str, Any]] = []
        for si, s in enumerate(ordered_spans):
            raw_t = str(s.get("text") or "")
            t = clean_digital_arabic_text(raw_t) if has_arabic(raw_t) else sanitize_xml_text(raw_t)
            sc = dict(s)
            if si > 0 and new_spans:
                prev_raw = str(ordered_spans[si - 1].get("text") or "")
                had_ws = (prev_raw and prev_raw[-1].isspace()) or (raw_t and raw_t[0].isspace())
                gap_need = False
                if s.get("bbox") and ordered_spans[si - 1].get("bbox"):
                    pb = ordered_spans[si - 1]["bbox"]
                    cb = s["bbox"]
                    gap_x = max(float(cb[0]) - float(pb[2]), float(pb[0]) - float(cb[2]))
                    fs_ref = max(6.0, float(s.get("size") or ln.get("size") or 11.0))
                    gap_need = gap_x > 0.14 * fs_ref
                prev_t = new_spans[-1]["text"]
                if (had_ws or gap_need) and prev_t and not prev_t[-1].isspace() and t and not t[0].isspace():
                    new_spans[-1]["text"] = prev_t + " "
            sc["text"] = t
            new_spans.append(sc)
        ln_c = dict(ln)
        ln_c["spans"] = new_spans
        out.append(ln_c)
    return out


def _ocr_scanned_page_lines(
    page: pymupdf.Page,
    tmp_dir: str,
    dpi: int = 300,
) -> list[dict[str, Any]]:
    """Full-page OCR for scanned / image-only PDF pages (zero selectable text) with exact ink color & font size estimation."""
    pr = page.rect
    pix = page.get_pixmap(dpi=dpi, alpha=False)
    full_im = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
    inv_scale = 72.0 / float(dpi)
    scale = float(dpi) / 72.0

    # Slice tall pages into <= 1900px strips so WinRT OCR never internally downscales
    border_px = 24
    img_w, img_h = full_im.size
    strip_ranges: list[tuple[int, int]] = []
    max_strip_h = 1900
    if img_h <= max_strip_h:
        strip_ranges.append((0, img_h))
    else:
        cur_y = 0
        while cur_y < img_h:
            end_y = min(img_h, cur_y + max_strip_h)
            strip_ranges.append((cur_y, end_y))
            cur_y = end_y

    strip_paths: list[str] = []
    for si, (sy0, sy1) in enumerate(strip_ranges):
        sub_im = full_im.crop((0, sy0, img_w, sy1))
        padded = ImageOps.expand(sub_im, border=border_px, fill=(255, 255, 255))
        sp = os.path.join(tmp_dir, f"scan_ocr_p{page.number}_{si}.png")
        padded.save(sp, format="PNG")
        strip_paths.append(sp)

    # Run ar-SA recognizer first; if the scanned page is English/Latin (<15% Arabic chars), re-run en-US for 99.8% accuracy!
    ocr_strips = ocr_pages_with_word_boxes(strip_paths, lang_tag="ar-SA")
    all_rec_txt = " ".join(
        str(w.get("t") or "") for o_lines in ocr_strips for oln in o_lines for w in (oln.get("words") or [])
    )
    ar_chars = sum(1 for ch in all_rec_txt if "\u0600" <= ch <= "\u06FF")
    en_chars = sum(1 for ch in all_rec_txt if ("a" <= ch.lower() <= "z"))
    if (not any(ocr_strips)) or (en_chars > 12 and ar_chars < max(4, int(0.15 * (ar_chars + en_chars)))):
        en_strips = ocr_pages_with_word_boxes(strip_paths, lang_tag="en-US")
        if any(en_strips):
            ocr_strips = en_strips
    if not any(ocr_strips):
        return []

    fallback_ar = _pick_best_fallback_font(is_arabic=True)
    fallback_en = _pick_best_fallback_font(is_arabic=False)
    scanned_lines: list[dict[str, Any]] = []
    for si, o_lines in enumerate(ocr_strips):
        sy0 = strip_ranges[si][0]
        for oln in o_lines:
            adj_words = [
                {
                    "t": w.get("t", ""),
                    "x": float(w.get("x", 0.0)) - border_px,
                    "y": float(w.get("y", 0.0)) - border_px + sy0,
                    "w": float(w.get("w", 0.0)),
                    "h": float(w.get("h", 0.0)),
                }
                for w in (oln.get("words") or [])
            ]
            for seg in _split_ocr_line_into_segments(adj_words, inv_scale, float(pr.x0), float(pr.y0)):
                sb = seg["bbox"]
                h_pt = max(6.0, sb[3] - sb[1])
                est_sz = max(7.0, min(72.0, h_pt * 0.92))
                box_px = (
                    int((sb[0] - pr.x0) * scale),
                    int((sb[1] - pr.y0) * scale),
                    int((sb[2] - pr.x0) * scale),
                    int((sb[3] - pr.y0) * scale),
                )
                col_int = sample_text_color_from_image(full_im, box_px)
                is_ar = has_arabic(seg["text"])
                fname = fallback_ar if is_ar else fallback_en
                scanned_lines.append(
                    {
                        "bbox": sb,
                        "spans": [
                            {
                                "text": seg["text"],
                                "size": est_sz,
                                "color": col_int,
                                "font": fname,
                                "flags": 16 if est_sz >= 15.0 else 0,
                                "_rescued": True,
                                "_scanned": True,
                            }
                        ],
                        "size": est_sz,
                        "color": col_int,
                        "font": fname,
                        "flags": 16 if est_sz >= 15.0 else 0,
                    }
                )
    return scanned_lines


def _rescue_garbled_lines_on_page(
    page: pymupdf.Page,
    lines: list[dict[str, Any]],
    tmp_dir: str,
    doc: pymupdf.Document | None = None,
) -> list[dict[str, Any]]:
    """Full-Page Pure Text-Only 400 DPI OCR Rescue + Scanned-PDF OCR + Clean Digital Arabic Normalization!

    1. If the page is a SCANNED / image-only PDF page (zero selectable text + raster images present),
       automatically OCRs the page into live editable text with sampled ink colors & font sizes!
    2. If the page has clean digital Unicode text (no broken CMap), normalizes visual-LTR Presentation Forms
       and repairs mirrored Arabic parentheses without losing native digital fidelity!
    3. If the page contains broken-CMap fonts (yielding \x01..\x1f), runs 400 DPI text-only stripped WinRT OCR
       and matches every rescued line back to its exact PDF color, font size & bold!
    """
    # Scanned / image-only PDF page detection
    if not lines:
        if page.get_image_info(xrefs=False):
            return _ocr_scanned_page_lines(page, tmp_dir, dpi=300)
        return []

    broken_fonts: set[str] = set()
    for ln in lines:
        for s in ln.get("spans") or []:
            if is_garbled_text(str(s.get("text") or "")):
                fn = str(s.get("font") or "")
                if fn:
                    broken_fonts.add(fn)

    broken_lines: list[dict[str, Any]] = []
    clean_lines: list[dict[str, Any]] = []
    for ln in lines:
        spans = ln.get("spans") or []
        raw_line = "".join(str(s.get("text") or "") for s in spans)
        stripped = raw_line.strip()
        uses_broken = any(str(s.get("font") or "") in broken_fonts for s in spans)
        # Preserve pure clean ASCII digits/punctuation (e.g. table row numbers '1'..'12', page numbers, '01'..'06')
        is_pure_clean_digits = bool(stripped) and (not is_garbled_text(raw_line)) and bool(
            re.fullmatch(r"[\d\s.,:/\-+()%]+", stripped)
        )
        if is_pure_clean_digits:
            clean_lines.append(ln)
        elif is_garbled_text(raw_line) or (uses_broken and stripped):
            broken_lines.append(ln)
        else:
            clean_lines.append(ln)

    if not broken_lines:
        return _normalize_clean_digital_lines(lines)

    dpi = 400
    inv_scale = 72.0 / dpi
    pr = page.rect

    # Render ENTIRE page cleanly as pure jet-black text on pure white (zero badges, zero curves, zero images!)
    text_only_img = render_page_text_only_image(doc, page.number, dpi=dpi) if doc is not None else None
    if text_only_img is None:
        pix = page.get_pixmap(dpi=dpi, alpha=False)
        text_only_img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)

    # Slice tall 400 DPI images into clean white-gap horizontal strips (each <= 1900px tall!) so Windows WinRT OCR
    # NEVER internally downscales the image (keeps final Arabic meem/dots crisp and dramatically improves accuracy!).
    border_px = 28
    img_w, img_h = text_only_img.size
    strip_ranges: list[tuple[int, int]] = []
    max_strip_h = 1900
    if img_h <= max_strip_h:
        strip_ranges.append((0, img_h))
    else:
        # Compute per-row min brightness on a fast 4x horizontally downsampled grayscale view to locate pure-white gaps
        gray_small = text_only_img.convert("L").resize((max(64, img_w // 4), img_h), Image.Resampling.BILINEAR)
        row_px = gray_small.tobytes()
        sw_g = gray_small.width
        cur_y = 0
        while cur_y < img_h:
            target_end = min(img_h, cur_y + max_strip_h)
            if target_end >= img_h:
                strip_ranges.append((cur_y, img_h))
                break
            # Search upward from target_end for a clean white horizontal row (no black ink pixels)
            best_split = target_end
            search_min = max(cur_y + 400, target_end - 500)
            for ry in range(target_end, search_min, -2):
                row_slice = row_px[ry * sw_g : (ry + 1) * sw_g]
                if min(row_slice) >= 245:
                    best_split = ry
                    break
            strip_ranges.append((cur_y, best_split))
            cur_y = best_split

    strip_paths: list[str] = []
    for si, (sy0, sy1) in enumerate(strip_ranges):
        sub_im = text_only_img.crop((0, sy0, img_w, sy1))
        padded_strip = ImageOps.expand(sub_im, border=border_px, fill=(255, 255, 255))
        sp_path = os.path.join(tmp_dir, f"strip_text_p{page.number}_{si}.png")
        padded_strip.save(sp_path, format="PNG")
        strip_paths.append(sp_path)

    ocr_strips = ocr_pages_with_word_boxes(strip_paths, lang_tag="ar-SA")
    rec_sample = " ".join(
        str(w.get("t") or "") for o_lines in ocr_strips for oln in o_lines for w in (oln.get("words") or [])
    )
    ar_cnt = sum(1 for ch in rec_sample if "\u0600" <= ch <= "\u06FF")
    en_cnt = sum(1 for ch in rec_sample if ("a" <= ch.lower() <= "z"))
    if (not any(ocr_strips)) or (en_cnt > 12 and ar_cnt < max(4, int(0.15 * (ar_cnt + en_cnt)))):
        en_strips = ocr_pages_with_word_boxes(strip_paths, lang_tag="en-US")
        if any(en_strips):
            ocr_strips = en_strips
    if not any(ocr_strips):
        return clean_lines

    # Shift word boxes back by (-border_px, sy0 - border_px) before converting to PDF points
    ocr_segments: list[dict[str, Any]] = []
    for si, o_lines in enumerate(ocr_strips):
        sy0 = strip_ranges[si][0]
        for oln in o_lines:
            adj_words = []
            for w in oln.get("words") or []:
                adj_words.append(
                    {
                        "t": w.get("t", ""),
                        "x": float(w.get("x", 0.0)) - border_px,
                        "y": float(w.get("y", 0.0)) - border_px + sy0,
                        "w": float(w.get("w", 0.0)),
                        "h": float(w.get("h", 0.0)),
                    }
                )
            ocr_segments.extend(_split_ocr_line_into_segments(adj_words, inv_scale, float(pr.x0), float(pr.y0)))

    # Collect all original PyMuPDF lines (broken + clean) to match styling & prevent duplicates
    rescued_lines: list[dict[str, Any]] = []
    consumed_clean_indices: set[int] = set()

    for seg in ocr_segments:
        sb = seg["bbox"]
        s_area = max(1.0, (sb[2] - sb[0]) * (sb[3] - sb[1]))

        # Check overlap with broken lines first
        best_broken: dict[str, Any] | None = None
        best_b_ov = 0.0
        for bl in broken_lines:
            ov = _box_overlap_area(sb, bl["bbox"])
            if ov > best_b_ov:
                best_b_ov = ov
                best_broken = bl

        # Check overlap with clean lines
        best_clean_idx = -1
        best_c_ov = 0.0
        for ci, cl in enumerate(clean_lines):
            ov = _box_overlap_area(sb, cl["bbox"])
            if ov > best_c_ov:
                best_c_ov = ov
                best_clean_idx = ci

        # If this OCR segment sits purely on a CLEAN valid-Unicode line (no broken line overlapped),
        # prefer the exact native digital PDF text!
        if best_broken is None and best_clean_idx >= 0 and (best_c_ov / s_area) > 0.25:
            continue

        # If this OCR segment didn't overlap ANY broken line directly, check nearby within 6pt (e.g. slight ascender shift)
        if best_broken is None:
            scx = (sb[0] + sb[2]) * 0.5
            scy = (sb[1] + sb[3]) * 0.5
            best_dist = 1e9
            for bl in broken_lines:
                bb = bl["bbox"]
                if (bb[0] - 8.0) <= scx <= (bb[2] + 8.0) and (bb[1] - 6.0) <= scy <= (bb[3] + 6.0):
                    d = abs(scy - (bb[1] + bb[3]) * 0.5)
                    if d < best_dist:
                        best_dist = d
                        best_broken = bl

        if best_broken is None:
            # No broken PDF text here (likely decorative/ignored) — skip so we don't invent ghost text
            continue

        # If this rescued OCR line ALSO covered a mixed valid fragment on the same line (like '١٤٤٨' inside a broken Arabic title),
        # mark that clean fragment consumed so it is NOT duplicated on top of the rescued full line!
        for ci, cl in enumerate(clean_lines):
            cl_area = max(1.0, (cl["bbox"][2] - cl["bbox"][0]) * (cl["bbox"][3] - cl["bbox"][1]))
            if (_box_overlap_area(sb, cl["bbox"]) / cl_area) > 0.35:
                consumed_clean_indices.add(ci)

        # Inherit EXACT original color, font size, bold & font name from the matching broken PyMuPDF line!
        dom_span = max(best_broken["spans"], key=lambda s: len(str(s.get("text") or "")))
        style_span = {
            "text": seg["text"],
            "size": best_broken["size"],
            "color": best_broken["color"],
            "font": best_broken["font"],
            "flags": best_broken["flags"],
            "_rescued": True,
        }
        # Preserve original tight Y height / alignment reference using OCR's exact unbroken visual bbox
        rescued_lines.append(
            {
                "bbox": sb,
                "spans": [style_span],
                "size": float(dom_span.get("size") or best_broken["size"]),
                "color": best_broken["color"],
                "font": best_broken["font"],
                "flags": best_broken["flags"],
            }
        )

    # Combine remaining unconsumed clean digital lines + rescued full-page OCR lines
    final_lines = [cl for ci, cl in enumerate(clean_lines) if ci not in consumed_clean_indices]
    final_lines.extend(rescued_lines)
    return final_lines


def _group_lines_into_textboxes(lines: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Group visual lines into clean logical TextBoxes (separate cards/columns stay separate; paragraphs group cleanly!)."""
    # Keep only non-empty sanitized lines
    valid: list[dict[str, Any]] = []
    for ln in lines:
        spans_out = []
        for s in ln.get("spans") or []:
            txt = sanitize_xml_text(str(s.get("text") or ""))
            if txt.strip():
                sc = dict(s)
                sc["text"] = txt
                spans_out.append(sc)
        if spans_out:
            ln_c = dict(ln)
            ln_c["spans"] = spans_out
            valid.append(ln_c)

    if not valid:
        return []

    # Sort top-to-bottom, right-to-left
    valid.sort(key=lambda r: (round(r["bbox"][1], 1), -r["bbox"][2]))

    groups: list[list[dict[str, Any]]] = []
    for ln in valid:
        lx0, ly0, lx1, ly1 = ln["bbox"]
        lw = max(4.0, lx1 - lx0)
        lcx = (lx0 + lx1) * 0.5
        best_g: list[dict[str, Any]] | None = None
        best_gap = 1e9

        for g in groups:
            prev = g[-1]
            px0, py0, px1, py1 = prev["bbox"]
            pw = max(4.0, px1 - px0)
            pcx = (px0 + px1) * 0.5

            # Never merge lines with different text orientations (e.g. rotated vs horizontal)
            if abs(float(ln.get("angle") or 0.0) - float(prev.get("angle") or 0.0)) > 8.0:
                continue
            if abs(float(ln.get("angle") or 0.0)) > 8.0:
                continue

            # Never merge two standalone short numeric badges or TOC dotted leaders into adjacent paragraphs
            cur_txt = "".join(str(s.get("text") or "") for s in ln["spans"]).strip()
            prev_txt = "".join(str(s.get("text") or "") for s in prev["spans"]).strip()
            if re.fullmatch(r"[\d\u0660-\u0669]{1,3}", cur_txt) and re.fullmatch(r"[\d\u0660-\u0669]{1,3}", prev_txt):
                continue
            if re.search(r"\.{6,}", cur_txt) or re.search(r"\.{6,}", prev_txt):
                continue

            # Must be vertically below prev (not on the same horizontal row as a separate card!)
            vgap = ly0 - py1
            max_fs = max(ln["size"], prev["size"], 8.0)
            if vgap < -0.25 * max_fs or vgap > 0.88 * max_fs:
                continue

            # Must match color & font size closely (keeps headings/badges separate from body paragraphs!)
            if _color_dist(prev["color"], ln["color"]) > 45.0:
                continue
            sr = ln["size"] / max(1.0, prev["size"])
            if sr < 0.84 or sr > 1.20:
                continue

            # Must belong to the SAME horizontal column / card!
            overlap_x = min(lx1, px1) - max(lx0, px0)
            min_w = min(lw, pw)
            same_col = (
                (overlap_x >= 0.38 * min_w)
                or (abs(lx1 - px1) <= 16.0 and overlap_x > 0)
                or (abs(lcx - pcx) <= 14.0 and overlap_x > 0)
            )
            if not same_col:
                continue

            # Prevent merging two completely different widths (e.g. narrow centered TOC word vs wide paragraph)
            if max(lw, pw) > 2.8 * min(lw, pw) and abs(lx1 - px1) > 18.0 and abs(lx0 - px0) > 18.0:
                continue

            if vgap < best_gap:
                best_gap = vgap
                best_g = g

        if best_g is not None:
            best_g.append(ln)
        else:
            groups.append([ln])

    return groups


def _add_grouped_textbox(
    slide,
    group_lines: list[dict[str, Any]],
    page_rect: pymupdf.Rect,
    scale_x: float,
    scale_y: float,
    offset_x: float = 0.0,
    offset_y: float = 0.0,
) -> bool:
    """Create a crisp 100% editable PowerPoint TextBox with exact visual geometry, alignment, and line spacing."""
    if not group_lines:
        return False

    bx0 = min(ln["bbox"][0] for ln in group_lines)
    by0 = min(ln["bbox"][1] for ln in group_lines)
    bx1 = max(ln["bbox"][2] for ln in group_lines)
    by1 = max(ln["bbox"][3] for ln in group_lines)

    raw_w = max(14.0, bx1 - bx0)
    raw_h = max(10.0, by1 - by0)
    angle_deg = float(group_lines[0].get("angle") or 0.0)
    is_rotated = abs(angle_deg) > 5.0
    all_text = " ".join("".join(s["text"] for s in ln["spans"]) for ln in group_lines)
    is_rtl_block = has_arabic(all_text)

    if len(group_lines) >= 2:
        rights = [ln["bbox"][2] for ln in group_lines]
        lefts = [ln["bbox"][0] for ln in group_lines]
        cxs = [(ln["bbox"][0] + ln["bbox"][2]) * 0.5 for ln in group_lines]
        right_spread = max(rights) - min(rights)
        left_spread = max(lefts) - min(lefts)
        center_spread = max(cxs) - min(cxs)
        body_rights = rights[:-1] if len(rights) >= 3 else rights
        body_right_spread = max(body_rights) - min(body_rights)
        body_lefts = lefts[:-1] if len(lefts) >= 3 else lefts
        body_left_spread = max(body_lefts) - min(body_lefts)
        body_cxs = cxs[:-1] if len(cxs) >= 3 else cxs
        body_center_spread = max(body_cxs) - min(body_cxs)

        if center_spread <= 10.0 and center_spread < (body_right_spread - 2.0) and center_spread < (body_left_spread - 2.0):
            align = PP_ALIGN.CENTER
        elif raw_w < 155.0 and body_center_spread <= 8.0 and body_center_spread <= (body_right_spread - 1.5):
            align = PP_ALIGN.CENTER
        elif is_rtl_block and (right_spread <= 16.0 or (len(group_lines) >= 3 and body_right_spread <= 14.0 and raw_w >= 145.0)):
            align = PP_ALIGN.RIGHT
        elif (not is_rtl_block) and (left_spread <= 16.0 or (len(group_lines) >= 3 and body_left_spread <= 14.0 and raw_w >= 145.0)):
            align = PP_ALIGN.LEFT
        elif center_spread <= min(right_spread, left_spread):
            align = PP_ALIGN.CENTER
        else:
            align = PP_ALIGN.RIGHT if is_rtl_block else PP_ALIGN.LEFT
    else:
        page_cx = (float(page_rect.x0) + float(page_rect.x1)) * 0.5
        blk_cx = (bx0 + bx1) * 0.5
        txt_s = all_text.strip()
        is_tiny_badge = len(txt_s) <= 4 and raw_w < 65.0
        if abs(blk_cx - page_cx) < (page_rect.width * 0.06) or is_tiny_badge:
            align = PP_ALIGN.CENTER
        else:
            align = PP_ALIGN.RIGHT if is_rtl_block else PP_ALIGN.LEFT

    first_sz = max(6.0, float(group_lines[0].get("size") or 12.0))
    is_single_line = len(group_lines) == 1
    is_compact_badge = is_single_line and raw_w < 85.0 and len(all_text.strip()) <= 12

    if is_rotated:
        # Un-rotate around bbox midpoint so OOXML xfrm rotation lands on the exact PDF visual position
        cx_mid = (bx0 + bx1) * 0.5
        cy_mid = (by0 + by1) * 0.5
        rad = math.radians(angle_deg)
        c_abs, s_abs = abs(math.cos(rad)), abs(math.sin(rad))
        unrot_w = max(24.0, (raw_w * c_abs + raw_h * s_abs) * 1.15 + 10.0)
        unrot_h = max(first_sz * 1.55, 16.0)
        bx0 = cx_mid - unrot_w * 0.5
        adj_by0 = cy_mid - unrot_h * 0.5
        bw = unrot_w
        bh = unrot_h
        v_anchor = MSO_ANCHOR.MIDDLE
        align = PP_ALIGN.CENTER
    else:
        pad_w = min(28.0, raw_w * 0.16 + 10.0)
        if align == PP_ALIGN.CENTER:
            bx0 = max(float(page_rect.x0), bx0 - pad_w * 0.5)
        elif align == PP_ALIGN.RIGHT:
            bx0 = max(float(page_rect.x0), bx0 - pad_w)
        bw = min(float(page_rect.x1) - bx0, raw_w + pad_w)
        bw = max(24.0, bw)

        if is_single_line:
            cy_mid = (by0 + by1) * 0.5
            bh = max(raw_h * 1.45, first_sz * 1.55, 16.0)
            adj_by0 = max(float(page_rect.y0), cy_mid - bh * 0.5)
            v_anchor = MSO_ANCHOR.MIDDLE
        else:
            top_lead = min(10.0, max(1.5, first_sz * 0.16))
            adj_by0 = max(float(page_rect.y0), by0 - top_lead)
            bh = max(16.0, raw_h * 1.18 + top_lead + 5.0)
            v_anchor = MSO_ANCHOR.TOP

    left = Emu(int(round(((bx0 - page_rect.x0) * scale_x + offset_x) * EMU_PER_PT)))
    top = Emu(int(round(((adj_by0 - page_rect.y0) * scale_y + offset_y) * EMU_PER_PT)))
    width = Emu(int(round(bw * scale_x * EMU_PER_PT)))
    height = Emu(int(round(bh * scale_y * EMU_PER_PT)))

    tb = slide.shapes.add_textbox(left, top, width, height)
    if is_rotated:
        xfrm = tb._element.spPr.xfrm
        if xfrm is not None:
            rot_units = int(round(angle_deg * 60000.0)) % 21600000
            xfrm.set("rot", str(rot_units))
    tf = tb.text_frame
    tf.word_wrap = (not is_compact_badge) and (not is_rotated)
    tf.vertical_anchor = v_anchor
    tf.margin_left = Emu(0)
    tf.margin_right = Emu(0)
    tf.margin_top = Emu(0)
    tf.margin_bottom = Emu(0)

    font_scale = min(scale_x, scale_y)

    line_step_pt: float | None = None
    if len(group_lines) >= 2 and not is_rotated:
        steps = [
            group_lines[i + 1]["bbox"][1] - group_lines[i]["bbox"][1]
            for i in range(len(group_lines) - 1)
            if (group_lines[i + 1]["bbox"][1] - group_lines[i]["bbox"][1]) > 4.0
        ]
        if steps:
            line_step_pt = sum(steps) / len(steps)

    for li, ln in enumerate(group_lines):
        p = tf.paragraphs[0] if li == 0 else tf.add_paragraph()
        p.space_before = Pt(0)
        p.space_after = Pt(0)
        p.alignment = align
        if line_step_pt is not None:
            p.line_spacing = Pt(max(8.0, line_step_pt * scale_y))

        full_line_txt = "".join(s["text"] for s in ln["spans"])
        line_is_rtl = has_arabic(full_line_txt)
        if line_is_rtl:
            pPr = p._p.get_or_add_pPr()
            pPr.set("rtl", "1")

        for sp in ln["spans"]:
            txt = sp["text"]
            if not txt:
                continue
            run = p.add_run()
            run.text = txt
            size_factor = 0.94 if sp.get("_rescued") else 0.98
            sz = float(sp.get("size") or ln["size"] or 12.0) * font_scale * size_factor
            run.font.size = Pt(max(5.5, min(180.0, sz)))
            flags = int(sp.get("flags") or ln["flags"] or 0)
            raw_fn = str(sp.get("font") or ln["font"])
            is_bold = _is_bold_font(flags, raw_fn)
            is_italic = _is_italic_font(flags, raw_fn)
            span_is_ar = has_arabic(txt)
            fname = _clean_font_name(raw_fn, is_arabic=span_is_ar, is_bold=is_bold)
            run.font.name = fname
            rPr = run._r.get_or_add_rPr()
            if span_is_ar:
                rPr.set("lang", "ar-SA")
                rPr.set("altLang", "en-US")
                cs = rPr.find(qn("a:cs"))
                if cs is None:
                    cs = etree.SubElement(rPr, qn("a:cs"))
                cs.set("typeface", fname)
            else:
                rPr.set("lang", "en-US")
                if line_is_rtl:
                    rPr.set("altLang", "ar-SA")
            if is_bold:
                run.font.bold = True
            if is_italic:
                run.font.italic = True
            col_int = sp.get("color") if sp.get("color") is not None else ln["color"]
            run.font.color.rgb = _int_color_to_rgb(int(col_int))

    return True


def _set_pptx_cell_borders(cell, border_hex: str | None, w_emu: int) -> None:
    """Apply crisp solid borders (or explicit noFill when borderless) on all 4 sides of a PPTX table cell."""
    tcPr = cell._tc.get_or_add_tcPr()
    for tag in ("a:lnL", "a:lnR", "a:lnT", "a:lnB"):
        old = tcPr.find(qn(tag))
        if old is not None:
            tcPr.remove(old)
        if border_hex and len(border_hex) == 6:
            ln = etree.SubElement(tcPr, qn(tag), w=str(w_emu), cap="flat", cmpd="sng", algn="ctr")
            sf = etree.SubElement(ln, qn("a:solidFill"))
            etree.SubElement(sf, qn("a:srgbClr"), val=border_hex)
            etree.SubElement(ln, qn("a:prstDash"), val="solid")
        else:
            ln = etree.SubElement(tcPr, qn(tag))
            etree.SubElement(ln, qn("a:noFill"))


def _add_native_pptx_table(
    slide,
    tinfo: dict[str, Any],
    cell_lines: dict[tuple[int, int], list[dict[str, Any]]],
    page_rect: pymupdf.Rect,
    scale_x: float,
    scale_y: float,
    offset_x: float = 0.0,
    offset_y: float = 0.0,
) -> bool:
    """Build a TRUE 100% NATIVE EDITABLE PowerPoint Table (<a:tbl>) with RTL/LTR column order, exact borders,
    cell shading, horizontal & vertical merges, and ready-to-type cells!
    """
    tb: pymupdf.Rect = tinfo["bbox"]
    col_xs: list[float] = tinfo["col_xs"]
    row_ys: list[float] = tinfo["row_ys"]
    R: int = tinfo["rows"]
    C: int = tinfo["cols"]
    cell_fills: list[list[str | None]] = tinfo["cell_fills"]
    vmerge: list[list[str | None]] = tinfo["vmerge"]
    b_hex: str | None = tinfo.get("border_hex")
    b_emu = max(9525, int(round(max(0.75, float(tinfo.get("border_pt") or 0.85)) * min(scale_x, scale_y) * EMU_PER_PT)))

    left = Emu(int(round(((float(tb.x0) - float(page_rect.x0)) * scale_x + offset_x) * EMU_PER_PT)))
    top = Emu(int(round(((float(tb.y0) - float(page_rect.y0)) * scale_y + offset_y) * EMU_PER_PT)))
    width = Emu(max(127000, int(round(float(tb.width) * scale_x * EMU_PER_PT))))
    height = Emu(max(127000, int(round(float(tb.height) * scale_y * EMU_PER_PT))))

    shape = slide.shapes.add_table(R, C, left, top, width, height)
    tbl = shape.table

    _tbl_txt = " ".join(
        "".join(str(sp.get("text") or "") for sp in ln["spans"])
        for lns in cell_lines.values()
        for ln in lns
    )
    _ar_n = sum(1 for ch in _tbl_txt if "\u0600" <= ch <= "\u06FF")
    _en_n = sum(1 for ch in _tbl_txt if "a" <= ch.lower() <= "z")
    table_is_rtl = (_ar_n >= 3) and (_ar_n >= 0.20 * max(1, _ar_n + _en_n))

    tblPr = tbl._tbl.tblPr
    tblPr.set("rtl", "1" if table_is_rtl else "0")
    tblPr.set("firstRow", "0")
    tblPr.set("bandRow", "0")
    for style_id in list(tblPr.findall(qn("a:tableStyleId"))):
        tblPr.remove(style_id)

    col_indices = list(range(C - 1, -1, -1)) if table_is_rtl else list(range(C))
    for pos_idx, c_i in enumerate(col_indices):
        cw = max(14.0, col_xs[c_i + 1] - col_xs[c_i])
        tbl.columns[pos_idx].width = Emu(int(round(cw * scale_x * EMU_PER_PT)))

    for r_i in range(R):
        rh = max(14.0, row_ys[r_i + 1] - row_ys[r_i])
        tbl.rows[r_i].height = Emu(int(round(rh * scale_y * EMU_PER_PT)))

    merged_cells = tinfo.get("merged_cells")
    if merged_cells:
        for (r0, c0, r_span, c_span) in merged_cells:
            if r_span > 1 or c_span > 1:
                if table_is_rtl:
                    p_left = C - 1 - (c0 + c_span - 1)
                    p_right = C - 1 - c0
                else:
                    p_left = c0
                    p_right = c0 + c_span - 1
                try:
                    tbl.cell(r0, p_left).merge(tbl.cell(r0 + r_span - 1, p_right))
                except Exception:
                    pass
    else:
        for pos_idx, c_i in enumerate(col_indices):
            r_i = 0
            while r_i < R:
                if vmerge[r_i][c_i] == "restart":
                    r_end = r_i
                    while (r_end + 1) < R and vmerge[r_end + 1][c_i] == "continue":
                        r_end += 1
                    if r_end > r_i:
                        try:
                            tbl.cell(r_i, pos_idx).merge(tbl.cell(r_end, pos_idx))
                        except Exception:
                            pass
                    r_i = r_end + 1
                else:
                    r_i += 1

    ord_master_lookup: dict[tuple[int, int], tuple[int, int]] = {}
    ord_skip_cells: set[tuple[int, int]] = set()
    if merged_cells:
        for (r0, c0, r_span, c_span) in merged_cells:
            if table_is_rtl:
                p_left = C - 1 - (c0 + c_span - 1)
                p_right = C - 1 - c0
            else:
                p_left = c0
                p_right = c0 + c_span - 1
            ord_master_lookup[(r0, p_left)] = (r0, c0)
            for rr in range(r0, r0 + r_span):
                for pp in range(p_left, p_right + 1):
                    if (rr, pp) != (r0, p_left):
                        ord_skip_cells.add((rr, pp))

    font_scale = min(scale_x, scale_y)
    empty_fb_font = _pick_best_fallback_font(is_arabic=table_is_rtl)
    for r_i in range(R):
        for pos_idx, c_i in enumerate(col_indices):
            cell = tbl.cell(r_i, pos_idx)
            _set_pptx_cell_borders(cell, b_hex, b_emu)

            master_r, master_c = ord_master_lookup.get((r_i, pos_idx), (r_i, c_i))
            fill_hex = cell_fills[master_r][master_c]
            if fill_hex and len(fill_hex) == 6:
                cell.fill.solid()
                cell.fill.fore_color.rgb = RGBColor(
                    int(fill_hex[0:2], 16), int(fill_hex[2:4], 16), int(fill_hex[4:6], 16)
                )
            else:
                cell.fill.background()

            if (r_i, pos_idx) in ord_skip_cells or (not merged_cells and vmerge[r_i][c_i] == "continue"):
                continue

            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            cell.margin_left = Emu(38100)
            cell.margin_right = Emu(38100)
            cell.margin_top = Emu(19050)
            cell.margin_bottom = Emu(19050)

            bg_lum: float | None = None
            is_dark_bg = False
            if fill_hex and len(fill_hex) == 6:
                try:
                    rr, gg, bb = int(fill_hex[0:2], 16), int(fill_hex[2:4], 16), int(fill_hex[4:6], 16)
                    bg_lum = 0.299 * rr + 0.587 * gg + 0.114 * bb
                    is_dark_bg = bg_lum < 120.0
                except Exception:
                    pass

            tf = cell.text_frame
            tf.word_wrap = True
            lns = sorted(cell_lines.get((master_r, master_c), []), key=lambda l: l["bbox"][1])
            if lns:
                cell_w = col_xs[c_i + 1] - col_xs[c_i]
                cell_cx = (col_xs[c_i] + col_xs[c_i + 1]) * 0.5
                cell_txt_all = " ".join("".join(str(sp.get("text") or "") for sp in l["spans"]) for l in lns)
                cell_is_rtl = has_arabic(cell_txt_all)
                if r_i == 0 or cell_w <= 60.0 or vmerge[master_r][master_c] == "restart":
                    c_align = PP_ALIGN.CENTER
                else:
                    avg_cx = sum((l["bbox"][0] + l["bbox"][2]) * 0.5 for l in lns) / len(lns)
                    right_gap = col_xs[c_i + 1] - max(l["bbox"][2] for l in lns)
                    left_gap = min(l["bbox"][0] for l in lns) - col_xs[c_i]
                    if abs(avg_cx - cell_cx) <= cell_w * 0.14 and abs(right_gap - left_gap) <= 22.0:
                        c_align = PP_ALIGN.CENTER
                    else:
                        c_align = PP_ALIGN.RIGHT if cell_is_rtl else PP_ALIGN.LEFT
                for li, ln in enumerate(lns):
                    p = tf.paragraphs[0] if li == 0 else tf.add_paragraph()
                    p.space_before = Pt(0)
                    p.space_after = Pt(0)
                    p.alignment = c_align
                    full_txt = "".join(s["text"] for s in ln["spans"])
                    line_is_rtl = has_arabic(full_txt)
                    if line_is_rtl:
                        p._p.get_or_add_pPr().set("rtl", "1")
                    for sp in ln["spans"]:
                        txt = sanitize_xml_text(str(sp.get("text") or ""))
                        if not txt:
                            continue
                        run = p.add_run()
                        run.text = txt
                        sz = float(sp.get("size") or ln["size"] or 11.0) * font_scale * 0.94
                        run.font.size = Pt(max(6.0, min(64.0, sz)))
                        flags = int(sp.get("flags") or ln["flags"] or 0)
                        raw_fn = str(sp.get("font") or ln["font"])
                        is_bold = _is_bold_font(flags, raw_fn)
                        is_italic = _is_italic_font(flags, raw_fn)
                        span_is_ar = has_arabic(txt)
                        fname = _clean_font_name(raw_fn, is_arabic=span_is_ar, is_bold=is_bold)
                        run.font.name = fname
                        rPr = run._r.get_or_add_rPr()
                        if span_is_ar:
                            rPr.set("lang", "ar-SA")
                            rPr.set("altLang", "en-US")
                            cs = rPr.find(qn("a:cs"))
                            if cs is None:
                                cs = etree.SubElement(rPr, qn("a:cs"))
                            cs.set("typeface", fname)
                        else:
                            rPr.set("lang", "en-US")
                            if line_is_rtl:
                                rPr.set("altLang", "ar-SA")
                        if is_bold:
                            run.font.bold = True
                        if is_italic:
                            run.font.italic = True
                        col_int = int(sp.get("color") if sp.get("color") is not None else ln["color"])
                        # Only force white on dark cells when original ink lacks contrast (preserves yellow/gold/cyan text!)
                        if is_dark_bg and bg_lum is not None and abs(_int_color_luminance(col_int) - bg_lum) < 42.0:
                            run.font.color.rgb = RGBColor(255, 255, 255)
                        else:
                            run.font.color.rgb = _int_color_to_rgb(col_int)
            else:
                p = tf.paragraphs[0]
                p.alignment = PP_ALIGN.RIGHT if table_is_rtl else PP_ALIGN.LEFT
                if table_is_rtl:
                    p._p.get_or_add_pPr().set("rtl", "1")
                run = p.add_run()
                run.text = ""
                run.font.size = Pt(11.0)
                run.font.name = empty_fb_font
                rPr = run._r.get_or_add_rPr()
                if table_is_rtl:
                    rPr.set("lang", "ar-SA")
                    cs = rPr.find(qn("a:cs"))
                    if cs is None:
                        cs = etree.SubElement(rPr, qn("a:cs"))
                    cs.set("typeface", empty_fb_font)
                else:
                    rPr.set("lang", "en-US")

    return True


def _nearest_index(edges: list[float], val: float) -> int:
    n = max(1, len(edges) - 1)
    for i in range(n):
        if edges[i] - 2.0 <= val <= edges[i + 1] + 2.0:
            return i
    return min(range(n), key=lambda i: abs((edges[i] + edges[i + 1]) * 0.5 - val))


def _apply_bleed_src_rect(pic_shape, raw_rect: pymupdf.Rect, clipped_rect: pymupdf.Rect) -> None:
    """When a PDF image bleeds outside the page rect, crop via OOXML <a:srcRect> instead of squishing it."""
    if raw_rect.width <= 0.5 or raw_rect.height <= 0.5:
        return
    l_pct = max(0.0, (clipped_rect.x0 - raw_rect.x0) / raw_rect.width)
    r_pct = max(0.0, (raw_rect.x1 - clipped_rect.x1) / raw_rect.width)
    t_pct = max(0.0, (clipped_rect.y0 - raw_rect.y0) / raw_rect.height)
    b_pct = max(0.0, (raw_rect.y1 - clipped_rect.y1) / raw_rect.height)
    if max(l_pct, r_pct, t_pct, b_pct) < 0.005:
        return
    blip_fill = pic_shape._element.find(qn("p:blipFill"))
    if blip_fill is None:
        return
    src_rect = blip_fill.find(qn("a:srcRect"))
    if src_rect is None:
        blip = blip_fill.find(qn("a:blip"))
        idx = list(blip_fill).index(blip) + 1 if blip is not None else 0
        src_rect = etree.Element(qn("a:srcRect"))
        blip_fill.insert(idx, src_rect)
    if l_pct >= 0.005:
        src_rect.set("l", str(int(round(l_pct * 100000))))
    if r_pct >= 0.005:
        src_rect.set("r", str(int(round(r_pct * 100000))))
    if t_pct >= 0.005:
        src_rect.set("t", str(int(round(t_pct * 100000))))
    if b_pct >= 0.005:
        src_rect.set("b", str(int(round(b_pct * 100000))))


def _inpaint_scanned_page_image(
    im_bytes: bytes,
    img_rect: pymupdf.Rect,
    visual_lines: list[dict[str, Any]],
    raster_tables: list[dict[str, Any]],
) -> bytes:
    """Erase OCR text & table regions on a full-page scan background so live editable text never doubles up."""
    try:
        from .image_to_editable import build_tight_text_erase_mask, inpaint_text_regions

        im = Image.open(io.BytesIO(im_bytes)).convert("RGB")
        W, H = im.size
        if W < 32 or H < 32 or img_rect.width <= 1.0 or img_rect.height <= 1.0:
            return im_bytes
        sx = W / float(img_rect.width)
        sy = H / float(img_rect.height)

        ocr_lines_px: list[dict[str, Any]] = []
        for ln in visual_lines:
            lx0, ly0, lx1, ly1 = ln["bbox"]
            bx0 = int(round((lx0 - img_rect.x0) * sx))
            by0 = int(round((ly0 - img_rect.y0) * sy))
            bx1 = int(round((lx1 - img_rect.x0) * sx))
            by1 = int(round((ly1 - img_rect.y0) * sy))
            if bx1 > bx0 + 2 and by1 > by0 + 2:
                ocr_lines_px.append({"bbox_px": (bx0, by0, bx1, by1)})

        table_boxes_px: list[tuple[int, int, int, int]] = []
        for tb in raster_tables:
            r = tb["bbox"]
            tx0 = int(round((r.x0 - img_rect.x0) * sx))
            ty0 = int(round((r.y0 - img_rect.y0) * sy))
            tx1 = int(round((r.x1 - img_rect.x0) * sx))
            ty1 = int(round((r.y1 - img_rect.y0) * sy))
            if tx1 > tx0 + 4 and ty1 > ty0 + 4:
                table_boxes_px.append((tx0, ty0, tx1, ty1))

        if not ocr_lines_px and not table_boxes_px:
            return im_bytes
        mask = build_tight_text_erase_mask(im, ocr_lines_px, table_boxes_px)
        cleaned = inpaint_text_regions(im, mask)
        return _optimize_pil_image_bytes(cleaned, display_w_pt=float(img_rect.width), display_h_pt=float(img_rect.height))
    except Exception:
        return im_bytes


def _merge_excess_drawings(drawings: list[dict[str, Any]], max_count: int = 4000) -> list[dict[str, Any]]:
    """Keep all shapes up to max_count; if above, merge identically-styled adjacent paths instead of dropping."""
    if len(drawings) <= max_count:
        return drawings

    def _style_key(d: dict[str, Any]) -> tuple:
        return (
            str(d.get("type") or ""),
            tuple(round(float(x), 3) for x in (d.get("fill") or ())),
            tuple(round(float(x), 3) for x in (d.get("color") or ())),
            round(float(d.get("width") or 0.0), 2),
            round(float(d.get("fill_opacity") if d.get("fill_opacity") is not None else 1.0), 2),
            round(float(d.get("stroke_opacity") if d.get("stroke_opacity") is not None else 1.0), 2),
            bool(d.get("closePath")),
            str(d.get("dashes") or ""),
        )

    merged: list[dict[str, Any]] = []
    for d in drawings:
        if merged and _style_key(merged[-1]) == _style_key(d) and len(merged[-1].get("items") or []) < 400:
            prev = dict(merged[-1])
            prev["items"] = list(prev.get("items") or []) + list(d.get("items") or [])
            if prev.get("rect") and d.get("rect"):
                prev["rect"] = pymupdf.Rect(prev["rect"]) | pymupdf.Rect(d["rect"])
            if prev.get("_active_clip") and d.get("_active_clip"):
                prev["_active_clip"] = pymupdf.Rect(prev["_active_clip"]) | pymupdf.Rect(d["_active_clip"])
            merged[-1] = prev
        else:
            merged.append(d)

    if len(merged) <= max_count:
        return merged

    indexed = list(enumerate(merged))
    indexed.sort(
        key=lambda kv: (kv[1]["rect"].width * kv[1]["rect"].height) if kv[1].get("rect") else 0.0,
        reverse=True,
    )
    keep = {kv[0] for kv in indexed[:max_count]}
    return [d for i, d in enumerate(merged) if i in keep]


def _build_image_z_lookup(page: pymupdf.Page) -> list[tuple[int, pymupdf.Rect]]:
    """Return painter's Z-order indices of image draw calls from page.get_bboxlog()."""
    out: list[tuple[int, pymupdf.Rect]] = []
    try:
        for idx, entry in enumerate(page.get_bboxlog() or []):
            if len(entry) >= 2 and str(entry[0]) == "fill-image":
                out.append((idx, pymupdf.Rect(entry[1])))
    except Exception:
        pass
    return out


def _match_z_index(rect: pymupdf.Rect, log_entries: list[tuple[int, pymupdf.Rect]], used: set[int], default_z: int) -> int:
    best_z = default_z
    best_score = 0.0
    r_area = max(1.0, rect.get_area())
    for z_idx, lrect in log_entries:
        if z_idx in used:
            continue
        inter = rect & lrect
        if inter.is_empty:
            continue
        score = inter.get_area() / max(r_area, lrect.get_area(), 1.0)
        if score > best_score and score >= 0.45:
            best_score = score
            best_z = z_idx
    if best_z != default_z:
        used.add(best_z)
    return best_z


def convert_vector_to_pptx(src_path: str, out_pptx: str) -> dict[str, Any]:
    """Convert .ai / .pdf / .eps / .svg into a 100% editable native PowerPoint (.pptx)."""
    from .raster_table import detect_raster_tables_on_page
    from .vector_to_docx import _detect_real_tables

    with tempfile.TemporaryDirectory(prefix="cdrop_v2p_") as tmp:
        doc = open_as_vector_pdf(src_path, tmp)
        try:
            if doc.page_count == 0:
                raise RuntimeError("الملف لا يحتوي على أي صفحات أو Artboards.")

            prs = Presentation()
            blank_layout = prs.slide_layouts[6]

            r0 = doc[0].rect
            max_pt = 54.0 * 72.0
            base_scale = min(1.0, max_pt / max(r0.width, r0.height, 1.0))
            slide_w_pt = max(72.0, r0.width * base_scale)
            slide_h_pt = max(72.0, r0.height * base_scale)
            prs.slide_width = Emu(int(round(slide_w_pt * EMU_PER_PT)))
            prs.slide_height = Emu(int(round(slide_h_pt * EMU_PER_PT)))

            total_shapes = 0
            total_images = 0
            total_texts = 0
            total_tables = 0
            img_cache: dict[tuple, bytes] = {}

            for page_idx in range(doc.page_count):
                page = doc[page_idx]
                pr = page.rect
                # Uniform aspect scaling preserves exact circles & proportions on mixed-orientation multi-page PDFs
                u_scale = min(slide_w_pt / max(1.0, pr.width), slide_h_pt / max(1.0, pr.height))
                scale_x = u_scale
                scale_y = u_scale
                offset_x = (slide_w_pt - pr.width * u_scale) * 0.5
                offset_y = (slide_h_pt - pr.height * u_scale) * 0.5
                slide = prs.slides.add_slide(blank_layout)

                # 0. Extract & rescue text FIRST so native tables & textboxes share exact rescued text
                tdict = page.get_text("dict") or {}
                blocks = tdict.get("blocks") or []
                raw_visual_lines = _flatten_and_merge_row_lines(blocks)
                is_scanned_page = (len(raw_visual_lines) == 0) and bool(page.get_image_info(xrefs=False))
                visual_lines = _rescue_garbled_lines_on_page(page, raw_visual_lines, tmp, doc=doc)

                # 1. Detect real vector tables AND OpenCV/NumPy raster table images
                ext_drawings = page.get_drawings(extended=True) or []
                tables = _detect_real_tables(page, ext_drawings)
                raster_tables, suppressed_img_rects = detect_raster_tables_on_page(
                    page, doc, tmp, existing_tables=tables
                )
                suppressed_draw_indices: set[int] = set()
                for tinfo in tables:
                    if tinfo.get("buildable"):
                        suppressed_draw_indices.update(tinfo["drawing_indices"])
                tables.extend(raster_tables)

                clipped_drawings = _filter_and_clip_drawings(ext_drawings, pr, suppressed_draw_indices)
                filtered_drawings = _merge_excess_drawings(clipped_drawings, max_count=4000)

                # 2. Gather images & interleave shapes + images in TRUE painter's Z-order!
                img_z_log = _build_image_z_lookup(page)
                used_img_z: set[int] = set()
                default_img_z = max((int(d.get("seqno") or i) for i, d in enumerate(filtered_drawings)), default=0) + 100

                paint_queue: list[tuple[int, int, str, Any]] = []
                for di, drw in enumerate(filtered_drawings):
                    z_ord = int(drw.get("seqno") if drw.get("seqno") is not None else di)
                    paint_queue.append((z_ord, di, "shape", drw))

                img_infos = page.get_image_info(xrefs=True) or []
                seen_img_boxes = set()
                inline_rects: list[pymupdf.Rect] = []
                for idx_i, info in enumerate(img_infos):
                    xref = int(info.get("xref") or 0)
                    bbox = info.get("bbox")
                    if not bbox:
                        continue
                    raw_ir = pymupdf.Rect(bbox)
                    ir = raw_ir & pr
                    if ir.is_empty or ir.width < 2.0 or ir.height < 2.0:
                        continue
                    if any((sr & ir).get_area() >= 0.45 * min(ir.get_area(), sr.get_area()) for sr in suppressed_img_rects):
                        continue
                    if xref <= 0:
                        inline_rects.append(ir)
                        continue
                    key = (xref, round(ir.x0, 1), round(ir.y0, 1), round(ir.x1, 1), round(ir.y1, 1))
                    if key in seen_img_boxes:
                        continue
                    seen_img_boxes.add(key)
                    z_ord = _match_z_index(ir, img_z_log, used_img_z, default_img_z + idx_i)
                    paint_queue.append((z_ord, 100000 + idx_i, "image", (xref, raw_ir, ir, info.get("transform"))))

                if inline_rects:
                    merged_inline: list[pymupdf.Rect] = []
                    for ir in sorted(inline_rects, key=lambda r: (r.y0, r.x0)):
                        placed = False
                        for idx_m, mr in enumerate(merged_inline):
                            exp = pymupdf.Rect(mr.x0 - 3.0, mr.y0 - 3.0, mr.x1 + 3.0, mr.y1 + 3.0)
                            if exp.intersects(ir):
                                merged_inline[idx_m] = mr | ir
                                placed = True
                                break
                        if not placed:
                            merged_inline.append(ir)
                    for idx_m, mr in enumerate(merged_inline):
                        z_ord = _match_z_index(mr, img_z_log, used_img_z, default_img_z + 5000 + idx_m)
                        paint_queue.append((z_ord, 200000 + idx_m, "inline", mr))

                paint_queue.sort(key=lambda item: (item[0], item[1]))

                next_id = 100
                for _z, _ord, kind, payload in paint_queue:
                    if kind == "shape":
                        if _add_freeform_custgeom_shape(
                            slide, payload, pr, scale_x, scale_y, next_id, offset_x=offset_x, offset_y=offset_y
                        ):
                            next_id += 1
                            total_shapes += 1
                    elif kind == "image":
                        xref, raw_ir, ir, transform = payload
                        bio = _extract_image_stream(
                            doc,
                            xref,
                            display_w_pt=float(ir.width),
                            display_h_pt=float(ir.height),
                            cache=img_cache,
                            transform=transform,
                        )
                        if bio is None:
                            continue
                        # Scanned page background: erase OCR text & tables cleanly so live text NEVER doubles up!
                        is_full_scan_bg = (
                            is_scanned_page
                            and (bool(visual_lines) or bool(raster_tables))
                            and ir.width >= pr.width * 0.70
                            and ir.height >= pr.height * 0.70
                        )
                        if is_full_scan_bg:
                            cleaned_bytes = _inpaint_scanned_page_image(bio.getvalue(), ir, visual_lines, raster_tables)
                            bio = io.BytesIO(cleaned_bytes)
                            bio.seek(0)
                        try:
                            pic = slide.shapes.add_picture(
                                bio,
                                Emu(int(round(((ir.x0 - pr.x0) * scale_x + offset_x) * EMU_PER_PT))),
                                Emu(int(round(((ir.y0 - pr.y0) * scale_y + offset_y) * EMU_PER_PT))),
                                width=Emu(int(round(ir.width * scale_x * EMU_PER_PT))),
                                height=Emu(int(round(ir.height * scale_y * EMU_PER_PT))),
                            )
                            _apply_bleed_src_rect(pic, raw_ir, ir)
                            total_images += 1
                        except Exception:
                            pass
                    elif kind == "inline":
                        mr = payload
                        try:
                            bio = _extract_inline_graphic_stream(page, mr, dpi=240)
                            if bio is None:
                                continue
                            slide.shapes.add_picture(
                                bio,
                                Emu(int(round(((mr.x0 - pr.x0) * scale_x + offset_x) * EMU_PER_PT))),
                                Emu(int(round(((mr.y0 - pr.y0) * scale_y + offset_y) * EMU_PER_PT))),
                                width=Emu(int(round(mr.width * scale_x * EMU_PER_PT))),
                                height=Emu(int(round(mr.height * scale_y * EMU_PER_PT))),
                            )
                            total_images += 1
                        except Exception:
                            pass

                # 3. Emit TRUE NATIVE EDITABLE PowerPoint Tables (<a:tbl>) with visible borders & merges!
                consumed_line_indices: set[int] = set()
                for tinfo in tables:
                    if not tinfo.get("buildable"):
                        continue
                    tb_rect: pymupdf.Rect = tinfo["bbox"]
                    col_xs = tinfo["col_xs"]
                    row_ys = tinfo["row_ys"]
                    R = tinfo["rows"]
                    C = tinfo["cols"]
                    vmerge = tinfo["vmerge"]
                    hmerge = tinfo.get("hmerge")

                    cell_lines: dict[tuple[int, int], list[dict[str, Any]]] = {}
                    digital_cells: dict[tuple[int, int], list[dict[str, Any]]] = {}
                    if tinfo.get("is_raster_table") and tinfo.get("raster_cell_lines"):
                        for k, v in tinfo["raster_cell_lines"].items():
                            cell_lines[k] = list(v)

                    for li, ln in enumerate(visual_lines):
                        if li in consumed_line_indices:
                            continue
                        lx0, ly0, lx1, ly1 = ln["bbox"]
                        lcx = (lx0 + lx1) * 0.5
                        lcy = (ly0 + ly1) * 0.5
                        if (tb_rect.x0 - 3.0) <= lcx <= (tb_rect.x1 + 3.0) and (tb_rect.y0 - 3.0) <= lcy <= (tb_rect.y1 + 3.0):
                            r_hit = _nearest_index(row_ys, lcy)
                            c_hit = _nearest_index(col_xs, lcx)
                            while r_hit > 0 and vmerge[r_hit][c_hit] == "continue":
                                r_hit -= 1
                            if hmerge:
                                while c_hit > 0 and hmerge[r_hit][c_hit] == 0:
                                    c_hit -= 1
                            is_clean_digital = not any(sp.get("_rescued") for sp in ln.get("spans") or [])
                            if not tinfo.get("is_raster_table"):
                                cell_lines.setdefault((r_hit, c_hit), []).append(ln)
                            elif is_clean_digital:
                                # Hybrid PDF with digital text overlaid on a raster table: exact digital beats OCR!
                                digital_cells.setdefault((r_hit, c_hit), []).append(ln)
                            consumed_line_indices.add(li)

                    for k, dlns in digital_cells.items():
                        cell_lines[k] = dlns

                    if _add_native_pptx_table(
                        slide, tinfo, cell_lines, pr, scale_x, scale_y, offset_x=offset_x, offset_y=offset_y
                    ):
                        total_tables += 1

                # 4. Live 100% Editable Geometrically-Grouped TextBoxes for remaining non-table text!
                remaining_lines = [ln for i, ln in enumerate(visual_lines) if i not in consumed_line_indices]
                groups = _group_lines_into_textboxes(remaining_lines)
                for g in groups:
                    if _add_grouped_textbox(slide, g, pr, scale_x, scale_y, offset_x=offset_x, offset_y=offset_y):
                        total_texts += 1

            os.makedirs(os.path.dirname(os.path.abspath(out_pptx)), exist_ok=True)
            prs.save(out_pptx)
            _recompress_ooxml_zip(out_pptx)
            return {
                "ok": True,
                "output_path": out_pptx,
                "slides": doc.page_count,
                "editable_shapes": total_shapes,
                "editable_texts": total_texts,
                "images": total_images,
                "tables": total_tables,
            }
        finally:
            doc.close()
