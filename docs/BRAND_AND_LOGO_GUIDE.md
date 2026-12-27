# BRAND_AND_LOGO_GUIDE.md
# EquineSync Brand & Logo Usage Guide

> **This is the active guide for EquineSync's visual identity** (palette, typography, logo), implementing the applicable Founder decisions. Typography follows [FD-2026-10-19-01](FOUNDER_DECISIONS_2026-10-19.md); shared tokens, component examples and delivery boundaries are in [TYPOGRAPHY.md](TYPOGRAPHY.md). This guide describes approved direction, not proof of deployed coverage.
>
> Product naming lock: the product brand is **EquineSync**. Always display it as one word with a capital **E** and capital **S**, with no space or hyphen, including logos, app names, notifications and exported copy. Do not apply uppercase/lowercase text transforms to the brand. Hyphens remain only within literal web and email addresses, such as `equine-sync.com` and `support@equine-sync.com`; they are not an alternate display-name style. Preserve historical asset filenames for traceability, but do not use their spelling as displayed branding. Founder clarification: 2026-10-16.

## Naming regression protection

Use the shared `frontend/src/components/Logo.jsx` for application wordmarks. Its text remains contiguous even when the two parts use different colors, and its explicit case reset prevents an ancestor's text transform from changing the name. The tagline is exactly **Every Horse. Every Task. In Sync.**, in sentence case with its punctuation preserved; uppercase transformation and wide tracking are superseded. Write other product-name copy exactly as **EquineSync**, including accessibility labels, notification subjects, email text, exports and app display metadata.

The existing required **Frontend build** CI check runs these protections before building the application:

- `python scripts/check_brand_spelling.py --root .` recursively checks supported active frontend and backend source, template text and app display metadata. New files under those source roots are included automatically; the check is not limited to today's screen inventory.
- `python -m unittest discover -s scripts/tests -p 'test_brand_spelling.py'` verifies that invalid spellings and new nested-file regressions fail while valid addresses and non-display identifiers remain usable.
- From `frontend`, `CI=true npm test -- --watchAll=false --ci --runInBand --runTestsByPath src/components/Logo.test.jsx` checks exact rendered DOM text, accessible labels, logo variants and the capitalization reset.

Install frontend dependencies first with `npm ci --legacy-peer-deps`; the source guard uses the existing locked JavaScript parser. It fails on parse errors rather than silently dropping supported source. Machine identifiers, resource references and literal addresses are distinguished from display copy; do not add a whole-file spelling waiver to accommodate a new screen. Any necessary parser exception must remain narrow and include a test showing that nearby misspelled display copy still fails.

These checks cover source literals and the shared logo's DOM/style contract. Dynamic or user-supplied text, third-party provider settings, text embedded in images and arbitrary stylesheet effects still need review at their source and appropriate rendered verification. Before releasing a branding change, inspect the affected desktop/mobile surfaces and email/export output where applicable. Preserve the same protections on `main` and `release/production` so subsequent features cannot reintroduce an older wordmark.

## Brand Identity Overview
**Positioning:** EquineSync is a refined operational platform for modern equestrian care. The brand should communicate operational clarity, calm authority, precision, sophistication, trust, and elevated equestrian culture.

Visual language combines: elite stable aesthetics, refined modern SaaS design, understated luxury, intelligent organization.

**Core Brand Personality** — Quietly powerful · Beautiful but functional · Minimal yet warm · Intelligent without complexity · Premium without arrogance.

## Approved Brand Color System

### Primary Foundation
| Name | Hex | Usage | Emotional purpose |
|---|---|---|---|
| Midnight Graphite | `#232734` | Sidebar bg, hero, navigation, dark UI, footer | Grounding, sophistication, trust |
| Slate Navy | `#2E3550` | Interactive panels, active nav, buttons, dashboard cards, analytics | — |
| Frost White | `#F7F8FA` | App background, forms, light sections, workspace canvas | — |
| Platinum Mist | `#E3E6EB` | Dividers, cards, secondary surfaces, borders, table bg | — |

### Accent System
| Name | Hex | Usage |
|---|---|---|
| Smoky Lilac | `#B8AECF` | Primary accent: buttons, highlights, key metrics, notifications, premium touch-points |
| Frosted Lavender Gray | `#D8D2E3` | Soft hover, background fills, secondary accents, empty states |
| Ice Blue | `#DCEAF4` | Informational UI, charts, operational indicators, data viz |
| Glacier Silver Blue | `#BCC9D6` | Secondary chart elements, inactive states, supporting data |

### Typography Colors
| Name | Hex | Usage |
|---|---|---|
| Rich Charcoal | `#1E2128` | Primary body text, headings, important labels |
| Muted Slate | `#667085` | Supporting text, descriptions, metadata, secondary labels |
| Soft Disabled | `#98A2B3` | Disabled states, placeholders, inactive labels |

### Status Colors
| Name | Hex | Usage |
|---|---|---|
| Success | `#7FA98B` | Muted sage — completed tasks, confirmations, wellness. Status labels use their own palette below |
| Warning | `#D7B67A` | Warm warning state — attention-needed, upcoming care, moderate alerts. Status labels use their own palette below |
| Critical | `#B46A6A` | Muted oxblood — serious states and health warnings. Status labels use their own palette below |

### Status Labels (the jewel ladder)
Approved by the founder on 7 Nov 2026 as a status palette outside the colours above. Every label is a tinted pill in its own deep ink, and only urgency adds weight: what a person must act on now is the one solid label, and what needs attention soon has a plum edge. The words always carry the meaning; the icon and dots only support them. Only the urgent label has an icon, because the other tones are used for different meanings on different screens.

| Tone | Fill | Words | Mark | Use |
|---|---|---|---|---|
| Urgent | `#9E2B3A` (solid) | `#FFFFFF` | Warning triangle | Someone must act now: overdue, missed, vet called |
| Warning | `#F1ECF8`, edge `#6B4FA0` | `#4A2C82` | Dot | Needs attention: pending, in review, low stock, a behaviour note |
| Critical | `#FADDE0` | `#8E2233` | Dot | Serious or negative without the urgent fill: expired, declined, stall rest |
| Success | `#DDF2E7` | `#17603F` | Dot | Done, current or switched on |
| Info | `#E1E9FB` | `#274690` | Dot | Planned or informational |
| Brass | `#E2E5F0` | `#2E3550` | Dot | Navy category label |
| Saddle | `#ECE4F9` | `#5B3A9E` | Dot | Lilac category label, such as lessons |
| Neutral | `#ECEEF2` | `#4F5664` | Dot | Draft, inactive or unknown |

- The warning tone was amber until 11 Nov 2026, when the founder replaced it with a plum edge so no status label is yellow.
- Words on every fill read at 6.3:1 or better. The urgent fill and the warning edge each reach 3:1 or better against a card, the tinted panel and Frost White.
- On a navy panel marked `surface="dark"`, the urgent label gets a 1px Frost White ring. Over a photo marked `surface="photo"`, every label gets that ring.

### Extended Palette
Approved by the founder on 15 Nov 2026: four families beside the core palette, each with a pale surface, a mid-tone for charts and lines on dark, and a deep shade for text on light, all measured. Eucalyptus stays out of app status (green means done there), and Pearl has no deep shade (it would read brown).
| Name | Hex | Usage |
|---|---|---|
| Ice Mist | `#EEF4F9` | Ice: Cool light surface for cards, panels and hero areas; Deep Ice text on it in brand material (app text keeps the app text colours) |
| Ice Steel | `#8EADC2` | Ice: Mid-tone for charts, borders and lines on dark surfaces. Not for text on light (2.35:1 on white) |
| Deep Ice | `#3A6788` | Ice: Lines and text on light in brand and marketing material: logo circuit lines, "Sync", headings (6.04:1 on white). App text keeps the app text colours |
| Midnight Ice | `#233C4D` | Ice: Blue-leaning dark surface for hero sections, banners and dark logo backgrounds |
| Lagoon Mist | `#E9F6F7` | Lagoon: Light teal surface; Deep Lagoon text on it in brand material (app text keeps the app text colours) |
| Lagoon | `#73B2B4` | Lagoon: Teal mid-tone for charts and lines on Graphite or Navy. Not for text on light (2.39:1 on white) |
| Deep Lagoon | `#3A6B6C` | Lagoon: Teal for lines and text on light in brand and marketing material (6.00:1 on white), and a dark teal background for pale logos. App text keeps the app text colours |
| Eucalyptus Mist | `#EAF5F0` | Eucalyptus: Light green surface; Deep Eucalyptus text on it in brand material (app text keeps the app text colours). Marketing and illustration: in the app, green means done |
| Deep Eucalyptus | `#446B59` | Eucalyptus: Green for lines and text on light in brand and marketing material (6.01:1 on white), and a dark green background for pale logos. Not for app status or app text |
| Pearl | `#F6F3F1` | Pearl: Warm light surface, a softer alternative to Frost White |
| Stone | `#AEA6A0` | Pearl: Warm mid-tone for dividers and borders. Not for text (2.39:1 on white) |

### Gradient System
- **Sidebar:** `#232734 → #2E3550` — sidebar bg, hero panels, premium cards
- **Frost:** `#F7F8FA → #ECEFF4` — dashboard surfaces, cards, modals
- **Lilac Atmosphere:** `#D8D2E3 → #E8E3EF` — premium highlights, onboarding, empty states
- **Ice Atmosphere:** `#DCEAF4 → #EEF4F9` — light hero areas, onboarding, cool empty states
- **Midnight Ice:** `#232734 → #233C4D` — a cooler alternative to Sidebar for heroes and banners

## Typography System

**Bodoni Moda + Libre Bodoni + Source Sans 3** are the three approved families (FD-2026-10-31-01, amended for the hero role by FD-2026-11-02-01). The primary treatments are Libre Bodoni Semibold, Source Sans 3 Medium and Source Sans 3 Regular. Bodoni Moda Medium remains approved but is currently assigned to no treatment.

| Treatment | Exact family / weight | Role |
| --- | --- | --- |
| Libre Bodoni Semibold | `Libre Bodoni` 600 | Marketing hero headlines, the EquineSync wordmark, prominent headings, major page/section titles and spacious display within the product |
| Libre Bodoni Italic | `Libre Bodoni` 600, italic | One accent phrase per headline, in Smoky Lilac `#B8AECF`. Dark surfaces only |
| Bodoni Moda Medium | `Bodoni Moda` 500, upright | Approved, **currently assigned to no treatment** (FD-2026-11-02-01). If reinstated: spacious marketing display at 28px or more, never on the wordmark, operational screens, interface text or email |
| Source Sans 3 Medium | `Source Sans 3` 500, upright | Entire tagline, navigation, tabs, buttons, labels and short functional headings |
| Source Sans 3 Regular | `Source Sans 3` 400; 600 for meaningful emphasis | Body copy, instructions, care/task records, forms, tables, reports and operational values |

Use genuine supplied weights and italic faces where editorial emphasis requires them. Keep the wordmark and tagline upright. Routine paragraphs, compact component headings, financial amounts, dates, times, doses and other operational information use Source Sans 3. Apply semantic display/interface styles by role while preserving correct HTML heading order; do not force serif text onto every `h1`–`h4`.

Default sizes at a 16px root: major page titles 28px narrow / 32px desktop; major section titles 22px / 24px; functional headings 16–20px; body and editable fields 16px; navigation/labels 14–16px; dense operational text 14–16px. Essential instructions, care information, errors, payment values and actionable statuses must remain at least 14px. Use relative units and accessible line heights, with the full token/default table in [TYPOGRAPHY.md](TYPOGRAPHY.md). Keep role/profile landing headings in Title Case and descriptive text in ordinary sentence case.

This decision supersedes Cormorant Garamond/Benjamin and Inter/Manrope options, conflicting uppercase/tracked headings, and historical `NAV-FD-001` / `NAV-FD-005` font assignments. The [dated decision](FOUNDER_DECISIONS_2026-10-19.md) maps supersession to preserved historical sources. Frozen PIAs remain unchanged. The first implementation stage covers the shared foundation; consumer migration, supported output renderers, actual Capacitor checks and full visual acceptance remain open until evidenced.

## Logo Usage System
- **Primary Logo:** Horse icon + "EquineSync" wordmark + tagline "Every Horse. Every Task. In Sync." — website hero, splash, investor/print/pitch/marketing.
- **Secondary Logo (Horizontal Compact Lockup):** dashboard nav, mobile headers, footer, small-width interfaces.
- **Icon Mark (horse symbol only):** app icon, favicon, notifications, watermarks, social, mobile launch screen. → `assets/brand/equinesync-icon.png`

The wordmark uses **Libre Bodoni 600**, approximately `-0.02em` tracking and 1.2 line height. Compact wordmarks are 24px narrow / 28px desktop. Spacious placements use 32–40px narrow / 48–64px desktop, subject to visual kerning/layout checks. The tagline uses **Source Sans 3 500**, normal tracking (`0em`) and 1.5 line height: at least 14px compact, 18–20px in spacious placements. Keep all three phrases in the same treatment. Never uppercase, italicize, stretch, condense or justify it to the wordmark width.

In constrained headers, omit the tagline when it cannot fit legibly. Larger placements may wrap between complete phrases. Do not restore the former 8.5–9.5px tagline. Preserve the approved horse mark, tone colors and logo hierarchy; image/SVG logo treatments need an accessible name and editable source for updated wordmark artwork.

### Placement Rules
- **Website desktop nav:** upper-left, min 32px left padding where width permits; allow enough height for the readable lockup and focus treatment. Use the compact name without tagline when header space is constrained.
- **Dashboard sidebar:** top-left within sidebar.
- **Mobile:** top-center or top-left; compact or icon-only mark.
- **Loading screen:** centered icon mark over Midnight Graphite bg with subtle Slate Navy gradient; optional soft pulse through circuit lines.

## Interface Design Direction
**Dashboard style:** airy, premium, calm, intelligently organized. Avoid cluttered layouts, loud colors, heavy shadows, gradient overuse.

**Card design**
```css
border-radius: 18px;
background: #FFFFFF;
border: 1px solid #E3E6EB;
box-shadow: 0 2px 12px rgba(35,39,52,0.04);
```

**Button system**
- Primary: Slate Navy bg, Frost White text, hover = slight elevation + deepened navy.
- Secondary: white bg, Platinum Mist border, Slate Navy text.
- Accent: Smoky Lilac bg, Midnight Graphite text — use sparingly for premium actions, onboarding, highlighted workflows.

**Navigation**
- Sidebar background: light, in the colours each person picks (`docs/brand/README.md`, "Colours in the app").
- Active item: Smoky Lilac glow, subtle transparency, rounded pill background.

**Motion:** smooth, subtle, elegant; fade transitions, soft hover lifts, gentle panel slides. Avoid bouncing, flashy motion, gaming-style interactions.

## Photography & Imagery Direction
Preferred: cinematic equestrian photography, modern stable architecture, soft luxury, natural movement, emotional connection.
Visual-style prompt keywords: *quiet luxury equestrian, editorial SaaS, modern horse care, calm operational design, premium stable management, soft atmospheric gradients, refined dashboards, high-end equestrian branding.*

## Legacy Language Guardrails
- Avoid visible brand language or design-token naming that implies brass, saddle leather, jet black, rustic western styling, or traditional brown/gold equestrian luxury.
- Keep `#D7B67A` only as a semantic warning color. It should be named `status-warning` or equivalent in product code, not brass.
- Existing legacy class aliases may remain temporarily for compatibility, but new implementation should use semantic EquineSync tokens.

## Canonical CSS Variables
```css
:root {
  --es-graphite: #232734;
  --es-navy:     #2E3550;
  --es-white:    #F7F8FA;
  --es-mist:     #E3E6EB;
  --es-lilac:    #B8AECF;
  --es-lavender: #D8D2E3;
  --es-ice:      #DCEAF4;
  --es-silver:   #BCC9D6;
  --es-text:     #1E2128;
  --es-muted:    #667085;
  --es-disabled: #98A2B3;
  --es-success:  #7FA98B;
  --es-warning:  #D7B67A;
  --es-critical: #B46A6A;
}
```

## Brand Asset Folder Structure (target)
```
/assets/brand/
  logos/   primary-logo.svg · compact-logo.svg · icon-only.svg
  colors/  brand-colors.json
  icons/   app-icon.png · favicon.ico
  backgrounds/ sidebar-gradient.png · hero-gradient.png
```
> Currently available in-repo: `docs/assets/brand/equinesync-icon.png` (horse icon mark, PNG 798×568). Other assets to be added as provided.

> Logo files in every colour version: `frontend/public/brand/` (served at `/brand/`). Which file goes where, minimum sizes, clear space and measured contrast: [`docs/brand/README.md`](brand/README.md).
>
> Colour tokens: [`docs/brand/brand-colors.json`](brand/brand-colors.json). Gradient backgrounds, social profile pictures and banners, the email signature and a one-page logo usage sheet: `docs/brand/kit/`, described under "Brand kit" in the README.

## Product Experience Goal
The application should ultimately feel like: *"The operating system for horse care which turns the chaos of horse care into calm."* Users should immediately perceive trust, organization, sophistication, emotional calm, and operational mastery. The brand succeeds when users feel: *"This stable is run exceptionally well, and EquineSync makes it possible."*
