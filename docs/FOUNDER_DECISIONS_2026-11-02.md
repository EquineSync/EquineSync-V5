# Founder decisions — 2 November 2026

## FD-2026-11-02-01 — The marketing hero takes Libre Bodoni 600

**Decision owner:** Founder
**Decision status:** Confirmed; implementation directed.
**Implementation status:** `.es-hero` retargeted and the five Landing headings updated on branch `type/landing-libre-bodoni-headings`. Visual acceptance on the deployed site, native-shell verification, merge and deployment remain separate, open statuses.
**Source:** The Founder reported that the landing page "is really difficult to read in some areas like the font is very narrow like thin line narrow making it hard to read", reviewed a rendered six-option comparison of the live hero line using the self-hosted font files, and selected Libre Bodoni 600.

### Record identity and source preservation

This ID was allocated after checking the repository for existing `FD-2026-11-02-*` records; none existed. The date-scoped numbering follows the latest dated Founder record, `FD-2026-10-31-01`.

As with FD-2026-10-31-01, the selection was made conversationally against rendered options rather than delivered as a drafted directive file, so there is no `docs/founder_directives/` artifact to accession. This wrapper is the record.

### The decision

The **marketing hero role takes Libre Bodoni 600**. This covers the landing hero and the four landing section headings — every current consumer of `.es-hero`.

**Bodoni Moda remains an approved family** at 28px and above, with its scope and prohibitions from FD-2026-10-31-01 intact, but it is **assigned to no role** and has no consumer in the product. Its two woff2 faces continue to ship and remain documented in `manifest.json`. Retiring or re-deploying them is a later decision, not part of this one.

**The headline accent** keeps italic and Smoky Lilac `#B8AECF` on dark surfaces only, with the contrast restrictions unchanged. Because `.es-hero-accent` inherits its family from the headline, the accent phrase is now Libre Bodoni italic rather than Bodoni Moda italic.

### Reason

Two measurements explain the reported thinness, and only one of them is about the optical-size axis.

Nothing in the codebase sets `font-optical-sizing`, so it is at the CSS default of `auto`, and Bodoni Moda ships an `opsz` axis spanning 6–96 with a default of 11. A hero at 48–72px therefore renders at opsz 48–72, the display end of the axis, where a Bodoni's hairlines are deliberately at their thinnest. Measured as ink area against each glyph's own bounding box, Bodoni Moda 500 loses about 10% of its ink on `H` between opsz 11 and opsz 72.

The larger factor is the family itself. At the same weight 500, Bodoni Moda at opsz 72 inks **25% less than Libre Bodoni** (0.3172 against 0.4245 on `H`); the selected Libre Bodoni 600 measures 0.4340, which is the +37% in the table below. Reaching Libre Bodoni's apparent weight within Bodoni Moda needs about weight 700. Since the landing hero sets white text over photography, where thin strokes read worst, and since contrast measurement cannot detect this — a hairline can clear 4.5:1 and still be hard to read, because the deficiency is stroke width rather than luminance — the family change was chosen over a weight increase.

This narrows the brand distinction FD-2026-10-31-01 created. That decision chose Bodoni Moda specifically for hero presence, judging that Lora "reads as a well-set article rather than a brand statement". The Founder reviewed the rendered comparison with that trade-off visible and judged legibility the higher priority. Libre Bodoni was described in FD-2026-10-31-01 as "a sturdier Bodoni cut" that "carries the same voice down into the product", so the hero keeps a Bodoni voice; it loses only the separate display cut.

### Alternatives considered

Rendered and reviewed at the live hero line and section-heading sizes, white-on-navy and dark-on-white:

| Option | Ink vs current |
| --- | --- |
| Bodoni Moda 500, `font-optical-sizing: none` (pins opsz 11) | +11% |
| Bodoni Moda 500, `opsz` pinned to 14 | +8% |
| Bodoni Moda 600, optical sizing auto | +14% |
| Bodoni Moda 700, optical sizing auto | +30% |
| **Libre Bodoni 600 (selected)** | **+37%** |

The options keeping Bodoni Moda at weight 500 were rejected as too small a change to address the report. Bodoni Moda 700 was rejected as reading too bold for the face.

### Risks

Bodoni Moda's two woff2 faces (159,372 bytes) now ship with no consumer, so the net font payload added by FD-2026-10-31-01 is no longer buying anything until Bodoni Moda is either reassigned or retired. The landing hero and the product's page titles are now the same family, differing only by size and tracking, which reduces the visual separation between the marketing site and the application. `.es-hero` now sets weight 600 itself, so any `font-*` weight utility added to one of those elements would silently override the role — the five Landing elements had `font-medium` removed for exactly this reason, and `TYPOGRAPHY.md` records the constraint.

### Supersession

This decision amends **FD-2026-10-31-01** in one respect only: the family and weight assigned to the marketing hero role. Everything else in that decision is carried forward unchanged, including the Bodoni Moda 28px floor and its prohibition on operational screens, interface text and email; Libre Bodoni 600 for the wordmark, page titles, section titles and card titles; the wordmark keeping Libre Bodoni at every breakpoint; Source Sans 3 for body, interface and all operational information; the one-accent-phrase rule; and the Smoky Lilac contrast restrictions.

The active implementation contract remains [TYPOGRAPHY.md](TYPOGRAPHY.md).
