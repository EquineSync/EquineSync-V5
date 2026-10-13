# Build packet P01-I: horse-view minor-owner flag (finding F-P01A-1)

```text
Gate: APG-01 / review checklists RV-B, RV-H, RV-04, RV-07, RV-08
Task: ADM-002 follow-up (Assist sensitive-read correctness) / packet P01-I
Owner: Claude Code builds; Codex reviews. Accountable: Founder.
Status: PLANNED. Not started; not bundled into P01-A (reviewed and merged as #400).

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
  MI-4 unknown or missing minor_status: behaviour recorded (expected false
       under the current rule; state it explicitly).
  MI-5 continued secret exclusion: the owner lookup's captured projection is
       still inclusion-only, with no USER_SECRET_FIELDS / SENSITIVE_KEYS, and
       no SENTINEL value appears in the response, audit or logs.
  MI-6 real-MongoDB variant: the command listener shows the new projection;
       the minor flag is true for the minor owner.
  Regression: P01-A tests, test_equinesync_admin_console.py, any test of
       horse_owner_user's other callers.

Data change: none. Rollback: revert the commit.
Authority: build/review under the standing build assignment; merge per the
  Founder's auto-merge instruction after Codex review and GitHub approval.
```
