# Queued-write authority matrix (FF-39-R005)

Source: `main` at `229570d1`, 25 October 2026. Line numbers refer to that commit.
This document records what the server re-checks for every command that the
device queue (`frontend/src/lib/writeQueue.js`) can send, and what the queue
does with each answer. Re-check a row before relying on it after either side changes.

## Rule

A cached capability is never authority. Each attempt carries the current
session and active barn (`writeQueue.js` `attemptItem`; `api.js` rejects a send
whose `_expectedUser` or `_expectedBarn` no longer matches the session). The
server then re-evaluates authority for that request. Nothing in this queue adds
an offline, emergency or guardian override.

| Server answer | Queue state | Visible label | Retry |
| --- | --- | --- | --- |
| No reply, 5xx, 408, 429 | `queued` (backoff ladder) | Waiting to sync | Automatic; also sent at once by "Retry now" when that is offered |
| 2xx | `synced` | Saved to EquineSync | None |
| 202 with `conflict` | `held` | Needs review | None; staff review in `sync_conflicts` |
| 401 (session ended, refresh failed) | `failed` | Needs attention | Explicit (the item's Retry, or "Retry now" for every eligible item) after the same person signs in |
| 403 (current authority refused) | `failed`, `authorityDenied` | Needs attention | Never; dismiss only |
| Other 4xx (input rejected) | `failed` | Needs attention | Never; dismiss only |
| 200 bulk with refused items | `failed`, `partial`, `failedTaskIds` | Needs attention | Never; accepted tasks stay saved |

If an earlier attempt's reply was lost and the next attempt is refused, the item
carries `outcomeUnknown` and says the earlier attempt may already have been
saved, instead of claiming nothing was saved. (A send the device's own session
check stopped also counts as unconfirmed, so the message errs toward caution.)
Before each send the queue re-reads the item, so a refusal recorded by another
tab is final for that send too. Turnout commands keep their own
exact-receipt lane (`reconcileTurnout`), unchanged.

## Checks every queued route repeats on each request

- `get_current_user` (`backend/core/auth.py:125`) re-reads the user: 401 for a
  missing or invalid token, unknown user, suspended account or revoked session;
  403 for an unverified email or pending account.
- `apply_active_barn` (`backend/core/active_barn.py:48-63`) re-checks the
  `X-Active-Barn` membership; a revoked membership gets 403 "You are not a
  member of that barn".
- `require_active_facility` (`backend/core/tenancy.py:108-143`) returns 403 for
  a disabled barn or a dunning restriction. Tasks get it through
  `enforce_active_facility`; care, operations and the horse ledger as a router
  dependency (`backend/server.py`).
- No queued route calls a guardian or minor check.

## Per command

| Kind | Producer | Consumer | Domain authority at commit | Replay identity and answer | Unknown-outcome readback |
| --- | --- | --- | --- | --- | --- |
| `task_complete` | `taskSync.js:28` | `POST /tasks/{id}/complete`, `task_engine.py:1173` | `require_barn_staff`; task in the caller's barn. Turnout also checks staff role, account and `horse_read_filter` per horse (`recovery_turnout.py:27-42`) | `(task_id, client_completion_id)`, unique index; returns `deduped: true`. Turnout also binds actor and command hash | Turnout only: `GET /tasks/{id}/completion-receipts/{ccid}`, scoped to the completing user |
| `task_skip` | `taskSync.js:40` | `POST /tasks/{id}/skip`, `task_engine.py:1206` | As `task_complete` | As `task_complete` | As `task_complete` |
| `task_bulk_complete` | `taskSync.js:48` | `POST /tasks/bulk-complete`, `task_engine.py:1179` | `require_barn_staff`, then per item as `task_complete` | Per item `client_completion_id`; per-item refusals come back inside a 200 and are now itemized by the queue | None |
| `daily_check` | `CareLedgerTab.jsx:1681` | `POST /horse-ledger/{h}/daily-checks`, `horse_ledger.py:1893` | Horse in barn and not removed (`_load_horse_or_404`), creator role, experience gate; all before the replay lookup | `client_write_id`, barn-scoped `find_repeat`; returns id and `duplicate`; same-window match returns 202 conflict | None |
| `daily_check_amend` | `CareLedgerTab.jsx:1681` | `PATCH /horse-ledger/{h}/daily-checks/{c}`, `horse_ledger.py:2021` | Horse and check in barn; admin, barn manager or author; experience gate | Matched against the last 50 applied ids and applied conditionally (#648) | None |
| `incident` | `Incidents.jsx:144` via `QuickAddSheet` | `POST /incidents`, `operations.py:1784` | Sign-in, barn and facility only | `client_write_id`, barn-scoped `find_repeat` runs first and returns the full record | None |
| `medication_log` | No producer enqueues it | `POST /medication-logs`, `care.py:473` | Not a provider; `require_barn_staff`; medication in barn | `client_log_id`, barn-scoped; 202 conflict on a match | None |

## Open gaps, by owner

None of these is changed by the queue PR. Each is a server or domain change.

1. Replay lookups are scoped to the barn, not the actor (`field_reliability.find_repeat`,
   `care.py:480-486`, `task_engine.py:673-678`). Another barn member presenting
   the same id receives the stored record (the full record for incidents and
   medication logs). Reliability: scope `find_repeat` to the original author.
2. `POST /incidents` checks no role and stores a `horse_id` the caller cannot
   read (`operations.py:1798-1802`). Domain owner decides who may file.
3. No readback route for non-turnout tasks, bulk, daily checks, amendments,
   incidents or medication logs. Unknown outcomes rely on replay idempotency.
4. Closed by #648 for daily-check amendments: a replay is matched against
   the last 50 applied ids and applied conditionally, so two racing retries
   apply once. A retry arriving after 50 later amendments would apply again;
   a row from before the list keeps only its last id until its next amendment.
5. Closed by #647 for held daily-check and medication-log writes (incidents
   are written and flagged, not held): a replay by the same author gets 202
   while the conflict is open and 409 after keep_existing; another person gets
   409 `client_write_id_in_use`. New rows are keyed per held client id, so
   racing replays share one; duplicates from before #647 may remain, and the
   oldest answers.
6. No unique index on `client_write_id` for daily checks, incidents or
   `client_log_id` for medication logs; two racing retries can both insert.
7. Non-turnout `complete_task` does not apply `horse_read_filter` to linked
   horses; `_require_medication` (`care.py:263-265`) lacks the removed-custodian fence.
8. `_STAFF_CREATE_ROLES` (`horse_ledger.py:1567`) omits `barn_owner` and
   `working_student`, which `BARN_STAFF_ROLES` includes.
9. The turnout receipt read has no `enforce_active_facility` (`task_engine.py:968`).

Revoke-during-commit is resolved by the server transaction and the replay rule
above. Where the replay lookup runs before the authority check (incidents), a
retry after revocation returns the committed record; where it runs after
(daily checks, medication logs), the retry is refused with 403 and the queue
shows `outcomeUnknown`.
