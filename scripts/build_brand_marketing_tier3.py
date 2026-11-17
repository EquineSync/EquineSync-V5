#!/usr/bin/env python3
"""Build EquineSync's tier 3 marketing pieces from the logo master, the tokens and the copy the
lead approved in docs/brand/marketing/copy/tier-3-copy.md (every string drawn here appears there
word for word; scripts/tests/test_brand_marketing_tier3.py checks it).

Every piece is laid out in inches at its own print resolution (`dpi`), and its SVG master declares
its physical size. Writes, under docs/brand/marketing/tier3/ (the SVG masters, one overview sheet
per kind, contrast.json):

  stand/      pull-up banner (33x80 in), table cover front panel (72x29 in), backdrop (96x96 in)
  rail/       arena rail banners (3x6 ft, 3x8 ft) and a sponsored-class banner (3x8 ft)
  ads/        magazine and programme ads: full page (with bleed), half and quarter page
  stickers/   laptop sticker (3 in round), booth sticker (4x4 in), window decals (one-colour vinyl)
  apparel/    art for printed clothing: left chest, back yoke, cap front
  animation/  the logo animation's end card

With --out-dir (outside the repository), it also writes every piece as PNG and PDF at its print
resolution, and the 2.5 s logo animation as MP4 and GIF (1080x1080, 30 fps).

**Proof before order:** the print colours are a draft (docs/brand/marketing/print/), so no piece
here is ordered until a printed, stitched or vinyl sample is approved by the founder. Embroidery
waits on a proposal for a simplified horse; the apparel art here is for printing.

  python scripts/build_brand_marketing_tier3.py build --out-dir /Volumes/EquineSync/Evidence/2026-11-17-brand-tier3
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_brand_kit as kit  # noqa: E402
import build_brand_logo_set as logo  # noqa: E402
import build_brand_marketing as mk  # noqa: E402
import build_brand_marketing_tier2 as t2  # noqa: E402

ROOT = logo.ROOT
OUT = logo.DOCS / "marketing" / "tier3"
URL = t2.URL
TAGLINE = t2.TAGLINE
QR = t2.QR
INK, MUTED, LAVENDER = t2.INK, t2.MUTED, t2.LAVENDER
BLEED_IN = 0.125

# Every string drawn, word for word from the approved copy.
COPY = {
    "pullup": {
        "headline": "Everyone who cares for your horse, on the same page.",
        "lines": [
            "One shared record for owners, barns, trainers, vets and farriers",
            "Works in the barn aisle, even with no signal",
            "The horse's care history goes with it when it moves barns or changes hands",
        ],
    },
    "sponsored": "[Class name] sponsored by EquineSync",
    "ads": {
        "full": {
            "headline": "Everyone who cares for your horse, on the same page.",
            "subhead": "One shared record of what was planned, what was done and what changed, so nobody is "
                       "left guessing.",
            "lines": [
                "Owner updates drawn from the same entry the barn recorded",
                "Works in the barn aisle, even with no signal",
                "The horse's care history goes with it when it moves barns or changes hands",
            ],
            "cta": "See it at www.equine-sync.com",
        },
        "half": {
            "headline": "One record for the whole barn.",
            "line": "Owners, barns, trainers, vets and farriers work from one shared record of what was planned, "
                    "what was done and what changed.",
            "cta": "See it at www.equine-sync.com",
        },
        "quarter": {"headline": "Written once in the barn.", "cta": "www.equine-sync.com"},
    },
}
# Drawn outside COPY: also checked against the approved copy by the tests.
ALSO_DRAWN = (TAGLINE, URL, "EquineSync", QR)


class Tier3:
    def __init__(self, out_dir: Path | None):
        self.t = t2.Tier2(None)  # tier 2's text, button, placeholder and band helpers
        self.m, self.k, self.vb = self.t.m, self.t.k, self.t.vb
        self.out_dir = out_dir
        self.written: list[str] = []
        self.manifest: list[dict] = []
        self.sheets: dict[str, list] = {}

    # ------------------------------------------------------------------ files

    def save(self, rel, svg, w_in, h_in, dpi, *, gate_on=(), pdf=True, transparent=False, screen=False):
        """The SVG master with its root in inches (a screen piece keeps its pixels); with out_dir,
        a PNG and (for print) a PDF at dpi."""
        W, H = round(w_in * dpi), round(h_in * dpi)
        pixels = f'width="{W}" height="{H}"'
        if svg.count(pixels) != 1:
            raise ValueError(f"{rel}: expected one {pixels} on the root")
        master = svg if screen else svg.replace(pixels, f'width="{w_in:g}in" height="{h_in:g}in"', 1)
        path = OUT / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(master)
        self.written.append(str(path.relative_to(ROOT) if path.is_relative_to(ROOT) else path))
        for colour in gate_on:
            self.manifest.append({"file": rel, "background": colour})
        if self.out_dir:
            png = self.out_dir / Path(rel).with_suffix(".png")
            png.parent.mkdir(parents=True, exist_ok=True)
            image = logo.render(svg)
            if image.size != (W, H):
                raise ValueError(f"{rel}: rendered {image.size}, expected {(W, H)}")
            image = image if transparent else image.convert("RGB")
            image.save(png, optimize=True, dpi=(dpi, dpi))
            if pdf:
                image.convert("RGB").save(png.with_suffix(".pdf"), "PDF", resolution=float(dpi),
                                          title=f"EquineSync {Path(rel).stem} (proof before order)",
                                          creationDate=kit.SHEET_DATE, modDate=kit.SHEET_DATE)

    def gate_copy(self, name, W, H, fill, defs, art, ends):
        """A logo-only copy, on the background the logo sits on, for a piece the gate cannot judge whole."""
        svg = logo.svg_doc([], (0, 0, W, H), background=fill, width=W, height=round(H), extra=defs + art)
        path = OUT / f"gate/{name}.svg"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(svg)
        self.written.append(str(path.relative_to(ROOT)))
        for colour in ends:
            self.manifest.append({"file": f"gate/{name}.svg", "background": colour})

    def padded_gate_copy(self, name, W, H, art, behind):
        """A gate copy of tight-cropped art (clothing), with a margin so no ink meets the canvas edge."""
        p = 0.1 * max(W, H)
        self.gate_copy(name, W + 2 * p, H + 2 * p, behind, "", f'<g transform="translate({p:.1f} {p:.1f})">{art}</g>',
                       (behind,))

    def doc(self, W, H, fill, defs, body):
        return logo.svg_doc([], (0, 0, W, H), background=fill, width=W, height=H, extra=defs + body)

    def sheet(self, kind, label, svg):
        self.sheets.setdefault(kind, []).append((label, svg))

    # ------------------------------------------------------------------ stand

    def pull_up(self):
        """33x80 in, bleed 0.125 in, 150 dpi. Its bottom 6 in go into the stand's base: kept clear."""
        dpi, (w_in, h_in) = 150, (33 + 2 * BLEED_IN, 80 + 2 * BLEED_IN)
        W, H, D, B = round(w_in * dpi), round(h_in * dpi), dpi, BLEED_IN * dpi
        fill, defs, ends = mk.fill_of("midnightIce")
        c = COPY["pullup"]
        M = B + 2.5 * D
        head, bottom, _ = self.t.para(self.k.wordmark, c["headline"], 3.0 * D, M, B + 5 * D, W - 2 * M, logo.FROST,
                                      1.1)
        rule, _ = self.m.rule(M + 6 * D, bottom + 2.2 * D, 12 * D, logo.ICE, 1, 0.1 * D)  # the sync line
        body, y = head + rule, bottom + 6.5 * D
        for line in c["lines"]:
            size = 1.5 * D
            body += self.t.ring_bullet(M + 0.45 * D, y + size * 0.36, 0.3 * D, logo.ICE)
            text, bottom, _ = self.t.para(self.k.body, line, size, M + 2.0 * D, y, W - 2 * M - 2.0 * D, logo.FROST, 1.3)
            body += text
            y = bottom + 2.2 * D
        base = H - B - 6 * D  # the stand's base starts here
        q = 6 * D
        body += self.t.qr_box(W - M - q, base - 1.5 * D - q, q, logo.ICE, 0.4 * D)
        lock, box = self.m.put("lockup-stacked", "ice-on-dark", 8.5 * D, M + 0.2 * D, base - 1.5 * D, 0, 1, shown=1)
        paths, ubox = self.k.text(self.k.label, URL, 1.1 * D, M, box[1] - 1.4 * D, logo.FROST)
        if y > ubox[1] - 2 * D:
            raise ValueError("pull-up: the lines run into the foot")
        body += lock + logo.path_markup(paths)
        for colour in (logo.FROST, logo.ICE):
            self.t.check(colour, ends, "pull-up")
        svg = self.doc(W, H, fill, defs, body)
        self.save("stand/pull-up-33x80in.svg", svg, w_in, h_in, dpi, gate_on=ends)
        self.sheet("stand", "pull-up banner, 33x80 in", svg)

    def table_cover(self):
        dpi, (w_in, h_in) = 100, (72 + 2 * BLEED_IN, 29 + 2 * BLEED_IN)
        W, H, D = round(w_in * dpi), round(h_in * dpi), dpi
        fill, defs, ends = mk.fill_of("sidebar")
        lock, box = self.m.put("lockup-horizontal", "on-dark", 4.2 * D, W / 2, H * 0.42, 0.5, 0.5, shown=1)
        paths, tbox = self.k.text(self.k.tagline, TAGLINE, 1.5 * D, W / 2, box[3] + 3.0 * D, logo.SILVER, "middle")
        upaths, _ = self.k.text(self.k.label, URL, 1.1 * D, W / 2, H - 2.6 * D, LAVENDER, "middle")
        self.t.check(logo.SILVER, ends, "table cover tagline")
        self.t.check(LAVENDER, ends, "table cover address")
        svg = self.doc(W, H, fill, defs, lock + logo.path_markup(paths) + logo.path_markup(upaths))
        self.save("stand/table-cover-front-72x29in.svg", svg, w_in, h_in, dpi, gate_on=ends)
        self.sheet("stand", "table cover front, 72x29 in", svg)

    def backdrop(self):
        """96x96 in step-and-repeat: the mark and the wordmark in an offset grid, 100 dpi."""
        dpi, (w_in, h_in) = 100, (96 + 2 * BLEED_IN, 96 + 2 * BLEED_IN)
        W, H, D = round(w_in * dpi), round(h_in * dpi), dpi
        cell = 16 * D
        body = ""
        rows = int(H // cell) + 1
        for r in range(rows):
            offset = cell / 2 if r % 2 else 0
            for i in range(-1, int(W // cell) + 2):
                cx, cy = i * cell + offset + cell / 2, r * cell + cell / 2
                if (i + r) % 2:
                    g, b = self.m.put("mark", "on-dark", 4.2 * D, cx, cy, 0.5, 0.5, shown=1)
                else:
                    g, b = self.m.put("wordmark", "on-dark", 3.0 * D, cx, cy, 0.5, 0.5, shown=1)
                if b[2] < 0 or b[0] > W or b[3] < 0 or b[1] > H:
                    continue
                body += g
        svg = logo.svg_doc([], (0, 0, W, H), background=logo.NAVY, width=W, height=H, extra=body)
        # Gated through a copy without the pieces cut by the edge (the gate refuses ink at the canvas edge).
        self.save("stand/backdrop-96x96in.svg", svg, w_in, h_in, dpi)
        inner, _ = self.m.put("mark", "on-dark", 4.2 * D, W / 2, H / 2, 0.5, 0.5, shown=1)
        word, _ = self.m.put("wordmark", "on-dark", 3.0 * D, W / 2, H / 2 + cell, 0.5, 0.5, shown=1)
        self.gate_copy("backdrop", W, H, logo.NAVY, "", inner + word, (logo.NAVY,))
        self.sheet("stand", "backdrop, 96x96 in", svg)

    # ------------------------------------------------------------------ rail banners

    def rail(self):
        fill, defs, ends = mk.fill_of("sidebar")
        for name, w_ft in (("rail-banner-3x6ft", 6), ("rail-banner-3x8ft", 8)):
            dpi, (w_in, h_in) = 100, (w_ft * 12 + 2 * BLEED_IN, 36 + 2 * BLEED_IN)
            W, H, D = round(w_in * dpi), round(h_in * dpi), dpi
            lock, box = self.m.put("lockup-horizontal", "on-dark", 7.5 * D, W / 2, H * 0.4, 0.5, 0.5, shown=1)
            paths, _ = self.k.text(self.k.tagline, TAGLINE, 2.2 * D, W / 2, box[3] + 4.0 * D, logo.SILVER, "middle")
            upaths, _ = self.k.text(self.k.label, URL, 1.5 * D, W - 2.5 * D, H - 2.5 * D, LAVENDER, "end")
            for colour in (logo.SILVER, LAVENDER):
                self.t.check(colour, ends, name)
            svg = self.doc(W, H, fill, defs, lock + logo.path_markup(paths) + logo.path_markup(upaths))
            self.save(f"rail/{name}.svg", svg, w_in, h_in, dpi, gate_on=ends)
            self.sheet("rail", f"rail banner, {name.split('-')[-1]}", svg)
        # sponsored class, 3x8 ft
        dpi, (w_in, h_in) = 100, (96 + 2 * BLEED_IN, 36 + 2 * BLEED_IN)
        W, H, D = round(w_in * dpi), round(h_in * dpi), dpi
        cls, rest = COPY["sponsored"].split(" sponsored by ")
        p1, b1 = self.k.text(self.k.wordmark, cls, 5.0 * D, W / 2, H * 0.36, logo.FROST, "middle")
        p2, b2 = self.k.text(self.k.tagline, f"sponsored by {rest}", 2.0 * D, W / 2, b1[3] + 3.6 * D, LAVENDER, "middle")
        lock, box = self.m.put("lockup-horizontal", "on-dark", 4.0 * D, W / 2, H - 4.5 * D, 0.5, 1, shown=1)
        upaths, _ = self.k.text(self.k.label, URL, 1.3 * D, W - 2.5 * D, H - 2.5 * D, LAVENDER, "end")
        for colour in (logo.FROST, LAVENDER):
            self.t.check(colour, ends, "sponsored-class banner")
        svg = self.doc(W, H, fill, defs, logo.path_markup(p1 + p2) + lock + logo.path_markup(upaths))
        self.save("rail/sponsored-class-3x8ft.svg", svg, w_in, h_in, dpi, gate_on=ends)
        self.sheet("rail", "sponsored-class banner, 3x8 ft", svg)

    # ------------------------------------------------------------------ magazine and programme ads

    def ads(self):
        D = 300
        a = COPY["ads"]
        # full page: 8.5x11 trimmed, bleed, a navy band with the headline, a white body
        f = a["full"]
        w, h, B = round(8.5 * D), round(11 * D), BLEED_IN * D
        M = 0.6 * D
        head, bottom, _ = self.t.para(self.k.wordmark, f["headline"], 0.46 * D, M, 0.9 * D, w - 2 * M, logo.FROST, 1.12)
        sub, bottom, _ = self.t.para(self.k.body, f["subhead"], 0.2 * D, M, bottom + 0.3 * D, w - 2 * M, LAVENDER, 1.4)
        top_h = bottom + 0.5 * D
        band, band_ends, band_defs = self.t.band(w + 2 * B, top_h + B)
        body, y = head + sub, top_h + 0.9 * D
        rule, _ = self.m.rule(M + 1.1 * D, y, 2.2 * D, logo.DEEP_ICE, 1, 0.02 * D)  # the sync line
        body += rule
        y += 0.7 * D
        for line in f["lines"]:
            size = 0.28 * D
            body += self.t.ring_bullet(M + 0.09 * D, y + size * 0.36, 0.06 * D, logo.DEEP_ICE)
            text, bottom, _ = self.t.para(self.k.body, line, size, M + 0.5 * D, y, w - 2 * M - 0.5 * D, INK, 1.35)
            body += text
            y = bottom + 0.35 * D
        cta, cbox = self.t.pill(M, y + 0.45 * D, f["cta"], 0.22 * D, logo.NAVY, logo.FROST)
        body += cta
        foot = h - 1.8 * D
        if cbox[3] > foot - 0.2 * D:
            raise ValueError("full-page ad: the content runs into the footer")
        lock, _ = self.m.put("lockup-horizontal", "on-light", 0.42 * D, M, foot + 0.35 * D, 0, 0, shown=1)
        tag, _ = self.k.text(self.k.tagline, TAGLINE, 0.15 * D, M, foot + 1.15 * D, MUTED)
        q = 1.1 * D
        body += lock + logo.path_markup(tag) + self.t.qr_box(w - M - q, foot + 0.2 * D, q, MUTED, 0.075 * D)
        for colour in (logo.FROST, LAVENDER):
            self.t.check(colour, band_ends, "full-page ad band")
        for colour in (INK, MUTED, logo.DEEP_ICE):
            self.t.check(colour, (logo.WHITE,), "full-page ad body")
        self.t.check(logo.FROST, (logo.NAVY,), "full-page ad button")
        svg = self.t.print_page(w, h, band, body)
        W, H = w + 2 * B, h + 2 * B
        self.save("ads/full-page-8.5x11in.svg", svg, W / D, H / D, D)
        self.gate_copy("ad-full-page-footer", W, H, logo.WHITE, "", f'<g transform="translate({B} {B})">{lock}</g>',
                       (logo.WHITE,))
        self.sheet("ads", "full page, 8.5x11 in", svg)
        # half page (horizontal, 7.5x4.875 in) and quarter page (3.625x4.875 in), no bleed
        fill, defs, ends = mk.fill_of("sidebar")
        hf = a["half"]
        w_in, h_in = 7.5, 4.875
        W, H, M = round(w_in * D), round(h_in * D), 0.4 * D
        head, bottom, _ = self.t.para(self.k.wordmark, hf["headline"], 0.42 * D, M, M + 0.1 * D, W * 0.62 - M,
                                      logo.FROST, 1.1)
        line, bottom, _ = self.t.para(self.k.body, hf["line"], 0.16 * D, M, bottom + 0.2 * D, W * 0.62 - M, LAVENDER, 1.4)
        cta, cbox = self.t.pill(M, bottom + 0.25 * D, hf["cta"], 0.14 * D, logo.LILAC, INK)
        lock, box = self.m.put("lockup-stacked", "on-dark", 0.95 * D, W - M - 0.9 * D, M + 0.1 * D, 0.5, 0, shown=1)
        q = 0.95 * D
        qr = self.t.qr_box(W - M - 0.9 * D - q / 2, H - M - q, q, LAVENDER, 0.065 * D)
        if cbox[3] > H - M or box[3] > H - M - q - 0.1 * D:
            raise ValueError("half-page ad: the layout overflows")
        for colour in (logo.FROST, LAVENDER):
            self.t.check(colour, ends, "half-page ad")
        self.t.check(INK, (logo.LILAC,), "half-page ad button")
        svg = self.doc(W, H, fill, defs, head + line + cta + lock + qr)
        self.save("ads/half-page-7.5x4.875in.svg", svg, w_in, h_in, D)
        self.gate_copy("ad-half-page", W, H, fill, defs, lock, ends)
        self.sheet("ads", "half page, 7.5x4.875 in", svg)
        qf = a["quarter"]
        w_in, h_in = 3.625, 4.875
        W, H, M = round(w_in * D), round(h_in * D), 0.3 * D
        head, bottom, _ = self.t.para(self.k.wordmark, qf["headline"], 0.36 * D, M, M + 0.1 * D, W - 2 * M,
                                      logo.FROST, 1.1)
        upaths, ubox = self.k.text(self.k.label, qf["cta"], 0.14 * D, M, bottom + 0.35 * D, LAVENDER)
        lock, box = self.m.put("lockup-stacked", "on-dark", 1.0 * D, W / 2, H - M, 0.5, 1, shown=1)
        if ubox[3] > box[1] - 0.15 * D:
            raise ValueError("quarter-page ad: the address runs into the logo")
        for colour in (logo.FROST, LAVENDER):
            self.t.check(colour, ends, "quarter-page ad")
        svg = self.doc(W, H, fill, defs, head + logo.path_markup(upaths) + lock)
        self.save("ads/quarter-page-3.625x4.875in.svg", svg, w_in, h_in, D, gate_on=ends)
        self.sheet("ads", "quarter page, 3.625x4.875 in", svg)

    # ------------------------------------------------------------------ stickers and decals

    def stickers(self):
        D = 300
        # laptop sticker: 3 in round (cut line), 0.125 in bleed; the mark with "EquineSync" beneath
        w_in = 3 + 2 * BLEED_IN
        W = round(w_in * D)
        r = W / 2
        disc = f'<circle cx="{r}" cy="{r}" r="{r}" fill="{logo.NAVY}"/>'
        mark, box = self.m.put("mark", "on-dark", 1.05 * D, r, r - 0.05 * D, 0.5, 0.5, shown=1)
        word, _ = self.m.put("wordmark", "on-dark", 0.42 * D, r, box[3] + 0.32 * D, 0.5, 0.5, shown=1)
        svg = logo.svg_doc([], (0, 0, W, W), width=W, height=W, extra=disc + mark + word)
        self.save("stickers/laptop-sticker-3in-round.svg", svg, w_in, w_in, D, transparent=True)
        self.gate_copy("laptop-sticker", W, W, logo.NAVY, "", mark + word, (logo.NAVY,))
        self.sheet("stickers", "laptop sticker, 3 in round (cut at 3 in)", svg)
        # booth sticker: 4x4 in, the stacked lockup on Frost
        w_in = 4 + 2 * BLEED_IN
        W = round(w_in * D)
        fill, defs, ends = mk.fill_of("frost")
        lock, _ = self.m.put("lockup-stacked", "on-light", 1.45 * D, W / 2, W / 2, 0.5, 0.5, shown=1)
        svg = self.doc(W, W, fill, defs, lock)
        self.save("stickers/booth-sticker-4x4in.svg", svg, w_in, w_in, D, gate_on=ends)
        self.sheet("stickers", "booth sticker, 4x4 in", svg)
        # window decals: one-colour vinyl, 24x5 in, transparent; white for dark glass, Graphite for light
        w_in, h_in = 24, 5
        D = 100
        W, H = round(w_in * D), round(h_in * D)
        for name, version, colour, behind in (("white", logo.VERSIONS["mono-white"], logo.WHITE, logo.GRAPHITE),
                                              ("graphite", logo.VERSIONS["mono-dark"], logo.GRAPHITE, logo.WHITE)):
            vname = "mono-white" if name == "white" else "mono-dark"
            lock, box = self.m.put("lockup-horizontal", vname, 1.5 * D, 0.6 * D, H / 2, 0, 0.5, shown=1, version=version)
            paths, _ = self.k.text(self.k.label, URL, 0.75 * D, W - 0.6 * D, H / 2 + 0.27 * D, colour, "end")
            if self.k.text(self.k.label, URL, 0.75 * D, W - 0.6 * D, 0, colour, "end")[1][0] < box[2] + 0.8 * D:
                raise ValueError("window decal: the address runs into the logo")
            svg = logo.svg_doc([], (0, 0, W, H), width=W, height=H, extra=lock + logo.path_markup(paths))
            self.save(f"stickers/window-decal-{name}-24x5in.svg", svg, w_in, h_in, D, transparent=True)
            self.gate_copy(f"window-decal-{name}", W, H, behind, "", lock + logo.path_markup(paths), (behind,))
            self.sheet("stickers", f"window decal, {name} vinyl, 24x5 in (shown on {behind})",
                       logo.svg_doc([], (0, 0, W, H), background=behind, width=W, height=H,
                                    extra=lock + logo.path_markup(paths)))

    # ------------------------------------------------------------------ apparel art

    def apparel(self):
        """Print art, transparent, at 300 dpi. Embroidery waits on the simplified-horse proposal."""
        D = 300
        pieces = [
            ("left-chest-on-light", "lockup-horizontal", "on-light", 3.5, None, logo.WHITE),
            ("left-chest-on-dark", "lockup-horizontal", "on-dark", 3.5, None, logo.NAVY),
        ]
        for name, kind, vname, w_in, _, behind in pieces:
            paths, box, unit = self.k.piece(kind, mk.version_of(vname))
            h_in = w_in * (box[3] - box[1]) / (box[2] - box[0])
            W, H = round(w_in * D), round(h_in * D)
            g, _ = self.m.put(kind, vname, unit * W / (box[2] - box[0]), 0, 0, 0, 0, shown=1)
            svg = logo.svg_doc([], (0, 0, W, H), width=W, height=H, extra=g)
            self.save(f"apparel/{name}-{w_in:g}in.svg", svg, w_in, H / D, D, pdf=False, transparent=True)
            self.padded_gate_copy(f"apparel-{name}", W, H, g, behind)
            self.sheet("apparel", f"{name.replace('-', ' ')}, {w_in:g} in wide (shown on {behind})",
                       logo.svg_doc([], (0, 0, W, H), background=behind, width=W, height=H, extra=g))
        for name, colour, behind in (("back-yoke-ink", INK, logo.WHITE), ("back-yoke-frost", logo.FROST, logo.NAVY)):
            size = 0.55 * D
            tw = self.t.width(self.k.tagline, TAGLINE, size)
            W, H = round(tw + 0.1 * D), round(1.0 * size + 0.1 * D)
            baseline = H / 2 + self.k.tagline.cap * size / self.k.tagline.upem / 2
            paths, _ = self.k.text(self.k.tagline, TAGLINE, size, W / 2, baseline, colour, "middle")
            self.t.check(colour, (behind,), name)
            svg = logo.svg_doc([], (0, 0, W, H), width=W, height=H, extra=logo.path_markup(paths))
            self.save(f"apparel/{name}.svg", svg, W / D, H / D, D, pdf=False, transparent=True)
            self.sheet("apparel", f"{name.replace('-', ' ')}, {W / D:.1f} in wide (shown on {behind})",
                       logo.svg_doc([], (0, 0, W, H), background=behind, width=W, height=H, extra=logo.path_markup(paths)))
        for name, vname, behind in (("cap-front-wordmark-on-light", "on-light", logo.WHITE),
                                    ("cap-front-wordmark-on-dark", "on-dark", logo.NAVY)):
            paths, box, unit = self.k.piece("wordmark", mk.version_of(vname))
            w_in = 2.25
            h_in = w_in * (box[3] - box[1]) / (box[2] - box[0])
            W, H = round(w_in * D), round(h_in * D)
            g, _ = self.m.put("wordmark", vname, unit * W / (box[2] - box[0]), 0, 0, 0, 0, shown=1)
            svg = logo.svg_doc([], (0, 0, W, H), width=W, height=H, extra=g)
            self.save(f"apparel/{name}-{w_in:g}in.svg", svg, w_in, H / D, D, pdf=False, transparent=True)
            self.padded_gate_copy(f"apparel-{name}", W, H, g, behind)
            self.sheet("apparel", f"cap front, wordmark, {w_in:g} in (shown on {behind})",
                       logo.svg_doc([], (0, 0, W, H), background=behind, width=W, height=H, extra=g))

    # ------------------------------------------------------------------ logo animation

    def end_card(self, progress):
        """The 1080x1080 frame at progress 0..1 (2.5 s): the horse's outline wipes in (0-0.45), its
        circuits fade in (0.35-0.65), the wordmark and tagline (0.6-0.8), the address (0.75-0.9), hold."""
        W = 1080
        fill, defs, ends = mk.fill_of("midnightIce")
        paths, box, unit = self.k.piece("lockup-stacked", mk.version_of("ice-on-dark"))
        k, dx, dy = self.k.fit(box, (W * 0.2, W * 0.12, W * 0.8, W * 0.72))

        def ease(a, b):
            x = min(1, max(0, (progress - a) / (b - a)))
            return x * x * (3 - 2 * x)
        circuits, outline, words = paths[:1], paths[1:2], paths[2:]
        wipe = ease(0, 0.45)
        clip = (f'<defs><clipPath id="wipe"><rect x="0" y="0" width="{W * wipe:.1f}" height="{W}"/></clipPath></defs>')
        g = self.k.group
        body = clip + f'<g clip-path="url(#wipe)">{g(outline, k, dx, dy)}</g>'
        body += f'<g opacity="{ease(0.35, 0.65):.3f}">{g(circuits, k, dx, dy)}</g>'
        body += f'<g opacity="{ease(0.6, 0.8):.3f}">{g(words, k, dx, dy)}</g>'
        upaths, _ = self.k.text(self.k.label, URL, 34, W / 2, W * 0.86, logo.FROST, "middle")
        body += f'<g opacity="{ease(0.75, 0.9):.3f}">{logo.path_markup(upaths)}</g>'
        return logo.svg_doc([], (0, 0, W, W), background=fill, width=W, height=W, extra=defs + body), ends

    def animation(self):
        svg, ends = self.end_card(1.0)
        self.t.check(logo.FROST, ends, "animation address")
        self.save("animation/end-card-1080.svg", svg, 1080, 1080, 1, gate_on=ends, pdf=False, screen=True)
        self.sheet("animation", "logo animation, end card (2.5 s, 30 fps)", svg)
        if not self.out_dir:
            return
        import imageio.v3 as iio
        import numpy as np
        frames = [np.asarray(logo.render(self.end_card(i / 59)[0]).convert("RGB")) for i in range(60)]
        frames += [frames[-1]] * 15  # hold the end card for half a second
        out = self.out_dir / "animation"
        out.mkdir(parents=True, exist_ok=True)
        iio.imwrite(out / "logo-animation-1080.mp4", np.stack(frames), fps=30, codec="libx264",
                    macro_block_size=8, ffmpeg_params=["-pix_fmt", "yuv420p", "-crf", "18"])
        from PIL import Image
        gif = [Image.fromarray(f).resize((540, 540), Image.LANCZOS) for f in frames]
        gif[0].save(out / "logo-animation-540.gif", save_all=True, append_images=gif[1:], duration=33, loop=0,
                    optimize=True)

    # ------------------------------------------------------------------ overview

    def overview(self):
        from PIL import Image, ImageDraw, ImageFont
        font, small = ImageFont.load_default(size=24), ImageFont.load_default(size=18)
        probe = ImageDraw.Draw(Image.new("RGB", (1, 1)))
        for kind, rows in self.sheets.items():
            thumbs = []
            for label, svg in rows:
                head, tail = svg.split(">", 1)
                view = head.split('viewBox="')[1].split('"')[0].split()
                vw, vh = float(view[2]), float(view[3])
                long_side = 420
                s = long_side / max(vw, vh)
                small_svg = head.replace(f'width="{round(vw)}" height="{round(vh)}"',
                                         f'width="{max(1, round(vw * s))}" height="{max(1, round(vh * s))}"', 1) + ">" + tail
                image = logo.render(small_svg)
                flat = Image.new("RGB", image.size, "#F7F8FA")
                flat.paste(image, mask=image.getchannel("A"))
                thumbs.append((label, flat))
            cols = min(3, len(thumbs))
            cell_w = round(max(max(t[1].width for t in thumbs), max(probe.textlength(t[0], font=small) for t in thumbs))) + 24
            n_rows = -(-len(thumbs) // cols)
            row_h = [max(t[1].height for t in thumbs[r * cols:(r + 1) * cols]) + 44 for r in range(n_rows)]
            title = f"EquineSync marketing, tier 3: {kind} (proof before order)"
            sheet_w = max(cols * cell_w + 40, round(probe.textlength(title, font=font)) + 40)
            sheet = Image.new("RGB", (sheet_w, sum(row_h) + 80), "#F7F8FA")
            d = ImageDraw.Draw(sheet)
            d.text((20, 18), title, fill=INK, font=font)
            for i, (label, image) in enumerate(thumbs):
                x, y = 20 + (i % cols) * cell_w, 60 + sum(row_h[:i // cols])
                d.text((x, y), label, fill=MUTED, font=small)
                sheet.paste(image, (x, y + 24))
            path = OUT / f"overview-{kind}.png"
            sheet.save(path, optimize=True)
            self.written.append(str(path.relative_to(ROOT)))


def build(args) -> int:
    out_dir = Path(args.out_dir).resolve() if args.out_dir else None
    if out_dir and out_dir.is_relative_to(ROOT):
        raise SystemExit("--out-dir must be outside the repository: the rendered files are not committed")
    if out_dir and not out_dir.parent.exists():
        raise SystemExit(f"{out_dir.parent} does not exist (is the drive mounted?)")
    t = Tier3(out_dir)
    t.pull_up()
    t.table_cover()
    t.backdrop()
    t.rail()
    t.ads()
    t.stickers()
    t.apparel()
    t.animation()
    t.overview()
    (OUT / "contrast.json").write_text(json.dumps(t.manifest, indent=1) + "\n")
    print(f"wrote {len(t.written) + 1} files under {OUT.relative_to(ROOT)}"
          + (f" and renders under {out_dir}" if out_dir else ""))
    pairs = t.t.k.pairs
    print(f"text colour checks: {len(pairs)}, lowest {min(r for *_, r in pairs):.2f}:1")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--out-dir", help="also write PNGs, PDFs and the animation under this folder (outside the repository)")
    b.set_defaults(func=build)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
