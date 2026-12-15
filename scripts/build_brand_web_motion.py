#!/usr/bin/env python3
"""Build the website hero loop and the animated email signature (kit list items 1.2 and 6.4).

Hero loop: the horse mark on the right with light running along its circuit lines, over a long
sync line that carries a pulse ring to ring. 8 seconds, seamless: every moving part is a function
of the beat's fraction, and four 2-second beats close the loop on frame 0. There is no text in
it, so the page sets its own headline in the calm left half (desktop) or above the horse
(mobile). Made in each colour scheme of build_brand_animations.SCHEMES:
  hero-loop-2560x1080   desktop, the left 48% left empty for the headline
  hero-loop-1080x1350   mobile, the top 42% left empty
each as H.264 MP4 and VP9 WebM (no sound), a poster (the lit frame the page shows before the
video plays) and a still with no light (what to show when the device asks for reduced motion).

Email signature: the signature lockup exactly as the live one (the on-light horizontal lockup
on a white tile with a quarter-height margin, 512 px wide for 256 px shown), with one wave of
light along its circuits, then a 2-second rest. Its first frame is the unlit lockup, because
Outlook for Windows shows only a GIF's first frame. Kept under 100 KB.

  python scripts/build_brand_web_motion.py --out-dir /Volumes/EquineSync/Evidence/2026-12-11-web-motion
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_brand_animations as ba  # noqa: E402

logo, kit = ba.logo, ba.kit
FPS = ba.FPS
HERO = {"hero-loop-2560x1080": (2560, 1080), "hero-loop-1080x1350": (1080, 1350)}
HERO_SECS, BEATS = 8.0, 4
SIGNATURE_WIDTH = 512  # 2x the 256 px it is shown at
SIGNATURE_LIGHT = ("#FFFFFF", logo.LILAC_DEEP, ba.RING_BOTTOM, "over")  # the lilac scheme's light
SIGNATURE_BUDGET = 100_000


class WebMotion(ba.Animations):
    def __init__(self, scheme):
        super().__init__(None, scheme)

    def hero_layout(self, W, H):
        """(the mark's rect, the sync line's x0, x1, y)."""
        if W > H:
            return (W * 0.555, H * 0.13, W * 0.925, H * 0.74), W * 0.53, W * 0.95, H * 0.86
        return (W * 0.1, H * 0.45, W * 0.9, H * 0.79), W * 0.08, W * 0.92, H * 0.88

    def hero(self, name, i, n, lit=True):
        import numpy as np
        W, H = HERO[name]
        rect, x0, x1, y = self.hero_layout(W, H)
        markup, _, tr = self.lit_piece("mark", rect, (name, "mark"), W, H)
        stroke = 4.0 * min(W, H) / 1080
        body = markup + self.sync_line(x0, x1, y, self.sc["line"], stroke)
        if not lit:
            return self.doc(W, H, body), None
        beat = BEATS * i / n
        line = self.track((name, "line"), self.sync_line(x0, x1, y, "#FFFFFF", stroke), W, H)
        L = float(line.lengths.max())
        # the line's pulse sets off half a beat after the wave enters the horse, so the light
        # seems to run down through it and out along the line
        head = -0.45 * L + ((beat + 0.5) % 1.0) * (L * 1.35 + 0.67 * L)
        bright = np.maximum(self.pulses(tr, beat), self.line_light(line, head, stroke=stroke))
        return self.doc(W, H, body), bright

    def hero_frame(self, name, i, n, lit=True):
        svg, bright = self.hero(name, i, n, lit)
        img = self.render(svg)
        if bright is not None:
            img = ba.light_up(img, bright, min(HERO[name]) / 1080, self.sc["light"])
        return svg, img.convert("RGB")

    def build_hero(self, name, out):
        import imageio_ffmpeg
        W, H = HERO[name]
        n = round(HERO_SECS * FPS)
        common = dict(pix_fmt_in="rgb24", fps=FPS, quality=None, macro_block_size=2)
        mp4 = imageio_ffmpeg.write_frames(str(out / f"{name}.mp4"), (W, H), pix_fmt_out="yuv420p", codec="libx264",
                                          output_params=["-crf", "20", "-preset", "slow", "-movflags", "+faststart",
                                                         "-an"], **common)
        webm = imageio_ffmpeg.write_frames(str(out / f"{name}.webm"), (W, H), pix_fmt_out="yuv420p",
                                           codec="libvpx-vp9", output_params=["-crf", "34", "-b:v", "0",
                                                                              "-row-mt", "1", "-an"], **common)
        mp4.send(None)
        webm.send(None)
        poster_at = round(n * 0.3 / BEATS)  # mid-wave in the first beat
        first = None
        for i in range(n):
            _, img = self.hero_frame(name, i, n)
            mp4.send(img.tobytes())
            webm.send(img.tobytes())
            if i == poster_at:
                img.save(out / f"{name}-poster.jpg", quality=88, optimize=True, progressive=True)
                img.save(out / f"{name}-poster.png", optimize=True)
            if i == 0:
                first = img
        mp4.close()
        webm.close()
        svg, still = self.hero_frame(name, 0, n, lit=False)
        still.save(out / f"{name}-still.png", optimize=True)
        still.save(out / f"{name}-still.jpg", quality=88, optimize=True, progressive=True)
        return svg, first


def signature_gif(path):
    """The animated signature: (the lockup's SVG, bytes written, frame count)."""
    import numpy as np
    from PIL import Image
    a = ba.Animations(None, "lilac")
    paths, box, unit = a.k.piece("lockup-horizontal", logo.VERSIONS["on-light"])
    pad = 0.25 * unit
    w, h = box[2] - box[0] + 2 * pad, box[3] - box[1] + 2 * pad
    W, H = SIGNATURE_WIDTH, round(h * SIGNATURE_WIDTH / w)
    if SIGNATURE_WIDTH / 2 / w * unit < kit.MIN_HORSE["on-light"]:
        raise ValueError("signature horse under the on-light minimum")
    svg = logo.svg_doc(paths, box, pad=pad, background=logo.WHITE, rounded=0.03, width=W, height=H)
    base = logo.render(svg)
    white = logo.svg_doc(a.white(paths[:1]), box, pad=pad, width=W, height=H)
    tr = ba.LightTrack(np.asarray(logo.render(white).getchannel("A")))
    frames, ms = [base.convert("RGB")], [2000]
    steps = 22
    for s in range(1, steps + 1):
        bright = a.pulses(tr, 0.99 * s / steps, wrap=False, wave=0.2)
        frames.append(ba.light_up(base, bright, W / 1080 * 2, SIGNATURE_LIGHT).convert("RGB"))
        ms.append(60)
    # one shared palette from the brightest frames, so frames differ only where the light is
    sample = Image.new("RGB", (W, H * 3))
    for k, f in enumerate((frames[0], frames[steps // 2], frames[steps * 3 // 4])):
        sample.paste(f, (0, H * k))
    pal = sample.quantize(colors=64, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
    gif = [f.quantize(palette=pal, dither=Image.Dither.NONE) for f in frames]
    gif[0].save(path, save_all=True, append_images=gif[1:], duration=ms, loop=0, optimize=True, disposal=1)
    return svg, path.stat().st_size, len(gif)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out-dir", required=True, help="folder for the files (outside the repository)")
    parser.add_argument("--schemes", default=",".join(ba.SCHEMES), help="comma-separated schemes")
    parser.add_argument("--only", default="", help="comma-separated: hero names and/or 'signature'")
    args = parser.parse_args(argv)
    out = Path(args.out_dir).expanduser().resolve()
    if out.is_relative_to(ba.ROOT):
        raise SystemExit("--out-dir must be outside the repository")
    if not out.parent.exists():
        raise SystemExit(f"{out.parent} does not exist (is the drive mounted?)")
    only = set(filter(None, args.only.split(","))) or set(HERO) | {"signature"}
    manifest = []
    (out / "gate").mkdir(parents=True, exist_ok=True)
    if "signature" in only:
        svg, size, count = signature_gif(out / "email-signature-animated-512.gif")
        (out / "gate" / "email-signature.svg").write_text(svg)
        manifest.append({"file": "gate/email-signature.svg", "background": logo.WHITE})
        print(f"signature: {count} frames, {size / 1000:.1f} KB", flush=True)
        if size > SIGNATURE_BUDGET:
            raise SystemExit(f"the signature GIF is {size} bytes, over the {SIGNATURE_BUDGET} budget")
    for scheme in args.schemes.split(","):
        m = WebMotion(scheme)
        sub = out / scheme
        sub.mkdir(parents=True, exist_ok=True)
        _, _, ends = ba.scheme_fill(scheme)
        for name in HERO:
            if name not in only:
                continue
            svg, _ = m.build_hero(name, sub)
            rel = f"gate/{scheme}-{name}.svg"
            (out / rel).write_text(svg)
            manifest += [{"file": rel, "background": g} for g in ends]
            print(f"{scheme} {name}", flush=True)
    if only == set(HERO) | {"signature"} and set(args.schemes.split(",")) == set(ba.SCHEMES):
        # a partial build leaves the full manifest alone
        (out / "contrast.json").write_text(json.dumps(manifest, indent=1) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
