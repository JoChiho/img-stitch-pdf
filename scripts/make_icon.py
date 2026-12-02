#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""为 PDF 工具箱生成多尺寸应用图标 assets/app.ico。

现代扁平风格：圆角方形青蓝到青绿渐变底，上面错位叠放带折角的文档卡片，
配醒目的「PDF」字样。先在超采样画布上绘制再缩小；16/24/32px 使用简化
构图，保证缩成小图标后仍能认出是「叠在一起的文档」。
"""
from __future__ import annotations

import struct
import sys
from io import BytesIO
from pathlib import Path
from typing import Iterable, List, Optional, Sequence, Tuple

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

Color = Tuple[int, int, int]

BG_TOP = (37, 99, 235)       # #2563EB
BG_BOT = (13, 148, 136)      # #0D9488
CARD_FRONT = (255, 255, 255)
CARD_MID = (219, 234, 254)
CARD_BACK = (147, 197, 253)
FOLD_FACE = (241, 245, 249)
FOLD_UNDER = (15, 118, 110)
PHOTO_SKY = (186, 230, 253)
SUN = (251, 191, 36)
MOUNTAIN_BACK = (56, 189, 248)
MOUNTAIN_FRONT = (15, 118, 110)
TEXT = (30, 64, 175)         # #1E40AF
SHADOW = (8, 30, 60)

ICON_SIZES = (16, 24, 32, 48, 64, 128, 256)
MASTER = 1024

FONT_CANDIDATES: Sequence[Tuple[str, Optional[str]]] = (
    ("/usr/share/fonts/truetype/sand-box/google/Inter/Inter-VariableFont_opsz,wght.ttf", "ExtraBold"),
    ("/usr/share/fonts/truetype/sand-box/google/Geist/Geist-VariableFont_wght.ttf", "Bold"),
    ("/usr/share/fonts/truetype/sand-box/google/Outfit/Outfit-VariableFont_wght.ttf", "Bold"),
    (r"C:\Windows\Fonts\segoeuib.ttf", None),
    (r"C:\Windows\Fonts\arialbd.ttf", None),
    (r"C:\Windows\Fonts\calibrib.ttf", None),
    ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", None),
    ("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf", None),
)


def _project_dir() -> Path:
    here = Path(__file__).resolve()
    if here.parent.name == "scripts":
        return here.parent.parent
    return here.parent


def _lerp(a: int, b: int, t: float) -> int:
    return int(round(a + (b - a) * t))


def _lerp_color(c1: Sequence[int], c2: Sequence[int], t: float) -> Tuple[int, ...]:
    return tuple(_lerp(x, y, t) for x, y in zip(c1, c2))


def _diagonal_gradient(w: int, h: int, c1: Color, c2: Color) -> Image.Image:
    img = Image.new("RGB", (w, h))
    pix = img.load()
    denom = float(max(w + h - 2, 1))
    for y in range(h):
        for x in range(w):
            pix[x, y] = _lerp_color(c1, c2, (x + y) / denom)  # type: ignore[assignment]
    return img


def _rounded_mask(w: int, h: int, radius: int) -> Image.Image:
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), radius=radius, fill=255)
    return mask


def _load_font(size: int) -> ImageFont.ImageFont:
    for path, variation in FONT_CANDIDATES:
        p = Path(path)
        if not p.is_file():
            continue
        try:
            font = ImageFont.truetype(str(p), size=size)
            if variation and hasattr(font, "set_variation_by_name"):
                try:
                    font.set_variation_by_name(variation)
                except Exception:
                    if hasattr(font, "set_variation_by_axes"):
                        axes = font.get_variation_axes()
                        values = []
                        for ax in axes:
                            name = ax.get("name", b"")
                            if name in (b"Weight", b"wght"):
                                values.append(800)
                            else:
                                values.append(ax.get("default", 0))
                        font.set_variation_by_axes(values)
            return font
        except Exception:
            continue
    return ImageFont.load_default()


def _draw_photo(draw: ImageDraw.ImageDraw, box: Tuple[int, int, int, int]) -> None:
    x0, y0, x1, y1 = box
    w, h = x1 - x0, y1 - y0
    r = max(4, min(w, h) // 8)
    draw.rounded_rectangle(box, radius=r, fill=PHOTO_SKY)
    cx = x0 + int(w * 0.28)
    cy = y0 + int(h * 0.32)
    sr = max(3, int(min(w, h) * 0.16))
    draw.ellipse((cx - sr, cy - sr, cx + sr, cy + sr), fill=SUN)
    mid_y = y0 + int(h * 0.55)
    draw.polygon(
        [
            (x0, y1),
            (x0, mid_y + int(h * 0.1)),
            (x0 + int(w * 0.45), y0 + int(h * 0.38)),
            (x0 + int(w * 0.78), y1),
        ],
        fill=MOUNTAIN_BACK,
    )
    draw.polygon(
        [
            (x0 + int(w * 0.28), y1),
            (x0 + int(w * 0.62), y0 + int(h * 0.46)),
            (x1, y0 + int(h * 0.70)),
            (x1, y1),
        ],
        fill=MOUNTAIN_FRONT,
    )


def _draw_pdf_text(img: Image.Image, box: Tuple[int, int, int, int]) -> None:
    x0, y0, x1, y1 = box
    w, h = max(1, x1 - x0), max(1, y1 - y0)
    size = max(8, int(h * 0.98))
    text = "PDF"
    draw = ImageDraw.Draw(img)
    font = _load_font(size)
    for _ in range(16):
        bbox = draw.textbbox((0, 0), text, font=font, anchor="lt")
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        if tw <= w * 0.98 and th <= h:
            break
        size = max(6, int(size * 0.90))
        font = _load_font(size)
        if size <= 6:
            break
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    try:
        draw.text((cx, cy + 0.5), text, font=font, fill=TEXT + (255,), anchor="mm")
    except TypeError:
        bbox = draw.textbbox((0, 0), text, font=font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        draw.text((int(cx - tw / 2), int(cy - th / 2)), text, font=font, fill=TEXT)


def _card_with_fold(
    size: Tuple[int, int],
    fill: Color,
    fold: bool,
    radius: int,
    photo: bool,
    text: bool,
    outline: Optional[Color] = None,
    outline_w: int = 0,
) -> Image.Image:
    w, h = size
    card = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(card)
    draw.rounded_rectangle((0, 0, w - 1, h - 1), radius=radius, fill=fill + (255,))
    if outline and outline_w > 0:
        draw.rounded_rectangle(
            (0, 0, w - 1, h - 1),
            radius=radius,
            outline=outline + (255,),
            width=outline_w,
        )

    fold_w = int(w * 0.22)
    fold_h = int(h * 0.16)
    if fold and fold_w >= 4 and fold_h >= 4:
        mask = Image.new("L", (w, h), 255)
        md = ImageDraw.Draw(mask)
        md.polygon([(w, 0), (w - fold_w, 0), (w, fold_h)], fill=0)
        mask = ImageChops.multiply(mask, _rounded_mask(w, h, radius))
        under = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        ImageDraw.Draw(under).polygon(
            [(w - fold_w, 0), (w, 0), (w, fold_h)],
            fill=FOLD_UNDER + (255,),
        )
        cut = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        cut.paste(card, mask=mask)
        card = Image.alpha_composite(under, cut)
        draw = ImageDraw.Draw(card)
        pad = max(1, w // 256)
        draw.polygon(
            [
                (w - fold_w + pad, 0 + pad),
                (w - fold_w + pad, fold_h - pad),
                (w - pad, fold_h - pad),
            ],
            fill=FOLD_FACE + (255,),
        )
        draw.line(
            [(w - fold_w + pad, 0 + pad), (w - fold_w + pad, fold_h - pad), (w - pad, fold_h - pad)],
            fill=(148, 163, 184, 255),
            width=max(1, w // 128),
        )

    inner_l = int(w * 0.12)
    inner_r = int(w * 0.88)
    top = int(h * 0.16)
    if fold:
        top = max(top, int(fold_h * 0.55))
    mid = int(h * 0.62)
    bottom = int(h * 0.88)
    if photo and (inner_r - inner_l) >= 16 and (mid - top) >= 16:
        _draw_photo(draw, (inner_l, top, inner_r, mid))
    if text and (bottom - mid) >= 8:
        _draw_pdf_text(card, (inner_l, mid + max(2, h // 40), inner_r, bottom))
    return card


def _shadow_for(size: Tuple[int, int], radius: int, blur: int, alpha: int) -> Image.Image:
    w, h = size
    pad = blur * 2
    layer = Image.new("RGBA", (w + pad * 2, h + pad * 2), (0, 0, 0, 0))
    ImageDraw.Draw(layer).rounded_rectangle(
        (pad, pad, pad + w - 1, pad + h - 1),
        radius=radius,
        fill=SHADOW + (alpha,),
    )
    return layer.filter(ImageFilter.GaussianBlur(radius=blur))


def _paint_tile_background(tile: int, radius: int, border_w: Optional[int] = None) -> Image.Image:
    bg = _diagonal_gradient(tile, tile, BG_TOP, BG_BOT).convert("RGBA")
    sheen = Image.new("RGBA", (tile, tile), (0, 0, 0, 0))
    sp = sheen.load()
    for y in range(tile):
        t = 1.0 - (y / max(tile - 1, 1))
        a = int(70 * t * t)
        for x in range(tile):
            sp[x, y] = (255, 255, 255, a)
    bg = Image.alpha_composite(bg, sheen)
    mask = _rounded_mask(tile, tile, radius)
    tile_img = Image.new("RGBA", (tile, tile), (0, 0, 0, 0))
    tile_img.paste(bg, mask=mask)
    border = Image.new("RGBA", (tile, tile), (0, 0, 0, 0))
    bd = ImageDraw.Draw(border)
    bw = border_w if border_w is not None else max(2, tile // 80)
    bd.rounded_rectangle(
        (1, 1, tile - 2, tile - 2),
        radius=max(1, radius - 1),
        outline=(255, 255, 255, 70),
        width=bw,
    )
    bd.rounded_rectangle(
        (0, 0, tile - 1, tile - 1),
        radius=radius,
        outline=(15, 40, 80, 80),
        width=max(1, tile // 160),
    )
    return Image.alpha_composite(tile_img, border)


def render_detailed(master: int = MASTER) -> Image.Image:
    """Full artwork: 3 stacked pages, photo pictogram, PDF wordmark."""
    canvas = Image.new("RGBA", (master, master), (0, 0, 0, 0))
    inset = int(master * 0.08)
    tile = master - inset * 2
    radius = int(tile * 0.22)
    tile_img = _paint_tile_background(tile, radius)

    cw, ch = int(tile * 0.50), int(tile * 0.60)
    card_r = max(4, int(cw * 0.10))
    ox, oy = int(tile * 0.055), int(tile * 0.055)
    stack_w, stack_h = cw + ox * 2, ch + oy * 2
    base_x = (tile - stack_w) // 2
    base_y = (tile - stack_h) // 2 + int(tile * 0.02)

    layers = Image.new("RGBA", (tile, tile), (0, 0, 0, 0))
    blur = max(2, master // 80)

    def paste_card(dx: int, dy: int, fill: Color, folded: bool, with_photo: bool, with_text: bool) -> None:
        card = _card_with_fold((cw, ch), fill, folded, card_r, with_photo, with_text)
        shadow = _shadow_for((cw, ch), card_r, blur=blur, alpha=70)
        sx = base_x + dx - blur * 2 + max(1, master // 200)
        sy = base_y + dy - blur * 2 + max(2, master // 150)
        layers.alpha_composite(shadow, (sx, sy))
        layers.alpha_composite(card, (base_x + dx, base_y + dy))

    paste_card(ox * 2, oy * 2, CARD_BACK, False, False, False)
    paste_card(ox, oy, CARD_MID, False, False, False)
    paste_card(0, 0, CARD_FRONT, True, True, True)

    tile_img = Image.alpha_composite(tile_img, layers)
    canvas.paste(tile_img, (inset, inset), tile_img)
    return canvas


def render_simple(master: int, with_text: bool, two_cards: bool = True) -> Image.Image:
    """Clean two-card stack for 16–32px (drawn at *master*, then scaled down)."""
    canvas = Image.new("RGBA", (master, master), (0, 0, 0, 0))
    # Leave more of the colorful tile visible so the icon doesn't become a white square.
    inset = int(master * 0.07)
    tile = master - inset * 2
    radius = int(tile * 0.24)
    tile_img = _paint_tile_background(tile, radius, border_w=max(3, tile // 28))

    # Slightly smaller cards, clearly offset, stronger back-card color.
    cw, ch = int(tile * 0.46), int(tile * 0.56)
    card_r = max(6, int(cw * 0.12))
    ox, oy = int(tile * 0.09), int(tile * 0.09)
    stack_w, stack_h = cw + ox, ch + oy
    base_x = (tile - stack_w) // 2
    base_y = (tile - stack_h) // 2 + int(tile * 0.015)

    outline = (100, 140, 190)
    outline_w = max(2, master // 80)
    back = _card_with_fold((cw, ch), CARD_BACK, False, card_r, False, False, outline, outline_w)
    front = _card_with_fold(
        (cw, ch), CARD_FRONT, True, card_r, False, with_text, (180, 198, 220), max(2, outline_w // 2)
    )
    layers = Image.new("RGBA", (tile, tile), (0, 0, 0, 0))
    blur = max(2, master // 70)
    sh = _shadow_for((cw, ch), card_r, blur=blur, alpha=100)
    if two_cards:
        layers.alpha_composite(sh, (base_x + ox - blur * 2, base_y + oy - blur * 2 + 2))
        layers.alpha_composite(back, (base_x + ox, base_y + oy))
    layers.alpha_composite(sh, (base_x - blur * 2, base_y - blur * 2 + 2))
    layers.alpha_composite(front, (base_x, base_y))
    tile_img = Image.alpha_composite(tile_img, layers)
    canvas.paste(tile_img, (inset, inset), tile_img)
    return canvas


def render_icon(size: int) -> Image.Image:
    """Render one icon size with an appropriate layout and supersampling."""
    if size <= 32:
        # 16–32：只保留彩色圆角底 + 叠页折角，字母缩到这个尺寸会糊成一块。
        scale = 16 if size <= 16 else (12 if size <= 24 else 10)
        img = render_simple(size * scale, with_text=False)
    else:
        img = render_detailed(MASTER)
    return img.resize((size, size), Image.Resampling.LANCZOS)


def save_ico(path: Path, images: Sequence[Image.Image]) -> None:
    """Write a multi-size ICO with PNG-compressed entries (Vista+ / Windows 10/11).

    Pillow 的 ICO 保存对 append_images 支持不完整，这里按规范手写容器，
    保证 16–256 的每一档都是单独绘制的那张图，而不是从大图硬缩。
    """
    payloads: List[bytes] = []
    for im in images:
        buf = BytesIO()
        im.convert("RGBA").save(buf, format="PNG")
        payloads.append(buf.getvalue())
    count = len(images)
    offset = 6 + 16 * count
    parts = [struct.pack("<HHH", 0, 1, count)]
    for im, data in zip(images, payloads):
        w, h = im.size
        wb = 0 if w >= 256 else w
        hb = 0 if h >= 256 else h
        parts.append(struct.pack("<BBBBHHII", wb, hb, 0, 0, 1, 32, len(data), offset))
        offset += len(data)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as f:
        f.write(b"".join(parts))
        for data in payloads:
            f.write(data)


def build_ico(dest: Path, sizes: Iterable[int] = ICON_SIZES) -> List[Image.Image]:
    dest = Path(dest)
    size_list = tuple(sizes)
    images = [render_icon(s) for s in size_list]
    save_ico(dest, images)
    return images


def write_previews(out_dir: Path, images: Sequence[Image.Image], sizes: Sequence[int]) -> List[Path]:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    paths: List[Path] = []
    master = render_detailed(MASTER)
    for name, bg in (
        ("preview_512_light.png", (236, 239, 244, 255)),
        ("preview_512_dark.png", (30, 41, 59, 255)),
    ):
        board = Image.new("RGBA", (560, 560), bg)
        preview = master.resize((512, 512), Image.Resampling.LANCZOS)
        board.paste(preview, (24, 24), preview)
        p = out_dir / name
        board.convert("RGB").save(p)
        paths.append(p)
    p = out_dir / "preview_512_transparent.png"
    master.resize((512, 512), Image.Resampling.LANCZOS).save(p)
    paths.append(p)

    gap, pad = 20, 28
    cells = []
    for im, s in zip(images, sizes):
        zoom = 8 if s <= 16 else (6 if s <= 24 else (4 if s <= 32 else (2 if s <= 64 else 1)))
        shown = im.resize((s * zoom, s * zoom), Image.Resampling.NEAREST)
        cells.append((shown, f"{s}px"))
    width = pad * 2 + sum(c[0].width for c in cells) + gap * (len(cells) - 1)
    height = pad * 2 + max(c[0].height for c in cells) + 32
    strip = Image.new("RGB", (width, height), (236, 239, 244))
    draw = ImageDraw.Draw(strip)
    font = _load_font(18)
    x = pad
    for im, label in cells:
        if im.mode != "RGBA":
            im = im.convert("RGBA")
        strip.paste(im, (x, pad), im)
        draw.text((x + im.width / 2, pad + im.height + 14), label, fill=(71, 85, 105), font=font, anchor="mt")
        x += im.width + gap
    p = out_dir / "preview_sizes.png"
    strip.save(p)
    paths.append(p)
    return paths


def main(argv: Optional[Sequence[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    root = _project_dir()
    preview = False
    out: list[str] = []
    for a in argv:
        if a in ("--preview", "-p"):
            preview = True
        else:
            out.append(a)
    dest = Path(out[0]) if out else (root / "assets" / "app.ico")
    images = build_ico(dest)
    print(f"Wrote {dest} ({dest.stat().st_size} bytes, {len(images)} sizes)")
    if preview:
        previews = write_previews(dest.parent, images, ICON_SIZES)
        for pth in previews:
            print(f"  preview: {pth}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
