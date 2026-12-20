# EquineSync press and partner sheet

Built by `scripts/build_brand_press_sheet.py` from section 3 of
`../copy/launch-materials.md`. Every word it draws appears there word for word, and
`scripts/tests/test_brand_press_sheet.py` checks it.

| File | What it is |
|---|---|
| `press-sheet.svg` | The master: US Letter plus a 0.125 in bleed (8.75×11.25 in), 300 dpi |
| `gate-press-sheet.svg`, `contrast.json` | The logo on the band, for `brand_logo_contrast.py` in CI (3:1) |

- **Look:** the public site's lilac. A Lilac Atmosphere band with ink words and the one-colour
  logo ("Sync" in deep lilac), then white with ink text and Deep Ice labels. The founder's
  words sit on a Lilac Mist panel. Text contrast is at least 5.65:1.
- **Founder credit:** the repository is public, so the master says `[Founder name]`. The copy
  that is sent out is rendered outside the repository with `--founder-name`; the builder
  refuses a name without an outside `--out-dir`.
- **Placeholders still open:** the store links, the founding year and city, and the press kit
  address. press@equine-sync.com must be set up before the sheet is sent.

```bash
python scripts/build_brand_press_sheet.py build --out-dir /Volumes/EquineSync/Evidence/2026-12-20-press-sheet
python scripts/build_brand_press_sheet.py build --out-dir /Volumes/EquineSync/Evidence/2026-12-20-press-sheet \
    --founder-name "<name>"
```
