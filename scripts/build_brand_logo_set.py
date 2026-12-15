#!/usr/bin/env python3
"""Build the EquineSync logo files in frontend/public/brand/ from one vector master.

The served files live in frontend/public/brand/. The working files (the master, the
contrast manifest and the README) live in docs/brand/, outside the published folder.

Stages, run from the repository root:

  trace  Traces the approved horse mark (frontend/src/assets/brand/icon_horse_dark.png,
         798x568) into smooth curves, one layer for the outline and one for the circuit
         lines, and writes docs/brand/source/mark-layers.svg. Run it only to
         re-create the master; the committed master is the source of truth.

  build  Reads the master and the bundled fonts and writes every variant: SVG masters,
         PNG renders (only ever scaled down from the vectors) and app icons, plus
         docs/brand/contrast.json (every SVG on each background it is meant for).

  check-sizes  Prints the smallest horse height at which each version holds 3:1 at every
         whole-pixel height from 20 to 64 and 64 sub-pixel offsets: the README's minimum
         sizes. Takes about six minutes.

The wordmark is outlined from the bundled Libre Bodoni at weight 600, with -0.02em tracking,
and the stacked lockup's tagline from Libre Bodoni Italic (500, "In Sync." at 700) on three
stepped lines, all shaped with HarfBuzz so kerning matches the browser. Lockup proportions
follow the Logo component's CSS, except the tagline, which the component still sets in
Source Sans 3 on one or two lines.

Not run in CI. Needs, in a scratch virtualenv:
  pip install pillow==13.0.0 numpy==2.4.6 potracer==0.0.4 resvg-py==0.5.0 fonttools==4.68.0 \
      brotli==1.2.1 uharfbuzz==0.57.0 svgelements==1.9.6
Other versions of resvg or HarfBuzz can change PNG bytes slightly.
"""
from __future__ import annotations

import argparse
import io
import json
import math
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BRAND = ROOT / "frontend/public/brand"
# Working files stay out of the served folder: frontend/public is published on the web and
# copied into every native build, and these are for people and tools, not for viewers.
DOCS = ROOT / "docs/brand"
MASTER = DOCS / "source/mark-layers.svg"
MANIFEST = DOCS / "contrast.json"
APPROVED_PNG = ROOT / "frontend/src/assets/brand/icon_horse_dark.png"
FONTS = ROOT / "frontend/public/fonts/typography"
WORDMARK_FONT = FONTS / "libre-bodoni-normal-v2.005-b31a6bf57f1b.woff2"
TAGLINE_FONT = FONTS / "source-sans-3-normal-v3.052-5f16566f7a40.woff2"

GRAPHITE, NAVY, FROST, LILAC, SILVER, WHITE = "#232734", "#2E3550", "#F7F8FA", "#B8AECF", "#BCC9D6", "#FFFFFF"
PEARL = "#F6F3F1"  # extended palette (founder, 15 Nov 2026): a warm light surface
# Light-tone colours the Logo component already uses: ink "Equine", deep lilac "Sync", muted tagline.
INK, LILAC_DEEP, MUTED, CANVAS = "#2A2A32", "#6E5A99", "#667085", "#F7F5FA"
CIRCUIT_OPACITY = 0.65  # the approved art draws its circuit lines at about 65% opacity
TAGLINE = ["Every Horse.", "Every Task.", "In Sync."]
# The stacked lockup's tagline face (founder, 13 Dec 2026): Libre Bodoni Italic, a little larger
# than the old Source Sans size because the italic's lowercase is smaller, on stepped lines.
TAGLINE_ITALIC_FONT = FONTS / "libre-bodoni-italic-v2.005-f798d75dfccb.woff2"
TAGLINE_ITALIC_SCALE, TAGLINE_ITALIC_LEADING = 1.2, 1.22
_ITALIC_FACES: dict = {}


def tagline_italic(weight: int) -> "Typeface":
    """The italic tagline face at one weight, instanced once per process (instancing is slow)."""
    if weight not in _ITALIC_FACES:
        _ITALIC_FACES[weight] = Typeface(TAGLINE_ITALIC_FONT, weight)
    return _ITALIC_FACES[weight]

# Colour versions. Keys: outline, circuits, circuits_opacity, equine, sync, tagline.
VERSIONS = {
    # Founder, 11 Nov 2026 ("Darken yes"): on light backgrounds the circuit lines are the
    # deep lilac #6E5A99, solid, instead of Smoky Lilac at 65% (1.58:1 on white).
    "on-light": dict(outline=GRAPHITE, circuits=LILAC_DEEP, circuits_opacity=1,
                     equine=INK, sync=LILAC_DEEP, tagline=MUTED),
    "on-dark": dict(outline=FROST, circuits=LILAC, circuits_opacity=CIRCUIT_OPACITY,
                    equine=FROST, sync=LILAC, tagline=SILVER),
    "mono-dark": dict(outline=GRAPHITE, circuits=GRAPHITE, circuits_opacity=1,
                      equine=GRAPHITE, sync=GRAPHITE, tagline=GRAPHITE),
    "mono-white": dict(outline=WHITE, circuits=WHITE, circuits_opacity=1,
                       equine=WHITE, sync=WHITE, tagline=WHITE),
}
# Backgrounds each version is measured on (contrast.json).
# Email header: on-dark, but the horse in one colour (circuits Frost White, solid), because
# the email horse is about 25px tall on a 1x screen (founder rule on variations, README).
EMAIL = dict(VERSIONS["on-dark"], circuits=FROST, circuits_opacity=1)
# The app's sidebar is the navy token #2E3448, so on-dark is measured on it too.
# The brand gradients (docs/brand/brand-colors.json) run top to bottom between two colours
# whose red, green and blue all move the same way, so every colour between is lighter than
# one end and darker than the other: measuring on both ends bounds the whole gradient.
# Sidebar runs Graphite to Navy; Frost runs Frost White to #ECEFF4; Lilac Atmosphere
# runs #D8D2E3 to #E8E3EF. On Lilac Atmosphere only mono-dark: on-light's thin circuit
# lines measure under 2.7:1 on #D8D2E3 at every height from 20 to 64px in a sweep with
# check-sizes' method (the vector is 3.97); check-sizes itself does not measure on-light there.
FROST_END, LILAC_ATMOSPHERE = "#ECEFF4", ["#D8D2E3", "#E8E3EF"]
INTENDED = {"on-light": [WHITE, FROST, CANVAS, FROST_END, PEARL], "on-dark": [GRAPHITE, NAVY, "#2E3448"],
            "mono-dark": [WHITE, FROST, FROST_END, PEARL] + LILAC_ATMOSPHERE, "mono-white": [GRAPHITE, NAVY]}

# Extended palette (founder, 15 Nov 2026; docs/brand/brand-colors.json "extended").
ICE, ICE_MIST, DEEP_ICE, MIDNIGHT_ICE = "#DCEAF4", "#EEF4F9", "#3A6788", "#233C4D"
LAGOON, LAGOON_MIST, DEEP_LAGOON = "#73B2B4", "#E9F6F7", "#3A6B6C"
EUCALYPTUS_MIST, DEEP_EUCALYPTUS = "#EAF5F0", "#446B59"


def _on_light(deep):
    return dict(outline=GRAPHITE, circuits=deep, circuits_opacity=1, equine=INK, sync=deep, tagline=MUTED)


# Logo variations with the extended palette (founder, 15 Nov 2026), and the backgrounds
# each is measured on. Built by build_brand_kit.py into docs/brand/kit/logo-variations/,
# not into the served folder; check-sizes sweeps them with the versions above.
VARIATIONS = {
    "ice-on-dark": (dict(outline=FROST, circuits=ICE, circuits_opacity=CIRCUIT_OPACITY, equine=FROST, sync=ICE,
                         tagline=ICE), [NAVY, GRAPHITE, MIDNIGHT_ICE]),
    "ice-lilac-on-dark": (dict(outline=FROST, circuits=ICE, circuits_opacity=CIRCUIT_OPACITY, equine=FROST, sync=LILAC,
                               tagline=SILVER), [MIDNIGHT_ICE, NAVY, GRAPHITE]),
    # Lagoon at 65% only just passes on navy (3.02:1), so its lines are solid.
    "lagoon-on-dark": (dict(outline=FROST, circuits=LAGOON, circuits_opacity=1, equine=FROST, sync=LAGOON,
                            tagline=SILVER), [GRAPHITE, NAVY, MIDNIGHT_ICE]),
    "lagoon-mist-on-deep-lagoon": (dict(outline=PEARL, circuits=LAGOON_MIST, circuits_opacity=1, equine=PEARL,
                                        sync=LAGOON_MIST, tagline=LAGOON_MIST), [DEEP_LAGOON]),
    "eucalyptus-mist-on-deep-eucalyptus": (dict(outline=PEARL, circuits=EUCALYPTUS_MIST, circuits_opacity=1, equine=PEARL,
                                                sync=EUCALYPTUS_MIST, tagline=EUCALYPTUS_MIST), [DEEP_EUCALYPTUS]),
    "deep-ice": (_on_light(DEEP_ICE), [WHITE, ICE_MIST, PEARL]),
    "deep-lagoon": (_on_light(DEEP_LAGOON), [WHITE, LAGOON_MIST, PEARL]),
    "deep-eucalyptus": (_on_light(DEEP_EUCALYPTUS), [WHITE, EUCALYPTUS_MIST, PEARL]),
}
# Variations whose two inks are within the PNG estimate's 16 levels of each other: check-sizes
# sweeps each as one colour, once in its outline colour and once in its circuit colour, and
# the worse floor counts (the estimate merges near-identical inks and misreads what is left).
ONE_COLOUR_SWEEP = {"eucalyptus-mist-on-deep-eucalyptus"}


# --------------------------------------------------------------------------- trace

# The approved PNG is 798x568, so long shallow curves (the back, the belly, the chest) are
# stair-stepped, and a trace follows the steps as small bumps. Each traced contour is
# therefore sampled finely and its gentle stretches are smoothed along their length, while
# its tight bends keep their traced shape (see _tight); the result is retraced for compact
# curves (see _retrace). Strengths are in source pixels, chosen by eye at 6x.
OUTLINE_SMOOTHING, CIRCUIT_SMOOTHING = 4.0, 2.0
# A stretch keeps its traced shape when it turns more than the first limit within _TIGHT_SPAN
# either side and, if a second limit is given, more than that within _NET_SPAN either side.
# Measured on the outline's trace: every bend kept (among them the hooves, knee, hock, throat,
# nose, muzzle, poll and the ends of the inner lines) turns more than 20.0 degrees within 8px;
# the stair-step bumps on the tail, the back and the belly turn 16.6-20.2 within 3px but only 13.2-14.5 within 8px,
# because a bump turns one way and back. 17 sits in the middle of that gap. One mild bend on
# the hind leg above the hoof (13.3 within 3px, 13.8 within 8px) falls below it and is
# smoothed too. The circuits keep one limit, 30: their dash ends are kept, their connector
# rings' arcs are smoothed.
OUTLINE_TIGHT, CIRCUIT_TIGHT = (12.0, 17.0), (30.0, None)
_STEP, _KNOT = 0.25, 2.5  # sampling step and refitted point spacing, source pixels
_JOIN_KNOT = 1.0  # point spacing of a line with kept stretches, the same for every stretch
# Tight bends keep their traced shape (see _tight): a stretch turning more than the layer's limits
# within _TIGHT_SPAN (and _NET_SPAN) either side. A ring shorter than _MIN_CORNER_LOOP (a connector's hole) is
# smoothed whole. A gentle run shorter than _MIN_SMOOTH_RUN is left as traced too: stair-step
# bumps only show on long shallow edges.
_TIGHT_SPAN, _NET_SPAN, _MIN_CORNER_LOOP = 3.0, 8.0, 30.0  # source pixels
_MIN_SMOOTH_RUN = 12.0  # source pixels


def _bezier(p0, p1, p2, p3, n):
    import numpy as np
    t = np.linspace(0, 1, n, endpoint=False)[:, None]
    return (1 - t) ** 3 * p0 + 3 * (1 - t) ** 2 * t * p1 + 3 * (1 - t) * t * t * p2 + t ** 3 * p3


def _resample(points, step, closed):
    """Points at equal spacing along a polyline (a closed one wraps)."""
    import numpy as np
    p = np.vstack([points, points[:1]]) if closed else points
    d = np.r_[0, np.cumsum(np.linalg.norm(np.diff(p, axis=0), axis=1))]
    n = max(3, int(d[-1] / step))
    s = np.linspace(0, d[-1], n, endpoint=not closed)
    return np.c_[np.interp(s, d, p[:, 0]), np.interp(s, d, p[:, 1])]


def _gauss(points, sigma, closed):
    """Gaussian smoothing along the points; an open run keeps both ends where they are."""
    import numpy as np
    if sigma <= 0:
        return points
    r = int(3 * sigma) + 1
    k = np.exp(-0.5 * (np.arange(-r, r + 1) / sigma) ** 2)
    k /= k.sum()
    if closed:  # wrap by index, so a ring shorter than the kernel still comes back its own length
        padded = points[np.arange(-r, len(points) + r) % len(points)]
    else:
        a, b = points[0], points[-1]
        padded = np.vstack([2 * a - points[1:r + 1][::-1], points, 2 * b - points[-r - 1:-1][::-1]])
    return np.c_[np.convolve(padded[:, 0], k, "valid"), np.convolve(padded[:, 1], k, "valid")]


def _through(points, closed):
    """Cubic curves through the points (Catmull-Rom), as path commands after the first point."""
    n = len(points)
    out = []
    for i in range(n if closed else n - 1):
        p0 = points[(i - 1) % n] if closed or i > 0 else points[i]
        p1, p2 = points[i], points[(i + 1) % n]
        p3 = points[(i + 2) % n] if closed or i + 2 < n else p2
        c1, c2 = p1 + (p2 - p0) / 6, p2 - (p3 - p1) / 6
        out.append(f"C{c1[0]:.2f},{c1[1]:.2f} {c2[0]:.2f},{c2[1]:.2f} {p2[0]:.2f},{p2[1]:.2f}")
    return out


def _tight(ring, limits):
    """Which samples of a closed, evenly sampled ring lie where the line bends tightly: it
    turns more than limits[0] degrees between _TIGHT_SPAN before and after a sample (and, if
    limits[1] is set, more than limits[1] degrees between _NET_SPAN before and after it), widened by
    _TIGHT_SPAN either side. Those stretches (ends, corners, hooves, the ear and nose, the
    tail's tip) keep their traced shape; only the gentle stretches between them, where the
    approved PNG's stair steps show as bumps, are smoothed. Found from the shape itself, so
    a square end potrace drew as a small curve is kept too."""
    import numpy as np
    n = len(ring)
    if n * _STEP < _MIN_CORNER_LOOP:
        return np.zeros(n, bool)  # a small ring, such as a connector's hole, is one smooth curve

    def turn(span):
        k = max(2, round(span / _STEP))
        before, after = ring - np.roll(ring, k, axis=0), np.roll(ring, -k, axis=0) - ring
        cos = (before * after).sum(1) / (np.linalg.norm(before, axis=1) * np.linalg.norm(after, axis=1) + 1e-12)
        return np.degrees(np.arccos(np.clip(cos, -1, 1)))
    limit, net = limits
    w = max(2, round(_TIGHT_SPAN / _STEP))
    tight = turn(_TIGHT_SPAN) > limit
    if net is not None:
        tight &= turn(_NET_SPAN) > net
    widened = np.zeros(n, bool)
    for shift in range(-w, w + 1):
        widened |= np.roll(tight, shift)
    return widened


def smooth_contour(curve, scale, sigma, tight):
    """One potrace curve as a smoothed closed path, in source pixels."""
    import numpy as np

    def xy(p):
        return np.array([p.x, p.y]) / scale
    pts, p0 = [], xy(curve.start_point)
    for seg in curve.segments:
        end = xy(seg.end_point)
        if seg.is_corner:
            c = xy(seg.c)
            for a, b in ((p0, c), (c, end)):
                n = max(2, int(np.linalg.norm(b - a) / 0.05))
                pts.append(a + (b - a) * np.linspace(0, 1, n, endpoint=False)[:, None])
        else:
            c1, c2 = xy(seg.c1), xy(seg.c2)
            n = max(4, int((np.linalg.norm(c1 - p0) + np.linalg.norm(c2 - c1) + np.linalg.norm(end - c2)) / 0.05))
            pts.append(_bezier(p0, c1, c2, end, n))
        p0 = end
    ring = _resample(np.vstack(pts), _STEP, True)
    keep = _tight(ring, tight)
    if not keep.any():
        knots = _resample(_gauss(ring, sigma / _STEP, True), _KNOT, True)
        return f"M{knots[0][0]:.2f},{knots[0][1]:.2f}" + "".join(_through(knots, True)) + "Z"
    # Start where a kept stretch begins, then walk the ring stretch by stretch: kept
    # stretches as traced, gentle ones smoothed with their ends pinned to their neighbours.
    n = len(ring)
    start = int(np.flatnonzero(keep & ~np.roll(keep, 1))[0]) if (~keep).any() else 0
    ring, keep = np.roll(ring, -start, axis=0), np.roll(keep, -start)
    edges = [0] + [i for i in range(1, n) if keep[i] != keep[i - 1]] + [n]
    # One closed curve through every run's points, so a kept stretch and a smoothed one meet
    # without a kink: each point's tangent comes from its neighbours on both sides.
    points = []
    for a, b in zip(edges, edges[1:]):
        run = np.vstack([ring[a:b], ring[b % n][None]])
        smooth = not keep[a]
        if smooth and len(run) * _STEP >= _MIN_SMOOTH_RUN:
            sig = min(sigma / _STEP, (len(run) - 2) / 6)
            # Fade the smoothing in from each end over two widths, so the run leaves its kept
            # neighbours along their own line instead of bending just before the join.
            ends = np.minimum(np.arange(len(run)), np.arange(len(run))[::-1])
            fade = np.clip(ends / (2 * sig), 0, 1)[:, None]
            run = run + (_gauss(run, sig, False) - run) * fade
        # One spacing for every run: a Catmull-Rom curve overshoots where its point spacing jumps.
        points.append(_resample(run, _JOIN_KNOT, False)[:-1])  # the next run starts here
    knots = np.vstack(points)
    out = [f"M{knots[0][0]:.2f},{knots[0][1]:.2f}"] + _through(knots, True)
    return "".join(out) + "Z"


def _retrace(d, width, height, k=8):
    """A smoothed layer as compact curves: rendered at k times and traced again. The smoothed
    path has a point every pixel; at 8x its render's steps are an eighth of a pixel, which
    potrace's curve fitting absorbs, so the result is smooth, a tenth of the size, and keeps
    the traced corners."""
    import numpy as np
    import potrace
    import resvg_py
    from PIL import Image
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width * k}" '
           f'height="{height * k}"><path d="{d}"/></svg>')
    ink = np.asarray(Image.open(io.BytesIO(bytes(resvg_py.svg_to_bytes(svg_string=svg)))).getchannel("A")) >= 128
    curves = potrace.Bitmap(~ink).trace(turdsize=k * k * 2, alphamax=1.0, opticurve=True, opttolerance=0.2)

    def pt(p):
        return f"{p.x / k:.2f},{p.y / k:.2f}"
    parts = []
    for curve in curves:
        part = ["M" + pt(curve.start_point)]
        for seg in curve.segments:
            part.append("L" + pt(seg.c) + "L" + pt(seg.end_point) if seg.is_corner
                        else "C" + pt(seg.c1) + " " + pt(seg.c2) + " " + pt(seg.end_point))
        parts.append("".join(part) + "Z")
    return "".join(parts)


def trace(_args) -> int:
    import numpy as np
    import potrace
    import resvg_py
    from PIL import Image, ImageFilter

    image = Image.open(APPROVED_PNG).convert("RGBA")
    pixels = np.asarray(image).astype(float)
    rgb, alpha = pixels[..., :3], pixels[..., 3] / 255
    is_outline = np.abs(rgb - [0x23, 0x27, 0x34]).sum(-1) < 6
    is_circuit = np.abs(rgb - [0xB8, 0xAE, 0xCF]).sum(-1) < 6
    scale = 4

    def to_path(mask, blur, sigma, tight):
        big = Image.fromarray((np.clip(mask, 0, 1) * 255).astype("uint8"))
        big = big.resize((image.width * scale, image.height * scale), Image.LANCZOS)
        big = big.filter(ImageFilter.GaussianBlur(scale * blur))
        ink = np.asarray(big) > 127
        # potracer traces False pixels, so pass the inverse of the ink.
        curves = potrace.Bitmap(~ink).trace(turdsize=scale * scale * 6, alphamax=1.0,
                                            opticurve=True, opttolerance=0.4)
        return [smooth_contour(curve, scale, sigma, tight) for curve in curves]

    def raster(d):
        svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {image.width} {image.height}" '
               f'width="{image.width}" height="{image.height}"><path d="{d}"/></svg>')
        return np.asarray(Image.open(io.BytesIO(bytes(resvg_py.svg_to_bytes(svg_string=svg)))).getchannel("A")) >= 128

    # The outline has stair-stepped edges, so it gets more smoothing than the circuits.
    outline = "".join(to_path(alpha * is_outline, 1.3, OUTLINE_SMOOTHING, OUTLINE_TIGHT))
    # Pixels under 25% opacity are a faint glow, not circuit lines.
    circuit_parts = to_path(np.where(alpha >= 0.25, alpha, 0) * is_circuit / CIRCUIT_OPACITY, 0.6,
                            CIRCUIT_SMOOTHING, CIRCUIT_TIGHT)
    # Drop the thin lilac rim the PNG has around the outline: circuit pieces lying
    # almost wholly within 2px of the outline.
    near_outline = np.asarray(Image.fromarray(raster(outline).astype("uint8") * 255).filter(ImageFilter.MaxFilter(5))) > 0
    kept = []
    for part in circuit_parts:
        inside = raster(part)
        if inside.sum() and (inside & near_outline).sum() / inside.sum() >= 0.8:
            continue
        kept.append(part)
    circuits = "".join(kept)
    outline, circuits = _retrace(outline, image.width, image.height), _retrace(circuits, image.width, image.height)
    print(f"outline: {len(outline)} chars; circuits: kept {len(kept)} of {len(circuit_parts)} pieces")

    import svgelements as se
    boxes = [se.Path(outline).bbox(), se.Path(circuits).bbox()]
    x0, y0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
    x1, y1 = max(b[2] for b in boxes), max(b[3] for b in boxes)
    MASTER.parent.mkdir(parents=True, exist_ok=True)
    MASTER.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" '
        f'viewBox="{x0:.2f} {y0:.2f} {x1 - x0:.2f} {y1 - y0:.2f}" role="img" aria-label="EquineSync">\n'
        '<title>EquineSync</title>\n'
        f'<!-- Master of the horse mark: a smoothed trace of {APPROVED_PNG.relative_to(ROOT)}. '
        'Two layers; build_brand_logo_set.py recolours them. -->\n'
        f'<path id="circuits" fill="{LILAC}" fill-opacity="{CIRCUIT_OPACITY}" d="{circuits}"/>\n'
        f'<path id="outline" fill="{GRAPHITE}" d="{outline}"/>\n'
        '</svg>\n')
    print(f"wrote {MASTER.relative_to(ROOT)}")
    return 0


def check_trace(_args) -> int:
    """Compare the master with the approved PNG at 1x: overlap (IoU) and ink ratio per layer."""
    import numpy as np
    import resvg_py
    from PIL import Image

    master = MASTER.read_text()
    vb = re.search(r'viewBox="([^"]+)"', master).group(1)
    image = Image.open(APPROVED_PNG).convert("RGBA")
    px = np.asarray(image).astype(float)
    refs = {
        "outline": (px[..., 3] >= 128) & (np.abs(px[..., :3] - [0x23, 0x27, 0x34]).sum(-1) < 6),
        "circuits": (px[..., 3] >= CIRCUIT_OPACITY * 128) & (np.abs(px[..., :3] - [0xB8, 0xAE, 0xCF]).sum(-1) < 6),
    }
    for layer, ref in refs.items():
        d = re.search(rf'id="{layer}"[^>]*d="([^"]+)"', master).group(1)
        svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {image.width} {image.height}" '
               f'width="{image.width}" height="{image.height}"><path d="{d}"/></svg>')
        got = np.asarray(Image.open(io.BytesIO(bytes(resvg_py.svg_to_bytes(svg_string=svg)))).getchannel("A")) >= 128
        print(f"{layer}: IoU {(got & ref).sum() / (got | ref).sum():.3f}, ink ratio {got.sum() / ref.sum():.3f} "
              f"(viewBox {vb})")
        if layer == "outline":
            from PIL import ImageFilter
            near = np.asarray(Image.fromarray(got.astype("uint8") * 255).filter(ImageFilter.MaxFilter(5))) > 0
    # The PNG has a 1px lilac rim along every outline edge, which the master drops on purpose.
    ref, got_c = refs["circuits"] & ~near, None
    d = re.search(r'id="circuits"[^>]*d="([^"]+)"', master).group(1)
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {image.width} {image.height}" '
           f'width="{image.width}" height="{image.height}"><path d="{d}"/></svg>')
    got_c = (np.asarray(Image.open(io.BytesIO(bytes(resvg_py.svg_to_bytes(svg_string=svg)))).getchannel("A")) >= 128) & ~near
    print(f"circuits away from the outline (rim excluded): IoU {(got_c & ref).sum() / (got_c | ref).sum():.3f}, "
          f"ink ratio {got_c.sum() / ref.sum():.3f}; rim pixels in the PNG: {(refs['circuits'] & near).sum()}")
    return 0


# --------------------------------------------------------------------------- type

class Typeface:
    """A variable woff2 instanced at one weight, shaped with HarfBuzz, outlined with fontTools."""

    def __init__(self, path: Path, weight: int):
        import uharfbuzz as hb
        from fontTools.ttLib import TTFont
        from fontTools.varLib.instancer import instantiateVariableFont

        font = instantiateVariableFont(TTFont(path), {"wght": weight})
        font.flavor = None
        buf = io.BytesIO()
        font.save(buf)
        self.tt = TTFont(io.BytesIO(buf.getvalue()))
        self.upem = self.tt["head"].unitsPerEm
        self.cap = self.tt["OS/2"].sCapHeight
        self.glyphs = self.tt.getGlyphSet()
        self.order = self.tt.getGlyphOrder()
        self.hb_font = hb.Font(hb.Face(buf.getvalue()))
        self.hb = hb

    def run(self, text: str, tracking_em: float = 0.0):
        """Return [(glyph name, x in font units, character index)] and the advance width."""
        buf = self.hb.Buffer()
        buf.add_str(text)
        buf.guess_segment_properties()
        self.hb.shape(self.hb_font, buf, {"kern": True, "liga": True})
        x, out = 0, []
        for info, pos in zip(buf.glyph_infos, buf.glyph_positions):
            out.append((self.order[info.codepoint], x + pos.x_offset, info.cluster))
            x += pos.x_advance + tracking_em * self.upem
        return out, x - tracking_em * self.upem  # no tracking after the last letter

    def outline(self, name: str) -> str:
        from fontTools.pens.svgPathPen import SVGPathPen
        pen = SVGPathPen(self.glyphs)
        self.glyphs[name].draw(pen)
        return pen.getCommands()

    def ink_box(self, glyph_run):
        from fontTools.pens.boundsPen import BoundsPen
        x0 = y0 = float("inf")
        x1 = y1 = float("-inf")
        for name, gx, _ in glyph_run:
            pen = BoundsPen(self.glyphs)
            self.glyphs[name].draw(pen)
            if pen.bounds:
                a, b, c, d = pen.bounds
                x0, y0, x1, y1 = min(x0, gx + a), min(y0, b), max(x1, gx + c), max(y1, d)
        return x0, y0, x1, y1


def text_paths(face: Typeface, text: str, size: float, left: float, baseline: float,
               colour_for, tracking_em: float = 0.0):
    """Paths for one line of text. colour_for(char index) -> colour. Returns (paths, ink box)."""
    run, _ = face.run(text, tracking_em)
    k = size / face.upem
    paths = []
    for name, gx, cluster in run:
        d = face.outline(name)
        if d:
            paths.append((d, colour_for(cluster), 1.0,
                          f"translate({left + gx * k:.3f} {baseline:.3f}) scale({k:.6f} {-k:.6f})"))
    a, b, c, d = face.ink_box(run)
    return paths, (left + a * k, baseline - d * k, left + c * k, baseline - b * k)


# --------------------------------------------------------------------------- compose

def load_master():
    master = MASTER.read_text()
    vb = [float(v) for v in re.search(r'viewBox="([^"]+)"', master).group(1).split()]
    layers = {name: re.search(rf'id="{name}"[^>]*d="([^"]+)"', master).group(1) for name in ("outline", "circuits")}
    return vb, layers


def mark_paths(version, x, y, height, vb, layers, extra_stroke=0.0, circuits=True):
    """The horse placed with its top-left at (x, y) and the given height."""
    k = height / vb[3]
    tf = f"translate({x:.3f} {y:.3f}) scale({k:.6f}) translate({-vb[0]:.3f} {-vb[1]:.3f})"
    out = []
    if circuits:
        out.append((layers["circuits"], version["circuits"], version["circuits_opacity"], tf))
    out.append((layers["outline"], version["outline"], 1.0, tf, extra_stroke))
    return out, (x, y, x + vb[2] * k, y + height)


def path_markup(paths) -> str:
    """<path> elements for (d, fill, opacity, transform[, extra stroke]) tuples."""
    out = []
    for p in paths:
        d, fill, opacity, tf = p[:4]
        stroke = p[4] if len(p) > 4 else 0
        attrs = f'fill="{fill}"' + (f' fill-opacity="{opacity}"' if opacity < 1 else "")
        if stroke:
            attrs += f' stroke="{fill}" stroke-width="{stroke:.3f}" stroke-linejoin="round"'
        out.append(f'<path transform="{tf}" {attrs} d="{d}"/>')
    return "".join(out)


def svg_doc(paths, box, *, pad=0.0, background=None, width=None, height=None, rounded=0.0, extra=""):
    x0, y0, x1, y1 = box
    x0, y0, x1, y1 = x0 - pad, y0 - pad, x1 + pad, y1 + pad
    w, h = x1 - x0, y1 - y0
    size = f' width="{width:.0f}" height="{height:.0f}"' if width else ""
    body = []
    if background:
        body.append(f'<rect x="{x0:.3f}" y="{y0:.3f}" width="{w:.3f}" height="{h:.3f}" '
                    f'rx="{rounded * w:.3f}" fill="{background}" data-field="tile"/>')
    body.append(extra)
    body.append(path_markup(paths))
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{x0:.3f} {y0:.3f} {w:.3f} {h:.3f}"{size} '
            f'role="img" aria-label="EquineSync"><title>EquineSync</title>' + "".join(body) + "</svg>\n")


def compose(kind, version, vb, layers, wordmark: Typeface, tagline: Typeface):
    """Return (paths, ink box, mark height) for one piece in one colour version."""
    H = vb[3]  # the mark's height is the unit everything else is measured in

    def sync_split(colours):
        return lambda i: colours["equine"] if i < 6 else colours["sync"]

    if kind == "mark":
        paths, box = mark_paths(version, 0, 0, H, vb, layers)
        return paths, box, H
    if kind == "wordmark":
        size = 1000.0
        paths, box = text_paths(wordmark, "EquineSync", size, 0, 0, sync_split(version), -0.02)
        return paths, box, wordmark.cap * size / wordmark.upem * 2  # clear space unit: 2 cap heights
    if kind == "lockup-horizontal":
        # Logo.jsx compact lockup at size 36: horse ink 25.9px tall, 28px wordmark, the
        # wordmark's capital band centred 0.18 mark-heights above the horse's centre,
        # 0.61 mark-heights from the horse's right edge to the wordmark.
        mpaths, mbox = mark_paths(version, 0, 0, H, vb, layers)
        size = 1.08 * H
        cap = wordmark.cap * size / wordmark.upem
        baseline = H / 2 - 0.18 * H + cap / 2
        tpaths, tbox = text_paths(wordmark, "EquineSync", size, mbox[2] + 0.61 * H, baseline,
                                  sync_split(version), -0.02)
        box = (min(mbox[0], tbox[0]), min(mbox[1], tbox[1]), max(mbox[2], tbox[2]), max(mbox[3], tbox[3]))
        return mpaths + tpaths, box, H
    if kind == "lockup-stacked":
        # Logo.jsx primary lockup at size 192: 48px wordmark, 18px tagline, centred.
        size, tsize = 0.348 * H, 0.1305 * H
        mpaths, mbox = mark_paths(version, 0, 0, H, vb, layers)
        centre = mbox[2] / 2
        cap = wordmark.cap * size / wordmark.upem
        baseline = H + 0.207 * H + cap
        _, adv = wordmark.run("EquineSync", -0.02)
        wpaths, wbox = text_paths(wordmark, "EquineSync", size, 0, baseline, sync_split(version), -0.02)
        shift = centre - (wbox[0] + wbox[2]) / 2
        wpaths = [(d, f, o, f"translate({shift:.3f} 0) " + tf) for d, f, o, tf in wpaths]
        wbox = (wbox[0] + shift, wbox[1], wbox[2] + shift, wbox[3])
        # Tagline (founder, 13 Dec 2026): three stepped lines in Libre Bodoni Italic, the last,
        # "In Sync.", bolder and in the version's "Sync" colour. Each line steps right of the one
        # above; the block stays inside the wordmark's width, centred under it.
        tsize *= TAGLINE_ITALIC_SCALE
        faces = [tagline_italic(500), tagline_italic(500), tagline_italic(700)]
        colours = [version["tagline"], version["tagline"], version["sync"]]
        widths = [f.run(line)[1] * tsize / f.upem for f, line in zip(faces, TAGLINE)]
        half = (wbox[2] - wbox[0]) / 2
        step = max(0.0, min(2.2 * tsize, half - max(widths) / 2))
        tcap = faces[0].cap * tsize / faces[0].upem
        tbaseline = baseline + 0.204 * H + tcap
        paths, box = mpaths + wpaths, [mbox[0], mbox[1], mbox[2], wbox[3]]
        box = [min(box[0], wbox[0]), box[1], max(box[2], wbox[2]), wbox[3]]
        for j, (face, line, colour) in enumerate(zip(faces, TAGLINE, colours)):
            lpaths, lbox = text_paths(face, line, tsize, 0, tbaseline, lambda i, c=colour: c)
            s = centre + (j - 1) * step - (lbox[0] + lbox[2]) / 2
            paths += [(d, f, o, f"translate({s:.3f} 0) " + tf) for d, f, o, tf in lpaths]
            box = [min(box[0], lbox[0] + s), box[1], max(box[2], lbox[2] + s), max(box[3], lbox[3])]
            tbaseline += TAGLINE_ITALIC_LEADING * tsize
        return paths, tuple(box), H
    raise ValueError(kind)


def medallion(vb, layers, size, *, ring_radius=0.4355, ring_width=0.0293, horse_width=0.737, corner=0.0):
    """The app-icon medallion (#1179): Graphite field, Smoky Lilac ring, frost horse.
    Defaults are measured from the 1024px iOS icon (#1179): ring centre radius 446px,
    width 30px, horse 755px wide."""
    version = VERSIONS["on-dark"]
    k = horse_width * size / vb[2]
    h = vb[3] * k
    paths, _ = mark_paths(version, (size - horse_width * size) / 2, (size - h) / 2, h, vb, layers)
    ring = (f'<defs><linearGradient id="es-medallion-ring" x1="0" y1="0" x2="0" y2="1">'
            f'<stop offset="0" stop-color="#C5BDD6"/><stop offset="1" stop-color="#9286B3"/></linearGradient></defs>'
            f'<circle cx="{size / 2}" cy="{size / 2}" r="{ring_radius * size:.3f}" fill="none" '
            f'stroke="url(#es-medallion-ring)" stroke-width="{ring_width * size:.3f}"/>')
    return svg_doc(paths, (0, 0, size, size), background=GRAPHITE, width=size, height=size,
                   rounded=corner, extra=ring)


# --------------------------------------------------------------------------- build

def render(svg: str):
    import resvg_py
    from PIL import Image
    return Image.open(io.BytesIO(bytes(resvg_py.svg_to_bytes(svg_string=svg)))).convert("RGBA")


def build(_args) -> int:
    vb, layers = load_master()
    wordmark = Typeface(WORDMARK_FONT, 600)
    tagline = Typeface(TAGLINE_FONT, 500)
    written, manifest = [], []

    def save_svg(rel, text, backgrounds=()):
        path = BRAND / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        written.append(rel)
        # contrast.json gates on the vectors. Every PNG is rendered from the same paths and
        # colours (some with padding, a thicker favicon stroke or the medallion's geometry).
        # A file with its own tile (data-field="tile") is judged against that tile.
        for bg in backgrounds:
            manifest.append({"file": rel, "background": bg})

    def save_png(rel, svg):
        path = BRAND / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        render(svg).save(path, optimize=True)
        written.append(rel)

    pieces = ["mark", "lockup-horizontal", "lockup-stacked", "wordmark"]
    for name, version in VERSIONS.items():
        for kind in pieces:
            paths, box, unit = compose(kind, version, vb, layers, wordmark, tagline)
            save_svg(f"{kind}-{name}.svg", svg_doc(paths, box), INTENDED[name])
            pad = 0.25 * unit
            w, h = box[2] - box[0] + 2 * pad, box[3] - box[1] + 2 * pad
            if kind == "mark":
                # In-app sizes: image height, clear space included.
                for target in (36, 64, 80, 192):
                    for mult in (1, 2, 3):
                        px = target * mult
                        suffix = "" if mult == 1 else f"@{mult}x"
                        save_png(f"png/mark-{name}-{target}{suffix}.png",
                                 svg_doc(paths, box, pad=pad, width=w * px / h, height=px))
                save_png(f"png/mark-{name}-512.png", svg_doc(paths, box, pad=pad, width=w * 512 / h, height=512))
            else:
                save_png(f"png/{kind}-{name}-1200w.png", svg_doc(paths, box, pad=pad, width=1200, height=h * 1200 / w))

    # Mark on a Smoky Lilac tile: graphite horse, solid circuits.
    paths, box, unit = compose("mark", VERSIONS["mono-dark"], vb, layers, wordmark, tagline)
    pad = 0.25 * unit
    side = max(box[2] - box[0], box[3] - box[1]) + 2 * pad
    cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    square = (cx - side / 2, cy - side / 2, cx + side / 2, cy + side / 2)
    save_svg("mark-on-lilac.svg", svg_doc(paths, square, background=LILAC), [LILAC])
    save_png("png/mark-on-lilac-512.png", svg_doc(paths, square, background=LILAC, width=512, height=512))

    # Email: the compact lockup at 2x of 220px wide, and the mark alone at 2x of 42px square.
    # On a 1x screen the email horse is 25-27px tall, under the two-colour minimum, so its
    # horse is one colour (EMAIL); the wordmark keeps the on-dark colours.
    paths, box, unit = compose("lockup-horizontal", EMAIL, vb, layers, wordmark, tagline)
    w, h = box[2] - box[0], box[3] - box[1]
    save_svg("email/lockup-horizontal-email.svg", svg_doc(paths, box), [NAVY])
    save_png("email/lockup-horizontal-email-440.png", svg_doc(paths, box, width=440, height=h * 440 / w))
    paths, box, unit = compose("mark", EMAIL, vb, layers, wordmark, tagline)
    side = box[2] - box[0]
    sq = (box[0], (box[1] + box[3]) / 2 - side / 2, box[2], (box[1] + box[3]) / 2 + side / 2)
    save_svg("email/mark-email.svg", svg_doc(paths, sq), [NAVY])
    save_png("email/mark-email-84.png", svg_doc(paths, sq, width=84, height=84))

    # App icons.
    save_svg("app-icons/medallion.svg", medallion(vb, layers, 1024), [GRAPHITE])
    for px in (1024, 512, 192, 180):
        name = {1024: "medallion-1024", 512: "icon-512", 192: "icon-192", 180: "apple-touch-icon-180"}[px]
        save_png(f"app-icons/{name}.png", medallion(vb, layers, px))
    # Maskable: the whole medallion inside the 80% safe-zone circle, with a margin: the
    # ring's outer edge at 39% of the size.
    for px in (192, 512):
        scale = 0.39 / (0.4355 + 0.0293 / 2)
        save_png(f"app-icons/icon-maskable-{px}.png",
                 medallion(vb, layers, px, ring_radius=0.4355 * scale, ring_width=0.0293 * scale,
                           horse_width=0.737 * scale))
    # Favicons: frost horse on a rounded Graphite tile, outline thickened so it holds at
    # 16-48px. No circuits: at 48px the horse is 25px tall, under the two-colour minimum.
    icons = {}
    for px, stroke_px in ((16, 0.6), (32, 0.45), (48, 0.3)):
        inner = 0.88 * px
        k = inner / vb[2]
        h = vb[3] * k
        paths, _ = mark_paths(VERSIONS["on-dark"], (px - inner) / 2, (px - h) / 2, h, vb, layers,
                              extra_stroke=stroke_px / k, circuits=False)
        svg = svg_doc(paths, (0, 0, px, px), background=GRAPHITE, width=px, height=px, rounded=0.22)
        if px == 48:
            save_svg("app-icons/favicon.svg", svg, [GRAPHITE])
        save_png(f"app-icons/favicon-{px}.png", svg)
        icons[px] = render(svg)
    ico = BRAND / "app-icons/favicon.ico"
    icons[48].save(ico, sizes=[(16, 16), (32, 32), (48, 48)], append_images=[icons[16], icons[32]])
    written.append("app-icons/favicon.ico")

    base = os.path.relpath(BRAND, MANIFEST.parent)
    MANIFEST.write_text(json.dumps({"base": base, "rows": manifest}, indent=1) + "\n")
    print(f"wrote {len(written)} files under {BRAND.relative_to(ROOT)} and {MANIFEST.relative_to(ROOT)}")
    return 0


def check_sizes(_args) -> int:
    """Smallest horse height, in device pixels, at which each version holds 3:1 wherever it
    lands on the pixel grid: every whole-pixel height from 20 to 64, each rendered at 64
    sub-pixel offsets (an 8 x 8 grid), measured with the PNG method.

    Only the version's own ink colours are judged. Where a circuit line meets the outline,
    smoothing mixes the two colours into a few pixels of neither; those belong to the
    junction, not to an ink."""
    import tempfile
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import brand_logo_contrast as contrast

    vb, layers = load_master()
    offsets = [(dx / 8, dy / 8) for dx in range(8) for dy in range(8)]
    heights = list(range(20, 65))
    with tempfile.TemporaryDirectory() as tmp:
        sweep = list(VERSIONS.items()) + [("email", EMAIL)]
        for k, (v, _) in VARIATIONS.items():
            if k in ONE_COLOUR_SWEEP:
                for key in ("outline", "circuits"):
                    one = {part: v[key] for part in ("outline", "circuits", "equine", "sync", "tagline")}
                    sweep.append((f"{k} (as one colour, {v[key]})", dict(v, **one)))
            else:
                sweep.append((k, v))
        for name, version in sweep:
            base = name.split(" (")[0]
            backgrounds = VARIATIONS[base][1] if base in VARIATIONS else INTENDED.get(name, [NAVY])
            paths, box = mark_paths(version, 0, 0, vb[3], vb, layers)
            design = [contrast.parse_hex(version[key]) for key in ("outline", "circuits")]

            def own(ink):
                rgb = contrast.parse_hex(ink["colour"])
                return any(sum(abs(x - y) for x, y in zip(rgb, d)) <= 16 for d in design)
            worst = {}
            for h in heights:
                k = h / vb[3]
                w = vb[2] * k
                low = 99.0
                for dx, dy in offsets:
                    cw, ch = math.ceil(w) + 2, math.ceil(h) + 2
                    view = (box[0] - (1 + dx) / k, box[1] - (1 + dy) / k, box[0] - (1 + dx) / k + cw / k,
                            box[1] - (1 + dy) / k + ch / k)
                    f = Path(tmp) / "m.png"
                    render(svg_doc(paths, view, width=cw, height=ch)).save(f)
                    for bg in backgrounds:
                        inks = [g for g in contrast.measure_png(f, contrast.parse_hex(bg)) if own(g)]
                        if not inks:
                            raise ValueError(f"{name} at {h}px on {bg}: none of its own inks found")
                        low = min(low, min(g["ratio"] for g in inks))
                worst[h] = low
            floor = next((h for h in heights if all(worst[x] >= 3.0 for x in heights if x >= h)), None)
            print(f"{name}: holds 3:1 at every offset from a horse {floor}px tall; "
                  + " ".join(f"{h}:{worst[h]:.2f}" for h in heights))
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="stage", required=True)
    sub.add_parser("trace", help="re-create the master from the approved PNG").set_defaults(func=trace)
    sub.add_parser("check-trace", help="compare the master with the approved PNG").set_defaults(func=check_trace)
    sub.add_parser("build", help="write every variant from the master").set_defaults(func=build)
    sub.add_parser("check-sizes", help="measure the smallest horse that holds 3:1").set_defaults(func=check_sizes)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
