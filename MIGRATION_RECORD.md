# EquineSync V5 Migration Record

Migration date: 2026-08-31

Source repository: `rianray2012-coder/EquineSync-V4`

Source branches reconciled:

- `integrate-emergent-final-zip` at `f19c0d7b78432bd331ef70410f74bb28331aadb4`
- `release/production` at `b6637cd624c58532408ca199d507c9b86dd40b39`

Local reconciliation commit:

- `23f8600f5f8424a9282f7fe70ff6c3720476ed6b`

Conflict policy for initial V5 snapshot:

- Keep non-conflicting source from both V4 branches.
- For direct conflicts, prefer the production-hardened side so deployed safety,
  public routing, AI review boundaries, notification controls, billing/webhook
  handling, and monitoring proof routes are retained.
- Keep V4 as the archive of record for governance, evidence render assets,
  historical branch state, and documentary packets.

Imported into V5:

- `.github`
- `backend`
- `frontend`
- `mobile`
- `scripts`
- `tests`
- root runtime/deploy/config files
- current product image/design assets used by the app

Initially not imported into V5:

- historical `docs`
- historical `governance`
- generated `outputs`
- generated `test_reports`
- previous task `work`
- root phase/build-next documentary packets

Later V5 operating-reference PRs may import a small curated subset of current
runbooks, reference docs, and active governance rules. Bulk historical evidence
and governance archives remain in V4.

This record does not grant production deployment, provider-live activity, final
launch authorization, or closure of retained-open governance findings.
