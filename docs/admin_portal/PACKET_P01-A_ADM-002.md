# Build packet P01-A: Assist secret exposure (ADM-002)

```text
Gate: APG-01 / review checklists RV-02, RV-B, RV-H, RV-04, RV-07, RV-08
Task: ADM-002 / packet P01-A
Status: READY TO START once APG-00 is PASSED, or earlier under decision D-07 (proposed)

Operator problem and expected visible result:
  An Assist account read (GET /api/admin/portal/assist/accounts/{id}?reason=…)
  returns mfa_pending_secret, mfa_recovery_hashes, mfa_trusted_devices (with
  device hashes) and session_version, which the shared USER_SECRET_FIELDS set
  forbids everywhere else (SR-01). After this packet the same read returns the
  support fields the Founder needs and none of those secrets at any depth.

Repository, branch, baseline SHA and target environment:
  rianray2012-coder/EquineSync-V5; new branch claude/admin-portal-p01a from
  origin/main at or after b4ee8ef; local in-process tests, then staging
  (Gate D app-development) for the redacted response specimen.

Dependencies complete and evidence references:
  ADM-001 (APG-00_BASELINE_MANIFEST.md); revalidation S3/S4
  (APG-00_REVALIDATION.md); fixture FX-U-SECRET (APG-00_FIXTURES.md).

Current source files and authoritative business rules:
  backend/core/platform_assist.py:68-84 (SENSITIVE_KEYS, scrub), :114-121
  (USER_SUMMARY_FIELDS, _summary), :143-183 (account_view, full-row read at :144),
  :188-260 (horse and facility views); backend/core/helpers.py:42-56
  (USER_SECRET_FIELDS, DEV-24-01); backend/routes/auth.py:189 (one serializer,
  one denylist); tests backend/tests/test_equinesync_admin_console.py:229-245.
  Rules: SR-01 (FD-2026-09-24-32) "excluded at the query, never post-filtered";
  FD-2026-09-09-31 Assist scope (reach any account; read-only; reason; audit).

In scope:
  1. account_view reads users with an explicit projection: an allowlist of the
     support fields (identity, role/platform_role, role_status, account_status,
     email_verified, workspace/barn ids, minor_status, timestamps, mfa_enabled
     as a boolean, profile) AND excludes USER_SECRET_FIELDS at the query.
  2. scrub() also removes every USER_SECRET_FIELDS name and a trusted-device
     "hash" key at any depth (defence in depth; the query exclusion is primary).
  3. facility_view: the barn and subscription documents get explicit
     projections, not whole documents.
  4. Inspect hlg.compose_granted_view output for secret-bearing user keys and
     either confirm clean (with a test) or project it.
Explicitly outside this packet:
  ticket linkage (P01-B), audit durability (P01-E), UI redesign of the raw JSON
  view (ADM-011), any change to who may call Assist.

Acceptance cases:
  success   AC-06-12: SUP reads FX-U-SECRET with a reason → 200; none of the
            SENTINEL-* strings appear anywhere in the body; required support
            fields present (email, role, role_status, memberships, horses,
            tickets list key, profile.notes with Stripe ids redacted).
  denial    AC-06-13 (no reason → 422); AC-06-01/02 (customer, Barn Admin → 403).
  failure   facility and horse views for a barn/horse linked to FX-U-SECRET also
            contain no sentinel; logs captured during the test contain no sentinel.
  regression existing test_assist_strips_secrets_and_flags_minor_data still passes.
  N/A       retry/concurrency: read-only endpoint (reason recorded).

Data changes, migration/backfill and rollback:
  No data change. Rollback = revert the commit.

Actions already authorized:
  code + tests on a branch; local and staging test runs.
Actions requiring a Founder decision:
  D-07 (start before APG-00 acceptance); merge and promotion follow the
  existing CLI merge SOP and promotion flow (not authorized by this packet).

Builder deliverable: as plan Section 8 template.
Reviewer: separate session with the Section 13 reviewer prompt; must grep the
  raw response specimen for every sentinel, not trust the builder's summary.
```
