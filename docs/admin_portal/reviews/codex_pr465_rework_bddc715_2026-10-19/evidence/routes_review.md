# PR465 route/session integration review

Reviewed exact source `bddc7152bed8bed366f8c913bcb69f187ee8b1b2` from the extracted tree. No source or repository edits. Real application probes use synthetic data in a dedicated local database, with the only provider call replaced by a response stub. No staging/provider/production action.

## Finding 1: [P1] Apply the ten-minute step-up to the approved sensitive inventory, not only the older audit implementation set

The new gate at `backend/routes/service_provider_payments.py:736-738` enforces a current privileged session but immediately enters invoice materialization and reminders without `enforce_step_up`. This is one of several sensitive actions omitted because PD-18 derives its step-up list exclusively from the older runtime `audit_policy.FAIL_CLOSED_ACTIONS` (`backend/tests/test_privileged_session_p01d.py:582-600`). The implementation's audit state is not the D-03 sensitive-action policy.

Reproduced through the real application/authentication dependency and local MongoDB: a super-admin session whose `step_up_at` is 11 minutes old is refused by `/api/admin/portal/users/{id}/suspend` (403, `step_up_required`), while the same token can:

- POST `/api/admin/portal/users/{id}/reactivate` → 200 and persisted `account_status=active` (`routes/admin_portal/users.py:485-496`).
- POST `/api/admin/portal/facilities/{id}/reenable` → 200 and persisted `status=active` (`routes/admin_portal/facilities.py:524-545`).
- POST `/api/admin/provider-invoices/run` → 200 and enters the automation path. The probe intentionally had no invoices/templates, so no messaging/materialization occurred; this proves the missing pre-effect check, not a live send.

D-03 independently requires a ten-minute current-session step-up on sensitive/critical actions. D-08a's already accepted classes identify access restoration, fee configuration, KYC overrides and recovery rewrap as such; P01-E3 expressly makes D-03 step-up a prerequisite and says a batch run needs it. Audit persistence and role/procedure enforcement may remain with E2/E3–E6/H; their deferral is not an authorization to omit this packet's independent session check.

Additional source-confirmed omissions to reconcile in one named inventory: trainer-package administrative resync (`routes/trainer_billing_packages.py:879-883`), fee-tier setters and KYC hold override (`routes/admin_billing_actions.py`), recovery rewrap apply (`routes/retention.py:110-113`), grant-facility-access (`routes/admin_billing.py:482-489`), top-level notification SMS proof-send and notification drain (`notifications.py:890-897`, `1150-1155`), plus editor aliases of these actions. Not every unresolved routine mutation automatically needs step-up: derive the reviewed inventory from accepted sensitive/critical decisions, with deliberate exclusions.

Repair: add the current-session step-up before any protected side effect to that explicit inventory, including shared/editor entry points. Preserve D-02/D-05 role authority and customer workflows. Add behavioral stale/fresh/bare-session tests; a source scan over the old audit set is insufficient.

## Finding 2: [P2] Close the top-level notifications platform branch that still accepts a bare session

`backend/notifications.py:1078-1082` permits `/api/notifications/push-proof/send-me` when a caller is a horse owner with super-admin/platform-admin. This `has_platform_role` branch has no `privileged_session.ok`/`enforce` check. PD-18 scans only `backend/routes/` and `backend/core/` (`test_privileged_session_p01d.py:567-568`), so it misses this top-level mounted router.

Real-application reproduction: a synthetic MFA-enrolled `horse_owner` + `super_admin` with an access token containing no session id gets 403 `no_session` at `/api/admin/portal/me`, but POST `/api/notifications/push-proof/send-me` returns 200 and reaches one synthetic Expo-provider stub call. The endpoint is bounded to the caller's registered device; this finding does not claim cross-customer disclosure or a real notification.

Repair: retain the existing ordinary admin/barn-manager branch, but require the privileged-session verdict when access depends on platform role, and apply the sensitive messaging decision as appropriate. Include `backend/notifications.py` and every mounted router/helper in the inventory and add a behavioral no-session/unproven/expired control. Root-level module placement cannot exempt a privileged branch from D-03.

## Coverage observations

- `require_platform_role` centrally enforces the verdict and records activity; custom gates in admin billing actions/provider care reminders/service-provider payments/trainer packages gain session enforcement.
- Platform-only branches of Pulse, minor-contact restriction admin reads, live founder-proof checkout, disabled-facility tenancy and account-context reads require `ok`; ordinary member branches remain available under their old scope. No ordinary customer regression found in these changes by source analysis.
- Health poll is the sole periodic `setInterval` found in frontend admin pages/hooks. It is excluded by `NON_ACTIVITY_PATHS`. No additional periodic admin request extending idle time was found. Product `ok` branches do not update idle activity, which can shorten privileged lifetime rather than extend it.
- F-P01D-1 first enrollment, F-P01D-2 lost activity updates, F-P01D-3 continuing ordinary access and F-P01D-4 manual action retry are explicit limits; neither finding rests on relabeling one of those as an undisclosed bypass.
- `AuditedRoute` and the new refusal writer both record the new session denial on wrapped routes (the former only suppresses old platform-role message prefixes); this suggests duplicate denial records, but no blocking finding or test is based on it here.

## Probe evidence / limits

`routes_probe.py`, `routes_stepup_probe.log`, `routes_stepup_probe.xml`: **2 passed, 0 failed, 0 skipped**, 5.81 seconds. Authentication uses real core dependency and a synthetic database-backed session established by the submitted test helper; sign-in flow itself is covered by the auth reviewer, not newly proven by these route probes. Empty automation fixture and synthetic provider stub prevent real messaging.

An initial expanded probe also attempted fee-tier assignment and hit an existing response serialization issue (`ObjectId` added to returned action ledger). That attempt is preserved in `routes_stepup_probe_initial.log`; fee-tier assertion was removed from the definitive minimal probe because its response issue is outside this delta, not presented as a new PR finding. The definitive test asserts the two persisted access restorations and the no-session push bypass.

Command (from exact source root):

```sh
PYTHONPATH=/tmp/equinesync-pr465-bddc715/source/backend:/tmp/equinesync-pr465-bddc715/source/backend/tests DB_NAME=equinesync_test_pr465_routes_probe APP_ENV=test MONGO_URL=mongodb://127.0.0.1:27017 SCHEDULER_ENABLED=false ENABLE_SCHEDULER=false PYTHONDONTWRITEBYTECODE=1 /Users/rianray/EquineSync-V5/.venv/bin/python -m pytest -p conftest /tmp/equinesync-pr465-routes-probes/test_routes_stepup.py -q -s --junitxml=/tmp/equinesync-pr465-bddc715/review_pack/evidence/routes_stepup_probe.xml
```

The named local database was cleared by the shared fixture after each test, then dropped by name after the run. No other database was changed.
