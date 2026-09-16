> V5 operating reference, re-verified against the V5 source on 8 Sep 2026. The V4 archive remains the record of the original phase evidence; this file carries only what the current proofs and contract tests read.

# RF6: Canonical systems consolidation

Where two surfaces described the same thing, one is canonical and the other migrates or
hides. The decisions below are the ones the RF7 and RF8 proofs read.

| Concern | Canonical system | Non-canonical surface | Disposition |
| --- | --- | --- | --- |
| Owner-facing updates | **Owner Updates is canonical** (`routes/owner_updates.py`, draft → pending_review → published) | Owner media updates in the legacy backlog surface | **Owner media updates should migrate or hide**; deferred until the media workflow is consolidated (RF7 row `owner_updates_canonical_but_media_duplicate_deferred`). |
| Daily work | **Task Engine is canonical** (`backend/task_engine.py`: templates, occurrences, completions, events) | Staff Tasks (legacy staff task rows) | **Staff Tasks should migrate** to Task Engine occurrences or hide; the decision is recorded in RF8 (`Staff Tasks vs Task Engine`). |
| Care history | Task-engine projections into `vet_records` / `farrier_history` | Hand-entered care logs | Projections are source of truth for engine-completed work; hand entries remain for history. |
| Identity | `users` with `barn_id` / `role` mirrors, plus `account_memberships` | Name-only staff and rider rows | Stable ids are canonical; legacy name-only rows are backfilled per RF8. |
| Subscription truth | `subscriptions` rows written by the Stripe webhook | User-row plan fields | Webhook rows first, user row as fallback (`core/provider_entitlements.py` follows the same order). |

## Rules

- A canonical system is the only writer for its concern; non-canonical surfaces become
  read-only, migrate, or hide.
- Consolidation never deletes data: hidden surfaces keep their rows until a migration is
  reviewed.
- Every consolidation is pinned by a proof (`core/rf7_*`, `core/rf8_*`) so the direction
  cannot drift silently.
