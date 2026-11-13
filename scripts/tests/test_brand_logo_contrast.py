"""Checks of the logo contrast measurement in scripts/brand_logo_contrast.py.

Run from repository root: python3 -m unittest discover -s scripts/tests -p test_brand_logo_contrast.py
The PNG cases need Pillow (pinned in backend/requirements.txt) and the SVG cases also
resvg-py; each skips without them.
"""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from brand_logo_contrast import blend, contrast_ratio, main, measure_png, measure_svg, parse_hex  # noqa: E402

try:
    from PIL import Image
except ImportError:  # pragma: no cover - depends on the environment
    Image = None
try:
    import resvg_py
except ImportError:  # pragma: no cover - depends on the environment
    resvg_py = None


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
        with redirect_stdout(io.StringIO()):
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

    def test_manifest_gates_every_row(self):
        with tempfile.TemporaryDirectory() as folder:
            self.make_png(folder, [((0xF7, 0xF8, 0xFA, 255), 60), ((0xB8, 0xAE, 0xCF, 166), 30)], "ok.png")
            manifest = Path(folder) / "contrast.json"
            rows = [{"file": "ok.png", "background": "#232734"}]
            manifest.write_text(json.dumps(rows))
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(["file", "--manifest", str(manifest)]), 0)
                rows.append({"file": "ok.png", "background": "#FFFFFF"})
                manifest.write_text(json.dumps(rows))
                self.assertEqual(main(["file", "--manifest", str(manifest)]), 1)

    def test_manifest_base_points_at_another_folder(self):
        # docs/brand/contrast.json names files in frontend/public/brand through "base".
        with tempfile.TemporaryDirectory() as folder:
            served = Path(folder) / "public" / "brand"
            served.mkdir(parents=True)
            self.make_png(served, [((0xF7, 0xF8, 0xFA, 255), 60)], "ok.png")
            docs = Path(folder) / "docs" / "brand"
            docs.mkdir(parents=True)
            manifest = docs / "contrast.json"
            manifest.write_text(json.dumps({"base": "../../public/brand",
                                            "rows": [{"file": "ok.png", "background": "#232734"}]}))
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(main(["file", "--manifest", str(manifest)]), 0)
        self.assertIn("| `ok.png` |", out.getvalue())


@unittest.skipIf(Image is None or resvg_py is None, "Pillow or resvg-py is not installed")
class SvgContrastTests(unittest.TestCase):
    def write_svg(self, folder, body, name="art.svg"):
        path = Path(folder) / name
        path.write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">' + body + "</svg>")
        return path

    def test_every_opacity_of_a_colour_is_measured_however_small(self):
        # Solid lilac text and a 65% line that is only 6% of the lilac, on Slate Navy.
        with tempfile.TemporaryDirectory() as folder:
            path = self.write_svg(folder, '<rect x="0" y="0" width="100" height="47" fill="#B8AECF"/>'
                                          '<rect x="0" y="60" width="100" height="3" fill="#B8AECF" fill-opacity="0.65"/>')
            inks = measure_svg(path, parse_hex("#2E3550"))
        self.assertEqual(sorted(g["opacity"] for g in inks), [0.65, 1.0])
        self.assertAlmostEqual(min(g["ratio"] for g in inks), 3.37, places=2)

    def test_a_faint_ink_beside_a_solid_one_fails(self):
        with tempfile.TemporaryDirectory() as folder:
            path = self.write_svg(folder, '<rect x="0" y="0" width="100" height="80" fill="#B8AECF"/>'
                                          '<rect x="0" y="90" width="100" height="5" fill="#B8AECF" fill-opacity="0.5"/>')
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(["file", str(path), "#2E3550"]), 1)

    def test_a_tile_is_not_ink_and_inks_are_judged_on_it(self):
        with tempfile.TemporaryDirectory() as folder:
            path = self.write_svg(folder, '<rect x="0" y="0" width="100" height="100" fill="#232734" data-field="tile"/>'
                                          '<circle cx="50" cy="50" r="20" fill="#F7F8FA"/>')
            inks = measure_svg(path, parse_hex("#232734"))
        self.assertEqual([(g["colour"], g["on"]) for g in inks], [("#F7F8FA", "#232734")])
        self.assertAlmostEqual(inks[0]["ratio"], 14.00, places=2)

    def test_an_ink_matching_the_background_fails(self):
        with tempfile.TemporaryDirectory() as folder:
            path = self.write_svg(folder, '<rect x="0" y="0" width="100" height="60" fill="#FFFFFF"/>'
                                          '<rect x="0" y="70" width="100" height="20" fill="#232734"/>')
            inks = measure_svg(path, parse_hex("#232734"))
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(["file", str(path), "#232734"]), 1)
        self.assertAlmostEqual(min(g["ratio"] for g in inks), 1.0, places=2)

    def test_an_ink_in_the_tile_colour_fails(self):
        # Lilac bars on a lilac tile are invisible: the tile goes, the bars stay and fail.
        with tempfile.TemporaryDirectory() as folder:
            path = self.write_svg(folder, '<rect x="0" y="0" width="100" height="100" fill="#B8AECF" data-field="tile"/>'
                                          '<circle cx="50" cy="30" r="15" fill="#232734"/>'
                                          '<rect x="10" y="60" width="80" height="10" fill="#B8AECF"/>')
            inks = measure_svg(path, parse_hex("#B8AECF"))
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(["file", str(path), "#B8AECF"]), 1)
        self.assertAlmostEqual(min(g["ratio"] for g in inks), 1.0, places=2)

    def test_inks_are_judged_on_the_tile_not_the_page(self):
        # #6E5A99 on white is 5.85:1, but it sits on a #5E4A89 tile: 1.27:1.
        with tempfile.TemporaryDirectory() as folder:
            path = self.write_svg(folder, '<rect x="0" y="0" width="100" height="100" fill="#5E4A89" data-field="tile"/>'
                                          '<circle cx="50" cy="50" r="20" fill="#6E5A99"/>')
            inks = measure_svg(path, parse_hex("#FFFFFF"))
        self.assertAlmostEqual(inks[0]["ratio"], 1.27, places=2)

    def test_ink_off_the_tile_is_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            path = self.write_svg(folder, '<rect x="0" y="0" width="50" height="100" fill="#232734" data-field="tile"/>'
                                          '<rect x="40" y="40" width="40" height="20" fill="#F7F8FA"/>')
            with redirect_stderr(io.StringIO()):
                self.assertEqual(main(["file", str(path), "#232734"]), 2)

    def test_a_tile_must_be_one_solid_rect(self):
        with tempfile.TemporaryDirectory() as folder:
            path = self.write_svg(folder, '<circle cx="50" cy="50" r="50" fill="#232734" data-field="tile"/>'
                                          '<circle cx="50" cy="50" r="20" fill="#F7F8FA"/>')
            with redirect_stderr(io.StringIO()):
                self.assertEqual(main(["file", str(path), "#232734"]), 2)

    def test_a_tile_that_is_not_what_lies_under_the_ink_is_refused(self):
        # White ink on a graphite tile marker, on a white page; each variant makes the real
        # underlay something other than the declared tile, so the file must be refused.
        tile = '<rect x="0" y="0" width="100" height="100" fill="#232734" data-field="tile"{extra}/>'
        ink = '<rect x="30" y="30" width="40" height="40" fill="#FFFFFF"/>'
        cases = {
            "in defs": "<defs>" + tile.format(extra="") + "</defs>" + ink,
            "drawn over the ink": ink + tile.format(extra=""),
            "recoloured by CSS": "<style>rect{fill:#FFFFFF}</style>" + tile.format(extra="") + ink,
            "faded by a group": '<g opacity=".05">' + tile.format(extra="") + "</g>" + ink,
            "moved by a group": '<g transform="scale(.2)">' + tile.format(extra="") + "</g>" + ink,
            "stroked another colour": tile.format(extra=' stroke="#FFFFFF" stroke-width="100"') + ink,
        }
        for name, body in cases.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as folder:
                path = self.write_svg(folder, body)
                with redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
                    self.assertEqual(main(["file", str(path), "#FFFFFF"]), 2)

    GRADIENT = ('<defs><linearGradient id="g" x1="0" y1="0" x2="0" y2="1">'
                '<stop offset="0" stop-color="#000000"{a}/><stop offset="1" stop-color="#FFFFFF"{a}/>'
                '</linearGradient></defs><rect x="0" y="0" width="100" height="100" fill="url(#g)" data-field="tile"/>')

    def test_a_gradient_tile_judges_each_ink_on_the_colours_beneath_it(self):
        # Black at the top to white at the bottom: white ink near the top passes, the same
        # ink near the bottom fails, though both sit on "the tile".
        top = '<rect x="10" y="5" width="80" height="10" fill="#FFFFFF"/>'
        bottom = '<rect x="10" y="85" width="80" height="10" fill="#FFFFFF"/>'
        with tempfile.TemporaryDirectory() as folder:
            high = self.write_svg(folder, self.GRADIENT.format(a="") + top, "top.svg")
            low = self.write_svg(folder, self.GRADIENT.format(a="") + bottom, "bottom.svg")
            inks = measure_svg(high, parse_hex("#000000"))
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(["file", str(high), "#000000"]), 0)
                self.assertEqual(main(["file", str(low), "#000000"]), 1)
        self.assertEqual([g["colour"] for g in inks], ["#FFFFFF"])
        # The lowest ratio is on the lightest tile pixel under the ink, not on either end.
        lightest = parse_hex(inks[0]["on"])
        self.assertEqual(inks[0]["on"], inks[0]["tile_range"][0])
        self.assertAlmostEqual(inks[0]["ratio"], contrast_ratio((255, 255, 255), lightest), places=6)
        self.assertGreater(lightest[0], 0)
        self.assertLess(inks[0]["ratio"], 21.0)

    def test_the_brand_gradient_bounds_the_end_colours(self):
        # On the Sidebar gradient, the 65% circuits lie between their ratios on its two ends.
        body = ('<defs><linearGradient id="s" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#232734"/>'
                '<stop offset="1" stop-color="#2E3550"/></linearGradient></defs>'
                '<rect x="0" y="0" width="100" height="100" fill="url(#s)" data-field="tile"/>'
                '<rect x="5" y="5" width="90" height="90" fill="#B8AECF" fill-opacity="0.65"/>')
        with tempfile.TemporaryDirectory() as folder:
            inks = measure_svg(self.write_svg(folder, body), parse_hex("#232734"))
        on_navy = contrast_ratio(blend((0xB8, 0xAE, 0xCF), (0x2E, 0x35, 0x50), 166 / 255), (0x2E, 0x35, 0x50))
        on_graphite = contrast_ratio(blend((0xB8, 0xAE, 0xCF), (0x23, 0x27, 0x34), 166 / 255), (0x23, 0x27, 0x34))
        self.assertEqual(len(inks), 1)
        self.assertGreaterEqual(inks[0]["ratio"], on_navy - 0.01)
        self.assertLess(inks[0]["ratio"], on_graphite)

    def test_a_see_through_or_missing_gradient_tile_is_refused(self):
        ink = '<rect x="30" y="30" width="40" height="40" fill="#FFFFFF"/>'
        cases = {
            "see-through stops": self.GRADIENT.format(a=' stop-opacity="0.5"') + ink,
            "no such gradient": '<rect x="0" y="0" width="100" height="100" fill="url(#none)" data-field="tile"/>' + ink,
            "gradient faded by the rect": self.GRADIENT.format(a="").replace(
                'data-field="tile"', 'opacity="0.5" data-field="tile"') + ink,
        }
        for name, body in cases.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as folder:
                path = self.write_svg(folder, body)
                with redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
                    self.assertEqual(main(["file", str(path), "#000000"]), 2)

    def test_a_tile_that_is_dark_only_under_the_ink_is_refused(self):
        # A near-white ink on a white page, given a dark backing exactly where it sits: judged
        # pixel by pixel it would read about 19:1 for something that shows at about 1:1. Every
        # case puts an edge in the rendered tile, however the SVG spells it.
        band_ink = '<rect x="10" y="40" width="80" height="20" fill="#F8F8F8"/>'
        tile = '<rect x="0" y="0" width="100" height="100" fill="url(#g)" data-field="tile"/>'

        def gradient(stops, attrs=""):
            return (f'<defs><linearGradient id="g" x1="0" y1="0" x2="0" y2="1"{attrs}>'
                    + "".join(f'<stop offset="{o}" stop-color="{c}"/>' for o, c in stops)
                    + "</linearGradient></defs>")
        white, black = "#FFFFFF", "#000000"
        band = [(0, white), (0.4, white), (0.4, black), (0.6, black), (0.6, white), (1, white)]
        cases = {
            "a hard-stopped band": gradient(band) + tile + band_ink,
            "a dark end stopped short": (gradient([(0.2, black), (0.2, white)]) + tile
                                         + '<rect x="0" y="0" width="100" height="20" fill="#F8F8F8"/>'),
            "a pattern": ('<defs><pattern id="g" width="100" height="100" patternUnits="userSpaceOnUse">'
                          '<rect width="100" height="100" fill="#FFFFFF"/><rect y="40" width="100" height="20" '
                          'fill="#000000"/></pattern></defs>' + tile + band_ink),
            "a reflected gradient, single-quoted": (
                "<defs><linearGradient id='g' x1='0' y1='0' x2='0' y2='50' gradientUnits='userSpaceOnUse' "
                "spreadMethod='reflect'><stop offset='0' stop-color='#FFFFFF'/><stop offset='0.8' stop-color='#FFFFFF'/>"
                "<stop offset='0.8' stop-color='#000000'/><stop offset='1' stop-color='#000000'/></linearGradient></defs>"
                + tile + band_ink),
            "a decoy gradient beside the pattern that renders": (
                '<defs><linearGradient data-id="g"><stop offset="0" stop-color="#FFFFFF"/>'
                '<stop offset="1" stop-color="#FFFFFF"/></linearGradient>'
                "<pattern id='g' width='100' height='100' patternUnits='userSpaceOnUse'>"
                '<rect width="100" height="100" fill="#FFFFFF"/><rect y="40" width="100" height="20" fill="#000000"/>'
                "</pattern></defs>" + tile + band_ink),
            "stops recoloured by CSS": (
                '<defs><style>.d{stop-color:#000000}</style><linearGradient id="g" x1="0" y1="0" x2="0" y2="1">'
                '<stop offset="0" stop-color="#FFFFFF"/><stop offset="0.4" stop-color="#FFFFFF"/>'
                '<stop offset="0.4" stop-color="#FFFFFF" class="d"/><stop offset="0.6" stop-color="#FFFFFF" class="d"/>'
                '<stop offset="0.6" stop-color="#FFFFFF"/><stop offset="1" stop-color="#FFFFFF"/>'
                "</linearGradient></defs>" + tile + band_ink),
        }
        for name, body in cases.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as folder:
                path = self.write_svg(folder, body)
                err = io.StringIO()
                with redirect_stderr(err), redirect_stdout(io.StringIO()):
                    self.assertEqual(main(["file", str(path), "#FFFFFF"]), 2)
                self.assertIn("neighbouring pixels", err.getvalue())

    def test_a_backing_cut_to_the_ink_is_refused(self):
        # The tile is dark under the ink but missing or see-through just around it, so the
        # page shows there instead: what shows is about 1:1, though the ink reads 19.77:1
        # against the tile beneath it. Solid tiles and gradient tiles alike.
        ink = '<rect x="10" y="40" width="80" height="20" fill="#F8F8F8"/>'
        black = ('<defs><linearGradient id="g"><stop offset="0" stop-color="#000000"/>'
                 '<stop offset="1" stop-color="#000000"/></linearGradient></defs>')
        pale = 'stop-color="#FFFFFF" stop-opacity="0.99"'
        faded = ('<defs><linearGradient id="g" x1="0" y1="0" x2="0" y2="1">'
                 f'<stop offset="0" {pale}/><stop offset="0.4" {pale}/>'
                 '<stop offset="0.4" stop-color="#000000"/><stop offset="0.6" stop-color="#000000"/>'
                 f'<stop offset="0.6" {pale}/><stop offset="1" {pale}/>'
                 "</linearGradient></defs>")
        cases = {
            "a gradient tile the size of the ink":
                black + '<rect x="10" y="40" width="80" height="20" fill="url(#g)" data-field="tile"/>' + ink,
            "a gradient tile a pixel wider than the ink":
                black + '<rect x="9.9" y="39.9" width="80.2" height="20.2" fill="url(#g)" data-field="tile"/>' + ink,
            "a solid tile the size of the ink":
                '<rect x="10" y="40" width="80" height="20" fill="#000000" data-field="tile"/>' + ink,
            "a full tile, nearly see-through except under the ink":
                faded + '<rect x="0" y="0" width="100" height="100" fill="url(#g)" data-field="tile"/>' + ink,
            # Beyond the canvas the page shows: an ink that reaches the edge hides its tile.
            "an ink covering the whole canvas":
                '<rect x="0" y="0" width="100" height="100" fill="#000000" data-field="tile"/>'
                '<rect x="0" y="0" width="100" height="100" fill="#F8F8F8"/>',
            "an ink reaching the canvas edge":
                '<rect x="0" y="0" width="100" height="100" fill="#000000" data-field="tile"/>'
                '<path d="M0 0H100V100H0Z M45 45V55H55V45Z" fill="#F8F8F8" fill-rule="evenodd"/>',
        }
        for name, body in cases.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as folder:
                path = self.write_svg(folder, body)
                err = io.StringIO()
                with redirect_stderr(err), redirect_stdout(io.StringIO()):
                    self.assertEqual(main(["file", str(path), "#FFFFFF"]), 2)
                self.assertIn("pixels of an ink", err.getvalue())

    def test_a_gradient_styled_by_a_stylesheet_outside_defs_is_measured(self):
        # The stops are recoloured by a <style> outside <defs>: the tile is measured as it
        # renders (white ink near its black top passes), not refused as a mismatch.
        body = ('<style>.top{stop-color:#000000}</style>'
                '<defs><linearGradient id="g" x1="0" y1="0" x2="0" y2="1"><stop offset="0" class="top" stop-color="#FFFFFF"/>'
                '<stop offset="1" stop-color="#FFFFFF"/></linearGradient></defs>'
                '<rect x="0" y="0" width="100" height="100" fill="url(#g)" data-field="tile"/>'
                '<rect x="10" y="5" width="80" height="10" fill="#FFFFFF"/>')
        with tempfile.TemporaryDirectory() as folder:
            path = self.write_svg(folder, body)
            inks = measure_svg(path, parse_hex("#FFFFFF"))
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(["file", str(path), "#FFFFFF"]), 0)
        self.assertGreater(min(g["ratio"] for g in inks), 10)

    def test_stylesheets_keep_their_order_in_the_tile_render(self):
        # Two rules of equal weight: the later one, inside <defs>, wins in the file, so the
        # gradient's top is black. The tile's own render must keep that order.
        body = ('<style>.top{stop-color:#FFFFFF}</style>'
                '<defs><style>.top{stop-color:#000000}</style><linearGradient id="g" x1="0" y1="0" x2="0" y2="1">'
                '<stop offset="0" class="top" stop-color="#FFFFFF"/><stop offset="1" stop-color="#FFFFFF"/>'
                '</linearGradient></defs>'
                '<rect x="0" y="0" width="100" height="100" fill="url(#g)" data-field="tile"/>'
                '<rect x="10" y="5" width="80" height="10" fill="#FFFFFF"/>')
        with tempfile.TemporaryDirectory() as folder:
            path = self.write_svg(folder, body)
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(["file", str(path), "#FFFFFF"]), 0)

    def test_the_margin_is_eight_pixels(self):
        # A 1024-unit canvas renders one unit to a pixel. A black backing 7 pixels wider than
        # the ink on each side is refused; 8 pixels is accepted.
        def backing(extra):
            x0, y0, x1, y1 = 100 - extra, 400 - extra, 900 + extra, 600 + extra
            return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024">'
                    f'<rect x="{x0}" y="{y0}" width="{x1 - x0}" height="{y1 - y0}" fill="#000000" data-field="tile"/>'
                    '<rect x="100" y="400" width="800" height="200" fill="#F8F8F8"/></svg>')
        with tempfile.TemporaryDirectory() as folder:
            narrow, wide = Path(folder) / "narrow.svg", Path(folder) / "wide.svg"
            narrow.write_text(backing(7))
            wide.write_text(backing(8))
            err = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(err):
                self.assertEqual(main(["file", str(narrow), "#FFFFFF"]), 2)
                self.assertEqual(main(["file", str(wide), "#FFFFFF"]), 0)
        self.assertIn("pixels of an ink", err.getvalue())

    def test_the_smoothness_limit_is_three_levels_a_pixel(self):
        # Black to white across 10 units (102 render pixels, about 2.5 levels a pixel) is
        # smooth; across 6.25 units (64 pixels, about 4 a pixel) it is an edge.
        def tile(y2):
            return (f'<defs><linearGradient id="g" x1="0" y1="40" x2="0" y2="{y2}" gradientUnits="userSpaceOnUse">'
                    '<stop offset="0" stop-color="#000000"/><stop offset="1" stop-color="#FFFFFF"/></linearGradient></defs>'
                    '<rect x="0" y="0" width="100" height="100" fill="url(#g)" data-field="tile"/>'
                    '<rect x="10" y="5" width="80" height="10" fill="#FFFFFF"/>')
        with tempfile.TemporaryDirectory() as folder:
            gentle = self.write_svg(folder, tile(50), "gentle.svg")
            steep = self.write_svg(folder, tile(46.25), "steep.svg")
            err = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(err):
                self.assertEqual(main(["file", str(gentle), "#000000"]), 0)
                self.assertEqual(main(["file", str(steep), "#000000"]), 2)
        self.assertIn("neighbouring pixels", err.getvalue())

    def test_edges_are_not_smoothed(self):
        # A circle has curved edges; rendered crisp it is exactly one colour.
        with tempfile.TemporaryDirectory() as folder:
            path = self.write_svg(folder, '<circle cx="50" cy="50" r="33.3" fill="#6E5A99"/>')
            inks = measure_svg(path, parse_hex("#FFFFFF"))
        self.assertEqual([(g["colour"], g["opacity"]) for g in inks], [("#6E5A99", 1.0)])


if __name__ == "__main__":
    unittest.main()
