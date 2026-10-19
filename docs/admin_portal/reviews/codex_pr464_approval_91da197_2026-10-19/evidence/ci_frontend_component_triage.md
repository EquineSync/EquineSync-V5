# PR 464 current-head frontend component CI triage

Reviewed head: `91da197ae608532c4c6506bb83b94a8ec9462aa8`; base: `5bccfb62364ec4c9e3d41bde605de7b0a491707a`; previous head: `8b340900acf3f64c087393edf41cb282207ceffd`.

## Observed failure

GitHub CI run [39266462578](https://github.com/rianray2012-coder/EquineSync-V5/actions/runs/39266462578), job [118107912647](https://github.com/rianray2012-coder/EquineSync-V5/actions/runs/39266462578/job/118107912647), `Frontend component tests`, completed with failure at `2026-10-19T14:15:21Z`. The checkout log identifies synthetic merge `133b9fdaa7656e32d185c2a7b13f289c02c07b4c` merging this exact head into the stated base. Install succeeded; the component-test step failed.

Exactly one test failed: `groom reaches AI Drafts from the actual sidebar and page search`, `frontend/src/components/AppShell.aiEntry.test.jsx:28:23`. Testing Library could not find `[data-testid="global-search-unavailable"]` within its async wait. The test had already asserted the sidebar AI Drafts link and navigation to `/ai-automation`, then typed `AI` in global search. It failed waiting for the mocked entity-search error notice, before clicking the AI Drafts search result. Final totals: **1 failed / 204 passed suites; 1 failed / 2010 passed tests (2011 total)**. The duplicate failure section in the log is Jest's final summary of the same test, not a second failed test.

## Delta relationship and bounded diagnosis

The complete `frontend` tree is byte-identical at base, previous head, and reviewed head (`a2371e87c28d9f90fb615b5d442126ad506b6f86`). The `.github` tree is likewise identical (`7254fa0ec76d7c1bbaa833b70f2e02ce53589cd8`). The narrow previous-head-to-reviewed-head delta contains 28 `docs/admin_portal` records/review archive paths only, so that delta supplies no frontend or workflow code change explaining the failure. The full base-to-reviewed-head PR delta also includes the already-present backend webhook handler and its recurring-revenue tests; neither file changed after the previous head. This component suite mocks its API client and does not execute that backend code.

The source at `AppShell.jsx:115-149` uses a real 180 ms debounce, then `Promise.allSettled` for three mocked rejected API requests, then sets the error notice. The test uses `findByTestId` with no timeout override and no fake timer control; installed Testing Library's default async timeout is 1000 ms. The failed log contains a missing-element async timeout, not an assertion that AI Drafts navigation is unavailable. Timing sensitivity is a plausible explanation, but runner scheduling/load, race, and precise root cause were not established. Unchanged files alone do not establish flakiness.

Corroboration: previous-head CI run [39263756204](https://github.com/rianray2012-coder/EquineSync-V5/actions/runs/39263756204), component job `118097888455`, passed all **205 suites / 2011 tests**, including `AppShell.aiEntry.test.jsx`. Its log shows previous head merged into the same base. The reviewed-head extracted source's focused suite was then run once, serially, with `CI=true /usr/local/bin/npm test -- --watchAll=false --ci --runInBand --runTestsByPath src/components/AppShell.aiEntry.test.jsx`; **8/8 passed**, including groom (736 ms), exit 0. This local check used existing symlinked dependencies, Node v24.11.0 / npm 11.6.1 on macOS; GitHub used Node v24.21.0 on Ubuntu. It is supporting evidence, not equivalent to a green full GitHub run.

## Minimum next step

Have the authorized operator rerun the failed frontend component job for the unchanged reviewed head and retain its result. If it fails again, investigate/control the async debounce wait in a separate scoped test-stability change, without editing this records/archive delta as a speculative fix. The current component check remains failed; a local focused pass does not clear that result. Root review reports that the GitHub required-check query returned backend collectable, backend non-regression, and frontend build only; do not describe the component job as a branch-protection required check on this evidence. Root owns merge guidance and intends to wait for a green exact-head component rerun.

No GitHub rerun, comment, review, workflow dispatch, code edit, provider operation, or other GitHub mutation was performed in this triage. Raw current and previous job logs, job metadata, focused-test output, failure extraction, and source-tree identity are retained beside this report as `ci_*` evidence.
