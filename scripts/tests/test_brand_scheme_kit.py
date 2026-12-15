"""scripts/build_brand_scheme_kit.py must draw only approved words, keep its colours readable in every
scheme, and write nothing into the repository. Renders nothing.
"""
from __future__ import annotations

from pathlib import Path
import re
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import build_brand_scheme_kit as sk  # noqa: E402


class SchemeKitTests(unittest.TestCase):
    def test_every_line_is_in_the_approved_copy(self):
        copy = (ROOT / "docs/brand/marketing/copy/tier-2-copy.md").read_text()
        for key, words in sk.COPY.items():
            with self.subTest(key):
                self.assertIn(words, copy)

    def test_the_builder_draws_no_other_words(self):
        source = (ROOT / "scripts/build_brand_scheme_kit.py").read_text()
        calls = re.findall(r"self\.(?:a\.text|para)\(\s*self\.k\.\w+\s*,\s*([^,]+?)\s*,", source)
        self.assertTrue(calls)
        for arg in calls:
            with self.subTest(arg):
                self.assertRegex(arg, r"^COPY\[")

    def test_every_piece_has_its_words_and_layout(self):
        for name in sk.TEMPLATE_ICON:
            self.assertIn(name, sk.COPY)
            self.assertIn(sk.TEMPLATE_ICON[name], sk.mk.ICONS)
        for name in sk.PRINT:
            fn = sk.slug(name).replace("-no10", "").replace("-", "_")
            with self.subTest(name):
                self.assertTrue(callable(getattr(sk.SchemeKit, fn, None)))

    def test_every_scheme_reads(self):
        k = sk.kit.Kit.__new__(sk.kit.Kit)  # check_text alone: a whole Kit loads every brand font
        k.pairs = []
        for scheme in sk.ba.SCHEMES:
            with self.subTest(scheme):
                sk.checks(scheme, k.check_text)
        self.assertEqual(len(k.pairs), 14 * len(sk.ba.SCHEMES))
        with self.assertRaises(ValueError):  # and it does refuse a pair that cannot be read
            k.check_text("#FFFFFF", "#EEEEEE", "refused", 3.0)

    def test_the_loader_stands_still_for_reduced_motion(self):
        for scheme in sk.ba.SCHEMES:
            svg = sk.loader(sk.ba.SCHEMES[scheme])
            with self.subTest(scheme):
                self.assertIn("prefers-reduced-motion:reduce", svg)
                self.assertNotIn("<script", svg)

    def test_out_dir_must_be_outside_the_repository(self):
        with self.assertRaises(SystemExit):
            sk.main(["--out-dir", str(ROOT / "tmp-kit")])


if __name__ == "__main__":
    unittest.main()
