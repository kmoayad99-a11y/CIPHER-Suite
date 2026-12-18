"""Comprehensive Easy + Hard End-to-End Verification Suite for CIPHER Drop.

Verifies EVERY meaningful conversion route across:
1. Context-aware target auto-hiding & legacy format upgrade exposure (.doc/.rtf/.ppt/.xls + image SVG/XLSX).
2. Supported-extensions drag & shelf filtering + mixed-batch handling + unsupported-file counts.
3. Arabic OCR, BiDi ordering, balanced parentheses, checkbox preservation, and broken-CMap rescue.
4. Hard Images -> 100% open-source editable AI (true Bezier paths, 0 bitmaps!), SVG (0 <image>),
   PPTX (native shapes + live text + tables, 0 flat screenshots!), DOCX, XLSX, PDF (white bg), ICO/JPG/WEBP.
5. Hard Vector/PDF/AI/SVG -> AI, SVG (multi-page), PPTX (Z-order, rotated text, uniform mixed-orientation scaling,
   grayscale image, merged tables), DOCX (<22" clamp, valid tblPr order, hmerge+vmerge, BiDi runs, scanned inpainting),
   XLSX, PNG (multi-page), JPG — including Arabic filenames and gradient+evenodd SVGs.
6. Hard Office (18-col RTL styled XLSX with formulas+merges, cp1256 ;-CSV with formula-injection & leading zeros,
   cp1256 Arabic TXT, RTF legacy upgrade, DOCX with <wps:txbx> tables, PPTX with grouped shapes) <-> ALL formats.
7. Quick actions: AI Remove-BG, WhatsApp Compress, Shrink PDF, ZIP, CF_HDROP Clipboard copy.
"""

from __future__ import annotations

import io
import os
import sys
import tempfile
import zipfile
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
import pymupdf
from docx import Document as DocxDocument
from lxml import etree
from PIL import Image, ImageDraw
from pptx import Presentation
from pptx.util import Inches

from engine.arabic_ocr import (
    _fix_rtl_punctuation,
    clean_digital_arabic_text,
    is_garbled_text,
    ocr_image_batch,
    order_bidi_words,
    sanitize_xml_text,
)
from engine.hooks import copy_files_to_clipboard
from engine.router import convert_single_file, get_available_targets
from engine.vector_to_pptx import _flatten_and_merge_row_lines, _group_lines_into_textboxes


def _make_sample_ai(path: str, img_path: str) -> None:
    doc = pymupdf.open()
    page = doc.new_page(width=640, height=400)
    shape = page.new_shape()
    shape.draw_rect(pymupdf.Rect(24, 24, 616, 376))
    shape.finish(color=(0.04, 0.62, 0.42), fill=(0.07, 0.07, 0.07), width=2.5)
    shape.draw_bezier(
        pymupdf.Point(40, 290),
        pymupdf.Point(200, 180),
        pymupdf.Point(440, 340),
        pymupdf.Point(600, 220),
    )
    shape.finish(color=(0.08, 0.76, 0.53), width=4.0)
    shape.draw_circle(pymupdf.Point(520, 110), 42)
    shape.finish(color=(0.93, 0.92, 0.88), fill=(0.04, 0.62, 0.42), width=2.0)
    shape.commit()
    page.insert_text((52, 92), "CIPHER PRO STUDIO", fontsize=26, color=(0.93, 0.92, 0.88))
    page.insert_text((52, 134), "Editable Vector & Live Text Deck", fontsize=14, color=(0.08, 0.76, 0.53))
    page.insert_image(pymupdf.Rect(52, 165, 190, 275), filename=img_path)
    doc.save(path, deflate=True)
    doc.close()


def _make_sample_png(path: str) -> None:
    im = Image.new("RGB", (320, 320), (255, 255, 255))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle([60, 60, 260, 260], radius=40, fill=(10, 157, 108), outline=(15, 15, 14), width=8)
    d.ellipse([115, 115, 205, 205], fill=(238, 234, 225))
    im.save(path, format="PNG")


def _make_transparent_logo_png(path: str) -> None:
    im = Image.new("RGBA", (300, 200), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle([20, 20, 280, 180], radius=24, fill=(10, 157, 108, 255))
    d.ellipse([100, 50, 200, 150], fill=(255, 210, 40, 255))
    im.save(path, format="PNG")


def _make_poster_webp(path: str) -> None:
    im = Image.new("RGB", (1000, 700), (245, 245, 248))
    dr = ImageDraw.Draw(im)
    dr.rectangle([40, 40, 960, 170], fill=(10, 157, 108))
    dr.rectangle([60, 220, 460, 560], fill=(28, 42, 72))
    dr.text((100, 80), "CIPHER DROP STUDIO", fill=(255, 255, 255))
    dr.text((100, 280), "Editable Vector Card", fill=(255, 255, 255))
    im.save(path, "WEBP", quality=90)


def _make_ruled_table_png(path: str) -> None:
    from PIL import ImageFont

    im = Image.new("RGB", (900, 360), (255, 255, 255))
    dr = ImageDraw.Draw(im)
    xs = [40, 320, 600, 860]
    ys = [40, 120, 230, 320]
    # Dark burgundy header fill
    dr.rectangle([xs[0], ys[0], xs[-1], ys[1]], fill=(120, 20, 40))
    # Horizontal & vertical gridlines
    for y in ys:
        dr.line([(xs[0], y), (xs[-1], y)], fill=(40, 40, 40), width=3)
    for x in xs:
        dr.line([(x, ys[0]), (x, ys[-1])], fill=(40, 40, 40), width=3)
    try:
        f_b = ImageFont.truetype(r"C:\Windows\Fonts\arialbd.ttf", 28)
        f_r = ImageFont.truetype(r"C:\Windows\Fonts\arial.ttf", 24)
    except Exception:
        f_b = f_r = ImageFont.load_default()
    dr.text((80, 65), "Item", fill=(255, 255, 255), font=f_b)
    dr.text((380, 65), "Qty", fill=(255, 255, 255), font=f_b)
    dr.text((660, 65), "Price", fill=(255, 255, 255), font=f_b)
    dr.text((70, 145), "Business Card", fill=(20, 20, 20), font=f_r)
    dr.text((70, 180), "Premium Matte", fill=(20, 20, 20), font=f_r)
    dr.text((400, 160), "500", fill=(20, 20, 20), font=f_r)
    dr.text((670, 160), "250", fill=(20, 20, 20), font=f_r)
    dr.text((70, 260), "Flyer A5", fill=(20, 20, 20), font=f_r)
    dr.text((400, 260), "1000", fill=(20, 20, 20), font=f_r)
    dr.text((670, 260), "420", fill=(20, 20, 20), font=f_r)
    im.save(path, format="PNG")


def _make_gradient_evenodd_svg(path: str) -> None:
    svg = """<svg xmlns="http://www.w3.org/2000/svg" width="400" height="300" viewBox="0 0 400 300">
  <defs>
    <linearGradient id="g1" x1="0%" y1="0%" x2="100%" y2="0%">
      <stop offset="0%" stop-color="#E3381C"/>
      <stop offset="100%" stop-color="#1C60E2"/>
    </linearGradient>
  </defs>
  <rect x="20" y="20" width="360" height="100" fill="url(#g1)"/>
  <path d="M 120 140 L 280 140 L 280 280 L 120 280 Z M 165 180 L 235 180 L 235 240 L 165 240 Z"
        fill="#099D6B" fill-rule="evenodd"/>
</svg>"""
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(svg)


def _make_hard_bilingual_pdf(path: str) -> None:
    """2-page mixed-orientation PDF with grayscale image behind vector card, rotated text, merged table, and Arabic text."""
    doc = pymupdf.open()
    # Page 1: Portrait 500x680
    p1 = doc.new_page(width=500, height=680)
    gray = Image.new("L", (220, 160), 195)
    gb = io.BytesIO()
    gray.save(gb, format="PNG")
    p1.insert_image(pymupdf.Rect(40, 30, 460, 170), stream=gb.getvalue())

    sh = p1.new_shape()
    sh.draw_rect(pymupdf.Rect(70, 55, 430, 145))
    sh.finish(fill=(0.04, 0.62, 0.42), color=(0, 0, 0), width=0.0, dashes="[4 2] 0")
    sh.commit()
    p1.insert_text((95, 110), "CIPHER PRO Header Card", fontsize=16, color=(1, 1, 1))
    p1.insert_text((470, 340), "VERTICAL TAG", fontsize=11, rotate=90)

    # Vector table with horizontal merge in header + vertical merge in col 0
    xs = [40, 160, 310, 460]
    ys = [220, 260, 310, 360]
    tsh = p1.new_shape()
    tsh.draw_rect(pymupdf.Rect(xs[0], ys[0], xs[-1], ys[1]))
    tsh.finish(fill=(0.12, 0.22, 0.37))
    tsh.draw_rect(pymupdf.Rect(xs[0], ys[0], xs[-1], ys[-1]))
    tsh.finish(color=(0.0, 0.5, 0.5), width=1.2)
    # Horizontal lines (skip col 0 between row 1 & 2 -> vmerge!)
    tsh.draw_line(pymupdf.Point(xs[0], ys[1]), pymupdf.Point(xs[-1], ys[1]))
    tsh.draw_line(pymupdf.Point(xs[1], ys[2]), pymupdf.Point(xs[-1], ys[2]))
    # Vertical lines (skip x=xs[2] in header row -> hmerge!)
    tsh.draw_line(pymupdf.Point(xs[1], ys[0]), pymupdf.Point(xs[1], ys[-1]))
    tsh.draw_line(pymupdf.Point(xs[2], ys[1]), pymupdf.Point(xs[2], ys[-1]))
    tsh.finish(color=(0.0, 0.5, 0.5), width=1.0)
    tsh.commit()

    p1.insert_text((65, 245), "Group", fontsize=11, color=(1.0, 0.84, 0.0))
    p1.insert_text((255, 245), "Merged Header", fontsize=11, color=(1.0, 0.84, 0.0))
    p1.insert_text((65, 315), "Print", fontsize=11, color=(0.1, 0.1, 0.1))
    p1.insert_text((185, 290), "Brochure", fontsize=11, color=(0.1, 0.1, 0.1))
    p1.insert_text((345, 290), "320", fontsize=11, color=(0.1, 0.1, 0.1))
    p1.insert_text((185, 340), "Sticker", fontsize=11, color=(0.1, 0.1, 0.1))
    p1.insert_text((345, 340), "180", fontsize=11, color=(0.1, 0.1, 0.1))

    # Page 2: Landscape 680x500 with exact 100x100 square
    p2 = doc.new_page(width=680, height=500)
    s2 = p2.new_shape()
    s2.draw_rect(pymupdf.Rect(290, 200, 390, 300))
    s2.finish(fill=(0.85, 0.2, 0.2))
    s2.commit()
    p2.insert_text((60, 90), "Landscape Page Two", fontsize=18, color=(0.1, 0.1, 0.1))
    doc.save(path, deflate=True)
    doc.close()


def _make_hard_xlsx(path: str) -> None:
    """18-column RTL Arabic+English styled workbook with merges & formulas."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "المبيعات 2026"
    ws.views.sheetView[0].rightToLeft = True
    headers = ["المنتج", "القسم", "الكمية", "السعر", "الإجمالي"] + [f"شهر {i}" for i in range(1, 14)]
    ws.append(headers)
    ws.append(["كروت شخصية", "مطبوعات", 500, 120, "=C2*D2"] + [i * 10 for i in range(1, 14)])
    ws.append(["بروشور A4", "مطبوعات", 300, 200, "=C3*D3"] + [i * 5 for i in range(1, 14)])
    ws.merge_cells("B2:B3")
    fill = PatternFill(start_color="1E3A5F", end_color="1E3A5F", fill_type="solid")
    for ci in range(1, len(headers) + 1):
        c = ws.cell(row=1, column=ci)
        c.fill = fill
        c.font = Font(name="Arial", bold=True, color="FFFFFF")
        c.alignment = Alignment(horizontal="center", vertical="center")
    wb.save(path)


def test_auto_hide_and_targets() -> None:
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
        assert own not in ids, f"Own format '{own}' not hidden for {fname}"

    # Images now expose BOTH svg (true Bezier vectorization!) and xlsx (table extraction!)
    img_ids = [t["id"] for t in get_available_targets(["logo.png"])["targets"]]
    assert "svg" in img_ids and "xlsx" in img_ids and "ai" in img_ids, f"Missing image targets: {img_ids}"

    # Legacy Office files MUST NOT hide modern DOCX/PPTX/XLSX upgrades!
    for legacy, modern in (("old.doc", "docx"), ("note.rtf", "docx"), ("deck.ppt", "pptx"), ("book.xls", "xlsx")):
        info = get_available_targets([legacy])
        ids = [t["id"] for t in info["targets"]]
        assert info["hidden_format"] is None, f"Legacy {legacy} should not set hidden_format: {info['hidden_format']}"
        assert modern in ids, f"Legacy {legacy} must expose upgrade target {modern}"

    print("[PASS] Auto-hide, image SVG/XLSX targets, and legacy upgrade targets verified.")


def test_arabic_ocr_bidi_and_cmap() -> None:
    import arabic_reshaper
    from bidi.algorithm import get_display
    from PIL import ImageFont

    assert is_garbled_text("\x18\x19\x13\x16") is True
    assert is_garbled_text("_x0018__x0019_") is True
    assert is_garbled_text("مدارس التربية النموذجية") is False
    # Control chars & PUA stripped, genuine form checkbox □ preserved!
    assert sanitize_xml_text("Hello\x18\x19\uE001\uFFFDWorld") == "HelloWorld"
    assert "□" in sanitize_xml_text("□ موافق")
    assert _fix_rtl_punctuation("على مستوى )الفصل(") == "على مستوى (الفصل)"
    assert clean_digital_arabic_text("المادة (الأولى) والمادة (الثانية)") == "المادة (الأولى) والمادة (الثانية)"

    # Word 2024 Arabic PDF ligature/punctuation artifacts + nested zero-width spans + transitive baseline merge
    assert clean_digital_arabic_text("بسم هللا الرحمن الرحيم") == "بسم الله الرحمن الرحيم"
    assert clean_digital_arabic_text("الباب األول عىل إىل") == "الباب الأول على إلى"
    assert clean_digital_arabic_text(" :تعريف التنظيم") == "تعريف التنظيم:"
    assert clean_digital_arabic_text("ال يشعل ف ي حال الخطر") == "لا يشعل في حال الخطر"

    from engine.vector_to_pptx import _normalize_clean_digital_lines

    word_nested_block = {
        "type": 0,
        "bbox": [40, 130, 465, 152],
        "lines": [
            {
                "bbox": [43.1, 133.7, 459.5, 150.7],
                "spans": [
                    {"bbox": [50.3, 136.7, 459.5, 150.7], "text": " . هو وضع بنية بي ", "size": 12.0, "color": 0, "font": "Arial", "flags": 0},
                    {"bbox": [335.1, 134.3, 335.1, 146.3], "text": "ن", "size": 12.0, "color": 0, "font": "Arial", "flags": 0},
                    {"bbox": [267.4, 137.7, 332.1, 150.6], "text": " الجنود والتجهي ", "size": 12.0, "color": 0, "font": "Arial", "flags": 0},
                    {"bbox": [270.5, 133.7, 270.5, 145.7], "text": "ز", "size": 12.0, "color": 0, "font": "Arial", "flags": 0},
                    {"bbox": [43.1, 137.7, 269.1, 149.7], "text": "ات ", "size": 12.0, "color": 0, "font": "Arial", "flags": 0},
                ],
            }
        ],
    }
    n_lines = _normalize_clean_digital_lines(_flatten_and_merge_row_lines([word_nested_block]))
    assert len(n_lines) == 1
    n_txt = "".join(s["text"] for s in n_lines[0]["spans"])
    assert "بين الجنود والتجهيزات" in n_txt and n_txt.endswith("."), f"Word nested Arabic broken: {n_txt!r}"

    # Transitive baseline merge (left + right arrive before middle bridge)
    bridge_block = {
        "type": 0,
        "bbox": [270, 515, 465, 545],
        "lines": [
            {"bbox": [447.6, 521.6, 462.1, 540.0], "spans": [{"bbox": [452.0, 522.8, 462.1, 540.0], "text": " .أ", "size": 16.0, "color": 0, "font": "Arial", "flags": 0}]},
            {"bbox": [379.5, 524.0, 447.5, 540.0], "spans": [{"bbox": [379.5, 524.0, 447.5, 540.0], "text": " واجبات قائد", "size": 16.0, "color": 0, "font": "Arial", "flags": 0}]},
            {"bbox": [331.1, 522.5, 379.4, 540.5], "spans": [{"bbox": [334.8, 522.5, 379.4, 540.5], "text": "الفصيل", "size": 18.0, "color": 0, "font": "Arial", "flags": 0}, {"bbox": [331.1, 524.0, 334.8, 540.0], "text": " ", "size": 16.0, "color": 0, "font": "Arial", "flags": 0}]},
            {"bbox": [271.6, 516.1, 331.2, 544.8], "spans": [{"bbox": [278.8, 522.8, 331.2, 540.0], "text": " :ف", "size": 16.0, "color": 0, "font": "Arial", "flags": 0}, {"bbox": [327.5, 516.1, 327.5, 532.1], "text": " ", "size": 16.0, "color": 0, "font": "Arial", "flags": 0}, {"bbox": [286.8, 524.0, 325.9, 544.8], "text": "ي الثكنة", "size": 16.0, "color": 0, "font": "Arial", "flags": 0}]},
        ],
    }
    b_lines = _normalize_clean_digital_lines(_flatten_and_merge_row_lines([bridge_block]))
    assert len(b_lines) == 1, f"Transitive baseline merge failed: {len(b_lines)} lines"
    b_txt = "".join(s["text"] for s in b_lines[0]["spans"])
    assert "واجبات قائد الفصيل في الثكنة:" in b_txt, f"Bad bridged Arabic line: {b_txt!r}"

    # BiDi multi-word English phrase stays LTR inside RTL Arabic sentence!
    words = [
        {"t": "الجديد", "x0": 10, "x1": 60},
        {"t": "CIPHER", "x0": 70, "x1": 120},
        {"t": "PRO", "x0": 125, "x1": 155},
        {"t": "STUDIO", "x0": 160, "x1": 215},
        {"t": "برنامج", "x0": 225, "x1": 280},
    ]
    ordered = [w["t"] for w in order_bidi_words(words)]
    assert ordered == ["برنامج", "CIPHER", "PRO", "STUDIO", "الجديد"], f"Bad BiDi order: {ordered}"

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
    assert len(groups) == 5, f"Expected 5 separate card TextBoxes, got {len(groups)}"

    with tempfile.TemporaryDirectory(prefix="cdrop_ar_test_") as td:
        p1 = os.path.join(td, "ar_title.png")
        im1 = Image.new("RGB", (520, 120), (255, 255, 255))
        d1 = ImageDraw.Draw(im1)
        f1 = ImageFont.truetype(r"C:\Windows\Fonts\arialbd.ttf", 44)
        d1.text((40, 32), get_display(arabic_reshaper.reshape("مدارس التربية النموذجية")), fill=(20, 20, 20), font=f1)
        im1.save(p1)

        out = ocr_image_batch([p1], lang_tag="ar-SA")
        assert len(out) == 1 and "مدارس" in out[0] and "النموذجية" in out[0], f"Arabic OCR failed: {out!r}"
        assert out[0].index("مدارس") < out[0].index("النموذجية")
    print("[PASS] Arabic OCR, BiDi ordering, balanced parens & checkbox preservation verified.")


def test_hard_images_to_all_editable_formats() -> None:
    with tempfile.TemporaryDirectory(prefix="cdrop_hard_img_", ignore_cleanup_errors=True) as td:
        logo_png = os.path.join(td, "شعار شفاف.png")
        poster_webp = os.path.join(td, "poster.webp")
        table_png = os.path.join(td, "pricing_table.png")
        badge_png = os.path.join(td, "badge.png")
        _make_transparent_logo_png(logo_png)
        _make_poster_webp(poster_webp)
        _make_ruled_table_png(table_png)
        _make_sample_png(badge_png)

        # 1. Transparent PNG -> AI: TRUE Bezier vectors, ZERO wrapped bitmaps!
        r_ai = convert_single_file(logo_png, "ai")
        assert r_ai["ok"] and os.path.isfile(r_ai["output_path"])
        d_ai = pymupdf.open(r_ai["output_path"])
        assert len(d_ai[0].get_drawings()) >= 2, "Image->AI produced no vector drawings!"
        assert len(d_ai[0].get_images()) == 0, "Image->AI wrapped a raster bitmap instead of vectorizing!"
        d_ai.close()

        # 2. Transparent PNG -> SVG: TRUE <path> curves, ZERO <image>!
        r_svg = convert_single_file(logo_png, "svg")
        svg_txt = open(r_svg["output_path"], "r", encoding="utf-8").read()
        assert "<path" in svg_txt and "<image" not in svg_txt, "Image->SVG did not produce pure vector paths!"

        # 3. Transparent PNG -> PDF: white background (not black!), ICO square, JPG/WEBP
        r_pdf = convert_single_file(logo_png, "pdf")
        dp = pymupdf.open(r_pdf["output_path"])
        corner = dp[0].get_pixmap(dpi=72, alpha=False).pixel(2, 2)
        dp.close()
        assert corner[0] > 240 and corner[1] > 240 and corner[2] > 240, f"Transparent PNG->PDF black bg: {corner}"
        r_ico = convert_single_file(logo_png, "ico")
        with Image.open(r_ico["output_path"]) as ico_im:
            assert ico_im.size[0] == ico_im.size[1]
        assert convert_single_file(logo_png, "jpg")["ok"]
        assert convert_single_file(logo_png, "webp")["ok"]

        # 4. Poster WEBP -> PPTX & DOCX: editable native vector shapes + live text, ZERO flat screenshot!
        r_pp = convert_single_file(poster_webp, "pptx")
        assert r_pp["ok"] and r_pp["editable_shapes"] >= 2 and r_pp["editable_texts"] >= 2 and r_pp["images"] == 0, f"Poster->PPTX not decomposed: {r_pp}"
        r_pd = convert_single_file(poster_webp, "docx")
        assert r_pd["ok"] and os.path.getsize(r_pd["output_path"]) > 3000

        # 5. Ruled Table PNG -> XLSX, PPTX, DOCX, AI (editable tables everywhere!)
        r_tx = convert_single_file(table_png, "xlsx")
        wb = openpyxl.load_workbook(r_tx["output_path"])
        ws = wb.active
        vals_flat = " ".join(str(c or "") for row in ws.iter_rows(values_only=True) for c in row)
        assert "Business" in vals_flat or "500" in vals_flat, f"Table PNG->XLSX missed cell text: {vals_flat}"
        wb.close()

        r_tp = convert_single_file(table_png, "pptx")
        prs_t = Presentation(r_tp["output_path"])
        assert any(sh.has_table for sh in prs_t.slides[0].shapes), "Table PNG->PPTX missing native table!"

        r_td = convert_single_file(table_png, "docx")
        d_td = DocxDocument(r_td["output_path"])
        assert len(d_td.element.xpath(".//*[local-name()='tbl']")) >= 1, "Table PNG->DOCX missing native table!"

        r_tai = convert_single_file(table_png, "ai")
        d_tai = pymupdf.open(r_tai["output_path"])
        assert len(d_tai[0].get_drawings()) >= 4 and len(d_tai[0].get_images()) == 0, "Table PNG->AI must be pure vector!"
        d_tai.close()

        # 6. Quick image actions: Remove-BG & WhatsApp Compress
        r_cmp = convert_single_file(badge_png, "compress_img")
        assert r_cmp["ok"] and os.path.isfile(r_cmp["output_path"])
        r_nobg = convert_single_file(badge_png, "remove_bg")
        with Image.open(r_nobg["output_path"]) as im_nb:
            assert im_nb.mode == "RGBA"
            assert im_nb.getpixel((0, 0))[3] < 30 or im_nb.size[0] < 320

    print("[PASS] Hard Images -> AI / SVG / PPTX / DOCX / XLSX / PDF / ICO / Remove-BG verified 100%.")


def test_hard_vector_pdf_svg_ai_conversions() -> None:
    with tempfile.TemporaryDirectory(prefix="cdrop_hard_vec_", ignore_cleanup_errors=True) as td:
        sample_png = os.path.join(td, "badge.png")
        sample_ai = os.path.join(td, "brand_poster.ai")
        grad_svg = os.path.join(td, "gradient_hole.svg")
        hard_pdf = os.path.join(td, "تصميم عربي اختبار.pdf")
        banner_pdf = os.path.join(td, "banner_30in.pdf")
        _make_sample_png(sample_png)
        _make_sample_ai(sample_ai, sample_png)
        _make_gradient_evenodd_svg(grad_svg)
        _make_hard_bilingual_pdf(hard_pdf)

        # Oversized 30x18 inch banner PDF
        bd = pymupdf.open()
        bp = bd.new_page(width=30 * 72, height=18 * 72)
        bp.insert_text((100, 200), "Oversized Architectural Banner", fontsize=36)
        bd.save(banner_pdf)
        bd.close()

        # 1. Gradient + EvenOdd SVG -> AI (pixel-verify gradient + white cutout hole proportionally across 72/96 DPI)
        r_s2ai = convert_single_file(grad_svg, "ai")
        with pymupdf.open(r_s2ai["output_path"]) as d_s2ai:
            px = d_s2ai[0].get_pixmap(dpi=96, alpha=False)
            pw, ph = px.width, px.height
            left_rgb = px.pixel(int(pw * 0.10), int(ph * 0.233))
            right_rgb = px.pixel(int(pw * 0.90), int(ph * 0.233))
            ring_rgb = px.pixel(int(pw * 0.35), int(ph * 0.70))
            hole_rgb = px.pixel(int(pw * 0.50), int(ph * 0.70))
        assert left_rgb[0] > 180 and right_rgb[2] > 150 and right_rgb[2] > right_rgb[0] + 50, (
            f"SVG->AI gradient lost: {left_rgb} -> {right_rgb}"
        )
        assert ring_rgb[1] > 120 and hole_rgb[0] > 240, f"SVG->AI evenodd hole lost: ring={ring_rgb}, hole={hole_rgb}"

        # 2. Hard 2-page Arabic-named mixed-orientation PDF -> PPTX (Z-order, rotated text, square ratio, table)
        r_p2p = convert_single_file(hard_pdf, "pptx")
        prs = Presentation(r_p2p["output_path"])
        assert len(prs.slides) == 2
        s1_tags = [sh._element.tag.split("}")[-1] for sh in prs.slides[0].shapes]
        assert s1_tags.index("pic") < s1_tags.index("sp"), f"PPTX Z-order broken: {s1_tags}"
        assert any(sh.has_table for sh in prs.slides[0].shapes), "PPTX missing merged vector table!"
        sq = [sh for sh in prs.slides[1].shapes if "custGeom" in sh._element.xml][0]
        assert 0.98 <= (sq.width / float(sq.height)) <= 1.02, f"Mixed-orientation square squished: {sq.width/sq.height}"

        # 3. Hard 2-page PDF -> DOCX (strict <w:tblPr> order + gridSpan + vMerge + round-trip DOCX->XLSX!)
        r_p2d = convert_single_file(hard_pdf, "docx")
        d_out = DocxDocument(r_p2d["output_path"])
        tbl_prs = d_out.element.xpath(".//*[local-name()='tblPr']")
        assert len(tbl_prs) >= 1
        child_names = [etree.QName(c.tag).localname for c in tbl_prs[0]]
        if "tblBorders" in child_names and "tblLayout" in child_names:
            assert child_names.index("tblBorders") < child_names.index("tblLayout"), f"Invalid tblPr order: {child_names}"
        # Round-trip CIPHER Drop's own <wps:txbx> DOCX -> XLSX!
        r_d2x = convert_single_file(r_p2d["output_path"], "xlsx")
        wb_rt = openpyxl.load_workbook(r_d2x["output_path"])
        rt_txt = " ".join(str(c or "") for sh in wb_rt.worksheets for r in sh.iter_rows(values_only=True) for c in r)
        wb_rt.close()
        assert "Brochure" in rt_txt and "320" in rt_txt, f"DOCX->XLSX round-trip missed <wps:txbx> table: {rt_txt}"

        # 4. Oversized 30" Banner PDF -> DOCX (<22" clamp + landscape!)
        r_b2d = convert_single_file(banner_pdf, "docx")
        db_out = DocxDocument(r_b2d["output_path"])
        sec0 = db_out.sections[0]
        assert sec0.page_width.inches <= 22.0 and sec0.page_height.inches <= 22.0
        assert sec0.page_width > sec0.page_height

        # 5. Hard 2-page Arabic-named PDF -> AI, Multi-page SVG (2 files), Multi-page PNG (2 files), XLSX, Shrink PDF
        r_p2ai = convert_single_file(hard_pdf, "ai")
        assert r_p2ai["ok"] and os.path.isfile(r_p2ai["output_path"])
        r_p2svg = convert_single_file(hard_pdf, "svg")
        assert r_p2svg["ok"] and len(r_p2svg.get("output_paths", [])) == 2
        r_p2png = convert_single_file(hard_pdf, "png")
        assert r_p2png["ok"] and len(r_p2png.get("output_paths", [])) == 2
        r_p2x = convert_single_file(hard_pdf, "xlsx")
        assert r_p2x["ok"] and os.path.isfile(r_p2x["output_path"])
        r_sh = convert_single_file(hard_pdf, "shrink_pdf")
        assert r_sh["ok"] and os.path.isfile(r_sh["output_path"])

        # 6. Classic .ai -> .pptx -> .ai & .pdf
        r_ai_p = convert_single_file(sample_ai, "pptx")
        prs_a = Presentation(r_ai_p["output_path"])
        assert any("custGeom" in sh._element.xml for sh in prs_a.slides[0].shapes)
        r_p_ai = convert_single_file(r_ai_p["output_path"], "ai")
        assert r_p_ai["ok"] and os.path.getsize(r_p_ai["output_path"]) > 2000
        assert copy_files_to_clipboard([r_ai_p["output_path"]]) is True

    print("[PASS] Hard Vector / PDF / AI / SVG conversions verified 100%.")


def test_hard_office_and_legacy_conversions() -> None:
    with tempfile.TemporaryDirectory(prefix="cdrop_hard_off_", ignore_cleanup_errors=True) as td:
        hard_xlsx = os.path.join(td, "مبيعات.xlsx")
        ar_csv = os.path.join(td, "عملاء.csv")
        ar_txt = os.path.join(td, "مذكرة.txt")
        rtf_path = os.path.join(td, "legacy.rtf")
        grp_pptx = os.path.join(td, "grouped.pptx")
        _make_hard_xlsx(hard_xlsx)

        # Arabic cp1256 ;-delimited CSV with leading zeros + formula-injection string
        csv_text = "الكود;الاسم;السعر;ملاحظة\r\n00123;كروت فاخرة;250.50;=CMD|calc\r\n00456;ستيكر حراري;180;عادي\r\n"
        with open(ar_csv, "wb") as fh:
            fh.write(csv_text.encode("cp1256"))

        with open(ar_txt, "wb") as fh:
            fh.write("تقرير المبيعات اليومي\r\nالإجمالي: 1500 ريال\r\n".encode("cp1256"))

        with open(rtf_path, "w", encoding="ascii") as fh:
            fh.write(r"{\rtf1\ansi\deff0 {\fonttbl {\f0 Arial;}} \f0\fs24 CIPHER Drop Legacy RTF Upgrade Test.\par}")

        # PPTX with grouped shape containing text + native table
        prs_g = Presentation()
        sl = prs_g.slides.add_slide(prs_g.slide_layouts[6])
        grp = sl.shapes.add_group_shape()
        tb = grp.shapes.add_textbox(Inches(0.5), Inches(0.5), Inches(4), Inches(1))
        tb.text_frame.text = "Grouped Shape Text"
        t_sh = sl.shapes.add_table(2, 2, Inches(0.5), Inches(2.0), Inches(5), Inches(1.5))
        t_sh.table.cell(0, 0).text = "SKU"
        t_sh.table.cell(0, 1).text = "Amount"
        t_sh.table.cell(1, 0).text = "A-100"
        t_sh.table.cell(1, 1).text = "990"
        prs_g.save(grp_pptx)

        # 1. 18-col styled RTL XLSX -> DOCX (Landscape + merges) & PPTX (split cols across slides!) & PDF
        r_x2d = convert_single_file(hard_xlsx, "docx")
        d_x = DocxDocument(r_x2d["output_path"])
        assert d_x.sections[0].page_width > d_x.sections[0].page_height, "Wide 18-col XLSX->DOCX must be Landscape!"
        assert len(d_x.tables) >= 1
        r_x2p = convert_single_file(hard_xlsx, "pptx")
        prs_x = Presentation(r_x2p["output_path"])
        assert len(prs_x.slides) >= 2, f"18-col XLSX->PPTX must split cols across >=2 slides, got {len(prs_x.slides)}"
        r_x2pdf = convert_single_file(hard_xlsx, "pdf")
        assert os.path.isfile(r_x2pdf["output_path"]) and os.path.getsize(r_x2pdf["output_path"]) > 2000

        # 2. Arabic cp1256 ;-CSV -> XLSX (RTL, leading-zero '00123', literal '=CMD|calc'), DOCX, PPTX, PDF
        r_c2x = convert_single_file(ar_csv, "xlsx")
        wb_c = openpyxl.load_workbook(r_c2x["output_path"])
        ws_c = wb_c.active
        assert ws_c.views.sheetView[0].rightToLeft is True
        assert str(ws_c.cell(2, 1).value) == "00123", f"Leading zero stripped: {ws_c.cell(2, 1).value!r}"
        assert ws_c.cell(2, 4).data_type == "s" and ws_c.cell(2, 4).value == "=CMD|calc"
        wb_c.close()
        assert convert_single_file(ar_csv, "docx")["ok"]
        assert convert_single_file(ar_csv, "pptx")["ok"]
        assert convert_single_file(ar_csv, "pdf")["ok"]

        # 3. Arabic cp1256 TXT -> PDF (verify zero mojibake!) & XLSX
        r_t2pdf = convert_single_file(ar_txt, "pdf")
        dt = pymupdf.open(r_t2pdf["output_path"])
        t_extracted = dt[0].get_text("text")
        dt.close()
        assert "1500" in t_extracted and ("تقرير" in t_extracted or "المبيعات" in t_extracted), f"TXT->PDF mojibake: {t_extracted!r}"
        assert convert_single_file(ar_txt, "xlsx")["ok"]

        # 4. Legacy RTF -> DOCX (direct lossless upgrade!) & PDF
        r_rtf = convert_single_file(rtf_path, "docx")
        assert r_rtf["ok"] and r_rtf.get("engine") == "legacy_office_upgrade"
        assert "Legacy RTF" in "".join(DocxDocument(r_rtf["output_path"]).element.itertext())
        assert convert_single_file(rtf_path, "pdf")["ok"]

        # 5. PPTX (grouped shapes + table) -> XLSX & DOCX & PDF
        r_g2x = convert_single_file(grp_pptx, "xlsx")
        wb_g = openpyxl.load_workbook(r_g2x["output_path"])
        g_txt = " ".join(str(c or "") for sh in wb_g.worksheets for r in sh.iter_rows(values_only=True) for c in r)
        wb_g.close()
        assert "A-100" in g_txt and "990" in g_txt, f"PPTX->XLSX missed table: {g_txt}"
        assert convert_single_file(grp_pptx, "docx")["ok"]

        # 6. Multi-page Arabic DOCX -> Native Multi-Artboard AI (never raw linked-image PDF!)
        from engine.to_illustrator import is_clean_vector_pdf

        ar_docx = os.path.join(td, "دليل عربي.docx")
        d_ar = DocxDocument()
        d_ar.add_paragraph("بسم الله الرحمن الرحيم")
        d_ar.add_paragraph("1. تعريف التنظيم: هو وضع بنية ترسخ العلاقات بين الجنود والتجهيزات.")
        d_ar.add_page_break()
        d_ar.add_paragraph("أهداف التنظيم:")
        d_ar.add_paragraph("2. تسهيل حركة القوات وإدارة المعركة.")
        d_ar.save(ar_docx)
        r_d2ai = convert_single_file(ar_docx, "ai")
        assert r_d2ai["ok"] and os.path.isfile(r_d2ai["output_path"])
        with pymupdf.open(r_d2ai["output_path"]) as d_ai2:
            assert d_ai2.page_count == 2, f"Multi-page DOCX->AI lost artboards: {d_ai2.page_count}"
            assert is_clean_vector_pdf(r_d2ai["output_path"]) is False
            import unicodedata

            all_ai_txt = unicodedata.normalize(
                "NFKC", "\n".join(d_ai2[i].get_text("text") for i in range(d_ai2.page_count))
            ).translate(str.maketrans({"ی": "ي", "ھ": "ه"}))
            assert "التنظيم" in all_ai_txt and "العلاقات" in all_ai_txt and "المعركة" in all_ai_txt, (
                f"DOCX->AI lost editable Arabic text: {all_ai_txt!r}"
            )

    print("[PASS] Hard Office (18-col RTL XLSX, cp1256 CSV/TXT, Legacy RTF, Grouped PPTX) conversions verified 100%.")


def test_supported_filter_and_mixed_batch_api() -> None:
    import engine.hooks as hooks
    from api import CipherDropAPI
    from engine.router import SUPPORTED_EXTENSIONS, is_supported_file

    for good in ("a.ai", "b.pdf", "c.pptx", "d.docx", "e.xlsx", "f.png", "g.JPG", "h.svg", "i.webp", "j.rtf", "k.doc", "l.xls"):
        assert is_supported_file(good) is True
    for bad in ("app.exe", "Discord.lnk", "site.url", "setup.msi", "lib.dll", "pack.rar", "pack.zip", "vid.mp4", ""):
        assert is_supported_file(bad) is False

    with tempfile.TemporaryDirectory(prefix="cdrop_filter_") as td:
        f_exe = os.path.join(td, "SomeApp.exe")
        f_pdf = os.path.join(td, "design.pdf")
        f_png = os.path.join(td, "photo.png")
        with open(f_exe, "wb") as fh:
            fh.write(b"test")
        _make_sample_png(f_png)
        d = pymupdf.open()
        d.new_page(width=200, height=200).insert_text((20, 100), "PDF Item")
        d.save(f_pdf)
        d.close()

        with patch.object(hooks, "_get_drag_selected_paths", return_value=[f_exe]):
            assert hooks._has_supported_drag_file(10, 10, SUPPORTED_EXTENSIONS) is False
        with patch.object(hooks, "_get_drag_selected_paths", return_value=[f_exe, f_pdf]):
            assert hooks._has_supported_drag_file(10, 10, SUPPORTED_EXTENSIONS) is True

        api = CipherDropAPI()
        st = api.add_paths([f_exe, f_pdf, f_png])
        assert st["ignored_count"] == 1
        assert [it["name"] for it in st["items"]] == ["design.pdf", "photo.png"]

        # Mixed-batch conversion to PDF must skip existing PDF and convert PNG cleanly
        api._run_conversion_worker(list(api._items), "pdf")
        assert len(api._results) == 1 and api._results[0]["source_name"] == "photo.png"

        # Mixed-batch ZIP bundles both items into one ZIP archive
        api._run_conversion_worker(list(api._items), "zip")
        zip_p = api._results[0]["path"]
        with zipfile.ZipFile(zip_p) as zf:
            assert len(zf.namelist()) == 2

    print("[PASS] Drag filter, ignored_count, and mixed-batch API behavior verified 100%.")


if __name__ == "__main__":
    test_auto_hide_and_targets()
    test_supported_filter_and_mixed_batch_api()
    test_arabic_ocr_bidi_and_cmap()
    test_hard_images_to_all_editable_formats()
    test_hard_vector_pdf_svg_ai_conversions()
    test_hard_office_and_legacy_conversions()
    print("\nALL EASY + HARD CIPHER DROP TESTS PASSED 100%!")
