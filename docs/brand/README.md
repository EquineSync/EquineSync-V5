# EquineSync logo files

One place for every EquineSync logo file the platform uses: the web app, emails, the PWA,
share cards and anything a partner or printer asks for. The files are in
`frontend/public/brand/` and are served from `/brand/…` on the web app's domain, so an email
can link them by absolute URL. File paths in this README are relative to that folder unless
they start at the repository root or the heading above them names another folder.

> **Status.** Every version is in the logo folder: on-light, on-dark, mono-dark, mono-white and on-lilac.
> Nothing in the app points at the logo folder yet. The brand kit built from it (colour tokens,
> gradient backgrounds, social images, the email signature and a one-page usage sheet) is
> described under "Brand kit".

The rules for using the brand are in `docs/BRAND_AND_LOGO_GUIDE.md`. This README says which
file to pick. It lives in `docs/brand/` with the other working files (the vector master and
the contrast manifest), not beside the logo files: everything in `frontend/public/` is
published on the web and copied into every native app build, and these files are for people
and tools, not for viewers.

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

The wordmark is outlined from the bundled Libre Bodoni at weight 600 with −0.02em tracking.
The stacked lockup's tagline (founder, 13 Dec 2026) is Libre Bodoni Italic on three stepped
lines, "Every Horse." / "Every Task." / "In Sync.", with "In Sync." at weight 700 in the
version's "Sync" colour. Both are shaped with the fonts' own kerning. The lockups keep the
proportions of the app's `Logo` component, whose stacked version draws the same three
stepped lines as live text. Its horizontal version keeps an upright Source Sans 3 tagline.

## Colour versions and the background each is for

| Version | Suffix | Intended background | Horse outline / "Equine" | Circuit lines / "Sync" | Tagline |
|---|---|---|---|---|---|
| On light | `-on-light` | White, Frost White `#F7F8FA`, the app canvas `#F7F5FA`, the Frost gradient (`#F7F8FA` to `#ECEFF4`), Pearl `#F6F3F1` | Midnight Graphite `#232734` / ink `#2A2A32` | Deep lilac `#6E5A99`, solid | Muted Slate `#667085` |
| On dark | `-on-dark` | Midnight Graphite `#232734`, Slate Navy `#2E3550` and the brand guide's Sidebar gradient between them (launch screen B), and the app's navy `#2E3448` | Frost White `#F7F8FA` | Smoky Lilac `#B8AECF` (circuits at 65% opacity, "Sync" solid) | Glacier Silver Blue `#BCC9D6` |
| Mono dark | `-mono-dark` | White, Frost White `#F7F8FA`, Pearl `#F6F3F1`, the Frost and Lilac Atmosphere gradients (`#D8D2E3` to `#E8E3EF`), any light background; one-colour print | `#232734` | `#232734`, solid | `#232734` |
| Mono white | `-mono-white` | Graphite, Navy, any dark background, dark areas of photos; reversed one-colour print | `#FFFFFF` | `#FFFFFF`, solid | `#FFFFFF` |
| On lilac (mark only) | `mark-on-lilac` | Carries its own Smoky Lilac `#B8AECF` square | `#232734` | `#232734`, solid | — |

The on-light colours are the ones the app's `Logo` component already uses on light
surfaces. On light backgrounds the circuit lines are the deep lilac `#6E5A99`, solid: the
founder approved darkening them on 11 Nov 2026, because the app's earlier Smoky Lilac at
65% opacity measured 1.58:1 on white.

On the Lilac Atmosphere gradient use mono dark, not on light: the on-light circuit lines are
3.97:1 on its darker end as vectors, but at screen sizes, where thin lines are smoothed, they
measure under 2.7:1 there at every horse height from 20 to 64px (a sweep with the
`check-sizes` method on its two ends; `check-sizes` itself does not measure on-light there,
since Lilac Atmosphere is not one of on-light's backgrounds). Each gradient runs between two colours whose red, green and blue all move
the same way, so measuring on both ends covers every colour between them.

Don't put a dark-background version on a light background or the other way round, and
don't recolour a file by hand. If none of these fits a background, make a new variation
under the rule below.

### Making new variations

The founder's standing rule, in their words (relayed 11 Nov 2026):

> "brand colors can be used in different combinations to create different variations. When
> doing so, if colors need to be darkened or slightly altered for readability that is
> acceptable going forward."

Every variation, including the ones in the logo folder, must still meet **3:1** against its
intended background, **measured** on the finished file with the method under "Contrast" and
recorded in the table there. A darkened or altered colour is acceptable only once that
measurement passes. Add new versions to `VERSIONS` and `INTENDED` in
`scripts/build_brand_logo_set.py`, so they are rendered from the master and measured with
the rest.

### Variations with the extended palette

The founder approved the extended palette (Ice, Lagoon, Eucalyptus and Pearl) and these logo
variations on 15 Nov 2026. They are in `docs/brand/kit/logo-variations/<name>/`, not in the
logo folder. The app uses two of the marks (see "Colours in the app"). Each has `mark.svg`,
`lockup-horizontal.svg`, `lockup-stacked.svg` and `wordmark.svg`, cropped tight, and in `png/`
the mark at 512px and the other pieces 1200px wide, clear space included. `overview.png` shows
every variation on every background it is for. The horse outline and "Equine" stay in the
approved Graphite, ink, Frost White or Pearl; the new colours are the circuit lines, "Sync" and
the background.

| Name | Horse outline / "Equine" | Circuit lines / "Sync" | Tagline | Backgrounds |
|---|---|---|---|---|
| `ice-on-dark` | Frost White | Ice Blue `#DCEAF4` (circuits at 65%) | Ice Blue | Slate Navy, Midnight Graphite, Midnight Ice `#233C4D` |
| `ice-lilac-on-dark` | Frost White | Ice Blue at 65% / Smoky Lilac "Sync" | Glacier Silver Blue | Midnight Ice, Slate Navy, Midnight Graphite |
| `lagoon-on-dark` | Frost White | Lagoon `#73B2B4`, solid (at 65% it only just passes on navy) | Glacier Silver Blue | Midnight Graphite, Slate Navy, Midnight Ice |
| `lagoon-mist-on-deep-lagoon` | Pearl `#F6F3F1` | Lagoon Mist `#E9F6F7`, solid | Lagoon Mist | Deep Lagoon `#3A6B6C` |
| `eucalyptus-mist-on-deep-eucalyptus` | Pearl | Eucalyptus Mist `#EAF5F0`, solid | Eucalyptus Mist | Deep Eucalyptus `#446B59` |
| `deep-ice` | Midnight Graphite / ink | Deep Ice `#3A6788` | Muted Slate | White, Ice Mist `#EEF4F9`, Pearl |
| `deep-lagoon` | Midnight Graphite / ink | Deep Lagoon `#3A6B6C` | Muted Slate | White, Lagoon Mist, Pearl |
| `deep-eucalyptus` | Midnight Graphite / ink | Deep Eucalyptus `#446B59` | Muted Slate | White, Eucalyptus Mist, Pearl |

The approved light logo (`-on-light`, deep lilac) is also approved on Pearl. Every variation
is in `docs/brand/kit/contrast.json` on each of its backgrounds; minimum sizes are under
"Minimum sizes". The colours are defined in `VARIATIONS` in `scripts/build_brand_logo_set.py`
and are the extended palette's tokens in `docs/brand/brand-colors.json`.

### Colours in the app

Each person picks their own colours for the signed-in app (approved 17 Dec 2026). The app offers the
choice when they first sign in, after any step they must finish first and never over an emergency page, and Settings changes it any
time. It is kept on their account, so every device they sign in on shows it.

| Look | Main button | Chosen items and links | Menu | Logo in the menu |
|---|---|---|---|---|
| Lilac (everyone starts here) | Smoky Lilac `#B8AECF` | Deep Lilac `#6E5A99` | `#F0EDF5` | the approved light logo |
| Blue-grey | `#BCC9D6` | Deep Ice `#3A6788` | Ice Mist `#EEF4F9` | `deep-ice` |
| Lagoon | Lagoon `#73B2B4` | Deep Lagoon `#3A6B6C` | Lagoon Mist `#E9F6F7` | `deep-lagoon` |

- There is no green look: green means "done" in the app. Done, warning and problem colours are the
  same in every look.
- The app's menu is light in every look. This replaces the dark menu in `NAV-FD-006`.
- In the menu the tagline is `#566074`, a step darker than Muted Slate, to read at 4.5:1 on the tint.
- The website, sign-in pages and admin portal keep their own colours.
- A dark or night look is not part of this and must not be offered yet: the dark-theme
  rule in `NAV-REQ-014` still applies (only its dark menu is replaced, as above).
- The colours are in `frontend/src/index.css` (`html[data-look="..."]`); `frontend/src/lib/looks.test.js`
  checks that each look sets every colour and measures its contrast. The marks in
  `frontend/src/assets/brand/` are the two kit marks on the same canvas as the lilac one.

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
| Email header (on the `#2E3550` header) | `email/lockup-horizontal-email-440.png` (2× of 220×32), or `email/mark-email-84.png` (2× of the current 42×42 slot); sources `email/*.svg`. Both are cropped tight to fit their slots: the header's padding is their clear space | 220px wide / 42px square |
| Browser tab | `app-icons/favicon-16.png`, `-32.png`, `-48.png`, `app-icons/favicon.ico` (16, 32 and 48 inside), `app-icons/favicon.svg` | 16–48px |
| iPhone home screen (web) | `app-icons/apple-touch-icon-180.png` | 180px |
| PWA install, `purpose: any` | `app-icons/icon-192.png`, `app-icons/icon-512.png` | 192 / 512px |
| PWA install, `purpose: maskable` | `app-icons/icon-maskable-192.png`, `app-icons/icon-maskable-512.png` (the ring's outer edge at 39% of the size, inside the 40% safe-zone radius) | 192 / 512px |
| Medallion master | `app-icons/medallion.svg`, `app-icons/medallion-1024.png` | any |
| Link share card | stays at `/og-card.jpg` (1200×630), not in the logo folder | 1200×630 |

The favicons are the horse alone, in Frost White on a rounded Graphite tile, with the outline
thickened so it holds at small sizes and no circuit lines (even at 48px the horse is only 25px
tall, below the two-colour minimum). At 32 and 48px it reads as the horse. **At 16px it is
only a light silhouette**: a horse 1.66 times wider than tall has too few pixels at that
size. A purpose-drawn small glyph would be a separate design decision.

The email files draw the horse in one colour, Frost White, with the wordmark in the on-dark
colours. In an email the horse is 25px (the mark) to 27px (the lockup) tall on a standard
screen, which is below the two-colour minimum, so this is a variation made under the
founder's rule (see "Making new variations").

Native app icons and launch screens live in `frontend/ios/` and `frontend/android/` and feed
TestFlight builds. They are not in the logo folder and change only through a separate, approved
PR. The medallion here is drawn to match them: the ring, its colours and the horse's size are
measured from the 1024px iOS icon (#1179), and the horse spans the same pixels to within 1px.

Nothing in the app points at the logo folder yet. Moving existing references (the `Logo`
component's imports, the favicons in `index.html`, the PWA manifest, `EMAIL_LOGO_URL`) is a
separate step.

## Minimum sizes

| Piece | Smallest | Below that |
|---|---|---|
| Mark, on-dark | The horse **40 device pixels tall** (an image 60px tall, clear space included) | Use a mono version |
| Mark, on-light | The horse **28 device pixels tall** (an image 42px tall) | Use a mono version |
| Mark, mono, and the one-colour email horse | The horse 20 device pixels tall; 8mm in print | Use the favicon files |
| Horizontal lockup | Artwork cropped tight (the SVGs): on-dark 323px wide, on-light 226px (the horse is 0.124 of the width), mono 180px (where the wordmark reaches 24px). With clear space (the `png/*-1200w.png` files): 343, 240 and 191px | Use the mark alone |
| Stacked lockup | 200px wide cropped tight, 254px with clear space: the tagline draws at 16.8px there, above the 14px floor | Use the horizontal lockup |
| Wordmark | 24px type size (the brand guide's compact wordmark) | Use the mark alone |

The extended-palette variations (see "Variations with the extended palette"), on every
background each is for:

| Variation | The horse at least | Notes |
|---|---|---|
| `ice-on-dark`, `ice-lilac-on-dark` | 26 device pixels | Ice Blue at 65% reads stronger than lilac at 65% |
| `lagoon-on-dark` | 26 device pixels | |
| `lagoon-mist-on-deep-lagoon` | 25 device pixels | |
| `eucalyptus-mist-on-deep-eucalyptus` | 24 device pixels | `check-sizes` sweeps it as one colour, once all Pearl and once all Eucalyptus Mist (both 24): its two inks differ by 15 levels, which the PNG estimate merges (see below) |
| `deep-ice`, `deep-lagoon` | 28 device pixels | The same as the approved light logo |
| `deep-eucalyptus` | 36 device pixels | Conservative: below that the limiting pixels are `#416354`, 0.7% of the image, where the green lines blend into the graphite outline. That blend is within the estimate's 16 levels of Deep Eucalyptus, so it counts as the green ink. Its blue sibling holds from 28 |

The horse floors are measured by `python scripts/build_brand_logo_set.py check-sizes`; the
type floors (24px wordmark, 14px tagline) are the brand guide's minimums, not measured here.
- **How it measures:** it renders each version's horse at every whole-pixel height from 20
  to 64px, each at 64 sub-pixel offsets (an 8 × 8 grid), and measures it with the PNG
  estimate described under "Contrast". A logo placed by CSS or inside an SVG can land
  anywhere on the pixel grid, so the offsets matter. Each floor is the smallest height from
  which every ink holds 3:1 at every offset (on-dark dips to 2.94:1 at 39px).
- **What "holds" means at the floor:** a smoothed line has no single opacity, so the
  estimate judges it at its strongest tenth (the 90th-percentile opacity). At the on-dark
  floor the circuit lines' core reaches 3:1 while their smoothed edges fall below it; the
  larger the mark, the more of each line is core.
- **Why the floor exists:** below it the lines are thinner than a pixel and the circuit
  lines blend into the background. With the horse 24px tall, the worst offset shows the
  on-dark circuits at 2.37:1 and the on-light ones at 2.51:1.
- **Junctions don't count:** where a circuit line meets the outline, a few smoothed pixels
  mix the two colours into neither. Those belong to the junction, so the sweep judges only
  the version's own ink colours.
- **Near-identical inks merge:** the PNG estimate treats colours within 16 levels as one ink.
  A version whose two inks are that close (Pearl and Eucalyptus Mist) leaves only a faint
  fringe as a separate "ink", so it is swept as one colour instead.

"Device pixels" means physical pixels:
- `png/mark-*-36.png` holds a 24px horse, so the on-dark and on-light 36px files fall short at
  1×. Their `@2x` and `@3x` (48 and 72 device pixels) pass.
- The 64px files (a 42.7px horse) pass at every density.
- Where the mark has to be 36px or smaller on a low-density screen, use
  `png/mark-mono-dark-36.png` or `png/mark-mono-white-36.png`.
- The app's current 36px sidebar artwork has the same limit.

## Clear space

Keep empty space on every side at least **one quarter of the mark's height**. For a lockup,
measure the mark inside it; for the wordmark alone, use half its capital height. No text,
edge, photo detail or other logo inside that space. The PNG files in `png/` already include
this space; the two `email/` files and the SVG files are cropped tight, so give them that
space where they are placed.

## Brand kit

Pieces built from the logo files for use outside the app. They live in `docs/brand/kit/` (paths
in this section are relative to it unless they start at the repository root), not in the logo
folder, because nothing in the app uses them and everything in `frontend/public/` ships in
every native build. The one exception is the signature image, which an email has to load by
URL. `scripts/build_brand_kit.py` draws them all from the same master, fonts and colours.

| Piece | Files | Notes |
|---|---|---|
| Colour tokens | `docs/brand/brand-colors.json` | Every approved colour and gradient: the guide's palette, gradients and status labels, the logo colours, and the app's text colours (inkMuted on light, lavender on navy, clay for warnings). `scripts/tests/test_brand_colors.py` checks it against the guide, the logo build and `frontend/tailwind.config.js` |
| Gradient backgrounds | `backgrounds/sidebar-gradient.svg`, `frost-gradient.svg`, `lilac-atmosphere-gradient.svg`, each also as PNG at 1920×1080, 1080×1080 and 1080×1920 | The guide's colours, first colour at the top (the guide gives no direction; the tokens record it as `angle` 180). Which logo goes on each: under "Colour versions" above (Sidebar: on dark or mono white; Frost: on light or mono dark; Lilac Atmosphere: mono dark only). In code, use CSS gradients from the tokens rather than these images |
| Profile pictures | `social/avatar-medallion.svg` and `-1080.png`, `-400.png`; `social/avatar-lilac.svg` and `-1080.png`, `-400.png` | Square, for LinkedIn, Instagram, Facebook and X. Both stay whole inside a circular crop: the medallion's ring reaches 42% of the side from the centre, and the corners of the lilac picture's horse reach 38%. The medallion's horse is 0.41 of the side, so shown smaller than about 100px (19.8px at 48px) its two-colour horse is under its 40px minimum, as with the app icon; the lilac picture's horse is one colour |
| Cover banners | `social/linkedin-cover-1584x396`, `social/linkedin-company-cover-1128x191`, `social/x-header-1500x500`, `social/facebook-cover-1640x624`, each `.svg` and `.png` | The horizontal lockup and the tagline on the Sidebar gradient, with clear space, inside the part of the banner each platform leaves uncovered. The horse is one colour, Frost White, as in the email header: the platforms show a banner at about 40–50% of the file's width, where the two-colour horse would be under its 40px minimum, and the one-colour horse holds 3:1 from 20px. The build refuses a banner whose horse, at the width the platform shows it, is under 20px, and enlarges the tagline until it is at least 14px there (the guide's tagline floor), refitting the lockup around it. The covered parts (the profile picture over the lower left; sides or top and bottom cropped on phones) and the shown widths are approximate, as the platforms showed them in November 2026: check before uploading |
| Email signature | `email/signature.html`; its logo `frontend/public/brand/email/signature-lockup-512.png` (2× of 256px wide), source `email/signature-lockup.svg` | Copy the table in the HTML into a mail app's signature settings and replace the bracketed text. The logo is the on-light lockup on a white tile with a quarter-height margin, so it stays readable when a mail app paints the message dark; with images off, its alt text "EquineSync" shows. It loads from `https://www.equine-sync.com/brand/email/…`, so it works once a production deploy includes this file. The horse is 29.87px tall at 256px wide, above the on-light minimum of 28px. The table carries its own white background, so the text stays readable too; the link is inkMuted, underlined |
| Colour cards | `brand-colour-card.svg` and `brand-colour-card-extended.svg` (vector), each also `.png` (300 dpi) and `.pdf` | One US Letter page each, landscape. The first has every core colour, gradient, status label and app text colour; the second has the extended palette (Ice, Lagoon, Eucalyptus, Pearl) and its two gradients. Both are drawn from `docs/brand/brand-colors.json` with each colour's contrast on white and on Graphite. Status labels show their token names (navy category, lilac category), not the guide's older Brass and Saddle. Every word on them is checked at 4.5:1 by the build |
| Logo variations | `logo-variations/<name>/` and `logo-variations/overview.png` | The extended-palette logo variations, described under "Variations with the extended palette" |
| Logo usage sheet | `logo-usage-sheet.svg` (vector), `.png` (300 dpi) and `.pdf` | One US Letter page, landscape, summarising this README: the pieces, colour versions, the gradients, clear space, minimum sizes and what not to do. Every logo on it is at or above its minimum size, except the "Don't" examples, which are wrong on purpose. Its text is ink, inkMuted or clay on white, and Frost White or lavender on the Sidebar gradient: 5.36:1 or better, checked by the build. The PDF holds the 300 dpi image; print from the SVG for vector output |

**Contrast.** `docs/brand/kit/contrast.json` lists every kit SVG with a logo on it, on the
background it carries, except the usage sheet; the gate is the same tool and the same
command, and CI runs it next to the logo folder's. The usage sheet has many backgrounds on
one page, which the tool's one-tile model cannot judge, so it is not in the manifest. Each
logo on it (other than the "Don't" examples) is drawn from the same paths and colours as the
logo folder's files, on a background gated for those colours in `docs/brand/contrast.json`,
or on a gradient whose two ends are both gated (the lilac swatch is the mono-dark horse on
Smoky Lilac, as in `mark-on-lilac.svg`). The build checks its text colours.

```bash
python scripts/brand_logo_contrast.py file --manifest docs/brand/kit/contrast.json
```

| File | Background | Inks (ratio) | Lowest |
|---|---|---|---|
| `social/avatar-medallion.svg` | `#232734` | #F7F8FA (14.00), #B8AECF@65% (3.88), #C5BDD6 (8.23), #9286B3 (4.45), #C4BCD5 (8.14), #9387B4 (4.51), #C3BBD5 (8.07), #9488B4 (4.56), #C2BAD4 (7.98), #9589B5 (4.62), 126 more under 1% each (lowest 4.49) | **3.88:1** |
| `social/avatar-lilac.svg` | `#B8AECF` | #232734 (7.08) | **7.08:1** |
| `social/linkedin-cover-1584x396.svg` | `#232734`, its gradient tile `#272B3D`–`#2A3147` under the ink | #F7F8FA (12.49), #B8AECF (6.31), #BCC9D6 (7.65) | **6.31:1** |
| `social/linkedin-company-cover-1128x191.svg` | `#232734`, its gradient tile `#252A3A`–`#2C324A` under the ink | #F7F8FA (12.61), #BCC9D6 (7.49), #B8AECF (6.31) | **6.31:1** |
| `social/x-header-1500x500.svg` | `#232734`, its gradient tile `#272C3E`–`#2A3046` under the ink | #F7F8FA (12.61), #B8AECF (6.38), #BCC9D6 (7.74) | **6.38:1** |
| `social/facebook-cover-1640x624.svg` | `#232734`, its gradient tile `#262B3D`–`#292F43` under the ink | #F7F8FA (12.81), #B8AECF (6.48), #BCC9D6 (7.87) | **6.48:1** |
| `email/signature-lockup.svg` | `#FFFFFF` | #2A2A32 (14.23), #6E5A99 (5.85), #232734 (14.88) | **5.85:1** |
| `logo-variations/ice-on-dark/mark.svg` | `#2E3550` | #F7F8FA (11.34), #DCE9F4@65% (5.13) | **5.13:1** |
| `logo-variations/ice-on-dark/mark.svg` | `#232734` | #F7F8FA (14.00), #DCE9F4@65% (5.95) | **5.95:1** |
| `logo-variations/ice-on-dark/mark.svg` | `#233C4D` | #F7F8FA (10.82), #DCE9F4@65% (4.97) | **4.97:1** |
| `logo-variations/ice-on-dark/lockup-horizontal.svg` | `#2E3550` | #F7F8FA (11.34), #DCEAF4 (9.83), #DCE9F4@65% (5.13) | **5.13:1** |
| `logo-variations/ice-on-dark/lockup-horizontal.svg` | `#232734` | #F7F8FA (14.00), #DCEAF4 (12.13), #DCE9F4@65% (5.95) | **5.95:1** |
| `logo-variations/ice-on-dark/lockup-horizontal.svg` | `#233C4D` | #F7F8FA (10.82), #DCEAF4 (9.38), #DCE9F4@65% (4.97) | **4.97:1** |
| `logo-variations/ice-on-dark/lockup-stacked.svg` | `#2E3550` | #F7F8FA (11.34), #DCE9F4@65% (5.13), #DCEAF4 (9.83) | **5.13:1** |
| `logo-variations/ice-on-dark/lockup-stacked.svg` | `#232734` | #F7F8FA (14.00), #DCE9F4@65% (5.95), #DCEAF4 (12.13) | **5.95:1** |
| `logo-variations/ice-on-dark/lockup-stacked.svg` | `#233C4D` | #F7F8FA (10.82), #DCE9F4@65% (4.97), #DCEAF4 (9.38) | **4.97:1** |
| `logo-variations/ice-on-dark/wordmark.svg` | `#2E3550` | #F7F8FA (11.34), #DCEAF4 (9.83) | **9.83:1** |
| `logo-variations/ice-on-dark/wordmark.svg` | `#232734` | #F7F8FA (14.00), #DCEAF4 (12.13) | **12.13:1** |
| `logo-variations/ice-on-dark/wordmark.svg` | `#233C4D` | #F7F8FA (10.82), #DCEAF4 (9.38) | **9.38:1** |
| `logo-variations/ice-lilac-on-dark/mark.svg` | `#233C4D` | #F7F8FA (10.82), #DCE9F4@65% (4.97) | **4.97:1** |
| `logo-variations/ice-lilac-on-dark/mark.svg` | `#2E3550` | #F7F8FA (11.34), #DCE9F4@65% (5.13) | **5.13:1** |
| `logo-variations/ice-lilac-on-dark/mark.svg` | `#232734` | #F7F8FA (14.00), #DCE9F4@65% (5.95) | **5.95:1** |
| `logo-variations/ice-lilac-on-dark/lockup-horizontal.svg` | `#233C4D` | #F7F8FA (10.82), #B8AECF (5.47), #DCE9F4@65% (4.97) | **4.97:1** |
| `logo-variations/ice-lilac-on-dark/lockup-horizontal.svg` | `#2E3550` | #F7F8FA (11.34), #B8AECF (5.73), #DCE9F4@65% (5.13) | **5.13:1** |
| `logo-variations/ice-lilac-on-dark/lockup-horizontal.svg` | `#232734` | #F7F8FA (14.00), #B8AECF (7.08), #DCE9F4@65% (5.95) | **5.95:1** |
| `logo-variations/ice-lilac-on-dark/lockup-stacked.svg` | `#233C4D` | #F7F8FA (10.82), #DCE9F4@65% (4.97), #B8AECF (5.47), #BCC9D6 (6.82) | **4.97:1** |
| `logo-variations/ice-lilac-on-dark/lockup-stacked.svg` | `#2E3550` | #F7F8FA (11.34), #DCE9F4@65% (5.13), #B8AECF (5.73), #BCC9D6 (7.15) | **5.13:1** |
| `logo-variations/ice-lilac-on-dark/lockup-stacked.svg` | `#232734` | #F7F8FA (14.00), #DCE9F4@65% (5.95), #B8AECF (7.08), #BCC9D6 (8.83) | **5.95:1** |
| `logo-variations/ice-lilac-on-dark/wordmark.svg` | `#233C4D` | #F7F8FA (10.82), #B8AECF (5.47) | **5.47:1** |
| `logo-variations/ice-lilac-on-dark/wordmark.svg` | `#2E3550` | #F7F8FA (11.34), #B8AECF (5.73) | **5.73:1** |
| `logo-variations/ice-lilac-on-dark/wordmark.svg` | `#232734` | #F7F8FA (14.00), #B8AECF (7.08) | **7.08:1** |
| `logo-variations/lagoon-on-dark/mark.svg` | `#232734` | #F7F8FA (14.00), #73B2B4 (6.20) | **6.20:1** |
| `logo-variations/lagoon-on-dark/mark.svg` | `#2E3550` | #F7F8FA (11.34), #73B2B4 (5.02) | **5.02:1** |
| `logo-variations/lagoon-on-dark/mark.svg` | `#233C4D` | #F7F8FA (10.82), #73B2B4 (4.79) | **4.79:1** |
| `logo-variations/lagoon-on-dark/lockup-horizontal.svg` | `#232734` | #F7F8FA (14.00), #73B2B4 (6.20) | **6.20:1** |
| `logo-variations/lagoon-on-dark/lockup-horizontal.svg` | `#2E3550` | #F7F8FA (11.34), #73B2B4 (5.02) | **5.02:1** |
| `logo-variations/lagoon-on-dark/lockup-horizontal.svg` | `#233C4D` | #F7F8FA (10.82), #73B2B4 (4.79) | **4.79:1** |
| `logo-variations/lagoon-on-dark/lockup-stacked.svg` | `#232734` | #F7F8FA (14.00), #73B2B4 (6.20), #BCC9D6 (8.83) | **6.20:1** |
| `logo-variations/lagoon-on-dark/lockup-stacked.svg` | `#2E3550` | #F7F8FA (11.34), #73B2B4 (5.02), #BCC9D6 (7.15) | **5.02:1** |
| `logo-variations/lagoon-on-dark/lockup-stacked.svg` | `#233C4D` | #F7F8FA (10.82), #73B2B4 (4.79), #BCC9D6 (6.82) | **4.79:1** |
| `logo-variations/lagoon-on-dark/wordmark.svg` | `#232734` | #F7F8FA (14.00), #73B2B4 (6.20) | **6.20:1** |
| `logo-variations/lagoon-on-dark/wordmark.svg` | `#2E3550` | #F7F8FA (11.34), #73B2B4 (5.02) | **5.02:1** |
| `logo-variations/lagoon-on-dark/wordmark.svg` | `#233C4D` | #F7F8FA (10.82), #73B2B4 (4.79) | **4.79:1** |
| `logo-variations/lagoon-mist-on-deep-lagoon/mark.svg` | `#3A6B6C` | #F6F3F1 (5.43), #E9F6F7 (5.42) | **5.42:1** |
| `logo-variations/lagoon-mist-on-deep-lagoon/lockup-horizontal.svg` | `#3A6B6C` | #F6F3F1 (5.43), #E9F6F7 (5.42) | **5.42:1** |
| `logo-variations/lagoon-mist-on-deep-lagoon/lockup-stacked.svg` | `#3A6B6C` | #F6F3F1 (5.43), #E9F6F7 (5.42) | **5.42:1** |
| `logo-variations/lagoon-mist-on-deep-lagoon/wordmark.svg` | `#3A6B6C` | #F6F3F1 (5.43), #E9F6F7 (5.42) | **5.42:1** |
| `logo-variations/eucalyptus-mist-on-deep-eucalyptus/mark.svg` | `#446B59` | #F6F3F1 (5.44), #EAF5F0 (5.38) | **5.38:1** |
| `logo-variations/eucalyptus-mist-on-deep-eucalyptus/lockup-horizontal.svg` | `#446B59` | #F6F3F1 (5.44), #EAF5F0 (5.38) | **5.38:1** |
| `logo-variations/eucalyptus-mist-on-deep-eucalyptus/lockup-stacked.svg` | `#446B59` | #F6F3F1 (5.44), #EAF5F0 (5.38) | **5.38:1** |
| `logo-variations/eucalyptus-mist-on-deep-eucalyptus/wordmark.svg` | `#446B59` | #F6F3F1 (5.44), #EAF5F0 (5.38) | **5.38:1** |
| `logo-variations/deep-ice/mark.svg` | `#FFFFFF` | #232734 (14.88), #3A6788 (6.04) | **6.04:1** |
| `logo-variations/deep-ice/mark.svg` | `#EEF4F9` | #232734 (13.42), #3A6788 (5.45) | **5.45:1** |
| `logo-variations/deep-ice/mark.svg` | `#F6F3F1` | #232734 (13.46), #3A6788 (5.46) | **5.46:1** |
| `logo-variations/deep-ice/lockup-horizontal.svg` | `#FFFFFF` | #2A2A32 (14.23), #3A6788 (6.04), #232734 (14.88) | **6.04:1** |
| `logo-variations/deep-ice/lockup-horizontal.svg` | `#EEF4F9` | #2A2A32 (12.83), #3A6788 (5.45), #232734 (13.42) | **5.45:1** |
| `logo-variations/deep-ice/lockup-horizontal.svg` | `#F6F3F1` | #2A2A32 (12.88), #3A6788 (5.46), #232734 (13.46) | **5.46:1** |
| `logo-variations/deep-ice/lockup-stacked.svg` | `#FFFFFF` | #232734 (14.88), #3A6788 (6.04), #2A2A32 (14.23), #667085 (4.97) | **4.97:1** |
| `logo-variations/deep-ice/lockup-stacked.svg` | `#EEF4F9` | #232734 (13.42), #3A6788 (5.45), #2A2A32 (12.83), #667085 (4.48) | **4.48:1** |
| `logo-variations/deep-ice/lockup-stacked.svg` | `#F6F3F1` | #232734 (13.46), #3A6788 (5.46), #2A2A32 (12.88), #667085 (4.50) | **4.50:1** |
| `logo-variations/deep-ice/wordmark.svg` | `#FFFFFF` | #2A2A32 (14.23), #3A6788 (6.04) | **6.04:1** |
| `logo-variations/deep-ice/wordmark.svg` | `#EEF4F9` | #2A2A32 (12.83), #3A6788 (5.45) | **5.45:1** |
| `logo-variations/deep-ice/wordmark.svg` | `#F6F3F1` | #2A2A32 (12.88), #3A6788 (5.46) | **5.46:1** |
| `logo-variations/deep-lagoon/mark.svg` | `#FFFFFF` | #232734 (14.88), #3A6B6C (6.00) | **6.00:1** |
| `logo-variations/deep-lagoon/mark.svg` | `#E9F6F7` | #232734 (13.45), #3A6B6C (5.42) | **5.42:1** |
| `logo-variations/deep-lagoon/mark.svg` | `#F6F3F1` | #232734 (13.46), #3A6B6C (5.43) | **5.43:1** |
| `logo-variations/deep-lagoon/lockup-horizontal.svg` | `#FFFFFF` | #2A2A32 (14.23), #3A6B6C (6.00), #232734 (14.88) | **6.00:1** |
| `logo-variations/deep-lagoon/lockup-horizontal.svg` | `#E9F6F7` | #2A2A32 (12.86), #3A6B6C (5.42), #232734 (13.45) | **5.42:1** |
| `logo-variations/deep-lagoon/lockup-horizontal.svg` | `#F6F3F1` | #2A2A32 (12.88), #3A6B6C (5.43), #232734 (13.46) | **5.43:1** |
| `logo-variations/deep-lagoon/lockup-stacked.svg` | `#FFFFFF` | #232734 (14.88), #3A6B6C (6.00), #2A2A32 (14.23), #667085 (4.97) | **4.97:1** |
| `logo-variations/deep-lagoon/lockup-stacked.svg` | `#E9F6F7` | #232734 (13.45), #3A6B6C (5.42), #2A2A32 (12.86), #667085 (4.49) | **4.49:1** |
| `logo-variations/deep-lagoon/lockup-stacked.svg` | `#F6F3F1` | #232734 (13.46), #3A6B6C (5.43), #2A2A32 (12.88), #667085 (4.50) | **4.50:1** |
| `logo-variations/deep-lagoon/wordmark.svg` | `#FFFFFF` | #2A2A32 (14.23), #3A6B6C (6.00) | **6.00:1** |
| `logo-variations/deep-lagoon/wordmark.svg` | `#E9F6F7` | #2A2A32 (12.86), #3A6B6C (5.42) | **5.42:1** |
| `logo-variations/deep-lagoon/wordmark.svg` | `#F6F3F1` | #2A2A32 (12.88), #3A6B6C (5.43) | **5.43:1** |
| `logo-variations/deep-eucalyptus/mark.svg` | `#FFFFFF` | #232734 (14.88), #446B59 (6.01) | **6.01:1** |
| `logo-variations/deep-eucalyptus/mark.svg` | `#EAF5F0` | #232734 (13.33), #446B59 (5.38) | **5.38:1** |
| `logo-variations/deep-eucalyptus/mark.svg` | `#F6F3F1` | #232734 (13.46), #446B59 (5.44) | **5.44:1** |
| `logo-variations/deep-eucalyptus/lockup-horizontal.svg` | `#FFFFFF` | #2A2A32 (14.23), #446B59 (6.01), #232734 (14.88) | **6.01:1** |
| `logo-variations/deep-eucalyptus/lockup-horizontal.svg` | `#EAF5F0` | #2A2A32 (12.75), #446B59 (5.38), #232734 (13.33) | **5.38:1** |
| `logo-variations/deep-eucalyptus/lockup-horizontal.svg` | `#F6F3F1` | #2A2A32 (12.88), #446B59 (5.44), #232734 (13.46) | **5.44:1** |
| `logo-variations/deep-eucalyptus/lockup-stacked.svg` | `#FFFFFF` | #232734 (14.88), #446B59 (6.01), #2A2A32 (14.23), #667085 (4.97) | **4.97:1** |
| `logo-variations/deep-eucalyptus/lockup-stacked.svg` | `#EAF5F0` | #232734 (13.33), #446B59 (5.38), #2A2A32 (12.75), #667085 (4.45) | **4.45:1** |
| `logo-variations/deep-eucalyptus/lockup-stacked.svg` | `#F6F3F1` | #232734 (13.46), #446B59 (5.44), #2A2A32 (12.88), #667085 (4.50) | **4.50:1** |
| `logo-variations/deep-eucalyptus/wordmark.svg` | `#FFFFFF` | #2A2A32 (14.23), #446B59 (6.01) | **6.01:1** |
| `logo-variations/deep-eucalyptus/wordmark.svg` | `#EAF5F0` | #2A2A32 (12.75), #446B59 (5.38) | **5.38:1** |
| `logo-variations/deep-eucalyptus/wordmark.svg` | `#F6F3F1` | #2A2A32 (12.88), #446B59 (5.44) | **5.44:1** |

The banners carry a gradient tile, so their inks are judged against the gradient pixels
beneath them (the range under the ink is in the Background column). The medallion picture's
ring is a gradient of many inks, as in the logo folder's medallion.

## Marketing backgrounds and print pieces

`docs/brand/marketing/` holds carousel post backgrounds in three styles (a corner logo, a
bottom-centre logo with a line above it, and a faded horse behind the text), story
backgrounds, story highlight covers, avatars and banners in the extended palette, and draft
business cards with draft print colour values. They are built by
`scripts/build_brand_marketing.py`; `docs/brand/marketing/README.md` describes each piece,
how style c's opacity is measured, and what is still a placeholder. CI gates
`docs/brand/marketing/contrast.json` with the same tool and command as the kit. Tier 2 (post
templates, sell sheets, the deck, letterhead and proposal, flyer and poster, and ads) is built by
`scripts/build_brand_marketing_tier2.py` into `docs/brand/marketing/tier2/`, from the copy the lead
approved in `docs/brand/marketing/copy/tier-2-copy.md`; CI gates its `contrast.json` too.

## Source

Every logo file is generated from one vector master, `docs/brand/source/mark-layers.svg`, by
`scripts/build_brand_logo_set.py`. PNGs are rendered from the vectors and only ever scaled
down.

- **The master is a smooth-curve trace of the approved horse**,
  `frontend/src/assets/brand/icon_horse_dark.png` (798×568), in two layers: the outline and
  the circuit lines.
- **Its gentle curves are smoothed.** The PNG's shallow curves (the back, belly and chest) are
  stair-stepped pixels, and a plain trace kept the steps as small bumps and the connector
  rings as octagons. Each traced line is sampled finely; every stretch that bends gently is
  smoothed along its length (4px for the outline, 2px for the circuits), fading in from each
  end so it meets its neighbours without a kink. Every stretch that bends tightly keeps its
  traced shape, so it matches the plain trace.
  - On the outline, a tight bend turns more than 12° within 3px either side and more than
    17° within 8px. Among them: the ground line's square ends, where the legs meet the
    ground, the hooves, the knee, hock and throat, the nose and muzzle, the poll, the ear and
    tail tips, the tail's root and the ends of the inner lines. Each turns more than 20°
    within 8px.
  - The stair-step bumps on the tail, the back and the belly turn 16.6–20.2° within 3px but
    only 13.2–14.5° within 8px, because a bump turns one way and back, so they are smoothed.
  - One real bend is smoothed too: a mild one on the hind leg above the hoof, which turns
    about 13–14° at both spans and so falls under the 17° limit. It is softened, not removed.
  - Everything else that is smoothed turns at most 12° within 3px.
  - On the circuits a tight bend turns more than 30° within 3px: the ends of the dashes. The
    connector rings' outer arcs turn less and are smoothed.

  Each line is then one continuous curve, rendered at 8× and traced once more, so the
  master's curves are compact (smaller than a plain trace). Small closed rings (a
  connector's hole) are smoothed whole.
- **It still matches that PNG** when drawn at 1×: the outline at IoU 0.983 with an ink ratio
  of 1.002, so the stroke weight is unchanged. A plain trace scored 0.994; the difference is
  where the PNG's steps are no longer copied and where the gentle curves shift slightly as
  they are smoothed. The circuit lines match at IoU 0.972, ink ratio 0.993, measured away
  from the outline.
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
python scripts/build_brand_logo_set.py build        # every logo file and docs/brand/contrast.json
python scripts/build_brand_logo_set.py check-sizes  # the minimum sizes above
python scripts/build_brand_kit.py build              # the brand kit and docs/brand/kit/contrast.json
python scripts/build_brand_marketing.py build --png-dir <a folder outside the repo>  # docs/brand/marketing/
```

## Contrast

Every colour version must reach **3:1** against its intended background (WCAG 1.4.11,
graphical objects). All of them do. The lowest is the on-dark circuit lines on Slate Navy,
at 3.37:1. These figures are the vectors. Rendered at screen sizes, smoothed thin lines read
lighter: at their worst sub-pixel position, on their darkest background (the Frost
gradient's darker end `#ECEFF4`), the on-light circuits measure 3.10 to 3.15:1 at every
height from 28 to 64px.
The horse floors under "Minimum sizes" are where every ink still holds 3:1.

**Method.** `scripts/brand_logo_contrast.py` measures the vector files, because every PNG
here is rendered from the same paths and colours:
- **Rendering:** each SVG is drawn 1024px on its long side with edge smoothing switched off.
  Every pixel is then either empty or one drawn ink (where see-through inks overlap, their
  mix), at its exact colour and opacity. With smoothing on, a smoothed edge can't be told
  apart from a line drawn at partial opacity.
- **What counts as ink:** every distinct ink is measured, however few pixels it covers,
  including one that matches the background (it fails at 1.00:1).
- **Files with their own tile** (the medallion's and favicon's Graphite, the lilac square)
  mark that `<rect>` `data-field="tile"`. The tool takes the tile out by shape, not colour,
  and judges every remaining ink against the tile's colour, so an ink in the tile's colour
  fails at 1.00:1. The tile must render as its own solid fill, lie under every ink, and,
  with the artwork laid over it, reproduce the whole file; otherwise the file is refused.
  Any tile must also be opaque for 8 pixels of the 1024px render around every ink, with
  anything beyond the canvas counted as see-through. So a backing cut to the ink's shape, a
  tile that is see-through except under the ink, and an ink reaching the canvas edge are
  refused.
  A tile can also be a gradient (`fill="url(#id)"`, the kit's banners): then every ink
  pixel is judged against the gradient's own pixel beneath it and the lowest ratio counts.
  Where it is opaque, the rendered gradient must be smooth: neighbouring fully opaque pixels
  may differ by at most 3 levels in red, green or blue (the brand gradients change by 1 at
  most). So an edge between opaque pixels (a band, a pattern, a stop cut short) is refused.
  Both checks read the render, not the SVG source.
- **Limits:** the 8-pixel margin is relative to the 1024px render, so a dark plate just
  past it is accepted as a visible outline even where, at a small display size, it is under
  a pixel wide; a shape thinner than one pixel of the 1024px render can vanish; SVG blend
  modes are not modelled; and live `<text>` keeps smoothed edges (so it fails, never passes,
  falsely: outline text first). Only a marked tile counts as an underlay: an ink drawn over
  another ink is judged against the tile or the background, not that ink. No file here is affected: the
  text is outlined, every ink also covers large areas, and the circuits sit under the
  outline, not on it.
- **Comparison:** ratios are compared before rounding, and printed rounded down.

`docs/brand/contrast.json` lists every SVG on every background meant for it (its `base`
points at the logo folder, and the file names below are relative to it). The PNGs are rendered
from the same paths and colours by a deterministic build (the `png/` files add clear space,
and the app icons differ as listed below the table), so they draw the same inks. To
reproduce the table:

```bash
python scripts/brand_logo_contrast.py file --manifest docs/brand/contrast.json
```

CI runs the same command in the frontend build job, so a logo file that falls below 3:1 on
any of its backgrounds fails the build.

| File | Background | Inks (ratio) | Lowest |
|---|---|---|---|
| `mark-on-light.svg` | `#FFFFFF` | #232734 (14.88), #6E5A99 (5.85) | **5.85:1** |
| `mark-on-light.svg` | `#F7F8FA` | #232734 (14.00), #6E5A99 (5.51) | **5.51:1** |
| `mark-on-light.svg` | `#F7F5FA` | #232734 (13.74), #6E5A99 (5.40) | **5.40:1** |
| `mark-on-light.svg` | `#ECEFF4` | #232734 (12.91), #6E5A99 (5.08) | **5.08:1** |
| `mark-on-light.svg` | `#F6F3F1` | #232734 (13.46), #6E5A99 (5.30) | **5.30:1** |
| `lockup-horizontal-on-light.svg` | `#FFFFFF` | #2A2A32 (14.23), #6E5A99 (5.85), #232734 (14.88) | **5.85:1** |
| `lockup-horizontal-on-light.svg` | `#F7F8FA` | #2A2A32 (13.39), #6E5A99 (5.51), #232734 (14.00) | **5.51:1** |
| `lockup-horizontal-on-light.svg` | `#F7F5FA` | #2A2A32 (13.14), #6E5A99 (5.40), #232734 (13.74) | **5.40:1** |
| `lockup-horizontal-on-light.svg` | `#ECEFF4` | #2A2A32 (12.34), #6E5A99 (5.08), #232734 (12.91) | **5.08:1** |
| `lockup-horizontal-on-light.svg` | `#F6F3F1` | #2A2A32 (12.88), #6E5A99 (5.30), #232734 (13.46) | **5.30:1** |
| `lockup-stacked-on-light.svg` | `#FFFFFF` | #232734 (14.88), #6E5A99 (5.85), #2A2A32 (14.23), #667085 (4.97) | **4.97:1** |
| `lockup-stacked-on-light.svg` | `#F7F8FA` | #232734 (14.00), #6E5A99 (5.51), #2A2A32 (13.39), #667085 (4.68) | **4.68:1** |
| `lockup-stacked-on-light.svg` | `#F7F5FA` | #232734 (13.74), #6E5A99 (5.40), #2A2A32 (13.14), #667085 (4.59) | **4.59:1** |
| `lockup-stacked-on-light.svg` | `#ECEFF4` | #232734 (12.91), #6E5A99 (5.08), #2A2A32 (12.34), #667085 (4.31) | **4.31:1** |
| `lockup-stacked-on-light.svg` | `#F6F3F1` | #232734 (13.46), #6E5A99 (5.30), #2A2A32 (12.88), #667085 (4.50) | **4.50:1** |
| `wordmark-on-light.svg` | `#FFFFFF` | #2A2A32 (14.23), #6E5A99 (5.85) | **5.85:1** |
| `wordmark-on-light.svg` | `#F7F8FA` | #2A2A32 (13.39), #6E5A99 (5.51) | **5.51:1** |
| `wordmark-on-light.svg` | `#F7F5FA` | #2A2A32 (13.14), #6E5A99 (5.40) | **5.40:1** |
| `wordmark-on-light.svg` | `#ECEFF4` | #2A2A32 (12.34), #6E5A99 (5.08) | **5.08:1** |
| `wordmark-on-light.svg` | `#F6F3F1` | #2A2A32 (12.88), #6E5A99 (5.30) | **5.30:1** |
| `mark-on-dark.svg` | `#232734` | #F7F8FA (14.00), #B8AECF@65% (3.88) | **3.88:1** |
| `mark-on-dark.svg` | `#2E3550` | #F7F8FA (11.34), #B8AECF@65% (3.37) | **3.37:1** |
| `mark-on-dark.svg` | `#2E3448` | #F7F8FA (11.61), #B8AECF@65% (3.41) | **3.41:1** |
| `lockup-horizontal-on-dark.svg` | `#232734` | #F7F8FA (14.00), #B8AECF (7.08), #B8AECF@65% (3.88) | **3.88:1** |
| `lockup-horizontal-on-dark.svg` | `#2E3550` | #F7F8FA (11.34), #B8AECF (5.73), #B8AECF@65% (3.37) | **3.37:1** |
| `lockup-horizontal-on-dark.svg` | `#2E3448` | #F7F8FA (11.61), #B8AECF (5.87), #B8AECF@65% (3.41) | **3.41:1** |
| `lockup-stacked-on-dark.svg` | `#232734` | #F7F8FA (14.00), #B8AECF@65% (3.88), #B8AECF (7.08), #BCC9D6 (8.83) | **3.88:1** |
| `lockup-stacked-on-dark.svg` | `#2E3550` | #F7F8FA (11.34), #B8AECF@65% (3.37), #B8AECF (5.73), #BCC9D6 (7.15) | **3.37:1** |
| `lockup-stacked-on-dark.svg` | `#2E3448` | #F7F8FA (11.61), #B8AECF@65% (3.41), #B8AECF (5.87), #BCC9D6 (7.32) | **3.41:1** |
| `wordmark-on-dark.svg` | `#232734` | #F7F8FA (14.00), #B8AECF (7.08) | **7.08:1** |
| `wordmark-on-dark.svg` | `#2E3550` | #F7F8FA (11.34), #B8AECF (5.73) | **5.73:1** |
| `wordmark-on-dark.svg` | `#2E3448` | #F7F8FA (11.61), #B8AECF (5.87) | **5.87:1** |
| `mark-mono-dark.svg` | `#FFFFFF` | #232734 (14.88) | **14.88:1** |
| `mark-mono-dark.svg` | `#F7F8FA` | #232734 (14.00) | **14.00:1** |
| `mark-mono-dark.svg` | `#ECEFF4` | #232734 (12.91) | **12.91:1** |
| `mark-mono-dark.svg` | `#F6F3F1` | #232734 (13.46) | **13.46:1** |
| `mark-mono-dark.svg` | `#D8D2E3` | #232734 (10.09) | **10.09:1** |
| `mark-mono-dark.svg` | `#E8E3EF` | #232734 (11.80) | **11.80:1** |
| `lockup-horizontal-mono-dark.svg` | `#FFFFFF` | #232734 (14.88) | **14.88:1** |
| `lockup-horizontal-mono-dark.svg` | `#F7F8FA` | #232734 (14.00) | **14.00:1** |
| `lockup-horizontal-mono-dark.svg` | `#ECEFF4` | #232734 (12.91) | **12.91:1** |
| `lockup-horizontal-mono-dark.svg` | `#F6F3F1` | #232734 (13.46) | **13.46:1** |
| `lockup-horizontal-mono-dark.svg` | `#D8D2E3` | #232734 (10.09) | **10.09:1** |
| `lockup-horizontal-mono-dark.svg` | `#E8E3EF` | #232734 (11.80) | **11.80:1** |
| `lockup-stacked-mono-dark.svg` | `#FFFFFF` | #232734 (14.88) | **14.88:1** |
| `lockup-stacked-mono-dark.svg` | `#F7F8FA` | #232734 (14.00) | **14.00:1** |
| `lockup-stacked-mono-dark.svg` | `#ECEFF4` | #232734 (12.91) | **12.91:1** |
| `lockup-stacked-mono-dark.svg` | `#F6F3F1` | #232734 (13.46) | **13.46:1** |
| `lockup-stacked-mono-dark.svg` | `#D8D2E3` | #232734 (10.09) | **10.09:1** |
| `lockup-stacked-mono-dark.svg` | `#E8E3EF` | #232734 (11.80) | **11.80:1** |
| `wordmark-mono-dark.svg` | `#FFFFFF` | #232734 (14.88) | **14.88:1** |
| `wordmark-mono-dark.svg` | `#F7F8FA` | #232734 (14.00) | **14.00:1** |
| `wordmark-mono-dark.svg` | `#ECEFF4` | #232734 (12.91) | **12.91:1** |
| `wordmark-mono-dark.svg` | `#F6F3F1` | #232734 (13.46) | **13.46:1** |
| `wordmark-mono-dark.svg` | `#D8D2E3` | #232734 (10.09) | **10.09:1** |
| `wordmark-mono-dark.svg` | `#E8E3EF` | #232734 (11.80) | **11.80:1** |
| `mark-mono-white.svg` | `#232734` | #FFFFFF (14.88) | **14.88:1** |
| `mark-mono-white.svg` | `#2E3550` | #FFFFFF (12.06) | **12.06:1** |
| `lockup-horizontal-mono-white.svg` | `#232734` | #FFFFFF (14.88) | **14.88:1** |
| `lockup-horizontal-mono-white.svg` | `#2E3550` | #FFFFFF (12.06) | **12.06:1** |
| `lockup-stacked-mono-white.svg` | `#232734` | #FFFFFF (14.88) | **14.88:1** |
| `lockup-stacked-mono-white.svg` | `#2E3550` | #FFFFFF (12.06) | **12.06:1** |
| `wordmark-mono-white.svg` | `#232734` | #FFFFFF (14.88) | **14.88:1** |
| `wordmark-mono-white.svg` | `#2E3550` | #FFFFFF (12.06) | **12.06:1** |
| `mark-on-lilac.svg` | `#B8AECF` | #232734 (7.08) | **7.08:1** |
| `email/lockup-horizontal-email.svg` | `#2E3550` | #F7F8FA (11.34), #B8AECF (5.73) | **5.73:1** |
| `email/mark-email.svg` | `#2E3550` | #F7F8FA (11.34) | **11.34:1** |
| `app-icons/medallion.svg` | `#232734` | #F7F8FA (14.00), #B8AECF@65% (3.88), #C5BDD6 (8.23), #9286B3 (4.45), #C4BCD5 (8.14), #9387B4 (4.51), #C3BBD5 (8.07), #9488B4 (4.56), #C2BAD4 (7.98), #9589B5 (4.62), 124 more under 1% each (lowest 4.49) | **3.88:1** |
| `app-icons/favicon.svg` | `#232734` | #F7F8FA (14.00) | **14.00:1** |

The medallion's ring is a gradient, so it has many inks, all between #C5BDD6 (8.23:1) at
the top and #9286B3 (4.45:1) at the bottom. Its lowest ink is the circuit lines, Smoky Lilac
at 65% on the tile (3.88:1).
The app-icon PNGs draw the same inks as these two files:
- `icon-*.png`, `apple-touch-icon-180.png` and `medallion-1024.png` are `medallion.svg` at
  their sizes.
- `icon-maskable-*.png` is the same medallion scaled into the safe zone.
- The favicon PNGs are `favicon.svg`'s horse on its tile, with the outline thickened a little
  more at 16 and 32px.

The tool can also estimate a PNG (`file some.png '#2E3550'`). It treats near-identical
colours as one colour, treats each opacity drawn steadily (55% or more) as an ink, judges
lines with no steady opacity at their strongest tenth, and leaves out colours under 0.5% of
the ink. Those are estimates; the gate is the SVG measurement.

**Before the logo folder: the in-app artwork today** (`frontend/src/assets/brand/icon_horse_*.png`,
798px PNGs with lines many pixels wide, measured with the tool's PNG estimate):

| File | Background | Inks (ratio) | Lowest |
|---|---|---|---|
| `icon_horse_dark.png` | `#FFFFFF` | `#232734` (14.88), `#B8AECF`@65% (1.58) | **1.58:1, fails** |
| `icon_horse_frost.png` | `#232734` | `#F7F8FA` (14.00), `#B8AECF`@65% (3.89) | 3.89:1 |
| `icon_horse_frost.png` | `#2E3550` | `#F7F8FA` (11.34), `#B8AECF`@65% (3.37) | 3.37:1 |

The light row fails, which is why the on-light files in the logo folder draw the circuit lines
in `#6E5A99` (5.85:1 on white) instead. Since 24 Dec 2026 the logo on light grounds, including
the website header and footer, does the same with `icon_horse_purple.svg` (3.97:1 on the
header's lavender `#D8D2E3`; the old lines were 1.25:1 there). The icon-only loading
mark uses the `_square` files the same way. Inside the app each look has its own colour of both. `icon_horse_dark.png` stays
as the trace's source and the faint picture behind the account pages.
