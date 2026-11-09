# Provider notice dispatch binding (FF-40-R007, BIND05)

Source: `main` at `229570d1`, 25 October 2026. Covers the Provider KYC
notices in `backend/core/provider_kyc.py` (step-up and deadline reminders for
individual, practice and barn Connect accounts). Other Provider notices
(client requests, care reminders) are listed at the end for their owners.

## Envelope

| Field | Where it comes from |
| --- | --- |
| Original action | `action_id`: `<stripe account>:step_up:<cycle>` or `<stripe account or row id>:deadline:<N>d:<cycle>`, on every `provider_kyc_notification_log` row. `<cycle>` is a short hash of the requirements due and the deadline, so a later requirement cycle never reuses an earlier notice's id |
| Recipient | Individual: the account holder. Practice: the Authorized Representative, else active owners/representatives (`practice_recipients`). Barn: admin, barn owner, barn manager (`_BARN_RECIPIENT_ROLES`). Resolved at send time from current rows |
| Channel | In-app inbox (`notify_inbox`, legacy mode) always; email through `mailer.send` only when `PROVIDER_KYC_EXTERNAL_NOTIFICATIONS_ENABLED` is true. No SMS or push |
| Payload | Outstanding requirement names, deadline date and where to go. The body names Stripe; practice and barn notices start with the practice or barn name. No Stripe account id, and no individual's name (individual case pinned by `test_step_up_email_is_sent_when_the_flag_allows`) |
| Repeat suppression | Step-up: once per requirement cycle (`previously_due`). Reminders: once per offset (`reminders_sent`) |

## States are what the adapter answered

An inbox row is the stored intent. It is not delivery. The email log records
one of these states:

| State | Meaning |
| --- | --- |
| `withheld_staged_automation` | External notices are off; the intent is kept with its `action_id` |
| `no_recipient` | No email address on the recipient row |
| `held` | C47: the recipient is a minor with no guardian who may receive it; nothing was sent and the reason is kept |
| `sent` | The provider accepted the send; `provider_message_id` is kept. Delivery to the inbox is not tracked |
| `not_dispatched_no_provider` | No `RESEND_API_KEY`; the mailer only logged it |
| `rejected_sandbox_recipient` | Sandbox domain refused the recipient |
| `rejected_by_provider` | The provider refused the send |
| `outcome_unknown` | Timeout, 5xx or malformed answer after the provider may have accepted (`preserve_ambiguity=True`); do not resend blindly |
| `failed` | An exception before the adapter answered |

Before this binding, `dev_logged` and `sandbox` were both recorded as `sent`.

## Not decided here

- **Notification preferences.** KYC email does not read the person's
  `email_enabled` preference (`backend/notifications.py`). It is a payout
  compliance notice, so whether it should honour that preference is a
  Communications and Provider decision.
- **Consent, STOP and guardian.** Recipients are adult account holders or
  barn staff. KYC sends no SMS, so STOP does not apply. No guardian routing
  is involved. If a minor could ever hold one of these roles, the
  minor-safety chokepoint used by care reminders would be needed here too.
- **Retry of withheld or unknown notices.** None is automatic. When external
  notices are switched on, `action_id` identifies each withheld intent. A
  resend rule belongs to Communications.
- **Stable inbox mode.** `notify_inbox(stable_notice=...)` is not used by any
  production caller yet (Provider integration).

## Other Provider notice paths

`routes/provider_client_requests.py` and `routes/provider_care_reminders.py`
call `notify_inbox`. Care reminders email through the minor-safety chokepoint
(`resolve_delivery_recipients`). Neither is changed by this binding.
