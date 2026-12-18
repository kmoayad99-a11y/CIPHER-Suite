#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""End-to-end scannability test: renders JS vector QR specs to PNG and decodes via OpenCV."""

import json
import os
import subprocess
import sys
import tempfile

import cv2
import numpy as np
from PIL import Image, ImageDraw

NODE_EXE = r"C:\Users\Dell\.local\node\node.exe"
CORE_JS = r"c:\Users\Dell\Desktop\JFM\IDE\Illustrator_Vector_QR_Barcode\js\qr_barcode_core.js"

TEST_CASES = [
    ("url_square", "https://example.com/sticker/123", {"dotStyle": "square", "ecLevel": "M", "addWhiteBg": True, "logoCutout": False}),
    ("whatsapp_round", "https://wa.me/966501234567?text=Order%20Ready", {"dotStyle": "rounded", "ecLevel": "Q", "addWhiteBg": True, "logoCutout": False}),
    ("wifi_dots", "WIFI:T:WPA;S:CoffeeShop;P:Espresso#2026;;", {"dotStyle": "dots", "ecLevel": "M", "addWhiteBg": True, "logoCutout": False}),
    ("vcard_v5", "BEGIN:VCARD\nVERSION:3.0\nFN:Ahmad Al-Otaibi\nORG:PrintShop\nTEL;TYPE=CELL:+966501234567\nEND:VCARD", {"dotStyle": "square", "ecLevel": "M", "addWhiteBg": True, "logoCutout": False}),
    ("arabic_utf8", "مكتبة الإبداع للطباعة", {"dotStyle": "square", "ecLevel": "M", "addWhiteBg": True, "logoCutout": False}),
    ("long_v7_bch", "https://printshop.example.com/orders/bulk?batch=2026-11&client=vip&notes=" + ("X" * 80), {"dotStyle": "square", "ecLevel": "H", "addWhiteBg": True, "logoCutout": False}),
    ("logo_cutout_dots", "https://printshop.example.com/menu", {"dotStyle": "dots", "ecLevel": "H", "addWhiteBg": True, "logoCutout": True}),
    ("video_catbox_play_square", "https://files.catbox.moe/abc123.mp4", {"dotStyle": "square", "ecLevel": "M", "addWhiteBg": True, "centerIcon": "play"}),
    ("video_youtube_play_rounded", "https://youtu.be/dQw4w9WgXcQ", {"dotStyle": "rounded", "ecLevel": "M", "addWhiteBg": True, "centerIcon": "play"}),
    ("video_drive_play_dots", "https://drive.google.com/file/d/1A2B3C4D5E6F7G8H9/view", {"dotStyle": "dots", "ecLevel": "M", "addWhiteBg": True, "centerIcon": "play"}),
]


def rasterize_spec(spec, px_size=520):
    img = Image.new("RGB", (px_size, px_size), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    for r in spec.get("rects", []):
        x0 = int(round(r["x"] * px_size))
        y0 = int(round(r["y"] * px_size))
        x1 = int(round((r["x"] + r["w"]) * px_size)) - 1
        y1 = int(round((r["y"] + r["h"]) * px_size)) - 1
        draw.rectangle([x0, y0, max(x0, x1), max(y0, y1)], fill=(0, 0, 0))
    for c in spec.get("circles", []):
        cx = c["cx"] * px_size
        cy = c["cy"] * px_size
        rad = c["r"] * px_size
        draw.ellipse([cx - rad, cy - rad, cx + rad, cy + rad], fill=(0, 0, 0))
    for rd in spec.get("roundedRects", []):
        x0 = int(round(rd["x"] * px_size))
        y0 = int(round(rd["y"] * px_size))
        x1 = int(round((rd["x"] + rd["w"]) * px_size)) - 1
        y1 = int(round((rd["y"] + rd["h"]) * px_size)) - 1
        draw.rounded_rectangle([x0, y0, max(x0, x1), max(y0, y1)], radius=max(1, int(round(rd["rx"] * px_size))), fill=(0, 0, 0))
    pb = spec.get("playBadge")
    if pb and pb.get("tri"):
        cx = pb["cx"] * px_size
        cy = pb["cy"] * px_size
        rad = pb["r"] * px_size
        draw.ellipse([cx - rad, cy - rad, cx + rad, cy + rad], fill=(0, 0, 0))
        tri_pts = [(p[0] * px_size, p[1] * px_size) for p in pb["tri"]]
        draw.polygon(tri_pts, fill=(255, 255, 255))
    return img


def main():
    payload = [{"name": n, "text": t, "opts": o} for n, t, o in TEST_CASES]
    node_script = f"""
const Core = require({json.dumps(CORE_JS)});
const cases = {json.dumps(payload, ensure_ascii=False)};
const results = cases.map(c => ({{ name: c.name, text: c.text, spec: Core.buildQrVectorSpec(c.text, c.opts) }}));
process.stdout.write(JSON.stringify(results));
"""
    proc = subprocess.run([NODE_EXE, "-"], input=node_script, capture_output=True, text=True, encoding="utf-8")
    if proc.returncode != 0:
        raise RuntimeError(f"Node generation failed: {proc.stderr}")
    items = json.loads(proc.stdout)

    det_std = cv2.QRCodeDetector()
    det_aruco = cv2.QRCodeDetectorAruco() if hasattr(cv2, "QRCodeDetectorAruco") else None
    for item in items:
        spec = item["spec"]
        assert spec["ok"], f"{item['name']} encode failed: {spec}"
        img = rasterize_spec(spec, px_size=520)
        bgr = cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)
        decoded, points, _ = det_std.detectAndDecode(bgr)
        if decoded != item["text"] and det_aruco is not None:
            decoded, points, _ = det_aruco.detectAndDecode(bgr)
        if decoded != item["text"]:
            raise AssertionError(
                f"QR decode mismatch for {item['name']} (V{spec['version']} EC={spec['ecLevel']}):\n"
                f"  expected: {item['text']!r}\n"
                f"  decoded:  {decoded!r}"
            )
        print(f"[SCANNABLE OK] {item['name']} (V{spec['version']} {spec['size']}x{spec['size']} EC={spec['ecLevel']} style={spec['dotStyle']})")

    print(f"ALL {len(TEST_CASES)} REAL OPENCV QR DECODE TESTS PASSED")


if __name__ == "__main__":
    main()
