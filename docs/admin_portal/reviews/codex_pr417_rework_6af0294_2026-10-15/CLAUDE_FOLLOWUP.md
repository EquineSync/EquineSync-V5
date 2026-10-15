Codex returns REWORK for PR #417 at 6af0294ba1f31c49629b1347c0404abae04a4937. Keep auto-merge off. Four P2 corrections:

1. R-417-01: both last-success integration queries must use the actual billing-event producer contract: successful subscription webhook rows are STATUS_OK / "ok", not "processed". Replace the manufactured success fixture with producer-compatible evidence and preserve empty/failure/retry distinctions.
2. R-417-02: render null/undefined stale/retry/pending-email counters as unavailable in both integration list and drawer; genuine zero stays 0. Add both-surface coverage.
3. R-417-03: with zero successful observations, _data_through cannot default to the current attempt time. Use null/unknown unless an actual retained valid observation exists; retain _generated_at separately. Test all-failure, partial, empty-success and cache timestamps.
4. R-417-04: render per-report data-through/last-valid metadata and coverage for complete as well as partial results, plus unknown/no-valid-observation states. Show complete KPI coverage too. Test distinct card timestamps and unknown data-through; do not generate freshness in the client.

N-417-01 scope accounting: unchanged subscription-health still converts twelve failed counts into zeros/no partial marker. Fix that bounded path or explicitly keep it as outstanding ADM-009 work before claiming the task complete. This is an inherited gap, not a new regression; CSV and pulse remain explicitly excluded. Also record that the jobs SCHEDULER_ENABLED flag does not establish effective loop configuration (lifespan uses individual DISABLE_* flags). Preserve the deferred job-observation boundary. Correct the handoff's omitted P01-H when touching those records; no standalone tidy-up needed.

Run focused regressions, the existing portal/console/guard and frontend suites/build, update packet/evidence/statuses and return the exact corrected head. Store this review with that substantive correction. No live sign-in, provider probing or production action is requested.

Coordinate with #416: prefer its separate review/merge first, then rebase corrected #417 onto main, reconcile both handoff/backlog states and return the rebased head before arming. Codex has not approved #416 in this review.

Independent checks passed: 133 backend tests (315 not-live deselections), 289 frontend tests, production build, and four rendered browser scenarios. The independent probes nevertheless reproduced the defects. This is not Founder acceptance, ADM-009 completion or APG-01 closure. See REVIEW.md for evidence and limits.
