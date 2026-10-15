# Private communications recovery

Item-2 source implementation, 14 October 2026. Not production activation or completed matched acceptance.

Authority: accepted Founder QR-088–090 and IS-R01–10 in `Feature_Behavior_Baseline_2026-10-02/Automatic_Input_Recovery_and_Visible_Synchronization.md`; current owner-update capabilities and four-eyes review; existing `core/provider_messaging.compose_message` guardian/minor and recipient gates. Private recovery never sends, publishes, approves or enrolls a command in the offline queue.

Registered raw editors: message subject/body/visibility, new owner-update kind/visibility/body/sensitive flag, draft owner-update edits, and request-changes review notes. Author and active facility are checked on each private key release. Owner-update contexts also bind horse, record and source version. The sensitive flag is classification, not approval. Existing approval/publication controls remain separate.

Explicit commands preserve a stable private reference before submission. Owner-update creates use deterministic database identity; edit/review receipts append in the same version-checked write as the change. All owner-update lifecycle transitions compare observed status/version so simultaneous request-changes cannot be overwritten by stale approval. A completed own command allows its prior recovery context to be discovered after record version/status changes. Other stale source contexts remain withheld.

Message sends claim a sender/facility/request identifier before the existing compose path. Only one invocation runs current guardian and recipient gates. Read-only receipts find the original inserted message even if final acknowledgement failed. Missing/pending receipts stay held; no timer/restore handler replays a send. Receipts contain state/resource identity, not message bodies. Legacy provider sends retain their original compose path; universal provider-message idempotency is not claimed.

Editors clear or unmount private state on account/facility changes and fence delayed command responses. Storage failures, source changes, draft conflicts and unknown outcomes retain truthful states. Registering editors does not activate private storage.

## Remaining scope

- Messaging file bytes and upload-reference recovery remain open. Text is preserved before online upload preparation; files must be reselected after reopening. Interrupted upload/object retention and disposal remain open.
- OwnerPortal service-request creation/decline and NotificationsBell decline need current-authority/version/receipt adapters. Pending-to-decided discovery must not revive stale permissions or guardian consent.
- Reports `nudge-days` is a query/batch-action parameter, not authored record text. Existing batch reminder delivery uncertainty needs separate reconciliation; reclassification does not close it.
- Publish/submit/approve/archive remain explicit and are version guarded, but do not gain durable unknown-outcome receipts in this slice.
- Full authored family/matched cases remain Not run on this build. Isolated local tests are bounded implementation evidence; no provider notification or production workflow was executed.
