# Founder decisions — 12 November 2026

## FD-2026-11-12-01 — No public sign-up is held for review

**Decision owner:** Founder
**Decision status:** Confirmed; implementation directed.
**Implementation status:** Built on branch `claude/signup-no-review-hold`. Independent review, merge, staging check and promotion remain separate, open statuses.
**Supersedes:** FD-2026-09-09-07 ("Trainer, barn owner, and service provider sign-ups remain pending-review at launch; auto-approve is not approved").
**Source:** Two messages from the Founder in the marketing-plan session on 12 November 2026 (UTC):

1. Shortly before 19:13Z: "Barns, Facilities, Trainers, and providers do not need to undergo an additional verification process, so no need to look around unless a demo is underway."
2. Shortly before 19:31Z, answering the question "Should the product stop holding these sign-ups for review?": "Yes, remove the hold from the product".

### Record identity and source preservation

This ID was allocated after checking `origin/main` for existing `FD-2026-11-12-*` records; none existed. The date-scoped numbering follows the latest dated Founder record, `FD-2026-11-02-01`. The decision was made conversationally, so there is no `docs/founder_directives/` artifact to accession. This wrapper is the record.

### The decision

A public sign-up as a **trainer**, a **barn owner or facility**, or a **service provider** is **active at once**. It is no longer stored as `pending_review`, and it does not wait for an EquineSync administrator.

### What was built

- `backend/routes/auth.py`: `MARKETPLACE_PENDING_REVIEW_ROLES` is empty, so every public sign-up role is stored with `role_status` `active`. The welcome email no longer promises "full read access" to an account under review.
- `backend/core/auth.py`: the guard is unchanged. It still refuses an account whose status is `pending_review` or `rejected` outside the paths that finish signing up.
- The sign-up, enrolment and trainer-home screens no longer describe a review step. The banner for an account still under review no longer says it can "explore in the meantime", which the guard never allowed.

### What this decision does not do

These are stated so that nobody reads more into the decision than the Founder said:

- **Accounts held before the decision are not released.** An account already stored as `pending_review` stays held until a platform administrator approves it. Releasing them is a write to production data and needs its own go-ahead.
- **An administrator can still reject an account**, and a rejected account stays blocked.
- **Provider credentials are still checked one by one.** A credential is shown as verified only once it has been checked (`backend/core/provider_credentials.py`). The Founder was asked whether the decision also removes that check and the review of a public provider listing, and has not answered (question Q24 in `Claude outputs/MARKETING_PLAN_2026-11-11.md`, section 14.9). Both stay as they are.
- **Email verification is unchanged.** Where it is enforced, a new account still has to confirm its email before it gets a session.

### Why removing the hold is safe to do now

The hold was added on 2 October 2026 for audit finding A0 (`docs/ROLE_SCOPING_AUDIT_2026-10-02.md`): a public sign-up landed in the shared barn `primary` with its role's full powers. FD-2026-10-02-44, built the same week, removed that harm at its root: a new sign-up starts in a private workspace of its own (`backend/core/barn_joining.py`), where barn scope isolates it from everyone else. A read-only survey of the code on 12 November found no place where an active account in a private workspace reaches another barn's data. Provider grant and directory paths were not traced end to end in that survey.

### What an active account can now do that a held account could not

Recorded for the engineering lead, because the review was the only check in front of these:

1. **Create a barn at once**, or ask to join an established one (`backend/core/barn_joining.py`). A join request still needs that barn's management to approve it.
2. **Start payment onboarding** as a trainer or provider, where live payments are switched on (`backend/routes/service_provider_payments.py`, `backend/routes/trainer_billing_packages.py`). The payment provider runs its own identity checks.
3. **Use its role's powers without a confirmed email**, in a deployment where email verification is not enforced (`backend/core/config.py` defaults it off). The cutover record says production enforces it (`docs/V5_PRODUCTION_CUTOVER_PLAN.md`); the live value was not re-read for this record. With it on, everything in this list is still open to anyone who has a mailbox.

Added on 12 November after the engineering lead's review of this change, each point read at the line cited:

4. **Ask to join any established barn as a trainer.** `trainer` is one of the roles that may ask (`JOINABLE_ROLES`, `backend/core/barn_joining.py`). That barn's management decides, and is shown the name and email the account gave when it signed up. Neither has been checked by anyone.
   > **Superseded 14 November 2026 (founder answer 21n).** The founder's words: "Change so only invites go from Barn —> Trainer" (answer 21n in the founder's PDF, first read 2026-11-14T23:34:17Z; recorded in the lead's `Claude outputs/FOUNDER_QUESTIONS_2026-10-31.md`). Since #1479 (merged 15 Nov 2026, 573a6793) `trainer` is no longer in `JOINABLE_ROLES`, so a trainer joins a barn only by that barn's invitation, and "ask to join an established one" in item 1 no longer applies to a trainer. A trainer's request made before then cannot be approved; the person can withdraw it or the barn decline it, and an accepted invitation to that barn withdraws it. The line above is kept as it was recorded on 12 November.
5. **Invite people by email.** A trainer may invite a horse owner, a parent or guardian, or a rider, and a barn owner may invite the roles barn management invites, into the account's own workspace or barn (`backend/routes/invites.py`, `create_invite_with_link`). Each invitation sends an email that carries the name the account chose. Neither that route nor the gate in front of it (`backend/core/tenancy.py`) asks these roles for a plan, and nothing limits how many invitations an account sends; the route refuses only a second pending invitation to the same address.
6. **Do all of this without paying.** No payment check stands in front of these three roles. Sign-up stores `pending_payment` on the account and nothing reads it as a refusal; the payment gate covers self-serve horse owners only (`backend/core/paywall_gate.py`). Whether these roles should pay before they get access is a question for the Founder (the lead's item 21m).

### Found in review: closed outside this change

The lead's reviewer found that a new provider account could give itself the paid provider plan without paying, and then use that plan's client invitations to send a note of its own wording to any email address and learn from the answer whether that address has an account. The legacy route `POST /membership/start-trial` (`backend/routes/membership.py`) started a trial with no card, and the plan was then read from the account's own row (`backend/core/provider_entitlements.py`); the invitations are `POST /service-provider/client-requests` (`backend/routes/provider_client_requests.py`). Both routes were refused to an account under review, so the review was the only thing in front of them.

Where each part stands, by the lead's ruling of 12 November:

- **The route to the paid plan without a card is closed.** PR #1446 merged on 12 November at 23:30Z (`92ec4482`): `POST /membership/start-trial` answers 410 and writes nothing, and sign-up refuses the legacy paid tiers that started a trial with no card.
- **A client request no longer shows a provider whether an address has an account.** PR #1449 merged on 13 November at 02:02Z (`74f7af1f`): a provider's client request reads the same for every address. This change was held until it had merged.
- **A limit on how many invitations an account sends is not required before this change merges.** The lead has recorded it as required before promotion 78.

### Known gaps left for follow-up

- The admin portal offers "Reject" only for an account under review, so an active account can be suspended from the screen but not rejected.
- The two approval paths write different values: the review queue writes `approved`, the admin portal writes `active`, and several membership checks accept only `active`. This predates the decision.
- Admin dashboards that count accounts under review will count only accounts held before the decision.
- Closed on 15 November: `frontend/src/pages/Landing.jsx` said "reviewed trainer intake" and "reviewed profile". PR #1392 merged at 00:11Z (`5f906577`) with the rebuilt landing page, which says neither.
- Historical readiness documents (`docs/GATE_2_TRAINER_PROVIDER_PROMISE_PLAN.md`, `docs/G1_COMPLETION_PLAN.md` and the RF9 and RF10 modules) describe the review posture as it was when they were written. They were not rewritten. The RF5 module and `docs/RF5_WEB_ENROLLMENT_ACCOUNT_HEALTH.md` were brought up to date, because the readiness rubric cites them as evidence for this rule.
- The refusal shown to a rejected account says it is "awaiting review". It said so before this decision.
