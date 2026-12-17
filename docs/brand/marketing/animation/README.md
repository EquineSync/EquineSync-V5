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

### Light along the sync lines (8 Dec 2026)

The founder asked for more animations on 8 Dec 2026: light moving along the sync lines, and more
with Stead. The light follows each line through its own pixels, round every curve and connector
ring, so it can never leave the line; it only brightens (the line turns Frost White, with a close
Ice Blue glow and a wide Smoky Lilac bloom), so the logo under it is never faded. The logo is the
smoothed master (`docs/brand/source/mark-layers.svg`).

| Animation | Sizes | Length | What happens |
|---|---|---|---|
| `circuit-pulse-loop` | 1080×1080, 1920×1080, 1080×1920 | 4 s loop | The horse alone. Pulses of light run along every circuit line to its connector ring, which catches the light; the lines further right start later, so it reads as one wave running forward. Twice per loop. Seamless. |
| `signature-pulse-loop` | 1080×1080, 1080×1920, 1920×1080 | 4 s loop | The stacked lockup (the horizontal lockup and tagline on the landscape one), a sync line under it and the web address. The circuits pulse, and one pulse runs along the sync line ring to ring, its far ring flashing. Seamless. |
| `stead-sync-run` | 1080×1080, 1080×1920, 1920×1080 | 6.5 s | Stead canters in along the sync line, which draws and lights under its leading hooves; Stead stops and waves while the light runs on to the far ring, which flashes; the lockup draws itself in and its circuits start to pulse; then the tagline and the web address. |
| `stead-pulse-loop` | 1920×1080, 1500×500 | 1.6 s loop | The canter loop, with pulses of light streaming back along the ground line under Stead. Seamless; no words. For headers and website backgrounds. |

**Stead's cut-out (8 Dec 2026).** The first renders left a thin yellow-olive line round Stead on a
dark ground: where the JPEG blends the dark outline into the yellow, the app's key made pixels
opaque that still carried yellow. `despill()` now unmixes every pixel with a yellow cast against
the outline colour (Stead's own colours never have red and green both above blue), and
`test_no_key_yellow_is_left_round_stead` checks every pose (it needs numpy, which CI's brand
step does not install, so it runs only locally). Every Stead piece was rendered again.
The app's own wave frames are unchanged.

## Colour schemes (9 Dec 2026)

The founder asked for the animations "on different approved brand color schemes", leaning to the
lilac, deep purple and ice blue rather than the navy, and for brand elements in the same schemes.
`--scheme` renders every animation except the stickers (which have no ground) in one of five
schemes. Only navy, the original set, is kept in this folder; another scheme writes its renders,
key-frame sheets, `gate/` copies and `contrast.json` under `--out-dir/<scheme>/`. Every colour is
a brand token, combined under the founder's standing rule of 11 Nov 2026. The builder measures each
against both ends of its ground (text 4.5:1, logo and lines 3:1), and `SchemeTests` checks the same.

| Scheme | Ground (top to bottom) | Logo | Words, lines, light |
|---|---|---|---|
| `navy` | Sidebar: Midnight Graphite to Slate Navy | Ice on dark | Frost White, Frosted Lavender address, Ice Blue lines; light screened in Ice Blue and Smoky Lilac |
| `deep-purple` | #5B3A9E (the darkest brand lilac) to Midnight Graphite | Frost White outline, Frosted Lavender circuits and "Sync" | Frost White (7.77:1 on the purple end), Ice Blue last tagline sentence, Frosted Lavender lines and address (5.60:1) |
| `lilac` | Frosted Lavender to Smoky Lilac | Midnight Graphite outline, Ink "Equine", #5B3A9E circuits and "Sync" (3.93:1 on Smoky Lilac) | Ink, Slate Navy last sentence and address, #5B3A9E lines; light as a Deep Lilac halo round a white core |
| `ice` | Ice Atmosphere | Deep Ice (15 Nov variation), tagline Midnight Ice (Muted Slate is 4.05:1 on Ice Blue) | Ink, Deep Ice last sentence and lines, Midnight Ice address; light as an Ice Steel halo round a white core |
| `midnight-ice` | Midnight Ice | Ice on dark | Frost White, Ice Blue address and lines; light in Ice Blue and Glacier Silver |

Smoky Lilac lines measure 2.79:1 on Deep Lilac and Deep Lilac lines 2.79:1 on Smoky Lilac, which is
why the purple and lilac schemes use Frosted Lavender and #5B3A9E for their lines. On the pale
grounds (lilac, ice) light is drawn as a tinted halo that only darkens, with a white core on top, so
it still reads and nothing under it is faded.

`scripts/build_brand_scheme_elements.py` draws seven stills in each scheme from the same helpers
(meeting background, title slide, desktop and phone wallpapers, link-share card, post, story), with
the circuits lit mid-pulse on the wallpapers and the post.

```bash
python scripts/build_brand_animations.py build --scheme lilac --out-dir /Volumes/EquineSync/Evidence/2026-12-09-brand-schemes/animations
python scripts/brand_logo_contrast.py file --manifest /Volumes/EquineSync/Evidence/2026-12-09-brand-schemes/animations/lilac/contrast.json
python scripts/build_brand_scheme_elements.py --out-dir /Volumes/EquineSync/Evidence/2026-12-09-brand-schemes/elements
```

### Stills in the same schemes

Two builders draw stills from the same `SCHEMES`, so a still always matches its animation. Both
write outside the repository only, and need the render environment:

- `scripts/build_brand_scheme_elements.py`: meeting background, title slide, wallpapers, link card, post, story.
- `scripts/build_brand_scheme_kit.py` (11 Dec 2026): profile picture, banners, highlight covers, post
  templates, audience link cards, repeat pattern, loading animation, Stead cards and stationery. Its
  headlines are word for word from `../copy/tier-2-copy.md`. It also writes `gate/` and `contrast.json`
  for `scripts/brand_logo_contrast.py`; all five schemes passed on 11 Dec 2026. The print pieces are
  proofs, like tier 3.

On the pale schemes the lower third's divider is solid: at the dark schemes' 60% it measured 2.49:1.
`--sheets-only` (with `--out-dir`) redraws a scheme's overview sheets and gate files without its videos.

### Guidelines book, website hero loop and animated signature (11 Dec 2026)

Two more builders reuse the same schemes and helpers. Their output is not committed:

- **`scripts/build_brand_book.py --out-dir <dir>`** draws the 20-page brand guidelines book, with
  the Stead character sheet as its own two-page PDF. It checks every text colour against its
  ground as it draws, and writes gate copies of every logo it places to `contrast.json`. The
  "Don't" page is left out of the gate, because it is wrong on purpose. On 11 Dec the gate passed
  with no failures. The "In use" page reads renders from
  `/Volumes/EquineSync/Evidence/2026-12-11-brand-elements/`.
- **`scripts/build_brand_web_motion.py --out-dir <dir>`** draws the website hero loop and the
  animated email signature.
  - **Hero loop:** made at 2560×1080 and 1080×1350, 8 s, as MP4 and WebM, with a poster and a
    still for reduced motion, in every scheme. Four 2 s beats, so frame 240 equals frame 0.
  - **Animated signature:** the live signature lockup with one wave of light, under 100 KB. Its
    first frame is unlit, for Outlook.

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
