# EquineSync logo files

One place for every EquineSync logo file the platform uses: the web app, emails, the PWA,
share cards and anything a partner or printer asks for. Files here are served from
`/brand/…` on the web app's domain, so an email can link them by absolute URL.

> **Status: skeleton.** The folder layout, naming and contrast method are fixed. The artwork
> waits on two founder answers: whether an original vector file of the horse exists, and the
> colour of the circuit lines in the light version (see "Open decisions"). Rows marked
> *pending* have no file yet.

The rules for using the brand are in [`docs/BRAND_AND_LOGO_GUIDE.md`](../../../docs/BRAND_AND_LOGO_GUIDE.md).
This README only says which file to pick.

## The pieces

| Piece | What it is | Use it for |
|---|---|---|
| **Mark** | The running horse with its circuit lines, nothing else | Favicons, app icons, loaders, watermarks, small square spaces |
| **Horizontal lockup** | Mark, then "EquineSync" to its right; no tagline | Nav bars, sidebar, email header, footers, anything wide and short |
| **Stacked lockup** | Mark above "EquineSync" above "Every Horse. Every Task. In Sync." | Hero sections, splash and launch art, print, pitch decks |
| **Wordmark** | "EquineSync" alone, outlined from Libre Bodoni 600 | Where the horse already appears nearby, or space is very narrow |

"Equine" and "Sync" are one word in two colours. Never set a space, hyphen or line break
between them, and never change their case.

## Colour versions and the background each is for

| Version | Suffix | Intended background | Horse outline / "Equine" | Circuit lines / "Sync" |
|---|---|---|---|---|
| On light | `-on-light` | White `#FFFFFF`, Frost White `#F7F8FA`, app canvas `#F7F5FA` | Midnight Graphite `#232734` | *pending founder decision* |
| On dark | `-on-dark` | Midnight Graphite `#232734`, Slate Navy `#2E3550`, the Sidebar gradient between them | Frost White `#F7F8FA` | Smoky Lilac `#B8AECF` (circuits at 65% opacity) |
| Mono dark | `-mono-dark` | Any light background, one-colour print, embossing | `#232734` | `#232734` |
| Mono white | `-mono-white` | Photos, any dark background, one-colour reversed print | `#FFFFFF` | `#FFFFFF` |
| On lilac (mark only) | `-on-lilac` | Smoky Lilac `#B8AECF` | `#232734` | `#232734` |

Don't put a light version on a dark background or the other way round, and don't recolour
a file by hand. If none of these versions fits a background, ask before making a new one.

## Which file goes where

| Placement | File | Displayed size | Status |
|---|---|---|---|
| Any scalable use (web, decks, print) | `mark-*.svg`, `lockup-horizontal-*.svg`, `lockup-stacked-*.svg`, `wordmark-*.svg` | any | pending |
| In-app mark, sidebar and nav | `png/mark-<version>-<h>.png`, h = 36, 64, 80, 192 at @1x/@2x/@3x | 36–192px tall | pending |
| Browser tab | `app-icons/favicon-16.png`, `-32.png`, `-48.png`, `favicon.ico` | 16–48px | pending |
| iPhone home screen (web) | `app-icons/apple-touch-icon-180.png` | 180px | pending |
| PWA install | `app-icons/icon-192.png`, `icon-512.png` (`any`) and `icon-maskable-192.png`, `icon-maskable-512.png` (`maskable`) | 192/512px | pending |
| Email header | `email/lockup-horizontal-on-dark-440.png` (2× of 220px wide) and `email/mark-on-dark-84.png` (2× of 42px) on the `#2E3550` header | 220px / 42px | pending |
| Link share card | stays at `/og-card.jpg` (1200×630) | 1200×630 | exists, unchanged |

Native app icons and launch screens live in `frontend/ios/` and `frontend/android/` and feed
TestFlight builds. They are not in this folder and change only by a separate, approved PR.

Nothing in the app points at this folder yet. Moving existing references (the `Logo`
component's imports, favicons, the PWA manifest, `EMAIL_LOGO_URL`) is a separate step.

## Minimum sizes

| Piece | Smallest | Below that |
|---|---|---|
| Mark | 24px tall on screen, 8mm in print | Use the favicon files, which are drawn for 16–48px |
| Horizontal lockup | 120px wide | Use the mark alone |
| Stacked lockup | 160px wide, and only where the tagline renders at 14px or more | Use the horizontal lockup |
| Wordmark | 24px type size (the brand guide's compact wordmark) | Use the mark alone |

## Clear space

Keep empty space on every side of the logo at least **one quarter of the mark's height**.
For a lockup, measure the mark inside it. No text, edge, photo detail or other logo inside
that space. The PNG files already include this space; the SVG files are cropped tight to the
artwork, so add it yourself.

## Contrast

Every colour version must reach **3:1** against its intended background (WCAG 1.4.11,
graphical objects). The ratios below are measured from the files themselves, not from the
palette.

**Method.** `scripts/brand_logo_contrast.py` composites each transparent PNG onto its
intended background and measures every ink colour it actually draws. Pixels under 50%
opacity (edge smoothing, soft glow) are not ink. A colour drawn at partial opacity, like the
circuit lines, is judged at its median opacity. The file's result is its lowest ratio. To
reproduce the table:

```bash
python scripts/brand_logo_contrast.py png --manifest frontend/public/brand/contrast.json
```

For a plain colour pair:

```bash
python scripts/brand_logo_contrast.py hex '#232734' '#FFFFFF'
```

**Baseline: today's artwork** (`frontend/src/assets/brand/icon_horse_*.png`, measured 10 Nov 2026):

| File | Background | Ink colours (ratio) | Lowest |
|---|---|---|---|
| `icon_horse_dark.png` | `#FFFFFF` | `#232734` (14.88), `#B8AECF`@65% (1.59) | **1.59:1, fails** |
| `icon_horse_frost.png` | `#232734` | `#F7F8FA` (14.00), `#B8AECF`@65% (3.90) | 3.90:1 |
| `icon_horse_frost.png` | `#2E3550` | `#F7F8FA` (11.35), `#B8AECF`@65% (3.37) | 3.37:1 |

**This folder's files:** *pending. The table is generated from `contrast.json` once the files exist.*

## Open decisions

1. **Vector source.** If an original vector file of the horse exists, the SVG masters are
   built from it. If not, the 798×568 PNG is traced and checked against the original.
   Every PNG here is rendered from the SVG and only ever scaled down.
2. **Light-version circuit lines.** Today they are `#B8AECF` at 65% opacity, which measures
   1.59:1 on white. The founder decides whether they change (for example to `#6E5A99`, the
   light "Sync" colour, 5.86:1).
