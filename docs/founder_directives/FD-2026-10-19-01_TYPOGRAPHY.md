# EquineSync Founder Decision Update and Implementation Directive

**Subject:** Adopt Lora and Source Sans 3 as the standard EquineSync typography system  
**Decision date:** 19 October 2026  
**Decision owner:** Founder  
**Source:** The Founder typography-selection conversation and request to write the Lora / Source Sans 3 implementation directive on 19 October 2026.  
**Decision status:** Font selection confirmed; implementation directed  
**Delivery status:** Directive prepared. Product changes, verification, and deployment remain to be completed and evidenced.  
**Record identity:** Assign the next available Founder decision ID at repository intake; this document does not reserve an unverified numbered ID.

## 1. Founder Decision

I approve **Lora and Source Sans 3** as the standard font pairing for EquineSync. Implement this pairing consistently across the active V5 platform and EquineSync-controlled brand materials.

Lora provides the brand's warm, refined equestrian character. Source Sans 3 provides the everyday reading and interaction layer. The intended result is a calm, approachable, professional platform with clear separation between brand expression and operational information.

The four primary treatments are **Lora Semibold**, **Lora**, **Source Sans 3 Medium**, and **Source Sans 3 Regular**. These are treatments within **two font families**, not four separate families. Use the exact family names `Lora` and `Source Sans 3`, with the weights defined below.

This decision selects the original Lora / Source Sans 3 direction. Literata, Manrope, Montserrat, Playfair Display, and the other comparison fonts are not alternative production choices under this directive.

## 2. Approved Font Roles

| Treatment | Exact family and weight | Required use | Boundaries |
|---|---|---|---|
| **Lora Semibold** | `Lora`, **600**, upright | The **EquineSync** wordmark; selected prominent marketing and page headings | Do not use for task details, navigation, form controls, tables, financial amounts, or other dense operational content. |
| **Lora** | `Lora`, **500** for major page and section headings; **400** for spacious editorial or marketing display text | Major page titles, major content sections, and selected brand statements | Regular 400 is reserved for spacious display text, normally 32px or larger. Routine paragraphs and small component headings use Source Sans 3. |
| **Source Sans 3 Medium** | `Source Sans 3`, **500**, upright | The complete tagline; navigation, tabs, buttons, form labels, and short functional headings | Use normal spacing and readable sizes. Do not force the tagline or interface labels into widely spaced capitals. |
| **Source Sans 3 Regular** | `Source Sans 3`, **400**, upright | Body text, instructions, descriptions, care records, task details, help text, tables, and report content | Use **600** within this same family for meaningful emphasis, table headers, selected states, or important totals. This does not introduce another font family. |

Treat these weights as explicit design tokens. Use the actual supplied font weights or a verified variable font; do not simulate bold or italic styling. Retain genuine italic faces where existing editorial content requires emphasis, while keeping the wordmark and tagline upright.

## 3. Name and Tagline Guidelines

Render the brand name exactly as **EquineSync**, with capital E and S and no hyphen. Apply this to name-bearing brand assets and interface branding; preserve existing domains, technical identifiers, legal entity names, and historical asset titles where their exact spelling is required.

Render the tagline exactly as:

**Every Horse. Every Task. In Sync.**

Use Source Sans 3 Medium 500 for the entire tagline, including “In Sync.” Keep its sentence case and punctuation. Remove the existing uppercase transformation and excessive letter spacing. Do not italicize, condense, stretch, or justify the tagline to match the wordmark width.

Use normal tagline letter spacing (`0em`). Use approximately `-0.02em` for the wordmark, subject to visual kerning checks at both large and compact sizes. Keep ordinary interface text at normal spacing.

Use the full name-and-tagline treatment in spacious brand placements. In constrained headers, use the compact name treatment and omit the tagline when it cannot fit legibly. In larger placements, the tagline may wrap between complete phrases. Do not shrink it into the former 8.5–9.5px treatment.

Preserve the approved horse mark, palette, and logo hierarchy. Produce any updated wordmark artwork from the approved font files and keep an editable source. Provide an accessible name for image or SVG logo treatments.

## 4. Size, Hierarchy, and Readability

The following are implementation defaults expressed as CSS-pixel equivalents at a 16px root size. Implement with relative units and responsive tokens so browser text preferences and zoom continue to work.

| Element | Treatment | Default size | Line height |
|---|---|---|---|
| Large brand wordmark | Lora 600 | 48–64px desktop; 32–40px narrow screens | 1.2 |
| Header/sidebar wordmark | Lora 600 | 28px desktop; 24px compact | 1.2 |
| Tagline | Source Sans 3 500 | 18–20px large placement; 14px compact | 1.5 |
| Major page title | Lora 500; 600 where stronger hierarchy is needed | 32px desktop; 28px narrow screens | 1.25–1.35 |
| Major section heading | Lora 500 | 24px desktop; 22px narrow screens | 1.3–1.4 |
| Small card/dialog/functional heading | Source Sans 3 500 or 600 | 16–20px | 1.4 |
| Body copy and editable fields | Source Sans 3 400 | 16px | 1.5–1.6 |
| Navigation, labels, buttons | Source Sans 3 500 | 14–16px; editable controls remain 16px | 1.4–1.5 |
| Dense table/task text | Source Sans 3 400; 500/600 for emphasis | 14–16px | At least 1.4 |
| Secondary metadata | Source Sans 3 400 | 12–14px | At least 1.4 |

Essential instructions, care information, errors, payment values, and actionable statuses must not be reduced below 14px. Secondary sizing is not a way to hide important information.

Keep quantities, dates, times, doses, balances, and other operational values in Source Sans 3. Use tabular numerals where values need to align. Retain the existing Title Case convention for role/profile landing headings; preserve ordinary sentence case for descriptive text and the approved tagline.

Assign visual typography by component role, not solely by HTML heading level. Preserve semantic heading order for accessibility. A small dialog heading or critical alert must remain a clear interface heading even when it is marked up as an `h2` or `h3`.

## 5. Implementation Scope and Method

Apply the system to public pages, authentication and recovery screens, onboarding, signed-in role experiences, horse and care workflows, scheduling, billing, reports, support, and the Founder/admin surfaces. Preserve their existing functional hierarchy and approved surface-specific palettes.

Apply the same system to the shared V5 frontend used by the web application and the Capacitor iOS/Android shells. The retired Expo proof harness is not the product implementation target. Verify the fonts within the actual shells; a successful desktop preview alone does not prove mobile rendering.

OS-owned dialogs, native system controls, and third-party hosted surfaces may retain their system typography. Record those boundaries explicitly rather than attempting to override rendering EquineSync does not control.

Update EquineSync-controlled email, PDF/report, and printable templates where those renderers support the fonts. Embed fonts in generated PDFs when supported. For email clients that ignore web fonts, define and verify serif and sans-serif fallbacks. Preserve exact document wording, values, and fields; do not reissue historical records or modify user-supplied documents merely to restyle them.

Include spreadsheet exports and generated graphics such as stall cards in the inventory. Use the approved font roles in editable export templates, retain spreadsheet data and formulas, and verify pagination in print/PDF outputs. Spreadsheet recipients may not have these fonts installed; document that limitation and test substitute-font layout. Updating frontend CSS alone does not update independent backend renderers.

Engineering must:

1. **Create shared typography tokens.** Use `Lora` for brand/display roles and `Source Sans 3` for interface/body roles. Provide explicit 400, 500, and 600 weight tokens and semantic component styles. Keep code/technical snippets in an appropriate monospace stack where already required.
2. **Bundle and self-host verified font assets.** Source Lora from the official Google Fonts distribution and Source Sans 3 from Google Fonts or Adobe's official project. Pin the selected versions, retain license notices, and include the required glyph coverage and genuine italic faces. Bundle assets with the app so typography does not depend on a third-party font request during ordinary use.
3. **Consolidate font loading.** Replace the duplicate remote font loading in the HTML and stylesheet with one maintained loading strategy. Use `font-display: swap` for web fonts and compatible fallback metrics/layouts. Test loading and fallback behavior; do not assume the declared CSS family proves that the intended font rendered.
4. **Migrate shared components and overrides.** Update the logo, tagline, navigation, headings, controls, and body tokens. Audit hardcoded fonts, inline styles, SVG text, authentication screens, admin components, and template renderers. Review every current `.font-display` use so financial totals and dense operational information move to Source Sans 3.
5. **Replace the blanket serif heading rule.** The current global `h1`–`h4` styling must not force Lora onto all interface headings. Introduce semantic display and interface heading roles while preserving correct HTML structure.
6. **Update active brand documentation and examples.** Reconcile the brand guide, design tokens, shared-component examples, and current logo assets with this decision. Record implementation coverage and any renderer-specific fallbacks.

Use existing review and release workflows. This directive concerns typography and necessary layout adjustments; it does not change product behavior, permissions, pricing, care logic, or release authority.

## 6. Supersession and Decision Records

For the scope above, this decision supersedes prior font-family assignments and conflicting typography treatments, including:

- Cormorant Garamond/Benjamin display and Inter/Manrope interface options in the active brand guide.
- The font-role assignments in historical `NAV-FD-001` and `NAV-FD-005`, including Bright Demo, Bodoni Moda, Lora as routine body text, and Inter as the preferred web interface face.
- Uppercase, widely tracked section-header or tagline defaults where they conflict with this directive.

Preserve all other applicable identity, accessibility, and product controls. Keep accessioned or frozen historical source documents intact. Record supersession in the new dated Founder decision and active guidance, with cross-references to the preserved historical sources.

At intake, file the decision and directive using the existing V5 conventions, update the Founder directive queue and relevant delivery tracker, and link the implementation work. Record font selection, implementation, verification, and deployment as separate statuses. A filed decision or merged change is not, by itself, evidence of deployed typography.

## 7. Acceptance and Required Handoff

Completion requires the following evidence:

- The exact name and tagline render correctly, with Lora 600 and Source Sans 3 500 respectively, using the intended loaded font files.
- The four primary treatments and allowed supporting weights match their assigned roles. No unapproved comparison font or unintended legacy font remains on an in-scope, controlled surface.
- Representative landing, authentication, sidebar/header, horse/care, form/dialog, data table, billing, and admin screens have before/after evidence. Include actual iOS/Android shell rendering and supported appearance modes; this directive does not create a new dark-mode feature.
- Narrow layouts at 320 and 375 CSS pixels, plus tablet and desktop layouts, have no clipped labels, obscured values, overlapping controls, or accidental page-level horizontal scrolling. Legitimately two-dimensional tables may retain their intended scroll behavior.
- Text resizing to 200% preserves content and functionality. Reflow is checked at a width equivalent to 320 CSS pixels, including the applicable 400% desktop zoom scenario. Keyboard focus, semantic headings, text selection, and form readability remain intact.
- Normal functional text meets at least 4.5:1 contrast; qualifying large text meets at least 3:1. Check text against its actual background. These typography checks do not constitute a full accessibility audit.
- Font loading, slow/failed loading, supported offline behavior, accented names, currency symbols, dates, times, and aligned numbers are checked. New PDF/email template samples retain their exact content and use the intended fonts or documented fallbacks.
- The relevant existing lint/build/component and integration checks pass. Add focused tests only where needed to protect changed behavior or layout. Resolve defects and repeat affected checks.

The implementation handoff must identify the repository, branch, exact commit, tested build/environment, changed surfaces and assets, verification results, screenshots, remaining exceptions, and release status. Record Founder visual acceptance when obtained; do not infer it from the earlier font previews. Follow the existing release process rather than inventing a separate typography release gate.

## 8. Implementation Starting Points

The following were inspected read-only in `/Users/rianray/EquineSync-V5`, branch `main`, commit `7bbcf8bac5a0914dd521a1d46f39b7a5984f602a`. Revalidate the implementation checkout before editing. Paths below are repository-relative technical references, not a claim of live deployment.

- `frontend/src/index.css`: current font import, body family, and global heading treatment.
- `frontend/public/index.html`: duplicate remote font links.
- `frontend/tailwind.config.js`: display and sans family tokens.
- `frontend/src/components/Logo.jsx`: wordmark spelling, font treatment, tagline case, spacing, and sizing.
- `frontend/src/pages/Landing.jsx`, shared navigation, authentication/recovery pages, and existing `.font-display` consumers: component-level overrides and responsive usage.
- `docs/BRAND_AND_LOGO_GUIDE.md`, active design tokens, and `docs/FOUNDER_DIRECTIVE_QUEUE.md`: active guidance and intake records.
- `mobile/README.md`: the documented distinction between the shipping Capacitor frontend and retired Expo proof harness.

## Technical References

- [Lora — official Google Fonts metadata and supported weights](https://github.com/google/fonts/blob/main/ofl/lora/METADATA.pb)
- [Source Sans 3 — Adobe's official font project](https://github.com/adobe-fonts/source-sans)
- [Source Sans 3 — official variable-font CSS](https://github.com/adobe-fonts/source-sans/blob/release/source-sans-3VF.css)
- [MDN — font-display behavior](https://developer.mozilla.org/en-US/docs/Web/CSS/Reference/At-rules/@font-face/font-display)
- [W3C — text resizing](https://www.w3.org/WAI/WCAG22/Understanding/resize-text.html), [reflow](https://www.w3.org/WAI/WCAG22/Understanding/reflow.html), and [minimum contrast](https://www.w3.org/WAI/WCAG22/Understanding/contrast-minimum.html)

The font roles, size defaults, and implementation scope above are the EquineSync decision and directive. The linked technical references support implementation details and verification criteria; they do not establish that implementation has occurred.
