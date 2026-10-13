# Build packet P01-A: Assist secret exposure (ADM-002)

Revision 2 (13 Oct 2026). Corrects Codex review finding R-01, which said revision 1 protected only `account_view` at the query. Revision 1 is in commit `2f5efc6`.

```text
Gate: APG-01 / review checklists RV-02, RV-B, RV-H, RV-04, RV-07, RV-08
Task: ADM-002 / packet P01-A
Builder: Claude Code. Reviewer: Codex.

Early-start basis (narrow; recorded before relying on it):
  The build plan's Section 10 decision table says, under "Sensitive access",
  "repair secret exposure immediately". Section 2 names this mismatch as the
  "first engineering priority". On that instruction alone, P01-A may be BUILT
  and REVIEWED before APG-00 passes. This does NOT pass APG-00 or count as
  Founder acceptance of any APG-00 deliverable. It does not authorize merge,
  promotion or deployment: those follow the existing CLI merge SOP and
  promotion flow with their own authority. It does not start any other APG-01
  packet. ADM-002's dependency is ADM-001, and only the ADM-001 source evidence
  is relied on: baseline manifest; revalidation S3/S4 at fcf03c3, unchanged at
  b4ee8ef. Founder decision D-07 can confirm or withdraw this basis. Silence
  is not treated as approval.

Operator problem and expected visible result:
  Assist reads user documents without a field projection and filters secrets
  afterwards with its own denylist (SENSITIVE_KEYS). That denylist omits four
  fields that USER_SECRET_FIELDS forbids (mfa_pending_secret,
  mfa_recovery_hashes, mfa_trusted_devices, session_version). The account view
  returns them. SR-01 requires secret fields to be excluded at the query. After
  this packet:
  (a) every Assist user query fetches only an explicit field set;
  (b) no response contains a secret at any depth;
  (c) the support fields the Founder uses today are still returned.

Repository, branch, baseline SHA and target environment:
  rianray2012-coder/EquineSync-V5. New branch claude/admin-portal-p01a from
  origin/main at or after b4ee8ef. In-process tests with the fake database
  first, then local Mongo; staging (Gate D app-development) for one redacted
  response specimen per view.

Current source files and authoritative business rules:
  backend/core/platform_assist.py; backend/core/helpers.py:42-56
  (USER_SECRET_FIELDS); backend/core/horse_ledger_grants.py:579 (owner lookup,
  already projected); backend/tests/test_equinesync_admin_console.py:229-245.
  Rules: SR-01 (FD-2026-09-24-32); FD-2026-09-09-31 (Assist reaches any
  account, read-only, reason required, audited).

Inventory of Assist user queries at b4ee8ef (complete for core/platform_assist.py
and its one helper call):
  | # | Function / line | Query today | Fields used downstream | Required projection |
  | Q1 | search_accounts :129 | db.users.find({...}, {"_id": 0}) | _summary → USER_SUMMARY_FIELDS (:114) | inclusion of USER_SUMMARY_FIELDS only |
  | Q2 | account_view :144 | db.users.find_one({"id"}, {"_id": 0}) | whole row returned (scrubbed) | inclusion of ACCOUNT_VIEW_FIELDS (new allowlist, below) |
  | Q3 | horse_view :196 (trainer) | db.users.find_one({"id": trainer_id}, {"_id": 0}) | _summary → USER_SUMMARY_FIELDS | inclusion of USER_SUMMARY_FIELDS only |
  | Q4 | facility_view :227 (members) | db.users.find({"barn_id"}, {"_id": 0}) | MEMBER_FIELDS (:220) | inclusion of MEMBER_FIELDS only |
  | Q5 | horse_view → hlg.horse_owner_user (horse_ledger_grants.py:579) | already an inclusion projection | _summary | PRESERVE unchanged; assert it stays secret-free |
  Before building, the builder re-greps `db.users` and `users.find` across
  core/platform_assist.py and every helper it calls (including
  hlg.compose_granted_view) and adds any new hit to this table.

Projection contract (valid MongoDB):
  - Every Qn projection is INCLUSION-ONLY: {"_id": 0, f1: 1, f2: 1, ...}.
    MongoDB rejects mixing inclusion and exclusion except for _id, so secrets
    are kept out by never listing them, not by excluding them in the same
    projection.
  - A single helper builds each projection from its allowlist. At import, the
    helper asserts that the allowlist and USER_SECRET_FIELDS (plus
    password_hash, mfa_secret, totp_secret) do not intersect.
  - ACCOUNT_VIEW_FIELDS = USER_SUMMARY_FIELDS + support fields used today:
    account_status, email_verified, workspace, minor_status, mfa_enabled
    (boolean only), created_at, last_login_at, profile (the subdocument is
    allowed because the existing test reads profile.notes with Stripe ids
    redacted; the builder lists profile's keys from the test data and the
    profile writers, and records them).
  - scrub() stays as defence in depth: it also drops every USER_SECRET_FIELDS
    name and a trusted-device "hash" key at any depth. A response check alone
    is never accepted as proof of SR-01.

In scope:
  Q1–Q4 projections; Q5 preserved; scrub defence in depth; facility_view barn
  and subscription documents get explicit projections; a recorded inspection
  of hlg.compose_granted_view for user-document reads.
Explicitly outside this packet:
  ticket linkage (P01-B); audit durability (P01-E); who may call Assist
  (D-02 / P01-H); the operator UI (ADM-011).

Acceptance cases:
  query-level (new; primary SR-01 proof). A recording fake db.users captures
    each call's (filter, projection):
    QL-1 search, QL-2 account, QL-3 horse with trainer, QL-4 facility with
      members: each captured projection is inclusion-only, has _id: 0, and
      contains none of USER_SECRET_FIELDS, password_hash, mfa_secret or
      totp_secret.
    QL-5 the owner lookup's captured projection is unchanged from
      horse_ledger_grants.py:579.
    QL-6 a projection is never None or {} (that would mean every field).
    A local-Mongo variant runs the same views against FX-U-SECRET with a
    Motor command listener, or an equivalent, to capture the projection that
    actually reaches the server.
  response/log (secondary). Search, account, horse (FX-U-SECRET as trainer)
    and facility (FX-U-SECRET as member) views: no SENTINEL-* string in any
    body or in captured logs. Required support fields are present (email,
    role, role_status, memberships, horses, tickets list key, profile.notes
    with Stripe ids redacted).
  denial. AC-06-13 (no reason → 422); AC-06-01/02 (customer, Barn Admin → 403).
  regression. test_assist_strips_secrets_and_flags_minor_data still passes,
    and so does the rest of test_equinesync_admin_console.py.
  N/A with reason. retry/concurrency: read-only endpoints.

Data changes, migration/backfill and rollback:
  No data change. Rollback = revert the commit.
Actions already authorized:
  code + tests on the branch; local and staging test runs; a reviewable PR.
Actions requiring separate authority:
  merge and promotion (CLI merge SOP and promotion flow); deployment.

Builder deliverable: plan Section 13 template, including the captured
  projections (raw) for QL-1..QL-6.
Reviewer (Codex): checks the captured projections, not only the absence of
  sentinels; re-greps for any user query the inventory missed.
```
