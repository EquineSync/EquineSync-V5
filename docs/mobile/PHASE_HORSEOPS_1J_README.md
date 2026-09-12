# HorseOps-1J: mobile evidence closure (V5, 12 Sep 2026)

**Evidence Closure Only.** This phase records the six 390x844 mobile screenshots of the HorseOps
care-ledger surfaces on the current V5 build. No next feature starts in this phase, and no product
behavior changes here.

## What the evidence is

Six JPEGs, each exactly 390x844, captured on 12 September 2026 from the local V5 web build served at
a 390x844 browser viewport (Chromium through Playwright, device scale factor 1), signed in as seeded
local test accounts only (`backend/scripts/seed_local_demo_test_accounts.py`; horses created for the
run). Nothing from production or pilot data appears (`docs/PILOT_EVIDENCE_PRIVACY_PROTOCOL.md`).

| File | Signed in as | Surface |
| --- | --- | --- |
| `staff-care-ledger-mobile.jpg` | groom (staff) | `/horses/:id`, Care Ledger tab (`frontend/src/pages/CareLedgerTab.jsx`) |
| `staff-daily-check-drawer-mobile.jpg` | groom (staff) | the daily-check drawer opened from the Daily Checks chips on that tab |
| `owner-care-ledger-mobile.jpg` | horse owner | `/owner/horses/:horseId` (`frontend/src/pages/OwnerCareLedger.jsx`) |
| `owner-request-drawer-mobile.jpg` | horse owner | the "Ask the barn" request drawer on that page |
| `admin-horses-mobile.jpg` | facility admin | `/horses` directory (`frontend/src/pages/Horses.jsx`) |
| `admin-horse-drawer-mobile.jpg` | platform admin | `/admin/portal/horses`, horse card, ledger summary drawer (`frontend/src/pages/admin/AdminHorses.jsx`, summary-only) |

The files live in `docs/mobile/horseops_1j_screenshots/` (V4 kept them under `outputs/`, which V5
git-ignores). `backend/tests/test_horse_ledger_1j.py` and `test_horse_ledger_1k.py` read this
directory; `test_build_next_2_mobile_readiness.py` reads the same six files for Build-Next-2B.

## Observations recorded during the capture (not fixed here)

- On `/horses/:id` the daily-check drawer is `position: fixed` inside an ancestor that creates its own
  containing block, so after scrolling to the Daily Checks section the drawer opens at the top of the
  scrolled content rather than in the viewport. The screenshot was taken with the drawer scrolled into
  view. Ticket per `docs/PILOT_SUPPORT_RUNBOOK.md`; no change on this branch.
- In the admin portal the sidebar toggle overlaps the drawer title at 390 wide (drawer `z-40` sits
  under the navigation control). Fixed later the same day: the six admin drawers now stack at `z-50`,
  above the toggle; the screenshot here is the capture from before the fix.

## Out of scope

Native shell, push, and crash monitoring are FD-2026-09-11-02 (RF16). The Build-Next-2 matrix rows
that carry their own gates (Build-Next-4, -5, -6) are not closed by this phase.
