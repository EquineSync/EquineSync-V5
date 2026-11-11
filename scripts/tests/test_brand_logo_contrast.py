"""Checks of the logo contrast measurement in scripts/brand_logo_contrast.py.

Run from repository root: python3 -m unittest discover -s scripts/tests -p test_brand_logo_contrast.py
The PNG cases need Pillow (pinned in backend/requirements.txt) and skip without it.
"""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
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
        self.assertEqual(main(["hex", "#B8AECF", "#FFFFFF", "--alpha", "0.65", "--min", "1.5"]), 0)

    def test_just_under_the_minimum_fails_and_never_prints_as_reaching_it(self):
        # #8989F9 on white is 2.9958:1, which rounds to 3.00.
        self.assertLess(contrast_ratio(parse_hex("#8989F9"), parse_hex("#FFFFFF")), 3.0)
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(main(["hex", "#8989F9", "#FFFFFF"]), 1)
        self.assertIn("2.99:1", out.getvalue())

    def test_bad_input_exits_2_not_1(self):
        with redirect_stderr(io.StringIO()):
            self.assertEqual(main(["hex", "#12345", "#FFFFFF"]), 2)
            self.assertEqual(main(["hex", "#232734", "#FFFFFF", "--alpha", "1.5"]), 2)
            self.assertEqual(main(["png", "/nonexistent/mark.png", "#FFFFFF"]), 2)


@unittest.skipIf(Image is None, "Pillow is not installed")
class PngContrastTests(unittest.TestCase):
    def make_png(self, folder, rows, name="mark.png"):
        """rows: list of (rgba, pixel count). Returns the path of a 1-px-high PNG."""
        width = sum(n for _, n in rows)
        image = Image.new("RGBA", (width, 1), (0, 0, 0, 0))
        x = 0
        for rgba, count in rows:
            for _ in range(count):
                image.putpixel((x, 0), rgba)
                x += 1
        path = Path(folder) / name
        image.save(path)
        return path

    def test_glow_and_stray_pixels_are_not_ink(self):
        with tempfile.TemporaryDirectory() as folder:
            path = self.make_png(folder, [
                ((0x23, 0x27, 0x34, 255), 200),  # outline
                ((0xB8, 0xAE, 0xCF, 166), 100),  # circuits at 65%
                ((0xB8, 0xAE, 0xCF, 20), 40),    # soft glow: below the ink floor
                ((0x10, 0x10, 0x10, 255), 1),    # stray pixel: under 0.5% of ink
            ])
            inks = measure_png(path, parse_hex("#FFFFFF"))
        self.assertEqual([g["colour"] for g in inks], ["#232734", "#B8AECF"])
        self.assertAlmostEqual(inks[0]["ratio"], 14.88, places=2)
        self.assertEqual(inks[1]["opacity"], 0.65)
        self.assertAlmostEqual(inks[1]["ratio"], 1.59, places=2)

    def test_same_artwork_passes_on_its_intended_background(self):
        with tempfile.TemporaryDirectory() as folder:
            path = self.make_png(folder, [((0xF7, 0xF8, 0xFA, 255), 60), ((0xB8, 0xAE, 0xCF, 166), 30)])
            inks = measure_png(path, parse_hex("#232734"))
            self.assertGreaterEqual(min(g["ratio"] for g in inks), 3.0)
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(["png", str(path), "#232734"]), 0)
                self.assertEqual(main(["png", str(path), "#FFFFFF"]), 1)

    def test_one_colour_at_two_opacities_is_two_inks(self):
        # Solid "Sync" and 65% circuits in the same lilac: the 65% lines must be judged at 65%.
        with tempfile.TemporaryDirectory() as folder:
            path = self.make_png(folder, [((0x8A, 0x80, 0xA8, 255), 20), ((0x8A, 0x80, 0xA8, 166), 60)])
            inks = measure_png(path, parse_hex("#2E3550"))
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(["png", str(path), "#2E3550"]), 1)
        self.assertEqual(sorted(g["opacity"] for g in inks), [0.65, 1.0])
        self.assertLess(min(g["ratio"] for g in inks), 3.0)

    def test_an_ink_drawn_wholly_faint_is_measured_not_dropped(self):
        # Circuits drawn at 43% everywhere: no steady opacity, judged at their strongest
        # pixels, and they fail.
        with tempfile.TemporaryDirectory() as folder:
            path = self.make_png(folder, [((0xF7, 0xF8, 0xFA, 255), 200), ((0xB8, 0xAE, 0xCF, 110), 60)])
            inks = measure_png(path, parse_hex("#2E3550"))
        faint = [g for g in inks if g["colour"] == "#B8AECF"]
        self.assertEqual(len(faint), 1)
        self.assertTrue(faint[0]["thin"])
        self.assertLess(faint[0]["ratio"], 3.0)

    def test_a_small_low_contrast_ink_is_not_dropped(self):
        # 1% of the ink is still measured.
        with tempfile.TemporaryDirectory() as folder:
            path = self.make_png(folder, [((0xF7, 0xF8, 0xFA, 255), 99), ((0x40, 0x46, 0x60, 255), 1)])
            inks = measure_png(path, parse_hex("#2E3550"))
        self.assertIn("#404660", [g["colour"] for g in inks])

    def test_below_minimum_rows_are_reported_but_do_not_fail(self):
        with tempfile.TemporaryDirectory() as folder:
            self.make_png(folder, [((0xF7, 0xF8, 0xFA, 255), 60), ((0xB8, 0xAE, 0xCF, 166), 30)], "ok.png")
            self.make_png(folder, [((0xB8, 0xAE, 0xCF, 110), 60)], "small.png")
            manifest = Path(folder) / "contrast.json"
            rows = [{"file": "ok.png", "background": "#232734"},
                    {"file": "small.png", "background": "#2E3550", "below_minimum": True}]
            manifest.write_text(json.dumps(rows))
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(main(["png", "--manifest", str(manifest)]), 0)
                rows[1].pop("below_minimum")
                manifest.write_text(json.dumps(rows))
                self.assertEqual(main(["png", "--manifest", str(manifest)]), 1)
        self.assertIn("below minimum size", out.getvalue())


if __name__ == "__main__":
    unittest.main()
