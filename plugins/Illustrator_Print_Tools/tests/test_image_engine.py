#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Automated test suite for python/image_engine.py."""

import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

import cv2
import numpy as np
from PIL import Image, ImageDraw

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
ENGINE_PATH = os.path.join(ROOT_DIR, "python", "image_engine.py")
PT_PER_MM = 2.83464567


def sample_bezier_points(pts, samples_per_seg=40):
    """Evaluate all cubic Bezier segments in a closed contour path."""
    u = np.linspace(0.0, 1.0, samples_per_seg, endpoint=False)
    one_u = 1.0 - u
    sampled = []
    n = len(pts)
    for i in range(n):
        p0 = np.asarray(pts[i]["anchor"], dtype=np.float64)
        c1 = np.asarray(pts[i]["right"], dtype=np.float64)
        nxt = pts[(i + 1) % n]
        c2 = np.asarray(nxt["left"], dtype=np.float64)
        p3 = np.asarray(nxt["anchor"], dtype=np.float64)
        q = (
            ((one_u ** 3)[:, None] * p0)
            + ((3.0 * u * (one_u ** 2))[:, None] * c1)
            + ((3.0 * (u ** 2) * one_u)[:, None] * c2)
            + ((u ** 3)[:, None] * p3)
        )
        sampled.append(q)
    return np.vstack(sampled)


def run_engine_cli(work_dir, cfg):
    cfg_path = os.path.join(work_dir, "cfg.json")
    out_path = os.path.join(work_dir, "out.json")
    with open(cfg_path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False)
    res = subprocess.run(
        [sys.executable, ENGINE_PATH, "--config", cfg_path, "--out", out_path],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if not os.path.exists(out_path):
        raise AssertionError(f"Output JSON missing. rc={res.returncode}, stderr={res.stderr}")
    with open(out_path, "r", encoding="utf-8") as f:
        return json.load(f), res.returncode


class TestImageEngine(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp(prefix="printshop_py_test_")

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_1a_transparent_png_contour_offset_and_white_interior_preserved(self):
        # 500x500 transparent PNG with a colored rounded blob/circle (radius 100) + white circle inside
        w, h = 500, 500
        img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        cx, cy, r = 250, 250, 100
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(20, 90, 220, 255))
        # White interior detail must NOT be punched out as background
        draw.ellipse([cx - 35, cy - 35, cx + 35, cy + 35], fill=(255, 255, 255, 255))

        png_path = os.path.join(self.tmp_dir, "sticker_circle.png")
        img.save(png_path, "PNG")

        offset_mm = 2.0
        res, rc = run_engine_cli(self.tmp_dir, {
            "mode": "contour",
            "image_path": png_path,
            "px_per_pt": 1.0,
            "offset_mm": offset_mm,
            "smoothness": 4,
            "bg_tolerance": 28,
            "remove_bg": True,
            "include_holes": False,
        })
        self.assertEqual(rc, 0)
        self.assertTrue(res["ok"])
        self.assertEqual(res["count"], 1, "Expected exactly 1 outer contour")

        pts = res["paths"][0]["points"]
        self.assertGreaterEqual(len(pts), 4)

        # Verify smooth Bezier handles exist and differ from anchors
        has_smooth_handles = any(
            pt["smooth"] and (abs(pt["left"][0] - pt["anchor"][0]) > 1e-4 or abs(pt["right"][1] - pt["anchor"][1]) > 1e-4)
            for pt in pts
        )
        self.assertTrue(has_smooth_handles, "Expected smooth Bezier handles on curved contour")

        # Verify expanded bounding box of actual Bezier curve matches 2.0 mm offset
        curve_pts = sample_bezier_points(pts)
        xs = curve_pts[:, 0] * w
        ys = curve_pts[:, 1] * h
        contour_w = float(xs.max() - xs.min())
        contour_h = float(ys.max() - ys.min())

        expected_diameter = 2 * r + 2 * (offset_mm * PT_PER_MM)
        tol_px = 0.25 * PT_PER_MM * 2.0  # +/- 0.25 mm per side -> 0.5 mm total diameter
        self.assertAlmostEqual(contour_w, expected_diameter, delta=tol_px)
        self.assertAlmostEqual(contour_h, expected_diameter, delta=tol_px)

    def test_1b_opaque_jpg_arabic_filename_silhouette_not_rectangle(self):
        # Opaque white-background JPG with Arabic filename and a dark diamond/star-like sticker
        w, h = 500, 500
        img = Image.new("RGB", (w, h), (255, 255, 255))
        draw = ImageDraw.Draw(img)
        poly = [(250, 90), (390, 250), (250, 410), (110, 250)]
        draw.polygon(poly, fill=(30, 30, 35))
        # Interior white star/circle should remain inside foreground
        draw.ellipse([220, 220, 280, 280], fill=(255, 255, 255))

        jpg_path = os.path.join(self.tmp_dir, "ستيكر_تجربة.jpg")
        img.save(jpg_path, "JPEG", quality=95)

        res, rc = run_engine_cli(self.tmp_dir, {
            "mode": "contour",
            "image_path": jpg_path,
            "px_per_pt": 1.0,
            "offset_mm": 0.0,
            "smoothness": 2,
            "bg_tolerance": 28,
            "remove_bg": True,
            "include_holes": False,
        })
        self.assertEqual(rc, 0)
        self.assertTrue(res["ok"])
        self.assertEqual(res["count"], 1)

        pts = res["paths"][0]["points"]
        xs = [pt["anchor"][0] * w for pt in pts]
        ys = [pt["anchor"][1] * h for pt in pts]
        # Shape bounds should be roughly [110..390] x [90..410], NOT [0..500] rectangle
        self.assertGreater(min(xs), 80)
        self.assertLess(max(xs), 420)
        self.assertGreater(min(ys), 60)
        self.assertLess(max(ys), 440)

    def test_1c_ring_donut_include_holes(self):
        w, h = 500, 500
        # Build crisp binary donut via numpy mask
        yy, xx = np.ogrid[:h, :w]
        dist = np.sqrt((xx - 250) ** 2 + (yy - 250) ** 2)
        rgba = np.zeros((h, w, 4), dtype=np.uint8)
        ring = (dist <= 120) & (dist >= 50)
        rgba[ring] = [230, 60, 40, 255]

        png_path = os.path.join(self.tmp_dir, "ring.png")
        Image.fromarray(rgba, "RGBA").save(png_path, "PNG")

        res, rc = run_engine_cli(self.tmp_dir, {
            "mode": "contour",
            "image_path": png_path,
            "px_per_pt": 1.0,
            "offset_mm": 0.0,
            "smoothness": 3,
            "remove_bg": False,
            "include_holes": True,
        })
        self.assertEqual(rc, 0)
        self.assertTrue(res["ok"])
        self.assertEqual(res["count"], 2, "Expected 1 outer contour and 1 hole contour")
        outers = [p for p in res["paths"] if not p["isHole"]]
        holes = [p for p in res["paths"] if p["isHole"]]
        self.assertEqual(len(outers), 1)
        self.assertEqual(len(holes), 1)
        self.assertEqual(outers[0]["groupId"], holes[0]["groupId"])
        self.assertTrue(outers[0]["isCompound"])
        self.assertTrue(holes[0]["isCompound"])

    def test_2a_split_6_shapes_with_multipart_cluster_and_opaque_jpg(self):
        # 1000x700 canvas with 6 stickers separated by >= 8 mm (~23 px at px_per_pt=1).
        # Sticker #1 is a multi-part sticker: an icon + a label bar 1.2 mm (~3.4 px) below it.
        w, h = 1000, 700
        img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)

        # Row 1 (3 stickers, y ~ 80..240)
        # Sticker 1 (leftmost): icon (80..220, 80..180) + text bar 3px below (90..210, 184..210)
        draw.ellipse([80, 80, 220, 180], fill=(220, 50, 50, 255))
        draw.rectangle([90, 183, 210, 210], fill=(40, 40, 40, 255))

        # Sticker 2 (center): x=380..540
        draw.rectangle([380, 80, 540, 220], fill=(30, 150, 90, 255))

        # Sticker 3 (rightmost): x=700..860
        draw.polygon([(780, 70), (870, 160), (780, 240), (690, 160)], fill=(50, 100, 230, 255))

        # Row 2 (3 stickers, y ~ 400..560)
        draw.ellipse([80, 400, 240, 560], fill=(240, 160, 20, 255))
        draw.rounded_rectangle([380, 400, 550, 550], radius=25, fill=(140, 60, 200, 255))
        draw.ellipse([700, 400, 860, 560], fill=(20, 180, 190, 255))

        sheet_png = os.path.join(self.tmp_dir, "six_stickers.png")
        img.save(sheet_png, "PNG")

        out_dir = os.path.join(self.tmp_dir, "crops_png")
        res, rc = run_engine_cli(self.tmp_dir, {
            "mode": "split",
            "image_path": sheet_png,
            "output_dir": out_dir,
            "px_per_pt": 1.0,
            "merge_gap_mm": 2.5,
            "bg_tolerance": 28,
            "remove_bg": True,
            "rtl_order": True,
        })
        self.assertEqual(rc, 0)
        self.assertTrue(res["ok"])
        self.assertEqual(res["count"], 6, f"Expected 6 stickers, got {res['count']}")

        for sh in res["shapes"]:
            self.assertTrue(os.path.exists(sh["file"]))
            with Image.open(sh["file"]) as cropped:
                self.assertEqual(cropped.mode, "RGBA")
                arr = np.array(cropped)
                # Corners of padded crop should be transparent (alpha == 0)
                self.assertEqual(int(arr[0, 0, 3]), 0)

        # Verify RTL reading order: shape_01 is top-right (cx ~ 0.78), shape_03 is top-left (cx ~ 0.15)
        s1 = res["shapes"][0]["tight_norm_bounds"]
        s3 = res["shapes"][2]["tight_norm_bounds"]
        self.assertGreater((s1[0] + s1[2]) / 2, 0.65)
        self.assertLess((s3[0] + s3[2]) / 2, 0.30)

        # Also verify opaque JPG with Arabic filename splits cleanly into 6 shapes
        jpg_bg = Image.new("RGB", (w, h), (255, 255, 255))
        jpg_bg.paste(img, (0, 0), img)
        sheet_jpg = os.path.join(self.tmp_dir, "مجموعة_أشكال.jpg")
        jpg_bg.save(sheet_jpg, "JPEG", quality=95)

        out_dir_jpg = os.path.join(self.tmp_dir, "crops_jpg")
        res_jpg, rc_jpg = run_engine_cli(self.tmp_dir, {
            "mode": "split",
            "image_path": sheet_jpg,
            "output_dir": out_dir_jpg,
            "px_per_pt": 1.0,
            "merge_gap_mm": 2.5,
            "bg_tolerance": 30,
            "remove_bg": True,
            "rtl_order": True,
        })
        self.assertEqual(rc_jpg, 0)
        self.assertEqual(res_jpg["count"], 6)

    def test_1d_non_uniform_stretched_aspect_ratio_uniform_mm_offset(self):
        # 500x500 circle PNG placed stretched in Illustrator at 7 cm x 9 cm
        w, h = 500, 500
        img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        draw.ellipse([100, 100, 400, 400], fill=(200, 60, 80, 255))

        png_path = os.path.join(self.tmp_dir, "stretched_circle.png")
        img.save(png_path, "PNG")

        w_pt = 7.0 * 28.3464567
        h_pt = 9.0 * 28.3464567
        offset_mm = 2.0

        res, rc = run_engine_cli(self.tmp_dir, {
            "mode": "contour",
            "image_path": png_path,
            "px_per_pt": 0,
            "w_pt": w_pt,
            "h_pt": h_pt,
            "offset_mm": offset_mm,
            "smoothness": 2,
            "remove_bg": False,
            "include_holes": False,
        })
        self.assertEqual(rc, 0)
        self.assertTrue(res["ok"])
        self.assertEqual(res["count"], 1)

        pts = res["paths"][0]["points"]
        curve_pts = sample_bezier_points(pts)
        xs = curve_pts[:, 0]
        ys = curve_pts[:, 1]

        # Original circle spans 300/500 = 0.6 of image width & height
        # Expected physical expansion on each side is 2.0 mm -> 4.0 mm total diameter increase
        actual_w_mm = float(xs.max() - xs.min()) * (w_pt / PT_PER_MM)
        actual_h_mm = float(ys.max() - ys.min()) * (h_pt / PT_PER_MM)
        expected_w_mm = 0.6 * 70.0 + 2.0 * offset_mm
        expected_h_mm = 0.6 * 90.0 + 2.0 * offset_mm

        self.assertAlmostEqual(actual_w_mm, expected_w_mm, delta=0.5)
        self.assertAlmostEqual(actual_h_mm, expected_h_mm, delta=0.5)

    def test_1e_subpixel_zero_shift_smooth_star_and_rough_edge_beautify(self):
        # Sub-test A: Zero-Shift Alignment on exact rectangle [60..240) x [80..220)
        w_a, h_a = 300, 300
        rect_rgba = np.zeros((h_a, w_a, 4), dtype=np.uint8)
        rect_rgba[80:220, 60:240] = [20, 140, 220, 255]
        rect_path = os.path.join(self.tmp_dir, "exact_rect.png")
        Image.fromarray(rect_rgba, "RGBA").save(rect_path, "PNG")

        res_a, rc_a = run_engine_cli(self.tmp_dir, {
            "mode": "contour",
            "image_path": rect_path,
            "px_per_pt": 1.0,
            "offset_mm": 0.0,
            "smoothness": 0,
            "remove_bg": False,
            "include_holes": False,
        })
        self.assertEqual(rc_a, 0)
        self.assertEqual(res_a["count"], 1)
        pts_a = res_a["paths"][0]["points"]
        xs_a = [p["anchor"][0] * w_a for p in pts_a]
        ys_a = [p["anchor"][1] * h_a for p in pts_a]
        self.assertAlmostEqual(min(xs_a), 60.0, delta=0.25)
        self.assertAlmostEqual(max(xs_a), 240.0, delta=0.25)
        self.assertAlmostEqual(min(ys_a), 80.0, delta=0.25)
        self.assertAlmostEqual(max(ys_a), 220.0, delta=0.25)

        # Sub-test B: Concave 4-point sparkle star with curved sides (500x500)
        w_b, h_b = 500, 500
        yy, xx = np.ogrid[:h_b, :w_b]
        dx = np.abs(xx - 250.0) / 170.0
        dy = np.abs(yy - 250.0) / 170.0
        # Superellipse / astroid-like concave 4-point star: x^0.55 + y^0.55 <= 1
        star_mask = (np.power(dx, 0.55) + np.power(dy, 0.55)) <= 1.0
        star_rgba = np.zeros((h_b, w_b, 4), dtype=np.uint8)
        star_rgba[star_mask] = [25, 45, 95, 255]
        star_path = os.path.join(self.tmp_dir, "sparkle_star.png")
        Image.fromarray(star_rgba, "RGBA").save(star_path, "PNG")

        res_b, rc_b = run_engine_cli(self.tmp_dir, {
            "mode": "contour",
            "image_path": star_path,
            "px_per_pt": 1.0,
            "offset_mm": 0.0,
            "smoothness": 3,
            "remove_bg": False,
            "include_holes": False,
        })
        self.assertEqual(rc_b, 0)
        self.assertEqual(res_b["count"], 1)
        pts_b = res_b["paths"][0]["points"]
        self.assertLessEqual(len(pts_b), 60, f"Expected compact Bezier points, got {len(pts_b)}")
        # Sharp corners (smooth=False) must still preserve curved handles on at least one side
        corners_b = [p for p in pts_b if not p["smooth"]]
        self.assertGreaterEqual(len(corners_b), 4)
        has_curved_corner_handle = any(
            math.hypot(p["left"][0] - p["anchor"][0], p["left"][1] - p["anchor"][1]) > 1e-4
            or math.hypot(p["right"][0] - p["anchor"][0], p["right"][1] - p["anchor"][1]) > 1e-4
            for p in corners_b
        )
        self.assertTrue(has_curved_corner_handle, "Corner tips must retain curved Bezier handles")

        # Sub-test C: Rough jagged circle rim gets beautified cleanly at smoothness=5
        w_c, h_c = 500, 500
        yy_c, xx_c = np.ogrid[:h_c, :w_c]
        ang = np.arctan2(yy_c - 250.0, xx_c - 250.0)
        r_dist = np.sqrt((xx_c - 250.0) ** 2 + (yy_c - 250.0) ** 2)
        true_r = 140.0
        jagged_r = true_r + 1.6 * np.sin(80.0 * ang) + 0.9 * np.cos(110.0 * ang)
        jagged_rgba = np.zeros((h_c, w_c, 4), dtype=np.uint8)
        jagged_rgba[r_dist <= jagged_r] = [210, 120, 40, 255]
        jagged_path = os.path.join(self.tmp_dir, "jagged_circle.png")
        Image.fromarray(jagged_rgba, "RGBA").save(jagged_path, "PNG")

        res_c, rc_c = run_engine_cli(self.tmp_dir, {
            "mode": "contour",
            "image_path": jagged_path,
            "px_per_pt": 1.0,
            "offset_mm": 0.0,
            "smoothness": 5,
            "remove_bg": False,
            "include_holes": False,
        })
        self.assertEqual(rc_c, 0)
        self.assertEqual(res_c["count"], 1)
        pts_c = res_c["paths"][0]["points"]
        curve_c = sample_bezier_points(pts_c)
        radii = np.hypot(curve_c[:, 0] * w_c - 250.0, curve_c[:, 1] * h_c - 250.0)
        self.assertLess(float(np.std(radii)), 1.0, "Smoothness=5 should remove jagged rim bumps")
        self.assertAlmostEqual(float(np.mean(radii)), true_r, delta=1.5)

    def test_1f_ai_bg_removal_and_optional_cutout_on_real_photo(self):
        uploaded = r"C:\Users\Dell\.gemini\antigravity\brain\7a2dbee8-1c84-45ea-924b-674ef7e7e561\.user_uploaded\media_1795331173272_aa1eca96.jpg"
        photo_path = os.path.join(self.tmp_dir, "studio_portrait.png")
        if os.path.exists(uploaded):
            with Image.open(uploaded) as src:
                w, h = src.size
                # Crop inner photo region (white border + studio wall + little girl)
                crop = src.convert("RGBA").crop((int(w * 0.068), int(h * 0.355), int(w * 0.478), int(h * 0.725)))
                crop.save(photo_path, "PNG")
        else:
            # Synthetic studio-wall portrait fallback if uploaded image is absent
            w, h = 420, 260
            bg_y, bg_x = np.mgrid[:h, :w]
            wall = np.stack([
                np.clip(225 - 0.08 * bg_x + 0.05 * bg_y, 170, 245),
                np.clip(222 - 0.08 * bg_x + 0.05 * bg_y, 170, 245),
                np.clip(218 - 0.08 * bg_x + 0.05 * bg_y, 165, 240),
            ], axis=-1).astype(np.uint8)
            img = Image.fromarray(wall, "RGB")
            d = ImageDraw.Draw(img)
            d.ellipse([160, 45, 260, 145], fill=(230, 185, 160))
            d.polygon([(140, 255), (175, 145), (245, 145), (280, 255)], fill=(235, 215, 220))
            img.save(photo_path, "PNG")

        cutout_path = os.path.join(self.tmp_dir, "cutout.png")
        res_del, rc_del = run_engine_cli(self.tmp_dir, {
            "mode": "contour",
            "image_path": photo_path,
            "w_pt": 10.0 * 28.3464567,
            "h_pt": 6.0 * 28.3464567,
            "offset_mm": 2.0,
            "smoothness": 3,
            "bg_mode": "ai",
            "include_holes": False,
            "save_cutout_path": cutout_path,
        })
        self.assertEqual(rc_del, 0)
        self.assertTrue(res_del["ok"])
        self.assertTrue(res_del.get("bg_engine", "").startswith("rembg:"), f"Expected rembg engine, got {res_del.get('bg_engine')}")
        self.assertGreaterEqual(res_del["count"], 1)

        # Compute normalized contour area of main subject outline (must hug subject, not whole photo rect)
        best_area = 0.0
        for path_obj in res_del["paths"]:
            c_pts = sample_bezier_points(path_obj["points"], samples_per_seg=20)
            x, y = c_pts[:, 0], c_pts[:, 1]
            a = 0.5 * abs(float(np.sum(x * np.roll(y, -1) - np.roll(x, -1) * y)))
            if a > best_area:
                best_area = a
        self.assertGreater(best_area, 0.15)
        self.assertLess(best_area, 0.78)

        # Verify transparent cutout PNG saved with transparent corners and opaque subject center
        self.assertTrue(os.path.exists(cutout_path))
        with Image.open(cutout_path) as cut:
            self.assertEqual(cut.mode, "RGBA")
            arr = np.array(cut)
            ch, cw = arr.shape[:2]
            self.assertEqual(int(arr[5, 5, 3]), 0)
            self.assertEqual(int(arr[5, cw - 6, 3]), 0)
            self.assertGreater(int(arr[ch // 2, cw // 2, 3]), 200)

        # Verify keeping background (no save_cutout_path) still draws the exact subject contour
        res_keep, rc_keep = run_engine_cli(self.tmp_dir, {
            "mode": "contour",
            "image_path": photo_path,
            "w_pt": 10.0 * 28.3464567,
            "h_pt": 6.0 * 28.3464567,
            "offset_mm": 2.0,
            "smoothness": 3,
            "bg_mode": "ai",
            "include_holes": False,
        })
        self.assertEqual(rc_keep, 0)
        self.assertTrue(res_keep["ok"])
        self.assertIsNone(res_keep.get("cutout_path"))
        self.assertEqual(res_keep["count"], res_del["count"])

    def test_1g_crown_and_portrait_tight_cutout_no_poke_through(self):
        uploaded = r"C:\Users\Dell\.gemini\antigravity\brain\7a2dbee8-1c84-45ea-924b-674ef7e7e561\.user_uploaded\media_1795331173272_aa1eca96.jpg"
        photo_path = os.path.join(self.tmp_dir, "crown_portrait.png")
        if os.path.exists(uploaded):
            with Image.open(uploaded) as src:
                sw, sh = src.size
                crop = src.convert("RGBA").crop((int(sw * 0.068), int(sh * 0.355), int(sw * 0.478), int(sh * 0.725)))
                crop.save(photo_path, "PNG")
        else:
            cw, ch = 420, 260
            img = Image.new("RGBA", (cw, ch), (225, 222, 218, 255))
            d = ImageDraw.Draw(img)
            d.ellipse([160, 50, 260, 150], fill=(40, 30, 25, 255))
            # Sharp crown spikes on top
            d.polygon([(170, 62), (182, 22), (195, 56), (210, 16), (225, 56), (238, 22), (250, 62)], fill=(215, 195, 175, 255))
            d.polygon([(140, 259), (170, 145), (250, 145), (280, 259)], fill=(242, 236, 232, 255))
            img.save(photo_path, "PNG")

        with Image.open(photo_path) as im_orig:
            orig_w, orig_h = im_orig.size

        cutout_path = os.path.join(self.tmp_dir, "tight_cutout.png")
        res, rc = run_engine_cli(self.tmp_dir, {
            "mode": "contour",
            "image_path": photo_path,
            "px_per_pt": 1.0,
            "offset_mm": 0.0,
            "smoothness": 4,
            "bg_mode": "ai",
            "include_holes": False,
            "save_cutout_path": cutout_path,
        })
        self.assertEqual(rc, 0)
        self.assertTrue(res["ok"])
        self.assertGreaterEqual(res["count"], 1)

        nb = res.get("cutout_norm_bounds")
        self.assertIsNotNone(nb)
        self.assertEqual(len(nb), 4)
        self.assertTrue(0.0 <= nb[0] < nb[2] <= 1.0)
        self.assertTrue(0.0 <= nb[1] < nb[3] <= 1.0)
        # Tight trim must shrink empty margins meaningfully compared to full frame
        self.assertLess((nb[2] - nb[0]) * (nb[3] - nb[1]), 0.90)

        with Image.open(cutout_path) as cut_im:
            cw, ch = cut_im.size
            cut_arr = np.array(cut_im)
        expected_w = int(round((nb[2] - nb[0]) * orig_w))
        expected_h = int(round((nb[3] - nb[1]) * orig_h))
        self.assertLessEqual(abs(cw - expected_w), 2)
        self.assertLessEqual(abs(ch - expected_h), 2)

        # Verify >=95% of opaque visible cutout pixels stay inside the 0 mm contour (+1px tolerance)
        contour_mask = np.zeros((orig_h, orig_w), dtype=np.uint8)
        for path_obj in res["paths"]:
            c_pts = sample_bezier_points(path_obj["points"], samples_per_seg=30)
            poly = np.column_stack([c_pts[:, 0] * orig_w, c_pts[:, 1] * orig_h]).round().astype(np.int32)
            cv2.fillPoly(contour_mask, [poly], 255)
        contour_dil = cv2.dilate(contour_mask, np.ones((3, 3), np.uint8)) > 0

        x0 = max(0, min(orig_w - cw, int(round(nb[0] * orig_w))))
        y0 = max(0, min(orig_h - ch, int(round(nb[1] * orig_h))))
        visible = cut_arr[:, :, 3] >= 160
        self.assertGreater(int(np.count_nonzero(visible)), 100)
        sub_contour = contour_dil[y0 : y0 + ch, x0 : x0 + cw]
        inside_ratio = float(np.count_nonzero(visible & sub_contour)) / float(np.count_nonzero(visible))
        self.assertGreaterEqual(inside_ratio, 0.95, f"Visible subject poked outside contour: {inside_ratio:.4f}")

    def test_1h_rotated_and_gradient_photos_do_not_skip_ai(self):
        # (a) 15-degree rotated opaque photo inside transparent PNG canvas
        inner = Image.new("RGBA", (220, 260), (205, 205, 205, 255))
        di = ImageDraw.Draw(inner)
        di.ellipse([55, 45, 165, 155], fill=(35, 30, 30, 255))
        di.polygon([(45, 258), (75, 155), (145, 155), (175, 258)], fill=(190, 55, 65, 255))
        rotated = inner.rotate(15, expand=True, resample=Image.BICUBIC)
        rot_canvas = Image.new("RGBA", (380, 380), (0, 0, 0, 0))
        rot_canvas.paste(rotated, ((380 - rotated.width) // 2, (380 - rotated.height) // 2), rotated)
        rot_path = os.path.join(self.tmp_dir, "rotated_photo.png")
        rot_canvas.save(rot_path, "PNG")

        res_rot, rc_rot = run_engine_cli(self.tmp_dir, {
            "mode": "contour",
            "image_path": rot_path,
            "px_per_pt": 1.0,
            "offset_mm": 1.0,
            "smoothness": 3,
            "bg_mode": "ai",
        })
        self.assertEqual(rc_rot, 0)
        self.assertTrue(
            res_rot.get("bg_engine", "").startswith("rembg:"),
            f"Rotated photo must invoke rembg, got {res_rot.get('bg_engine')}",
        )

        # (b) Opaque gradient photo (blue sky top, green grass bottom) with partial alpha margin -> corners opaque, max_pair_diff > 150
        w_g, h_g = 300, 300
        yy, xx = np.mgrid[:h_g, :w_g]
        grad_rgba = np.zeros((h_g, w_g, 4), dtype=np.uint8)
        sky_mix = (yy < h_g // 2)
        grad_rgba[sky_mix, :3] = [90, 165, 235]
        grad_rgba[~sky_mix, :3] = [65, 150, 70]
        # Give a 4px soft vignette margin along outer border to push trans_ratio > 0.02 while keeping ins=2 corners opaque
        grad_rgba[:, :, 3] = 255
        grad_rgba[:2, :, 3] = 200
        grad_rgba[-2:, :, 3] = 200
        grad_rgba[:, :2, 3] = 200
        grad_rgba[:, -2:, 3] = 200
        # Draw a solid centered subject
        grad_im = Image.fromarray(grad_rgba, "RGBA")
        dg = ImageDraw.Draw(grad_im)
        dg.ellipse([85, 70, 215, 230], fill=(220, 45, 55, 255))
        grad_path = os.path.join(self.tmp_dir, "gradient_photo.png")
        grad_im.save(grad_path, "PNG")

        res_grad, rc_grad = run_engine_cli(self.tmp_dir, {
            "mode": "contour",
            "image_path": grad_path,
            "px_per_pt": 1.0,
            "offset_mm": 1.0,
            "smoothness": 3,
            "bg_mode": "ai",
        })
        self.assertEqual(rc_grad, 0)
        self.assertTrue(
            res_grad.get("bg_engine", "").startswith("rembg:"),
            f"Gradient corner photo must invoke rembg, got {res_grad.get('bg_engine')}",
        )

        # (c) Irregular transparent star/circle logo must still fast-path as 'alpha'
        star_im = Image.new("RGBA", (300, 300), (0, 0, 0, 0))
        ds = ImageDraw.Draw(star_im)
        pts_star = []
        for k in range(10):
            ang = k * math.pi / 5.0 - math.pi / 2.0
            rad = 115.0 if (k % 2 == 0) else 45.0
            pts_star.append((150.0 + rad * math.cos(ang), 150.0 + rad * math.sin(ang)))
        ds.polygon(pts_star, fill=(25, 95, 210, 255))
        logo_path = os.path.join(self.tmp_dir, "irregular_logo.png")
        star_im.save(logo_path, "PNG")

        res_logo, rc_logo = run_engine_cli(self.tmp_dir, {
            "mode": "contour",
            "image_path": logo_path,
            "px_per_pt": 1.0,
            "offset_mm": 1.0,
            "smoothness": 3,
            "bg_mode": "ai",
        })
        self.assertEqual(rc_logo, 0)
        self.assertEqual(res_logo.get("bg_engine"), "alpha")

    def test_1i_adversarial_edge_cases(self):
        # 1. Blank solid white RGB image
        blank_white = Image.new("RGB", (300, 300), (255, 255, 255))
        white_path = os.path.join(self.tmp_dir, "blank_white.png")
        blank_white.save(white_path, "PNG")
        res_w, rc_w = run_engine_cli(self.tmp_dir, {
            "mode": "contour",
            "image_path": white_path,
            "px_per_pt": 1.0,
            "offset_mm": 2.0,
            "bg_mode": "white",
        })
        self.assertEqual(rc_w, 0)
        self.assertTrue(res_w["ok"])
        self.assertEqual(res_w["count"], 0)
        self.assertEqual(res_w["paths"], [])

        # 2. Fully transparent RGBA image with AI mode
        blank_trans = Image.new("RGBA", (300, 300), (0, 0, 0, 0))
        trans_path = os.path.join(self.tmp_dir, "blank_trans.png")
        blank_trans.save(trans_path, "PNG")
        res_t, rc_t = run_engine_cli(self.tmp_dir, {
            "mode": "contour",
            "image_path": trans_path,
            "px_per_pt": 1.0,
            "offset_mm": 2.0,
            "bg_mode": "ai",
        })
        self.assertEqual(rc_t, 0)
        self.assertTrue(res_t["ok"])
        self.assertEqual(res_t["count"], 0)
        self.assertEqual(res_t["paths"], [])

        # 3. Negative offset shrinking a small r=10px circle to empty
        small_im = Image.new("RGBA", (300, 300), (0, 0, 0, 0))
        ImageDraw.Draw(small_im).ellipse([140, 140, 160, 160], fill=(220, 50, 50, 255))
        small_path = os.path.join(self.tmp_dir, "tiny_dot.png")
        small_im.save(small_path, "PNG")
        res_neg, rc_neg = run_engine_cli(self.tmp_dir, {
            "mode": "contour",
            "image_path": small_path,
            "px_per_pt": 1.0,
            "offset_mm": -12.0,
            "smoothness": 2,
            "bg_mode": "none",
        })
        self.assertEqual(rc_neg, 0)
        self.assertTrue(res_neg["ok"])
        self.assertEqual(res_neg["count"], 0)

        # 4. Huge 30mm offset on an 1800x1800 image (exercises OOM downscaling guard)
        big_im = Image.new("RGBA", (1800, 1800), (0, 0, 0, 0))
        ImageDraw.Draw(big_im).rectangle([700, 700, 1100, 1100], fill=(40, 120, 200, 255))
        big_path = os.path.join(self.tmp_dir, "big_square.png")
        big_im.save(big_path, "PNG")
        res_big, rc_big = run_engine_cli(self.tmp_dir, {
            "mode": "contour",
            "image_path": big_path,
            "w_pt": 200.0,
            "h_pt": 200.0,
            "offset_mm": 30.0,
            "smoothness": 4,
            "bg_mode": "none",
        })
        self.assertEqual(rc_big, 0)
        self.assertTrue(res_big["ok"])
        self.assertEqual(res_big["count"], 1)

    def test_2b_split_ai_mode_nonwhite_textured_background(self):
        rng = np.random.default_rng(42)
        w, h = 600, 450
        yy, xx = np.mgrid[:h, :w]
        bg_base = (138 + 0.03 * xx - 0.04 * yy + rng.normal(0.0, 2.5, (h, w))).clip(110, 175).astype(np.uint8)
        bg = np.stack([bg_base, bg_base, bg_base], axis=-1)
        im = Image.fromarray(bg, "RGB")
        d = ImageDraw.Draw(im)
        # Top-right red circle
        d.ellipse([410, 40, 540, 170], fill=(215, 40, 45))
        # Top-left blue square
        d.rectangle([50, 45, 175, 170], fill=(35, 95, 220))
        # Bottom-center green diamond
        d.polygon([(300, 240), (380, 320), (300, 400), (220, 320)], fill=(35, 165, 80))

        img_path = os.path.join(self.tmp_dir, "textured_3shapes.png")
        im.save(img_path, "PNG")
        out_dir = os.path.join(self.tmp_dir, "crops_ai")

        res, rc = run_engine_cli(self.tmp_dir, {
            "mode": "split",
            "image_path": img_path,
            "output_dir": out_dir,
            "px_per_pt": 1.0,
            "merge_gap_mm": 2.5,
            "bg_mode": "ai",
            "rtl_order": True,
        })
        self.assertEqual(rc, 0)
        self.assertTrue(res["ok"])
        self.assertTrue(res.get("bg_engine", "").startswith("rembg:"), f"Got bg_engine={res.get('bg_engine')}")
        self.assertEqual(res["count"], 3, f"Expected 3 shapes split cleanly, got {res['count']}")

        for sh in res["shapes"]:
            self.assertTrue(os.path.exists(sh["file"]))
            with Image.open(sh["file"]) as cropped:
                self.assertEqual(cropped.mode, "RGBA")
                arr = np.array(cropped)
                self.assertEqual(int(arr[0, 0, 3]), 0)
                cy, cx = arr.shape[0] // 2, arr.shape[1] // 2
                self.assertGreater(int(arr[cy, cx, 3]), 200)

    def test_1j_complex_backgrounds_matrix(self):
        # 1. Framed real white-lace portrait tested under both 'ai' (BiRefNet) and 'ai_hd' (Dual Sequential)
        uploaded_portrait = r"C:\Users\Dell\.gemini\antigravity\brain\7a2dbee8-1c84-45ea-924b-674ef7e7e561\.user_uploaded\media_1795331173272_aa1eca96.jpg"
        if os.path.exists(uploaded_portrait):
            p_path = os.path.join(self.tmp_dir, "real_lace_portrait.png")
            with Image.open(uploaded_portrait) as src:
                sw, sh = src.size
                src.convert("RGBA").crop((int(sw * 0.068), int(sh * 0.355), int(sw * 0.478), int(sh * 0.725))).save(p_path, "PNG")
            for mode_name in ("ai", "ai_hd"):
                cut_p = os.path.join(self.tmp_dir, f"cut_{mode_name}.png")
                res_p, rc_p = run_engine_cli(self.tmp_dir, {
                    "mode": "contour",
                    "image_path": p_path,
                    "px_per_pt": 1.0,
                    "offset_mm": 0.0,
                    "smoothness": 4,
                    "bg_mode": mode_name,
                    "save_cutout_path": cut_p,
                })
                self.assertEqual(rc_p, 0)
                self.assertTrue(res_p["ok"])
                eng_p = res_p.get("bg_engine", "")
                self.assertIn("birefnet", eng_p)
                if mode_name == "ai_hd":
                    self.assertIn("bria-rmbg", eng_p)
                with Image.open(cut_p) as im_c:
                    arr = np.array(im_c)
                    ch, cw = arr.shape[:2]
                    self.assertEqual(int(arr[2, 2, 3]), 0)
                    self.assertGreater(int(arr[ch // 2, cw // 2, 3]), 200)

        # 2. Cluttered multi-color block room background in 'ai' mode
        rng = np.random.default_rng(7)
        cw, ch = 360, 360
        clutter = np.zeros((ch, cw, 3), dtype=np.uint8)
        for y in range(0, ch, 24):
            for x in range(0, cw, 24):
                clutter[y : y + 24, x : x + 24] = rng.integers(50, 210, size=3)
        clutter_im = Image.fromarray(clutter, "RGB")
        dc = ImageDraw.Draw(clutter_im)
        dc.ellipse([135, 70, 225, 160], fill=(235, 190, 160))
        dc.arc([132, 65, 228, 130], 180, 360, fill=(30, 20, 15), width=18)
        dc.polygon([(110, 330), (140, 160), (220, 160), (250, 330)], fill=(195, 35, 45))
        clutter_path = os.path.join(self.tmp_dir, "cluttered_room.png")
        clutter_cut = os.path.join(self.tmp_dir, "cluttered_cut.png")
        clutter_im.save(clutter_path, "PNG")
        res_cl, rc_cl = run_engine_cli(self.tmp_dir, {
            "mode": "contour",
            "image_path": clutter_path,
            "px_per_pt": 1.0,
            "offset_mm": 0.0,
            "smoothness": 3,
            "bg_mode": "ai",
            "save_cutout_path": clutter_cut,
        })
        self.assertEqual(rc_cl, 0)
        self.assertGreaterEqual(res_cl["count"], 1)
        with Image.open(clutter_cut) as im_cl:
            arr_cl = np.array(im_cl)
            # Outer clutter margins must be transparent (trimmed or alpha==0)
            self.assertEqual(int(arr_cl[0, 0, 3]), 0)
            nb_cl = res_cl["cutout_norm_bounds"]
            self.assertLess(nb_cl[2] - nb_cl[0], 0.85, "Clutter side columns should be removed")

        # 3. Dark navy/black studio background works in BOTH 'white' (any solid color) and 'ai' modes
        dark_im = Image.new("RGB", (340, 340), (14, 18, 34))
        dd = ImageDraw.Draw(dark_im)
        dd.ellipse([95, 70, 245, 270], fill=(245, 195, 65))
        dark_path = os.path.join(self.tmp_dir, "dark_solid_bg.png")
        dark_im.save(dark_path, "PNG")
        for bgm in ("white", "ai"):
            cut_dk = os.path.join(self.tmp_dir, f"cut_dark_{bgm}.png")
            res_dk, rc_dk = run_engine_cli(self.tmp_dir, {
                "mode": "contour",
                "image_path": dark_path,
                "px_per_pt": 1.0,
                "offset_mm": 1.0,
                "smoothness": 3,
                "bg_mode": bgm,
                "bg_tolerance": 22,
                "save_cutout_path": cut_dk,
            })
            self.assertEqual(rc_dk, 0)
            self.assertEqual(res_dk["count"], 1)
            with Image.open(cut_dk) as im_dk:
                arr_dk = np.array(im_dk)
                self.assertEqual(int(arr_dk[0, 0, 3]), 0)
                self.assertGreater(int(arr_dk[arr_dk.shape[0] // 2, arr_dk.shape[1] // 2, 3]), 220)

        # 4. Polaroid white-framed colorful photo (20px white border + sky/grass + subject)
        pol = np.full((340, 340, 3), 255, dtype=np.uint8)
        yy, xx = np.mgrid[20:320, 20:320]
        pol[20:170, 20:320] = [100, 175, 235]
        pol[170:320, 20:320] = [70, 145, 65]
        pol_im = Image.fromarray(pol, "RGB")
        ImageDraw.Draw(pol_im).ellipse([105, 95, 235, 245], fill=(215, 45, 55))
        pol_path = os.path.join(self.tmp_dir, "polaroid_photo.png")
        pol_cut = os.path.join(self.tmp_dir, "polaroid_cut.png")
        pol_im.save(pol_path, "PNG")
        res_pol, rc_pol = run_engine_cli(self.tmp_dir, {
            "mode": "contour",
            "image_path": pol_path,
            "px_per_pt": 1.0,
            "offset_mm": 0.0,
            "smoothness": 3,
            "bg_mode": "ai",
            "save_cutout_path": pol_cut,
        })
        self.assertEqual(rc_pol, 0)
        self.assertGreaterEqual(res_pol["count"], 1)
        nb_pol = res_pol["cutout_norm_bounds"]
        self.assertGreater(nb_pol[0], 0.15, f"Polaroid border + sky margin must be removed, got {nb_pol}")
        self.assertLess(nb_pol[2], 0.85, f"Polaroid border + sky margin must be removed, got {nb_pol}")

        # 5. Subject with interior hole on textured background with include_holes=True
        ring_bg = Image.new("RGB", (340, 340), (145, 152, 160))
        rr = ImageDraw.Draw(ring_bg)
        rr.ellipse([70, 70, 270, 270], fill=(225, 85, 35))
        rr.ellipse([125, 125, 215, 215], fill=(145, 152, 160))
        ring_path = os.path.join(self.tmp_dir, "ring_textured.png")
        ring_bg.save(ring_path, "PNG")
        res_rg, rc_rg = run_engine_cli(self.tmp_dir, {
            "mode": "contour",
            "image_path": ring_path,
            "px_per_pt": 1.0,
            "offset_mm": 0.0,
            "smoothness": 3,
            "bg_mode": "ai",
            "include_holes": True,
        })
        self.assertEqual(rc_rg, 0)
        self.assertTrue(any(p["isHole"] for p in res_rg["paths"]), "Expected interior hole contour inside textured ring")

        # 6. Real NADIYAH multi-part sticker with small floating stars
        uploaded_sticker = r"C:\Users\Dell\.gemini\antigravity\brain\7a2dbee8-1c84-45ea-924b-674ef7e7e561\.user_uploaded\media_1795288784815_3d3c9736.jpg"
        if os.path.exists(uploaded_sticker):
            st_path = os.path.join(self.tmp_dir, "nadiyah_sticker.png")
            st_cut = os.path.join(self.tmp_dir, "nadiyah_cut.png")
            with Image.open(uploaded_sticker) as src_s:
                sw, sh = src_s.size
                src_s.convert("RGBA").crop((int(sw * 0.01), int(sh * 0.14), int(sw * 0.34), int(sh * 0.72))).save(st_path, "PNG")
            res_st, rc_st = run_engine_cli(self.tmp_dir, {
                "mode": "contour",
                "image_path": st_path,
                "px_per_pt": 1.0,
                "offset_mm": 1.0,
                "smoothness": 4,
                "bg_mode": "ai",
                "save_cutout_path": st_cut,
            })
            self.assertEqual(rc_st, 0)
            self.assertGreaterEqual(res_st["count"], 1)
            with Image.open(st_cut) as im_st:
                arr_st = np.array(im_st)
                self.assertEqual(int(arr_st[1, 1, 3]), 0)
                self.assertGreater(int(arr_st[arr_st.shape[0] // 2, arr_st.shape[1] // 2, 3]), 200)

    def test_1k_micro_detail_floral_tips_notches_and_zero_poke_through(self):
        # 1200x1200 synthetic pastel floral wreath with non-overlapping sharp pointed leaf tips,
        # explicit open V-notches, soft watercolor edges, and 3 small detached floral buds/stars.
        w, h = 1200, 1200
        cx, cy = 600.0, 600.0
        img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)

        # Core pastel watercolor petal rim (pale cream/blush tones)
        draw.ellipse([cx - 280, cy - 280, cx + 280, cy + 280], fill=(244, 238, 234, 255))
        draw.ellipse([cx - 220, cy - 220, cx + 220, cy + 220], fill=(238, 205, 200, 255))

        # 12 pairs of non-overlapping narrow pointed leaf tips + open V-notches around the perimeter
        tip_points = []
        notch_valleys = []
        for k in range(12):
            ang1 = k * (2.0 * math.pi / 12.0)
            ang2 = ang1 + 0.14
            for ang_i, r_tip, half_w in ((ang1, 355.0, 11.0), (ang2, 343.0, 9.0)):
                nx, ny = math.cos(ang_i), math.sin(ang_i)
                tx, ty = -ny, nx
                base_r = 270.0
                p_left = (cx + base_r * nx + half_w * tx, cy + base_r * ny + half_w * ty)
                p_right = (cx + base_r * nx - half_w * tx, cy + base_r * ny - half_w * ty)
                p_tip = (cx + r_tip * nx, cy + r_tip * ny)
                draw.polygon([p_left, p_tip, p_right], fill=(165, 148, 138, 255))
                tip_points.append(p_tip)

            # Explicit open 8px-mouth V-notch carved straight into rim between leaf pairs
            ang_mid = 0.5 * (ang1 + ang2)
            mx, my = math.cos(ang_mid), math.sin(ang_mid)
            mtx, mty = -my, mx
            wedge = [
                (cx + 252.0 * mx, cy + 252.0 * my),
                (cx + 310.0 * mx + 4.0 * mtx, cy + 310.0 * my + 4.0 * mty),
                (cx + 310.0 * mx - 4.0 * mtx, cy + 310.0 * my - 4.0 * mty),
            ]
            draw.polygon(wedge, fill=(0, 0, 0, 0))
            notch_valleys.append((cx + 252.0 * mx, cy + 252.0 * my))

        # Subtle anti-aliased pastel edge fringe outside solid mask (leaves V-notches crisp)
        arr = np.array(img)
        blurred_a = cv2.GaussianBlur(arr[:, :, 3].astype(np.float32), (3, 3), 0.5)
        arr[:, :, 3] = np.where(arr[:, :, 3] > 0, arr[:, :, 3], np.clip(np.round(blurred_a * 0.45), 0, 255).astype(np.uint8))
        halo = (arr[:, :, 3] > 0) & (arr[:, :, 3] < 220)
        arr[halo, :3] = [243, 238, 234]

        # 3 small detached floral buds/stars (~16x16 px) around the bouquet
        bud_centers = [(190, 210), (1010, 220), (980, 985)]
        yy_b, xx_b = np.ogrid[:h, :w]
        for bx, by in bud_centers:
            dist_b = np.hypot(xx_b - bx, yy_b - by)
            arr[dist_b <= 8.2] = [228, 175, 165, 255]

        bouquet_path = os.path.join(self.tmp_dir, "pastel_floral_wreath.png")
        Image.fromarray(arr, "RGBA").save(bouquet_path, "PNG")
        visible_fg = arr[:, :, 3] >= 20
        d_from_fg = cv2.distanceTransform((~visible_fg).astype(np.uint8), cv2.DIST_L2, 5)

        # Ground-truth raw baseline at smoothness=0
        res_0, rc_0 = run_engine_cli(self.tmp_dir, {
            "mode": "contour",
            "image_path": bouquet_path,
            "px_per_pt": 1.0,
            "offset_mm": 0.0,
            "smoothness": 0,
            "bg_mode": "none",
            "include_holes": False,
        })
        self.assertEqual(rc_0, 0)
        main_0 = sample_bezier_points(res_0["paths"][0]["points"], samples_per_seg=40) * np.array([w, h])
        baseline_valley_max = max(
            float(np.min(np.hypot(main_0[:, 0] - vx, main_0[:, 1] - vy)))
            for vx, vy in notch_valleys
        )

        for sm in (3, 4):
            res, rc = run_engine_cli(self.tmp_dir, {
                "mode": "contour",
                "image_path": bouquet_path,
                "px_per_pt": 1.0,
                "offset_mm": 0.0,
                "smoothness": sm,
                "bg_mode": "none",
                "include_holes": False,
            })
            self.assertEqual(rc, 0)
            self.assertTrue(res["ok"])
            self.assertGreaterEqual(res["count"], 4, f"Expected main wreath + 3 small detached buds at smoothness={sm}, got {res['count']}")

            contour_fill = np.zeros((h, w), dtype=np.uint8)
            all_curve_pts = []
            for p_obj in res["paths"]:
                c_pts = sample_bezier_points(p_obj["points"], samples_per_seg=40)
                px_pts = np.column_stack([c_pts[:, 0] * w, c_pts[:, 1] * h])
                all_curve_pts.append(px_pts)
                cv2.fillPoly(contour_fill, [np.round(px_pts).astype(np.int32)], 255)

            # 1. >=99.3% of visible artwork (alpha >= 20) enclosed by 0mm contour (+1px tolerance)
            tol_fill = cv2.dilate(contour_fill, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))) > 0
            covered_frac = float(np.mean(tol_fill[visible_fg]))
            self.assertGreaterEqual(
                covered_frac,
                0.993,
                f"Expected >=99.3% visible artwork inside 0mm contour (smoothness={sm}), got {covered_frac:.4f}",
            )

            # 2. Every sharp leaf tip reaches within <=1.2px of the main Bezier curve (zero chopped tips)
            main_curve = all_curve_pts[0]
            for tx_p, ty_p in tip_points:
                min_d = float(np.min(np.hypot(main_curve[:, 0] - tx_p, main_curve[:, 1] - ty_p)))
                self.assertLessEqual(
                    min_d,
                    1.2,
                    f"Sharp leaf tip at ({tx_p:.1f},{ty_p:.1f}) chopped! min dist={min_d:.2f}px (smoothness={sm})",
                )

            # 3. V-notch valleys show zero bridging vs raw smoothness=0 baseline
            valley_max = max(
                float(np.min(np.hypot(main_curve[:, 0] - vx, main_curve[:, 1] - vy)))
                for vx, vy in notch_valleys
            )
            self.assertLessEqual(
                valley_max,
                baseline_valley_max + 1.0,
                f"Deep V-notch bridged! valley_max={valley_max:.2f}px vs baseline={baseline_valley_max:.2f}px (smoothness={sm})",
            )

            # 4. Zero outward S-curve overshoot/wiggles at 0mm offset
            max_out_overshoot = 0.0
            for px_pts in all_curve_pts:
                xi = np.clip(np.round(px_pts[:, 0]).astype(np.int32), 0, w - 1)
                yi = np.clip(np.round(px_pts[:, 1]).astype(np.int32), 0, h - 1)
                max_out_overshoot = max(max_out_overshoot, float(np.max(d_from_fg[yi, xi])))
            self.assertLessEqual(
                max_out_overshoot,
                2.5,
                f"Contour overshot outward into background by {max_out_overshoot:.2f}px (smoothness={sm})",
            )

        # Also test 1.5mm positive offset expansion with smoothness=3
        res_off, rc_off = run_engine_cli(self.tmp_dir, {
            "mode": "contour",
            "image_path": bouquet_path,
            "px_per_pt": 1.0,
            "offset_mm": 1.5,
            "smoothness": 3,
            "bg_mode": "none",
            "include_holes": False,
        })
        self.assertEqual(rc_off, 0)
        off_fill = np.zeros((h, w), dtype=np.uint8)
        for p_obj in res_off["paths"]:
            c_pts = sample_bezier_points(p_obj["points"], samples_per_seg=40)
            px_pts = np.column_stack([c_pts[:, 0] * w, c_pts[:, 1] * h])
            cv2.fillPoly(off_fill, [np.round(px_pts).astype(np.int32)], 255)
        self.assertGreaterEqual(float(np.mean((off_fill > 0)[visible_fg])), 0.998)

    def test_1l_merge_shapes_separate_vs_unified_complex_suite(self):
        # 1. User's real multi-object photo (baby + floating plate) in 'white' mode
        uploaded_baby = r"C:\Users\Dell\.gemini\antigravity\brain\7a2dbee8-1c84-45ea-924b-674ef7e7e561\.user_uploaded\media_1795340956243_9db26e23.jpg"
        baby_path = os.path.join(self.tmp_dir, "baby_plate.png")
        if os.path.exists(uploaded_baby):
            with Image.open(uploaded_baby) as src_b:
                bw, bh = src_b.size
                src_b.convert("RGBA").crop((0, 0, bw, int(bh * 0.90))).save(baby_path, "PNG")
        else:
            bw, bh = 600, 360
            im_b = Image.new("RGBA", (bw, bh), (255, 255, 255, 255))
            db = ImageDraw.Draw(im_b)
            db.polygon([(80, 40), (520, 40), (560, 300), (430, 320), (300, 190), (170, 320), (40, 300)], fill=(185, 175, 180, 255))
            db.ellipse([235, 240, 365, 315], fill=(220, 215, 210, 255))
            im_b.save(baby_path, "PNG")

        with Image.open(baby_path) as bim:
            bw, bh = bim.size
            b_arr = np.array(bim)
        # Foreground mask matching white-bg extraction for ground truth coverage
        b_fg = (np.max(255 - b_arr[:, :, :3].astype(np.int16), axis=2) > 22)
        baby_cut_sep = os.path.join(self.tmp_dir, "baby_sep_cutout.png")
        res_sep, rc_sep = run_engine_cli(self.tmp_dir, {
            "mode": "contour", "image_path": baby_path, "px_per_pt": 1.0,
            "offset_mm": 0.0, "smoothness": 3, "bg_mode": "white",
            "merge_shapes": False, "save_cutout_path": baby_cut_sep,
        })
        self.assertEqual(rc_sep, 0)
        self.assertEqual(res_sep["count"], 2, f"Expected 2 separate contours (baby + plate), got {res_sep['count']}")

        baby_cut = os.path.join(self.tmp_dir, "baby_unified_cutout.png")
        res_uni, rc_uni = run_engine_cli(self.tmp_dir, {
            "mode": "contour", "image_path": baby_path, "px_per_pt": 1.0,
            "offset_mm": 0.0, "smoothness": 3, "bg_mode": "white",
            "merge_shapes": True, "save_cutout_path": baby_cut,
        })
        self.assertEqual(rc_uni, 0)
        self.assertEqual(res_uni["count"], 1, f"Expected 1 unified contour, got {res_uni['count']}")
        u_fill = np.zeros((bh, bw), dtype=np.uint8)
        c_pts = sample_bezier_points(res_uni["paths"][0]["points"], samples_per_seg=40)
        cv2.fillPoly(u_fill, [np.column_stack([c_pts[:, 0] * bw, c_pts[:, 1] * bh]).round().astype(np.int32)], 255)
        tol_u = cv2.dilate(u_fill, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))) > 0
        # Check bottom half (where both plate & legs live) + overall coverage >= 99.0%
        self.assertGreaterEqual(float(np.mean(tol_u[b_fg & (np.arange(bh)[:, None] > bh * 0.45)])), 0.990)
        # Cutout PNG must be identical to separate mode (transparent gap must NEVER be polluted by contour bridge)
        with Image.open(baby_cut_sep) as im_bs, Image.open(baby_cut) as im_bc:
            self.assertTrue(np.array_equal(np.array(im_bs), np.array(im_bc)), "Cutout PNG must stay identical when merge_shapes=True")

        # 2. Concave Crescent + Floating 5-Point Star Inside Its Curve (preserves concavity, no convex-hull bloat)
        cw, ch = 500, 500
        cr_img = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        dcr = ImageDraw.Draw(cr_img)
        dcr.ellipse([70, 60, 430, 420], fill=(35, 110, 210, 255))
        dcr.ellipse([175, 115, 480, 365], fill=(0, 0, 0, 0))
        star_pts = []
        for k in range(10):
            ang = k * math.pi / 5.0 - math.pi / 2.0
            rad = 42.0 if (k % 2 == 0) else 17.0
            star_pts.append((295.0 + rad * math.cos(ang), 240.0 + rad * math.sin(ang)))
        dcr.polygon(star_pts, fill=(240, 175, 40, 255))
        crescent_path = os.path.join(self.tmp_dir, "crescent_star.png")
        cr_img.save(crescent_path, "PNG")
        cr_fg = np.array(cr_img)[:, :, 3] >= 16

        res_c_sep, _ = run_engine_cli(self.tmp_dir, {
            "mode": "contour", "image_path": crescent_path, "px_per_pt": 1.0,
            "offset_mm": 0.0, "smoothness": 3, "bg_mode": "none", "merge_shapes": False,
        })
        self.assertEqual(res_c_sep["count"], 2)

        res_c_uni, _ = run_engine_cli(self.tmp_dir, {
            "mode": "contour", "image_path": crescent_path, "px_per_pt": 1.0,
            "offset_mm": 0.0, "smoothness": 3, "bg_mode": "none", "merge_shapes": True,
        })
        self.assertEqual(res_c_uni["count"], 1)
        c_cr = sample_bezier_points(res_c_uni["paths"][0]["points"], 40)
        poly_cr = np.column_stack([c_cr[:, 0] * cw, c_cr[:, 1] * ch]).round().astype(np.int32)
        cr_fill = np.zeros((ch, cw), dtype=np.uint8)
        cv2.fillPoly(cr_fill, [poly_cr], 255)
        self.assertGreaterEqual(float(np.mean((cv2.dilate(cr_fill, np.ones((3, 3), np.uint8)) > 0)[cr_fg])), 0.993)
        hull = cv2.convexHull(poly_cr)
        hull_area = float(cv2.contourArea(hull))
        uni_area = float(cv2.contourArea(poly_cr))
        self.assertLess(uni_area, 0.85 * hull_area, f"Unified contour bloated like convex hull: {uni_area:.0f} vs hull {hull_area:.0f}")

        # 3. Complex Multi-Part Word/Letters + 14 Floating Dots (18 disconnected pieces, 900x400)
        mw, mh = 900, 400
        m_img = Image.new("RGBA", (mw, mh), (0, 0, 0, 0))
        dm = ImageDraw.Draw(m_img)
        for lx in (90, 290, 500, 710):
            dm.rounded_rectangle([lx, 175, lx + 110, 295], radius=22, fill=(45, 55, 85, 255))
        for dx, dy in [
            (110, 120), (145, 105), (180, 120), (315, 115), (345, 85), (375, 115),
            (535, 110), (575, 110), (740, 105), (775, 125), (235, 235), (445, 235),
            (650, 235), (840, 235),
        ]:
            dm.ellipse([dx - 11, dy - 11, dx + 11, dy + 11], fill=(220, 90, 60, 255))
        multi_path = os.path.join(self.tmp_dir, "word_14_dots.png")
        m_img.save(multi_path, "PNG")
        m_fg = np.array(m_img)[:, :, 3] >= 16

        res_m_sep, _ = run_engine_cli(self.tmp_dir, {
            "mode": "contour", "image_path": multi_path, "px_per_pt": 1.0,
            "offset_mm": 0.0, "smoothness": 3, "bg_mode": "none", "merge_shapes": False,
        })
        self.assertGreaterEqual(res_m_sep["count"], 15)

        for off_val, min_cov in ((0.0, 0.992), (2.0, 0.998)):
            res_m_uni, rc_mu = run_engine_cli(self.tmp_dir, {
                "mode": "contour", "image_path": multi_path, "px_per_pt": 1.0,
                "offset_mm": off_val, "smoothness": 3, "bg_mode": "none", "merge_shapes": True,
            })
            self.assertEqual(rc_mu, 0)
            self.assertEqual(res_m_uni["count"], 1, f"18-piece word+dots unified failed at offset={off_val}: got {res_m_uni['count']}")
            m_fill = np.zeros((mh, mw), dtype=np.uint8)
            c_m = sample_bezier_points(res_m_uni["paths"][0]["points"], 40)
            cv2.fillPoly(m_fill, [np.column_stack([c_m[:, 0] * mw, c_m[:, 1] * mh]).round().astype(np.int32)], 255)
            self.assertGreaterEqual(float(np.mean((cv2.dilate(m_fill, np.ones((3, 3), np.uint8)) > 0)[m_fg])), min_cov)

        # 4. Far-Apart Shapes (140px gap between detailed jagged leaf cluster on left & star badge on right)
        fw, fh = 800, 420
        f_img = Image.new("RGBA", (fw, fh), (0, 0, 0, 0))
        df = ImageDraw.Draw(f_img)
        lcx, lcy = 180.0, 210.0
        df.ellipse([lcx - 70, lcy - 70, lcx + 70, lcy + 70], fill=(80, 140, 85, 255))
        far_left_tips = []
        for a_deg in (120, 160, 200, 240):
            ar = math.radians(a_deg)
            nx, ny = math.cos(ar), math.sin(ar)
            tx, ty = -ny, nx
            tip = (lcx + 125.0 * nx, lcy + 125.0 * ny)
            df.polygon([(lcx + 60.0 * nx + 11.0 * tx, lcy + 60.0 * ny + 11.0 * ty), tip, (lcx + 60.0 * nx - 11.0 * tx, lcy + 60.0 * ny - 11.0 * ty)], fill=(60, 120, 65, 255))
            far_left_tips.append(tip)
        # Badge 140px away on the right (x starts at ~390 vs left x ending at ~250 -> ~140px gap)
        rcx, rcy = 500.0, 210.0
        badge_pts = []
        for k in range(12):
            ang = k * math.pi / 6.0
            rad = 110.0 if (k % 2 == 0) else 72.0
            badge_pts.append((rcx + rad * math.cos(ang), rcy + rad * math.sin(ang)))
        df.polygon(badge_pts, fill=(215, 70, 65, 255))
        far_path = os.path.join(self.tmp_dir, "far_leaf_star.png")
        f_img.save(far_path, "PNG")

        res_f_sep, _ = run_engine_cli(self.tmp_dir, {
            "mode": "contour", "image_path": far_path, "px_per_pt": 1.0,
            "offset_mm": 0.0, "smoothness": 3, "bg_mode": "none", "merge_shapes": False,
        })
        self.assertEqual(res_f_sep["count"], 2)

        res_f_uni, _ = run_engine_cli(self.tmp_dir, {
            "mode": "contour", "image_path": far_path, "px_per_pt": 1.0,
            "offset_mm": 0.0, "smoothness": 3, "bg_mode": "none", "merge_shapes": True,
        })
        self.assertEqual(res_f_uni["count"], 1)
        cf_px = sample_bezier_points(res_f_uni["paths"][0]["points"], 40) * np.array([fw, fh])
        for tx_p, ty_p in far_left_tips:
            self.assertLessEqual(float(np.min(np.hypot(cf_px[:, 0] - tx_p, cf_px[:, 1] - ty_p))), 1.2)

        # 5. Concentric Donut/Ring + Floating Island Inside Hole (include_holes False & True)
        rw, rh = 440, 440
        yy_r, xx_r = np.ogrid[:rh, :rw]
        dist_r = np.hypot(xx_r - 220.0, yy_r - 220.0)
        ring_arr = np.zeros((rh, rw, 4), dtype=np.uint8)
        ring_arr[(dist_r >= 100) & (dist_r <= 170)] = [30, 145, 130, 255]
        ring_arr[dist_r <= 42] = [230, 115, 45, 255]
        ring_is_path = os.path.join(self.tmp_dir, "ring_plus_island.png")
        Image.fromarray(ring_arr, "RGBA").save(ring_is_path, "PNG")

        res_r_nh_sep, _ = run_engine_cli(self.tmp_dir, {
            "mode": "contour", "image_path": ring_is_path, "px_per_pt": 1.0,
            "offset_mm": 0.0, "smoothness": 3, "bg_mode": "none", "include_holes": False, "merge_shapes": False,
        })
        self.assertEqual(res_r_nh_sep["count"], 2)

        res_r_nh_uni, _ = run_engine_cli(self.tmp_dir, {
            "mode": "contour", "image_path": ring_is_path, "px_per_pt": 1.0,
            "offset_mm": 0.0, "smoothness": 3, "bg_mode": "none", "include_holes": False, "merge_shapes": True,
        })
        self.assertEqual(res_r_nh_uni["count"], 1)

        res_r_h_uni, _ = run_engine_cli(self.tmp_dir, {
            "mode": "contour", "image_path": ring_is_path, "px_per_pt": 1.0,
            "offset_mm": 0.0, "smoothness": 3, "bg_mode": "none", "include_holes": True, "merge_shapes": True,
        })
        outer_r = [p for p in res_r_h_uni["paths"] if not p["isHole"]]
        hole_r = [p for p in res_r_h_uni["paths"] if p["isHole"]]
        self.assertEqual(len(outer_r), 1)
        self.assertGreaterEqual(len(hole_r), 1)

        # 6. Negative offset (-0.8mm), Stretched aspect ratio (w_pt != h_pt), & AI mode on multi-object textured bg
        res_neg_u, rc_nu = run_engine_cli(self.tmp_dir, {
            "mode": "contour", "image_path": crescent_path, "px_per_pt": 1.0,
            "offset_mm": -0.8, "smoothness": 3, "bg_mode": "none", "merge_shapes": True,
        })
        self.assertEqual(rc_nu, 0)
        self.assertEqual(res_neg_u["count"], 1)

        res_str_u, rc_su = run_engine_cli(self.tmp_dir, {
            "mode": "contour", "image_path": multi_path, "px_per_pt": 0.0,
            "w_pt": 12.0 * 28.3464567, "h_pt": 6.0 * 28.3464567,
            "offset_mm": 1.5, "smoothness": 3, "bg_mode": "none", "merge_shapes": True,
        })
        self.assertEqual(rc_su, 0)
        self.assertEqual(res_str_u["count"], 1)

        rng = np.random.default_rng(19)
        aw, ah = 460, 320
        yy_a, xx_a = np.mgrid[:ah, :aw]
        tex = (142 + 0.04 * xx_a - 0.03 * yy_a + rng.normal(0.0, 2.5, (ah, aw))).clip(115, 175).astype(np.uint8)
        ai_im = Image.fromarray(np.stack([tex, tex, tex], axis=-1), "RGB")
        dai = ImageDraw.Draw(ai_im)
        dai.ellipse([65, 75, 195, 245], fill=(215, 45, 50))
        dai.rectangle([265, 85, 395, 235], fill=(35, 95, 215))
        ai_multi_path = os.path.join(self.tmp_dir, "ai_multi_textured.png")
        ai_im.save(ai_multi_path, "PNG")

        res_ai_sep, _ = run_engine_cli(self.tmp_dir, {
            "mode": "contour", "image_path": ai_multi_path, "px_per_pt": 1.0,
            "offset_mm": 0.0, "smoothness": 3, "bg_mode": "ai", "merge_shapes": False,
        })
        self.assertEqual(len([p for p in res_ai_sep["paths"] if not p["isHole"]]), 2)

        res_ai_uni, _ = run_engine_cli(self.tmp_dir, {
            "mode": "contour", "image_path": ai_multi_path, "px_per_pt": 1.0,
            "offset_mm": 0.0, "smoothness": 3, "bg_mode": "ai", "merge_shapes": True,
        })
        self.assertEqual(len([p for p in res_ai_uni["paths"] if not p["isHole"]]), 1)

    def test_1m_ai_detached_parts_rescue_and_smooth_outer_envelope(self):
        """AI mode rescues detached elements on solid bg + envelope mode wraps multiple parts cleanly."""
        # 1. Clean birthday-style white-BG sticker (central subject + 2 blue stars left + 3 red bolts right)
        sw, sh = 540, 620
        sb = Image.new("RGB", (sw, sh), (255, 255, 255))
        ds = ImageDraw.Draw(sb)
        # Central subject (hat + head/face + dark hoodie torso so BiRefNet anchors on central figure)
        ds.polygon([(270, 55), (218, 195), (322, 195)], fill=(235, 225, 115))
        ds.ellipse([222, 185, 318, 295], fill=(195, 145, 110))
        ds.ellipse([242, 222, 256, 234], fill=(35, 25, 20))
        ds.ellipse([284, 222, 298, 234], fill=(35, 25, 20))
        ds.arc([252, 252, 288, 274], 0, 180, fill=(90, 40, 35), width=3)
        ds.rounded_rectangle([145, 295, 395, 560], radius=52, fill=(28, 30, 36))

        part_centers = [(270, 400)]
        # 2 floating blue stars on the left
        for scx, scy, sr in ((78.0, 295.0, 34.0), (74.0, 415.0, 22.0)):
            spts = []
            for k in range(10):
                ang = k * math.pi / 5.0 - math.pi / 2.0
                rad = sr if (k % 2 == 0) else (sr * 0.44)
                spts.append((scx + rad * math.cos(ang), scy + rad * math.sin(ang)))
            ds.polygon(spts, fill=(25, 65, 130))
            part_centers.append((int(scx), int(scy)))

        # 3 floating red lightning bolts on the right
        for bx, by, sc in ((408, 215, 1.0), (442, 278, 0.85), (470, 325, 1.0)):
            bolt = [
                (bx + 18 * sc, by), (bx + 42 * sc, by), (bx + 24 * sc, by + 24 * sc),
                (bx + 40 * sc, by + 24 * sc), (bx + 8 * sc, by + 54 * sc),
                (bx + 16 * sc, by + 30 * sc), (bx, by + 30 * sc),
            ]
            ds.polygon(bolt, fill=(215, 55, 45))
            part_centers.append((int(bx + 20 * sc), int(by + 26 * sc)))

        sb_path = os.path.join(self.tmp_dir, "birthday_clean.png")
        sb.save(sb_path, "PNG")
        sb_arr = np.array(sb)
        sb_fg = np.max(255 - sb_arr.astype(np.int16), axis=2) > 25

        cutout_path = os.path.join(self.tmp_dir, "birthday_cutout.png")
        res_sep, rc_sep = run_engine_cli(self.tmp_dir, {
            "mode": "contour", "image_path": sb_path, "px_per_pt": 1.0,
            "offset_mm": 0.0, "smoothness": 3, "bg_mode": "ai",
            "merge_mode": "separate", "save_cutout_path": cutout_path,
        })
        self.assertEqual(rc_sep, 0)
        outer_sep = [p for p in res_sep["paths"] if not p["isHole"]]
        self.assertGreaterEqual(len(outer_sep), 5, f"AI dropped floating parts on white bg: count={len(outer_sep)}")

        # Cutout PNG must preserve opaque rescued stars/bolts while stripping white corner background
        self.assertTrue(os.path.exists(cutout_path))
        bounds = res_sep["cutout_norm_bounds"]
        self.assertIsNotNone(bounds)
        with Image.open(cutout_path) as cim:
            c_arr = np.array(cim.convert("RGBA"))
            ch_c, cw_c = c_arr.shape[:2]
            cx0, cy0, cx1, cy1 = [b * d for b, d in zip(bounds, (sw, sh, sw, sh))]
            for pcx, pcy in part_centers:
                lx = int(np.clip(round((pcx - cx0) * cw_c / max(1.0, cx1 - cx0)), 0, cw_c - 1))
                ly = int(np.clip(round((pcy - cy0) * ch_c / max(1.0, cy1 - cy0)), 0, ch_c - 1))
                self.assertGreaterEqual(int(c_arr[ly, lx, 3]), 200, f"Rescued part lost opacity at {(pcx, pcy)}")

        res_uni, rc_uni = run_engine_cli(self.tmp_dir, {
            "mode": "contour", "image_path": sb_path, "px_per_pt": 1.0,
            "offset_mm": 0.0, "smoothness": 3, "bg_mode": "ai", "merge_mode": "unified",
        })
        self.assertEqual(rc_uni, 0)
        self.assertEqual(len([p for p in res_uni["paths"] if not p["isHole"]]), 1)

        for off_val in (0.0, 2.0):
            res_env, rc_env = run_engine_cli(self.tmp_dir, {
                "mode": "contour", "image_path": sb_path, "px_per_pt": 1.0,
                "offset_mm": off_val, "smoothness": 3, "bg_mode": "ai", "merge_mode": "envelope",
            })
            self.assertEqual(rc_env, 0)
            outer_env = [p for p in res_env["paths"] if not p["isHole"]]
            self.assertEqual(len(outer_env), 1, f"Envelope must produce 1 outer contour at offset={off_val}")
            c_env = sample_bezier_points(outer_env[0]["points"], 40)
            self.assertTrue(np.all(np.isfinite(c_env)))
            poly_env = np.column_stack([c_env[:, 0] * sw, c_env[:, 1] * sh]).round().astype(np.int32)
            env_fill = np.zeros((sh, sw), dtype=np.uint8)
            cv2.fillPoly(env_fill, [poly_env], 255)
            cov = float(np.mean((cv2.dilate(env_fill, np.ones((3, 3), np.uint8)) > 0)[sb_fg]))
            self.assertGreaterEqual(cov, 0.995, f"Envelope missed part at offset={off_val}: cov={cov:.4f}")
            env_area = float(cv2.contourArea(poly_env))
            self.assertLess(env_area, 0.92 * float(sw * sh))

        # Optional real uploaded screenshot crop (stars + bolts + portrait)
        uploaded_bday = r"C:\Users\Dell\.gemini\antigravity\brain\7a2dbee8-1c84-45ea-924b-674ef7e7e561\.user_uploaded\media_1795344075834_045ff208.jpg"
        if os.path.exists(uploaded_bday):
            with Image.open(uploaded_bday) as ub:
                uw, uh = ub.size
                crop_b = ub.convert("RGBA").crop((int(uw * 0.036), int(uh * 0.105), int(uw * 0.596), int(uh * 0.972)))
                ub_path = os.path.join(self.tmp_dir, "real_birthday_crop.png")
                crop_b.save(ub_path, "PNG")
            r_real_sep, _ = run_engine_cli(self.tmp_dir, {
                "mode": "contour", "image_path": ub_path, "px_per_pt": 1.0,
                "offset_mm": 0.0, "smoothness": 3, "bg_mode": "ai", "merge_mode": "separate",
            })
            self.assertGreaterEqual(len([p for p in r_real_sep["paths"] if not p["isHole"]]), 4)
            r_real_env, _ = run_engine_cli(self.tmp_dir, {
                "mode": "contour", "image_path": ub_path, "px_per_pt": 1.0,
                "offset_mm": 0.0, "smoothness": 3, "bg_mode": "ai", "merge_mode": "envelope",
            })
            self.assertEqual(len([p for p in r_real_env["paths"] if not p["isHole"]]), 1)

        # 2. Complex 6-part transparent sticker around center (crown top, 2 stars left, 2 bolts right, center)
        cw2, ch2 = 640, 560
        c_im = Image.new("RGBA", (cw2, ch2), (0, 0, 0, 0))
        dc = ImageDraw.Draw(c_im)
        dc.ellipse([215, 195, 425, 455], fill=(60, 120, 210, 255))
        dc.polygon([(260, 145), (275, 85), (305, 125), (320, 75), (335, 125), (365, 85), (380, 145)], fill=(240, 185, 45, 255))
        for cx_s, cy_s, r_s in ((105, 255, 36), (110, 390, 24), (520, 250, 32), (535, 385, 28)):
            dc.ellipse([cx_s - r_s, cy_s - r_s, cx_s + r_s, cy_s + r_s], fill=(225, 80, 70, 255))
        ring_around_path = os.path.join(self.tmp_dir, "around_6_parts.png")
        c_im.save(ring_around_path, "PNG")
        ring_fg = np.array(c_im)[:, :, 3] >= 16

        for off_v in (0.0, 2.0):
            r_ar, rc_ar = run_engine_cli(self.tmp_dir, {
                "mode": "contour", "image_path": ring_around_path, "px_per_pt": 1.0,
                "offset_mm": off_v, "smoothness": 3, "bg_mode": "none", "merge_mode": "envelope",
            })
            self.assertEqual(rc_ar, 0)
            self.assertEqual(len([p for p in r_ar["paths"] if not p["isHole"]]), 1)
            c_ar = sample_bezier_points(r_ar["paths"][0]["points"], 40)
            ar_fill = np.zeros((ch2, cw2), dtype=np.uint8)
            cv2.fillPoly(ar_fill, [np.column_stack([c_ar[:, 0] * cw2, c_ar[:, 1] * ch2]).round().astype(np.int32)], 255)
            self.assertGreaterEqual(float(np.mean((cv2.dilate(ar_fill, np.ones((3, 3), np.uint8)) > 0)[ring_fg])), 0.995)

        # 3. Ultra-distant islands across opposite corners (gap > 2 * r_cap): fallback still guarantees 1 contour
        dw, dh = 760, 520
        d_im = Image.new("RGBA", (dw, dh), (0, 0, 0, 0))
        dd = ImageDraw.Draw(d_im)
        dd.rounded_rectangle([40, 40, 150, 150], radius=16, fill=(40, 170, 110, 255))
        dd.ellipse([610, 370, 720, 480], fill=(210, 80, 140, 255))
        far_env_path = os.path.join(self.tmp_dir, "ultra_far_env.png")
        d_im.save(far_env_path, "PNG")
        res_far_env, _ = run_engine_cli(self.tmp_dir, {
            "mode": "contour", "image_path": far_env_path, "px_per_pt": 1.0,
            "offset_mm": 0.0, "smoothness": 3, "bg_mode": "none", "merge_mode": "envelope",
        })
        self.assertEqual(res_far_env["count"], 1, "Ultra-distant islands in envelope mode must still produce 1 contour")

        # 4. Single connected 5-point star with merge_mode="envelope": must NOT bloat or alter area
        sw1, sh1 = 400, 400
        s1_im = Image.new("RGBA", (sw1, sh1), (0, 0, 0, 0))
        ds1 = ImageDraw.Draw(s1_im)
        s1_pts = []
        for k in range(10):
            ang = k * math.pi / 5.0 - math.pi / 2.0
            rad = 135.0 if (k % 2 == 0) else 58.0
            s1_pts.append((200.0 + rad * math.cos(ang), 200.0 + rad * math.sin(ang)))
        ds1.polygon(s1_pts, fill=(45, 135, 225, 255))
        single_star_path = os.path.join(self.tmp_dir, "single_star.png")
        s1_im.save(single_star_path, "PNG")
        r_s1_sep, _ = run_engine_cli(self.tmp_dir, {
            "mode": "contour", "image_path": single_star_path, "px_per_pt": 1.0,
            "offset_mm": 0.0, "smoothness": 3, "bg_mode": "none", "merge_mode": "separate",
        })
        r_s1_env, _ = run_engine_cli(self.tmp_dir, {
            "mode": "contour", "image_path": single_star_path, "px_per_pt": 1.0,
            "offset_mm": 0.0, "smoothness": 3, "bg_mode": "none", "merge_mode": "envelope",
        })
        self.assertEqual(r_s1_env["count"], 1)
        a_sep = float(cv2.contourArea((sample_bezier_points(r_s1_sep["paths"][0]["points"], 32) * 400).astype(np.float32)))
        a_env = float(cv2.contourArea((sample_bezier_points(r_s1_env["paths"][0]["points"], 32) * 400).astype(np.float32)))
        self.assertLess(abs(a_env - a_sep) / max(1.0, a_sep), 0.02, "Single shape in envelope mode must not bloat")

        # 5. Negative inset (-0.5mm) with 3 parts in envelope mode: must still produce 1 contour
        n3_im = Image.new("RGBA", (500, 320), (0, 0, 0, 0))
        dn3 = ImageDraw.Draw(n3_im)
        dn3.ellipse([60, 80, 170, 190], fill=(220, 65, 65, 255))
        dn3.rounded_rectangle([195, 70, 305, 200], radius=20, fill=(65, 145, 220, 255))
        dn3.ellipse([330, 90, 430, 190], fill=(80, 175, 95, 255))
        n3_path = os.path.join(self.tmp_dir, "three_neg_env.png")
        n3_im.save(n3_path, "PNG")
        r_n3_env, _ = run_engine_cli(self.tmp_dir, {
            "mode": "contour", "image_path": n3_path, "px_per_pt": 1.0,
            "offset_mm": -0.5, "smoothness": 3, "bg_mode": "none", "merge_mode": "envelope",
        })
        self.assertEqual(r_n3_env["count"], 1, "Negative inset envelope with 3 shapes must still produce 1 contour")

    def test_1n_ai_white_bordered_sticker_and_outlined_text_attached_to_subject(self):
        """AI & solid modes preserve white-bordered attached text and white-filled outlined letters."""
        from PIL import ImageFont

        # 1. Uploaded CJ sticker (both raw crop and pure-white stretched version)
        uploaded_cj = r"C:\Users\Dell\.gemini\antigravity\brain\7a2dbee8-1c84-45ea-924b-674ef7e7e561\.user_uploaded\media_1795360348455_4fed83a9.jpg"
        if os.path.exists(uploaded_cj):
            with Image.open(uploaded_cj) as src:
                uw, uh = src.size
                cj_crop = src.convert("RGBA").crop((8, 8, uw - 8, uh - 8))
            cj_raw_path = os.path.join(self.tmp_dir, "cj_crop.png")
            cj_crop.save(cj_raw_path, "PNG")

            arr = np.array(cj_crop)
            pure_rgb = np.clip(np.round((arr[:, :, :3].astype(np.float32) / 248.0) * 255.0), 0, 255).astype(np.uint8)
            pure_rgba = np.dstack([pure_rgb, np.full(pure_rgb.shape[:2], 255, dtype=np.uint8)])
            cj_pure_path = os.path.join(self.tmp_dir, "cj_purewhite.png")
            Image.fromarray(pure_rgba, "RGBA").save(cj_pure_path, "PNG")

            for img_p in (cj_raw_path, cj_pure_path):
                for bgm, tol in (("ai", 16), ("white", 16)):
                    modes = (("separate", 0.0), ("unified", 0.0), ("envelope", 0.0), ("envelope", 1.5)) if bgm == "ai" else (("separate", 0.0),)
                    for mm, off_val in modes:
                        res, rc = run_engine_cli(self.tmp_dir, {
                            "mode": "contour", "image_path": img_p, "px_per_pt": 1.0,
                            "offset_mm": off_val, "smoothness": 3,
                            "bg_mode": bgm, "bg_tolerance": tol, "merge_mode": mm,
                        })
                        self.assertEqual(rc, 0)
                        outers = [p for p in res["paths"] if not p["isHole"]]
                        self.assertEqual(len(outers), 1, f"Expected 1 clean contour on {os.path.basename(img_p)} ({bgm}/{mm}), got {len(outers)}")
                        xs = [pt["anchor"][0] for pt in outers[0]["points"]]
                        self.assertLessEqual(min(xs), 0.12, f"Text left edge missed on {os.path.basename(img_p)} ({bgm}/{mm}): min_x={min(xs):.3f}")
                        self.assertGreaterEqual(max(xs), 0.94, f"Subject right edge missed on {os.path.basename(img_p)} ({bgm}/{mm}): max_x={max(xs):.3f}")

        # 2. Synthetic no-shadow white-filled outlined text + dark character on pure [255,255,255] bg
        sw, sh = 700, 480
        syn = Image.new("RGB", (sw, sh), (255, 255, 255))
        ds = ImageDraw.Draw(syn)
        ds.ellipse([445, 75, 535, 175], fill=(35, 24, 16))
        ds.polygon([(380, 185), (605, 185), (650, 340), (595, 455), (320, 455)], fill=(45, 30, 20))
        ds.polygon([(440, 185), (545, 185), (575, 410), (415, 410)], fill=(195, 192, 188))
        font_path = r"C:\Windows\Fonts\arialbd.ttf"
        fnt = ImageFont.truetype(font_path, 34) if os.path.exists(font_path) else ImageFont.load_default()
        ds.text((48, 365), "Ah shit, here we go again.", font=fnt, fill=(255, 255, 255), stroke_width=3, stroke_fill=(15, 15, 15))
        syn_path = os.path.join(self.tmp_dir, "cj_noshadow_syn.png")
        syn.save(syn_path, "PNG")

        syn_arr = np.array(syn)
        syn_stroke_fg = np.max(255 - syn_arr.astype(np.int16), axis=2) > 40

        res_sep, rc_sep = run_engine_cli(self.tmp_dir, {
            "mode": "contour", "image_path": syn_path, "px_per_pt": 1.0,
            "offset_mm": 0.0, "smoothness": 3, "bg_mode": "ai", "merge_mode": "separate",
        })
        self.assertEqual(rc_sep, 0)
        outers_sep = [p for p in res_sep["paths"] if not p["isHole"]]
        self.assertGreaterEqual(len(outers_sep), 3, f"AI failed to rescue outlined white text: count={len(outers_sep)}")
        min_x_sep = min(pt["anchor"][0] for o in outers_sep for pt in o["points"])
        self.assertLessEqual(min_x_sep, 0.10, f"Leftmost letters missed in separate mode: min_x={min_x_sep:.3f}")

        for mm, off_val in (("unified", 0.0), ("envelope", 0.0), ("envelope", 1.5)):
            res_u, rc_u = run_engine_cli(self.tmp_dir, {
                "mode": "contour", "image_path": syn_path, "px_per_pt": 1.0,
                "offset_mm": off_val, "smoothness": 3, "bg_mode": "ai", "merge_mode": mm,
            })
            self.assertEqual(rc_u, 0)
            outers_u = [p for p in res_u["paths"] if not p["isHole"]]
            self.assertEqual(len(outers_u), 1, f"Expected 1 contour for {mm} at offset={off_val}, got {len(outers_u)}")
            c_pts = sample_bezier_points(outers_u[0]["points"], 40)
            poly = np.column_stack([c_pts[:, 0] * sw, c_pts[:, 1] * sh]).round().astype(np.int32)
            fill_u = np.zeros((sh, sw), dtype=np.uint8)
            cv2.fillPoly(fill_u, [poly], 255)
            cov = float(np.mean((cv2.dilate(fill_u, np.ones((3, 3), np.uint8)) > 0)[syn_stroke_fg]))
            self.assertGreaterEqual(cov, 0.990, f"{mm} at offset={off_val} missed strokes/text: cov={cov:.4f}")

    def test_1o_ear_silhouette_exact_zero_offset_and_smooth_positive_cusp(self):
        """0mm silhouette matches ear + concave temple/jaw junctions closely, 2mm rounds cusps smoothly, EXIF 6 transposes."""
        sys.path.insert(0, os.path.join(ROOT_DIR, "python"))
        import image_engine as ie

        h, w = 500, 500
        canvas = np.full((h, w, 3), 255, dtype=np.uint8)
        cv2.ellipse(canvas, (250, 240), (145, 170), 0, 0, 360, (130, 82, 62), -1, cv2.LINE_AA)
        cv2.ellipse(canvas, (98, 265), (26, 40), -18, 0, 360, (115, 68, 52), -1, cv2.LINE_AA)
        cv2.ellipse(canvas, (402, 265), (26, 40), 18, 0, 360, (115, 68, 52), -1, cv2.LINE_AA)
        cv2.ellipse(canvas, (100, 270), (14, 24), -15, 0, 360, (75, 42, 34), -1, cv2.LINE_AA)
        cv2.ellipse(canvas, (400, 270), (14, 24), 15, 0, 360, (75, 42, 34), -1, cv2.LINE_AA)
        canvas = cv2.GaussianBlur(canvas, (5, 5), 1.2)
        rgba = np.dstack([canvas, np.full((h, w), 255, dtype=np.uint8)])

        ear_path = os.path.join(self.tmp_dir, "head_with_ears.png")
        Image.fromarray(rgba, "RGBA").save(ear_path, "PNG")

        # Ground-truth foreground pixels using the same white tolerance rule
        gt_fg = np.max(255 - canvas.astype(np.int16), axis=2) > 20
        gt_left_ear_x = int(np.where(gt_fg)[1].min())
        temple_rows = np.arange(210, 222)
        gt_temple_x = float(np.median([int(np.where(gt_fg[r])[0][0]) for r in temple_rows]))

        # 1. Zero-offset 1:1 silhouette hugs ear tip and concave temple valley accurately
        res0, rc0 = run_engine_cli(self.tmp_dir, {
            "mode": "contour",
            "image_path": ear_path,
            "px_per_pt": 2.5,
            "offset_mm": 0.0,
            "smoothness": 3,
            "bg_mode": "white",
            "bg_tolerance": 16,
            "include_holes": False,
        })
        self.assertEqual(rc0, 0)
        self.assertTrue(res0["ok"])
        self.assertEqual(res0["count"], 1)

        c_pts0 = sample_bezier_points(res0["paths"][0]["points"], samples_per_seg=40)
        px0 = np.column_stack([c_pts0[:, 0] * w, c_pts0[:, 1] * h])
        contour_left_ear_x = float(px0[:, 0].min())
        self.assertAlmostEqual(contour_left_ear_x, float(gt_left_ear_x), delta=2.5)

        temple_pts = px0[(px0[:, 1] >= 210.0) & (px0[:, 1] <= 221.0) & (px0[:, 0] < 250.0)]
        self.assertGreater(len(temple_pts), 0)
        contour_temple_x = float(np.median(temple_pts[:, 0]))
        self.assertAlmostEqual(contour_temple_x, gt_temple_x, delta=2.5)

        fill0 = np.zeros((h, w), dtype=np.uint8)
        cv2.fillPoly(fill0, [np.round(px0).astype(np.int32)], 255)
        fill0_dil = cv2.dilate(fill0, np.ones((3, 3), np.uint8)) > 0
        cov0 = float(np.mean(fill0_dil[gt_fg]))
        self.assertGreaterEqual(cov0, 0.990, f"0mm contour clipped head/ear artwork: cov={cov0:.4f}")
        area_ratio0 = float(np.count_nonzero(fill0 > 0)) / float(np.count_nonzero(gt_fg))
        self.assertLess(area_ratio0, 1.04, f"0mm contour ballooned unexpectedly: ratio={area_ratio0:.3f}")

        # 2. Positive 2mm offset expands ~14.17px outward and keeps corners smooth (no sharp medial-axis spikes)
        res2, rc2 = run_engine_cli(self.tmp_dir, {
            "mode": "contour",
            "image_path": ear_path,
            "px_per_pt": 2.5,
            "offset_mm": 2.0,
            "smoothness": 3,
            "bg_mode": "white",
            "bg_tolerance": 16,
            "include_holes": False,
        })
        self.assertEqual(rc2, 0)
        self.assertEqual(res2["count"], 1)

        pts2 = res2["paths"][0]["points"]
        corners2 = sum(1 for p in pts2 if not p["smooth"])
        self.assertLessEqual(corners2, 3, f"Expected rounded positive-offset cusps (<=3 sharp corners), got {corners2}")

        c_pts2 = sample_bezier_points(pts2, samples_per_seg=40)
        px2 = np.column_stack([c_pts2[:, 0] * w, c_pts2[:, 1] * h])
        expected_shift_px = 2.0 * PT_PER_MM * 2.5  # ~14.17px
        actual_left_shift = float(gt_left_ear_x) - float(px2[:, 0].min())
        self.assertAlmostEqual(actual_left_shift, expected_shift_px, delta=2.5)

        fill2 = np.zeros((h, w), dtype=np.uint8)
        cv2.fillPoly(fill2, [np.round(px2).astype(np.int32)], 255)
        cov2 = float(np.mean((fill2 > 0)[gt_fg]))
        self.assertGreaterEqual(cov2, 0.999, f"2mm offset failed full coverage: cov={cov2:.4f}")

        # 3. EXIF Orientation=6 JPEG (200x100 stored -> 100x200 displayed) must transpose in load_rgba
        exif_jpg = os.path.join(self.tmp_dir, "exif_rot6.jpg")
        raw_im = Image.new("RGB", (200, 100), (40, 120, 200))
        exif = raw_im.getexif()
        exif[0x0112] = 6
        raw_im.save(exif_jpg, "JPEG", exif=exif.tobytes())
        loaded = ie.load_rgba(exif_jpg)
        self.assertEqual(loaded.shape[:2], (200, 100), f"Expected transposed (H=200, W=100), got {loaded.shape[:2]}")

    def test_1p_small_convex_and_concave_corners_precision_white_and_ai(self):
        """Small convex spikes/tabs and concave notches must neither cut in nor bulge out, with collinear smooth handles and no clustered corners."""
        h, w = 600, 600
        poly = np.array([
            [140, 150], [180, 150], [188, 134], [196, 150],   # 16x16 convex spike
            [225, 150], [233, 166], [241, 150],               # 16x16 concave V-notch
            [270, 150], [275, 138], [280, 150],               # 10x12 small spike
            [310, 150], [315, 160], [320, 150],               # 10x10 tiny concave notch
            [355, 150], [340, 185], [385, 185],               # acute crown-meets-head wedge!
            [455, 185],
            [455, 230], [473, 230], [473, 250], [455, 250],   # 18x20 90-deg tab
            [455, 290], [443, 290], [443, 304], [455, 304],   # 12x14 90-deg indent
            [455, 440],
            [390, 440], [380, 458], [370, 440],
            [240, 440], [232, 428], [224, 440],
            [140, 440],
            [140, 335], [122, 330], [116, 308], [122, 286], [140, 292],
            [140, 220], [131, 214], [140, 208],
        ], dtype=np.int32)

        gt_mask = np.zeros((h, w), dtype=np.uint8)
        cv2.fillPoly(gt_mask, [poly], 255)
        alpha_aa = cv2.GaussianBlur(gt_mask.astype(np.float32) / 255.0, (3, 3), 0.7)

        rgb_fg = np.full((h, w, 3), [135, 80, 58], dtype=np.float32)
        rgb_comp = np.clip(np.round(rgb_fg * alpha_aa[:, :, None] + 255.0 * (1.0 - alpha_aa[:, :, None])), 0, 255).astype(np.uint8)
        rgba_white = np.dstack([rgb_comp, np.full((h, w), 255, dtype=np.uint8)])
        white_path = os.path.join(self.tmp_dir, "small_corners_white.png")
        Image.fromarray(rgba_white, "RGBA").save(white_path, "PNG")

        gt_d_out = cv2.distanceTransform((gt_mask == 0).astype(np.uint8), cv2.DIST_L2, 5)
        gt_d_in = cv2.distanceTransform((gt_mask > 0).astype(np.uint8), cv2.DIST_L2, 5)

        def _count_bad_smooth(pts):
            bad = 0
            for p in pts:
                if p["smooth"]:
                    a = np.array(p["anchor"]) * [w, h]
                    vl = np.array(p["left"]) * [w, h] - a
                    vr = np.array(p["right"]) * [w, h] - a
                    nl, nr = float(np.linalg.norm(vl)), float(np.linalg.norm(vr))
                    if nl > 0.2 and nr > 0.2:
                        cos_a = float(np.clip(np.dot(vl / nl, vr / nr), -1.0, 1.0))
                        if math.degrees(math.acos(cos_a)) < 171.0:
                            bad += 1
            return bad

        for bg_mode, sm in (("white", 0), ("white", 3), ("ai", 3)):
            res, rc = run_engine_cli(self.tmp_dir, {
                "mode": "contour",
                "image_path": white_path,
                "px_per_pt": 2.0,
                "offset_mm": 0.0,
                "smoothness": sm,
                "bg_mode": bg_mode,
                "bg_tolerance": 16,
                "include_holes": False,
            })
            self.assertEqual(rc, 0)
            self.assertTrue(res["ok"])
            self.assertEqual(res["count"], 1)
            pts = res["paths"][0]["points"]

            # Zero non-collinear smooth handles (Illustrator PointType.SMOOTH safety)
            bad_sm = _count_bad_smooth(pts)
            self.assertEqual(bad_sm, 0, f"{bg_mode} sm={sm}: found {bad_sm} non-collinear smooth points")

            if sm == 3:
                c_pts = sample_bezier_points(pts, samples_per_seg=30)
                # Map pixel-edge normalized coords [0..1] back to pixel-center indices [0..w-1]
                px = np.column_stack([c_pts[:, 0] * w - 0.5, c_pts[:, 1] * h - 0.5])
                c_mask = np.zeros((h, w), dtype=np.uint8)
                cv2.fillPoly(c_mask, [np.round(px).astype(np.int32)], 255)

                missed = (gt_mask > 0) & (c_mask == 0)
                extra = (c_mask > 0) & (gt_mask == 0)
                cut_in = float(gt_d_in[missed].max()) if np.any(missed) else 0.0
                bulge_out = float(gt_d_out[extra].max()) if np.any(extra) else 0.0
                self.assertLessEqual(cut_in, 2.0, f"{bg_mode} sm={sm}: small corner cut inward {cut_in:.2f}px > 2.0px")
                self.assertLessEqual(bulge_out, 2.5, f"{bg_mode} sm={sm}: small corner bulged outward {bulge_out:.2f}px > 2.5px")

                # No triple-clustered corner anchors around 90-degree tab corners
                corner_anchors = np.array([
                    [p["anchor"][0] * w, p["anchor"][1] * h]
                    for p in pts if not p["smooth"]
                ])
                for vx, vy in ((455, 230), (473, 230), (473, 250), (455, 250)):
                    near_cnt = int(np.sum(np.linalg.norm(corner_anchors - np.array([vx, vy]), axis=1) <= 3.0))
                    self.assertLessEqual(
                        near_cnt, 1,
                        f"{bg_mode} sm={sm}: clustered {near_cnt} corner anchors within 3px of ({vx},{vy})",
                    )

    def test_1q_missing_parts_fixes_pastel_rounded_badge_pure_vector_and_small_dots(self):
        """Verify previously missed parts stay intact: pure vectors, rounded-rect transparent badges, pastel stickers, white shirts, and small dots."""
        # 1. Rounded-rectangle transparent PNG badge (fill_ratio ~ 0.93) in AI mode must fast-path alpha (never chop white interior/text)
        bw, bh = 400, 400
        badge = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
        bd = ImageDraw.Draw(badge)
        bd.rounded_rectangle([20, 20, 380, 380], radius=40, fill=(255, 255, 255, 255), outline=(30, 30, 30, 255), width=6)
        bd.ellipse([140, 140, 260, 260], fill=(220, 60, 60, 255))
        badge_path = os.path.join(self.tmp_dir, "rounded_badge.png")
        badge.save(badge_path, "PNG")
        res_b, rc_b = run_engine_cli(self.tmp_dir, {
            "mode": "contour", "image_path": badge_path, "px_per_pt": 1.0,
            "offset_mm": 0.0, "smoothness": 3, "bg_mode": "ai",
        })
        self.assertEqual(rc_b, 0)
        self.assertEqual(res_b["bg_engine"], "alpha")
        self.assertEqual(res_b["count"], 1)

        # 2. Pure vector white square exported on transparent canvas (fill_ratio == 1.0) with is_pure_vector=True must NEVER run AI
        vec_im = Image.new("RGBA", (300, 300), (0, 0, 0, 0))
        ImageDraw.Draw(vec_im).rectangle([40, 40, 260, 260], fill=(255, 255, 255, 255))
        vec_path = os.path.join(self.tmp_dir, "pure_vector_white_box.png")
        vec_im.save(vec_path, "PNG")
        res_v, rc_v = run_engine_cli(self.tmp_dir, {
            "mode": "contour", "image_path": vec_path, "px_per_pt": 1.0,
            "offset_mm": 0.0, "smoothness": 3, "bg_mode": "ai", "is_pure_vector": True,
        })
        self.assertEqual(rc_v, 0)
        self.assertEqual(res_v["bg_engine"], "vector_alpha")
        self.assertEqual(res_v["count"], 1)

        # 3. Pastel yellow sticker (RGB 255,244,208 -> rgb_diff=47) + small 16x16 Arabic dot on pure white BG must NOT be eaten in white mode
        pw, ph = 600, 600
        pas = Image.new("RGB", (pw, ph), (255, 255, 255))
        pd = ImageDraw.Draw(pas)
        pd.ellipse([160, 160, 440, 440], fill=(255, 244, 208))  # soft pastel yellow
        pd.ellipse([480, 280, 498, 298], fill=(40, 40, 40))     # small detached Arabic dot / sparkle
        pas_path = os.path.join(self.tmp_dir, "pastel_and_dot.png")
        pas.save(pas_path, "PNG")
        res_p, rc_p = run_engine_cli(self.tmp_dir, {
            "mode": "contour", "image_path": pas_path, "px_per_pt": 1.0,
            "offset_mm": 0.0, "smoothness": 2, "bg_mode": "white", "bg_tolerance": 16,
            "merge_mode": "separate",
        })
        self.assertEqual(rc_p, 0)
        self.assertEqual(res_p["count"], 2, f"Expected pastel circle + small dot both detected, got {res_p['count']}")

        # 4. Tightly-cropped bust touching bottom edge with attached pastel wing + detached dark star in AI mode
        tw, th = 420, 420
        tight = Image.new("RGB", (tw, th), (255, 255, 255))
        td = ImageDraw.Draw(tight)
        # Main dark bust touching bottom edge (wide ~50% of bottom border)
        td.ellipse([135, 70, 285, 220], fill=(150, 95, 70))
        td.polygon([(105, 420), (145, 215), (275, 215), (315, 420)], fill=(45, 65, 130))
        # Attached pastel ribbon/wing on the left
        td.polygon([(40, 265), (135, 245), (125, 315), (50, 310)], fill=(252, 232, 218))
        # Detached small star at top-right
        td.ellipse([330, 80, 370, 120], fill=(235, 165, 35))
        tight_path = os.path.join(self.tmp_dir, "tight_bust_pastel_wing.png")
        tight.save(tight_path, "PNG")
        res_t, rc_t = run_engine_cli(self.tmp_dir, {
            "mode": "contour", "image_path": tight_path, "px_per_pt": 1.0,
            "offset_mm": 0.0, "smoothness": 3, "bg_mode": "ai", "merge_mode": "separate",
        })
        self.assertEqual(rc_t, 0)
        outers_t = [p for p in res_t["paths"] if not p["isHole"]]
        self.assertGreaterEqual(len(outers_t), 2, f"Expected main bust + detached star, got {len(outers_t)}")
        all_xs = [pt["anchor"][0] * tw for o in outers_t for pt in o["points"]]
        self.assertLessEqual(min(all_xs), 55.0, f"Attached pastel wing on left was missed: min_x={min(all_xs):.1f}")
        self.assertGreaterEqual(max(all_xs), 360.0, f"Detached star on right was missed: max_x={max(all_xs):.1f}")

    def test_1r_rotated_90_ai_segmentation_and_tilted_photo_guard(self):
        """90-deg rotated stickers run BiRefNet upright (both via matrix_angle_deg and auto-recovery), and slightly tilted photos never falsely skip AI."""
        # 1. Slightly tilted opaque photo on transparent canvas must NOT skip AI via alpha fast-path
        tw, th = 400, 300
        photo = Image.new("RGBA", (320, 220), (245, 245, 245, 255))
        pd = ImageDraw.Draw(photo)
        pd.ellipse([100, 45, 220, 175], fill=(170, 60, 50, 255))
        tilted_canvas = Image.new("RGBA", (tw, th), (0, 0, 0, 0))
        rot_photo = photo.rotate(1.0, expand=True, resample=Image.BICUBIC)
        tilted_canvas.paste(rot_photo, ((tw - rot_photo.width) // 2, (th - rot_photo.height) // 2), rot_photo)
        tilted_path = os.path.join(self.tmp_dir, "tilted_photo.png")
        tilted_canvas.save(tilted_path, "PNG")
        res_tilt, rc_tilt = run_engine_cli(self.tmp_dir, {
            "mode": "contour", "image_path": tilted_path, "px_per_pt": 1.0,
            "offset_mm": 0.0, "smoothness": 3, "bg_mode": "ai",
        })
        self.assertEqual(rc_tilt, 0)
        self.assertNotEqual(res_tilt["bg_engine"], "alpha", "Slightly tilted opaque photo must NOT falsely skip AI")

        # 2. Real 90-deg CCW rotated stickers from user screenshot (GTA VI, Juju, Girl in White Dress)
        user_sheet = r"C:\Users\Dell\.gemini\antigravity\brain\7a2dbee8-1c84-45ea-924b-674ef7e7e561\.user_uploaded\media_1795543305030_a70f1f2a.jpg"
        if os.path.exists(user_sheet):
            with Image.open(user_sheet) as src:
                src = src.convert("RGBA")
                uw, uh = src.size
                crops = {
                    "gta": (int(uw * 0.755), int(uh * 0.17), int(uw * 0.995), int(uh * 0.33)),
                    "juju": (int(uw * 0.18), int(uh * 0.12), int(uw * 0.69), int(uh * 0.365)),
                    "girl": (int(uw * 0.70), int(uh * 0.39), int(uw * 0.985), int(uh * 0.655)),
                }
                for name, box in crops.items():
                    crop_im = src.crop(box)
                    cw, ch = crop_im.size
                    cpath = os.path.join(self.tmp_dir, f"rot90_{name}.png")
                    crop_im.save(cpath, "PNG")

                    # With matrix_angle_deg=90 (exact Illustrator metadata)
                    res_r, rc_r = run_engine_cli(self.tmp_dir, {
                        "mode": "contour", "image_path": cpath, "px_per_pt": 1.0,
                        "offset_mm": 0.0, "smoothness": 3, "bg_mode": "ai",
                        "merge_mode": "separate", "matrix_angle_deg": 90.0,
                    })
                    self.assertEqual(rc_r, 0)
                    self.assertTrue(res_r["bg_engine"].startswith("rembg:"), f"{name} must use rembg, got {res_r['bg_engine']}")
                    outers = [p for p in res_r["paths"] if not p["isHole"]]
                    self.assertEqual(len(outers), 1, f"Rotated {name} (matrix=90) must produce 1 clean contour, got {len(outers)}")
                    c_pts = sample_bezier_points(outers[0]["points"], 30)
                    area_frac = float(cv2.contourArea(np.column_stack([c_pts[:, 0] * cw, c_pts[:, 1] * ch]).astype(np.float32))) / float(cw * ch)
                    if name in ("gta", "juju"):
                        self.assertGreaterEqual(area_frac, 0.72, f"Rotated {name} shattered/under-segmented: area_frac={area_frac:.3f}")
                    else:
                        self.assertGreaterEqual(area_frac, 0.35, f"Rotated girl lost dress/crown: area_frac={area_frac:.3f}")
                        self.assertLessEqual(area_frac, 0.60, f"Rotated girl included white studio bg: area_frac={area_frac:.3f}")

                # Also verify auto-recovery when matrix_angle_deg=0 on pre-rotated GTA VI!
                gta_path = os.path.join(self.tmp_dir, "rot90_gta.png")
                res_auto, rc_auto = run_engine_cli(self.tmp_dir, {
                    "mode": "contour", "image_path": gta_path, "px_per_pt": 1.0,
                    "offset_mm": 0.0, "smoothness": 3, "bg_mode": "ai",
                    "merge_mode": "separate", "matrix_angle_deg": 0.0,
                })
                self.assertEqual(rc_auto, 0)
                outers_auto = [p for p in res_auto["paths"] if not p["isHole"]]
                self.assertEqual(len(outers_auto), 1, f"Auto-recovery on sideways GTA must produce 1 contour, got {len(outers_auto)}")

    def test_1s_worker_fast_ready_and_halo_rejected_from_contour(self):
        """Persistent worker signals ready immediately with quiet stderr, and CutContour excludes faint shadow halos."""
        import time
        sys.path.insert(0, os.path.join(ROOT_DIR, "python"))
        import image_engine as ie

        # 1. Faint shadow halo (alpha=60) must NOT bulge fg_mask while solid core + pinholes stay clean
        orig = np.full((120, 120, 4), [40, 80, 160, 255], dtype=np.uint8)
        raw_a = np.zeros((120, 120), dtype=np.uint8)
        raw_a[20:100, 20:100] = 60   # faint background shadow halo (~24% opacity)
        raw_a[40:80, 40:80] = 250     # crisp solid subject core
        raw_a[58:60, 58:60] = 0       # 4px interior pinhole
        fg_mask, clean_a, _ = ie._decontaminate_and_clean_cutout(orig, raw_a)
        self.assertEqual(int(fg_mask[25, 25]), 0, "Faint shadow halo must not expand CutContour mask")
        self.assertEqual(int(fg_mask[59, 59]), 255, "Tiny interior pinhole should be filled in CutContour core")
        self.assertEqual(int(fg_mask[50, 50]), 255)
        self.assertEqual(int(clean_a[25, 25]), 0, "Distant faint halo should be stripped from cutout alpha")

        # 2. Persistent --worker emits ready immediately (<5s) without blocking on model preload
        t0 = time.perf_counter()
        proc = subprocess.Popen(
            [sys.executable, "-u", ENGINE_PATH, "--worker"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        try:
            ready_line = proc.stdout.readline()
            dt = time.perf_counter() - t0
            self.assertLess(dt, 5.0, f"Worker took too long to emit ready: {dt:.2f}s")
            self.assertTrue(json.loads(ready_line).get("ready"))

            # Run a fast white-bg contour job through the live worker
            dot_img = Image.new("RGB", (200, 200), (255, 255, 255))
            ImageDraw.Draw(dot_img).ellipse([50, 50, 150, 150], fill=(220, 40, 40))
            dot_p = os.path.join(self.tmp_dir, "worker_dot.png")
            dot_img.save(dot_p, "PNG")
            out_p = os.path.join(self.tmp_dir, "worker_out.json")
            proc.stdin.write(json.dumps({
                "id": "w1",
                "out_path": out_p,
                "config": {"mode": "contour", "image_path": dot_p, "px_per_pt": 1.0, "offset_mm": 1.0, "bg_mode": "white"},
            }) + "\n")
            proc.stdin.flush()
            resp = json.loads(proc.stdout.readline())
            self.assertEqual(resp["id"], "w1")
            self.assertTrue(resp["result"]["ok"])
            self.assertEqual(resp["result"]["count"], 1)
            proc.stdin.write("__EXIT__\n")
            proc.stdin.flush()
            _, err_txt = proc.communicate(timeout=15)
            self.assertLess(len(err_txt), 4096, f"Unexpected stderr bloat ({len(err_txt)} bytes): {err_txt[:300]}")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()


if __name__ == "__main__":
    unittest.main(verbosity=2)
