# Night look: plan

Planned 20 Dec 2026, at the founder's request. This is a plan,
not a build. No night colors are in the app. The approved design rule `NAV-REQ-014`
(in the approved Core Navigation Visual System section, V0.3.1,
`EquineSync_Core_Navigation_Visual_System_PIA_Section_V0_3_1_Founder_Approved.md`) still applies:
no dark choice is offered until every component, icon, chart, contrast and offline state has been checked in it.
This plan is the "later approved change package" that rule asks for. The founder answered its three questions on
20 Dec 2026 (see "Decided"); the screen set is still approved before step 3 lands.

Until it ships, Settings links to **Screens at Night** (`/settings/screens-at-night`,
`frontend/src/pages/ScreensAtNight.jsx`). That page shows how to dim and warm the screen with the phone's own
settings.

## What it is

A fourth look, **Night**, chosen like Lilac, Blue-gray and Lagoon: in Settings, under Colors, and in the choice
at first sign-in. It is for night checks and early feeds in a dark barn. Dark surfaces, light text, a dimmed lilac
accent. It is called "Night", not "Night Shift", because Night Shift is the name of Apple's warm-tint setting.

Out of scope for the first release:
- switching on its own, at sunset or with the phone's dark mode: the person chooses Night (founder, 20 Dec 2026);
- the public website and the sign-in pages, which never set a look;
- printed and downloaded files (PDFs, CSVs), which stay light.

## Why it is more than another color block

The looks work through `html[data-look]` blocks in `frontend/src/index.css` and the `LOOK_COLOURS` list in
`frontend/tailwind.config.js`. A look changes only the names in that list: backgrounds, accents and the menu. Text
inks, status colors (sage, amber, clay) and white surfaces are fixed on purpose. A Night look has to change all of
them. Counted on `main` at 569c27b45, 20 Dec 2026, with test files left out:

| What is fixed today | Where | Count |
|---|---|---|
| `bg-white` surfaces | `frontend/src` | 288 uses in 111 files: about 70 in the signed-in app, 37 in the Admin Portal (`pages/admin`), 4 on the public site |
| Other fixed whites and greys (`text-white`, `border-white`, `bg-slate-*` and so on) | `frontend/src` | 70 uses |
| Hex colors in code | `Logo.jsx`, `HorseLedgerAccessPanel.jsx`, `landing/HeroLogo.jsx`, `lib/photoPrepare.js`, `RiderHealth.jsx`, `WeightTrends.jsx`, `Reports.jsx` | 30 uses in 7 files |
| Hex colors in `index.css` outside the looks | `frontend/src/index.css` | 69 |
| Drawn charts (SVG) | `WeightTrends.jsx`, `RiderHealth.jsx` | 2 screens. `Reports`, `AdvancedReports`, `PerformanceAnalytics`, `BusinessReadinessPanel` and `admin/AdminReports` also show figures and are checked in step 3 |
| Text inks and status colors | `tailwind.config.js` (`ink`, `inkMuted`, `sage`, `amber`, `clay`) | not in `LOOK_COLOURS` |

There is a head start: `index.css` already has an unused `.dark` block (the original design's dark colors), and
the logo already comes in an on-dark version (`docs/brand/README.md`, "Colour versions").

## Proposed Night colors

Measured with WCAG contrast. Approved by the founder on 20 Dec 2026. Brand colors may be varied for this
(founder, 11 Nov 2026).

| Role | Color | Contrast |
|---|---|---|
| Page | Midnight Graphite `#232734` | — |
| Cards and panels | Slate Navy `#2E3550` | — |
| Main text | Soft frost `#E3E6EB` (a little under white, so pages glare less) | 11.9:1 on page, 9.6:1 on cards |
| Second text | Glacier Silver Blue `#BCC9D6` | 8.8:1 on page, 7.2:1 on cards |
| Accent, chosen items, links | Smoky Lilac `#B8AECF` | 7.1:1 on page, 5.7:1 on cards |
| Done (sage), lifted | `#A9C7B4` | 6.6:1 on cards |
| Needs attention (amber), lifted; fills and icons only, never text | `#D9B47E` | 6.2:1 on cards |
| Problem (clay), lifted | `#C99AA7` | 5.0:1 on cards |

Today's sage, amber and clay are too dark for night: clay is 2.3:1 on Slate Navy. Each status keeps its meaning
and its word (status labels always carry words), only its shade changes.

## Steps

Step 1 goes one feature area at a time (founder, 20 Dec 2026): only in an area where the headings sweep is
finished and no sweep pull request is open, since both change the same screen lines. One area is open at a time.
It does not wait for the new menu. Each step is its own pull request, or a few.

1. **Make every fixed color a look setting. Nothing changes on screen.**
   Add surface, ink and status names to `LOOK_COLOURS` (for example `surface`, `ink`, `inkMuted`, `sage`), with
   today's colors as the fallbacks. Replace `bg-white` and the other fixed colors with them, area by area. Move
   the 30 hex uses in code to named colors. Charts take their colors from the same names. A test fails any new
   `bg-white` or hex color in signed-in screens. Proof: every existing test and the screen-by-screen comparison
   show no visible change in Lilac, Blue-gray and Lagoon.

   The Admin Portal's last piece of this step is its own color family, the `equinesync-*` names in
   `tailwind.config.js` (1,378 uses in 49 files on 25 Dec 2026, with test files left out). One dark gray did several
   jobs, so the names are now roles, each a look setting with its own variable (`--look-adminGraphite` and so on):
   graphite is words, borders and faint tints; frost the page; slate the accent; lilac the quiet accent. `action`
   and `onAction` are buttons and their words. `dark`, `darkLift` and `onDark` (the menu, the sign-in pages and the
   shade behind a drawer) and `onLilac` stay the same in every look. `lib/adminColourRoles.test.js` refuses a name used
   for another role's job, such as a solid graphite ground or frost words, and says which role to use. Its baseline
   holds only `AdminLayout.jsx` and `AdminAssist.jsx`, which another open change holds; they move when it lands.
2. **Add the Night look, not yet offered.**
   An `html[data-look="night"]` block with the colors above, and the on-dark logo in the menu. Extend
   `lib/looks.test.js` so every Night color pair is measured (4.5:1 text, 3:1 large text, icons and controls).
   Both include the Admin Portal's roles from step 1.
   Not in `LOOKS` yet, so nobody can choose it.
3. **Check every screen in Night, then offer it.**
   Go through every signed-in screen, each dialog, menu, chart, empty state, error, and the offline and "saved on
   this device" states, on a phone and a computer. Photos keep their own colors. The Admin Portal (`pages/admin`,
   `AdminSidebar.jsx`) takes the Night look too (founder, 20 Dec 2026): it sets no look today. Step 1 moves its white
   panels and its own color family to look settings, and this step makes it read the person's look. Then add Night
   to `LOOKS`, so it appears in Settings and at first sign-in, and update Screens at Night to point to it. The
   founder approves the screen set before this step lands.

## Decided

The founder answered this plan's three questions on 20 Dec 2026:

1. The Night colors in the table above are approved.
2. The Admin Portal gets the Night look (step 3).
3. Night never turns on by itself: no switching at sunset or with the phone's dark mode. The person chooses it.
