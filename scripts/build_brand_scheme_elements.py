#!/usr/bin/env python3
"""Build EquineSync brand elements in each colour scheme of the animations.

The founder asked on 9 Dec 2026 for "additional branding elements in various brand color
schemes", leaning to lilac, deep purple and ice blue rather than navy. Each element is drawn
with the animation builder's own helpers and schemes (scripts/build_brand_animations.py,
SCHEMES), so a still and an animation in the same scheme always match: the same logo colours,
the same contrast checks, and the same light along the sync lines, frozen where it would be
mid-pulse. Every word drawn is the wordmark, the tagline or the web address.

Elements, one per scheme:

  meeting-background-1920x1080   Zoom, Teams and Meet: the logo top left, clear of the head.
  title-slide-1920x1080          Presentations and webinars.
  desktop-wallpaper-2560x1440    The horse large, its circuits lit.
  phone-wallpaper-1179x2556      The horse below the clock, its circuits lit.
  link-card-1200x630             Open-graph image for links shared in messages and social.
  post-1080x1350                 Social post (portrait).
  story-1080x1920                Story, inside the apps' safe area.

Writes <element>.svg and <element>.png under --out-dir/<scheme>/, and overview-<scheme>.png
plus overview-all-schemes.png under --out-dir. Writes nothing into the repository.

  python scripts/build_brand_scheme_elements.py --out-dir "~/Desktop/EquineSync Brand Kit/Colour schemes/Elements"
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_brand_animations as ba  # noqa: E402

logo, TAGLINE, URL = ba.logo, ba.TAGLINE, ba.URL
ELEMENTS = {
    "meeting-background-1920x1080": (1920, 1080),
    "title-slide-1920x1080": (1920, 1080),
    "desktop-wallpaper-2560x1440": (2560, 1440),
    "phone-wallpaper-1179x2556": (1179, 2556),
    "link-card-1200x630": (1200, 630),
    "post-1080x1350": (1080, 1350),
    "story-1080x1920": (1080, 1920),
}
STORY_SAFE = (250, 340)  # kept clear of the apps' bars at the top and bottom (build_brand_marketing)
LIT_AT = 0.42  # the moment of the circuit pulse a still shows: most lines mid-pulse


class Elements:
    def __init__(self, scheme: str):
        self.a = ba.Animations(None, scheme)
        self.sc = self.a.sc
        self.scheme = scheme

    def piece(self, kind, rect):
        body, box = self.a.reveal(kind, self.sc["logo"], rect, 1.0)
        return body, box

    def lit(self, name, kind, rect, W, H):
        """A logo piece with its circuits lit mid-pulse: markup, box and the light to draw."""
        markup, box, tr = self.a.lit_piece(kind, rect, (self.scheme, name, kind), W, H)
        return markup, box, self.a.pulses(tr, LIT_AT)

    def url(self, x, baseline, size, anchor="middle"):
        return self.a.text(self.a.k.label, URL, size, x, baseline, self.sc["url"], anchor)

    def tagline(self, x, baseline, size, anchor="middle"):
        return self.a.text(self.a.k.tagline, TAGLINE, size, x, baseline, self.sc["text"], anchor)

    def line(self, x0, x1, y, stroke):
        return self.a.sync_line(x0, x1, y, self.sc["line"], stroke)

    # ------------------------------------------------------------------ the elements

    def meeting_background(self, W, H):
        # The head and shoulders sit in the middle third: the logo stays in the top-left corner and
        # the sync line along the bottom right, both well clear of it.
        body, box = self.piece("lockup-horizontal", (72, 64, 560, 170))
        body += self.line(W * 0.62, W - 72, H - 70, 3.5)
        return body, None

    def title_slide(self, W, H):
        body, box = self.piece("lockup-horizontal", (W * 0.1, H * 0.3, W * 0.62, H * 0.5))
        body += self.tagline(box[0], box[3] + 100, 52, "start")
        body += self.line(box[0], W * 0.9, box[3] + 170, 4.0)
        body += self.url(box[0], H - 110, 36, "start")
        return body, None

    def desktop_wallpaper(self, W, H):
        body, box, light = self.lit("desktop", "mark", (W * 0.3, H * 0.2, W * 0.7, H * 0.72), W, H)
        body += self.line(W * 0.36, W * 0.64, box[3] + 90, 4.0)
        body += self.url(W / 2, H - 90, 34)
        return body, light

    def phone_wallpaper(self, W, H):
        # The lock screen's clock and widgets take the top third; the horse sits below them.
        body, box, light = self.lit("phone", "mark", (W * 0.1, H * 0.42, W * 0.9, H * 0.66), W, H)
        body += self.line(W * 0.22, W * 0.78, box[3] + 110, 4.0)
        return body, light

    def link_card(self, W, H):
        body, box = self.piece("lockup-horizontal", (W * 0.14, H * 0.2, W * 0.86, H * 0.52))
        body += self.tagline(W / 2, box[3] + 80, 40)
        body += self.line(W * 0.3, W * 0.7, box[3] + 125, 3.0)
        body += self.url(W / 2, H - 52, 30)
        return body, None

    def post(self, W, H):
        body, box, light = self.lit("post", "lockup-stacked", (W * 0.17, H * 0.16, W * 0.83, H * 0.66), W, H)
        body += self.line(W * 0.24, W * 0.76, box[3] + 80, 4.0)
        body += self.url(W / 2, box[3] + 170, 38)
        return body, light

    def story(self, W, H):
        top, bottom = STORY_SAFE[0], H - STORY_SAFE[1]
        size, gap = 104, 132
        mark, mbox = self.piece("mark", (W / 2 - 230, top + 60, W / 2 + 230, top + 400))
        body = mark
        first = mbox[3] + 190
        for j, words in enumerate(logo.TAGLINE):
            colour = self.sc["accent"] if j == 2 else self.sc["text"]
            body += self.a.text(self.a.k.wordmark, words, size, W / 2, first + j * gap, colour)
        y = first + 2 * gap + 90
        body += self.line(W * 0.24, W * 0.76, y, 4.0)
        url_y = y + 110
        if url_y > bottom:
            raise ValueError("story: the web address falls outside the safe area")
        body += self.url(W / 2, url_y, 40)
        return body, None

    def build(self, name):
        W, H = ELEMENTS[name]
        fn = getattr(self, name.rsplit("-", 1)[0].replace("-", "_"))
        body, light = fn(W, H)
        svg = self.a.doc(W, H, body)
        img = self.a.render(svg)
        if light is not None:
            img = ba.light_up(img, light, min(W, H) / 1080, self.sc["light"])
        return svg, img.convert("RGB")


def sheet(cells, title, cell_h=360):
    from PIL import Image, ImageDraw, ImageFont
    font = ImageFont.load_default(size=22)
    small = ImageFont.load_default(size=16)
    pad, label = 24, 26
    thumbs = []
    for n, img in cells:  # never enlarged, and at least as wide as its label
        k = min(1, cell_h / img.height)
        t = img.resize((round(img.width * k), round(img.height * k)), Image.LANCZOS)
        cell = Image.new("RGB", (max(t.width, round(small.getlength(n)) + 8), cell_h), "#F7F8FA")
        cell.paste(t, (0, 0))
        thumbs.append((n, cell))
    rows, row, width = [], [], 0
    for n, t in thumbs:  # wrap at about 2200 px
        if row and width + t.width > 2200:
            rows.append(row)
            row, width = [], 0
        row.append((n, t))
        width += t.width + 16
    rows.append(row)
    W = max(sum(t.width + 16 for _, t in r) for r in rows) + 2 * pad
    out = Image.new("RGB", (W, 70 + len(rows) * (cell_h + label + 20) + pad), "#F7F8FA")
    d = ImageDraw.Draw(out)
    d.text((pad, 22), title, fill="#232734", font=font)
    y = 70
    for r in rows:
        x = pad
        for n, t in r:
            d.text((x, y), n, fill="#4A5160", font=small)
            out.paste(t, (x, y + label))
            x += t.width + 16
        y += cell_h + label + 20
    return out


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out-dir", required=True, help="folder for the files (outside the repository)")
    parser.add_argument("--schemes", default=",".join(ba.SCHEMES), help="comma-separated schemes (default: all)")
    args = parser.parse_args(argv)
    out = Path(args.out_dir).expanduser().resolve()
    if out.is_relative_to(ba.ROOT):
        raise SystemExit("--out-dir must be outside the repository")
    if not out.parent.exists():
        raise SystemExit(f"{out.parent} does not exist")
    schemes = args.schemes.split(",")
    unknown = set(schemes) - set(ba.SCHEMES)
    if unknown:
        raise SystemExit(f"unknown schemes: {sorted(unknown)}")
    every = []
    for scheme in schemes:
        e = Elements(scheme)
        sc = e.sc
        for colour in (sc["text"], sc["url"], sc["accent"]):
            e.a.check(colour, f"element text ({scheme})")
        folder = out / scheme
        folder.mkdir(parents=True, exist_ok=True)
        cells = []
        for name in ELEMENTS:
            svg, img = e.build(name)
            (folder / f"{name}.svg").write_text(svg)
            img.save(folder / f"{name}.png", optimize=True)
            cells.append((name, img))
            print(f"built {scheme}/{name}", flush=True)
        sheet(cells, f"EquineSync brand elements: {scheme} scheme").save(out / f"overview-{scheme}.png", optimize=True)
        every += [(f"{scheme}: {n}", img) for n, img in cells if n in ("post-1080x1350", "link-card-1200x630",
                                                                          "desktop-wallpaper-2560x1440")]
    sheet(every, "EquineSync brand elements: every scheme side by side", 300).save(out / "overview-all-schemes.png",
                                                                                     optimize=True)
    print(f"wrote {len(schemes) * len(ELEMENTS)} elements under {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
