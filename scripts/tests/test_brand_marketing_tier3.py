"""docs/brand/marketing/tier3/ must draw only the copy the lead approved, and keep its promises.

Reads the committed files and scripts/build_brand_marketing_tier3.py's settings; renders nothing.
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

import build_brand_marketing_tier3 as t3  # noqa: E402

OUT = ROOT / "docs/brand/marketing/tier3"
COPY_FILE = ROOT / "docs/brand/marketing/copy/tier-3-copy.md"
SVGS = sorted(str(p.relative_to(OUT)) for p in OUT.rglob("*.svg"))
FORBIDDEN = ("certif", "guarantee", "hipaa", "secure", "compliant", "verified", "licensed", "vetted", "qualified",
             "health data", "health record", "free trial", "discount", "founder")


def strings(node):
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for value in node.values():
            yield from strings(value)
    elif isinstance(node, (list, tuple)):
        for value in node:
            yield from strings(value)


def plain(markdown: str) -> str:
    return re.sub(r"\s+", " ", markdown.replace("**", "").replace("`", ""))


class Tier3CopyTests(unittest.TestCase):
    def test_every_string_drawn_is_in_the_approved_copy(self):
        copy = plain(COPY_FILE.read_text())
        for s in list(strings(t3.COPY)) + list(t3.ALSO_DRAWN):
            with self.subTest(s):
                self.assertIn(re.sub(r"\s+", " ", s), copy)

    def test_no_forbidden_word_or_price_is_drawn(self):
        for s in list(strings(t3.COPY)) + list(t3.ALSO_DRAWN):
            with self.subTest(s):
                for word in FORBIDDEN:
                    self.assertNotIn(word, s.lower())
                self.assertNotRegex(s, r"\$\s?\d|\d+\s?(USD|/mo|per month|a month)")

    def test_care_history_not_all_history(self):
        # A sale passes on the horse's care history, not every note about it (FF-31-R009; the lead, 17 Nov).
        for s in strings(t3.COPY):
            with self.subTest(s):
                if "history" in s:
                    self.assertIn("care history", s)

    def test_the_copy_is_approved_and_every_piece_is_proof_before_order(self):
        text = COPY_FILE.read_text()
        self.assertIn("Approved by the lead, 17 Nov 2026", text)
        self.assertIn("Proof before order", text)
        self.assertIn("Proof before order", (OUT / "README.md").read_text())

    def test_production_notes_among_the_pieces_are_marked_not_printed(self):
        # The lead, 17 Nov: no piece may be read as printing a production note.
        pieces = COPY_FILE.read_text().split("\n---\n", 1)[1]
        for line in pieces.splitlines():
            if "proof before order" in line.lower():
                with self.subTest(line):
                    self.assertRegex(line, r"^(- )?Note \(not printed\): ")
        for s in list(strings(t3.COPY)) + list(t3.ALSO_DRAWN):
            self.assertNotIn("proof before order", s.lower())


class Tier3FilesTests(unittest.TestCase):
    def test_the_set_is_complete(self):
        expected = {
            "stand/pull-up-33x80in.svg", "stand/table-cover-front-72x29in.svg", "stand/backdrop-96x96in.svg",
            "rail/rail-banner-3x6ft.svg", "rail/rail-banner-3x8ft.svg", "rail/sponsored-class-3x8ft.svg",
            "ads/full-page-8.5x11in.svg", "ads/half-page-7.5x4.875in.svg", "ads/quarter-page-3.625x4.875in.svg",
            "stickers/laptop-sticker-3in-round.svg", "stickers/booth-sticker-4x4in.svg",
            "stickers/window-decal-white-24x5in.svg", "stickers/window-decal-graphite-24x5in.svg",
            "apparel/left-chest-on-light-3.5in.svg", "apparel/left-chest-on-dark-3.5in.svg",
            "apparel/back-yoke-ink.svg", "apparel/back-yoke-frost.svg",
            "apparel/cap-front-wordmark-on-light-2.25in.svg", "apparel/cap-front-wordmark-on-dark-2.25in.svg",
            "animation/end-card-1080.svg",
        }
        self.assertEqual({s for s in SVGS if not s.startswith("gate/")}, expected)

    def test_every_logo_is_gated_whole_or_through_a_gate_copy(self):
        gated = {row["file"] for row in json.loads((OUT / "contrast.json").read_text())}
        # The pull-up is gated through a copy without its QR code (the code is checked on its own tile
        # by test_brand_qr.py).
        whole = {"stand/table-cover-front-72x29in.svg", "rail/rail-banner-3x6ft.svg",
                 "rail/rail-banner-3x8ft.svg", "rail/sponsored-class-3x8ft.svg", "ads/quarter-page-3.625x4.875in.svg",
                 "stickers/booth-sticker-4x4in.svg", "animation/end-card-1080.svg"}
        copies = {s for s in SVGS if s.startswith("gate/")}
        self.assertEqual(gated, whole | copies)
        for piece in ("pull-up", "backdrop", "laptop-sticker", "ad-half-page", "ad-full-page-footer", "window-decal-white",
                      "window-decal-graphite", "apparel-left-chest-on-light", "apparel-left-chest-on-dark",
                      "apparel-cap-front-wordmark-on-light", "apparel-cap-front-wordmark-on-dark"):
            with self.subTest(piece):
                self.assertIn(f"gate/{piece}.svg", copies)

    def test_print_masters_declare_their_size_in_inches(self):
        for rel in SVGS:
            if rel.startswith(("gate/", "animation/")):
                continue
            with self.subTest(rel):
                root = (OUT / rel).read_text().split(">", 1)[0]
                self.assertRegex(root, r'width="[\d.]+in" height="[\d.]+in"')

    def test_out_dir_must_be_outside_the_repository(self):
        with self.assertRaises(SystemExit):
            t3.main(["build", "--out-dir", str(ROOT / "tmp-tier3")])


if __name__ == "__main__":
    unittest.main()
