# Cowork Directive 31: F-30 cleanup (leftover proof accounts, membership mismatches)

Issued 2 October 2026 by the engineering session, on Cowork's F-30 production
sizing read. Counts, ids and role labels only in every record (no names,
emails or contact details). Every write below is a production write: dry list
first, then the founder's "apply" in chat, per step.

Numbering: Cowork's observations O1 to O7 are F-30-1 to F-30-7 in
`docs/ROLE_SCOPING_AUDIT_2026-10-02.md`; the missing review-queue audit rows
are F-30-8.

## Answers to the three questions in the F-30 read

1. **Do the cross-barn routes write audit rows?** Tenant reset writes
   `admin.tenant_reset`; the facility-access grant writes
   `admin.grant_facility_access`. Their absence from the log means neither has
   run. Review-queue approve and reject wrote only to `review_decisions`; from
   the promotion that carries the F-30 fixes they also write
   `admin.review_queue.approved` and `admin.review_queue.rejected`.
2. **Is the support portal closed to barn admins?** Yes, since FD-2026-09-20-28
   (#168, 20 September): every `/admin/portal/*` route calls
   `require_platform_role`. The 21 August use predates it.
3. **How is an absent `role_status` treated?** As active, by design: invited
   and legacy accounts never had the field. The gate blocks `pending_review`
   and `rejected`. Hardened in the F-30 fixes: a marketplace signup in a
   reviewed role (trainer, barn owner, service provider) with no `role_status`
   is treated as pending. Trainer `3ef9e12e` was invited, so it stays active.

## Part A: read-only checks (no approval needed)

- 31.1 After promotion 52 is live (the session names the commit): as a barn
  `admin` with no platform role, `GET /api/admin/billing/overview`,
  `/api/admin/barns` and `/api/admin/review-queue` each return 403. Record the
  three status codes.
- 31.2 Count `review_decisions` rows. If zero, record "no review decision has
  ever been made" so the missing audit rows (F-30-8) have no history to repair.
- 31.3 For each of the five leftover proof accounts, list what references it:
  counts per collection keyed by the user id (memberships, sessions, support
  tickets, audit rows, events). Ids and counts only.
  Active: `4b71fb1b-751f-4cea-9610-6cfc2626dc0f`,
  `5bd3af4c-15bd-4626-a339-dbb87cda0fe6`, `73264c1f-2f2b-4ef6-a044-e8c57ed623a1`.
  Suspended: `5a026962-aae0-4e50-81dc-b118b56f5a97`,
  `8ece5e1d-e8e5-49c2-97b5-6aa4852c2a78`.
  Note that `4b71fb1b` owns `acct_owner_69bbd03631a1aec091c8026f` (F-30-4c).

## Part B: writes (each needs the founder's "apply")

- 31.4 **Suspend the three active proof accounts** (`account_status:
  "suspended"`), and change the role of `8ece5e1d` from `admin` to
  `horse_owner` so no barn admin remains in `primary`. Suspension, not
  deletion: audit rows and events keep their actor. Show the before-values,
  hold for "apply", write, read back.
- 31.5 **Do not delete** any account, membership, audit row or event in this
  directive. Removal waits on the retention path and a separate decision.

## Not in this directive

- F-30-4 membership repairs (UAT-R8's `primary` membership, the duplicate
  primary membership on `3ef9e12e`, the two individual-owner accounts whose
  owners have no membership in them). These need a script under SR-04; the
  session will write it and name the promotion.
- F-30-1 and F-30-6 (public signups and staff sharing barn `primary`) wait on
  a founder decision.
- Existing audit rows filed under `primary` (F-30-5) are left as they are.

## Hand-back

One file, `evidence/f30_audit/directive_31_handback.md`: the three status
codes, the `review_decisions` count, the reference counts per account, and for
each write the before and after values and the time.
