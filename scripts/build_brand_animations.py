#!/usr/bin/env python3
"""Build EquineSync's brand animations: the logo in motion, and EquineSync Stead, the mascot.

The founder asked for more animations on 17 Nov 2026, including some with Stead. Every word
drawn is the approved tagline, the web address or the wordmark (all three in
docs/brand/marketing/copy/tier-2-copy.md); scripts/tests/test_brand_animations.py checks it.

Stead comes only from the founder-supplied V0.3.1 artwork accessioned under docs/stead/v0.3.1/
(the sprite strips: canter, jump and wave). The builder checks each strip against its accession
record by SHA-256 before using it, removes the campaign yellow with the app's own key
(backend/scripts/stead_wave_frames.py), cuts the poses out and never changes the source.

Writes, under docs/brand/marketing/animation/:

  overview-logo.png, overview-stead.png   Key frames of every animation, one row each.
  gate/<animation>.svg                    The last frame's logo, words and lines (no Stead
                                          sprite) on its background, for the logo gate.
  contrast.json                           The gate's manifest (brand_logo_contrast.py --manifest).

With --out-dir (outside the repository) it renders every animation at 30 fps:

  <animation>.mp4        H.264, for social posts, reels, demos and the website.
  <animation>.gif        A smaller preview (or the sticker itself).
  <animation>.mov        ProRes 4444 with transparency, for the pieces that go over video
                         (the transition and the lower third).
  <animation>.png/.webp  Animated PNG and WebP with transparency, for the stickers.

  python scripts/build_brand_animations.py build --out-dir /Volumes/EquineSync/Evidence/2026-11-17-brand-animations
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_brand_kit as kit  # noqa: E402
import build_brand_logo_set as logo  # noqa: E402
import build_brand_marketing as mk  # noqa: E402
import build_brand_marketing_tier2 as t2  # noqa: E402

ROOT = logo.ROOT
OUT = logo.DOCS / "marketing" / "animation"
ART = ROOT / "docs" / "stead" / "v0.3.1"
ACCESSION = ROOT / "docs" / "stead" / "STEAD_V0.3.1_ACCESSION.json"
FPS = 30
URL, TAGLINE = t2.URL, t2.TAGLINE
LAVENDER = t2.LAVENDER
# Drawn words: all in the approved tier 2 copy (the tests check it). The wordmark is drawn as
# the logo piece; the tagline's three sentences are drawn one at a time in the tagline reveal.
ALSO_DRAWN = (TAGLINE, URL, "EquineSync", *logo.TAGLINE)
BG = "sidebar"  # launch screen B's gradient, the app's own dark ground

# name: (width, height, seconds, group). The group sets the overview sheet; "transparent" pieces
# have no background and render as ProRes 4444 (or animated PNG and WebP for the stickers).
PIECES = {
    "logo-reveal-1080x1920": (1080, 1920, 3.0, "logo"),
    "logo-reveal-1920x1080": (1920, 1080, 3.0, "logo"),
    "tagline-reveal-1080x1080": (1080, 1080, 4.0, "logo"),
    "tagline-reveal-1080x1920": (1080, 1920, 4.0, "logo"),
    "sync-line-transition-1920x1080": (1920, 1080, 1.0, "logo"),
    "circuit-glow-loop-1920x1080": (1920, 1080, 4.0, "logo"),
    "circuit-glow-loop-1080x1080": (1080, 1080, 4.0, "logo"),
    "lower-third-1920x1080": (1920, 1080, 4.5, "logo"),
    "stead-canter-wave-1080x1350": (1080, 1350, 5.7, "stead"),
    "stead-canter-wave-1080x1920": (1080, 1920, 5.7, "stead"),
    "stead-canter-wave-1080x1080": (1080, 1080, 5.7, "stead"),
    "stead-jump-1080x1080": (1080, 1080, 5.0, "stead"),
    "stead-jump-1080x1920": (1080, 1920, 5.0, "stead"),
    "stead-canter-loop-1920x1080": (1920, 1080, 1.6, "stead"),
    "stead-canter-loop-1500x500": (1500, 500, 1.6, "stead"),
    "stead-sticker-wave-512": (512, 512, 1.4, "stead"),
    "stead-sticker-canter-512": (512, 512, 0.8, "stead"),
    "stead-sticker-jump-512": (512, 512, 1.6, "stead"),
    "stead-end-card-1920x1080": (1920, 1080, 4.5, "stead"),
    "stead-end-card-1080x1080": (1080, 1080, 4.5, "stead"),
}
TRANSPARENT = {"sync-line-transition-1920x1080", "lower-third-1920x1080",
               "stead-sticker-wave-512", "stead-sticker-canter-512", "stead-sticker-jump-512"}
STICKERS = {n for n in PIECES if "-sticker-" in n}
LOOPS = {n for n in PIECES if "-loop-" in n} | STICKERS
# Pieces with no logo or words in their last frame: nothing for the logo gate to judge.
NO_GATE = {"sync-line-transition-1920x1080", "stead-canter-loop-1920x1080", "stead-canter-loop-1500x500"} | STICKERS

# The founder's strips, as accessioned. Wave poses (stead_wave_frames.py): 3 rest, 1 lift, 2 reach.
STRIPS = {"canter": ("Equine Sync Stead Canter Right.jpeg", 8),
          "jump": ("Equine Sync Stead Jump.jpeg", 5),
          "wave": ("Equine Sync Stead Wave.jpeg", 4)}
WAVE_REST, WAVE_LIFT, WAVE_REACH = 3, 1, 2
CANTER_STEP = 3  # video frames per canter pose: 10 poses a second, 1.25 strides


def ease(t, a=0.0, b=1.0):
    """Smoothstep of t over [a, b], clamped to 0..1."""
    x = min(1.0, max(0.0, (t - a) / (b - a)))
    return x * x * (3 - 2 * x)


def out_back(x):
    """An ease that overshoots a little and settles (for the rings popping in)."""
    x = min(1.0, max(0.0, x))
    c = 1.70158
    return 1 + (c + 1) * (x - 1) ** 3 + c * (x - 1) ** 2


# ---------------------------------------------------------------------- Stead poses


class Pose:
    """One cut-out pose: an RGBA image and the point in it that stands on the ground line."""

    def __init__(self, image, ax, ay):
        self.image, self.ax, self.ay = image, ax, ay

    def scaled(self, k):
        from PIL import Image
        w, h = max(1, round(self.image.width * k)), max(1, round(self.image.height * k))
        img = self.image.convert("RGBa").resize((w, h), Image.LANCZOS).convert("RGBA")
        return Pose(img, self.ax * k, self.ay * k)


def verified_strip(name: str) -> Path:
    """The accessioned strip, refused unless its bytes match the accession record."""
    record = {f["path"]: f["sha256"] for f in json.loads(ACCESSION.read_text())["files"]}
    path = ART / name
    if name not in record:
        raise SystemExit(f"{name} is not in {ACCESSION.relative_to(ROOT)}")
    if hashlib.sha256(path.read_bytes()).hexdigest() != record[name]:
        raise SystemExit(f"{name} does not match its accession record")
    return path


def cut_poses(kind: str) -> list:
    """The strip's poses, keyed and cut out, each anchored where the artist stood it.

    The canter and jump horses overlap each other's columns, so each one is grown through its
    own touching ink from the opaque pixel nearest its slot's centre; the builder refuses a
    strip where two horses touch. Ink not within a pixel of solid ink (JPEG specks the key
    leaves near the outline) is dropped. Canter poses keep the strip's own ground and slot centre
    (the artist's bounce); jump poses stand on their own lowest point (the strip has no common
    ground; the builder supplies the leap's arc); the wave poses stand on their hind hooves, as in
    the app's launch wave.
    """
    import numpy as np
    from PIL import Image
    sys.path.insert(0, str(ROOT / "backend" / "scripts"))
    import stead_wave_frames as swf
    name, count = STRIPS[kind]
    rgb = np.asarray(Image.open(verified_strip(name)).convert("RGB"), dtype=np.float64)
    rgba = swf.key_out(rgb)
    alpha = rgba[..., 3]
    solid = alpha > 20
    core = alpha >= 250
    near = core.copy()
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            near |= np.roll(np.roll(core, dy, 0), dx, 1)
    ys, xs = np.nonzero(core)
    masks, taken = [], np.zeros_like(solid)
    for i in range(count):
        cy, cx = rgba.shape[0] / 2, (i + 0.5) * rgba.shape[1] / count
        j = int(np.argmin((ys - cy) ** 2 + (xs - cx) ** 2))
        keep = np.zeros_like(solid)
        keep[ys[j], xs[j]] = True
        while True:
            grown = keep.copy()
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    grown |= np.roll(np.roll(keep, dy, 0), dx, 1)
            grown &= solid
            if (grown == keep).all():
                break
            keep = grown
        if (keep & taken).any():
            raise SystemExit(f"{name}: pose {i + 1} touches its neighbour")
        taken |= keep
        masks.append(keep & near)
    ground = max(int(np.nonzero(m.any(axis=1))[0].max()) for m in masks)
    poses = []
    for i, m in enumerate(masks):
        rows, cols = np.nonzero(m.any(axis=1))[0], np.nonzero(m.any(axis=0))[0]
        top, bottom, left, right = rows[0], rows[-1] + 1, cols[0], cols[-1] + 1
        part = rgba[top:bottom, left:right].copy()
        part[~m[top:bottom, left:right]] = 0
        if kind == "wave":
            hx, gy, _ = swf.anchor(part[..., 3])
            ax, ay = hx, gy
        elif kind == "jump":  # the jump strip's poses share no baseline: each stands on its lowest point
            ax, ay = (right - left) / 2, bottom - top
        else:
            ax, ay = (i + 0.5) * rgba.shape[1] / count - left, ground - top
        img = Image.fromarray(np.round(part).clip(0, 255).astype(np.uint8), "RGBA")
        poses.append(Pose(img, float(ax), float(ay)))
    return poses


# ---------------------------------------------------------------------- the builder


class Animations:
    def __init__(self, out_dir: Path | None):
        self.m = mk.Marketing(None)
        self.k = self.m.k
        self.t = t2.Tier2(None)
        self.out_dir = out_dir
        self.manifest: list[dict] = []
        self.written: list[str] = []
        self.keyframes: dict[str, list] = {}
        self._poses: dict = {}
        self._scaled: dict = {}
        self._cache: dict = {}
        self.fill, self.defs, self.ends = mk.fill_of(BG)
        _, self.horse_box, _ = self.k.piece("mark", mk.version_of("ice-on-dark"))

    # -------------------------------------------------------------- drawing helpers

    def poses(self, kind):
        if kind not in self._poses:
            self._poses[kind] = cut_poses(kind)
        return self._poses[kind]

    def pose(self, kind, i, height):
        """Pose i of a strip, scaled so the strip's standing horse is `height` px tall."""
        key = (kind, i, round(height))
        if key not in self._scaled:
            poses = self.poses(kind)
            # canter: the tallest stride stands for the standing height (its legs reach less);
            # jump: the first pose stands; wave: every pose stands.
            ref = {"canter": max(p.image.height for p in poses) / 0.86, "jump": poses[0].image.height,
                   "wave": max(p.image.height for p in poses)}[kind]
            self._scaled[key] = poses[i].scaled(height / ref)
        return self._scaled[key]

    def doc(self, W, H, body, transparent=False):
        if transparent:
            return logo.svg_doc([], (0, 0, W, H), width=W, height=H, extra=body)
        return logo.svg_doc([], (0, 0, W, H), background=self.fill, width=W, height=H, extra=self.defs + body)

    def render(self, svg):
        if svg not in self._cache:
            if len(self._cache) > 6:
                self._cache.clear()
            self._cache[svg] = logo.render(svg)
        return self._cache[svg].copy()

    def text(self, face, words, size, x, baseline, colour, anchor="middle", opacity=1.0, rise=0.0):
        if opacity <= 0:
            return ""
        paths, _ = self.k.text(face, words, size, x, baseline + rise, colour, anchor)
        return f'<g opacity="{opacity:.3f}">{logo.path_markup(paths)}</g>'

    def sync_line(self, x0, x1, y, colour, stroke, *, grow=1.0, rings=1.0, opacity=1.0):
        """The sync line from x0 towards x1: `grow` of its length drawn, its end rings at `rings` scale."""
        if grow <= 0 or opacity <= 0:
            return ""
        r = 2.4 * stroke
        end = x0 + (x1 - x0) * grow
        out = f'<g opacity="{opacity:.3f}" fill="none" stroke="{colour}" stroke-width="{stroke:.2f}">'
        if end - x0 > 4 * r:
            out += f'<line x1="{x0 + 2 * r:.1f}" y1="{y:.1f}" x2="{end - 2 * r * (grow >= 1):.1f}" y2="{y:.1f}"/>'
        for cx in ((x0 + r,) + ((x1 - r,) if grow >= 1 else ())):
            if rings > 0:
                out += f'<circle cx="{cx:.1f}" cy="{y:.1f}" r="{r * rings:.2f}"/>'
        return out + "</g>"

    def reveal(self, kind, version, rect, t, *, wipe=(0, 0.45), run=(0.25, 0.7), words=(0.6, 0.8)):
        """A logo piece fitted into rect at time t (0..1): the outline wipes in across the horse,
        the circuit lines run along it behind the outline, then the words wipe in. No part is ever
        drawn faded: each is clipped while it comes in and drawn whole once it is in."""
        paths, box, unit = self.k.piece(kind, mk.version_of(version))
        k, dx, dy = self.k.fit(box, rect)
        if k * self.k.vb[3] < kit.MIN_HORSE.get(version.replace("ice-", ""), 40) - 1e-6:
            raise ValueError(f"{kind} {version}: the horse is under its minimum")
        left, right = dx + k * self.horse_box[0], dx + k * self.horse_box[2]
        uid = f"{kind}{round(rect[0])}{round(rect[1])}"

        g = self.k.group

        def part(markup, span, x0, x1, cid):
            """markup wiped in from x0 to x1 over span: nothing before it starts, unclipped after it
            ends, and never faded (the logo is drawn only at full strength)."""
            e = ease(t, *span)
            if e <= 0:
                return ""
            if e >= 1:
                return markup
            return (f'<defs><clipPath id="{cid}"><rect x="-99999" y="-99999" width="{99999 + x0 + (x1 - x0) * e:.1f}" '
                    f'height="199998"/></clipPath></defs><g clip-path="url(#{cid})">{markup}</g>')
        out = part(g(paths[:1], k, dx, dy), run, left, right, f"r{uid}")
        out += part(g(paths[1:2], k, dx, dy), wipe, left, right, f"w{uid}")
        if len(paths) > 2:
            out += part(g(paths[2:], k, dx, dy), words, dx + k * box[0], dx + k * box[2], f"t{uid}")
        return out, (dx + k * box[0], dy + k * box[1], dx + k * box[2], dy + k * box[3])

    def check(self, colour, where, bgs=None):
        for bg in bgs or self.ends:
            self.k.check_text(colour, bg, where)

    # -------------------------------------------------------------- the logo pieces

    def logo_reveal(self, name, i, n):
        W, H, secs, _ = PIECES[name]
        t = i / (2.5 * FPS)  # the reveal takes 2.5 s; the rest holds
        if W < H:
            body, box = self.reveal("lockup-stacked", "ice-on-dark", (W * 0.07, H * 0.26, W * 0.93, H * 0.64), t)
            body += self.text(self.k.label, URL, 46, W / 2, box[3] + 150, logo.FROST, opacity=ease(t, 0.75, 0.9))
        else:
            body, box = self.reveal("lockup-horizontal", "ice-on-dark", (W * 0.16, H * 0.3, W * 0.84, H * 0.56), t)
            body += self.text(self.k.tagline, TAGLINE, 52, W / 2, box[3] + 120, logo.FROST, opacity=ease(t, 0.62, 0.82),
                              rise=12 * (1 - ease(t, 0.62, 0.82)))
            body += self.text(self.k.label, URL, 36, W / 2, box[3] + 230, LAVENDER, opacity=ease(t, 0.75, 0.9))
        return self.doc(W, H, body), []

    def tagline_reveal(self, name, i, n):
        W, H, secs, _ = PIECES[name]
        s = i / FPS
        size = 110 if W == H else 128
        gap = size * 1.3
        mh = size * (1.3 if W == H else 1.6)  # the horse's height above the lines
        total = mh + size * 1.15 + 2 * gap + size * 0.62 + size * 1.05
        top = (H - total) / 2  # the whole block, horse to address, centred
        first = top + mh + size * 1.15
        mark_rect = (W / 2 - mh * 1.2, top, W / 2 + mh * 1.2, top + mh)
        mark, _ = self.reveal("mark", "ice-on-dark", mark_rect, ease(s, 0, 1.2))
        body = mark
        for j, line in enumerate(logo.TAGLINE):
            a = ease(s, 0.7 + 0.45 * j, 1.15 + 0.45 * j)
            colour = logo.LILAC if j == 2 else logo.FROST
            body += self.text(self.k.wordmark, line, size, W / 2, first + j * gap, colour, opacity=a, rise=26 * (1 - a))
        y = first + 2 * gap + size * 0.62
        half = W * 0.26
        body += self.sync_line(W / 2 - half, W / 2 + half, y, logo.ICE, 4, grow=ease(s, 2.2, 2.9),
                               rings=out_back((s - 2.85) / 0.3) if s > 2.85 else 0)
        body += self.text(self.k.label, URL, 40, W / 2, y + size * 1.05, LAVENDER, opacity=ease(s, 2.9, 3.4))
        return self.doc(W, H, body), []

    def transition(self, name, i, n):
        """A navy panel sweeps across with the sync line, covering one clip and revealing the next."""
        W, H, secs, _ = PIECES[name]
        t = i / (n - 1)
        cover = ease(t, 0, 0.45)  # the panel's leading edge crosses the frame
        leave = ease(t, 0.55, 1.0)  # its trailing edge follows
        x0, x1 = W * leave, W * cover
        body = ""
        if x1 > x0:
            body += f'<rect x="{x0:.1f}" y="0" width="{x1 - x0:.1f}" height="{H}" fill="{self.fill}"/>'
            line = self.sync_line(W * 0.12, W * 0.88, H / 2, logo.ICE, 7, grow=ease(t, 0.2, 0.5),
                                  rings=out_back((t - 0.45) / 0.15) if t > 0.45 else 0)
            body += (f'<defs><clipPath id="panel"><rect x="{x0:.1f}" y="0" width="{x1 - x0:.1f}" height="{H}"/>'
                     f'</clipPath></defs><g clip-path="url(#panel)">{line}</g>')
        return logo.svg_doc([], (0, 0, W, H), width=W, height=H, extra=self.defs + body), []

    def glow(self, name, i, n):
        """The horse with its circuit lines lit by a band of light that runs across it, looping."""
        W, H, secs, _ = PIECES[name]
        t = i / n  # a loop: frame n would be frame 0
        paths, box, unit = self.k.piece("mark", mk.version_of("ice-on-dark"))
        rect = (W * 0.22, H * 0.18, W * 0.78, H * 0.82) if W > H else (W * 0.12, H * 0.22, W * 0.88, H * 0.78)
        k, dx, dy = self.k.fit(box, rect)
        left, right = dx + k * box[0], dx + k * box[2]
        band = (right - left) * 0.35
        c = left - band + (right - left + 2 * band) * t
        g = self.k.group
        lit = [(p[0], logo.FROST, 1.0) + tuple(p[3:]) for p in paths[:1]]
        body = (f'<defs><linearGradient id="band" gradientUnits="userSpaceOnUse" x1="{c - band:.1f}" y1="0" '
                f'x2="{c + band:.1f}" y2="0">'
                f'<stop offset="0" stop-color="#000"/><stop offset="0.5" stop-color="#fff"/><stop offset="1" stop-color="#000"/>'
                f'</linearGradient><mask id="m" maskUnits="userSpaceOnUse" x="0" y="0" width="{W}" height="{H}">'
                f'<rect width="{W}" height="{H}" fill="url(#band)"/></mask></defs>')
        # The circuits stay at the logo's own colour and opacity (never faded: the logo gate); the
        # band lights them up to Frost as it passes.
        body += g(paths[:1], k, dx, dy)
        body += f'<g mask="url(#m)">{g(lit, k, dx, dy)}</g>'
        body += g(paths[1:2], k, dx, dy)
        return self.doc(W, H, body), []

    def lower_third(self, name, i, n, gate=False):
        """A navy bar with the logo and the web address slides in at the lower left, holds, slides out.
        With gate, the frame's logo and words on the bar's navy, without the bar (the logo gate's copy)."""
        W, H, secs, _ = PIECES[name]
        s = i / FPS
        lock, lbox = self.m.put("lockup-horizontal", "on-dark", 80, 0, 0, 0, 0.5, shown=1)
        lw = lbox[2] - lbox[0]
        bh, x = 170, 96
        bw = round(44 + lw + 80 + self.t.width(self.k.label, URL, 34) + 52)  # the bar fits its contents
        y = H - 96 - bh
        slide = ease(s, 0, 0.6) - ease(s, secs - 0.6, secs)
        off = -(bw + x + 40) * (1 - slide)
        body = (f'<g transform="translate({x + off:.1f} {y})">'
                + ("" if gate else f'<rect x="0" y="0" width="{bw}" height="{bh}" rx="22" fill="{logo.NAVY}" opacity="0.94"/>')
                + f'<g transform="translate(44 {bh / 2:.1f})">{lock}</g>'
                f'<line x1="{44 + lw + 40:.1f}" y1="{bh * 0.26:.1f}" x2="{44 + lw + 40:.1f}" y2="{bh * 0.74:.1f}" '
                f'stroke="{logo.ICE}" stroke-width="2" opacity="0.6"/>'
                + self.text(self.k.label, URL, 34, 44 + lw + 80, bh / 2 + 12, logo.FROST, "start")
                + self.sync_line(26, 26 + (bw - 52) * ease(s, 0.35, 1.0), bh - 18, logo.ICE, 3, grow=1, rings=1)
                + "</g>")
        if bw > W * 0.62:
            raise ValueError("lower third: the bar covers too much of the picture")
        if gate:
            return logo.svg_doc([], (0, 0, W, H), background=logo.NAVY, width=W, height=H, extra=body), []
        return logo.svg_doc([], (0, 0, W, H), width=W, height=H, extra=body), []

    # -------------------------------------------------------------- the Stead pieces

    def canter(self, i, height):
        poses = self.poses("canter")
        return self.pose("canter", (i // CANTER_STEP) % len(poses), height)

    @staticmethod
    def place(pose, x, ground, lift=0.0):
        return (pose.image, round(x - pose.ax), round(ground - pose.ay - lift))

    def canter_wave(self, name, i, n):
        W, H, secs, _ = PIECES[name]
        layout = {1350: (270, 870, 420, 1045, 1170), 1920: (380, 1170, 470, 1360, 1490), 1080: (165, 650, 330, 800, 905)}[H]
        word_y, ground, sh, tag_y, url_y = layout
        word, _ = self.m.put("wordmark", "on-dark", 150 if H > 1080 else 120, W / 2, word_y, 0.5, 0.5, shown=1)
        n_canter, n_wave = 66, 48
        if i < n_canter:
            p = i / (n_canter - 1)
            x = -sh * 0.8 + (W / 2 + sh * 0.8) * (1 - (1 - p) ** 2)  # slows into the centre
            sprite = self.place(self.canter(i, sh), x, ground)
            line = ease(p * 1.15)
        else:
            j = i - n_canter
            order = [WAVE_REST, WAVE_LIFT, WAVE_REACH, WAVE_LIFT, WAVE_REACH, WAVE_LIFT, WAVE_REST]
            pose = order[min(len(order) - 1, j // 6)] if j < n_wave else WAVE_REST
            sprite = self.place(self.pose("wave", pose, sh), W / 2 - sh * 0.38, ground)
            line = 1.0
        s = i / FPS
        body = word + self.sync_line(W * 0.08, W * 0.92, ground, logo.ICE, 3.5, grow=line,
                                     rings=1.0 if line >= 1 else 0)
        body += self.text(self.k.tagline, TAGLINE, 62 if W >= 1080 else 48, W / 2, tag_y, logo.FROST,
                          opacity=ease(s, 2.6, 3.2), rise=14 * (1 - ease(s, 2.6, 3.2)))
        body += self.text(self.k.label, URL, 38, W / 2, url_y, LAVENDER, opacity=ease(s, 3.3, 3.8))
        return self.doc(W, H, body), [sprite]

    def jump(self, name, i, n):
        W, H, secs, _ = PIECES[name]
        ground, sh, tag_y, url_y, word_y = {1080: (700, 300, 830, 930, 165), 1920: (1180, 420, 1360, 1490, 380)}[H]
        word, _ = self.m.put("wordmark", "on-dark", 150 if H > 1080 else 120, W / 2, word_y, 0.5, 0.5, shown=1)
        s = i / FPS
        take_off, land = W * 0.24, W * 0.76
        pole_x, pole_h, pole_w = W * 0.48, sh * 0.5, W * 0.16
        if s < 1.6:  # canter in, slowing to the take-off point
            p = s / 1.6
            x = -sh + (take_off + sh) * (1 - (1 - p) ** 2)
            sprite = self.place(self.canter(i, sh), x, ground)
        elif s < 1.9:  # gathers
            sprite = self.place(self.pose("jump", 1, sh), take_off, ground)
        elif s < 2.55:  # over the pole
            p = (s - 1.9) / 0.65
            x = take_off + (land - take_off) * p
            sprite = self.place(self.pose("jump", 2, sh), x, ground, lift=4 * p * (1 - p) * (pole_h + 0.12 * sh))
        elif s < 2.85:  # lands
            sprite = self.place(self.pose("jump", 3, sh), land, ground)
        else:  # stands
            sprite = self.place(self.pose("jump", 4, sh), land, ground)
        r = 2.4 * 3.5
        top = ground - pole_h
        posts = "".join(f'<line x1="{px:.1f}" y1="{top + r:.1f}" x2="{px:.1f}" y2="{ground:.1f}"/>'
                        for px in (pole_x - pole_w / 2 + r, pole_x + pole_w / 2 - r))
        pole = (f'<g stroke="{logo.ICE}" stroke-width="3.5" opacity="0.9">{posts}</g>'
                + self.sync_line(pole_x - pole_w / 2, pole_x + pole_w / 2, top, logo.ICE, 3.5))
        body = word + self.sync_line(W * 0.06, W * 0.94, ground, logo.ICE, 3.5) + pole
        body += self.text(self.k.tagline, TAGLINE, 58, W / 2, tag_y, logo.FROST, opacity=ease(s, 3.0, 3.6),
                          rise=14 * (1 - ease(s, 3.0, 3.6)))
        body += self.text(self.k.label, URL, 38, W / 2, url_y, LAVENDER, opacity=ease(s, 3.6, 4.1))
        return self.doc(W, H, body), [sprite]

    def canter_loop(self, name, i, n):
        """Stead canters on the spot while the ground's circuit marks stream past: a seamless loop."""
        W, H, secs, _ = PIECES[name]
        sh, ground = (520, H * 0.76) if H > 500 else (300, H * 0.86)
        period, speed = 240.0, 20.0  # 48 frames x 20 px = 4 periods: the loop closes on itself
        body = self.sync_line(-40, W + 40, ground, logo.ICE, 3.5, rings=0)
        for lane, (y, r, op) in enumerate(((ground + 34, 7, 0.75), (ground - sh * 0.62, 5, 0.32))):
            # each lane wraps on its own distance: 48 frames are 4 periods (near) and 2 (far), so the loop closes
            sp = (i * speed * (1 if lane == 0 else 0.5)) % period
            x = -period + (period - sp)
            marks = ""
            while x < W + period:
                marks += (f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r}"/>'
                          f'<line x1="{x + r:.1f}" y1="{y:.1f}" x2="{x + period * 0.38:.1f}" y2="{y:.1f}"/>')
                x += period
            body += f'<g fill="none" stroke="{logo.ICE}" stroke-width="3" opacity="{op}">{marks}</g>'
        return self.doc(W, H, body), [self.place(self.canter(i, sh), W / 2, ground)]

    def sticker(self, name, i, n):
        W = H = 512
        sh, ground, x = 400, 470, 256
        if "wave" in name:
            order = [WAVE_REST, WAVE_LIFT, WAVE_REACH, WAVE_LIFT, WAVE_REACH, WAVE_LIFT, WAVE_REST]
            pose = self.pose("wave", order[min(len(order) - 1, i // 6)], sh)
            sprite = self.place(pose, x - sh * 0.38, ground)
        elif "canter" in name:
            sprite = self.place(self.canter(i, sh * 0.9), x, ground)
        else:
            s = i / FPS
            k = 0.82
            if s < 0.3:
                sprite = self.place(self.pose("jump", 0, sh * k), x, ground)
            elif s < 0.55:
                sprite = self.place(self.pose("jump", 1, sh * k), x, ground)
            elif s < 1.0:
                p = (s - 0.55) / 0.45
                sprite = self.place(self.pose("jump", 2, sh * k), x, ground, lift=4 * p * (1 - p) * 70)
            elif s < 1.25:
                sprite = self.place(self.pose("jump", 3, sh * k), x, ground)
            else:
                sprite = self.place(self.pose("jump", 4, sh * k), x, ground)
        return logo.svg_doc([], (0, 0, W, H), width=W, height=H, extra=""), [sprite]

    def end_card(self, name, i, n):
        W, H, secs, _ = PIECES[name]
        s = i / FPS
        t = (s - 0.6) / 2.0
        if W > H:
            sh, ground, stop = 430, H * 0.8, W * 0.2
            body, box = self.reveal("lockup-horizontal", "ice-on-dark", (W * 0.38, H * 0.3, W * 0.93, H * 0.5), t)
            cx = (box[0] + box[2]) / 2
            body += self.text(self.k.tagline, TAGLINE, 48, cx, box[3] + 100, logo.FROST, opacity=ease(s, 2.2, 2.8),
                              rise=10 * (1 - ease(s, 2.2, 2.8)))
            body += self.text(self.k.label, URL, 34, cx, box[3] + 190, LAVENDER, opacity=ease(s, 2.6, 3.2))
            body += self.sync_line(W * 0.04, W * 0.36, ground, logo.ICE, 3.5, grow=ease(s, 0, 1.2),
                                   rings=1.0 if s > 1.2 else 0)
        else:
            sh, ground, stop = 360, H * 0.86, W * 0.42
            body, box = self.reveal("lockup-horizontal", "ice-on-dark", (W * 0.1, H * 0.1, W * 0.9, H * 0.26), t)
            body += self.text(self.k.tagline, TAGLINE, 46, W / 2, box[3] + 80, logo.FROST, opacity=ease(s, 2.2, 2.8),
                              rise=10 * (1 - ease(s, 2.2, 2.8)))
            body += self.text(self.k.label, URL, 34, W / 2, box[3] + 150, LAVENDER, opacity=ease(s, 2.6, 3.2))
            body += self.sync_line(W * 0.1, W * 0.9, ground, logo.ICE, 3.5, grow=ease(s, 0, 1.2),
                                   rings=1.0 if s > 1.2 else 0)
        if s < 1.3:
            p = s / 1.3
            x = -sh + (stop + sh * 0.38 + sh) * (1 - (1 - p) ** 2)
            sprite = self.place(self.canter(i, sh), x, ground)
        else:
            j = i - round(1.3 * FPS)
            order = [WAVE_REST, WAVE_REST, WAVE_LIFT, WAVE_REACH, WAVE_LIFT, WAVE_REACH, WAVE_LIFT, WAVE_REST]
            pose = order[min(len(order) - 1, j // 6)]
            sprite = self.place(self.pose("wave", pose, sh), stop, ground)
        return self.doc(W, H, body), [sprite]

    # -------------------------------------------------------------- frames and files

    def frame_fn(self, name):
        for prefix, fn in (("logo-reveal", self.logo_reveal), ("tagline-reveal", self.tagline_reveal),
                           ("sync-line-transition", self.transition), ("circuit-glow-loop", self.glow),
                           ("lower-third", self.lower_third), ("stead-canter-wave", self.canter_wave),
                           ("stead-jump", self.jump), ("stead-canter-loop", self.canter_loop),
                           ("stead-sticker", self.sticker), ("stead-end-card", self.end_card)):
            if name.startswith(prefix):
                return fn
        raise KeyError(name)

    def frame(self, name, i, n):
        svg, sprites = self.frame_fn(name)(name, i, n)
        img = self.render(svg)
        for sprite, x, y in sprites:
            composite(img, sprite, x, y)
        return svg, img

    def build_piece(self, name):
        W, H, secs, group = PIECES[name]
        n = round(secs * FPS)
        picks = sorted({round(n * f) for f in (0.2, 0.45, 0.7)} | {n - 1})
        # The gate judges the last frame, except the lower third's, whose bar has slid away by then.
        gate_at = round(2.5 * FPS) if name == "lower-third-1920x1080" else n - 1
        keys, gate_svg = [], None
        writers = self.open_writers(name, W, H) if self.out_dir else {}
        previews = []
        step = 2 if name not in STICKERS else 1
        # Without renders only the overview's key frames and the gate's frame are needed (every
        # frame is a pure function of its index, so they can be drawn on their own).
        for i in (range(n) if self.out_dir else sorted(set(picks) | {gate_at})):
            svg, img = self.frame(name, i, n)
            if i in picks:  # kept small: the overview shows them 200 px tall
                keys.append(thumb(img, 200, name in TRANSPARENT))
            if i == gate_at:
                gate_svg = svg
            if self.out_dir:
                self.write_frame(name, writers, img)
                if i % step == 0:
                    previews.append(self.preview(name, img))
        if self.out_dir:
            for w in writers.values():
                w.close()
            self.write_previews(name, previews, n, step)
        self.keyframes[name] = keys
        if name not in NO_GATE:
            rel = f"gate/{name}.svg"
            (OUT / rel).parent.mkdir(parents=True, exist_ok=True)
            if name == "lower-third-1920x1080":
                # the bar is 94% navy over video; the gate judges its logo and words on the bar's navy
                gate_svg, _ = self.lower_third(name, gate_at, n, gate=True)
            (OUT / rel).write_text(gate_svg)
            self.written.append(rel)
            for colour in ((logo.NAVY,) if name in TRANSPARENT else self.ends):
                self.manifest.append({"file": rel, "background": colour})

    def open_writers(self, name, W, H):
        import imageio_ffmpeg
        out = self.out_dir
        out.mkdir(parents=True, exist_ok=True)
        writers: dict = {}
        if name not in STICKERS:
            mp4 = imageio_ffmpeg.write_frames(str(out / f"{name}.mp4"), (W, H), pix_fmt_in="rgb24", pix_fmt_out="yuv420p",
                                              fps=FPS, codec="libx264", quality=None, macro_block_size=2,
                                              output_params=["-crf", "18", "-movflags", "+faststart"])
            mp4.send(None)
            writers["mp4"] = mp4
        if name in TRANSPARENT and name not in STICKERS:
            mov = imageio_ffmpeg.write_frames(str(out / f"{name}.mov"), (W, H), pix_fmt_in="rgba",
                                              pix_fmt_out="yuva444p10le", fps=FPS, codec="prores_ks", quality=None,
                                              macro_block_size=1, output_params=["-profile:v", "4444", "-alpha_bits", "16"])
            mov.send(None)
            writers["mov"] = mov
        if name in STICKERS:
            writers["frames"] = _Collect()
        return writers

    def write_frame(self, name, writers, img):
        from PIL import Image
        if "mp4" in writers:
            if name in TRANSPARENT:  # the MP4 of a transparent piece previews it over a neutral grey
                base = Image.new("RGBA", img.size, "#8A93A6")
                base.alpha_composite(img)
                writers["mp4"].send(base.convert("RGB").tobytes())
            else:
                writers["mp4"].send(img.convert("RGB").tobytes())
        if "mov" in writers:
            writers["mov"].send(img.tobytes())
        if "frames" in writers:
            writers["frames"].items.append(img.copy())

    def preview(self, name, img):
        from PIL import Image
        if name in STICKERS:
            return img.copy()
        w = 540 if img.width <= img.height else 640
        small = img.resize((w, round(img.height * w / img.width)), Image.LANCZOS)
        if name in TRANSPARENT:
            base = Image.new("RGBA", small.size, "#8A93A6")
            base.alpha_composite(small)
            small = base
        return small.convert("RGB")

    def write_previews(self, name, frames, n, step):
        out = self.out_dir
        if name in STICKERS:
            ms = delays(range(0, n, step), n, 10)  # GIF delays are whole centiseconds
            frames[0].save(out / f"{name}.png", save_all=True, append_images=frames[1:], duration=ms, loop=0, disposal=1)
            frames[0].save(out / f"{name}.webp", save_all=True, append_images=frames[1:], duration=ms, loop=0,
                           lossless=False, quality=90, method=4)
            gif = [_gif_frame(f) for f in frames]
            gif[0].save(out / f"{name}.gif", save_all=True, append_images=gif[1:], duration=ms, loop=0,
                        transparency=255, disposal=2, optimize=False)
            return
        frames[0].save(out / f"{name}.gif", save_all=True, append_images=frames[1:],
                       duration=delays(range(0, n, step), n, 10), loop=0, optimize=True)

    def overview(self):
        from PIL import Image, ImageDraw, ImageFont
        font = ImageFont.load_default(size=22)
        small = ImageFont.load_default(size=16)
        for group in ("logo", "stead"):
            names = [nm for nm in PIECES if PIECES[nm][3] == group]
            th, pad, label_h = 200, 24, 34
            rows = []
            for nm in names:
                cells = []
                cells.extend(self.keyframes[nm])
                rows.append((nm, cells))
            width = max(sum(c.width + 12 for c in cells) for _, cells in rows) + 2 * pad
            title_h = 64
            sheet = Image.new("RGB", (width, title_h + len(rows) * (th + label_h + 18) + pad), "#F7F8FA")
            d = ImageDraw.Draw(sheet)
            title = {"logo": "EquineSync animations: the logo in motion (key frames)",
                     "stead": "EquineSync animations: EquineSync Stead (key frames)"}[group]
            d.text((pad, 20), title, fill="#232734", font=font)
            y = title_h
            for nm, cells in rows:
                W, H, secs, _ = PIECES[nm]
                extra = " (transparent; shown on grey)" if nm in TRANSPARENT else ""
                extra += " (loop)" if nm in LOOPS else ""
                d.text((pad, y + 6), f"{nm}, {secs:g} s{extra}", fill="#4A5160", font=small)
                x = pad
                for c in cells:
                    sheet.paste(c, (x, y + label_h))
                    x += c.width + 12
                y += th + label_h + 18
            rel = f"overview-{group}.png"
            sheet.save(OUT / rel, optimize=True)
            self.written.append(rel)


def delays(starts, n, unit):
    """Delays in ms for the frames kept at source indices `starts` (of n frames at FPS), each a
    multiple of `unit`: frame k lasts until the next kept frame (the last until frame n), and its
    end is rounded to the unit, so rounding never accumulates and the total is the true length.
    (GIF stores whole centiseconds: a flat 66.7 ms becomes 60 ms and the loop runs 10% fast; and
    with an odd n the last kept frame stands for one source frame, not two.)"""
    starts = list(starts)
    ends = [round(e * 1000 / FPS / unit) * unit for e in starts[1:] + [n]]
    return [b - a for a, b in zip([0] + ends[:-1], ends)]


def thumb(img, height, on_grey):
    """A key frame scaled to `height`, flattened (transparent pieces on grey, as the sheet shows them)."""
    from PIL import Image
    w = round(img.width * height / img.height)
    cell = Image.new("RGBA", (w, height), "#C9CED8" if on_grey else "#FFFFFF")
    cell.alpha_composite(img.resize((w, height), Image.LANCZOS))
    return cell.convert("RGB")


def composite(img, sprite, x, y):
    """Alpha-composite sprite onto img at (x, y), clipped to img (Pillow refuses a negative offset)."""
    left, top = max(0, -x), max(0, -y)
    right, bottom = min(sprite.width, img.width - x), min(sprite.height, img.height - y)
    if right > left and bottom > top:
        img.alpha_composite(sprite.crop((left, top, right, bottom)), (x + left, y + top))


class _Collect:
    def __init__(self):
        self.items = []

    def close(self):
        pass


def _gif_frame(img):
    """An RGBA frame as a GIF frame: 255 colours, index 255 transparent (GIF has no partial alpha)."""
    from PIL import Image
    alpha = img.getchannel("A")
    p = img.convert("RGB").quantize(colors=255, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
    mask = alpha.point(lambda a: 255 if a < 128 else 0)
    p.paste(255, mask=mask)
    return p


def build(args) -> int:
    out_dir = Path(args.out_dir).resolve() if args.out_dir else None
    if out_dir and out_dir.is_relative_to(ROOT):
        raise SystemExit("--out-dir must be outside the repository: the renders are not committed")
    if out_dir and not out_dir.parent.exists():
        raise SystemExit(f"{out_dir.parent} does not exist (is the drive mounted?)")
    a = Animations(out_dir)
    only = set(args.only.split(",")) if args.only else set(PIECES)
    unknown = only - set(PIECES)
    if unknown:
        raise SystemExit(f"unknown animations: {sorted(unknown)}")
    for colour in (logo.FROST, LAVENDER, logo.LILAC):
        a.check(colour, "animation text")
    for name in PIECES:
        if name in only:
            a.build_piece(name)
            print(f"built {name}", flush=True)
    if only == set(PIECES):
        a.overview()
        (OUT / "contrast.json").write_text(json.dumps(a.manifest, indent=1) + "\n")
    print(f"wrote {len(a.written)} files under {OUT.relative_to(ROOT)}" + (f" and renders under {out_dir}" if out_dir else ""))
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--out-dir", help="also render MP4, MOV, GIF, PNG and WebP under this folder (outside the repository)")
    b.add_argument("--only", help="comma-separated animation names (a partial build writes no overview or manifest)")
    b.set_defaults(func=build)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
