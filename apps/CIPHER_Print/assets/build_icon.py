"""Generate crisp multi-resolution CIPHER Print (BatchPrint) app icons (.ico and .png)."""

from __future__ import annotations

import os
from PIL import Image, ImageDraw, ImageFilter

INK_DARK = (15, 15, 14, 255)
INK_MID = (24, 25, 23, 255)
EMERALD = (10, 157, 108, 255)
EMERALD_BRIGHT = (22, 198, 138, 255)
EMERALD_DEEP = (6, 98, 67, 255)
EMERALD_DARK = (5, 64, 44, 255)
BONE = (243, 239, 230, 255)
BONE_SOFT = (224, 219, 208, 255)


def _gradient_squircle(s: int, pad: int, radius: int, c_top, c_bot, border_color, border_width: int) -> Image.Image:
    base = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    g_small = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    px = g_small.load()
    for y in range(64):
        for x in range(64):
            t = max(0.0, min(1.0, (y * 0.80 + x * 0.30) / 70.0))
            px[x, y] = (
                int(c_top[0] + (c_bot[0] - c_top[0]) * t),
                int(c_top[1] + (c_bot[1] - c_top[1]) * t),
                int(c_top[2] + (c_bot[2] - c_top[2]) * t),
                255,
            )
    grad = g_small.resize((s, s), Image.Resampling.BILINEAR)
    mask = Image.new("L", (s, s), 0)
    ImageDraw.Draw(mask).rounded_rectangle([pad, pad, s - pad, s - pad], radius=radius, fill=255)
    base.paste(grad, (0, 0), mask)

    sheen = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    ImageDraw.Draw(sheen).ellipse([int(s * 0.05), -int(s * 0.30), int(s * 0.95), int(s * 0.42)], fill=(255, 255, 255, 22))
    base.paste(Image.alpha_composite(base, sheen), (0, 0), mask)
    ImageDraw.Draw(base).rounded_rectangle([pad, pad, s - pad, s - pad], radius=radius, outline=border_color, width=border_width)
    return base


def draw_batchprint_icon(size: int = 256, cp_logo_path: str | None = None) -> Image.Image:
    """Draw the CIPHER Print icon: classic batch printer + stacked sheets on CIPHER Emerald + subtle CP seal."""
    ss = max(256, size * 4)
    pad = int(ss * 0.045)
    rad = int(ss * 0.22)
    img = _gradient_squircle(ss, pad, rad, (16, 174, 120), (6, 94, 64), (42, 214, 154, 170), max(3, ss // 64))

    sh = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
    ImageDraw.Draw(sh).rounded_rectangle(
        [int(ss * 0.16), int(ss * 0.43), int(ss * 0.84), int(ss * 0.72)],
        radius=int(ss * 0.08),
        fill=(0, 35, 22, 95),
    )
    img.alpha_composite(sh.filter(ImageFilter.GaussianBlur(radius=max(3, ss // 60))))
    d = ImageDraw.Draw(img)

    # Top paper tray with 2 horizontal lines
    d.rounded_rectangle([int(ss * 0.27), int(ss * 0.17), int(ss * 0.69), int(ss * 0.44)], radius=int(ss * 0.045), fill=BONE, outline=EMERALD_DARK, width=max(2, ss // 90))
    d.rounded_rectangle([int(ss * 0.34), int(ss * 0.245), int(ss * 0.61), int(ss * 0.285)], radius=int(ss * 0.015), fill=EMERALD_DEEP)
    d.rounded_rectangle([int(ss * 0.34), int(ss * 0.32), int(ss * 0.54), int(ss * 0.36)], radius=int(ss * 0.015), fill=EMERALD)

    # Printer body
    d.rounded_rectangle([int(ss * 0.14), int(ss * 0.40), int(ss * 0.82), int(ss * 0.69)], radius=int(ss * 0.085), fill=BONE, outline=EMERALD_DARK, width=max(2, ss // 85))
    d.rounded_rectangle([int(ss * 0.22), int(ss * 0.475), int(ss * 0.62), int(ss * 0.53)], radius=int(ss * 0.024), fill=INK_MID)
    lx, ly, lr = int(ss * 0.715), int(ss * 0.503), int(ss * 0.036)
    d.ellipse([lx - lr, ly - lr, lx + lr, ly + lr], fill=EMERALD_BRIGHT, outline=EMERALD_DARK, width=max(2, ss // 130))
    d.rounded_rectangle([int(ss * 0.24), int(ss * 0.60), int(ss * 0.72), int(ss * 0.655)], radius=int(ss * 0.02), fill=INK_DARK)

    # Stacked output sheets
    sw = max(3, int(ss * 0.022))
    d.rounded_rectangle([int(ss * 0.36), int(ss * 0.775), int(ss * 0.60), int(ss * 0.865)], radius=int(ss * 0.026), fill=BONE_SOFT, outline=EMERALD_DARK, width=sw)
    d.rounded_rectangle([int(ss * 0.31), int(ss * 0.71), int(ss * 0.65), int(ss * 0.805)], radius=int(ss * 0.026), fill=BONE, outline=EMERALD_DARK, width=sw)
    d.rounded_rectangle([int(ss * 0.26), int(ss * 0.625), int(ss * 0.70), int(ss * 0.745)], radius=int(ss * 0.028), fill=(255, 253, 248, 255), outline=EMERALD_DARK, width=sw)
    d.rounded_rectangle([int(ss * 0.33), int(ss * 0.665), int(ss * 0.63), int(ss * 0.692)], radius=int(ss * 0.012), fill=EMERALD)

    # Small subtle CP seal in top-right corner
    if size >= 24 and cp_logo_path and os.path.exists(cp_logo_path):
        cx, cy, diam = int(ss * 0.79), int(ss * 0.21), int(ss * 0.27)
        r = diam // 2
        bsh = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
        ImageDraw.Draw(bsh).ellipse([cx - r - 2, cy - r + 4, cx + r + 2, cy + r + 8], fill=(0, 0, 0, 140))
        img.alpha_composite(bsh.filter(ImageFilter.GaussianBlur(radius=max(2, ss // 110))))
        ImageDraw.Draw(img).ellipse([cx - r, cy - r, cx + r, cy + r], fill=INK_DARK, outline=BONE, width=max(2, int(diam * 0.045)))
        cp = Image.open(cp_logo_path).convert("RGBA")
        bbox = cp.getbbox()
        if bbox:
            cp = cp.crop(bbox)
        inner = int(diam * 0.82)
        cp = cp.resize((inner, inner), Image.Resampling.LANCZOS)
        img.alpha_composite(cp, (cx - inner // 2, cy - inner // 2))

    return img.resize((size, size), Image.Resampling.LANCZOS)


def build_icons(assets_dir: str) -> tuple[str, str]:
    os.makedirs(assets_dir, exist_ok=True)
    cp_logo = os.path.join(assets_dir, "cipher_logo_dark.png")
    sizes = [256, 128, 64, 48, 32, 24, 16]
    imgs = [draw_batchprint_icon(s, cp_logo) for s in sizes]

    for stem in ("cipher_print", "batchprint"):
        png_path = os.path.join(assets_dir, f"{stem}.png")
        ico_path = os.path.join(assets_dir, f"{stem}.ico")
        imgs[0].save(png_path, format="PNG")
        imgs[0].save(ico_path, format="ICO", sizes=[(s, s) for s in sizes], append_images=imgs[1:])

    return os.path.join(assets_dir, "cipher_print.png"), os.path.join(assets_dir, "cipher_print.ico")


if __name__ == "__main__":
    here = os.path.dirname(os.path.abspath(__file__))
    p, i = build_icons(here)
    print("Generated CIPHER Print icons:", p, i)
