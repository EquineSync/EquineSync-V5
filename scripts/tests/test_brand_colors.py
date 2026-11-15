"""docs/brand/brand-colors.json must agree with the sources it copies.

Palette, gradients and status labels come from docs/BRAND_AND_LOGO_GUIDE.md, logo colours
from scripts/build_brand_logo_set.py and app text colours from frontend/tailwind.config.js.
Needs only the standard library.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import build_brand_logo_set as logo  # noqa: E402
from brand_logo_contrast import contrast_ratio, parse_hex  # noqa: E402

TOKENS = json.loads((ROOT / "docs/brand/brand-colors.json").read_text())
GUIDE = (ROOT / "docs/BRAND_AND_LOGO_GUIDE.md").read_text()
TAILWIND = (ROOT / "frontend/tailwind.config.js").read_text()
HEX = re.compile(r"^#[0-9A-F]{6}$")


def walk(node, path=()):
    """Yield (path, key, value) for every colour value in the tokens file."""
    if isinstance(node, dict):
        for key, value in node.items():
            if isinstance(value, str) and value.startswith("#"):
                yield path, key, value
            else:
                yield from walk(value, path + (key,))


class BrandColourTokenTests(unittest.TestCase):
    def test_every_colour_is_an_upper_case_six_digit_hex(self):
        found = list(walk(TOKENS))
        self.assertGreater(len(found), 40)
        for path, key, value in found:
            self.assertRegex(value, HEX, ".".join(path + (key,)))

    def test_palette_matches_the_guide_tables(self):
        # | Midnight Graphite | `#232734` | Sidebar bg, ... (a status label row has a second colour)
        rows = dict(re.findall(r"^\| ([A-Z][A-Za-z ]+?) \| `(#[0-9A-F]{6})` \| (?!`)", GUIDE, re.M))
        for group in ("core", "accent", "text", "semantic", "extended"):
            for key, token in TOKENS[group].items():
                if key == "about":
                    continue
                with self.subTest(f"{group}.{key}"):
                    self.assertEqual(rows.get(token["name"]), token["hex"])

    def test_gradients_match_the_guide(self):
        lines = dict((name, (a, b)) for name, a, b in
                     re.findall(r"^- \*\*([A-Za-z ]+):\*\* `(#[0-9A-F]{6}) → (#[0-9A-F]{6})`", GUIDE, re.M))
        gradients = {k: v for k, v in TOKENS["gradients"].items() if k != "about"}
        self.assertEqual(len(gradients), 5)
        for key, gradient in gradients.items():
            # The guide gives no direction; 180 is the kit's choice, recorded in "about".
            with self.subTest(key):
                self.assertEqual(lines.get(gradient["name"]), (gradient["from"], gradient["to"]))
                self.assertEqual(gradient["angle"], 180)

    def test_status_labels_match_the_guide(self):
        # | Warning | `#F1ECF8`, edge `#6B4FA0` | `#4A2C82` | Dot | ...
        rows = {}
        for name, fill, edge, text in re.findall(
                r"^\| (\w+) \| `(#[0-9A-F]{6})`(?: \(solid\))?(?:, edge `(#[0-9A-F]{6})`)? \| `(#[0-9A-F]{6})` \|",
                GUIDE, re.M):
            rows[name] = (fill, edge or None, text)
        self.assertEqual(len(TOKENS["statusLabels"]), 8)
        for key, label in TOKENS["statusLabels"].items():
            name = label.get("guideName", key.capitalize())
            with self.subTest(key):
                self.assertEqual(rows.get(name), (label["fill"], label.get("edge"), label["text"]))

    def test_extended_palette_is_the_founders_four_families(self):
        ext = {k: v for k, v in TOKENS["extended"].items() if k != "about"}
        self.assertEqual(len(ext), 11)
        self.assertEqual({v["family"] for v in ext.values()}, {"Ice", "Lagoon", "Eucalyptus", "Pearl"})
        white = parse_hex("#FFFFFF")
        # Each deep shade is for text on light: 4.5:1 or more on white and on its own family's mist.
        for deep, mist in (("deepIce", "iceMist"), ("deepLagoon", "lagoonMist"), ("deepEucalyptus", "eucalyptusMist")):
            with self.subTest(deep):
                d = parse_hex(ext[deep]["hex"])
                self.assertGreaterEqual(contrast_ratio(d, white), 4.5)
                self.assertGreaterEqual(contrast_ratio(d, parse_hex(ext[mist]["hex"])), 4.5)
        # A colour whose use says "Not for text" really is under 3:1 on white.
        for key, token in ext.items():
            if "Not for text" in token["use"]:
                with self.subTest(key):
                    self.assertLess(contrast_ratio(parse_hex(token["hex"]), white), 3.0)

    def test_extended_colours_match_the_logo_builder(self):
        ext = TOKENS["extended"]
        for key, const in (("iceMist", "ICE_MIST"), ("deepIce", "DEEP_ICE"), ("midnightIce", "MIDNIGHT_ICE"),
                           ("lagoon", "LAGOON"), ("lagoonMist", "LAGOON_MIST"), ("deepLagoon", "DEEP_LAGOON"),
                           ("eucalyptusMist", "EUCALYPTUS_MIST"), ("deepEucalyptus", "DEEP_EUCALYPTUS"),
                           ("pearl", "PEARL")):
            with self.subTest(key):
                self.assertEqual(getattr(logo, const), ext[key]["hex"])
        self.assertEqual(logo.ICE, TOKENS["accent"]["ice"]["hex"])

    def test_every_colour_a_logo_version_uses_is_a_token(self):
        # Every ink and every background of every logo version and variation is an approved colour.
        tokens = {value for _, _, value in walk(TOKENS)}
        tokens |= {"#FFFFFF", "#2E3448"}  # white, and the app sidebar's navy the README names
        inks = [v for version in list(logo.VERSIONS.values()) + [logo.EMAIL] for k, v in version.items()
                if isinstance(v, str)]
        for version, backgrounds in logo.VARIATIONS.values():
            inks += [v for v in version.values() if isinstance(v, str)] + list(backgrounds)
        for backgrounds in logo.INTENDED.values():
            inks += backgrounds
        for colour in inks:
            with self.subTest(colour):
                self.assertIn(colour, tokens)

    def test_logo_colours_match_the_logo_builder(self):
        tokens = TOKENS["logo"]
        on_light, on_dark = logo.VERSIONS["on-light"], logo.VERSIONS["on-dark"]
        self.assertEqual(tokens["deepLilac"]["hex"], on_light["circuits"])
        self.assertEqual(tokens["deepLilac"]["hex"], on_light["sync"])
        self.assertEqual(tokens["ink"]["hex"], on_light["equine"])
        self.assertEqual(tokens["outlineOnLight"]["hex"], on_light["outline"])
        self.assertEqual(tokens["outlineOnDark"]["hex"], on_dark["outline"])
        self.assertEqual(tokens["circuitsOnDark"]["hex"], on_dark["circuits"])
        self.assertEqual(tokens["circuitsOnDark"]["opacity"], on_dark["circuits_opacity"])
        builder = Path(logo.__file__).read_text()
        self.assertIn(f'stop-color="{tokens["ringTop"]["hex"]}"', builder)
        self.assertIn(f'stop-color="{tokens["ringBottom"]["hex"]}"', builder)

    def test_gradient_ends_are_the_backgrounds_the_logos_are_measured_on(self):
        g = {k: v for k, v in TOKENS["gradients"].items() if k != "about"}
        self.assertTrue({g["sidebar"]["from"], g["sidebar"]["to"]} <= set(logo.INTENDED["on-dark"]))
        self.assertTrue({g["frost"]["from"], g["frost"]["to"]} <= set(logo.INTENDED["on-light"]))
        self.assertTrue({g["lilacAtmosphere"]["from"], g["lilacAtmosphere"]["to"]} <= set(logo.INTENDED["mono-dark"]))
        # Every channel moves the same way between the ends, so the ends bound the gradient.
        for key, gradient in g.items():
            a, b = parse_hex(gradient["from"]), parse_hex(gradient["to"])
            steps = {(y > x) - (y < x) for x, y in zip(a, b)} - {0}
            self.assertEqual(len(steps), 1, key)

    def test_app_text_colours_match_tailwind_and_read_at_4_5(self):
        for key, token in TOKENS["appText"].items():
            if key == "about":
                continue
            name = token["token"].removeprefix("equine-")
            with self.subTest(key):
                match = re.search(rf"^\s+{name}:\s+'(#[0-9A-Fa-f]{{6}})'", TAILWIND, re.M)
                self.assertIsNotNone(match, name)
                self.assertEqual(match.group(1).upper(), token["hex"])
        white, navy = parse_hex("#FFFFFF"), parse_hex(TOKENS["core"]["navy"]["hex"])
        app = TOKENS["appText"]
        for key in ("ink", "inkMuted", "clay"):
            self.assertGreaterEqual(contrast_ratio(parse_hex(app[key]["hex"]), white), 4.5, key)
        self.assertGreaterEqual(contrast_ratio(parse_hex(app["lavender"]["hex"]), navy), 4.5)


if __name__ == "__main__":
    unittest.main()
