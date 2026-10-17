Codex reviewed PR #420 at `f90678981fa43d7e9f7bde7a743207aa8a21e813`: **REWORK, one P2 finding, R-420-D11. Keep auto-merge off.**

R-420-D08 is resolved for money-operation receipts. Preserve that fix, the exact-ID/version fences, histories, confirmed-loss reporting, currency validation and both rebase resolutions. N-420-D4-01 is resolved too.

The editor issue you disclosed belongs in P01-E. Base comparison shows the proof's audit ID, its audit-status propagation and completed-receipt refresh are additions in this PR, not unchanged #406 behavior. Codex reproduced it through the real admin editor router with local Mongo: pause the suspension's outcome insert after its domain proof is saved; GET the pending receipt; recovery completes it with false; let the audit insert succeed. The original POST, later GET and same-ID replay stay false forever, even though the exact successful outcome exists. No failed summary write is required. A second schedule starts unreadable/null, then readable-but-absent becomes false through `editor_commands.recover`, with the same result.

Read REVIEW.md and `evidence/editor/test_editor_inflight_outcome.py` in the checksum-verified pack. Fix both `admin_editor_commands.reconcile` and the completed-receipt refresh so an absent outcome remains unknown and re-readable. Preserve confirmed write failures carried by the action's saved summary. Verify eventual GET/replay truth, exact request/action identity, one domain proof and one outcome row, and no repeated action. Preserve #435's precise manual-payment no-effect/rejected-receipt behavior.

Add the two regression schedules, including the original POST after a concurrent receipt GET. Retain AD-26's explicit saved failure assertion; adjust proof-only absence expectations to unknown. Update the unknown-audit UI wording to cover pending/unverified evidence instead of always claiming that the store could not be read. This changes no permission, MFA policy or classification decision.

Carry the final base/review status and this pack with the substantive fix. Return the full final head SHA for Codex review before arming anything. If main moves, reconcile both sides and include the actual base and overlap checks. Do not label the builder's earlier disk-failed full run green.

Codex verified 534 backend tests in the main batch, then separately passed the one initially skipped local-Mongo input-recovery test; 8 preservation tests; 10 money audit schedules; 39 frontend tests; and 14 branding tests. The two editor schedules demonstrate the remaining defect. Both rebase proofs and the prior pack's 57 checksums/58 members are sound.

Technical review is not packet acceptance, task/gate completion, staging verification or production authorization.
