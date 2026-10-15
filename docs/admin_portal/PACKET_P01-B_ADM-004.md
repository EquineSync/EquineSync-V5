# Build packet P01-B: account-to-ticket linkage (ADM-004, finding S5 / E-07-6)

```text
Gate: APG-01 / review checklists RV-02, RV-B, RV-D, RV-H, RV-I, RV-04, RV-05, RV-07, RV-08
Task: ADM-004 Repair account-to-ticket linkage and canonical identity
Owner: Claude Code builds; Codex reviews. Accountable: Founder.
Status: BUILT 14 Oct 2026 on the Founder's instruction of 14 Oct ("proceed with
  P01-B under its existing packet, with Codex review before merge"); in Codex
  technical review. Packet row: APG-00_FIXTURES.md §3 (P01-B, small / medium).

Problem (APG-00 finding S5, entity map E-07-6):
  The one live intake path, POST /api/support/tickets (routes/support.py:122,
  the pilot support form in frontend/src/pages/Support.jsx), stores the
  requester as submitter_user_id, and the admin support roster and detail read
  that field. core/platform_assist.account_view joined support_tickets on
  user_id, created_by_user_id and requester_user_id, which no writer sets, so a
  person's tickets never appeared on their account (fixture FX-T-NEW).

Acceptance criteria (APG_BACKLOG.csv ADM-004):
  A ticket from each supported intake path appears once in the correct account
  timeline; legacy field mapping documented; unrelated account tickets excluded.

Scope (smallest change):
  core/platform_assist.py gains the requester rule and uses it in account_view:
    TICKET_REQUESTER_FIELD = "submitter_user_id"           (canonical; the only
                                                            field any writer sets)
    TICKET_REQUESTER_LEGACY_FIELDS = ("user_id", "created_by_user_id",
                                      "requester_user_id")  (read, never written)
    ticket_requester_id(ticket): the canonical field, else the first legacy
      field that is set; None when none is.
    tickets_for_user(db, user_id): one $or query over the four fields, then
      keeps a row only if ticket_requester_id(row) == user_id, so a row whose
      canonical field names someone else is not theirs even when a legacy field
      says otherwise. Projection {"_id": 0} and the 200-row cap are unchanged.
  Nothing else changes: no writer, no admin support route, no response shape.

Legacy field mapping (documented here and in the module):
  | field              | written by                     | read as          |
  | submitter_user_id  | routes/support.py (live)       | canonical        |
  | user_id            | no current writer (older rows) | legacy alias     |
  | created_by_user_id | no current writer (older rows) | legacy alias     |
  | requester_user_id  | no current writer (older rows) | legacy alias     |
  Precedence when several are present: canonical, then the legacy order above.

Acceptance cases (backend/tests/test_assist_ticket_linkage_p01b.py):
  TL-1 FX-T-NEW: a ticket created through the real support router appears
       exactly once on its requester's account view (real admin-portal router).
  TL-2 FX-T-OTHER: a same-named other person's ticket is absent from the first
       account and present once on the other.
  TL-3 a legacy row carrying only user_id / created_by_user_id /
       requester_user_id appears once on the right account (three cases).
  TL-4 canonical + legacy for the same person: once; canonical naming someone
       else: excluded from the legacy-named account, present on the canonical.
  TL-5 the read: a single $or over the four fields with {"_id": 0}; no _id in the
       response; scrub still redacts Stripe-shaped ids in ticket text.
  TL-6 real MongoDB: the same rows, the command listener shows the filter, each
       expected id once, excluded rows absent.
  TL-7 ticket_requester_id precedence table.
  Regression: test_equinesync_admin_console.py (pins a legacy user_id ticket on
       its account), P01-A tests, admin-portal / assist / support suites.

Out of scope (later packets): the chronological account timeline (ADM-012);
  exposing a requester on legacy rows in the admin support roster; any change to
  what the writer stores. Data change: none. Rollback: revert the commit.
Authority: build/review under the standing build assignment; merge per the
  Founder's auto-merge instruction after Codex review and GitHub approval.
```
