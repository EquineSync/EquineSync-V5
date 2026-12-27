"""docs/brand/marketing/tier2/ must draw only the copy the lead approved, and keep its promises.

Reads the committed files and scripts/build_brand_marketing_tier2.py's settings. The banner
test needs the builder's font libraries and skips without them (as in CI's brand job).
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import build_brand_marketing_tier2 as t2  # noqa: E402

OUT = ROOT / "docs/brand/marketing/tier2"
COPY_FILE = ROOT / "docs/brand/marketing/copy/tier-2-copy.md"
SVGS = sorted(str(p.relative_to(OUT)) for p in OUT.rglob("*.svg"))
try:
    import fontTools  # noqa: F401
    import uharfbuzz  # noqa: F401
    HAS_FONTS = True
except ImportError:
    HAS_FONTS = False
FORBIDDEN = ("certified", "certif", "guarantee", "hipaa", "secure", "compliant", "verified", "licensed", "vetted",
             "qualified", "health data", "health record", "free trial", "discount", "founder")


def strings(node):
    """Every string in the builder's COPY table."""
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for value in node.values():
            yield from strings(value)
    elif isinstance(node, (list, tuple)):
        for value in node:
            yield from strings(value)


def plain(markdown: str) -> str:
    """The copy file as words: no bold markers or code ticks, lines joined, spaces collapsed."""
    text = markdown.replace("**", "").replace("`", "")
    return re.sub(r"\s+", " ", text)


class Tier2CopyTests(unittest.TestCase):
    def test_every_string_drawn_is_in_the_approved_copy(self):
        copy = plain(COPY_FILE.read_text())
        for s in list(strings(t2.COPY)) + list(t2.ALSO_DRAWN):
            with self.subTest(s):
                self.assertIn(re.sub(r"\s+", " ", s), copy)

    def test_no_forbidden_word_is_drawn(self):
        for s in strings(t2.COPY):
            for word in FORBIDDEN:
                with self.subTest(s, word=word):
                    self.assertNotIn(word, s.lower())

    def test_no_price_is_drawn(self):
        for s in strings(t2.COPY):
            with self.subTest(s):
                self.assertNotRegex(s, r"\$\s?\d|\d+\s?(USD|/mo|per month|a month)")

    def test_qr_code_opens_the_web_address_and_contacts_are_placeholders(self):
        # The founder gave the QR address on 17 Dec 2026; test_brand_qr.py decodes every drawn code.
        self.assertEqual(t2.QR_TARGET, "https://www.equine-sync.com")
        for s in strings(t2.COPY):
            with self.subTest(s):
                self.assertNotRegex(s, r"@[a-z]|\(\d{3}\)|\d{3}[-.]\d{3}[-.]\d{4}")
                self.assertNotRegex(s.replace("www.equine-sync.com", ""), r"https?://|www\.")

    def test_the_approved_copy_records_the_lead_approval(self):
        self.assertIn("Approved by the lead, 15 Nov 2026", COPY_FILE.read_text())


class Tier2FilesTests(unittest.TestCase):
    def test_the_set_is_complete(self):
        self.assertEqual(len([s for s in SVGS if s.startswith("posts/")]),
                         len(t2.COPY["posts"]) * len(t2.POST_COLOURWAYS) * 2)
        self.assertEqual(sorted(s for s in SVGS if s.startswith("sell-sheets/")),
                         sorted(f"sell-sheets/{a}.svg" for a in t2.COPY["sheets"]))
        self.assertEqual(sorted(s for s in SVGS if s.startswith("deck/")),
                         sorted(f"deck/{n}.svg" for n in t2.COPY["deck"]))
        self.assertEqual(sorted(s for s in SVGS if s.startswith("ads/")), sorted(f"ads/{n}.svg" for n in t2.AD_SIZES))
        for single in ("flyer.svg", "poster.svg", "letterhead.svg", "proposal.svg", "play-feature-graphic.svg"):
            self.assertIn(single, SVGS)

    def test_gated_files_are_the_single_background_ones_with_a_logo(self):
        gated = {row["file"] for row in json.loads((OUT / "contrast.json").read_text())}
        expected = {s for s in SVGS if s.startswith(("posts/", "gate/"))} | {"play-feature-graphic.svg"} | \
            {"deck/title.svg", "deck/closing.svg", "deck/content.svg"}
        self.assertEqual(gated, expected)

    def test_every_logo_not_gated_whole_has_a_gate_copy(self):
        # The ads, sell sheets, flyer, poster, letterhead (and the proposal on it) and the deck's
        # feature and pricing slides are gated through a logo-only copy on their own background.
        copies = {s for s in SVGS if s.startswith("gate/")}
        expected = {f"gate/ad-{n}.svg" for n in t2.AD_SIZES} | \
            {f"gate/sell-sheet-{a}.svg" for a in t2.COPY["sheets"]} | \
            {"gate/flyer.svg", "gate/poster.svg", "gate/letterhead-and-proposal.svg",
             "gate/deck-feature.svg", "gate/deck-pricing.svg"}
        self.assertEqual(copies, expected)

    def test_print_pieces_are_us_letter_or_tabloid_at_300_dpi(self):
        for rel in ("letterhead.svg", "proposal.svg"):
            with self.subTest(rel):
                self.assertIn('width="8.5in" height="11in"', (OUT / rel).read_text().split(">", 1)[0])
        # The pieces with a band carry 0.125 in of bleed on each side and declare their size in inches.
        bled = [("flyer.svg", "8.75in", "11.25in"), ("poster.svg", "11.25in", "17.25in")] + \
            [(f"sell-sheets/{a}.svg", "8.75in", "11.25in") for a in t2.COPY["sheets"]]
        for rel, w, h in bled:
            with self.subTest(rel):
                self.assertIn(f'width="{w}" height="{h}"', (OUT / rel).read_text().split(">", 1)[0])
        self.assertEqual(t2.BLEED, 37.5)
        self.assertEqual(t2.LETTER, (2550, 3300))
        self.assertEqual(t2.TABLOID, (3300, 5100))

    def test_only_the_smallest_ad_drops_the_tagline(self):
        self.assertEqual(t2.TAGLINE_EXEMPT, {"320x50"})

    @unittest.skipUnless(HAS_FONTS, "needs uharfbuzz and fonttools, as the builder does")
    def test_every_banner_tagline_reaches_its_floor(self):
        import build_brand_kit as kit
        import build_brand_logo_set as logo
        import build_brand_marketing as mk
        k = kit.Kit()
        versions = [(logo.EMAIL, 20)] + [(v, mk.FLOORS[f]) for _, f, v in mk.BANNER_VERSIONS.values()]
        for name, (w, h, safe, shown) in kit.BANNERS.items():
            for version, floor in versions:
                with self.subTest(name):
                    _, _, horse, tagline, _ = k.banner_logo(version, w, h, safe, shown, floor)
                    self.assertGreaterEqual(tagline, kit.TAGLINE_FLOOR - 1e-6)
                    self.assertGreaterEqual(horse, floor)

    def test_out_dir_must_be_outside_the_repository(self):
        with self.assertRaises(SystemExit):
            t2.main(["build", "--out-dir", str(ROOT / "tmp-tier2")])


if __name__ == "__main__":
    unittest.main()
