#!/usr/bin/env python3
"""Build the EquineSync brand kit from the logo master and docs/brand/brand-colors.json.

Writes, from the repository root:

  docs/brand/kit/backgrounds/  The brand guide's three gradients (Sidebar, Frost and Lilac
                               Atmosphere) as SVG and as PNG at 1920x1080, 1080x1080 and
                               1080x1920.
  docs/brand/kit/social/       Profile pictures that stay whole inside a circular crop, and
                               cover banners for LinkedIn, X and Facebook.
  docs/brand/kit/email/        The email signature: its logo's vector source and an HTML block.
  frontend/public/brand/email/signature-lockup-512.png
                               The signature's logo, served so an email can link it.
  docs/brand/kit/logo-usage-sheet.{svg,png,pdf}
                               One US Letter page (landscape) summarising docs/brand/README.md.
  docs/brand/kit/brand-colour-card.{svg,png,pdf}, brand-colour-card-extended.{svg,png,pdf}
                               Every approved colour from docs/brand/brand-colors.json, with
                               its contrast on white and on Graphite: the core palette, then
                               the extended families.
  docs/brand/kit/logo-variations/
                               The extended-palette logo variations (build_brand_logo_set.VARIATIONS):
                               every piece as SVG, PNGs with clear space, and an overview sheet (PNG).
  docs/brand/kit/contrast.json Every kit SVG with a logo on it, on the background it carries;
                               scripts/brand_logo_contrast.py gates on it like the logo set.

The kit lives in docs/, not frontend/public/, because nothing in the app uses it: what is
under frontend/public/ is published and copied into every native build. The one exception
is the signature image, which an email must be able to load by URL.

Every piece is drawn from the same master and fonts as scripts/build_brand_logo_set.py and
needs the same scratch virtualenv (see that script). A rebuild is byte-identical.

  python scripts/build_brand_kit.py build
"""
from __future__ import annotations

import argparse
import io
import json
import math
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import brand_logo_contrast as contrast  # noqa: E402
import build_brand_logo_set as logo  # noqa: E402

ROOT = logo.ROOT
TOKENS = logo.DOCS / "brand-colors.json"
KIT = logo.DOCS / "kit"
KIT_MANIFEST = KIT / "contrast.json"
SIGNATURE_PNG = logo.BRAND / "email/signature-lockup-512.png"
SITE = "https://www.equine-sync.com"
SHEET_DATE = time.strptime("2026-11-12", "%Y-%m-%d")  # the PDF's creation date (Pillow takes a struct_time)

# Cover banners: (width, height, the area the platform leaves uncovered on every screen,
# the width the platform shows the banner at on a desktop page, in CSS pixels).
# The covered areas and shown widths are approximate, as the platforms showed them in
# November 2026: the profile picture over the lower left, the sides or top and bottom
# cropped on phones, and the banner shown at about 40-50% of the file's width. Check each
# platform's current guidance before uploading.
BANNERS = {
    "linkedin-cover-1584x396": (1584, 396, (600, 48, 1536, 348), 792),
    "linkedin-company-cover-1128x191": (1128, 191, (300, 20, 1104, 171), 564),
    "x-header-1500x500": (1500, 500, (440, 70, 1440, 430), 600),
    "facebook-cover-1640x624": (1640, 624, (420, 60, 1375, 470), 820),
}
AVATAR_SIZES = (1080, 400)
BACKGROUND_SIZES = ((1920, 1080), (1080, 1080), (1080, 1920))
# On-dark logos need the horse 40px tall, on-light 28px (docs/brand/README.md).
MIN_HORSE = {"on-dark": 40, "on-light": 28, "mono-dark": 20, "mono-white": 20, "email": 20}
# Type floor for a tagline as shown, in px of type size (docs/brand/README.md, "Minimum sizes":
# the stacked lockup's tagline at its 200px floor).
TAGLINE_FLOOR = 14


def load_tokens() -> dict:
    return json.loads(TOKENS.read_text())


def gradient_def(gid: str, gradient: dict) -> str:
    if gradient["angle"] != 180:
        raise ValueError("only top-to-bottom (180 degree) gradients are drawn")
    return (f'<linearGradient id="{gid}" x1="0" y1="0" x2="0" y2="1">'
            f'<stop offset="0" stop-color="{gradient["from"]}"/><stop offset="1" stop-color="{gradient["to"]}"/>'
            f'</linearGradient>')


class Kit:
    def __init__(self):
        self.vb, self.layers = logo.load_master()
        self.wordmark = logo.Typeface(logo.WORDMARK_FONT, 600)
        self.tagline = logo.Typeface(logo.TAGLINE_FONT, 500)
        self.label = logo.Typeface(logo.TAGLINE_FONT, 600)
        self.body = logo.Typeface(logo.TAGLINE_FONT, 400)
        self.tokens = load_tokens()
        self.written: list[str] = []
        self.manifest: list[dict] = []
        self.pairs: list[tuple[str, str, str, float]] = []  # text colour checks for the sheet

    # ------------------------------------------------------------------ helpers

    def piece(self, kind, version):
        return logo.compose(kind, logo.VERSIONS[version] if isinstance(version, str) else version,
                            self.vb, self.layers, self.wordmark, self.tagline)

    def text(self, face, words, size, x, baseline, colour, anchor="start"):
        """Outlined text; returns (paths, ink box)."""
        _, advance = face.run(words)
        width = advance * size / face.upem
        left = x - {"start": 0, "middle": width / 2, "end": width}[anchor]
        return logo.text_paths(face, words, size, left, baseline, lambda _i: colour)

    @staticmethod
    def fit(box, rect):
        """Scale and offset that fit box inside rect, centred: returns (k, dx, dy)."""
        bw, bh = box[2] - box[0], box[3] - box[1]
        k = min((rect[2] - rect[0]) / bw, (rect[3] - rect[1]) / bh)
        dx = (rect[0] + rect[2]) / 2 - k * (box[0] + box[2]) / 2
        dy = (rect[1] + rect[3]) / 2 - k * (box[1] + box[3]) / 2
        return k, dx, dy

    @staticmethod
    def group(paths, k, dx, dy, attrs=""):
        return f'<g transform="translate({dx:.3f} {dy:.3f}) scale({k:.6f})"{attrs}>' + logo.path_markup(paths) + "</g>"

    def place(self, kind, version, rect, *, minimum=True, attrs=""):
        """A logo piece fitted into rect. Checks the horse against its minimum height."""
        paths, box, unit = self.piece(kind, version)
        k, dx, dy = self.fit(box, rect)
        name = version if isinstance(version, str) else "email"
        if minimum and kind != "wordmark" and k * self.vb[3] < MIN_HORSE.get(name, 20) - 1e-6:
            raise ValueError(f"{kind}-{name} placed with a {k * self.vb[3]:.1f}px horse, under its minimum")
        return self.group(paths, k, dx, dy, attrs), k

    def save(self, rel: str, data, *, under=KIT):
        path = under / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(data, str):
            path.write_text(data)
        else:
            data.save(path, optimize=True)
        self.written.append(str(path.relative_to(ROOT) if path.is_relative_to(ROOT) else path))

    def gate(self, rel: str, background: str):
        self.manifest.append({"file": rel, "background": background})

    # ------------------------------------------------------------------ pieces

    def backgrounds(self):
        for key, slug in (("sidebar", "sidebar"), ("frost", "frost"), ("lilacAtmosphere", "lilac-atmosphere")):
            gradient = self.tokens["gradients"][key]

            def doc(w, h):
                return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" '
                        f'preserveAspectRatio="none"><defs>{gradient_def("bg", gradient)}</defs>'
                        f'<rect x="0" y="0" width="{w}" height="{h}" fill="url(#bg)"/></svg>\n')
            self.save(f"backgrounds/{slug}-gradient.svg", doc(1920, 1080))
            for w, h in BACKGROUND_SIZES:
                self.save(f"backgrounds/{slug}-gradient-{w}x{h}.png", logo.render(doc(w, h)).convert("RGB"))

    def avatars(self):
        # The medallion with its ring's outer edge at 42% of the side, so a circular crop
        # (radius 50%) leaves a margin of Graphite round the ring.
        scale = 0.42 / (0.4355 + 0.0293 / 2)

        def medallion(px):
            return logo.medallion(self.vb, self.layers, px, ring_radius=0.4355 * scale,
                                  ring_width=0.0293 * scale, horse_width=0.737 * scale)

        # The graphite horse on Smoky Lilac, 66% of the side wide: the corners of the horse's
        # box reach 38.5% of the side from the centre (refused past 46%, inside the crop's 50%).
        def lilac(px):
            width = 0.66 * px
            height = width * self.vb[3] / self.vb[2]
            corner = math.hypot(width / 2, height / 2) / px
            if corner > 0.46:
                raise ValueError(f"lilac avatar horse reaches {corner:.3f} of the side from the centre")
            paths, _ = logo.mark_paths(logo.VERSIONS["mono-dark"], (px - width) / 2, (px - height) / 2, height,
                                       self.vb, self.layers)
            return logo.svg_doc(paths, (0, 0, px, px), background=logo.LILAC, width=px, height=px)

        for name, doc, tile in (("medallion", medallion, logo.GRAPHITE), ("lilac", lilac, logo.LILAC)):
            self.save(f"social/avatar-{name}.svg", doc(1080))
            self.gate(f"social/avatar-{name}.svg", tile)
            for px in AVATAR_SIZES:
                self.save(f"social/avatar-{name}-{px}.png", logo.render(doc(px)))

    def banner_logo(self, version, w, h, safe, shown, floor):
        """The one-colour horizontal lockup with the tagline under its wordmark, as large as fits in
        70% of the banner's uncovered width and 90% of its height, centred in it, with its clear
        space inside the uncovered area. The tagline grows until it is at least TAGLINE_FLOOR px
        as shown (docs/brand/README.md, "Minimum sizes"), and the lockup is refitted around it.
        Refuses a horse under `floor` px as shown. Returns (markup, k, horse px, tagline px, lockup
        px), the last three as shown."""
        H = self.vb[3]
        lpaths, lbox, _ = self.piece("lockup-horizontal", version)
        word_left = self.vb[2] / self.vb[3] * H + 0.61 * H  # where the wordmark starts (compose)
        sx0, sy0, sx1, sy1 = safe
        inner = ((sx0 + sx1) / 2 - 0.35 * (sx1 - sx0), (sy0 + sy1) / 2 - 0.45 * (sy1 - sy0),
                 (sx0 + sx1) / 2 + 0.35 * (sx1 - sx0), (sy0 + sy1) / 2 + 0.45 * (sy1 - sy0))
        q, tsize = 0.25 * H, 0.36 * H
        for _ in range(30):
            tcap = self.tagline.cap * tsize / self.tagline.upem
            baseline = lbox[3] + 0.42 * H + tcap
            tpaths, tbox = self.text(self.tagline, " ".join(logo.TAGLINE), tsize, word_left, baseline, version["tagline"])
            box = (min(lbox[0], tbox[0]), lbox[1], max(lbox[2], tbox[2]), tbox[3])
            k, dx, dy = self.fit((box[0] - q, box[1] - q, box[2] + q, box[3] + q), inner)
            tagline_px = tsize * k * shown / w
            if tagline_px >= TAGLINE_FLOOR - 1e-6:
                break
            tsize *= TAGLINE_FLOOR / tagline_px * 1.002
        else:
            raise ValueError(f"{w}x{h}: the tagline cannot reach {TAGLINE_FLOOR}px as shown")
        horse_px = k * H * shown / w
        if horse_px < floor:
            raise ValueError(f"{w}x{h}: horse {horse_px:.1f}px tall as shown, under its {floor}px minimum")
        clear = 0.25 * k * H
        placed = (k * box[0] + dx - clear, k * box[1] + dy - clear, k * box[2] + dx + clear, k * box[3] + dy + clear)
        if placed[0] < sx0 or placed[1] < sy0 or placed[2] > sx1 or placed[3] > sy1:
            raise ValueError(f"{w}x{h}: the logo and its clear space leave the uncovered area")
        return (self.group(lpaths + tpaths, k, dx, dy), k, horse_px, tagline_px,
                k * (lbox[2] - lbox[0]) * shown / w)

    def banners(self):
        # The horse is one colour, Frost White, as in the email header (logo.EMAIL): shown at
        # 40-50% of the file's width, the two-colour horse would be under its 40px minimum,
        # and the one-colour horse holds 3:1 from 20px. The wordmark keeps the on-dark colours.
        sidebar = self.tokens["gradients"]["sidebar"]
        for name, (w, h, safe, shown) in BANNERS.items():
            markup, *_ = self.banner_logo(logo.EMAIL, w, h, safe, shown, MIN_HORSE["email"])
            svg = logo.svg_doc([], (0, 0, w, h), background="url(#bg)", width=w, height=h,
                               extra=f'<defs>{gradient_def("bg", sidebar)}</defs>' + markup)
            self.save(f"social/{name}.svg", svg)
            self.gate(f"social/{name}.svg", sidebar["from"])
            self.save(f"social/{name}.png", logo.render(svg).convert("RGB"))

    def signature(self):
        # The on-light horizontal lockup on a white tile with a quarter-height margin, so it
        # stays readable where a mail app paints the message dark. 256px wide in the email.
        paths, box, unit = self.piece("lockup-horizontal", "on-light")
        pad = 0.25 * unit
        w, h = box[2] - box[0] + 2 * pad, box[3] - box[1] + 2 * pad
        shown_width = 256
        horse = shown_width / w * unit
        if horse < MIN_HORSE["on-light"]:
            raise ValueError(f"signature horse {horse:.1f}px, under the on-light minimum")
        svg = logo.svg_doc(paths, box, pad=pad, background=logo.WHITE, rounded=0.03)
        self.save("email/signature-lockup.svg", svg)
        self.gate("email/signature-lockup.svg", logo.WHITE)
        height = round(h * shown_width / w)
        sized = logo.svg_doc(paths, box, pad=pad, background=logo.WHITE, rounded=0.03,
                             width=2 * shown_width, height=2 * height)
        self.save(SIGNATURE_PNG.name, logo.render(sized), under=SIGNATURE_PNG.parent)
        url = f"{SITE}/brand/email/{SIGNATURE_PNG.name}"
        ink, muted = self.tokens["appText"]["ink"]["hex"], self.tokens["appText"]["inkMuted"]["hex"]
        link = muted  # underlined, so it reads as a link without a colour of its own
        for colour in (ink, muted):
            self.check_text(colour, logo.WHITE, "signature")
        font = "'Source Sans 3', 'Helvetica Neue', Arial, sans-serif"
        html = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>EquineSync email signature</title>
</head>
<body style="margin:0;padding:24px;background:#FFFFFF;">
<!-- Copy from the table below into the mail app's signature settings, then replace the
     bracketed text. The logo loads from {SITE}; with images off, its alt text shows. -->
<table role="presentation" cellpadding="0" cellspacing="0" border="0" bgcolor="#FFFFFF"
  style="border-collapse:collapse;background-color:#FFFFFF;font-family:{font};">
  <tr>
    <td style="padding:0 0 8px 0;">
      <a href="{SITE}" style="text-decoration:none;"><img src="{url}"
        width="{shown_width}" height="{height}" alt="EquineSync"
        style="display:block;border:0;width:{shown_width}px;height:{height}px;font-family:{font};font-size:20px;font-weight:600;color:{ink};"></a>
    </td>
  </tr>
  <tr>
    <td style="padding:0;font-size:15px;line-height:22px;font-weight:600;color:{ink};">[Your name]</td>
  </tr>
  <tr>
    <td style="padding:0;font-size:14px;line-height:20px;color:{muted};">[Your role] · EquineSync</td>
  </tr>
  <tr>
    <td style="padding:0;font-size:14px;line-height:20px;color:{muted};">[Phone] ·
      <a href="{SITE}" style="color:{link};text-decoration:underline;">www.equine-sync.com</a></td>
  </tr>
  <tr>
    <td style="padding:8px 0 0 0;font-size:14px;line-height:20px;color:{muted};">Every Horse. Every Task. In Sync.</td>
  </tr>
</table>
</body>
</html>
"""
        self.save("email/signature.html", html)

    def check_text(self, fg: str, bg: str, where: str, minimum: float = 4.5):
        ratio = contrast.contrast_ratio(contrast.parse_hex(fg), contrast.parse_hex(bg))
        if ratio < minimum:
            raise ValueError(f"{where}: text {fg} on {bg} is {ratio:.2f}:1, under {minimum}:1")
        self.pairs.append((where, fg, bg, ratio))

    # ------------------------------------------------------------------ usage sheet

    def usage_sheet(self):
        W, H, M = 1056, 816, 40  # US Letter landscape at 96 units to the inch
        t = self.tokens
        ink, muted, clay = t["appText"]["ink"]["hex"], t["appText"]["inkMuted"]["hex"], t["appText"]["clay"]["hex"]
        lavender, frost = t["appText"]["lavender"]["hex"], t["core"]["frost"]["hex"]
        white, hairline = logo.WHITE, "#E0DCEC"
        g = t["gradients"]
        parts = [f'<rect x="0" y="0" width="{W}" height="{H}" fill="{white}"/>',
                 "<defs>" + gradient_def("sidebar", g["sidebar"]) + gradient_def("frost", g["frost"])
                 + gradient_def("lilac", g["lilacAtmosphere"])
                 + '<filter id="shadow" x="-20%" y="-20%" width="140%" height="160%">'
                   '<feDropShadow dx="3" dy="4" stdDeviation="3" flood-color="#000000" flood-opacity="0.45"/></filter>'
                 + "</defs>"]
        words = []

        def write(face, text, size, x, baseline, colour, on, anchor="start", room=None):
            """Outlined text, its colour checked at 4.5:1 against what it sits on (one colour,
            or both ends of a gradient), and its width against the room it has."""
            for background in (on if isinstance(on, (list, tuple)) else [on]):
                self.check_text(colour, background, f"usage sheet: {text[:32]}")
            width = face.run(text)[1] * size / face.upem
            if room is not None and width > room:
                raise ValueError(f"usage sheet: {text!r} is {width:.1f} wide, with room for {room:.1f}")
            words.extend(self.text(face, text, size, x, baseline, colour, anchor)[0])

        def heading(text, x, baseline):
            write(self.wordmark, text, 18, x, baseline, ink, white)

        def caption(title, lines, x, baseline, room):
            write(self.label, title, 12.5, x, baseline, ink, white, room=room)
            for i, line in enumerate(lines):
                write(self.body, line, 11.5, x, baseline + 16 * (i + 1), muted, white, room=room)

        def panel(x0, y0, x1, y1, fill, border=True):
            stroke = f' stroke="{hairline}" stroke-width="1"' if border else ""
            parts.append(f'<rect x="{x0:.2f}" y="{y0:.2f}" width="{x1 - x0:.2f}" height="{y1 - y0:.2f}" rx="6" '
                         f'fill="{fill}"{stroke}/>')

        # Header band on the Sidebar gradient: the on-dark lockup with its horse 44px tall.
        sidebar = [g["sidebar"]["from"], g["sidebar"]["to"]]
        parts.append(f'<rect x="0" y="0" width="{W}" height="104" fill="url(#sidebar)"/>')
        art, _ = self.place("lockup-horizontal", "on-dark", (M, 30, M + 8.071 * 44, 30 + 1.175 * 44))
        parts.append(art)
        write(self.wordmark, "Logo usage", 30, W - M, 58, frost, sidebar, "end")
        write(self.body, "A one-page summary of docs/brand/README.md", 12.5, W - M, 80, lavender, sidebar, "end")

        # 1. The pieces, each at or above its minimum size, on white.
        heading("The pieces", M, 140)
        pieces = [("lockup-stacked", 236, "Stacked lockup", ["Hero sections, launch art,", "print and decks"]),
                  ("lockup-horizontal", 300, "Horizontal lockup", ["Nav bars, sidebar, email", "header and footers"]),
                  ("mark", 180, "Mark", ["App icons, favicons,", "small squares"]),
                  ("wordmark", 220, "Wordmark", ["Where the horse already", "appears nearby"])]
        gap = (W - 2 * M - sum(p[1] for p in pieces)) / (len(pieces) - 1)
        x = M
        for kind, width, title, lines in pieces:
            panel(x, 152, x + width, 412, white)
            art, _ = self.place(kind, "on-light", (x + 16, 160, x + width - 16, 352))
            parts.append(art)
            caption(title, lines, x + 16, 368, width - 32)
            x += width + gap

        # 2. Colour versions: the mark on each version's own background.
        heading("Colour versions", M, 440)
        versions = [("on-light", "On light", ["White, Frost White,", "app canvas"], frost),
                    ("on-dark", "On dark", ["Graphite, Navy,", "Sidebar"], logo.GRAPHITE),
                    ("mono-dark", "Mono dark", ["Any light", "background"], white),
                    ("mono-white", "Mono white", ["Any dark", "background"], logo.NAVY),
                    ("mono-dark", "On lilac", ["Carries its own", "Smoky Lilac tile"], logo.LILAC)]
        sw, sgap = 100, 8
        for i, (version, title, lines, bg) in enumerate(versions):
            x0 = M + i * (sw + sgap)
            panel(x0, 452, x0 + sw, 536, bg, bg in (white, frost))
            art, _ = self.place("mark", version, (x0 + 12, 466, x0 + sw - 12, 522))
            parts.append(art)
            caption(title, lines, x0, 554, sw + sgap - 4)

        # 3. On the brand gradients: which version each one carries.
        gx = M + 5 * sw + 4 * sgap + 24
        heading("On the brand gradients", gx, 440)
        grads = [("sidebar", "on-dark", "Sidebar", ["On dark or", "mono white"]),
                 ("frost", "on-light", "Frost", ["On light or", "mono dark"]),
                 ("lilac", "mono-dark", "Lilac Atmosphere", ["Mono dark only"])]
        gw = (W - M - gx - 2 * sgap) / 3
        for i, (gid, version, title, lines) in enumerate(grads):
            x0 = gx + i * (gw + sgap)
            panel(x0, 452, x0 + gw, 536, f"url(#{gid})", gid != "sidebar")
            art, _ = self.place("mark", version, (x0 + 12, 466, x0 + gw - 12, 522))
            parts.append(art)
            caption(title, lines, x0, 554, gw + sgap - 4)

        # 4. Clear space.
        heading("Clear space", M, 628)
        paths, box, unit = self.piece("mark", "on-light")
        k = 56 / unit
        clear = 0.25 * unit * k
        ox, oy = M + clear + 1, 644 + clear
        bw, bh = k * (box[2] - box[0]), k * (box[3] - box[1])
        parts.append(f'<rect x="{ox - clear:.2f}" y="{oy - clear:.2f}" width="{bw + 2 * clear:.2f}" '
                     f'height="{bh + 2 * clear:.2f}" fill="none" stroke="{muted}" stroke-width="1" '
                     f'stroke-dasharray="4 3"/>')
        parts.append(self.group(paths, k, ox - k * box[0], oy - k * box[1]))
        for i, line in enumerate(["A quarter of the horse's height,", "empty on every side. The PNGs",
                                  "include it; the SVGs are cropped", "tight, so add it."]):
            write(self.body, line, 11.5, M + bw + 2 * clear + 16, 660 + 16 * i, muted, white,
                  room=M + 290 - (M + bw + 2 * clear + 16))

        # 5. Minimum sizes.
        mx, dx0 = M + 296, M + 596
        heading("Minimum sizes", mx, 628)
        for i, (what, size) in enumerate([("Mark, on dark", "horse 40 px tall"),
                                          ("Mark, on light", "horse 28 px tall"),
                                          ("Mark, one colour", "horse 20 px; 8 mm in print"),
                                          ("Horizontal lockup", "323 px wide on dark, 226 on light"),
                                          ("Stacked lockup", "200 px wide"),
                                          ("Wordmark", "24 px type")]):
            y = 656 + 17 * i
            write(self.label, what, 11.5, mx, y, ink, white, room=108)
            write(self.body, size, 11.5, mx + 112, y, muted, white, room=dx0 - 16 - mx - 112)

        # 6. Don't: drawn wrong on purpose, so these are the only marks not held to the minimums.
        heading("Don't", dx0, 628)
        donts = [("Stretch it", "stretch"), ("Recolour it", "recolour"), ("Wrong version", "wrong"),
                 ("Rotate it", "rotate"), ("Add effects", "effects")]
        dw = (W - M - dx0 - 4 * sgap) / 5
        for i, (title, how) in enumerate(donts):
            x0 = dx0 + i * (dw + sgap)
            panel(x0, 640, x0 + dw, 704, logo.NAVY if how == "wrong" else white, how != "wrong")
            rect = (x0 + 14, 652, x0 + dw - 14, 692)
            if how == "recolour":
                version = dict(logo.VERSIONS["on-light"], outline=t["semantic"]["success"]["hex"],
                               circuits=t["semantic"]["warning"]["hex"])
            else:
                version = "on-light"
            art, _ = self.place("mark", version, rect, minimum=False,
                                attrs=' filter="url(#shadow)"' if how == "effects" else "")
            cx, cy = (rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2
            if how == "stretch":
                art = f'<g transform="translate({cx:.2f} {cy:.2f}) scale(1.35 0.7) translate({-cx:.2f} {-cy:.2f})">{art}</g>'
            elif how == "rotate":
                art = f'<g transform="rotate(-18 {cx:.2f} {cy:.2f})">{art}</g>'
            parts.append(art)
            # A clay cross in the corner marks each example as wrong.
            x, y = x0 + dw - 9, 649
            parts.append(f'<path d="M{x - 4:.2f} {y - 4}L{x + 4:.2f} {y + 4}M{x + 4:.2f} {y - 4}L{x - 4:.2f} {y + 4}" '
                         f'stroke="{clay}" stroke-width="2" stroke-linecap="round" fill="none"/>')
            write(self.label, title, 11, x0, 722, clay, white, room=dw + sgap - 3)

        write(self.body, "Logo files: frontend/public/brand/, served at /brand/. Which file goes where, minimum "
                         "sizes and measured contrast: docs/brand/README.md.", 11, M, 790, muted, white)

        svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" role="img" '
               f'aria-label="EquineSync logo usage"><title>EquineSync logo usage</title>'
               + "".join(parts) + logo.path_markup(words) + "</svg>\n")
        self.save("logo-usage-sheet.svg", svg)
        # 300 dots to the inch: 3300 x 2550.
        import resvg_py
        from PIL import Image
        scale = 300 / 96
        big = svg.replace(f'width="{W}" height="{H}"', f'width="{round(W * scale)}" height="{round(H * scale)}"', 1)
        image = Image.open(io.BytesIO(bytes(resvg_py.svg_to_bytes(svg_string=big)))).convert("RGB")
        self.save("logo-usage-sheet.png", image)
        pdf = KIT / "logo-usage-sheet.pdf"
        # Fixed dates: Pillow stamps the current time otherwise, and a rebuild must be identical.
        image.save(pdf, "PDF", resolution=300.0, title="EquineSync logo usage",
                   creationDate=SHEET_DATE, modDate=SHEET_DATE)
        self.written.append(str(pdf.relative_to(ROOT)))

    # ------------------------------------------------------------------ logo variations

    def logo_variations(self):
        """The extended-palette logo variations (founder, 15 Nov 2026): every piece of each
        version in logo.VARIATIONS, its PNGs with clear space, and an overview sheet.
        Every SVG is gated on each background the version is for."""
        pieces = ["mark", "lockup-horizontal", "lockup-stacked", "wordmark"]
        overview = []
        for slug, (version, backgrounds) in logo.VARIATIONS.items():
            for kind in pieces:
                paths, box, unit = self.piece(kind, version)
                rel = f"logo-variations/{slug}/{kind}.svg"
                self.save(rel, logo.svg_doc(paths, box))
                for bg in backgrounds:
                    self.gate(rel, bg)
                pad = 0.25 * unit
                w, h = box[2] - box[0] + 2 * pad, box[3] - box[1] + 2 * pad
                if kind == "mark":
                    self.save(f"logo-variations/{slug}/png/mark-512.png",
                              logo.render(logo.svg_doc(paths, box, pad=pad, width=w * 512 / h, height=512)))
                else:
                    self.save(f"logo-variations/{slug}/png/{kind}-1200w.png",
                              logo.render(logo.svg_doc(paths, box, pad=pad, width=1200, height=h * 1200 / w)))
            overview.append((slug, version, backgrounds))
        self._variations_overview(overview)

    def _variations_overview(self, rows):
        """One page showing each variation's horizontal lockup on each of its backgrounds."""
        t = self.tokens
        ink, muted, white = t["appText"]["ink"]["hex"], t["appText"]["inkMuted"]["hex"], logo.WHITE
        names = {v["hex"]: v["name"] for group in ("core", "accent", "extended") for k, v in t[group].items()
                 if isinstance(v, dict) and "hex" in v}
        names[white] = "White"
        W, M, row_h, tile_w, tile_h, gap = 1056, 40, 112, 300, 70, 14
        H = 104 + len(rows) * row_h + 40
        parts, words = [f'<rect width="{W}" height="{H}" fill="{white}"/>'], []

        def write(face, text, size, x, baseline, colour, room):
            self.check_text(colour, white, f"variations overview: {text[:32]}")
            width = face.run(text)[1] * size / face.upem
            if width > room:
                raise ValueError(f"variations overview: {text!r} is {width:.1f} wide, with room for {room:.1f}")
            words.extend(self.text(face, text, size, x, baseline, colour)[0])

        write(self.wordmark, "Logo variations", 26, M, 56, ink, 600)
        write(self.body, "Extended palette, approved by the founder 15 Nov 2026. Each version on every background it "
                         "is measured on.", 12, M, 80, muted, W - 2 * M)
        y = 104
        for slug, version, backgrounds in rows:
            write(self.label, slug, 12.5, M, y + 14, ink, W - 2 * M)
            for i, bg in enumerate(backgrounds):
                x = M + i * (tile_w + gap)
                parts.append(f'<rect x="{x}" y="{y + 22}" width="{tile_w}" height="{tile_h}" rx="6" fill="{bg}" '
                             f'stroke="#E0DCEC" stroke-width="1"/>')
                art, _ = self.place("lockup-horizontal", version, (x + 16, y + 30, x + tile_w - 16, y + 22 + tile_h - 8),
                                    minimum=False)
                parts.append(art)
                write(self.body, f"on {names.get(bg, bg)} {bg}", 10, x, y + 22 + tile_h + 14, muted, tile_w)
            y += row_h
        svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" role="img" '
               f'aria-label="EquineSync logo variations"><title>EquineSync logo variations</title>'
               + "".join(parts) + logo.path_markup(words) + "</svg>\n")
        # Only the PNG is kept: the SVG repeats the outlined logo 20 times (about 4 MB).
        import resvg_py
        from PIL import Image
        big = svg.replace(f'width="{W}" height="{H}"', f'width="{W * 2}" height="{H * 2}"', 1)
        self.save("logo-variations/overview.png",
                  Image.open(io.BytesIO(bytes(resvg_py.svg_to_bytes(svg_string=big)))).convert("RGB"))

    # ------------------------------------------------------------------ colour card

    def colour_card(self, title, subtitle, rows, stem, under=KIT,
                    footer="Ratios are WCAG contrast, rounded down. Source: docs/brand/brand-colors.json."):
        """One US Letter page (landscape) of colour swatches, written as SVG, 300 dpi PNG and PDF.

        rows: [(heading, kind, items)]. kind "solid": items {name, hex, use}; "gradient":
        {name, from, to}; "label": {name, fill, text, edge?}; "text": {name, hex, on}.
        Every word is outlined and checked at 4.5:1 against what it sits on."""
        from brand_logo_contrast import shown_ratio
        W, H, M = 1056, 816, 40
        t = self.tokens
        ink, muted = t["appText"]["ink"]["hex"], t["appText"]["inkMuted"]["hex"]
        frost, lavender, white = t["core"]["frost"]["hex"], t["appText"]["lavender"]["hex"], logo.WHITE
        sidebar = t["gradients"]["sidebar"]
        hairline = "#E0DCEC"
        defs, parts, words = [gradient_def("band", sidebar)], [f'<rect width="{W}" height="{H}" fill="{white}"/>'], []

        def write(face, text, size, x, baseline, colour, on, room=None, anchor="start"):
            for bg in (on if isinstance(on, (list, tuple)) else [on]):
                self.check_text(colour, bg, f"{stem}: {text[:32]}")
            width = face.run(text)[1] * size / face.upem
            if room is not None and width > room:
                raise ValueError(f"{stem}: {text!r} is {width:.1f} wide, with room for {room:.1f}")
            words.extend(self.text(face, text, size, x, baseline, colour, anchor)[0])

        def ratio(fg, bg):
            return shown_ratio(contrast.contrast_ratio(contrast.parse_hex(fg), contrast.parse_hex(bg)))

        parts.append(f'<rect x="0" y="0" width="{W}" height="84" fill="url(#band)"/>')
        art, _ = self.place("mark", "on-dark", (M, 20, M + 1.664 * 44, 64))
        parts.append(art)
        write(self.wordmark, title, 26, M + 92, 52, frost, [sidebar["from"], sidebar["to"]])
        write(self.body, subtitle, 12, W - M, 52, lavender, [sidebar["from"], sidebar["to"]], anchor="end")

        y = 118
        for heading, kind, items in rows:
            write(self.wordmark, heading, 15, M, y, ink, white)
            y += 12
            n = len(items)
            gap = 12
            if kind in ("solid", "gradient"):
                sw = min(112 if kind == "solid" else 320, (W - 2 * M - gap * (n - 1)) / n)
                bh = 52
                for i, it in enumerate(items):
                    x = M + i * (sw + gap)
                    fill = it["hex"] if kind == "solid" else f"url(#g{len(defs)})"
                    if kind == "gradient":
                        defs.append(gradient_def(f"g{len(defs)}", {"from": it["from"], "to": it["to"], "angle": 180}))
                    parts.append(f'<rect x="{x:.2f}" y="{y}" width="{sw:.2f}" height="{bh}" rx="6" fill="{fill}" '
                                 f'stroke="{hairline}" stroke-width="1"/>')
                    write(self.label, it["name"], 11, x, y + bh + 15, ink, white, room=sw + gap - 2)
                    if kind == "solid":
                        write(self.body, it["hex"], 10.5, x, y + bh + 29, muted, white, room=sw)
                        write(self.body, f"white {ratio(it['hex'], white)} · graphite {ratio(it['hex'], logo.GRAPHITE)}",
                              9.5, x, y + bh + 42, muted, white, room=sw + gap - 2)
                    else:
                        write(self.body, f"{it['from']} to {it['to']}", 10.5, x, y + bh + 29, muted, white, room=sw)
                y += bh + 62
            elif kind == "label":
                sw = (W - 2 * M - gap * (n - 1)) / n
                for i, it in enumerate(items):
                    x = M + i * (sw + gap)
                    edge = f' stroke="{it["edge"]}" stroke-width="1.5"' if it.get("edge") else ""
                    parts.append(f'<rect x="{x:.2f}" y="{y}" width="{sw:.2f}" height="28" rx="14" fill="{it["fill"]}"{edge}/>')
                    parts.append(f'<circle cx="{x + 14:.2f}" cy="{y + 14}" r="4" fill="{it["text"]}"/>')
                    write(self.label, it["name"], 11.5, x + 24, y + 18.5, it["text"], it["fill"], room=sw - 30)
                    write(self.body, f"{it['fill']} / {it['text']}", 9.5, x, y + 44, muted, white, room=sw + gap - 2)
                y += 66
            elif kind == "text":
                sw = (W - 2 * M - gap * (n - 1)) / n
                for i, it in enumerate(items):
                    x = M + i * (sw + gap)
                    parts.append(f'<rect x="{x:.2f}" y="{y}" width="{sw:.2f}" height="40" rx="6" fill="{it["on"]}" '
                                 f'stroke="{hairline}" stroke-width="1"/>')
                    write(self.label, it["name"], 13, x + 12, y + 25, it["hex"], it["on"], room=sw - 24)
                    write(self.body, f"{it['hex']} on {it['on']}, {ratio(it['hex'], it['on'])}:1", 9.5, x, y + 56, muted,
                          white, room=sw + gap - 2)
                y += 78
            y += 14
        if y > H - 20:
            raise ValueError(f"{stem}: the swatches run to {y:.0f}, past the page")
        write(self.body, footer, 10, M, H - 18, muted, white)
        svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" role="img" '
               f'aria-label="{title}"><title>{title}</title><defs>{"".join(defs)}</defs>'
               + "".join(parts) + logo.path_markup(words) + "</svg>\n")
        self.save(f"{stem}.svg", svg, under=under)
        import resvg_py
        from PIL import Image
        scale = 300 / 96
        big = svg.replace(f'width="{W}" height="{H}"', f'width="{round(W * scale)}" height="{round(H * scale)}"', 1)
        image = Image.open(io.BytesIO(bytes(resvg_py.svg_to_bytes(svg_string=big)))).convert("RGB")
        self.save(f"{stem}.png", image, under=under)
        pdf = under / f"{stem}.pdf"
        image.save(pdf, "PDF", resolution=300.0, title=title, creationDate=SHEET_DATE, modDate=SHEET_DATE)
        self.written.append(str(pdf.relative_to(ROOT) if pdf.is_relative_to(ROOT) else pdf))

    def approved_colours(self):
        t = self.tokens

        def solids(group):
            return [{"name": v["name"], "hex": v["hex"]} for v in t[group].values()]
        logo_colours = [{"name": "Deep lilac (logo)", "hex": t["logo"]["deepLilac"]["hex"]}]
        app = t["appText"]
        rows = [
            ("Core and accent", "solid", solids("core") + solids("accent")),
            ("Text and status", "solid", solids("text") + solids("semantic") + logo_colours),
            ("Gradients", "gradient", [dict(v, name=v["name"]) for k, v in t["gradients"].items() if k != "about"]),
            # Keys, not the guide's "Brass"/"Saddle": new naming must not evoke brass or saddle leather.
            ("Status labels", "label", [{"name": re.sub(r"(?<!^)([A-Z])", r" \1", k).capitalize(), "fill": v["fill"],
                                         "text": v["text"], "edge": v.get("edge")} for k, v in t["statusLabels"].items()]),
            ("Text in the app", "text", [{"name": "ink", "hex": app["ink"]["hex"], "on": logo.WHITE},
                                         {"name": "inkMuted", "hex": app["inkMuted"]["hex"], "on": logo.WHITE},
                                         {"name": "clay (warnings)", "hex": app["clay"]["hex"], "on": logo.WHITE},
                                         {"name": "lavender on navy", "hex": app["lavender"]["hex"],
                                          "on": t["core"]["navy"]["hex"]}]),
        ]
        self.colour_card("Brand colours", "Every approved colour, from the brand guide", rows, "brand-colour-card")

    def extended_colours(self):
        """The extended palette (founder, 15 Nov 2026), family by family, from the tokens."""
        t = self.tokens
        ext = {k: v for k, v in t["extended"].items() if k != "about"}
        families = []
        for token in ext.values():
            if token["family"] not in families:
                families.append(token["family"])
        hue = {"Ice": "blue", "Lagoon": "teal", "Eucalyptus": "green", "Pearl": "warm neutral"}
        rows = []
        for family in families:
            items = [{"name": v["name"], "hex": v["hex"]} for v in ext.values() if v["family"] == family]
            if family == "Ice":
                items.insert(1, {"name": "Ice Blue (core)", "hex": t["accent"]["ice"]["hex"]})
            title = f"{family} ({hue.get(family, family.lower())})"
            # Two small families share a row, so the page holds them all.
            if rows and len(items) <= 2 and len(rows[-1][2]) <= 2:
                rows[-1] = (rows[-1][0] + " and " + title, "solid", rows[-1][2] + items)
            else:
                rows.append((title, "solid", items))
        g = t["gradients"]
        rows.append(("Gradients", "gradient", [g["iceAtmosphere"], g["midnightIce"]]))
        self.colour_card("Extended colours", "Approved by the founder, 15 Nov 2026", rows, "brand-colour-card-extended")


def build(_args) -> int:
    kit = Kit()
    kit.backgrounds()
    kit.avatars()
    kit.banners()
    kit.signature()
    kit.usage_sheet()
    kit.approved_colours()
    kit.extended_colours()
    kit.logo_variations()
    KIT_MANIFEST.write_text(json.dumps({"base": ".", "rows": kit.manifest}, indent=1) + "\n")
    print(f"wrote {len(kit.written)} files and {KIT_MANIFEST.relative_to(ROOT)}")
    lowest = min(kit.pairs, key=lambda p: p[3])
    print(f"text on the sheet and signature: {len(kit.pairs)} checks, lowest {contrast.shown_ratio(lowest[3])}:1 "
          f"({lowest[1]} on {lowest[2]}, {lowest[0]})")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="stage", required=True)
    sub.add_parser("build", help="write the brand kit").set_defaults(func=build)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
