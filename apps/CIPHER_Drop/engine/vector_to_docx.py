"""Flagship 100% Native Editable Vector (.ai / .pdf / .eps / .svg) -> Word (.docx) Engine.

Builds TRUE NATIVE EDITABLE Microsoft Word OOXML objects (NEVER flat full-page screenshots!):
1. Every vector shape / Bezier curve / frame / badge / diamond / card -> TRUE native editable Word DrawingML shape
   (`<wps:wsp><a:custGeom>`) in exact painter's Z-order — clickable, movable, recolorable & resizable directly in Word!
2. Every embedded raster image (logos, icons, illustrations) -> Independent movable `<pic:pic>` preserving alpha transparency.
3. Every detectable grid table -> TRUE native editable Microsoft Word Table (`<w:tbl>`) with RTL column order
   (`<w:bidiVisual/>`), exact column widths, row heights, vertical merges (`<w:vMerge>`), header fills, colored borders,
   and ready-to-type RTL cells!
4. Complex / non-grid artistic tables that cannot be cleanly modeled as `<w:tbl>` -> crisp cropped graphic of ONLY that
   table + an editable transparent TextBox placed inside EVERY single cell so every cell can be clicked and typed in!
5. Every text heading, badge, card label & paragraph -> TRUE native editable Word TextBox (`<wps:wsp txBox="1">`) with
   accurate RTL right-alignment, zero clipping (`lineRule="atLeast"` + `<a:spAutoFit/>`), and 480 DPI broken-CMap Arabic OCR rescue!
"""

from __future__ import annotations

from collections import Counter
import io
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from typing import Any

import pymupdf
from lxml import etree
from PIL import Image

from .arabic_ocr import (
    has_arabic,
    is_garbled_text,
    render_page_design_only_image,
    sanitize_xml_text,
)
from .font_registry import resolve_font_spec
from .image_to_editable import build_tight_text_erase_mask, inpaint_text_regions
from .vector_to_pptx import (
    _compute_items_bounds,
    _extract_image_stream,
    _extract_inline_graphic_stream,
    _flatten_and_merge_row_lines,
    _group_lines_into_textboxes,
    _optimize_pil_image_bytes,
    _pick_best_fallback_font,
    _recompress_ooxml_zip,
    _rescue_garbled_lines_on_page,
    _rgb_tuple_to_hex,
    open_as_vector_pdf,
)


EMU_PER_PT = 12700
TWIPS_PER_PT = 20

# Word OOXML namespaces for native DrawingML shapes, images, tables & editable TextBoxes (<wps:wsp>)
_NS_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_NS_WP = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
_NS_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_NS_PIC = "http://schemas.openxmlformats.org/drawingml/2006/picture"
_NS_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_NS_WPS = "http://schemas.microsoft.com/office/word/2010/wordprocessingShape"


def _suppress_word_pdf_warning() -> None:
    """Suppress Microsoft Word's modal 'Word will now convert your PDF...' dialog so COM automation never hangs."""
    try:
        import winreg

        for ver in ("16.0", "15.0"):
            key_path = rf"Software\Microsoft\Office\{ver}\Word\Options"
            try:
                key = winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE)
                winreg.SetValueEx(key, "DisableConvertPdfWarning", 0, winreg.REG_DWORD, 1)
                winreg.CloseKey(key)
            except Exception:
                pass
    except Exception:
        pass


def _word_com_pdf_to_docx(pdf_path: str, out_docx: str, timeout_s: float = 25.0) -> bool:
    """Use installed Microsoft Word's native PDF Reflow engine for clean Unicode PDFs, with strict timeout."""
    _suppress_word_pdf_warning()

    worker_code = (
        "import os, sys, pythoncom, win32com.client\n"
        "src, dst = sys.argv[1], sys.argv[2]\n"
        "pythoncom.CoInitialize()\n"
        "word = doc = None\n"
        "try:\n"
        "    word = win32com.client.DispatchEx('Word.Application')\n"
        "    word.Visible = False\n"
        "    word.DisplayAlerts = 0\n"
        "    try: word.AutomationSecurity = 3\n"
        "    except Exception: pass\n"
        "    doc = word.Documents.Open(os.path.abspath(src), ConfirmConversions=False, ReadOnly=True, AddToRecentFiles=False, NoEncodingDialog=True)\n"
        "    os.makedirs(os.path.dirname(os.path.abspath(dst)), exist_ok=True)\n"
        "    doc.SaveAs2(os.path.abspath(dst), FileFormat=16)\n"
        "finally:\n"
        "    if doc is not None:\n"
        "        try: doc.Close(False)\n"
        "        except Exception: pass\n"
        "    if word is not None:\n"
        "        try: word.Quit(False)\n"
        "        except Exception: pass\n"
        "    pythoncom.CoUninitialize()\n"
    )
    try:
        with tempfile.TemporaryDirectory(prefix="cdrop_wcom_") as td:
            # Copy without NTFS Alternate Data Streams so Mark-of-the-Web never triggers Protected View stalls
            tmp_pdf = os.path.join(td, "input.pdf")
            shutil.copyfile(pdf_path, tmp_pdf)

            if not getattr(sys, "frozen", False):
                flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                proc = subprocess.Popen(
                    [sys.executable, "-c", worker_code, tmp_pdf, out_docx],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    creationflags=flags,
                )
                try:
                    proc.communicate(timeout=timeout_s)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    try:
                        proc.communicate(timeout=3.0)
                    except Exception:
                        pass
                    return False
                return proc.returncode == 0 and os.path.isfile(out_docx) and os.path.getsize(out_docx) > 1024

            ok_flag = False

            def _frozen_com_worker() -> None:
                nonlocal ok_flag
                import pythoncom
                import win32com.client

                pythoncom.CoInitialize()
                word = None
                doc = None
                try:
                    word = win32com.client.DispatchEx("Word.Application")
                    word.Visible = False
                    word.DisplayAlerts = 0
                    try:
                        word.AutomationSecurity = 3
                    except Exception:
                        pass
                    doc = word.Documents.Open(
                        os.path.abspath(tmp_pdf),
                        ConfirmConversions=False,
                        ReadOnly=True,
                        AddToRecentFiles=False,
                        NoEncodingDialog=True,
                    )
                    os.makedirs(os.path.dirname(os.path.abspath(out_docx)), exist_ok=True)
                    doc.SaveAs2(os.path.abspath(out_docx), FileFormat=16)
                    ok_flag = os.path.isfile(out_docx) and os.path.getsize(out_docx) > 1024
                except Exception:
                    ok_flag = False
                finally:
                    if doc is not None:
                        try:
                            doc.Close(False)
                        except Exception:
                            pass
                    if word is not None:
                        try:
                            word.Quit(False)
                        except Exception:
                            pass
                    pythoncom.CoUninitialize()

            t = threading.Thread(target=_frozen_com_worker, daemon=True)
            t.start()
            t.join(timeout=timeout_s)
            if t.is_alive():
                return False
            return ok_flag
    except Exception:
        return False


def _pdf2docx_fallback(pdf_path: str, out_docx: str) -> bool:
    """Pure Python fallback via pdf2docx when Microsoft Word COM is not available."""
    try:
        from pdf2docx import Converter

        os.makedirs(os.path.dirname(os.path.abspath(out_docx)), exist_ok=True)
        cv = Converter(pdf_path)
        try:
            cv.convert(out_docx, start=0, end=None)
        finally:
            cv.close()
        return os.path.isfile(out_docx) and os.path.getsize(out_docx) > 1024
    except Exception:
        return False


def _pdf_has_broken_cmap(pdf_path: str) -> bool:
    """Check if the PDF has broken Arabic /ToUnicode CMap fonts (control chars / PUA)."""
    doc = pymupdf.open(pdf_path)
    try:
        for i in range(min(4, doc.page_count)):
            txt = doc[i].get_text("text") or ""
            if is_garbled_text(txt):
                return True
        return False
    finally:
        doc.close()


def _pdf_needs_native_engine(pdf_path: str, src_ext: str = ".pdf") -> bool:
    """Decide when to use our 100% Native Editable Word Engine (<wps:wsp><a:custGeom> + <w:tbl> + TextBoxes).

    Only pure plain-English reflowable multi-page text reports with zero graphics/tables go to Word native reflow.
    """
    if src_ext in (".ai", ".eps", ".svg"):
        return True
    doc = pymupdf.open(pdf_path)
    try:
        if doc.page_count == 0:
            return False
        if doc.page_count == 1:
            return True
        for i in range(min(10, doc.page_count)):
            page = doc[i]
            txt = page.get_text("text") or ""
            if not txt.strip():
                return True
            if is_garbled_text(txt) or has_arabic(txt):
                return True
            if page.get_image_info(xrefs=False):
                return True
            drawings = page.get_drawings() or []
            if len(drawings) >= 4:
                return True
            for d in drawings:
                r = d.get("rect")
                if r and r.width > 14.0 and r.height > 14.0:
                    return True
            try:
                tf = page.find_tables()
                if tf and tf.tables:
                    return True
            except Exception:
                pass
        return False
    finally:
        doc.close()


def _cluster_coords(vals: list[float], tol: float = 3.5) -> list[float]:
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


def _make_anchored_picture_drawing(
    r_id: str,
    x_emu: int,
    y_emu: int,
    w_emu: int,
    h_emu: int,
    docpr_id: int,
    z_height: int,
    behind: bool = False,
    name_prefix: str = "Picture",
    src_rect: tuple[int, int, int, int] | None = None,
) -> etree._Element:
    """Build an independent movable Word <w:drawing><wp:anchor><pic:pic> at exact page coordinates."""
    behind_str = "1" if behind else "0"
    src_rect_xml = ""
    if src_rect and any(v > 0 for v in src_rect):
        sl, st, sr, sb = (max(0, min(99999, int(v))) for v in src_rect)
        src_rect_xml = f'<a:srcRect l="{sl}" t="{st}" r="{sr}" b="{sb}"/>'
    xml = f"""
    <w:drawing xmlns:w="{_NS_W}" xmlns:wp="{_NS_WP}" xmlns:a="{_NS_A}" xmlns:pic="{_NS_PIC}" xmlns:r="{_NS_R}">
      <wp:anchor distT="0" distB="0" distL="0" distR="0" simplePos="0" relativeHeight="{z_height}"
                 behindDoc="{behind_str}" locked="0" layoutInCell="1" allowOverlap="1">
        <wp:simplePos x="0" y="0"/>
        <wp:positionH relativeFrom="page"><wp:posOffset>{x_emu}</wp:posOffset></wp:positionH>
        <wp:positionV relativeFrom="page"><wp:posOffset>{y_emu}</wp:posOffset></wp:positionV>
        <wp:extent cx="{w_emu}" cy="{h_emu}"/>
        <wp:effectExtent l="0" t="0" r="0" b="0"/>
        <wp:wrapNone/>
        <wp:docPr id="{docpr_id}" name="{name_prefix}_{docpr_id}"/>
        <wp:cNvGraphicFramePr>
          <a:graphicFrameLocks noChangeAspect="0"/>
        </wp:cNvGraphicFramePr>
        <a:graphic>
          <a:graphicData uri="{_NS_PIC}">
            <pic:pic>
              <pic:nvPicPr>
                <pic:cNvPr id="{docpr_id}" name="{name_prefix}_{docpr_id}"/>
                <pic:cNvPicPr/>
              </pic:nvPicPr>
              <pic:blipFill>
                <a:blip r:embed="{r_id}"/>
                {src_rect_xml}
                <a:stretch><a:fillRect/></a:stretch>
              </pic:blipFill>
              <pic:spPr>
                <a:xfrm>
                  <a:off x="0" y="0"/>
                  <a:ext cx="{w_emu}" cy="{h_emu}"/>
                </a:xfrm>
                <a:prstGeom prst="rect"><a:avLst/></a:prstGeom>
              </pic:spPr>
            </pic:pic>
          </a:graphicData>
        </a:graphic>
      </wp:anchor>
    </w:drawing>
    """
    return etree.fromstring(xml.encode("utf-8"))


def _dash_preset_from_pdf(dashes: Any, stroke_w: float) -> str | None:
    if not dashes or not isinstance(dashes, str):
        return None
    m = re.search(r"\[([^\]]*)\]", dashes)
    if not m:
        return None
    nums = [float(x) for x in re.findall(r"[-+]?\d*\.?\d+", m.group(1))]
    if not nums:
        return None
    if len(nums) >= 4:
        return "dashDot"
    if nums[0] <= max(1.5, stroke_w * 1.4):
        return "dot"
    if len(nums) >= 2 and nums[1] >= nums[0] * 1.5:
        return "sysDash"
    return "dash"


def _make_native_vector_shape_drawing(
    drawing: dict[str, Any],
    page_rect: pymupdf.Rect,
    docpr_id: int,
    z_height: int,
    page_scale: float = 1.0,
) -> etree._Element | None:
    """Build a TRUE 100% NATIVE EDITABLE Word DrawingML Vector Shape (<wps:wsp><a:custGeom>) from a PDF path!"""
    if drawing.get("type") == "clip":
        return None

    rect = drawing.get("rect")
    items = drawing.get("items") or []
    eff_clip = drawing.get("_active_clip")
    eff_clip = (pymupdf.Rect(eff_clip) & page_rect) if eff_clip is not None else pymupdf.Rect(page_rect)
    if eff_clip.is_empty or eff_clip.width < 0.3 or eff_clip.height < 0.3:
        return None
    if not rect or not items or not pymupdf.Rect(rect).intersects(eff_clip):
        return None

    dtype = str(drawing.get("type") or "")
    has_fill_flag = ("f" in dtype) if dtype else (drawing.get("fill") is not None)
    has_stroke_flag = ("s" in dtype) if dtype else (drawing.get("color") is not None)

    fill_hex = _rgb_tuple_to_hex(drawing.get("fill")) if has_fill_flag else None
    stroke_hex = _rgb_tuple_to_hex(drawing.get("color")) if has_stroke_flag else None
    fill_op = float(drawing.get("fill_opacity") if drawing.get("fill_opacity") is not None else 1.0)
    stroke_op = float(drawing.get("stroke_opacity") if drawing.get("stroke_opacity") is not None else 1.0)
    raw_w = drawing.get("width")
    stroke_w = float(raw_w) if raw_w is not None else 0.0
    if has_stroke_flag and stroke_hex and stroke_w <= 0.0:
        # PDF hairline stroke (width == 0) renders as thin visible stroke
        stroke_w = 0.35

    if (not fill_hex or fill_op <= 0.01) and (not stroke_hex or stroke_w <= 0.0 or stroke_op <= 0.01):
        return None

    if len(items) == 1 and items[0][0] == "re":
        orient = items[0][2] if len(items[0]) > 2 else 1
        clipped = pymupdf.Rect(items[0][1]) & eff_clip
        if clipped.is_empty or clipped.width < 0.3 or clipped.height < 0.3:
            return None
        items = [("re", clipped, orient)]
        x0, y0, x1, y1 = float(clipped.x0), float(clipped.y0), float(clipped.x1), float(clipped.y1)
    else:
        scissor = drawing.get("scissor")
        px0, py0, px1, py1 = float(eff_clip.x0), float(eff_clip.y0), float(eff_clip.x1), float(eff_clip.y1)
        x0, y0, x1, y1 = _compute_items_bounds(items, rect)
        if not pymupdf.Rect(x0, y0, x1, y1).intersects(eff_clip):
            return None
        max_overflow = max(max(0.0, px0 - x0), max(0.0, x1 - px1), max(0.0, py0 - y0), max(0.0, y1 - py1))
        if max_overflow > max(28.0, 0.08 * min(eff_clip.width, eff_clip.height)):
            if scissor is not None and (scissor.width < (x1 - x0) * 0.92 or scissor.height < (y1 - y0) * 0.92):
                return None
            if (not fill_hex) and max_overflow > 0.40 * min(page_rect.width, page_rect.height):
                return None

    bw = max(0.5, x1 - x0)
    bh = max(0.5, y1 - y0)
    if bw < 0.7 and bh < 0.7 and (not stroke_hex or stroke_w <= 0.0):
        return None

    coord_scale = 100.0
    cw = max(10, int(round(bw * coord_scale)))
    ch = max(10, int(round(bh * coord_scale)))

    def tx(px: float) -> str:
        return str(max(0, min(cw, int(round((px - x0) * coord_scale)))))

    def ty(py: float) -> str:
        return str(max(0, min(ch, int(round((py - y0) * coord_scale)))))

    path_el = etree.Element(f"{{{_NS_A}}}path", w=str(cw), h=str(ch))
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
                    etree.SubElement(path_el, f"{{{_NS_A}}}close")
                mv = etree.SubElement(path_el, f"{{{_NS_A}}}moveTo")
                etree.SubElement(mv, f"{{{_NS_A}}}pt", x=tx(p1.x), y=ty(p1.y))
                subpath_start = (p1.x, p1.y)
            ln = etree.SubElement(path_el, f"{{{_NS_A}}}lnTo")
            etree.SubElement(ln, f"{{{_NS_A}}}pt", x=tx(p2.x), y=ty(p2.y))
            cur_pt = (p2.x, p2.y)
            cmd_count += 1
        elif op == "c":
            p1, p2, p3, p4 = item[1], item[2], item[3], item[4]
            if cur_pt is None or abs(cur_pt[0] - p1.x) > 0.25 or abs(cur_pt[1] - p1.y) > 0.25:
                if cur_pt is not None and close_flag:
                    etree.SubElement(path_el, f"{{{_NS_A}}}close")
                mv = etree.SubElement(path_el, f"{{{_NS_A}}}moveTo")
                etree.SubElement(mv, f"{{{_NS_A}}}pt", x=tx(p1.x), y=ty(p1.y))
                subpath_start = (p1.x, p1.y)
            cb = etree.SubElement(path_el, f"{{{_NS_A}}}cubicBezTo")
            etree.SubElement(cb, f"{{{_NS_A}}}pt", x=tx(p2.x), y=ty(p2.y))
            etree.SubElement(cb, f"{{{_NS_A}}}pt", x=tx(p3.x), y=ty(p3.y))
            etree.SubElement(cb, f"{{{_NS_A}}}pt", x=tx(p4.x), y=ty(p4.y))
            cur_pt = (p4.x, p4.y)
            cmd_count += 1
        elif op == "re":
            r = item[1]
            orient = item[2] if len(item) > 2 else 1
            mv = etree.SubElement(path_el, f"{{{_NS_A}}}moveTo")
            etree.SubElement(mv, f"{{{_NS_A}}}pt", x=tx(r.x0), y=ty(r.y0))
            pts = (
                ((r.x0, r.y1), (r.x1, r.y1), (r.x1, r.y0))
                if orient == -1
                else ((r.x1, r.y0), (r.x1, r.y1), (r.x0, r.y1))
            )
            for (rx, ry) in pts:
                ln = etree.SubElement(path_el, f"{{{_NS_A}}}lnTo")
                etree.SubElement(ln, f"{{{_NS_A}}}pt", x=tx(rx), y=ty(ry))
            etree.SubElement(path_el, f"{{{_NS_A}}}close")
            cur_pt = None
            subpath_start = None
            cmd_count += 4
        elif op == "qu":
            q = item[1]
            pts_q = (q.ul, q.ur, q.lr, q.ll)
            mv = etree.SubElement(path_el, f"{{{_NS_A}}}moveTo")
            etree.SubElement(mv, f"{{{_NS_A}}}pt", x=tx(pts_q[0].x), y=ty(pts_q[0].y))
            for qp in pts_q[1:]:
                ln = etree.SubElement(path_el, f"{{{_NS_A}}}lnTo")
                etree.SubElement(ln, f"{{{_NS_A}}}pt", x=tx(qp.x), y=ty(qp.y))
            etree.SubElement(path_el, f"{{{_NS_A}}}close")
            cur_pt = None
            subpath_start = None
            cmd_count += 4

    if cmd_count == 0:
        return None
    if cur_pt is not None and (
        close_flag
        or (
            subpath_start is not None
            and abs(cur_pt[0] - subpath_start[0]) < 0.8
            and abs(cur_pt[1] - subpath_start[1]) < 0.8
        )
    ):
        if len(path_el) > 0 and path_el[-1].tag != f"{{{_NS_A}}}close":
            etree.SubElement(path_el, f"{{{_NS_A}}}close")

    x_emu = int(round((x0 - float(page_rect.x0)) * page_scale * EMU_PER_PT))
    y_emu = int(round((y0 - float(page_rect.y0)) * page_scale * EMU_PER_PT))
    w_emu = max(1270, int(round(bw * page_scale * EMU_PER_PT)))
    h_emu = max(1270, int(round(bh * page_scale * EMU_PER_PT)))

    # Keep full-page background fill strictly behindDoc="1" so it doesn't fight foreground selections,
    # while every border, badge, card, curve & diamond is foreground-clickable (below text & tables)!
    is_full_bg = bw >= page_rect.width * 0.92 and bh >= page_rect.height * 0.92
    behind_str = "1" if is_full_bg else "0"
    rel_h = 10 if is_full_bg else z_height

    shell_xml = (
        f'<w:drawing xmlns:w="{_NS_W}" xmlns:wp="{_NS_WP}" xmlns:a="{_NS_A}" xmlns:wps="{_NS_WPS}">'
        f'<wp:anchor distT="0" distB="0" distL="0" distR="0" simplePos="0" relativeHeight="{rel_h}" '
        f'behindDoc="{behind_str}" locked="0" layoutInCell="1" allowOverlap="1">'
        f'<wp:simplePos x="0" y="0"/>'
        f'<wp:positionH relativeFrom="page"><wp:posOffset>{x_emu}</wp:posOffset></wp:positionH>'
        f'<wp:positionV relativeFrom="page"><wp:posOffset>{y_emu}</wp:posOffset></wp:positionV>'
        f'<wp:extent cx="{w_emu}" cy="{h_emu}"/><wp:effectExtent l="0" t="0" r="0" b="0"/><wp:wrapNone/>'
        f'<wp:docPr id="{docpr_id}" name="VS_{docpr_id}"/><wp:cNvGraphicFramePr/>'
        f'<a:graphic><a:graphicData uri="{_NS_WPS}"><wps:wsp><wps:cNvSpPr/><wps:spPr>'
        f'<a:xfrm><a:off x="0" y="0"/><a:ext cx="{w_emu}" cy="{h_emu}"/></a:xfrm>'
        f'<a:custGeom><a:avLst/><a:gdLst/><a:ahLst/><a:cxnLst/><a:rect l="l" t="t" r="r" b="b"/><a:pathLst/></a:custGeom>'
        f'</wps:spPr><wps:bodyPr/></wps:wsp></a:graphicData></a:graphic></wp:anchor></w:drawing>'
    )
    el = etree.fromstring(shell_xml.encode("utf-8"))
    path_lst = el.find(f".//{{{_NS_A}}}pathLst")
    sp_pr = el.find(f".//{{{_NS_WPS}}}spPr")
    if path_lst is not None:
        path_lst.append(path_el)
    if sp_pr is not None:
        if fill_hex and fill_op > 0.01:
            sf = etree.SubElement(sp_pr, f"{{{_NS_A}}}solidFill")
            srgb = etree.SubElement(sf, f"{{{_NS_A}}}srgbClr", val=fill_hex)
            if fill_op < 0.995:
                etree.SubElement(srgb, f"{{{_NS_A}}}alpha", val=str(int(round(fill_op * 100000))))
        else:
            etree.SubElement(sp_pr, f"{{{_NS_A}}}noFill")

        if stroke_hex and stroke_w > 0.0 and stroke_op > 0.01:
            ln_emu = max(3175, int(round(stroke_w * page_scale * EMU_PER_PT)))
            lc_raw = drawing.get("lineCap")
            lc_idx = int(lc_raw[0]) if isinstance(lc_raw, (tuple, list)) and lc_raw else (int(lc_raw) if lc_raw is not None else 1)
            cap_attr = {0: "flat", 1: "rnd", 2: "sq"}.get(lc_idx, "rnd")
            ln_el = etree.SubElement(sp_pr, f"{{{_NS_A}}}ln", w=str(ln_emu), cap=cap_attr)
            lf = etree.SubElement(ln_el, f"{{{_NS_A}}}solidFill")
            srgb_l = etree.SubElement(lf, f"{{{_NS_A}}}srgbClr", val=stroke_hex)
            if stroke_op < 0.995:
                etree.SubElement(srgb_l, f"{{{_NS_A}}}alpha", val=str(int(round(stroke_op * 100000))))
            dash_prst = _dash_preset_from_pdf(drawing.get("dashes"), stroke_w)
            if dash_prst:
                etree.SubElement(ln_el, f"{{{_NS_A}}}prstDash", val=dash_prst)
            lj_raw = drawing.get("lineJoin")
            lj_idx = int(round(float(lj_raw))) if lj_raw is not None else 1
            if lj_idx == 0:
                etree.SubElement(ln_el, f"{{{_NS_A}}}miter", lim="800000")
            elif lj_idx == 2:
                etree.SubElement(ln_el, f"{{{_NS_A}}}bevel")
            else:
                etree.SubElement(ln_el, f"{{{_NS_A}}}round")
        else:
            ln_el = etree.SubElement(sp_pr, f"{{{_NS_A}}}ln")
            etree.SubElement(ln_el, f"{{{_NS_A}}}noFill")

    return el


def _detect_real_tables(page: pymupdf.Page, drawings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Detect genuine content tables (ignoring full-page decorative frames) and compute exact grid, merges, fills & borders."""
    pr = page.rect
    found: list[dict[str, Any]] = []
    try:
        tf = page.find_tables()
        raw_tables = tf.tables if tf else []
    except Exception:
        return []

    for tbl in raw_tables:
        tb = pymupdf.Rect(tbl.bbox)
        n_rows = len(tbl.rows)
        n_cols = int(getattr(tbl, "col_count", 0) or 0)
        if n_rows < 2 or n_cols < 2:
            continue
        total_slots = n_rows * n_cols
        valid_cells = sum(1 for row in tbl.rows for c in row.cells if c is not None)
        # Allow genuine full-page timetables/spreadsheets (>=3x3, >=6 cells); reject 1x1/hollow outer page borders
        if tb.width > pr.width * 0.88 and tb.height > pr.height * 0.86:
            if not (n_rows >= 3 and n_cols >= 3 and valid_cells >= 6):
                continue
        if tb.width < 60.0 or tb.height < 40.0:
            continue
        if valid_cells < max(4, int(total_slots * 0.55)):
            continue

        xs: list[float] = [float(tb.x0), float(tb.x1)]
        ys: list[float] = [float(tb.y0), float(tb.y1)]
        for row in tbl.rows:
            rb = row.bbox
            ys.extend((float(rb[1]), float(rb[3])))
            for c in row.cells:
                if c is not None:
                    xs.extend((float(c[0]), float(c[2])))
                    ys.extend((float(c[1]), float(c[3])))

        col_xs = _cluster_coords(xs, tol=4.5)
        row_ys = _cluster_coords(ys, tol=4.5)
        col_xs = [col_xs[0]] + [x for i, x in enumerate(col_xs[1:], 1) if (x - col_xs[i - 1]) >= 8.0]
        row_ys = [row_ys[0]] + [y for i, y in enumerate(row_ys[1:], 1) if (y - row_ys[i - 1]) >= 8.0]
        if len(col_xs) < 3 or len(row_ys) < 3:
            continue

        R = len(row_ys) - 1
        C = len(col_xs) - 1

        def _covers_any_cell_bg(fr: pymupdf.Rect) -> bool:
            for r_i in range(R):
                ry0, ry1 = row_ys[r_i], row_ys[r_i + 1]
                if fr.y1 <= ry0 or fr.y0 >= ry1:
                    continue
                ch_r = max(1.0, ry1 - ry0)
                if fr.height < ch_r * 0.65:
                    continue
                for c_i in range(C):
                    cx0, cx1 = col_xs[c_i], col_xs[c_i + 1]
                    if fr.x1 <= cx0 or fr.x0 >= cx1:
                        continue
                    cw_c = max(1.0, cx1 - cx0)
                    if fr.width < cw_c * 0.65:
                        continue
                    inter = fr & pymupdf.Rect(cx0, ry0, cx1, ry1)
                    if not inter.is_empty and (inter.width * inter.height) / (cw_c * ch_r) >= 0.65:
                        return True
            return False

        def _on_grid_y(y_val: float) -> bool:
            return any(abs(y_val - gy) <= 5.5 for gy in row_ys)

        def _on_grid_x(x_val: float) -> bool:
            return any(abs(x_val - gx) <= 5.5 for gx in col_xs)

        tab_draw_indices: set[int] = set()
        h_segs: list[tuple[float, float, float]] = []
        v_segs: list[tuple[float, float, float]] = []
        fill_rects: list[tuple[pymupdf.Rect, str]] = []
        border_counts: Counter[str] = Counter()
        border_pt = 1.0
        outer_border_pt = 1.5

        tb_exp = pymupdf.Rect(tb.x0 - 4.0, tb.y0 - 4.0, tb.x1 + 4.0, tb.y1 + 4.0)
        for di, d in enumerate(drawings):
            if d.get("type") == "clip":
                continue
            r_raw = d.get("rect")
            if not r_raw:
                continue
            r = pymupdf.Rect(r_raw)
            if not (r.x0 >= tb_exp.x0 and r.y0 >= tb_exp.y0 and r.x1 <= tb_exp.x1 and r.y1 <= tb_exp.y1):
                continue

            dtype = str(d.get("type") or "")
            has_fill = ("f" in dtype) if dtype else (d.get("fill") is not None)
            has_stroke = ("s" in dtype) if dtype else (d.get("color") is not None)
            fhex = _rgb_tuple_to_hex(d.get("fill")) if has_fill else None
            shex = _rgb_tuple_to_hex(d.get("color")) if has_stroke else None
            raw_sw = d.get("width")
            sw = float(raw_sw) if raw_sw is not None else 1.0
            if has_stroke and shex and sw <= 0.0:
                sw = 0.5

            is_bg_fill = bool(fhex and _covers_any_cell_bg(r))
            if is_bg_fill and fhex:
                fill_rects.append((r, fhex))

            local_h: list[tuple[float, float, float]] = []
            local_v: list[tuple[float, float, float]] = []
            for it in d.get("items") or []:
                op = it[0]
                if op == "l":
                    p1, p2 = it[1], it[2]
                    if abs(p1.y - p2.y) <= 2.0 and abs(p2.x - p1.x) >= 12.0:
                        ym = (p1.y + p2.y) * 0.5
                        if _on_grid_y(ym) or abs(p2.x - p1.x) >= tb.width * 0.25:
                            local_h.append((ym, min(p1.x, p2.x), max(p1.x, p2.x)))
                    elif abs(p1.x - p2.x) <= 2.0 and abs(p2.y - p1.y) >= 12.0:
                        xm = (p1.x + p2.x) * 0.5
                        if _on_grid_x(xm) or abs(p2.y - p1.y) >= tb.height * 0.25:
                            local_v.append((xm, min(p1.y, p2.y), max(p1.y, p2.y)))
                elif op == "re":
                    rr = pymupdf.Rect(it[1])
                    if (_on_grid_y(rr.y0) and _on_grid_y(rr.y1)) or (_on_grid_x(rr.x0) and _on_grid_x(rr.x1)) or is_bg_fill:
                        local_h.append((rr.y0, rr.x0, rr.x1))
                        local_h.append((rr.y1, rr.x0, rr.x1))
                        local_v.append((rr.x0, rr.y0, rr.y1))
                        local_v.append((rr.x1, rr.y0, rr.y1))

            if has_stroke and r.height <= 3.5 and r.width >= 12.0 and (_on_grid_y((r.y0 + r.y1) * 0.5) or r.width >= tb.width * 0.25):
                local_h.append(((r.y0 + r.y1) * 0.5, r.x0, r.x1))
            if has_stroke and r.width <= 3.5 and r.height >= 12.0 and (_on_grid_x((r.x0 + r.x1) * 0.5) or r.height >= tb.height * 0.25):
                local_v.append(((r.x0 + r.x1) * 0.5, r.y0, r.y1))

            if is_bg_fill and fhex and r.height >= 16.0 and r.width >= tb.width * 0.6:
                local_h.append((r.y0, r.x0, r.x1))
                local_h.append((r.y1, r.x0, r.x1))

            is_table_stroke = bool(has_stroke and shex and (local_h or local_v))
            if is_table_stroke and shex:
                border_counts[shex] += len(local_h) + len(local_v)
                if r.width > tb.width * 0.9 and r.height > tb.height * 0.9:
                    outer_border_pt = max(1.0, min(3.0, sw))
                elif r.height <= 3.0 or r.width <= 3.0:
                    border_pt = max(0.75, min(2.0, sw))

            # Keep small interior icons/checkboxes (not grid borders, not >=65% cell fills) visible!
            if is_bg_fill or is_table_stroke or (local_h or local_v):
                tab_draw_indices.add(di)
                h_segs.extend(local_h)
                v_segs.extend(local_v)

        border_hex: str | None = border_counts.most_common(1)[0][0] if border_counts else None

        # Cell background fills: require >= 65% area coverage AND reject small icons/checkboxes (< 65% cell W/H)
        cell_fills: list[list[str | None]] = [[None for _ in range(C)] for _ in range(R)]
        for r_i in range(R):
            ry0, ry1 = row_ys[r_i], row_ys[r_i + 1]
            cell_h = max(1.0, ry1 - ry0)
            for c_i in range(C):
                cx0, cx1 = col_xs[c_i], col_xs[c_i + 1]
                cell_w = max(1.0, cx1 - cx0)
                cell_rect = pymupdf.Rect(cx0, ry0, cx1, ry1)
                cell_area = cell_w * cell_h
                for fr, fhex in fill_rects:
                    if fr.width < cell_w * 0.65 or fr.height < cell_h * 0.65:
                        continue
                    inter = fr & cell_rect
                    if not inter.is_empty and ((inter.width * inter.height) / cell_area) >= 0.65:
                        cell_fills[r_i][c_i] = fhex

        # Detect horizontal & vertical dividers per cell boundary
        has_h_div: list[list[bool]] = [[True for _ in range(C)] for _ in range(R)]
        if h_segs:
            for r_i in range(1, R):
                y_bound = row_ys[r_i]
                row_has_any = False
                for c_i in range(C):
                    if cell_fills[r_i][c_i] != cell_fills[r_i - 1][c_i]:
                        has_h_div[r_i][c_i] = True
                        row_has_any = True
                        continue
                    cx0, cx1 = col_xs[c_i], col_xs[c_i + 1]
                    cw_c = max(1.0, cx1 - cx0)
                    div = False
                    for sy, sx0, sx1 in h_segs:
                        if abs(sy - y_bound) <= 4.5 and (min(cx1, sx1) - max(cx0, sx0)) >= cw_c * 0.50:
                            div = True
                            break
                    has_h_div[r_i][c_i] = div
                    if div:
                        row_has_any = True
                # If an entire row boundary lacks horizontal lines (e.g. booktabs body) and PyMuPDF found >=2 cells, keep row split
                if not row_has_any and r_i < len(tbl.rows):
                    if sum(1 for c in tbl.rows[r_i].cells if c is not None) >= 2:
                        for c_i in range(C):
                            has_h_div[r_i][c_i] = True

        has_v_div: list[list[bool]] = [[True for _ in range(C)] for _ in range(R)]
        if v_segs:
            for c_i in range(1, C):
                x_bound = col_xs[c_i]
                col_has_any = False
                for r_i in range(R):
                    if cell_fills[r_i][c_i] != cell_fills[r_i][c_i - 1]:
                        has_v_div[r_i][c_i] = True
                        col_has_any = True
                        continue
                    ry0, ry1 = row_ys[r_i], row_ys[r_i + 1]
                    rh_r = max(1.0, ry1 - ry0)
                    div = False
                    for sx, sy0, sy1 in v_segs:
                        if abs(sx - x_bound) <= 4.5 and (min(ry1, sy1) - max(ry0, sy0)) >= rh_r * 0.50:
                            div = True
                            break
                    has_v_div[r_i][c_i] = div
                    if div:
                        col_has_any = True
                if not col_has_any:
                    for r_i in range(R):
                        has_v_div[r_i][c_i] = True

        # Build mutually-consistent rectangular merges -> vmerge, hmerge, merged_cells
        covered = [[False for _ in range(C)] for _ in range(R)]
        vmerge: list[list[str | None]] = [[None for _ in range(C)] for _ in range(R)]
        hmerge: list[list[int]] = [[1 for _ in range(C)] for _ in range(R)]
        merged_cells: list[tuple[int, int, int, int]] = []

        for r_i in range(R):
            for c_i in range(C):
                if covered[r_i][c_i]:
                    continue
                c_end = c_i + 1
                while c_end < C and (not covered[r_i][c_end]) and (not has_v_div[r_i][c_end]):
                    if r_i > 0 and has_h_div[r_i][c_end] != has_h_div[r_i][c_i]:
                        break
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

        has_embedded_img = False
        for img_i in page.get_image_info(xrefs=True) or []:
            ib = img_i.get("bbox")
            if ib:
                ir = pymupdf.Rect(ib)
                inter = ir & tb
                if not inter.is_empty and (inter.width * inter.height) > 0.35 * (ir.width * ir.height):
                    has_embedded_img = True
                    break

        found.append(
            {
                "bbox": tb,
                "col_xs": col_xs,
                "row_ys": row_ys,
                "rows": R,
                "cols": C,
                "cell_fills": cell_fills,
                "vmerge": vmerge,
                "hmerge": hmerge,
                "merged_cells": merged_cells,
                "border_hex": border_hex,
                "border_pt": border_pt,
                "outer_border_pt": outer_border_pt,
                "drawing_indices": tab_draw_indices,
                "buildable": (not has_embedded_img) and (R <= 40) and (C <= 15),
            }
        )

    return found


_BOLD_FONT_TOKENS = ("semibold", "demibold", "extrabold", "ultrabold", "black", "heavy", "bold")
_LTR_RUN_SPLIT_RE = re.compile(r"([A-Za-z0-9]+(?:[\s./:@?&=+_-]+[A-Za-z0-9]+)*)")


def _append_runs_to_word_p(
    p: etree._Element,
    ln: dict[str, Any],
    jc_val: str,
    line_twips: int | None = None,
    line_rule: str = "atLeast",
    force_color_hex: str | None = None,
    size_scale: float = 1.0,
    bg_lum: float | None = None,
) -> None:
    """Populate a Word <w:p> with exact RTL BiDi direction, alignment, font, bold, color & size."""
    pPr = etree.SubElement(p, f"{{{_NS_W}}}pPr")
    full_line = "".join(s["text"] for s in ln["spans"])
    is_rtl = has_arabic(full_line)
    if is_rtl:
        etree.SubElement(pPr, f"{{{_NS_W}}}bidi")
    eff_line_rule = "atLeast" if is_rtl else line_rule
    sp_attrs = {f"{{{_NS_W}}}before": "0", f"{{{_NS_W}}}after": "0"}
    if line_twips is not None:
        sp_attrs[f"{{{_NS_W}}}line"] = str(line_twips)
        sp_attrs[f"{{{_NS_W}}}lineRule"] = eff_line_rule
    etree.SubElement(pPr, f"{{{_NS_W}}}spacing", **sp_attrs)
    # In Word OOXML, when <w:bidi/> is present, w:jc="start" aligns to the visual RIGHT margin!
    if is_rtl:
        word_jc = "start" if jc_val == "right" else ("end" if jc_val == "left" else "center")
    else:
        word_jc = jc_val
    etree.SubElement(pPr, f"{{{_NS_W}}}jc", **{f"{{{_NS_W}}}val": word_jc})

    for sp in ln["spans"]:
        txt = sanitize_xml_text(str(sp.get("text") or ""))
        if not txt:
            continue
        raw_font = str(sp.get("font") or ln["font"] or "")
        font_low = raw_font.lower()
        flags = int(sp.get("flags") or ln["flags"] or 0)
        is_bold = bool(flags & 16) or any(tok in font_low for tok in _BOLD_FONT_TOKENS)
        is_italic = bool(flags & 2) or ("italic" in font_low) or ("oblique" in font_low)

        if force_color_hex:
            hex_col = force_color_hex
        else:
            col_int = int(sp.get("color") if sp.get("color") is not None else ln["color"])
            rc = (col_int >> 16) & 0xFF
            gc = (col_int >> 8) & 0xFF
            bc = col_int & 0xFF
            if bg_lum is not None:
                text_lum = 0.299 * rc + 0.587 * gc + 0.114 * bc
                if abs(text_lum - bg_lum) < 42.0:
                    hex_col = "FFFFFF" if bg_lum < 128.0 else "1F1F1F"
                else:
                    hex_col = f"{rc:02X}{gc:02X}{bc:02X}"
            else:
                hex_col = f"{rc:02X}{gc:02X}{bc:02X}"

        size_factor = (0.90 if sp.get("_rescued") else 0.94) * size_scale
        sz_pt = max(6.0, min(140.0, float(sp.get("size") or ln["size"] or 12.0) * size_factor))
        half_pts = str(int(round(sz_pt * 2.0)))

        # Isolate embedded LTR phrases/dates/URLs inside Arabic spans so <w:rtl/> is never forced on English/numbers
        if has_arabic(txt) and re.search(r"[A-Za-z0-9]", txt):
            segments = [seg for seg in _LTR_RUN_SPLIT_RE.split(txt) if seg]
        else:
            segments = [txt]

        for seg_txt in segments:
            seg_has_ar = has_arabic(seg_txt)
            seg_has_ltr = bool(re.search(r"[A-Za-z0-9]", seg_txt))
            run_is_rtl = seg_has_ar or (is_rtl and not seg_has_ltr)

            fspec = resolve_font_spec(
                raw_font,
                is_arabic=run_is_rtl,
                is_bold=is_bold,
                is_italic=is_italic,
            )
            fname = fspec["office_family"]

            r = etree.SubElement(p, f"{{{_NS_W}}}r")
            rPr = etree.SubElement(r, f"{{{_NS_W}}}rPr")
            etree.SubElement(
                rPr,
                f"{{{_NS_W}}}rFonts",
                **{
                    f"{{{_NS_W}}}ascii": fname,
                    f"{{{_NS_W}}}hAnsi": fname,
                    f"{{{_NS_W}}}cs": fname,
                },
            )
            if is_bold:
                etree.SubElement(rPr, f"{{{_NS_W}}}b")
                etree.SubElement(rPr, f"{{{_NS_W}}}bCs")
            if is_italic:
                etree.SubElement(rPr, f"{{{_NS_W}}}i")
                etree.SubElement(rPr, f"{{{_NS_W}}}iCs")
            etree.SubElement(rPr, f"{{{_NS_W}}}color", **{f"{{{_NS_W}}}val": hex_col})
            etree.SubElement(rPr, f"{{{_NS_W}}}sz", **{f"{{{_NS_W}}}val": half_pts})
            etree.SubElement(rPr, f"{{{_NS_W}}}szCs", **{f"{{{_NS_W}}}val": half_pts})
            if run_is_rtl:
                etree.SubElement(rPr, f"{{{_NS_W}}}rtl")
                etree.SubElement(
                    rPr,
                    f"{{{_NS_W}}}lang",
                    **{f"{{{_NS_W}}}val": "en-US", f"{{{_NS_W}}}bidi": "ar-SA"},
                )
            else:
                etree.SubElement(rPr, f"{{{_NS_W}}}lang", **{f"{{{_NS_W}}}val": "en-US"})

            t_el = etree.SubElement(r, f"{{{_NS_W}}}t")
            t_el.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
            t_el.text = seg_txt


def _make_native_word_table_drawing(
    tinfo: dict[str, Any],
    cell_lines: dict[tuple[int, int], list[dict[str, Any]]],
    page_rect: pymupdf.Rect,
    docpr_id: int,
    z_height: int,
    page_scale: float = 1.0,
) -> etree._Element:
    """Build a TRUE 100% NATIVE EDITABLE Microsoft Word Table (<w:tbl>) anchored at exact page coordinates!

    Uses RTL visual ordering (<w:bidiVisual/>) when Arabic-dominant, preserves exact column widths,
    row heights, horizontal & vertical merges, cell shading, borders (or borderless), and ready-to-type cells!
    """
    tb: pymupdf.Rect = tinfo["bbox"]
    col_xs: list[float] = tinfo["col_xs"]
    row_ys: list[float] = tinfo["row_ys"]
    R: int = tinfo["rows"]
    C: int = tinfo["cols"]
    cell_fills: list[list[str | None]] = tinfo["cell_fills"]
    vmerge: list[list[str | None]] = tinfo["vmerge"]
    b_hex: str | None = tinfo.get("border_hex")
    b_sz = str(max(4, min(24, int(round(tinfo["border_pt"] * page_scale * 8.0)))))
    ob_sz = str(max(6, min(32, int(round(tinfo["outer_border_pt"] * page_scale * 8.0)))))

    _tbl_txt = " ".join(
        "".join(str(sp.get("text") or "") for sp in ln["spans"])
        for lns in cell_lines.values()
        for ln in lns
    )
    _ar_n = sum(1 for ch in _tbl_txt if "\u0600" <= ch <= "\u06FF")
    _en_n = sum(1 for ch in _tbl_txt if "a" <= ch.lower() <= "z")
    table_is_rtl = (_ar_n >= 3) and (_ar_n >= 0.20 * max(1, _ar_n + _en_n))
    col_indices = list(range(C - 1, -1, -1)) if table_is_rtl else list(range(C))
    col_widths_pt = [max(10.0, (col_xs[ci + 1] - col_xs[ci]) * page_scale) for ci in col_indices]
    col_widths_twips = [int(round(w * TWIPS_PER_PT)) for w in col_widths_pt]
    total_w_twips = sum(col_widths_twips)

    hmerge = tinfo.get("hmerge")
    ord_hspan: dict[tuple[int, int], tuple[int, int]] = {}
    ord_hskip: set[tuple[int, int]] = set()
    if hmerge:
        for r_i in range(R):
            c_i = 0
            while c_i < C:
                cs = int(hmerge[r_i][c_i])
                if cs > 1:
                    c_right = min(C - 1, c_i + cs - 1)
                    actual_span = c_right - c_i + 1
                    if table_is_rtl:
                        ord_hspan[(r_i, c_right)] = (actual_span, c_i)
                        for cc in range(c_i, c_right):
                            ord_hskip.add((r_i, cc))
                    else:
                        ord_hspan[(r_i, c_i)] = (actual_span, c_i)
                        for cc in range(c_i + 1, c_right + 1):
                            ord_hskip.add((r_i, cc))
                    c_i = c_right + 1
                else:
                    c_i += 1

    # Strict ECMA-376 CT_TblPr child order: bidiVisual -> tblW -> tblBorders -> tblLayout -> tblCellMar
    tbl = etree.Element(f"{{{_NS_W}}}tbl")
    tblPr = etree.SubElement(tbl, f"{{{_NS_W}}}tblPr")
    if table_is_rtl:
        etree.SubElement(tblPr, f"{{{_NS_W}}}bidiVisual")
    etree.SubElement(tblPr, f"{{{_NS_W}}}tblW", **{f"{{{_NS_W}}}w": str(total_w_twips), f"{{{_NS_W}}}type": "dxa"})

    tblBorders = etree.SubElement(tblPr, f"{{{_NS_W}}}tblBorders")
    for side, sz_val in (
        ("top", ob_sz),
        ("bottom", ob_sz),
        ("left", ob_sz),
        ("right", ob_sz),
        ("insideH", b_sz),
        ("insideV", b_sz),
    ):
        if b_hex:
            b_attrs = {
                f"{{{_NS_W}}}val": "single",
                f"{{{_NS_W}}}sz": sz_val,
                f"{{{_NS_W}}}space": "0",
                f"{{{_NS_W}}}color": b_hex,
            }
        else:
            b_attrs = {
                f"{{{_NS_W}}}val": "none",
                f"{{{_NS_W}}}sz": "0",
                f"{{{_NS_W}}}space": "0",
                f"{{{_NS_W}}}color": "auto",
            }
        etree.SubElement(tblBorders, f"{{{_NS_W}}}{side}", **b_attrs)

    etree.SubElement(tblPr, f"{{{_NS_W}}}tblLayout", **{f"{{{_NS_W}}}type": "fixed"})

    tblCellMar = etree.SubElement(tblPr, f"{{{_NS_W}}}tblCellMar")
    for side, mar in (("top", "20"), ("bottom", "20"), ("left", "65"), ("right", "65")):
        scaled_mar = str(max(8, int(round(int(mar) * page_scale))))
        etree.SubElement(tblCellMar, f"{{{_NS_W}}}{side}", **{f"{{{_NS_W}}}w": scaled_mar, f"{{{_NS_W}}}type": "dxa"})

    tblGrid = etree.SubElement(tbl, f"{{{_NS_W}}}tblGrid")
    for wt in col_widths_twips:
        etree.SubElement(tblGrid, f"{{{_NS_W}}}gridCol", **{f"{{{_NS_W}}}w": str(wt)})

    empty_half_pts = str(max(12, int(round(22 * page_scale))))
    for r_i in range(R):
        row_h_pt = max(10.0, (row_ys[r_i + 1] - row_ys[r_i]) * page_scale)
        max_cell_lines = max(
            (len(cell_lines.get((r_i, ci), [])) for ci in range(C) if vmerge[r_i][ci] != "continue"),
            default=0,
        )
        if r_i > 0 and max_cell_lines <= 1 and not any(vmerge[r_i][ci] == "restart" for ci in range(C)):
            row_h_twips = max(180, int(round((row_h_pt - 0.8 * page_scale) * TWIPS_PER_PT)))
            h_rule = "exact"
        else:
            row_h_twips = max(200, int(round((row_h_pt - 1.5 * page_scale) * TWIPS_PER_PT)))
            h_rule = "atLeast"

        tr = etree.SubElement(tbl, f"{{{_NS_W}}}tr")
        trPr = etree.SubElement(tr, f"{{{_NS_W}}}trPr")
        etree.SubElement(
            trPr,
            f"{{{_NS_W}}}trHeight",
            **{f"{{{_NS_W}}}val": str(row_h_twips), f"{{{_NS_W}}}hRule": h_rule},
        )
        if r_i == 0:
            etree.SubElement(trPr, f"{{{_NS_W}}}tblHeader")

        empty_font = _pick_best_fallback_font(is_arabic=table_is_rtl)
        for pos_idx, c_i in enumerate(col_indices):
            if (r_i, c_i) in ord_hskip:
                continue
            grid_span, master_c = ord_hspan.get((r_i, c_i), (1, c_i))
            span_w_twips = sum(col_widths_twips[pos_idx : pos_idx + grid_span])

            tc = etree.SubElement(tr, f"{{{_NS_W}}}tc")
            tcPr = etree.SubElement(tc, f"{{{_NS_W}}}tcPr")
            etree.SubElement(
                tcPr,
                f"{{{_NS_W}}}tcW",
                **{f"{{{_NS_W}}}w": str(span_w_twips), f"{{{_NS_W}}}type": "dxa"},
            )
            if grid_span > 1:
                etree.SubElement(tcPr, f"{{{_NS_W}}}gridSpan", **{f"{{{_NS_W}}}val": str(grid_span)})

            vm = vmerge[r_i][master_c]
            if vm == "restart":
                etree.SubElement(tcPr, f"{{{_NS_W}}}vMerge", **{f"{{{_NS_W}}}val": "restart"})
            elif vm == "continue":
                etree.SubElement(tcPr, f"{{{_NS_W}}}vMerge")

            fill_hex = cell_fills[r_i][master_c]
            if fill_hex:
                etree.SubElement(
                    tcPr,
                    f"{{{_NS_W}}}shd",
                    **{f"{{{_NS_W}}}val": "clear", f"{{{_NS_W}}}color": "auto", f"{{{_NS_W}}}fill": fill_hex},
                )

            etree.SubElement(tcPr, f"{{{_NS_W}}}vAlign", **{f"{{{_NS_W}}}val": "center"})

            bg_lum: float | None = None
            if fill_hex and len(fill_hex) == 6:
                try:
                    rr, gg, bb = int(fill_hex[0:2], 16), int(fill_hex[2:4], 16), int(fill_hex[4:6], 16)
                    bg_lum = 0.299 * rr + 0.587 * gg + 0.114 * bb
                except Exception:
                    pass

            lns = [] if vm == "continue" else sorted(cell_lines.get((r_i, master_c), []), key=lambda l: l["bbox"][1])
            if lns:
                c_end_pdf = min(C, master_c + grid_span)
                cell_w = col_xs[c_end_pdf] - col_xs[master_c]
                cell_cx = (col_xs[master_c] + col_xs[c_end_pdf]) * 0.5
                cell_txt_all = " ".join("".join(str(sp.get("text") or "") for sp in l["spans"]) for l in lns)
                cell_is_rtl = has_arabic(cell_txt_all)
                if r_i == 0 or cell_w <= 60.0 or vm == "restart" or grid_span > 1:
                    c_jc = "center"
                else:
                    avg_cx = sum((l["bbox"][0] + l["bbox"][2]) * 0.5 for l in lns) / len(lns)
                    right_gap = col_xs[c_end_pdf] - max(l["bbox"][2] for l in lns)
                    left_gap = min(l["bbox"][0] for l in lns) - col_xs[master_c]
                    if abs(avg_cx - cell_cx) <= cell_w * 0.14 and abs(right_gap - left_gap) <= 22.0:
                        c_jc = "center"
                    else:
                        c_jc = "right" if cell_is_rtl else "left"
                for ln in lns:
                    p = etree.SubElement(tc, f"{{{_NS_W}}}p")
                    _append_runs_to_word_p(
                        p,
                        ln,
                        c_jc,
                        size_scale=0.95 * page_scale,
                        bg_lum=bg_lum,
                    )
            else:
                p = etree.SubElement(tc, f"{{{_NS_W}}}p")
                pPr = etree.SubElement(p, f"{{{_NS_W}}}pPr")
                if table_is_rtl:
                    etree.SubElement(pPr, f"{{{_NS_W}}}bidi")
                etree.SubElement(pPr, f"{{{_NS_W}}}spacing", **{f"{{{_NS_W}}}before": "0", f"{{{_NS_W}}}after": "0"})
                etree.SubElement(pPr, f"{{{_NS_W}}}jc", **{f"{{{_NS_W}}}val": ("start" if table_is_rtl else "left")})
                rPr = etree.SubElement(pPr, f"{{{_NS_W}}}rPr")
                etree.SubElement(
                    rPr,
                    f"{{{_NS_W}}}rFonts",
                    **{f"{{{_NS_W}}}ascii": empty_font, f"{{{_NS_W}}}hAnsi": empty_font, f"{{{_NS_W}}}cs": empty_font},
                )
                etree.SubElement(rPr, f"{{{_NS_W}}}sz", **{f"{{{_NS_W}}}val": empty_half_pts})
                etree.SubElement(rPr, f"{{{_NS_W}}}szCs", **{f"{{{_NS_W}}}val": empty_half_pts})
                if table_is_rtl:
                    etree.SubElement(rPr, f"{{{_NS_W}}}rtl")
                else:
                    etree.SubElement(rPr, f"{{{_NS_W}}}lang", **{f"{{{_NS_W}}}val": "en-US"})

    x_emu = max(0, int(round((float(tb.x0) - float(page_rect.x0)) * page_scale * EMU_PER_PT)))
    y_emu = max(0, int(round((float(tb.y0) - float(page_rect.y0)) * page_scale * EMU_PER_PT)))
    w_emu = max(127000, int(round((float(tb.width) + 2.0) * page_scale * EMU_PER_PT)))
    h_emu = max(127000, int(round((float(tb.height) + 12.0) * page_scale * EMU_PER_PT)))

    shell_xml = f"""
    <w:drawing xmlns:w="{_NS_W}" xmlns:wp="{_NS_WP}" xmlns:a="{_NS_A}" xmlns:wps="{_NS_WPS}">
      <wp:anchor distT="0" distB="0" distL="0" distR="0" simplePos="0" relativeHeight="{z_height}"
                 behindDoc="0" locked="0" layoutInCell="1" allowOverlap="1">
        <wp:simplePos x="0" y="0"/>
        <wp:positionH relativeFrom="page"><wp:posOffset>{x_emu}</wp:posOffset></wp:positionH>
        <wp:positionV relativeFrom="page"><wp:posOffset>{y_emu}</wp:posOffset></wp:positionV>
        <wp:extent cx="{w_emu}" cy="{h_emu}"/>
        <wp:effectExtent l="0" t="0" r="0" b="0"/>
        <wp:wrapNone/>
        <wp:docPr id="{docpr_id}" name="EditableTable_{docpr_id}"/>
        <wp:cNvGraphicFramePr/>
        <a:graphic>
          <a:graphicData uri="{_NS_WPS}">
            <wps:wsp>
              <wps:cNvSpPr txBox="1"/>
              <wps:spPr>
                <a:xfrm>
                  <a:off x="0" y="0"/>
                  <a:ext cx="{w_emu}" cy="{h_emu}"/>
                </a:xfrm>
                <a:prstGeom prst="rect"><a:avLst/></a:prstGeom>
                <a:noFill/>
                <a:ln><a:noFill/></a:ln>
              </wps:spPr>
              <wps:txbx/>
              <wps:bodyPr rot="0" vert="horz" wrap="square" lIns="0" tIns="0" rIns="0" bIns="0" anchor="t" anchorCtr="0">
                <a:spAutoFit/>
              </wps:bodyPr>
            </wps:wsp>
          </a:graphicData>
        </a:graphic>
      </wp:anchor>
    </w:drawing>
    """
    el = etree.fromstring(shell_xml.encode("utf-8"))
    txbx = el.find(f".//{{{_NS_WPS}}}txbx")
    if txbx is not None:
        txbx_content = etree.SubElement(txbx, f"{{{_NS_W}}}txbxContent")
        txbx_content.append(tbl)
        trail_p = etree.SubElement(txbx_content, f"{{{_NS_W}}}p")
        trail_pPr = etree.SubElement(trail_p, f"{{{_NS_W}}}pPr")
        etree.SubElement(
            trail_pPr,
            f"{{{_NS_W}}}spacing",
            **{f"{{{_NS_W}}}before": "0", f"{{{_NS_W}}}after": "0", f"{{{_NS_W}}}line": "20", f"{{{_NS_W}}}lineRule": "exact"},
        )
    return el


def _make_empty_cell_textbox_drawing(
    cx0: float,
    cy0: float,
    cx1: float,
    cy1: float,
    page_rect: pymupdf.Rect,
    docpr_id: int,
    z_height: int,
    page_scale: float = 1.0,
) -> etree._Element:
    """Create an editable transparent RTL Word TextBox inside an empty cell of a complex screenshot-fallback table."""
    pad = 2.0
    x_emu = max(0, int(round((cx0 + pad - float(page_rect.x0)) * page_scale * EMU_PER_PT)))
    y_emu = max(0, int(round((cy0 + pad - float(page_rect.y0)) * page_scale * EMU_PER_PT)))
    w_emu = max(127000, int(round(max(12.0, (cx1 - cx0) - pad * 2) * page_scale * EMU_PER_PT)))
    h_emu = max(127000, int(round(max(12.0, (cy1 - cy0) - pad * 2) * page_scale * EMU_PER_PT)))
    empty_sz = str(max(12, int(round(22 * page_scale))))

    shell_xml = f"""
    <w:drawing xmlns:w="{_NS_W}" xmlns:wp="{_NS_WP}" xmlns:a="{_NS_A}" xmlns:wps="{_NS_WPS}">
      <wp:anchor distT="0" distB="0" distL="0" distR="0" simplePos="0" relativeHeight="{z_height}"
                 behindDoc="0" locked="0" layoutInCell="1" allowOverlap="1">
        <wp:simplePos x="0" y="0"/>
        <wp:positionH relativeFrom="page"><wp:posOffset>{x_emu}</wp:posOffset></wp:positionH>
        <wp:positionV relativeFrom="page"><wp:posOffset>{y_emu}</wp:posOffset></wp:positionV>
        <wp:extent cx="{w_emu}" cy="{h_emu}"/>
        <wp:effectExtent l="0" t="0" r="0" b="0"/>
        <wp:wrapNone/>
        <wp:docPr id="{docpr_id}" name="CellInput_{docpr_id}"/>
        <wp:cNvGraphicFramePr/>
        <a:graphic>
          <a:graphicData uri="{_NS_WPS}">
            <wps:wsp>
              <wps:cNvSpPr txBox="1"/>
              <wps:spPr>
                <a:xfrm><a:off x="0" y="0"/><a:ext cx="{w_emu}" cy="{h_emu}"/></a:xfrm>
                <a:prstGeom prst="rect"><a:avLst/></a:prstGeom>
                <a:noFill/>
                <a:ln><a:noFill/></a:ln>
              </wps:spPr>
              <wps:txbx>
                <w:txbxContent>
                  <w:p>
                    <w:pPr>
                      <w:bidi/>
                      <w:spacing w:before="0" w:after="0"/>
                      <w:jc w:val="start"/>
                      <w:rPr>
                        <w:rFonts w:ascii="Segoe UI" w:hAnsi="Segoe UI" w:cs="Segoe UI"/>
                        <w:sz w:val="{empty_sz}"/><w:szCs w:val="{empty_sz}"/><w:rtl/>
                      </w:rPr>
                    </w:pPr>
                  </w:p>
                </w:txbxContent>
              </wps:txbx>
              <wps:bodyPr rot="0" vert="horz" wrap="square" lIns="12700" tIns="12700" rIns="12700" bIns="12700" anchor="ctr" anchorCtr="0">
                <a:noAutofit/>
              </wps:bodyPr>
            </wps:wsp>
          </a:graphicData>
        </a:graphic>
      </wp:anchor>
    </w:drawing>
    """
    return etree.fromstring(shell_xml.encode("utf-8"))


def _make_editable_word_textbox_drawing(
    group_lines: list[dict[str, Any]],
    page_rect: pymupdf.Rect,
    docpr_id: int,
    z_height: int,
    page_scale: float = 1.0,
) -> etree._Element | None:
    """Build a 100% native editable Microsoft Word DrawingML TextBox (<wps:wsp>) anchored to exact page coordinates!"""
    if not group_lines:
        return None

    bx0 = min(ln["bbox"][0] for ln in group_lines)
    by0 = min(ln["bbox"][1] for ln in group_lines)
    bx1 = max(ln["bbox"][2] for ln in group_lines)
    by1 = max(ln["bbox"][3] for ln in group_lines)

    raw_w = max(14.0, bx1 - bx0)
    raw_h = max(10.0, by1 - by0)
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
            jc_val = "center"
        elif raw_w < 155.0 and body_center_spread <= 8.0 and body_center_spread <= (body_right_spread - 1.5):
            jc_val = "center"
        elif is_rtl_block and (right_spread <= 16.0 or (len(group_lines) >= 3 and body_right_spread <= 14.0 and raw_w >= 145.0)):
            jc_val = "right"
        elif (not is_rtl_block) and (left_spread <= 16.0 or (len(group_lines) >= 3 and body_left_spread <= 14.0 and raw_w >= 145.0)):
            jc_val = "left"
        elif center_spread <= min(right_spread, left_spread):
            jc_val = "center"
        else:
            jc_val = "right" if is_rtl_block else "left"
    else:
        page_cx = (float(page_rect.x0) + float(page_rect.x1)) * 0.5
        blk_cx = (bx0 + bx1) * 0.5
        if abs(blk_cx - page_cx) < (page_rect.width * 0.06) or len(all_text.strip()) <= 4:
            jc_val = "center"
        else:
            jc_val = "right" if is_rtl_block else "left"

    first_sz = max(6.0, float(group_lines[0].get("size") or 12.0))
    max_sz = max(float(ln.get("size") or 12.0) for ln in group_lines)
    is_single_line = len(group_lines) == 1

    # Detect rotated / vertical text direction from line "dir": (dx, dy)
    rot_deg = 0.0
    dir_vec = group_lines[0].get("dir")
    if isinstance(dir_vec, (tuple, list)) and len(dir_vec) >= 2:
        dx_d, dy_d = float(dir_vec[0]), float(dir_vec[1])
        if abs(dx_d) > 1e-4 or abs(dy_d) > 1e-4:
            ang = math.degrees(math.atan2(dy_d, dx_d))
            if abs(ang) > 5.0:
                rot_deg = ang

    rot_ooxml = int(round(rot_deg * 60000.0)) if abs(rot_deg) > 5.0 else 0
    if abs(rot_deg) > 5.0:
        cx_box = (bx0 + bx1) * 0.5
        cy_box = (by0 + by1) * 0.5
        rad = math.radians(rot_deg)
        est_len = max(22.0, abs(raw_w * math.cos(rad)) + abs(raw_h * math.sin(rad)))
        pad_w = min(24.0, est_len * 0.14 + 8.0)
        bw = est_len + pad_w
        bh = max(first_sz * 1.55, 16.0)
        bx0 = cx_box - bw * 0.5
        adj_by0 = cy_box - bh * 0.5
        v_anchor = "ctr"
        autofit_xml = "<a:noAutofit/>"
    else:
        pad_w = min(30.0, raw_w * 0.16 + 10.0)
        if jc_val == "center":
            bx0 = max(float(page_rect.x0), bx0 - pad_w * 0.5)
        elif jc_val == "right":
            bx0 = max(float(page_rect.x0), bx0 - pad_w)
        bw = min(float(page_rect.x1) - bx0, raw_w + pad_w)
        bw = max(22.0, bw)

        if is_single_line:
            cy_mid = (by0 + by1) * 0.5
            bh = max(raw_h * 1.40, first_sz * 1.55, 16.0)
            adj_by0 = max(float(page_rect.y0), cy_mid - bh * 0.5)
            v_anchor = "ctr"
            autofit_xml = "<a:noAutofit/>"
        else:
            top_lead = min(5.5, max(1.0, first_sz * 0.14))
            adj_by0 = max(float(page_rect.y0), by0 - top_lead)
            bh = max(18.0, raw_h * 1.14 + top_lead + 5.0)
            v_anchor = "t"
            autofit_xml = "<a:spAutoFit/>"

    x_emu = max(0, int(round((bx0 - float(page_rect.x0)) * page_scale * EMU_PER_PT)))
    y_emu = max(0, int(round((adj_by0 - float(page_rect.y0)) * page_scale * EMU_PER_PT)))
    w_emu = max(127000, int(round(bw * page_scale * EMU_PER_PT)))
    h_emu = max(127000, int(round(bh * page_scale * EMU_PER_PT)))

    line_twips: int | None = None
    line_rule = "atLeast"
    if len(group_lines) >= 2:
        steps = [
            group_lines[i + 1]["bbox"][1] - group_lines[i]["bbox"][1]
            for i in range(len(group_lines) - 1)
            if (group_lines[i + 1]["bbox"][1] - group_lines[i]["bbox"][1]) > 4.0
        ]
        if steps:
            avg_pt = sum(steps) / len(steps)
            min_safe_pt = max(8.0, max_sz * 1.14)
            target_pt = max(avg_pt * 0.98, min_safe_pt)
            line_twips = max(100, int(round(target_pt * page_scale * 20.0)))
            line_rule = "atLeast"

    txbx_content = etree.Element(f"{{{_NS_W}}}txbxContent")
    for ln in group_lines:
        p = etree.SubElement(txbx_content, f"{{{_NS_W}}}p")
        _append_runs_to_word_p(
            p,
            ln,
            jc_val,
            line_twips=line_twips,
            line_rule=line_rule,
            size_scale=page_scale,
        )

    rot_attr = f' rot="{rot_ooxml}"' if rot_ooxml != 0 else ""
    shell_xml = f"""
    <w:drawing xmlns:w="{_NS_W}" xmlns:wp="{_NS_WP}" xmlns:a="{_NS_A}" xmlns:wps="{_NS_WPS}">
      <wp:anchor distT="0" distB="0" distL="0" distR="0" simplePos="0" relativeHeight="{z_height}"
                 behindDoc="0" locked="0" layoutInCell="1" allowOverlap="1">
        <wp:simplePos x="0" y="0"/>
        <wp:positionH relativeFrom="page"><wp:posOffset>{x_emu}</wp:posOffset></wp:positionH>
        <wp:positionV relativeFrom="page"><wp:posOffset>{y_emu}</wp:posOffset></wp:positionV>
        <wp:extent cx="{w_emu}" cy="{h_emu}"/>
        <wp:effectExtent l="0" t="0" r="0" b="0"/>
        <wp:wrapNone/>
        <wp:docPr id="{docpr_id}" name="TextBox_{docpr_id}"/>
        <wp:cNvGraphicFramePr/>
        <a:graphic>
          <a:graphicData uri="{_NS_WPS}">
            <wps:wsp>
              <wps:cNvSpPr txBox="1"/>
              <wps:spPr>
                <a:xfrm{rot_attr}>
                  <a:off x="0" y="0"/>
                  <a:ext cx="{w_emu}" cy="{h_emu}"/>
                </a:xfrm>
                <a:prstGeom prst="rect"><a:avLst/></a:prstGeom>
                <a:noFill/>
                <a:ln><a:noFill/></a:ln>
              </wps:spPr>
              <wps:txbx/>
              <wps:bodyPr rot="0" vert="horz" wrap="square" lIns="0" tIns="0" rIns="0" bIns="0" anchor="{v_anchor}" anchorCtr="0">
                {autofit_xml}
              </wps:bodyPr>
            </wps:wsp>
          </a:graphicData>
        </a:graphic>
      </wp:anchor>
    </w:drawing>
    """
    drawing = etree.fromstring(shell_xml.encode("utf-8"))
    txbx = drawing.find(f".//{{{_NS_WPS}}}txbx")
    if txbx is not None:
        txbx.append(txbx_content)
    return drawing


def _annotate_drawings_with_clip_stack(
    drawings: list[dict[str, Any]],
    page_rect: pymupdf.Rect,
) -> list[dict[str, Any]]:
    """Track PyMuPDF extended clip stack by `level` and attach `_active_clip` to each drawing."""
    clip_stack: dict[int, pymupdf.Rect] = {}
    out: list[dict[str, Any]] = []
    for d in drawings:
        lvl = int(d.get("level") or 0)
        for k in [k for k in clip_stack if k >= lvl]:
            del clip_stack[k]
        if d.get("type") == "clip":
            cr = d.get("scissor") or d.get("rect")
            if cr is not None:
                clip_stack[lvl] = pymupdf.Rect(cr)
            out.append(d)
            continue
        eff_clip = pymupdf.Rect(page_rect)
        for ck in sorted(clip_stack):
            eff_clip = eff_clip & clip_stack[ck]
        if d.get("scissor") is not None:
            eff_clip = eff_clip & pymupdf.Rect(d["scissor"])
        d_copy = dict(d)
        d_copy["_active_clip"] = eff_clip
        out.append(d_copy)
    return out


def _drawing_style_key(d: dict[str, Any]) -> tuple[Any, ...]:
    dtype = str(d.get("type") or "")
    has_fill = ("f" in dtype) if dtype else (d.get("fill") is not None)
    has_stroke = ("s" in dtype) if dtype else (d.get("color") is not None)
    fhex = _rgb_tuple_to_hex(d.get("fill")) if has_fill else None
    shex = _rgb_tuple_to_hex(d.get("color")) if has_stroke else None
    sw = round(float(d.get("width") or 0.0), 2)
    fop = round(float(d.get("fill_opacity") if d.get("fill_opacity") is not None else 1.0), 2)
    sop = round(float(d.get("stroke_opacity") if d.get("stroke_opacity") is not None else 1.0), 2)
    clip = d.get("_active_clip")
    clip_k = (round(clip.x0, 1), round(clip.y0, 1), round(clip.x1, 1), round(clip.y1, 1)) if clip else None
    return (dtype, fhex, shex, sw, fop, sop, str(d.get("dashes") or ""), bool(d.get("closePath")), clip_k)


def _compact_drawings_if_needed(
    drawings: list[dict[str, Any]],
    page_rect: pymupdf.Rect,
    max_count: int = 4000,
) -> list[dict[str, Any]]:
    """Filter clipped-out drawings and merge consecutive small identically-styled shapes if > max_count."""
    visible: list[dict[str, Any]] = []
    for d in drawings:
        if d.get("type") == "clip":
            continue
        r = d.get("rect")
        clip = d.get("_active_clip") or page_rect
        if not r or clip.is_empty or not pymupdf.Rect(r).intersects(clip):
            continue
        visible.append(d)

    if len(visible) <= max_count:
        return visible

    merged: list[dict[str, Any]] = []
    for d in visible:
        r = pymupdf.Rect(d["rect"])
        items = list(d.get("items") or [])
        is_small = (r.width * r.height <= 625.0) or (len(items) <= 6)
        if merged and is_small:
            prev = merged[-1]
            pr_prev = pymupdf.Rect(prev["rect"])
            prev_items = prev.get("items") or []
            prev_small = (pr_prev.width * pr_prev.height <= 625.0) or (len(prev_items) <= 6)
            if prev_small and len(prev_items) + len(items) <= 200 and _drawing_style_key(prev) == _drawing_style_key(d):
                comb = pr_prev | r
                if comb.width <= page_rect.width * 0.65 and comb.height <= page_rect.height * 0.65:
                    can_concat = all(it[0] in ("re", "qu") for it in prev_items) and all(it[0] in ("re", "qu") for it in items)
                    if not can_concat and prev_items and items:
                        last_it, first_it = prev_items[-1], items[0]
                        if last_it[0] in ("l", "c") and first_it[0] in ("l", "c"):
                            p_end = last_it[-1]
                            p_start = first_it[1]
                            if abs(p_end.x - p_start.x) > 0.35 or abs(p_end.y - p_start.y) > 0.35:
                                can_concat = True
                    if can_concat:
                        prev["items"] = prev_items + items
                        prev["rect"] = comb
                        continue
        merged.append(dict(d))

    if len(merged) <= max_count:
        return merged

    indexed = list(enumerate(merged))
    indexed.sort(
        key=lambda kv: (kv[1]["rect"].width * kv[1]["rect"].height) if kv[1].get("rect") else 0.0,
        reverse=True,
    )
    keep = {kv[0] for kv in indexed[:max_count]}
    return [d for i, d in enumerate(merged) if i in keep]


def _attach_line_directions(visual_lines: list[dict[str, Any]], blocks: list[dict[str, Any]]) -> None:
    """Attach non-horizontal PyMuPDF `dir` vectors from raw text blocks onto visual_lines."""
    rot_entries: list[tuple[pymupdf.Rect, tuple[float, float]]] = []
    for blk in blocks:
        if blk.get("type") != 0:
            continue
        for ln in blk.get("lines") or []:
            dv = ln.get("dir")
            bb = ln.get("bbox")
            if not dv or not bb or len(dv) < 2:
                continue
            ang = math.degrees(math.atan2(float(dv[1]), float(dv[0])))
            if abs(ang) > 5.0:
                rot_entries.append((pymupdf.Rect(bb), (float(dv[0]), float(dv[1]))))
    if not rot_entries:
        return
    for vln in visual_lines:
        vb = pymupdf.Rect(vln["bbox"])
        v_area = max(1.0, vb.get_area())
        best_dir = None
        best_ov = 0.0
        for rb, dv in rot_entries:
            inter = vb & rb
            if not inter.is_empty:
                ov = inter.get_area() / min(v_area, max(1.0, rb.get_area()))
                if ov > best_ov and ov >= 0.40:
                    best_ov = ov
                    best_dir = dv
        if best_dir is not None:
            vln["dir"] = best_dir


def _load_xref_pil_image(doc_pdf: pymupdf.Document, xref: int) -> Image.Image | None:
    try:
        pix = pymupdf.Pixmap(doc_pdf, xref)
        if pix.n - pix.alpha > 3:
            pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
        img_dict = doc_pdf.extract_image(xref)
        smask = img_dict.get("smask", 0) if isinstance(img_dict, dict) else 0
        if smask and smask > 0:
            try:
                mask_pix = pymupdf.Pixmap(doc_pdf, smask)
                if mask_pix.width == pix.width and mask_pix.height == pix.height:
                    pix = pymupdf.Pixmap(pix, mask_pix)
            except Exception:
                pass
        mode = "RGBA" if pix.alpha else "RGB"
        return Image.frombytes(mode, [pix.width, pix.height], pix.samples)
    except Exception:
        return None


def _has_non_trivial_img_transform(info: dict[str, Any]) -> bool:
    tr = info.get("transform")
    if not tr or len(tr) < 4:
        return False
    a, b, c, d = float(tr[0]), float(tr[1]), float(tr[2]), float(tr[3])
    return abs(b) > 1e-3 or abs(c) > 1e-3 or a < 0 or d < 0


def _apply_img_transform_pil(im: Image.Image, tr: tuple[float, ...], raw_bbox: pymupdf.Rect) -> Image.Image:
    a, b, c, d, e, f = (float(tr[i]) for i in range(6))
    if abs(b) <= 1e-3 and abs(c) <= 1e-3:
        if a < 0:
            im = im.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        if d < 0:
            im = im.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
        return im
    if abs(a) <= 1e-3 and abs(d) <= 1e-3:
        if b < 0 and c > 0:
            return im.transpose(Image.Transpose.ROTATE_90)
        if b > 0 and c < 0:
            return im.transpose(Image.Transpose.ROTATE_270)
        if b < 0 and c < 0:
            return im.transpose(Image.Transpose.TRANSVERSE)
        return im.transpose(Image.Transpose.TRANSPOSE)

    # General non-orthogonal rotation/skew mapped onto RGBA canvas matching raw_bbox
    W, H = im.size
    rw = max(1.0, float(raw_bbox.width))
    rh = max(1.0, float(raw_bbox.height))
    scale_px = min(2.0, max(1.0, max(W, H) / max(rw, rh)))
    out_w = max(8, min(2800, int(round(rw * scale_px))))
    out_h = max(8, min(2800, int(round(rh * scale_px))))

    m00, m01 = a / max(1, W), c / max(1, H)
    m10, m11 = b / max(1, W), d / max(1, H)
    det = m00 * m11 - m01 * m10
    if abs(det) < 1e-9:
        return im
    sx = rw / float(out_w)
    sy = rh / float(out_h)
    dx0 = float(raw_bbox.x0) - e
    dy0 = float(raw_bbox.y0) - f
    coeffs = (
        (m11 * sx) / det,
        (-m01 * sy) / det,
        (m11 * dx0 - m01 * dy0) / det,
        (-m10 * sx) / det,
        (m00 * sy) / det,
        (-m10 * dx0 + m00 * dy0) / det,
    )
    return im.convert("RGBA").transform((out_w, out_h), Image.Transform.AFFINE, coeffs, resample=Image.Resampling.BICUBIC)


def _match_bboxlog_seqno(
    rect: pymupdf.Rect,
    bboxlog_imgs: list[tuple[int, pymupdf.Rect]],
    used_indices: set[int],
    fallback: int,
) -> int:
    best_seq = -1
    best_score = 0.0
    r_area = max(1.0, rect.get_area())
    for seq_idx, bb in bboxlog_imgs:
        if seq_idx in used_indices:
            continue
        inter = rect & bb
        if inter.is_empty:
            continue
        ov = inter.get_area() / max(1.0, min(r_area, max(1.0, bb.get_area())))
        if ov > best_score:
            best_score = ov
            best_seq = seq_idx
    if best_seq >= 0 and best_score >= 0.35:
        used_indices.add(best_seq)
        return best_seq
    return fallback


def _build_native_editable_docx(pdf_path: str, out_docx: str, tmp_dir: str) -> bool:
    """Build a 100% NATIVE EDITABLE Microsoft Word (.docx):
    - Native editable Vector Shapes (<wps:wsp><a:custGeom>) — ZERO full-page background screenshots!
    - Independent movable Raster Images (<pic:pic>) with alpha transparency & exact transforms/crops
    - Native editable RTL/LTR Word Tables (<w:tbl>) with exact column widths, hmerge + vmerge, fills & typable cells
    - Native editable Arabic RTL / English LTR TextBoxes (<wps:wsp txBox="1">) with accurate alignment & rotation!
    """
    from docx import Document as DocxDocument
    from docx.enum.section import WD_ORIENT, WD_SECTION
    from docx.shared import Emu, Pt

    doc_pdf = pymupdf.open(pdf_path)
    try:
        if doc_pdf.page_count == 0:
            return False

        word_doc = DocxDocument()
        docpr_id = 100
        img_cache: dict[tuple[int, int, int], bytes] = {}
        max_dim_pt = 21.8 * 72.0  # Strict Word 22-inch OOXML page limit safety margin (1569.6 pt)

        prev_w_emu = -1
        prev_h_emu = -1
        for pi in range(doc_pdf.page_count):
            page = doc_pdf[pi]
            pr = page.rect
            page_scale = min(1.0, max_dim_pt / max(pr.width, pr.height, 1.0))
            w_emu = int(round(pr.width * page_scale * EMU_PER_PT))
            h_emu = int(round(pr.height * page_scale * EMU_PER_PT))

            if pi == 0:
                sec = word_doc.sections[0]
                anchor_p = word_doc.paragraphs[0] if word_doc.paragraphs else word_doc.add_paragraph()
            else:
                if abs(prev_w_emu - w_emu) < 25400 and abs(prev_h_emu - h_emu) < 25400:
                    anchor_p = word_doc.add_paragraph()
                    anchor_p.paragraph_format.page_break_before = True
                    sec = word_doc.sections[-1]
                else:
                    sec = word_doc.add_section(WD_SECTION.NEW_PAGE)
                    anchor_p = word_doc.add_paragraph()
            prev_w_emu = w_emu
            prev_h_emu = h_emu

            sec.orientation = WD_ORIENT.LANDSCAPE if pr.width > pr.height else WD_ORIENT.PORTRAIT
            sec.page_width = Emu(w_emu)
            sec.page_height = Emu(h_emu)
            sec.top_margin = Emu(0)
            sec.bottom_margin = Emu(0)
            sec.left_margin = Emu(0)
            sec.right_margin = Emu(0)
            sec.header_distance = Emu(0)
            sec.footer_distance = Emu(0)

            anchor_p.paragraph_format.space_before = Pt(0)
            anchor_p.paragraph_format.space_after = Pt(0)

            # 0. Extract & rescue all text lines on the page FIRST so tables, inpainting & textboxes share exact text
            tdict = page.get_text("dict") or {}
            blocks = tdict.get("blocks") or []
            raw_visual_lines = _flatten_and_merge_row_lines(blocks)
            _attach_line_directions(raw_visual_lines, blocks)
            is_scanned_page = (len(raw_visual_lines) == 0) and bool(page.get_image_info(xrefs=False))
            visual_lines = _rescue_garbled_lines_on_page(page, raw_visual_lines, tmp_dir, doc=doc_pdf)
            if not is_scanned_page:
                _attach_line_directions(visual_lines, blocks)

            # 1. Detect real vector tables AND raster table images
            from .raster_table import detect_raster_tables_on_page

            raw_drawings = page.get_drawings(extended=True) or []
            drawings = _annotate_drawings_with_clip_stack(raw_drawings, pr)
            tables = _detect_real_tables(page, drawings)
            raster_tables, suppressed_img_rects = detect_raster_tables_on_page(
                page, doc_pdf, tmp_dir, existing_tables=tables
            )
            suppressed_draw_indices: set[int] = set()
            for tinfo in tables:
                suppressed_draw_indices.update(tinfo["drawing_indices"])
            tables.extend(raster_tables)

            kept_drawings = [d for i, d in enumerate(drawings) if i not in suppressed_draw_indices]
            filtered_drawings = _compact_drawings_if_needed(kept_drawings, pr, max_count=4000)

            # 2 & 3. Emit Vector Shapes + Raster Images in TRUE Painter's Z-order via seqno + page.get_bboxlog()
            bboxlog_imgs: list[tuple[int, pymupdf.Rect]] = []
            try:
                for b_idx, b_item in enumerate(page.get_bboxlog() or []):
                    if b_item and b_item[0] == "fill-image":
                        bboxlog_imgs.append((b_idx, pymupdf.Rect(b_item[1])))
            except Exception:
                bboxlog_imgs = []

            used_img_seqnos: set[int] = set()
            paint_ops: list[tuple[int, int, str, Any]] = []
            fallback_seq = len(bboxlog_imgs) + len(filtered_drawings) + 10

            for idx_d, drw in enumerate(filtered_drawings):
                seq = int(drw["seqno"]) if drw.get("seqno") is not None else idx_d
                paint_ops.append((seq, idx_d, "shape", drw))

            img_infos = page.get_image_info(xrefs=True) or []
            seen_img_boxes: set[tuple[int, int, int, int, int]] = set()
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
                if any((not t["buildable"]) and t["bbox"].intersects(ir) for t in tables):
                    continue
                if any((sr & ir).get_area() >= 0.45 * min(ir.get_area(), sr.get_area()) for sr in suppressed_img_rects):
                    continue
                if xref <= 0:
                    inline_rects.append(ir)
                    continue
                key = (xref, int(round(ir.x0)), int(round(ir.y0)), int(round(ir.x1)), int(round(ir.y1)))
                if key in seen_img_boxes:
                    continue
                seen_img_boxes.add(key)
                seq = _match_bboxlog_seqno(raw_ir, bboxlog_imgs, used_img_seqnos, fallback_seq + idx_i)
                paint_ops.append((seq, len(filtered_drawings) + idx_i, "image", (info, raw_ir, ir)))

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
                    seq = _match_bboxlog_seqno(mr, bboxlog_imgs, used_img_seqnos, fallback_seq + 500 + idx_m)
                    paint_ops.append((seq, len(filtered_drawings) + len(img_infos) + idx_m, "inline", mr))

            paint_ops.sort(key=lambda item: (item[0], item[1]))
            z_cursor = 10000
            for _seq, _tie, kind, payload in paint_ops:
                if kind == "shape":
                    shp_el = _make_native_vector_shape_drawing(payload, pr, docpr_id, z_cursor, page_scale=page_scale)
                    if shp_el is not None:
                        r_shp = anchor_p.add_run()
                        r_shp._r.append(shp_el)
                        docpr_id += 1
                        z_cursor += 32
                elif kind == "image":
                    info, raw_ir, ir = payload
                    xref = int(info.get("xref") or 0)
                    is_bg_scan = is_scanned_page and ir.width >= pr.width * 0.70 and ir.height >= pr.height * 0.70
                    has_scan_content = is_scanned_page and bool(visual_lines or tables)
                    has_tr = _has_non_trivial_img_transform(info)
                    has_bleed = (
                        abs(ir.x0 - raw_ir.x0) > 0.5
                        or abs(ir.y0 - raw_ir.y0) > 0.5
                        or abs(raw_ir.x1 - ir.x1) > 0.5
                        or abs(raw_ir.y1 - ir.y1) > 0.5
                    )

                    src_rect: tuple[int, int, int, int] | None = None
                    stream: io.BytesIO | None = None

                    if has_tr or (has_scan_content and ir.width >= pr.width * 0.40 and ir.height >= pr.height * 0.40):
                        pil_im = _load_xref_pil_image(doc_pdf, xref)
                        if pil_im is not None:
                            if has_tr:
                                pil_im = _apply_img_transform_pil(pil_im, info["transform"], raw_ir)
                            # On scanned pages with extracted OCR text/tables, erase ink pixels so NO double ghost text remains
                            if has_scan_content:
                                if has_bleed and raw_ir.width > 0 and raw_ir.height > 0:
                                    pw, ph = pil_im.size
                                    cx0 = max(0, int(round((ir.x0 - raw_ir.x0) / raw_ir.width * pw)))
                                    cy0 = max(0, int(round((ir.y0 - raw_ir.y0) / raw_ir.height * ph)))
                                    cx1 = min(pw, int(round((ir.x1 - raw_ir.x0) / raw_ir.width * pw)))
                                    cy1 = min(ph, int(round((ir.y1 - raw_ir.y0) / raw_ir.height * ph)))
                                    if cx1 > cx0 + 4 and cy1 > cy0 + 4:
                                        pil_im = pil_im.crop((cx0, cy0, cx1, cy1))
                                        has_bleed = False
                                pil_rgb = pil_im.convert("RGB")
                                pw, ph = pil_rgb.size
                                sx_p = pw / max(1e-6, float(ir.width))
                                sy_p = ph / max(1e-6, float(ir.height))
                                ocr_px = [
                                    {
                                        "bbox_px": (
                                            int(round((ln["bbox"][0] - ir.x0) * sx_p)),
                                            int(round((ln["bbox"][1] - ir.y0) * sy_p)),
                                            int(round((ln["bbox"][2] - ir.x0) * sx_p)),
                                            int(round((ln["bbox"][3] - ir.y0) * sy_p)),
                                        )
                                    }
                                    for ln in visual_lines
                                    if pymupdf.Rect(ln["bbox"]).intersects(ir)
                                ]
                                tbl_px = [
                                    (
                                        int(round((tinfo["bbox"].x0 - ir.x0) * sx_p)),
                                        int(round((tinfo["bbox"].y0 - ir.y0) * sy_p)),
                                        int(round((tinfo["bbox"].x1 - ir.x0) * sx_p)),
                                        int(round((tinfo["bbox"].y1 - ir.y0) * sy_p)),
                                    )
                                    for tinfo in tables
                                    if tinfo["bbox"].intersects(ir)
                                ]
                                if ocr_px or tbl_px:
                                    mask = build_tight_text_erase_mask(pil_rgb, ocr_px, tbl_px)
                                    pil_im = inpaint_text_regions(pil_rgb, mask)
                            data = _optimize_pil_image_bytes(
                                pil_im,
                                display_w_pt=float(ir.width) * page_scale,
                                display_h_pt=float(ir.height) * page_scale,
                            )
                            stream = io.BytesIO(data)
                            stream.seek(0)

                    if stream is None:
                        stream = _extract_image_stream(
                            doc_pdf,
                            xref,
                            display_w_pt=float(ir.width) * page_scale,
                            display_h_pt=float(ir.height) * page_scale,
                            cache=img_cache,
                        )
                    if stream is None:
                        continue

                    if has_bleed and raw_ir.width > 0 and raw_ir.height > 0:
                        src_rect = (
                            int(round(max(0.0, (ir.x0 - raw_ir.x0) / raw_ir.width) * 100000)),
                            int(round(max(0.0, (ir.y0 - raw_ir.y0) / raw_ir.height) * 100000)),
                            int(round(max(0.0, (raw_ir.x1 - ir.x1) / raw_ir.width) * 100000)),
                            int(round(max(0.0, (raw_ir.y1 - ir.y1) / raw_ir.height) * 100000)),
                        )

                    r_id, _img = word_doc.part.get_or_add_image(stream)
                    ix_emu = max(0, int(round((float(ir.x0) - float(pr.x0)) * page_scale * EMU_PER_PT)))
                    iy_emu = max(0, int(round((float(ir.y0) - float(pr.y0)) * page_scale * EMU_PER_PT)))
                    iw_emu = max(12700, int(round(float(ir.width) * page_scale * EMU_PER_PT)))
                    ih_emu = max(12700, int(round(float(ir.height) * page_scale * EMU_PER_PT)))
                    pic_el = _make_anchored_picture_drawing(
                        r_id,
                        ix_emu,
                        iy_emu,
                        iw_emu,
                        ih_emu,
                        docpr_id,
                        15 if is_bg_scan else z_cursor,
                        behind=is_bg_scan,
                        name_prefix="Image",
                        src_rect=src_rect,
                    )
                    r_pic = anchor_p.add_run()
                    r_pic._r.append(pic_el)
                    docpr_id += 1
                    z_cursor += 32
                elif kind == "inline":
                    mr = payload
                    try:
                        bio = _extract_inline_graphic_stream(page, mr, dpi=240)
                        if bio is None:
                            continue
                        r_id, _img = word_doc.part.get_or_add_image(bio)
                        ix_emu = max(0, int(round((float(mr.x0) - float(pr.x0)) * page_scale * EMU_PER_PT)))
                        iy_emu = max(0, int(round((float(mr.y0) - float(pr.y0)) * page_scale * EMU_PER_PT)))
                        iw_emu = max(12700, int(round(float(mr.width) * page_scale * EMU_PER_PT)))
                        ih_emu = max(12700, int(round(float(mr.height) * page_scale * EMU_PER_PT)))
                        pic_el = _make_anchored_picture_drawing(
                            r_id, ix_emu, iy_emu, iw_emu, ih_emu, docpr_id, z_cursor, behind=False, name_prefix="InlineGraphic"
                        )
                        r_pic = anchor_p.add_run()
                        r_pic._r.append(pic_el)
                        docpr_id += 1
                        z_cursor += 32
                    except Exception:
                        pass

            # 4. Partition text lines into Table Cells vs Outside TextBoxes
            consumed_line_indices: set[int] = set()
            z_cursor = max(z_cursor + 2000, 200000000)

            for tinfo in tables:
                tb: pymupdf.Rect = tinfo["bbox"]
                col_xs: list[float] = tinfo["col_xs"]
                row_ys: list[float] = tinfo["row_ys"]
                R: int = tinfo["rows"]
                C: int = tinfo["cols"]
                vmerge = tinfo["vmerge"]

                cell_lines: dict[tuple[int, int], list[dict[str, Any]]] = {}
                if tinfo.get("is_raster_table") and tinfo.get("raster_cell_lines"):
                    for k, v in tinfo["raster_cell_lines"].items():
                        cell_lines[k] = list(v)
                digital_cell_lines: dict[tuple[int, int], list[dict[str, Any]]] = {}
                hmerge = tinfo.get("hmerge")
                for li, ln in enumerate(visual_lines):
                    if li in consumed_line_indices:
                        continue
                    lx0, ly0, lx1, ly1 = ln["bbox"]
                    lcx = (lx0 + lx1) * 0.5
                    lcy = (ly0 + ly1) * 0.5
                    if (tb.x0 - 3.0) <= lcx <= (tb.x1 + 3.0) and (tb.y0 - 3.0) <= lcy <= (tb.y1 + 3.0):
                        r_hit = next((i for i in range(R) if row_ys[i] - 2.0 <= lcy <= row_ys[i + 1] + 2.0), None)
                        if r_hit is None:
                            r_hit = min(range(R), key=lambda i: abs(lcy - (row_ys[i] + row_ys[i + 1]) * 0.5))
                        c_hit = next((j for j in range(C) if col_xs[j] - 2.0 <= lcx <= col_xs[j + 1] + 2.0), None)
                        if c_hit is None:
                            c_hit = min(range(C), key=lambda j: abs(lcx - (col_xs[j] + col_xs[j + 1]) * 0.5))
                        for _ in range(2):
                            while r_hit > 0 and vmerge[r_hit][c_hit] == "continue":
                                r_hit -= 1
                            if hmerge:
                                while c_hit > 0 and hmerge[r_hit][c_hit] == 0:
                                    c_hit -= 1
                        if tinfo.get("is_raster_table"):
                            spans = ln.get("spans") or []
                            is_clean_digital = bool(spans) and not any(
                                sp.get("_rescued") or sp.get("_scanned") for sp in spans
                            ) and not is_garbled_text("".join(str(sp.get("text") or "") for sp in spans))
                            if is_clean_digital:
                                digital_cell_lines.setdefault((r_hit, c_hit), []).append(ln)
                        else:
                            cell_lines.setdefault((r_hit, c_hit), []).append(ln)
                        consumed_line_indices.add(li)

                if tinfo.get("is_raster_table") and digital_cell_lines:
                    for cell_key, dig_lns in digital_cell_lines.items():
                        cell_lines[cell_key] = dig_lns

                if tinfo["buildable"]:
                    tbl_el = _make_native_word_table_drawing(
                        tinfo, cell_lines, pr, docpr_id, z_cursor, page_scale=page_scale
                    )
                    r_tbl = anchor_p.add_run()
                    r_tbl._r.append(tbl_el)
                    docpr_id += 1
                    z_cursor += 1024
                else:
                    design_full = render_page_design_only_image(doc_pdf, pi, dpi=220)
                    if design_full is not None:
                        sx = design_full.width / max(1.0, float(pr.width))
                        sy = design_full.height / max(1.0, float(pr.height))
                        crop_box = (
                            max(0, int(round((tb.x0 - pr.x0) * sx))),
                            max(0, int(round((tb.y0 - pr.y0) * sy))),
                            min(design_full.width, int(round((tb.x1 - pr.x0) * sx))),
                            min(design_full.height, int(round((tb.y1 - pr.y0) * sy))),
                        )
                        if crop_box[2] > crop_box[0] + 4 and crop_box[3] > crop_box[1] + 4:
                            crop_im = design_full.crop(crop_box)
                            bio = io.BytesIO(
                                _optimize_pil_image_bytes(
                                    crop_im,
                                    display_w_pt=float(tb.width) * page_scale,
                                    display_h_pt=float(tb.height) * page_scale,
                                    target_dpi=220.0,
                                )
                            )
                            bio.seek(0)
                            r_id, _img = word_doc.part.get_or_add_image(bio)
                            pic_el = _make_anchored_picture_drawing(
                                r_id,
                                max(0, int(round((tb.x0 - pr.x0) * page_scale * EMU_PER_PT))),
                                max(0, int(round((tb.y0 - pr.y0) * page_scale * EMU_PER_PT))),
                                max(12700, int(round(tb.width * page_scale * EMU_PER_PT))),
                                max(12700, int(round(tb.height * page_scale * EMU_PER_PT))),
                                docpr_id,
                                z_cursor,
                                behind=False,
                                name_prefix="TableGraphic",
                            )
                            r_pic = anchor_p.add_run()
                            r_pic._r.append(pic_el)
                            docpr_id += 1
                            z_cursor += 256
                    for r_i in range(R):
                        for c_i in range(C):
                            if vmerge[r_i][c_i] == "continue":
                                continue
                            if hmerge and hmerge[r_i][c_i] == 0:
                                continue
                            r_end = r_i + 1
                            while r_end < R and vmerge[r_end][c_i] == "continue":
                                r_end += 1
                            c_span = int(hmerge[r_i][c_i]) if hmerge else 1
                            c_end = min(C, c_i + max(1, c_span))
                            lns = cell_lines.get((r_i, c_i))
                            if lns:
                                tb_el = _make_editable_word_textbox_drawing(
                                    lns, pr, docpr_id, z_cursor, page_scale=page_scale
                                )
                            else:
                                tb_el = _make_empty_cell_textbox_drawing(
                                    col_xs[c_i],
                                    row_ys[r_i],
                                    col_xs[c_end],
                                    row_ys[r_end],
                                    pr,
                                    docpr_id,
                                    z_cursor,
                                    page_scale=page_scale,
                                )
                            if tb_el is not None:
                                r_tb = anchor_p.add_run()
                                r_tb._r.append(tb_el)
                                docpr_id += 1
                                z_cursor += 64

            # 5. Emit 100% NATIVE EDITABLE Word TextBoxes (<wps:wsp txBox="1">) for all remaining non-table text!
            remaining_lines = [ln for i, ln in enumerate(visual_lines) if i not in consumed_line_indices]
            groups = _group_lines_into_textboxes(remaining_lines)
            z_cursor = max(z_cursor + 2000, 251659264)
            for g in groups:
                tb_el = _make_editable_word_textbox_drawing(g, pr, docpr_id, z_cursor, page_scale=page_scale)
                if tb_el is not None:
                    tb_run = anchor_p.add_run()
                    tb_run._r.append(tb_el)
                    docpr_id += 1
                    z_cursor += 512

        os.makedirs(os.path.dirname(os.path.abspath(out_docx)), exist_ok=True)
        word_doc.save(out_docx)
        _recompress_ooxml_zip(out_docx)
        return os.path.isfile(out_docx) and os.path.getsize(out_docx) > 1024
    finally:
        doc_pdf.close()


def convert_vector_to_docx(src_path: str, out_docx: str) -> dict[str, Any]:
    """Convert .ai / .pdf / .eps / .svg into a 100% native editable Microsoft Word (.docx)."""
    with tempfile.TemporaryDirectory(prefix="cdrop_v2d_") as tmp:
        ext = os.path.splitext(src_path)[1].lower()
        if ext == ".pdf":
            pdf_for_conv = src_path
            doc_probe = open_as_vector_pdf(src_path, tmp)
            page_count = doc_probe.page_count
            doc_probe.close()
        else:
            vec_doc = open_as_vector_pdf(src_path, tmp)
            page_count = vec_doc.page_count
            pdf_for_conv = os.path.join(tmp, "normalized_vector.pdf")
            vec_doc.save(pdf_for_conv, deflate=True)
            vec_doc.close()

        # Route all graphic/design, Arabic, broken-CMap, scanned, and vector PDFs through our
        # 100% Native Editable Word Engine (native <a:custGeom> shapes, native <w:tbl> RTL tables,
        # Alexandria/installed fonts, fixed parentheses, and 10x lighter optimized media)!
        if _pdf_needs_native_engine(pdf_for_conv, src_ext=ext):
            if _build_native_editable_docx(pdf_for_conv, out_docx, tmp):
                return {"ok": True, "output_path": out_docx, "pages": page_count, "engine": "native_editable_docx"}

        if _word_com_pdf_to_docx(pdf_for_conv, out_docx):
            _recompress_ooxml_zip(out_docx)
            return {"ok": True, "output_path": out_docx, "pages": page_count, "engine": "word_native_reflow"}

        if _pdf2docx_fallback(pdf_for_conv, out_docx):
            _recompress_ooxml_zip(out_docx)
            return {"ok": True, "output_path": out_docx, "pages": page_count, "engine": "pdf2docx_editable"}

        if _build_native_editable_docx(pdf_for_conv, out_docx, tmp):
            return {"ok": True, "output_path": out_docx, "pages": page_count, "engine": "native_editable_docx"}

        raise RuntimeError("تعذر تحويل الملف إلى Word قابل للتعديل.")
