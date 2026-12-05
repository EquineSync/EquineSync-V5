# Independent policy / claim-owner review — PR #487 at e56053a

Scope: exact extracted source, read only. Synthetic in-process stores with the actual `core.admin_action_claims.run` and `core.audit` implementation; no environment files, service database, provider, app lifespan, staging or production request.

## Conclusion within this scope

No additional blocking finding reproduced. The prior stale-preparation owner finding R-487-D04 is resolved by the lease compare-and-set and immutable first plan. This does not substitute for the parent review of handler-specific closures, alias reconciliation or current CI/head/base identity.

## Independent probes

- `probe_stale_prepare.py`: original counterexample repeated. A pauses in preparation; its lease expires; B owns the same claim and stores its distinct plan. A resumes and receives 409 `admin_action_in_progress` before any effect. Only B's review is created, matching the one stored plan/intent. JSON preserved.
- `probe_claim_phases.py`: A pauses after the effect marker; B takes the expired lease and adopts A's first plan. B applies the proof-fenced write once; late A zero-matches its own proof, and both report the same action id. One effect; final completed claim. A re-derivation variant with no single-record proof holds B with 409 and permits only A's original effect, never automatic reexecution.
- The re-derivation schedule retains the conservative unresolved state if B has taken/released the claim before A finishes: A's stale `_finish` cannot overwrite it. A can report its observed success while a later same-key request remains held; no second effect was observed. This is reported as a conservative availability limit, not a security finding.

## Policy and evidence integrity

`verify_records.py` verifies:

- Controlling Founder decisions manifest: 9/9.
- Stored `codex_pr487_delta_rework_945a5ca_2026-10-23` manifest: 51/51; all 52 stored files byte-identical to resident `/private/tmp/equinesync-pr487-945a5ca/review_pack`.
- P01-E2 build evidence checksum: 1/1.
- All 77 approved rows retain their precise classes (3 routine reads, 45 fail-closed reads, 29 fail-closed actions).
- `core/audit_policy.py`, `APG_DECISION_LOG.md`, the permission matrix CSV and the approved classification CSV are byte-identical to 945a5ca. No policy/permission expansion in those controlling files. The 20 canonical / 9 alias inventory remains unchanged.

## Non-blocking source wording

`backend/routes/admin_billing_actions.py:807-810` still says payout backfill retries under the same key reread Stripe and record nothing twice. The current `landed=None` runner intentionally holds an uncertain backfill under its key; only a completed replay builds a receipt from stored payout ids. Update that old comment at the next substantive touch to match the documented new uncertainty policy.

## Limits

No full suite, live database topology, deployment or current GitHub state evaluated by this subreview. Negative results are bounded to the inspected transitions and synthetic schedules above. Cross-key concurrent ordering remains a documented limitation outside the once-per-identity proof.
