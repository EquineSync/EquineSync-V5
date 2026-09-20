# Minor messaging rules and the Group Messaging "sent" state (FD-2026-09-09-15, FD-2026-09-09-16)

Status: `BUILT` — founder decisions, 9 Sep 2026.

- **FD-2026-09-09-16.** Guardian and minor messaging: **guardian-only under 13, guardian-copy for 13 to 17**. Direct minor messaging is not approved for launch without legal sign-off and PIA ratification.
- **FD-2026-09-09-15.** Group Messaging "sent" means **locally logged and held** until a live delivery provider is active. It must not imply external delivery until provider proof exists.

The rules live in `core/minor_communication.py` (the BN5-C minor-communication guard module); the tests are `backend/tests/test_minor_messaging_rules.py`.

## The recipient rule

| The recipient is | Rule | What happens to the recipient list |
| --- | --- | --- |
| an adult | `direct` | unchanged |
| 13 to 17 | `guardian_copy` | the minor stays a recipient; every active guardian is added |
| under 13 | `guardian_only` | the minor is **not** a recipient; every active guardian is, in their place |
| of unknown age | `guardian_only` | as under 13: every minor rule fails closed |

A recipient is "a minor" from their own records, whatever barn the sender is in (C2 of FD-2026-09-20-02/03, fixed 20 Sep 2026): first the user account's own `minor_status` or `birthdate` (written by issue-login and rider sign-up; the account status never loosens a linked profile's), then the student profile linked to the user id in any barn, then a rider row in any barn; guardians are loaded from the minor's own barn. Before the fix the lookup was scoped to the sender's barn, so an adult from another barn (a provider with a grant, a trainer elsewhere, a second barn's admin) saw the minor as an adult. An id with no user, profile or rider anywhere is an adult by the 6 Sep account rule.

The rule is applied **after** the existing guards have allowed the message (BN5-C: a guarded student needs an active guardian included; V1.1: a guardian must be a participant), so a minor with no active guardian is still refused before anything is written. The rule decides who receives a message the guards have already allowed; it never widens who may send one.

## Where it applies

**`POST /messages`** (`routes/operations.py`). After both guards allow, `apply_message_minor_recipient_rules` rewrites `to_user_id`, `participant_user_ids`, and `guardian_user_ids`, and the stored row carries:

- `recipient_rule`: the strictest rule applied to a recipient (`guardian_only` or `guardian_copy`), public in the inbox projection;
- `minor_recipient_policy`: `policy_version` (`FD-2026-09-09-16`), one `applied` entry per minor (user id, student profile id, minor status, rule, role sender/recipient, guardian ids), `held_from_user_ids`, `guardian_copies_added`. Private: the inbox projection drops it, as it drops the other guardian-linkage fields.

One audit entry, `minor_communication.recipients_adjusted`, records the policy version, the rule counts, how many recipients were held, how many guardian copies were added, and the student profile ids. Never the message.

**Group Messaging custom audiences** (`routes/backlog.py`, module `group-messaging`). On create and update, `recipient_user_ids` is rewritten by the same rules (`apply_recipient_list_rules`) and the record's `data.minor_recipient_policy` records what was done. The page shows "Minor rules applied: n held, n guardian copies" on such a record.

## "Sent" means logged and held

A Group Messaging record whose `status` is `sent` carries `data.delivery_state: "logged_and_held"`; no other delivery state exists, because no delivery provider is active. The page labels the state "logged locally, held", the action "Log locally and hold", and says in the banner that nothing leaves EquineSync. When a live delivery provider is turned on (staged automation, cutover plan section 4.5), that provider's proof, not this label, is what may change the wording.

## What this does not do

- It does not create a new messaging system, thread model, channel, or provider call.
- It does not approve direct minor messaging: a message that names only an under-13 minor reaches only their guardians.
- It does not read or store birthdates on the message row; only the classification and the ids the guards already use.


## Guardian stop-contact requests (FD-2026-09-20-02, Requirement A)

A verified active guardian may record, in EquineSync, that a named adult or the barn as a whole is not to contact their minor electronically. The row (`minor_contact_restrictions`: student profile id, requesting guardian, scope `adult` with the adult's user id or `organization` with the barn id, optional reason, status `active` or `withdrawn` with `withdrawn_at` and `withdrawn_by`) is the written request. Only an active guardian of that student creates or withdraws it (`POST /minor-contact-restrictions`, `POST /minor-contact-restrictions/{id}/withdraw`); Barn Admins and EquineSync Admins read that one exists for their barn (`GET`), never the reason, and never create or withdraw. The guardian dashboard lists the guardian's own requests with a withdraw action.

**Enforcement** (`core/minor_contact_restrictions.py`, `enforce_for_sender`): on `POST /messages` and on Group Messaging custom audiences the write is refused, before the minor recipient rule runs so guardian copying is never a workaround, with 403 and reason code `guardian_contact_restriction`, when the sender is the restricted adult, or any adult in a restricted barn, and a recipient is the restricted minor. The guardian's own messages and non-conversational system notices are unaffected; a minor sender is exempt. Emergency communication (canon §31) is not built in pilot: the refusal text says an adult with an emergency contacts the guardian or the Barn Admin off-platform. The same check runs on the Requirement B delivery paths.

**Audit and records:** `minor_contact_restriction.created`, `minor_contact_restriction.withdrawn`, and `minor_communication.blocked` with reason `guardian_contact_restriction`, each carrying the student profile id, scope and actor and never the message body or the reason text. Rows are never deleted; withdrawal is a state change; the retention job names the collection as safeguarding evidence (`docs/DATA_RETENTION_JOB.md`). Tests: `backend/tests/test_minor_contact_restrictions.py`, `frontend/src/components/GuardianContactRestrictions.test.jsx`.


## The recipient rule in email and SMS delivery (FD-2026-09-20-03, Requirement B)

No email (Resend) or SMS (Twilio) that carries conversational content to or about a minor leaves EquineSync unless the FD-2026-09-09-16 recipient rule and the guardian stop-contact rule have been applied to the delivered recipient list. This is a pilot prerequisite for turning on any delivery provider (cutover plan 4.5), including releasing Group Messaging from `logged_and_held`.

**One chokepoint.** `resolve_delivery_recipients(db, channel=, recipient_user_ids=, source=, template=, actor_user=)` in `core/minor_communication.py` is the only function that may turn user ids into addresses for Resend or Twilio. It returns the deliveries (user id, address, and whether they are the recipient, a guardian copy, or a guardian in the minor's place), the held recipients with a reason, and a `policy` record that names ids, rules and counts and never an address or content. `backend/tests/test_minor_delivery_recipient_rules.py` scans the backend: every call site of the mailer or the Twilio client is either the chokepoint's consumer (the notification dispatcher) or a registered notice template on `NOTICE_TEMPLATE_ALLOWLIST`; anything else fails the build.

**Same rule, same outcome, per channel.** A 13 to 17 recipient receives the delivery and every active guardian receives a copy on the same channel (the guardian's email for email, the guardian's opted-in phone for SMS). An under-13 or unknown-age recipient is dropped (`held_minor_rule`) and the guardians receive it in their place. A restricted adult-minor pair is held before delivery (`guardian_contact_restriction`). Deliverability: email is the account address; SMS needs an enabled preference, consent `opted_in`, and a number.

**Guardian delivery failure (canon §27).** If no active guardian has a deliverable address on that channel (missing, opted out), the delivery to the minor on that channel is held as `held_guardian_undeliverable`; in-app delivery is unaffected. Nothing is ever sent to the minor alone.

**Non-conversational notices (canon §29).** `NOTICE_TEMPLATE_ALLOWLIST` in `core/minor_communication.py` is the founder-approved list of account and schedule notice templates that may reach a 13 to 17 recipient without a guardian copy: address verification, the post-verification app link, password reset, the accept-invite link, the setup nudge, the provider KYC notice, subscription lifecycle mail, the dispatcher's task and care event summaries, and the founder's privacy-safe SMS proof text. Every one is addressed to the account holder from a no-reply sender whose replies route to a guarded channel. An allowlisted notice never reaches an under-13 or unknown-age recipient alone. Adding a template is a founder decision recorded here.

**Evidence on the record.** A message and a Group Messaging record carry `delivery_recipient_policy` (per channel: policy version, template, per-minor rule and outcome, held recipients, guardian copies) beside `minor_recipient_policy`; the notification dispatcher writes the same on the task event it delivered. The audit entry `minor_communication.delivery_resolved` records counts and held reasons, never content or addresses. `delivery_recipient_policy` is private on the wire like `minor_recipient_policy`.

**Group Messaging state.** `logged_and_held` remains the only state. Releasing it needs this gate merged and proven on staging with one minor-recipient case per channel (the Directive 7 evidence pattern) before any provider flag is set on production.
