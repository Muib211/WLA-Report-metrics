#!/usr/bin/env python3
"""Draw the social-share card (1200x630) shown when the dashboard link is pasted into WhatsApp, LinkedIn, X, etc.
Reads the all-years totals from docs/data/trends.json and writes docs/cards/share.png.

    py scripts/make_share_card.py          (needs Pillow:  py -m pip install pillow)
"""
import argparse
import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

BRAND, BRAND_DARK, SOFT, WHITE = (4, 95, 86), (3, 74, 67), (230, 243, 241), (255, 255, 255)
FONT_DIRS = ["C:/Windows/Fonts", "/usr/share/fonts/truetype/dejavu", "/usr/share/fonts/truetype/liberation", "/Library/Fonts", "/System/Library/Fonts/Supplemental"]


def font(size, bold=False):
    names = (["segoeuib.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf", "LiberationSans-Bold.ttf", "Arial Bold.ttf"] if bold
             else ["segoeui.ttf", "arial.ttf", "DejaVuSans.ttf", "LiberationSans-Regular.ttf", "Arial.ttf"])
    for d in FONT_DIRS:
        for n in names:
            if (Path(d) / n).exists():
                return ImageFont.truetype(str(Path(d) / n), size)
    return ImageFont.load_default()


def fmt(n):
    return f"{int(n):,}"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--trends", type=Path, default=Path("docs/data/trends.json"))
    ap.add_argument("--out", type=Path, default=Path("docs/cards/share.png"))
    ap.add_argument("--logos", type=Path, default=Path("docs/cards/logos"),
                    help="folder holding wla.png and/or wiki-in-africa.png (optional; drawn top right on a white panel)")
    a = ap.parse_args()
    t = json.loads(a.trends.read_text(encoding="utf-8"))
    years = [y["year"] for y in t["years"]]
    stats = [
        (fmt(sum(y.get("total_submissions", 0) for y in t["years"])), "files on Wikimedia Commons"),
        (fmt(len(t.get("grand_countries") or [])), "countries"),
        (fmt(t.get("grand_total_unique_contributors", 0)), "contributors"),
        (fmt(t.get("grand_total_sample_views", 0)), "file-page views"),
    ]
    W, H = 1200, 630
    img = Image.new("RGB", (W, H), BRAND)
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, 22, H], fill=SOFT)                       # left accent bar
    d.text((80, 70), "Wiki Loves Africa", font=font(30, True), fill=SOFT)
    d.text((80, 130), "Impact Dashboard", font=font(78, True), fill=WHITE)
    d.text((80, 232), f"{min(years)}\u2013{max(years)}  \u00b7  Africa's pictures, videos and sounds on Wikimedia", font=font(30), fill=SOFT)
    x0, y0, cw = 80, 340, 255
    for i, (big, label) in enumerate(stats):
        x = x0 + i * (cw + 20)
        d.rounded_rectangle([x, y0, x + cw, y0 + 170], radius=14, fill=BRAND_DARK)
        d.text((x + 20, y0 + 22), big, font=font(44 if len(big) < 9 else 36, True), fill=WHITE)
        words, line, lines = label.split(), "", []
        for w in words:
            if d.textlength((line + " " + w).strip(), font=font(21)) > cw - 40 and line:
                lines.append(line); line = w
            else:
                line = (line + " " + w).strip()
        lines.append(line)
        for j, ln in enumerate(lines[:3]):
            d.text((x + 20, y0 + 94 + j * 28), ln, font=font(21), fill=SOFT)
    logos = []
    for name in ("wla.png", "wiki-in-africa.png"):
        f = a.logos / name
        if f.exists():
            lg = Image.open(f).convert("RGBA")
            lg = lg.crop(lg.getbbox() or (0, 0, lg.width, lg.height))   # trim transparent margins
            h = 56
            logos.append(lg.resize((max(1, round(lg.width * h / lg.height)), h), Image.LANCZOS))
    if logos:
        pad, gap = 16, 28
        pw = sum(l.width for l in logos) + gap * (len(logos) - 1) + 2 * pad
        px, py = W - 60 - pw, 40
        d.rounded_rectangle([px, py, px + pw, py + 56 + 2 * pad], radius=14, fill=WHITE)
        x = px + pad
        for l in logos:
            img.paste(l, (x, py + pad), l)
            x += l.width + gap
    d.text((80, 560), "Wiki In Africa  \u00b7  Pictures stay under their authors' open licences", font=font(24), fill=SOFT)
    a.out.parent.mkdir(parents=True, exist_ok=True)
    img.save(a.out, optimize=True)
    print(f"wrote {a.out}  ({', '.join(f'{b} {l}' for b, l in stats)})")


if __name__ == "__main__":
    main()
