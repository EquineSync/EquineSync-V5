"""The QR code on the printed pieces opens the web address the founder gave for QR codes
(www.equine-sync.com, 17 Dec 2026), and every piece that had a placeholder box draws it.

The codes are read back from the committed SVGs and decoded here by the rules of the QR
standard (ISO/IEC 18004), without the library that drew them, so a drawing mistake (a shifted
row, a flipped grid, a lost quiet zone) fails here even when the library itself is right."""
from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import brand_qr  # noqa: E402  (needs qrcode, pinned in CI's brand step as in backend/requirements.txt)
import brand_logo_contrast  # noqa: E402

MARKETING = ROOT / "docs/brand/marketing"
ADDRESS = "https://www.equine-sync.com"
WITH_QR = (
    "print/business-card-midnight-ice-back.svg",
    "print/business-card-slate-navy-back.svg",
    "tier2/flyer.svg",
    "tier2/poster.svg",
    "tier2/sell-sheets/barns.svg",
    "tier2/sell-sheets/owners-and-trainers.svg",
    "tier2/sell-sheets/service-providers.svg",
    "tier3/stand/pull-up-33x80in.svg",
    "tier3/ads/full-page-8.5x11in.svg",
    "tier3/ads/half-page-7.5x4.875in.svg",
)
LEVELS = {1: "L", 0: "M", 3: "Q", 2: "H"}
MASKS = (
    lambda r, c: (r + c) % 2 == 0,
    lambda r, c: r % 2 == 0,
    lambda r, c: c % 3 == 0,
    lambda r, c: (r + c) % 3 == 0,
    lambda r, c: (r // 2 + c // 3) % 2 == 0,
    lambda r, c: (r * c) % 2 + (r * c) % 3 == 0,
    lambda r, c: ((r * c) % 2 + (r * c) % 3) % 2 == 0,
    lambda r, c: ((r + c) % 2 + (r * c) % 3) % 2 == 0,
)
# Version 3 at level Q: 70 codewords in two blocks of 17 data and 18 error correction.
BLOCKS, DATA_PER_BLOCK = 2, 17


def format_info(grid):
    """(level, mask) from the copy of the format bits beside the top-left finder."""
    cells = [(i, 8) for i in range(6)] + [(7, 8), (8, 8), (8, 7)] + [(8, 14 - i) for i in range(9, 15)]
    bits = sum(grid[r][c] << i for i, (r, c) in enumerate(cells)) ^ 0x5412
    data = bits >> 10
    # The 10 check bits are the BCH remainder of the 5 data bits (generator 0x537).
    rem = data
    for _ in range(10):
        rem = (rem << 1) ^ ((rem >> 9) * 0x537)
    if (data << 10 | rem) != bits:
        raise AssertionError("the format bits fail their own check")
    return LEVELS[data >> 3], data & 7


def function_modules(n):
    """The finders, separators, format areas, timing lines and the one alignment pattern of version 3."""
    taken = [[False] * n for _ in range(n)]
    for r in range(n):
        for c in range(n):
            if (r < 9 and c < 9) or (r < 9 and c >= n - 8) or (r >= n - 8 and c < 9) or r == 6 or c == 6:
                taken[r][c] = True
            if abs(r - (n - 7)) <= 2 and abs(c - (n - 7)) <= 2:
                taken[r][c] = True
    return taken


def decode(grid):
    """The text a version 3 code at level Q holds, assuming no damaged modules."""
    n = len(grid)
    level, mask = format_info(grid)
    if (n, level) != (29, "Q"):
        raise AssertionError(f"expected version 3 at level Q, found {n} modules at level {level}")
    taken, bits = function_modules(n), []
    right = n - 1
    while right >= 1:
        if right == 6:
            right = 5
        upward = ((right + 1) & 2) == 0
        for vert in range(n):
            r = n - 1 - vert if upward else vert
            for c in (right, right - 1):
                if not taken[r][c]:
                    bits.append(grid[r][c] ^ MASKS[mask](r, c))
        right -= 2
    stream = [int("".join(map(str, map(int, bits[i:i + 8]))), 2) for i in range(0, len(bits) - 7, 8)]
    data = [b for k in range(BLOCKS) for b in stream[k:BLOCKS * DATA_PER_BLOCK:BLOCKS]]
    payload = "".join(f"{b:08b}" for b in data)
    text, at = "", 0
    alnum = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ $%*+-./:"
    while at + 4 <= len(payload) and payload[at:at + 4] != "0000":
        mode = payload[at:at + 4]
        at += 4
        if mode == "0100":  # bytes
            count = int(payload[at:at + 8], 2)
            at += 8
            text += bytes(int(payload[at + 8 * i:at + 8 * i + 8], 2) for i in range(count)).decode("utf-8")
            at += 8 * count
        elif mode == "0010":  # alphanumeric
            count = int(payload[at:at + 9], 2)
            at += 9
            for _ in range(count // 2):
                v = int(payload[at:at + 11], 2)
                text += alnum[v // 45] + alnum[v % 45]
                at += 11
            if count % 2:
                text += alnum[int(payload[at:at + 6], 2)]
                at += 6
        elif mode == "0001":  # numeric
            count = int(payload[at:at + 10], 2)
            at += 10
            for size, width in ((3, 10),) * (count // 3) + (((count % 3), {1: 4, 2: 7}.get(count % 3, 0)),):
                if size:
                    text += f"{int(payload[at:at + width], 2):0{size}d}"
                    at += width
        else:
            raise AssertionError(f"unexpected mode {mode}")
    return text


def finder_ok(grid, top, left):
    for r in range(7):
        for c in range(7):
            ring = max(abs(r - 3), abs(c - 3))
            if grid[top + r][left + c] != (ring != 2):
                return False
    return True


class QrCodeTests(unittest.TestCase):
    def test_the_address_is_the_founders(self):
        self.assertEqual(brand_qr.TARGET, ADDRESS)

    def test_the_drawn_code_decodes_to_the_address(self):
        target, grid = brand_qr.read_back(brand_qr.svg(10, 20, 300))
        self.assertEqual(target, ADDRESS)
        self.assertEqual(decode(grid), ADDRESS)
        self.assertEqual(grid, brand_qr.matrix())

    def test_the_code_has_its_finders_and_a_white_tile(self):
        markup = brand_qr.svg(0, 0, 330)
        _, grid = brand_qr.read_back(markup)
        n = len(grid)
        for top, left in ((0, 0), (0, n - 7), (n - 7, 0)):
            with self.subTest(top=top, left=left):
                self.assertTrue(finder_ok(grid, top, left))
        self.assertIn(f'fill="{brand_qr.PAPER}"', markup)
        self.assertEqual(brand_qr.PAPER, "#FFFFFF")

    def test_the_squares_are_dark_enough_on_their_tile(self):
        # The contrast gate cannot judge the code inside a dark piece (it reads the squares against
        # the piece's background, not the code's own tile), so the code's colours are checked here.
        markup = brand_qr.svg(0, 0, 330)
        self.assertIn(f'fill="{brand_qr.INK}"', markup)
        ratio = brand_logo_contrast.contrast_ratio(brand_logo_contrast.parse_hex(brand_qr.INK),
                                                   brand_logo_contrast.parse_hex(brand_qr.PAPER))
        self.assertGreaterEqual(ratio, 14.0)

    def test_every_drawn_square_lies_inside_the_quiet_zone(self):
        markup = brand_qr.svg(0, 0, 370)  # 29 modules + 8 of quiet zone = 37, so 10 a module
        for x, y, w in re.findall(r"M([\d.]+) ([\d.]+)h([\d.]+)v", markup):
            with self.subTest(x=x, y=y):
                self.assertGreaterEqual(float(x), 40 - 1e-6)
                self.assertGreaterEqual(float(y), 40 - 1e-6)
                self.assertLessEqual(float(x) + float(w), 330 + 1e-6)
                self.assertLessEqual(float(y), 320 + 1e-6)

    def test_the_standalone_master_decodes(self):
        target, grid = brand_qr.read_back((ROOT / "docs/brand/qr/equine-sync-qr.svg").read_text())
        self.assertEqual((target, decode(grid)), (ADDRESS, ADDRESS))

    def test_every_printed_piece_carries_the_code(self):
        for rel in WITH_QR:
            with self.subTest(rel):
                markup = (MARKETING / rel).read_text()
                self.assertEqual(markup.count("data-qr-target="), 1)
                target, grid = brand_qr.read_back(markup)
                self.assertEqual((target, decode(grid)), (ADDRESS, ADDRESS))
                self.assertNotIn("stroke-dasharray", markup)  # the old placeholder box

    def test_the_decoder_catches_a_wrong_address(self):
        # The decoder reads what was drawn: a code for another address decodes to that address.
        _, grid = brand_qr.read_back(brand_qr.svg(0, 0, 370, target="https://www.example.org"))
        self.assertEqual(decode(grid), "https://www.example.org")


if __name__ == "__main__":
    unittest.main()
