Codex reviewed PR #420 at `e0fa08c6a7e9abd6818849f9d2fae26c36cd2d2a`: **REWORK, one P2 correction remains. Keep auto-merge off.**

Read REVIEW.md and verify SHA256SUMS in the attached pack. R-420-D03 and R-420-D10 are resolved; the three earlier D08 identity/history/CAS schedules and the HTTP-status note pass. Preserve them.

R-420-D08 is now narrowed to GET permanently caching temporary audit-row absence. The included `evidence/audit/repro_inflight_get_caches_false.py` reproduces both the original-attempt and reconciliation versions. Pause the outcome insert after the exact-ID/null declaration; GET persists false; allow the outcome to persist, lose only the final summary write; later GETs and replay stay false and do not reread, although the direct response says true. Reconciliation is already `succeeded` before the outcome insert, so a state-only guard is insufficient.

Make an absence-only GET remain unknown or eligible for another exact-ID read until it can establish the final outcome. Preserve identity and lease fences, explicit histories, and confirmed audit-loss reporting. Add regression coverage for both schedules and eventual truthful GET/replay, with one provider effect. Adjust AD-39/AD-41 assertions where they conflate a confirmed write failure with an absent row observed before completion. Do not widen the policy or route-classification scope.

Also correct N-420-D4-01 in the next substantive records update: the archived pack has 57 checksummed files plus SHA256SUMS, 58 members total. Its `.pytest_cache/README.md` is checksummed, not outside the sums. Preserve all original bytes.

Main moved during review to `fd0b28a3dfa65c2eaadff014c5c7853c70769c04` (#435); #420 is now conflicting. Reconcile the corrected branch onto current main, paying particular attention to `backend/core/editor_commands.py`, `backend/tests/test_refund_void_credit_authority.py`, and `frontend/src/hooks/useRegisteredEditor.js`. Preserve both #435's recovery behavior and P01-E's audit reporting. Return the final full head SHA and delta/rebase proof for Codex review before arming anything. If #419 or another PR moves main again, report the actual base and overlaps.

Codex's local evidence: 447 focused backend tests, 8 preservation tests and 11 independent money-route probes passed; branding suite 14 passed and scan734 clean. The additional two timing schedules reproduce D08. No new Founder policy decision is needed for this fix. This review is not packet acceptance, ADM-005 completion, gate closure, staging verification or production authorization.
