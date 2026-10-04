# Cowork: amendments to Directives 29 and 31, 3 October 2026

From the engineering session, for the founder to relay. Cowork has reported
twice that it never received 29.7 or the Directive 31 follow-ups, so they are
set out here in full. Counts, ids and role labels only in every record.

## Standing rule SR-05 (accepted by the founder, FD-2026-10-03-45)

Every operator write to a production datastore carries its own `audit_log`
row in the same change list, written in the same apply, with before and after
values. A directive that asks for a write without naming its audit row is
incomplete: send it back.

## Directive 29, step 29.7 (new): F-29-1

29.5 found that the marker-only path in `core/barn_unification.py` wrote no
audit row, so four production `barns` rows changed on 2 October with no trace
in `audit_log`. Numbered **F-29-1**. Fixed in #325 and live in promotion 55:
`release/production` at `1be93e6` (deploy `dep-db0nhlvavr4c738hbkmg`).
The marker-only path now writes an `admin.barn.collections_unified` row, and
a barn already marked that has none gets one on the next run, dated at its
`barn_unified_at` and labelled as written afterwards.

| Step | Who | Action | Expect |
| --- | --- | --- | --- |
| 29.7a | Cowork | Clean checkout of `release/production` at `1be93e6` or later. Dry run: `cd backend && python -m scripts.unify_barn_collections` | `barns: []`, `platform_only_marked: 0`, `audit_rows_recorded_after_the_fact: 4` |
| 29.7b | Founder, then Cowork | Founder says "apply". Cowork runs `python -m scripts.unify_barn_collections --apply` from the same checkout | Same report with `"apply": true`. Exit 3 if the tree is not clean `release/production` |
| 29.7c | Cowork | Read back | Four `admin.barn.collections_unified` rows, one per barn id; each `ts` equals that barn's `barn_unified_at`; metadata `platform_only: true`, `recorded_after_the_fact: true`, `recorded_at` set, `fields_copied: []`. No `barns` row changed |
| 29.7d | Cowork | Second dry run | `audit_rows_recorded_after_the_fact: 0`. F-29-1 closes |

This is not the F-30-4 membership repair. That remains a separate script,
not yet written.

## Directive 31, after 31.4

31.1 is accepted as passed (403, 403, 403, run by the founder as the bn12
facility admin against `1be93e6`). Parts A and B as written are complete.
Three follow-ups, the first two each on the founder's "apply":

- **31.6 Harmonise `role_status`.** On `4b71fb1b`, `5bd3af4c` and `73264c1f`
  set `role_status: "proof_complete_suspended"` (currently `active`), so the
  five proof accounts read the same. Guard each write on its before-value.
- **31.7 Audit rows for the 31.4 and 31.6 writes (SR-05).** One `audit_log`
  row per changed user, written in the same apply as 31.6:
  - `action: "operator.user_record_changed"`, `resource_type: "user"`,
    `resource_id`: the user id, `barn_id: "primary"`,
    `actor_email: "(cowork)"`, `actor_role: "(operator)"`,
    `outcome: "success"`, `ts`: the time of the write it records;
  - `metadata`: `{"directive": "31", "step": "31.4"` or `"31.6",
    "fields": {"<field>": {"before": ..., "after": ...}},
    "evidence": "evidence/f30_audit/directive_31_handback.md"}`;
  - for the four 31.4 writes add `"recorded_after_the_fact": true` and
    `"recorded_at"`: now, with `ts` set to `2026-10-04T00:55:42Z`.
  Expect seven rows: four for 31.4 (one per account), three for 31.6.
- **31.8 The membership mirror (read only).** The app rebuilds
  `account_memberships` from `users` at every startup (`core/lifespan.py`).
  After the next production deploy, read the mirror rows for the five
  accounts: `8ece5e1d` should show `role: horse_owner` and the suspended
  accounts `membership_status: suspended`. Record what you find. If any row
  is still stale after a deploy, that is a finding.

F-30-4's other three cases (UAT-R8's `primary` membership, the duplicate
primary membership on `3ef9e12e`, the two individual-owner accounts whose
owners have no membership in them) are not fixed by the startup rebuild and
still wait on a script under SR-04.

## Hand-back

Append to `evidence/directive29/d29_1_and_2.md` (29.7) and
`evidence/f30_audit/directive_31_handback.md` (31.6 to 31.8).
