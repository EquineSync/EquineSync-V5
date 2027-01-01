# WS-D4 field reliability: which writes join the queued-retry pattern

Status: **built 22 September 2026** (server: `core/field_reliability.py`, `routes/sync_conflicts.py`, the four routes; device: `lib/writeQueue.js` with `taskSync.js` as an adapter, `PendingWrites`, `SyncConflictsCard`, the daily-check drawer and the incident sheet; RF15 rows and the RF19 row `uat_field_reliability`; tests `test_field_reliability_d4.py`, `writeQueue.test.js`, `SyncConflictsCard.test.jsx`). Two departures from the note below, both toward the decision's rule: every daily check and incident report goes through the queue, not only the ones that waited, so the duplicate review applies to any two field writes in one window; and `/medication-logs` has no web caller today, so the medication note in the field is the medication task's completion note (already queued) while the route carries the contract for the mobile shell. Original design note, 20 September 2026, for the G1 plan item D4 (FD-2026-09-09-22, narrow field core), revised the same day for FD-2026-09-20-06: queued retry is launch-required for daily care checks and feed, medication and incident notes, with the rule *never silently lost, never silently duplicated*; owner-request queued retry moves to G9 and a failed owner-request send is surfaced to the sender. Nothing here widens the offline posture: online-first, limited field recovery, no cached-read claim.

## What exists

`frontend/src/lib/taskSync.js` keeps a localStorage queue of task completions and skips, drains it with exponential backoff, shows queued / syncing / synced / failed per task, and never retries a 4xx other than 408 and 429. The server side (`backend/task_engine.py`) makes `POST /tasks/{id}/complete`, `/skip` and `/tasks/bulk-complete` idempotent on a required `client_completion_id`. RF15 records this as the only `queued_write` capability; everything else is `online_only` or `draft_only` (`core/rf15_offline_lock_screen_field_reliability.py`).

## Rule for joining the queue

A write joins the queue only if all four hold: it is a field action a groom or manager performs standing next to a horse; a delayed write is safe (nothing downstream acts on it within the retry window); the server can make it idempotent on a client-supplied id; and a late write can be held for staff review (FF-39-R006 D5; G1 resolved it by last-write-wins with an audit row). Anything a person, a payment or a legal record depends on stays online-only.

| Write | Route | Joins the queue | Why | Server change |
| --- | --- | --- | --- | --- |
| Daily care check | `POST /horse-ledger/{horse_id}/daily-checks` | **Yes** | The field write; already linked to a task id | Accept `client_write_id`; return the existing row on a repeat (200, `duplicate: true`) |
| Daily check amendment | `PATCH /horse-ledger/{horse_id}/daily-checks/{check_id}` | **Yes** | Same screen, same person; a change made before the check's newer edit is held for staff review (FF-39-R006 D5) | `client_write_id` on the patch; version stamp compared, never blocking |
| Feed and medication administration notes | `POST /medication-logs`; feed task completion notes | **Yes, notes only** | Recording that a dose was given is the field act; a conflict is two people logging the same dose, resolved by the schedule-conflict rule that already exists (`allow_schedule_conflict`) | `client_write_id`; a queued log that lands after a void is refused, not replayed |
| Incident note (initial report) | `POST /incidents` | **Yes, create only** | A groom must be able to record an incident with no signal; escalation and follow-up stay online | `client_write_id`; severity and escalation untouched by the queue |
| Owner request (owner side) | owner-portal request create | No (G9, FD-2026-09-20-06) | Not a staff field write; instead a failed send is shown to the owner with a retry button, never dropped silently | none now |
| Owner request response (staff side) | staff response and status | No | A response is read by the owner; a stale queued reply would confuse | none |
| Medication schedule edits, incident escalation, transfers, grants, anything billing, anything a minor's guardian gate touches | various | No | Online-only under FD-22; several are gated workflows | none |

## Client design

One generic queue (`lib/writeQueue.js`) built from `taskSync.js` rather than a second copy: an item carries method, path, body, `client_write_id`, kind, and the same retry ladder. Each joined screen shows the same three states the Today view shows. A failed 4xx (other than 408 and 429) drops the item and tells the person, never silently. The queue is per browser, cleared on sign-out; no sensitive body is kept longer than the item lives.

## Duplicate check on sync (FD-2026-09-20-06)

A queued medication or feed note is checked on arrival against notes for the same horse, the same medication or feed item, and the same administration window (the schedule slot, or 30 minutes either side of the recorded time when there is no slot). A match with a different client id is not written; it is stored as a `sync_conflict` row (both payloads' ids, the field differences, never a second care record) and surfaced on the Today view and the horse's care ledger for staff review, where one is kept or both are confirmed as distinct. The same client id is the idempotent repeat and returns the original row. Daily checks dedupe on horse, check type and window the same way; incidents dedupe on horse and a five-minute window and always surface rather than merge.

## Conflict rule for amendments

FF-39-R006 D5 replaced G1's last write wins for the daily-check amendment. A queued amendment made before the check's newer edit (made from a base, null for a check never amended, that is not the check's current one; for a client that sends no base, queued before the check last changed) is held as a `daily_check_amend` row in `sync_conflicts` and changes nothing; barn management keeps the check as it is or applies the change, which then goes through the ledger's own amendment path, is recorded as the reviewer's, and is refused if the check was edited after the hold or already carries a later change by the same person. A person's own changes, sent in the order they were made, still apply, unless a reviewer applied the earlier one; one that lands over a newer server stamp adds an audit row (`<record>.late_write`) with the client id, the queued-at time and the field names that changed, never the values.

## Tests

One named test per property the decision states: `test_queued_write_is_never_silently_lost` (unsent state shown, retried, surfaced on a permanent failure), `test_queued_write_is_idempotent_on_the_client_key`, `test_same_horse_medication_window_becomes_a_review_conflict_not_a_second_record`; plus an RF19 scenario of a medication note entered offline twice. Backend: each joined route accepts the id, answers the repeat with the original row, and writes the late-write audit row; the RF15 registry gains the five workflows as `queued_write` with the proof text. Front end: the queue drains a daily check and an incident, shows the states, drops a 403 with a message. RF15's source checks pin the registry to the implementation.

## Estimate

One and a half weeks: server ids, audit and the sync-conflict store (three days), the shared queue and the four screens (two days), the review surface for conflicts (one day), tests, the RF19 scenario and the RF15 registry (one and a half days). Half a week over the plan's estimate; the G1 close holds if WS-E stays at 24 rows (FD-2026-09-20-05).
