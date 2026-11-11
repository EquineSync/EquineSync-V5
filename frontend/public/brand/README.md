# EquineSync logo files

One place for every EquineSync logo file the platform uses: the web app, emails, the PWA,
share cards and anything a partner or printer asks for. Files here are served from
`/brand/…` on the web app's domain, so an email can link them by absolute URL.

> **Status.** Every version is here: on-light, on-dark, mono-dark, mono-white and on-lilac.
> Nothing in the app points at this folder yet.

The rules for using the brand are in `docs/BRAND_AND_LOGO_GUIDE.md` in the repository.
This README says which file to pick. It is served with the files, like everything in
`frontend/public/`, and is bundled into the native apps with the rest of the web build.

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
| On dark | `-on-dark` | Midnight Graphite `#232734`, Slate Navy `#2E3550` and the brand guide's Sidebar gradient between them (launch screen B), and the app sidebar's navy `#2E3448` | Frost White `#F7F8FA` | Smoky Lilac `#B8AECF` (circuits at 65% opacity, "Sync" solid) | Glacier Silver Blue `#BCC9D6` |
| Mono dark | `-mono-dark` | White, Frost White `#F7F8FA`, any light background; one-colour print | `#232734` | `#232734`, solid | `#232734` |
| Mono white | `-mono-white` | Graphite, Navy, photos, any dark background; reversed one-colour print | `#FFFFFF` | `#FFFFFF`, solid | `#FFFFFF` |
| On lilac (mark only) | `mark-on-lilac` | Carries its own Smoky Lilac `#B8AECF` square | `#232734` | `#232734`, solid | — |

The on-light colours are the ones the app's `Logo` component already uses on light
surfaces. On light backgrounds the circuit lines are the deep lilac `#6E5A99`, solid: the
founder approved darkening them on 11 Nov 2026, because the app's earlier Smoky Lilac at
65% opacity measured 1.58:1 on white.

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
| In-app mark: sidebar, nav, loaders | `png/mark-<version>-36.png`, `-64`, `-80`, `-192`, each with `@2x` and `@3x` | 36, 64, 80 or 192px tall (see "Minimum sizes" for 36px on low-density screens) |
| A large raster of the mark | `png/mark-<version>-512.png`, `png/mark-on-lilac-512.png` | up to 512px tall |
| Lockups and wordmark as rasters (slides, documents, partners) | `png/lockup-horizontal-<version>-1200w.png`, `png/lockup-stacked-<version>-1200w.png`, `png/wordmark-<version>-1200w.png` | up to 1200px wide |
| Email header (on the `#2E3550` header) | `email/lockup-horizontal-on-dark-440.png` (2× of 220×32), or `email/mark-on-dark-84.png` (2× of the current 42×42 slot). Both are cropped tight to fit their slots: the header's padding is their clear space | 220px wide / 42px square |
| Browser tab | `app-icons/favicon-16.png`, `-32.png`, `-48.png`, `app-icons/favicon.ico` (16, 32 and 48 inside) | 16–48px |
| iPhone home screen (web) | `app-icons/apple-touch-icon-180.png` | 180px |
| PWA install, `purpose: any` | `app-icons/icon-192.png`, `app-icons/icon-512.png` | 192 / 512px |
| PWA install, `purpose: maskable` | `app-icons/icon-maskable-192.png`, `app-icons/icon-maskable-512.png` (the ring's outer edge at 39% of the size, inside the 40% safe-zone radius) | 192 / 512px |
| Medallion master | `app-icons/medallion.svg`, `app-icons/medallion-1024.png` | any |
| Link share card | stays at `/og-card.jpg` (1200×630), not in this folder | 1200×630 |

The favicons are the horse alone on a rounded Graphite tile, with the outline thickened so
it holds at small sizes and without circuit lines below 48px. At 32 and 48px it reads as the
horse. **At 16px it is only a light silhouette**: a horse 1.66 times wider than tall has
too few pixels at that size. A purpose-drawn small glyph would be a separate design decision.

Native app icons and launch screens live in `frontend/ios/` and `frontend/android/` and feed
TestFlight builds. They are not in this folder and change only through a separate, approved
PR. The medallion here is drawn to match them: the ring, its colours and the horse's size are
measured from the 1024px iOS icon (#1179), and the horse spans the same pixels to within 1px.

Nothing in the app points at this folder yet. Moving existing references (the `Logo`
component's imports, the favicons in `index.html`, the PWA manifest, `EMAIL_LOGO_URL`) is a
separate step.

## Minimum sizes

| Piece | Smallest | Below that |
|---|---|---|
| Mark, two-colour (on-light, on-dark) | The horse **40 device pixels tall** (the image 60px tall, clear space included) | Use a mono version |
| Mark, mono | The horse 24 device pixels tall; 8mm in print | Use the favicon files |
| Horizontal lockup | 120px wide | Use the mark alone |
| Stacked lockup | 160px wide, and only where the tagline renders at 14px or more | Use the horizontal lockup |
| Wordmark | 24px type size (the brand guide's compact wordmark) | Use the mark alone |

The 40-pixel floor is measured. Below it the horse's lines are thinner than a pixel, so
the circuit lines blend into the background. With the horse 24px tall, the on-dark circuits
show at 2.38:1 on Slate Navy and the on-light ones at 2.91:1 on the app canvas. From 40px
up, every two-colour version holds 3:1. "Device pixels" means physical pixels:
`mark-*-36.png` holds a 24px horse, so the on-light and on-dark 36px files fall short at 1×,
while `@2x` and `@3x` (48 and 72 device pixels) pass. Where the mark has to be 36px or
smaller on a low-density screen, use `mark-mono-dark-36.png` or `mark-mono-white-36.png`
(6.27:1 and 7.53:1 at that size). The app's current 36px sidebar artwork shares this limit.

## Clear space

Keep empty space on every side at least **one quarter of the mark's height**. For a lockup,
measure the mark inside it; for the wordmark alone, use half its capital height. No text,
edge, photo detail or other logo inside that space. The PNG files in `png/` already include
this space; the two `email/` files and the SVG files are cropped tight, so give them that
space where they are placed.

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
- An older, automatically traced SVG of the same horse is kept outside the repository, with
  retired lettering (hyphenated and all capitals). It is not used: its outline is faceted
  and parts of its circuit lines were traced in the outline colour.

To re-create the master or rebuild the files, work from the repository root in a scratch
virtualenv with the versions these files were built with. Other versions of resvg or
HarfBuzz can change PNG bytes slightly:

```bash
pip install pillow==13.0.0 numpy==2.4.6 potracer==0.0.4 resvg-py==0.5.0 fonttools==4.68.0 \
    brotli==1.2.1 uharfbuzz==0.57.0 svgelements==1.9.6
```

```bash
python scripts/build_brand_logo_set.py trace        # only to re-create the master
python scripts/build_brand_logo_set.py check-trace  # prints the match figures above
python scripts/build_brand_logo_set.py build        # every file and contrast.json
```

## Contrast

Every colour version must reach **3:1** against its intended background (WCAG 1.4.11,
graphical objects), at or above its minimum size. All of them do. The lowest is the on-dark
mark's circuit lines on Slate Navy: 3.37:1 as drawn, and 3.16:1 in the smallest render that
meets the minimum (`mark-on-dark-64.png`, a 43px horse).

**Method for transparent files.** `scripts/brand_logo_contrast.py` composites each
transparent PNG onto its intended background and measures every ink it actually draws:
- Near-identical colours count as one colour. Within a colour, each opacity drawn steadily
  (55% or more) is its own ink. "Sync" (solid) and the circuit lines (65%) are the same
  lilac but are judged separately.
- An ink with no steady opacity (lines thinner than a pixel, or an ink drawn wholly under
  55%) is judged at its strongest tenth of pixels and marked "thin".
- Smoothed edges and a faint glow (under 15%) are not ink.
- Ratios are compared before rounding, and printed rounded down.

`contrast.json` lists every transparent PNG, each on every background meant for it (162
rows). Six rows are the 36px marks at 1×, flagged as below the minimum size: they are
measured and reported but do not fail. To reproduce everything:

```bash
python scripts/brand_logo_contrast.py png --manifest frontend/public/brand/contrast.json
```

The tool prints one row per file. Summarised by version and piece:

| Version | Piece (files) | Background | Inks at full size (ratio) | Lowest in any file |
|---|---|---|---|---|
| on-light | mark (12) | `#FFFFFF` | #232734 (14.88), #6E5A99 (5.85) | **3.43:1** |
| on-light | mark (12) | `#F7F8FA` | #232734 (14.00), #6E5A99 (5.51) | **3.31:1** |
| on-light | mark (12) | `#F7F5FA` | #232734 (13.74), #6E5A99 (5.40) | **3.28:1** |
| on-light | horizontal lockup, wordmark | `#FFFFFF` | #2A2A32 (14.23), #6E5A99 (5.85) | **5.85:1** |
| on-light | horizontal lockup, wordmark | `#F7F8FA` | #2A2A32 (13.39), #6E5A99 (5.51) | **5.51:1** |
| on-light | horizontal lockup, wordmark | `#F7F5FA` | #2A2A32 (13.14), #6E5A99 (5.40) | **5.40:1** |
| on-light | stacked lockup | `#FFFFFF` | #232734 (14.88), #6E5A99 (5.85), #667085 (4.97) | **4.97:1** |
| on-light | stacked lockup | `#F7F8FA` | #232734 (14.00), #6E5A99 (5.51), #667085 (4.68) | **4.68:1** |
| on-light | stacked lockup | `#F7F5FA` | #232734 (13.74), #6E5A99 (5.40), #667085 (4.59) | **4.59:1** |
| on-dark | mark (12) | `#232734` | #F7F8FA (14.00), #B8AECF@65% (3.88) | **3.62:1** |
| on-dark | mark (12) | `#2E3550` | #F7F8FA (11.34), #B8AECF@65% (3.37) | **3.16:1** |
| on-dark | mark (12) | `#2E3448` | #F7F8FA (11.61), #B8AECF@65% (3.41) | **3.22:1** |
| on-dark | horizontal and stacked lockups | `#232734` | #F7F8FA (14.00), #B8AECF@65% (3.88), #B8AECF (7.08), #BCC9D6 (8.83) | **3.88:1** |
| on-dark | horizontal and stacked lockups | `#2E3550` | #F7F8FA (11.34), #B8AECF@65% (3.37), #B8AECF (5.73), #BCC9D6 (7.15) | **3.37:1** |
| on-dark | horizontal and stacked lockups | `#2E3448` | #F7F8FA (11.61), #B8AECF@65% (3.41), #B8AECF (5.87), #BCC9D6 (7.32) | **3.41:1** |
| on-dark | wordmark | `#232734` / `#2E3550` / `#2E3448` | #F7F8FA, #B8AECF | **7.08 / 5.73 / 5.87:1** |
| on-dark | email lockup | `#2E3550` | #F7F8FA (11.34), #B8AECF (5.73) | **5.73:1** |
| on-dark | email mark | `#2E3550` | #F7F8FA (11.34), #B8AECF@65% (3.37) | **3.37:1** |
| mono-dark | mark (13) | `#FFFFFF` / `#F7F8FA` | #232734 (14.88 / 14.00) | **6.47 / 6.27:1** |
| mono-dark | lockups, wordmark | `#FFFFFF` / `#F7F8FA` | #232734 | **14.88 / 14.00:1** |
| mono-white | mark (13) | `#232734` / `#2E3550` | #FFFFFF (14.88 / 12.06) | **8.98 / 7.53:1** |
| mono-white | lockups, wordmark | `#232734` / `#2E3550` | #FFFFFF | **14.88 / 12.06:1** |
| on-light, below minimum | `mark-on-light-36.png` (1×) | `#FFFFFF` / `#F7F8FA` / `#F7F5FA` | thin lines | 3.04 / 2.94 / 2.91:1, not gated |
| on-dark, below minimum | `mark-on-dark-36.png` (1×) | `#232734` / `#2E3550` / `#2E3448` | thin lines | 2.60 / 2.38 / 2.40:1, not gated |

"Lowest in any file" includes the smaller renders. There the lines are only a pixel or two
wide and their edges blend into the background, so a mark's lowest sits a little under its
full-size figure. The 13 mono marks include the 36px file at 1×, which passes.

**Files with their own background** (app icons, favicons, the lilac tile) are computed from
their colours. An opaque file's smoothed edges are mixes of ink and background, which can't
be told apart from an ink drawn at partial opacity. Same tool, `hex` mode:

| File | Background | Inks (ratio) | Lowest |
|---|---|---|---|
| `medallion.svg`, `icon-*.png`, `icon-maskable-*.png`, `apple-touch-icon-180.png` | own field `#232734` | horse #F7F8FA (14.00), circuits #B8AECF@65% (3.88), ring #C5BDD6 at the top (8.23) to #9286B3 at the bottom (4.45) | **3.88:1** |
| `favicon-16.png`, `favicon-32.png` | own tile `#232734` | horse #F7F8FA (14.00) | **14.00:1** |
| `favicon-48.png` | own tile `#232734` | horse #F7F8FA (14.00), circuits #B8AECF@65% (3.88) | **3.88:1** |
| `mark-on-lilac.svg`, `png/mark-on-lilac-512.png` | own tile `#B8AECF` | horse #232734 (7.08) | **7.08:1** |

**Before this folder: the in-app artwork today** (`frontend/src/assets/brand/icon_horse_*.png`,
measured with the same tool):

| File | Background | Inks (ratio) | Lowest |
|---|---|---|---|
| `icon_horse_dark.png` | `#FFFFFF` | `#232734` (14.88), `#B8AECF`@65% (1.58) | **1.58:1, fails** |
| `icon_horse_frost.png` | `#232734` | `#F7F8FA` (14.00), `#B8AECF`@65% (3.89) | 3.89:1 |
| `icon_horse_frost.png` | `#2E3550` | `#F7F8FA` (11.34), `#B8AECF`@65% (3.37) | 3.37:1 |

The light row fails, which is why the on-light files in this folder draw the circuit lines
in `#6E5A99` (5.85:1 on white) instead. The app's own artwork changes only when its
references move to this folder.
