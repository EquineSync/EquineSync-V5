"""scripts/build_brand_scheme_elements.py must draw only approved words and write nothing into
the repository. Reads the builder's source and settings; renders nothing.
"""
from __future__ import annotations

from pathlib import Path
import re
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import build_brand_scheme_elements as be  # noqa: E402


class SchemeElementTests(unittest.TestCase):
    def test_the_builder_draws_no_other_literal_words(self):
        source = (ROOT / "scripts/build_brand_scheme_elements.py").read_text()
        calls = re.findall(r"self\.a\.text\(\s*([\w.]+)\s*,\s*([^,]+?)\s*,", source)
        self.assertTrue(calls)
        for _, arg in calls:
            with self.subTest(arg):
                self.assertIn(arg, {"URL", "TAGLINE", "words"})
        # `words` is only ever a sentence of the approved tagline
        self.assertIn("for j, words in enumerate(logo.TAGLINE):", source)

    def test_every_element_has_a_layout(self):
        e = be.Elements.__dict__
        for name in be.ELEMENTS:
            with self.subTest(name):
                self.assertIn(name.rsplit("-", 1)[0].replace("-", "_"), e)

    def test_out_dir_must_be_outside_the_repository(self):
        with self.assertRaises(SystemExit):
            be.main(["--out-dir", str(ROOT / "tmp-elements")])


if __name__ == "__main__":
    unittest.main()
