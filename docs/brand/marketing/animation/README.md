# EquineSync animations

Built by `scripts/build_brand_animations.py`. The founder asked for more animations, including
some with EquineSync Stead, on 17 Nov 2026, and approved this set of ten kinds the same day
("Yes, build all").

**Words.** Every word drawn is the tagline (**Every Horse. Every Task. In Sync.**), the web
address (**www.equine-sync.com**) or the wordmark, all from the approved copy in
`../copy/tier-2-copy.md`. A new line of words needs the lead's approval in a copy file first.
`scripts/tests/test_brand_animations.py` checks both.

**EquineSync Stead.** Stead comes only from the founder's V0.3.1 artwork, accessioned under
`docs/stead/v0.3.1/`: the canter, jump and wave sprite strips.
- **Checked first:** the builder checks each strip against `docs/stead/STEAD_V0.3.1_ACCESSION.json`
  by SHA-256 and refuses one that has changed.
- **Yellow removed:** the yellow is keyed out with the app's own key
  (`backend/scripts/stead_wave_frames.py`). NAV-FD-008 makes the yellow illustration campaign art.
- **Cut out, never edited:** each pose is cut out, and specks the key leaves near the outline are
  dropped. The source is never changed.
- **Marketing only:** these are marketing videos. They are not the app's Stead
  (`frontend/src/components/stead/`) and change none of the app's Stead rules or surfaces. The
  Stead source guard (`backend/tests/test_service_register_and_stead.py`) lists these files by
  name.
- **Resolution:** the canter and jump drawings are about 170 px tall in the source, so they are
  enlarged about 2× here: sharp on phones and in social posts, soft on a full-screen 4K video. The
  wave poses are twice that size.

This folder holds two key-frame sheets (`overview-logo.png`, `overview-stead.png`) and the logo
gate's files. The renders are kept out of git, on the brand drive and in the founder's Desktop
brand kit folder.

## The animations

All are 30 fps. Background: launch screen B's gradient (`#232734` to `#2E3550`).

| Animation | Sizes | Length | What happens |
|---|---|---|---|
| `logo-reveal` | 1080×1920, 1920×1080 | 3 s | The outline wipes in, the circuit lines run along it, the words wipe in, then the web address. Tier 3 (#1556) has the square one. |
| `tagline-reveal` | 1080×1080, 1080×1920 | 4 s | The horse draws in; "Every Horse.", "Every Task.", "In Sync." rise in one at a time; the sync line draws under them and its rings pop in; then the web address. |
| `sync-line-transition` | 1920×1080 | 1 s | A navy panel sweeps across carrying the sync line: it covers one clip and reveals the next. Transparent. |
| `circuit-glow-loop` | 1920×1080, 1080×1080 | 4 s loop | The horse, with a band of light running along its circuit lines. Seamless loop. |
| `lower-third` | 1920×1080 | 4.5 s | A navy bar with the logo, the web address and a sync line along its foot slides in at the lower left, holds and slides out. Transparent. |
| `stead-canter-wave` | 1080×1350, 1080×1920, 1080×1080 | 5.7 s | Stead canters in along a sync line that draws under its hooves, stops and waves; then the tagline and the web address. |
| `stead-jump` | 1080×1080, 1080×1920 | 5 s | Stead canters in, jumps a sync-line pole and lands; then the tagline and the web address. |
| `stead-canter-loop` | 1920×1080, 1500×500 | 1.6 s loop | Stead canters on the spot while the ground's circuit marks stream past. Seamless loop; no words. |
| `stead-sticker-wave`, `-canter`, `-jump` | 512×512 | 0.8–1.6 s loops | Stead alone, transparent, for stickers in stories and messages. |
| `stead-end-card` | 1920×1080, 1080×1080 | 4.5 s | Stead canters in and waves while the logo draws itself beside it; then the tagline and the web address. |

## Files in each render folder

| Format | Use |
|---|---|
| `.mp4` (H.264) | Social posts, reels, demos, the website. For the transparent pieces it is a preview on grey. |
| `.mov` (ProRes 4444, with transparency) | The transition and the lower third, for laying over video in an editor. |
| `.gif` | A smaller preview at 15 fps. For a sticker it is the sticker itself; GIF transparency has hard edges. |
| `.png` (animated PNG) and `.webp` | The stickers, with soft transparent edges. |

## Checks

- **`contrast.json`:** CI gates every logo at 3:1 with `brand_logo_contrast.py`.
  - Each animation with a logo or words has a `gate/` copy of its last frame (the lower third's is
    mid-hold, since its bar has slid away by the end): the logo, words and lines on their background,
    without the Stead sprite. The lower third's copy is on its bar's navy, without the bar.
  - The logo is never drawn faded, even in motion: each part (outline, circuit lines, words) wipes
    in at full strength.
- **Text:** the builder checks each text colour against both ends of the background at 4.5:1.

## Rebuild

In the virtualenv from `docs/brand/README.md`, plus `imageio==2.37.0 imageio-ffmpeg==0.6.0`:

```bash
python scripts/build_brand_animations.py build --out-dir /Volumes/EquineSync/Evidence/2026-11-17-brand-animations
python scripts/brand_logo_contrast.py file --manifest docs/brand/marketing/animation/contrast.json
```

`--only name,name` renders some animations without rewriting the sheets or the manifest.
