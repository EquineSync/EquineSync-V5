# PR #465 frontend delta review at 3a6fdd8

- Exact head: `3a6fdd83db6c1dc2705bbb929cb3451a2e45c82a`.
- Current main/base: `894b2b5`.
- Compared against the prior reviewed head `50ceec4`.
- Source: `/private/tmp/equinesync-pr465-3a6fdd8/source`, detached and tracked clean after tests.
- Reviewer-only: no builder edits, package installations, GitHub changes, live browser/backend, database or provider actions. API calls in the component tests are synthetic mocks.

## Conclusion

R-465-M03 is resolved on this head. No additional blocking frontend finding was confirmed in this bounded delta review.

`MfaCard.jsx:105-112` ties the pending step-up continuation to a run counter. Both cancellation controls advance the counter, as does unmount. A delayed success checks that identity before dispatching replacement enrollment, confirmation or disable continuation. The original independently authored reproduction now asserts that the cancelled replacement sends only the original refused confirmation and no later confirmation or recovery codes. It passes against this exact source.

Seven additional independent controls pass: cancelling only the step-up preserves the scanned secret without automatic confirmation; late transport failure and late session refusal after cancellation send nothing; success and failure after unmount send nothing; a later explicit new replacement uses its newly entered code; and an uncancelled delayed step-up preserves the original same-secret confirmation behavior.

A rejected obsolete request still runs the catch branch and may display a toast/session-ended message; the success-after-unmount path also emits the cancellation toast. These are bounded presentation behaviors, not a surviving sensitive-action replay, and are not classified as blockers here.

## Current tests

1. Six authored suites: MfaCard (12), AdminLogin (42), AdminLayout.privilegedSession (12), AdminReauth.integration (9), Login.mfa (2), Login.return (19): **96 passed**.
2. Original independent cancellation reproducer, changed to the fixed expectation: **1 passed**.
3. Independent delayed-response/control suite: **7 passed**.

Total: **104 passed, 0 failed, 0 skipped, 8 suites** across two bounded serial Jest runs. Results and individual assertion outcomes are in `jest_results.json` and `continuation_results.json`; run logs and the exact reviewer tests/configuration are included. Existing builder-worktree node_modules were used read-only. No full frontend suite or production build is claimed.

## Inherited main integration

The `Login.jsx` changes between `50ceec4` and this head are inherited from main `894b2b5`: its file is byte-identical to current main. Its pre-render state/handlers remain byte-identical to `50ceec4`; changes are layout, classes, and form-label associations. Both customer Login suites pass along with the admin sign-in/reauthentication suites. The inherited typography/font/layout changes were distinguished from this PR's MFA change; this review does not claim native-device or visual acceptance of those changes.

## Reproduction

Use `NODE_ENV=test CI=true` with the existing Jest installation, `--config` pointing to the supplied `jest.config.cjs`, and `--runInBand --runTestsByPath`. The first run selected the six authored suites above plus `cancel_replay_fixed.test.jsx`; the second selected `continuation_controls.test.jsx`. The config points to exact-head source and isolates its cache under this evidence directory.
