# EquineSync marketing backgrounds and print pieces

Tier 2 (post templates, sell sheets, deck, letterhead and proposal, flyer and poster, ads) is in
`tier2/`, with its own README; its copy is `copy/tier-2-copy.md`. Tier 3 (the show stand, rail
banners, print ads, stickers and decals, clothing art, the logo animation) is in `tier3/`; its copy
is `copy/tier-3-copy.md`. Every tier 3 piece is proof before order.

Built by `scripts/build_brand_marketing.py` from the logo master and
`docs/brand/brand-colors.json`. The founder asked for these on 15 Nov 2026:
carousel post backgrounds in three styles, plus story backgrounds, highlight
covers, avatars and banners in the extended palette, and business cards.

This folder holds the SVG masters, one overview sheet per style and asset type
(`overview-*.png`, with sample text that is not in the files), and the
measurements. Every SVG also exists as a PNG at its own size. That full set
(158 PNGs, about 5 MB) is kept out of git, on the brand drive at
`/Volumes/EquineSync/Evidence/2026-11-15-brand-marketing/`, and in the
founder's Desktop brand kit folder.

## Carousel post backgrounds (`carousel/<style>/`)

Three styles. Each comes in six colourways, three slides and two sizes:
- slides: `cover`, `inner`, `closing`;
- sizes: 1080×1350 portrait and 1080×1080 square.

- **a: the logo in a corner.** The cover has the horizontal lockup top left;
  inner slides have the horse bottom right. The closing slide has the lockup
  bottom left, with the web address.
- **b: the logo at the bottom centre, with a decorative line above it.** The
  line ends in small rings, like the logo's circuit connectors, in the circuit
  colour. The cover and closing slides use the stacked lockup; inner slides use
  the horse alone.
- **c: a large faded horse behind the text.** Cover and inner slides carry only
  the faded horse, cropped at the tail, with the head kept on the canvas. The
  closing slide carries the stacked lockup and the web address, with no faded
  horse.

Text goes in the space above the logo (style a's cover: below it). On style c
it can go anywhere inside the margins.

| Colourway | Background | Logo | Main text | Second text | Style c's horse |
|---|---|---|---|---|---|
| `slate-navy` | Sidebar gradient | on dark | Frost White `#F7F8FA` | Frosted Lavender Gray `#D8D2E3` | Frost White, 16% |
| `midnight-ice` | Midnight Ice gradient | `ice-on-dark` | Frost White | Ice Blue `#DCEAF4` | Ice Blue, 16% |
| `frost-white` | Frost gradient | on light | ink `#2A2A32` | inkMuted `#666674` | Glacier Silver Blue, 16% |
| `ice-mist` | Ice Atmosphere gradient | `deep-ice` | ink | Midnight Ice `#233C4D` | Deep Ice, 16% |
| `pearl` | Pearl `#F6F3F1` | on light | ink | inkMuted | Stone, 14.5% |
| `deep-lagoon` | Deep Lagoon `#3A6B6C` | `lagoon-mist-on-deep-lagoon` | Pearl | Lagoon Mist `#E9F6F7` | Midnight Ice, 16% |

**Style c's opacity is measured, not chosen by eye.** For each colourway, the
builder renders style c's cover and inner slides, and the story, at each
candidate opacity. It keeps the strongest opacity, up to 16%, at which both
text colours reach 4.6:1 on every pixel of the text area: 4.5:1 with a margin
for other tools' rendering.

On the light colourways the second text colour has the least room (inkMuted is
about 4.9:1 on Frost's darker end). So their horse is a light mid-tone, Glacier
Silver Blue or Stone, which changes the background's lightness least for how
much it shows. On Ice Mist, Deep Ice and inkMuted are both under 5:1 on Ice, so
its second text colour is Midnight Ice.

## Stories (`stories/`)

1080×1920, one per style and colourway. The logo and the text area stay out of
the top 250px and the bottom 340px, where the app draws its own bars.

## Story highlight covers (`highlights/`)

Six icons (features, barns, owners, providers, tips, news) in Slate Navy and
Ice Mist, 1080×1920 with the icon centred where the app's circle crop falls.
The icons are Lucide's (ISC licence), the same set the app uses, copied into
the builder.

## Avatars and banners (`social/`)

- **Avatars** in Midnight Ice, Ice Mist, Deep Lagoon and Deep Eucalyptus. The
  horse is 66% of the width, centred, so a circular crop keeps it whole, as on
  the kit's lilac avatar.
- **Banners** for LinkedIn, X and Facebook, in Midnight Ice, Ice Mist and Pearl,
  laid out as the kit's banners are. Banners are shown at 40–50% of their width,
  so the horse is one colour: Frost White (the email version) on Midnight Ice,
  and Midnight Graphite (mono dark) on the light two. Both have a 20px floor. The tagline is
  enlarged until it is at least 14px as shown (the guide's tagline floor), as on the kit's banners.

## Business cards (`print/`)

Two designs, Slate Navy and Midnight Ice. Each has a front with the
horizontal lockup and a back with the contact lines. The files are
3.75×2.25 in (3.5×2 in trimmed, plus 0.125 in bleed each side) at 300 dpi.
Everything stays inside a safe line 0.25 in from the edge; the builder refuses a front
whose logo crosses it (the horse is 0.36 in tall).

**The backs carry the founder's details** (15 Nov 2026, in their words; see
`copy/business-card.md`): their name, title, phone and email, and the web address.
The QR code is still a dashed box reading `[QR code: address to come]`. The founder
asked for it to link to the founder's story page, which isn't published yet, so no
address is set. No card is ready to print until that address is in and a printed
proof is approved.

`print/print-colours.json` has **draft** print values for every core, accent and
extended colour. Both are converted from sRGB:
- **CMYK:** with macOS's Generic CMYK Profile, relative colorimetric intent.
- **CIE Lab (D50):** in whole numbers (the conversion is 8-bit).

These are a starting point for a printer, not a specification: every press,
profile and paper stock differs. **They need a printed proof before any
order.**

Pantone values are not given: Pantone's colour data is licensed. A printer
matches each Lab value to the nearest Pantone with a current guide or Pantone
Connect, then proofs it. The CMYK values need macOS's profile, so they are
rebuilt only on a Mac (the file records the profile's MD5).

## Checks

- **`contrast.json`:** every SVG with a logo or icon on it, on each background
  colour it carries. `scripts/brand_logo_contrast.py file --manifest
  docs/brand/marketing/contrast.json` gates them at 3:1, in CI as for the logo
  set and the kit.
  - It leaves out style c's cover and inner slides and its stories. Their only
    logo is the faded horse, which is meant to be faint; it is measured for the
    text over it instead.
  - The lowest row is 3.38:1: the on-dark circuit lines on Slate Navy, the same
    as the logo set.
- **`text-contrast.json`:** every background's text colours, measured on the
  rendered pixels of its text area: the background alone, plus the faded horse
  on style c. Every row reaches 4.5:1 (lowest 4.63:1, on Pearl's style c
  cover). The builder refuses a background that doesn't.
- **Logo floors:** every logo holds its minimum size as shown. A 1080px post
  shows about 470 CSS px wide in a desktop feed and a story about 380, so on a
  1x screen the horse appears at that fraction of its size in the file. The
  builder sizes each logo to at least its floor and refuses one under it
  (`docs/brand/README.md`, "Minimum sizes"): the horse's height for every
  piece, and for the stacked lockup also its 200px width, where the tagline
  reaches 14px. That makes the stacked lockup's horse about 248px tall on a
  post (style b's cover and closing slides and style c's closing slide). No story
  carries a stacked lockup.

## Rebuild

In the virtualenv from `docs/brand/README.md`:

```bash
python scripts/build_brand_marketing.py build --png-dir /Volumes/EquineSync/Evidence/2026-11-15-brand-marketing
python scripts/brand_logo_contrast.py file --manifest docs/brand/marketing/contrast.json
```

`--png-dir` must be outside the repository. The build takes about ten
minutes, mostly measuring style c's opacity.
