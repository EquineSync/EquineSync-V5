"""Cheap checks for build_brand_book.py and build_brand_web_motion.py (no fonts are loaded)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import build_brand_book as book  # noqa: E402
import build_brand_web_motion as wm  # noqa: E402


class BookTests(unittest.TestCase):
    def test_every_page_has_a_method(self):
        for name in book.PAGES:
            self.assertTrue(callable(getattr(book.Book, name, None)), name)

    def test_contents_and_stead_sheet_name_real_pages(self):
        self.assertLessEqual(set(book.TITLES), set(book.PAGES))
        self.assertLessEqual(set(book.STEAD), set(book.PAGES))
        self.assertLessEqual(book.NO_GATE, set(book.PAGES))

    def test_out_dir_must_be_outside_the_repository(self):
        with self.assertRaises(SystemExit):
            book.main(["--out-dir", str(book.ba.ROOT / "tmp-book")])


class WebMotionTests(unittest.TestCase):
    def test_hero_loop_closes_on_whole_beats(self):
        frames = round(wm.HERO_SECS * wm.FPS)
        self.assertEqual(frames % wm.BEATS, 0)

    def test_signature_budget_is_under_100_kb(self):
        self.assertLessEqual(wm.SIGNATURE_BUDGET, 100_000)
        self.assertEqual(wm.SIGNATURE_WIDTH, 512)  # 2x the 256 px the signature is shown at

    def test_out_dir_must_be_outside_the_repository(self):
        with self.assertRaises(SystemExit):
            wm.main(["--out-dir", str(wm.ba.ROOT / "tmp-web")])


if __name__ == "__main__":
    unittest.main()
