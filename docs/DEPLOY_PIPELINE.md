# Deploy Pipeline

Date: 2026-09-02 (documentation reconciled 2026-10-24)

Historical status: Gate D secrets were installed on 8 Sep 2026. Subsequent production cutover and promotion records are retained in `docs/V5_PRODUCTION_CUTOVER_PLAN.md`; production is no longer described as pending here. Those records do not attest the currently deployed revision or its readiness. Bind each proposed release and rollback to [the compatibility checklist](RELEASE_COMPATIBILITY_CHECKLIST.md) and its own evidence.

## Purpose

This repository defines two Render deployment paths in `.github/workflows/deploy.yml`:

- Gate D app-development deploys automatically after merges to `main`.
- Production deploys are manual only and must be run from `release/production`.

## Required GitHub Configuration

Secrets:

| Name | Scope | Purpose |
| --- | --- | --- |
| `RENDER_API_KEY` | repository or environment | Render API bearer token used to trigger and poll deploys |
| `GATE_D_RENDER_SERVICE_ID` | `gate-d-app-development` | Render service ID for the non-production Gate D API |
| `PRODUCTION_RENDER_SERVICE_ID` | `production` | Render service ID for the production API |

Variables:

| Name | Scope | Purpose |
| --- | --- | --- |
| `GATE_D_HEALTH_URL` | optional | Overrides the default Gate D `/api/health/ready` URL |
| `PRODUCTION_HEALTH_URL` | required in `production` | Approved production `/api/health/ready` target; blank or whitespace-only values stop before deploy dispatch |

GitHub Environments:

| Environment | Required configuration |
| --- | --- |
| `gate-d-app-development` | No required reviewers; non-production only |
| `production` | Required reviewers enabled before any production deploy is allowed |

## Gate D Boundary

The automatic `main` deploy is authorized only for the Gate D non-production app-development service. It does not authorize production writes, live provider sends, live payment actions, DocuSign/legal envelope execution, public launch, app-store submission, or pilot participant activation.

## Production Boundary

The production job is available only through `workflow_dispatch`, must be launched from the `release/production` branch, and must pass the GitHub `production` environment approval gate. It is intentionally separate from the automatic Gate D deploy path.

The release owner must bind `PRODUCTION_HEALTH_URL` to the intended service. A nonblank URL alone does not prove that mapping. The workflow requires the target before dispatch, then checks readiness from a process started after the dispatch timestamp. Exact commit/deploy identity, provider availability, rollback compatibility and full journey acceptance require their separate evidence in the compatibility checklist. An uncertain dispatch outcome must be reconciled before any retry.

## Promotion 80 rollback

Run the **Deploy** workflow with target `verify-rollback-843ffd55` to check the published tag and run the deployment steps against local provider fixtures. This mode uses read-only repository access. Both hosting jobs are skipped.

For an actual recovery, first follow the release owner’s approved procedure to restore the paired Vercel deployment `dpl_ByamzqqEEajPXVdz6jT3yVenBFmu` if the production website has moved on. Confirm group lessons are off. Select `release/production` as the workflow ref and `production-rollback-843ffd55` as the target. GitHub records the selected backend and frontend commits in the run summary. The Production job waits for its required reviewer. A release operator can also select this target with the GitHub CLI once this workflow is installed on the protected branch.

The backend is pinned to `843ffd55f90237af53d28d307f0c84b905271a5e` via the GitHub tag `rollback/promotion-80-843ffd55`. The matching frontend reports `8cc75e5dea9758a9ade4b1f85c820a2bde251b19`, ref `release/production`, and environment `production`. Before sending a deploy request, the rollback job checks the production service identity, reads its `TRAINING_FEATURES` setting and verifies the production website. An unreadable setting, enabled group lessons or a mismatched website stops the job. After dispatch it checks fresh backend readiness and rechecks the website. The rollback changes only the Render backend. The regular `production` choice continues to deploy and verify the selected production branch revision.
