# PR #487 at 37788f2 — independent D08 caller and fixture review

## Finding

No new blocking D08 caller-migration defect found in the examined repository source. This does not close the known D07 durable-no-effect receipt issue or establish compatibility for unidentified external clients.

## Measured tests

The prior 22-suite/node isolated regression selection: **421 passed, 20 skipped, 1 live deselected in 72.67 seconds**. Exact runner and isolation plugin retained as `run_regressions.py` and `review_plugin.py`; results in `isolated_regression.log`, `isolated_regression.xml`, `counts.json`.

Independent keyed-wrapper tests: **7 passed**. `test_keyed_wrapper_review.py`, `keyed_wrapper.log`, `keyed_wrapper.xml` verify distinct unkeyed operations receive distinct valid keys without altering the supplied headers; explicit keys in three casing variants survive a deliberately lost answer and manual retry; the wrapper never retries automatically; GET and generic request remain unwrapped.

The parent reviewer owns the isolated real-Mongo AC2/AC2b, historical-completion and reset-membership cases; they are not counted in this subreview.

## Actual caller compatibility

- Admin support changes call `useWorkspaceEditor` / registered editor actions (`AdminSupportDrawer.jsx`, status/assign/notes). Facility edit/reenable and user approve/reject/request-info/suspend/reactivate likewise use registered editor aliases (`AdminFacilityDrawer.jsx`, `ConfirmActionModal.jsx`). The admin adapter sets `claims.alias_key` from its durable receipt identity before calling the canonical handler. Those callers already know the key before the effect; they do not depend on a newly returned key.
- The current admin billing component is read-only for the affected historical fee-tier/KYC surfaces. Its source calls GET for account views; no canonical POST/PUT call to the affected billing actions was found.
- Repository frontend, backend operator scripts and shell/JS/TS/Python sources were searched for the actual canonical path fragments and actions. No additional active direct HTTP caller requiring migration was found. The payout-backfill CLI is a distinct domain-service caller: it calls `record_listed_payouts` directly, not the now-keyed HTTP route, so this header change does not break it. This observation is not an audit endorsement of that CLI.
- The scans are preserved in `canonical_path_scan.txt` and `portal_path_scan.txt`. Definitions, comments, read-only calls and historical docs are not promoted to active execution callers. No claim is made about untracked scripts, remote clients or deployment runtime.

## Wrapper legitimacy and limits

`idempotency_test_support.auto_keyed` changes only fixture clients in the named behavior suites. Each POST/PUT/PATCH lacking a per-call key receives a new key; equal payloads remain two intended operations. Explicit caller keys are preserved case-insensitively and request headers are copied, not mutated. It performs no automatic retry and forwards the original exception, so it does not manufacture successful recovery evidence.

The protocol tests still have `actor.raw`: AC2 uses it without a header and asserts 428 plus unchanged claim count, no note and no intent; AC2b deliberately ignores the first answer, then uses the original explicit key to obtain a replay, rejects changed input under that key and distinguishes a second intended operation. The existing delayed-write, concurrency and replay cases continue to supply explicit keys through the wrapper, which preserves them.

The six live suites rebind the `requests` facade. No active Session-based calls were found that silently bypass it. The generic `client.request(...)` uses found in admin4/admin6 are in-process negative-method/authentication invariants for endpoints that must reject mutations; they are not calls to newly keyed permitted mutations. The wrapper intentionally does not implement protocol behavior for generic `.request`, and should not be treated as a universal HTTP shim.

The broad fixture wrapper means these behavior tests alone do not prove unwrapped external caller compatibility. That proof is bounded to source inspection and the separate raw-client identity tests. Existing business assertions were retained rather than weakened to accept 428.

## Non-blocking wording

`backend/routes/admin_portal/users.py` `_apply_user_mutation` docstring still describes an Idempotency-Key "or a minted one, returned". The new `request_key` contract requires caller-supplied identity (or the known alias receipt ID); only a refusal suggests a fresh key. This stale comment should be corrected at the next substantive touch.

The new runner requirement also covers the existing P01-E suspend path. Thus the count "twenty" describes the newly classified canonical mutation inventory, not every route now entering the runner. The current UI's suspend alias supplies its receipt ID just like the other user-action aliases.

## Isolation

No source, .env, GitHub, provider or deployed state was changed. Runs use `--noconftest`, source classification hooks without the assembled application lifespan, disabled schedulers, blocked socket connects and an explicit `_require_mongo` skip. All independent wrapper calls use a recorder object; no HTTP or database request occurred. This is not a full CI or staging run.
