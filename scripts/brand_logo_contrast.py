#!/usr/bin/env python3
"""Measure the contrast of logo artwork against the background it is meant for.

Two modes:

  hex  Compute the WCAG 2.x contrast ratio of a foreground colour (optionally at
       an opacity) on a background colour. Use it for static colour pairs.

         python scripts/brand_logo_contrast.py hex '#232734' '#FFFFFF'
         python scripts/brand_logo_contrast.py hex '#B8AECF' '#FFFFFF' --alpha 0.65

  png  Composite a transparent PNG onto a background colour and measure every
       ink colour the artwork actually uses. Pixels under --ink-alpha opacity
       (edge smoothing, soft glow) are left out. Near-identical colours (within
       16 levels in total, from rounding) are one ink, and an ink counts only when it covers at least
       --min-share of the ink pixels. Each ink is judged at the opacity it is
       drawn at (its 90th-percentile opacity, so smoothed edges do not count)
       and reported with the colour it shows on the background; the lowest
       ratio is the file's result.

         python scripts/brand_logo_contrast.py png frontend/public/brand/x.png '#FFFFFF'

       With --manifest, measures every row of a JSON list of
       {"file": ..., "background": ...} and prints a Markdown table.

Exit status is 1 when any measured ratio is below --min (default 3.0).
Needs Pillow for png mode (pinned in backend/requirements.txt).
"""
from __future__ import annotations

import argparse
import json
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


def measure_png(path: Path, background: tuple[int, int, int], *, ink_alpha: float = 0.5, min_share: float = 0.02):
    """Return one dict per ink: colour, drawn opacity (90th percentile) and median
    opacity, the colour it shows on the background, its share of ink pixels and
    its ratio (``ratio_median`` at the median opacity, for information).

    Pixels below ``ink_alpha`` opacity are edge smoothing or a soft glow, not
    ink, and are ignored. Colours within 16 levels (summed over the channels)
    of a more common colour are counted as that ink.

    Meant for transparent artwork. In an opaque file (an app icon with its own
    field) a smoothed edge is an opaque mix of ink and field, which cannot be
    told apart from an ink drawn at partial opacity; compute those from their
    colours with hex mode instead.
    """
    from PIL import Image  # imported here so hex mode needs no Pillow

    image = Image.open(path).convert("RGBA")
    floor = round(ink_alpha * 255)
    by_colour: dict = {}
    for r, g, b, a in image.getdata():
        if a >= floor:
            by_colour.setdefault((r, g, b), []).append(a)
    inks: list = []  # [seed colour, alphas], most common colour first
    for rgb, alphas in sorted(by_colour.items(), key=lambda kv: -len(kv[1])):
        for ink in inks:
            if sum(abs(a - b) for a, b in zip(rgb, ink[0])) <= 16:
                ink[1].extend(alphas)
                break
        else:
            inks.append([rgb, list(alphas)])
    total = sum(len(ink[1]) for ink in inks)
    results = []
    for rgb, alphas in inks:
        share = len(alphas) / total
        if share < min_share:
            continue
        alphas.sort()
        drawn = alphas[min(len(alphas) - 1, len(alphas) * 9 // 10)] / 255
        median = alphas[len(alphas) // 2] / 255
        shown = blend(rgb, background, drawn)
        results.append({
            "colour": to_hex(rgb),
            "opacity": round(drawn, 2),
            "opacity_median": round(median, 2),
            "shown": to_hex(shown),
            "share": round(share, 3),
            "ratio": round(contrast_ratio(shown, background), 2),
            "ratio_median": round(contrast_ratio(blend(rgb, background, median), background), 2),
        })
    return results


def _cmd_hex(args) -> int:
    fg, bg = parse_hex(args.foreground), parse_hex(args.background)
    shown = blend(fg, bg, args.alpha) if args.alpha < 1 else fg
    ratio = contrast_ratio(shown, bg)
    print(f"{to_hex(fg)} at {args.alpha:.2f} on {to_hex(bg)} shows as {to_hex(shown)}: {ratio:.2f}:1")
    return 0 if ratio >= args.min else 1


def _cmd_png(args) -> int:
    rows = []
    if args.manifest:
        manifest = Path(args.manifest)
        for row in json.loads(manifest.read_text()):
            rows.append((manifest.parent / row["file"], row["background"], row.get("label", "")))
    else:
        if not args.file or not args.background:
            print("png mode needs FILE and BACKGROUND, or --manifest", file=sys.stderr)
            return 2
        rows.append((Path(args.file), args.background, ""))

    failed = False
    if args.manifest:
        print("| File | Background | Ink colours (shown) | Lowest ratio |")
        print("|---|---|---|---|")
    for path, bg_hex, label in rows:
        groups = measure_png(path, parse_hex(bg_hex), ink_alpha=args.ink_alpha, min_share=args.min_share)
        lowest = min((g["ratio"] for g in groups), default=0.0)
        failed |= lowest < args.min
        if args.manifest:
            inks = ", ".join(
                f"{g['colour']}" + (f"@{g['opacity']:.0%}" if g["opacity"] < 0.95 else "") + f" ({g['ratio']:.2f})"
                for g in groups
            )
            name = path.name + (f" — {label}" if label else "")
            print(f"| `{name}` | `{bg_hex}` | {inks} | **{lowest:.2f}:1** |")
        else:
            for g in groups:
                print(f"{g['colour']} at {g['opacity']:.2f} shows {g['shown']} "
                      f"({g['share']:.1%} of ink): {g['ratio']:.2f}:1 "
                      f"(at its median opacity {g['opacity_median']:.2f}: {g['ratio_median']:.2f}:1)")
            print(f"lowest: {lowest:.2f}:1 on {bg_hex}")
    return 1 if failed else 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--min", type=float, default=3.0, help="lowest acceptable ratio (default 3.0)")
    sub = parser.add_subparsers(dest="mode", required=True)

    p_hex = sub.add_parser("hex", help="ratio of two colours")
    p_hex.add_argument("foreground")
    p_hex.add_argument("background")
    p_hex.add_argument("--alpha", type=float, default=1.0, help="foreground opacity, 0-1")
    p_hex.set_defaults(func=_cmd_hex)

    p_png = sub.add_parser("png", help="ink colours of a transparent PNG on a background")
    p_png.add_argument("file", nargs="?")
    p_png.add_argument("background", nargs="?")
    p_png.add_argument("--manifest", help="JSON list of {file, background, label?}, paths relative to it")
    p_png.add_argument("--min-share", type=float, default=0.02,
                       help="smallest share of ink pixels a colour needs to be reported (default 0.02)")
    p_png.add_argument("--ink-alpha", type=float, default=0.5,
                       help="lowest opacity that counts as ink, 0-1 (default 0.5)")
    p_png.set_defaults(func=_cmd_png)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
