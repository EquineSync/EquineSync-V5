# EquineSync typography

The current decision is [FD-2026-10-31-01](FOUNDER_DECISIONS_2026-10-31.md), as amended for the hero role by [FD-2026-11-02-01](FOUNDER_DECISIONS_2026-11-02.md): **Libre Bodoni** for the wordmark and every display role including the marketing hero; **Bodoni Moda** remains the approved spacious-display face at 28px and above but is currently assigned to no role; **Source Sans 3** for reading, interaction and operational information, carried forward unchanged from [FD-2026-10-19-01](FOUNDER_DECISIONS_2026-10-19.md). FD-2026-10-19-01's non-font controls remain in force, and its [exact Founder directive](founder_directives/FD-2026-10-19-01_TYPOGRAPHY.md) still governs their scope and acceptance. The [brand guide](BRAND_AND_LOGO_GUIDE.md) retains palette, horse-mark and identity guidance.

**Delivery status:** This branch introduces the independent typography foundation plus the specifically released sign-in typography/responsive layout in `Login.jsx`. Bounded local checks and remaining work are recorded in the implementation handoff. Other component/page migration and independent output renderers remain open and depend on G3's exact file handovers. Existing `.font-display` consumers are not automatically approved merely because the family token changes. Actual native-shell verification, full visual acceptance and deployment are not established by this document.

## Families, weights and roles

| Role | Family / upright weight | Use |
| --- | --- | --- |
| Marketing hero | Libre Bodoni 600 | Landing hero and marketing section headings (FD-2026-11-02-01) |
| Spacious marketing display | Bodoni Moda 500 | Approved but **currently unassigned**. At least 28px, and never on operational screens, interface text or email. Set `font-optical-sizing: none` if it returns at hero sizes |
| Headline accent | Libre Bodoni italic | One phrase per headline, in Smoky Lilac `#B8AECF`. Inherits the headline's family. **Dark surfaces only** |
| Wordmark | Libre Bodoni 600 | Exact `EquineSync`; preserve capital E/S, no hyphen or transform. Libre Bodoni at every breakpoint: the wordmark is 24px on narrow screens, below Bodoni Moda's 28px floor |
| Prominent heading | Libre Bodoni 600 | Selected marketing or major page headings needing stronger hierarchy |
| Major page/section title | Libre Bodoni 600 | Major visual hierarchy, with semantic heading order preserved |
| Spacious display | Libre Bodoni 600 | Brand/editorial display within the product |
| Tagline / interface label | Source Sans 3 500 | Entire tagline, navigation, tabs, buttons, labels, short functional headings |
| Body / operational information | Source Sans 3 400 | Instructions, forms, care/task records, descriptions, tables, reports |
| Meaningful emphasis | Source Sans 3 600 | Table headers, selected states, totals and important emphasis |

Keep quantities, dates, times, doses, balances and other operational values in Source Sans 3. Use tabular numbers where columns must align. Preserve appropriate monospace stacks for code. Real italic faces support existing editorial emphasis; wordmark and tagline stay upright. Use actual font weights and faces, never synthetic bold or italic.

## Shared tokens and semantic styles

Tokens live in `frontend/src/index.css`; Tailwind's `hero`, `display` and `sans` family aliases live in `frontend/tailwind.config.js`. One reference for what the app draws, `frontend/src/lib/designReference.json`, holds the value of each, with the colours, the three looks and the font files; `designReference.test.js` fails when the app and the reference differ, so an approved change edits both.

```css
--font-hero: 'Bodoni Moda', Didot, Georgia, 'Times New Roman', serif;  /* no current consumer */
--font-display: 'Libre Bodoni', Didot, Georgia, 'Times New Roman', serif;
--font-interface: 'Source Sans 3', 'Segoe UI', Arial, sans-serif;
--font-weight-regular: 400;
--font-weight-medium: 500;
--font-weight-semibold: 600;
```

At a 16px root size, the semantic defaults are:

| Class | Family / weight | Narrow / desktop size | Role |
| --- | --- | --- | --- |
| `.es-hero` | Libre Bodoni 600 | Set by utilities | Marketing hero; `-0.01em` tracking, 1.05 line height. Size comes from the page. Do not add a `font-*` weight utility: it would override the role's 600 |
| `.es-hero-accent` | Libre Bodoni italic | Inherits | One accent phrase, Smoky Lilac. Dark surfaces only |
| `.es-wordmark` | Libre Bodoni 600 | 24px / 28px | Compact shared logo; `-0.02em` tracking, 1.2 line height |
| `.es-tagline` | Source Sans 3 500 | 14px / 14px | Compact tagline; normal spacing, 1.5 line height |
| `.es-display` | Libre Bodoni 600 | 32px / 48px | Spacious display |
| `.es-page-title` | Libre Bodoni 600 | 28px / 32px | Major page title |
| `.es-section-title` | Libre Bodoni 600 | 22px / 24px | Major content section |
| `.es-interface-heading` | Source Sans 3 500 | 18px / 18px | Small card, dialog or functional heading |
| `.es-body` | Source Sans 3 400 | 16px / 16px | Body copy and reading |
| `.es-label` | Source Sans 3 500 | 14px / 14px | Labels, navigation and controls |
| `.es-operational` | Source Sans 3 400 | Inherits context size | Operational values; tabular numerals |

Use relative units and responsive styles; do not set a fixed root font size that defeats user text preferences. Editable fields remain at least 16px. Essential instructions, care information, errors, payment values and actionable statuses remain at least 14px. Dense content is normally 14–16px with at least 1.4 line height; body copy is 16px with 1.5–1.6 line height. Secondary metadata alone may use 12–14px.

Heading tags default to the interface family; they do not automatically become serif. Assign display styling by role, preserving accessible HTML structure. For example:

```jsx
<h1 className="es-page-title">Horse Care</h1>
<h2 className="es-section-title">Care Overview</h2>
<h2 className="es-interface-heading">Confirm payment</h2>
<p className="es-body">Review the care instructions before continuing.</p>
<span className="es-operational">$125.00</span>
```

Retain the existing Title Case convention for role/profile landing headings, ordinary sentence case for descriptive text, and the approved tagline. The legacy `.font-display` alias resolves to Libre Bodoni 600 for compatibility during migration; it is not appropriate for amounts, task details, table cells or other compact interface information. Review every consumer and choose its semantic role. A bulk family replacement alone does not satisfy the directive.

## Logo and tagline

Use `frontend/src/components/Logo.jsx` for the shared application wordmark. Whenever displayed, its editable text must remain exactly **EquineSync**. Preserve the horse mark, established tone colors, contiguous wordmark, accessible name and link behavior.

The tagline is exactly **Every Horse. Every Task. In Sync.** in Source Sans 3 500. Keep all three phrases in the same treatment, upright, sentence case and normal tracking (`0em`). Do not uppercase, stretch, condense or justify it. Large placements may wrap between complete phrases. Compact layouts omit the tagline when readable placement does not fit; never reinstate the previous 8.5–9.5px treatment. Existing numeric size props cannot reduce the wordmark below 24px or tagline below 14px.

The current default shared logo uses a 14px tagline that may wrap between complete phrases. A caller still supplying a legacy numeric `wordmarkSize` below 24 activates a temporary constrained treatment: below `40rem`, the copy is hidden and the horse mark remains with its accessible EquineSync name; at wider widths the wordmark can return with the 24px minimum, subject to any containing layout constraint. This is a bounded compatibility fallback pending consumer migration, not a claim that the visible name/tagline fits every existing header. Review those callers with G3 before replacing their compact treatment.

For handed-over layouts needing a container-aware treatment, `.es-logo-frame` establishes the named `es-logo` inline-size container. At a container width of `14em` or less, the logo copy is hidden while the named horse mark remains. This supports narrow containers and enlarged text; it is not automatically applied to every logo consumer. Verify the actual placement, focus treatment and accessible name after adopting the wrapper.

For spacious brand placements, the directive allows a 48–64px desktop / 32–40px narrow wordmark and an 18–20px tagline. Inspect the actual layout before choosing a size. Those larger placements still require migration and visual evidence where consumers currently supply old overrides.

## Font assets and loading

The application owns one font-loading entry point: the `frontend/public/index.html` stylesheet link to `%PUBLIC_URL%/fonts/typography/font-faces.css`. The [bundled asset directory](../frontend/public/fonts/typography/) carries the selected font files, provenance/version hashes and license notices. The face declarations use `font-display: swap`. Ordinary web and packaged Capacitor use must not depend on third-party font requests.

Both approved families require real normal and italic faces and the 400/500/600 weights. Pin asset revisions and record SHA-256 checksums; retain the OFL notices. Font-source metadata and computed CSS are supporting evidence, not proof that the intended glyphs rendered. Verify actual loaded faces, browser font requests, supported accented names and symbols, and fallback layout under slow/failed loading. Test the product's supported offline path without inventing new offline behavior.

Declared fallbacks are Georgia / Times New Roman / serif for display and Segoe UI / Arial / sans-serif for interface text. They preserve usable reading when the bundled faces cannot load; width differences require layout checks. A fallback's appearance is not Founder acceptance of a replacement brand font.

## Migration coverage and held work

The independent edit set contains `index.css`, `public/index.html`, `tailwind.config.js`, `Logo.jsx`, bundled assets and active documentation. G3 additionally released only `frontend/src/pages/Login.jsx` for typography and necessary responsive layout in `File_Handover_01_Login_Layout.json` on 19 October 2026. Its recorded source SHA-256 is `3b86b38e0704dc49bf284a8d0f3b11cfe595db6b543f0f9f5a87371d025e92b9`, unchanged between baseline `65b550e8affae2f99d3e55cdf04797b611efa783` and functional head `d4373b717d6e3dbdb37b22524637e89cced10d4a`.

That sign-in exception covers necessary 320px/375px and 200% text/reflow layout while preserving exact wording, routes, submit/login/MFA handling, validation, return/context and permissions. Existing MFA placeholder guidance moves into wrapping, associated helper text so it remains visible when text grows. It does not transfer `ResetPassword.jsx`, `AuthContext.jsx`, `lib/api.js`, or backend auth/session/MFA/token helpers and routes. The handoff records existing return/MFA checks and bounded before/after layout evidence; final composed acceptance remains separate from this file handover.

The following remain explicit work, not completed coverage:

- Audit and migrate each `.font-display` consumer, shared heading primitive, navigation/header/search/Create component, card, dialog, control and page override after exact G3 file handover.
- Reconcile the remaining public/authentication/recovery, role, horse/care, scheduling, billing, support and Founder/admin surfaces against G3's reviewed functional baseline. Only the `Login.jsx` typography/layout exception above has been released from the initial authentication reservation. Do not replace newer functional components with old copies to change fonts.
- Inspect hardcoded fonts and inline styles, including standalone public HTML and SVG text.
- Implement and verify independent email, PDF/report, print/stall-card and spreadsheet renderers. Changing frontend CSS does not change backend output.
- Capture actual iOS and Android Capacitor shell results under `frontend/ios` and `frontend/android`. The retired `mobile/` Expo proof harness is not the shipping implementation target; see [mobile/README.md](../mobile/README.md).

For supported PDFs, embed the approved fonts and verify content/pagination. For email, define and test fallbacks in clients that ignore web fonts. Spreadsheet recipients may lack the fonts; preserve exact data/formulas and test substitute-font layout. Preserve exact wording, fields and values in every output. Do not restyle historical records or user-supplied documents. OS-owned/native system dialogs and third-party hosted controls may retain their documented system typography; record the boundary explicitly.

## Evidence and release status

Record the repository, branch, exact commit, tested build/environment, changed assets/surfaces, checks, screenshots, exceptions and release status in each implementation handoff. G3 coordinates dependent migrations and its central evidence register. This document does not mark those cases passed.

The acceptance scope includes representative landing/authentication/header/care/forms/dialogs/tables/billing/admin screens; 320px and 375px narrow layouts, tablet and desktop; 200% text resizing and 320px-equivalent reflow including applicable 400% desktop zoom; readable focus, heading semantics and field labels; actual-background contrast of at least 4.5:1 for ordinary functional text and 3:1 for qualifying large text; glyph/number checks; loading/failure/offline behavior; actual Capacitor shell renders; output-renderer samples; and relevant existing checks. Resolve defects and repeat affected verification.

Keep implementation, automated verification, rendered verification, Founder visual acceptance, merge and matched deployment distinct. Follow the existing release process. This typography decision introduces no new deployment gate, product behavior, permission, pricing, care logic or appearance mode.

## Historical supersession

[FD-2026-10-31-01](FOUNDER_DECISIONS_2026-10-31.md) replaces FD-2026-10-19-01's Lora selection, keeping its Source Sans 3 assignment. FD-2026-10-19-01 in turn replaced the active Cormorant Garamond/Benjamin and Inter/Manrope choices and the font-specific assignments of `NAV-FD-001` / `NAV-FD-005`. It also replaces conflicting uppercase/tracked tagline and section-header defaults. Frozen PIAs and accessioned prior sources remain byte-for-byte intact; their other controls remain applicable. Use the dated decision's supersession map when reconciling historical typography requirements with current controlled surfaces.
