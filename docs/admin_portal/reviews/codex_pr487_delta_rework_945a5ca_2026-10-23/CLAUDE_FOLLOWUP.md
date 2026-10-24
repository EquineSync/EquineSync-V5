# Return to Claude — PR #487 at 945a5ca

REWORK. Keep auto-merge off. GitHub's recorded approval and green CI do not close this technical review.

Seven blocking areas:
1. R-487-D01 (P1): current authorization and no new side effects on replay. Suspend replay revokes new sessions for an actor now denied fresh suspension; completed KYC replay rolls its pointer back.
2. R-487-D02 (P2): reconcile from the original claim's inputs and initiating actor, not the next request. The original fee ledger is currently fabricated from the later payload.
3. R-487-D03 (P2): atomically fence every delayed/repeated effect, including scalar sets.
4. R-487-D04 (P2): establish one durably stored plan and fence expired owners; zero-match lease writes are not success.
5. R-487-D05 (P2): reconcile the full eligible sibling inventory; twenty old no-ops must not hide uncertainty.
6. R-487-D06 (P2): fixed reset scope/progress or held uncertainty; retry must not delete post-reset records.
7. R-487-D07 (P2): persist a confirmed no-effect result for the admin editor's refused intent so its UI can safely recover. Do not broadly replay old pending commands.

Carry N-487-D01 claim-data wording/minimization and N-487-D02 sanitized rewrap continuation receipt with the substantive repair. The original audit-history deletion, route-count/read-coverage corrections and rewrap-counter shape are verified fixed.

Use REVIEW.md's complete acceptance matrix. Do not weaken decisions, privacy, permissions or held-uncertainty semantics. No new Founder decision is needed to repair these existing contract gaps. Return measured evidence and the exact new head/base for review. Coordinate any needed shared generic editor change before authoring: core/editor_commands.py register_editor_command.command/recover; admin-specific core/admin_editor_commands.py install.execute/reconcile. No such source change was made by this reviewer.
