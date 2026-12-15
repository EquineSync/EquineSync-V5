#!/usr/bin/env python3
"""Build EquineSync's brand guidelines book and its Stead character sheet.

Items 3.1 to 3.5 of the kit list of 8 Dec 2026 (the guidelines book, motion guidelines, Stead
character sheet, tone of voice and photography), as one designed book. Every fact in it comes
from docs/brand/BRAND_AND_LOGO_GUIDE.md, docs/brand/README.md, the colour tokens
(docs/brand/brand-colors.json), the approved copy rules (docs/brand/marketing/copy/) and the
animation builder's SCHEMES and timings; nothing here sets a new rule.

Pages are drawn at 1920x1080 and rendered at twice that, so the PDF prints at 13.33x7.5 in,
288 dpi. Every logo is drawn from the master paths at or above its minimum size, except the
"Don't" examples, which are wrong on purpose. Every text colour is checked against the ground it
sits on (4.5:1) as the page is drawn. Stead is the founder's accessioned art, uncut and
uncoloured.

Writes under --out-dir (outside the repository): pages/NN-<name>.png, the book as
"EquineSync brand guidelines.pdf", the Stead pages as "EquineSync Stead character sheet.pdf",
gate/ with contrast.json (the logos on the pages, for scripts/brand_logo_contrast.py) and
overview.png.

  python scripts/build_brand_book.py --out-dir /Volumes/EquineSync/Evidence/2026-12-11-brand-book
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_brand_animations as ba  # noqa: E402
import build_brand_scheme_elements as be  # noqa: E402
import build_brand_scheme_kit as sk  # noqa: E402

logo, kit, mk = ba.logo, ba.kit, ba.mk
W, H, SCALE = 1920, 1080, 2
TOK = kit.load_tokens()
INK, MUTED = TOK["appText"]["ink"]["hex"], TOK["appText"]["inkMuted"]["hex"]
CLAY = TOK["appText"]["clay"]["hex"]
SADDLE = ba.SADDLE
PAPER = logo.FROST
M = 120  # page margin
DATE = "December 2026"

# Where the renders of the other builders are, for the applications page (optional).
RENDERS = Path("/Volumes/EquineSync/Evidence")


def hexof(group, key):
    v = TOK[group][key]
    return v["hex"] if isinstance(v, dict) else v


class Book:
    def __init__(self):
        self.a = ba.Animations(None, "deep-purple")
        self.k, self.t = self.a.k, self.a.t
        self.pairs: list = []
        self.gates: list = []  # (name, svg of the page's logos, grounds)
        self.sprites: list = []  # (PIL image, x, y) in page units, composited after rendering
        self.logos: list = []

    # ------------------------------------------------------------------ drawing

    def check(self, colour, ground, where, minimum=4.5):
        self.k.check_text(colour, ground, where, minimum)
        self.pairs.append((where, colour, ground))

    def say(self, words, size, x, y, colour=INK, ground=PAPER, face="body", anchor="start"):
        self.check(colour, ground, f"text {words[:30]!r}")
        face = getattr(self.k, face)
        paths, box = self.k.text(face, words, size, x, y, colour, anchor)
        return logo.path_markup(paths), box

    def para(self, words, size, x, top, width, colour=MUTED, ground=PAPER, face="body", leading=1.45):
        self.check(colour, ground, f"text {words[:30]!r}")
        body, bottom, _ = self.t.para(getattr(self.k, face), words, size, x, top, width, colour, leading)
        return body, bottom

    def put(self, kind, version, rect, *, minimum=True, gate_on=None, scheme="deep-purple"):
        """Place a logo; gate_on names the grounds the gate judges it on (a gradient's two ends are
        judged over that scheme's own gradient)."""
        art, _ = self.k.place(kind, version, rect, minimum=minimum)
        if gate_on:
            self.logos.append((art, gate_on, scheme))
        return art

    def page_frame(self, n, section, title, ground=PAPER):
        """The page's section label, title and footer."""
        on_dark = ground != PAPER
        label_c, title_c, foot_c = (logo.LILAC, logo.FROST, ba.LAVENDER) if on_dark else (SADDLE, INK, MUTED)
        body, _ = self.say(section.upper() if False else section, 22, M, 118, label_c, ground, "label")
        t, tb = self.say(title, 60, M, 200, title_c, ground, "wordmark")
        body += t + self.a.sync_line(M, M + 180, 246, label_c if on_dark else SADDLE, 2.6)
        f, _ = self.say(f"EquineSync brand guidelines  ·  {n:02d}", 18, W - M, H - 56, foot_c, ground, "label", "end")
        return body + f

    def swatch(self, x, y, w, h, colour, name, hexv, note=""):
        body = (f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="14" fill="{colour}" '
                f'stroke="{logo.PLATINUM if hasattr(logo, "PLATINUM") else "#E3E6EB"}" stroke-width="1.5"/>')
        t, bottom = self.para(name, 20, x, y + h + 16, w + 8, INK, face="label", leading=1.25)
        v, _ = self.say(hexv.upper(), 18, x, bottom + 22, MUTED)
        body += t + v
        if note:
            body += self.say(note, 18, x, bottom + 48, MUTED)[0]
        return body

    def bullets(self, lines, x, top, width, size=24, colour=MUTED, ground=PAPER, gap=14, ring=SADDLE):
        out, y = "", top
        for line in lines:
            out += self.t.ring_bullet(x + 7, y + size * 0.36, 6, ring)
            text, bottom = self.para(line, size, x + 30, y, width - 30, colour, ground)
            out += text
            y = bottom + gap
        return out, y

    def cross(self, x, y):
        return (f'<path d="M{x - 9} {y - 9}L{x + 9} {y + 9}M{x + 9} {y - 9}L{x - 9} {y + 9}" stroke="{CLAY}" '
                f'stroke-width="4" stroke-linecap="round" fill="none"/>')

    def tick(self, x, y):
        return (f'<path d="M{x - 10} {y}L{x - 3} {y + 8}L{x + 11} {y - 9}" stroke="#17603F" stroke-width="4" '
                f'stroke-linecap="round" stroke-linejoin="round" fill="none"/>')

    # ------------------------------------------------------------------ pages

    def cover(self, n):
        fill, defs, ends = ba.scheme_fill("deep-purple")
        sc = ba.SCHEMES["deep-purple"]
        lock = self.put("lockup-stacked", sc["logo"], (W * 0.5 - 330, 230, W * 0.5 + 330, 700), gate_on=ends)
        body = lock + self.a.sync_line(W / 2 - 300, W / 2 + 300, 780, ba.LAVENDER, 3.5)
        for ground in ends:
            self.check(logo.FROST, ground, "cover title")
            self.check(ba.LAVENDER, ground, "cover date")
        t, _ = self.say("Brand guidelines", 54, W / 2, 870, logo.FROST, ends[0], "wordmark", "middle")
        d, _ = self.say(DATE, 24, W / 2, 925, ba.LAVENDER, ends[0], "label", "middle")
        return fill, defs, body + t + d

    def contents(self, n, titles):
        body = self.page_frame(n, "Contents", "What is in this book")
        col = (len(titles) + 1) // 2
        for i, (num, title) in enumerate(titles):
            x = M + (i // col) * 780
            y = 360 + (i % col) * 62
            body += self.say(f"{num:02d}", 26, x, y, SADDLE, face="label")[0]
            body += self.say(title, 28, x + 70, y, INK)[0]
        return body

    def who(self, n):
        body = self.page_frame(n, "01  Who we are", "Calm, clear horse care")
        p, b = self.para("EquineSync is a refined operational platform for modern equestrian care. The brand "
                         "communicates operational clarity, calm authority, precision, sophistication, trust and "
                         "elevated equestrian culture.", 30, M, 330, 820, INK)
        body += p
        p, b = self.para("The visual language combines elite stable aesthetics, refined modern software design, "
                         "understated luxury and intelligent organisation.", 26, M, b + 40, 820)
        body += p
        body += self.say("Personality", 24, 1080, 336, SADDLE, face="label")[0]
        traits = ["Quietly powerful", "Beautiful but functional", "Minimal yet warm",
                  "Intelligent without complexity", "Premium without arrogance"]
        for i, trait in enumerate(traits):
            body += self.say(trait, 40, 1080, 420 + i * 72, INK, face="wordmark")[0]
        p, _ = self.para("The goal: “The operating system for horse care, which turns the chaos of horse care "
                         "into calm.”", 26, M, 820, 1680, SADDLE)
        return body + p

    def pieces(self, n):
        body = self.page_frame(n, "02  The logo", "Five pieces, one horse")
        cells = [("Mark", "mark", "Favicons, app icons, loaders, small square spaces"),
                 ("Horizontal lockup", "lockup-horizontal", "Nav bars, email headers, footers: wide and short"),
                 ("Stacked lockup", "lockup-stacked", "Hero sections, launch art, print, pitch decks"),
                 ("Wordmark", "wordmark", "Where the horse is already nearby, or space is narrow")]
        cw = (W - 2 * M - 3 * 40) / 4
        for i, (title, kind, use) in enumerate(cells):
            x = M + i * (cw + 40)
            body += f'<rect x="{x:.1f}" y="320" width="{cw:.1f}" height="340" rx="18" fill="#FFFFFF" stroke="#E3E6EB" stroke-width="1.5"/>'
            body += self.put(kind, "on-light", (x + 40, 370, x + cw - 40, 610), gate_on=("#FFFFFF",))
            body += self.say(title, 26, x, 712, INK, face="label")[0]
            body += self.para(use, 22, x, 740, cw - 10)[0]
        p, _ = self.para("The fifth piece, the medallion, is the app icon: the mark inside a Smoky Lilac ring on "
                         "Midnight Graphite. “Equine” and “Sync” are one word in two colours: never a space, "
                         "hyphen or line break between them, and never a change of case.", 24, M, 880, 1680, INK)
        return body + p

    def versions(self, n):
        body = self.page_frame(n, "03  The logo", "A version for every background")
        rows = [("On light", "on-light", "#FFFFFF", "White, Frost White, Pearl, the Frost gradient"),
                ("On dark", "on-dark", logo.GRAPHITE, "Midnight Graphite, Slate Navy, the Sidebar gradient"),
                ("Mono dark", "mono-dark", ba.LAVENDER, "Any light ground, Lilac Atmosphere, one-colour print"),
                ("Mono white", "mono-white", logo.NAVY, "Any dark ground, dark areas of photos")]
        cw = (W - 2 * M - 3 * 40) / 4
        for i, (title, v, ground, where) in enumerate(rows):
            x = M + i * (cw + 40)
            body += f'<rect x="{x:.1f}" y="320" width="{cw:.1f}" height="300" rx="18" fill="{ground}" stroke="#E3E6EB" stroke-width="1.5"/>'
            body += self.put("lockup-stacked", v, (x + 50, 350, x + cw - 50, 590), gate_on=(ground,))
            body += self.say(title, 26, x, 672, INK, face="label")[0]
            body += self.para(where, 22, x, 700, cw - 10)[0]
        p, _ = self.para("Never put a dark-background version on a light background, or the other way round, and never "
                         "recolour a file by hand. Every version and the extended-palette variations are in "
                         "“Logo files” and “Logo variations”.", 24, M, 880, 1680, INK)
        return body + p

    def space(self, n):
        body = self.page_frame(n, "04  The logo", "Clear space and minimum sizes")
        # The horizontal lockup with its quarter-height clear space drawn round it.
        paths, box, unit = self.k.piece("lockup-horizontal", logo.VERSIONS["on-light"])
        k, dx, dy = self.k.fit(box, (M + 90, 400, M + 690, 560))
        q = 0.25 * unit * k
        x0, y0, x1, y1 = dx + k * box[0], dy + k * box[1], dx + k * box[2], dy + k * box[3]
        body += (f'<rect x="{x0 - q:.1f}" y="{y0 - q:.1f}" width="{x1 - x0 + 2 * q:.1f}" height="{y1 - y0 + 2 * q:.1f}" '
                 f'fill="#EDE8F5" stroke="{SADDLE}" stroke-width="2" stroke-dasharray="8 6"/>')
        art = self.k.group(paths, k, dx, dy)
        body += art
        self.logos.append((art, ("#EDE8F5",), None))
        mark_h = unit * k
        body += (f'<g stroke="{SADDLE}" stroke-width="2"><path d="M{x0 - q:.1f} {y1 + q + 40:.1f}h{q:.1f}"/>'
                 f'<path d="M{x0 - q:.1f} {y1 + q + 32:.1f}v16M{x0:.1f} {y1 + q + 32:.1f}v16"/></g>')
        body += self.say("¼ of the mark’s height", 20, x0 - q, y1 + q + 80, SADDLE, face="label")[0]
        body += self.para("Keep empty space on every side of at least a quarter of the mark’s height. No text, "
                          "edge, photo detail or other logo inside it. For the wordmark alone, use half its capital "
                          f"height. Here the mark is {mark_h:.0f} px tall, so the space is {q:.0f} px.", 24, M, 760,
                          720)[0]
        rows = [("Mark, on dark", "horse 40 px tall"), ("Mark, on light", "horse 28 px tall"),
                ("Mark, one colour", "horse 20 px tall; 8 mm in print"),
                ("Horizontal lockup", "323 px wide on dark, 226 on light, 180 one colour"),
                ("Stacked lockup", "200 px wide; its tagline is then 16.8 px"),
                ("Wordmark", "24 px type"), ("Tagline", "14 px type")]
        body += self.say("Smallest sizes", 24, 1040, 336, SADDLE, face="label")[0]
        for i, (what, size) in enumerate(rows):
            y = 400 + i * 66
            body += f'<path d="M1040 {y + 22}H{W - M}" stroke="#E3E6EB" stroke-width="1.5"/>'
            body += self.say(what, 24, 1040, y, INK, face="label")[0] + self.say(size, 24, 1340, y, MUTED)[0]
        body += self.para("Below its size, use the next simpler piece: a one-colour mark, then the favicon files.",
                          22, 1040, 880, 760)[0]
        return body

    def donts(self, n):
        body = self.page_frame(n, "05  The logo", "What never to do")
        cases = [("Stretch or squash it", "stretch"), ("Recolour it", "recolour"),
                 ("Use the wrong version", "wrong"), ("Rotate it", "rotate"),
                 ("Split the name", "split"), ("Crowd it", "crowd")]
        cw, ch = (W - 2 * M - 2 * 40) / 3, 230
        for i, (title, how) in enumerate(cases):
            x, y = M + (i % 3) * (cw + 40), 320 + (i // 3) * (ch + 110)
            ground = logo.NAVY if how == "wrong" else "#FFFFFF"
            body += f'<rect x="{x:.1f}" y="{y}" width="{cw:.1f}" height="{ch}" rx="18" fill="{ground}" stroke="#E3E6EB" stroke-width="1.5"/>'
            rect = (x + 90, y + 50, x + cw - 90, y + ch - 50)
            cx, cy = (rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2
            if how == "split":
                art, _ = self.k.text(self.k.wordmark, "Equine Sync", 60, cx, cy + 20, INK, "middle")
                art = logo.path_markup(art)
            else:
                version = "on-light"
                if how == "recolour":
                    version = dict(logo.VERSIONS["on-light"], outline=hexof("semantic", "success"),
                                   circuits=hexof("semantic", "warning"), sync=hexof("semantic", "warning"))
                art, _ = self.k.place("lockup-horizontal", version, rect, minimum=False)
                if how == "stretch":
                    art = f'<g transform="translate({cx:.1f} {cy:.1f}) scale(1.3 0.62) translate({-cx:.1f} {-cy:.1f})">{art}</g>'
                elif how == "rotate":
                    art = f'<g transform="rotate(-14 {cx:.1f} {cy:.1f})">{art}</g>'
                elif how == "crowd":
                    words, _ = self.k.text(self.k.body, "Book now", 30, rect[2] - 4, cy + 10, CLAY, "start")
                    art += f'<rect x="{rect[0] - 20:.1f}" y="{rect[1] - 6:.1f}" width="{rect[2] - rect[0] + 140:.1f}" height="4" fill="{CLAY}"/>'
                    art += logo.path_markup(words)
            body += art + self.cross(x + cw - 34, y + 34)
            body += self.say(title, 26, x, y + ch + 46, CLAY, face="label")[0]
        return body

    def colours(self, n):
        body = self.page_frame(n, "06  Colour", "The core palette")
        groups = [("Foundation", [("Midnight Graphite", "core", "graphite"), ("Slate Navy", "core", "navy"),
                                  ("Frost White", "core", "frost"), ("Platinum Mist", "core", "mist")]),
                  ("Accent", [("Smoky Lilac", "accent", "lilac"), ("Frosted Lavender", "accent", "lavender"),
                              ("Ice Blue", "accent", "ice"), ("Glacier Silver", "accent", "silver")]),
                  ("Text", [("Rich Charcoal", "text", "charcoal"), ("Muted Slate", "text", "slate")])]
        x = M
        for label, items in groups:
            body += self.say(label, 24, x, 336, SADDLE, face="label")[0]
            for name, g, key in items:
                body += self.swatch(x, 370, 150, 220, hexof(g, key), name, hexof(g, key))
                x += 172
            x += 36
        body += self.para("Navy and graphite are the ground; Smoky Lilac is the one accent that says “premium”. "
                          "Text is Rich Charcoal or Muted Slate on light, Frost White or Frosted Lavender on dark. "
                          "Never Platinum Mist or Glacier Silver as text: they are too faint to read.", 24, M, 820,
                          1680, INK)[0]
        return body

    def extended(self, n):
        body = self.page_frame(n, "07  Colour", "Extended palette and gradients")
        ext = [("Ice Mist", "iceMist"), ("Ice Steel", "iceSteel"), ("Deep Ice", "deepIce"),
               ("Midnight Ice", "midnightIce"), ("Lagoon", "lagoon"), ("Deep Lagoon", "deepLagoon"),
               ("Deep Eucalyptus", "deepEucalyptus"), ("Pearl", "pearl"), ("Stone", "stone")]
        for i, (name, key) in enumerate(ext):
            x = M + i * 186
            body += self.swatch(x, 320, 160, 150, hexof("extended", key), name, hexof("extended", key))
        grads = [("Sidebar", "sidebar"), ("Frost", "frost"), ("Lilac Atmosphere", "lilacAtmosphere"),
                 ("Ice Atmosphere", "iceAtmosphere"), ("Midnight Ice", "midnightIce")]
        defs = ""
        gw = (W - 2 * M - 4 * 30) / 5
        for i, (name, key) in enumerate(grads):
            g = TOK["gradients"][key]
            defs += kit.gradient_def(f"g{i}", g)
            x = M + i * (gw + 30)
            body += f'<rect x="{x:.1f}" y="660" width="{gw:.1f}" height="170" rx="18" fill="url(#g{i})" stroke="#E3E6EB" stroke-width="1.5"/>'
            body += self.say(name, 22, x, 866, INK, face="label")[0]
            body += self.say(f"{g['from'].upper()} → {g['to'].upper()}", 20, x, 896, MUTED)[0]
        body += self.say("Gradients run top to bottom.", 22, M, 960, MUTED)[0]
        return f"<defs>{defs}</defs>" + body

    def schemes(self, n):
        body = self.page_frame(n, "08  Colour", "Five colour schemes")
        names = {"navy": "Navy", "deep-purple": "Deep purple", "lilac": "Lilac", "ice": "Ice blue",
                 "midnight-ice": "Midnight ice"}
        gw = (W - 2 * M - 4 * 30) / 5
        defs = ""
        for i, (scheme, title) in enumerate(names.items()):
            sc = ba.SCHEMES[scheme]
            fill, d, ends = ba.scheme_fill(scheme)
            defs += d.replace('id="bg"', f'id="s{i}"')
            x = M + i * (gw + 30)
            body += f'<rect x="{x:.1f}" y="320" width="{gw:.1f}" height="420" rx="18" fill="{fill.replace("#bg", f"#s{i}")}"/>'
            body += self.put("lockup-stacked", sc["logo"], (x + 50, 360, x + gw - 50, 560), gate_on=ends, scheme=scheme)
            body += self.a.sync_line(x + 60, x + gw - 60, 610, sc["line"], 3.0)
            for ground in ends:
                self.check(sc["url"], ground, f"scheme {scheme}")
            body += logo.path_markup(self.k.text(self.k.label, "www.equine-sync.com", 20, x + gw / 2, 680, sc["url"],
                                                 "middle")[0])
            body += self.say(title, 26, x, 790, INK, face="label")[0]
            body += self.say(f"Lines {sc['line'].upper()}", 20, x, 822, MUTED)[0]
        body += self.para("Every animation and brand element is made in all five, so a post, a banner and a video in "
                          "one scheme always match. Lean towards deep purple, lilac and ice blue (founder, 9 Dec 2026). "
                          "In every scheme, words measure at least 4.5:1 and the logo and lines 3:1 on both ends of the "
                          "ground.", 24, M, 880, 1680, INK)[0]
        return body.replace("<rect", f"<defs>{defs}</defs><rect", 1)

    def contrast_page(self, n):
        body = self.page_frame(n, "09  Colour", "Reading comes first")
        rules = ["Words: at least 4.5:1 against everything behind them, on both ends of a gradient.",
                 "The logo, lines, icons and the edges of buttons: at least 3:1.",
                 "No Platinum Mist, Glacier Silver or warning yellow as text. On light grounds use Rich Charcoal "
                 "or Muted Slate; on navy, Frost White or Frosted Lavender.",
                 "Plum is kept for the warning label, and only the urgent label is a solid fill.",
                 "A status is always written in words. Colour, icons and dots only support them.",
                 "Brand colours may be combined into new variations, as long as every pair is measured "
                 "and the ratios are recorded (founder, 11 Nov 2026)."]
        body += self.bullets(rules, M, 340, 1000, 26)[0]
        x0 = 1260
        for i, (fg, bg, label) in enumerate(((INK, PAPER, "Ink on Frost White"),
                                              (logo.FROST, logo.NAVY, "Frost White on Slate Navy"),
                                              (logo.FROST, SADDLE, "Frost White on deep purple"),
                                              (SADDLE, ba.LAVENDER, "Deep purple on Frosted Lavender"))):
            y = 330 + i * 150
            ratio = kit.contrast.contrast_ratio(kit.contrast.parse_hex(fg), kit.contrast.parse_hex(bg))
            self.check(fg, bg, label)
            body += f'<rect x="{x0}" y="{y}" width="540" height="120" rx="16" fill="{bg}" stroke="#E3E6EB" stroke-width="1.5"/>'
            body += logo.path_markup(self.k.text(self.k.wordmark, f"{ratio:.1f}:1", 44, x0 + 34, y + 76, fg)[0])
            body += logo.path_markup(self.k.text(self.k.label, label, 20, x0 + 506, y + 72, fg, "end")[0])
        return body

    def type_page(self, n):
        body = self.page_frame(n, "10  Typography", "Two families, clear roles")
        body += self.say("Libre Bodoni Semibold", 24, M, 336, SADDLE, face="label")[0]
        head, bottom = self.para("Every horse, on the same page.", 60, M, 372, 800, INK, face="wordmark", leading=1.15)
        body += head
        body += self.para("The wordmark, hero headlines and major titles. About -0.02em tracking. Upright for the "
                          "wordmark; one italic accent phrase per headline is allowed on dark grounds only.", 24, M,
                          bottom + 24, 780)[0]
        body += self.say("Source Sans 3", 24, 1040, 336, SADDLE, face="label")[0]
        body += self.say("Every Horse. Every Task. In Sync.", 44, 1040, 420, INK, face="tagline")[0]
        body += self.say("Medium 500: the tagline, navigation, buttons, labels", 24, 1040, 470, MUTED)[0]
        body += self.say("Regular 400: body copy, records, forms and tables.", 32, 1040, 560, INK)[0]
        body += self.para("Essential information, errors, payment values and statuses are never under 14 px.", 24,
                          1040, 600, 760)[0]
        rows = [("Page title", "28 / 32 px", "Libre Bodoni"), ("Section title", "22 / 24 px", "Libre Bodoni"),
                ("Body and fields", "16 px", "Source Sans 3"), ("Labels and navigation", "14–16 px", "Source Sans 3"),
                ("Tagline", "at least 14 px, 18–20 spacious",
                 "Source Sans 3 Medium; Libre Bodoni Italic in the stacked logo")]
        body += self.say("Sizes (narrow / desktop)", 24, M, 690, SADDLE, face="label")[0]
        for i, (a, b, c) in enumerate(rows):
            y = 740 + i * 52
            body += self.say(a, 22, M, y, INK, face="label")[0] + self.say(b, 22, M + 340, y, MUTED)[0]
            body += self.say(c, 22, M + 760, y, MUTED)[0]
        return body

    def line_page(self, n):
        body = self.page_frame(n, "11  The sync line", "A line with a ring at each end")
        sc = ba.SCHEMES["lilac"]
        body += self.a.sync_line(M, 980, 420, SADDLE, 6.0)
        body += self.para("The sync line comes from the logo’s circuit lines: a straight line ending in two "
                          "connector rings. It underlines, divides and connects, and it is the track the light runs "
                          "along. Each ring is 4.8 times the line’s width across, and the line keeps its rings at "
                          "both ends.", 26, M, 500, 860, INK)[0]
        body += self.bullets(["Under a headline or the logo, never through text.",
                              "One weight per piece: 3–6 px on screen.",
                              "In the scheme’s line colour, at 3:1 or better.",
                              "It may connect icons in an explainer (horse → task → team)."], M, 740, 860)[0]
        # icons connected by the line
        x0 = 1120
        for i, topic in enumerate(("barns", "tips", "owners")):
            cx = x0 + i * 240
            body += sk.SchemeKit.node_ring.__get__(self._ringer())(cx, 520, 70, 4.0)
            body += sk.SchemeKit.icon(None, topic, cx, 520, 64, INK, 1.6)
            if i:
                body += self.a.sync_line(cx - 170, cx - 70, 520, SADDLE, 4.0)
        self.check(INK, PAPER, "icons")
        return body

    def _ringer(self):
        class R:
            sc = {"line": SADDLE}
        return R()

    def motion_page(self, n):
        body = self.page_frame(n, "12  Motion", "Calm, deliberate, never bouncy")
        rules = [("Light along the lines", "A pulse of light runs along each circuit line to its ring, as one wave "
                  "moving forward through the horse. The longest line takes 60% of a beat; a loop is 4 seconds."),
                 ("Reveals", "The outline wipes in across the horse, the circuits run behind it, then the words wipe "
                  "in. The logo is never shown faded or half-transparent. A logo reveal lasts 3 seconds."),
                 ("Easing", "Smooth in and out (smoothstep). Only the sync line’s rings may settle with a "
                  "slight overshoot. No bounce, shake, spin or flash."),
                 ("Stead", "Canters in at 10 poses a second, slows into place, then waves. Stead arrives with the "
                  "logo, never instead of it."),
                 ("Reduced motion", "When a device asks for reduced motion, show the still: the loader stops "
                  "halfway along its line, the website shows a still with no light running.")]
        y = 330
        for title, text in rules:
            body += self.say(title, 26, M, y + 26, SADDLE, face="label")[0]
            p, b = self.para(text, 24, M + 400, y, 1280)
            body += p
            y = b + 44
        return body

    def stead_page(self, n):
        body = self.page_frame(n, "13  Stead", "Meet Stead")
        body += self.para("Stead is EquineSync’s horse character: friendly, curious and always ready to help. "
                          "Stead has circuit lines like the logo’s horse, and appears in welcome moments, empty "
                          "screens, stickers and social videos.", 26, M, 300, 1680, INK)[0]
        y = 440
        for kind, label, height in (("canter", "Canter, 8 poses", 160), ("jump", "Jump, 5 poses", 160),
                                    ("wave", "Wave, 4 poses", 170)):
            body += self.say(label, 22, M, y + 20, SADDLE, face="label")[0]
            poses = self.a.poses(kind)
            ref = max(p.image.height for p in poses)
            room = W - M - (M + 230)
            wide = sum(p.image.width for p in poses) * height / ref + 18 * (len(poses) - 1)
            height = min(height, height * room / wide)
            x = M + 230
            for p in poses:
                s = p.scaled(height / ref)
                self.sprites.append((s.image, x, y + height - s.image.height + 20 - height // 2))
                x += s.image.width + 18
            y += 205
        return body

    def stead_rules(self, n):
        body = self.page_frame(n, "14  Stead", "Using Stead well")
        do = ["Use the approved poses as supplied, cut out cleanly.",
              "Stand Stead on the sync line, or give it a quarter of its height of clear space.",
              "Show Stead with the logo or the web address nearby.",
              "Keep Stead at least 120 px tall on screen, 25 mm in print, so the circuit lines read.",
              "Place Stead on any of the five scheme grounds."]
        dont = ["Recolour Stead, tint it, or add a yellow or gold outline.",
                "Stretch, flip upside down, crop through the body or add effects.",
                "Draw new poses without the founder’s approval.",
                "Use Stead in place of the logo, or on busy photos.",
                "Give Stead words in a speech bubble that make promises about the product."]
        body += self.say("Do", 26, M, 336, "#17603F", face="label")[0]
        y = 370
        for line in do:
            body += self.tick(M + 10, y + 10)
            p, b = self.para(line, 24, M + 40, y, 760, INK)
            body += p
            y = b + 18
        body += self.say("Don’t", 26, 1000, 336, CLAY, face="label")[0]
        y = 370
        for line in dont:
            body += self.cross(1010, y + 10)
            p, b = self.para(line, 24, 1040, y, 760, INK)
            body += p
            y = b + 18
        # Stead on each scheme's ground
        gw = (W - 2 * M - 4 * 30) / 5
        defs = ""
        pose = self.a.pose("canter", 3, 150)
        for i, scheme in enumerate(ba.SCHEMES):
            fill, d, _ = ba.scheme_fill(scheme)
            defs += d.replace('id="bg"', f'id="t{i}"')
            x = M + i * (gw + 30)
            body += f'<rect x="{x:.1f}" y="720" width="{gw:.1f}" height="230" rx="18" fill="{fill.replace("#bg", f"#t{i}")}"/>'
            body += self.a.sync_line(x + 40, x + gw - 40, 900, ba.SCHEMES[scheme]["line"], 3.0)
            self.sprites.append((pose.image, round(x + gw / 2 - pose.ax), round(892 - pose.ay)))
        return body.replace("<rect", f"<defs>{defs}</defs><rect", 1)

    def voice_page(self, n):
        body = self.page_frame(n, "15  Words", "How EquineSync sounds")
        body += self.para("Calm, clear and warm. We write like a capable barn manager who has everything in hand: "
                          "short sentences, plain words, no hype. Humour is quiet and kind, and the horse is always "
                          "well cared for.", 26, M, 300, 1680, INK)[0]
        cols = [("Always", ["EquineSync: one word, capital E and S, never another spelling",
                            "The tagline exactly: Every Horse. Every Task. In Sync.",
                            "www.equine-sync.com as the web address",
                            "Features written as available, inside the landing page’s claims",
                            "Bracketed placeholders, never invented names, figures or quotes"]),
                ("Never", ["“Certified”, “guarantee”, “secure”, “compliant”, "
                           "“verified”, “licensed”, “vetted”, “qualified” or “HIPAA”",
                           "Claims about a provider’s credentials, or about health data",
                           "Prices, trial lengths or discounts: link to www.equine-sync.com/#pricing",
                           "Upper-case or widely spaced brand names and taglines",
                           "Customer quotes or numbers that are not real and approved"])]
        for i, (title, lines) in enumerate(cols):
            x = M + i * 860
            body += self.say(title, 26, x, 470, "#17603F" if i == 0 else CLAY, face="label")[0]
            body += self.bullets(lines, x, 510, 780, 24, INK, ring="#17603F" if i == 0 else CLAY)[0]
        return body

    def photo_page(self, n):
        body = self.page_frame(n, "16  Photography", "Real barns, calm horses, hands at work")
        lines = ["Cinematic, natural light: early morning and late afternoon.",
                 "Cool grading with lilac-tinted shadows, so photos sit beside the navy and lilac grounds.",
                 "Modern, tidy stables; natural movement; the bond between horse and person.",
                 "Hands at work: a feed scoop, a hoof pick, a phone in the aisle.",
                 "Safe handling only: helmets when riding, safe tying, no loose horses near traffic.",
                 "Avoid rustic western styling, brown-and-gold “traditional luxury” and staged stock smiles."]
        body += self.bullets(lines, M, 330, 960, 26, INK)[0]
        body += self.say("Search and prompt words", 24, 1180, 336, SADDLE, face="label")[0]
        words = ["quiet luxury equestrian", "editorial software", "modern horse care", "calm operational design",
                 "premium stable management", "soft atmospheric gradients"]
        y = 380
        for w in words:
            body += f'<rect x="1180" y="{y}" width="600" height="58" rx="29" fill="#EDE8F5"/>'
            self.check(SADDLE, "#EDE8F5", "photo words")
            body += logo.path_markup(self.k.text(self.k.label, w, 22, 1210, y + 37, SADDLE)[0])
            y += 76
        body += self.para("Logos go on a photo only in a dark or light area large enough for the logo and its "
                          "clear space, in mono white or mono dark.", 22, 1180, y + 20, 600)[0]
        return body

    def applications(self, n):
        body = self.page_frame(n, "17  In use", "The brand at work")
        picks = [("2026-12-11-brand-elements/deep-purple/web/link-card-barns-1200x630.png", "Link card"),
                 ("2026-12-11-brand-elements/lilac/social/facebook-cover-1640x624.png", "Facebook cover"),
                 ("2026-12-11-brand-elements/ice/stead/stead-canter-card-1080x1080.png", "Stead card"),
                 ("2026-12-11-brand-elements/midnight-ice/templates/template-tip-1080x1350.png", "Post template"),
                 ("2026-12-11-brand-elements/deep-purple/print/compliment-slip-8.25x3.9in.png", "Compliment slip"),
                 ("2026-12-11-brand-elements/lilac/highlights/highlight-tips-1080x1920.png", "Highlight cover")]
        from PIL import Image
        cells = [(M, 320, 560, 294), (M + 600, 320, 560, 213), (M + 1200, 320, 300, 300),
                 (M, 680, 250, 312), (M + 300, 680, 640, 302), (M + 990, 680, 170, 302)]
        for (rel, label), (x, y, w, h) in zip(picks, cells):
            path = RENDERS / rel
            if not path.exists():
                raise SystemExit(f"{path} is missing: run build_brand_scheme_kit.py first (is the drive mounted?)")
            img = Image.open(path).convert("RGB")
            k = min(w / img.width, h / img.height) * SCALE
            img = img.resize((round(img.width * k), round(img.height * k)), Image.LANCZOS)
            self.sprites.append((img, x * SCALE, y * SCALE, "px"))
            body += (f'<rect x="{x - 1.5}" y="{y - 1.5}" width="{img.width / SCALE + 3:.1f}" '
                     f'height="{img.height / SCALE + 3:.1f}" fill="none" stroke="#D5D9E0" stroke-width="1.5"/>')
            body += self.say(label, 20, x, y + img.height / SCALE + 30, MUTED, face="label")[0]
        body += self.para("Every piece comes in all five schemes. Files: Marketing, Colour schemes.", 22, M + 1200,
                          720, 480)[0]
        return body

    def back(self, n):
        fill, defs, ends = ba.scheme_fill("deep-purple")
        sc = ba.SCHEMES["deep-purple"]
        lock = self.put("lockup-horizontal", sc["logo"], (W / 2 - 360, 380, W / 2 + 360, 520), gate_on=ends)
        body = lock + self.a.sync_line(W / 2 - 300, W / 2 + 300, 600, ba.LAVENDER, 3.5)
        for ground in ends:
            self.check(logo.FROST, ground, "back tagline")
        body += logo.path_markup(self.k.text(self.k.tagline, ba.TAGLINE, 40, W / 2, 690, logo.FROST, "middle")[0])
        body += logo.path_markup(self.k.text(self.k.label, ba.URL, 28, W / 2, 760, ba.LAVENDER, "middle")[0])
        return fill, defs, body

    # ------------------------------------------------------------------ rendering

    def render(self, body, fill=PAPER, defs=""):
        svg = logo.svg_doc([], (0, 0, W, H), background=fill, width=W * SCALE, height=H * SCALE, extra=defs + body)
        img = logo.render(svg).convert("RGBA")
        for item in self.sprites:
            sprite, x, y = item[:3]
            if len(item) == 3:  # page units: scale the sprite with the page
                sprite = sprite.resize((sprite.width * SCALE, sprite.height * SCALE))
                x, y = x * SCALE, y * SCALE
            ba.composite(img, sprite.convert("RGBA"), round(x), round(y))
        self.sprites = []
        return svg, img.convert("RGB")


PAGES = ["cover", "contents", "who", "pieces", "versions", "space", "donts", "colours", "extended", "schemes",
         "contrast_page", "type_page", "line_page", "motion_page", "stead_page", "stead_rules", "voice_page",
         "photo_page", "applications", "back"]
TITLES = {"who": "Who we are", "pieces": "The logo", "versions": "Colour versions", "space": "Clear space and sizes",
          "donts": "What never to do", "colours": "The core palette", "extended": "Extended palette",
          "schemes": "Five colour schemes", "contrast_page": "Contrast", "type_page": "Typography",
          "line_page": "The sync line", "motion_page": "Motion", "stead_page": "Meet Stead",
          "stead_rules": "Using Stead", "voice_page": "Words", "photo_page": "Photography",
          "applications": "In use"}
STEAD = ("stead_page", "stead_rules")
NO_GATE = {"donts"}  # wrong on purpose


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out-dir", required=True, help="folder for the files (outside the repository)")
    args = parser.parse_args(argv)
    out = Path(args.out_dir).expanduser().resolve()
    if out.is_relative_to(ba.ROOT):
        raise SystemExit("--out-dir must be outside the repository")
    if not out.parent.exists():
        raise SystemExit(f"{out.parent} does not exist")
    (out / "pages").mkdir(parents=True, exist_ok=True)
    b = Book()
    titles = [(i + 1, TITLES[p]) for i, p in enumerate(p for p in PAGES if p in TITLES)]
    images, manifest = {}, []
    for i, name in enumerate(PAGES):
        b.logos = []
        result = b.contents(i, titles) if name == "contents" else getattr(b, name)(i)
        if isinstance(result, tuple):
            fill, defs, body = result
            svg, img = b.render(body, fill, defs)
        else:
            svg, img = b.render(result)
        images[name] = img
        img.save(out / "pages" / f"{i + 1:02d}-{name.replace('_page', '').replace('_', '-')}.png", optimize=True)
        if name not in NO_GATE:
            for j, (art, grounds, scheme) in enumerate(b.logos):
                rel = f"gate/{i + 1:02d}-{name}-{j}.svg"
                (out / rel).parent.mkdir(parents=True, exist_ok=True)
                fill, defs = (grounds[0], "") if len(grounds) == 1 else ba.scheme_fill(scheme)[:2]
                (out / rel).write_text(logo.svg_doc([], (0, 0, W, H), background=fill, width=W, height=H,
                                                    extra=defs + art))
                manifest += [{"file": rel, "background": g} for g in grounds]
        print(f"page {i + 1:02d} {name}", flush=True)
    meta = dict(resolution=float(72 * SCALE * 2), creationDate=kit.SHEET_DATE, modDate=kit.SHEET_DATE)
    order = [images[p] for p in PAGES]
    order[0].save(out / "EquineSync brand guidelines.pdf", "PDF", save_all=True, append_images=order[1:],
                  title="EquineSync brand guidelines", **meta)
    stead = [images[p] for p in STEAD]
    stead[0].save(out / "EquineSync Stead character sheet.pdf", "PDF", save_all=True, append_images=stead[1:],
                  title="EquineSync Stead character sheet", **meta)
    (out / "contrast.json").write_text(json.dumps(manifest, indent=1) + "\n")
    be.sheet([(f"{i + 1:02d} {p}", images[p]) for i, p in enumerate(PAGES)], "EquineSync brand guidelines",
             270).save(out / "overview.png", optimize=True)
    print(f"wrote {len(PAGES)} pages and {len(b.pairs)} checked text colours under {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
