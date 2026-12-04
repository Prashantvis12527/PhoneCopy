#!/usr/bin/env python3
"""Draw the Phone Copy app icon and build icon.icns (needs Pillow and macOS iconutil)."""
import os
import subprocess
import sys

from PIL import Image, ImageChops, ImageDraw, ImageFilter

HERE = os.path.dirname(os.path.abspath(__file__))
S = 2048                      # draw big, then scale down for smooth edges


def lerp(a, b, t):
    return tuple(round(x + (y - x) * t) for x, y in zip(a, b))


def draw_icon():
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    body = int(S * 0.805)                   # macOS icons leave a margin around the artwork
    x0 = (S - body) // 2
    radius = int(body * 0.225)

    # soft drop shadow
    shadow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle([x0, x0 + S // 60, x0 + body, x0 + body + S // 60], radius, fill=(10, 20, 60, 120))
    img.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(S // 55)))

    # vertical blue gradient clipped to the rounded square
    top, bottom = (59, 130, 246), (29, 78, 216)
    grad = Image.new("RGBA", (body, body))
    gd = ImageDraw.Draw(grad)
    for y in range(body):
        gd.line([(0, y), (body, y)], fill=lerp(top, bottom, y / body) + (255,))
    mask = Image.new("L", (body, body), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, body - 1, body - 1], radius, fill=255)
    tile = Image.new("RGBA", (body, body), (0, 0, 0, 0))
    tile.paste(grad, (0, 0), mask)

    # a faint top highlight
    glow = Image.new("RGBA", (body, body), (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse([-body * 0.3, -body * 0.9, body * 1.3, body * 0.38], fill=(255, 255, 255, 46))
    glow = glow.filter(ImageFilter.GaussianBlur(body * 0.045))
    glow.putalpha(ImageChops.multiply(glow.getchannel("A"), mask))
    tile.alpha_composite(glow)
    img.alpha_composite(tile, (x0, x0))

    # the swap arrows: two arrows pointing opposite ways (Mac <-> phone)
    g = ImageDraw.Draw(img)
    u = body / 24.0
    ox = x0 + body * 0.20
    oy = x0 + body * 0.20
    scale = 0.60 * u * 24 / 24.0
    P = lambda px, py: (ox + px * scale * 1.0, oy + py * scale * 1.0)
    w = int(body * 0.055)
    white = (255, 255, 255, 255)

    def stroke(*pts):
        xy = [P(*p) for p in pts]
        g.line(xy, fill=white, width=w, joint="curve")
        for (px, py) in xy:                      # round caps and joints
            g.ellipse([px - w / 2, py - w / 2, px + w / 2, py + w / 2], fill=white)
    stroke((3.0, 6.0), (21.0, 6.0))
    stroke((16.5, 1.5), (21.0, 6.0), (16.5, 10.5))
    stroke((21.0, 18.0), (3.0, 18.0))
    stroke((7.5, 13.5), (3.0, 18.0), (7.5, 22.5))
    return img


def main():
    master = draw_icon()
    master_png = os.path.join(HERE, "icon_1024.png")
    master.resize((1024, 1024), Image.LANCZOS).save(master_png)
    iconset = os.path.join(HERE, "icon.iconset")
    os.makedirs(iconset, exist_ok=True)
    for base in (16, 32, 128, 256, 512):
        for scale, suffix in ((1, ""), (2, "@2x")):
            px = base * scale
            master.resize((px, px), Image.LANCZOS).save(os.path.join(iconset, f"icon_{base}x{base}{suffix}.png"))
    subprocess.run(["iconutil", "-c", "icns", iconset, "-o", os.path.join(HERE, "icon.icns")], check=True)
    print("wrote", os.path.join(HERE, "icon.icns"))


if __name__ == "__main__":
    sys.exit(main())
