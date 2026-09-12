# HorseOps-1K: Release Readiness & Privacy Hardening (V5, 12 Sep 2026)

This is not a feature phase. HorseOps-1K is evidence, documentation, and test hardening only: it
pins the release package shape of the HorseOps care ledger and its highest-risk privacy boundaries
without adding runtime behavior. No Phase 16 work starts in this phase.

## What 1K pins

- The release-readiness matrix, `docs/mobile/horseops_1k_release_readiness_matrix.md`, covers every
  locked phase HorseOps-1A through HorseOps-1J and names the boundary each one holds.
- The six HorseOps-1J mobile screenshots in `docs/mobile/horseops_1j_screenshots/` are still present
  and still 390x844 JPEGs (`PHASE_HORSEOPS_1J_README.md`).
- The owner surface (`frontend/src/pages/OwnerCareLedger.jsx`) never names private ledger internals.
- The platform admin horse surface (`backend/routes/admin_portal/horses.py`,
  `frontend/src/pages/admin/AdminHorses.jsx`) stays summary-only.

## Private boundary: what never crosses to owners or the platform admin

The owner projection and the admin ledger summary must not carry any of: staff notes, the
raw daily-check payload, alert triggers, `source_check_id`, audit diffs, auth tokens, passwords,
or Stripe IDs. Owners see status and curated summaries; the platform admin sees counts and the
visibility policy state. `backend/tests/test_horse_ledger_1k.py` reads this file and the source.

## Explicitly out of scope

New HorseOps product behavior, new endpoints, new fields on the owner projection, schema changes,
and any Phase 16 item. Where a screenshot exposed a layout finding it is recorded in the 1J README as
a ticket, not fixed here.
