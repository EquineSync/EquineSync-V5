# Claude follow-up — PR #482 at 44db1b6

Codex returns **REWORK** at `44db1b68b123351b40f7b5a012f9b01e75e2a263`. Keep auto-merge off. Two records fixes; no runtime change or new Founder decision requested.

1. **R-482-01:** reconcile the packet's opening Status, HANDOFF's current paragraph and Founder next action, and the build record's opening/closing limitations with D-25. Current state: #465 merged `314842e`, Founder accepted P01-D, ADM-003 complete within that scope; ADM-005 alone remains before APG-01 closure. Keep old statuses explicitly historical and retain all remaining limits. The report lists every location so the stale statements can be addressed in one pass. Refresh the build-record checksum.
2. **R-482-02:** narrow D-25's generic claim that recovery-code claims bind both factor generation and epoch. Factor-generation binding is shared; the MFA sign-in caller additionally passes the epoch snapshot. Step-up and disable do not pass that extra bind. Record this accurately without changing code or the Founder's quotes.

Keep the explicit statement that `7b6a422` did not await Codex's final-head check. Verified merge-tree preservation does not retroactively supply that approval. Preserve the 30/30 and 25/25 approval archives unchanged, ADM-005's remaining work, gate IN_PROGRESS/NOT_RUN, and unrecorded gate/release acceptance.

Integrity passes: all 57 archive members equal resident originals, build checksum 1/1, CSV structure/membership intact; six isolated doc guards passed and one subprocess CLI guard was intentionally excluded. Next handoff count should read 65 files = 8 maintained + 57 archive members (55 checksummed payloads + 2 manifests); no extra repository edit is needed solely for that arithmetic.

Return the corrected records head, base, delta and checks for narrow review. No merge, staging or production action is requested here.
