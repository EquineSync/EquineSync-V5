# Deploy Pipeline

Date: 2026-09-02 (status updated 2026-09-08)

Status: `PIPELINE_ACTIVE_GATE_D` — Gate D secrets installed 8 Sep 2026; automated deploys to the Gate D service are green on `main`. Production path still `PENDING`: see `docs/V5_PRODUCTION_CUTOVER_PLAN.md`.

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
| `PRODUCTION_HEALTH_URL` | optional | Health URL checked after a production deploy |

GitHub Environments:

| Environment | Required configuration |
| --- | --- |
| `gate-d-app-development` | No required reviewers; non-production only |
| `production` | Required reviewers enabled before any production deploy is allowed |

## Gate D Boundary

The automatic `main` deploy is authorized only for the Gate D non-production app-development service. It does not authorize production writes, live provider sends, live payment actions, DocuSign/legal envelope execution, public launch, app-store submission, or pilot participant activation.

## Production Boundary

The production job is available only through `workflow_dispatch`, must be launched from the `release/production` branch, and must pass the GitHub `production` environment approval gate. It is intentionally separate from the automatic Gate D deploy path.
