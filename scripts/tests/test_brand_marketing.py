"""docs/brand/marketing/ must agree with its builder and keep its promises.

Reads the committed files and scripts/build_brand_marketing.py's settings; renders nothing.
Needs only the standard library.
"""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import build_brand_marketing as mk  # noqa: E402
from brand_logo_contrast import contrast_ratio, parse_hex  # noqa: E402

OUT = ROOT / "docs/brand/marketing"
TOKENS = json.loads((ROOT / "docs/brand/brand-colors.json").read_text())
MANIFEST = json.loads((OUT / "contrast.json").read_text())
TEXT = json.loads((OUT / "text-contrast.json").read_text())
SVGS = sorted(str(p.relative_to(OUT)) for p in OUT.rglob("*.svg")
              if p.relative_to(OUT).parts[0] not in ("tier2", "tier3", "animation"))  # each has its own builder and tests
try:
    import PIL  # noqa: F401
    HAS_PIL = True
except ImportError:
    HAS_PIL = False
try:  # the builder's own drawing needs these; CI's brand job installs only Pillow and resvg
    import fontTools  # noqa: F401
    import uharfbuzz  # noqa: F401
    HAS_FONTS = True
except ImportError:
    HAS_FONTS = False


def token_hexes(node):
    if isinstance(node, dict):
        for value in node.values():
            if isinstance(value, str) and value.startswith("#"):
                yield value
            else:
                yield from token_hexes(value)


def washed(rel):
    """Style c's cover and inner slides and its stories carry only the faded horse."""
    return (rel.startswith("carousel/c/") and not rel.split("/")[-1].split("-1080")[0].endswith("closing")) \
        or rel.startswith("stories/c-")


class MarketingTests(unittest.TestCase):
    def test_the_set_is_complete(self):
        self.assertEqual(len([s for s in SVGS if s.startswith("carousel/")]), 3 * 6 * 3 * 2)
        self.assertEqual(len([s for s in SVGS if s.startswith("stories/")]), 3 * 6)
        self.assertEqual(len([s for s in SVGS if s.startswith("highlights/")]), 2 * 6)
        self.assertEqual(len([s for s in SVGS if s.startswith("social/")]), 4 + 3 * 4)
        self.assertEqual(len([s for s in SVGS if s.startswith("print/")]), 2 * 2)

    def test_every_logo_file_is_gated_and_no_faded_horse_is(self):
        gated = {row["file"] for row in MANIFEST}
        for rel in SVGS:
            with self.subTest(rel):
                if washed(rel) or rel.endswith("-back.svg"):
                    self.assertNotIn(rel, gated)
                else:
                    self.assertIn(rel, gated)

    def test_every_text_background_reaches_4_5(self):
        rows = {row["file"]: row for row in TEXT["rows"]}
        expected = [s for s in SVGS if s.startswith(("carousel/", "stories/")) or s.endswith("-back.svg")]
        self.assertEqual(sorted(rows), sorted(expected))
        for rel, row in rows.items():
            for colour, ratio in row["lowest"].items():
                with self.subTest(rel, colour=colour):
                    self.assertGreaterEqual(ratio, 4.5)

    def test_style_c_opacity_is_the_one_measured(self):
        self.assertEqual(set(TEXT["wash_opacity"]), set(mk.COLOURWAYS))
        for cw, opacity in TEXT["wash_opacity"].items():
            with self.subTest(cw):
                self.assertGreaterEqual(opacity, mk.WASH_FLOOR)
                self.assertLessEqual(opacity, mk.WASH_CAP)
                svg = (OUT / f"carousel/c/{cw}-cover-1080x1350.svg").read_text()
                self.assertIn(f'<g opacity="{opacity:.3f}">', svg)

    def test_every_colour_is_a_token(self):
        tokens = set(token_hexes(TOKENS)) | {"#FFFFFF"}
        colours = []
        for c in mk.COLOURWAYS.values():
            colours += list(c["text"]) + [c["wash"]] + ([] if c["bg"] in mk.GRADIENTS else [c["bg"]])
        for bg, _, version in mk.BANNER_VERSIONS.values():
            colours += [v for v in version.values() if isinstance(v, str)] + ([] if bg in mk.GRADIENTS else [bg])
        for bg, _ in mk.AVATARS.values():
            colours += [] if bg in mk.GRADIENTS else [bg]
        for colour in colours:
            with self.subTest(colour):
                self.assertIn(colour, tokens)

    def test_no_platinum_ink_soft_or_amber_text(self):
        # The app's equine-platinum and equine-inkSoft (#9A98A8) and equine-amber (#B5894A)
        # are never text colours (docs/brand/brand-colors.json, appText.about).
        tailwind = (ROOT / "frontend/tailwind.config.js").read_text()
        banned = {"#9A98A8", "#B5894A"}
        for name in ("inkSoft", "platinum", "amber"):
            self.assertRegex(tailwind, rf"{name}:\s*'(#9A98A8|#B5894A)'")
        text = [colour for c in mk.COLOURWAYS.values() for colour in c["text"]]
        text += [colour for spec in mk.CARD_DESIGNS.values() for colour in spec["back"][1:]]
        text += [v[key] for _, _, v in mk.BANNER_VERSIONS.values() for key in ("equine", "sync", "tagline")]
        for colour in text:
            with self.subTest(colour):
                self.assertNotIn(colour.upper(), banned)

    def test_text_colours_read_on_their_background_ends(self):
        for cw, c in mk.COLOURWAYS.items():
            ends = mk.GRADIENTS[c["bg"]] if c["bg"] in mk.GRADIENTS else {"from": c["bg"], "to": c["bg"]}
            for colour in c["text"]:
                for end in (ends["from"], ends["to"]):
                    with self.subTest(cw, colour=colour, end=end):
                        self.assertGreaterEqual(contrast_ratio(parse_hex(colour), parse_hex(end)), 4.5)

    def test_cards_carry_the_founders_words(self):
        # Each card line is the founder's own words exactly, spacing included (copy/business-card.md);
        # the QR target stays a placeholder until the founder gives an address.
        card = (OUT / "copy/business-card.md").read_text()
        quote = next(line for line in card.splitlines() if line.startswith("> "))
        for line in mk.CARD_LINES[:4]:
            with self.subTest(line):
                self.assertIn(f"/ {line} /", f"{quote} /")
        self.assertEqual(mk.CARD_LINES[4], mk.URL)
        self.assertIn("[QR code: address to come]", card)
        builder = Path(mk.__file__).read_text()
        self.assertIn('("[QR code:", "address", "to come]")', builder)

    def test_print_colours_are_a_labelled_draft(self):
        doc = json.loads((OUT / "print/print-colours.json").read_text())
        self.assertTrue(doc["status"].startswith("draft"))
        self.assertIn("proof", doc["status"])
        self.assertIn("Pantone", doc["pantone"])
        names = {row["hex"] for row in doc["colours"]}
        for group in ("core", "accent", "extended"):
            for value in TOKENS[group].values():
                if isinstance(value, dict) and "hex" in value:
                    with self.subTest(value["hex"]):
                        self.assertIn(value["hex"], names)

    @unittest.skipUnless(HAS_FONTS, "needs uharfbuzz and fonttools, as the builder does")
    def test_a_stacked_lockup_under_its_width_floor_is_refused(self):
        m = mk.Marketing(None)
        floor = m.min_horse("lockup-stacked", "on-dark", mk.POST_SHOWN)
        m.put("lockup-stacked", "on-dark", floor, 540, 900, 0.5, 1)  # at its floor: placed
        with self.assertRaisesRegex(ValueError, "wide as shown, under its 200px floor"):
            m.put("lockup-stacked", "on-dark", floor - 5, 540, 900, 0.5, 1)

    @unittest.skipUnless(HAS_FONTS, "needs uharfbuzz and fonttools, as the builder does")
    def test_a_card_logo_past_the_safe_line_is_refused(self):
        # 0.42 in is the size the first review found crossing the safe line.
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(mk, "OUT", Path(tmp)), mock.patch.object(mk, "CARD_HORSE", 0.42 * mk.DPI):
            with self.assertRaisesRegex(ValueError, "crosses the safe line"):
                mk.Marketing(None).cards()

    @unittest.skipUnless(HAS_FONTS, "needs uharfbuzz and fonttools, as the builder does")
    def test_a_one_colour_lockup_under_its_width_floor_is_refused(self):
        # The narrowest banner lockup is about 228px as shown; a floor just above it must refuse.
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(mk, "OUT", Path(tmp)), mock.patch.object(mk, "MONO_LOCKUP_FLOOR", 229):
            m = mk.Marketing(None)
            m.sheets["social"] = []
            with self.assertRaisesRegex(ValueError, "under the one-colour lockup's 229px"):
                m.banners()
        m = mk.Marketing(None)
        with self.assertRaisesRegex(ValueError, "under the one-colour lockup's 180px"):
            m.put("lockup-horizontal", "mono-dark", 170 / 8.07 / mk.POST_SHOWN, 540, 900, 0.5, 1)

    def test_card_masters_declare_their_print_size(self):
        for rel in [s for s in SVGS if s.startswith("print/business-card-")]:
            with self.subTest(rel):
                root = (OUT / rel).read_text().split(">", 1)[0]
                self.assertIn('width="3.75in" height="2.25in"', root)
                self.assertIn('viewBox="0.000 0.000 1125.000 675.000"', root)

    @unittest.skipUnless(HAS_PIL, "needs Pillow, as the builder does")
    def test_print_colours_are_kept_without_the_cmyk_profile(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            (out / "print").mkdir()
            committed = (OUT / "print/print-colours.json").read_text()
            (out / "print/print-colours.json").write_text(committed)
            with mock.patch.object(mk, "OUT", out), mock.patch.object(mk, "ROOT", out), \
                    mock.patch.object(mk, "CMYK_PROFILE", out / "missing.icc"):
                mk.Marketing.print_colours(mock.Mock(written=[]))
            self.assertEqual((out / "print/print-colours.json").read_text(), committed)

    def test_png_folder_must_be_outside_the_repository(self):
        with self.assertRaises(SystemExit):
            mk.main(["build", "--png-dir", str(ROOT / "tmp-png")])


if __name__ == "__main__":
    unittest.main()
