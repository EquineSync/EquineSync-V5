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
