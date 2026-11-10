"""Checks of the logo contrast measurement in scripts/brand_logo_contrast.py.

Run from repository root: python3 -m unittest discover -s scripts/tests -p test_brand_logo_contrast.py
The PNG cases need Pillow (pinned in backend/requirements.txt) and skip without it.
"""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from brand_logo_contrast import blend, contrast_ratio, main, measure_png, parse_hex  # noqa: E402

try:
    from PIL import Image
except ImportError:  # pragma: no cover - depends on the environment
    Image = None


class HexContrastTests(unittest.TestCase):
    def test_extremes_and_symmetry(self):
        self.assertAlmostEqual(contrast_ratio((0, 0, 0), (255, 255, 255)), 21.0, places=2)
        self.assertAlmostEqual(contrast_ratio((255, 255, 255), (255, 255, 255)), 1.0, places=2)
        a, b = parse_hex("#232734"), parse_hex("#FFFFFF")
        self.assertEqual(contrast_ratio(a, b), contrast_ratio(b, a))

    def test_brand_pairs_match_the_readme(self):
        cases = {
            ("#232734", "#FFFFFF"): 14.88,
            ("#F7F8FA", "#232734"): 14.00,
            ("#F7F8FA", "#2E3550"): 11.35,
            ("#6E5A99", "#FFFFFF"): 5.86,
            ("#232734", "#B8AECF"): 7.08,
        }
        for (fg, bg), expected in cases.items():
            with self.subTest(fg=fg, bg=bg):
                self.assertAlmostEqual(contrast_ratio(parse_hex(fg), parse_hex(bg)), expected, places=2)

    def test_partial_opacity_blends_before_measuring(self):
        shown = blend(parse_hex("#B8AECF"), parse_hex("#FFFFFF"), 0.65)
        self.assertEqual(shown, parse_hex("#D1CAE0"))
        self.assertAlmostEqual(contrast_ratio(shown, parse_hex("#FFFFFF")), 1.59, places=2)

    def test_short_hex_and_bad_input(self):
        self.assertEqual(parse_hex("#fff"), (255, 255, 255))
        with self.assertRaises(ValueError):
            parse_hex("#12345")

    def test_exit_status_follows_the_minimum(self):
        self.assertEqual(main(["hex", "#232734", "#FFFFFF"]), 0)
        self.assertEqual(main(["hex", "#B8AECF", "#FFFFFF", "--alpha", "0.65"]), 1)
        self.assertEqual(main(["--min", "1.5", "hex", "#B8AECF", "#FFFFFF", "--alpha", "0.65"]), 0)


@unittest.skipIf(Image is None, "Pillow is not installed")
class PngContrastTests(unittest.TestCase):
    def make_png(self, folder, rows):
        """rows: list of (rgba, pixel count). Returns the path of a 1-px-high PNG."""
        width = sum(n for _, n in rows)
        image = Image.new("RGBA", (width, 1), (0, 0, 0, 0))
        x = 0
        for rgba, count in rows:
            for _ in range(count):
                image.putpixel((x, 0), rgba)
                x += 1
        path = Path(folder) / "mark.png"
        image.save(path)
        return path

    def test_glow_and_edge_pixels_are_not_ink(self):
        with tempfile.TemporaryDirectory() as folder:
            path = self.make_png(folder, [
                ((0x23, 0x27, 0x34, 255), 60),   # outline
                ((0xB8, 0xAE, 0xCF, 166), 30),   # circuits at 65%
                ((0xB8, 0xAE, 0xCF, 8), 40),     # soft glow: below the ink floor
                ((0x10, 0x10, 0x10, 255), 1),    # stray pixel: under 2% of ink
            ])
            groups = measure_png(path, parse_hex("#FFFFFF"))
        self.assertEqual([g["colour"] for g in groups], ["#232734", "#B8AECF"])
        self.assertAlmostEqual(groups[0]["ratio"], 14.88, places=2)
        self.assertEqual(groups[1]["opacity"], 0.65)
        self.assertAlmostEqual(groups[1]["ratio"], 1.59, places=2)

    def test_same_artwork_passes_on_its_intended_background(self):
        with tempfile.TemporaryDirectory() as folder:
            path = self.make_png(folder, [((0xF7, 0xF8, 0xFA, 255), 60), ((0xB8, 0xAE, 0xCF, 166), 30)])
            groups = measure_png(path, parse_hex("#232734"))
            self.assertGreaterEqual(min(g["ratio"] for g in groups), 3.0)
            self.assertEqual(main(["png", str(path), "#232734"]), 0)
            self.assertEqual(main(["png", str(path), "#FFFFFF"]), 1)


if __name__ == "__main__":
    unittest.main()
