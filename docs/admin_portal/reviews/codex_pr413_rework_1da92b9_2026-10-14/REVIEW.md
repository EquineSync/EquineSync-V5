# Codex review: PR #413 — REWORK

Reviewed 14 October 2026 (America/Chicago). Technical code and evidence review only.

| Item | Identity |
|---|---|
| PR | https://github.com/rianray2012-coder/EquineSync-V5/pull/413 |
| Exact head | `1da92b93ebc9c71fb6d7448fcaa6c65bef3c392e` |
| Base | `4b5af4c31ce9c339e53a7311d0ee16caad987da3` |
| Packet | P01-B / ADM-004, account-to-ticket linkage |
| Decision | **REWORK — R-413-01** |

## R-413-01 · P2 · Apply requester precedence before the returned-ticket limit

At `backend/core/platform_assist.py:221–223`, `tickets_for_user` fetches at most 200 rows matching any requester field and only then removes rows whose resolved requester is someone else. Conflicting legacy matches consume the candidate limit even though they cannot appear in the requested account's result. A legitimate ticket beyond those candidates disappears from the account view.

Codex reproduced this using the actual `account_view` function and an isolated local MongoDB database. Each conflicting row has `submitter_user_id = other` and `user_id = target`; valid canonical target tickets are inserted afterward. The returned query order was captured.

| Conflicting candidates first | Eligible target tickets | Expected returned count, capped at 200 | Actual |
|---:|---:|---:|---:|
| 199 | 1 | 1 | 1 |
| 200 | 1 | 1 | **0** |
| 201 | 1 | 1 | **0** |
| 1 | 200 | 200 | **199** |
| 0 | 201 | 200 | 200 |

The 200-row fetch cap predates this PR. This finding concerns the new post-query identity filter consuming that cap before eligible tickets are selected; it is not a claim of a production incident or a request for unrestricted ticket pagination. Canonical-only tickets were also not found by the old query, so the counterexample is an incomplete fix rather than proof that those tickets appeared before this PR.

**Required correction:** enforce the documented canonical/legacy precedence before applying the 200-returned-ticket limit, either in the database predicate or by scanning the cursor until 200 eligible tickets are collected or it is exhausted. Raising the candidate cap alone does not fix the ordering problem. Preserve canonical precedence, the three read-only aliases, no duplicates, wrong-account exclusion, `_id` exclusion and existing scrubbing.

Add regression coverage that catches a valid canonical and a valid legacy ticket behind conflicting candidates, the 199/200/201 conflict boundary, and the existing 200-returned-ticket cap. Exercise the boundary against real MongoDB as well as a faithful fake. Update query-shape assertions and packet/build wording where the implementation changes. No staging run is needed to resolve this local finding.

## Verified

- The current intake route writes `submitter_user_id`; the existing account query omitted it. Ordinary canonical joins, all three legacy aliases, duplicate prevention, explicit precedence and empty-canonical fallback are covered meaningfully.
- Runtime changes are confined to `backend/core/platform_assist.py`. Secret projections and the minor-classification policy are outside the runtime delta.
- **86 focused tests passed, zero failures/errors/skips; one live-marked test was deselected.** The set includes the new P01-B tests, P01-A/P01-I projection and real-Mongo tests, admin console, support intake, pilot support, role-scoping and governance guards. These tests pass despite the missing candidate-boundary coverage.
- Changed-file flake8 passes with `--extend-ignore=E501`. Whitespace check passes with `core.whitespace=cr-at-eol` for the existing CSV line endings.
- The stored seven-ticket local capture recomputes to the recorded disjoint five/two ticket sets; both capture checksums verify. It does not exercise the limit boundary.
- The separate local MongoDB counterexample confirmed the defect and verified deletion of its synthetic database. An independent offline exact-function probe also reproduces the defect.
- ADM-004 remains in progress; Founder acceptance and release authorization remain unrecorded. Read-only GitHub snapshot: head unchanged, all six returned checks/statuses successful, auto-merge off, required approval outstanding.

## Bounded test note

The TL-6 listener assertion at `backend/tests/test_assist_ticket_linkage_p01b.py:278–280` uses `zip` without asserting the find-command count. That can overlook an extra command, although output-set assertions independently protect the present small fixtures. Tighten this if revising those query assertions; it is not a separate blocking finding. Command-listener evidence establishes what the driver sent, not a durable server audit receipt.

## Delta review and integration

Keep auto-merge off. Return the fix, regression results and updated head for review. After corrected #412 is reviewed and merged, rebase this PR and preserve its D-17/P01-I completion records in the two shared files, `HANDOFF.md` and `APG_BACKLOG.csv`. Reconcile the current next-actions text and return that final head for delta review.

No repository code was edited by Codex. No deployed app, staging account, Render, vault, provider, GitHub approval or merge operation was used. This review does not accept P01-B, close APG-01 or authorize deployment.
