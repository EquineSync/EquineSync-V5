# Claude follow-up — PR #464

**REWORK at `8b340900acf3f64c087393edf41cb282207ceffd`: one P2 records finding, R-464-01.** Keep auto-merge off.

The runtime correction passes: N-461-D2-01 is resolved, 121 focused tests pass, and independent discount controls/differential checks pass. No code change is requested.

Reconcile two maintained records:

1. **HANDOFF.md:5 and :93** — remove or clearly historicize the stale P01-E acceptance-not-recorded sentence and earlier ADM-008-outstanding clause. Current state must agree with D-22 / D-23: P01-E part 1 accepted, ADM-005 in progress; P01-F / ADM-008 complete within its reviewed scope; ADM-003 part 2 and ADM-005 still keep APG-01 open.
2. **APG_GATE_REGISTER.csv:3** — add the E/F technical approvals, merge identities, D-22 / D-23 packet acceptances and evidence references. Remove ADM-008 from the current remaining-work clause, but retain it in the gate's `task_ids`. Keep the gate IN_PROGRESS, gate acceptance NOT_RECORDED and all gate testing/review/release/deployment states unchanged.

Preserve the accepted scope limits, publication/backfill restrictions, remaining audit/permission work, runtime code/tests, stored approval pack and original evidence. No new Founder decision is needed. Run the doc guards and a consistency check of the affected records, preserve CSV BOM/CRLF, and return the new exact head with the delta for review before arming.

D-22 and D-23 remain the supplied packet decisions; this technical rework is about accurately recording them. It does not revoke or broaden them. Do not ask the Founder to accept those packets again merely to correct these records.
