# Operational onboarding recovery

This bounded Item 2 implementation extends the existing protected-draft system to six editor sites: facility details, generic setup lists, operational modules, CSV input, manual owner/horse/rider records, and initial staff invitations. It preserves the approved private-draft retention mapping and does not activate production recovery or change release scope. Original acceptance cases remain **Not run** until executed on their required matched environment.

## Private input and explicit actions

The six `onboarding_*` adapters use `operational-onboarding:v1` with author, current facility, editor subject and allowlisted raw fields. Invalid numeric text and punctuation remain recoverable. The private catalogue returns the authorized subject so its link resumes the exact setup editor or import kind. Saved form input is not an operational record, consent, publication approval, CSV review or delivery instruction.

Account/facility changes, lock and delayed responses are fenced. Input typed while recovery is opening stays on the page and is queued until the existing-copy scan finishes; a key arriving early cannot create a false conflict with this mount’s own input. Actual older drafts competing with new text still require explicit resolution. Wizard and import-kind navigation offers the existing recovery choices; retaining a draft never silently submits the form. The wizard uses saved readiness to assess completion, remounts generic editors between kinds, and handles same-path contextual setup links. Failed data loads show a retry/error state instead of fabricated empty lists or readiness.

CSV recovery retains loaded text, not original file bytes. Preview authority is never restored. Oversized input remains visible with an explicit recovery limit. A completed partial import keeps its text and reports created/skipped/held/error counts; users must reconcile saved rows before a fresh preview. Per-row receipts, exact failed-only retry and original file custody remain open.

## Command protocol

`POST /api/onboarding/commands/{action}` accepts a request ID, base version and validated data. `GET /api/onboarding/receipts/{action}/{request_id}` reads the outcome without repeating the action. The durable claim precedes effects; its scope and input fingerprint prevent reuse for another actor, facility or input. Concurrent requests with the same ID do not repeat effects on standalone Mongo.

Only a guaranteed preclaim rejection uses `onboarding_command_rejected`, allowing the client to keep raw input and clear its pending marker. Failures after claim remain held, even when a write or email may already have occurred. Completed receipts contain IDs/counts/source hashes and observed mail status, not input bodies, contact details, invite tokens or raw provider responses. There is no automatic replay or general pending-command reconciliation service.

Barn details and location sharing compare the exact source used by atomic writes. Unrelated billing, quiet-hour and provider settings are preserved. Restored sharing fields require new explicit visibility confirmation. Horse, rider and import writers retain domain permission, active-facility, capacity and minor safeguards. The hidden recurring-schedule wizard step stays hidden; its previously active bulk-import option stays available.

Owner emergency-contact and descriptive billing-preference fields are now retained by the setup writer. The unsupported waiver selector is removed: historical CSV waiver metadata does not establish executed consent. Initial invitation status distinguishes a recorded invitation, provider acceptance and delivery. Real delivery is not established by these tests.

## Remaining boundaries and verification

Saved-record deletion and invitation resend/revoke still use existing endpoints. Their explicit confirmation, original-context fences and unknown-outcome warnings do not provide durable command receipts. Legacy direct callers also retain their previous semantics. Broader editor coverage, attachment custody, account-closure/backup/device recovery, trainer billing and matched-device acceptance remain separate work.

Meaningful regression coverage is in `test_onboarding_recovery_commands.py`, `OperationalRecovery.test.jsx`, `useOperationalRecovery.test.jsx`, `SetupPages.recovery.test.jsx`, `PrivateDrafts.test.jsx` and the existing CSV tests. The dated external Item 2 checkpoint records exact source identity, full-suite results, independent review and synthetic browser evidence. Local synthetic authentication, blocked external providers and ephemeral test keys are not deployment, provider or launch proof.
