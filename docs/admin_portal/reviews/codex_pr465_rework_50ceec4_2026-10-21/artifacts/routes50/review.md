# PR465 exact-head route review
Head: 50ceec464dcdc3c964f8e5248a7b7500b862c589.
Base: 45562284e59acc7b68f7c268c56fc64a3a8df7a1.
Reviewer-only review of changed non-auth routes and platform gates; no source mutations, app lifespan, actual database, staging or provider action.

## Validated candidate R-465-M01 [P1]
**Require fresh step-up on the two notification messaging handlers and their SMS editor alias.**

Primary changed-code location: backend/core/privileged_session.py:120-125 (_STEP_UP_MESSAGING); supporting backend/core/permissions.py:145-152 and backend/notifications.py:890-916,1156-1161.
The new central privileged-session gate applies the ten-minute check only when the current method/path is in STEP_UP_ACTIONS. The SMS proof-send, manual notification drain and SMS editor command are absent. Their handlers call require_platform_role, but neither calls enforce_step_up. The SMS editor authorizer calls the same platform gate and executes the same SMS handler.

The fresh isolated probe on this exact head uses the real route factory, ps.open_session and ps.evaluate with synthetic in-memory storage, then ages the step-up to eleven minutes while keeping the privileged session otherwise current. Results:
- POST /api/notifications/sms/proof-send: 200, one synthetic SMS transport entry.
- POST /api/notifications/drain: 200, one synthetic global drain-dispatch entry.
- POST /api/editor-commands/notification_sms_proof/send: 200 completed, another SMS transport entry.
- A control route under the actual inventory path /api/admin/portal/users/target/suspend: 403 step_up_required, no control effect.
- Bare-session direct SMS and drain: 403 no_session, no effects.
- Fresh step-up SMS: 200, effect entry.

The control route is a minimal handler invoking the actual platform gate; it is not presented as the full production user-suspend handler. Provider transport and drain implementation are counter stubs, so these results establish unauthorized effect entry, not a successful live communication. All socket connect, resolution, bind, sendto and subprocess calls are blocked at process level. No secrets or real account identifiers are used.

Threat and reachability: possession of an authenticated privileged session after its ten-minute step-up window expires still lets the caller send a proof to a supplied number or dispatch pending events across barns. A platform role is still required; this is a bypass of the stronger per-action factor freshness, not anonymous access. D-03(4) calls for fresh step-up on sensitive/critical actions, and the original R-465-01 explicitly named these messaging routes. Only the own-device push proof is explicitly classified as verdict-only (core/privileged_session.py:184-186). Existing D-08 runtime inventory membership does not exempt these distinct privileged messaging actions.

Repair: add both direct paths and the SMS alias to the named inventory, and call enforce_step_up in the underlying SMS/drain handlers before any dispatch. Preserve the explicit own-device push exception. Add stale/bare/fresh tests on all three entry points and verify provider/drain counters stay zero on refusal.

Evidence: artifacts/routes50/route_stepup_probe.py and route_stepup_probe_output.json. Seven cases passed by explicit assertions.

## Coverage and counterevidence
Reviewed every changed diff in these assigned files and traced authority to the central gate:
- backend/core/account_route_context.py: disabled-facility bypass now requires recognized platform role plus ok verdict; membership/context still resolved first.
- backend/core/permissions.py: require_platform_role calls enforce then activity; loss of verdict refuses.
- backend/core/tenancy.py: normal and optional-auth facility bypass now require evaluated privilege; no cross-tenant membership grant introduced.
- backend/notifications.py: own-device push platform branch enforces verdict; ordinary barn admin branch preserved; named no-step-up exception consistent. SMS/drain issue above.
- backend/routes/admin.py: captures bare dependency before remember_user; passes Request; seed effect follows step-up for platform-role branch and permission audit; tenant-reset steps up first. Existing dev-only/legacy barn-admin seed eligibility is D-02/D-05 work, not newly expanded here.
- backend/routes/admin_billing.py: facility access grant steps up before lookup/effect.
- backend/routes/admin_billing_actions.py: custom billing gate enforces privilege; operation reconcile, payout backfill, subscription resync/refund/void/credit, provider invoice void/refund, dunning, provider/practice/barn fee assignment, KYC override and reminders all call explicit step-up before first read/effect.
- backend/routes/admin_portal/facilities.py: disable/reenable preserve writer role and step-up before parsing/reads/effects.
- backend/routes/admin_portal/users.py: approve/reject/suspend/reactivate require platform verdict plus step-up before effect.
- backend/routes/admin_review.py: approve/reject preserve review roles and step-up before read/effect.
- backend/routes/minor_contact_restrictions.py: platform existence-only read branch requires ok; ordinary guardian/admin branches preserved; no write privilege added.
- backend/routes/provider_care_reminders.py: explicit allowed platform roles plus enforce_step_up before required-action intent.
- backend/routes/pulse.py: platform global view requires ok; otherwise ordinary account-context branch.
- backend/routes/retention.py: apply-only run/rewrap handlers step up; hold place/lift step up before effect; dry-run rewrap verified to skip writes.
- backend/routes/service_provider_payments.py: automation run requires existing role, verdict, step-up before run.
- backend/routes/subscription_emails.py: step-up before mail required-action.
- backend/routes/subscriptions.py: founder proof mode additionally needs ok; existing ordinary checkout authorization preserved.
- backend/routes/trainer_billing_packages.py: existing billing role, verdict and step-up before financial repair.
Supporting traces: core/notification_editor_commands.py, core/recovery_notifications.py, core/editor_commands.py, core/privileged_session.py, D-03 decision row, packet's inventory and exception text, and PD-18 source guard.

No additional source-backed blocker was found in this assigned scope. Full backend/application suites were not run here. Main's epoch implementation and frontend are separate review assignments.
