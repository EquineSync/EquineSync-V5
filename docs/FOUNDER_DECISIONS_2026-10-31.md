# Founder decisions — 31 October 2026

## FD-2026-10-31-01 — Bodoni Moda, Libre Bodoni and Source Sans 3 platform typography

**Decision owner:** Founder
**Decision status:** Font selection confirmed; implementation directed.
**Implementation status:** Typography foundation implemented on branch `type/bodoni-duo-source-sans` (font assets, `font-faces.css`, `manifest.json`, `--font-hero` / `--font-display` tokens, `.es-hero`, `.es-hero-accent`, Landing hero and section headings, and the `font-display font-light` sweep). Component migration beyond those surfaces, visual acceptance, native-shell verification, merge and deployment remain separate, open statuses.
**Source:** The Founder typography-selection conversation of 29–31 October 2026, conducted against live mock-ups of the EquineSync landing hero, barn-manager home and mobile horse passport. The Founder reviewed six rounds of candidate pairings and selected this one.

### Record identity and source preservation

This ID was allocated after checking the repository for existing `FD-2026-10-31-*` records; none existed. The date-scoped numbering follows the latest dated Founder record, `FD-2026-10-19-01`.

**No accessioned directive document exists for this decision.** Unlike FD-2026-10-19-01, the Founder's selection was made conversationally and confirmed in writing rather than delivered as a drafted directive file. There is therefore no `docs/founder_directives/` artifact, no original filename, byte count or SHA-256 to preserve. This wrapper is the record. If the Founder later issues a written directive for this decision, it should be accessioned in the normal way and referenced from here.

### The decision

The approved platform typography is **Bodoni Moda + Libre Bodoni + Source Sans 3**.

- **Bodoni Moda** — spacious marketing display only, normally 28px and above. Medium 500 for hero headlines. Its high-contrast hairlines thin out below that size and it must not be used for operational screens, interface text or email. **This floor admits no exceptions, including the wordmark**, which renders at 24px on narrow screens and therefore takes Libre Bodoni.
- **Libre Bodoni** — all other display roles: the wordmark, page titles, section titles and card titles. Semibold 600. A sturdier Bodoni cut chosen specifically because it holds its weight at 17–32px, where Bodoni Moda does not. The wordmark keeps Libre Bodoni at every breakpoint rather than switching family at 28px, so the brand mark never changes shape between a phone and a desktop.
- **Source Sans 3** — unchanged from FD-2026-10-19-01. Body, interface, labels, navigation, buttons, and all operational information: quantities, dates, times, doses and balances.

**Headline accent.** One accent phrase per headline, maximum. The phrase takes italic and Smoky Lilac `#B8AECF` together, via `.es-hero-accent`. **Dark surfaces only:** lilac text measures 7.08:1 on Midnight Graphite and 5.74:1 on Slate Navy, both clearing WCAG AA, but only 1.98:1 on Frost White, which fails. On light surfaces use Slate `#2E3550` italic or no accent. Lilac remains available on light surfaces as a background fill or border at low opacity.

### Reason

Lora is a moderate-contrast serif drawn for body text. At hero sizes it reads as a well-set article rather than a brand statement, which is the specific gap the Founder identified on the website. Bodoni Moda supplies that presence; Libre Bodoni carries the same voice down into the product, where Lora's predecessor, Cormorant Garamond, had failed by going hairline-thin. Source Sans 3 was deliberately retained: V5 is 213 pages and 629 components of dense operational data, Source Sans 3 is built for exactly that, and the display face is isolated behind a single token while the interface face is on every screen in the product.

### Alternatives considered

Newsreader, Frank Ruhl Libre, Eczar, Spectral, Literata and Faustina, each paired with Source Sans 3; Libre Bodoni alone as a two-family option preserving the existing font budget; and earlier rounds pairing Bodoni with Nunito, Hanken Grotesk, Figtree and Schibsted Grotesk. Engraved Roman capital faces (Cinzel, Castoro Titling, Marcellus, Forum) were reviewed and rejected because all-caps headlines read too slowly. The comparison fonts are not alternative production selections.

### Risks

Three families instead of two, adding roughly 247 KB of woff2 against 185 KB removed with Lora, a net increase of about 62 KB. Bodoni Moda is fragile below 28px and is scoped away from operational screens and email by rule rather than by enforcement. Smoky Lilac text fails contrast on light backgrounds and is restricted accordingly. The FD-2026-10-19-01 component migration was still largely unstarted when this decision was taken, so most screens move directly from the pre-Lora state to this one.

### Supersession

For active, controlled typography within its scope, this decision supersedes **FD-2026-10-19-01** (Lora and Source Sans 3 platform typography) in its font-family selection and the font-specific assignments that follow from it. FD-2026-10-19-01's non-font controls remain applicable: exact brand spelling, sentence-case tagline punctuation, the approved horse mark, palettes, functional behavior, semantic heading order, the prohibition on synthetic bold and italic, and the treatment of OS-owned and third-party controls. Its retention of Source Sans 3 for reading, interaction and operational information is carried forward unchanged, not replaced.

The active implementation contract remains [TYPOGRAPHY.md](TYPOGRAPHY.md).
