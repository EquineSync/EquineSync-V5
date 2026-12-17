#!/usr/bin/env python3
"""The QR code on EquineSync's printed pieces. It opens the web address the founder gave on
17 Dec 2026 for QR codes and printed materials: www.equine-sync.com.

The code is drawn as vector squares, so it is sharp at every print size, on a white tile that
includes the four-module quiet zone the QR standard asks for. The tile lets it sit on a dark
background too: the code itself is always dark on white, which every phone camera reads.

  python scripts/brand_qr.py write                  writes docs/brand/qr/equine-sync-qr.svg
  python scripts/brand_qr.py write --out-dir DIR    also writes PNGs (outside the repository)
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

import qrcode
from qrcode.constants import ERROR_CORRECT_Q

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs/brand/qr"
TARGET = "https://www.equine-sync.com"
QUIET = 4          # modules of white round the code: the standard's minimum
INK = "#232734"    # Graphite, the logo's outline on light backgrounds (14.9:1 on white)
PAPER = "#FFFFFF"


def matrix(target: str = TARGET) -> list[list[bool]]:
    """The code's modules, row by row, without the quiet zone. True is a dark module."""
    code = qrcode.QRCode(error_correction=ERROR_CORRECT_Q, border=0, box_size=1)
    code.add_data(target)
    code.make(fit=True)
    return [[bool(v) for v in row] for row in code.get_matrix()]


def svg(x: float, y: float, size: float, *, target: str = TARGET, ink: str = INK, paper: str = PAPER) -> str:
    """The code as SVG markup: a white square `size` wide with its top-left at (x, y), the quiet
    zone inside it, and each row's dark modules as runs in one path."""
    grid = matrix(target)
    n = len(grid)
    cell = size / (n + 2 * QUIET)
    ox, oy = x + QUIET * cell, y + QUIET * cell
    runs = []
    for r, row in enumerate(grid):
        c = 0
        while c < n:
            if not row[c]:
                c += 1
                continue
            start = c
            while c < n and row[c]:
                c += 1
            runs.append(f"M{ox + start * cell:.3f} {oy + r * cell:.3f}h{(c - start) * cell:.3f}"
                        f"v{cell:.3f}h{-(c - start) * cell:.3f}z")
    return (f'<g data-field="qr" data-target="{target}" data-modules="{n}">'
            f'<rect x="{x:.3f}" y="{y:.3f}" width="{size:.3f}" height="{size:.3f}" rx="{cell:.3f}" fill="{paper}"/>'
            f'<path fill="{ink}" shape-rendering="crispEdges" d="{"".join(runs)}"/></g>')


def read_back(markup: str) -> tuple[str, list[list[bool]]]:
    """The target and module grid drawn in `markup` (the first code in it), read from the SVG
    itself: used by the tests to check what was drawn, not what was meant."""
    group = re.search(r'<g data-field="qr" data-target="([^"]+)" data-modules="(\d+)">(.*?)</g>', markup)
    if not group:
        raise ValueError("no QR code in this markup")
    target, n = group.group(1), int(group.group(2))
    tile = re.search(r'<rect x="([\d.]+)" y="([\d.]+)" width="([\d.]+)"', group.group(3))
    x, y, size = (float(v) for v in tile.groups())
    cell = size / (n + 2 * QUIET)
    grid = [[False] * n for _ in range(n)]
    for mx, my, w in re.findall(r"M([\d.]+) ([\d.]+)h([\d.]+)v", group.group(3)):
        col, row = round((float(mx) - x) / cell) - QUIET, round((float(my) - y) / cell) - QUIET
        for c in range(col, col + round(float(w) / cell)):
            grid[row][c] = True
    return target, grid


def standalone(size: int = 1200) -> str:
    """The code on its own, `size` pixels square, for anyone placing it by hand."""
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}" width="{size}" height="{size}" '
            f'role="img" aria-label="QR code: {TARGET}"><title>QR code: {TARGET}</title>'
            f'{svg(0, 0, size)}</svg>')


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["write"])
    parser.add_argument("--out-dir", type=Path)
    args = parser.parse_args(argv)
    OUT.mkdir(parents=True, exist_ok=True)
    master = standalone()
    (OUT / "equine-sync-qr.svg").write_text(master + "\n")
    if args.out_dir:
        out = args.out_dir.resolve()
        if out == ROOT or ROOT in out.parents:
            raise SystemExit("--out-dir must be outside the repository: the rendered files are not committed")
        out.mkdir(parents=True, exist_ok=True)
        sys.path.insert(0, str(ROOT / "scripts"))
        import build_brand_logo_set as logo  # resvg, as every other brand render
        for px in (600, 1200, 2400):
            logo.render(standalone(px)).convert("RGB").save(out / f"equine-sync-qr-{px}px.png", optimize=True)
        (out / "equine-sync-qr.svg").write_text(master + "\n")
    print(f"QR code for {TARGET}: {len(matrix())} modules a side, error correction Q")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
