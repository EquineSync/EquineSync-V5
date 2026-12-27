# EquineSync marketing, tier 2

Built by `scripts/build_brand_marketing_tier2.py`. The founder asked for tier 2 on 15 Nov
2026, and the lead approved its copy the same day.

**Every word drawn here comes from `../copy/tier-2-copy.md`, the copy the lead approved.**
The builder keeps those strings in one `COPY` table, and the few it draws outside it (the tagline,
the web address, the brand name) in `ALSO_DRAWN`.
`scripts/tests/test_brand_marketing_tier2.py` checks four things:
- every one of those strings appears in the copy file word for word;
- none uses a forbidden word or states a price;
- every contact detail is a bracketed placeholder;
- the QR code opens www.equine-sync.com (`scripts/tests/test_brand_qr.py` decodes every drawn code).

This folder holds the SVG masters and one overview sheet per kind (`overview-*.png`). The
post overview adds example words, which are not in the template files. The renders are kept
out of git, on the brand drive and in the founder's Desktop brand kit folder. They include:
- PNGs, with @2x copies for the display ads;
- PDFs of the US Letter and 11×17 pages;
- editable files.

## The pieces

| Folder or file | What it is | Size |
|---|---|---|
| `posts/` | Six post templates (tip, spotlight, quote, numbers, announcement, countdown) in Slate Navy and Frost White. Each has a fixed label and the corner logo; the poster adds their own words. | 1080×1350 and 1080×1080 |
| `sell-sheets/` | Three one-page sell sheets: barns, owners and trainers, service providers | US Letter plus 0.125 in bleed, 300 dpi |
| `flyer.svg`, `poster.svg` | Flyer and bulletin-board poster | US Letter; 11×17; both plus 0.125 in bleed |
| `letterhead.svg`, `proposal.svg` | Letterhead, and a proposal page on it | US Letter (8.5×11 in), 300 dpi |
| `deck/` | Six slide kinds: title, section, content, feature, pricing, closing | 1920×1080 |
| `play-feature-graphic.svg` | Google Play's feature graphic: the lockup and the tagline | 1024×500 |
| `ads/` | Display ads (300×250, 728×90, 160×600, 320×50) and Meta (1080×1080, 1080×1920) | as named |

**Editable files** (rendered with the PNGs; built with python-pptx 1.0.2 and python-docx 1.1.2):
- **`deck.pptx`:** six slides at 13.33×7.5 in. Each slide's art is its background image, and
  its words are in editable text boxes (no inset, so they sit where the art puts them), in
  Libre Bodoni and Source Sans 3. Without those
  fonts installed, PowerPoint substitutes its own.
- **`letterhead.docx` and `proposal.docx`:** US Letter. The lockup is in the header over a
  Glacier Silver rule, and the contact line is in the footer. Body text is Source Sans 3 and
  headings are Libre Bodoni, all in ink, not Word's theme fonts.

## Rules the layouts keep

- **Prices:** none, anywhere. The sell sheets, the deck and the proposal point to
  www.equine-sync.com/#pricing. The proposal has a slot for a list price copied from that
  page on its date.
- **Placeholders:** contact details and campaign addresses are bracketed until the founder
  gives them. The QR code opens www.equine-sync.com. Quotes and statistics have templates, with no invented content.
- **Text contrast:** every text colour is checked against its background at 4.5:1 (130
  checks, lowest 4.90:1). Button labels are checked against the button.
- **Print:** the sell sheets, flyer and poster run their navy band into a 0.125 in bleed, so a
  print shop can trim them cleanly. Their SVG masters declare that size in inches (8.75×11.25
  and 11.25×17.25), and their PDFs are the same size. Everything else stays at least 0.25 in
  inside the trim.
- **Logo floors:** every logo holds its floor as shown. Posts are shown at 470/1080, the
  1080×1920 ad at 380/1080, the display ads at their own size, and print at 1:1.
  - The display ads use the one-colour horse (20px floor) with the tagline at 14px or more,
    in the version's own tagline colour.
  - The 160×600 carries the mark alone, with the tagline beneath it, one phrase a line: the
    wordmark at its 24px floor, with its clear space, is wider than the ad.
  - **The exception is 320×50,** which carries no tagline: the tagline at 14px needs about
    210px beside the headline and the button, and 170px is left. The lead was asked about it
    on 15 Nov and agreed. The builder refuses a tagline on 320×50, or a missing one anywhere else
    (`TAGLINE_EXEMPT`).
- **Story safe zones:** the 1080×1920 ad keeps its words and logo clear of the top 250px and
  the bottom 340px.

## Checks

- **`contrast.json`:** CI gates it with `brand_logo_contrast.py` at 3:1, as for the logo set,
  the kit and tier 1. It holds 83 rows, lowest 3.38:1, and every tier 2 logo is in it:
  - **Gated whole:** every post, the Play graphic, and the deck's title, content and closing
    slides. Each has one background.
  - **Gated through a logo-only copy in `gate/`:** each copy has the same logo, at the same
    place, on the background it sits on. This covers the pieces the gate can't judge whole:
    - **The ads:** the button label sits on the button. Lowest 3.54:1 (Meta); display ads
      6.39:1 and up.
    - **The sell sheets, flyer and poster:** the logo sits on the navy band of a white page.
      Copies on the band's own gradient: 3.72, 3.76 and 3.78:1.
    - **The letterhead, and the proposal on it:** a decorative rule under 3:1. 5.85:1.
    - **The deck's feature and pricing slides:** 5.13:1.
  - **The deck's section slide** carries no logo.
- **Text:** the builder checks every text colour against its background at 4.5:1 (130 checks,
  lowest 4.90:1), button labels against the button.
- **`scripts/tests/test_brand_marketing_tier2.py`** checks:
  - the copy against the approved file;
  - that the set is complete;
  - that every gate copy exists;
  - the page sizes;
  - the banners' tagline floor (with the font libraries).

## Not in this folder yet

- **App-store screenshot frames.** Each caption needs a real screen from the staging sample
  barn behind it; a caption without one is dropped. The screens are captured separately.
- **Business card text:** still to come from the founder (tier 1). The QR code is done.

## Rebuild

In the virtualenv from `docs/brand/README.md`, plus `python-pptx==1.0.2 python-docx==1.1.2`:

```bash
python scripts/build_brand_marketing_tier2.py build --out-dir /Volumes/EquineSync/Evidence/2026-11-15-brand-tier2
python scripts/brand_logo_contrast.py file --manifest docs/brand/marketing/tier2/contrast.json
```
