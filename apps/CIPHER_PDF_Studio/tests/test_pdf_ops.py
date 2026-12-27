#!/usr/bin/env python3
"""Comprehensive automated test suite for PrintShop PDF Studio core engine & all 7 modules."""

from __future__ import annotations

import io
import os
import sys
import tempfile
import unittest
from unittest import mock

from PIL import Image, ImageDraw
import pikepdf
import pymupdf

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from engine import pdf_ops, printer
from engine.doc_store import DocumentStore, inspect_pdf_preflight
from engine.units import (
    PT_PER_CM,
    PT_PER_MM,
    delete_custom_sheet,
    list_sheet_presets,
    resolve_page_indices,
    resolve_single_page_expr,
    save_custom_sheet,
)


def make_sample_pdf(page_sizes_pt=None, labels=None) -> bytes:
    """Create a multi-page vector PDF with crisp borders, shapes, and distinct text markers."""
    sizes = page_sizes_pt or [(21.0 * PT_PER_CM, 29.7 * PT_PER_CM)] * 6
    doc = pymupdf.open()
    for idx, (w, h) in enumerate(sizes):
        pg = doc.new_page(width=w, height=h)
        lbl = (labels[idx] if labels and idx < len(labels) else f"PAGE-{idx + 1}")
        sh = pg.new_shape()
        sh.draw_rect(pymupdf.Rect(10, 10, w - 10, h - 10))
        sh.finish(color=(0.1, 0.3, 0.8), fill=(0.95, 0.97, 1.0), width=1.5)
        sh.draw_circle(pymupdf.Point(w / 2.0, h / 2.0), min(w, h) * 0.18)
        sh.finish(color=(0.85, 0.2, 0.2), width=1.2)
        sh.commit()
        pg.insert_text(pymupdf.Point(w * 0.22, h * 0.28), lbl, fontsize=min(22, max(9, w * 0.08)), color=(0, 0, 0))
    b = doc.tobytes(garbage=3, deflate=True)
    doc.close()
    return b


class TestPdfStudioEngine(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp(prefix="pdf_studio_test_")

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_01_units_ranges_and_custom_sheet_persistence(self):
        store_file = os.path.join(self.tmp_dir, "sheets.json")
        presets = list_sheet_presets(store_file)
        self.assertTrue(any(p["id"] == "digital_sheet" and abs(p["w_cm"] - 33.0) < 1e-4 for p in presets))

        added = save_custom_sheet("شيت كوشيه", 50.0, 70.0, store_file)
        after = list_sheet_presets(store_file)
        self.assertTrue(any(p["id"] == added["id"] for p in after))
        self.assertTrue(delete_custom_sheet(added["id"], store_file))
        self.assertFalse(any(p["id"] == added["id"] for p in list_sheet_presets(store_file)))

        self.assertEqual(resolve_single_page_expr("LAST-1", 8), 7)
        self.assertEqual(resolve_page_indices(8, "range", start_page=2, end_page=6, subset="odd"), [2, 4])
        self.assertEqual(resolve_page_indices(8, "custom", custom_expr="1, 3-5, LAST"), [0, 2, 3, 4, 7])

    def test_02_booklet_rtl_ltr_and_all_front_back_modes(self):
        # 5-page booklet -> pads to 8 (2 folded sheets -> 4 imposed sides)
        a5 = (14.8 * PT_PER_CM, 21.0 * PT_PER_CM)
        pdf_5 = make_sample_pdf([a5] * 5, labels=[f"BOOK_P{i}" for i in range(1, 6)])

        # RTL Arabic reading direction preview map
        meta_rtl = pdf_ops.compute_booklet_preview(pdf_5, {"reading_dir": "rtl", "size_mode": "double_largest"})
        self.assertEqual(meta_rtl["padded_pages"], 8)
        self.assertEqual(meta_rtl["sheet_count"], 2)
        self.assertEqual(meta_rtl["sheets"][0]["front"], [1, None])
        self.assertEqual(meta_rtl["sheets"][0]["back"], [None, 2])
        self.assertEqual(meta_rtl["sheets"][1]["front"], [3, None])
        self.assertEqual(meta_rtl["sheets"][1]["back"], [5, 4])

        # LTR English reading direction preview map on 8 pages
        pdf_8 = make_sample_pdf([a5] * 8, labels=[f"LTR_P{i}" for i in range(1, 9)])
        meta_ltr = pdf_ops.compute_booklet_preview(pdf_8, {"reading_dir": "ltr", "size_mode": "a4_landscape"})
        self.assertEqual(meta_ltr["sheets"][0]["front"], [8, 1])
        self.assertEqual(meta_ltr["sheets"][0]["back"], [2, 7])

        # All 6 front/back modes
        for fb_mode, expected_docs, expected_pages in (
            ("interleave_normal", 1, 4),
            ("interleave_flip_backs", 1, 4),
            ("fronts_then_backs_normal", 1, 4),
            ("fronts_then_backs_reverse", 1, 4),
            ("two_docs_normal", 2, 2),
            ("two_docs_reverse", 2, 2),
        ):
            outs, _ = pdf_ops.create_booklet(
                pdf_8,
                {"reading_dir": "rtl", "size_mode": "custom_sheet", "sheet_w_pt": 33 * PT_PER_CM, "sheet_h_pt": 48.7 * PT_PER_CM, "front_back_mode": fb_mode, "align_mode": "pull_to_spine"},
            )
            self.assertEqual(len(outs), expected_docs, f"Mode {fb_mode} doc count mismatch")
            for _nm, ob in outs:
                with pymupdf.open(stream=ob, filetype="pdf") as od:
                    self.assertEqual(len(od), expected_pages)
                    # Vector content preserved (text + drawings exist)
                    self.assertGreater(len(od[0].get_drawings()), 0)

    def test_03_step_and_repeat_digital_sheet_and_crop_marks(self):
        # 9 x 5 cm business card on Digital Sheet 33 x 48.7 cm landscape (wide)
        card = make_sample_pdf([(9.0 * PT_PER_CM, 5.0 * PT_PER_CM)], labels=["CARD-VIP"])
        out_b, meta = pdf_ops.step_and_repeat(
            card,
            {
                "sheet_w_pt": 33.0 * PT_PER_CM,
                "sheet_h_pt": 48.7 * PT_PER_CM,
                "orientation": "wide",
                "allow_scale": False,
                "use_margins": True,
                "edge_margin_pt": 0.5 * PT_PER_CM,
                "gap_pt": 0.2 * PT_PER_CM,
                "add_crop_marks": True,
                "crop_length_pt": 3.5 * PT_PER_MM,
                "crop_offset_pt": 1.5 * PT_PER_MM,
                "add_frames": True,
            },
        )
        self.assertGreaterEqual(meta["cols"], 5)
        self.assertGreaterEqual(meta["rows"], 6)
        self.assertEqual(meta["total_sheets"], 1)
        with pymupdf.open(stream=out_b, filetype="pdf") as od:
            self.assertEqual(len(od), 1)
            self.assertIn("CARD-VIP", od[0].get_text())
            # Ensure vector frames + crop mark strokes drawn
            self.assertGreater(len(od[0].get_drawings()), meta["pages_per_sheet"])

        # Trim unused space shrinks sheet tightly around placed grid
        _out_trim, meta_trim = pdf_ops.step_and_repeat(
            card,
            {
                "sheet_w_pt": 33.0 * PT_PER_CM,
                "sheet_h_pt": 48.7 * PT_PER_CM,
                "orientation": "wide",
                "max_cols": 3,
                "max_rows": 2,
                "trim_unused": True,
                "use_margins": True,
                "edge_margin_pt": 0.0,
                "gap_pt": 0.0,
            },
        )
        self.assertAlmostEqual(meta_trim["sheet_w_cm"], 27.0, delta=0.1)
        self.assertAlmostEqual(meta_trim["sheet_h_cm"], 10.0, delta=0.1)

    def test_03b_step_and_repeat_single_piece_and_4way_rotation(self):
        card = make_sample_pdf([(9.0 * PT_PER_CM, 5.0 * PT_PER_CM)], labels=["ONE-PIECE"])

        # 1. Single piece ("حبة واحدة فقط") centered on wide digital sheet with crop marks
        out_one, meta_one = pdf_ops.step_and_repeat(
            card,
            {
                "sheet_w_pt": 33.0 * PT_PER_CM,
                "sheet_h_pt": 48.7 * PT_PER_CM,
                "orientation": "wide",
                "repeat_count": 1,
                "allow_scale": False,
                "use_margins": True,
                "edge_margin_pt": 0.5 * PT_PER_CM,
                "gap_pt": 0.2 * PT_PER_CM,
                "add_crop_marks": True,
                "align": "center",
            },
        )
        self.assertEqual(meta_one["cols"], 1)
        self.assertEqual(meta_one["rows"], 1)
        self.assertEqual(meta_one["pages_per_sheet"], 1)
        self.assertEqual(meta_one["total_placed"], 1)
        self.assertEqual(meta_one["repeat_count"], 1)
        self.assertGreaterEqual(meta_one["capacity_per_sheet"], 30)
        self.assertEqual(len(meta_one["sheets"][0]["cells"]), 1)
        r = meta_one["sheets"][0]["cells"][0]["rect"]
        self.assertAlmostEqual((r[0] + r[2]) / 2.0, meta_one["sheet_w_pt"] / 2.0, delta=0.5)
        self.assertAlmostEqual((r[1] + r[3]) / 2.0, meta_one["sheet_h_pt"] / 2.0, delta=0.5)
        with pymupdf.open(stream=out_one, filetype="pdf") as od:
            self.assertEqual(len(od), 1)
            self.assertIn("ONE-PIECE", od[0].get_text())
            self.assertGreater(len(od[0].get_drawings()), 0)

        # Single piece + allow_scale=True scales the single item cleanly to fit sheet
        _out_sc, meta_sc = pdf_ops.step_and_repeat(
            card,
            {
                "sheet_w_pt": 21.0 * PT_PER_CM,
                "sheet_h_pt": 29.7 * PT_PER_CM,
                "orientation": "wide",
                "repeat_count": 1,
                "allow_scale": True,
                "use_margins": False,
            },
        )
        self.assertEqual(meta_sc["pages_per_sheet"], 1)
        self.assertGreater(meta_sc["scale_pct"], 250.0)

        # Single piece + best_fit picks tall sheet for portrait artwork
        portrait = make_sample_pdf([(20.0 * PT_PER_CM, 30.0 * PT_PER_CM)], labels=["PORT"])
        _out_bf, meta_bf = pdf_ops.step_and_repeat(
            portrait,
            {
                "sheet_w_pt": 33.0 * PT_PER_CM,
                "sheet_h_pt": 48.7 * PT_PER_CM,
                "orientation": "best_fit",
                "repeat_count": 1,
                "allow_scale": False,
                "use_margins": False,
            },
        )
        self.assertLess(meta_bf["sheet_w_pt"], meta_bf["sheet_h_pt"])

        # Exact custom count (3 and 7 pieces)
        _out_3, meta_3 = pdf_ops.step_and_repeat(
            card,
            {
                "sheet_w_pt": 33.0 * PT_PER_CM,
                "sheet_h_pt": 48.7 * PT_PER_CM,
                "orientation": "wide",
                "repeat_count": 3,
                "allow_scale": False,
                "use_margins": False,
            },
        )
        self.assertEqual(meta_3["pages_per_sheet"], 3)
        self.assertEqual(len(meta_3["sheets"][0]["cells"]), 3)
        self.assertEqual((meta_3["cols"], meta_3["rows"]), (3, 1))

        _out_7, meta_7 = pdf_ops.step_and_repeat(
            card,
            {
                "sheet_w_pt": 33.0 * PT_PER_CM,
                "sheet_h_pt": 48.7 * PT_PER_CM,
                "orientation": "wide",
                "repeat_count": 7,
                "allow_scale": False,
                "use_margins": False,
            },
        )
        self.assertEqual(meta_7["pages_per_sheet"], 7)
        self.assertEqual(len(meta_7["sheets"][0]["cells"]), 7)
        self.assertEqual((meta_7["cols"], meta_7["rows"]), (5, 2))

        # 2. Pixel-verified 4-way CW rotation parity (0/90/180/270) across source /Rotate 0 & 90
        def quad_label(rgb):
            rv, gv, bv = rgb
            if rv > 200 and gv < 50 and bv < 50:
                return "RED"
            if rv < 50 and gv > 200 and bv < 50:
                return "GRN"
            if rv < 50 and gv < 50 and bv > 200:
                return "BLU"
            if rv > 200 and gv > 200 and bv < 50:
                return "YEL"
            return str(rgb)

        def sample_quads(pg):
            pix = pg.get_pixmap(dpi=72)
            pw, ph = pix.width, pix.height
            return (
                quad_label(pix.pixel(pw // 4, ph // 4)),
                quad_label(pix.pixel(3 * pw // 4, ph // 4)),
                quad_label(pix.pixel(pw // 4, 3 * ph // 4)),
                quad_label(pix.pixel(3 * pw // 4, 3 * ph // 4)),
            )

        for src_rot in (0, 90):
            sdoc = pymupdf.open()
            sp = sdoc.new_page(width=200, height=100)
            sp.draw_rect(pymupdf.Rect(0, 0, 100, 50), fill=(1, 0, 0), color=None)
            sp.draw_rect(pymupdf.Rect(100, 0, 200, 50), fill=(0, 1, 0), color=None)
            sp.draw_rect(pymupdf.Rect(0, 50, 100, 100), fill=(0, 0, 1), color=None)
            sp.draw_rect(pymupdf.Rect(100, 50, 200, 100), fill=(1, 1, 0), color=None)
            sp.set_rotation(src_rot)
            v_tl, v_tr, v_bl, v_br = sample_quads(sp)
            src_w, src_h = float(sp.rect.width), float(sp.rect.height)
            s_bytes = sdoc.tobytes()
            sdoc.close()

            expected_map = {
                0: (v_tl, v_tr, v_bl, v_br),
                90: (v_bl, v_tl, v_br, v_tr),
                180: (v_br, v_bl, v_tr, v_tl),
                270: (v_tr, v_br, v_tl, v_bl),
            }
            for deg, exp_quads in expected_map.items():
                out_r, meta_r = pdf_ops.step_and_repeat(
                    s_bytes,
                    {
                        "sheet_w_pt": 500,
                        "sheet_h_pt": 500,
                        "repeat_count": 1,
                        "item_rotate": deg,
                        "trim_unused": True,
                        "use_margins": False,
                    },
                )
                self.assertEqual(meta_r["item_rotate"], deg)
                self.assertEqual(meta_r["rotate_item_90"], deg in (90, 270))
                exp_w, exp_h = (src_h, src_w) if deg in (90, 270) else (src_w, src_h)
                self.assertAlmostEqual(meta_r["cell_w_pt"], exp_w, delta=0.5)
                self.assertAlmostEqual(meta_r["cell_h_pt"], exp_h, delta=0.5)
                with pymupdf.open(stream=out_r, filetype="pdf") as od:
                    self.assertEqual(sample_quads(od[0]), exp_quads, f"Mismatch for src_rot={src_rot}, deg={deg}")

        # Legacy boolean rotate_item_90=True stays backward compatible (maps to item_rotate=90)
        _out_leg, meta_leg = pdf_ops.step_and_repeat(
            card,
            {"sheet_w_pt": 33.0 * PT_PER_CM, "sheet_h_pt": 48.7 * PT_PER_CM, "rotate_item_90": True},
        )
        self.assertEqual(meta_leg["item_rotate"], 90)
        self.assertTrue(meta_leg["rotate_item_90"])

    def test_04_make_n_up_flows_including_cut_and_stack(self):
        # 8 A5 pages imposed 4-up onto 33 x 48.7 cm wide sheet -> 2 sheets
        a5 = (14.8 * PT_PER_CM, 21.0 * PT_PER_CM)
        pdf_8 = make_sample_pdf([a5] * 8, labels=[f"NUP_{i}" for i in range(1, 9)])

        for flow in ("center", "ltr_rows", "rtl_rows", "top_to_bottom", "cut_and_stack", "duplex_mirror"):
            out_b, meta = pdf_ops.make_n_up(
                pdf_8,
                {
                    "sheet_w_pt": 33.0 * PT_PER_CM,
                    "sheet_h_pt": 48.7 * PT_PER_CM,
                    "orientation": "wide",
                    "max_cols": 2,
                    "max_rows": 2,
                    "allow_scale": True,
                    "flow": flow,
                    "add_crop_marks": True,
                    "crop_style": "outer_only",
                },
            )
            self.assertEqual(meta["total_sheets"], 2)
            self.assertEqual(meta["total_placed"], 8)
            with pymupdf.open(stream=out_b, filetype="pdf") as od:
                self.assertEqual(len(od), 2)
                if flow == "cut_and_stack":
                    # Sheet 1 holds pages 1,3,5,7 (or slot 0 -> P1, slot 1 -> P3)
                    txt1 = od[0].get_text()
                    self.assertIn("NUP_1", txt1)
                    self.assertIn("NUP_3", txt1)

        # Default centered N-Up flow: 1 item on large sheet sits dead-center (not top-right/top-left),
        # and default manual crop mark width is 0.5 pt
        card = make_sample_pdf([(9.0 * PT_PER_CM, 5.0 * PT_PER_CM)], labels=["CENTER_1"])
        out_c1, meta_c1 = pdf_ops.make_n_up(
            card,
            {
                "sheet_w_pt": 33.0 * PT_PER_CM,
                "sheet_h_pt": 48.7 * PT_PER_CM,
                "orientation": "wide",
                "allow_scale": False,
                "add_crop_marks": True,
            },
        )
        self.assertEqual(len(meta_c1["sheets"]), 1)
        self.assertEqual(len(meta_c1["sheets"][0]["cells"]), 1)
        c1_r = meta_c1["sheets"][0]["cells"][0]["rect"]
        self.assertAlmostEqual((c1_r[0] + c1_r[2]) / 2.0, meta_c1["sheet_w_pt"] / 2.0, delta=0.5)
        self.assertAlmostEqual((c1_r[1] + c1_r[3]) / 2.0, meta_c1["sheet_h_pt"] / 2.0, delta=0.5)
        with pymupdf.open(stream=out_c1, filetype="pdf") as od_c1:
            crop_05 = [d for d in od_c1[0].get_drawings() if d.get("width") is not None and abs(float(d["width"]) - 0.5) < 0.02]
            self.assertGreater(len(crop_05), 0, "Expected default 0.5 pt manual crop marks!")

        # 3 items in a 2x2 centered N-Up: row 0 (2 items) centered, row 1 (1 item) centered horizontally
        pdf_3 = make_sample_pdf([a5] * 3, labels=["C1", "C2", "C3"])
        _out_c3, meta_c3 = pdf_ops.make_n_up(
            pdf_3,
            {
                "sheet_w_pt": 33.0 * PT_PER_CM,
                "sheet_h_pt": 48.7 * PT_PER_CM,
                "orientation": "wide",
                "max_cols": 2,
                "max_rows": 2,
                "allow_scale": True,
                "flow": "center",
            },
        )
        c3_cells = meta_c3["sheets"][0]["cells"]
        self.assertEqual(len(c3_cells), 3)
        last_r = c3_cells[2]["rect"]
        self.assertAlmostEqual((last_r[0] + last_r[2]) / 2.0, meta_c3["sheet_w_pt"] / 2.0, delta=0.5)

        # Default crop_width_pt is 0.5 in resize_and_place and booklet too
        _out_rp, meta_rp = pdf_ops.resize_and_place_on_page(card, {"add_crop_marks": True})
        self.assertAlmostEqual(meta_rp["crop_width_pt"], 0.5, delta=0.01)
        _out_bk, meta_bk = pdf_ops.create_booklet(pdf_8, {"add_crop_marks": True})
        self.assertAlmostEqual(meta_bk["crop_width_pt"], 0.5, delta=0.01)

    def test_05_trim_and_shift_and_creep(self):
        pdf_4 = make_sample_pdf([(20.0 * PT_PER_CM, 25.0 * PT_PER_CM)] * 4, labels=[f"TRIM_{i}" for i in range(1, 5)])
        out_crop, meta_c = pdf_ops.trim_and_shift(
            pdf_4,
            {"trim_mode": "crop", "edge": "bottom", "amount_pt": 3.0 * PT_PER_CM, "shift_mode": "fixed", "shift_dx_pt": 0.5 * PT_PER_CM},
        )
        self.assertAlmostEqual(meta_c["new_h_cm"], 22.0, delta=0.1)
        with pymupdf.open(stream=out_crop, filetype="pdf") as od:
            self.assertEqual(len(od), 4)
            self.assertAlmostEqual(od[0].rect.height / PT_PER_CM, 22.0, delta=0.1)

        # Make same size across heterogeneous pages + creep shift
        mixed = make_sample_pdf(
            [(14 * PT_PER_CM, 20 * PT_PER_CM), (18 * PT_PER_CM, 26 * PT_PER_CM), (14 * PT_PER_CM, 20 * PT_PER_CM), (16 * PT_PER_CM, 22 * PT_PER_CM)]
        )
        out_same, _ = pdf_ops.trim_and_shift(
            mixed,
            {"trim_mode": "make_same_size", "target_w_pt": 15.0 * PT_PER_CM, "target_h_pt": 21.0 * PT_PER_CM, "shift_mode": "creep", "paper_gsm": 130, "reading_dir": "rtl"},
        )
        with pymupdf.open(stream=out_same, filetype="pdf") as od:
            for pg in od:
                self.assertAlmostEqual(pg.rect.width / PT_PER_CM, 15.0, delta=0.1)
                self.assertAlmostEqual(pg.rect.height / PT_PER_CM, 21.0, delta=0.1)

    def test_06_insert_pages_blank_file_intervals_and_last_expr(self):
        base = make_sample_pdf([(20.0 * PT_PER_CM, 20.0 * PT_PER_CM)] * 3, labels=["BASE1", "BASE2", "BASE3"])
        ext = make_sample_pdf([(15.0 * PT_PER_CM, 15.0 * PT_PER_CM)] * 2, labels=["EXT1", "EXT2"])

        # Blank page at intervals (every 1 page -> B1, blank, B2, blank, B3, blank = 6 pages)
        b_int, meta_int = pdf_ops.insert_pages(base, {"insert_type": "blank", "where": "after_current", "at_intervals": True, "interval_every": 1, "count": 1})
        self.assertEqual(meta_int["new_page_count"], 6)
        self.assertEqual(meta_int["inserted_count"], 3)

        # From external file after LAST-1 (after page 2 -> BASE1, BASE2, EXT1, EXT2, BASE3)
        b_ext, meta_ext = pdf_ops.insert_pages(
            base, {"insert_type": "from_file", "where": "after_page", "after_page_expr": "LAST-1"}, source_pdf_bytes=ext
        )
        self.assertEqual(meta_ext["new_page_count"], 5)
        with pymupdf.open(stream=b_ext, filetype="pdf") as od:
            self.assertIn("EXT1", od[2].get_text())
            self.assertIn("BASE3", od[4].get_text())

    def test_07_define_and_remove_bleed_real_pdf_boxes(self):
        src = make_sample_pdf([(10.0 * PT_PER_CM, 15.0 * PT_PER_CM)] * 2)
        bleed_pt = 3.0 * PT_PER_MM

        # Mode 1: Outside visible area -> MediaBox/BleedBox expand outward, TrimBox stays 10x15 cm
        out_out, _ = pdf_ops.define_bleed(src, {"bleed_mode": "fixed_all", "bleed_pt": bleed_pt, "bleed_outside_visible": True})
        pre_out = inspect_pdf_preflight(out_out)
        self.assertTrue(pre_out["pages"][0]["has_bleed"])
        self.assertAlmostEqual(pre_out["pages"][0]["width_mm"], 106.0, delta=0.4)
        self.assertAlmostEqual(pre_out["pages"][0]["bleed_margins_pt"]["top"], bleed_pt, delta=0.5)

        # Mode 2: 3 edges except fold on RTL (odd right fold = 0 bleed on right; even left fold = 0 bleed on left)
        out_3, _ = pdf_ops.define_bleed(src, {"bleed_mode": "three_except_fold", "bleed_pt": bleed_pt, "fold_side": "right", "bleed_outside_visible": False})
        pre_3 = inspect_pdf_preflight(out_3)
        self.assertAlmostEqual(pre_3["pages"][0]["bleed_margins_pt"]["right"], 0.0, delta=0.4)
        self.assertAlmostEqual(pre_3["pages"][0]["bleed_margins_pt"]["left"], bleed_pt, delta=0.5)
        self.assertAlmostEqual(pre_3["pages"][1]["bleed_margins_pt"]["left"], 0.0, delta=0.4)
        self.assertAlmostEqual(pre_3["pages"][1]["bleed_margins_pt"]["right"], bleed_pt, delta=0.5)

        # Mode 5: Remove bleed resets TrimBox == BleedBox == CropBox
        out_rm, _ = pdf_ops.define_bleed(out_3, {"bleed_mode": "remove"})
        pre_rm = inspect_pdf_preflight(out_rm)
        self.assertFalse(pre_rm["has_any_bleed"])

    def test_08_page_tools_merge_split_and_store_undo_redo(self):
        p3 = make_sample_pdf([(10 * PT_PER_CM, 15 * PT_PER_CM)] * 3, labels=["P1", "P2", "P3"])

        # Duplicate uncollated (1 1 2 2 3 3) vs collated (1 2 3 1 2 3)
        d_noc, _ = pdf_ops.page_tools(p3, {"action": "duplicate", "copies": 2, "collate": False})
        with pymupdf.open(stream=d_noc, filetype="pdf") as od:
            self.assertEqual([od[i].get_text().strip() for i in range(6)], ["P1", "P1", "P2", "P2", "P3", "P3"])

        d_col, _ = pdf_ops.page_tools(p3, {"action": "duplicate", "copies": 2, "collate": True})
        with pymupdf.open(stream=d_col, filetype="pdf") as od:
            self.assertEqual([od[i].get_text().strip() for i in range(6)], ["P1", "P2", "P3", "P1", "P2", "P3"])

        # Rotate & Delete
        rot_b, _ = pdf_ops.page_tools(p3, {"action": "rotate", "angle": "90", "scope": "range", "start_page": 2, "end_page": 2})
        with pymupdf.open(stream=rot_b, filetype="pdf") as od:
            self.assertEqual(od[1].rotation, 90)
            self.assertEqual(od[0].rotation, 0)

        # Merge + Split
        merged, m_meta = pdf_ops.merge_pdfs([p3, p3])
        self.assertEqual(m_meta["total_pages"], 6)
        parts, sp_meta = pdf_ops.split_pdf(merged, {"split_mode": "ranges", "ranges": "1-2; 3-6", "base_name": "test"})
        self.assertEqual(sp_meta["parts_count"], 2)
        with pymupdf.open(stream=parts[1][1], filetype="pdf") as p_part2:
            self.assertEqual(len(p_part2), 4)

        # DocumentStore Undo/Redo + Render + Search
        store = DocumentStore()
        path_in = os.path.join(self.tmp_dir, "تست_عربي.pdf")
        with open(path_in, "wb") as f:
            f.write(p3)
        opened = store.open_file(path_in)
        did = opened["doc_id"]
        self.assertEqual(store.search_text(did, "P2")["total_hits"], 1)
        png = store.render_page_png(did, 1, scale=1.0)
        self.assertTrue(png.startswith(b"\x89PNG"))

        mut, _ = pdf_ops.page_tools(store.get_bytes(did), {"action": "delete", "scope": "current", "current_page": 3})
        info_after = store.commit_mutation(did, mut, "حذف")
        self.assertEqual(info_after["page_count"], 2)
        self.assertTrue(info_after["can_undo"])
        undone = store.undo(did)
        self.assertEqual(undone["page_count"], 3)
        redone = store.redo(did)
        self.assertEqual(redone["page_count"], 2)

        # Ctrl+Drag copy_to atomic action (multi-page & 1-page PDF)
        cp_multi, _ = pdf_ops.page_tools(p3, {"action": "copy_to", "src_page": 1, "insert_index": 3})
        with pymupdf.open(stream=cp_multi, filetype="pdf") as od:
            self.assertEqual([od[i].get_text().strip() for i in range(4)], ["P1", "P2", "P3", "P1"])
        p1 = make_sample_pdf([(10 * PT_PER_CM, 15 * PT_PER_CM)], labels=["SOLO"])
        cp_single, _ = pdf_ops.page_tools(p1, {"action": "copy_to", "src_page": 1, "insert_index": 1})
        with pymupdf.open(stream=cp_single, filetype="pdf") as od1:
            self.assertEqual([od1[i].get_text().strip() for i in range(2)], ["SOLO", "SOLO"])

    def test_09_multi_copy_a5_booklet_on_digital_sheet_and_01pt_manual_crop_marks(self):
        # Two A5 (14.8 x 21.0 cm) booklets stacked on Digital Sheet (33.0 x 48.7 cm Portrait) at 100% scale!
        a5 = (14.8 * PT_PER_CM, 21.0 * PT_PER_CM)
        pdf_8 = make_sample_pdf([a5] * 8, labels=[f"A5_P{i}" for i in range(1, 9)])
        outs, meta = pdf_ops.create_booklet(
            pdf_8,
            {
                "size_mode": "custom_sheet",
                "sheet_w_pt": 33.0 * PT_PER_CM,
                "sheet_h_pt": 48.7 * PT_PER_CM,
                "copies_per_sheet": 2,
                "reading_dir": "rtl",
                "front_back_mode": "interleave_normal",
                "add_crop_marks": True,
                "add_fold_marks": True,
                "crop_width_pt": 0.1,
                "crop_length_pt": 8.0 * PT_PER_MM,
                "crop_style": "manual_extended",
            },
        )
        self.assertEqual(meta["sheet_orientation"], "portrait")
        self.assertAlmostEqual(meta["sheet_w_cm"], 33.0, delta=0.1)
        self.assertAlmostEqual(meta["sheet_h_cm"], 48.7, delta=0.1)
        self.assertEqual(meta["scale_pct"], 100.0)
        self.assertEqual((meta["grid_cols"], meta["grid_rows"]), (1, 2))
        self.assertEqual(len(meta["slots"]), 2)
        self.assertEqual(len(outs), 1)
        with pymupdf.open(stream=outs[0][1], filetype="pdf") as od:
            self.assertEqual(len(od), 4)
            drawings = od[0].get_drawings()
            thin_strokes = [d for d in drawings if d.get("width") is not None and abs(float(d["width"]) - 0.1) < 0.02]
            self.assertGreater(len(thin_strokes), 0, "Expected 0.1 pt manual crop/fold strokes!")

    def test_10_printer_discovery_and_acrobat_imposition_modes(self):
        plist = printer.list_printers()
        self.assertIn("default_printer", plist)
        self.assertIsInstance(plist["printers"], list)

        a5 = (14.8 * PT_PER_CM, 21.0 * PT_PER_CM)
        pdf_4 = make_sample_pdf([a5] * 4, labels=[f"PR_{i}" for i in range(1, 5)])

        # Size mode + odd + reverse
        b_sz, m_sz = printer.prepare_print_pdf(pdf_4, {
            "handling_mode": "size", "size_submode": "fit", "subset": "odd", "reverse_pages": True,
            "paper_w_mm": 210, "paper_h_mm": 297,
        })
        self.assertEqual(m_sz["sheet_count"], 2)
        with pymupdf.open(stream=b_sz, filetype="pdf") as d_sz:
            self.assertIn("PR_3", d_sz[0].get_text())
            self.assertIn("PR_1", d_sz[1].get_text())

        # Poster mode (200% scale tiles A5 onto >= 2 sheets)
        _b_p, m_p = printer.prepare_print_pdf(pdf_4, {
            "handling_mode": "poster", "tile_scale_pct": 250, "page_range_mode": "current", "current_page": 1,
            "paper_w_mm": 210, "paper_h_mm": 297, "poster_cut_marks": True,
        })
        self.assertGreaterEqual(m_p["sheet_count"], 2)

        # Multiple 4-up
        _b_m, m_m = printer.prepare_print_pdf(pdf_4, {
            "handling_mode": "multiple", "pages_per_sheet": 4, "page_order": "rtl_rows", "add_frames": True,
            "paper_w_mm": 210, "paper_h_mm": 297,
        })
        self.assertEqual(m_m["sheet_count"], 1)
        self.assertEqual(len(m_m["sheets"][0]["cells"]), 4)

        # Booklet front-only + 2 copies on 330x487 mm sheet
        _b_bk, m_bk = printer.prepare_print_pdf(pdf_4, {
            "handling_mode": "booklet", "booklet_subset": "front_only", "booklet_copies_per_sheet": 2,
            "paper_w_mm": 330, "paper_h_mm": 487,
        })
        self.assertEqual(m_bk["sheet_count"], 1)
        self.assertEqual(len(m_bk["sheets"][0]["cells"]), 4)

    def test_11_slides_handouts_2_4_6_and_page_clipboard(self):
        slide = (25.4 * PT_PER_CM, 14.29 * PT_PER_CM)  # 16:9 widescreen slide
        pdf_7 = make_sample_pdf([slide] * 7, labels=[f"SLIDE_{i}" for i in range(1, 8)])

        for n_up, exp_sheets in ((2, 4), (4, 2), (6, 2)):
            out_b, meta = pdf_ops.create_slides_handout(pdf_7, {
                "slides_per_sheet": n_up,
                "orientation": "auto",
                "add_frames": True,
                "notes_lines": (n_up == 2),
                "add_page_numbers": True,
            })
            self.assertEqual(meta["slides_per_sheet"], n_up)
            self.assertEqual(meta["total_sheets"], exp_sheets)
            with pymupdf.open(stream=out_b, filetype="pdf") as d:
                self.assertEqual(len(d), exp_sheets)
                self.assertIn("SLIDE_1", d[0].get_text())
                if n_up == 2:
                    # Notes lines drawn + wide frames present
                    self.assertGreaterEqual(len(d[0].get_drawings()), 4)

        # Page extraction clipboard helper -> insert into target PDF
        copied = pdf_ops.extract_pages_pdf(pdf_7, [3])
        with pymupdf.open(stream=copied, filetype="pdf") as cd:
            self.assertEqual(len(cd), 1)
            self.assertIn("SLIDE_3", cd[0].get_text())

    def test_12_resize_design_and_place_on_page_with_crop_marks(self):
        a4 = (21.0 * PT_PER_CM, 29.7 * PT_PER_CM)
        src_pdf = make_sample_pdf([a4, a4], labels=["RP_PAGE_1", "RP_PAGE_2"])

        # 1) Resize A4 design into 10 x 15 cm placed centered on A4 (fit mode) + 0.1pt crop marks
        out_fit, meta_fit = pdf_ops.resize_and_place_on_page(src_pdf, {
            "design_mode": "custom",
            "design_w_pt": 10.0 * PT_PER_CM,
            "design_h_pt": 15.0 * PT_PER_CM,
            "fit_mode": "fit",
            "page_size_mode": "preset",
            "page_w_pt": 21.0 * PT_PER_CM,
            "page_h_pt": 29.7 * PT_PER_CM,
            "page_orientation": "portrait",
            "align": "center",
            "add_crop_marks": True,
            "crop_width_pt": 0.1,
            "crop_length_pt": 8.0 * PT_PER_MM,
            "crop_style": "manual_extended",
            "scope": "all",
        })
        self.assertEqual(meta_fit["total_pages"], 2)
        self.assertFalse(meta_fit["any_overflow"])
        with pymupdf.open(stream=out_fit, filetype="pdf") as od:
            self.assertEqual(len(od), 2)
            pg = od[0]
            self.assertAlmostEqual(pg.rect.width, 21.0 * PT_PER_CM, delta=0.5)
            self.assertAlmostEqual(pg.rect.height, 29.7 * PT_PER_CM, delta=0.5)
            self.assertAlmostEqual(pg.trimbox.width, 10.0 * PT_PER_CM, delta=0.5)
            self.assertAlmostEqual(pg.trimbox.height, 15.0 * PT_PER_CM, delta=0.5)
            self.assertIn("RP_PAGE_1", pg.get_text())
            drawings = pg.get_drawings()
            thin_strokes = [d for d in drawings if d.get("width") is not None and abs(float(d["width"]) - 0.1) < 0.02]
            self.assertGreater(len(thin_strokes), 0)
            crop_segments = sum(len(d.get("items") or []) for d in thin_strokes)
            self.assertGreaterEqual(crop_segments, 8)

        # 2) Fill mode + rotation + bleed on custom 10 x 10 design placed on auto design_plus_margin (+2 cm)
        out_fill, meta_fill = pdf_ops.resize_and_place_on_page(src_pdf, {
            "design_mode": "custom",
            "design_w_pt": 10.0 * PT_PER_CM,
            "design_h_pt": 10.0 * PT_PER_CM,
            "fit_mode": "fill",
            "design_rotate": 90,
            "page_size_mode": "design_plus_margin",
            "page_margin_pt": 2.0 * PT_PER_CM,
            "bleed_pt": 0.3 * PT_PER_CM,
            "add_crop_marks": True,
            "scope": "current",
            "current_page": 2,
        })
        self.assertEqual(meta_fill["total_pages"], 1)
        self.assertAlmostEqual(meta_fill["page_w_pt"], 14.0 * PT_PER_CM, delta=0.5)
        self.assertAlmostEqual(meta_fill["page_h_pt"], 14.0 * PT_PER_CM, delta=0.5)
        with pymupdf.open(stream=out_fill, filetype="pdf") as od2:
            self.assertEqual(len(od2), 1)
            pg2 = od2[0]
            self.assertAlmostEqual(pg2.rect.width, 14.0 * PT_PER_CM, delta=0.5)
            self.assertAlmostEqual(pg2.rect.height, 14.0 * PT_PER_CM, delta=0.5)
            self.assertAlmostEqual(pg2.trimbox.width, 10.0 * PT_PER_CM, delta=0.5)
            self.assertAlmostEqual(pg2.bleedbox.width, 10.6 * PT_PER_CM, delta=0.5)

    def test_13_compress_pdf_resolution_preserves_vectors_alpha_and_cmyk(self):
        # 1) Build mixed vector + high-DPI RGB (600 DPI) + transparent RGBA (400 DPI) + CMYK (400 DPI) PDF
        rgb = Image.new("RGB", (2400, 1800), (40, 120, 200))
        ImageDraw.Draw(rgb).rectangle((200, 200, 2200, 1600), fill=(220, 140, 50))
        rgb_b = io.BytesIO()
        rgb.save(rgb_b, format="PNG")

        rgba = Image.new("RGBA", (800, 800), (0, 0, 0, 0))
        ImageDraw.Draw(rgba).ellipse((80, 80, 720, 720), fill=(220, 40, 90, 200))
        rgba_b = io.BytesIO()
        rgba.save(rgba_b, format="PNG")

        cmyk = Image.new("CMYK", (1600, 1200), (80, 20, 10, 0))
        ImageDraw.Draw(cmyk).rectangle((200, 200, 1400, 1000), fill=(10, 90, 80, 10))
        cmyk_b = io.BytesIO()
        cmyk.save(cmyk_b, format="JPEG", quality=98)

        doc = pymupdf.open()
        pg = doc.new_page(width=595, height=842)
        pg.insert_image(pymupdf.Rect(50, 50, 338, 266), stream=rgb_b.getvalue())      # 4x3 in -> 600 DPI
        pg.insert_image(pymupdf.Rect(50, 300, 194, 444), stream=rgba_b.getvalue())    # 2x2 in -> 400 DPI + SMask
        pg.insert_image(pymupdf.Rect(250, 300, 538, 516), stream=cmyk_b.getvalue())   # 4x3 in -> 400 DPI CMYK
        pg.insert_text(pymupdf.Point(50, 600), "VECTOR_SHARP", fontsize=24)
        pg.draw_rect(pymupdf.Rect(50, 620, 540, 700), color=(0, 0, 0), width=0.5)
        raw_pdf = doc.tobytes()
        doc.close()

        # Sample original rendered pixels for color & transparency comparison
        with pymupdf.open(stream=raw_pdf, filetype="pdf") as d_orig:
            p_orig = d_orig[0].get_pixmap(dpi=72)
            orig_rgb_px = p_orig.pixel(150, 150)
            orig_rgba_in = p_orig.pixel(122, 372)
            orig_rgba_out = p_orig.pixel(55, 305)
            orig_cmyk_px = p_orig.pixel(390, 400)

        est = pdf_ops.inspect_compress_potential(raw_pdf, {"target_dpi": 200, "jpeg_quality": 85})
        self.assertEqual(est["images_total"], 3)
        self.assertEqual(est["images_over_dpi"], 3)
        self.assertGreaterEqual(est["max_dpi"], 590.0)
        self.assertTrue(est["has_cmyk_images"])
        self.assertTrue(est["has_alpha_images"])

        comp_pdf, meta = pdf_ops.compress_pdf_resolution(
            raw_pdf, {"target_dpi": 200, "jpeg_quality": 85, "preserve_cmyk": True}
        )
        self.assertGreater(meta["saved_pct"], 70.0)
        self.assertEqual(meta["images_downsampled"], 3)

        with pymupdf.open(stream=comp_pdf, filetype="pdf") as d_cmp:
            pg_cmp = d_cmp[0]
            self.assertIn("VECTOR_SHARP", pg_cmp.get_text())
            self.assertGreaterEqual(len(pg_cmp.get_drawings()), 1)
            imgs = pg_cmp.get_images(full=True)
            self.assertEqual(len(imgs), 3)
            self.assertTrue(any("CMYK" in str(im[5]) for im in imgs), f"Expected DeviceCMYK preserved: {imgs}")

            p_cmp = pg_cmp.get_pixmap(dpi=72)
            for label, px_a, px_b in (
                ("RGB", orig_rgb_px, p_cmp.pixel(150, 150)),
                ("RGBA_in", orig_rgba_in, p_cmp.pixel(122, 372)),
                ("RGBA_out", orig_rgba_out, p_cmp.pixel(55, 305)),
                ("CMYK", orig_cmyk_px, p_cmp.pixel(390, 400)),
            ):
                for ch in range(3):
                    self.assertLessEqual(
                        abs(int(px_a[ch]) - int(px_b[ch])), 12,
                        f"{label} pixel channel {ch} shifted too much: orig={px_a}, after={px_b}"
                    )

        # 2) Small vector-only PDF must never bloat after compression
        vec_pdf = make_sample_pdf([(10 * PT_PER_CM, 15 * PT_PER_CM)], labels=["VECTOR_ONLY"])
        vec_comp, vec_meta = pdf_ops.compress_pdf_resolution(vec_pdf, {"target_dpi": 200})
        self.assertLessEqual(len(vec_comp), len(vec_pdf))
        self.assertEqual(vec_meta["images_total"], 0)

    def test_14_unified_same_as_design_resize_and_printer_sync(self):
        from engine import printer

        a4_pdf = make_sample_pdf([(21.0 * PT_PER_CM, 29.7 * PT_PER_CM)], labels=["A4_ORIG"])
        out_bytes, meta = pdf_ops.resize_and_place_on_page(a4_pdf, {
            "design_mode": "custom",
            "design_w_pt": 14.8 * PT_PER_CM,
            "design_h_pt": 21.0 * PT_PER_CM,
            "sync_page_with_design": True,
            "fit_mode": "fit",
            "add_crop_marks": False,
        })
        self.assertAlmostEqual(meta["page_w_pt"], 14.8 * PT_PER_CM, delta=0.5)
        self.assertAlmostEqual(meta["page_h_pt"], 21.0 * PT_PER_CM, delta=0.5)
        self.assertAlmostEqual(meta["design_w_pt"], 14.8 * PT_PER_CM, delta=0.5)
        self.assertAlmostEqual(meta["design_h_pt"], 21.0 * PT_PER_CM, delta=0.5)
        self.assertFalse(meta["any_overflow"])
        with pymupdf.open(stream=out_bytes, filetype="pdf") as d_out:
            self.assertAlmostEqual(float(d_out[0].rect.width), 14.8 * PT_PER_CM, delta=0.5)
            self.assertAlmostEqual(float(d_out[0].rect.height), 21.0 * PT_PER_CM, delta=0.5)

        printers = printer.list_printers().get("printers") or []
        virt = next((p["name"] for p in printers if "microsoft print to pdf" in p["name"].lower()), None)
        if virt:
            res_sync = printer.sync_printer_settings(virt, {
                "copies": 3,
                "collate": False,
                "grayscale": True,
                "orientation": "landscape",
                "duplex": "long_edge",
                "paper_id": 9,
            })
            self.assertTrue(res_sync["ok"])
            res_get = printer.get_printer_settings(virt)
            st = res_get["settings"]
            self.assertEqual(st["copies"], 3)
            self.assertEqual(st["orientation"], "landscape")
            self.assertTrue(st["grayscale"])
            self.assertEqual(st["duplex"], "long_edge")
            self.assertFalse(st["collate"])
            printer.sync_printer_settings(virt, {
                "copies": 1, "collate": True, "grayscale": False,
                "orientation": "portrait", "duplex": "simplex", "paper_id": 9,
            })

    def test_15_fast_print_preview_parity_and_printer_thread_safety(self):
        import concurrent.futures
        import time
        from types import SimpleNamespace
        from engine import printer

        dims_52 = [(14.8 * PT_PER_CM, 21.0 * PT_PER_CM)] * 52
        pdf_52 = make_sample_pdf(dims_52, labels=[f"P{i}" for i in range(1, 53)])

        configs = [
            {"handling_mode": "size", "size_submode": "fit", "paper_w_mm": 210.0, "paper_h_mm": 297.0, "orientation": "auto"},
            {"handling_mode": "poster", "tile_scale_pct": 220, "overlap_pt": 14.0, "paper_w_mm": 210.0, "paper_h_mm": 297.0, "page_range_mode": "pages", "pages_expr": "1-4"},
            {"handling_mode": "multiple", "pages_per_sheet": 4, "page_order": "rtl_rows", "paper_w_mm": 297.0, "paper_h_mm": 420.0, "orientation": "landscape", "page_range_mode": "pages", "pages_expr": "1-20"},
            {"handling_mode": "booklet", "booklet_binding": "rtl", "booklet_copies_per_sheet": 2, "paper_w_mm": 330.0, "paper_h_mm": 487.0, "orientation": "auto", "page_range_mode": "pages", "pages_expr": "1-12"},
        ]
        for cfg in configs:
            t0 = time.perf_counter()
            fast = printer.compute_print_preview_from_dims(dims_52, cfg)
            elapsed = time.perf_counter() - t0
            self.assertLess(elapsed, 0.05, f"Fast preview too slow ({elapsed:.4f}s) for {cfg['handling_mode']}")
            _, oracle = printer.prepare_print_pdf(pdf_52, cfg)
            self.assertEqual(fast["sheet_count"], oracle["sheet_count"])
            self.assertEqual(fast["paper_w_cm"], oracle["paper_w_cm"])
            self.assertEqual(fast["paper_h_cm"], oracle["paper_h_cm"])
            self.assertEqual(fast["scale_pct"], oracle["scale_pct"])
            self.assertEqual(fast["sheets"], oracle["sheets"])

        bk_wrap = printer.compute_print_preview(pdf_52, {"handling_mode": "booklet", "paper_w_mm": 297.0, "paper_h_mm": 420.0})
        _, bk_oracle = printer.prepare_print_pdf(pdf_52, {"handling_mode": "booklet", "paper_w_mm": 297.0, "paper_h_mm": 420.0})
        self.assertEqual(bk_wrap["sheets"], bk_oracle["sheets"])

        # Collate == 0 must extract as False rather than falling back to truthy 1
        dummy_dm = SimpleNamespace(Copies=2, Collate=0, Color=2, Orientation=1, Duplex=1, PaperSize=9, PaperWidth=2100, PaperLength=2970, FormName="A4")
        self.assertFalse(printer._extract_devmode_settings(dummy_dm)["collate"])

        # Printer discovery cache speed
        printer.list_printers(force_refresh=True)
        tc0 = time.perf_counter()
        cached_list = printer.list_printers()
        tc1 = time.perf_counter()
        self.assertLess(tc1 - tc0, 0.02)
        self.assertIn("cached_settings", cached_list)

        # Concurrent sync calls against virtual Microsoft Print to PDF
        virt = next((p["name"] for p in (cached_list.get("printers") or []) if "microsoft print to pdf" in p["name"].lower()), None)
        if virt:
            def _worker(idx: int) -> None:
                for step in range(5):
                    printer.sync_printer_settings(virt, {
                        "copies": (step % 3) + 1,
                        "collate": bool((idx + step) % 2),
                        "grayscale": bool(step % 2),
                        "orientation": "landscape" if (step % 2) else "portrait",
                        "paper_id": 0,
                        "paper_w_mm": 330.0,
                        "paper_h_mm": 487.0,
                        "changed_fields": ["copies", "collate", "grayscale", "orientation", "paper"],
                    })
                    printer.get_printer_settings(virt)

            with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
                futs = [ex.submit(_worker, i) for i in range(4)]
                for f in futs:
                    f.result()

            printer.sync_printer_settings(virt, {
                "copies": 5, "collate": False, "grayscale": True,
                "orientation": "auto", "paper_id": 0, "paper_w_mm": 330.0, "paper_h_mm": 487.0,
            })
            st = printer.get_printer_settings(virt)["settings"]
            self.assertEqual(st["copies"], 5)
            self.assertFalse(st["collate"])
            self.assertEqual(st["orientation"], "auto")
            self.assertEqual(st["paper_w_mm"], 330.0)
            self.assertEqual(st["paper_h_mm"], 487.0)
            printer.sync_printer_settings(virt, {
                "copies": 1, "collate": True, "grayscale": False,
                "orientation": "portrait", "duplex": "simplex", "paper_id": 9,
            })

    def test_16_canon_custom_sheet_extraction_and_gdi_draw_rect(self):
        from types import SimpleNamespace
        import win32con
        import win32print
        import pywintypes
        from engine import printer
        from engine.units import PT_PER_MM

        # 1. Canon Fiery quirk: PaperSize stays 9 (A4) while DM_PAPERWIDTH/LENGTH carry 330x487mm
        canon_quirk_dm = SimpleNamespace(
            Copies=1,
            Collate=1,
            Color=2,
            Orientation=1,
            Duplex=1,
            PaperSize=9,
            PaperWidth=3300,
            PaperLength=4870,
            FormName="A4",
            Fields=win32con.DM_PAPERSIZE | win32con.DM_PAPERWIDTH | win32con.DM_PAPERLENGTH,
        )
        ex = printer._extract_devmode_settings(canon_quirk_dm)
        self.assertEqual(ex["paper_size_id"], 0)
        self.assertEqual(ex["paper_w_mm"], 330.0)
        self.assertEqual(ex["paper_h_mm"], 487.0)
        self.assertNotEqual(ex["form_name"], "A4")

        # 2. Live read-only check on Canon iPR Svr P400 PS if installed (never spools a job)
        plist = printer.list_printers().get("printers") or []
        canon = next((p for p in plist if "canon ipr" in p["name"].lower()), None)
        if canon:
            cname = canon["name"]
            h = win32print.OpenPrinter(cname)
            try:
                info = win32print.GetPrinter(h, 2)
                base_dm = info["pDevMode"]
                extra = max(0, int(getattr(base_dm, "DriverExtra", 0) or 0))
                dm = pywintypes.DEVMODEType(extra)
                win32print.DocumentProperties(0, h, cname, dm, base_dm, win32con.DM_IN_BUFFER | win32con.DM_OUT_BUFFER)
                dm.PaperSize = 32767
                dm.PaperWidth = 3300
                dm.PaperLength = 4870
                dm.Orientation = win32con.DMORIENT_PORTRAIT
                dm.Fields = (dm.Fields & ~win32con.DM_FORMNAME) | win32con.DM_PAPERSIZE | win32con.DM_PAPERWIDTH | win32con.DM_PAPERLENGTH | win32con.DM_ORIENTATION
                win32print.DocumentProperties(0, h, cname, dm, dm, win32con.DM_IN_BUFFER | win32con.DM_OUT_BUFFER)
                live_s = printer._extract_devmode_settings(dm, cname, canon["port"], query_dc=True)
                self.assertEqual(live_s["paper_size_id"], 0)
                self.assertAlmostEqual(live_s["paper_w_mm"], 330.0, delta=0.5)
                self.assertAlmostEqual(live_s["paper_h_mm"], 487.0, delta=0.5)
            finally:
                win32print.ClosePrinter(h)

        # 3. GDI draw rect: 1:1 physical pixels on Ricoh + auto-rotate on Canon Sheet + fit bounds
        rect_act, rot_act = printer._compute_gdi_draw_rect(
            (7794.0 / 600.0) * 72.0,
            (11502.0 / 600.0) * 72.0,
            7794, 11502,
            7594, 11302,
            100, 100,
            600, 600,
            handling_mode="size",
            size_submode="actual",
        )
        self.assertFalse(rot_act)
        self.assertEqual(rect_act, (-100, -100, 7694, 11402))

        rect_rot, rot_land = printer._compute_gdi_draw_rect(
            487.0 * PT_PER_MM,
            330.0 * PT_PER_MM,
            7795, 11504,
            7795, 11504,
            0, 0,
            600, 600,
            handling_mode="booklet",
            size_submode="fit",
        )
        self.assertTrue(rot_land)
        self.assertEqual(rect_rot, (0, 0, 7795, 11504))

        rect_fit, rot_fit = printer._compute_gdi_draw_rect(
            330.0 * PT_PER_MM,
            487.0 * PT_PER_MM,
            7794, 11502,
            7594, 11302,
            100, 100,
            600, 600,
            handling_mode="size",
            size_submode="fit",
        )
        self.assertFalse(rot_fit)
        self.assertGreaterEqual(rect_fit[0], 0)
        self.assertGreaterEqual(rect_fit[1], 0)
        self.assertLessEqual(rect_fit[2], 7594)
        self.assertLessEqual(rect_fit[3], 11302)

    def test_17_full_paper_cycle_a4_sheet_a3_a4_clean_driverextra(self):
        import win32print
        from engine import printer

        plist = printer.list_printers()["printers"]
        targets = []
        canon = next((p for p in plist if "canon ipr" in p["name"].lower()), None)
        ricoh = next((p for p in plist if "1 ricoh" in p["name"].lower()), None)
        if canon:
            targets.append((canon, 149, 319.9, 449.7))
        if ricoh:
            targets.append((ricoh, 530, 320.0, 450.0))

        for pinfo, sra3_pid, sra3_w, sra3_h in targets:
            pname = pinfo["name"]
            with printer._CACHE_LOCK:
                printer._DEVMODE_CACHE.pop(pname, None)
                printer._APP_OVERRIDES_CACHE.pop(pname, None)
                printer._SETTINGS_CACHE.pop(pname, None)
            try:
                printer.get_printer_settings(pname, force_refresh=True)
                # Keep custom copies=3 across all paper size switches
                printer.sync_printer_settings(pname, {"copies": 3, "orientation": "portrait", "changed_fields": ["copies", "orientation"]})

                cycle = [
                    ("A4 init", {"paper_id": 9, "paper_w_mm": 210.0, "paper_h_mm": 297.0, "changed_fields": ["paper"]}, 210.0, 297.0, 9),
                    ("Sheet", {"paper_id": 0, "paper_w_mm": 330.0, "paper_h_mm": 487.0, "changed_fields": ["paper"]}, 330.0, 487.0, None),
                    ("A3", {"paper_id": 8, "paper_w_mm": 297.0, "paper_h_mm": 420.0, "changed_fields": ["paper"]}, 297.0, 420.0, 8),
                    ("A4 after A3", {"paper_id": 9, "paper_w_mm": 210.0, "paper_h_mm": 297.0, "changed_fields": ["paper"]}, 210.0, 297.0, 9),
                    ("SRA3", {"paper_id": sra3_pid, "paper_w_mm": sra3_w, "paper_h_mm": sra3_h, "changed_fields": ["paper"]}, sra3_w, sra3_h, sra3_pid),
                    ("A4 after SRA3", {"paper_id": 9, "paper_w_mm": 210.0, "paper_h_mm": 297.0, "changed_fields": ["paper"]}, 210.0, 297.0, 9),
                ]
                for step_lbl, payload, exp_w, exp_h, exp_pid in cycle:
                    r = printer.sync_printer_settings(pname, payload)
                    st = r["settings"]
                    self.assertEqual(st["copies"], 3, f"{pname} {step_lbl} lost copies")
                    self.assertAlmostEqual(st["paper_w_mm"], exp_w, delta=1.0, msg=f"{pname} {step_lbl} w mismatch")
                    self.assertAlmostEqual(st["paper_h_mm"], exp_h, delta=1.0, msg=f"{pname} {step_lbl} h mismatch")
                    if exp_pid is not None:
                        self.assertEqual(st["paper_size_id"], exp_pid, f"{pname} {step_lbl} pid mismatch")
                    got = printer.get_printer_settings(pname)["settings"]
                    self.assertAlmostEqual(got["paper_w_mm"], exp_w, delta=1.0)
                    self.assertAlmostEqual(got["paper_h_mm"], exp_h, delta=1.0)
                    dm = printer._DEVMODE_CACHE.get(pname)
                    dc_dims = printer._query_devmode_physical_mm(pname, dm)
                    self.assertIsNotNone(dc_dims)
                    self.assertAlmostEqual(min(dc_dims), exp_w, delta=1.0, msg=f"{pname} {step_lbl} DC min mismatch: {dc_dims}")
                    self.assertAlmostEqual(max(dc_dims), exp_h, delta=1.0, msg=f"{pname} {step_lbl} DC max mismatch: {dc_dims}")

                # Verify Ricoh DriverExtra returns with 0 dirty bytes vs factory base_dm when reverted to A4 default
                if "ricoh" in pname.lower():
                    h = win32print.OpenPrinter(pname)
                    try:
                        base_dm = win32print.GetPrinter(h, 2)["pDevMode"]
                        fresh_clone = printer._clone_devmode_for_printer(h, pname, base_dm)
                        base_extra = bytes(fresh_clone.DriverData)
                        printer.sync_printer_settings(pname, {
                            "paper_id": 9, "paper_w_mm": 210.0, "paper_h_mm": 297.0,
                            "copies": base_dm.Copies,
                            "collate": bool(base_dm.Collate == 1),
                            "grayscale": bool(base_dm.Color == 1),
                            "orientation": "landscape" if base_dm.Orientation == 2 else "portrait",
                            "duplex": {2: "long_edge", 3: "short_edge"}.get(base_dm.Duplex, "simplex"),
                            "changed_fields": ["paper", "copies", "collate", "grayscale", "orientation", "duplex"],
                        })
                        cur_dm = printer._DEVMODE_CACHE.get(pname)
                        self.assertEqual(bytes(cur_dm.DriverData), base_extra)
                    finally:
                        win32print.ClosePrinter(h)
            finally:
                with printer._CACHE_LOCK:
                    printer._DEVMODE_CACHE.pop(pname, None)
                    printer._APP_OVERRIDES_CACHE.pop(pname, None)
                    printer._SETTINGS_CACHE.pop(pname, None)

    def test_18_print_copies_collate_duplex_and_gdi_spool(self):
        import win32con

        # 1) Pure sequence ordering + collate + duplex odd-page padding
        self.assertEqual(printer._build_print_page_sequence(1, 10, True, False), [0] * 10)
        self.assertEqual(printer._build_print_page_sequence(1, 10, False, False), [0] * 10)
        self.assertEqual(printer._build_print_page_sequence(3, 4, True, False), [0, 1, 2] * 4)
        self.assertEqual(printer._build_print_page_sequence(3, 4, False, False), [0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2])
        self.assertEqual(printer._build_print_page_sequence(3, 3, True, True), [0, 1, 2, None, 0, 1, 2, None, 0, 1, 2])
        self.assertEqual(printer._build_print_page_sequence(2, 3, True, True), [0, 1, 0, 1, 0, 1])
        self.assertEqual(printer._build_print_page_sequence(4, 2, False, True), [0, 1, 0, 1, 2, 3, 2, 3])
        self.assertEqual(printer._build_print_page_sequence(3, 2, False, True), [0, 1, 0, 1, 2, None, 2])

        # 2) Mocked GDI spooling test on real installed printer DEVMODE (0 physical pages printed!)
        plist = printer.list_printers()["printers"]
        target = next((p["name"] for p in plist if "canon ipr" in p["name"].lower()), None)
        if not target:
            target = next((p["name"] for p in plist if "microsoft print to pdf" in p["name"].lower()), plist[0]["name"])
        duplex_target = next((p["name"] for p in plist if "1 ricoh" in p["name"].lower()), None)

        created_dcs = []
        spool_dcs = []
        dib_draws = []
        dib_inits = [0]

        class _FakeHDC:
            def __init__(self, handle, dm_passed):
                self.handle = handle
                self.dm_passed = dm_passed
                self.dm_copies_at_createdc = int(getattr(dm_passed, "Copies", -1)) if dm_passed is not None else None
                self.start_doc_calls = []
                self.start_page_calls = 0
                self.end_page_calls = 0
                self.end_doc_calls = 0
                self.deleted = False

            def GetDeviceCaps(self, idx):
                caps = {
                    win32con.HORZRES: 2480,
                    win32con.VERTRES: 3508,
                    win32con.PHYSICALWIDTH: 2480,
                    win32con.PHYSICALHEIGHT: 3508,
                    win32con.PHYSICALOFFSETX: 0,
                    win32con.PHYSICALOFFSETY: 0,
                    win32con.LOGPIXELSX: 300,
                    win32con.LOGPIXELSY: 300,
                }
                return caps.get(idx, 0)

            def StartDoc(self, title):
                self.start_doc_calls.append(title)
                spool_dcs.append(self)

            def StartPage(self):
                self.start_page_calls += 1

            def GetHandleOutput(self):
                return self.handle

            def EndPage(self):
                self.end_page_calls += 1

            def EndDoc(self):
                self.end_doc_calls += 1

            def DeleteDC(self):
                self.deleted = True

        class _FakeDib:
            def __init__(self, img):
                dib_inits[0] += 1
                self.size = img.size

            def draw(self, handle, rect):
                dib_draws.append((handle, rect))

        handle_seq = [1000]
        handle_map = {}

        def _fake_create_dc(_driver, _pname, dm_passed):
            handle_seq[0] += 1
            h = handle_seq[0]
            dc_obj = _FakeHDC(h, dm_passed)
            handle_map[h] = dc_obj
            created_dcs.append(dc_obj)
            return h

        def _fake_create_dc_from_handle(h):
            return handle_map[h]

        with tempfile.TemporaryDirectory() as td:
            temp_prefs = os.path.join(td, "print_prefs.json")
            with mock.patch.object(printer, "_PRINT_PREFS_FILE", temp_prefs):
                with printer._CACHE_LOCK:
                    printer._PRINT_PREFS_LOADED_PATH = None
                    printer._PRINT_PREFS_DATA = {"last_printer": "", "last_print_cfg": {}, "printers": {}}
                    for pclear in {target, duplex_target} - {None}:
                        printer._DEVMODE_CACHE.pop(pclear, None)
                        printer._APP_OVERRIDES_CACHE.pop(pclear, None)
                        printer._SETTINGS_CACHE.pop(pclear, None)

                try:
                    pdf_1p = make_sample_pdf([(21.0 * PT_PER_CM, 29.7 * PT_PER_CM)], labels=["COPY_TEST_1"])
                    pdf_3p = make_sample_pdf([(21.0 * PT_PER_CM, 29.7 * PT_PER_CM)] * 3, labels=["P1", "P2", "P3"])

                    with (
                        mock.patch("engine.printer.win32gui.CreateDC", side_effect=_fake_create_dc),
                        mock.patch("engine.printer.win32ui.CreateDCFromHandle", side_effect=_fake_create_dc_from_handle),
                        mock.patch("engine.printer.win32gui.DeleteDC", side_effect=lambda _h: None),
                        mock.patch("engine.printer.ImageWin.Dib", side_effect=lambda img: _FakeDib(img)),
                    ):
                        # Case A: 1 page x 10 copies (reproduces Canon ignoring dm.Copies -> must emit 10 pages, dm_job.Copies == 1)
                        res_10 = printer.print_pdf_to_windows_printer(
                            pdf_1p,
                            {
                                "printer": target,
                                "copies": 10,
                                "collate": True,
                                "paper_id": 9,
                                "paper_w_mm": 210.0,
                                "paper_h_mm": 297.0,
                                "dirty_fields": ["copies"],
                            },
                        )
                        self.assertTrue(res_10["ok"])
                        self.assertEqual(res_10["copies"], 10)
                        self.assertEqual(res_10["sheet_count"], 1)
                        self.assertEqual(res_10["jobs_count"], 1)
                        self.assertFalse(res_10["split_per_copy_jobs"])
                        self.assertEqual(res_10["total_printed_pages"], 10)
                        self.assertEqual(len(spool_dcs), 1)
                        sp1 = spool_dcs[-1]
                        self.assertIn(sp1.dm_copies_at_createdc, (1, 10))
                        self.assertEqual(sp1.start_page_calls, 1 if sp1.dm_copies_at_createdc == 10 else 10)
                        self.assertEqual(sp1.end_page_calls, sp1.start_page_calls)
                        self.assertEqual(sp1.end_doc_calls, 1)
                        self.assertTrue(sp1.deleted)
                        self.assertEqual(len(dib_draws), sp1.start_page_calls)
                        self.assertEqual(dib_inits[0], 1)
                        # After printing finishes, copies must automatically reset to 1 for the next print
                        self.assertEqual(printer._DEVMODE_CACHE[target].Copies, 1)
                        self.assertEqual(printer._SETTINGS_CACHE[target]["copies"], 1)
                        self.assertEqual(res_10["settings"]["copies"], 1)
                        self.assertNotIn("copies", res_10["last_print_cfg"])

                        # Case B: from_driver_properties=True with freshly synced driver copies (10) prints 10 in 1 job, then resets back to 1
                        printer.sync_printer_settings(target, {"copies": 10, "changed_fields": ["copies"]})
                        dib_draws.clear()
                        dib_inits[0] = 0
                        res_drv = printer.print_pdf_to_windows_printer(
                            pdf_1p,
                            {
                                "printer": target,
                                "copies": 1,
                                "from_driver_properties": True,
                                "dirty_fields": [],
                            },
                        )
                        self.assertEqual(res_drv["copies"], 10)
                        self.assertEqual(res_drv["jobs_count"], 1)
                        self.assertEqual(res_drv["total_printed_pages"], 10)
                        sp2 = spool_dcs[-1]
                        self.assertIn(sp2.dm_copies_at_createdc, (1, 10))
                        self.assertEqual(sp2.start_page_calls, 1 if sp2.dm_copies_at_createdc == 10 else 10)
                        self.assertEqual(len(dib_draws), sp2.start_page_calls)
                        self.assertEqual(dib_inits[0], 1)
                        self.assertEqual(printer._DEVMODE_CACHE[target].Copies, 1)
                        self.assertEqual(printer._SETTINGS_CACHE[target]["copies"], 1)

                        # Case C: Multi-page collated duplex (3 pages x 3 copies) -> 1 SINGLE GDI print job with hardware Copies=3!
                        if duplex_target:
                            spool_dcs.clear()
                            dib_draws.clear()
                            dib_inits[0] = 0
                            res_dup = printer.print_pdf_to_windows_printer(
                                pdf_3p,
                                {
                                    "printer": duplex_target,
                                    "copies": 3,
                                    "collate": True,
                                    "duplex": "long_edge",
                                    "paper_id": 9,
                                    "paper_w_mm": 210.0,
                                    "paper_h_mm": 297.0,
                                    "dirty_fields": ["copies", "duplex"],
                                },
                            )
                            self.assertEqual(res_dup["copies"], 3)
                            self.assertEqual(res_dup["sheet_count"], 3)
                            self.assertEqual(res_dup["jobs_count"], 1)
                            self.assertFalse(res_dup["split_per_copy_jobs"])
                            self.assertEqual(res_dup["total_printed_pages"], 9)
                            self.assertEqual(len(spool_dcs), 1, "Must emit 1 single StartDoc/EndDoc job with hardware Copies=3")
                            sp = spool_dcs[0]
                            self.assertEqual(sp.dm_copies_at_createdc, 3)
                            self.assertEqual(sp.start_page_calls, 3)
                            self.assertEqual(sp.end_page_calls, 3)
                            self.assertEqual(sp.end_doc_calls, 1)
                            self.assertTrue(sp.deleted)
                            self.assertEqual(len(dib_draws), 3)
                            self.assertEqual(dib_inits[0], 3)
                            self.assertEqual(printer._DEVMODE_CACHE[duplex_target].Copies, 1)
                            self.assertEqual(printer._SETTINGS_CACHE[duplex_target]["copies"], 1)

                        # Case D: Exact user scenario — 3-page PDF x 7 copies on Ricoh -> 1 SINGLE print job with dm.Copies=7!
                        ricoh_8310 = next((p["name"] for p in plist if "8310s" in p["name"].lower()), duplex_target or target)
                        if ricoh_8310:
                            spool_dcs.clear()
                            dib_draws.clear()
                            dib_inits[0] = 0
                            res_staple = printer.print_pdf_to_windows_printer(
                                pdf_3p,
                                {
                                    "printer": ricoh_8310,
                                    "copies": 7,
                                    "collate": True,
                                    "from_driver_properties": True,
                                    "dirty_fields": ["copies"],
                                    "paper_id": 9,
                                    "paper_w_mm": 210.0,
                                    "paper_h_mm": 297.0,
                                    "job_name": "contract_3p.pdf",
                                },
                            )
                            self.assertTrue(res_staple["ok"])
                            self.assertTrue(res_staple["collate"])
                            self.assertFalse(res_staple["split_per_copy_jobs"])
                            self.assertEqual(res_staple["jobs_count"], 1)
                            self.assertEqual(res_staple["total_printed_pages"], 21)
                            self.assertEqual(len(spool_dcs), 1, "3 pages x 7 copies must emit 1 single print job with Copies=7")
                            sp = spool_dcs[0]
                            self.assertEqual(sp.dm_copies_at_createdc, 7)
                            self.assertEqual(sp.start_page_calls, 3)
                            self.assertEqual(sp.end_doc_calls, 1)
                            self.assertTrue(sp.deleted)
                            self.assertEqual(dib_inits[0], 3)

                        # Case E: Explicit collate=False stays single job with hardware Copies=3 (or 9 pages on virtual printer)
                        spool_dcs.clear()
                        dib_draws.clear()
                        dib_inits[0] = 0
                        res_uncol = printer.print_pdf_to_windows_printer(
                            pdf_3p,
                            {
                                "printer": target,
                                "copies": 3,
                                "collate": False,
                                "dirty_fields": ["copies", "collate"],
                                "paper_id": 9,
                                "paper_w_mm": 210.0,
                                "paper_h_mm": 297.0,
                            },
                        )
                        self.assertFalse(res_uncol["collate"])
                        self.assertFalse(res_uncol["split_per_copy_jobs"])
                        self.assertEqual(res_uncol["jobs_count"], 1)
                        self.assertEqual(res_uncol["total_printed_pages"], 9)
                        self.assertEqual(len(spool_dcs), 1)
                        self.assertEqual(spool_dcs[0].start_page_calls, 3 if spool_dcs[0].dm_copies_at_createdc == 3 else 9)
                        # After printing finishes, collate must reset back to True for the next print!
                        self.assertTrue(res_uncol["settings"]["collate"])
                        self.assertNotIn("collate", res_uncol["last_print_cfg"])
                finally:
                    with printer._CACHE_LOCK:
                        printer._PRINT_PREFS_LOADED_PATH = None
                        printer._PRINT_PREFS_DATA = {"last_printer": "", "last_print_cfg": {}, "printers": {}}
                        for pclear in {target, duplex_target} - {None}:
                            printer._DEVMODE_CACHE.pop(pclear, None)
                            printer._APP_OVERRIDES_CACHE.pop(pclear, None)
                            printer._SETTINGS_CACHE.pop(pclear, None)

    def test_19_persistent_last_printer_and_settings_across_restart(self):
        import json
        import win32con

        plist_res = printer.list_printers()
        printers = plist_res["printers"]
        def_name = plist_res.get("default_printer") or ""
        non_def = next((p["name"] for p in printers if p["name"] != def_name and "onenote" not in p["name"].lower()), None)
        target = next((p["name"] for p in printers if "canon ipr" in p["name"].lower()), None) or non_def or printers[0]["name"]

        class _FakeHDC:
            def __init__(self, handle):
                self.handle = handle

            def GetDeviceCaps(self, idx):
                caps = {
                    win32con.HORZRES: 3900,
                    win32con.VERTRES: 5752,
                    win32con.PHYSICALWIDTH: 3900,
                    win32con.PHYSICALHEIGHT: 5752,
                    win32con.PHYSICALOFFSETX: 0,
                    win32con.PHYSICALOFFSETY: 0,
                    win32con.LOGPIXELSX: 300,
                    win32con.LOGPIXELSY: 300,
                }
                return caps.get(idx, 0)

            def StartDoc(self, _title):
                pass

            def StartPage(self):
                pass

            def GetHandleOutput(self):
                return self.handle

            def EndPage(self):
                pass

            def EndDoc(self):
                pass

            def DeleteDC(self):
                pass

        class _FakeDib:
            def __init__(self, _img):
                pass

            def draw(self, _h, _r):
                pass

        pdf_doc = make_sample_pdf([(14.8 * PT_PER_CM, 21.0 * PT_PER_CM)] * 4, labels=["B1", "B2", "B3", "B4"])

        with tempfile.TemporaryDirectory() as td:
            prefs_path = os.path.join(td, "print_prefs.json")
            with mock.patch.object(printer, "_PRINT_PREFS_FILE", prefs_path):
                try:
                    with printer._CACHE_LOCK:
                        printer._PRINT_PREFS_LOADED_PATH = None
                        printer._PRINT_PREFS_DATA = {"last_printer": "", "last_print_cfg": {}, "printers": {}}
                        printer._DEVMODE_CACHE.pop(target, None)
                        printer._APP_OVERRIDES_CACHE.pop(target, None)
                        printer._SETTINGS_CACHE.pop(target, None)

                    with (
                        mock.patch("engine.printer.win32gui.CreateDC", return_value=7777),
                        mock.patch("engine.printer.win32ui.CreateDCFromHandle", side_effect=lambda h: _FakeHDC(h)),
                        mock.patch("engine.printer.win32gui.DeleteDC", side_effect=lambda _h: None),
                        mock.patch("engine.printer.ImageWin.Dib", side_effect=lambda img: _FakeDib(img)),
                    ):
                        res_p = printer.print_pdf_to_windows_printer(
                            pdf_doc,
                            {
                                "printer": target,
                                "copies": 7,
                                "collate": False,
                                "grayscale": False,
                                "handling_mode": "booklet",
                                "booklet_binding": "ltr",
                                "booklet_copies_per_sheet": 2,
                                "orientation": "landscape",
                                "paper_id": 0,
                                "paper_w_mm": 330.0,
                                "paper_h_mm": 487.0,
                                "dirty_fields": ["copies", "collate", "orientation", "paper"],
                            },
                        )
                        self.assertTrue(res_p["ok"])
                        self.assertEqual(res_p["last_printer"], target)

                    # 1. Within the same running session (File 1 -> File 2), printer & sheet/booklet settings stay in memory
                    #    while copies/orientation/collate safely reset to 1 / auto / True, and NOTHING is written to disk.
                    self.assertFalse(os.path.isfile(prefs_path))
                    same_session = printer.list_printers(force_refresh=False)
                    self.assertEqual(same_session["last_printer"], target)
                    lcfg = same_session["last_print_cfg"]
                    self.assertNotIn("copies", lcfg)
                    self.assertNotIn("orientation", lcfg)
                    self.assertNotIn("collate", lcfg)
                    self.assertEqual(lcfg["handling_mode"], "booklet")
                    self.assertEqual(lcfg["booklet_binding"], "ltr")
                    self.assertEqual(lcfg["booklet_copies_per_sheet"], 2)
                    self.assertAlmostEqual(lcfg["paper_w_mm"], 330.0, delta=1.5)
                    self.assertAlmostEqual(lcfg["paper_h_mm"], 487.0, delta=1.5)

                    in_mem_s = printer.get_printer_settings(target)["settings"]
                    self.assertEqual(in_mem_s["copies"], 1)
                    self.assertEqual(in_mem_s["orientation"], "auto")
                    self.assertTrue(in_mem_s["collate"])
                    self.assertAlmostEqual(in_mem_s["paper_w_mm"], 330.0, delta=1.5)
                    self.assertAlmostEqual(in_mem_s["paper_h_mm"], 487.0, delta=1.5)

                    # 2. Closing all files (reset_session_print_settings) OR closing & reopening app resets everything to defaults
                    printer.reset_session_print_settings()
                    after_reset = printer.list_printers(force_refresh=True)
                    self.assertEqual(after_reset["last_printer"], "")
                    self.assertEqual(after_reset["last_print_cfg"], {})
                    self.assertNotIn(target, printer._DEVMODE_CACHE)
                    self.assertNotIn(target, printer._APP_OVERRIDES_CACHE)

                    # 3. Even if a legacy print_prefs.json existed on disk, a fresh app launch cleans & ignores it
                    with open(prefs_path, "w", encoding="utf-8") as f:
                        json.dump({"last_printer": target, "last_print_cfg": {"handling_mode": "booklet", "copies": 9}, "printers": {}}, f)
                    with printer._CACHE_LOCK:
                        printer._PRINTERS_CACHE = None
                        printer._PRINTERS_CACHE_TS = 0.0
                        printer._DEVMODE_CACHE.clear()
                        printer._APP_OVERRIDES_CACHE.clear()
                        printer._SETTINGS_CACHE.clear()
                        printer._PRINT_PREFS_LOADED_PATH = None
                        printer._PRINT_PREFS_DATA = {"last_printer": "", "last_print_cfg": {}, "printers": {}}
                    restarted_list = printer.list_printers(force_refresh=True)
                    self.assertEqual(restarted_list["last_printer"], "")
                    self.assertEqual(restarted_list["last_print_cfg"], {})
                    self.assertFalse(os.path.isfile(prefs_path))
                    fresh_settings = printer.get_printer_settings(target)["settings"]
                    self.assertEqual(fresh_settings["copies"], 1)
                    self.assertEqual(fresh_settings["orientation"], "auto")
                    self.assertTrue(fresh_settings["collate"])
                finally:
                    with printer._CACHE_LOCK:
                        printer._PRINTERS_CACHE = None
                        printer._PRINTERS_CACHE_TS = 0.0
                        printer._PRINT_PREFS_LOADED_PATH = None
                        printer._PRINT_PREFS_DATA = {"last_printer": "", "last_print_cfg": {}, "printers": {}}
                        printer._DEVMODE_CACHE.pop(target, None)
                        printer._APP_OVERRIDES_CACHE.pop(target, None)
                        printer._SETTINGS_CACHE.pop(target, None)

    def test_20_rotated_pdf_print_placement_and_auto_orientation_sync(self):
        import win32con
        import win32print
        from engine.units import get_page_visual_boxes

        # 1) All 16 combinations of PDF /Rotate (0/90/180/270) x TrimBox x offset CropBox
        for rot in (0, 90, 180, 270):
            for with_trim in (False, True):
                for with_crop_offset in (False, True):
                    d = pymupdf.open()
                    if rot in (90, 270):
                        pg = d.new_page(width=720, height=520)
                        cb = pymupdf.Rect(20, 10, 700, 500) if with_crop_offset else pymupdf.Rect(0, 0, 720, 520)
                        tb = pymupdf.Rect(40, 30, 680, 480) if with_trim else cb
                    else:
                        pg = d.new_page(width=520, height=720)
                        cb = pymupdf.Rect(10, 20, 500, 700) if with_crop_offset else pymupdf.Rect(0, 0, 520, 720)
                        tb = pymupdf.Rect(30, 40, 480, 680) if with_trim else cb
                    pg.draw_rect(tb, fill=(0.05, 0.05, 0.08))
                    pg.set_cropbox(cb)
                    if with_trim:
                        pg.set_trimbox(tb)
                    pg.set_rotation(rot)
                    vb = get_page_visual_boxes(pg)
                    v_cb = pg.cropbox * pg.rotation_matrix
                    tvis = pymupdf.Rect(vb["trim_vis"])
                    dm_rot = pg.derotation_matrix
                    red_vis = pymupdf.Rect(tvis.x0 + 20, tvis.y0 + 10, tvis.x1 - 20, tvis.y0 + 50)
                    red_raw = pymupdf.Rect(red_vis.x0 + v_cb.x0, red_vis.y0 + v_cb.y0, red_vis.x1 + v_cb.x0, red_vis.y1 + v_cb.y0) * dm_rot
                    green_vis = pymupdf.Rect(tvis.x0 + 10, tvis.y0 + 60, tvis.x0 + 50, tvis.y1 - 20)
                    green_raw = pymupdf.Rect(green_vis.x0 + v_cb.x0, green_vis.y0 + v_cb.y0, green_vis.x1 + v_cb.x0, green_vis.y1 + v_cb.y0) * dm_rot
                    pg.draw_rect(red_raw, fill=(0.95, 0.1, 0.1))
                    pg.draw_rect(green_raw, fill=(0.1, 0.9, 0.1))
                    pdf_bytes = d.tobytes()
                    d.close()

                    out_b, _meta = printer.prepare_print_pdf(
                        pdf_bytes,
                        {
                            "handling_mode": "size",
                            "size_submode": "actual",
                            "orientation": "auto",
                            "paper_w_mm": 210.0,
                            "paper_h_mm": 297.0,
                        },
                    )
                    with pymupdf.open(stream=out_b, filetype="pdf") as od:
                        op = od[0]
                        self.assertAlmostEqual(float(op.rect.width), 595.28, delta=2.0)
                        self.assertAlmostEqual(float(op.rect.height), 841.89, delta=2.0)
                        pix = op.get_pixmap(dpi=72)
                        dxs, dys, rxs, rys, gxs = [], [], [], [], []
                        for y in range(0, pix.height, 4):
                            for x in range(0, pix.width, 4):
                                r, g, bl = pix.pixel(x, y)[:3]
                                if r > 180 and g < 80 and bl < 80:
                                    rxs.append(x); rys.append(y)
                                elif g > 180 and r < 80 and bl < 80:
                                    gxs.append(x)
                                elif r < 60 and g < 60 and bl < 60:
                                    dxs.append(x); dys.append(y)
                        msg = f"rot={rot} trim={with_trim} crop={with_crop_offset}"
                        self.assertTrue(dxs and dys, msg)
                        left_m = min(dxs)
                        right_m = (pix.width - 1) - max(dxs)
                        top_m = min(dys)
                        bot_m = (pix.height - 1) - max(dys)
                        self.assertLessEqual(abs(left_m - right_m), 8, f"{msg}: L={left_m} R={right_m}")
                        self.assertLessEqual(abs(top_m - bot_m), 8, f"{msg}: T={top_m} B={bot_m}")
                        self.assertAlmostEqual(max(dxs) - min(dxs), tvis.width, delta=8, msg=msg)
                        self.assertAlmostEqual(max(dys) - min(dys), tvis.height, delta=8, msg=msg)
                        self.assertTrue(rys and max(rys) < (pix.height // 2), f"{msg}: red top failed {rys}")
                        self.assertTrue(gxs and max(gxs) < (pix.width // 2), f"{msg}: green left failed {gxs}")

        # 2) orientation='auto' syncs stale Landscape DEVMODE -> Portrait, and from_driver_properties protects Properties paper
        plist = printer.list_printers()["printers"]
        canon = next((p["name"] for p in plist if "canon ipr" in p["name"].lower()), None)
        target = canon or plist[0]["name"]
        spool_dms = []

        class _FakeHDC:
            def __init__(self, handle, dm_p):
                self.handle = handle
                self.dm_p = dm_p
            def GetDeviceCaps(self, idx):
                orient_cur = int(getattr(self.dm_p, "Orientation", 1) or 1) if self.dm_p is not None else 1
                w_px, h_px = (3508, 2480) if orient_cur == 2 else (2480, 3508)
                return {
                    win32con.HORZRES: w_px,
                    win32con.VERTRES: h_px,
                    win32con.PHYSICALWIDTH: w_px,
                    win32con.PHYSICALHEIGHT: h_px,
                    win32con.PHYSICALOFFSETX: 0,
                    win32con.PHYSICALOFFSETY: 0,
                    win32con.LOGPIXELSX: 300,
                    win32con.LOGPIXELSY: 300,
                }.get(idx, 0)
            def StartDoc(self, _t):
                spool_dms.append((
                    int(getattr(self.dm_p, "Orientation", 0) or 0),
                    int(getattr(self.dm_p, "PaperSize", 0) or 0),
                ))
            def StartPage(self): pass
            def GetHandleOutput(self): return self.handle
            def EndPage(self): pass
            def EndDoc(self): pass
            def DeleteDC(self): pass

        dc_map = {}
        dc_seq = [5000]
        def _fake_create_dc(_drv, _pn, dm_p):
            dc_seq[0] += 1
            h = dc_seq[0]
            dc_map[h] = _FakeHDC(h, dm_p)
            return h

        cover_pdf = make_sample_pdf([(17.0 * PT_PER_CM, 24.0 * PT_PER_CM)], labels=["COVER"])

        with tempfile.TemporaryDirectory() as td:
            prefs_path = os.path.join(td, "print_prefs.json")
            with mock.patch.object(printer, "_PRINT_PREFS_FILE", prefs_path):
                try:
                    with printer._CACHE_LOCK:
                        printer._PRINT_PREFS_LOADED_PATH = None
                        printer._PRINT_PREFS_DATA = {"last_printer": "", "last_print_cfg": {}, "printers": {}}
                        printer._DEVMODE_CACHE.pop(target, None)
                        printer._APP_OVERRIDES_CACHE.pop(target, None)
                        printer._SETTINGS_CACHE.pop(target, None)

                    # Seed stale Landscape DEVMODE in cache
                    printer.sync_printer_settings(target, {
                        "orientation": "landscape",
                        "paper_id": 9,
                        "paper_w_mm": 210.0,
                        "paper_h_mm": 297.0,
                        "changed_fields": ["orientation", "paper"],
                    })
                    self.assertEqual(printer._DEVMODE_CACHE[target].Orientation, win32con.DMORIENT_LANDSCAPE)

                    with (
                        mock.patch("engine.printer.win32gui.CreateDC", side_effect=_fake_create_dc),
                        mock.patch("engine.printer.win32ui.CreateDCFromHandle", side_effect=lambda h: dc_map[h]),
                        mock.patch("engine.printer.win32gui.DeleteDC", side_effect=lambda _h: None),
                        mock.patch("engine.printer.ImageWin.Dib.draw", side_effect=lambda *a, **kw: None),
                    ):
                        printer.print_pdf_to_windows_printer(cover_pdf, {
                            "printer": target,
                            "handling_mode": "size",
                            "size_submode": "actual",
                            "orientation": "auto",
                            "paper_id": 9,
                            "paper_w_mm": 210.0,
                            "paper_h_mm": 297.0,
                            "copies": 1,
                        })
                        self.assertEqual(spool_dms[-1][0], win32con.DMORIENT_PORTRAIT)

                        # Seed Canon A4R (id=145) directly into DEVMODE as if accepted from Canon Properties
                        if canon:
                            h = win32print.OpenPrinter(canon)
                            try:
                                dm_r = printer._clone_devmode_for_printer(h, canon, printer._DEVMODE_CACHE[canon])
                                dm_r.PaperSize = 145
                                dm_r.Orientation = win32con.DMORIENT_PORTRAIT
                                dm_r.Fields = (int(dm_r.Fields) & ~win32con.DM_FORMNAME) | win32con.DM_PAPERSIZE | win32con.DM_ORIENTATION
                                win32print.DocumentProperties(0, h, canon, dm_r, dm_r, win32con.DM_IN_BUFFER | win32con.DM_OUT_BUFFER)
                                printer._DEVMODE_CACHE[canon] = dm_r
                            finally:
                                win32print.ClosePrinter(h)
                            printer.print_pdf_to_windows_printer(cover_pdf, {
                                "printer": canon,
                                "handling_mode": "size",
                                "size_submode": "actual",
                                "orientation": "portrait",
                                "paper_id": 9,
                                "paper_w_mm": 210.0,
                                "paper_h_mm": 297.0,
                                "copies": 2,
                                "from_driver_properties": True,
                                "dirty_fields": ["copies"],
                            })
                            self.assertEqual(spool_dms[-1][1], 145)
                finally:
                    with printer._CACHE_LOCK:
                        printer._PRINT_PREFS_LOADED_PATH = None
                        printer._PRINT_PREFS_DATA = {"last_printer": "", "last_print_cfg": {}, "printers": {}}
                        printer._DEVMODE_CACHE.pop(target, None)
                        printer._APP_OVERRIDES_CACHE.pop(target, None)
                        printer._SETTINGS_CACHE.pop(target, None)

    def test_21_audit_validation_and_rotated_bleed(self):
        pdf_2p = make_sample_pdf([(14.0 * PT_PER_CM, 20.0 * PT_PER_CM)] * 2, labels=["P1", "P2"])
        pdf_1p = make_sample_pdf([(10.0 * PT_PER_CM, 15.0 * PT_PER_CM)], labels=["CARD"])

        # 1. insert_pages rejects invalid negative/zero custom dimensions
        with self.assertRaises(ValueError):
            pdf_ops.insert_pages(pdf_1p, {"insert_type": "blank", "size_mode": "custom_sheet", "sheet_w_pt": -100, "sheet_h_pt": 200})
        with self.assertRaises(ValueError):
            pdf_ops.insert_pages(pdf_1p, {"insert_type": "blank", "size_mode": "custom_sheet", "sheet_w_pt": 200, "sheet_h_pt": 0})

        # 2. Grid and Slides reject negative/zero explicit sheet dims
        with self.assertRaises(ValueError):
            pdf_ops.compute_grid_layout(pdf_1p, opts={"sheet_w_pt": 0, "sheet_h_pt": 300})
        with self.assertRaises(ValueError):
            pdf_ops.compute_slides_layout(pdf_1p, opts={"sheet_w_pt": -10, "sheet_h_pt": 300})

        # 3. page_tools reorder rejects duplicate page indices; rotate rejects non-90 angles
        with self.assertRaises(ValueError):
            pdf_ops.page_tools(pdf_2p, {"action": "reorder", "order": [1, 1]})
        with self.assertRaises(ValueError):
            pdf_ops.page_tools(pdf_1p, {"action": "rotate", "angle": "45"})
        rot_ok, _ = pdf_ops.page_tools(pdf_1p, {"action": "rotate", "angle": "-90"})
        with pymupdf.open(stream=rot_ok, filetype="pdf") as rd:
            self.assertEqual(int(rd[0].rotation), 270)

        # 4. compute_booklet_preview includes scale_exact and create_booklet builds cleanly
        bk_prev = pdf_ops.compute_booklet_preview(pdf_2p, {"reading_dir": "rtl", "size_mode": "a4_landscape"})
        self.assertIn("scale_exact", bk_prev)
        self.assertGreater(bk_prev["scale_exact"], 0.0)
        bk_docs, bk_meta = pdf_ops.create_booklet(pdf_2p, {"reading_dir": "rtl", "size_mode": "a4_landscape"})
        self.assertEqual(len(bk_docs), 1)
        self.assertAlmostEqual(bk_meta["scale_exact"] * 100.0, bk_meta["scale_pct"], delta=0.1)

        # 5. resize_and_place_on_page handles bleed_pt on fill + design_rotate 90 and 270
        for deg in (90, 180, 270):
            out_rp, _ = pdf_ops.resize_and_place_on_page(
                pdf_1p,
                {
                    "design_mode": "custom",
                    "fit_mode": "fill",
                    "design_w_pt": 300.0,
                    "design_h_pt": 300.0,
                    "design_rotate": deg,
                    "bleed_pt": 10.0,
                    "page_size_mode": "preset",
                    "page_w_pt": 595.0,
                    "page_h_pt": 842.0,
                },
            )
            with pymupdf.open(stream=out_rp, filetype="pdf") as od:
                self.assertEqual(len(od), 1)
                self.assertAlmostEqual(float(od[0].rect.width), 595.0, delta=1.0)
                self.assertAlmostEqual(float(od[0].rect.height), 842.0, delta=1.0)

    def test_22_fiery_ef_print_size_sheet_to_a4_and_reverse(self):
        from types import SimpleNamespace
        import win32con
        import win32print

        # 1. Pure DriverData parser checks
        plist = printer.list_printers().get("printers") or []
        canon = next((p["name"] for p in plist if "canon ipr" in p["name"].lower()), None)
        if canon:
            ef_a4 = printer._extract_fiery_ef_print_size(
                SimpleNamespace(DriverData=b"SMTJ\x00EFPrintSize\x00A4\x00EFMediaType\x00Labels\x00"),
                canon,
            )
            self.assertIsNotNone(ef_a4)
            self.assertIn(ef_a4[0], (9, 145))
            self.assertAlmostEqual(ef_a4[1], 210.0, delta=0.5)
            self.assertAlmostEqual(ef_a4[2], 297.0, delta=0.5)

            ef_a4r = printer._extract_fiery_ef_print_size(
                SimpleNamespace(DriverData=b"SMTJ\x00EFPrintSize\x00A4R\x00"),
                canon,
            )
            self.assertIsNotNone(ef_a4r)
            self.assertIn(ef_a4r[0], (9, 145))
            self.assertAlmostEqual(ef_a4r[1], 210.0, delta=0.5)
            self.assertAlmostEqual(ef_a4r[2], 297.0, delta=0.5)

            ef_sra3 = printer._extract_fiery_ef_print_size(
                SimpleNamespace(DriverData=b"SMTJ\x00EFPrintSize\x00SRA3\x00"),
                canon,
            )
            self.assertIsNotNone(ef_sra3)
            self.assertEqual(ef_sra3[0], 149)
            self.assertAlmostEqual(ef_sra3[1], 320.0, delta=1.0)
            self.assertAlmostEqual(ef_sra3[2], 450.0, delta=1.0)

        self.assertIsNone(
            printer._extract_fiery_ef_print_size(
                SimpleNamespace(DriverData=b"SMTJ\x00EFPrintSize\x00SameAsPageSize\x00"),
                canon or "",
            )
        )
        self.assertIsNone(
            printer._extract_fiery_ef_print_size(
                SimpleNamespace(DriverData=b"SMTJ\x00EFPrintSize\x00CustomPageSize\x00"),
                canon or "",
            )
        )
        self.assertIsNone(
            printer._extract_fiery_ef_print_size(SimpleNamespace(DriverData=b"RICOH_PCL6_DATA"), "")
        )

        # 2. Full open_printer_properties delta round-trip (Sheet->A4 via EFPrintSize, A4->Sheet via DocSize, Sheet->SRA3)
        if not canon:
            return

        class _FakeDm:
            def __init__(self, pid=32767, pw=3298, pl=4864, fname="PostScript Custom Page Size", drv=b""):
                self.DriverVersion = 1536
                self.DriverExtra = len(drv)
                self.Fields = (
                    win32con.DM_PAPERSIZE
                    | win32con.DM_PAPERWIDTH
                    | win32con.DM_PAPERLENGTH
                    | win32con.DM_ORIENTATION
                    | win32con.DM_COPIES
                    | win32con.DM_COLLATE
                    | win32con.DM_COLOR
                    | win32con.DM_DUPLEX
                )
                self.Copies = 1
                self.Collate = win32con.DMCOLLATE_TRUE
                self.Color = win32con.DMCOLOR_COLOR
                self.Duplex = win32con.DMDUP_SIMPLEX
                self.Orientation = win32con.DMORIENT_PORTRAIT
                self.PaperSize = pid
                self.PaperWidth = pw
                self.PaperLength = pl
                self.FormName = fname
                self.DriverData = drv

            def copy(self):
                c = _FakeDm(self.PaperSize, self.PaperWidth, self.PaperLength, self.FormName, bytes(self.DriverData))
                c.Fields = self.Fields
                c.Copies = self.Copies
                c.Collate = self.Collate
                c.Color = self.Color
                c.Duplex = self.Duplex
                c.Orientation = self.Orientation
                return c

        def _fake_phys_mm(_pname, dm_obj):
            pid = int(getattr(dm_obj, "PaperSize", 0) or 0)
            if pid == 9:
                return (209.9, 297.1)
            if pid == 149:
                return (319.9, 449.7)
            if pid == 32767 and int(getattr(dm_obj, "PaperWidth", 0) or 0) >= 3200:
                return (329.8, 486.4)
            return (210.0, 297.0)

        def _fake_clone(_h, _pn, src_dm):
            return src_dm.copy() if isinstance(src_dm, _FakeDm) else _FakeDm()

        with tempfile.TemporaryDirectory() as td:
            prefs_path = os.path.join(td, "print_prefs.json")
            with mock.patch.object(printer, "_PRINT_PREFS_FILE", prefs_path):
                try:
                    with printer._CACHE_LOCK:
                        printer._PRINT_PREFS_LOADED_PATH = None
                        printer._PRINT_PREFS_DATA = {"last_printer": "", "last_print_cfg": {}, "printers": {}}
                        printer._DEVMODE_CACHE.pop(canon, None)
                        printer._APP_OVERRIDES_CACHE.pop(canon, None)
                        printer._SETTINGS_CACHE.pop(canon, None)

                    dm_sheet = _FakeDm(
                        pid=32767,
                        pw=3298,
                        pl=4864,
                        fname="PostScript Custom Page Size",
                        drv=b"SMTJ\x00EFPrintSize\x00SameAsPageSize\x00PageSize\x00CustomPageSize\x00",
                    )
                    sheet_settings = {
                        "copies": 1, "collate": True, "grayscale": False, "orientation": "auto", "duplex": "simplex",
                        "paper_size_id": 0, "paper_w_mm": 329.8, "paper_h_mm": 486.4, "form_name": "شيت ديجيتال",
                    }
                    with printer._CACHE_LOCK:
                        printer._DEVMODE_CACHE[canon] = dm_sheet
                        printer._SETTINGS_CACHE[canon] = dict(sheet_settings)
                    printer._persist_printer_state(
                        canon,
                        dm_sheet,
                        sheet_settings,
                        app_overrides={},
                        ui_cfg={
                            "printer": canon,
                            "handling_mode": "size",
                            "paper_id": 0,
                            "paper_w_mm": 329.8,
                            "paper_h_mm": 486.4,
                        },
                        set_as_last=True,
                    )

                    prompt_action = {"mode": "sheet_to_a4"}

                    def _fake_doc_props(_hwnd, _h, _pn, dm_out, dm_in, flags):
                        if flags & win32con.DM_IN_PROMPT:
                            mode = prompt_action["mode"]
                            if mode == "sheet_to_a4":
                                # Fiery sets EFPrintSize=A4 + Labels in DriverData while leaving PaperSize=32767 (Sheet)!
                                dm_out.DriverData = b"SMTJ\x00EFPrintSize\x00A4\x00EFMediaType\x00Labels\x00PageSize\x00CustomPageSize\x00IIFE\x00A4Labels_Multi\x00"
                                dm_out.DriverExtra = len(dm_out.DriverData)
                                return win32con.IDOK
                            if mode == "a4_to_sheet_docsize":
                                # User switches Document Size back to Sheet while EFPrintSize stays A4
                                dm_out.PaperSize = 32767
                                dm_out.PaperWidth = 3298
                                dm_out.PaperLength = 4864
                                dm_out.FormName = "PostScript Custom Page Size"
                                dm_out.Fields = (
                                    (int(dm_out.Fields) & ~win32con.DM_FORMNAME)
                                    | win32con.DM_PAPERSIZE
                                    | win32con.DM_PAPERWIDTH
                                    | win32con.DM_PAPERLENGTH
                                )
                                return win32con.IDOK
                            if mode == "sheet_to_sra3":
                                dm_out.DriverData = b"SMTJ\x00EFPrintSize\x00SRA3\x00PageSize\x00CustomPageSize\x00"
                                dm_out.DriverExtra = len(dm_out.DriverData)
                                return win32con.IDOK
                            return win32con.IDCANCEL
                        # Validation pass DM_IN_BUFFER | DM_OUT_BUFFER
                        if dm_out.PaperSize in (9, 145):
                            dm_out.PaperWidth = 2100
                            dm_out.PaperLength = 2970
                            dm_out.FormName = "A4"
                        elif dm_out.PaperSize == 149:
                            dm_out.PaperWidth = 3199
                            dm_out.PaperLength = 4497
                            dm_out.FormName = "SRA3"
                        return win32con.IDOK

                    with (
                        mock.patch("engine.printer._clone_devmode_for_printer", side_effect=_fake_clone),
                        mock.patch("engine.printer._query_devmode_physical_mm", side_effect=_fake_phys_mm),
                        mock.patch("engine.printer.win32print.DocumentProperties", side_effect=_fake_doc_props),
                    ):
                        # Direction A: Sheet -> A4 via Fiery Media / Paper Catalog (EFPrintSize=A4)
                        prompt_action["mode"] = "sheet_to_a4"
                        res_a4 = printer.open_printer_properties(canon, None)
                        self.assertTrue(res_a4["accepted"])
                        self.assertIn(res_a4["settings"]["paper_size_id"], (9, 145))
                        self.assertAlmostEqual(res_a4["settings"]["paper_w_mm"], 210.0, delta=0.5)
                        self.assertAlmostEqual(res_a4["settings"]["paper_h_mm"], 297.0, delta=0.5)
                        dm_after_a4 = printer._DEVMODE_CACHE[canon]
                        self.assertIn(int(dm_after_a4.PaperSize), (9, 145))
                        self.assertIn(b"EFMediaType\x00Labels\x00", bytes(dm_after_a4.DriverData))
                        self.assertIn(b"A4Labels_Multi", bytes(dm_after_a4.DriverData))
                        self.assertIn(res_a4["last_print_cfg"]["paper_id"], (9, 145))
                        self.assertAlmostEqual(res_a4["last_print_cfg"]["paper_w_mm"], 210.0, delta=0.5)
                        self.assertAlmostEqual(res_a4["last_print_cfg"]["paper_h_mm"], 297.0, delta=0.5)

                        # Direction B: A4 -> Sheet via Fiery Document Size while EFPrintSize stayed A4 (must NOT revert!)
                        prompt_action["mode"] = "a4_to_sheet_docsize"
                        res_sh = printer.open_printer_properties(canon, None)
                        self.assertTrue(res_sh["accepted"])
                        self.assertAlmostEqual(res_sh["settings"]["paper_w_mm"], 329.8, delta=1.0)
                        self.assertAlmostEqual(res_sh["settings"]["paper_h_mm"], 486.4, delta=1.0)
                        self.assertAlmostEqual(res_sh["last_print_cfg"]["paper_w_mm"], 329.8, delta=1.0)

                        # Direction C: Sheet -> SRA3 via Fiery EFPrintSize=SRA3
                        prompt_action["mode"] = "sheet_to_sra3"
                        res_sra3 = printer.open_printer_properties(canon, None)
                        self.assertTrue(res_sra3["accepted"])
                        self.assertEqual(res_sra3["settings"]["paper_size_id"], 149)
                        self.assertAlmostEqual(res_sra3["settings"]["paper_w_mm"], 320.0, delta=1.0)
                        self.assertAlmostEqual(res_sra3["settings"]["paper_h_mm"], 450.0, delta=1.0)

                    # 3. Live read-only Canon driver check: PaperSize=32767 (Sheet) -> PaperSize=9 (A4) updates CreateDC cleanly
                    h = win32print.OpenPrinter(canon)
                    try:
                        base_dm = win32print.GetPrinter(h, 2)["pDevMode"]
                        live_dm = printer._clone_devmode_for_printer(h, canon, base_dm)
                        live_dm.PaperSize = 32767
                        live_dm.PaperWidth = 3300
                        live_dm.PaperLength = 4870
                        live_dm.Fields = (
                            (int(live_dm.Fields) & ~win32con.DM_FORMNAME)
                            | win32con.DM_PAPERSIZE
                            | win32con.DM_PAPERWIDTH
                            | win32con.DM_PAPERLENGTH
                        )
                        win32print.DocumentProperties(0, h, canon, live_dm, live_dm, win32con.DM_IN_BUFFER | win32con.DM_OUT_BUFFER)
                        dc_sheet = printer._query_devmode_physical_mm(canon, live_dm)
                        self.assertIsNotNone(dc_sheet)
                        self.assertAlmostEqual(min(dc_sheet), 330.0, delta=1.0)
                        self.assertAlmostEqual(max(dc_sheet), 487.0, delta=1.0)

                        printer._apply_cfg_to_devmode(live_dm, {"paper_id": 9, "paper_w_mm": 210.0, "paper_h_mm": 297.0}, changed_keys={"paper"}, printer_name=canon)
                        win32print.DocumentProperties(0, h, canon, live_dm, live_dm, win32con.DM_IN_BUFFER | win32con.DM_OUT_BUFFER)
                        self.assertEqual(int(live_dm.PaperSize), 9)
                        dc_a4 = printer._query_devmode_physical_mm(canon, live_dm)
                        self.assertIsNotNone(dc_a4)
                        self.assertAlmostEqual(min(dc_a4), 210.0, delta=1.0)
                        self.assertAlmostEqual(max(dc_a4), 297.0, delta=1.0)
                    finally:
                        win32print.ClosePrinter(h)
                finally:
                    with printer._CACHE_LOCK:
                        printer._PRINT_PREFS_LOADED_PATH = None
                        printer._PRINT_PREFS_DATA = {"last_printer": "", "last_print_cfg": {}, "printers": {}}
                        printer._DEVMODE_CACHE.pop(canon, None)
                        printer._APP_OVERRIDES_CACHE.pop(canon, None)
                        printer._SETTINGS_CACHE.pop(canon, None)

    def test_23_fiery_sheet_duplex_two_way_sync(self):
        """Canon Fiery Sheet (330x487mm / SRA3) must sync 1-sided / 2-sided both ways via DocumentEFDuplex."""
        import win32print
        from engine import printer

        plist = printer.list_printers()["printers"]
        canon = next((p["name"] for p in plist if "canon ipr" in p["name"].lower()), None)
        if not canon:
            self.skipTest("Canon Fiery printer not installed on this machine")

        with tempfile.TemporaryDirectory() as td:
            tmp_prefs = os.path.join(td, "fiery_duplex_prefs.json")
            with mock.patch.object(printer, "_PRINT_PREFS_FILE", tmp_prefs):
                with printer._CACHE_LOCK:
                    printer._PRINT_PREFS_LOADED_PATH = None
                    printer._PRINT_PREFS_DATA = {"last_printer": "", "last_print_cfg": {}, "printers": {}}
                    printer._DEVMODE_CACHE.pop(canon, None)
                    printer._APP_OVERRIDES_CACHE.pop(canon, None)
                    printer._SETTINGS_CACHE.pop(canon, None)
                try:
                    # 1. Switch to custom Sheet 330x487mm and toggle simplex -> long_edge -> short_edge -> simplex
                    printer.sync_printer_settings(canon, {
                        "paper_id": 0, "paper_w_mm": 330.0, "paper_h_mm": 487.0,
                        "duplex": "simplex", "changed_fields": ["paper", "duplex"],
                    })
                    for mode, expected_ascii in (
                        ("simplex", b"EFDuplex\x00False\x00"),
                        ("long_edge", b"EFDuplex\x00LongEdge\x00"),
                        ("short_edge", b"EFDuplex\x00ShortEdge\x00"),
                        ("simplex", b"EFDuplex\x00False\x00"),
                    ):
                        res = printer.sync_printer_settings(canon, {"duplex": mode, "changed_fields": ["duplex"]})
                        self.assertEqual(res["settings"]["duplex"], mode)
                        dm = printer._DEVMODE_CACHE[canon]
                        # Verify private Fiery DriverData carries both binary PrintTicket and ASCII Job Properties value
                        self.assertEqual(printer._read_fiery_duplex(dm, canon), mode)
                        self.assertIn(expected_ascii, bytes(dm.DriverData))
                        # Verify driver -> app extraction without app overrides agrees and preserves Sheet 330x487mm
                        ext = printer._extract_devmode_settings(dm, canon, "", query_dc=True)
                        self.assertEqual(ext["duplex"], mode)
                        self.assertAlmostEqual(ext["paper_w_mm"], 330.0, delta=1.0)
                        self.assertAlmostEqual(ext["paper_h_mm"], 487.0, delta=1.0)

                    # 2. Snapshot serialize -> restore must preserve Fiery DocumentEFDuplex & Sheet size
                    printer.sync_printer_settings(canon, {"duplex": "long_edge", "changed_fields": ["duplex"]})
                    snap = printer._serialize_devmode_snapshot(printer._DEVMODE_CACHE[canon])
                    h = win32print.OpenPrinter(canon)
                    try:
                        base_dm = win32print.GetPrinter(h, 2)["pDevMode"]
                        restored = printer._restore_devmode_from_snapshot(h, canon, base_dm, snap)
                    finally:
                        win32print.ClosePrinter(h)
                    ext_r = printer._extract_devmode_settings(restored, canon, "", query_dc=True)
                    self.assertEqual(ext_r["duplex"], "long_edge")
                    self.assertIn(b"EFDuplex\x00LongEdge\x00", bytes(restored.DriverData))
                    self.assertAlmostEqual(ext_r["paper_w_mm"], 330.0, delta=1.0)
                    self.assertAlmostEqual(ext_r["paper_h_mm"], 487.0, delta=1.0)
                finally:
                    with printer._CACHE_LOCK:
                        printer._PRINT_PREFS_LOADED_PATH = None
                        printer._PRINT_PREFS_DATA = {"last_printer": "", "last_print_cfg": {}, "printers": {}}
                        printer._DEVMODE_CACHE.pop(canon, None)
                        printer._APP_OVERRIDES_CACHE.pop(canon, None)
                        printer._SETTINGS_CACHE.pop(canon, None)

    def test_24_image_drag_drop_open_and_insert_into_pdf(self):
        """Images can open directly as a new PDF (when closed) OR insert as pages into an open PDF with Undo."""
        import io
        import json
        import threading
        from urllib.parse import quote
        from urllib.request import Request, urlopen
        from PIL import Image, ImageDraw
        from server import create_server

        # Create sample PNG (RGBA with transparency) + JPEG
        im_png = Image.new("RGBA", (800, 600), (20, 120, 220, 200))
        ImageDraw.Draw(im_png).rectangle((80, 80, 720, 520), fill=(240, 200, 40, 255))
        buf_png = io.BytesIO()
        im_png.save(buf_png, format="PNG")
        png_bytes = buf_png.getvalue()

        im_jpg = Image.new("RGB", (600, 900), (180, 60, 60))
        buf_jpg = io.BytesIO()
        im_jpg.save(buf_jpg, format="JPEG", quality=92)
        jpg_bytes = buf_jpg.getvalue()

        srv = create_server("127.0.0.1", 0)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        base = f"http://127.0.0.1:{port}"
        try:
            def _post(path, raw, fname):
                req = Request(base + path, data=raw, method="POST", headers={"X-Filename": quote(fname)})
                with urlopen(req, timeout=10) as r:
                    return json.loads(r.read().decode("utf-8"))

            # 1. Closed app: drop PNG directly via /api/docs/upload -> opens as 1-page PDF
            r_open = _post("/api/docs/upload", png_bytes, "poster.png")
            self.assertTrue(r_open["ok"])
            self.assertEqual(r_open["doc"]["name"], "poster.pdf")
            self.assertEqual(r_open["doc"]["page_count"], 1)
            self.assertTrue(r_open["doc"]["dirty"])

            # 2. Open PDF: drop JPG into an open 2-page A4 PDF -> inserts as page 2 matching A4 size!
            a4_doc = pymupdf.open()
            a4_doc.new_page(width=595.28, height=841.89)
            a4_doc.new_page(width=595.28, height=841.89)
            a4_bytes = a4_doc.tobytes()
            a4_doc.close()

            r_pdf = _post("/api/docs/upload", a4_bytes, "work.pdf")
            did = r_pdf["doc"]["doc_id"]
            self.assertEqual(r_pdf["doc"]["page_count"], 2)

            r_ins = _post(f"/api/docs/{did}/ops/insert-image?where=after_current&current_page=1&match_page_size=1", jpg_bytes, "photo.jpg")
            self.assertTrue(r_ins["ok"])
            self.assertEqual(r_ins["inserted_page"], 2)
            self.assertEqual(r_ins["updated_doc"]["page_count"], 3)
            # Inserted page 2 must match A4 dimensions of the open PDF
            p2 = r_ins["updated_doc"]["pages"][1]
            self.assertAlmostEqual(p2["width_mm"], 210.0, delta=0.5)
            self.assertAlmostEqual(p2["height_mm"], 297.0, delta=0.5)

            # 3. Undo removes the inserted image page cleanly back to 2 pages
            req_undo = Request(base + f"/api/docs/{did}/undo", data=b"{}", method="POST", headers={"Content-Type": "application/json"})
            with urlopen(req_undo, timeout=10) as ru:
                r_u = json.loads(ru.read().decode("utf-8"))
            self.assertTrue(r_u["ok"])
            self.assertEqual(r_u["doc"]["page_count"], 2)

            # 4. open_file directly on a disk image file (Explorer / native dialog / CLI)
            with tempfile.TemporaryDirectory() as td:
                img_path = os.path.join(td, "scan_01.png")
                with open(img_path, "wb") as f:
                    f.write(png_bytes)
                info = srv.store.open_file(img_path)
                self.assertEqual(info["name"], "scan_01.pdf")
                self.assertEqual(info["page_count"], 1)
                self.assertIsNone(info.get("source_path"))
        finally:
            srv.shutdown()
            srv.server_close()

    def test_25_dialog_open_load_as_temp_pdf_and_image(self):
        """Merge/Insert 'Add files' uses native /api/dialog/open with load_as_temp=True for PDFs & images."""
        import json
        import threading
        from unittest import mock
        from urllib.request import Request, urlopen
        from PIL import Image
        import server

        srv = server.create_server(host="127.0.0.1", port=0)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        base = f"http://127.0.0.1:{port}"
        try:
            with tempfile.TemporaryDirectory() as td:
                pdf_path = os.path.join(td, "sample.pdf")
                d = pymupdf.open()
                d.new_page(width=595.28, height=841.89)
                d.save(pdf_path)
                d.close()

                img_path = os.path.join(td, "photo.png")
                Image.new("RGB", (400, 300), (20, 120, 220)).save(img_path, format="PNG")

                fake_dlg = {"cancelled": False, "paths": [pdf_path, img_path], "path": pdf_path}
                with mock.patch("server._run_native_dialog", return_value=fake_dlg):
                    req = Request(
                        base + "/api/dialog/open",
                        data=json.dumps({"auto_open": False, "load_as_temp": True}).encode("utf-8"),
                        method="POST",
                        headers={"Content-Type": "application/json"},
                    )
                    with urlopen(req, timeout=10) as resp:
                        res = json.loads(resp.read().decode("utf-8"))

                self.assertTrue(res["ok"])
                self.assertFalse(res["cancelled"])
                self.assertEqual(len(res["temps"]), 2)
                self.assertEqual(res["temps"][0]["name"], "sample.pdf")
                self.assertEqual(res["temps"][0]["page_count"], 1)
                self.assertEqual(res["temps"][1]["name"], "photo.pdf")
                self.assertEqual(res["temps"][1]["page_count"], 1)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_26_fast_print_pipeline_canon_bijpeg_and_ricoh_gray8(self):
        """Fast print pipeline: zero-copy prepare_print_pdf, Canon BI_JPEG (>10x smaller PRN), RICOH 8-bit Gray + parallel prefetch."""
        import io
        import time
        from unittest import mock
        from PIL import Image

        # 1. Zero-copy fast_temp passthrough on a 100-page A4 PDF
        d100 = pymupdf.open()
        for i in range(100):
            pg = d100.new_page(width=595.28, height=841.89)
            pg.insert_text((60, 80), f"Fast print test page {i + 1}", fontsize=12)
        pdf_100 = d100.tobytes()
        d100.close()

        t0 = time.perf_counter()
        out_fast, meta_fast = printer.prepare_print_pdf(
            pdf_100,
            {"handling_mode": "size", "size_submode": "fit", "paper_w_mm": 210.0, "paper_h_mm": 297.0, "orientation": "auto"},
            fast_temp=True,
        )
        self.assertIs(out_fast, pdf_100, "1:1 A4 PDF should take zero-copy fast path")
        self.assertEqual(meta_fast["sheet_count"], 100)
        self.assertLess(time.perf_counter() - t0, 1.0)

        # 2. Build realistic 12-page mixed photo+text PDF (triggers 4-thread parallel prefetch >= 4 pages!)
        photo = Image.new("RGB", (800, 600))
        px = photo.load()
        for y in range(600):
            for x in range(800):
                px[x, y] = ((x * 255) // 800, (y * 255) // 600, ((x + y) * 127) // 1400)
        jbuf = io.BytesIO()
        photo.save(jbuf, format="JPEG", quality=85)
        jpg_bytes = jbuf.getvalue()

        d12 = pymupdf.open()
        for i in range(12):
            pg = d12.new_page(width=595.28, height=841.89)
            pg.insert_image(pymupdf.Rect(50, 50, 545, 380), stream=jpg_bytes)
            pg.insert_text((50, 430), f"Page {i + 1} mixed photo+text", fontsize=12)
        pdf_12 = d12.tobytes()
        d12.close()

        plist = [p["name"] for p in (printer.list_printers().get("printers") or [])]
        canon = next((n for n in plist if "canon ipr" in n.lower()), None)
        ricoh = next((n for n in plist if "ricoh" in n.lower()), None)

        with tempfile.TemporaryDirectory() as td, mock.patch("engine.printer._persist_printer_state"):
            if canon:
                c_prn = os.path.join(td, "canon_12p.prn")
                t0 = time.perf_counter()
                res_c = printer.print_pdf_to_windows_printer(
                    pdf_12,
                    {"printer": canon, "paper_id": 9, "paper_w_mm": 210.0, "paper_h_mm": 297.0, "handling_mode": "size", "size_submode": "fit", "output_file": c_prn},
                )
                dt_c = time.perf_counter() - t0
                self.assertTrue(res_c["ok"])
                self.assertEqual(res_c["total_printed_pages"], 12)
                with open(c_prn, "rb") as cfh:
                    c_bytes = cfh.read()
                self.assertEqual(c_bytes.count(b"%%Page:"), 12)
                self.assertGreater(c_bytes.count(b"DCTDecode"), 0)
                # Previously 12 pages of uncompressed RGB DIB was ~150 MB; BI_JPEG must stay well under 25 MB!
                self.assertLess(len(c_bytes), 25 * 1024 * 1024, f"Canon PRN too large: {len(c_bytes)/1024/1024:.1f} MB")
                self.assertLess(dt_c, 10.0)

            if ricoh:
                r_prn = os.path.join(td, "ricoh_12p.prn")
                t0 = time.perf_counter()
                res_r = printer.print_pdf_to_windows_printer(
                    pdf_12,
                    {"printer": ricoh, "paper_id": 9, "paper_w_mm": 210.0, "paper_h_mm": 297.0, "handling_mode": "size", "size_submode": "fit", "output_file": r_prn},
                )
                dt_r = time.perf_counter() - t0
                self.assertTrue(res_r["ok"])
                self.assertEqual(res_r["total_printed_pages"], 12)
                self.assertGreater(os.path.getsize(r_prn), 5000)
                self.assertLess(dt_r, 10.0)

            # 3. Visual orientation verification on Microsoft Print to PDF (8-bit Gray DIB, 4 pages)
            if "Microsoft Print to PDF" in plist:
                d4 = pymupdf.open()
                for _ in range(4):
                    pg = d4.new_page(width=595.28, height=841.89)
                    pg.draw_rect(pymupdf.Rect(0, 0, 595.28, 220), color=(0, 0, 0), fill=(0, 0, 0))
                pdf_4 = d4.tobytes()
                d4.close()
                m_pdf = os.path.join(td, "ms_gray4.pdf")
                res_m = printer.print_pdf_to_windows_printer(
                    pdf_4,
                    {"printer": "Microsoft Print to PDF", "grayscale": True, "paper_w_mm": 210.0, "paper_h_mm": 297.0, "handling_mode": "size", "size_submode": "fit", "output_file": m_pdf},
                )
                self.assertTrue(res_m["ok"])
                with pymupdf.open(m_pdf) as chk_doc:
                    self.assertEqual(len(chk_doc), 4)
                    pix = chk_doc[0].get_pixmap(dpi=72)
                    im = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                    self.assertLess(im.getpixel((pix.width // 2, int(pix.height * 0.10)))[0], 40)
                    self.assertGreater(im.getpixel((pix.width // 2, int(pix.height * 0.85)))[0], 220)

    def test_27_resize_place_auto_orient_mixed_portrait_landscape_pages(self):
        # Mixed document: Page 1 Portrait (A5), Page 2 Landscape (A5), Page 3 /Rotate 90 (visually Landscape), Page 4 Square
        d = pymupdf.open()
        p1 = d.new_page(width=14.8 * PT_PER_CM, height=21.0 * PT_PER_CM)
        p1.insert_text(pymupdf.Point(20, 40), "PORTRAIT_P1", fontsize=14)
        p2 = d.new_page(width=21.0 * PT_PER_CM, height=14.8 * PT_PER_CM)
        p2.insert_text(pymupdf.Point(20, 40), "LANDSCAPE_P2", fontsize=14)
        p3 = d.new_page(width=14.8 * PT_PER_CM, height=21.0 * PT_PER_CM)
        p3.insert_text(pymupdf.Point(20, 40), "ROTATED_LANDSCAPE_P3", fontsize=14)
        p3.set_rotation(90)
        p4 = d.new_page(width=15.0 * PT_PER_CM, height=15.0 * PT_PER_CM)
        p4.insert_text(pymupdf.Point(20, 40), "SQUARE_P4", fontsize=14)
        mixed_pdf = d.tobytes()
        d.close()

        # 1) Default auto_orient_per_page=True with A4 Portrait target (21 x 29.7 cm), stretch mode
        out_auto, meta_auto = pdf_ops.resize_and_place_on_page(mixed_pdf, {
            "design_mode": "custom",
            "design_w_pt": 21.0 * PT_PER_CM,
            "design_h_pt": 29.7 * PT_PER_CM,
            "sync_page_with_design": True,
            "fit_mode": "stretch",
            "add_crop_marks": False,
            "scope": "all",
        })
        self.assertTrue(meta_auto["auto_orient_per_page"])
        with pymupdf.open(stream=out_auto, filetype="pdf") as od:
            self.assertEqual(len(od), 4)
            # Page 1 stays Portrait A4
            self.assertAlmostEqual(od[0].rect.width, 21.0 * PT_PER_CM, delta=0.5)
            self.assertAlmostEqual(od[0].rect.height, 29.7 * PT_PER_CM, delta=0.5)
            # Page 2 stays Landscape A4
            self.assertAlmostEqual(od[1].rect.width, 29.7 * PT_PER_CM, delta=0.5)
            self.assertAlmostEqual(od[1].rect.height, 21.0 * PT_PER_CM, delta=0.5)
            # Page 3 (visually Landscape via /Rotate 90) stays Landscape A4
            self.assertAlmostEqual(od[2].rect.width, 29.7 * PT_PER_CM, delta=0.5)
            self.assertAlmostEqual(od[2].rect.height, 21.0 * PT_PER_CM, delta=0.5)
            # Page 4 (Square) uses requested orientation (21 x 29.7)
            self.assertAlmostEqual(od[3].rect.width, 21.0 * PT_PER_CM, delta=0.5)
            self.assertAlmostEqual(od[3].rect.height, 29.7 * PT_PER_CM, delta=0.5)

        # 2) Separate target sheet with page_orientation='auto': Portrait design -> Portrait A4 sheet, Landscape -> Landscape A4 sheet
        out_sheet, _ = pdf_ops.resize_and_place_on_page(mixed_pdf, {
            "design_mode": "custom",
            "design_w_pt": 10.0 * PT_PER_CM,
            "design_h_pt": 15.0 * PT_PER_CM,
            "sync_page_with_design": False,
            "page_size_mode": "preset",
            "page_w_pt": 21.0 * PT_PER_CM,
            "page_h_pt": 29.7 * PT_PER_CM,
            "page_orientation": "auto",
            "scope": "all",
        })
        with pymupdf.open(stream=out_sheet, filetype="pdf") as osd:
            self.assertAlmostEqual(osd[0].rect.width, 21.0 * PT_PER_CM, delta=0.5)
            self.assertAlmostEqual(osd[0].rect.height, 29.7 * PT_PER_CM, delta=0.5)
            self.assertAlmostEqual(osd[0].trimbox.width, 10.0 * PT_PER_CM, delta=0.5)
            self.assertAlmostEqual(osd[0].trimbox.height, 15.0 * PT_PER_CM, delta=0.5)
            self.assertAlmostEqual(osd[1].rect.width, 29.7 * PT_PER_CM, delta=0.5)
            self.assertAlmostEqual(osd[1].rect.height, 21.0 * PT_PER_CM, delta=0.5)
            self.assertAlmostEqual(osd[1].trimbox.width, 15.0 * PT_PER_CM, delta=0.5)
            self.assertAlmostEqual(osd[1].trimbox.height, 10.0 * PT_PER_CM, delta=0.5)

        # 3) Explicit override (auto_orient_per_page=False, e.g. user clicked Swap W<->H): forces requested orientation on all pages
        out_forced, meta_forced = pdf_ops.resize_and_place_on_page(mixed_pdf, {
            "design_mode": "custom",
            "design_w_pt": 29.7 * PT_PER_CM,
            "design_h_pt": 21.0 * PT_PER_CM,
            "sync_page_with_design": True,
            "auto_orient_per_page": False,
            "scope": "all",
        })
        self.assertFalse(meta_forced["auto_orient_per_page"])
        with pymupdf.open(stream=out_forced, filetype="pdf") as ofd:
            for pg in ofd:
                self.assertAlmostEqual(pg.rect.width, 29.7 * PT_PER_CM, delta=0.5)
                self.assertAlmostEqual(pg.rect.height, 21.0 * PT_PER_CM, delta=0.5)

    def test_28_split_pdf_into_equal_parts_500_pages(self):
        import time

        # Build a 500-page PDF and verify fast balanced splitting into 4 and 3 parts
        d500 = pymupdf.open()
        for i in range(1, 501):
            pg = d500.new_page(width=420, height=595)
            pg.insert_text(pymupdf.Point(20, 40), f"PAGE_{i}", fontsize=12)
        pdf_500 = d500.tobytes()
        d500.close()

        t0 = time.perf_counter()
        parts4, meta4 = pdf_ops.split_pdf(pdf_500, {
            "split_mode": "equal_parts",
            "num_parts": 4,
            "base_name": "كتاب",
        })
        dt4 = time.perf_counter() - t0
        self.assertLess(dt4, 5.0, f"500-page split took too long: {dt4:.2f}s")
        self.assertEqual(meta4["parts_count"], 4)
        self.assertEqual([fn for fn, _ in parts4], ["كتاب جزء 1.pdf", "كتاب جزء 2.pdf", "كتاب جزء 3.pdf", "كتاب جزء 4.pdf"])
        expected_bounds = [(1, 125), (126, 250), (251, 375), (376, 500)]
        for (fn, pb), (p_start, p_end) in zip(parts4, expected_bounds):
            with pymupdf.open(stream=pb, filetype="pdf") as pd:
                self.assertEqual(len(pd), 125)
                self.assertIn(f"PAGE_{p_start}", pd[0].get_text())
                self.assertIn(f"PAGE_{p_end}", pd[-1].get_text())

        parts3, meta3 = pdf_ops.split_pdf(pdf_500, {"split_mode": "equal_parts", "num_parts": 3, "base_name": "ملف"})
        self.assertEqual(meta3["parts_count"], 3)
        self.assertEqual([p["page_count"] for p in meta3["parts"]], [167, 167, 166])

        # Clamp num_parts > total pages (3 pages / 5 parts -> 3 parts of 1 page)
        p3 = make_sample_pdf([(300, 400)] * 3, labels=["A", "B", "C"])
        parts_clamp, meta_clamp = pdf_ops.split_pdf(p3, {"split_mode": "equal_parts", "num_parts": 5})
        self.assertEqual(meta_clamp["parts_count"], 3)
        self.assertEqual([p["page_count"] for p in meta_clamp["parts"]], [1, 1, 1])

        # 1-page PDF cannot be split into multiple equal parts
        p1 = make_sample_pdf([(300, 400)], labels=["ONLY"])
        with self.assertRaises(ValueError):
            pdf_ops.split_pdf(p1, {"split_mode": "equal_parts", "num_parts": 2})


if __name__ == "__main__":
    unittest.main(verbosity=2)
