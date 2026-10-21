# EquineSync approved font assets

The 19 October 2026 Founder typography directive selects **Lora** and **Source Sans 3**. This directory supplies their complete upstream upright and italic variable faces. It contains no subset, third-party font-host dependency, or new product package dependency.

Load `font-faces.css` once. Its four `@font-face` declarations use `font-display: swap`, relative URLs, and the exact CSS family names `Lora` and `Source Sans 3`. The ranges are 400–700 for Lora and 200–900 for Source Sans 3. There is no `local()` source that could substitute a different installed version. CSS roles, fallback stacks, and responsive sizes are defined by the frontend typography system, not by this loading stylesheet.

## Provenance and inventory

Lora is **Version 3.008**, acquired from Google Fonts commit `47d54ca1ebb14fd864695f1d39dc734f39017c33`. That distribution records upstream Cyreal source commit `403b1a66ca2e79f81d749c5299559e168591a4df`; both downloaded TTFs were verified byte-identical to the corresponding upstream TTFs. The Google-distributed TTFs were WOFF2-compressed locally with fontTools 4.67.0 and Brotli 1.2.0. No glyph, feature, name, axis, or metadata was removed or edited.

Source Sans 3 is **Version 3.052**, Adobe release tag `3.052R`, commit `ed1808970eb3c7301c9a523bee26473ba0bb62fa`. Its existing TrueType-flavored WOFF2s are copied byte-for-byte. Adobe's variable files carry internal name `SourceSans3VF`; that is the official Source Sans 3 variable release, not Source Sans Pro. The CSS family name intentionally remains `Source Sans 3` as required by the directive. Browser font-inspection tools can display the internal name.

| Face | Immutable filename | Bytes | Glyphs | Encoded codepoints |
|---|---|---:|---:|---:|
| Lora normal | `lora-normal-v3.008-329f11728034.woff2` | 90,424 | 892 | 778 |
| Lora italic | `lora-italic-v3.008-7ac88a954494.woff2` | 97,428 | 889 | 778 |
| Source Sans 3 normal | `source-sans-3-normal-v3.052-5f16566f7a40.woff2` | 170,188 | 2,478 | 1,615 |
| Source Sans 3 italic | `source-sans-3-italic-v3.052-b4959abc0569.woff2` | 137,996 | 1,998 | 1,615 |

Total four-face payload: **496,036 bytes** (approximately 484.4 KiB). A browser requests a face when content uses it; an italic face need not load on a page containing only upright text. The filenames include the first 12 characters of each full SHA-256. `manifest.json` retains the full hashes, immutable download URLs, source commits, versions, axes, named instances, metrics, features, character checks, and verified 400/500/600 instance evidence.

## Weights, coverage, and numbers

Both families supply genuine named 400, 500, and 600 instances in normal and italic styles. Independent variable instantiation confirmed distinct H outlines at all three weights in all four files. Lora's italic angle is -3 degrees; Source Sans 3's is -11 degrees. These are original italic faces, not synthesized obliques.

The original inventories are preserved; this is not a claim of universal Unicode coverage. Both families passed the recorded Latin accent, Vietnamese, Cyrillic, punctuation, date/time, number, and brand-string checks. Source Sans 3 also passed the Greek sample. Lora has no Greek sample coverage and lacks some additional currency symbols. The sampled Thai baht character is absent from both families. Normal platform glyph fallback is still required for unsupported characters, including scripts these families do not cover.

Source Sans 3 uses tabular default digits in the verified upright 400/500/600 instances: respective advance widths are 497/505/513 units, identical for all ten digits at each weight (1,000 units per em). It exposes `pnum` for proportional numerals and does not expose a separate `tnum` feature. Continue declaring `font-variant-numeric: tabular-nums` for aligned operational values; do not force `pnum` there. Source Sans 3 italic 400 has a one-unit digit-width rounding difference; operational values remain upright under the directive.

## Licenses and preservation

`Lora-OFL.txt` and `Source-Sans-3-OFL.txt` are the unedited source license files. Both fonts use SIL Open Font License 1.1. Preserve their copyright statements, reserved font names, and complete notices with distribution. Lora reserves `Lora`; Adobe reserves `Source`.

Lora compression disables all optional WOFF2 table preprocessing. Reopening the WOFF2 verifies every original table byte against the TTF, ignoring only the `head.checkSumAdjustment` container checksum and WOFF2-required `head.flags` bit 11. The entire name table and character/feature/axis data remain equal. WOFF-specific metadata is omitted. See [SIL's WOFF guidance](https://openfontlicense.org/ofl-faq/#faq-2-2) and [the WOFF2 head-flag requirement](https://www.w3.org/TR/WOFF2/#table_format). Adobe files are unmodified.

## Reproduce and verify

Use a temporary tooling environment; do not add these packages to application dependencies. From the repository root, create a tooling venv outside the product checkout and install `fonttools==4.67.0` and `brotli==1.2.0`. Then run the following with that environment's Python. It downloads the immutable original sources into a temporary directory, verifies their source hashes, applies only the documented Lora compression, and checks the resulting bundled bytes. It does not overwrite product assets.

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
        original = scratch / asset["source_filename"]
        original.write_bytes(source)
        if asset["family"] == "Lora":
            compressed = scratch / asset["filename"]
            woff2.compress(original, compressed, transform_tables=set())
            data = compressed.read_bytes()
        else:
            data = source
        assert sha256(data).hexdigest() == asset["sha256"]
        assert data == (root / asset["filename"]).read_bytes()
    for license in manifest["licenses"]:
        data = urlopen(license["source_url"]).read()
        assert sha256(data).hexdigest() == license["sha256"]
        assert data == (root / license["filename"]).read_bytes()
print("All four font files and both licenses reproduce exactly.")
```

Font-file verification does not establish actual browser rendering, offline caching, layout/reflow behavior, shell rendering, accessibility acceptance, or deployment. Those require the implementation's separate verification evidence.
