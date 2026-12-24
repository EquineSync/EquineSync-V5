# EquineSync marketing, tier 3

Built by `scripts/build_brand_marketing_tier3.py`. The founder asked for tier 3 on 15 and
16 Nov 2026, and the lead approved its copy on 17 Nov with one edit: "care history", because a
sale passes on the horse's care history, not every note about it.

**Every word drawn here comes from `../copy/tier-3-copy.md`, the approved copy.**
`scripts/tests/test_brand_marketing_tier3.py` checks:
- every string appears in the copy file word for word, with no forbidden word or price;
- every mention of history says "care history";
- the set is complete, and every logo is gated;
- every print master declares its size in inches.

**Proof before order.** Every printed, stitched or vinyl piece here needs an approved sample
before it is ordered. The print colours (`../print/print-colours.json`) are a draft, and nothing
is ordered or spent without the founder by name. Embroidery waits on a proposal for a simplified
horse: the clothing art here is for printing only.

This folder holds the SVG masters and one overview sheet per kind (`overview-*.png`). The
renders (PNGs and PDFs at each piece's print resolution, and the animation as MP4 and GIF) are
kept out of git, on the brand drive and in the founder's Desktop brand kit folder. Transparent
pieces (the laptop sticker, the window decals and the clothing art) have no PDF, because a raster
PDF would print their clear areas as an opaque background: their SVG master and transparent PNG
are their print files.

## The pieces

| Folder | Piece | Size | Print resolution |
|---|---|---|---|
| `stand/` | Pull-up banner. The bottom 6 in go into the stand's base and are kept clear. | 33×80 in plus 0.125 in bleed | 150 dpi |
| `stand/` | Table cover, front panel | 72×29 in plus bleed | 100 dpi |
| `stand/` | Backdrop (step-and-repeat): the mark and the wordmark | 96×96 in plus bleed | 100 dpi |
| `rail/` | Arena rail banners | 3×6 ft and 3×8 ft, plus bleed | 100 dpi |
| `rail/` | Sponsored-class banner, with a `[Class name]` placeholder, for a real sponsorship only | 3×8 ft plus bleed | 100 dpi |
| `ads/` | Magazine and programme ads: full page (with bleed), half page, quarter page | 8.5×11 in plus 0.125 in bleed; 7.5×4.875 in; 3.625×4.875 in | 300 dpi |
| `stickers/` | Laptop sticker, cut at 3 in round; booth sticker | 3 in round; 4×4 in | 300 dpi |
| `stickers/` | Window decals in one-colour vinyl, white and Midnight Graphite, transparent | 24×5 in | 100 dpi |
| `apparel/` | Print art, transparent, with a 0.06 in clear margin: left chest (3.5 in), back yoke (the tagline), cap front (the wordmark) | as named | 300 dpi |
| `animation/` | The logo animation's end card (1080×1080). The animation itself is MP4 and GIF, 2.5 s at 30 fps: the outline wipes in, the circuit lines run along it, then the wordmark and tagline wipe in at full strength (no part of the logo is ever drawn faded), then the web address fades in. No soundtrack. | 1080×1080 px | screen |

Large-format pieces are rendered at the resolutions large-format printers work at, not at
300 dpi. A printer may ask for another resolution, and the SVG masters can render at any size.

Publications set their own ad sizes, so each ad is reset to the publication's trim and bleed
before it is sent.

## Checks

- **`contrast.json`:** CI gates every logo at 3:1 with `brand_logo_contrast.py` (27 rows, lowest
  3.37:1).
  - Pieces with one background are gated whole.
  - Some pieces can't be gated whole. For those, a logo-only copy in `gate/` shows the same logo, at
    the same place, on the background it sits on. This covers:
    - the pull-up banner, whose QR code has its own white tile (the copy leaves the code out;
      `scripts/tests/test_brand_qr.py` checks the code's colours on that tile);
    - the backdrop, whose pieces are cut at the edge;
    - the laptop sticker's round shape;
    - the full-page ad's footer;
    - the half-page ad's second background;
    - the transparent decals and clothing art, each on the colour it is for.
- **Text:** the builder checks every text colour against its background at 4.5:1 (41 checks, lowest
  5.65:1).

## Rebuild

In the virtualenv from `docs/brand/README.md`, plus `imageio==2.37.0 imageio-ffmpeg==0.6.0` for
the animation:

```bash
python scripts/build_brand_marketing_tier3.py build --out-dir /Volumes/EquineSync/Evidence/2026-11-17-brand-tier3
python scripts/brand_logo_contrast.py file --manifest docs/brand/marketing/tier3/contrast.json
```
