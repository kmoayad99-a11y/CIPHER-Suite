"""Pillow-rendered multi-resolution CIPHER PDF Studio desktop application icon (.ico & .png)."""

from __future__ import annotations

import os
from PIL import Image, ImageDraw, ImageFilter, ImageFont

INK_DARK = (15, 15, 14, 255)
EMERALD = (10, 157, 108, 255)
EMERALD_BRIGHT = (22, 198, 138, 255)
BONE = (243, 239, 230, 255)
CRIMSON = (220, 62, 68, 255)
TEAL = (20, 184, 166, 255)


def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in (r"C:\Windows\Fonts\segoeuib.ttf", r"C:\Windows\Fonts\arialbd.ttf"):
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def _render_icon(size: int, cp_logo_path: str | None = None) -> Image.Image:
    ss = max(256, size * 4)
    pad = int(ss * 0.045)
    rad = int(ss * 0.22)

    base = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
    g_small = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    px = g_small.load()
    for y in range(64):
        for x in range(64):
            t = max(0.0, min(1.0, (y * 0.80 + x * 0.30) / 70.0))
            px[x, y] = (int(28 + (11 - 28) * t), int(30 + (12 - 30) * t), int(27 + (11 - 27) * t), 255)
    grad = g_small.resize((ss, ss), Image.Resampling.BILINEAR)
    mask = Image.new("L", (ss, ss), 0)
    ImageDraw.Draw(mask).rounded_rectangle([pad, pad, ss - pad, ss - pad], radius=rad, fill=255)
    base.paste(grad, (0, 0), mask)

    sheen = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
    ImageDraw.Draw(sheen).ellipse([int(ss * 0.05), -int(ss * 0.30), int(ss * 0.95), int(ss * 0.42)], fill=(255, 255, 255, 22))
    base.paste(Image.alpha_composite(base, sheen), (0, 0), mask)
    ImageDraw.Draw(base).rounded_rectangle([pad, pad, ss - pad, ss - pad], radius=rad, outline=EMERALD, width=max(4, ss // 30))

    glow = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse([int(ss * 0.16), int(ss * 0.16), int(ss * 0.84), int(ss * 0.84)], fill=(10, 157, 108, 34))
    base.alpha_composite(glow.filter(ImageFilter.GaussianBlur(radius=max(6, ss // 18))))
    d = ImageDraw.Draw(base)

    # Folded Warm Bone PDF sheet
    px0, py0 = int(ss * 0.24), int(ss * 0.20)
    px1, py1 = int(ss * 0.75), int(ss * 0.80)
    fold = int(ss * 0.14)
    d.polygon([(px0, py0), (px1 - fold, py0), (px1, py0 + fold), (px1, py1), (px0, py1)], fill=BONE)
    d.polygon([(px1 - fold, py0), (px1, py0 + fold), (px1 - fold, py0 + fold)], fill=(188, 182, 168, 255))
    d.line([(px1 - fold, py0 + fold), (px1, py0 + fold)], fill=(140, 134, 122, 160), width=max(2, ss // 160))

    # Crimson PDF ribbon
    band_h = max(8, int(ss * 0.155))
    band_y = int(ss * 0.375)
    band_x0 = px0 - int(ss * 0.05)
    band_x1 = int(ss * 0.68)
    d.rounded_rectangle([band_x0, band_y, band_x1, band_y + band_h], radius=max(3, ss // 36), fill=CRIMSON)
    if size >= 24:
        font = _load_font(int(band_h * 0.72))
        tb = d.textbbox((0, 0), "PDF", font=font)
        tw, th = tb[2] - tb[0], tb[3] - tb[1]
        d.text((band_x0 + (band_x1 - band_x0 - tw) // 2 - tb[0], band_y + (band_h - th) // 2 - tb[1]), "PDF", font=font, fill=(255, 252, 247, 255))

    # Imposition layout grid blocks
    gx0 = px0 + int(ss * 0.065)
    gy0 = band_y + band_h + int(ss * 0.06)
    cell_w, cell_h, gap, cr = int(ss * 0.175), int(ss * 0.14), max(3, int(ss * 0.038)), max(3, int(ss * 0.022))
    for x0, col, line_col in ((gx0, EMERALD, (210, 248, 232, 230)), (gx0 + cell_w + gap, TEAL, (216, 252, 246, 230))):
        d.rounded_rectangle([x0, gy0, x0 + cell_w, gy0 + cell_h], radius=cr, fill=col)
        d.rounded_rectangle([x0 + int(cell_w * 0.18), gy0 + int(cell_h * 0.26), x0 + int(cell_w * 0.82), gy0 + int(cell_h * 0.42)], radius=max(1, ss // 180), fill=line_col)
        d.rounded_rectangle([x0 + int(cell_w * 0.18), gy0 + int(cell_h * 0.56), x0 + int(cell_w * 0.65), gy0 + int(cell_h * 0.70)], radius=max(1, ss // 180), fill=line_col)

    # Registration crop marks floating cleanly inside outer border
    mw, ml, mo = max(3, ss // 44), max(5, int(ss * 0.062)), max(3, int(ss * 0.028))
    for cx, sx in ((px0, -1), (px1, 1)):
        for cy, sy in ((py0, -1), (py1, 1)):
            if sx == 1 and sy == 1 and size >= 24:
                continue
            d.line([(cx + sx * mo, cy), (cx + sx * (mo + ml), cy)], fill=EMERALD_BRIGHT, width=mw)
            d.line([(cx, cy + sy * mo), (cx, cy + sy * (mo + ml))], fill=EMERALD_BRIGHT, width=mw)

    # Small subtle CP seal at bottom-right corner
    if size >= 24 and cp_logo_path and os.path.exists(cp_logo_path):
        cx, cy, diam = int(ss * 0.76), int(ss * 0.77), int(ss * 0.26)
        r = diam // 2
        bsh = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
        ImageDraw.Draw(bsh).ellipse([cx - r - 2, cy - r + 4, cx + r + 2, cy + r + 8], fill=(0, 0, 0, 140))
        base.alpha_composite(bsh.filter(ImageFilter.GaussianBlur(radius=max(2, ss // 110))))
        ImageDraw.Draw(base).ellipse([cx - r, cy - r, cx + r, cy + r], fill=INK_DARK, outline=EMERALD_BRIGHT, width=max(2, int(diam * 0.045)))
        cp = Image.open(cp_logo_path).convert("RGBA")
        bbox = cp.getbbox()
        if bbox:
            cp = cp.crop(bbox)
        inner = int(diam * 0.82)
        cp = cp.resize((inner, inner), Image.Resampling.LANCZOS)
        base.alpha_composite(cp, (cx - inner // 2, cy - inner // 2))

    return base.resize((size, size), Image.Resampling.LANCZOS)


def generate_app_icons(assets_dir: str) -> str:
    os.makedirs(assets_dir, exist_ok=True)
    cp_logo = os.path.join(assets_dir, "cipher_logo_dark.png")
    sizes = [256, 128, 64, 48, 32, 24, 16]
    imgs = [_render_icon(s, cp_logo) for s in sizes]
    ico_path = os.path.join(assets_dir, "app_icon.ico")
    imgs[0].save(ico_path, format="ICO", sizes=[(s, s) for s in sizes], append_images=imgs[1:])
    png_path = os.path.join(assets_dir, "app_icon.png")
    imgs[0].save(png_path, format="PNG")
    return ico_path


if __name__ == "__main__":
    root_dir = os.path.dirname(os.path.abspath(__file__))
    out = generate_app_icons(os.path.join(root_dir, "assets"))
    print("Generated CIPHER PDF Studio icons:", out)
