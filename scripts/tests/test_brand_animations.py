"""docs/brand/marketing/animation/ must draw only approved words, gate every logo, and use
EquineSync Stead only as the founder supplied it.

Reads the committed files and scripts/build_brand_animations.py's settings; renders nothing.
Needs only the standard library.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import build_brand_animations as ba  # noqa: E402

OUT = ROOT / "docs/brand/marketing/animation"
COPY_FILE = ROOT / "docs/brand/marketing/copy/tier-2-copy.md"


def plain(markdown: str) -> str:
    return re.sub(r"\s+", " ", markdown.replace("**", "").replace("`", ""))


class AnimationCopyTests(unittest.TestCase):
    def test_every_word_drawn_is_in_the_approved_copy(self):
        copy = plain(COPY_FILE.read_text())
        for s in ba.ALSO_DRAWN:
            with self.subTest(s):
                self.assertIn(s, copy)

    def test_the_builder_draws_no_other_literal_words(self):
        # Every text() call draws a named constant or a tagline sentence, never a literal.
        source = (ROOT / "scripts/build_brand_animations.py").read_text()
        # self.text(face, words, ...) and self.k.text(face, words, ...), even across a line break
        calls = re.findall(r"self\.(?:k\.)?text\(\s*([\w.]+)\s*,\s*([^,]+?)\s*,", source)
        self.assertTrue(calls)
        for face, arg in calls:
            with self.subTest(arg):
                # the one self.k.text call is inside the text() helper, which draws its `words` argument
                self.assertIn(arg, {"URL", "TAGLINE", "line"} | ({"words"} if face == "face" else set()))
        self.assertEqual(sum(1 for face, _ in calls if face == "face"), 1)


class AnimationFilesTests(unittest.TestCase):
    def test_the_set_is_the_one_the_founder_approved(self):
        # 17 Nov 2026: "Yes, build all" (the ten kinds listed to the founder).
        kinds = {re.sub(r"-(\d+x\d+|\d+)$", "", n) for n in ba.PIECES}
        self.assertEqual(kinds, {
            "logo-reveal", "tagline-reveal", "sync-line-transition", "circuit-glow-loop", "lower-third",
            "stead-canter-wave", "stead-jump", "stead-canter-loop", "stead-sticker-wave", "stead-sticker-canter",
            "stead-sticker-jump", "stead-end-card",
            # 8 Dec 2026: the founder asked for more, with light moving along the sync lines and
            # with Stead ("SyncStead").
            "circuit-pulse-loop", "signature-pulse-loop", "stead-sync-run", "stead-pulse-loop"})

    def test_every_piece_with_a_logo_is_gated(self):
        gated = {row["file"] for row in json.loads((OUT / "contrast.json").read_text())}
        expected = {f"gate/{n}.svg" for n in ba.PIECES if n not in ba.NO_GATE}
        self.assertEqual(gated, expected)
        for rel in expected:
            with self.subTest(rel):
                self.assertTrue((OUT / rel).is_file())

    def test_an_overview_sheet_per_group(self):
        for group in ("logo", "stead", "light"):
            with self.subTest(group):
                self.assertTrue((OUT / f"overview-{group}.png").is_file())

    def test_gif_delays_keep_the_true_length(self):
        # GIF stores whole centiseconds: a flat 66.7 ms delay would play a 1.6 s loop in 1.44 s, and
        # every second frame of an odd count (5.7 s is 171 frames) would run 5.73 s.
        for name, (_w, _h, secs, _g) in ba.PIECES.items():
            n = round(secs * ba.FPS)
            step = 1 if name in ba.STICKERS else 2
            with self.subTest(name):
                d = ba.delays(range(0, n, step), n, 10)
                self.assertEqual(len(d), len(range(0, n, step)))
                self.assertEqual(sum(d), round(secs * 100) * 10)
                self.assertTrue(all(x % 10 == 0 and x > 0 for x in d))

    def test_out_dir_must_be_outside_the_repository(self):
        with self.assertRaises(SystemExit):
            ba.main(["build", "--out-dir", str(ROOT / "tmp-animations")])


def _hexes(node):
    if isinstance(node, dict):
        for v in node.values():
            yield from _hexes(v)
    elif isinstance(node, str) and re.fullmatch(r"#[0-9A-Fa-f]{6}", node):
        yield node.upper()


class SchemeTests(unittest.TestCase):
    """The colour schemes (founder, 9 Dec 2026): brand tokens only, each reading on its ground."""

    def ends(self, scheme):
        bg = ba.SCHEMES[scheme]["bg"]
        if isinstance(bg, tuple):
            return bg
        g = json.loads((ROOT / "docs/brand/brand-colors.json").read_text())["gradients"][bg]
        return g["from"], g["to"]

    def test_the_navy_scheme_is_the_original_set(self):
        sc = ba.SCHEMES["navy"]
        self.assertEqual(sc["bg"], ba.BG)
        self.assertEqual((sc["text"], sc["url"], sc["line"]), (ba.logo.FROST, ba.LAVENDER, ba.logo.ICE))
        self.assertEqual(sc["light"], (ba.logo.FROST, ba.logo.ICE, ba.logo.LILAC, "screen"))

    def test_the_schemes_asked_for(self):
        self.assertEqual(set(ba.SCHEMES), {"navy", "deep-purple", "lilac", "ice", "midnight-ice"})

    def test_every_scheme_colour_is_a_brand_token(self):
        tokens = set(_hexes(json.loads((ROOT / "docs/brand/brand-colors.json").read_text()))) | {"#FFFFFF"}
        for name, sc in ba.SCHEMES.items():
            colours = [c for k, v in sc.items() for c in ((v,) if isinstance(v, str) else v if isinstance(v, tuple)
                                                            else v.values() if isinstance(v, dict) else ())]
            for colour in colours:
                if isinstance(colour, str) and colour.startswith("#"):
                    with self.subTest(name, colour=colour):
                        self.assertIn(colour.upper(), tokens)

    def test_every_scheme_reads_on_both_ends_of_its_ground(self):
        from brand_logo_contrast import contrast_ratio, parse_hex
        for name, sc in ba.SCHEMES.items():
            pairs = [(sc[k], 4.5) for k in ("text", "url", "accent")] + [(sc["line"], 3.0)]
            for v in (sc["logo"], sc["word"]):
                pairs += [(v[k], 3.0) for k in ("outline", "equine", "sync")] + [(v["tagline"], 4.5)]
                if v["circuits_opacity"] == 1:
                    pairs.append((v["circuits"], 3.0))
            for colour, minimum in pairs:
                for end in self.ends(name):
                    with self.subTest(name, colour=colour, end=end):
                        self.assertGreaterEqual(contrast_ratio(parse_hex(colour), parse_hex(end)), minimum)

    def test_another_scheme_is_never_written_into_the_repository(self):
        with self.assertRaises(SystemExit):
            ba.main(["build", "--scheme", "lilac"])


class SteadSourceTests(unittest.TestCase):
    def test_every_strip_used_is_accessioned_and_unchanged(self):
        record = {f["path"]: f["sha256"] for f in json.loads(ba.ACCESSION.read_text())["files"]}
        for kind, (name, _count) in ba.STRIPS.items():
            with self.subTest(kind):
                self.assertIn(name, record)
                self.assertEqual(hashlib.sha256((ba.ART / name).read_bytes()).hexdigest(), record[name])

    def test_a_changed_strip_is_refused(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            art = Path(d)
            name = ba.STRIPS["wave"][0]
            (art / name).write_bytes((ba.ART / name).read_bytes() + b"\0")
            saved = ba.ART
            try:
                ba.ART = art
                with self.assertRaises(SystemExit):
                    ba.verified_strip(name)
            finally:
                ba.ART = saved


if __name__ == "__main__":
    unittest.main()


class SteadCutOutTests(unittest.TestCase):
    def test_no_key_yellow_is_left_round_stead(self):
        # 8 Dec 2026: the founder saw a thin yellow line round Stead; every cut-out pose must be free
        # of the campaign yellow's cast (red and green both above blue), which none of Stead's own
        # colours has. Needs numpy and Pillow (the brand virtualenv); skipped without them.
        try:
            import numpy as np
        except ImportError:
            self.skipTest("numpy is not installed")
        for kind in ba.STRIPS:
            with self.subTest(kind):
                for pose in ba.cut_poses(kind):
                    a = np.asarray(pose.image).astype(int)
                    cast = np.minimum(a[..., 0], a[..., 1]) - a[..., 2]
                    self.assertEqual(int(((cast > ba.SPILL) & (a[..., 3] > 8)).sum()), 0)
