"""The store listing copy fits the store limits and keeps to the word rules.

Run from the repository root:
    python3 -m unittest discover -s scripts/tests -p test_brand_launch_materials.py
"""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from check_launch_materials import DOC, fields, problems

TEXT = DOC.read_text(encoding="utf-8")


def with_field(name, limit, body):
    return TEXT + f"\n### {name} ({limit} characters)\n\n```text\n{body}\n```\n"


class LaunchMaterialsTests(unittest.TestCase):
    def test_the_copy_passes(self):
        self.assertEqual(problems(TEXT), [])

    def test_every_store_field_is_read(self):
        names = [name for name, _, _ in fields(TEXT)]
        for name in ("Name", "Subtitle", "Promotional text", "Keywords", "Description",
                     "App name", "Short description", "Full description"):
            self.assertIn(name, names)
        limits = {name: limit for name, limit, _ in fields(TEXT)}
        self.assertEqual((limits["Subtitle"], limits["Keywords"], limits["Short description"]), (30, 100, 80))

    def test_a_field_over_its_limit_is_caught(self):
        self.assertIn("Extra: 31 characters, over 30", problems(with_field("Extra", 30, "x" * 31)))

    def test_ruled_out_words_are_caught(self):
        for word in ("secure", "Verified", "best", "free", "#1"):
            with self.subTest(word=word):
                self.assertTrue(any(repr(word.lower()) in p for p in problems(with_field("Extra", 200, f"A {word} barn app"))))

    def test_capitals_emoji_and_prices_are_caught(self):
        self.assertTrue(any("in capitals" in p for p in problems(with_field("Extra", 200, "The BEST barn"))))
        self.assertTrue(any("emoji" in p for p in problems(with_field("Extra", 200, "Barn \U0001F434"))))
        self.assertTrue(any("price" in p for p in problems(with_field("Extra", 200, "Only $9"))))

    def test_british_spelling_and_a_box_with_no_limit_are_caught(self):
        self.assertIn("British spelling 'programme'", problems(TEXT + "\nTraining programme\n"))
        self.assertIn("a ```text box has no heading with its character limit",
                      problems(TEXT + "\n### Extra\n\n```text\nwords\n```\n"))


if __name__ == "__main__":
    unittest.main()
