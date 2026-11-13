#!/usr/bin/env python3
"""Measure the contrast of logo artwork against the background it is meant for.

Modes:

  hex   The WCAG 2.x contrast ratio of a foreground colour (optionally at an
        opacity) on a background colour.

          python scripts/brand_logo_contrast.py hex '#232734' '#FFFFFF'
          python scripts/brand_logo_contrast.py hex '#B8AECF' '#FFFFFF' --alpha 0.65

  file  Measure an SVG or PNG on a background colour.

        An SVG is rendered 1024px on its long side with edge smoothing off
        (shape-rendering="crispEdges"), so every pixel is either empty or one
        drawn ink (or where see-through inks overlap, their mix) at its exact
        colour and opacity. Every ink is measured, even one that matches the
        background (it fails at 1.00:1). A file that draws its own tile behind
        the mark marks that <rect> data-field="tile": the tile is taken out and
        every ink is judged against the tile's colour, and must lie on it. A
        tile may also be a gradient (fill="url(#id)"): then every ink pixel is
        judged against the gradient's own pixel beneath it, and the lowest
        ratio counts. Where it is opaque, the rendered gradient must be smooth
        (neighbouring fully opaque pixels within 3 levels). Any tile must be
        opaque for 8 pixels of the render around every ink, with anything
        beyond the canvas counted as see-through, so a backing cut to the
        ink's shape, or an ink reaching the canvas edge, is refused.
        This is exact and is what contrast.json gates on. Limits: a shape
        thinner than one pixel of the 1024px render can vanish; SVG blend
        modes (mix-blend-mode) are not modelled, since the file is rendered on
        transparent and laid on the background afterwards; live <text> is
        smoothed even so (it fails, never passes, falsely), so outline text;
        only a marked tile counts as an underlay: an ink drawn over another
        ink is judged against the tile or the background, not that ink; and
        the 8-pixel margin is relative to the render, so a dark plate just
        past it is accepted even where, shown small, it is under a pixel.

        A PNG has smoothed edges, which are indistinguishable from an ink drawn
        at partial opacity, so PNG results are an estimate: near-identical
        colours (within 16 levels) are one colour; within a colour each
        opacity drawn steadily (a peak of 55% or more holding --peak-share of
        that colour's pixels) is an ink; a colour with no steady opacity is
        judged at its 90th-percentile opacity and marked "thin"; colours under
        --min-share of the ink, and pixels under --ink-alpha, are left out.
        Use it for size sweeps and spot checks, not as the gate.

          python scripts/brand_logo_contrast.py file frontend/public/brand/mark-on-dark.svg '#2E3550'

        With --manifest, measures every row of a JSON list of
        {"file": ..., "background": ...} (paths relative to the manifest), or of
        {"base": ..., "rows": [...]} (paths relative to base, which is relative
        to the manifest), and prints a Markdown table.

Exit status: 0 when every ratio reaches --min (default 3.0, compared before
rounding; printed rounded down), 1 when one does not, 2 for bad input or a
missing dependency. Needs Pillow; SVG files also need resvg-py.
"""
from __future__ import annotations

import argparse
import io
import json
import math
import re
import sys
from collections import Counter
from functools import lru_cache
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


SVG_RENDER_SIZE = 1024


TILE = re.compile(r'<rect\b[^>]*\bdata-field="tile"[^>]*/>')


@lru_cache(maxsize=16)
def _crisp_rgba(text: str):
    """RGBA bytes of an SVG rendered without edge smoothing, 1024px on its long side."""
    import resvg_py
    from PIL import Image

    root = re.search(r"<svg\b[^>]*>", text)
    view = re.search(r'viewBox="([^"]+)"', root.group(0)) if root else None
    if not view:
        raise ValueError("no <svg viewBox> to render")
    _, _, vw, vh = (float(v) for v in view.group(1).replace(",", " ").split())
    scale = SVG_RENDER_SIZE / max(vw, vh)
    attrs = re.sub(r'\s(width|height|shape-rendering)="[^"]*"', "", root.group(0))
    attrs = attrs.replace("<svg", f'<svg width="{round(vw * scale)}" height="{round(vh * scale)}" '
                                  'shape-rendering="crispEdges"', 1)
    png = bytes(resvg_py.svg_to_bytes(svg_string=text.replace(root.group(0), attrs, 1)))
    return Image.open(io.BytesIO(png)).convert("RGBA")


def split_tile(text: str):
    """(artwork without its tile, tile colour, tile-only document) of an SVG, or (text, None, None).

    A file that draws its own tile behind the mark (an app icon's field, the
    lilac square, a banner's gradient) marks that one <rect> with
    data-field="tile" and either a solid #RRGGBB fill or a gradient,
    fill="url(#id)". For a gradient the tile colour is None and the tile-only
    document keeps the file's <defs> and stylesheets, so the gradient renders
    as it does in the file. _check_tile then
    requires the rendered tile to be smooth, so it cannot be dark only where
    the ink happens to sit."""
    tiles = TILE.findall(text)
    if len(tiles) != text.count("data-field="):
        raise ValueError('data-field is allowed only as data-field="tile" on one self-closing <rect>')
    if not tiles:
        return text, None, None
    if len(tiles) > 1:
        raise ValueError("more than one tile")
    tile = tiles[0]
    fill = re.search(r'\bfill="(#[0-9A-Fa-f]{6}|url\(#[\w.-]+\))"', tile)
    if not fill or re.search(r"opacity|style=|filter|mask|clip", tile):
        raise ValueError("the tile needs a solid #RRGGBB or url(#gradient) fill and no opacity, style, "
                         "filter, mask or clip")
    root = re.search(r"<svg\b[^>]*>", text).group(0)
    if fill.group(1).startswith("#"):
        return text.replace(tile, "", 1), parse_hex(fill.group(1)), root + tile + "</svg>"
    # Keep every <defs> and every stylesheet, so the gradient renders as it does in the file.
    defs = "".join(re.findall(r"<defs\b.*?</defs>", text, re.S))
    styles = "".join(re.findall(r"<style\b.*?</style>", re.sub(r"<defs\b.*?</defs>", "", text, flags=re.S), re.S))
    return text.replace(tile, "", 1), None, root + defs + styles + tile + "</svg>"


# A gradient tile's neighbouring pixels may differ by at most this many levels in any of
# red, green and blue, in the 1024px render. The brand gradients change by 1 at most.
GRADIENT_STEP = 3
# Every pixel within this many pixels of an ink, in the 1024px render, must be opaque tile
# (beyond the canvas counts as see-through): a tile cannot be a backing cut to the ink.
TILE_MARGIN = 8


def _check_smooth(tile_image):
    """Refuse a gradient tile with an edge inside it: judged under the ink, a tile could
    otherwise be dark exactly there and light everywhere around it. Checked on the
    render, not the SVG source. Only pairs of fully opaque pixels are compared; the
    margin check in _check_tile covers the tile's own edge."""
    from PIL import ImageChops

    w, h = tile_image.size
    alpha = tile_image.getchannel("A").point(lambda v: 255 if v == 255 else 0)
    for a, b in (((0, 0, w - 1, h), (1, 0, w, h)), ((0, 0, w, h - 1), (0, 1, w, h))):
        both = ImageChops.multiply(alpha.crop(a), alpha.crop(b))
        diff = ImageChops.difference(tile_image.convert("RGB").crop(a), tile_image.convert("RGB").crop(b))
        for band in diff.split():
            if ImageChops.multiply(band, both).getextrema()[1] > GRADIENT_STEP:
                raise ValueError(f"the gradient tile changes by more than {GRADIENT_STEP} levels between neighbouring "
                                 "pixels; a tile with an edge in it could hide a different colour under the ink")


def _check_tile(text, art_image, tile_image, tile):
    """Refuse a tile marker that does not describe what the file shows.

    A solid tile drawn alone must be one colour, its declared fill. Any tile,
    solid or gradient, must be opaque under every ink; and the artwork laid
    over the tile must reproduce the whole file (within rounding). That
    catches a tile hidden in <defs>, drawn over the ink, recoloured by CSS,
    stroked, faded or moved by a group, and a see-through gradient. The tile
    must also be opaque for TILE_MARGIN pixels around every ink, so it cannot be
    a backing cut to the ink's shape, and a gradient tile must be smooth
    (_check_smooth)."""
    from PIL import Image, ImageChops

    if tile is not None:
        colours = {c for _, c in tile_image.getcolors(maxcolors=1 << 24) if c[3]}
        if colours != {tile + (255,)}:
            raise ValueError("the tile does not render as its own solid fill")
    else:
        _check_smooth(tile_image)
    from PIL import ImageFilter

    ink = art_image.getchannel("A").point(lambda v: 255 if v else 0)
    see_through = tile_image.getchannel("A").point(lambda v: 0 if v == 255 else 255)
    if ImageChops.multiply(ink, see_through).getextrema()[1]:
        raise ValueError("ink where the tile is missing or see-through; it would be judged against the wrong colour")
    # Beyond the canvas the page shows, so pad with see-through before growing the inks:
    # an ink that reaches the canvas edge has no tile around it there.
    m = TILE_MARGIN
    w, h = ink.size
    near = Image.new("L", (w + 2 * m, h + 2 * m), 0)
    near.paste(ink, (m, m))
    for _ in range(m):
        near = near.filter(ImageFilter.MaxFilter(3))
    outside = Image.new("L", near.size, 255)
    outside.paste(see_through, (m, m))
    if ImageChops.multiply(near, outside).getextrema()[1]:
        raise ValueError(f"the tile is missing or see-through within {TILE_MARGIN} pixels of an ink; what the ink "
                         "is judged against must also be what shows around it")
    composite = Image.alpha_composite(tile_image, art_image)
    if max(high for _, high in ImageChops.difference(composite, _crisp_rgba(text)).getextrema()) > 2:
        raise ValueError("the artwork over its tile does not reproduce the file; the tile is not what lies under the ink")


def measure_svg(path: Path, background: tuple[int, int, int]):
    """Every ink an SVG draws, exactly: one dict per distinct colour and opacity.

    Inks are judged against the background, or, in a file that draws its own
    tile, against that tile, with the tile itself taken out of the artwork
    (so an ink in the tile's colour fails at 1:1). Every ink must then lie on
    the tile. On a gradient tile each ink pixel is judged against the tile
    pixel beneath it; an ink's ratio is its lowest, "on" is the tile colour
    where that happens and "tile_range" the lightest and darkest tile colours
    under any of its pixels."""
    text = Path(path).read_text()
    try:
        art, tile, tile_doc = split_tile(text)
        art_image = _crisp_rgba(art)
        under = background
        if tile_doc is not None:
            tile_image = _crisp_rgba(tile_doc)
            _check_tile(text, art_image, tile_image, tile)
            if tile is None:
                return _measure_on_gradient(art_image, tile_image)
            under = tile
    except ValueError as error:
        raise ValueError(f"{path}: {error}") from None
    data = art_image.tobytes()
    pixels = Counter(data[i:i + 4] for i in range(0, len(data), 4))
    inks = []
    for (r, g, b, a), count in pixels.items():
        if a == 0:
            continue
        shown = blend((r, g, b), under, a / 255)
        inks.append({"colour": to_hex((r, g, b)), "opacity": round(a / 255, 2), "shown": to_hex(shown),
                     "count": count, "ratio": contrast_ratio(shown, under), "thin": False, "on": to_hex(under)})
    total = sum(i["count"] for i in inks)
    for ink in inks:
        ink["share"] = round(ink.pop("count") / total, 3) if total else 0
    return sorted(inks, key=lambda i: -i["share"])


def _measure_on_gradient(art_image, tile_image):
    """measure_svg for a gradient tile: every ink pixel against the tile pixel beneath it."""
    art = art_image.tobytes()
    under = tile_image.convert("RGB").tobytes()
    pairs: Counter = Counter()
    for i in range(len(art) // 4):
        if art[4 * i + 3]:
            pairs[(art[4 * i:4 * i + 4], under[3 * i:3 * i + 3])] += 1
    by_ink: dict = {}
    for (ink, tile_rgb), count in pairs.items():
        r, g, b, a = ink
        tile = tuple(tile_rgb)
        shown = blend((r, g, b), tile, a / 255)
        ratio = contrast_ratio(shown, tile)
        entry = by_ink.setdefault(bytes(ink), {"count": 0, "ratio": float("inf"), "tiles": set()})
        entry["count"] += count
        entry["tiles"].add(tile)
        if ratio < entry["ratio"]:
            entry.update(ratio=ratio, on=tile, shown=shown)
    inks = []
    for ink, entry in by_ink.items():
        r, g, b, a = ink
        tiles = sorted(entry["tiles"], key=relative_luminance)
        inks.append({"colour": to_hex((r, g, b)), "opacity": round(a / 255, 2), "shown": to_hex(entry["shown"]),
                     "count": entry["count"], "ratio": entry["ratio"], "thin": False, "on": to_hex(entry["on"]),
                     "tile_range": (to_hex(tiles[-1]), to_hex(tiles[0]))})
    total = sum(i["count"] for i in inks)
    for ink in inks:
        ink["share"] = round(ink.pop("count") / total, 3) if total else 0
    return sorted(inks, key=lambda i: -i["share"])


def measure_file(path: Path, background, args):
    if path.suffix.lower() == ".svg":
        return measure_svg(path, background)
    return measure_png(path, background, ink_alpha=args.ink_alpha, min_share=args.min_share,
                       peak_share=args.peak_share)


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
    base = None
    if args.manifest:
        manifest = Path(args.manifest)
        data = json.loads(manifest.read_text())
        # A list of rows (paths relative to the manifest), or {"base": ..., "rows": [...]}
        # with paths relative to base, itself relative to the manifest.
        base = manifest.parent / data["base"] if isinstance(data, dict) else manifest.parent
        for row in data["rows"] if isinstance(data, dict) else data:
            rows.append((base / row["file"], row["background"]))
    else:
        if not args.file or not args.background:
            raise ValueError("file mode needs FILE and BACKGROUND, or --manifest")
        rows.append((Path(args.file), args.background))

    failed = False
    if args.manifest:
        print("| File | Background | Inks (ratio) | Lowest |")
        print("|---|---|---|---|")
    for path, bg_hex in rows:
        inks = measure_file(path, parse_hex(bg_hex), args)
        if not inks:
            raise ValueError(f"{path}: no ink found")
        on = inks[0].get("on", to_hex(parse_hex(bg_hex)))
        where = f"`{bg_hex}`" if on == to_hex(parse_hex(bg_hex)) else f"`{bg_hex}`, its tile `{on}`"
        if "tile_range" in inks[0]:
            lightest = max((c for g in inks for c in g["tile_range"]), key=lambda c: relative_luminance(parse_hex(c)))
            darkest = min((c for g in inks for c in g["tile_range"]), key=lambda c: relative_luminance(parse_hex(c)))
            where = f"`{bg_hex}`, its gradient tile `{darkest}`–`{lightest}` under the ink"
        lowest = min(g["ratio"] for g in inks)
        failed |= lowest < args.min
        verdict = "" if lowest >= args.min else ", fails"
        if args.manifest:
            def label(g):
                return (g["colour"] + (f"@{g['opacity']:.0%}" if g["opacity"] < 0.995 else "")
                        + (" thin" if g["thin"] else "") + f" ({shown_ratio(g['ratio'])})")
            main_inks = [g for g in inks if g["share"] >= 0.01] or inks[:1]
            listed = ", ".join(label(g) for g in main_inks)
            rest = [g for g in inks if g not in main_inks]
            if rest:
                listed += f", {len(rest)} more under 1% each (lowest {shown_ratio(min(g['ratio'] for g in rest))})"
            name = path.relative_to(base)
            print(f"| `{name}` | {where} | {listed} | **{shown_ratio(lowest)}:1{verdict}** |")
        else:
            for g in inks:
                print(f"{g['colour']} at {g['opacity']:.2f}{' (thin)' if g['thin'] else ''} shows {g['shown']} "
                      f"({g['share']:.1%} of ink): {shown_ratio(g['ratio'])}:1")
            worst = min(inks, key=lambda g: g["ratio"])
            at = f" (at the tile colour {worst['on']})" if "tile_range" in worst else ""
            print(f"lowest: {shown_ratio(lowest)}:1 on {where.replace('`', '')}{at}{verdict}")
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

    p_png = sub.add_parser("file", aliases=["png"], parents=[common], help="inks of an SVG or PNG on a background")
    p_png.add_argument("file", nargs="?")
    p_png.add_argument("background", nargs="?")
    p_png.add_argument("--manifest", help="JSON list of {file, background}, or {base, rows}; see above")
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
    except (ValueError, OSError, KeyError, ImportError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
