# EquineSync APG-00 — Codex re-review

13 October 2026. **Recommendation: READY_FOR_FOUNDER_ACCEPTANCE.** No blocking technical findings remain from R-01–R-09 at the reviewed revision. Two minor wording corrections are listed below. They do not block the design recommendation or require another full design-review cycle.

This recommendation concerns APG-00's baseline, scope, fixture definitions and work packets. It does not mark APG-00 PASSED, accept the scope on the Founder's behalf, approve a GitHub review, authorize merge/deployment, or verify an implemented Assist repair.

## Review identity

| Item | Verified value |
|---|---|
| Pull request | [#399 — APG-00: admin portal baseline, scope and decisions](https://github.com/rianray2012-coder/EquineSync-V5/pull/399) |
| Branch | `claude/admin-portal-apg-00` |
| Reviewed commit | `efe7ab1bd098b4b1f4deabd58bedeb79a2a13819` |
| Correction diff | `2f5efc601f3c3816b11c491e03f6d5d4529160e1..efe7ab1bd098b4b1f4deabd58bedeb79a2a13819` |
| Underlying application baseline | `b4ee8ef212037ed97bfa741d1f0578bac00e7444` |
| Original reviewed documents | 18 files; SHA-256 `a5fca9adc5d31b8a121f9f203177b079bb3d3f6a309cc005607e3a45675b7c37` |
| Corrected documents | 24 files; SHA-256 `bfb2d49d85d29b07bf64c380199f2dd982dd6f46efdbe691f2a76351bfb8fe4f` |
| Repository state | Clean when checked; no repository changes made by Codex |

Both document hashes were recomputed from committed contents using the previously supplied sorted path/content-hash method. The corrected files on disk matched the reviewed commit. The companion evidence file records individual hashes and check results.

## Findings resolved

| Finding | Re-review disposition |
|---|---|
| R-01 — Assist query protection | Resolved. The packet inventories all four direct user queries and preserves the existing projected owner lookup. It specifies valid inclusion-only projections, query-level capture/assertions, local-Mongo confirmation and response/log regression checks. These remain requirements for P01-A implementation. |
| R-02 — MRR fixture eligibility | Resolved. Fixture provenance is separate from simulated customer population. Eligible simulations are isolated to a test harness; shared-environment fixtures remain excluded. The fallback input is explicit. Independent arithmetic confirms 47,490 cents plus 4,999 fallback = 52,489 active MRR, with 9,999 past due separately. |
| R-03 — Grant-restoration scope | Resolved. The first diagnosis scenario remains read-only. Grant restoration is a separately proposed packet requiring task assignment and grant/consent policy under D-14. It does not silently extend ADM-017. C-06 correctly records the ambiguity in the original plan's scenario mapping. |
| R-04 — Platform route inventory | Resolved. Today Pulse is included, its scope is described, and the inventory boundary/cross-cutting exceptions are documented. The matrix has 100 unique method/path rows with 12 fields each. |
| R-05 — Auditor denial expectations | Resolved. Current retention dry-run permission is separated from apply behavior and proposed restrictions; mixed customer/platform behavior is no longer covered by a false blanket method rule. |
| R-06 — Guardian/barn preservation | Resolved. The proposed platform restriction explicitly preserves the guardian and authorized barn branches. Effective-barn scope and rejection of an unauthorized active-barn header are recorded. |
| R-07 — Evidence classification | Substantively resolved. The canonical record accurately separates mixed local checks, fake-database behavior, mocked audits and unverified deployed workflows. One residual environment-label wording note remains below. |
| R-08 — Assigned roles | Resolved. All 52 working tasks assign Claude Code to implementation and Codex to review; all ten gate records assign Codex review. The explicit Founder assignment is sufficient authority for this role split. Not having a copy of the Revision 3.1 text is not an additional blocker. |
| R-09 — Review identity/provenance | Resolved. The reviewed predecessor and corrected documents are committed and hash-identified. The original Codex review is preserved byte-for-byte with checksums; the earlier Claude reviews remain historical. The builder correctly retained REWORK pending this re-review. |

D-01's income/subscription identity join is now explicitly unresolved and blocks publication of that combined metric. R-12/R-13 provenance limitations are recorded. These do not block the bounded read-only design or urgent Assist repair.

## Two nonblocking wording notes

**N-01 — P3: Describe the rounding comparison as a controlled calculation.** In [APG-00_FIXTURES.md:99](/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00/docs/admin_portal/APG-00_FIXTURES.md:99) and [HANDOFF.md:16](/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00/docs/admin_portal/HANDOFF.md:16), replace “current-code headline” with “applying the current helper's half-to-even rounding to this proposed eligible cohort yields 52,488 cents.” Existing surfaces also differ in normalization, status and exclusion rules, so 52,488 is not a verified current-dashboard result. Claude Code owns this wording correction.

**N-02 — P3: Qualify the remaining environment labels.** The four APG-00 task rows and APG-00 gate row still say “no runtime environment exercised” in `verified_environment`. Replace that with “No deployed runtime environment exercised; local test environments and runs recorded in APG-00_REVIEW.md.” The canonical test description is already clear, so this is consistency work. Claude Code owns the correction.

Record these narrow edits with the next review-record update and preserve the original reviewed revision. Apply an impact assessment and the relevant checks to the resulting diff; substantive changes require renewed technical review. These wording notes do not reopen the resolved design findings.

## Verification and its limits

- Codex reran the same two focused modules: **14 passed, zero failures**, in an isolated offline environment with shared `conftest` startup disabled, fake-database handler tests and no provider credentials or real database connection. The result is separate from builder run C.
- The original pack checksums passed **5/5**; stored Codex-review checksums passed **5/5**. The preserved Codex evidence JSON is byte-identical to the delivered original.
- All 52 task IDs, acceptance criteria, dependencies and gate assignments remain unchanged. Gate/task dependency fields were preserved. The matrix parses as 100 unique rows.
- The only changed test logic is one exact evidence-file addition to the naming guard's allowed-file set. Existing entries and the guard's checks remain intact. This is a justified documentary false-positive exception, not a bypass of application authorization or secret-protection tests.
- All six listed PR checks/statuses reported success at the reviewed head, including backend collection, backend known-failure non-regression, frontend component tests/build and Vercel checks. A passing known-failure gate does not mean every backend application test passed. [PR check results](https://github.com/rianray2012-coder/EquineSync-V5/pull/399/checks)
- PR #399 was OPEN and MERGEABLE, with `REVIEW_REQUIRED` / `BLOCKED` still reported by GitHub. This local technical recommendation does not fulfill GitHub's approval requirement automatically. No approval, merge or PR comment was submitted by this review.

No end-to-end, staging, production, MFA, durable-audit or repaired-Assist behavior was verified by this re-review. No application/runtime files were changed by the corrections, and Codex left the repository unchanged.

## Decisions and next steps

1. **D-11:** I recommend accepting the corrected APG-00 scope and first read-only support scenario. Actual Founder acceptance must still be recorded.
2. **D-13:** I recommend the initial Founder admin portal be supported and verified in the web browser. Native build identities remain unknown/outside that bounded acceptance; existing native access is not thereby disabled or verified.
3. **D-07:** The corrected P01-A can proceed on its separate branch under the recorded immediate-secret-repair basis. This review supports that bounded build/review work; it grants no merge/deployment authority and does not depend on a new confirmation loop.
4. **D-14:** Keep grant restoration as a separate future packet rather than extending ADM-017 implicitly. Task/policy assignment can remain deferred and does not block APG-00's read-only scenario or P01-A.
5. **D-12:** The document PR is technically ready for the ordinary approval/merge process, subject to the current head, required GitHub checks/reviews and actual merge authority. Founder acceptance of APG-00 and permission to merge the document PR remain distinct records.

Claude Code should record this Codex recommendation, address N-01/N-02 during that record update, preserve all historical review evidence, and bring the implemented P01-A diff and required projection evidence to Codex for its next code review.
