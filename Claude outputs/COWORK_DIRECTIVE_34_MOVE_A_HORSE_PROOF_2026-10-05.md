# Cowork Directive 34: Move a Horse, proved on production with a second barn

Issued 5 October 2026 by the engineering session, on the founder's request
("Create directive regarding move a horse for cowork to create barn and
perform test"). Decisions: FD-2026-10-05-49 (moving a horse) and
FD-2026-10-05-50 (one sign-in, several barns).

**Do not start until both are true:**
1. the session has named the `release/production` commit that carries the
   round-trip fix (a horse that returns must not arrive with its history
   twice). Promotion 63 (`0ee8b5e`) does not have it;
2. tomorrow's 27.18 settlement read is recorded, so the invoice proof and
   this proof stay separate. The horse's owner account moves barns during
   this test.

Standing rules SR-01 to SR-05 apply. Everything here is done through the
product's own routes as UAT accounts, signed in through `POST /api/auth/login`
with their vault items, so the application writes its own audit rows
(`horse_move.*`, `barn.created_by_signup`). No direct datastore write is
asked for. Datastore reads are for evidence only: ids, statuses, field names
and counts, no health details, no names or contact details.

Record on a new `directive 34` tab; evidence under `evidence/directive34/`.

## Cast

| Role in the test | Account |
| --- | --- |
| Barn A manager | the bn12 UAT barn manager |
| Barn A trainer | the bn12 UAT trainer |
| Second trainer at barn A | `3ef9e12e` (the invited trainer), if a vault login exists |
| Owner | the UAT horse owner who owns the one horse in bn12 |
| Barn B manager | UAT-R8 `ce7f0448`, now in a private workspace, who creates barn B |

If any account has no usable vault login, report which and stop before the
part that needs it. Do not create accounts.

## Part 0: pre-state (read only)

- 34.1 The horse: id, `barn_id`, and which of `stall`, `turnout_group`,
  `trainer_id`, `trainer_name`, `rider_id` are set (names of fields, and the
  values of `stall` and `trainer_id` only, so they can be restored).
- 34.2 Counts for that horse in bn12: `medications`, `vet_records`,
  `farrier_history`, `injuries`, `wellness`, `medication_logs` (through its
  medications), `horse_daily_check_logs`, `training`. And `horse_passports`
  rows for the horse with their `barn_id`.
- 34.3 The owner's user row: `barn_id`, `workspace`. Count of other horses in
  bn12 with the same owner (expect 0).
- 34.4 UAT-R8: `barn_id`, `workspace: private`, role.

## Part A: create barn B

- 34.5 As UAT-R8: `GET /api/barn-access` → `can_create_barn: true`. Then
  `POST /api/barn-access/create` with `{"name": "UAT Move Test Barn",
  "facility_type": "boarding"}` → 201. Record the new barn id. UAT-R8's role
  is now `barn_manager` in that barn.
- 34.6 As the bn12 barn manager: `GET /api/horse-moves/barns?q=UAT Move`
  returns the new barn, with id, name and facility type only.

## Part B: move the horse to barn B (started by the barn, owner agrees)

- 34.7 As the bn12 barn manager: `POST /api/horse-moves/facility` with the
  horse id and barn B's id → 201, `status: awaiting_owner`. Record the move id.
- 34.8 Refusals, each recorded with its status code:
  - barn B manager approves now → 403 (not yet theirs to answer);
  - the bn12 groom or any uninvolved UAT account lists `/api/horse-moves` → the
    move is absent;
  - a second `POST /api/horse-moves/facility` for the same horse → 409.
- 34.9 As the owner: `POST /api/horse-moves/{id}/approve` →
  `awaiting_destination`. The horse's `barn_id` is still bn12.
- 34.10 As barn B manager: `POST /api/horse-moves/{id}/approve` →
  `completed`. Record `carried_counts` and `owner_account_outcome`
  (expect `moved_with_horse`).
- 34.11 Read back:
  - the horse: `barn_id` = barn B, `moved_from_barn_id` = bn12, `stall`,
    `turnout_group`, `trainer_id` null, `owner_id` unchanged;
  - `horse_passports` rows for the horse now carry barn B;
  - in barn B, the copied `medications` and `vet_records` rows: the field
    names present. **Expect none of `created_by`, `completed_by`, `cost`,
    `document_url`**, and each has `carried_from_move_id` and
    `carried_origin_id`. `carried_counts` equals the 34.2 counts for the five
    copied collections;
  - in bn12, every count from 34.2 is unchanged (the old barn keeps its own);
  - `medication_logs`, `horse_daily_check_logs` and `training` have no row
    in barn B (working notes do not travel);
  - the owner's user row: `barn_id` = barn B, `previous_workspace_id` = bn12;
  - audit rows: `horse_move.started`, `horse_move.approved`,
    `horse_move.completed`.
- 34.12 Through the product: as the owner, `GET /api/horses` lists the horse;
  as the bn12 barn manager it no longer does; as barn B manager it does.

## Part C: bring it back (started by the owner)

- 34.13 As the owner: `POST /api/horse-moves/facility` to bn12 → 201,
  `awaiting_destination` (the owner started it, so no owner step).
- 34.14 As the bn12 barn manager: approve → `completed`.
- 34.15 Read back, the point of the round trip:
  - `carried_counts` is **0 for every collection** (barn B added nothing, and
    bn12 already holds the originals);
  - bn12's counts equal 34.2 exactly: **no record appears twice**;
  - the horse is in bn12; the owner's user row is back at bn12
    (`owner_account_outcome: moved_with_horse`);
  - barn B still holds its copies (it keeps what it received).
- 34.16 Restore what the move cleared. As the bn12 barn manager,
  `PATCH /api/horses/{id}` with the `stall` and `trainer_id` values recorded
  in 34.1 (management may set both). Read back. `turnout_group` and
  `rider_id`, if they were set, are restored the same way if the route accepts
  them; report any it refuses rather than writing around it.

## Part D: a new trainer in the same barn (only if the second trainer can sign in)

- 34.17 As the bn12 barn manager: `POST /api/horse-moves/trainer` naming the
  second trainer → `awaiting_new_trainer`. The current trainer tries to
  approve → 403. The second trainer approves → `completed`; the horse's
  `trainer_id` is the second trainer.
- 34.18 The other direction, the "new trainer asks" path: as the original
  trainer, `POST /api/horse-moves/trainer` naming themselves →
  `awaiting_release`. They try to approve their own request → 403. The second
  trainer (now the current one) approves → `completed`; `trainer_id` is back
  to the 34.1 value.

## Do not run

- `POST /api/horse-moves/{id}/delete-retained` and `/delete-my-training`.
  Both delete permanently, and bn12's records are the evidence of earlier
  proofs. The tests cover them.
- Any direct datastore write.

## Residue to record

Barn B ("UAT Move Test Barn") stays, with UAT-R8 as its manager and its
copies of the horse's history. Two completed moves stay in
`horse_move_requests`. Name them on the tab so they are not read later as
real activity.

## What would be a finding

Any of: a private field in a copied record; a count in bn12 that changes;
a duplicate after the return; the owner's account not following; a move
visible to an uninvolved account; a step answering with a different status
than stated. Stop at the first one and report it.

## Amendment, 7 October (F-35-8): the old barn's schedule

Directive 35 put the horse on a daily feed task at barn A (template and
tasks under `task_templates` / `tasks`, category `feed`). A completed
facility move now releases the old barn's schedule: the horse's own
templates there are deactivated and their future scheduled tasks removed;
a template shared with other horses drops the horse; completed or started
tasks stay. Read at 34.10 and again at 34.14 (the return):

- the move row's `schedule_release` counts (`templates_retired`,
  `templates_unlinked`, `future_tasks_removed`); expect 1, 0, and the
  number of future feed tasks that existed at barn A at the time;
- barn A's feed template for the horse reads `active: false`; no
  `scheduled` feed task for the horse at barn A dated after the move;
  the completed one from Directive 35 A.8 still present;
- barn B has no templates for the horse (it was never put on barn B's
  meals; that is a barn B decision, not part of this proof).

On the return move, barn B releases nothing (no templates) and barn A's
template stays inactive: the horse is back but not on the schedule until
management switches the meal on again. Record it; do not switch it on.

## Amendment, 12 October (F-34-1): give the copy checks something to copy

Run on promotion 70 (`9c65db4`, deploy `dep-db5d2vbrjlhs73d8cogg`). Cowork's
Part 0 read (18:13Z) found the horse has nothing in the five copied
collections, so 34.11 (no private fields in copies) and 34.15 (no duplicates
after the return) would pass empty. Three rulings, the founder's go pending:

1. **Seed two records through the product before Part A**, as the bn12 barn
   manager, with neutral values and no health detail:
   `POST /api/vet-records` `{horse_id, type: "routine", title: "UAT move
   proof record", date: <today>}` and `POST /api/medications` `{horse_id,
   name: "UAT proof supplement", dosage: "1 scoop", frequency: "daily",
   times: []}` (empty `times` so no task template is created). Farrier
   history has no create route (engine-written on task completion); it stays
   0 and is recorded as untested. Record both ids at 34.2; they are residue in
   both barns and are listed as such. 34.11 then checks the two copies carry
   only the listed fields; 34.15 checks each exists once at barn A after the
   return.
2. **Record turnout group and rider at 34.1** as values (a label and an id,
   no name), so 34.16 can restore them. The directive's "stall and trainer
   only" was too narrow.
3. **SR-01 wording.** An inclusion-only projection that never names a secret
   field satisfies SR-01 and is the stronger form; SR-01 now reads "secret
   fields projected out, or an inclusion-only projection that omits them".
