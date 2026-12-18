#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Automated tests for python/photo_engine.py (WhatsApp Photo Fix)."""

import json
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
ENGINE_PATH = os.path.join(ROOT_DIR, "python", "photo_engine.py")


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


class TestPhotoEngine(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp(prefix="photofix_py_test_")

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_01_inspect_and_enhance_jpeg_upscale_with_alpha_and_arabic_path(self):
        # 1. Opaque heavily JPEG-compressed (q=22) WhatsApp-like graphic/photo
        src_img = Image.new("RGB", (240, 180), (242, 238, 232))
        d = ImageDraw.Draw(src_img)
        d.ellipse([50, 30, 140, 120], fill=(205, 45, 55))
        d.rectangle([150, 45, 220, 140], fill=(25, 70, 185))
        jpg_path = os.path.join(self.tmp_dir, "صورة_واتساب.jpg")
        src_img.save(jpg_path, "JPEG", quality=22)

        insp, rc_i = run_engine_cli(self.tmp_dir, {"mode": "inspect", "image_path": jpg_path})
        self.assertEqual(rc_i, 0)
        self.assertEqual(insp["width"], 240)
        self.assertEqual(insp["height"], 180)

        out_2x = os.path.join(self.tmp_dir, "نتيجة_2x.png")
        res, rc = run_engine_cli(self.tmp_dir, {
            "mode": "enhance",
            "image_path": jpg_path,
            "output_path": out_2x,
            "preset": "graphic",
            "upscale": 2,
            "dejpeg": 6,
            "sharpen": 6,
            "color_boost": 4,
        })
        self.assertEqual(rc, 0)
        self.assertTrue(res["ok"])
        self.assertEqual(res["new_width"], 480)
        self.assertEqual(res["new_height"], 360)
        with Image.open(out_2x) as im_out:
            self.assertEqual(im_out.size, (480, 360))
            # Check flat background spatial blockiness per channel stays smooth
            corner = np.array(im_out)[:40, :40].astype(np.float32)
            self.assertLess(float(corner.std(axis=(0, 1)).max()), 3.5)
        self.assertTrue(res.get("engine", "").startswith("onnx:"), f"Expected ONNX engine, got {res.get('engine')}")

        # 2. Alpha preservation through 3x upscale
        alpha_src = Image.new("RGBA", (120, 120), (0, 0, 0, 0))
        ImageDraw.Draw(alpha_src).ellipse([20, 20, 100, 100], fill=(40, 150, 220, 255))
        alpha_in = os.path.join(self.tmp_dir, "logo_alpha.png")
        alpha_out = os.path.join(self.tmp_dir, "logo_alpha_3x.png")
        alpha_src.save(alpha_in, "PNG")
        res_a, rc_a = run_engine_cli(self.tmp_dir, {
            "mode": "enhance",
            "image_path": alpha_in,
            "output_path": alpha_out,
            "preset": "print_boost",
            "upscale": 3,
            "dejpeg": 4,
            "sharpen": 5,
            "color_boost": 5,
        })
        self.assertEqual(rc_a, 0)
        with Image.open(alpha_out) as im_a:
            self.assertEqual(im_a.mode, "RGBA")
            self.assertEqual(im_a.size, (360, 360))
            arr = np.array(im_a)
            self.assertEqual(int(arr[0, 0, 3]), 0)
            self.assertGreater(int(arr[180, 180, 3]), 240)

    def test_02_clean_doc_shadowed_signature_and_stamp_blue(self):
        # Create phone-photo simulation: yellow uneven gradient paper + blue ink signature
        h, w = 320, 460
        yy, xx = np.mgrid[:h, :w]
        paper_r = np.clip(235 - 0.14 * xx - 0.10 * yy, 130, 240)
        paper_g = np.clip(220 - 0.15 * xx - 0.08 * yy, 115, 228)
        paper_b = np.clip(175 - 0.12 * xx - 0.05 * yy, 85, 195)
        img = Image.fromarray(np.stack([paper_r, paper_g, paper_b], axis=-1).astype(np.uint8), "RGB")
        d = ImageDraw.Draw(img)
        # Draw signature strokes + a stamped ring in dark blue/black
        d.line([(90, 190), (160, 130), (220, 200), (300, 140), (365, 165)], fill=(25, 45, 130), width=7)
        d.ellipse([290, 90, 380, 180], outline=(20, 40, 120), width=5)

        in_path = os.path.join(self.tmp_dir, "توقيع_جوال.jpg")
        img.save(in_path, "JPEG", quality=85)

        # (a) signature_transparent with stamp_blue tint + auto_trim
        out_sig = os.path.join(self.tmp_dir, "sig_clean.png")
        res_s, rc_s = run_engine_cli(self.tmp_dir, {
            "mode": "clean_doc",
            "image_path": in_path,
            "output_path": out_sig,
            "doc_mode": "signature_transparent",
            "ink_color": "stamp_blue",
            "threshold_bias": 0,
            "auto_deskew": False,
            "auto_trim": True,
            "vectorize": False,
        })
        self.assertEqual(rc_s, 0)
        self.assertTrue(res_s["ok"])
        nb = res_s["norm_bounds"]
        self.assertLess((nb[2] - nb[0]) * (nb[3] - nb[1]), 0.90)
        with Image.open(out_sig) as sig_im:
            self.assertEqual(sig_im.mode, "RGBA")
            arr = np.array(sig_im)
            self.assertEqual(int(arr[0, 0, 3]), 0, "Top-left background must be transparent")
            opaque = arr[arr[:, :, 3] >= 200]
            self.assertGreater(len(opaque), 500)
            # Check stamp_blue tint [18, 52, 168]
            self.assertTrue(np.all(opaque[:, 2] > opaque[:, 0] + 100))

        # (b) paper_white removes yellow shadow gradient across paper background
        out_paper = os.path.join(self.tmp_dir, "paper_clean.png")
        res_p, rc_p = run_engine_cli(self.tmp_dir, {
            "mode": "clean_doc",
            "image_path": in_path,
            "output_path": out_paper,
            "doc_mode": "paper_white",
            "auto_deskew": False,
            "auto_trim": False,
        })
        self.assertEqual(rc_p, 0)
        with Image.open(out_paper) as pim:
            parr = np.array(pim)
            # Corners that used to be dark yellow (~130..235) should now be bright clean white (>240)
            self.assertGreater(int(parr[10, 10].min()), 240)
            self.assertGreater(int(parr[h - 10, w - 10].min()), 235)

        # (c) bw_print + vectorize returns valid vector paths with outer + hole
        out_bw = os.path.join(self.tmp_dir, "bw_vec.png")
        res_v, rc_v = run_engine_cli(self.tmp_dir, {
            "mode": "clean_doc",
            "image_path": in_path,
            "output_path": out_bw,
            "doc_mode": "bw_print",
            "auto_deskew": False,
            "auto_trim": True,
            "vectorize": True,
            "smoothness": 3,
        })
        self.assertEqual(rc_v, 0)
        vpaths = res_v.get("vector_paths", [])
        self.assertGreaterEqual(len(vpaths), 2, "Expected outer and inner hole contours from stamped ring")
        self.assertTrue(any(p["isHole"] for p in vpaths), "Expected inner hole contour inside stamped ring")

    def test_03_auto_deskew_corrects_tilted_text_block(self):
        # Create white page with tilted horizontal bars (+7 degrees)
        base = Image.new("RGB", (400, 300), (255, 255, 255))
        d = ImageDraw.Draw(base)
        for y in (110, 145, 180):
            d.rectangle([80, y, 320, y + 10], fill=(15, 15, 15))
        tilted = base.rotate(-7.0, fillcolor=(255, 255, 255), resample=Image.BICUBIC)
        in_path = os.path.join(self.tmp_dir, "tilted_doc.png")
        out_path = os.path.join(self.tmp_dir, "deskewed_doc.png")
        tilted.save(in_path, "PNG")

        res, rc = run_engine_cli(self.tmp_dir, {
            "mode": "clean_doc",
            "image_path": in_path,
            "output_path": out_path,
            "doc_mode": "bw_print",
            "auto_deskew": True,
            "auto_trim": False,
        })
        self.assertEqual(rc, 0)
        self.assertGreater(abs(res["deskew_angle"]), 4.0)
        self.assertLess(abs(res["deskew_angle"] - 7.0), 1.5)

    def test_04_real_degraded_portrait_and_arabic_graphic_ai_clarity_gain(self):
        # 1. Real degraded WhatsApp portrait (240px + JPEG q=16 -> 2x photo)
        portrait_ref = r"C:\Users\Dell\.gemini\antigravity\brain\7a2dbee8-1c84-45ea-924b-674ef7e7e561\.user_uploaded\media_1795331173272_aa1eca96.jpg"
        wa_portrait = os.path.join(self.tmp_dir, "wa_portrait.jpg")
        if os.path.exists(portrait_ref):
            with Image.open(portrait_ref) as src:
                w, h = src.size
                crop = src.convert("RGB").crop((int(w * 0.12), int(h * 0.35), int(w * 0.42), int(h * 0.72)))
                tw = 240
                th = max(64, int(round(crop.height * tw / float(crop.width))))
                crop.resize((tw, th), Image.Resampling.BICUBIC).save(wa_portrait, "JPEG", quality=16)
        else:
            im = Image.new("RGB", (240, 260), (225, 222, 218))
            d = ImageDraw.Draw(im)
            d.ellipse([70, 40, 170, 140], fill=(225, 180, 155))
            d.ellipse([95, 75, 112, 92], fill=(25, 20, 20))
            d.ellipse([128, 75, 145, 92], fill=(25, 20, 20))
            d.arc([100, 100, 140, 125], 10, 170, fill=(170, 65, 75), width=3)
            im.save(wa_portrait, "JPEG", quality=16)

        with Image.open(wa_portrait) as im_in:
            in_arr = np.array(im_in.convert("RGB"))
            iw, ih = im_in.size

        out_p = os.path.join(self.tmp_dir, "wa_portrait_2x.png")
        res_p, rc_p = run_engine_cli(self.tmp_dir, {
            "mode": "enhance",
            "image_path": wa_portrait,
            "output_path": out_p,
            "preset": "photo",
            "upscale": 2,
            "dejpeg": 6,
            "sharpen": 6,
            "color_boost": 3,
        })
        self.assertEqual(rc_p, 0)
        self.assertTrue(res_p.get("engine", "").startswith("onnx:"))
        self.assertEqual(res_p["new_width"], iw * 2)
        self.assertEqual(res_p["new_height"], ih * 2)

        lan_2x = cv2.resize(in_arr, (iw * 2, ih * 2), interpolation=cv2.INTER_LANCZOS4)
        out_p_arr = np.array(Image.open(out_p).convert("RGB"))
        lap_lan = float(cv2.Laplacian(cv2.cvtColor(lan_2x, cv2.COLOR_RGB2GRAY), cv2.CV_64F).var())
        lap_ai = float(cv2.Laplacian(cv2.cvtColor(out_p_arr, cv2.COLOR_RGB2GRAY), cv2.CV_64F).var())
        self.assertGreater(lap_ai, lap_lan * 3.0, f"AI sharpness {lap_ai:.1f} must vastly exceed Lanczos {lap_lan:.1f}")

        # 2. Real degraded Arabic poster graphic (4x graphic -> crisp RealESRGAN)
        poster_ref = r"C:\Users\Dell\.gemini\antigravity\brain\7a2dbee8-1c84-45ea-924b-674ef7e7e561\.user_uploaded\media_1795336326781_3782eecb.jpg"
        wa_graphic = os.path.join(self.tmp_dir, "wa_graphic.jpg")
        if os.path.exists(poster_ref):
            with Image.open(poster_ref) as src:
                w, h = src.size
                crop = src.convert("RGB").crop((int(w * 0.04), int(h * 0.06), int(w * 0.54), int(h * 0.52)))
                tw = 220
                th = max(64, int(round(crop.height * tw / float(crop.width))))
                crop.resize((tw, th), Image.Resampling.BICUBIC).save(wa_graphic, "JPEG", quality=15)
        else:
            im = Image.new("RGB", (220, 160), (245, 240, 225))
            d = ImageDraw.Draw(im)
            d.rectangle([20, 20, 200, 140], outline=(30, 80, 40), width=4)
            d.text((55, 65), "PRINT 2026", fill=(20, 20, 20))
            im.save(wa_graphic, "JPEG", quality=15)

        out_g = os.path.join(self.tmp_dir, "wa_graphic_4x.png")
        res_g, rc_g = run_engine_cli(self.tmp_dir, {
            "mode": "enhance",
            "image_path": wa_graphic,
            "output_path": out_g,
            "preset": "graphic",
            "upscale": 4,
            "dejpeg": 7,
            "sharpen": 6,
            "color_boost": 3,
        })
        self.assertEqual(rc_g, 0)
        self.assertIn("realesr", res_g.get("engine", ""))
        self.assertEqual(res_g["new_width"], res_g["orig_width"] * 4)

    def test_05_tiled_sr_seamless_1x_3x_and_large_cap(self):
        # 1. >384px smooth gradient + sharp diagonal lines forces overlapping ONNX tiles (check no tile seam!)
        w, h = 440, 440
        yy, xx = np.mgrid[:h, :w]
        grad = np.stack([
            np.clip(80 + 0.32 * xx, 0, 255),
            np.clip(90 + 0.28 * yy, 0, 255),
            np.clip(180 - 0.18 * xx, 0, 255),
        ], axis=-1).astype(np.uint8)
        im_tile = Image.fromarray(grad, "RGB")
        d = ImageDraw.Draw(im_tile)
        d.line([(20, 20), (420, 420)], fill=(250, 230, 60), width=5)
        in_tile = os.path.join(self.tmp_dir, "tiled_input.png")
        out_tile = os.path.join(self.tmp_dir, "tiled_2x.png")
        im_tile.save(in_tile, "PNG")

        res_t, rc_t = run_engine_cli(self.tmp_dir, {
            "mode": "enhance",
            "image_path": in_tile,
            "output_path": out_tile,
            "preset": "photo",
            "upscale": 2,
            "dejpeg": 4,
            "sharpen": 4,
            "color_boost": 0,
        })
        self.assertEqual(rc_t, 0)
        self.assertEqual((res_t["new_width"], res_t["new_height"]), (880, 880))
        arr_t = np.array(Image.open(out_tile).convert("RGB")).astype(np.int16)
        # Check horizontal differences in flat gradient away from diagonal line around tile boundary x=512 (256*2)
        seam_band = arr_t[50:150, 480:544, :]
        interior_band = arr_t[50:150, 300:400, :]
        seam_max = float(np.abs(np.diff(seam_band, axis=1)).max())
        interior_max = float(np.abs(np.diff(interior_band, axis=1)).max())
        self.assertLessEqual(seam_max, max(7.0, interior_max + 2.0), f"Visible tile seam detected: seam={seam_max}, interior={interior_max}")

        # 2. 1x mode keeps exact dims while restoring crispness
        small = Image.new("RGB", (180, 140), (240, 238, 235))
        ImageDraw.Draw(small).rectangle([40, 30, 140, 110], fill=(35, 95, 195))
        in_1x = os.path.join(self.tmp_dir, "in_1x.jpg")
        out_1x = os.path.join(self.tmp_dir, "out_1x.png")
        small.save(in_1x, "JPEG", quality=20)
        res_1x, rc_1x = run_engine_cli(self.tmp_dir, {
            "mode": "enhance",
            "image_path": in_1x,
            "output_path": out_1x,
            "preset": "graphic",
            "upscale": 1,
            "dejpeg": 6,
            "sharpen": 6,
            "color_boost": 2,
        })
        self.assertEqual(rc_1x, 0)
        self.assertEqual((res_1x["new_width"], res_1x["new_height"]), (180, 140))

        # 3. Large image (3000x2000, upscale=4) is safely capped at max_dim=4200 (4200x2800)
        big_arr = np.full((2000, 3000, 3), 210, dtype=np.uint8)
        big_path = os.path.join(self.tmp_dir, "big_3000.png")
        out_big = os.path.join(self.tmp_dir, "big_capped.png")
        Image.fromarray(big_arr, "RGB").save(big_path, "PNG")
        res_b, rc_b = run_engine_cli(self.tmp_dir, {
            "mode": "enhance",
            "image_path": big_path,
            "output_path": out_big,
            "preset": "photo",
            "upscale": 4,
            "dejpeg": 3,
            "sharpen": 3,
            "color_boost": 2,
        })
        self.assertEqual(rc_b, 0)
        self.assertEqual((res_b["new_width"], res_b["new_height"]), (4200, 2800))

    def test_06_dark_print_boost_and_blank_paper_edge_case(self):
        # Dark noisy image with print_boost lifts shadows & stays valid uint8
        rng = np.random.default_rng(11)
        dark = np.clip(45 + rng.normal(0, 6, (160, 200, 3)), 10, 95).astype(np.uint8)
        dark[40:120, 50:150] = [140, 50, 40]
        dark_in = os.path.join(self.tmp_dir, "dark_noisy.jpg")
        dark_out = os.path.join(self.tmp_dir, "dark_boost.png")
        Image.fromarray(dark, "RGB").save(dark_in, "JPEG", quality=30)
        res_d, rc_d = run_engine_cli(self.tmp_dir, {
            "mode": "enhance",
            "image_path": dark_in,
            "output_path": dark_out,
            "preset": "print_boost",
            "upscale": 2,
            "dejpeg": 6,
            "sharpen": 5,
            "color_boost": 7,
        })
        self.assertEqual(rc_d, 0)
        self.assertEqual((res_d["new_width"], res_d["new_height"]), (400, 320))

        # Blank white paper in clean_doc + auto_trim must succeed gracefully
        blank = Image.new("RGB", (200, 150), (255, 255, 255))
        blank_in = os.path.join(self.tmp_dir, "blank_paper.png")
        blank_out = os.path.join(self.tmp_dir, "blank_clean.png")
        blank.save(blank_in, "PNG")
        res_bl, rc_bl = run_engine_cli(self.tmp_dir, {
            "mode": "clean_doc",
            "image_path": blank_in,
            "output_path": blank_out,
            "doc_mode": "signature_transparent",
            "auto_trim": True,
        })
        self.assertEqual(rc_bl, 0)
        self.assertEqual(res_bl["norm_bounds"], [0.0, 0.0, 1.0, 1.0])

    def test_07_heavy_blur_deblur_and_face_restoration(self):
        # 1. Real heavily blurred portrait (media_1795341197277_3ab1c79d.jpg left half) -> deblur + 1 face
        p_up = r"C:\Users\Dell\.gemini\antigravity\brain\7a2dbee8-1c84-45ea-924b-674ef7e7e561\.user_uploaded\media_1795341197277_3ab1c79d.jpg"
        in_p = os.path.join(self.tmp_dir, "blurry_girl.png")
        if os.path.exists(p_up):
            with Image.open(p_up) as s:
                a = np.array(s.convert("RGB"))
                Image.fromarray(a[:, : a.shape[1] // 2], "RGB").save(in_p, "PNG")
        else:
            # Fallback synthetic blurred portrait face
            im = Image.new("RGB", (320, 420), (240, 235, 230))
            d = ImageDraw.Draw(im)
            d.ellipse([90, 50, 230, 190], fill=(225, 180, 155))
            d.ellipse([125, 95, 145, 115], fill=(25, 20, 20))
            d.ellipse([175, 95, 195, 115], fill=(25, 20, 20))
            d.arc([135, 130, 185, 165], 10, 170, fill=(180, 55, 65), width=5)
            Image.fromarray(cv2.GaussianBlur(np.array(im), (0, 0), 2.2), "RGB").save(in_p, "PNG")

        with Image.open(in_p) as im_src:
            orig_rgb = np.array(im_src.convert("RGB"))
            ow, oh = im_src.size

        out_p = os.path.join(self.tmp_dir, "girl_fixed.png")
        res_p, rc_p = run_engine_cli(self.tmp_dir, {
            "mode": "enhance",
            "image_path": in_p,
            "output_path": out_p,
            "preset": "photo",
            "upscale": 2,
            "dejpeg": 5,
            "sharpen": 5,
            "color_boost": 3,
        })
        self.assertEqual(rc_p, 0)
        self.assertTrue(res_p["ok"])
        self.assertTrue(res_p.get("deblur_used"), "Expected NAFNet deblurring to run")
        self.assertEqual(res_p.get("faces_restored"), 1, f"Expected exactly 1 face restored, got {res_p.get('faces_restored')}")
        self.assertEqual((res_p["new_width"], res_p["new_height"]), (ow * 2, oh * 2))

        out_rgb = np.array(Image.open(out_p).convert("RGB"))
        lan_2x = cv2.resize(orig_rgb, (ow * 2, oh * 2), interpolation=cv2.INTER_LANCZOS4)
        lap_lan = float(cv2.Laplacian(cv2.cvtColor(lan_2x, cv2.COLOR_RGB2GRAY), cv2.CV_64F).var())
        lap_ai = float(cv2.Laplacian(cv2.cvtColor(out_rgb, cv2.COLOR_RGB2GRAY), cv2.CV_64F).var())
        self.assertGreater(lap_ai, lap_lan * 2.5, f"Deblur+SR+GFPGAN sharpness {lap_ai:.1f} must exceed Lanczos {lap_lan:.1f} by >=2.5x")
        mean_ch_diff = np.abs(out_rgb.mean(axis=(0, 1)) - orig_rgb.mean(axis=(0, 1)))
        self.assertLess(float(mean_ch_diff.max()), 12.0, f"Color balance shifted unexpectedly: {mean_ch_diff}")

        # 2. Heavily blurred synthetic graphic/logo -> deblur=True, faces_restored=0, >=3x sharper
        g = Image.new("RGB", (400, 260), (248, 245, 238))
        dg = ImageDraw.Draw(g)
        dg.rounded_rectangle([24, 24, 376, 236], radius=20, outline=(25, 70, 145), width=8)
        dg.ellipse([48, 70, 150, 172], fill=(215, 55, 65))
        dg.text((175, 110), "HD PRINT 2026", fill=(20, 30, 60))
        g_in_arr = cv2.GaussianBlur(np.array(g), (0, 0), 2.2)
        g_in = os.path.join(self.tmp_dir, "blurry_logo.jpg")
        g_out = os.path.join(self.tmp_dir, "sharp_logo.png")
        Image.fromarray(g_in_arr, "RGB").save(g_in, "JPEG", quality=30)

        res_g, rc_g = run_engine_cli(self.tmp_dir, {
            "mode": "enhance",
            "image_path": g_in,
            "output_path": g_out,
            "preset": "graphic",
            "upscale": 2,
            "dejpeg": 5,
            "sharpen": 5,
            "color_boost": 3,
        })
        self.assertEqual(rc_g, 0)
        self.assertTrue(res_g.get("deblur_used"))
        self.assertEqual(res_g.get("faces_restored"), 0)
        g_lan = cv2.resize(np.array(Image.open(g_in).convert("RGB")), (800, 520), interpolation=cv2.INTER_LANCZOS4)
        g_ai = np.array(Image.open(g_out).convert("RGB"))
        lap_g_lan = float(cv2.Laplacian(cv2.cvtColor(g_lan, cv2.COLOR_RGB2GRAY), cv2.CV_64F).var())
        lap_g_ai = float(cv2.Laplacian(cv2.cvtColor(g_ai, cv2.COLOR_RGB2GRAY), cv2.CV_64F).var())
        self.assertGreater(lap_g_ai, lap_g_lan * 3.0, f"Graphic sharpness {lap_g_ai:.1f} vs Lanczos {lap_g_lan:.1f}")

        # 3. Cartoon smiley PNG with alpha -> faces_restored MUST be 0 & corners remain transparent
        sm = Image.new("RGBA", (320, 320), (0, 0, 0, 0))
        dsm = ImageDraw.Draw(sm)
        dsm.ellipse([40, 40, 280, 280], fill=(235, 95, 120, 255))
        dsm.ellipse([100, 85, 220, 205], fill=(225, 180, 155, 255))
        dsm.ellipse([130, 120, 148, 138], fill=(35, 25, 20, 255))
        dsm.ellipse([172, 120, 190, 138], fill=(35, 25, 20, 255))
        dsm.arc([138, 148, 182, 175], 15, 165, fill=(185, 55, 70, 255), width=5)
        sm_arr = np.array(sm)
        sm_arr[:, :, :3] = cv2.GaussianBlur(sm_arr[:, :, :3], (0, 0), 1.8)
        sm_in = os.path.join(self.tmp_dir, "cartoon_smiley.png")
        sm_out = os.path.join(self.tmp_dir, "cartoon_smiley_2x.png")
        Image.fromarray(sm_arr, "RGBA").save(sm_in, "PNG")
        res_sm, rc_sm = run_engine_cli(self.tmp_dir, {
            "mode": "enhance",
            "image_path": sm_in,
            "output_path": sm_out,
            "preset": "photo",
            "upscale": 2,
            "dejpeg": 5,
            "sharpen": 5,
            "color_boost": 3,
        })
        self.assertEqual(rc_sm, 0)
        self.assertEqual(res_sm.get("faces_restored"), 0, "Cartoon smiley must NOT trigger GFPGAN face restoration")
        with Image.open(sm_out) as im_sm:
            self.assertEqual(im_sm.mode, "RGBA")
            self.assertEqual(int(np.array(im_sm)[2, 2, 3]), 0)

    def test_08_worker_fast_ready_and_clean_stderr(self):
        """Persistent --worker signals ready immediately (<5s) and suppresses ONNX stderr flood."""
        import time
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
            self.assertLess(dt, 5.0, f"PhotoFix worker took too long to signal ready: {dt:.2f}s")
            self.assertTrue(json.loads(ready_line).get("ready"))

            im = Image.new("RGB", (180, 140), (240, 240, 240))
            ImageDraw.Draw(im).rectangle([30, 30, 150, 110], fill=(40, 90, 180))
            blur_arr = cv2.GaussianBlur(np.array(im), (0, 0), 2.0)
            in_p = os.path.join(self.tmp_dir, "w_blur.png")
            out_img = os.path.join(self.tmp_dir, "w_enh.png")
            out_json = os.path.join(self.tmp_dir, "w_res.json")
            Image.fromarray(blur_arr, "RGB").save(in_p, "PNG")

            proc.stdin.write(json.dumps({
                "id": "p1",
                "out_path": out_json,
                "config": {
                    "mode": "enhance",
                    "image_path": in_p,
                    "output_path": out_img,
                    "preset": "photo",
                    "upscale": 2,
                    "dejpeg": 4,
                    "sharpen": 5,
                    "color_boost": 2,
                },
            }) + "\n")
            proc.stdin.flush()
            resp = json.loads(proc.stdout.readline())
            self.assertEqual(resp["id"], "p1")
            self.assertTrue(resp["result"]["ok"])
            self.assertTrue(resp["result"].get("deblur_used"))

            proc.stdin.write("__EXIT__\n")
            proc.stdin.flush()
            _, err_txt = proc.communicate(timeout=15)
            self.assertLess(len(err_txt), 4096, f"ONNX stderr spam exceeded 4KB ({len(err_txt)} bytes): {err_txt[:300]}")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()


if __name__ == "__main__":
    unittest.main(verbosity=2)
