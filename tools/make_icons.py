#!/usr/bin/env python3
"""生成 aiControl 应用图标：母图 + Tauri 全套（png/ico）。

    python tools/make_icons.py

设计：品牌渐变圆角底 + 白色日历卡片（蓝色顶栏、挂环）+ 品牌蓝对勾 + AI 四角星。
4 倍超采样绘制后 LANCZOS 降采样，16px 下边缘依然干净。
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parents[1]
MASTER = ROOT / "desktop-tauri/app-icon/app-icon.png"
OUT = ROOT / "desktop-tauri/src-tauri/icons"

S = 1024          # 母图尺寸
K = 4             # 超采样倍数
W = S * K

BRAND = (79, 107, 245)      # #4F6BF5 面板主色
BG_TOP = (0x94, 0xA2, 0xFF)
BG_BOT = (0x3A, 0x4C, 0xC6)


def lerp(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def R(v):
    return v * K


def star(d, cx, cy, r, fill, pinch=0.26):
    """四角星（内凹菱形）。"""
    q = r * pinch
    pts = [(cx, cy - r), (cx + q, cy - q), (cx + r, cy), (cx + q, cy + q),
           (cx, cy + r), (cx - q, cy + q), (cx - r, cy), (cx - q, cy - q)]
    d.polygon([(R(x), R(y)) for x, y in pts], fill=fill)


def capsule(d, cx, y0, y1, half_w, fill):
    d.rounded_rectangle([R(cx - half_w), R(y0), R(cx + half_w), R(y1)], radius=R(half_w), fill=fill)


def render_master() -> Image.Image:
    img = Image.new("RGBA", (W, W), (0, 0, 0, 0))

    # ---- 背景：对角渐变 + 右下压暗 + 左上柔光 ----
    grad = Image.new("RGBA", (W, W))
    gd = ImageDraw.Draw(grad)
    for y in range(W):
        gd.line([(0, y), (W, y)], fill=lerp(BG_TOP, BG_BOT, y / (W - 1)) + (255,))
    ov = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    od = ImageDraw.Draw(ov)
    for x in range(0, W, 16):
        od.rectangle([x, 0, x + 16, W], fill=(20, 26, 84, int(78 * x / W)))
    grad = Image.alpha_composite(grad, ov)
    glow = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse([-0.28 * W, -0.38 * W, 0.68 * W, 0.40 * W], fill=(255, 255, 255, 56))
    glow = glow.filter(ImageFilter.GaussianBlur(0.10 * W))
    bg = Image.alpha_composite(grad, glow)
    mask = Image.new("L", (W, W), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, W - 1, W - 1], radius=int(0.215 * W), fill=255)
    img.paste(bg, (0, 0), mask)
    d = ImageDraw.Draw(img)

    # ---- 卡片投影 ----
    card = [R(258), R(342), R(774), R(802)]
    sh = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    ImageDraw.Draw(sh).rounded_rectangle([card[0] + R(14), card[1] + R(38), card[2] + R(14), card[3] + R(38)],
                                          radius=R(68), fill=(14, 20, 60, 120))
    sh = sh.filter(ImageFilter.GaussianBlur(R(24)))
    img.alpha_composite(sh)
    d = ImageDraw.Draw(img)

    # ---- 挂环（下半截被卡片盖住，露出圆头）----
    for cx in (398, 634):
        capsule(d, cx, 254, 396, 23, (255, 255, 255, 255))

    # ---- 白色卡片 ----
    d.rounded_rectangle(card, radius=R(68), fill=(255, 255, 255, 255))

    # ---- 蓝色顶栏：整卡画蓝 → 与卡片圆角 mask、顶栏条 mask 求交 ----
    card_mask = Image.new("L", (W, W), 0)
    ImageDraw.Draw(card_mask).rounded_rectangle(card, radius=R(68), fill=255)
    band = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    ImageDraw.Draw(band).rounded_rectangle(card, radius=R(68), fill=BRAND + (255,))
    strip = Image.new("L", (W, W), 0)
    ImageDraw.Draw(strip).rectangle([0, 0, W, R(478)], fill=255)
    band.putalpha(ImageChops.multiply(band.split()[3], ImageChops.multiply(card_mask, strip)))
    img.alpha_composite(band)
    d = ImageDraw.Draw(img)

    # ---- 顶栏上的日期点（白，弱透明度，暗示日历）----
    for i, (x, y) in enumerate([(330, 428), (398, 428), (466, 428), (602, 428), (670, 428)]):
        r = 15
        d.ellipse([R(x - r), R(y - r), R(x + r), R(y + r)], fill=(255, 255, 255, 120 if i != 1 else 210))

    # ---- 品牌蓝对勾（圆头圆角）----
    pts = [(386, 656), (488, 754), (676, 556)]
    w = 64
    for a, b in zip(pts, pts[1:]):
        d.line([R(a[0]), R(a[1]), R(b[0]), R(b[1])], fill=BRAND + (255,), width=R(w))
    for x, y in pts:
        r = R(w) // 2
        d.ellipse([R(x) - r, R(y) - r, R(x) + r, R(y) + r], fill=BRAND + (255,))

    # ---- AI 四角星 ----
    star(d, 826, 268, 86, (255, 255, 255, 240))
    star(d, 906, 396, 44, (255, 255, 255, 200))
    star(d, 196, 300, 30, (255, 255, 255, 150))

    return img.resize((S, S), Image.LANCZOS)


def main() -> int:
    MASTER.parent.mkdir(parents=True, exist_ok=True)
    base = render_master()
    base.save(MASTER)
    print(f"母图: {MASTER}")

    OUT.mkdir(parents=True, exist_ok=True)
    for name, size in [("32x32.png", 32), ("128x128.png", 128), ("128x128@2x.png", 256),
                       ("icon.png", 512), ("Square44x44Logo.png", 44), ("Square150x150Logo.png", 150)]:
        base.resize((size, size), Image.LANCZOS).save(OUT / name)
    base.resize((256, 256), Image.LANCZOS).save(OUT / "icon.ico",
                                                sizes=[(16, 16), (32, 32), (48, 48), (256, 256)])

    if sys.platform == "darwin":
        iconset = OUT / "icon.iconset"
        iconset.mkdir(exist_ok=True)
        for px, suffix in [(16, "16x16"), (32, "16x16@2x"), (32, "32x32"), (64, "32x32@2x"),
                           (128, "128x128"), (256, "128x128@2x"), (256, "256x256"),
                           (512, "256x256@2x"), (512, "512x512"), (1024, "512x512@2x")]:
            base.resize((px, px), Image.LANCZOS).save(iconset / f"icon_{suffix}.png")
        subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(OUT / "icon.icns")], check=True)
    else:
        base.resize((512, 512), Image.LANCZOS).save(OUT / "icon.icns")  # 占位，Windows 构建不使用

    print(f"图标已生成 → {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
