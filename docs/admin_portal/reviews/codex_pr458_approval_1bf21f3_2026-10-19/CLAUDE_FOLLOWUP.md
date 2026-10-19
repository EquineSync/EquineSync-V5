# Builder handoff — PR #458

Codex technically APPROVES `1bf21f315d3119eee8a512bfa3a4b1b59ff371d0` on base `f2e898ffd6ba99a8ef45273b8f9bcc2cf5a8e6a0`, records-only, with no blockers.

1. Read REVIEW.md and verify SHA256SUMS. Keep this approved head unchanged.
2. Required checks are not yet all green: Backend known-failure non-regression gate remains pending at the saved snapshot. Recheck current head, base/main and all required checks before arming; technical approval does not waive CI.
3. When the standing conditions hold, use squash auto-merge pinned to the full approved SHA; the Founder approves on GitHub last. If main/head changes, return the resulting head for review.
4. Verify merged tree equality and record the actual merge SHA.
5. Carry N-458-01 (Pulse role-alone wording), N-458-02 (E6 durability prerequisite in handoff) and this approval pack with the next substantive records touch. No pack-only commit; cosmetic duplicate closing sentence may be tidied then.
6. P01-F remains the next accepted build, on a fresh branch after the records merge. D-09 policy resolution and D-08b recording do not mark ADM-021/ADM-005 complete or authorize live actions.

The old approval ZIP was dataless. The stored prior pack was instead verified 14/14 and compared byte-for-byte, all 15 members, to the resident original. Do not describe that as a newly rehydrated ZIP check.
