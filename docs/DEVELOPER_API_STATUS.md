# Developer API status (FF-40-R005)

Source: `main` at `229570d1`, 25 October 2026; founder decision added 27 October 2026.

**No public developer API is offered.** Every `/api` route is a first-party
endpoint of the EquineSync web and native apps and free to change with the
apps that call it. Every route that acts on account data is authenticated by
a person's session token (`core/auth.py` `get_current_user`, `HTTPBearer`)
and scoped by that person's role and active barn. The routes without a
session are the app's own public pages and sign-in (for example health
checks, login and refresh, the public plan list) and the inbound webhooks
below. No route takes a third-party API key, OAuth client or
scope. Nothing carries a version, compatibility or deprecation promise, and
there are no published rate limits for outside callers.

## What looks like an API but is not one

| Surface | What it is |
| --- | --- |
| `/openapi.json`, `/docs`, `/redoc` | FastAPI's generated description of the internal endpoints. Published by default; `API_SCHEMA_PUBLIC=false` removes all three for an environment. Founder decision, 27 Oct 2026: set it to `false` on production at Promotion 75, as checklist item S3 (to be added by the lead session; applied only with that promotion's approval). Staging stays public so the three live tests that read `/openapi.json` and local development keep working |
| `backend/routes/backlog.py` integration routes (`/integrations/placeholders`, `/integrations/{provider}/prepare`) | Internal readiness records behind `integration:read`/`integration:write`. They prepare nothing for outside callers |
| Inbound webhooks (Stripe, Resend, Twilio, DocuSign) | Provider-to-EquineSync callbacks. Stripe, Resend and DocuSign verify their signatures. Twilio's inbound SMS and status routes (`notifications.py`) verify only when `TWILIO_VALIDATE_WEBHOOK_SIGNATURES=true`, which defaults to false (open item for FF-40-R004). Not an API offered to developers |

## Before a developer API could be offered

The governed expectation needs, per supported operation:

1. a finite, versioned operation list and the scopes for each;
2. input validation and structured errors;
3. pagination, and an operation identity so a retry cannot double-commit;
4. a compatibility and effective-date record for any deprecation;
5. rate-limit and retry metadata from adopted operating values.

None of these is admitted today. The first operation would come from its
owning domain with that domain's permission and receipt contract. It would
not be generalized from internal endpoints.
