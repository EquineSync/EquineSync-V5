# PR #465 frontend review at 50ceec464dcdc3c964f8e5248a7b7500b862c589

Base: 45562284e59acc7b68f7c268c56fc64a3a8df7a1. Source inspected and executed from /private/tmp/equinesync-pr465-50ceec4/source. Reviewer-only: no source edits, network/provider/staging calls or PR mutations.

## Confirmed P2: cancelling a pending step-up still replaces the authenticator

Location: frontend/src/components/MfaCard.jsx:99–103; cancellation controls at 149 and 169.

When a replacement confirmation receives step_up_required, the card starts an inline step-up. The Not now control remains enabled during that request and removes the prompt. The enrollment Cancel control then returns and can also be clicked to abandon the replacement. When the outstanding step-up later succeeds, confirmStepUp still uses the captured action and code to call /auth/mfa/confirm automatically. Neither cancellation invalidates the continuation. Thus a factor replacement occurs after two explicit cancellation actions. Unlike cancelling an already-sent replacement request, the second confirmation request is only sent AFTER the cancellation.

Current-head evidence: cancel_replay.test.jsx renders the real MfaCard against mocked API promises. It starts a pending step-up, clicks Not now and Cancel, verifies both forms are gone, resolves the step-up, then observes a second /auth/mfa/confirm with the old captured new-factor code and newly displayed recovery codes. This establishes client-side dispatch and response behavior, not a live account modification. The actual server route changes the factor and invalidates old-factor privileged sessions when this authorized confirmation is accepted.

Repair: either prohibit abandoning this flow while the step-up owns the pending sensitive continuation (disable controls and guard handlers), or bind each continuation to a request generation invalidated on cancellation/unmount and check it before issuing the follow-up action. Do not merely cancel rendering or assume cancelling HTTP guarantees no side effect. Add a deferred-promise regression asserting cancellation never causes a new factor-confirm request, or assert cancellation is unavailable until the request completes.

## Checks
- Four current authored Jest suites passed: MfaCard, AdminLogin, AdminLayout.privilegedSession, AdminReauth.integration.
- 73 authored cases passed.
- One independently authored reproducer passed (assertions demonstrate the undesirable behavior).
- Total 5 suites, 74 cases passed, 4.579 seconds; jest_results.json holds individual outcomes.
- First harness launch failed because primary checkout node_modules is empty; rerun used the existing builder-worktree dependency installation read-only, with isolated root/cache/evidence. No package install or source change.
- No live browser, backend or MFA-provider effects were performed.

## Coverage
All ten changed frontend files inspected:
frontend/src/components/MfaCard.jsx
frontend/src/components/MfaCard.test.jsx
frontend/src/lib/privilegedSession.js
frontend/src/pages/Account.jsx
frontend/src/pages/admin/AdminLayout.jsx
frontend/src/pages/admin/AdminLayout.privilegedSession.test.jsx
frontend/src/pages/admin/AdminLogin.jsx
frontend/src/pages/admin/AdminLogin.test.jsx
frontend/src/pages/admin/AdminReauth.integration.test.jsx
frontend/src/pages/admin/StepUpDialog.jsx

Supporting source reviewed: AuthContext.jsx, lib/api.js, backend privileged_session REFUSALS/evaluate/public_state, auth MFA confirm/step-up endpoints, packet/runbook replacement semantics. Existing admin access restriction, safe redirects, refusal-code coverage, reauthentication lifecycle and remembered-device copy had no additional confirmed finding in this pass. This frontend conclusion is not approval of the broader backend or PR.
