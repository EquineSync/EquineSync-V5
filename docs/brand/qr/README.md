# QR code

`equine-sync-qr.svg` opens https://www.equine-sync.com, the address the founder gave for QR
codes and printed materials (17 Dec 2026). `scripts/brand_qr.py` draws it, and the print
builders draw the same code into the flyer, poster, sell sheets, pull-up banner, print ads
and business card backs.

- **Settings:** version 3 (29 × 29 modules), error correction Q (about a quarter of the code
  can be lost and it still reads), a four-module white margin round it.
- **Colours:** Graphite (#232734) on white, 14.9:1. Keep it dark on light: some phone
  cameras do not read a light code on a dark ground. On a dark piece, keep the white tile.
- **Size:** print it at least 0.8 in (2 cm) wide, as on the business card. Larger pieces
  use larger codes (the pull-up banner's is 6 in).
- **Checked:** `scripts/tests/test_brand_qr.py` reads every drawn code back from the SVG
  and decodes it by the QR standard's own rules, without the library that drew it.

  python scripts/brand_qr.py write --out-dir /Volumes/EquineSync/Evidence/<date>-brand-qr
