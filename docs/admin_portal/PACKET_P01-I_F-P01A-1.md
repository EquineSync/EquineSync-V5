# Build packet P01-I: horse-view minor-owner flag (finding F-P01A-1)

```text
Gate: APG-01 / review checklists RV-B, RV-H, RV-04, RV-07, RV-08
Task: ADM-002 follow-up (Assist sensitive-read correctness) / packet P01-I
Owner: Claude Code builds; Codex reviews. Accountable: Founder.
Status: COMPLETE. Built 14 Oct 2026 (revision 2: Codex R-D01 applied); Codex APPROVED at
  97e7f54 (#411); merged as 4b5af4c (tree identical to 97e7f54); Founder accepted
  14 Oct 2026 within the reviewed scope and documented local-test limitations (D-17).
  Change: minor_status added to horse_owner_user's inclusion projection (one
  field); classification policy untouched. Tests: backend/tests/
  test_assist_horse_minor_owner_p01i.py (MI-1..MI-6); P01-A QL-5 and the
  real-server assertion updated to add only minor_status. Evidence:
  docs/admin_portal/evidence/P01-I/. Not bundled into P01-A (#400).

Dependency (when it must be done):
  Required BEFORE (a) APG-01 closes and (b) ADM-011 (APG-02 unified customer
  workspace) or any other claim that the broader sensitive-read workflow is
  complete. It does not block P01-A's staging evidence. It needs no open
  Founder decision.

Problem (found by the builder during P01-A, confirmed by Codex):
  core/horse_ledger_grants.py:579 horse_owner_user() projects
  {_id, id, role, barn_id, email, full_name}, with no minor_status.
  platform_assist.horse_view computes includes_minor_data =
  _is_minor_data(owner) from that projected row, so it is always false for a
  minor owner. That flag drives both the Assist UI warning and the audit
  classification recorded for the read (routes/admin_portal/assist.py:64-65).
  The defect predates P01-A; P01-A deliberately left this helper unchanged.

Classification policy is NOT changed by this packet (Codex R-D01). Current
_is_minor_data on a present owner row:
  minor_13_to_17, under_13, explicit unknown -> true; adult -> false;
  absent / null / empty -> false.
Any change to that policy is a separate Founder decision, not part of P01-I.

Proposed change (smallest):
  Add minor_status to the owner lookup's inclusion projection. Alternatively,
  have horse_view fetch the owner through platform_assist's own
  SUMMARY_PROJECTION + minor_status. Do not widen the projection beyond
  that. The one other caller is core/horse_ledger_grants.py:627;
  check it for any behaviour change before choosing.

Acceptance cases (all with projection-respecting fakes; the _RichDB fake
ignores projections, so reuse the P01-A recording wrapper):
  MI-1 minor owner (minor_status "minor_13_to_17"): horse view response
       includes_minor_data == true.
  MI-2 the captured audit metadata for that read has includes_minor_data == true.
  MI-3 adult control (minor_status "adult"): response and audit flags are false.
  MI-4a explicit minor_status "unknown" (a defined status, core/minor_safety.py:22):
       response AND audit includes_minor_data == TRUE. The current classifier
       (platform_assist._is_minor_data, :105-107) treats any non-empty status
       other than "adult" as minor data; this packet must preserve that.
  MI-4b absent, null or empty minor_status on a present owner row: response
       and audit flags == false (current behaviour).
  MI-4c "under_13": response and audit flags == true.
  MI-5 continued secret exclusion: the owner lookup's captured projection is
       still inclusion-only, with no USER_SECRET_FIELDS / SENSITIVE_KEYS, and
       no SENTINEL value appears in the response, audit or logs.
  MI-6 real-MongoDB variant: the command listener shows the new projection;
       the minor flag is true for the minor owner.
  Projection assertions: if the shared owner helper's projection is
       extended, deliberately update the P01-A expected projection in QL-5
       (OWNER_LOOKUP_PROJECTION) and in the real-server test to add ONLY
       "minor_status". Keep both assertions and all secret checks; do not
       delete or loosen them.
  Regression: P01-A tests, test_equinesync_admin_console.py, any test of
       horse_owner_user's other caller (horse_ledger_grants.py:627).

Data change: none. Rollback: revert the commit.
Authority: build/review under the standing build assignment; merge per the
  Founder's auto-merge instruction after Codex review and GitHub approval.
```
