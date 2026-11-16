# Minor messaging rules and the Group Messaging "sent" state (FD-2026-09-09-15, FD-2026-09-09-16)

Status: `BUILT` — founder decisions, 9 Sep 2026.

- **FD-2026-09-09-16.** Guardian and minor messaging: **guardian-only under 13, guardian-copy for 13 to 17**. Direct minor messaging is not approved for launch without legal sign-off and PIA ratification.
- **FD-2026-09-09-15.** Group Messaging "sent" means **locally logged and held** until a live delivery provider is active. It must not imply external delivery until provider proof exists.

The rules live in `core/minor_communication.py` (the BN5-C minor-communication guard module); the tests are `backend/tests/test_minor_messaging_rules.py`.

## Who may message a minor (founder C47, 2 Nov 2026; design approved as C49)

> "Staff doesn't need to be able to message minors. The only person who should be able to message minors are trainers barn owners who also run their own training program, or managers who also run a training program. Any communication with minor must alway have guardian attached regardless of sender."

- **Who may send.** In the barn a message is sent in (`core/minor_sender_policy.py`), only these senders may name a minor (13 to 17, under 13 or unknown age) as a recipient:
  - a current trainer of that barn (C49 Q2: any trainer in the barn);
  - a barn owner, manager or admin with **Runs a training program** on (Settings), or an active training program naming them as its trainer.
- **Who may not.** Anyone else, including grooms, working students, providers, and a guardian messaging their own child (C49 Q3). They get 403 `MINOR_MESSAGING_NOT_PERMITTED` and an ids-only audit row `minor_communication.sender_not_permitted`, and are told to message the guardian. The picker offers a minor's guardians to them instead (`through_guardian`).
- **Audience sends.** Broadcasts substitute the guardians for an ineligible sender.
- **The setting.** It lives in `training_program_runners`, one row per barn and person; a home barn's management has only the users-mirror membership row, which the startup backfill rebuilds. The barn owner sets it for themselves (C49 Q1) and for managers and admins. A barn admin sets it for managers. A manager never sets their own.
- **Guardian always attached.** A minor recipient left with no guardian who may receive is held everywhere, never reached alone. A minor reader sees only messages that name them: no role or barn-wide messages, and no owner-wide announcements.
- **Providers.** A provider holds no role in the barn, so a minor horse owner is not listed as their contact; the owner's guardians are (`guardian_of_owner`).
- **Listed as a guardian.** A minor named in a message's `guardian_user_ids` (a list the client sends) counts as named for the sender check.
- **Behind a switch.** All of this is off until `COMMS_FEATURES` names `minor_sender_policy` (`core/comms_features.py`); unset, sends and reads behave as before C47, with the same response shapes (`minor_rule.through_guardians` and a contact's `through_guardian` appear only with the rule on). `minor_sender_policy_setup` opens only the setting and the age prompt, so barns can get ready first.
- **Riders with no age on file.** A rider the rules classify as unknown age is treated as a minor: held as a recipient, and with C47 on it reads only messages that name it. The rider is asked at sign-in (`POST /me/birthdate`). Barn management and trainers are asked for the barn's riders, and a guardian for their child, by a prompt in the app (`GET /me/ages-to-record`, `PUT /me/ages-to-record/{kind}/{id}`, `core/missing_ages.py`). The age is written where the classifier reads it: the linked student profile, the rider record (its own `PUT /riders/{id}/age`), or the account. A recorded age is never replaced there. While `IDENTITY_FEATURES` does not name `under_13_guardian_profiles`, a profile is not given an under-13 date (no profile is kept for a rider under 13, founder 6 Sep 2026; it stays unknown age, which is guardian-only too). With it on (founder item 14, 9 Nov 2026), a guardian records any date under 18, and management and trainers record a date or "under 13" with no date (`PUT /me/ages-to-record/student_profile/{id}/under-13`). An under-13 age, by date or band, goes only on a profile with no login of its own. The barn is listed its profiles with no login and no age, and a guardian is asked for the date of a child recorded as "under 13" without one; a date may be added to that band once, and decides. An under-13 written from a date becomes 13 to 17 when the date says so (`minor_status_basis`). An under-13 profile is guardian-only like any other, so recording it before a guardian is linked sends nothing to anyone. A rider under 13 is still never given a login, and `POST /student-profiles` still refuses a new under-13 profile, because it cannot link a guardian in the same step. Audit `account.birthdate_recorded` carries the status and source only.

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

**Enforcement** (`core/minor_contact_restrictions.py`, `enforce_for_sender`): on `POST /messages` and on Group Messaging custom audiences the write is refused, before the minor recipient rule runs so guardian copying is never a workaround, with 403 and reason code `guardian_contact_restriction`, when the sender is the restricted adult, or any adult in a restricted barn, and a recipient is the restricted minor. Non-conversational system notices are unaffected; a minor sender is exempt. A guardian's own messages are exempt from barn-wide (`organization`) restrictions but not from an `adult` restriction that names them: a co-guardian named by the other guardian is refused like any named adult (27 Oct 2026), and cannot withdraw that restriction themselves. Emergency communication (canon §31) is not built in pilot: the refusal text says an adult with an emergency contacts the guardian or the Barn Admin off-platform. The same check runs on the Requirement B delivery paths.

**Audit and records:** `minor_contact_restriction.created`, `minor_contact_restriction.withdrawn`, and `minor_communication.blocked` with reason `guardian_contact_restriction`, each carrying the student profile id, scope and actor and never the message body or the reason text. Rows are never deleted; withdrawal is a state change; the retention job names the collection as safeguarding evidence (`docs/DATA_RETENTION_JOB.md`). Tests: `backend/tests/test_minor_contact_restrictions.py`, `frontend/src/components/GuardianContactRestrictions.test.jsx`.


## The recipient rule in email and SMS delivery (FD-2026-09-20-03, Requirement B)

No email (Resend) or SMS (Twilio) that carries conversational content to or about a minor leaves EquineSync unless the FD-2026-09-09-16 recipient rule and the guardian stop-contact rule have been applied to the delivered recipient list. This is a pilot prerequisite for turning on any delivery provider (cutover plan 4.5), including releasing Group Messaging from `logged_and_held`.

**One chokepoint.** `resolve_delivery_recipients(db, channel=, recipient_user_ids=, source=, template=, actor_user=)` in `core/minor_communication.py` is the only function that may turn user ids into addresses for Resend or Twilio. It returns the deliveries (user id, address, and whether they are the recipient, a guardian copy, or a guardian in the minor's place), the held recipients with a reason, and a `policy` record that names ids, rules and counts and never an address or content. `backend/tests/test_minor_delivery_recipient_rules.py` scans the backend: every call site of the mailer or the Twilio client is either the chokepoint's consumer (the notification dispatcher) or a registered notice template on `NOTICE_TEMPLATE_ALLOWLIST`; anything else fails the build.

**Same rule, same outcome, per channel.** A 13 to 17 recipient receives the delivery and every active guardian receives a copy on the same channel (the guardian's email for email, the guardian's opted-in phone for SMS). An under-13 or unknown-age recipient is dropped (`held_minor_rule`) and the guardians receive it in their place. A restricted adult-minor pair is held before delivery (`guardian_contact_restriction`). Deliverability: email is the account address; SMS needs an enabled preference, consent `opted_in`, and a number.

**Guardian delivery failure (canon §27).** If no active guardian has a deliverable address on that channel (missing, opted out), the delivery to the minor on that channel is held as `held_guardian_undeliverable`; in-app delivery is unaffected. Nothing is ever sent to the minor alone.

**Non-conversational notices (canon §29).** `NOTICE_TEMPLATE_ALLOWLIST` in `core/minor_communication.py` is the founder-approved list of account and schedule notice templates that may reach a 13 to 17 recipient without a guardian copy: address verification, the post-verification app link, password reset, the accept-invite link, the setup nudge, the provider KYC notice, subscription lifecycle mail, the dispatcher's task and care event summaries, and the founder's privacy-safe SMS proof text. Every one is addressed to the account holder from a no-reply sender whose replies route to a guarded channel. An allowlisted notice never reaches an under-13 or unknown-age recipient alone, with one exception: the accept-invite link isn't routed by these rules at all, so it goes to the invited address whatever the age (see the guardian's copy rule below). Adding a template is a founder decision recorded here.

**With C47 on (`COMMS_FEATURES=minor_sender_policy`; founder Q4, C49).** Only the account holder's own account-security mail still reaches a 13 to 17 recipient alone: address verification, the post-verification app link and password reset (`ACCOUNT_SECURITY_TEMPLATES`). Every other notice copies their guardians. The allowlist only gates callers of `resolve_delivery_recipients`, so the notices sent straight to an address that know their recipient (subscription lifecycle mail, the setup nudge, the provider KYC notice) go through `notice_addresses`: an adult keeps the caller's address; a minor's copies their guardians (13 to 17), reaches them instead (under 13), or is held with none deliverable. Guardians are sent first, and a minor's own copy never goes after a guardian's failed (`send_notice`). Founder C77: subscription lifecycle mail still reaches an account holder with no age on file and no guardian who may receive it. A notice to an address with no account (a signup link) has no one to classify.

**A guardian's copy never carries a credential or a link that acts as someone else (lead, 3 Nov 2026).** An invite's accept link acts as the invitee. **With C47 on, no invitation goes to a minor's address, at any age (the silent hold, `core/invite_holds.py`; founder 29, lead rulings 15 Nov 2026, replacing the 3 Nov exception that let the invite reach the invitee).** Create and resend answer before any mail, the same for every address. A held invitation's guardians get a separate notice, first name only, with no link, saying the invitation was not sent and the barn should add the child through them (`tell_guardians_of_invite`). Under 13, acceptance stays refused, so the notice never says the child can accept. What a sender sees of a send collapses to "Invitation saved" for every address; only a real failed send still reads as failed. Known limit: a sender who already knows an address cannot receive mail would see "saved" for a held one. Mail that reaches a guardian as a copy uses plain links that need the reader's own sign-in.

**Evidence on the record.** A message and a Group Messaging record carry `delivery_recipient_policy` (per channel: policy version, template, per-minor rule and outcome, held recipients, guardian copies) beside `minor_recipient_policy`; the notification dispatcher writes the same on the task event it delivered. The audit entry `minor_communication.delivery_resolved` records counts and held reasons, never content or addresses. `delivery_recipient_policy` is private on the wire like `minor_recipient_policy`.

**Group Messaging state.** `logged_and_held` remains the only state. Releasing it needs this gate merged and proven on staging with one minor-recipient case per channel (the Directive 7 evidence pattern) before any provider flag is set on production.

## Staging proof (Cowork Directive 19, 20 Sep 2026)

The directive's last acceptance box, one email and one SMS minor-recipient case each on staging before any provider flag is set on production, was run on 20 Sep 2026 against staging commit 4696e14 (PR #159 on top of #155) and is recorded in `docs/evidence/minor-comms-staging-proof-20260920.md` (ids only) with the ids file beside it. Staging has no mail or SMS provider, so the proof records what the chokepoint resolved and would have sent, which is what the guard governs; the first real provider send is proven at that provider's activation.

| Case | Result |
|---|---|
| E1, email, 13 to 17 with guardian copy | Verified. `recipient_rule` guardian_copy; `delivery_recipient_policy.email` delivered the minor with the guardian copied. |
| S1, SMS, 13 to 17 with guardian copy | Verified in the hold form. The guardian (opted in) was the only SMS delivery; the minor was held `held_no_address` because the issued login carries no SMS preference (F-19-3 below). Nothing to the minor alone. |
| E2, held: unknown age | Not reachable through product flows: issue-login refuses an unknown-age profile (403, `MINOR_STATUS_UNKNOWN`), so no account exists to message. Covered by `test_minor_delivery_recipient_rules.py`. |
| R1, stop-contact request | Verified. Restriction recorded from the guardian dashboard; the named adult's message refused 403 `guardian_contact_restriction` with no row written; withdrawn; the next message went through. Three audit actions, none carrying reason text or body. |
| D1, dispatcher notice | Chokepoint governed the dispatch (`task_event_notice`, allowlisted, three adults). The minor owner was not a candidate (F-19-2). |

**Ticked with two annotations.** The box is ticked as written for E1, S1 and R1. The unknown-age hold (E2) and a notice reaching a minor owner (D1) are test-covered and, after the F-19-2 fix below, reachable; they are re-proven at the D1 SMS activation in cutover plan 4.5, not before.

**Findings and their disposition.**

| Id | Finding | Disposition |
|---|---|---|
| F-19-1 | `POST /student-profiles/{id}/guardian-links` and `/guardian-consents` wrote the row and returned HTTP 500 (the inserted dict carried Mongo's `_id`). | Fixed: the handlers insert a copy. Regression in `test_minor_account_policy.py`, whose fake now sets `_id` like Motor. |
| F-19-2 | The dispatcher's owner audience filtered on role `horse_owner`; a rider-role minor who owns a horse was never a candidate. | Fixed: ownership is the horse's `owner_id` within the barn; the chokepoint decides what a minor owner receives. Regression in `test_minor_delivery_recipient_rules.py`. |
| F-19-3 | Issue-login created the account unverified and sent no verification mail, so the minor could not sign in where verification is enforced. | Fixed: issue-login issues the same token and `verify_email` notice as registration (allowlisted; may reach a 13 to 17 holder alone) and reports `verification_email_sent`; a dev token is returned outside production. Staging still has no mailer, so the minor login there stays unverified until a mail provider exists. |
| F-19-4 | The delivery record listed a guardian as delivered and `held_no_address` on the same channel when they were both participant and copy; `applied[].outcome` said `delivered_with_guardian_copy` when the minor was held. | Fixed: one delivery per user per channel, a guardian already delivered counts as copied, the minor's outcome names the hold; two different users at one address is `held_duplicate_address`. |
| F-19-5 | One active guardian link to an unknown-age profile blocks every message that includes that guardian, for the guardian's other minors too (fail-closed). | Founder decision: recommended keep as designed; an unknown age is resolved by the Barn Admin entering the birthdate, and the block names the profile. |
| F-19-6 | The guardian dashboard's Withdraw button did not withdraw in the automated session. | No product defect found: the button asks with a browser confirm dialog, which Playwright dismisses by default; the API withdraw it calls is the one that worked. A manual click confirms; re-check at the pilot usability pass. |


## When a message is refused, the sender is told why (FD-2026-09-20-27)

Founder decision, 20 Sep 2026, on Directive 19 finding F-19-5: the fail-closed rule stays. One active guardian link to a student of unknown age blocks every message that includes that guardian, including messages about the guardian's other students, until a Barn Admin enters the birthdate. What changed is that the refusal explains itself.

Every minor-safety refusal on `POST /messages` (the guardian-must-be-included rule and the V1.1 guardian gate) now returns its unchanged public `code` and `message` plus a `notice`: a plain-language title, why the message was refused, what resolves it, and who resolves it (`barn_admin` or `sender`). The same notice is written to the sender's in-app inbox as a `message.blocked` notification in the `safeguarding` category, so it is still there after the composer closes. `core/minor_block_notice.py` holds the wording; the composer shows the notice inline.

Disclosure: staff who manage students (Barn Admin, barn manager, trainer) are told which student needs attention by display name, since they can already open that profile; for an unknown-age block, only the students whose age is unknown. Anyone else is told what kind of thing is wrong and that the Barn Admin fixes it. No notice carries a birthdate, a relationship-state word (pending, revoked, disputed), the message subject or body, or the gate's internal code. `backend/tests/test_minor_block_sender_notice.py` holds the cases.

**22 Sep 2026 (G1 A8):** the `POST /messages` send path (the minor-communication gate, the guardian-minor gate, the recipient rules, the delivery record, the insert) moved unchanged into `core/provider_messaging.compose_message`, which the ordinary route and the Premium provider route (`POST /service-provider/messages`, grant- and ID-scoped) both call, so the two cannot drift apart.
