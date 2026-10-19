# Codex technical review — PR #458

**APPROVED at `1bf21f315d3119eee8a512bfa3a4b1b59ff371d0`. No blocking findings.**

Review date: 19 October 2026. PR: https://github.com/rianray2012-coder/EquineSync-V5/pull/458
Base reviewed: `f2e898ffd6ba99a8ef45273b8f9bcc2cf5a8e6a0`.
Scope: all three commits, including D-09 coverage and out-of-hours response wording, D-08b, four scoped packets for five outside-router routes, and the stored #457 approval pack. This is technical approval of the records, not implementation or operational acceptance.

## Findings and conclusions

**D-09 is faithfully recorded as resolved policy.** The decision log (`APG_DECISION_LOG.md:48`) and pilot runbook (`docs/PILOT_SUPPORT_RUNBOOK.md:34`) retain the exact supplied sentence: “Urgent requests outside coverage hours: respond within 2 hours of 8am, and non-urgent during the following business day.” The runbook's urgent interpretation, by 10am Central on the next coverage day, follows the stated 8am plus two-hour rule. It does not recast a non-urgent request as due by 10am or silently define “business day.”

Ordinary coverage remains Monday through Sunday, 8am–7pm Central, with urgent first response within two hours and non-urgent within 24 hours; the outside-hours sentence supplies the separate rule for arrivals outside coverage. The decision log expressly records the interpretation of the Founder's “CST” as Central Time / America/Chicago. The four existing severity labels stay; urgent maps to the urgent tier, high/medium/low to the non-urgent tier. The former targets are explicitly superseded rather than silently changed. No backup, 24/7 service or committed future staffing date is invented. ADM-021 remains Planned, NOT_REVIEWED and NOT_RECORDED for acceptance. Resolving its policy inputs does not establish completed escalation or operational coverage.

Precision about the builder handoff: ADM-021 paraphrases the out-of-hours rule and points to the verbatim D-09 row; the exact full quotation is in the decision log and runbook. That is a faithful record, not a missing approval. “Business day” is retained as written. This review does not approve a specific holiday/weekend calendar, automated deadline engine or broader clock-pause behavior.

**D-08b preserves the approved implementation boundaries.** The filed record attributes the decision to the Founder in the builder session. Its normative body matches the previously supplied suggested message, as independently compared during this review. That comparison proves fidelity, not independent retrieval of the builder conversation. The records preserve current active-guardian authority, revalidation of the exact target at mutation, and no Founder/platform/barn-role override. Protective creation requires restriction plus private audit intent/outbox in one confirmed durable atomic commit; central delivery can remain pending without undoing confirmed protection. Withdrawal requires confirmed central sanitized intent first. Stable operation identity, uncertain outcomes, delayed visibility, replay after withdrawal, durable pending events, reason privacy and enforcement on covered communication paths remain explicit.

**P01-E3 through P01-E6 cover the five routes without expanding permission or changing the accepted build order.** E3 covers provider invoice automation; E4 facility Pulse visibility policy; E5 trainer purchase resync; E6 both guardian creation and withdrawal, with different acceptance cases. Canonical/editor/retry/shared-service paths are included for inventory and testing without automatically applying manual-operator authority to schedulers or customer workflows. All four packets are NOT STARTED under ADM-005 / APG-01. Privileged E3/E5 depend on P01-D and P01-H; customer-domain E4/E6 keep their own authority. F → D → E2 → H and the Codex-reviewed permission-matrix entry requirement before E2 are preserved.

**Tracking and history remain consistent.** Only ADM-005.status and ADM-021.status change in the backlog. All 54 task IDs remain unique and mapped to their assigned gates; no new task rows require gate registration. The gate register is byte-identical to base. The 18 October received decision pack stays unchanged and verifies 9/9 checksums. D-08b supersedes its older open-policy statement through a dated record. ADM-005 remains in progress; Founder acceptance of P01-E remains unrecorded.

## Nonblocking notes — next substantive records touch

- **N-458-01 — Pulse authority shorthand.** `docs/admin_portal/PACKET_P01-E4_ADM-005-outside.md:40`: use “a platform role alone, without the required facility-manager authority, is refused.” The current scope at lines 25–27 already states that a platform role is not a substitute. Do not implement a blanket denial of a valid facility manager merely because that person also holds a platform role.
- **N-458-02 — E6 prerequisite summary.** `docs/admin_portal/HANDOFF.md:94`: remove “only” from the E4/E6 merged-core summary or explicitly mention E6's demonstrated durable atomic commit on the supported topology. E6 lines 34–39 already impose that prerequisite and the handoff directs readers to those packet prerequisites; the summary does not waive it.

Neither note requires changing this approved head. Include the tidy-ups with the next substantive records touch, and preserve the approved head for the merge process. The duplicated closing sentence in HANDOFF line 95 is cosmetic. No separate pack-only or cosmetic-only commit is requested.

## Independent validation

| Check | Result |
|---|---|
| Exact diff from base | 25 files, all docs; 10 authored records plus 15 approval-pack members; backend/frontend unchanged |
| #457 merge identity | `f2e898f` tree equals approved `78c3ab7` tree |
| Backlog/gates | 54 unique tasks, complete gate membership, only two status cells changed, CSV CRLF preserved |
| Authored whitespace/conflicts | clean with CRLF allowance; review archives excluded from whitespace check |
| Local focused tests | **20 passed, 0 failed, 0 skipped**: 7 service/doc guards, 5 pilot-runbook tests, 8 store-lifecycle regressions |
| Stored #457 approval pack | **14/14 checksums**, all **15 members byte-identical** to the reviewer's resident pack |
| Delivered prior ZIP | iCloud dataless placeholder; fresh ZIP byte comparison could not complete; no ZIP rehydration claim |
| Prior Founder decision pack | **9/9 checksums**, unchanged from base |

The local tests ran from an immutable extraction of the reviewed commit, with a clean environment and dedicated local test database name. No staging, production, customer, mail-provider or payment-provider operation was performed. Full application suites and the RF19 artifact suite were not rerun locally. The builder's previously reported RF19 baseline failures are not re-labelled as passing by this review. Two independent scoped reviews are included; the primary reviewer adjudicated the final verdict.

## GitHub state and merge conditions

Snapshot retrieved at `2026-10-19T08:06:57.933802+00:00`: head and base/main still match the reviewed SHAs, PR OPEN and MERGEABLE, auto-merge off, GitHub review required. Required checks are not yet all green: Backend known-failure non-regression gate remains pending at the saved snapshot. Frontend component tests and both Vercel entries also show success in the saved rollup.

This technical approval does not mean the merge conditions have all passed. Before arming, the builder must recheck the full head SHA, base/main, required checks and any new feedback. Wait for required checks to pass; then follow the standing pinned squash-auto-merge process and the Founder's GitHub approval last. If the branch or its integration base changes, return the resulting head for review rather than carrying this approval forward. After merge, verify the merged tree equals this head and record the actual SHA.

## Authority boundary

This review does not constitute Founder acceptance of P01-E or the new packets, completion of ADM-005 or ADM-021, APG-01 closure, runtime enforcement of D-08b, staging verification, deployment, or permission to execute the five actions live. No GitHub approval, comment, auto-merge change or merge was made by Codex.
