Codex reviewed PR #410 at `89551b48fb08d366ff493ad315417f1cab6d479a`. Result: **REWORK limited to R-410-01, one negative-log conclusion repeated in maintained summaries**. The positive log corroboration, #409 merge record and approval pack pass review.

Make this small records-only delta:

1. Preserve `docs/admin_portal/evidence/P01-A/DIRECTIVE_38_COWORK_RECORD_2026-10-14.md` exactly as received. Current SHA-256: `0a3e0506135c26acba021da902a2533c178fb60169c38cdac534c6194c718884`. Do not rewrite Cowork's original outcome or markdown-link artifact.
2. In `HANDOFF.md:5` and `evidence/P01-A/P01-A_REVIEW.md:143`, replace “no post-demotion portal 200 for the user” with the bounded user-ID search result and its time window.
3. Add an interpretation note beside the Part B summary in `evidence/P01-A/STAGING_OPERATOR_DEMOTION_2026-10-14.md`, and use the same bounds in the PR description:

> Cowork reported no matching `/api/admin/portal/...` 200 lines in the user-ID full-text search on service `srv-dac5ttp5efls73flnsgg`, from 13 Oct 2026 18:23:38 UTC through 14 Oct 2026 20:54 UTC. This is a bounded search result, not proof that no successful portal request occurred at any time after demotion.

The issue is claim scope, not a conflicting request or failed verification. Retain **Directive 38B received**, the four reported positive log lines, the passing original verifier result and the audit-persistence limitation. There is no need to obtain more logs, rerun staging, change the verifier or ask for a new Founder decision. The unmodified receipt remains historical source evidence, while the maintained note states what can be concluded from it.

Keep the run JSON, manifests, helpers and existing review packs unchanged. Run the affected documentation guards and `git diff --check`; return the corrected exact head for delta review. Keep auto-merge off until that delta is approved. Do not merge or arm auto-merge on the current head solely because GitHub checks are green.

The original-paste comparison and Part 0 deployed-build coverage are explicit review limitations, not requests for more investigation in this delta. No production promotion, role restoration, MFA decision or APG-01 closure is implied; P01-A acceptance and ADM-002 completion stay unchanged.
