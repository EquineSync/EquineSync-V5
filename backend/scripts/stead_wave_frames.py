#!/usr/bin/env python3
"""Derive the four Stead wave frames from the accessioned V0.3.1 artwork.

Founder answer, 8 Nov 2026 ("Yes, once a day"): the four-pose wave plays once
as the app's first screen after the still launch screen, at most once a day.
The source is the accessioned strip ``docs/stead/v0.3.1/Equine Sync Stead
Wave.jpeg`` (four poses on the campaign yellow field). This script removes the
yellow the same way the default badge was made (a key on the flat yellow; the
founder ruled on 20 Sep 2026 that NAV-FD-008 is about the yellow field), so
no campaign yellow reaches the shell, and writes one PNG per pose:

1. The key colour is the median of the border pixels.
2. Alpha ramps from 0 to 1 as a pixel's distance from the key colour goes
   from ``KEY_NEAR`` to ``KEY_FAR``; a partly transparent pixel takes the
   artwork's outline colour, so no yellow fringe is left on any background.
3. The strip is split into its four figures on fully transparent columns.
4. Each figure is placed so its hind hooves (the left-most opaque pixel in the
   bottom band of the figure, which does not move in a wave) and its ground
   line land on the same canvas point, so only the foreleg moves.
5. Every frame is the same size, resized premultiplied, saved as PNG.

Three of the four poses ship. The strip's first standing pose sits further
forward over its hind hooves than the other three, so a loop through it makes
the horse jump; the last standing pose is the rest frame instead:

- ``stead-wave-rest.png``: pose 4, standing (also the still pose for reduced motion)
- ``stead-wave-lift.png``: pose 2, foreleg lifted
- ``stead-wave-reach.png``: pose 3, foreleg out in the wave

It reads one file and writes three; it never touches the network. The output
is byte-stable for the pinned Pillow and numpy on one platform; the test
re-derives it on every CI run and compares pixels.

    python backend/scripts/stead_wave_frames.py \\
        --source "docs/stead/v0.3.1/Equine Sync Stead Wave.jpeg" \\
        --out frontend/src/components/stead
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import List, Tuple

import numpy as np
from PIL import Image

KEY_NEAR = 40.0   # at or under this distance from the key colour: transparent
KEY_FAR = 120.0   # at or over this distance: opaque
SPLIT_GAP = 12    # transparent columns that separate two figures
HOOF_BAND = 0.06  # bottom share of a figure's height that holds only hooves
MARGIN = 0.04     # canvas margin, share of the frame height
FRAME_HEIGHT = 360
# (pose index in the strip, file name); pose 1 is not shipped (see above)
FRAMES = ((3, "stead-wave-rest.png"), (1, "stead-wave-lift.png"), (2, "stead-wave-reach.png"))


def key_out(rgb: np.ndarray) -> np.ndarray:
    """RGBA float array with the flat key colour removed and edges unmixed."""
    border = np.concatenate([rgb[0], rgb[-1], rgb[:, 0], rgb[:, -1]])
    key = np.median(border, axis=0)
    dist = np.sqrt(((rgb - key) ** 2).sum(axis=2))
    alpha = np.clip((dist - KEY_NEAR) / (KEY_FAR - KEY_NEAR), 0.0, 1.0)
    # Every outer edge of this artwork is its dark outline, so a pixel that is
    # partly yellow is outline over yellow: give it the outline colour rather
    # than unmixing it, which leaves no yellow fringe on any background.
    fg = rgb.copy()
    opaque = alpha >= 1.0
    dark = opaque & (rgb.mean(axis=2) < 90)
    outline = np.median(rgb[dark], axis=0) if dark.any() else np.zeros(3)
    fg[~opaque] = outline
    fg[alpha == 0] = 0.0
    return np.dstack([fg, alpha * 255.0])


def figures(alpha: np.ndarray) -> List[Tuple[int, int]]:
    """Column ranges [start, end) of the figures, split on transparent gaps."""
    solid = (alpha > 127).any(axis=0)
    runs: List[Tuple[int, int]] = []
    start = None
    gap = 0
    for x, on in enumerate(solid):
        if on:
            if start is None:
                start = x
            gap = 0
            end = x + 1
        elif start is not None:
            gap += 1
            if gap >= SPLIT_GAP:
                runs.append((start, end))
                start, gap = None, 0
    if start is not None:
        runs.append((start, end))
    return runs


def anchor(alpha: np.ndarray) -> Tuple[int, int, Tuple[int, int, int, int]]:
    """(hind hoof x, ground y, bbox) of one figure's alpha."""
    ys, xs = np.nonzero(alpha > 5)
    top, bottom, left, right = ys.min(), ys.max() + 1, xs.min(), xs.max() + 1
    solid_ys, solid_xs = np.nonzero(alpha > 127)
    ground = solid_ys.max()
    band = solid_ys >= ground - int((bottom - top) * HOOF_BAND)
    hind = solid_xs[band].min()
    return int(hind), int(ground), (int(left), int(top), int(right), int(bottom))


def derive(source: Path) -> List[Image.Image]:
    rgb = np.asarray(Image.open(source).convert("RGB"), dtype=np.float64)
    rgba = key_out(rgb)
    runs = figures(rgba[..., 3])
    if len(runs) != 4:
        raise ValueError(f"expected 4 poses in {source.name}, found {len(runs)}")
    parts = []
    for x0, x1 in runs:
        part = rgba[:, x0:x1]
        hind, ground, (left, top, right, bottom) = anchor(part[..., 3])
        parts.append((part[top:bottom, left:right], hind - left, ground - top))
    # One canvas that holds every pose with its anchor at the same point.
    reach_left = max(ax for _, ax, _ in parts)
    reach_right = max(p.shape[1] - ax for p, ax, _ in parts)
    reach_up = max(ay for _, _, ay in parts)
    reach_down = max(p.shape[0] - ay for p, _, ay in parts)
    body_h = reach_up + reach_down
    pad = int(round(body_h * MARGIN))
    width = reach_left + reach_right + 2 * pad
    height = body_h + 2 * pad
    side = max(width, height)
    off_x = (side - width) // 2 + pad + reach_left
    off_y = (side - height) // 2 + pad + reach_up
    frames = []
    for part, ax, ay in parts:
        canvas = np.zeros((side, side, 4), dtype=np.float64)
        y, x = off_y - ay, off_x - ax
        canvas[y:y + part.shape[0], x:x + part.shape[1]] = part
        img = Image.fromarray(np.round(canvas).astype(np.uint8), "RGBA")
        img = img.convert("RGBa").resize((FRAME_HEIGHT, FRAME_HEIGHT), Image.LANCZOS).convert("RGBA")
        frames.append(img)
    return frames


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", required=True, help="the accessioned wave strip (JPEG)")
    parser.add_argument("--out", required=True, help="directory to write the three PNG frames")
    args = parser.parse_args(argv)
    try:
        frames = derive(Path(args.source))
    except (FileNotFoundError, ValueError) as ex:
        print(f"error: {ex}", file=sys.stderr)
        return 2
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for index, name in FRAMES:
        frames[index].save(out / name, format="PNG", optimize=True)
        print(f"wrote {out / name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
