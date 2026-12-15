#!/usr/bin/env python3
"""Build the second set of EquineSync brand elements, each in every colour scheme.

The first set (build_brand_scheme_elements.py) is the everyday stills; this one fills gaps from
the founder's kit list of 8 Dec 2026: matching social profiles, post templates, link cards per
audience, a repeat pattern, a loading animation, Stead cards and a stationery set. It draws with
the same helpers and SCHEMES as the animations, so everything in one scheme matches.

Words: the wordmark, the tagline, the web address, and lines from the approved tier 2 copy
(docs/brand/marketing/copy/tier-2-copy.md), checked word for word by
scripts/tests/test_brand_scheme_kit.py. Templates leave their writing area blank: type over the
PNG in Canva, CapCut or a design tool. The print pieces are proofs: the print colours are a draft
(docs/brand/marketing/print/), so nothing is ordered before the founder approves a printed sample.

Writes under --out-dir (outside the repository):
  <scheme>/<group>/<element>.png (and .svg; .pdf for print), overview-<scheme>.png,
  overview-all-schemes.png, and gate/ with contrast.json: a logo-only copy of every piece that
  carries the logo, for scripts/brand_logo_contrast.py.

  python scripts/build_brand_scheme_kit.py --out-dir /Volumes/EquineSync/Evidence/2026-12-11-brand-elements
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_brand_animations as ba  # noqa: E402
import build_brand_scheme_elements as be  # noqa: E402

logo, kit, mk = ba.logo, ba.kit, ba.mk
TAGLINE, URL = ba.TAGLINE, ba.URL
DPI, BLEED_IN = 300, 0.125

# Word for word from the approved tier 2 copy.
COPY = {
    "link-card-barns": "Run the barn from one shared record.",
    "link-card-owners": "Everyone who cares for your horse, on the same page.",
    "link-card-providers": "Every visit prepared before you arrive.",
    "template-tip": "Barn tip",
    "template-spotlight": "Inside EquineSync",
    "template-announcement": "New in EquineSync",
    "envelope": "[Mailing address]",
}
TEMPLATE_ICON = {"template-tip": "tips", "template-spotlight": "features", "template-announcement": "news"}

# The uncovered area of each banner and its width as shown are the kit's (build_brand_kit.BANNERS).
# YouTube keeps only the middle 1546x423 on every device, and a phone shows that about 390px wide.
BANNERS = dict(kit.BANNERS, **{"youtube-banner-2560x1440": (2560, 1440, (507, 508, 2053, 931), 640)})

# name: (group, width, height) in px; a print piece is (group, width, height) in inches, trimmed.
PIECES = {
    "avatar-1080x1080": ("social", 1080, 1080),
    **{name: ("social", w, h) for name, (w, h, _, _) in BANNERS.items()},
    "reel-cover-1080x1920": ("social", 1080, 1920),
    **{f"highlight-{topic}-1080x1920": ("highlights", 1080, 1920) for topic in mk.ICONS},
    **{f"{name}-1080x1350": ("templates", 1080, 1350) for name in TEMPLATE_ICON},
    **{f"link-card-{who}-1200x630": ("web", 1200, 630) for who in ("barns", "owners", "providers")},
    "pattern-tile-800x800": ("web", 800, 800),
    "pattern-sheet-2400x2400": ("web", 2400, 2400),
    "loader-240x80": ("web", 240, 80),
    "stead-canter-card-1080x1080": ("stead", 1080, 1080),
    "stead-jump-card-1080x1080": ("stead", 1080, 1080),
    "stead-wave-card-1080x1350": ("stead", 1080, 1350),
}
PRINT = {
    "envelope-no10-9.5x4.125in": (9.5, 4.125),
    "compliment-slip-8.25x3.9in": (8.25, 3.9),
    "note-card-front-5x7in": (5, 7),
    "name-badge-4x3in": (4, 3),
    "stall-plate-10x4in": (10, 4),
}
TRANSPARENT = {"loader-240x80"}


def slug(name):
    return name.rsplit("-", 1)[0]


def mono(sc):
    """The scheme's logo with a one-colour horse, as on the kit's banners: it holds 3:1 from 20px."""
    return dict(sc["logo"], circuits=sc["logo"]["outline"], circuits_opacity=1)


def loader(sc):
    """The sync line with one light travelling from ring to ring, for a web page that is loading.
    CSS only; it stands still for people who ask their device for reduced motion."""
    line, dot = sc["line"], sc["text"]
    W, H = 240, 80
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" role="img" '
            f'aria-label="Loading"><title>Loading</title><style>'
            '.light{animation:run 1.6s cubic-bezier(.45,0,.55,1) infinite alternate}'
            '@keyframes run{from{transform:translateX(0)}to{transform:translateX(176px)}}'
            '@media (prefers-reduced-motion:reduce){.light{animation:none;transform:translateX(88px)}}'
            f'</style><g fill="none" stroke="{line}" stroke-width="5"><circle cx="32" cy="40" r="14"/>'
            f'<circle cx="208" cy="40" r="14"/><path d="M46 40H194"/></g>'
            f'<circle class="light" cx="32" cy="40" r="8" fill="{dot}"/></svg>\n')


class SchemeKit(be.Elements):
    def __init__(self, scheme):
        super().__init__(scheme)
        self.k, self.t = self.a.k, self.a.t
        self.mono = mono(self.sc)
        self.logos: list[str] = []
        self.sprites: list = []

    # ------------------------------------------------------------------ helpers

    def piece(self, kind, rect):
        body, box = super().piece(kind, rect)
        self.logos.append(body)
        return body, box

    def lit(self, name, kind, rect, W, H):
        markup, box, light = super().lit(name, kind, rect, W, H)
        self.logos.append(markup)
        return markup, box, light

    def para(self, face, words, size, x, top, width, colour, leading=1.14):
        body, bottom, _ = self.t.para(face, words, size, x, top, width, colour, leading)
        return body, bottom

    def icon(self, topic, cx, cy, size, colour, weight=1.5):
        k = size / 24
        shapes = "".join(f"<{tag} " + " ".join(f'{a}="{v}"' for a, v in attrs.items()) + "/>"
                         for tag, attrs in mk.ICONS[topic])
        return (f'<g transform="translate({cx - size / 2:.2f} {cy - size / 2:.2f}) scale({k:.4f})" fill="none" '
                f'stroke="{colour}" stroke-width="{weight}" stroke-linecap="round" stroke-linejoin="round">{shapes}</g>')

    def node_ring(self, cx, cy, r, stroke, at=(-45, 135)):
        """A ring broken by two small connector rings, like the ends of the logo's circuit lines."""
        node = 2.6 * stroke
        gap = math.degrees(2 * math.asin(node / (2 * r)))
        out = f'<g fill="none" stroke="{self.sc["line"]}" stroke-width="{stroke:.2f}">'
        for a, b in ((at[0], at[1]), (at[1], at[0] + 360)):
            p0, p1 = (math.radians(a + gap), math.radians(b - gap))
            large = 1 if (b - a - 2 * gap) > 180 else 0
            out += (f'<path d="M{cx + r * math.cos(p0):.2f} {cy + r * math.sin(p0):.2f} A{r:.2f} {r:.2f} 0 {large} 1 '
                    f'{cx + r * math.cos(p1):.2f} {cy + r * math.sin(p1):.2f}"/>')
        for a in at:
            q = math.radians(a)
            out += f'<circle cx="{cx + r * math.cos(q):.2f}" cy="{cy + r * math.sin(q):.2f}" r="{node:.2f}"/>'
        return out + "</g>"

    # ------------------------------------------------------------------ social

    def avatar(self, W, H):
        # The corners of the horse's box reach at most 46% of the side from the centre, inside
        # the apps' circular crop.
        width = 0.7 * W
        height = width * self.k.vb[3] / self.k.vb[2]
        if math.hypot(width / 2, height / 2) > 0.46 * W:
            raise ValueError("avatar: the horse reaches the circular crop")
        return self.piece("mark", ((W - width) / 2, (H - height) / 2, (W + width) / 2, (H + height) / 2))[0], None

    def banner(self, name, W, H):
        _, _, safe, shown = BANNERS[name]
        markup, *_ = self.k.banner_logo(self.mono, W, H, safe, shown, kit.MIN_HORSE["email"])
        self.logos.append(markup)
        return markup, None

    def reel_cover(self, W, H):
        """The cover of a Reel, TikTok or Short: the title goes in the blank middle. A profile grid
        shows the middle 1080x1440, so the logo and the line sit inside it."""
        top = (H - 1440) / 2
        body, box = self.piece("lockup-horizontal", (W * 0.22, top + 70, W * 0.78, top + 220))
        body += self.line(90, W - 90, box[3] + 70, 4.0)
        body += self.line(90, W - 90, H - top - 190, 4.0)
        body += self.url(W / 2, H - top - 100, 38)
        return body, None

    def highlight(self, topic, W, H):
        size = 0.3 * W
        return (self.icon(topic, W / 2, H / 2, size, self.sc["text"])
                + self.node_ring(W / 2, H / 2, 0.335 * W, 7.0)), None

    # ------------------------------------------------------------------ templates and web

    def template(self, name, W, H):
        """A post with its fixed label; the headline and words go in the blank middle."""
        M = 84
        body = self.node_ring(M + 62, M + 70, 58, 3.6)
        body += self.icon(TEMPLATE_ICON[name], M + 62, M + 70, 56, self.sc["text"], 1.6)
        size = 54
        cap = self.k.wordmark.cap * size / self.k.wordmark.upem
        body += self.a.text(self.k.wordmark, COPY[name], size, M + 160, M + 70 + cap / 2, self.sc["text"], "start")
        body += self.line(M, W - M, M + 190, 4.0)
        lock, box = self.piece("lockup-horizontal", (M, H - 176, M + 400, H - M))
        body += lock + self.line(M, W - M, H - 236, 4.0)
        body += self.url(W - M, (box[1] + box[3]) / 2 + 12, 34, "end")
        return body, None

    def link_card_for(self, name, W, H):
        M = 72
        art, box, light = self.lit("web-card", "mark", (W * 0.6, H * 0.16, W - 56, H * 0.84), W, H)
        head, bottom = self.para(self.k.wordmark, COPY[name], 62, M, 0, W * 0.6 - M - 44, self.sc["text"])
        foot = H - 134
        y = M + (foot - 40 - M - bottom) / 2
        if bottom > foot - 40 - M:
            raise ValueError(f"{name}: the headline does not fit")
        word, _ = self.k.place("wordmark", self.sc["word"], (M, H - 92, M + 230, H - 44), minimum=False)
        body = art + f'<g transform="translate(0 {y:.1f})">{head}</g>' + self.line(M, W * 0.55, foot, 3.0) + word
        body += self.url(W * 0.55, H - 62, 27, "end")
        return body, light

    def pattern(self, W, H):
        """Horses and sync lines in an offset grid on one flat colour. The tile repeats without a seam."""
        cell, colour = 400, self.sc["line"]
        body = ""
        for r in range(H // cell):
            for c in range(W // cell):
                cx, cy = (c + 0.5) * cell, (r + 0.5) * cell
                if (r + c) % 2 == 0:
                    body += self.m_mark(cx, cy, 210)
                else:
                    body += self.a.sync_line(cx - 85, cx + 85, cy, colour, 4.0)
        return body, None

    def m_mark(self, cx, cy, width):
        height = width * self.k.vb[3] / self.k.vb[2]
        paths, _ = logo.mark_paths(self.mono, cx - width / 2, cy - height / 2, height, self.k.vb, self.k.layers)
        return logo.path_markup(paths)

    # ------------------------------------------------------------------ Stead

    def stead(self, kind, W, H):
        """Stead on the sync line. The art is the founder's, uncut and uncoloured."""
        portrait = H > W
        ground = H * (0.6 if portrait else 0.62)
        index = {"canter": 3, "jump": 2, "wave": ba.WAVE_REACH}[kind]
        pose = self.a.pose(kind, index, {"canter": 470, "jump": 430, "wave": 620}[kind])
        lift = 95 if kind == "jump" else 0
        self.sprites.append((pose, W / 2, ground - 8 - lift, kind))
        body = self.line(W * 0.12, W * 0.88, ground, 5.0)
        word, _ = self.k.place("lockup-horizontal", self.sc["logo"], (W * 0.26, ground + 80, W * 0.74, ground + 200))
        self.logos.append(word)
        body += word + self.tagline(W / 2, ground + 268, 38) + self.url(W / 2, ground + 336, 32)
        return body, None

    # ------------------------------------------------------------------ print (inches)

    def writing_face(self, x0, w, h):
        """White from x0 to the bled right edge: the post office and a pen both need a light face."""
        B = BLEED_IN * DPI
        return f'<rect x="{x0:.1f}" y="{-B:.1f}" width="{w + B - x0:.1f}" height="{h + 2 * B:.1f}" fill="{logo.WHITE}"/>'

    def envelope(self, w, h, D):
        strip = 2.7 * D
        lock, box = self.piece("lockup-horizontal", (0.3 * D, 0.36 * D, strip - 0.3 * D, 0.86 * D))
        body = self.writing_face(strip, w, h) + lock
        body += self.a.text(self.k.body, COPY["envelope"], 0.13 * D, box[0], box[3] + 0.3 * D, self.sc["text"], "start")
        return body + self.line(0.3 * D, strip - 0.3 * D, h - 0.4 * D, 0.012 * D)

    def compliment_slip(self, w, h, D):
        strip = 2.7 * D
        lock, box = self.piece("lockup-stacked", (0.35 * D, 0.5 * D, strip - 0.35 * D, h - 1.1 * D))
        body = self.writing_face(strip, w, h) + lock
        body += self.line(0.5 * D, strip - 0.5 * D, h - 0.8 * D, 0.012 * D)
        return body + self.url(strip / 2, h - 0.45 * D, 0.14 * D)

    def note_card_front(self, w, h, D):
        lock, box = self.piece("lockup-stacked", (w * 0.15, h * 0.24, w * 0.85, h * 0.7))
        return lock + self.line(w * 0.24, w * 0.76, box[3] + 0.45 * D, 0.014 * D)

    def name_badge(self, w, h, D):
        # Blank panel for a printed label or handwriting
        lock, _ = self.piece("lockup-horizontal", (0.5 * D, 0.28 * D, w - 0.5 * D, 0.82 * D))
        return lock + self.panel(0.3 * D, 1.05 * D, w - 0.3 * D, h - 0.3 * D, 0.1 * D)

    def stall_plate(self, w, h, D):
        mark, box = self.piece("mark", (0.4 * D, 0.5 * D, 2.9 * D, h - 1.0 * D))
        body = mark + self.url(1.65 * D, h - 0.42 * D, 0.17 * D)
        return body + self.panel(3.2 * D, 0.4 * D, w - 0.4 * D, h - 0.4 * D, 0.12 * D)

    def panel(self, x0, y0, x1, y1, r):
        """A Frost White area to write on, outlined in the scheme's line colour."""
        return (f'<rect x="{x0:.1f}" y="{y0:.1f}" width="{x1 - x0:.1f}" height="{y1 - y0:.1f}" rx="{r:.1f}" '
                f'fill="{logo.FROST}" stroke="{self.sc["line"]}" stroke-width="{r * 0.12:.1f}"/>')

    # ------------------------------------------------------------------ building

    def flat(self, W, H, body):
        return logo.svg_doc([], (0, 0, W, H), background=self.sc["panel"], width=W, height=H, extra=body)

    def draw(self, name):
        """(svg, image, logo-only gate svg or None) of a screen piece."""
        self.logos, self.sprites = [], []
        _, W, H = PIECES[name]
        base = slug(name)
        if name == "loader-240x80":
            svg = loader(self.sc)
            return svg, self.a.render(svg), None
        if base.startswith("pattern-"):
            svg = self.flat(W, H, self.pattern(W, H)[0])
            one = self.flat(400, 400, self.m_mark(200, 200, 210))
            return svg, self.a.render(svg).convert("RGB"), one
        if name in BANNERS:
            body, light = self.banner(name, W, H)
        elif base.startswith("highlight-"):
            body, light = self.highlight(base.split("-", 1)[1], W, H)
        elif base in TEMPLATE_ICON:
            body, light = self.template(base, W, H)
        elif base.startswith("link-card-"):
            body, light = self.link_card_for(base, W, H)
        elif base.startswith("stead-"):
            body, light = self.stead(base.split("-")[1], W, H)
        else:
            body, light = getattr(self, base.replace("-", "_"))(W, H)
        svg = self.a.doc(W, H, body)
        img = self.a.render(svg)
        if light is not None:
            img = ba.light_up(img, light, min(W, H) / 1080, self.sc["light"])
        for pose, x, ground, _ in self.sprites:
            ba.composite(img, pose.image, round(x - pose.image.width / 2), round(ground - pose.ay))
        gate = self.a.doc(W, H, "".join(self.logos)) if self.logos else None
        return svg, img.convert("RGB"), gate

    def draw_print(self, name):
        """(svg at its physical size with bleed, image, gate svg) of a print piece."""
        self.logos = []
        w_in, h_in = PRINT[name]
        w, h, B = round(w_in * DPI), round(h_in * DPI), BLEED_IN * DPI
        W, H = round(w + 2 * B), round(h + 2 * B)
        fn = getattr(self, slug(name).replace("-no10", "").replace("-", "_"))
        body = f'<g transform="translate({B} {B})">{fn(w, h, DPI)}</g>'
        svg = self.a.doc(W, H, body)
        gate = self.a.doc(W, H, f'<g transform="translate({B} {B})">{"".join(self.logos)}</g>')
        return svg, self.a.render(svg).convert("RGB"), gate


def checks(scheme, check):
    """Text 4.5:1 and lines 3:1 on both ends of the ground, and on the pattern's flat colour.
    `check` is Kit.check_text (colour, ground, where, minimum), which refuses a pair under it."""
    sc, ends = ba.SCHEMES[scheme], ba.scheme_fill(scheme)[2]
    for ground in ends:
        for colour in (sc["text"], sc["url"]):
            check(colour, ground, f"kit text ({scheme})", 4.5)
        for colour in (sc["line"], sc["word"]["equine"], sc["word"]["sync"], mono(sc)["outline"]):
            check(colour, ground, f"kit marks ({scheme})", 3.0)
    for colour in (sc["line"], mono(sc)["outline"]):
        check(colour, sc["panel"], f"pattern ({scheme})", 3.0)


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
    show = ("avatar-1080x1080", "facebook-cover-1640x624", "template-tip-1080x1350", "link-card-barns-1200x630",
            "pattern-tile-800x800", "stead-canter-card-1080x1080")
    every, manifest, count = [], [], 0
    for scheme in schemes:
        e = SchemeKit(scheme)
        checks(scheme, e.k.check_text)
        cells = []
        for name in [*PIECES, *PRINT]:
            is_print = name in PRINT
            group = "print" if is_print else PIECES[name][0]
            svg, img, gate = e.draw_print(name) if is_print else e.draw(name)
            path = out / scheme / group / f"{name}.png"
            path.parent.mkdir(parents=True, exist_ok=True)
            img.save(path, optimize=True, **({"dpi": (DPI, DPI)} if is_print else {}))
            if is_print:
                w_in, h_in = (v + 2 * BLEED_IN for v in PRINT[name])
                svg = svg.replace(f'width="{img.width}" height="{img.height}"', f'width="{w_in:g}in" height="{h_in:g}in"', 1)
                img.save(path.with_suffix(".pdf"), "PDF", resolution=float(DPI),
                         title=f"EquineSync {name} (proof before order)")
            if not name.startswith("stead-"):  # Stead is a picture, so an SVG of the card would lack it
                path.with_suffix(".svg").write_text(svg)
            if gate:
                rel = f"gate/{scheme}/{name}.svg"
                (out / rel).parent.mkdir(parents=True, exist_ok=True)
                (out / rel).write_text(gate)
                grounds = (e.sc["panel"],) if name.startswith("pattern-") else e.a.ends
                manifest += [{"file": rel, "background": c} for c in grounds]
            if name in TRANSPARENT:
                from PIL import Image
                ground = Image.new("RGBA", img.size, e.sc["panel"])
                ground.alpha_composite(img.convert("RGBA"))
                img = ground.convert("RGB")
            cells.append((name, img))
            count += 1
            print(f"built {scheme}/{name}", flush=True)
        be.sheet(cells, f"EquineSync brand elements, set 2: {scheme} scheme", 300).save(
            out / f"overview-{scheme}.png", optimize=True)
        every += [(f"{scheme}: {n}", img) for n, img in cells if n in show]
    be.sheet(every, "EquineSync brand elements, set 2: every scheme", 260).save(out / "overview-all-schemes.png", optimize=True)
    (out / "contrast.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"wrote {count} elements under {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
