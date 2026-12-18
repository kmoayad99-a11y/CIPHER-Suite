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

import io
import os
import tempfile
from typing import Any

import pymupdf
from lxml import etree

from .arabic_ocr import (
    has_arabic,
    is_garbled_text,
    render_page_design_only_image,
    sanitize_xml_text,
)
from .vector_to_pptx import (
    _clean_font_name,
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
    import subprocess
    import sys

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
        import pythoncom
        import win32com.client

        if not getattr(sys, "frozen", False):
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            proc = subprocess.run(
                [sys.executable, "-c", worker_code, pdf_path, out_docx],
                capture_output=True,
                timeout=timeout_s,
                creationflags=flags,
            )
            return proc.returncode == 0 and os.path.isfile(out_docx) and os.path.getsize(out_docx) > 1024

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
                os.path.abspath(pdf_path),
                ConfirmConversions=False,
                ReadOnly=True,
                AddToRecentFiles=False,
                NoEncodingDialog=True,
            )
            os.makedirs(os.path.dirname(os.path.abspath(out_docx)), exist_ok=True)
            doc.SaveAs2(os.path.abspath(out_docx), FileFormat=16)
            return os.path.isfile(out_docx) and os.path.getsize(out_docx) > 1024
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

    Returns True for BOTH Arabic AND English:
    - Any vector design source (.ai / .eps / .svg)
    - Any broken-CMap PDF
    - Any scanned / image-only PDF (triggers automatic ar-SA / en-US OCR into live editable text!)
    - Any PDF with Arabic text (guarantees exact RTL alignment, fixed parentheses, installed fonts & RTL tables!)
    - Any graphic / worksheet / form / table / hybrid image PDF (keeps shapes & tables 100% native editable!)
    """
    if src_ext in (".ai", ".eps", ".svg"):
        return True
    doc = pymupdf.open(pdf_path)
    try:
        if doc.page_count == 0:
            return False
        for i in range(min(6, doc.page_count)):
            page = doc[i]
            txt = page.get_text("text") or ""
            if is_garbled_text(txt) or has_arabic(txt):
                return True
            # Scanned / image-only page OR hybrid page with embedded images (could contain raster tables / logos / worksheets!)
            if page.get_image_info(xrefs=False):
                return True
            # Graphic/design/worksheet/table page with vector shapes/cards/grid lines
            drawings = page.get_drawings() or []
            if len(drawings) >= 4:
                return True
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
) -> etree._Element:
    """Build an independent movable Word <w:drawing><wp:anchor><pic:pic> at exact page coordinates."""
    behind_str = "1" if behind else "0"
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


def _make_native_vector_shape_drawing(
    drawing: dict[str, Any],
    page_rect: pymupdf.Rect,
    docpr_id: int,
    z_height: int,
) -> etree._Element | None:
    """Build a TRUE 100% NATIVE EDITABLE Word DrawingML Vector Shape (<wps:wsp><a:custGeom>) from a PDF path!"""
    if drawing.get("type") == "clip":
        return None

    rect = drawing.get("rect")
    items = drawing.get("items") or []
    if not rect or not items or not rect.intersects(page_rect):
        return None

    dtype = str(drawing.get("type") or "")
    has_fill_flag = ("f" in dtype) if dtype else (drawing.get("fill") is not None)
    has_stroke_flag = ("s" in dtype) if dtype else (drawing.get("color") is not None)

    fill_hex = _rgb_tuple_to_hex(drawing.get("fill")) if has_fill_flag else None
    stroke_hex = _rgb_tuple_to_hex(drawing.get("color")) if has_stroke_flag else None
    fill_op = float(drawing.get("fill_opacity") if drawing.get("fill_opacity") is not None else 1.0)
    stroke_op = float(drawing.get("stroke_opacity") if drawing.get("stroke_opacity") is not None else 1.0)
    stroke_w = float(drawing.get("width") or 0.0)

    if (not fill_hex or fill_op <= 0.01) and (not stroke_hex or stroke_w <= 0.0 or stroke_op <= 0.01):
        return None

    if len(items) == 1 and items[0][0] == "re":
        clipped = items[0][1] & page_rect
        if clipped.is_empty or clipped.width < 0.3 or clipped.height < 0.3:
            return None
        items = [("re", clipped)]
        x0, y0, x1, y1 = float(clipped.x0), float(clipped.y0), float(clipped.x1), float(clipped.y1)
    else:
        scissor = drawing.get("scissor")
        px0, py0, px1, py1 = float(page_rect.x0), float(page_rect.y0), float(page_rect.x1), float(page_rect.y1)
        x0, y0, x1, y1 = _compute_items_bounds(items, rect)
        max_overflow = max(max(0.0, px0 - x0), max(0.0, x1 - px1), max(0.0, py0 - y0), max(0.0, y1 - py1))
        if max_overflow > max(28.0, 0.08 * min(page_rect.width, page_rect.height)):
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
            mv = etree.SubElement(path_el, f"{{{_NS_A}}}moveTo")
            etree.SubElement(mv, f"{{{_NS_A}}}pt", x=tx(r.x0), y=ty(r.y0))
            for (rx, ry) in ((r.x1, r.y0), (r.x1, r.y1), (r.x0, r.y1)):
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

    x_emu = int(round((x0 - float(page_rect.x0)) * EMU_PER_PT))
    y_emu = int(round((y0 - float(page_rect.y0)) * EMU_PER_PT))
    w_emu = max(1270, int(round(bw * EMU_PER_PT)))
    h_emu = max(1270, int(round(bh * EMU_PER_PT)))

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
            ln_emu = max(3175, int(round(stroke_w * EMU_PER_PT)))
            ln_el = etree.SubElement(sp_pr, f"{{{_NS_A}}}ln", w=str(ln_emu))
            lf = etree.SubElement(ln_el, f"{{{_NS_A}}}solidFill")
            srgb_l = etree.SubElement(lf, f"{{{_NS_A}}}srgbClr", val=stroke_hex)
            if stroke_op < 0.995:
                etree.SubElement(srgb_l, f"{{{_NS_A}}}alpha", val=str(int(round(stroke_op * 100000))))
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
        # Reject full-page decorative borders (e.g. outer page border + footer bars)
        if tb.width > pr.width * 0.88 and tb.height > pr.height * 0.86:
            continue
        if tb.width < 60.0 or tb.height < 40.0:
            continue

        # Check genuine cell grid density
        total_slots = n_rows * n_cols
        valid_cells = sum(1 for row in tbl.rows for c in row.cells if c is not None)
        if valid_cells < max(4, int(total_slots * 0.55)):
            continue

        # Collect exact grid X and Y lines from PyMuPDF table cells + inner vector lines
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
        # Drop razor-thin accidental sliver cols/rows (< 8pt)
        col_xs = [col_xs[0]] + [x for i, x in enumerate(col_xs[1:], 1) if (x - col_xs[i - 1]) >= 8.0]
        row_ys = [row_ys[0]] + [y for i, y in enumerate(row_ys[1:], 1) if (y - row_ys[i - 1]) >= 8.0]
        if len(col_xs) < 3 or len(row_ys) < 3:
            continue

        # Collect vector drawings inside or forming the table (border lines, header fills, cell fills)
        tab_draw_indices: set[int] = set()
        h_segs: list[tuple[float, float, float]] = []  # (y, x0, x1)
        v_segs: list[tuple[float, float, float]] = []  # (x, y0, y1)
        fill_rects: list[tuple[pymupdf.Rect, str]] = []
        border_hex = "C89B2B"
        border_pt = 1.0
        outer_border_pt = 1.5

        tb_exp = pymupdf.Rect(tb.x0 - 4.0, tb.y0 - 4.0, tb.x1 + 4.0, tb.y1 + 4.0)
        for di, d in enumerate(drawings):
            if d.get("type") == "clip":
                continue
            r = d.get("rect")
            if not r:
                continue
            # Drawing belongs to this table if it sits strictly inside tb_exp
            if r.x0 >= tb_exp.x0 and r.y0 >= tb_exp.y0 and r.x1 <= tb_exp.x1 and r.y1 <= tb_exp.y1:
                tab_draw_indices.add(di)
                dtype = str(d.get("type") or "")
                has_fill = ("f" in dtype) if dtype else (d.get("fill") is not None)
                has_stroke = ("s" in dtype) if dtype else (d.get("color") is not None)
                fhex = _rgb_tuple_to_hex(d.get("fill")) if has_fill else None
                shex = _rgb_tuple_to_hex(d.get("color")) if has_stroke else None
                sw = float(d.get("width") or 1.0)
                if fhex and r.width > 12.0 and r.height > 10.0:
                    fill_rects.append((r, fhex))
                if shex:
                    border_hex = shex
                    if r.width > tb.width * 0.9 and r.height > tb.height * 0.9:
                        outer_border_pt = max(1.0, min(3.0, sw))
                    elif r.height <= 3.0 or r.width <= 3.0:
                        border_pt = max(0.75, min(2.0, sw))
                # Extract horizontal & vertical line segments from items
                for it in d.get("items") or []:
                    op = it[0]
                    if op == "l":
                        p1, p2 = it[1], it[2]
                        if abs(p1.y - p2.y) <= 2.0 and abs(p2.x - p1.x) >= 12.0:
                            h_segs.append(((p1.y + p2.y) * 0.5, min(p1.x, p2.x), max(p1.x, p2.x)))
                        elif abs(p1.x - p2.x) <= 2.0 and abs(p2.y - p1.y) >= 12.0:
                            v_segs.append(((p1.x + p2.x) * 0.5, min(p1.y, p2.y), max(p1.y, p2.y)))
                    elif op == "re":
                        rr = it[1]
                        h_segs.append((rr.y0, rr.x0, rr.x1))
                        h_segs.append((rr.y1, rr.x0, rr.x1))
                        v_segs.append((rr.x0, rr.y0, rr.y1))
                        v_segs.append((rr.x1, rr.y0, rr.y1))
                # Also record stroke-only thin horizontal/vertical rects
                if has_stroke and r.height <= 3.5 and r.width >= 12.0:
                    h_segs.append(((r.y0 + r.y1) * 0.5, r.x0, r.x1))
                if has_stroke and r.width <= 3.5 and r.height >= 12.0:
                    v_segs.append(((r.x0 + r.x1) * 0.5, r.y0, r.y1))
                # Filled header rect's bottom edge is also a real row divider!
                if fhex and r.height >= 16.0 and r.width >= tb.width * 0.6:
                    h_segs.append((r.y0, r.x0, r.x1))
                    h_segs.append((r.y1, r.x0, r.x1))

        # Verify whether this table is a clean buildable native Word table (no embedded images inside table body)
        R = len(row_ys) - 1
        C = len(col_xs) - 1

        # Determine cell fills (center point inside fill_rects, last painter wins)
        cell_fills: list[list[str | None]] = [[None for _ in range(C)] for _ in range(R)]
        for r_i in range(R):
            cy = (row_ys[r_i] + row_ys[r_i + 1]) * 0.5
            for c_i in range(C):
                cx = (col_xs[c_i] + col_xs[c_i + 1]) * 0.5
                for fr, fhex in fill_rects:
                    if fr.x0 - 1.0 <= cx <= fr.x1 + 1.0 and fr.y0 - 1.0 <= cy <= fr.y1 + 1.0:
                        cell_fills[r_i][c_i] = fhex

        # Detect vertical merges (vMerge) directly from missing horizontal divider segments!
        # vmerge[r][c]: None (normal), "restart" (top of merged run), "continue" (merged into row above)
        vmerge: list[list[str | None]] = [[None for _ in range(C)] for _ in range(R)]
        if h_segs:
            for c_i in range(C):
                cx0, cx1 = col_xs[c_i], col_xs[c_i + 1]
                cw_c = max(1.0, cx1 - cx0)
                for r_i in range(1, R):
                    y_bound = row_ys[r_i]
                    # Different fill color across boundary ALWAYS splits rows (never merge header into body)
                    if cell_fills[r_i][c_i] != cell_fills[r_i - 1][c_i]:
                        continue
                    has_div = False
                    for sy, sx0, sx1 in h_segs:
                        if abs(sy - y_bound) <= 4.5:
                            ov = min(cx1, sx1) - max(cx0, sx0)
                            if ov >= cw_c * 0.50:
                                has_div = True
                                break
                    if not has_div:
                        if vmerge[r_i - 1][c_i] is None:
                            vmerge[r_i - 1][c_i] = "restart"
                        vmerge[r_i][c_i] = "continue"

        # Check if any embedded raster image sits inside the table -> if so, mark complex so we keep visual accuracy + per-cell textboxes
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
                "border_hex": border_hex,
                "border_pt": border_pt,
                "outer_border_pt": outer_border_pt,
                "drawing_indices": tab_draw_indices,
                "buildable": (not has_embedded_img) and (R <= 40) and (C <= 15),
            }
        )

    return found


def _append_runs_to_word_p(
    p: etree._Element,
    ln: dict[str, Any],
    jc_val: str,
    line_twips: int | None = None,
    line_rule: str = "atLeast",
    force_color_hex: str | None = None,
    size_scale: float = 1.0,
) -> None:
    """Populate a Word <w:p> with exact RTL BiDi direction, alignment, font, bold, color & size."""
    pPr = etree.SubElement(p, f"{{{_NS_W}}}pPr")
    full_line = "".join(s["text"] for s in ln["spans"])
    is_rtl = has_arabic(full_line)
    if is_rtl:
        etree.SubElement(pPr, f"{{{_NS_W}}}bidi")
    sp_attrs = {f"{{{_NS_W}}}before": "0", f"{{{_NS_W}}}after": "0"}
    if line_twips is not None:
        sp_attrs[f"{{{_NS_W}}}line"] = str(line_twips)
        sp_attrs[f"{{{_NS_W}}}lineRule"] = line_rule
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
        r = etree.SubElement(p, f"{{{_NS_W}}}r")
        rPr = etree.SubElement(r, f"{{{_NS_W}}}rPr")
        fname = _clean_font_name(str(sp.get("font") or ln["font"]), is_arabic=is_rtl)
        etree.SubElement(
            rPr,
            f"{{{_NS_W}}}rFonts",
            **{
                f"{{{_NS_W}}}ascii": fname,
                f"{{{_NS_W}}}hAnsi": fname,
                f"{{{_NS_W}}}cs": fname,
            },
        )
        flags = int(sp.get("flags") or ln["flags"] or 0)
        if flags & 16 or "bold" in str(sp.get("font", "")).lower():
            etree.SubElement(rPr, f"{{{_NS_W}}}b")
            etree.SubElement(rPr, f"{{{_NS_W}}}bCs")
        if flags & 2 or "italic" in str(sp.get("font", "")).lower():
            etree.SubElement(rPr, f"{{{_NS_W}}}i")
            etree.SubElement(rPr, f"{{{_NS_W}}}iCs")
        if force_color_hex:
            hex_col = force_color_hex
        else:
            col_int = int(sp.get("color") if sp.get("color") is not None else ln["color"])
            hex_col = f"{(col_int >> 16) & 0xFF:02X}{(col_int >> 8) & 0xFF:02X}{col_int & 0xFF:02X}"
        etree.SubElement(rPr, f"{{{_NS_W}}}color", **{f"{{{_NS_W}}}val": hex_col})
        size_factor = (0.90 if sp.get("_rescued") else 0.94) * size_scale
        sz_pt = max(6.0, min(140.0, float(sp.get("size") or ln["size"] or 12.0) * size_factor))
        half_pts = str(int(round(sz_pt * 2.0)))
        etree.SubElement(rPr, f"{{{_NS_W}}}sz", **{f"{{{_NS_W}}}val": half_pts})
        etree.SubElement(rPr, f"{{{_NS_W}}}szCs", **{f"{{{_NS_W}}}val": half_pts})
        if is_rtl:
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
        t_el.text = txt


def _make_native_word_table_drawing(
    tinfo: dict[str, Any],
    cell_lines: dict[tuple[int, int], list[dict[str, Any]]],
    page_rect: pymupdf.Rect,
    docpr_id: int,
    z_height: int,
) -> etree._Element:
    """Build a TRUE 100% NATIVE EDITABLE Microsoft Word Table (<w:tbl>) anchored at exact page coordinates!

    Uses RTL visual ordering (<w:bidiVisual/>) so Column 0 is the rightmost column, preserves exact column widths,
    exact row heights, exact <w:vMerge> vertical merges, burgundy header shading, gold cell borders, and pre-formatted
    ready-to-type Arabic RTL paragraphs in EVERY empty cell!
    """
    tb: pymupdf.Rect = tinfo["bbox"]
    col_xs: list[float] = tinfo["col_xs"]
    row_ys: list[float] = tinfo["row_ys"]
    R: int = tinfo["rows"]
    C: int = tinfo["cols"]
    cell_fills: list[list[str | None]] = tinfo["cell_fills"]
    vmerge: list[list[str | None]] = tinfo["vmerge"]
    b_hex: str = tinfo["border_hex"]
    b_sz = str(max(6, min(24, int(round(tinfo["border_pt"] * 8.0)))))
    ob_sz = str(max(8, min(32, int(round(tinfo["outer_border_pt"] * 8.0)))))

    # Detect whether this table is Arabic/Bilingual RTL or English/Latin LTR by character counts!
    _tbl_txt = " ".join(
        "".join(str(sp.get("text") or "") for sp in ln["spans"])
        for lns in cell_lines.values()
        for ln in lns
    )
    _ar_n = sum(1 for ch in _tbl_txt if "\u0600" <= ch <= "\u06FF")
    _en_n = sum(1 for ch in _tbl_txt if "a" <= ch.lower() <= "z")
    table_is_rtl = (_ar_n >= 3) and (_ar_n >= 0.20 * max(1, _ar_n + _en_n))
    # RTL table: rightmost PDF column -> Word Column 0 (<w:bidiVisual/>)
    # LTR English table: leftmost PDF column -> Word Column 0 (natural LTR!)
    col_indices = list(range(C - 1, -1, -1)) if table_is_rtl else list(range(C))
    col_widths_pt = [max(14.0, col_xs[ci + 1] - col_xs[ci]) for ci in col_indices]
    col_widths_twips = [int(round(w * TWIPS_PER_PT)) for w in col_widths_pt]
    total_w_twips = sum(col_widths_twips)

    # Precompute horizontal merge spans in the table's exact visual column order (RTL or LTR)!
    hmerge = tinfo.get("hmerge")
    ord_hspan: dict[tuple[int, int], tuple[int, int]] = {}  # (r, start_pdf_col_in_order) -> (c_span, c_left_master)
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

    tbl = etree.Element(f"{{{_NS_W}}}tbl")
    tblPr = etree.SubElement(tbl, f"{{{_NS_W}}}tblPr")
    if table_is_rtl:
        etree.SubElement(tblPr, f"{{{_NS_W}}}bidiVisual")
    etree.SubElement(tblPr, f"{{{_NS_W}}}tblW", **{f"{{{_NS_W}}}w": str(total_w_twips), f"{{{_NS_W}}}type": "dxa"})
    etree.SubElement(tblPr, f"{{{_NS_W}}}tblLayout", **{f"{{{_NS_W}}}type": "fixed"})

    tblBorders = etree.SubElement(tblPr, f"{{{_NS_W}}}tblBorders")
    for side, sz_val in (
        ("top", ob_sz),
        ("bottom", ob_sz),
        ("left", ob_sz),
        ("right", ob_sz),
        ("insideH", b_sz),
        ("insideV", b_sz),
    ):
        etree.SubElement(
            tblBorders,
            f"{{{_NS_W}}}{side}",
            **{
                f"{{{_NS_W}}}val": "single",
                f"{{{_NS_W}}}sz": sz_val,
                f"{{{_NS_W}}}space": "0",
                f"{{{_NS_W}}}color": b_hex,
            },
        )

    tblCellMar = etree.SubElement(tblPr, f"{{{_NS_W}}}tblCellMar")
    for side, mar in (("top", "20"), ("bottom", "20"), ("left", "65"), ("right", "65")):
        etree.SubElement(tblCellMar, f"{{{_NS_W}}}{side}", **{f"{{{_NS_W}}}w": mar, f"{{{_NS_W}}}type": "dxa"})

    tblGrid = etree.SubElement(tbl, f"{{{_NS_W}}}tblGrid")
    for wt in col_widths_twips:
        etree.SubElement(tblGrid, f"{{{_NS_W}}}gridCol", **{f"{{{_NS_W}}}w": str(wt)})

    for r_i in range(R):
        row_h_pt = max(14.0, row_ys[r_i + 1] - row_ys[r_i])
        max_cell_lines = max(
            (len(cell_lines.get((r_i, ci), [])) for ci in range(C) if vmerge[r_i][ci] != "continue"),
            default=0,
        )
        # Lock single-line/empty data rows to exact PDF height so tall 12-row forms NEVER overflow into page footers,
        # while allowing multi-line content rows to expand naturally via 'atLeast'!
        if r_i > 0 and max_cell_lines <= 1 and not any(vmerge[r_i][ci] == "restart" for ci in range(C)):
            row_h_twips = max(220, int(round((row_h_pt - 0.8) * TWIPS_PER_PT)))
            h_rule = "exact"
        else:
            row_h_twips = max(240, int(round((row_h_pt - 1.5) * TWIPS_PER_PT)))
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

            # Determine if this cell has a dark header background (e.g. burgundy) so text stays crisp white if needed
            is_dark_bg = False
            if fill_hex and len(fill_hex) == 6:
                try:
                    rr, gg, bb = int(fill_hex[0:2], 16), int(fill_hex[2:4], 16), int(fill_hex[4:6], 16)
                    is_dark_bg = (0.299 * rr + 0.587 * gg + 0.114 * bb) < 120.0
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
                        force_color_hex=("FFFFFF" if is_dark_bg else None),
                        size_scale=0.95,
                    )
            else:
                # Ready-to-type RTL Arabic or LTR English paragraph in every empty cell!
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
                etree.SubElement(rPr, f"{{{_NS_W}}}sz", **{f"{{{_NS_W}}}val": "22"})
                etree.SubElement(rPr, f"{{{_NS_W}}}szCs", **{f"{{{_NS_W}}}val": "22"})
                if table_is_rtl:
                    etree.SubElement(rPr, f"{{{_NS_W}}}rtl")
                else:
                    etree.SubElement(rPr, f"{{{_NS_W}}}lang", **{f"{{{_NS_W}}}val": "en-US"})

    # Anchor table inside a borderless transparent <wps:wsp><wps:txbx> at exact page (x, y)
    x_emu = max(0, int(round((float(tb.x0) - float(page_rect.x0)) * EMU_PER_PT)))
    y_emu = max(0, int(round((float(tb.y0) - float(page_rect.y0)) * EMU_PER_PT)))
    w_emu = max(127000, int(round((float(tb.width) + 2.0) * EMU_PER_PT)))
    h_emu = max(127000, int(round((float(tb.height) + 12.0) * EMU_PER_PT)))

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
        # Word OOXML schema requires <w:txbxContent> to end with a trailing <w:p> after a <w:tbl>!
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
) -> etree._Element:
    """Create an editable transparent RTL Word TextBox inside an empty cell of a complex screenshot-fallback table."""
    pad = 2.0
    x_emu = max(0, int(round((cx0 + pad - float(page_rect.x0)) * EMU_PER_PT)))
    y_emu = max(0, int(round((cy0 + pad - float(page_rect.y0)) * EMU_PER_PT)))
    w_emu = max(127000, int(round(max(12.0, (cx1 - cx0) - pad * 2) * EMU_PER_PT)))
    h_emu = max(127000, int(round(max(12.0, (cy1 - cy0) - pad * 2) * EMU_PER_PT)))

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
                        <w:sz w:val="22"/><w:szCs w:val="22"/><w:rtl/>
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

    # Exact geometric alignment:
    # - Centered circles / TOC cards / centered titles have center_spread strictly smaller than right/left spread!
    # - Wide Arabic body paragraphs (like المقدمة / هدف الملف) have tight flush right margin (body_right_spread <= 14pt)!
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
        if abs(blk_cx - page_cx) < (page_rect.width * 0.06) or raw_w < 115.0:
            jc_val = "center"
        else:
            jc_val = "right" if is_rtl_block else "left"

    first_sz = max(6.0, float(group_lines[0].get("size") or 12.0))
    max_sz = max(float(ln.get("size") or 12.0) for ln in group_lines)
    is_single_line = len(group_lines) == 1

    pad_w = min(30.0, raw_w * 0.16 + 10.0)
    if jc_val == "center":
        bx0 = max(float(page_rect.x0), bx0 - pad_w * 0.5)
    elif jc_val == "right":
        bx0 = max(float(page_rect.x0), bx0 - pad_w)
    bw = min(float(page_rect.x1) - bx0, raw_w + pad_w)
    bw = max(22.0, bw)

    if is_single_line:
        # Center single-line badges, banners & square numbers (02..16) DEAD-CENTER on the exact glyph vertical midpoint!
        # Must use <a:noAutofit/> so Word honors anchor="ctr" instead of collapsing the box upward!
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

    x_emu = max(0, int(round((bx0 - float(page_rect.x0)) * EMU_PER_PT)))
    y_emu = max(0, int(round((adj_by0 - float(page_rect.y0)) * EMU_PER_PT)))
    w_emu = max(127000, int(round(bw * EMU_PER_PT)))
    h_emu = max(127000, int(round(bh * EMU_PER_PT)))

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
            # Lock exact PDF vertical cadence so long Arabic paragraphs NEVER stretch over frames/curves/badges!
            # (With tight-metric Alexandria/Almarai at ~0.90x scale, natural height is ~1.12x max_sz -> zero clipping!)
            min_safe_pt = max(8.0, max_sz * 1.14)
            target_pt = max(avg_pt * 0.98, min_safe_pt)
            line_twips = max(140, int(round(target_pt * 20.0)))
            line_rule = "exact" if avg_pt >= max_sz * 1.12 else "atLeast"

    txbx_content = etree.Element(f"{{{_NS_W}}}txbxContent")
    for ln in group_lines:
        p = etree.SubElement(txbx_content, f"{{{_NS_W}}}p")
        _append_runs_to_word_p(p, ln, jc_val, line_twips=line_twips, line_rule=line_rule)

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
                <a:xfrm>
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


def _build_native_editable_docx(pdf_path: str, out_docx: str, tmp_dir: str) -> bool:
    """Build a 100% NATIVE EDITABLE Microsoft Word (.docx):
    - Native editable Vector Shapes (<wps:wsp><a:custGeom>) — ZERO full-page background screenshots!
    - Independent movable Raster Images (<pic:pic>) with alpha transparency
    - Native editable RTL Word Tables (<w:tbl>) with exact column widths, merges, header fills & typable cells
      (and crisp table crop + editable TextBox in every cell for non-grid complex tables!)
    - Native editable Arabic RTL TextBoxes (<wps:wsp txBox="1">) with accurate right-alignment & zero clipping!
    """
    from docx import Document as DocxDocument
    from docx.enum.section import WD_SECTION
    from docx.shared import Emu, Pt

    doc_pdf = pymupdf.open(pdf_path)
    try:
        if doc_pdf.page_count == 0:
            return False

        word_doc = DocxDocument()
        docpr_id = 100
        img_cache: dict[tuple[int, int, int], bytes] = {}

        for pi in range(doc_pdf.page_count):
            page = doc_pdf[pi]
            pr = page.rect
            w_emu = int(round(pr.width * EMU_PER_PT))
            h_emu = int(round(pr.height * EMU_PER_PT))

            if pi == 0:
                sec = word_doc.sections[0]
                anchor_p = word_doc.paragraphs[0] if word_doc.paragraphs else word_doc.add_paragraph()
            else:
                prev_r = doc_pdf[pi - 1].rect
                if abs(prev_r.width - pr.width) < 2.0 and abs(prev_r.height - pr.height) < 2.0:
                    anchor_p = word_doc.add_paragraph()
                    anchor_p.paragraph_format.page_break_before = True
                    sec = word_doc.sections[-1]
                else:
                    sec = word_doc.add_section(WD_SECTION.NEW_PAGE)
                    anchor_p = word_doc.add_paragraph()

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

            # 0. Extract & rescue all text lines on the page FIRST so tables & textboxes share exact rescued text
            tdict = page.get_text("dict") or {}
            blocks = tdict.get("blocks") or []
            raw_visual_lines = _flatten_and_merge_row_lines(blocks)
            is_scanned_page = (len(raw_visual_lines) == 0) and bool(page.get_image_info(xrefs=False))
            visual_lines = _rescue_garbled_lines_on_page(page, raw_visual_lines, tmp_dir, doc=doc_pdf)

            # 1. Detect real vector tables AND OpenCV raster table images (reconstructed into true native editable Word tables!)
            from .raster_table import detect_raster_tables_on_page

            drawings = page.get_drawings() or []
            tables = _detect_real_tables(page, drawings)
            raster_tables, suppressed_img_rects = detect_raster_tables_on_page(
                page, doc_pdf, tmp_dir, existing_tables=tables
            )
            suppressed_draw_indices: set[int] = set()
            for tinfo in tables:
                suppressed_draw_indices.update(tinfo["drawing_indices"])
            tables.extend(raster_tables)

            # Cap extreme decorative path counts while preserving largest/important shapes & Z-order
            filtered_drawings = [d for i, d in enumerate(drawings) if i not in suppressed_draw_indices]
            if len(filtered_drawings) > 1000:
                indexed = list(enumerate(filtered_drawings))
                indexed.sort(
                    key=lambda kv: (kv[1]["rect"].width * kv[1]["rect"].height) if kv[1].get("rect") else 0.0,
                    reverse=True,
                )
                keep = {kv[0] for kv in indexed[:1000]}
                filtered_drawings = [d for i, d in enumerate(filtered_drawings) if i in keep]

            # 2. Emit 100% NATIVE EDITABLE Vector Shapes (<wps:wsp><a:custGeom>) in exact painter's Z-order!
            z_cursor = 10000
            for drw in filtered_drawings:
                shp_el = _make_native_vector_shape_drawing(drw, pr, docpr_id, z_cursor)
                if shp_el is not None:
                    r_shp = anchor_p.add_run()
                    r_shp._r.append(shp_el)
                    docpr_id += 1
                    z_cursor += 16

            # 3. Emit 100% INDEPENDENT MOVABLE Raster Images (<pic:pic>) — including inline PDF images (xref == 0)!
            img_infos = page.get_image_info(xrefs=True) or []
            seen_img_boxes: set[tuple[int, int, int, int, int]] = set()
            inline_rects: list[pymupdf.Rect] = []
            z_cursor = max(z_cursor + 1000, 120000000)
            for info in img_infos:
                xref = int(info.get("xref") or 0)
                bbox = info.get("bbox")
                if not bbox:
                    continue
                ir = pymupdf.Rect(bbox) & pr
                if ir.is_empty or ir.width < 2.0 or ir.height < 2.0:
                    continue
                # Skip images inside complex screenshot-fallback tables OR raster table images reconstructed into native <w:tbl>!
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
                stream = _extract_image_stream(
                    doc_pdf,
                    xref,
                    display_w_pt=float(ir.width),
                    display_h_pt=float(ir.height),
                    cache=img_cache,
                )
                if stream is None:
                    continue
                r_id, _img = word_doc.part.get_or_add_image(stream)
                ix_emu = max(0, int(round((float(ir.x0) - float(pr.x0)) * EMU_PER_PT)))
                iy_emu = max(0, int(round((float(ir.y0) - float(pr.y0)) * EMU_PER_PT)))
                iw_emu = max(12700, int(round(float(ir.width) * EMU_PER_PT)))
                ih_emu = max(12700, int(round(float(ir.height) * EMU_PER_PT)))
                is_bg_scan = is_scanned_page and ir.width >= pr.width * 0.70 and ir.height >= pr.height * 0.70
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
                )
                r_pic = anchor_p.add_run()
                r_pic._r.append(pic_el)
                docpr_id += 1
                z_cursor += 64

            # Merge touching inline-image tiles (e.g. split logo/shield) and emit each as an independent crisp optimized graphic!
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
                for mr in merged_inline:
                    try:
                        bio = _extract_inline_graphic_stream(page, mr, dpi=240)
                        if bio is None:
                            continue
                        r_id, _img = word_doc.part.get_or_add_image(bio)
                        ix_emu = max(0, int(round((float(mr.x0) - float(pr.x0)) * EMU_PER_PT)))
                        iy_emu = max(0, int(round((float(mr.y0) - float(pr.y0)) * EMU_PER_PT)))
                        iw_emu = max(12700, int(round(float(mr.width) * EMU_PER_PT)))
                        ih_emu = max(12700, int(round(float(mr.height) * EMU_PER_PT)))
                        # Place inline logos right above shapes so white vector accents stay visible if needed
                        pic_el = _make_anchored_picture_drawing(
                            r_id, ix_emu, iy_emu, iw_emu, ih_emu, docpr_id, z_cursor, behind=False, name_prefix="InlineGraphic"
                        )
                        r_pic = anchor_p.add_run()
                        r_pic._r.append(pic_el)
                        docpr_id += 1
                        z_cursor += 64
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
                hmerge = tinfo.get("hmerge")
                for li, ln in enumerate(visual_lines):
                    if li in consumed_line_indices:
                        continue
                    lx0, ly0, lx1, ly1 = ln["bbox"]
                    lcx = (lx0 + lx1) * 0.5
                    lcy = (ly0 + ly1) * 0.5
                    if (tb.x0 - 3.0) <= lcx <= (tb.x1 + 3.0) and (tb.y0 - 3.0) <= lcy <= (tb.y1 + 3.0):
                        # Find exact (r_i, c_i) cell
                        r_hit = min(R - 1, max(0, next((i for i in range(R) if row_ys[i] - 2.0 <= lcy <= row_ys[i + 1] + 2.0), 0)))
                        c_hit = min(C - 1, max(0, next((j for j in range(C) if col_xs[j] - 2.0 <= lcx <= col_xs[j + 1] + 2.0), 0)))
                        # If cell is part of a vertical or horizontal merge, route text to the master cell!
                        while r_hit > 0 and vmerge[r_hit][c_hit] == "continue":
                            r_hit -= 1
                        if hmerge:
                            while c_hit > 0 and hmerge[r_hit][c_hit] == 0:
                                c_hit -= 1
                        if not tinfo.get("is_raster_table"):
                            cell_lines.setdefault((r_hit, c_hit), []).append(ln)
                        consumed_line_indices.add(li)

                if tinfo["buildable"]:
                    # TRUE NATIVE EDITABLE WORD TABLE (<w:tbl>)!
                    tbl_el = _make_native_word_table_drawing(tinfo, cell_lines, pr, docpr_id, z_cursor)
                    r_tbl = anchor_p.add_run()
                    r_tbl._r.append(tbl_el)
                    docpr_id += 1
                    z_cursor += 1024
                else:
                    # Complex artistic table fallback: crisp cropped design image of ONLY this table + editable TextBox inside EVERY cell!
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
                                    crop_im, display_w_pt=float(tb.width), display_h_pt=float(tb.height), target_dpi=220.0
                                )
                            )
                            bio.seek(0)
                            r_id, _img = word_doc.part.get_or_add_image(bio)
                            pic_el = _make_anchored_picture_drawing(
                                r_id,
                                max(0, int(round((tb.x0 - pr.x0) * EMU_PER_PT))),
                                max(0, int(round((tb.y0 - pr.y0) * EMU_PER_PT))),
                                max(12700, int(round(tb.width * EMU_PER_PT))),
                                max(12700, int(round(tb.height * EMU_PER_PT))),
                                docpr_id,
                                z_cursor,
                                behind=False,
                                name_prefix="TableGraphic",
                            )
                            r_pic = anchor_p.add_run()
                            r_pic._r.append(pic_el)
                            docpr_id += 1
                            z_cursor += 256
                    # Place an editable TextBox inside EVERY cell (filled or empty!)
                    for r_i in range(R):
                        for c_i in range(C):
                            if vmerge[r_i][c_i] == "continue":
                                continue
                            r_end = r_i + 1
                            while r_end < R and vmerge[r_end][c_i] == "continue":
                                r_end += 1
                            lns = cell_lines.get((r_i, c_i))
                            if lns:
                                tb_el = _make_editable_word_textbox_drawing(lns, pr, docpr_id, z_cursor)
                            else:
                                tb_el = _make_empty_cell_textbox_drawing(
                                    col_xs[c_i], row_ys[r_i], col_xs[c_i + 1], row_ys[r_end], pr, docpr_id, z_cursor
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
                tb_el = _make_editable_word_textbox_drawing(g, pr, docpr_id, z_cursor)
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
