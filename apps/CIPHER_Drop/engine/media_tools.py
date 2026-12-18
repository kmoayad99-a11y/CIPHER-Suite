"""Media, Compression, and Ultra-Fast AI Background Removal tools for CIPHER Drop."""

from __future__ import annotations

import os
import zipfile
from typing import Any

import pymupdf
from docx import Document as DocxDocument
from docx.shared import Inches
from PIL import Image, ImageOps
from pptx import Presentation
from pptx.util import Emu


_REMBG_ISNET_SESS = None


def convert_image_format(src_path: str, out_path: str, target_fmt: str, quality: int = 92) -> dict[str, Any]:
    """Convert any image to PNG / JPG / WEBP / BMP / TIFF / ICO / PDF / PPTX / DOCX."""
    fmt = target_fmt.lower().lstrip(".")
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)

    with Image.open(src_path) as im:
        im = ImageOps.exif_transpose(im)
        w, h = im.size

        if fmt in ("jpg", "jpeg"):
            if im.mode in ("RGBA", "LA", "P"):
                bg = Image.new("RGB", im.size, (255, 255, 255))
                rgba = im.convert("RGBA")
                bg.paste(rgba, mask=rgba.split()[3])
                bg.save(out_path, format="JPEG", quality=quality, optimize=True)
            else:
                im.convert("RGB").save(out_path, format="JPEG", quality=quality, optimize=True)
        elif fmt == "png":
            im.convert("RGBA" if "A" in im.getbands() else "RGB").save(out_path, format="PNG", optimize=True)
        elif fmt == "webp":
            im.save(out_path, format="WEBP", quality=quality)
        elif fmt == "ico":
            rgba = im.convert("RGBA")
            rgba.save(out_path, format="ICO", sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)])
        elif fmt == "pdf":
            im.convert("RGB").save(out_path, format="PDF", resolution=150.0)
        elif fmt == "pptx":
            prs = Presentation()
            w_pt = max(144.0, min(1440.0, w * 72.0 / 150.0))
            h_pt = max(144.0, min(1440.0, h * 72.0 / 150.0))
            prs.slide_width = Emu(int(round(w_pt * 12700)))
            prs.slide_height = Emu(int(round(h_pt * 12700)))
            slide = prs.slides.add_slide(prs.slide_layouts[6])
            slide.shapes.add_picture(src_path, Emu(0), Emu(0), width=prs.slide_width, height=prs.slide_height)
            prs.save(out_path)
        elif fmt == "docx":
            doc = DocxDocument()
            sec = doc.sections[0]
            avail_in = max(2.0, (sec.page_width - sec.left_margin - sec.right_margin) / 914400.0)
            doc.add_picture(src_path, width=Inches(min(avail_in, w / 150.0)))
            doc.save(out_path)
        else:
            im.save(out_path)

    return {"ok": True, "output_path": out_path, "width": w, "height": h}


def render_pdf_to_image(pdf_path: str, out_path: str, target_fmt: str = "png", dpi: int = 200) -> dict[str, Any]:
    """Render first page of a vector/PDF/Office file to crisp high-res PNG or JPG."""
    doc = pymupdf.open(pdf_path)
    try:
        page = doc[0]
        pix = page.get_pixmap(dpi=dpi, alpha=(target_fmt == "png"))
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        if target_fmt in ("jpg", "jpeg"):
            im = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
            im.save(out_path, format="JPEG", quality=92, optimize=True)
        else:
            pix.save(out_path)
        return {"ok": True, "output_path": out_path, "width": pix.width, "height": pix.height, "pages": doc.page_count}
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
    """Reduce PDF file size cleanly while keeping vector text & sharpness intact."""
    orig_sz = os.path.getsize(src_pdf)
    doc = pymupdf.open(src_pdf)
    try:
        os.makedirs(os.path.dirname(os.path.abspath(out_pdf)), exist_ok=True)
        doc.save(out_pdf, garbage=4, deflate=True, deflate_images=True, deflate_fonts=True, clean=True)
    finally:
        doc.close()
    new_sz = os.path.getsize(out_pdf)
    return {"ok": True, "output_path": out_pdf, "orig_bytes": orig_sz, "new_bytes": new_sz}


def compress_image_for_share(src_path: str, out_path: str) -> dict[str, Any]:
    """Smart WhatsApp/Web image compression (reduces file size dramatically while preserving crisp visuals)."""
    orig_sz = os.path.getsize(src_path)
    with Image.open(src_path) as im:
        im = ImageOps.exif_transpose(im)
        if max(im.size) > 2048:
            im.thumbnail((2048, 2048), Image.Resampling.LANCZOS)
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        if im.mode in ("RGBA", "LA"):
            bg = Image.new("RGB", im.size, (255, 255, 255))
            rgba = im.convert("RGBA")
            bg.paste(rgba, mask=rgba.split()[3])
            bg.save(out_path, format="JPEG", quality=82, optimize=True, progressive=True)
        else:
            im.convert("RGB").save(out_path, format="JPEG", quality=82, optimize=True, progressive=True)
    return {"ok": True, "output_path": out_path, "orig_bytes": orig_sz, "new_bytes": os.path.getsize(out_path)}


def _find_system_python() -> str | None:
    """Locate a local Python 3 interpreter that has rembg installed (for lean frozen EXE builds)."""
    import shutil
    candidates = [
        r"C:\Users\Dell\AppData\Local\Programs\Python\Python312\python.exe",
        r"C:\Users\Dell\AppData\Local\Programs\Python\Python311\python.exe",
        shutil.which("python"),
        shutil.which("python3"),
    ]
    for c in candidates:
        if c and os.path.isfile(c):
            return c
    return None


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

        with Image.open(src_path) as im:
            im = ImageOps.exif_transpose(im).convert("RGBA")
            cut = rembg.remove(im, session=_REMBG_ISNET_SESS)
            bbox = cut.getbbox()
            if bbox:
                pad = 2
                cx0 = max(0, bbox[0] - pad)
                cy0 = max(0, bbox[1] - pad)
                cx1 = min(cut.width, bbox[2] + pad)
                cy1 = min(cut.height, bbox[3] + pad)
                cut = cut.crop((cx0, cy0, cx1, cy1))
            os.makedirs(os.path.dirname(os.path.abspath(out_png)), exist_ok=True)
            cut.save(out_png, format="PNG")
        return {"ok": True, "output_path": out_png, "engine": "isnet-general-use"}
    except ImportError:
        py = _find_system_python()
        if not py:
            raise RuntimeError("محرك إزالة الخلفية بالذكاء الاصطناعي غير متوفر في هذه البيئة.")
        import subprocess

        code = (
            "import os, sys, onnxruntime as ort, rembg; from PIL import Image, ImageOps; "
            "src, dst = sys.argv[1], sys.argv[2]; "
            "so = ort.SessionOptions(); so.intra_op_num_threads = min(12, max(4, (os.cpu_count() or 8)//2)); "
            "so.inter_op_num_threads = 1; so.log_severity_level = 3; "
            "sess = rembg.new_session('isnet-general-use', sess_opts=so); "
            "im = ImageOps.exif_transpose(Image.open(src)).convert('RGBA'); "
            "cut = rembg.remove(im, session=sess); bb = cut.getbbox(); "
            "cut = cut.crop((max(0,bb[0]-2), max(0,bb[1]-2), min(cut.width,bb[2]+2), min(cut.height,bb[3]+2))) if bb else cut; "
            "os.makedirs(os.path.dirname(os.path.abspath(dst)), exist_ok=True); cut.save(dst, format='PNG')"
        )
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        res = subprocess.run([py, "-c", code, src_path, out_png], capture_output=True, text=True, creationflags=creationflags)
        if res.returncode != 0 or not os.path.isfile(out_png):
            raise RuntimeError(f"فشل مسح الخلفية: {res.stderr.strip() or 'خطأ غير معروف'}")
        return {"ok": True, "output_path": out_png, "engine": "isnet-general-use-ext"}
