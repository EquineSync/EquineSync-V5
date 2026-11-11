# EquineSync logo files

One place for every EquineSync logo file the platform uses: the web app, emails, the PWA,
share cards and anything a partner or printer asks for. Files here are served from
`/brand/…` on the web app's domain, so an email can link them by absolute URL.

> **Status.** Every version is here: on-light, on-dark, mono-dark, mono-white and on-lilac.
> Nothing in the app points at this folder yet.

The rules for using the brand are in [`docs/BRAND_AND_LOGO_GUIDE.md`](../../../docs/BRAND_AND_LOGO_GUIDE.md).
This README says which file to pick.

## The pieces

| Piece | What it is | Use it for |
|---|---|---|
| **Mark** | The running horse with its circuit lines, nothing else | Favicons, app icons, loaders, watermarks, small square spaces |
| **Horizontal lockup** | Mark, then "EquineSync" to its right; no tagline | Nav bars, sidebar, email header, footers, anything wide and short |
| **Stacked lockup** | Mark above "EquineSync" above "Every Horse. Every Task. In Sync." | Hero sections, splash and launch art, print, pitch decks |
| **Wordmark** | "EquineSync" alone | Where the horse already appears nearby, or space is very narrow |
| **Medallion** | The app icon: the mark inside a Smoky Lilac ring on Midnight Graphite | App icons, favicons, home-screen and install icons |

"Equine" and "Sync" are one word in two colours. Never set a space, hyphen or line break
between them, and never change their case.

The wordmark is outlined from the bundled Libre Bodoni at weight 600 with −0.02em tracking,
and the tagline from Source Sans 3 at weight 500, both shaped with the fonts' own kerning.
The lockups keep the proportions of the app's `Logo` component, so a file and the live
component look the same side by side.

## Colour versions and the background each is for

| Version | Suffix | Intended background | Horse outline / "Equine" | Circuit lines / "Sync" | Tagline |
|---|---|---|---|---|---|
| On light | `-on-light` | White, Frost White `#F7F8FA`, the app canvas `#F7F5FA` | Midnight Graphite `#232734` / ink `#2A2A32` | Deep lilac `#6E5A99`, solid | Muted Slate `#667085` |
| On dark | `-on-dark` | Midnight Graphite `#232734`, Slate Navy `#2E3550`, and the Sidebar gradient between them | Frost White `#F7F8FA` | Smoky Lilac `#B8AECF` (circuits at 65% opacity, "Sync" solid) | Glacier Silver Blue `#BCC9D6` |
| Mono dark | `-mono-dark` | White, Frost White `#F7F8FA`, any light background; one-colour print | `#232734` | `#232734`, solid | `#232734` |
| Mono white | `-mono-white` | Graphite, Navy, photos, any dark background; reversed one-colour print | `#FFFFFF` | `#FFFFFF`, solid | `#FFFFFF` |
| On lilac (mark only) | `mark-on-lilac` | Carries its own Smoky Lilac `#B8AECF` square | `#232734` | `#232734`, solid | — |

The on-light colours are the ones the app's `Logo` component already uses on light
surfaces. On light backgrounds the circuit lines are the deep lilac `#6E5A99`, solid: the
founder approved darkening them on 11 Nov 2026, because the app's earlier Smoky Lilac at
65% opacity measured 1.59:1 on white.

Don't put a dark-background version on a light background or the other way round, and
don't recolour a file by hand. If none of these fits a background, make a new variation
under the rule below.

### Making new variations

The founder's standing rule, in their words (relayed 11 Nov 2026):

> "brand colors can be used in different combinations to create different variations. When
> doing so, if colors need to be darkened or slightly altered for readability that is
> acceptable going forward."

Every variation, including the ones in this folder, must still meet **3:1** against its
intended background, **measured** on the finished file with the method under "Contrast" and
recorded in the table there. A darkened or altered colour is acceptable only once that
measurement passes. Add new versions to `VERSIONS` and `INTENDED` in
`scripts/build_brand_logo_set.py`, so they are rendered from the master and measured with
the rest.

## Which file goes where

PNG names give the image's **height** in pixels (`-36`), or its width (`-1200w`), with the
clear space below already included. `@2x` and `@3x` are the same image for high-density
screens.

| Placement | File | Shown at |
|---|---|---|
| Anything scalable: web pages, decks, print, design tools | `mark-*.svg`, `lockup-horizontal-*.svg`, `lockup-stacked-*.svg`, `wordmark-*.svg` | any size above the minimums |
| In-app mark: sidebar, nav, loaders | `png/mark-<version>-36.png`, `-64`, `-80`, `-192`, each with `@2x` and `@3x` | 36, 64, 80 or 192px tall |
| A large raster of the mark | `png/mark-<version>-512.png`, `png/mark-on-lilac-512.png` | up to 512px tall |
| Lockups and wordmark as rasters (slides, documents, partners) | `png/lockup-horizontal-<version>-1200w.png`, `png/lockup-stacked-<version>-1200w.png`, `png/wordmark-<version>-1200w.png` | up to 1200px wide |
| Email header (on the `#2E3550` header) | `email/lockup-horizontal-on-dark-440.png` (2× of 220×32), or `email/mark-on-dark-84.png` (2× of the current 42×42 slot) | 220px wide / 42px square |
| Browser tab | `app-icons/favicon-16.png`, `-32.png`, `-48.png`, `app-icons/favicon.ico` (16, 32 and 48 inside) | 16–48px |
| iPhone home screen (web) | `app-icons/apple-touch-icon-180.png` | 180px |
| PWA install, `purpose: any` | `app-icons/icon-192.png`, `app-icons/icon-512.png` | 192 / 512px |
| PWA install, `purpose: maskable` | `app-icons/icon-maskable-192.png`, `app-icons/icon-maskable-512.png` (ring inside the 80% safe zone) | 192 / 512px |
| Medallion master | `app-icons/medallion.svg`, `app-icons/medallion-1024.png` | any |
| Link share card | stays at `/og-card.jpg` (1200×630), not in this folder | 1200×630 |

The favicons are the horse alone on a rounded Graphite tile, with the outline thickened so
it holds at small sizes and without circuit lines below 48px. At 32 and 48px it reads as the
horse. **At 16px it is only a light silhouette**: a horse 1.66 times wider than tall has
too few pixels at that size. A purpose-drawn small glyph would be a separate design decision.

Native app icons and launch screens live in `frontend/ios/` and `frontend/android/` and feed
TestFlight builds. They are not in this folder and change only through a separate, approved
PR. The medallion here is drawn to match them (ring, colours and horse size measured from
the 1024px iOS icon).

Nothing in the app points at this folder yet. Moving existing references (the `Logo`
component's imports, the favicons in `index.html`, the PWA manifest, `EMAIL_LOGO_URL`) is a
separate step.

## Minimum sizes

| Piece | Smallest | Below that |
|---|---|---|
| Mark | 24px tall on screen, 8mm in print | Use the favicon files |
| Horizontal lockup | 120px wide | Use the mark alone |
| Stacked lockup | 160px wide, and only where the tagline renders at 14px or more | Use the horizontal lockup |
| Wordmark | 24px type size (the brand guide's compact wordmark) | Use the mark alone |

## Clear space

Keep empty space on every side at least **one quarter of the mark's height**. For a lockup,
measure the mark inside it; for the wordmark alone, use half its capital height. No text,
edge, photo detail or other logo inside that space. The PNG files already include this
space. The SVG files are cropped tight to the artwork, so add it yourself.

## Source

Every file here is generated from one vector master, `source/mark-layers.svg`, by
`scripts/build_brand_logo_set.py`. PNGs are rendered from the vectors and only ever scaled
down.

- **The master is a smooth-curve trace of the approved horse**,
  `frontend/src/assets/brand/icon_horse_dark.png` (798×568), in two layers: the outline and
  the circuit lines.
- **It matches that PNG** when drawn at 1×: the outline at IoU 0.994 with an ink ratio of
  1.001, so the stroke weight is unchanged. The circuit lines match at IoU 0.979, ink ratio
  0.995, measured away from the outline.
- **One thing is left out on purpose:** the PNG has a faint 1px Smoky Lilac rim along every
  edge of the outline. The master leaves it out, so the outline sits cleanly on dark
  backgrounds.
- An older auto-traced SVG of the same horse exists (with the retired "EQUINE - SYNC"
  lettering). It is not used: its outline is faceted and parts of its circuit lines were
  traced in the outline colour.

To re-create the master or rebuild the files, from the repository root in a scratch
virtualenv (`pip install pillow numpy potracer resvg-py fonttools brotli uharfbuzz svgelements`):

```bash
python scripts/build_brand_logo_set.py trace        # only to re-create the master
python scripts/build_brand_logo_set.py check-trace  # prints the match figures above
python scripts/build_brand_logo_set.py build        # every file and contrast.json
```

## Contrast

Every colour version must reach **3:1** against its intended background (WCAG 1.4.11,
graphical objects). All of them do; the lowest is the on-dark mark's circuit lines on Slate
Navy, at 3.37:1.

**Method for transparent files.** `scripts/brand_logo_contrast.py` composites each
transparent PNG onto its intended background and measures every ink colour it actually
draws. Pixels under 50% opacity (edge smoothing) are not ink. Near-identical colours are
one ink. Each ink is judged at the opacity it is drawn at, so smoothed edges don't lower
the figure. The file's result is its lowest ratio. The files measured are listed in
`contrast.json`; to reproduce this table:

```bash
python scripts/brand_logo_contrast.py png --manifest frontend/public/brand/contrast.json
```

| File | Background | Ink colours (ratio) | Lowest |
|---|---|---|---|
| `mark-on-light-36@2x.png` … `-192@2x.png` | `#FFFFFF` | #232734 (14.88), #6E5A99 (5.86) | **5.86:1** |
| `mark-on-light-36@2x.png` … `-192@2x.png` | `#F7F8FA` | #232734 (14.00), #6E5A99 (5.51) | **5.51:1** |
| `mark-on-light-36@2x.png` … `-192@2x.png` | `#F7F5FA` | #232734 (13.74), #6E5A99 (5.41) | **5.41:1** |
| `lockup-horizontal-`, `wordmark-on-light-1200w.png` | `#FFFFFF` | #2A2A32 (14.23), #6E5A99 (5.86) | **5.86:1** |
| `lockup-horizontal-`, `wordmark-on-light-1200w.png` | `#F7F8FA` | #2A2A32 (13.39), #6E5A99 (5.51) | **5.51:1** |
| `lockup-horizontal-`, `wordmark-on-light-1200w.png` | `#F7F5FA` | #2A2A32 (13.14), #6E5A99 (5.41) | **5.41:1** |
| `lockup-stacked-on-light-1200w.png` | `#FFFFFF` | #232734 and #2A2A32 (14.88), #6E5A99 (5.86), #667085 (4.97) | **4.97:1** |
| `lockup-stacked-on-light-1200w.png` | `#F7F8FA` | #232734 and #2A2A32 (14.00), #6E5A99 (5.51), #667085 (4.68) | **4.68:1** |
| `lockup-stacked-on-light-1200w.png` | `#F7F5FA` | #232734 and #2A2A32 (13.74), #6E5A99 (5.41), #667085 (4.59) | **4.59:1** |
| `mark-on-dark-36@2x.png` | `#232734` | #F7F8FA (14.00), #B8AECF@65% (3.88) | **3.88:1** |
| `mark-on-dark-36@2x.png` | `#2E3550` | #F7F8FA (11.35), #B8AECF@65% (3.37) | **3.37:1** |
| `mark-on-dark-64@2x.png` | `#232734` | #F7F8FA (14.00), #B8AECF@65% (3.88) | **3.88:1** |
| `mark-on-dark-64@2x.png` | `#2E3550` | #F7F8FA (11.35), #B8AECF@65% (3.37) | **3.37:1** |
| `mark-on-dark-80@2x.png` | `#232734` | #F7F8FA (14.00), #B8AECF@65% (3.88) | **3.88:1** |
| `mark-on-dark-80@2x.png` | `#2E3550` | #F7F8FA (11.35), #B8AECF@65% (3.37) | **3.37:1** |
| `mark-on-dark-192@2x.png` | `#232734` | #F7F8FA (14.00), #B8AECF@65% (3.88) | **3.88:1** |
| `mark-on-dark-192@2x.png` | `#2E3550` | #F7F8FA (11.35), #B8AECF@65% (3.37) | **3.37:1** |
| `lockup-horizontal-on-dark-1200w.png` | `#232734` | #F7F8FA (14.00), #B8AECF (7.08) | **7.08:1** |
| `lockup-horizontal-on-dark-1200w.png` | `#2E3550` | #F7F8FA (11.35), #B8AECF (5.74) | **5.74:1** |
| `lockup-stacked-on-dark-1200w.png` | `#232734` | #F7F8FA (14.00), #B8AECF (7.08), #BCC9D6 (8.83) | **7.08:1** |
| `lockup-stacked-on-dark-1200w.png` | `#2E3550` | #F7F8FA (11.35), #B8AECF (5.74), #BCC9D6 (7.16) | **5.74:1** |
| `wordmark-on-dark-1200w.png` | `#232734` | #F7F8FA (14.00), #B8AECF (7.08) | **7.08:1** |
| `wordmark-on-dark-1200w.png` | `#2E3550` | #F7F8FA (11.35), #B8AECF (5.74) | **5.74:1** |
| `mark-mono-dark-36@2x.png` … `-192@2x.png` | `#FFFFFF` | #232734 (14.88) | **14.88:1** |
| `mark-mono-dark-36@2x.png` … `-192@2x.png` | `#F7F8FA` | #232734 (14.00) | **14.00:1** |
| `lockup-horizontal-`, `lockup-stacked-`, `wordmark-mono-dark-1200w.png` | `#FFFFFF` | #232734 (14.88) | **14.88:1** |
| `lockup-horizontal-`, `lockup-stacked-`, `wordmark-mono-dark-1200w.png` | `#F7F8FA` | #232734 (14.00) | **14.00:1** |
| `mark-mono-white-36@2x.png` … `-192@2x.png` | `#232734` | #FFFFFF (14.88) | **14.88:1** |
| `mark-mono-white-36@2x.png` … `-192@2x.png` | `#2E3550` | #FFFFFF (12.06) | **12.06:1** |
| `lockup-horizontal-`, `lockup-stacked-`, `wordmark-mono-white-1200w.png` | `#232734` | #FFFFFF (14.88) | **14.88:1** |
| `lockup-horizontal-`, `lockup-stacked-`, `wordmark-mono-white-1200w.png` | `#2E3550` | #FFFFFF (12.06) | **12.06:1** |
| `lockup-horizontal-on-dark-440.png` (email) | `#2E3550` | #F7F8FA (11.35), #B8AECF (5.74) | **5.74:1** |
| `mark-on-dark-84.png` (email) | `#2E3550` | #F7F8FA (11.35), #B8AECF@65% (3.37) | **3.37:1** |

Rows marked "…" cover each size in between with the same result (`contrast.json` lists
every file; the tool prints one row per file). The tool counts colours within 16 levels of
each other as one ink, so in the stacked lockup the horse's `#232734` and the wordmark's
`#2A2A32` are reported together; on its own `#2A2A32` measures 14.23, 13.39 and 13.14:1 on
the three light backgrounds.

**Files with their own background** (app icons, favicons, the lilac tile) are computed from
their colours: an opaque file's smoothed edges are mixes of ink and background that can't be
told apart from an ink drawn at partial opacity. Same tool, `hex` mode:

| File | Background | Inks (ratio) | Lowest |
|---|---|---|---|
| `medallion.svg`, `icon-*.png`, `icon-maskable-*.png`, `apple-touch-icon-180.png` | own field `#232734` | horse #F7F8FA (14.00), circuits #B8AECF@65% (3.88), ring #C5BDD6 at the top (8.24) to #9286B3 at the bottom (4.45) | **3.88:1** |
| `favicon-16.png`, `favicon-32.png` | own tile `#232734` | horse #F7F8FA (14.00) | **14.00:1** |
| `favicon-48.png` | own tile `#232734` | horse #F7F8FA (14.00), circuits #B8AECF@65% (3.88) | **3.88:1** |
| `mark-on-lilac.svg`, `png/mark-on-lilac-512.png` | own tile `#B8AECF` | horse #232734 (7.08) | **7.08:1** |

**Before this folder: the in-app artwork today** (`frontend/src/assets/brand/icon_horse_*.png`):

| File | Background | Ink colours (ratio) | Lowest |
|---|---|---|---|
| `icon_horse_dark.png` | `#FFFFFF` | `#232734` (14.88), `#B8AECF`@65% (1.59) | **1.59:1, fails** |
| `icon_horse_frost.png` | `#232734` | `#F7F8FA` (14.00), `#B8AECF`@65% (3.90) | 3.90:1 |
| `icon_horse_frost.png` | `#2E3550` | `#F7F8FA` (11.35), `#B8AECF`@65% (3.37) | 3.37:1 |

The light row fails, which is why the on-light files in this folder draw the circuit lines
in `#6E5A99` (5.86:1 on white) instead. The app's own artwork changes only when its
references move to this folder.
