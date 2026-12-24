"""docs/brand/marketing/press/ must draw only the approved press-sheet copy, and keep the
founder's name out of the public repository.

Reads the committed master and scripts/build_brand_press_sheet.py's COPY table. The rebuild test
needs the builder's font libraries and skips without them (as in CI's brand job).
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import build_brand_press_sheet as press  # noqa: E402

OUT = ROOT / "docs/brand/marketing/press"
COPY_FILE = ROOT / "docs/brand/marketing/copy/launch-materials.md"
try:
    import fontTools  # noqa: F401
    import uharfbuzz  # noqa: F401
    HAS_FONTS = True
except ImportError:
    HAS_FONTS = False
FORBIDDEN = ("certified", "guarantee", "hipaa", "secure", "compliant", "verified", "licensed", "vetted",
             "qualified", "free trial", "discount", "$")


def press_section() -> str:
    """Section 3 of the copy file as words: no bold, ticks or quote markers; spaces collapsed."""
    doc = COPY_FILE.read_text()
    section = doc[doc.index("## 3. Press and partner sheet"):doc.index("## Decisions")]
    section = re.sub(r"^\s*>\s?", "", section, flags=re.M)
    return re.sub(r"\s+", " ", section.replace("**", "").replace("`", ""))


class PressSheetCopyTests(unittest.TestCase):
    def test_every_string_drawn_is_in_the_approved_copy(self):
        words = press_section()
        for s in press.strings():
            with self.subTest(s=s[:40]):
                self.assertIn(s, words)

    def test_no_forbidden_words_or_prices(self):
        for s in press.strings():
            for word in FORBIDDEN:
                with self.subTest(s=s[:40], word=word):
                    self.assertNotIn(word, s.lower())

    def test_the_master_carries_the_placeholder_not_a_name(self):
        self.assertEqual(press.FOUNDER_PLACEHOLDER, "[Founder name]")
        self.assertIn(press.FOUNDER_PLACEHOLDER, press.strings())

    def test_a_name_is_refused_without_an_outside_folder(self):
        with self.assertRaises(SystemExit):
            press.main(["build", "--founder-name", "Someone"])

    def test_an_outside_folder_inside_the_repository_is_refused(self):
        with self.assertRaises(SystemExit):
            press.main(["build", "--out-dir", str(ROOT / "tmp-press"), "--founder-name", "Someone"])
        self.assertFalse((ROOT / "tmp-press").exists())

    def test_contrast_manifest_gates_the_logo_on_both_band_colours(self):
        manifest = json.loads((OUT / "contrast.json").read_text())
        self.assertEqual({m["file"] for m in manifest}, {"gate-press-sheet.svg"})
        self.assertEqual(len(manifest), 2)
        self.assertIn("press/contrast.json", (ROOT / ".github/workflows/ci.yml").read_text())

    def test_the_master_is_us_letter_with_bleed(self):
        head = (OUT / "press-sheet.svg").read_text()[:400]
        self.assertIn('width="8.75in" height="11.25in"', head)


@unittest.skipUnless(HAS_FONTS, "needs the brand builder's font libraries")
class PressSheetBuildTests(unittest.TestCase):
    def test_a_named_copy_leaves_the_master_unchanged(self):
        before = (OUT / "press-sheet.svg").read_bytes()
        with tempfile.TemporaryDirectory() as tmp:
            press.main(["build", "--out-dir", tmp, "--founder-name", "Test Person"])
            self.assertTrue((Path(tmp) / "press-sheet-named.pdf").exists())
        self.assertEqual((OUT / "press-sheet.svg").read_bytes(), before)
        self.assertNotIn(b"Test Person", before)


if __name__ == "__main__":
    unittest.main()
