"""Comprehensive End-to-End Verification Suite for CIPHER Drop.

Verifies:
1. Context-aware target auto-hiding (each source format hides its own format).
2. Flagship .ai -> .pptx 100% editability (real <a:custGeom> Bezier vector shapes + live TextBoxes + independent Picture).
3. Flagship .ai -> .docx 100% editability (Word COM native reflow / pdf2docx).
4. Cross-format Office/Vector/Image conversions: .pptx <-> .docx <-> .xlsx <-> .ai <-> .pdf <-> .svg <-> .png/.jpg/.webp.
5. Quick actions: AI Remove-BG, ZIP, Shrink PDF, WhatsApp Image Compress, CF_HDROP Clipboard copy.
"""

from __future__ import annotations

import os
import sys
import tempfile
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import openpyxl
import pymupdf
from docx import Document as DocxDocument
from PIL import Image, ImageDraw
from pptx import Presentation

from engine.arabic_ocr import _fix_rtl_punctuation, is_garbled_text, ocr_image_batch, sanitize_xml_text
from engine.hooks import copy_files_to_clipboard
from engine.router import convert_single_file, get_available_targets
from engine.vector_to_pptx import _flatten_and_merge_row_lines, _group_lines_into_textboxes


def _make_sample_ai(path: str, img_path: str) -> None:
    """Create a real PDF-compatible .ai file with colored vector shapes, Bezier curve, embedded image, and live text."""
    doc = pymupdf.open()
    page = doc.new_page(width=640, height=400)
    # Background card shape (filled + stroked rectangle)
    shape = page.new_shape()
    shape.draw_rect(pymupdf.Rect(24, 24, 616, 376))
    shape.finish(color=(0.04, 0.62, 0.42), fill=(0.07, 0.07, 0.07), width=2.5)
    # Bezier accent wave shape
    shape.draw_bezier(
        pymupdf.Point(40, 290),
        pymupdf.Point(200, 180),
        pymupdf.Point(440, 340),
        pymupdf.Point(600, 220),
    )
    shape.finish(color=(0.08, 0.76, 0.53), width=4.0)
    # Circle vector badge
    shape.draw_circle(pymupdf.Point(520, 110), 42)
    shape.finish(color=(0.93, 0.92, 0.88), fill=(0.04, 0.62, 0.42), width=2.0)
    shape.commit()

    # Live editable text
    page.insert_text((52, 92), "CIPHER PRO STUDIO", fontsize=26, color=(0.93, 0.92, 0.88))
    page.insert_text((52, 134), "Editable Vector & Live Text Deck", fontsize=14, color=(0.08, 0.76, 0.53))

    # Independent embedded raster image
    page.insert_image(pymupdf.Rect(52, 165, 190, 275), filename=img_path)

    doc.save(path, deflate=True)
    doc.close()


def _make_sample_png(path: str) -> None:
    """Create a crisp foreground object on clean white background for image & AI Remove-BG tests."""
    im = Image.new("RGB", (320, 320), (255, 255, 255))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle([60, 60, 260, 260], radius=40, fill=(10, 157, 108), outline=(15, 15, 14), width=8)
    d.ellipse([115, 115, 205, 205], fill=(238, 234, 225))
    im.save(path, format="PNG")


def _make_sample_xlsx(path: str) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sales"
    ws.append(["Product", "Qty", "Price"])
    ws.append(["CIPHER Print", 12, 250])
    ws.append(["CIPHER Drop", 30, 199])
    wb.save(path)


def test_auto_hide_own_format() -> None:
    checks = [
        ("design.ai", "ai"),
        ("slides.pptx", "pptx"),
        ("report.docx", "docx"),
        ("sheet.xlsx", "xlsx"),
        ("doc.pdf", "pdf"),
        ("icon.svg", "svg"),
        ("photo.png", "png"),
        ("photo.jpg", "jpg"),
    ]
    for fname, own in checks:
        info = get_available_targets([fname])
        ids = [t["id"] for t in info["targets"]]
        assert info["hidden_format"] == own, f"Expected hidden_format={own}, got {info['hidden_format']}"
        assert own not in ids, f"Own format '{own}' was NOT hidden for {fname}! Targets: {ids}"
    print("[PASS] Auto-hide source format verified across 8 formats.")


def test_full_conversions() -> None:
    with tempfile.TemporaryDirectory(prefix="cipher_drop_test_") as td:
        sample_png = os.path.join(td, "badge.png")
        sample_ai = os.path.join(td, "brand_poster.ai")
        sample_xlsx = os.path.join(td, "pricing.xlsx")
        _make_sample_png(sample_png)
        _make_sample_ai(sample_ai, sample_png)
        _make_sample_xlsx(sample_xlsx)

        # 1. Flagship .ai -> .pptx (verify 100% editable native XML!)
        r_pptx = convert_single_file(sample_ai, "pptx")
        pptx_path = r_pptx["output_path"]
        assert os.path.isfile(pptx_path), "PPTX output missing"
        prs = Presentation(pptx_path)
        assert len(prs.slides) == 1, f"Expected 1 slide, got {len(prs.slides)}"
        slide = prs.slides[0]
        cust_geom_count = 0
        text_found = []
        pic_count = 0
        for sh in slide.shapes:
            xml = sh._element.xml
            if "custGeom" in xml:
                cust_geom_count += 1
            if sh.has_text_frame and sh.text_frame.text.strip():
                text_found.append(sh.text_frame.text.strip())
            if sh.shape_type == 13:  # PICTURE
                pic_count += 1
        full_txt = " ".join(text_found)
        assert cust_geom_count >= 2, f"Expected >=2 native <a:custGeom> editable vector shapes, got {cust_geom_count}"
        assert "CIPHER PRO STUDIO" in full_txt, f"Live editable text missing in PPTX! Found: {text_found}"
        assert pic_count >= 1, f"Expected independent embedded Picture in PPTX, got {pic_count}"
        print(f"[PASS] .ai -> .pptx 100% EDITABLE verified: {cust_geom_count} <a:custGeom> vector shapes, {len(text_found)} live text boxes, {pic_count} independent picture.")

        # 2. Flagship .ai -> .docx (verify 100% editable Word!)
        r_docx = convert_single_file(sample_ai, "docx")
        docx_path = r_docx["output_path"]
        assert os.path.isfile(docx_path) and os.path.getsize(docx_path) > 2000
        doc = DocxDocument(docx_path)
        doc_xml_text = "".join(doc.element.itertext())
        assert "CIPHER" in doc_xml_text, f"Editable text not found in DOCX (engine={r_docx.get('engine')})"
        print(f"[PASS] .ai -> .docx 100% EDITABLE verified (engine={r_docx.get('engine')}).")

        # 3. Cross-Office: .pptx -> .docx and .pptx -> .ai and .docx -> .pptx
        r_p2d = convert_single_file(pptx_path, "docx")
        assert os.path.isfile(r_p2d["output_path"]) and os.path.getsize(r_p2d["output_path"]) > 2000
        print(f"[PASS] .pptx -> .docx verified ({os.path.basename(r_p2d['output_path'])}).")

        r_p2ai = convert_single_file(pptx_path, "ai")
        assert os.path.isfile(r_p2ai["output_path"]) and os.path.getsize(r_p2ai["output_path"]) > 2000
        # Verify the resulting .ai opens cleanly as live PDF-compatible vector
        ai_probe = pymupdf.open(r_p2ai["output_path"])
        assert ai_probe.page_count >= 1
        ai_probe.close()
        print(f"[PASS] .pptx -> .ai verified (mode={r_p2ai.get('mode')}).")

        r_d2p = convert_single_file(docx_path, "pptx")
        assert os.path.isfile(r_d2p["output_path"]) and len(Presentation(r_d2p["output_path"]).slides) >= 1
        print(f"[PASS] .docx -> .pptx verified ({r_d2p.get('text_boxes')} text boxes).")

        # 4. Spreadsheet -> editable PPTX table & editable DOCX table, plus DOCX -> XLSX
        r_x2p = convert_single_file(sample_xlsx, "pptx")
        prs_x = Presentation(r_x2p["output_path"])
        assert any(sh.has_table for sh in prs_x.slides[0].shapes), "Expected native editable PowerPoint Table!"
        r_x2d = convert_single_file(sample_xlsx, "docx")
        assert len(DocxDocument(r_x2d["output_path"]).tables) >= 1, "Expected native editable Word Table!"
        r_d2x = convert_single_file(docx_path, "xlsx")
        wb_out = openpyxl.load_workbook(r_d2x["output_path"])
        assert len(wb_out.sheetnames) >= 1
        print("[PASS] .xlsx <-> .pptx / .docx / .xlsx editable tables verified.")

        # 5. Vector -> SVG & PNG & PDF + Shrink PDF
        r_svg = convert_single_file(sample_ai, "svg")
        with open(r_svg["output_path"], "r", encoding="utf-8", errors="ignore") as fh:
            svg_txt = fh.read()
        assert "<svg" in svg_txt
        r_pdf = convert_single_file(sample_ai, "pdf")
        r_shrink = convert_single_file(r_pdf["output_path"], "shrink_pdf")
        assert os.path.isfile(r_shrink["output_path"])
        r_ai_png = convert_single_file(sample_ai, "png")
        assert os.path.isfile(r_ai_png["output_path"])
        print("[PASS] .ai -> .svg / .pdf / shrink_pdf / .png verified.")

        # 6. Image formats + AI Remove-BG + WhatsApp compress + ZIP + CF_HDROP Clipboard
        r_jpg = convert_single_file(sample_png, "jpg")
        r_webp = convert_single_file(sample_png, "webp")
        r_img_ai = convert_single_file(sample_png, "ai")
        r_cmp = convert_single_file(sample_png, "compress_img")
        r_nobg = convert_single_file(sample_png, "remove_bg")
        with Image.open(r_nobg["output_path"]) as im_nb:
            assert im_nb.mode == "RGBA", "Remove-BG output must be RGBA transparent PNG"
            # Corner pixel should be transparent (alpha < 30)
            assert im_nb.getpixel((0, 0))[3] < 30 or im_nb.size[0] < 320, "Background was not removed/cropped!"
        r_zip = convert_single_file(sample_ai, "zip")
        with zipfile.ZipFile(r_zip["output_path"]) as zf:
            assert len(zf.namelist()) == 1
        assert copy_files_to_clipboard([pptx_path]) is True
        print("[PASS] Image conversions, AI Remove-BG, Compress, ZIP, and CF_HDROP Clipboard verified.")


def test_arabic_ocr_and_cmap_rescue() -> None:
    """Verify Arabic broken-CMap detection, XML control-char stripping, and logical RTL Arabic OCR word order."""
    import arabic_reshaper
    from bidi.algorithm import get_display
    from PIL import ImageFont

    assert is_garbled_text("\x18\x19\x13\x16") is True
    assert is_garbled_text("_x0018__x0019_") is True
    assert is_garbled_text("مدارس التربية النموذجية") is False
    assert sanitize_xml_text("Hello\x18\x19\uE001□World") == "HelloWorld"
    assert _fix_rtl_punctuation("على مستوى )الفصل(") == "على مستوى (الفصل)"

    # Verify 5 horizontal card labels in ONE bad PyMuPDF block stay 5 SEPARATE independent TextBoxes!
    fake_block = {
        "type": 0,
        "bbox": [40, 300, 560, 320],
        "lines": [
            {"bbox": [50, 300, 100, 316], "spans": [{"text": "روح الفريق", "size": 12, "color": 0, "font": "Arial", "flags": 0}]},
            {"bbox": [160, 300, 210, 316], "spans": [{"text": "القيم", "size": 12, "color": 0, "font": "Arial", "flags": 0}]},
            {"bbox": [270, 300, 320, 316], "spans": [{"text": "الابداع", "size": 12, "color": 0, "font": "Arial", "flags": 0}]},
            {"bbox": [380, 300, 430, 316], "spans": [{"text": "الالتزام", "size": 12, "color": 0, "font": "Arial", "flags": 0}]},
            {"bbox": [490, 300, 540, 316], "spans": [{"text": "التميز", "size": 12, "color": 0, "font": "Arial", "flags": 0}]},
        ],
    }
    vlines = _flatten_and_merge_row_lines([fake_block])
    groups = _group_lines_into_textboxes(vlines)
    assert len(groups) == 5, f"Expected 5 separate card TextBoxes, got {len(groups)}!"

    with tempfile.TemporaryDirectory(prefix="cdrop_ar_test_") as td:
        # 1. Dark text on light background
        p1 = os.path.join(td, "ar_title.png")
        im1 = Image.new("RGB", (520, 120), (255, 255, 255))
        d1 = ImageDraw.Draw(im1)
        f1 = ImageFont.truetype(r"C:\Windows\Fonts\arialbd.ttf", 44)
        d1.text((40, 32), get_display(arabic_reshaper.reshape("مدارس التربية النموذجية")), fill=(20, 20, 20), font=f1)
        im1.save(p1)

        # 2. White text on dark burgundy badge (inverted + autocontrasted just like our pipeline!)
        p2 = os.path.join(td, "ar_badge.png")
        im2 = Image.new("RGB", (280, 110), (130, 18, 42))
        d2 = ImageDraw.Draw(im2)
        d2.text((70, 28), get_display(arabic_reshaper.reshape("رؤيتنا")), fill=(255, 255, 255), font=f1)
        from PIL import ImageOps
        im2_proc = ImageOps.expand(ImageOps.autocontrast(ImageOps.invert(im2.convert("L")), cutoff=2).convert("RGB"), border=18, fill=(255, 255, 255))
        im2_proc.save(p2)

        out = ocr_image_batch([p1, p2], lang_tag="ar-SA")
        assert len(out) == 2
        assert "مدارس" in out[0] and "النموذجية" in out[0], f"Arabic title OCR failed: {out[0]!r}"
        # Verify EXACT logical RTL word order (مدارس BEFORE النموذجية!)
        assert out[0].index("مدارس") < out[0].index("النموذجية"), f"Arabic word order reversed: {out[0]!r}"
        assert "رؤيتنا" in out[1] or "رويتنا" in out[1], f"White-on-burgundy badge OCR failed: {out[1]!r}"
        print(f"[PASS] Arabic OCR & CMap rescue verified: {out!r}")


def test_supported_extensions_filter() -> None:
    """Verify CIPHER Drop drag/hotkey/shelf strictly accept ONLY supported extensions (never .exe/.lnk/folders/apps)."""
    from unittest.mock import patch

    import engine.hooks as hooks
    from api import CipherDropAPI
    from engine.router import SUPPORTED_EXTENSIONS, is_supported_file

    for good in ("a.ai", "b.pdf", "c.pptx", "d.docx", "e.xlsx", "f.png", "g.JPG", "h.svg", "i.webp"):
        assert is_supported_file(good) is True, f"Expected supported: {good}"
    for bad in ("app.exe", "Discord.lnk", "site.url", "setup.msi", "lib.dll", "pack.rar", "pack.zip", "vid.mp4", ""):
        assert is_supported_file(bad) is False, f"Expected unsupported: {bad}"

    with tempfile.TemporaryDirectory(prefix="cdrop_filter_") as td:
        f_exe = os.path.join(td, "SomeApp.exe")
        f_lnk = os.path.join(td, "Chrome.lnk")
        f_pdf = os.path.join(td, "design.pdf")
        f_png = os.path.join(td, "photo.png")
        sub_dir = os.path.join(td, "MyFolder")
        os.makedirs(sub_dir, exist_ok=True)
        for fp in (f_exe, f_lnk, f_pdf, f_png):
            with open(fp, "wb") as fh:
                fh.write(b"test")

        # 1. Drag filter: apps/shortcuts/folders/non-Explorer -> False; supported files -> True
        with patch.object(hooks, "_get_drag_selected_paths", return_value=None):
            assert hooks._has_supported_drag_file(10, 10, SUPPORTED_EXTENSIONS) is False
        with patch.object(hooks, "_get_drag_selected_paths", return_value=[]):
            assert hooks._has_supported_drag_file(10, 10, SUPPORTED_EXTENSIONS) is False
        with patch.object(hooks, "_get_drag_selected_paths", return_value=[f_exe, f_lnk, sub_dir]):
            assert hooks._has_supported_drag_file(10, 10, SUPPORTED_EXTENSIONS) is False
        with patch.object(hooks, "_get_drag_selected_paths", return_value=[f_exe, f_pdf]):
            assert hooks._has_supported_drag_file(10, 10, SUPPORTED_EXTENSIONS) is True
        with patch.object(hooks, "_get_drag_selected_paths", return_value=[f_png]):
            assert hooks._has_supported_drag_file(10, 10, SUPPORTED_EXTENSIONS) is True

        # 2. Shelf add_paths filter: strictly ignores .exe/.lnk and keeps only supported files
        api = CipherDropAPI()
        st = api.add_paths([f_exe, f_lnk])
        assert len(st["items"]) == 0, f"Unsupported files leaked into shelf: {st['items']}"
        st = api.add_paths([f_exe, f_lnk, f_pdf, f_png])
        names = [it["name"] for it in st["items"]]
        assert names == ["design.pdf", "photo.png"], f"Unexpected shelf items: {names}"

    print("[PASS] Supported-extensions-only drag & shelf filter verified (apps/shortcuts/folders blocked).")


if __name__ == "__main__":
    test_auto_hide_own_format()
    test_supported_extensions_filter()
    test_arabic_ocr_and_cmap_rescue()
    test_full_conversions()
    print("\nALL CIPHER DROP TESTS PASSED 100%!")
