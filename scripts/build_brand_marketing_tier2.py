#!/usr/bin/env python3
"""Build EquineSync's tier 2 marketing pieces from the logo master, the tokens and the copy the
lead approved in docs/brand/marketing/copy/tier-2-copy.md (every string drawn here appears there
word for word; scripts/tests/test_brand_marketing_tier2.py checks it).

Writes, under docs/brand/marketing/tier2/ (the SVG masters and one overview sheet per kind):

  posts/<template>-<colourway>-<w>x<h>.svg   Post templates: a fixed label and the corner logo
                                             on the tier 1 backgrounds; the poster's own words go
                                             on top. The overview shows example fills.
  sell-sheets/<audience>.svg                 Three one-page sell sheets, US Letter at 300 dpi.
  deck/<slide>.svg                           A 16:9 deck template, six slide kinds.
  letterhead.svg, proposal.svg               US Letter at 300 dpi.
  flyer.svg, poster.svg                      US Letter and 11x17 at 300 dpi.
  play-feature-graphic.svg                   Google Play's 1024x500 feature graphic.
  ads/<size>.svg                             Display and social ads.
  contrast.json                              The single-background files with a logo on them,
                                             for brand_logo_contrast.py (--manifest).

With --out-dir (outside the repository), it also writes every SVG as a PNG (and @2x for the
display ads), the US Letter and 11x17 pages as PDF, and editable files: deck.pptx (each slide
a background image with its text in editable boxes), letterhead.docx and proposal.docx.

App-store screenshot frames are not built here: each needs a real screen from the staging
sample barn behind it (the lead's rule), captured separately.

  python scripts/build_brand_marketing_tier2.py build --out-dir /Volumes/EquineSync/Evidence/2026-11-15-brand-tier2
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_brand_kit as kit  # noqa: E402
import build_brand_logo_set as logo  # noqa: E402
import build_brand_marketing as mk  # noqa: E402

ROOT = logo.ROOT
OUT = logo.DOCS / "marketing" / "tier2"
DPI = 300
URL, PRICING = "www.equine-sync.com", "www.equine-sync.com/#pricing"
TAGLINE = " ".join(logo.TAGLINE)
APP = mk.APP
INK, MUTED, LAVENDER = APP["ink"], APP["inkMuted"], APP["lavender"]
QR = "[QR code: address to come]"
# Drawn outside COPY: also checked against the approved copy by the tests.
ALSO_DRAWN = (TAGLINE, URL, "EquineSync", QR)

# Every string drawn, word for word from the approved copy.
COPY = {
    "posts": {
        "tip": "Barn tip",
        "spotlight": "Inside EquineSync",
        "quote": None,
        "numbers": "By the numbers",
        "announcement": "New in EquineSync",
        "countdown": "Coming up",
    },
    "post_examples": {  # overview sheet only
        "tip": ("Write it once, in the barn.", "Record a feed change as you make it, and the owner's view is drawn "
                "from that same entry. Nothing retyped, nothing lost in a text thread."),
        "spotlight": ("Works with no signal.", "Record work in a barn aisle with no signal. It waits on your phone, "
                      "marked pending, then syncs once when you are back in range."),
        "announcement": ("One message to the whole barn.", "Before a broadcast goes out, the barn sees exactly who "
                         "will receive it. Replies come back as private conversations."),
    },
    "sheets": {
        "barns": {
            "headline": "Run the barn from one shared record.",
            "subhead": "Feeding, care, staff, scheduling and billing in one place, with owners kept up to date "
                       "from the same entries your team records.",
            "sections": [("What you get", [
                "Feeding, turnout and care plans your staff acknowledge",
                "Stalls, paddocks and arenas on a shared schedule",
                "Staff shifts, handoffs and open work that gets claimed",
                "Owner updates written once; sensitive ones reviewed before they are sent",
                "Invoice lines drafted from recorded work, for a person to approve",
                "Works in a barn aisle with no signal, and syncs when you are back",
            ]), ("How it starts", [
                "Add your horses, stalls and paddocks.",
                "Invite your staff and your owners.",
                "Record the day's work; owners see what is theirs.",
            ])],
            "numbered": "How it starts",
            "note": None,
            "cta": "See plans and pricing at www.equine-sync.com/#pricing",
        },
        "owners-and-trainers": {
            "headline": "Everyone who cares for your horse, on the same page.",
            "subhead": "One shared record of what was planned, what was done and what changed, so nobody is "
                       "left guessing.",
            "sections": [("For owners", [
                "A horse ledger and horse passport that stay current",
                "Updates from your barn, drawn from the same entry the barn recorded",
                "Requests you can follow through review to a decision",
                "Your horse's care history goes with it when it moves barns or changes hands",
            ]), ("For trainers", [
                "Training programmes and a daily work queue",
                "Lesson booking, packages and credits clients can see",
                "Shows and clinics: entries, ride times, hauling and costs",
            ])],
            "numbered": None,
            "note": None,
            "cta": "Join at www.equine-sync.com",
        },
        "service-providers": {
            "headline": "Every visit prepared before you arrive.",
            "subhead": "Barns and owners share the horses you treat, and you see the horses shared with you.",
            "sections": [("What you get", [
                "Visits prepared in advance, results recorded per horse",
                "A vet's or farrier's orders stay in their words: the barn carries them out and cannot "
                "quietly rewrite them",
                "Messages that keep their context",
                "Visit invoices paid through EquineSync",
                "A public profile, once it's published, that clients can find and book",
            ])],
            "numbered": None,
            "note": ("Access lasts as long as the work:", "a barn or owner can end your access to a horse when "
                     "the work is done."),
            "cta": "See plans and pricing at www.equine-sync.com/#pricing",
        },
    },
    "deck": {
        "title": ("[Presentation title]", "[Presenter name, role] · [Date]"),
        "section": ("[Section title]",),
        "content": ("[Slide title]", "[Up to five points]"),
        "feature": ("[Feature name]", "[One sentence]", "[Screenshot from the sample barn]"),
        "pricing": ("Plans and pricing.", "Current plans and prices are at www.equine-sync.com/#pricing."),
        "closing": ("Every Horse. Every Task. In Sync.", "www.equine-sync.com", "[Name]", "[Email]"),
    },
    "letterhead_footer": "www.equine-sync.com · [Phone] · [Email] · [Mailing address]",
    "proposal": {
        "title": "Proposal for [Barn or client name]",
        "meta": "[Date] · [Prepared by]",
        "sections": ["What you asked for", "What we propose", "Plan and price", "Next steps"],
        "price": "[Plan name, price and billing cycle (monthly or annual), copied from "
                 "www.equine-sync.com/#pricing on the date above]",
        "price_note": "List prices only.",
        "filler": "[Your words]",
        "closing": "Questions? [Name] · [Email] · [Phone]",
    },
    "flyer": {
        "headline": "Everyone who cares for your horse, on the same page.",
        "lines": [
            "One shared record for owners, barns, trainers, vets and farriers",
            "The horse's care history goes with it when it moves barns or changes hands",
            "Works in the barn aisle, even with no signal",
        ],
        "cta": "Scan to learn more",
    },
    "ads": {
        "300x250": ("One record for the whole barn.", "See it work"),
        "728x90": ("Every horse, on the same page.", "Learn more"),
        "160x600": ("Written once in the barn.", "Learn more"),
        "320x50": ("Works with no signal.", "Learn more"),
        "meta-1080x1080": ("One record for the whole barn.", "See it work"),
        "meta-1080x1920": ("Written once in the barn.", "See it work"),
    },
}

POST_COLOURWAYS = ("slate-navy", "frost-white")
LETTER, TABLOID = (round(8.5 * DPI), round(11 * DPI)), (round(11 * DPI), round(17 * DPI))  # trimmed
BLEED = 0.125 * DPI  # the sell sheets, flyer and poster run their band off the trim into this
SLIDE = (1920, 1080)
AD_SIZES = {"300x250": (300, 250, 1.0), "728x90": (728, 90, 1.0), "160x600": (160, 600, 1.0),
            "320x50": (320, 50, 1.0), "meta-1080x1080": (1080, 1080, mk.POST_SHOWN),
            "meta-1080x1920": (1080, 1920, mk.STORY_SHOWN)}
PLAY = (1024, 500)
TAGLINE_EXEMPT = {"320x50"}  # too small for the tagline at its floor; the lead's call (asked 15 Nov)


class Tier2:
    def __init__(self, out_dir: Path | None):
        self.m = mk.Marketing(None)
        self.k = self.m.k
        self.vb = self.k.vb
        self.out_dir = out_dir
        self.written: list[str] = []
        self.manifest: list[dict] = []
        self.sheets: dict[str, list] = {}
        self.slides: dict[str, tuple] = {}  # name -> (background svg, [text boxes]) for the pptx

    # ------------------------------------------------------------------ text helpers

    def para(self, face, text, size, x, top, width, colour, leading=1.3, anchor="start"):
        """Text wrapped to `width`, its first line's capitals starting at `top`.
        Returns (markup, bottom, lines)."""
        lines, cur = [], ""
        for word in text.split():
            trial = (cur + " " + word).strip()
            if cur and face.run(trial)[1] * size / face.upem > width:
                lines.append(cur)
                cur = word
            else:
                cur = trial
        lines.append(cur)
        base = top + face.cap * size / face.upem
        out, last = "", base
        for line in lines:
            paths, _ = self.k.text(face, line, size, x, base, colour, anchor)
            out += logo.path_markup(paths)
            last = base
            base += size * leading
        return out, last + 0.3 * size, lines

    def width(self, face, text, size):
        return face.run(text)[1] * size / face.upem

    @staticmethod
    def ring_bullet(x, y, r, colour):
        return f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r:.1f}" fill="none" stroke="{colour}" stroke-width="{r * 0.45:.2f}"/>'

    def pill(self, x, y, text, size, fill, colour, anchor="start"):
        """A rounded button with its label; (x, y) is its top-left (or top-centre). Returns (markup, box)."""
        face = self.k.label
        tw = self.width(face, text, size)
        padx, h = 0.9 * size, 2.1 * size
        w = tw + 2 * padx
        left = x - (w / 2 if anchor == "middle" else 0)
        paths, _ = self.k.text(face, text, size, left + padx, y + h / 2 + face.cap * size / face.upem / 2, colour)
        return (f'<rect x="{left:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" rx="{h / 2:.1f}" fill="{fill}"/>'
                + logo.path_markup(paths)), (left, y, left + w, y + h)

    def qr_box(self, x, y, q, colour, size):
        body = (f'<rect x="{x:.1f}" y="{y:.1f}" width="{q:.1f}" height="{q:.1f}" fill="none" stroke="{colour}" '
                f'stroke-width="{q * 0.012:.1f}" stroke-dasharray="{q * 0.05:.1f} {q * 0.035:.1f}"/>')
        for j, words in enumerate(("[QR code:", "address", "to come]")):
            paths, _ = self.k.text(self.k.body, words, size, x + q / 2, y + q / 2 + (j - 1) * 1.25 * size + 0.35 * size,
                                   colour, "middle")
            body += logo.path_markup(paths)
        return body

    def check(self, fg, bgs, where, minimum=4.5):
        for bg in bgs:
            self.k.check_text(fg, bg, where, minimum)

    # ------------------------------------------------------------------ files

    @staticmethod
    def inches(w, h):
        """A bled page's size in inches: the trimmed page plus BLEED on each side."""
        return (w + 2 * BLEED) / DPI, (h + 2 * BLEED) / DPI

    def save(self, rel, svg, *, gate_on=(), size=None, pdf=False, at2x=False, render=True, inches=None):
        """Write an SVG master (with `inches`, its root declares its physical size; its PNG and PDF
        are still rendered at its pixel size, at DPI)."""
        path = OUT / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        master = svg
        if inches:
            pixels = f'width="{size[0]:.0f}" height="{size[1]:.0f}"'
            if master.count(pixels) != 1:
                raise ValueError(f"{rel}: expected one {pixels} on the root")
            master = master.replace(pixels, f'width="{inches[0]:g}in" height="{inches[1]:g}in"', 1)
        path.write_text(master)
        self.written.append(str(path.relative_to(ROOT) if path.is_relative_to(ROOT) else path))
        for colour in gate_on:
            self.manifest.append({"file": rel, "background": colour})
        if self.out_dir and render:
            png = self.out_dir / Path(rel).with_suffix(".png")
            png.parent.mkdir(parents=True, exist_ok=True)
            image = logo.render(svg).convert("RGB")
            if size and image.size != size:
                raise ValueError(f"{rel}: rendered {image.size}, expected {size}")
            image.save(png, optimize=True, dpi=(DPI, DPI) if pdf else None)
            if pdf:
                image.save(png.with_suffix(".pdf"), "PDF", resolution=float(DPI), title=f"EquineSync {Path(rel).stem}",
                           creationDate=kit.SHEET_DATE, modDate=kit.SHEET_DATE)
            if at2x:
                w, h = image.size
                head, tail = svg.split(">", 1)
                big = head.replace(f'width="{w}" height="{h}"', f'width="{2 * w}" height="{2 * h}"', 1) + ">" + tail
                logo.render(big).convert("RGB").save(png.with_name(png.stem + "@2x.png"), optimize=True)

    def gate_copy(self, name, w, h, fill, defs, art, ends):
        """A logo-only copy of a piece the gate cannot judge whole (a second background, a
        button, a decorative rule): the same logo at the same place, on the background it sits
        on. It goes into contrast.json, so CI gates every tier 2 logo at 3:1."""
        svg = logo.svg_doc([], (0, 0, w, h), background=fill, width=w, height=round(h), extra=defs + art)
        self.save(f"gate/{name}.svg", svg, gate_on=ends, render=False)

    # ------------------------------------------------------------------ posts

    def posts(self):
        rows = []
        for template, label in COPY["posts"].items():
            for cw in POST_COLOURWAYS:
                c = mk.COLOURWAYS[cw]
                version = mk.version_of(c["logo"])
                fill, defs, gate_colours = mk.fill_of(c["bg"])
                ends = gate_colours
                for w, h in mk.POST_SIZES:
                    margin = 0.07 * w
                    horse = max(0.09 * w, self.m.min_horse("mark", c["logo"], mk.POST_SHOWN))
                    body, _ = self.m.put("mark", c["logo"], horse, w - margin, h - margin, 1, 1)
                    if label:
                        size = 0.034 * w
                        paths, box = self.k.text(self.k.label, label, size, margin, margin + size, c["text"][1])
                        body += logo.path_markup(paths)
                        rule, _ = self.m.rule(margin + 0.09 * w, box[3] + 0.025 * w, 0.18 * w, version["circuits"],
                                              version["circuits_opacity"], 0.003 * w)
                        body += rule
                        self.check(c["text"][1], ends, f"post {template} {cw} label")
                    else:  # the quote template: a large opening quotation mark in the circuit colour
                        paths, _ = self.k.text(self.k.wordmark, "“", 0.28 * w, margin, margin + 0.2 * w,
                                               version["circuits"])
                        body += f'<g opacity="{version["circuits_opacity"]:.3f}">' + logo.path_markup(paths) + "</g>"
                    rel = f"posts/{template}-{cw}-{w}x{h}.svg"
                    svg = self.m.doc(w, h, fill, defs, body)
                    self.save(rel, svg, gate_on=gate_colours, size=(w, h))
                    if h == 1350:
                        example = COPY["post_examples"].get(template)
                        rows.append((f"{template} · {cw}", svg, example, c["text"]))
        self.sheets["posts"] = rows

    # ------------------------------------------------------------------ sell sheets, flyer, poster

    def band(self, w, top_h):
        """The navy band across the top of a page (the Sidebar gradient): (markup, its colours,
        its defs). Its gradient runs over the band's own height."""
        g = mk.GRADIENTS["sidebar"]
        defs = f'<defs>{kit.gradient_def("band", g)}</defs>'
        return defs + f'<rect x="0" y="0" width="{w}" height="{top_h:.1f}" fill="url(#band)"/>', (g["from"], g["to"]), defs

    def print_page(self, w, h, band, content):
        """A trimmed page of w x h with a BLEED on every side: the band (drawn in the bleed's own
        coordinates, so it runs off the trim) and the content, laid out on the trimmed page."""
        W, H = w + 2 * BLEED, h + 2 * BLEED
        return logo.svg_doc([], (0, 0, W, H), background=logo.WHITE, width=W, height=H,
                            extra=band + f'<g transform="translate({BLEED} {BLEED})">{content}</g>')

    def page(self, w, h, body):
        return logo.svg_doc([], (0, 0, w, h), background=logo.WHITE, width=w, height=h, extra=body)

    def sell_sheets(self):
        rows = []
        w, h = LETTER
        M = 0.75 * DPI
        for audience, s in COPY["sheets"].items():
            # The heading first; the navy band then runs 0.45 in past it.
            mark, box = self.m.put("lockup-horizontal", "on-dark", 0.42 * DPI, M, 0.6 * DPI, 0, 0, shown=1)
            head, bottom, _ = self.para(self.k.wordmark, s["headline"], 0.4 * DPI, M, box[3] + 0.5 * DPI, w - 2 * M,
                                        logo.FROST, 1.15)
            sub, bottom, _ = self.para(self.k.body, s["subhead"], 0.18 * DPI, M, bottom + 0.28 * DPI, w - 2 * M,
                                       LAVENDER, 1.4)
            top_h = bottom + 0.45 * DPI
            band, band_ends, band_defs = self.band(w + 2 * BLEED, top_h + BLEED)  # runs into the bleed
            body = mark + head + sub
            self.gate_copy(f"sell-sheet-{audience}", w + 2 * BLEED, top_h + BLEED, "url(#band)", band_defs,
                           f'<g transform="translate({BLEED} {BLEED})">{mark}</g>', band_ends)
            self.check(logo.FROST, band_ends, f"sheet {audience} headline")
            self.check(LAVENDER, band_ends, f"sheet {audience} subhead")
            y = top_h + 0.55 * DPI
            for title, items in s["sections"]:
                paths, _ = self.k.text(self.k.label, title.upper(), 0.17 * DPI, M, y + 0.17 * DPI, MUTED)
                body += logo.path_markup(paths)
                y += 0.5 * DPI
                for i, item in enumerate(items):
                    size = 0.185 * DPI
                    if s["numbered"] == title:
                        paths, _ = self.k.text(self.k.label, f"{i + 1}.", size, M, y + size * 0.72, logo.DEEP_ICE)
                        body += logo.path_markup(paths)
                    else:
                        body += self.ring_bullet(M + 0.06 * DPI, y + size * 0.36, 0.035 * DPI, logo.DEEP_ICE)
                    text, bottom, _ = self.para(self.k.body, item, size, M + 0.32 * DPI, y, w - 2 * M - 0.32 * DPI, INK)
                    body += text
                    y = bottom + 0.16 * DPI
                y += 0.3 * DPI
            if s["note"]:
                lead, rest = s["note"]
                size = 0.185 * DPI
                text, bottom, _ = self.para(self.k.label, lead, size, M, y, w - 2 * M, INK)
                body += text
                text, bottom, _ = self.para(self.k.body, rest, size, M, bottom + 0.05 * DPI, w - 2 * M, INK)
                body += text
                y = bottom + 0.3 * DPI
            cta, cbox = self.pill(M, y + 0.1 * DPI, s["cta"], 0.17 * DPI, logo.NAVY, logo.FROST)
            body += cta
            self.check(logo.FROST, (logo.NAVY,), f"sheet {audience} button")
            foot = h - 1.6 * DPI
            if cbox[3] > foot - 0.2 * DPI:
                raise ValueError(f"sell sheet {audience}: the content runs into the footer")
            body += (f'<line x1="{M:.1f}" y1="{foot:.1f}" x2="{w - M:.1f}" y2="{foot:.1f}" '
                     f'stroke="{logo.SILVER}" stroke-width="3"/>')
            paths, _ = self.k.text(self.k.label, "EquineSync", 0.15 * DPI, M, foot + 0.45 * DPI, INK)
            body += logo.path_markup(paths)
            paths, _ = self.k.text(self.k.body, TAGLINE, 0.13 * DPI, M, foot + 0.72 * DPI, MUTED)
            body += logo.path_markup(paths)
            paths, _ = self.k.text(self.k.body, URL, 0.13 * DPI, M, foot + 0.97 * DPI, MUTED)
            body += logo.path_markup(paths)
            q = 1.1 * DPI
            body += self.qr_box(w - M - q, foot + 0.15 * DPI, q, MUTED, 0.075 * DPI)  # ends 0.35 in above the trim
            for c in (INK, MUTED, logo.DEEP_ICE):
                self.check(c, (logo.WHITE,), f"sheet {audience} body")
            svg = self.print_page(w, h, band, body)
            self.save(f"sell-sheets/{audience}.svg", svg, size=(w + 2 * BLEED, h + 2 * BLEED), pdf=True,
                      inches=self.inches(w, h))
            rows.append((audience, svg, None, ()))
        self.sheets["sell-sheets"] = rows

    def flyer_and_poster(self):
        rows = []
        f = COPY["flyer"]
        for name, (w, h) in (("flyer", LETTER), ("poster", TABLOID)):
            u = w / LETTER[0]  # scale from the letter layout
            M = 0.75 * DPI * u
            top_h = 0.52 * h
            band, band_ends, band_defs = self.band(w + 2 * BLEED, top_h + BLEED)  # runs into the bleed
            body = ""
            mark, box = self.m.put("lockup-horizontal", "on-dark", 0.55 * DPI * u, M, 0.8 * DPI * u, 0, 0, shown=1)
            body += mark
            self.gate_copy(name, w + 2 * BLEED, top_h + BLEED, "url(#band)", band_defs,
                           f'<g transform="translate({BLEED} {BLEED})">{mark}</g>', band_ends)
            text, bottom, _ = self.para(self.k.wordmark, f["headline"], 0.62 * DPI * u, M, box[3] + 1.0 * DPI * u,
                                        w - 2 * M, logo.FROST, 1.12)
            body += text
            if bottom > top_h - 0.4 * DPI * u:
                raise ValueError(f"{name}: the headline runs past the band")
            self.check(logo.FROST, band_ends, f"{name} headline")
            y = top_h + 0.7 * DPI * u
            for line in f["lines"]:
                size = 0.26 * DPI * u
                body += self.ring_bullet(M + 0.08 * DPI * u, y + size * 0.36, 0.05 * DPI * u, logo.DEEP_ICE)
                text, bottom, _ = self.para(self.k.body, line, size, M + 0.42 * DPI * u, y, w - 2 * M - 2.2 * DPI * u, INK)
                body += text
                y = bottom + 0.3 * DPI * u
            q = 1.7 * DPI * u
            qy = top_h + 0.65 * DPI * u
            body += self.qr_box(w - M - q, qy, q, MUTED, 0.11 * DPI * u)
            paths, _ = self.k.text(self.k.label, f["cta"], 0.17 * DPI * u, w - M - q / 2, qy + q + 0.35 * DPI * u, INK,
                                   "middle")
            body += logo.path_markup(paths)
            foot = h - 1.0 * DPI * u
            if y > foot - 0.2 * DPI * u:
                raise ValueError(f"{name}: the lines run into the footer")
            body += (f'<line x1="{M:.1f}" y1="{foot:.1f}" x2="{w - M:.1f}" y2="{foot:.1f}" stroke="{logo.SILVER}" '
                     f'stroke-width="{3 * u:.1f}"/>')
            paths, _ = self.k.text(self.k.body, f"{URL} · {TAGLINE}", 0.16 * DPI * u, M, foot + 0.45 * DPI * u, MUTED)
            body += logo.path_markup(paths)
            for c in (INK, MUTED, logo.DEEP_ICE):
                self.check(c, (logo.WHITE,), f"{name} body")
            svg = self.print_page(w, h, band, body)
            self.save(f"{name}.svg", svg, size=(w + 2 * BLEED, h + 2 * BLEED), pdf=True, inches=self.inches(w, h))
            rows.append((name, svg, None, ()))
        self.sheets["flyer-and-poster"] = rows

    # ------------------------------------------------------------------ letterhead and proposal

    def letterhead_body(self, w, h):
        M = 0.75 * DPI
        mark, _ = self.m.put("lockup-horizontal", "on-light", 0.3 * DPI, M, 0.55 * DPI, 0, 0, shown=1)
        self.letterhead_mark = mark
        foot = h - 0.6 * DPI
        paths, _ = self.k.text(self.k.body, COPY["letterhead_footer"], 0.11 * DPI, M, foot, MUTED)
        rule = (f'<line x1="{M:.1f}" y1="{foot - 0.3 * DPI:.1f}" x2="{w - M:.1f}" y2="{foot - 0.3 * DPI:.1f}" '
                f'stroke="{logo.SILVER}" stroke-width="3"/>')
        self.check(MUTED, (logo.WHITE,), "letterhead footer")
        return mark + rule + logo.path_markup(paths)

    def letterhead_and_proposal(self):
        w, h = LETTER
        M = 0.75 * DPI
        base = self.letterhead_body(w, h)
        svg = self.page(w, h, base)
        # Not gated: its divider rule is Glacier Silver, decoration under 3:1 on white, which the
        # gate would judge as an ink. The lockup is on-light on white, gated in the logo set.
        self.save("letterhead.svg", svg, size=(w, h), pdf=True, inches=(w / DPI, h / DPI))
        self.gate_copy("letterhead-and-proposal", w, h, logo.WHITE, "", self.letterhead_mark, (logo.WHITE,))
        rows = [("letterhead", svg, None, ())]
        p = COPY["proposal"]
        body = base
        text, y, _ = self.para(self.k.wordmark, p["title"], 0.3 * DPI, M, 1.6 * DPI, w - 2 * M, INK)
        body += text
        text, y, _ = self.para(self.k.body, p["meta"], 0.13 * DPI, M, y + 0.15 * DPI, w - 2 * M, MUTED)
        body += text
        y += 0.5 * DPI
        for title in p["sections"]:
            text, y, _ = self.para(self.k.label, title, 0.17 * DPI, M, y, w - 2 * M, INK)
            body += text
            filler = p["price"] if title == "Plan and price" else p["filler"]
            text, y, _ = self.para(self.k.body, filler, 0.14 * DPI, M, y + 0.12 * DPI, w - 2 * M, MUTED)
            body += text
            if title == "Plan and price":
                text, y, _ = self.para(self.k.body, p["price_note"], 0.14 * DPI, M, y + 0.06 * DPI, w - 2 * M, MUTED)
                body += text
            y += 0.45 * DPI
        text, y, _ = self.para(self.k.body, p["closing"], 0.14 * DPI, M, y + 0.2 * DPI, w - 2 * M, INK)
        body += text
        self.check(INK, (logo.WHITE,), "proposal")
        svg = self.page(w, h, body)
        self.save("proposal.svg", svg, size=(w, h), pdf=True, inches=(w / DPI, h / DPI))
        rows.append(("proposal", svg, None, ()))
        self.sheets["letterhead-and-proposal"] = rows

    # ------------------------------------------------------------------ deck

    def deck(self):
        w, h = SLIDE
        M = 0.07 * w
        d = COPY["deck"]
        rows = []
        dark = mk.fill_of("sidebar")
        mid = mk.fill_of("midnightIce")
        light = mk.fill_of("frost")
        specs = {}
        # title: the stacked lockup on the left third, the title and byline on the right
        lock, box = self.m.put("lockup-stacked", "on-dark", 0.22 * h, M + 0.12 * w, h / 2, 0.5, 0.5, shown=0.5)
        specs["title"] = (dark, lock, [(d["title"][0], self.k.wordmark, 0.075 * h, 0.4 * w, 0.42 * h, logo.FROST),
                                       (d["title"][1], self.k.body, 0.034 * h, 0.4 * w, 0.56 * h, LAVENDER)],
                          ("on-dark",))
        rule, _ = self.m.rule(M + 0.12 * w, 0.62 * h, 0.24 * w, logo.ICE, 1, 0.004 * h)
        specs["section"] = (mid, rule, [(d["section"][0], self.k.wordmark, 0.085 * h, M, 0.42 * h, logo.FROST)], ())
        corner, _ = self.m.put("mark", "on-light", 0.07 * h, w - M, h - M, 1, 1, shown=0.6)
        specs["content"] = (light, corner, [(d["content"][0], self.k.wordmark, 0.065 * h, M, 0.12 * h, INK),
                                            (d["content"][1], self.k.body, 0.045 * h, M, 0.3 * h, MUTED)],
                            ("on-light",))
        slot = 0.5 * w
        # The slot ends above the corner horse (its ink starts about 0.8 of the height down).
        shot = (f'<rect x="{w - M - slot:.1f}" y="{0.14 * h:.1f}" width="{slot:.1f}" height="{0.6 * h:.1f}" '
                f'fill="none" stroke="{MUTED}" stroke-width="2" stroke-dasharray="14 10"/>')
        paths, _ = self.k.text(self.k.body, d["feature"][2], 0.036 * h, w - M - slot / 2, 0.45 * h, MUTED, "middle")
        specs["feature"] = (light, corner + shot + logo.path_markup(paths),
                            [(d["feature"][0], self.k.wordmark, 0.065 * h, M, 0.3 * h, INK),
                             (d["feature"][1], self.k.body, 0.045 * h, M, 0.45 * h, MUTED)], ("on-light",))
        specs["pricing"] = (light, corner, [(d["pricing"][0], self.k.wordmark, 0.075 * h, M, 0.36 * h, INK),
                                            (d["pricing"][1], self.k.body, 0.045 * h, M, 0.52 * h, MUTED)],
                            ("on-light",))
        lock2, box2 = self.m.put("lockup-stacked", "on-dark", 0.24 * h, w / 2, 0.52 * h, 0.5, 1, shown=0.5)
        specs["closing"] = (dark, lock2, [(d["closing"][1], self.k.label, 0.04 * h, w / 2, 0.66 * h, logo.FROST),
                                          (f"{d['closing'][2]} · {d['closing'][3]}", self.k.body, 0.034 * h, w / 2,
                                           0.75 * h, LAVENDER)], ("on-dark",))
        for name, ((fill, defs, ends), art, texts, logos) in specs.items():
            words = ""
            boxes = []
            for text, face, size, x, top, colour in texts:
                anchor = "middle" if name == "closing" else "start"
                width = w - x - M if anchor == "start" else w - 2 * M
                if name == "feature":  # the words stop short of the screenshot slot
                    width = w - M - slot - 0.04 * w - x
                markup, bottom, lines = self.para(face, text, size, x, top, width, colour, 1.25, anchor)
                words += markup
                boxes.append((text, face is self.k.wordmark, face is self.k.label, size, x, top, width, bottom, colour,
                              anchor))
                self.check(colour, ends, f"deck {name}")
            bg_only = self.m.doc(w, h, fill, defs, art)
            svg = self.m.doc(w, h, fill, defs, art + words)
            whole = name in ("title", "closing", "content")
            self.save(f"deck/{name}.svg", svg, gate_on=ends if logos and whole else (), size=(w, h))
            if logos and not whole:
                self.gate_copy(f"deck-{name}", w, h, fill, defs, corner, ends)
            self.slides[name] = (bg_only, boxes)
            rows.append((name, svg, None, ()))
        self.sheets["deck"] = rows

    # ------------------------------------------------------------------ play graphic and ads

    def play_graphic(self):
        w, h = PLAY
        fill, defs, ends = mk.fill_of("midnightIce")
        lock, box = self.m.put("lockup-horizontal", "ice-on-dark", 0.16 * h, w / 2, 0.42 * h, 0.5, 0.5, shown=0.5)
        paths, _ = self.k.text(self.k.tagline, TAGLINE, 0.06 * h, w / 2, box[3] + 0.16 * h, logo.FROST, "middle")
        self.check(logo.FROST, ends, "play graphic")
        svg = self.m.doc(w, h, fill, defs, lock + logo.path_markup(paths))
        self.save("play-feature-graphic.svg", svg, gate_on=ends, size=(w, h))
        self.sheets.setdefault("ads", []).append(("play feature graphic", svg, None, ()))

    def ads(self):
        fill, defs, ends = mk.fill_of("sidebar")
        email = logo.EMAIL
        for name, (w, h, shown) in AD_SIZES.items():
            headline, cta = COPY["ads"][name]
            body = ""
            if name.startswith("meta"):
                M = 0.07 * w
                story = h > w  # the 1080x1920 story: clear of the app's top 250px and bottom 340px
                top, base = (mk.STORY_SAFE[0], h - mk.STORY_SAFE[1]) if story else (M - 0.04 * w, h - M)
                text, bottom, _ = self.para(self.k.wordmark, headline, (0.1 if story else 0.085) * w, M, top + 0.04 * w,
                                            w - 2 * M, logo.FROST, 1.12)
                button, bbox = self.pill(M, bottom + 0.05 * w, cta, 0.04 * w if story else 0.035 * w, logo.LILAC, INK)
                lock, box = self.m.put("lockup-stacked", "on-dark",
                                       max(0.2 * w, self.m.min_horse("lockup-stacked", "on-dark", shown)),
                                       w / 2, base, 0.5, 1, shown=shown)
                if box[1] < bbox[3] + 0.04 * w:
                    raise ValueError(f"ad {name}: the logo runs into the button")
                body, art = text + button + lock, lock
            else:
                body, art = self.small_ad(name, w, h, headline, cta, email, shown)
            self.check(logo.FROST, ends, f"ad {name}")
            self.check(email["tagline"], ends, f"ad {name} tagline")
            self.check(INK, (logo.LILAC,), f"ad {name} button")
            svg = self.m.doc(w, h, fill, defs, body)
            # Not gated: the button's label sits on the button, a second background the gate's
            # one-tile model cannot judge. The logo is a version gated on this gradient in the
            # kit and tier 1 (the email horse; on-dark), and the label is checked on the button.
            self.save(f"ads/{name}.svg", svg, size=(w, h), at2x=not name.startswith("meta"))
            self.gate_copy(f"ad-{name}", w, h, fill, defs, art, ends)
            self.sheets.setdefault("ads", []).append((name, svg, None, ()))

    def tagline_lines(self, x, top, size, colour, anchor, one_line=True):
        out, y = "", top
        for line in ([TAGLINE] if one_line else logo.TAGLINE):
            paths, box = self.k.text(self.k.tagline, line, size, x, y + self.k.tagline.cap * size / self.k.tagline.upem,
                                     colour, anchor)
            out += logo.path_markup(paths)
            y = box[3] + 0.45 * size
        return out, y

    def small_ad(self, name, w, h, headline, cta, version, shown):
        """The display ads: the one-colour lockup (floor 20px) with the tagline at 14px or more."""
        T = kit.TAGLINE_FLOOR
        if name == "300x250":
            M = 18
            lock, box = self.m.put("lockup-horizontal", "email", 30, M, M, 0, 0, shown=shown, version=version)
            tag, ty = self.tagline_lines(box[0], box[3] + 8, T, version["tagline"], "start")
            text, bottom, _ = self.para(self.k.wordmark, headline, 27, M, ty + 18, w - 2 * M, logo.FROST, 1.1)
            button, bbox = self.pill(M, h - M - 2.1 * 14, cta, 14, logo.LILAC, INK)
            if bottom > bbox[1] - 6:
                raise ValueError(f"ad {name}: the headline runs into the button")
            body, art, tagged = lock + tag + text + button, lock, True
        elif name == "728x90":
            M = 12
            lock, box = self.m.put("lockup-horizontal", "email", 26, M + 4, 16, 0, 0, shown=shown, version=version)
            tag, ty = self.tagline_lines(box[0], box[3] + 7, T, version["tagline"], "start")
            button, bbox = self.pill(w - M, (h - 2.1 * 15) / 2, cta, 15, logo.LILAC, INK)
            bw = bbox[2] - bbox[0]
            button, bbox = self.pill(w - M - bw, (h - 2.1 * 15) / 2, cta, 15, logo.LILAC, INK)
            left = max(box[2], self.k.text(self.k.tagline, TAGLINE, T, box[0], 0, version["tagline"])[1][2]) + 24
            text, bottom, lines = self.para(self.k.wordmark, headline, 24, left, 0, bbox[0] - left - 20, logo.FROST)
            if len(lines) > 1:
                raise ValueError(f"ad {name}: the headline does not fit on one line")
            text, bottom, _ = self.para(self.k.wordmark, headline, 24, left, h / 2 - 0.5 * 24 * 0.66, bbox[0] - left - 20,
                                        logo.FROST)
            body, art, tagged = lock + tag + text + button, lock, True
            if ty > h - 6:
                raise ValueError(f"ad {name}: the tagline runs off the ad")
        elif name == "160x600":
            M = 14
            # The mark alone, with the tagline beneath it, one phrase a line: the wordmark at its
            # 24px floor and with its clear space is wider than this ad.
            horse = 48
            mark, box = self.m.put("mark", "email", horse, w / 2, 44, 0.5, 0, shown=shown, version=version)
            tag, ty = self.tagline_lines(w / 2, box[3] + 22, T, version["tagline"], "middle", one_line=False)
            text, bottom, _ = self.para(self.k.wordmark, headline, 30, w / 2, ty + 60, w - 2 * M, logo.FROST, 1.1,
                                        "middle")
            button, bbox = self.pill(w / 2, h - M - 2.1 * 14 - 10, cta, 14, logo.LILAC, INK, "middle")
            if bottom > bbox[1] - 10:
                raise ValueError(f"ad {name}: the headline runs into the button")
            body, art, tagged = mark + tag + text + button, mark, True
        else:  # 320x50: the mark, the headline over the tagline, the button
            M = 6
            mark, box = self.m.put("mark", "email", 22, M + 2, (h - 22) / 2, 0, 0, shown=shown, version=version)
            button, bbox = self.pill(0, (h - 2.1 * 12) / 2, cta, 12, logo.LILAC, INK)
            bw = bbox[2] - bbox[0]
            button, bbox = self.pill(w - M - bw, (h - 2.1 * 12) / 2, cta, 12, logo.LILAC, INK)
            # At 320x50 the tagline cannot sit at its 14px floor beside the headline and the button
            # (it needs about 210px; 170px is left), so this one size carries no tagline (TAGLINE_EXEMPT).
            left = box[2] + 10
            text, bottom, lines = self.para(self.k.label, headline, 16, left, (h - 16 * 0.7) / 2, bbox[0] - left - 6,
                                            logo.FROST)
            if len(lines) > 1:
                raise ValueError(f"ad {name}: the headline does not fit on one line")
            body, art, tagged = mark + text + button, mark, False
        if tagged == (name in TAGLINE_EXEMPT):
            raise ValueError(f"ad {name}: carries a tagline only if it is not in TAGLINE_EXEMPT")
        return body, art

    # ------------------------------------------------------------------ editable files and overview

    def editable(self):
        """deck.pptx (each slide's art as its background, its words in editable boxes), and the
        letterhead and proposal as .docx. Needs python-pptx and python-docx."""
        from docx import Document
        from docx.shared import Inches, Pt, RGBColor
        from pptx import Presentation
        from pptx.dml.color import RGBColor as PRGB
        from pptx.enum.text import PP_ALIGN
        from pptx.util import Emu, Pt as PPt

        out = self.out_dir
        w, h = SLIDE
        prs = Presentation()
        prs.slide_width, prs.slide_height = Emu(12192000), Emu(6858000)  # 13.333 x 7.5 in
        emu = 12192000 / w
        (out / "deck").mkdir(parents=True, exist_ok=True)
        tmp = Path(tempfile.mkdtemp(dir=out / "deck", prefix="_backgrounds-"))  # this run's own folder
        for name, (bg_svg, boxes) in self.slides.items():
            png = tmp / f"{name}.png"
            logo.render(bg_svg).convert("RGB").save(png)
            slide = prs.slides.add_slide(prs.slide_layouts[6])
            slide.shapes.add_picture(str(png), 0, 0, prs.slide_width, prs.slide_height)
            for text, display, bold, size, x, top, width, bottom, colour, anchor in boxes:
                left = x - width / 2 if anchor == "middle" else x
                box = slide.shapes.add_textbox(Emu(round(left * emu)), Emu(round((top - 0.3 * size) * emu)),
                                               Emu(round(width * emu)), Emu(round((bottom - top + 0.8 * size) * emu)))
                frame = box.text_frame
                frame.word_wrap = True
                frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
                para = frame.paragraphs[0]
                para.alignment = PP_ALIGN.CENTER if anchor == "middle" else PP_ALIGN.LEFT
                run = para.add_run()
                run.text = text
                run.font.size = PPt(size * 7.5 * 72 / h)
                run.font.name = "Libre Bodoni" if display else "Source Sans 3"
                run.font.bold = bold
                run.font.color.rgb = PRGB.from_string(colour.lstrip("#"))
        prs.save(out / "deck.pptx")
        for name in self.slides:
            (tmp / f"{name}.png").unlink()
        tmp.rmdir()

        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn

        def brand_styles(doc):
            """Body in Source Sans 3, headings in Libre Bodoni, all in ink: not Word's theme fonts
            or its default heading blue (the theme-font links would override the names)."""
            for name, font, size, bold in (("Normal", "Source Sans 3", 11, False), ("Heading 1", "Libre Bodoni", 20, False),
                                           ("Heading 2", "Source Sans 3", 13, True)):
                style = doc.styles[name]
                style.font.name, style.font.size, style.font.bold = font, Pt(size), bold
                style.font.color.rgb = RGBColor.from_string(INK.lstrip("#"))
                fonts = style.element.get_or_add_rPr().get_or_add_rFonts()
                for attr in ("w:asciiTheme", "w:hAnsiTheme", "w:eastAsiaTheme", "w:cstheme"):
                    fonts.attrib.pop(qn(attr), None)
                fonts.set(qn("w:ascii"), font)
                fonts.set(qn("w:hAnsi"), font)

        def rule_under(paragraph):
            """The letterhead's divider: a Glacier Silver rule under the header's lockup."""
            border = OxmlElement("w:pBdr")
            bottom = OxmlElement("w:bottom")
            for key, value in (("w:val", "single"), ("w:sz", "6"), ("w:space", "8"), ("w:color", logo.SILVER.lstrip("#"))):
                bottom.set(qn(key), value)
            border.append(bottom)
            paragraph._p.get_or_add_pPr().append(border)

        def header_footer(doc):
            brand_styles(doc)
            section = doc.sections[0]
            section.page_width, section.page_height = Inches(8.5), Inches(11)
            section.left_margin = section.right_margin = Inches(0.75)
            mark = out / "letterhead-lockup.png"
            paths, box, unit = self.k.piece("lockup-horizontal", mk.version_of("on-light"))
            lw = (box[2] - box[0]) / unit * 0.3  # inches wide at a 0.3 in horse
            logo.render(logo.svg_doc(paths, box, width=round(lw * DPI), height=round(0.3 * DPI * (box[3] - box[1]) / unit))
                        ).save(mark)
            section.header.paragraphs[0].add_run().add_picture(str(mark), width=Inches(lw))
            rule_under(section.header.paragraphs[0])
            run = section.footer.paragraphs[0].add_run(COPY["letterhead_footer"])
            run.font.size, run.font.color.rgb = Pt(8), RGBColor.from_string(MUTED.lstrip("#"))
            return mark

        doc = Document()
        mark = header_footer(doc)
        doc.add_paragraph("")
        doc.save(out / "letterhead.docx")
        doc = Document()
        header_footer(doc)
        p = COPY["proposal"]
        doc.add_heading(p["title"], level=1)
        doc.add_paragraph(p["meta"])
        for title in p["sections"]:
            doc.add_heading(title, level=2)
            doc.add_paragraph(p["price"] if title == "Plan and price" else p["filler"])
            if title == "Plan and price":
                doc.add_paragraph(p["price_note"])
        doc.add_paragraph(p["closing"])
        doc.save(out / "proposal.docx")
        mark.unlink()

    def overview(self):
        from PIL import Image, ImageDraw, ImageFont
        font, small = ImageFont.load_default(size=24), ImageFont.load_default(size=18)
        for name, rows in self.sheets.items():
            thumbs = []
            for label, svg, example, colours in rows:
                if example:
                    width = float(svg.split('viewBox="')[1].split()[2])
                    m = 0.07 * width
                    head, tail = svg.rsplit("</svg>", 1)
                    t1, b1, _ = self.para(self.k.wordmark, example[0], 0.07 * width, m, 0.2 * width, width - 2 * m, colours[0])
                    t2, _, _ = self.para(self.k.body, example[1], 0.036 * width, m, b1 + 0.03 * width, width - 2 * m,
                                         colours[1], 1.35)
                    svg = head + t1 + t2 + "</svg>" + tail
                image = logo.render(svg).convert("RGB")
                long_side = 330 if name in ("sell-sheets", "flyer-and-poster", "letterhead-and-proposal") else 260
                scale = long_side / max(image.width, image.height)
                image = image.resize((max(1, round(image.width * scale)), max(1, round(image.height * scale))),
                                     Image.LANCZOS)
                thumbs.append((label, image))
            cols = 4 if len(thumbs) > 4 else len(thumbs)
            probe = ImageDraw.Draw(Image.new("RGB", (1, 1)))
            cell_w = round(max(max(t[1].width for t in thumbs), max(probe.textlength(t[0], font=small) for t in thumbs))) + 24
            n_rows = -(-len(thumbs) // cols)
            row_h = [max(t[1].height for t in thumbs[r * cols:(r + 1) * cols]) + 44 for r in range(n_rows)]
            title = f"EquineSync marketing, tier 2: {name}"
            sheet_w = max(cols * cell_w + 40, round(probe.textlength(title, font=font)) + 40)
            sheet = Image.new("RGB", (sheet_w, sum(row_h) + 80), "#F7F8FA")
            d = ImageDraw.Draw(sheet)
            d.text((20, 18), title, fill=INK, font=font)
            for i, (label, image) in enumerate(thumbs):
                x, y = 20 + (i % cols) * cell_w, 60 + sum(row_h[:i // cols])
                d.text((x, y), label, fill=MUTED, font=small)
                sheet.paste(image, (x, y + 24))
            path = OUT / f"overview-{name}.png"
            sheet.save(path, optimize=True)
            self.written.append(str(path.relative_to(ROOT)))


def build(args) -> int:
    out_dir = Path(args.out_dir).resolve() if args.out_dir else None
    if out_dir and out_dir.is_relative_to(ROOT):
        raise SystemExit("--out-dir must be outside the repository: the rendered files are not committed")
    if out_dir and not out_dir.parent.exists():
        raise SystemExit(f"{out_dir.parent} does not exist (is the drive mounted?)")
    t = Tier2(out_dir)
    t.posts()
    t.sell_sheets()
    t.flyer_and_poster()
    t.letterhead_and_proposal()
    t.deck()
    t.play_graphic()
    t.ads()
    if out_dir:
        t.editable()
    t.overview()
    (OUT / "contrast.json").write_text(json.dumps(t.manifest, indent=1) + "\n")
    print(f"wrote {len(t.written) + 1} files under {OUT.relative_to(ROOT)}"
          + (f" and renders under {out_dir}" if out_dir else ""))
    print(f"text colour checks: {len(t.k.pairs)}, lowest {min(r for *_, r in t.k.pairs):.2f}:1")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--out-dir", help="also write PNGs, PDFs and the editable files under this folder (outside the repository)")
    b.set_defaults(func=build)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
