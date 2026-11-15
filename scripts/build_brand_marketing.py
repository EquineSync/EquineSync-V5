#!/usr/bin/env python3
"""Build EquineSync marketing backgrounds and print pieces from the logo master and tokens.

Writes, from the repository root, under docs/brand/marketing/:

  carousel/<style>/<colourway>-<slide>-<w>x<h>.svg
        Carousel post backgrounds in three styles, six colourways, three slides (cover,
        inner, closing) and two sizes (1080x1350 portrait, 1080x1080 square):
          a  the logo in a corner;
          b  the logo at the bottom centre, with a decorative line above it;
          c  a large faded horse behind the text (its opacity measured per colourway).
  stories/<style>-<colourway>-1080x1920.svg
        Story backgrounds in the same styles, clear of the app's top and bottom bars.
  highlights/<colourway>-<topic>.svg
        Story highlight covers: one icon each, in two colourways.
  social/avatar-<colourway>.svg, social/<banner>-<colourway>.svg
        Profile pictures and cover banners in the extended palette.
  print/business-card-<design>-{front,back}.svg, print/print-colours.json
        Business cards (3.5 x 2 in with 0.125 in bleed, 300 dpi) with bracketed placeholders
        for the contact details, and draft print values for every brand colour.
  overview-<set>.png    One overview sheet per style and asset type, with sample text.
  contrast.json         Every SVG with a logo or icon on it, for brand_logo_contrast.py
                        (--manifest), like the logo set and the kit.
  text-contrast.json    Every text colour each background is for, measured on the rendered
                        pixels of the area where text goes; each must reach 4.5:1.

With --png-dir, it also writes every SVG as a PNG at its own size under that folder. The
full PNG set is kept out of git; the folder must be outside the repository.

  python scripts/build_brand_marketing.py build --png-dir /Volumes/EquineSync/Evidence/<date>-brand-marketing

Needs the scratch virtualenv of scripts/build_brand_logo_set.py, plus numpy.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import brand_logo_contrast as contrast  # noqa: E402
import build_brand_kit as kit  # noqa: E402
import build_brand_logo_set as logo  # noqa: E402

ROOT = logo.ROOT
OUT = logo.DOCS / "marketing"
URL = "www.equine-sync.com"
TEXT_TARGET = 4.6  # 4.5:1 with a margin for other renderers' smoothing
WASH_CAP, WASH_FLOOR, WASH_STEP = 0.16, 0.05, 0.005

# A logo's floor is in device pixels as shown (docs/brand/README.md). A 1080px post shows
# about 470 CSS px wide in a desktop feed, a story about 380: on a 1x screen, that many
# device pixels. Every logo here is sized to hold its floor at that scale.
POST_SHOWN, STORY_SHOWN = 470 / 1080, 380 / 1080
FLOORS = dict(kit.MIN_HORSE, **{
    "ice-on-dark": 26, "ice-lilac-on-dark": 26, "lagoon-on-dark": 26, "lagoon-mist-on-deep-lagoon": 25,
    "eucalyptus-mist-on-deep-eucalyptus": 24, "deep-ice": 28, "deep-lagoon": 28, "deep-eucalyptus": 36})

APP = {k: v["hex"] for k, v in kit.load_tokens()["appText"].items() if isinstance(v, dict)}
GRADIENTS = kit.load_tokens()["gradients"]

# Colourway: background (a gradient token or a hex), the logo version on it, the two text
# colours it is for (main, secondary), and the colour of style c's faded horse. On the light
# colourways the secondary text has the least room (inkMuted is about 4.9:1 on Frost's darker
# end), so their horse is a light-mid tone (Glacier Silver, Stone), which changes the
# background's lightness least for how much it shows. Ice Mist's secondary text is Midnight
# Ice: Deep Ice and inkMuted are both under 5:1 on Ice, which leaves the horse no room.
STONE = next(v["hex"] for v in kit.load_tokens()["extended"].values() if isinstance(v, dict) and v.get("name") == "Stone")
COLOURWAYS = {
    "slate-navy": dict(bg="sidebar", logo="on-dark", text=(logo.FROST, APP["lavender"]), wash=logo.FROST),
    "midnight-ice": dict(bg="midnightIce", logo="ice-on-dark", text=(logo.FROST, logo.ICE), wash=logo.ICE),
    "frost-white": dict(bg="frost", logo="on-light", text=(APP["ink"], APP["inkMuted"]), wash=logo.SILVER),
    "ice-mist": dict(bg="iceAtmosphere", logo="deep-ice", text=(APP["ink"], logo.MIDNIGHT_ICE), wash=logo.DEEP_ICE),
    "pearl": dict(bg=logo.PEARL, logo="on-light", text=(APP["ink"], APP["inkMuted"]), wash=STONE),
    "deep-lagoon": dict(bg=logo.DEEP_LAGOON, logo="lagoon-mist-on-deep-lagoon",
                        text=(logo.PEARL, logo.LAGOON_MIST), wash=logo.MIDNIGHT_ICE),
}
# The lockups' own floors as shown (docs/brand/README.md, "Minimum sizes"): the stacked lockup
# 200px wide cropped tight, where its tagline reaches 14px. The horizontal lockup's on-dark and
# on-light floors (323 and 226px) are where its horse reaches its floor, which `put` checks
# already; the extended variations' horse floors (24-36px) give about 194px or wider. Its mono floor
# (180px) is where the wordmark reaches 24px: put() and banners() both check that width for a
# one-colour lockup (MONO_LOCKUP_FLOOR).
LOCKUP_WIDTH_FLOORS = {"lockup-stacked": 200}
MONO_LOCKUP_FLOOR, MONO_VERSIONS = 180, ("mono-dark", "mono-white", "email")
POST_SIZES = ((1080, 1350), (1080, 1080))
STORY = (1080, 1920)
STORY_SAFE = (250, 340)  # kept clear of the app's bars at the top and bottom

# Story highlight icons: Lucide (ISC licence, https://lucide.dev), as lucide-react 0.507.0
# draws them on a 24-unit grid; the app uses the same set.
ICONS = {
    "features": [("rect", dict(width=7, height=7, x=3, y=3, rx=1)), ("rect", dict(width=7, height=7, x=14, y=3, rx=1)),
                 ("rect", dict(width=7, height=7, x=14, y=14, rx=1)), ("rect", dict(width=7, height=7, x=3, y=14, rx=1))],
    "barns": [("path", dict(d="M22 8.35V20a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V8.35A2 2 0 0 1 3.26 6.5l8-3.2a2 2 0 0 1 "
                              "1.48 0l8 3.2A2 2 0 0 1 22 8.35Z")),
              ("path", dict(d="M6 18h12")), ("path", dict(d="M6 14h12")), ("rect", dict(width=12, height=12, x=6, y=10))],
    "owners": [("circle", dict(cx=12, cy=8, r=5)), ("path", dict(d="M20 21a8 8 0 0 0-16 0"))],
    "providers": [("path", dict(d="M16 20V4a2 2 0 0 0-2-2h-4a2 2 0 0 0-2 2v16")),
                  ("rect", dict(width=20, height=14, x=2, y=6, rx=2))],
    "tips": [("path", dict(d="M15 14c.2-1 .7-1.7 1.5-2.5 1-.9 1.5-2.2 1.5-3.5A6 6 0 0 0 6 8c0 1 .2 2.2 1.5 3.5.7.7 "
                             "1.3 1.5 1.5 2.5")),
             ("path", dict(d="M9 18h6")), ("path", dict(d="M10 22h4"))],
    "news": [("path", dict(d="M15 18h-5")), ("path", dict(d="M18 14h-8")),
             ("path", dict(d="M4 22h16a2 2 0 0 0 2-2V4a2 2 0 0 0-2-2H8a2 2 0 0 0-2 2v16a2 2 0 0 1-4 0v-9a2 2 0 0 1 2-2h2")),
             ("rect", dict(width=8, height=4, x=10, y=6, rx=1))],
}
HIGHLIGHT_COLOURWAYS = ("slate-navy", "ice-mist")

# Avatars and banners in the extended palette: (background, logo version).
AVATARS = {
    "midnight-ice": ("midnightIce", "ice-on-dark"),
    "ice-mist": ("iceAtmosphere", "deep-ice"),
    "deep-lagoon": (logo.DEEP_LAGOON, "lagoon-mist-on-deep-lagoon"),
    "deep-eucalyptus": (logo.DEEP_EUCALYPTUS, "eucalyptus-mist-on-deep-eucalyptus"),
}
# Banners are shown at 40-50% of their width, so the horse is one colour, as on the kit's
# banners: Frost White (the email version, floor 20) or Midnight Graphite (mono dark, floor 20).
BANNER_VERSIONS = {
    "midnight-ice": ("midnightIce", "email", logo.EMAIL),
    "ice-mist": ("iceAtmosphere", "mono-dark",
                 dict(logo.VERSIONS["mono-dark"], equine=APP["ink"], sync=logo.DEEP_ICE, tagline=APP["ink"])),
    "pearl": (logo.PEARL, "mono-dark",
              dict(logo.VERSIONS["mono-dark"], equine=APP["ink"], sync=logo.LILAC_DEEP, tagline=APP["ink"])),
}

# Business cards: 3.5 x 2 in trimmed, 0.125 in bleed each side, at 300 dpi.
DPI = 300
CARD_INCHES = (3.75, 2.25)
CARD = (round(CARD_INCHES[0] * DPI), round(CARD_INCHES[1] * DPI))
BLEED, SAFE = 0.125 * DPI, 0.25 * DPI  # trim line, and the inner safe line, from the edge
CARD_DESIGNS = {
    "slate-navy": dict(front=("sidebar", "on-dark"), back=("frost", APP["ink"], APP["inkMuted"])),
    "midnight-ice": dict(front=("midnightIce", "ice-on-dark"), back=("iceAtmosphere", APP["ink"], logo.DEEP_ICE)),
}
CARD_LINES = ("[Name]", "[Title]", "[Phone]", "[Email]", URL)
CARD_HORSE = 0.36 * DPI  # the front lockup's horse, 0.36 in: its lockup stays inside the safe line
CMYK_PROFILE = Path("/System/Library/ColorSync/Profiles/Generic CMYK Profile.icc")


def version_of(name):
    if name in logo.VERSIONS:
        return logo.VERSIONS[name]
    return logo.VARIATIONS[name][0]


def fill_of(bg):
    """(fill attribute, <defs> markup, the colours to measure a logo against)."""
    if bg in GRADIENTS:
        g = GRADIENTS[bg]
        return "url(#bg)", f"<defs>{kit.gradient_def('bg', g)}</defs>", (g["from"], g["to"])
    return bg, "", (bg,)


class Marketing:
    def __init__(self, png_dir: Path | None):
        self.k = kit.Kit()
        self.vb = self.k.vb
        self.png_dir = png_dir
        self.written: list[str] = []
        self.manifest: list[dict] = []
        self.text_rows: list[dict] = []
        self.washes: dict[str, float] = {}
        self.sheets: dict[str, list] = {}

    # ------------------------------------------------------------------ helpers

    def put(self, kind, vname, horse, x, y, ax, ay, *, shown=POST_SHOWN, version=None):
        """A logo piece with its horse `horse` px tall, its ink box anchored at (x, y) by the
        fractions (ax, ay) of its width and height. Refuses a horse under its floor as shown."""
        if kind != "wordmark" and horse * shown < FLOORS[vname] - 1e-6:
            raise ValueError(f"{kind} {vname}: horse {horse * shown:.1f}px as shown, under its {FLOORS[vname]}px floor")
        paths, box, unit = self.k.piece(kind, version or version_of(vname))
        k = horse / unit
        w, h = (box[2] - box[0]) * k, (box[3] - box[1]) * k
        if w * shown < LOCKUP_WIDTH_FLOORS.get(kind, 0) - 1e-6:
            raise ValueError(f"{kind} {vname}: {w * shown:.0f}px wide as shown, under its {LOCKUP_WIDTH_FLOORS[kind]}px floor")
        if kind == "lockup-horizontal" and vname in MONO_VERSIONS and w * shown < MONO_LOCKUP_FLOOR - 1e-6:
            raise ValueError(f"{kind} {vname}: {w * shown:.0f}px wide as shown, under the one-colour lockup's "
                             f"{MONO_LOCKUP_FLOOR}px")
        dx, dy = x - ax * w - k * box[0], y - ay * h - k * box[1]
        return self.k.group(paths, k, dx, dy), (x - ax * w, y - ay * h, x - ax * w + w, y - ay * h + h)

    def min_horse(self, kind, vname, shown):
        """The smallest horse, in file pixels, at which `kind` holds every floor as shown."""
        _, box, unit = self.k.piece(kind, version_of(vname))
        need = FLOORS[vname] / shown
        if kind in LOCKUP_WIDTH_FLOORS:
            need = max(need, LOCKUP_WIDTH_FLOORS[kind] / shown * unit / (box[2] - box[0]))
        return need + 1

    def wash(self, colour, width, cx, cy, opacity):
        """The horse in one colour, `width` wide, centred at (cx, cy), at a group opacity."""
        one = dict(outline=colour, circuits=colour, circuits_opacity=1)
        height = width * self.vb[3] / self.vb[2]
        paths, _ = logo.mark_paths(one, cx - width / 2, cy - height / 2, height, self.vb, self.k.layers)
        return f'<g opacity="{opacity:.3f}">' + logo.path_markup(paths) + "</g>"

    @staticmethod
    def rule(cx, y, width, colour, opacity, stroke):
        """A line with a small ring at each end, like the logo's circuit connectors."""
        r = 2.4 * stroke
        x0, x1 = cx - width / 2, cx + width / 2
        return (f'<g opacity="{opacity:.3f}" fill="none" stroke="{colour}" stroke-width="{stroke:.2f}">'
                f'<circle cx="{x0 + r:.2f}" cy="{y:.2f}" r="{r:.2f}"/><circle cx="{x1 - r:.2f}" cy="{y:.2f}" r="{r:.2f}"/>'
                f'<line x1="{x0 + 2 * r:.2f}" y1="{y:.2f}" x2="{x1 - 2 * r:.2f}" y2="{y:.2f}"/></g>'), (x0, y - r, x1, y + r)

    def url(self, x, baseline, size, colour, anchor):
        paths, box = self.k.text(self.k.tagline, URL, size, x, baseline, colour, anchor)
        return logo.path_markup(paths), box

    @staticmethod
    def doc(w, h, fill, defs, body):
        return logo.svg_doc([], (0, 0, w, h), background=fill, width=w, height=h, extra=defs + body)

    def save(self, rel, svg, *, gate_on=(), size=None, inches=None):
        """Write one SVG master (and its PNG). With `inches`, the master's root declares its
        physical size (a print piece); the PNG is still rendered at its pixel size, at DPI. A
        script rendering such a master itself must pass resvg a dpi (300 gives its pixel size)."""
        path = OUT / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        master = svg
        if inches:
            pixels = f'width="{size[0]:.0f}" height="{size[1]:.0f}"'
            if master.count(pixels) != 1:
                raise ValueError(f"{rel}: expected one {pixels} on the root")
            master = master.replace(pixels, f'width="{inches[0]}in" height="{inches[1]}in"', 1)
        path.write_text(master)
        self.written.append(str(path.relative_to(ROOT) if path.is_relative_to(ROOT) else path))
        for colour in gate_on:
            self.manifest.append({"file": rel, "background": colour})
        if self.png_dir:
            png = self.png_dir / Path(rel).with_suffix(".png")
            png.parent.mkdir(parents=True, exist_ok=True)
            image = logo.render(svg)
            if size and image.size != size:
                raise ValueError(f"{rel}: rendered {image.size}, expected {size}")
            image.convert("RGB").save(png, optimize=True, dpi=(DPI, DPI) if rel.startswith("print/") else None)

    def measure_text(self, svg, area, colours):
        """Lowest contrast of each text colour on every pixel of `area` in the render."""
        import numpy as np
        px = np.asarray(logo.render(svg).convert("RGB")).astype(float)
        x0, y0, x1, y1 = (round(v) for v in area)
        region = px[y0:y1, x0:x1].reshape(-1, 3)
        unique = np.unique(region, axis=0)
        srgb = unique / 255
        lin = np.where(srgb <= 0.04045, srgb / 12.92, ((srgb + 0.055) / 1.055) ** 2.4)
        lum = lin @ np.array([0.2126, 0.7152, 0.0722])
        out = {}
        for c in colours:
            fl = contrast.relative_luminance(contrast.parse_hex(c))
            hi, lo = np.maximum(lum, fl), np.minimum(lum, fl)
            out[c] = float(((hi + 0.05) / (lo + 0.05)).min())
        return out

    def record_text(self, rel, svg, area, colours, note=""):
        got = self.measure_text(svg, area, colours)
        for c, r in got.items():
            if r < 4.5:
                raise ValueError(f"{rel}: text {c} reaches only {r:.2f}:1 in its text area")
        self.text_rows.append({"file": rel, "text_area": [round(v) for v in area],
                               "lowest": {c: float(f"{contrast.shown_ratio(r)}") for c, r in got.items()},
                               **({"note": note} if note else {})})
        return got

    # ------------------------------------------------------------------ carousel and stories

    def layout(self, style, slide, cw, w, h, inset, shown, wash_opacity=None):
        """Body markup, the text area and the gate colours for one background."""
        c = COLOURWAYS[cw]
        vname = c["logo"]
        version = version_of(vname)
        left, top, right, bottom = inset
        gap = 0.04 * w

        def size(fraction, kind):
            """The horse at `fraction` of the width, or just over its piece's floors as shown if that is larger."""
            return max(fraction * w, self.min_horse(kind, vname, shown))
        body, area = "", None
        url_size, url_colour = 0.032 * w, c["text"][1]
        url_base = bottom - 0.25 * url_size  # its descenders stay inside the margin
        if style == "a":
            if slide == "cover":
                body, box = self.put("lockup-horizontal", vname, size(0.095, "lockup-horizontal"), left, top, 0, 0, shown=shown)
                area = (left, box[3] + 2 * gap, right, bottom)
            elif slide == "inner":
                body, box = self.put("mark", vname, size(0.09, "mark"), right, bottom, 1, 1, shown=shown)
                area = (left, top, right, box[1] - gap)
            else:
                body, box = self.put("lockup-horizontal", vname, size(0.1, "lockup-horizontal"), left, url_base, 0, 1,
                                     shown=shown)
                u, ubox = self.url(right, box[3], url_size, url_colour, "end")
                if ubox[0] < box[2] + gap:
                    u, ubox = self.url(left, box[1] - gap, url_size, url_colour, "start")
                    box = (box[0], ubox[1], box[2], box[3])
                body += u
                area = (left, top, right, box[1] - 2 * gap)
        elif style == "b":
            colour, opacity = version["circuits"], version["circuits_opacity"]
            if slide == "inner":
                body, box = self.put("mark", vname, size(0.09, "mark"), w / 2, bottom, 0.5, 1, shown=shown)
                line, lbox = self.rule(w / 2, box[1] - gap, 0.3 * w, colour, opacity, 0.004 * w)
            else:
                url, ubox = "", None
                base = bottom
                if slide == "closing":
                    url, ubox = self.url(w / 2, url_base, url_size, url_colour, "middle")
                    base = ubox[1] - gap
                horse = size(0.15 if slide == "cover" else 0.17, "lockup-stacked")
                body, box = self.put("lockup-stacked", vname, horse, w / 2, base, 0.5, 1, shown=shown)
                body += url
                line, lbox = self.rule(w / 2, box[1] - 1.2 * gap, 0.42 * w, colour, opacity, 0.004 * w)
            body = line + body
            area = (left, top, right, lbox[1] - 1.5 * gap)
        else:  # c
            if slide == "closing":
                url, ubox = self.url(w / 2, url_base, url_size, url_colour, "middle")
                horse = size(0.18, "lockup-stacked")
                body, box = self.put("lockup-stacked", vname, horse, w / 2, ubox[1] - gap, 0.5, 1, shown=shown)
                body += url
                area = (left, top, right, box[1] - 2 * gap)
            else:
                # The head stays on the canvas, just inside the right edge; the tail runs off the left.
                width = (1.35 if slide == "cover" else 1.1) * w
                cx = w - width / 2 - 0.03 * w
                cy = top + (0.62 if slide == "cover" else 0.55) * (bottom - top)
                cy = min(cy, h - width * self.vb[3] / self.vb[2] / 2 - 0.03 * h)  # the ground line stays on the canvas
                body = self.wash(c["wash"], width, cx, cy, wash_opacity)
                area = (left, top, right, bottom)
        return body, area

    def background(self, style, slide, cw, w, h, *, story=False):
        c = COLOURWAYS[cw]
        fill, defs, gate_colours = fill_of(c["bg"])
        margin = 0.07 * w
        inset = (margin, STORY_SAFE[0], w - margin, h - STORY_SAFE[1]) if story else (margin, margin, w - margin, h - margin)
        shown = STORY_SHOWN if story else POST_SHOWN
        washed = style == "c" and slide != "closing"
        opacity = self.washes.get(cw) if washed else None
        if washed and opacity is None:
            raise RuntimeError("wash opacity not measured yet")
        body, area = self.layout(style, slide, cw, w, h, inset, shown, opacity)
        return self.doc(w, h, fill, defs, body), area, (() if washed else gate_colours)

    def check_layouts(self):
        """Lay out every background once (no rendering), so a logo under its floor fails fast."""
        for cw in COLOURWAYS:
            for style in "abc":
                for slide in ("cover", "inner", "closing"):
                    for (w, h), story in [(s, False) for s in POST_SIZES] + [(STORY, True)]:
                        margin = 0.07 * w
                        inset = (margin, STORY_SAFE[0], w - margin, h - STORY_SAFE[1]) if story else \
                            (margin, margin, w - margin, h - margin)
                        self.layout(style, slide, cw, w, h, inset, STORY_SHOWN if story else POST_SHOWN, 0.1)

    def measure_washes(self):
        """Style c's opacity per colourway: the strongest (to WASH_CAP) at which both of its
        text colours reach TEXT_TARGET on every pixel of every washed slide's text area."""
        for cw, c in COLOURWAYS.items():
            fill, defs, _ = fill_of(c["bg"])

            def holds(a):
                for (w, h), story in [(s, False) for s in POST_SIZES] + [(STORY, True)]:
                    margin = 0.07 * w
                    inset = (margin, STORY_SAFE[0], w - margin, h - STORY_SAFE[1]) if story else \
                        (margin, margin, w - margin, h - margin)
                    for slide in ("cover",) if story else ("cover", "inner"):
                        body, area = self.layout("c", slide, cw, w, h, inset, STORY_SHOWN if story else POST_SHOWN, a)
                        if min(self.measure_text(self.doc(w, h, fill, defs, body), area, c["text"]).values()) < TEXT_TARGET:
                            return False
                return True
            # Text contrast only falls as the horse gets stronger, so search the steps by halves.
            lo, hi = 0, round((WASH_CAP - WASH_FLOOR) / WASH_STEP)  # step i is WASH_FLOOR + i * WASH_STEP
            chosen = None
            if holds(WASH_FLOOR):
                while lo < hi:
                    mid = (lo + hi + 1) // 2
                    if holds(round(WASH_FLOOR + mid * WASH_STEP, 3)):
                        lo = mid
                    else:
                        hi = mid - 1
                chosen = round(WASH_FLOOR + lo * WASH_STEP, 3)
            if chosen is None:
                raise ValueError(f"{cw}: no wash opacity from {WASH_FLOOR} keeps its text at {TEXT_TARGET}:1")
            self.washes[cw] = chosen

    def carousel(self):
        for style in "abc":
            rows = []
            for cw, c in COLOURWAYS.items():
                for slide in ("cover", "inner", "closing"):
                    for w, h in POST_SIZES:
                        rel = f"carousel/{style}/{cw}-{slide}-{w}x{h}.svg"
                        svg, area, gates = self.background(style, slide, cw, w, h)
                        self.save(rel, svg, gate_on=gates, size=(w, h))
                        note = f"faded horse at {self.washes[cw]:.0%}" if style == "c" and slide != "closing" else ""
                        self.record_text(rel, svg, area, c["text"], note)
                        if h == 1350:
                            rows.append((cw, slide, svg, area, c["text"]))
            self.sheets[f"carousel-{style}"] = rows

    def stories(self):
        rows = []
        w, h = STORY
        for style in "abc":
            for cw, c in COLOURWAYS.items():
                rel = f"stories/{style}-{cw}-{w}x{h}.svg"
                svg, area, gates = self.background(style, "inner" if style != "c" else "cover", cw, w, h, story=True)
                self.save(rel, svg, gate_on=gates, size=(w, h))
                self.record_text(rel, svg, area, c["text"], f"faded horse at {self.washes[cw]:.0%}" if style == "c" else "")
                rows.append((cw, style, svg, area, c["text"]))
        self.sheets["stories"] = rows

    # ------------------------------------------------------------------ highlights, avatars, banners

    def highlights(self):
        rows = []
        w, h = STORY
        size = 0.36 * w  # the icon's 24-unit grid, centred where Instagram's circle crop is
        k = size / 24
        for cw in HIGHLIGHT_COLOURWAYS:
            c = COLOURWAYS[cw]
            fill, defs, gate_colours = fill_of(c["bg"])
            for topic, shapes in ICONS.items():
                parts = []
                for tag, attrs in shapes:
                    parts.append(f"<{tag} " + " ".join(f'{a}="{v}"' for a, v in attrs.items()) + "/>")
                icon = (f'<g transform="translate({(w - size) / 2:.2f} {(h - size) / 2:.2f}) scale({k:.4f})" fill="none" '
                        f'stroke="{c["text"][0]}" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">'
                        + "".join(parts) + "</g>")
                rel = f"highlights/{cw}-{topic}.svg"
                svg = self.doc(w, h, fill, defs, icon)
                self.save(rel, svg, gate_on=gate_colours, size=(w, h))
                rows.append((cw, topic, svg, None, ()))
        self.sheets["highlights"] = rows

    def avatars(self):
        rows = []
        for cw, (bg, vname) in AVATARS.items():
            fill, defs, gate_colours = fill_of(bg)
            px = 1080
            # The horse 66% of the side wide, centred, so a circular crop keeps it whole (as the kit's lilac avatar).
            width = 0.66 * px
            height = width * self.vb[3] / self.vb[2]
            paths, _ = logo.mark_paths(version_of(vname), (px - width) / 2, (px - height) / 2, height, self.vb, self.k.layers)
            svg = self.doc(px, px, fill, defs, logo.path_markup(paths))
            self.save(f"social/avatar-{cw}.svg", svg, gate_on=gate_colours, size=(px, px))
            rows.append((cw, "avatar", svg, None, ()))
        self.sheets["social"] = rows

    def banners(self):
        H = self.vb[3]
        for cw, (bg, floor_name, version) in BANNER_VERSIONS.items():
            fill, defs, gate_colours = fill_of(bg)
            lpaths, lbox, _ = self.k.piece("lockup-horizontal", version)
            word_left = self.vb[2] / self.vb[3] * H + 0.61 * H
            tsize = 0.36 * H
            tcap = self.k.tagline.cap * tsize / self.k.tagline.upem
            baseline = lbox[3] + 0.42 * H + tcap
            tpaths, tbox = self.k.text(self.k.tagline, " ".join(logo.TAGLINE), tsize, word_left, baseline, version["tagline"])
            paths = lpaths + tpaths
            box = (min(lbox[0], tbox[0]), lbox[1], max(lbox[2], tbox[2]), tbox[3])
            for name, (w, h, safe, shown) in kit.BANNERS.items():
                sx0, sy0, sx1, sy1 = safe
                inner = ((sx0 + sx1) / 2 - 0.35 * (sx1 - sx0), (sy0 + sy1) / 2 - 0.45 * (sy1 - sy0),
                         (sx0 + sx1) / 2 + 0.35 * (sx1 - sx0), (sy0 + sy1) / 2 + 0.45 * (sy1 - sy0))
                q = 0.25 * H
                k, dx, dy = self.k.fit((box[0] - q, box[1] - q, box[2] + q, box[3] + q), inner)
                if k * H * shown / w < FLOORS[floor_name]:
                    raise ValueError(f"{name}-{cw}: horse {k * H * shown / w:.1f}px as shown, under its floor")
                if k * (lbox[2] - lbox[0]) * shown / w < MONO_LOCKUP_FLOOR:
                    raise ValueError(f"{name}-{cw}: lockup {k * (lbox[2] - lbox[0]) * shown / w:.0f}px wide as shown, "
                                     f"under the one-colour lockup's {MONO_LOCKUP_FLOOR}px")
                svg = self.doc(w, h, fill, defs, self.k.group(paths, k, dx, dy))
                rel = f"social/{name}-{cw}.svg"
                self.save(rel, svg, gate_on=gate_colours, size=(w, h))
                for colour in gate_colours:
                    self.k.check_text(version["tagline"], colour, rel)
                    self.k.check_text(version["sync"], colour, rel)
                self.sheets["social"].append((cw, name, svg, None, ()))

    # ------------------------------------------------------------------ print

    def cards(self):
        rows = []
        w, h = CARD
        for design, spec in CARD_DESIGNS.items():
            bg, vname = spec["front"]
            fill, defs, gate_colours = fill_of(bg)
            # Front: the horizontal lockup centred (CARD_HORSE), refused if it crosses the safe line.
            body, box = self.put("lockup-horizontal", vname, CARD_HORSE, w / 2, h / 2, 0.5, 0.5, shown=1)
            if box[0] < SAFE or box[1] < SAFE or box[2] > w - SAFE or box[3] > h - SAFE:
                raise ValueError(f"business card {design}: the logo crosses the safe line")
            front = self.doc(w, h, fill, defs, body)
            self.save(f"print/business-card-{design}-front.svg", front, gate_on=gate_colours, size=(w, h), inches=CARD_INCHES)
            rows.append((design, "front", front, None, ()))
            # Back: bracketed placeholders, never real details, and a box where the QR code goes.
            bg, main, secondary = spec["back"]
            fill, defs, _ = fill_of(bg)
            x, top = SAFE + 0.05 * DPI, SAFE + 0.12 * DPI
            sizes = (0.145 * DPI, 0.115 * DPI, 0.115 * DPI, 0.115 * DPI, 0.115 * DPI)  # 10.4 and 8.3 pt
            faces = (self.k.label, self.k.body, self.k.body, self.k.body, self.k.body)
            colours = (main, secondary, main, main, secondary)
            body, baseline = "", top
            for i, (line, size, face, colour) in enumerate(zip(CARD_LINES, sizes, faces, colours)):
                baseline += size * (1.0 if i == 0 else 1.55) + (0.06 * DPI if i == 2 else 0)
                paths, _ = self.k.text(face, line, size, x, baseline, colour)
                body += logo.path_markup(paths)
            q = 0.8 * DPI  # the QR box: a dashed outline and its label
            qx, qy = w - SAFE - 0.05 * DPI - q, (h - q) / 2
            body += (f'<rect x="{qx:.1f}" y="{qy:.1f}" width="{q:.1f}" height="{q:.1f}" fill="none" stroke="{secondary}" '
                     f'stroke-width="3" stroke-dasharray="12 9"/>')
            for j, words in enumerate(("[QR code:", "address", "to come]")):
                baseline = qy + q / 2 + (j - 1) * 0.125 * DPI + 0.035 * DPI
                paths, _ = self.k.text(self.k.body, words, 0.1 * DPI, qx + q / 2, baseline,
                                       secondary, "middle")
                body += logo.path_markup(paths)
            back = self.doc(w, h, fill, defs, body)
            rel = f"print/business-card-{design}-back.svg"
            self.save(rel, back, size=(w, h), inches=CARD_INCHES)
            # Measured on the background alone, where the text sits.
            self.record_text(rel, self.doc(w, h, fill, defs, ""), (SAFE, SAFE, w - SAFE, h - SAFE), (main, secondary),
                             "placeholders only")
            rows.append((design, "back", back, None, ()))
        self.sheets["business-cards"] = rows

    def print_colours(self):
        """Draft CMYK and CIE Lab values for every brand colour, for a printer to proof. Needs
        macOS's CMYK profile: without it the committed file is kept, not rewritten without CMYK."""
        from PIL import Image, ImageCms
        if not CMYK_PROFILE.exists():
            print(f"print/print-colours.json kept as committed: {CMYK_PROFILE} is not on this machine")
            return
        tokens = kit.load_tokens()
        colours = []
        for group in ("core", "accent", "extended"):
            items = tokens[group]
            for key, value in items.items():
                if isinstance(value, dict) and "hex" in value:
                    colours.append((value.get("name", key), value["hex"]))
        srgb = ImageCms.createProfile("sRGB")
        lab = ImageCms.createProfile("LAB", 5000)
        to_lab = ImageCms.buildTransform(srgb, lab, "RGB", "LAB", renderingIntent=1)
        to_cmyk = ImageCms.buildTransform(srgb, ImageCms.getOpenProfile(str(CMYK_PROFILE)), "RGB", "CMYK",
                                          renderingIntent=1)
        rows = []
        for name, hexv in colours:
            px = Image.new("RGB", (1, 1), hexv)
            L, a, b = ImageCms.applyTransform(px, to_lab).getpixel((0, 0))
            row = {"name": name, "hex": hexv, "lab_d50": [round(L * 100 / 255), a - 128, b - 128]}
            row["cmyk_percent"] = [round(v * 100 / 255) for v in ImageCms.applyTransform(px, to_cmyk).getpixel((0, 0))]
            rows.append(row)
        doc = {
            "status": "draft: needs a printed proof before any order",
            "method": ("CMYK converted from sRGB with macOS's Generic CMYK Profile, relative colorimetric intent; "
                       "Lab is CIE L*a*b* (D50) from sRGB, in whole numbers (an 8-bit conversion). "
                       "Printers' own profiles and paper stocks differ, so "
                       "these are a starting point, not a specification."),
            "pantone": ("Not matched here: Pantone's colour data is licensed. A printer matches each Lab value to "
                        "the nearest Pantone with a current Pantone guide or Pantone Connect, then proofs it."),
            "cmyk_profile_md5": hashlib.md5(CMYK_PROFILE.read_bytes()).hexdigest(),
            "colours": rows,
        }
        path = OUT / "print/print-colours.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(doc, indent=2) + "\n")
        self.written.append(str(path.relative_to(ROOT)))

    # ------------------------------------------------------------------ overview sheets

    def sample_text(self, area, colours, w):
        """Sample words in the text area, for the overview sheets only."""
        x0, y0, x1, y1 = area
        size = 0.06 * w
        p1, _ = self.k.text(self.k.label, "Your headline here", size, x0, y0 + 1.1 * size, colours[0])
        p2, _ = self.k.text(self.k.body, "Supporting text, in the second colour.", 0.035 * w, x0, y0 + 2.2 * size,
                            colours[1])
        return logo.path_markup(p1 + p2)

    def overview(self):
        from PIL import Image, ImageDraw, ImageFont
        font, small = ImageFont.load_default(size=24), ImageFont.load_default(size=18)
        for name, rows in self.sheets.items():
            thumbs = []
            for label, kind, svg, area, colours in rows:
                if area is not None:
                    head, tail = svg.rsplit("</svg>", 1)
                    width = float(re.search(r'viewBox="\S+ \S+ (\S+)', svg).group(1))
                    svg = head + self.sample_text(area, colours, width) + "</svg>" + tail
                image = logo.render(svg).convert("RGB")
                scale = (260 if image.width >= image.height else 200) / max(image.width, image.height) * \
                    (1.6 if image.width > 2 * image.height else 1)
                image = image.resize((round(image.width * scale), round(image.height * scale)), Image.LANCZOS)
                thumbs.append((f"{label} · {kind}", image))
            cols = 4 if name.startswith("carousel") or name == "business-cards" else 6
            probe = ImageDraw.Draw(Image.new("RGB", (1, 1)))
            cell_w = max(max(t[1].width for t in thumbs), max(probe.textlength(t[0], font=small) for t in thumbs)) + 24
            cell_w = round(cell_w)
            n_rows = -(-len(thumbs) // cols)
            row_h = [max(t[1].height for t in thumbs[r * cols:(r + 1) * cols]) + 44 for r in range(n_rows)]
            sheet = Image.new("RGB", (cols * cell_w + 40, sum(row_h) + 80), "#F7F8FA")
            d = ImageDraw.Draw(sheet)
            d.text((20, 18), f"EquineSync marketing: {name}", fill=APP["ink"], font=font)
            for i, (label, image) in enumerate(thumbs):
                x, y = 20 + (i % cols) * cell_w, 60 + sum(row_h[:i // cols])
                d.text((x, y), label, fill=APP["inkMuted"], font=small)
                sheet.paste(image, (x, y + 24))
            path = OUT / f"overview-{name}.png"
            sheet.save(path, optimize=True)
            self.written.append(str(path.relative_to(ROOT)))


def build(args) -> int:
    png_dir = Path(args.png_dir).resolve() if args.png_dir else None
    if png_dir and png_dir.is_relative_to(ROOT):
        raise SystemExit("--png-dir must be outside the repository: the full PNG set is not committed")
    if png_dir and not png_dir.parent.exists():
        raise SystemExit(f"{png_dir.parent} does not exist (is the drive mounted?)")
    m = Marketing(png_dir)
    m.check_layouts()
    m.highlights()
    m.avatars()
    m.banners()
    m.cards()
    m.print_colours()
    m.measure_washes()  # the slow part: renders style c at each candidate opacity
    m.carousel()
    m.stories()
    m.overview()
    (OUT / "contrast.json").write_text(json.dumps(m.manifest, indent=1) + "\n")
    (OUT / "text-contrast.json").write_text(json.dumps({
        "target": "every text colour reaches 4.5:1 on every pixel of its text area, as rendered",
        "wash_opacity": m.washes, "rows": m.text_rows}, indent=1) + "\n")
    print(f"wrote {len(m.written) + 2} files under {OUT.relative_to(ROOT)}"
          + (f" and PNGs under {png_dir}" if png_dir else ""))
    print("style c opacity:", ", ".join(f"{k} {v:.1%}" for k, v in m.washes.items()))
    low = min(m.text_rows, key=lambda r: min(r["lowest"].values()))
    print(f"lowest text contrast: {min(low['lowest'].values())}:1 in {low['file']}")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--png-dir", help="also write every SVG as a PNG under this folder (outside the repository)")
    b.set_defaults(func=build)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
