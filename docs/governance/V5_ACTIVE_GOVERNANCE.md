# EquineSync V5 Active Governance

This is the active governance rulebook for the V5 working product repository.
It is intentionally short. Full historical evidence and prior governance
packages remain in V4.

## Repository Roles

- V5 is the working product repository for source code, tests, deployment
  configuration, current operating references, and active governance rules.
- V4 is the historical archive of record for evidence, approvals, old branch
  context, rendered artifacts, retained-open history, and audit trail.
- V5 governance references may point to V4, but V5 should not import bulk
  historical evidence.

## Branch And Merge Rules

- `main` is the active V5 trunk.
- `release/production` is the production promotion branch.
- All non-emergency work should enter through pull requests.
- Production changes require a PR and should identify the source branch, tested
  commit, deployment target, and authority boundary.
- Do not force-push or delete protected branches.
- Do not treat a merged PR as deployment, production use, provider activation,
  certification, public launch, or final closure.

## Authority Boundaries

Keep these layers separate in issues, PRs, runbooks, and release notes:

- source change
- test evidence
- runtime proof
- provider-live proof
- deployment approval
- production activation
- Founder acceptance
- public launch authorization
- final closure

If one layer is complete and another is not, say so directly.

`ACCOUNT_CONTEXT_PILOT_ONLY.md` records the current V5 decision that
`account_context` and `account_memberships` remain pilot-only until a later
Founder-reviewed promotion satisfies the required auth, tenancy, billing,
invite, owner-projection, provider-access, migration, and route-guard proof.

## Privacy, Data, And Minor Safety

- Do not expose credentials, tokens, owner documents, legal content, horse
  medical detail, minor or guardian data, private payment data, or private
  support free text in PRs, logs, screenshots, fixtures, or docs.
- AI output remains draft/review-first unless a separately approved lane allows
  an official save.
- Health, safety, medication, emergency, payment, signing, messaging, and
  access-control changes require explicit human review.
- Minor and guardian safeguards must stay visible in product copy, tests, and
  role permissions.
- Privacy-safe SMS or notification copy should direct users to sign in to
  EquineSync for sensitive details.

## Compliance And Provider Rules

- Stripe, DocuSign, Twilio, Resend, Sentry, app-store, and hosting readiness must
  be proven against the intended target environment.
- Sandbox or synthetic evidence does not prove live provider readiness.
- Provider credentials and webhook secrets must stay in environment-managed
  configuration, never committed files.
- Public compliance claims require current evidence and explicit approval.

## Launch Gates

Before a V5 launch or pilot claim, verify:

- current V5 commit and branch
- passing required CI or documented test scope
- deployed frontend/backend target and environment
- provider-live readiness, where applicable
- native/mobile or app-store readiness, where applicable
- denied-role and privacy/safeguarding behavior
- rollback or suspension path
- Founder go/no-go or acceptance record

No planning packet, source-visible proof, local validation, or PR merge alone
authorizes production launch.
