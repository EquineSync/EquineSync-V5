> V5 operating reference, re-verified against the V5 source on 8 Sep 2026. The V4 archive remains the record of the original phase evidence; this file carries only what the current proofs and contract tests read.

# RF8: Staff workforce model plan

## Stable identity

Staff are users with stable ids. Staff directory reads, normalization, self-service, and
payroll stay id-based (`routes/backlog.py`, `routes/operations.py`); forms submit
`staff_user_id`, never a display name.

## Staff Tasks vs Task Engine

Task Engine is canonical for daily work (see `docs/RF6_CANONICAL_SYSTEMS_CONSOLIDATION.md`).
The legacy Staff Tasks surface is a **migration/hide/admin-readiness** decision that stays
deferred: migrate its open rows into engine occurrences, hide the surface for new barns, and
give admins a readiness view before the switch. Nothing in RF8 changes Staff Tasks behaviour.

## Legacy staff-row backfill

**Legacy rows with only staff display names** (no `staff_user_id`) exist in older barns. The
**legacy staff-row backfill** that resolves them to stable ids is deferred to a reviewed data
fix; until then those rows are shown as legacy and excluded from id-based self-service and
payroll. The Admin Command Center (Flight Plan G2) carries the data-quality panel that flags
them.

## Deferred rows in the proof

- `staff_tasks_task_engine_decision_deferred`
- `legacy_staff_rows_backfill_deferred`
