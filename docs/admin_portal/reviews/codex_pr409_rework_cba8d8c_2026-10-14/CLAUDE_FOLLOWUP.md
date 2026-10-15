Codex reviewed PR #409 at `cba8d8c64e0e1b368dc5e9a9563b8d44cc699944`. Result: **REWORK limited to one audit-evidence sentence**. The stored functional verification evidence passes. Keep auto-merge off while making this small records-only correction.

In `docs/admin_portal/evidence/P01-A/STAGING_OPERATOR_DEMOTION_2026-10-14.md:30`, resolve R-409-01 by replacing the sentence ending “each with its audit row” with:

> It makes bounded authentication writes: one sign-in and the sign-out of exactly that session. Both authentication routes attempt audit writes; this verifier run did not check whether those audit rows persisted.

The authentication audit writer catches insertion failures. Successful authentication responses do not prove persisted audit rows, and the 18-check verifier did not inspect them. Widening the evidence collection is unnecessary: the bounded wording resolves the finding.

Two nonblocking wording improvements can be included in this same delta:

- At line 44, say “The run left no new active refresh session of its own.” This preserves the distinction between revoked refresh rows and an access JWT's remaining validity. No logout behavior change or logout-all is requested.
- Identify archived `demote.sh` as the retained helper snapshot with the newline correction already present. Do not imply it is byte-for-byte the earlier failed-run version. Preserve the historical failed verification and later successful run as separate events.

Keep the stored run JSON, original manifests, helpers and previous review packs unchanged. Add this review pack as immutable review history if that is the existing records workflow. Keep Cowork Directive 38B pending unless its actual receipt arrives. Its arrival is not a prerequisite for this wording correction, and HTTP log lines alone would not prove authentication audit-row persistence.

Run the affected documentation guards and `git diff --check`, commit the records delta, and return its exact head for delta review. Do not rerun the verifier, access credentials, restore a role, alter sessions, query staging audit records or broaden application changes for this finding. No new Founder decision is needed for these edits. Keep D-03, P01-I and APG-01 open, and preserve P01-A acceptance / ADM-002 completion.

This handoff is the review response, not a GitHub approval, merge instruction or live-environment authorization. After the corrected head passes delta review, resume the already established merge process with required GitHub checks and approval enforced.
