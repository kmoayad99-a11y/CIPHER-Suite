"""Generate distinct CIPHER PRO icon for CIPHER Drop (Floating Shelf + Drop Arrow + Shake Motion Arcs + CP Seal)."""

from __future__ import annotations

import math
import os
import shutil

from PIL import Image, ImageDraw, ImageFilter


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ASSETS = os.path.join(ROOT, "assets")
CP_LOGO_SRC = r"c:\Users\Dell\Desktop\JFM\IDE\BatchPrint\assets\cipher_logo_dark.png"


def build_icon() -> None:
    os.makedirs(ASSETS, exist_ok=True)
    cp_dst = os.path.join(ASSETS, "cipher_logo_dark.png")
    if os.path.isfile(CP_LOGO_SRC) and not os.path.isfile(cp_dst):
        shutil.copy2(CP_LOGO_SRC, cp_dst)

    # Render at 1024x1024 supersampled -> crisp anti-aliased 512 PNG & multi-res ICO
    S = 1024
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    # 1. Deep CIPHER Ink squircle base (#0f0f0e) with rich subtle diagonal gradient
    pad = 44
    r = 215
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle([pad, pad, S - pad, S - pad], radius=r, fill=255)

    grad = Image.new("RGBA", (S, S), (15, 15, 14, 255))
    gd = ImageDraw.Draw(grad)
    # Soft emerald-mint ambient glow at bottom-center (where the floating shelf sits)
    glow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    gld = ImageDraw.Draw(glow)
    gld.ellipse([140, 420, 884, 1020], fill=(14, 194, 136, 95))
    gld.ellipse([220, 120, 804, 580], fill=(10, 157, 108, 42))
    glow = glow.filter(ImageFilter.GaussianBlur(95))
    grad = Image.alpha_composite(grad, glow)

    img.paste(grad, (0, 0), mask)

    # Crisp subtle rim stroke
    rim = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(rim).rounded_rectangle(
        [pad + 3, pad + 3, S - pad - 3, S - pad - 3],
        radius=r - 2,
        outline=(20, 194, 136, 130),
        width=7,
    )
    img = Image.alpha_composite(img, rim)
    d = ImageDraw.Draw(img)

    # 2. Floating Shelf / Dropover Tray (Vibrant Emerald Mint #14c288 -> #0a9d6c)
    tray_shadow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    tsd = ImageDraw.Draw(tray_shadow)
    tsd.rounded_rectangle([180, 595, 844, 795], radius=64, fill=(10, 157, 108, 120))
    tray_shadow = tray_shadow.filter(ImageFilter.GaussianBlur(34))
    img = Image.alpha_composite(img, tray_shadow)
    d = ImageDraw.Draw(img)

    # U-shaped sleek open Drop Shelf
    tray_x0, tray_y0, tray_x1, tray_y1 = 196, 560, 828, 788
    # Outer emerald shelf cradle
    d.rounded_rectangle([tray_x0, tray_y0, tray_x1, tray_y1], radius=62, fill=(10, 157, 108, 255))
    # Bright top lip highlight
    d.rounded_rectangle([tray_x0 + 8, tray_y0 + 8, tray_x1 - 8, tray_y1 - 24], radius=54, fill=(20, 194, 136, 255))
    # Inner dark ink recess (creates unmistakable floating tray/shelf cavity!)
    d.rounded_rectangle([tray_x0 + 44, tray_y0 - 20, tray_x1 - 44, tray_y1 - 46], radius=36, fill=(18, 20, 18, 255))
    # Emerald glowing shelf pill indicator on front of tray
    d.rounded_rectangle([422, tray_y1 - 29, 602, tray_y1 - 15], radius=7, fill=(238, 234, 225, 225))

    # 3. Floating File-Drop Arrow hovering above shelf in Warm Bone (#eeeae1)
    # Floating rounded document card tile behind arrow
    d.rounded_rectangle([380, 212, 644, 468], radius=48, fill=(28, 30, 27, 255), outline=(238, 234, 225, 230), width=16)
    # Bold downward drop arrow centered inside & diving into the shelf
    shaft_w = 54
    d.rounded_rectangle(
        [512 - shaft_w // 2, 276, 512 + shaft_w // 2, 560],
        radius=24,
        fill=(238, 234, 225, 255),
    )
    # Arrowhead chevrons
    arrow_pts = [
        (376, 488),
        (512, 628),
        (648, 488),
        (606, 448),
        (512, 544),
        (418, 448),
    ]
    d.polygon(arrow_pts, fill=(238, 234, 225, 255))

    # 4. Dynamic Shake Motion Arcs (left & right — signature Dropover mouse-shake cue!)
    arc_color = (20, 194, 136, 235)
    for offset, alpha in [(0, 235), (42, 135)]:
        col = (20, 194, 136, alpha)
        # Left motion wave
        d.arc([168 - offset, 260, 310 - offset, 430], start=138, end=222, fill=col, width=18)
        # Right motion wave
        d.arc([714 + offset, 260, 856 + offset, 430], start=-42, end=42, fill=col, width=18)

    # 5. Subtle CP Monogram Seal in top-right corner (brand unity without overpowering the icon!)
    if os.path.isfile(cp_dst):
        cp = Image.open(cp_dst).convert("RGBA")
        # Crop tight to logo
        bb = cp.getbbox()
        if bb:
            cp = cp.crop(bb)
        cp.thumbnail((124, 124), Image.Resampling.LANCZOS)
        # Small dark badge circle behind CP seal
        bx, by = 772, 126
        d.rounded_rectangle([bx - 18, by - 14, bx + cp.width + 18, by + cp.height + 14], radius=26, fill=(15, 15, 14, 215), outline=(238, 234, 225, 70), width=4)
        img.alpha_composite(cp, (bx, by))

    # Save 512px PNG & multi-resolution ICO (plus cache-busting copy cipher_drop_v1.ico)
    png_out = os.path.join(ASSETS, "cipher_drop.png")
    ico_out = os.path.join(ASSETS, "cipher_drop.ico")
    ico_v1 = os.path.join(ASSETS, "cipher_drop_v1.ico")

    img_512 = img.resize((512, 512), Image.Resampling.LANCZOS)
    img_512.save(png_out, format="PNG")
    img_512.save(
        ico_out,
        format="ICO",
        sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)],
    )
    shutil.copy2(ico_out, ico_v1)
    print(f"Generated: {png_out} and {ico_out}")


if __name__ == "__main__":
    build_icon()
