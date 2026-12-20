#!/usr/bin/env python3
"""Build EquineSync's one-page press and partner sheet (US Letter, 0.125 in bleed, 300 dpi).

Every word drawn comes from section 3 of docs/brand/marketing/copy/launch-materials.md, word for
word (scripts/tests/test_brand_press_sheet.py checks it). The look is the public site's lilac:
a Lilac Atmosphere band with ink words and the one-colour logo (the logo README's rule for that
gradient), then white with ink body text and Deep Ice labels.

The repository is public, so the master in docs/brand/marketing/press/ carries the placeholder
"[Founder name]". Pass --founder-name with --out-dir (outside the repository) for the copy that
is sent out; that name is never written under docs/.

  python scripts/build_brand_press_sheet.py build
  python scripts/build_brand_press_sheet.py build --out-dir /Volumes/EquineSync/Evidence/2026-12-20-press-sheet \\
      --founder-name "<name>"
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
import build_brand_marketing_tier2 as tier2  # noqa: E402

ROOT = logo.ROOT
OUT = logo.DOCS / "marketing" / "press"
DPI, BLEED = tier2.DPI, tier2.BLEED
W, H = tier2.LETTER
INK, MUTED = mk.APP["ink"], mk.APP["inkMuted"]
LILAC_MIST = logo.LILAC_ATMOSPHERE[1]
FOUNDER_PLACEHOLDER = "[Founder name]"
URL = "www.equine-sync.com"
TAGLINE = " ".join(logo.TAGLINE)
# The one-colour logo on Lilac Atmosphere, with "Sync" in deep lilac (as the kit's Pearl banner).
LOGO_VERSION = dict(logo.VERSIONS["mono-dark"], equine=INK, sync=logo.LILAC_DEEP, tagline=INK)

# Every string drawn, word for word from the approved copy (section 3).
COPY = {
    "headline": "EquineSync. Every Horse. Every Task. In Sync.",
    "one_line": "EquineSync is one shared record for everyone who cares for a horse: owners, riders, barns, "
                "trainers, vets and farriers.",
    "what": ("What It Is",
             "EquineSync keeps one record of what was planned, what was done and what changed for every horse. "
             "The barn records the day's work once, and the owner's view is drawn from that same entry. Trainers "
             "run lessons, training and shows from it. Vets and farriers see only the horses shared with them, "
             "and their orders stay in their words. It runs on iPhone, iPad, Android and the web, and it works in "
             "the barn with no signal."),
    "apart": ("What Sets It Apart", [
        ("The horse comes first.", "A vet's or farrier's order stays theirs, and wellness notes are observations, "
                                   "never a score or a diagnosis."),
        ("Owners and barns read the same record.", "One entry, two views."),
        ("The horse's story stays whole.", "The care history goes with the horse when it moves barns or changes "
                                           "hands."),
        ("Built for real barn life.", "It works with no signal, and work is never recorded twice."),
        ("AI proposes. A person decides.", "Drafts show their evidence, and nothing is saved until someone "
                                           "reviews it."),
    ]),
    "why": ("Why It Was Built", [
        "It started with me standing in the barn aisle, looking at Valencia and wishing she could tell me how her "
        "training was going.",
        "I knew I couldn't be the only owner who felt that frustration: no communication, no accountability, no "
        "transparency, and no reason to trust.",
        "I built EquineSync because the people who care for our horses should be on the same page as the people "
        "who love them.",
    ]),
    "credit_role": "Founder",
    "facts": [
        ("Who It Is For", "barn owners and managers · barn staff · horse owners · riders and their families · "
                          "trainers and instructors · vets, farriers and other service providers"),
        ("Available On", "the App Store and Google Play [store links: to come], and on the web at "
                         "www.equine-sync.com"),
        ("Fast Facts", "Website www.equine-sync.com · Founded [Year] · Based in [City, State]"),
        ("Press Contact", "press@equine-sync.com"),
        ("Logos and Screenshots", "[Press kit address: to come]"),
    ],
    "about": ("About EquineSync",
              "EquineSync is one shared record for everyone who cares for a horse. Barns, owners, riders, trainers, "
              "vets and farriers record and read the same care history, on iPhone, iPad, Android and the web, even "
              "where the barn has no signal. Built by horse owners for the people who care for horses. "
              "www.equine-sync.com"),
}
ALSO_DRAWN = ("EquineSync", TAGLINE, URL)


def strings(founder: str = FOUNDER_PLACEHOLDER) -> list[str]:
    """Every string the sheet draws (the tests compare these with the copy file)."""
    out = [COPY["headline"], COPY["one_line"], *COPY["what"], COPY["apart"][0], COPY["why"][0],
           COPY["about"][0], COPY["about"][1], COPY["credit_role"], founder, *ALSO_DRAWN]
    for lead, rest in COPY["apart"][1]:
        out += [lead, rest]
    out += COPY["why"][1]
    for label, value in COPY["facts"]:
        out += [label, value]
    return out


class PressSheet:
    def __init__(self, founder: str):
        self.t = tier2.Tier2(None)
        self.k, self.m = self.t.k, self.t.m
        self.founder = founder
        self.lowest = 99.0

    def check(self, fg, bgs, where):
        for bg in bgs:
            self.k.check_text(fg, bg, where)
        self.lowest = min(self.lowest, *(r for *_, r in self.k.pairs[-len(bgs):]))

    def rich(self, runs, size, x, top, width, colour, leading):
        """A paragraph whose words come in more than one face, as (face, text) runs, wrapped to
        `width`. Returns (markup, bottom)."""
        words = [(face, w) for face, text in runs for w in text.split()]
        space = self.t.width(self.k.body, " ", size)
        lines, cur, cur_w = [], [], 0.0
        for face, w in words:
            ww = self.t.width(face, w, size)
            if cur and cur_w + space + ww > width:
                lines.append(cur)
                cur, cur_w = [], 0.0
            cur_w += (space if cur else 0) + ww
            cur.append((face, w, ww))
        lines.append(cur)
        base = top + self.k.body.cap * size / self.k.body.upem
        out, last = "", base
        for line in lines:
            cx = x
            for face, w, ww in line:
                paths, _ = self.k.text(face, w, size, cx, base, colour)
                out += logo.path_markup(paths)
                cx += ww + space
            last = base
            base += size * leading
        return out, last + 0.3 * size

    def label(self, text, x, y, colour=logo.DEEP_ICE):
        size = 0.145 * DPI
        paths, _ = self.k.text(self.k.label, text, size, x, y + size * 0.72, colour)
        return logo.path_markup(paths), y + 0.3 * DPI

    def build(self):
        t, M = self.t, 0.6 * DPI
        g = mk.GRADIENTS["lilacAtmosphere"]
        band_ends = (g["from"], g["to"])
        size, lead = 0.142 * DPI, 1.36

        # The band: logo, headline, one line. It runs 0.3 in past the last line, into the bleed.
        mark, box = self.m.put("lockup-horizontal", "mono-dark", 0.36 * DPI, M, 0.45 * DPI, 0, 0, shown=1,
                               version=LOGO_VERSION)
        head, bottom, _ = t.para(self.k.wordmark, COPY["headline"], 0.3 * DPI, M, box[3] + 0.32 * DPI, W - 2 * M,
                                 INK, 1.15)
        line, bottom, _ = t.para(self.k.body, COPY["one_line"], 0.165 * DPI, M, bottom + 0.18 * DPI, W - 2 * M,
                                 INK, 1.36)
        top_h = bottom + 0.26 * DPI
        self.check(INK, band_ends, "band words")
        defs = f'<defs>{kit.gradient_def("band", g)}</defs>'
        band = defs + f'<rect x="0" y="0" width="{W + 2 * BLEED}" height="{top_h + BLEED:.1f}" fill="url(#band)"/>'
        body = mark + head + line

        # Two columns: what it is and what sets it apart; the founder's words on the right.
        gap = 0.35 * DPI
        left_w = 0.54 * (W - 2 * M - gap)
        rx = M + left_w + gap
        right_w = W - M - rx

        y = top_h + 0.28 * DPI
        text, y = self.label(COPY["what"][0], M, y)
        body += text
        text, bottom, _ = t.para(self.k.body, COPY["what"][1], size, M, y, left_w, INK, lead)
        body += text
        y = bottom + 0.28 * DPI
        text, y = self.label(COPY["apart"][0], M, y)
        body += text
        ind = 0.24 * DPI
        for first, rest in COPY["apart"][1]:
            body += t.ring_bullet(M + 0.05 * DPI, y + size * 0.36, 0.03 * DPI, logo.DEEP_ICE)
            text, bottom = self.rich([(self.k.label, first), (self.k.body, rest)], size, M + ind, y, left_w - ind,
                                     INK, lead)
            body += text
            y = bottom + 0.13 * DPI
        left_end = y

        y = top_h + 0.28 * DPI
        text, y = self.label(COPY["why"][0], rx, y)
        body += text
        pad = 0.2 * DPI
        panel_top, inner = y - 0.04 * DPI, ""
        qy = panel_top + pad
        italic = logo.tagline_italic(500)
        for sentence in COPY["why"][1]:
            text, bottom, _ = t.para(italic, sentence, 0.155 * DPI, rx + pad, qy, right_w - 2 * pad, INK, 1.36)
            inner += text
            qy = bottom + 0.13 * DPI
        text, bottom, _ = t.para(self.k.label, f"{self.founder}, {COPY['credit_role']}", 0.145 * DPI, rx + pad,
                                 qy + 0.02 * DPI, right_w - 2 * pad, INK)
        inner += text
        panel_bottom = bottom + pad
        body += (f'<rect x="{rx:.1f}" y="{panel_top:.1f}" width="{right_w:.1f}" '
                 f'height="{panel_bottom - panel_top:.1f}" rx="{0.1 * DPI:.1f}" fill="{LILAC_MIST}"/>') + inner
        self.check(INK, (LILAC_MIST,), "quote")
        (who_label, who), *grid = COPY["facts"]
        text, y = self.label(who_label, rx, panel_bottom + 0.28 * DPI)
        body += text
        text, bottom, _ = t.para(self.k.body, who, size, rx, y, right_w, INK, lead)
        body += text
        right_end = bottom + 0.13 * DPI

        # The facts, in a two-by-two grid across the page.
        y = max(left_end, right_end) + 0.12 * DPI
        body += self.rule(M, y)
        y += 0.24 * DPI
        cell = (W - 2 * M - gap) / 2
        for row in (grid[:2], grid[2:]):
            ends = []
            for i, (label, value) in enumerate(row):
                x = M + i * (cell + gap)
                text, vy = self.label(label, x, y)
                body += text
                text, bottom, _ = t.para(self.k.body, value, size, x, vy, cell, INK, lead)
                body += text
                ends.append(bottom)
            y = max(ends) + 0.17 * DPI

        # About EquineSync, full width, above the footer.
        body += self.rule(M, y)
        y += 0.24 * DPI
        text, y = self.label(COPY["about"][0], M, y)
        body += text
        text, bottom, _ = t.para(self.k.body, COPY["about"][1], size, M, y, W - 2 * M, INK, lead)
        body += text

        foot = H - 0.72 * DPI
        if bottom > foot - 0.15 * DPI:
            raise ValueError(f"press sheet: the content runs into the footer ({bottom:.0f} > {foot - 0.15 * DPI:.0f})")
        body += self.rule(M, foot)
        base = foot + 0.33 * DPI
        paths, _ = self.k.text(self.k.label, "EquineSync", 0.14 * DPI, M, base, INK)
        body += logo.path_markup(paths)
        paths, _ = self.k.text(self.k.body, TAGLINE, 0.14 * DPI, W / 2, base, MUTED, "middle")
        body += logo.path_markup(paths)
        paths, _ = self.k.text(self.k.body, URL, 0.14 * DPI, W - M, base, MUTED, "end")
        body += logo.path_markup(paths)
        for colour in (INK, MUTED, logo.DEEP_ICE):
            self.check(colour, (logo.WHITE,), "page words")
        return t.print_page(W, H, band, body), band_ends, defs, mark, top_h

    @staticmethod
    def rule(x, y):
        return (f'<line x1="{x:.1f}" y1="{y:.1f}" x2="{W - x:.1f}" y2="{y:.1f}" '
                f'stroke="{logo.SILVER}" stroke-width="3"/>')


def build(args) -> int:
    founder = args.founder_name or FOUNDER_PLACEHOLDER
    if args.founder_name and not args.out_dir:
        raise SystemExit("--founder-name needs --out-dir outside the repository: the repository is public")
    out = Path(args.out_dir).resolve() if args.out_dir else None
    if out and out.is_relative_to(ROOT):  # checked before anything is drawn or written
        raise SystemExit("--out-dir must be outside the repository")
    sheet = PressSheet(founder)
    svg, band_ends, defs, mark, top_h = sheet.build()
    size = (round(W + 2 * BLEED), round(H + 2 * BLEED))
    pixels = f'width="{W + 2 * BLEED:.0f}" height="{H + 2 * BLEED:.0f}"'
    inches = tier2.Tier2.inches(W, H)
    if not args.founder_name:  # the master and its logo gate copy, with the placeholder
        OUT.mkdir(parents=True, exist_ok=True)
        if svg.count(pixels) != 1:
            raise ValueError(f"expected one {pixels} on the root")
        (OUT / "press-sheet.svg").write_text(svg.replace(pixels, f'width="{inches[0]:g}in" height="{inches[1]:g}in"', 1))
        gate = logo.svg_doc([], (0, 0, W + 2 * BLEED, top_h + BLEED), background="url(#band)", width=W + 2 * BLEED,
                            height=round(top_h + BLEED), extra=defs + f'<g transform="translate({BLEED} {BLEED})">{mark}</g>')
        (OUT / "gate-press-sheet.svg").write_text(gate)
        manifest = [{"file": "gate-press-sheet.svg", "background": c} for c in band_ends]
        (OUT / "contrast.json").write_text(json.dumps(manifest, indent=1) + "\n")
        print(f"wrote {OUT.relative_to(ROOT)}/press-sheet.svg, gate-press-sheet.svg, contrast.json")
    if args.out_dir:
        out.mkdir(parents=True, exist_ok=True)
        image = logo.render(svg).convert("RGB")
        if image.size != size:
            raise ValueError(f"rendered {image.size}, expected {size}")
        stem = "press-sheet" if not args.founder_name else "press-sheet-named"
        image.save(out / f"{stem}.png", optimize=True, dpi=(DPI, DPI))
        image.save(out / f"{stem}.pdf", "PDF", resolution=float(DPI), title="EquineSync press sheet",
                   creationDate=kit.SHEET_DATE, modDate=kit.SHEET_DATE)
        print(f"rendered {out / stem}.png and .pdf")
    print(f"text colour checks: {len(sheet.k.pairs)}, lowest {sheet.lowest:.2f}:1")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--out-dir")
    b.add_argument("--founder-name")
    args = p.parse_args(argv)
    return build(args)


if __name__ == "__main__":
    sys.exit(main())
