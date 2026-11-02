# EquineSync approved font assets

Founder typography directive FD-2026-10-31-01 (31 October 2026) selects **Bodoni
Moda**, **Libre Bodoni** and **Source Sans 3**. This directory supplies their
complete upstream upright and italic variable faces. It contains no subset,
third-party font-host dependency, or new product package dependency.

Load `font-faces.css` once. Its six `@font-face` declarations use
`font-display: swap`, relative URLs, and the exact CSS family names
`Bodoni Moda`, `Libre Bodoni` and `Source Sans 3`. Each declared range matches
that file's own `wght` axis: 400–900 for Bodoni Moda, 400–700 for Libre Bodoni,
200–900 for Source Sans 3. There is no `local()` source that could substitute a
different installed version. CSS roles, fallback stacks, and responsive sizes are
defined by the frontend typography system, not by this loading stylesheet;
`frontend/src/index.css` binds `--font-hero` to Bodoni Moda, `--font-display` to
Libre Bodoni, and `--font-interface` to Source Sans 3.

## Provenance and inventory

Bodoni Moda and Libre Bodoni are both **Version 2.005**, acquired from Google
Fonts commit `6c1dbe27dcf7d817d4b62cec033ba77fa8e2a5ec`. Libre Bodoni's internal
version string also records its `gftools[0.9.23]` build. Each downloaded TTF was
verified against the SHA-256 recorded in `manifest.json`, then WOFF2-compressed
locally with fontTools 4.67.0 and Brotli 1.2.0. No glyph, feature, name, axis, or
metadata was removed or edited.

Source Sans 3 is **Version 3.052**, Adobe release tag `3.052R`, commit
`ed1808970eb3c7301c9a523bee26473ba0bb62fa`. Its existing TrueType-flavored WOFF2s
are copied byte-for-byte. Adobe's variable files carry internal name
`SourceSans3VF`; that is the official Source Sans 3 variable release, not Source
Sans Pro. The CSS family name intentionally remains `Source Sans 3` as required
by the directive. Browser font-inspection tools can display the internal name.

| Face | Immutable filename | Bytes | `wght` axis |
|---|---|---:|---|
| Bodoni Moda normal | `bodoni-moda-normal-v2.005-99846cc37bb4.woff2` | 74,372 | 400–900 |
| Bodoni Moda italic | `bodoni-moda-italic-v2.005-62755d5579f6.woff2` | 85,000 | 400–900 |
| Libre Bodoni normal | `libre-bodoni-normal-v2.005-b31a6bf57f1b.woff2` | 42,632 | 400–700 |
| Libre Bodoni italic | `libre-bodoni-italic-v2.005-f798d75dfccb.woff2` | 45,344 | 400–700 |
| Source Sans 3 normal | `source-sans-3-normal-v3.052-5f16566f7a40.woff2` | 170,188 | 200–900 |
| Source Sans 3 italic | `source-sans-3-italic-v3.052-b4959abc0569.woff2` | 137,996 | 200–900 |

Total six-face payload: **555,532 bytes** (approximately 542.5 KiB). A browser
requests a face when content uses it; an italic face need not load on a page
containing only upright text, and a page using only interface type loads neither
Bodoni. The filenames include the first 12 characters of each full SHA-256.
`manifest.json` retains the full hashes, immutable download URLs, source
commits, versions, axes, name records, and conversion method for every file.

## Axes, weights and recorded evidence

Bodoni Moda carries an optical-size axis (`opsz` 6–96, default 11) in addition to
`wght`. FD-2026-11-02-01 moved the marketing hero to Libre Bodoni 600 and left
Bodoni Moda assigned to no role, so these two faces currently ship without a
consumer. It remains approved for spacious marketing display at 28px and above;
anything reinstating it at hero sizes should set `font-optical-sizing: none`,
because the default `auto` drives `opsz` to the display end of the axis, where
the hairlines thin out. Libre Bodoni's
`wght` axis stops at **700**, so the semibold (600) role resolves to a genuine
instance, but 800 and 900 are not available on that family and would be
synthesized by the browser if requested.

Recorded rendering evidence is not symmetrical across the three families, and
nothing here should be read as more than `manifest.json` states:

- **Source Sans 3** carries the fuller record: 2,478 glyphs, 1,615 encoded
  codepoints, named instances, per-weight metrics, OpenType feature list, italic
  angle, sampled character checks, and verified 400/500/600 instances with
  distinct H outlines. Its default digits are tabular in those upright instances
  (advance widths 497/505/513 per 1,000 units per em, identical for all ten
  digits at each weight). It exposes `pnum` for proportional numerals and does
  not expose a separate `tnum` feature. Continue declaring
  `font-variant-numeric: tabular-nums` for aligned operational values; do not
  force `pnum` there.
- **Bodoni Moda and Libre Bodoni** have provenance, bytes, hashes, axes, name
  records and conversion method recorded, and **no** glyph inventory, codepoint
  count, coverage sample, italic angle, or per-weight instance evidence. Those
  checks have not been run for these families. Anyone who needs those numbers
  must generate them and extend `manifest.json`; do not assume the figures
  recorded for Source Sans 3, or for any previously approved family, apply here.

The original upstream inventories are preserved; this is not a claim of
universal Unicode coverage. Normal platform glyph fallback is still required for
unsupported characters, including scripts these families do not cover.

## Licenses and preservation

`Bodoni-Moda-OFL.txt`, `Libre-Bodoni-OFL.txt` and `Source-Sans-3-OFL.txt` are
the unedited source license files. All three fonts use SIL Open Font License
1.1. Preserve their copyright statements and complete notices with distribution.
Adobe reserves the font name `Source`; neither Bodoni copyright line declares a
Reserved Font Name.

Bodoni compression uses fontTools' default WOFF2 table transformation, so the
`glyf` and `loca` tables are stored in their transformed representation.
Reopening each bundled WOFF2 and comparing it table by table against the
upstream TTF shows all 20 tables equal, ignoring only the
`head.checkSumAdjustment` container checksum and the WOFF2-required `head.flags`
bit 11. WOFF-specific metadata is omitted. See
[SIL's WOFF guidance](https://openfontlicense.org/ofl-faq/#faq-2-2) and
[the WOFF2 head-flag requirement](https://www.w3.org/TR/WOFF2/#table_format).
Adobe files are unmodified.

Until 2 November 2026 this file and `manifest.json` both recorded the Bodoni
conversion as `transform_tables=set()`, which disables all optional
preprocessing. That is not how the shipped bytes were produced: with
transformation disabled the four files recompress 3–4 KiB larger and do not match.
Both records now state the default-transformation method that reproduces them
exactly.

## Reproduce and verify

The first check needs no network and no extra packages. It confirms that every
bundled file still matches the hash recorded for it.

```python
import json, hashlib
from pathlib import Path

root = Path("frontend/public/fonts/typography")
manifest = json.loads((root / "manifest.json").read_text())
for entry in manifest["assets"] + manifest["licenses"]:
    data = (root / entry["filename"]).read_bytes()
    assert hashlib.sha256(data).hexdigest() == entry["sha256"], entry["filename"]
print("All nine bundled files match manifest.json.")
```

The second check rebuilds the assets from their immutable upstream sources. Use a
temporary tooling environment; do not add these packages to application
dependencies. From the repository root, create a tooling venv outside the product
checkout and install `fonttools==4.67.0` and `brotli==1.2.0`. Then run the
following with that environment's Python. It downloads the originals into a
temporary directory, verifies their source hashes, applies the documented
compression to the two Bodoni families, and checks the resulting bundled bytes.
It does not overwrite product assets.

```python
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen
from hashlib import sha256
import json
from fontTools.ttLib import woff2

root = Path("frontend/public/fonts/typography")
manifest = json.loads((root / "manifest.json").read_text())
with TemporaryDirectory(prefix="equinesync-font-repro-") as temp:
    scratch = Path(temp)
    for asset in manifest["assets"]:
        source = urlopen(asset["source_url"]).read()
        assert sha256(source).hexdigest() == asset["source_sha256"]
        if asset["conversion"].get("byte_identical_to_source"):
            data = source
        else:
            original = scratch / asset["source_filename"]
            original.write_bytes(source)
            compressed = scratch / asset["filename"]
            woff2.compress(original, compressed)
            data = compressed.read_bytes()
        assert sha256(data).hexdigest() == asset["sha256"]
        assert data == (root / asset["filename"]).read_bytes()
    for license in manifest["licenses"]:
        data = urlopen(license["source_url"]).read()
        assert sha256(data).hexdigest() == license["sha256"]
        assert data == (root / license["filename"]).read_bytes()
print("All six font files and all three licenses reproduce exactly.")
```

Both checks were run on 2 November 2026 against this commit and passed. The
reproduction script branches on each asset's recorded `conversion`, so adding a
family that is copied rather than compressed, or the reverse, needs no edit here.

Font-file verification does not establish actual browser rendering, offline
caching, layout/reflow behavior, shell rendering, accessibility acceptance, or
deployment. Those require the implementation's separate verification evidence.
