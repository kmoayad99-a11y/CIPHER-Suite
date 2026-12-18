"""Universal Smart Format Router for CIPHER Drop.

Core UX feature:
- Automatically detects the source file format (.ai, .pdf, .pptx, .docx, .xlsx, .svg, .png, .jpg, .webp, .csv, .txt...)
- AUTOMATICALLY HIDES the file's own format from conversion target options!
- Routes ANY source format -> ANY target format (AI / PDF / PowerPoint / Word / Excel / SVG / PNG / JPG / WEBP / ZIP / Shrink / Remove-BG)
  with 100% editability wherever Office/Illustrator supports it!
- Auto-saves the converted result cleanly right next to the source file (collision-safe naming).
"""

from __future__ import annotations

import os
import tempfile
from typing import Any

from .image_to_editable import build_editable_docx_from_image, build_editable_pptx_from_image
from .media_tools import (
    compress_image_for_share,
    compress_to_zip,
    convert_image_format,
    remove_bg_fast_ai,
    render_pdf_to_image,
    shrink_pdf,
)
from .office_bridge import (
    document_to_xlsx,
    excel_to_pdf,
    legacy_office_to_modern,
    pdf_or_vector_to_svg,
    pptx_to_pdf,
    spreadsheet_to_docx,
    spreadsheet_to_pptx,
    word_to_pdf,
)
from .to_illustrator import convert_image_to_ai, convert_pdf_to_ai, convert_svg_to_ai
from .vector_to_docx import convert_vector_to_docx
from .vector_to_pptx import convert_vector_to_pptx, open_as_vector_pdf
from .vectorize import vectorize_image_to_svg


# Canonical format metadata for sleek UI badges & conversion buttons
TARGET_CATALOG = [
    {"id": "ai",   "label": "Illustrator", "ext": ".ai",   "tag": "AI",   "group": "design", "desc": "ملف إليستريتور فيكتور قابل للتعديل"},
    {"id": "pptx", "label": "PowerPoint",  "ext": ".pptx", "tag": "PPTX", "group": "office", "desc": "شرائح قابلة للتعديل 100%"},
    {"id": "docx", "label": "Word",        "ext": ".docx", "tag": "DOCX", "group": "office", "desc": "مستند وورد قابل للتعديل 100%"},
    {"id": "xlsx", "label": "Excel",       "ext": ".xlsx", "tag": "XLSX", "group": "office", "desc": "جداول إكسل قابلة للتعديل"},
    {"id": "pdf",  "label": "PDF",         "ext": ".pdf",  "tag": "PDF",  "group": "office", "desc": "ملف PDF فيكتور عالي الدقة"},
    {"id": "svg",  "label": "SVG",         "ext": ".svg",  "tag": "SVG",  "group": "design", "desc": "فيكتور حر مفتوح المصدر"},
    {"id": "png",  "label": "PNG",         "ext": ".png",  "tag": "PNG",  "group": "image",  "desc": "صورة عالية الدقة شفافة"},
    {"id": "jpg",  "label": "JPG",         "ext": ".jpg",  "tag": "JPG",  "group": "image",  "desc": "صورة خفيفة للمشاركة"},
    {"id": "webp", "label": "WEBP",        "ext": ".webp", "tag": "WEBP", "group": "image",  "desc": "صورة ويب فائقة الضغط"},
]
TARGET_IDS: frozenset[str] = frozenset(t["id"] for t in TARGET_CATALOG)

EXT_TO_CANON = {
    ".ai": "ai", ".eps": "eps",
    ".pdf": "pdf",
    ".svg": "svg",
    ".pptx": "pptx", ".ppt": "ppt",
    ".docx": "docx", ".doc": "doc", ".rtf": "rtf", ".txt": "txt", ".md": "txt",
    ".xlsx": "xlsx", ".xlsm": "xlsx", ".xls": "xls", ".csv": "csv", ".tsv": "csv",
    ".png": "png",
    ".jpg": "jpg", ".jpeg": "jpg",
    ".webp": "webp",
    ".bmp": "bmp", ".tif": "tif", ".tiff": "tif", ".ico": "ico",
}

SUPPORTED_EXTENSIONS: frozenset[str] = frozenset(EXT_TO_CANON.keys())


def is_supported_file(file_path: str) -> bool:
    if not file_path:
        return False
    return os.path.splitext(file_path)[1].lower() in SUPPORTED_EXTENSIONS


IMAGE_FORMATS = {"png", "jpg", "webp", "bmp", "tif", "ico"}
VECTOR_FORMATS = {"ai", "eps", "pdf", "svg"}
OFFICE_FORMATS = {"pptx", "ppt", "docx", "doc", "rtf", "xlsx", "xls", "csv", "txt"}


def detect_format(file_path: str) -> str:
    ext = os.path.splitext(file_path)[1].lower()
    return EXT_TO_CANON.get(ext, ext.lstrip(".") or "file")


def get_available_targets(file_paths: list[str]) -> dict[str, Any]:
    """Compute context-aware conversion targets & quick actions, AUTOMATICALLY HIDING the source file's own format!"""
    if not file_paths:
        return {"targets": [], "quick_actions": [], "source_formats": [], "hidden_format": None}

    src_fmts = [detect_format(p) for p in file_paths]
    unique_fmts = set(src_fmts)
    # Hide source format ONLY when all items share one format AND it exists in TARGET_CATALOG
    # (so legacy .doc/.ppt/.xls/.rtf can still convert directly to modern DOCX/PPTX/XLSX!)
    only_fmt = next(iter(unique_fmts)) if len(unique_fmts) == 1 else None
    hide_fmt = only_fmt if (only_fmt in TARGET_IDS) else None

    any_image = any(f in IMAGE_FORMATS for f in unique_fmts)
    any_pdf = "pdf" in unique_fmts

    targets = [t for t in TARGET_CATALOG if not (hide_fmt and t["id"] == hide_fmt)]

    quick_actions = []
    if any_image:
        quick_actions.append({"id": "remove_bg", "label": "✨ مسح الخلفية (AI)", "desc": "عزل فوري < 1 ثانية"})
        quick_actions.append({"id": "compress_img", "label": "⚡ ضغط الصورة للواتساب", "desc": "تقليل الحجم بجودة عالية"})
    if any_pdf:
        quick_actions.append({"id": "shrink_pdf", "label": "📉 تصغير حجم PDF", "desc": "ضغط بدون فقدان النصوص"})
    quick_actions.append({"id": "zip", "label": "📦 ضغط كـ ZIP", "desc": "تجميع الملفات في أرشيف مضغوط"})

    return {
        "source_formats": sorted(unique_fmts),
        "hidden_format": hide_fmt,
        "targets": targets,
        "quick_actions": quick_actions,
    }


def _unique_out_path(src_path: str, new_ext: str, suffix: str = "") -> str:
    """Place output cleanly next to source file with collision-safe naming."""
    folder = os.path.dirname(os.path.abspath(src_path))
    stem = os.path.splitext(os.path.basename(src_path))[0]
    ext = new_ext if new_ext.startswith(".") else ("." + new_ext)
    cand = os.path.join(folder, f"{stem}{suffix}{ext}")
    if os.path.abspath(cand).lower() != os.path.abspath(src_path).lower() and not os.path.exists(cand):
        return cand
    n = 2
    while True:
        cand = os.path.join(folder, f"{stem}{suffix} ({n}){ext}")
        if not os.path.exists(cand):
            return cand
        n += 1


def _to_temp_vector_pdf(src_path: str, src_fmt: str, tmp_dir: str) -> str:
    """Convert any Office / Vector / Image source into a crisp vector PDF inside tmp_dir."""
    if src_fmt == "pdf":
        return src_path
    out_pdf = os.path.join(tmp_dir, "intermediate.pdf")
    if src_fmt in ("ai", "eps", "svg"):
        doc = open_as_vector_pdf(src_path, tmp_dir)
        doc.save(out_pdf, deflate=True)
        doc.close()
        return out_pdf
    if src_fmt in ("docx", "doc", "rtf", "txt"):
        return word_to_pdf(src_path, out_pdf)
    if src_fmt in ("pptx", "ppt"):
        return pptx_to_pdf(src_path, out_pdf)
    if src_fmt in ("xlsx", "xls", "csv"):
        return excel_to_pdf(src_path, out_pdf)
    if src_fmt in IMAGE_FORMATS:
        convert_image_format(src_path, out_pdf, "pdf")
        return out_pdf
    raise RuntimeError(f"صيغة غير مدعومة للتحويل الوسيط: {src_fmt}")


def convert_single_file(src_path: str, target_id: str) -> dict[str, Any]:
    """Execute a 100% editable conversion from src_path to target_id, saving next to source."""
    if not os.path.isfile(src_path):
        raise FileNotFoundError(f"الملف غير موجود: {src_path}")

    src_ext = os.path.splitext(src_path)[1].lower()
    src_fmt = detect_format(src_path)
    tgt = target_id.lower().lstrip(".")

    # Quick actions
    if tgt == "remove_bg":
        out = _unique_out_path(src_path, ".png", suffix="_nobg")
        return remove_bg_fast_ai(src_path, out)
    if tgt == "compress_img":
        out = _unique_out_path(src_path, ".jpg", suffix="_compressed")
        return compress_image_for_share(src_path, out)
    if tgt == "shrink_pdf":
        out = _unique_out_path(src_path, ".pdf", suffix="_compressed")
        return shrink_pdf(src_path, out)
    if tgt == "zip":
        out = _unique_out_path(src_path, ".zip")
        return compress_to_zip([src_path], out)

    # Guard exact no-op conversion in mixed batches (e.g. a .pdf inside a mixed batch converted to pdf)
    if src_fmt == tgt and src_ext in (f".{tgt}", ".jpeg" if tgt == "jpg" else f".{tgt}"):
        return {"ok": True, "skipped": True, "output_path": src_path, "reason": "already_target_format"}

    out_path = _unique_out_path(src_path, f".{tgt}")

    # Direct lossless legacy Office upgrades (.doc/.rtf -> .docx, .ppt -> .pptx, .xls -> .xlsx)
    if (src_fmt in ("doc", "rtf") and tgt == "docx") or (src_fmt == "ppt" and tgt == "pptx") or (src_fmt == "xls" and tgt == "xlsx"):
        legacy_office_to_modern(src_path, out_path)
        return {"ok": True, "output_path": out_path, "engine": "legacy_office_upgrade"}

    # 1. Target = PowerPoint (.pptx) — 100% Editable!
    if tgt == "pptx":
        if src_fmt in VECTOR_FORMATS:
            return convert_vector_to_pptx(src_path, out_path)
        if src_fmt in ("xlsx", "xls", "csv"):
            return spreadsheet_to_pptx(src_path, out_path)
        if src_fmt in IMAGE_FORMATS:
            return build_editable_pptx_from_image(src_path, out_path)
        with tempfile.TemporaryDirectory(prefix="cdrop_p_") as tmp:
            pdf = _to_temp_vector_pdf(src_path, src_fmt, tmp)
            return convert_vector_to_pptx(pdf, out_path)

    # 2. Target = Word (.docx) — 100% Editable!
    if tgt == "docx":
        if src_fmt in VECTOR_FORMATS:
            return convert_vector_to_docx(src_path, out_path)
        if src_fmt in ("xlsx", "xls", "csv"):
            return spreadsheet_to_docx(src_path, out_path)
        if src_fmt in IMAGE_FORMATS:
            return build_editable_docx_from_image(src_path, out_path)
        with tempfile.TemporaryDirectory(prefix="cdrop_d_") as tmp:
            pdf = _to_temp_vector_pdf(src_path, src_fmt, tmp)
            return convert_vector_to_docx(pdf, out_path)

    # 3. Target = Adobe Illustrator (.ai) — 100% Editable Vectors & Text!
    if tgt == "ai":
        if src_fmt == "svg":
            return convert_svg_to_ai(src_path, out_path)
        if src_fmt in IMAGE_FORMATS:
            return convert_image_to_ai(src_path, out_path)
        docx_fix_map = None
        if src_fmt == "docx":
            from .arabic_ocr import build_docx_arabic_fix_map

            docx_fix_map = build_docx_arabic_fix_map(src_path)
        with tempfile.TemporaryDirectory(prefix="cdrop_ai_") as tmp:
            pdf = _to_temp_vector_pdf(src_path, src_fmt, tmp)
            return convert_pdf_to_ai(pdf, out_path, docx_fix_map=docx_fix_map)

    # 4. Target = Excel (.xlsx) — 100% Editable Tables!
    if tgt == "xlsx":
        return document_to_xlsx(src_path, out_path)

    # 5. Target = PDF (.pdf)
    if tgt == "pdf":
        if src_fmt in ("ai", "eps", "svg"):
            with tempfile.TemporaryDirectory(prefix="cdrop_pdf_") as tmp:
                from .vector_to_pptx import _extract_image_stream

                doc = open_as_vector_pdf(src_path, tmp)
                try:
                    for pi in range(doc.page_count):
                        doc.xref_set_key(doc[pi].xref, "PieceInfo", "null")
                    cat_xref = doc.pdf_catalog()
                    if cat_xref > 0:
                        doc.xref_set_key(cat_xref, "PieceInfo", "null")
                    doc.scrub(metadata=True, xml_metadata=True, attached_files=True, thumbnails=True)
                except Exception:
                    pass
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
                            if not im_meta or len(im_meta.get("image") or b"") < 60 * 1024:
                                continue
                            # Preserve alpha SMask and print-grade CMYK color spaces untouched
                            if int(im_meta.get("smask") or 0) > 0:
                                continue
                            if int(im_meta.get("colorspace") or 3) == 4 or "cmyk" in str(im_meta.get("cs-name") or "").lower():
                                continue
                            bio = _extract_image_stream(doc, xr, display_w_pt=w_pt, display_h_pt=h_pt)
                            if bio is not None:
                                new_bytes = bio.getvalue()
                                if len(new_bytes) < len(im_meta["image"]) * 0.78:
                                    doc[0].replace_image(xr, stream=new_bytes)
                        except Exception:
                            continue
                except Exception:
                    pass
                doc.save(out_path, garbage=4, deflate=True, deflate_images=True, deflate_fonts=True, clean=True)
                pages = doc.page_count
                doc.close()
                return {"ok": True, "output_path": out_path, "pages": pages}
        if src_fmt in ("docx", "doc", "rtf", "txt"):
            word_to_pdf(src_path, out_path)
            return {"ok": True, "output_path": out_path}
        if src_fmt in ("pptx", "ppt"):
            pptx_to_pdf(src_path, out_path)
            return {"ok": True, "output_path": out_path}
        if src_fmt in ("xlsx", "xls", "csv"):
            excel_to_pdf(src_path, out_path)
            return {"ok": True, "output_path": out_path}
        if src_fmt in IMAGE_FORMATS:
            return convert_image_format(src_path, out_path, "pdf")

    # 6. Target = SVG (.svg) — True Bezier Vectorization for Images & Multi-Page Vector SVG for Docs!
    if tgt == "svg":
        if src_fmt in IMAGE_FORMATS:
            return vectorize_image_to_svg(src_path, out_path)
        if src_fmt in ("ai", "eps", "pdf"):
            return pdf_or_vector_to_svg(src_path, out_path)
        with tempfile.TemporaryDirectory(prefix="cdrop_svg_") as tmp:
            pdf = _to_temp_vector_pdf(src_path, src_fmt, tmp)
            return pdf_or_vector_to_svg(pdf, out_path)

    # 7. Target = Image (PNG / JPG / WEBP / ICO)
    if tgt in ("png", "jpg", "webp", "ico"):
        if src_fmt in IMAGE_FORMATS:
            return convert_image_format(src_path, out_path, tgt)
        with tempfile.TemporaryDirectory(prefix="cdrop_img_") as tmp:
            pdf = _to_temp_vector_pdf(src_path, src_fmt, tmp)
            if tgt in ("webp", "ico"):
                tmp_png = os.path.join(tmp, "render.png")
                render_pdf_to_image(pdf, tmp_png, "png", dpi=200)
                return convert_image_format(tmp_png, out_path, tgt)
            return render_pdf_to_image(pdf, out_path, tgt, dpi=200)

    raise RuntimeError(f"تحويل غير مدعوم: {src_fmt} -> {tgt}")
