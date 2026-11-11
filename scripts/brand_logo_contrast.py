#!/usr/bin/env python3
"""Measure the contrast of logo artwork against the background it is meant for.

Two modes:

  hex  Compute the WCAG 2.x contrast ratio of a foreground colour (optionally at
       an opacity) on a background colour. Use it for static colour pairs.

         python scripts/brand_logo_contrast.py hex '#232734' '#FFFFFF'
         python scripts/brand_logo_contrast.py hex '#B8AECF' '#FFFFFF' --alpha 0.65

  png  Composite a transparent PNG onto a background colour and measure every
       ink the artwork actually draws. Near-identical colours (within 16 levels
       in total, from rounding) are one colour. Within a colour, each opacity it
       is drawn at steadily (a peak of 55% or more holding --peak-share of
       that colour's pixels: solid, or the circuit lines' 65%) is a separate
       ink, judged at that opacity; smoothed edges between peaks do not count.
       A colour with no steady opacity (lines thinner than a pixel, or an ink
       drawn wholly under 55%) is judged at its 90th-percentile opacity and
       marked "thin". Pixels under --ink-alpha
       (a faint glow) are not ink. The lowest ratio is the file's result.

         python scripts/brand_logo_contrast.py png frontend/public/brand/x.png '#FFFFFF'

       With --manifest, measures every row of a JSON list of
       {"file": ..., "background": ..., "below_minimum"?: true} and prints a
       Markdown table. A below_minimum row is a file rendered smaller than the
       artwork's minimum size: it is measured and reported but does not fail.

Exit status: 0 when every ratio reaches --min (default 3.0, compared before
rounding), 1 when one does not, 2 for bad input.
Needs Pillow for png mode (pinned in backend/requirements.txt).
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path


def parse_hex(value: str) -> tuple[int, int, int]:
    text = value.strip().lstrip("#")
    if len(text) == 3:
        text = "".join(ch * 2 for ch in text)
    if len(text) != 6:
        raise ValueError(f"not a #RRGGBB colour: {value!r}")
    return int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16)


def to_hex(rgb: tuple[int, int, int]) -> str:
    return "#%02X%02X%02X" % rgb


def relative_luminance(rgb: tuple[int, int, int]) -> float:
    def channel(c: int) -> float:
        s = c / 255
        return s / 12.92 if s <= 0.04045 else ((s + 0.055) / 1.055) ** 2.4

    r, g, b = (channel(c) for c in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(a: tuple[int, int, int], b: tuple[int, int, int]) -> float:
    la, lb = sorted((relative_luminance(a), relative_luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def blend(fg: tuple[int, int, int], bg: tuple[int, int, int], alpha: float) -> tuple[int, int, int]:
    return tuple(round(alpha * f + (1 - alpha) * b) for f, b in zip(fg, bg))  # type: ignore[return-value]


def shown_ratio(ratio: float) -> str:
    """Two decimals, rounded down, so a ratio below the minimum never prints as reaching it."""
    return f"{math.floor(ratio * 100) / 100:.2f}"


def measure_png(path: Path, background: tuple[int, int, int], *, ink_alpha: float = 0.15,
                min_share: float = 0.005, peak_share: float = 0.10):
    """Return one dict per ink: colour, opacity, the colour it shows on the
    background, its share of ink pixels, its ratio (unrounded) and whether it
    is "thin" (drawn at no steady opacity).

    Meant for transparent artwork. In an opaque file (an app icon with its own
    field) a smoothed edge is an opaque mix of ink and field, which cannot be
    told apart from an ink drawn at partial opacity; compute those from their
    colours with hex mode instead.
    """
    from PIL import Image  # imported here so hex mode needs no Pillow

    image = Image.open(path).convert("RGBA")
    floor = round(ink_alpha * 255)
    data = image.tobytes()
    by_colour: dict = {}
    for i in range(0, len(data), 4):
        a = data[i + 3]
        if a >= floor:
            by_colour.setdefault((data[i], data[i + 1], data[i + 2]), []).append(a)
    colours: list = []  # [seed colour, alphas], most common colour first
    for rgb, alphas in sorted(by_colour.items(), key=lambda kv: -len(kv[1])):
        for colour in colours:
            if sum(abs(x - y) for x, y in zip(rgb, colour[0])) <= 16:
                colour[1].extend(alphas)
                break
        else:
            colours.append([rgb, list(alphas)])
    total = sum(len(c[1]) for c in colours)
    results = []
    for rgb, alphas in colours:
        share = len(alphas) / total
        if share < min_share:
            continue
        # Opacity peaks: 8-level bins holding at least peak_share of this colour's
        # pixels; neighbouring peak bins are one peak.
        bins: dict = {}
        for a in alphas:
            bins.setdefault(a // 8, []).append(a)
        # A steady opacity is at least 55%: at or below half, small renders produce
        # clusters of identical edge coverage (a line on a half-pixel boundary
        # covers exactly 50%) that are not drawn inks.
        peak_bins = sorted(k for k, v in bins.items()
                           if k * 8 >= 144 and len(v) >= peak_share * len(alphas))
        groups, current = [], []
        for k in peak_bins:
            if current and k != current[-1] + 1:
                groups.append(current)
                current = []
            current.append(k)
        if current:
            groups.append(current)
        drawn = []
        for group in groups:
            values = sorted(a for k in group for a in bins[k])
            drawn.append((values[len(values) // 2] / 255, len(values) / total, False))
        if not drawn:
            values = sorted(alphas)
            drawn.append((values[min(len(values) - 1, len(values) * 9 // 10)] / 255, share, True))
        for opacity, ink_share, thin in drawn:
            shown = blend(rgb, background, opacity)
            results.append({
                "colour": to_hex(rgb),
                "opacity": round(opacity, 2),
                "shown": to_hex(shown),
                "share": round(ink_share, 3),
                "ratio": contrast_ratio(shown, background),
                "thin": thin,
            })
    return results


def _cmd_hex(args) -> int:
    if not 0 <= args.alpha <= 1:
        raise ValueError(f"--alpha must be between 0 and 1, not {args.alpha}")
    fg, bg = parse_hex(args.foreground), parse_hex(args.background)
    shown = blend(fg, bg, args.alpha) if args.alpha < 1 else fg
    ratio = contrast_ratio(shown, bg)
    print(f"{to_hex(fg)} at {args.alpha:.2f} on {to_hex(bg)} shows as {to_hex(shown)}: {shown_ratio(ratio)}:1")
    return 0 if ratio >= args.min else 1


def _cmd_png(args) -> int:
    rows = []
    if args.manifest:
        manifest = Path(args.manifest)
        for row in json.loads(manifest.read_text()):
            rows.append((manifest.parent / row["file"], row["background"], row.get("below_minimum", False)))
    else:
        if not args.file or not args.background:
            raise ValueError("png mode needs FILE and BACKGROUND, or --manifest")
        rows.append((Path(args.file), args.background, False))

    failed = False
    if args.manifest:
        print("| File | Background | Inks (ratio) | Lowest |")
        print("|---|---|---|---|")
    for path, bg_hex, below_minimum in rows:
        inks = measure_png(path, parse_hex(bg_hex), ink_alpha=args.ink_alpha,
                           min_share=args.min_share, peak_share=args.peak_share)
        if not inks:
            raise ValueError(f"{path}: no ink found")
        lowest = min(g["ratio"] for g in inks)
        if below_minimum:
            # Rendered below the artwork's minimum size on purpose: reported, not gated.
            verdict = ", below minimum size"
        else:
            failed |= lowest < args.min
            verdict = "" if lowest >= args.min else ", fails"
        if args.manifest:
            listed = ", ".join(
                g["colour"] + (f"@{g['opacity']:.0%}" if g["opacity"] < 0.95 else "")
                + (" thin" if g["thin"] else "") + f" ({shown_ratio(g['ratio'])})"
                for g in inks
            )
            name = path.relative_to(Path(args.manifest).parent)
            print(f"| `{name}` | `{bg_hex}` | {listed} | **{shown_ratio(lowest)}:1{verdict}** |")
        else:
            for g in inks:
                print(f"{g['colour']} at {g['opacity']:.2f}{' (thin)' if g['thin'] else ''} shows {g['shown']} "
                      f"({g['share']:.1%} of ink): {shown_ratio(g['ratio'])}:1")
            print(f"lowest: {shown_ratio(lowest)}:1 on {bg_hex}{verdict}")
    return 1 if failed else 0


def main(argv=None) -> int:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--min", type=float, default=3.0, help="lowest acceptable ratio (default 3.0)")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="mode", required=True)

    p_hex = sub.add_parser("hex", parents=[common], help="ratio of two colours")
    p_hex.add_argument("foreground")
    p_hex.add_argument("background")
    p_hex.add_argument("--alpha", type=float, default=1.0, help="foreground opacity, 0-1")
    p_hex.set_defaults(func=_cmd_hex)

    p_png = sub.add_parser("png", parents=[common], help="inks of a transparent PNG on a background")
    p_png.add_argument("file", nargs="?")
    p_png.add_argument("background", nargs="?")
    p_png.add_argument("--manifest", help="JSON list of {file, background, label?}, paths relative to it")
    p_png.add_argument("--min-share", type=float, default=0.005,
                       help="smallest share of ink pixels a colour needs to be measured (default 0.005)")
    p_png.add_argument("--peak-share", type=float, default=0.10,
                       help="share of a colour's pixels an opacity needs to count as drawn (default 0.10)")
    p_png.add_argument("--ink-alpha", type=float, default=0.15,
                       help="lowest opacity that counts as ink, 0-1 (default 0.15)")
    p_png.set_defaults(func=_cmd_png)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (ValueError, OSError, KeyError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
