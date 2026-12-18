"""Media, Compression, and Ultra-Fast AI Background Removal tools for CIPHER Drop."""

from __future__ import annotations

import glob
import io
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from typing import Any

import numpy as np
import pymupdf
from docx import Document as DocxDocument
from docx.enum.section import WD_ORIENT
from docx.shared import Inches
from PIL import Image, ImageCms, ImageOps
from pptx import Presentation
from pptx.util import Emu


_REMBG_ISNET_SESS = None


def _has_transparency(im: Image.Image) -> bool:
    return ("A" in im.getbands()) or (im.mode == "P" and "transparency" in im.info)


def _to_srgb_image(im: Image.Image, keep_alpha: bool = True) -> tuple[Image.Image, bytes | None]:
    """Convert PIL image to sRGB/RGBA using embedded ICC profile when present, preserving ICC bytes."""
    icc = im.info.get("icc_profile")
    has_a = _has_transparency(im)
    if im.mode == "CMYK":
        try:
            if icc:
                src_prof = ImageCms.ImageCmsProfile(io.BytesIO(icc))
                dst_prof = ImageCms.createProfile("sRGB")
                im = ImageCms.profileToProfile(im, src_prof, dst_prof, outputMode="RGB")
                icc = ImageCms.ImageCmsProfile(dst_prof).tobytes()
            else:
                im = im.convert("RGB")
        except Exception:
            im = im.convert("RGB")
        return im, icc

    if keep_alpha and has_a:
        return im.convert("RGBA"), icc
    if has_a:
        rgba = im.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.split()[3])
        return bg, icc
    return im.convert("RGB"), icc


def _extract_valid_dpi(im: Image.Image, default_dpi: float = 150.0) -> tuple[float, float]:
    raw_dpi = im.info.get("dpi")
    if isinstance(raw_dpi, (tuple, list)) and len(raw_dpi) >= 2:
        try:
            dx, dy = float(raw_dpi[0]), float(raw_dpi[1])
            if 50.0 <= dx <= 1200.0 and 50.0 <= dy <= 1200.0:
                return dx, dy
        except Exception:
            pass
    return default_dpi, default_dpi


def _save_kwargs(icc: bytes | None, dpi: tuple[float, float] | None) -> dict[str, Any]:
    kw: dict[str, Any] = {}
    if icc:
        kw["icc_profile"] = icc
    if dpi:
        kw["dpi"] = dpi
    return kw


def convert_image_format(src_path: str, out_path: str, target_fmt: str, quality: int = 92) -> dict[str, Any]:
    """Convert any image to PNG / JPG / WEBP / BMP / TIFF / ICO / PDF / PPTX / DOCX with full color/alpha/DPI fidelity."""
    fmt = target_fmt.lower().lstrip(".")
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)

    with Image.open(src_path) as raw_im:
        im = ImageOps.exif_transpose(raw_im)
        dpi = _extract_valid_dpi(raw_im, default_dpi=150.0)
        w, h = im.size

        if fmt in ("jpg", "jpeg"):
            rgb, icc = _to_srgb_image(im, keep_alpha=False)
            rgb.save(out_path, format="JPEG", quality=quality, optimize=True, **_save_kwargs(icc, dpi))
        elif fmt == "png":
            out_im, icc = _to_srgb_image(im, keep_alpha=True)
            out_im.save(out_path, format="PNG", optimize=True, **_save_kwargs(icc, dpi))
        elif fmt == "webp":
            out_im, icc = _to_srgb_image(im, keep_alpha=True)
            out_im.save(out_path, format="WEBP", quality=quality, **_save_kwargs(icc, None))
        elif fmt == "ico":
            rgba, _icc = _to_srgb_image(im, keep_alpha=True)
            rgba = rgba.convert("RGBA")
            # Pad non-square images centered on transparent square canvas so icons never stretch!
            side = max(rgba.width, rgba.height, 256)
            canvas = Image.new("RGBA", (side, side), (0, 0, 0, 0))
            canvas.paste(rgba, ((side - rgba.width) // 2, (side - rgba.height) // 2), rgba)
            canvas.save(
                out_path,
                format="ICO",
                sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)],
            )
        elif fmt == "pdf":
            # Composite transparency over white paper (never solid black!) and keep physical DPI accurate
            rgb, icc = _to_srgb_image(im, keep_alpha=False)
            res_dpi = max(72.0, min(600.0, float(dpi[0])))
            rgb.save(out_path, format="PDF", resolution=res_dpi)
        elif fmt == "pptx":
            out_im, _icc = _to_srgb_image(im, keep_alpha=True)
            buf = io.BytesIO()
            out_im.save(buf, format="PNG", optimize=True)
            buf.seek(0)
            prs = Presentation()
            res_dpi = max(72.0, min(600.0, float(dpi[0])))
            raw_w_pt = max(1.0, w * 72.0 / res_dpi)
            raw_h_pt = max(1.0, h * 72.0 / res_dpi)
            # Uniform proportional scaling (never distorts aspect ratio!)
            max_pt = 1440.0
            min_pt = 144.0
            sc = 1.0
            if max(raw_w_pt, raw_h_pt) > max_pt:
                sc = max_pt / max(raw_w_pt, raw_h_pt)
            elif max(raw_w_pt, raw_h_pt) < min_pt:
                sc = min_pt / max(raw_w_pt, raw_h_pt)
            w_pt = max(72.0, raw_w_pt * sc)
            h_pt = max(72.0, raw_h_pt * sc)
            prs.slide_width = Emu(int(round(w_pt * 12700)))
            prs.slide_height = Emu(int(round(h_pt * 12700)))
            slide = prs.slides.add_slide(prs.slide_layouts[6])
            slide.shapes.add_picture(buf, Emu(0), Emu(0), width=prs.slide_width, height=prs.slide_height)
            prs.save(out_path)
        elif fmt == "docx":
            out_im, _icc = _to_srgb_image(im, keep_alpha=True)
            buf = io.BytesIO()
            out_im.save(buf, format="PNG", optimize=True)
            buf.seek(0)
            doc = DocxDocument()
            sec = doc.sections[0]
            if w > h:
                sec.orientation = WD_ORIENT.LANDSCAPE
                sec.page_width, sec.page_height = sec.page_height, sec.page_width
            avail_w = max(2.0, (sec.page_width - sec.left_margin - sec.right_margin) / 914400.0)
            avail_h = max(2.0, (sec.page_height - sec.top_margin - sec.bottom_margin) / 914400.0)
            res_dpi = max(72.0, min(600.0, float(dpi[0])))
            nat_w = w / res_dpi
            nat_h = h / res_dpi
            fit_sc = min(1.0, avail_w / max(0.1, nat_w), avail_h / max(0.1, nat_h))
            doc.add_picture(buf, width=Inches(nat_w * fit_sc))
            doc.save(out_path)
        else:
            out_im, icc = _to_srgb_image(im, keep_alpha=(fmt not in ("bmp",)))
            out_im.save(out_path, **_save_kwargs(icc, dpi))

    return {"ok": True, "output_path": out_path, "width": w, "height": h}


def render_pdf_to_image(
    pdf_path: str,
    out_path: str,
    target_fmt: str = "png",
    dpi: int = 200,
    all_pages: bool = True,
) -> dict[str, Any]:
    """Render a vector/PDF/Office file to crisp high-res PNG/JPG/WEBP/ICO (supports all pages cleanly!)."""
    fmt = target_fmt.lower().lstrip(".")
    doc = pymupdf.open(pdf_path)
    try:
        if doc.is_encrypted:
            doc.authenticate("")
        n_pages = doc.page_count
        if n_pages == 0:
            raise RuntimeError("ملف PDF فارغ ولا يحتوي على صفحات.")

        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        out_paths: list[str] = []

        def _render_one(page: pymupdf.Page, dst: str) -> tuple[int, int]:
            pr = page.rect
            max_side_pt = max(1.0, float(pr.width), float(pr.height))
            # Guard against OOM on huge billboard artboards while keeping standard pages crisp
            eff_dpi = min(float(dpi), 5200.0 * 72.0 / max_side_pt)
            eff_dpi = max(36.0, eff_dpi)
            pix = page.get_pixmap(dpi=int(round(eff_dpi)), alpha=False)
            im = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
            dpi_pair = (eff_dpi, eff_dpi)
            if fmt in ("jpg", "jpeg"):
                im.save(dst, format="JPEG", quality=92, optimize=True, dpi=dpi_pair)
            elif fmt == "webp":
                im.save(dst, format="WEBP", quality=92)
            elif fmt == "ico":
                rgba = im.convert("RGBA")
                side = max(rgba.width, rgba.height, 256)
                canvas = Image.new("RGBA", (side, side), (0, 0, 0, 0))
                canvas.paste(rgba, ((side - rgba.width) // 2, (side - rgba.height) // 2), rgba)
                canvas.save(dst, format="ICO", sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)])
            else:
                im.save(dst, format="PNG", optimize=True, dpi=dpi_pair)
            return pix.width, pix.height

        if n_pages == 1 or not all_pages:
            w, h = _render_one(doc[0], out_path)
            return {
                "ok": True,
                "output_path": out_path,
                "output_paths": [out_path],
                "width": w,
                "height": h,
                "pages": n_pages,
            }

        # Multi-page export: save page 1 at out_path AND pages 2..N neatly next to it (or sibling folder)
        # Keep page 1 at `out_path` so single-path callers & tests never break, while exporting every page!
        stem, ext = os.path.splitext(out_path)
        w0, h0 = _render_one(doc[0], out_path)
        out_paths.append(out_path)
        for pi in range(1, n_pages):
            p_dst = f"{stem} - p{pi + 1}{ext}"
            _render_one(doc[pi], p_dst)
            out_paths.append(p_dst)

        return {
            "ok": True,
            "output_path": out_path,
            "output_paths": out_paths,
            "width": w0,
            "height": h0,
            "pages": n_pages,
        }
    finally:
        doc.close()


def compress_to_zip(paths: list[str], out_zip: str) -> dict[str, Any]:
    """Compress 1 or multiple files into a clean ZIP archive."""
    os.makedirs(os.path.dirname(os.path.abspath(out_zip)), exist_ok=True)
    used: set[str] = set()
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for p in paths:
            if not os.path.isfile(p):
                continue
            arc = os.path.basename(p)
            stem, ext = os.path.splitext(arc)
            n = 2
            while arc.lower() in used:
                arc = f"{stem}_{n}{ext}"
                n += 1
            used.add(arc.lower())
            zf.write(p, arcname=arc)
    return {"ok": True, "output_path": out_zip, "count": len(used), "size_bytes": os.path.getsize(out_zip)}


def shrink_pdf(src_pdf: str, out_pdf: str) -> dict[str, Any]:
    """Reduce PDF file size aggressively while preserving 100% vector text, sharpness, CMYK/transparency safety, and never inflating."""
    orig_sz = os.path.getsize(src_pdf)
    os.makedirs(os.path.dirname(os.path.abspath(out_pdf)), exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="cdrop_shrink_") as td:
        cand_path = os.path.join(td, "shrunk.pdf")
        doc = pymupdf.open(src_pdf)
        try:
            if doc.is_encrypted:
                doc.authenticate("")

            # Strip Adobe Illustrator private editing blobs & bloat metadata
            try:
                for pi in range(doc.page_count):
                    doc.xref_set_key(doc[pi].xref, "PieceInfo", "null")
                cat_xref = doc.pdf_catalog()
                if cat_xref > 0:
                    doc.xref_set_key(cat_xref, "PieceInfo", "null")
                doc.scrub(metadata=True, xml_metadata=True, attached_files=True, thumbnails=True)
            except Exception:
                pass

            # Downsample & recompress oversized embedded opaque images (>80 KB, max 180 DPI on page)
            try:
                xref_max_size: dict[int, tuple[float, float]] = {}
                for pi in range(doc.page_count):
                    p = doc[pi]
                    for info in p.get_image_info(xrefs=True) or []:
                        xr = int(info.get("xref") or 0)
                        bb = info.get("bbox")
                        if xr > 0 and bb:
                            w_pt = max(1.0, float(bb[2]) - float(bb[0]))
                            h_pt = max(1.0, float(bb[3]) - float(bb[1]))
                            prev = xref_max_size.get(xr)
                            if not prev or (w_pt * h_pt) > (prev[0] * prev[1]):
                                xref_max_size[xr] = (w_pt, h_pt)

                for xr, (w_pt, h_pt) in xref_max_size.items():
                    try:
                        im_meta = doc.extract_image(xr)
                        raw_img = im_meta.get("image") if im_meta else None
                        if not raw_img or len(raw_img) < 80 * 1024:
                            continue
                        if int(im_meta.get("smask") or 0) > 0:
                            continue
                        with Image.open(io.BytesIO(raw_img)) as pim:
                            if pim.mode == "CMYK":
                                continue
                            tgt_w = max(200, min(1800, int(round(w_pt * 180.0 / 72.0))))
                            tgt_h = max(200, min(1800, int(round(h_pt * 180.0 / 72.0))))
                            if pim.width > tgt_w * 1.15 or pim.height > tgt_h * 1.15:
                                pim.thumbnail((tgt_w, tgt_h), Image.Resampling.LANCZOS)
                            rgb, icc = _to_srgb_image(pim, keep_alpha=False)
                            ob = io.BytesIO()
                            rgb.save(ob, format="JPEG", quality=82, optimize=True, **({"icc_profile": icc} if icc else {}))
                            new_b = ob.getvalue()
                            if len(new_b) < len(raw_img) * 0.85:
                                doc[0].replace_image(xr, stream=new_b)
                    except Exception:
                        continue
            except Exception:
                pass

            try:
                doc.subset_fonts()
            except Exception:
                pass

            doc.save(cand_path, garbage=4, deflate=True, deflate_images=True, deflate_fonts=True, clean=True)
        finally:
            doc.close()

        cand_sz = os.path.getsize(cand_path) if os.path.isfile(cand_path) else orig_sz + 1
        if cand_sz <= orig_sz:
            shutil.copy2(cand_path, out_pdf)
        else:
            # Never return a file larger than the original!
            shutil.copy2(src_pdf, out_pdf)

    new_sz = os.path.getsize(out_pdf)
    return {"ok": True, "output_path": out_pdf, "orig_bytes": orig_sz, "new_bytes": new_sz}


def compress_image_for_share(src_path: str, out_path: str) -> dict[str, Any]:
    """Smart WhatsApp/Web image compression (reduces file size dramatically while preserving crisp visuals & colors)."""
    orig_sz = os.path.getsize(src_path)
    with Image.open(src_path) as raw_im:
        im = ImageOps.exif_transpose(raw_im)
        dpi = _extract_valid_dpi(raw_im, default_dpi=150.0)
        if max(im.size) > 2048:
            im.thumbnail((2048, 2048), Image.Resampling.LANCZOS)
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        rgb, icc = _to_srgb_image(im, keep_alpha=False)
        rgb.save(out_path, format="JPEG", quality=82, optimize=True, progressive=True, **_save_kwargs(icc, dpi))
    return {"ok": True, "output_path": out_path, "orig_bytes": orig_sz, "new_bytes": os.path.getsize(out_path)}


def _find_system_python() -> str | None:
    """Dynamically locate a local Python 3 interpreter that has rembg installed (zero hardcoded user paths)."""
    candidates: list[str] = []
    if not getattr(sys, "frozen", False) and sys.executable:
        candidates.append(sys.executable)
    local_app = os.environ.get("LOCALAPPDATA") or ""
    if local_app:
        candidates.extend(sorted(glob.glob(os.path.join(local_app, "Programs", "Python", "Python*", "python.exe")), reverse=True))
    for name in ("python", "python3"):
        found = shutil.which(name)
        if found:
            candidates.append(found)

    seen: set[str] = set()
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    for c in candidates:
        if not c:
            continue
        norm = os.path.abspath(c).lower()
        if norm in seen or not os.path.isfile(c):
            continue
        seen.add(norm)
        try:
            chk = subprocess.run([c, "-c", "import rembg, onnxruntime"], capture_output=True, timeout=8, creationflags=flags)
            if chk.returncode == 0:
                return c
        except Exception:
            continue
    return None


def _crop_alpha_tight(cut: Image.Image, alpha_thresh: int = 10, pad: int = 2) -> Image.Image:
    """Crop RGBA cutout cleanly ignoring stray faint alpha noise pixels (< alpha_thresh)."""
    rgba = cut.convert("RGBA")
    alpha = np.array(rgba.getchannel("A"), dtype=np.uint8)
    ys, xs = np.nonzero(alpha >= alpha_thresh)
    if len(xs) == 0:
        return rgba
    cx0 = max(0, int(xs.min()) - pad)
    cy0 = max(0, int(ys.min()) - pad)
    cx1 = min(rgba.width, int(xs.max()) + 1 + pad)
    cy1 = min(rgba.height, int(ys.max()) + 1 + pad)
    return rgba.crop((cx0, cy0, cx1, cy1))


def remove_bg_fast_ai(src_path: str, out_png: str) -> dict[str, Any]:
    """Ultra-fast (<1s) AI background removal using warm ISNet ONNX model (in-process or system Python fallback)."""
    global _REMBG_ISNET_SESS
    try:
        import onnxruntime as ort
        import rembg

        if _REMBG_ISNET_SESS is None:
            so = ort.SessionOptions()
            so.intra_op_num_threads = min(12, max(4, (os.cpu_count() or 8) // 2))
            so.inter_op_num_threads = 1
            so.log_severity_level = 3
            so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            _REMBG_ISNET_SESS = rembg.new_session("isnet-general-use", sess_opts=so)

        with Image.open(src_path) as raw_im:
            dpi = _extract_valid_dpi(raw_im, default_dpi=150.0)
            im = ImageOps.exif_transpose(raw_im).convert("RGBA")
            cut = rembg.remove(im, session=_REMBG_ISNET_SESS)
            cut = _crop_alpha_tight(cut, alpha_thresh=10, pad=2)
            os.makedirs(os.path.dirname(os.path.abspath(out_png)), exist_ok=True)
            cut.save(out_png, format="PNG", dpi=dpi)
        return {"ok": True, "output_path": out_png, "engine": "isnet-general-use"}
    except ImportError:
        py = _find_system_python()
        if not py:
            raise RuntimeError("محرك إزالة الخلفية بالذكاء الاصطناعي غير متوفر في هذه البيئة.")

        code = (
            "import os, sys, numpy as np, onnxruntime as ort, rembg; from PIL import Image, ImageOps; "
            "src, dst = sys.argv[1], sys.argv[2]; "
            "so = ort.SessionOptions(); so.intra_op_num_threads = min(12, max(4, (os.cpu_count() or 8)//2)); "
            "so.inter_op_num_threads = 1; so.log_severity_level = 3; "
            "sess = rembg.new_session('isnet-general-use', sess_opts=so); "
            "im = ImageOps.exif_transpose(Image.open(src)).convert('RGBA'); "
            "cut = rembg.remove(im, session=sess).convert('RGBA'); "
            "a = np.array(cut.getchannel('A'), dtype=np.uint8); ys, xs = np.nonzero(a >= 10); "
            "cut = cut.crop((max(0,int(xs.min())-2), max(0,int(ys.min())-2), min(cut.width,int(xs.max())+3), min(cut.height,int(ys.max())+3))) if len(xs) else cut; "
            "os.makedirs(os.path.dirname(os.path.abspath(dst)), exist_ok=True); cut.save(dst, format='PNG')"
        )
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        res = subprocess.run([py, "-c", code, src_path, out_png], capture_output=True, text=True, timeout=90, creationflags=creationflags)
        if res.returncode != 0 or not os.path.isfile(out_png):
            raise RuntimeError(f"فشل مسح الخلفية: {res.stderr.strip() or 'خطأ غير معروف'}")
        return {"ok": True, "output_path": out_png, "engine": "isnet-general-use-ext"}
