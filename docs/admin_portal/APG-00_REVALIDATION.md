# APG-00: plan source findings revalidated at `fcf03c3`

RV-02 / RV-11 evidence. These are read-only source inspections in worktree `admin-apg00`, done 13 Oct 2026. Running behaviour was **not** exercised: no tests were run and no API was called. The plan's commit `65c11dc` and the baseline `fcf03c3` are identical for every file below (`git diff --stat 65c11dc fcf03c3 -- <files>` is empty).

## S3/S4: Assist secret denylist gap (owner ADM-002, APG-01)

- `backend/core/platform_assist.py:144`: `user = await db.users.find_one({"id": user_id}, {"_id": 0})`. This is a full row read with no projection.
- `platform_assist.py:68-72`: `SENSITIVE_KEYS` = password, password_hash, token, access_token, refresh_token, refresh_tokens, jwt, stripe_secret_key, stripe_webhook_secret, client_secret, api_key, mfa_secret, totp_secret, reset_token, verification_token, subscription_id.
- `platform_assist.py:76-84`: `scrub` is recursive, matches on exact key names, and also drops `_id`.
- `backend/core/helpers.py:48-56`: `USER_SECRET_FIELDS` = `_id`, password_hash, mfa_secret, mfa_pending_secret, mfa_recovery_hashes, mfa_trusted_devices, session_version. It is used as a query projection by `routes/auth.py:189`, `routes/admin_review.py:15,35` and two scripts. `platform_assist` never imports it.
- **Fields returned by `GET /admin/portal/assist/accounts/{id}` that the shared set forbids:** `mfa_pending_secret`, `mfa_recovery_hashes`, `mfa_trusted_devices` (list of `{hash, …}`; `hash` is not denylisted), `session_version`.
- Other views: search (`:124-131`), horse (`:188-215`) and facility members (`:220,250`) use explicit field lists. The facility view returns whole `barn` and `subscription` documents scrubbed by name only. `hlg.compose_granted_view` (horse ledger) was not inspected.
- Governing decision: **SR-01** (FD-2026-09-24-32): "secret fields excluded at the query, never post-filtered; on the platform side one shared serializer denylist". The Assist surface does not meet SR-01 today.

## S5: ticket requester linkage (owner ADM-004)

- Write: `backend/routes/support.py:122-124` stores `submitter_user_id`, `submitter_email`, `submitter_name`.
- Read: `platform_assist.py:158-160` queries `{"$or": [{"user_id"}, {"created_by_user_id"}, {"requester_user_id"}]}`.
- No backend code writes `requester_user_id` to `support_tickets`. `submitter_user_id` is read only in `support.py:122,170` and `admin_portal/support.py:86,144`. Tickets do appear in the facility view, which queries by `barn_id` (`platform_assist.py:229`).

## S6/S7/S13: revenue and tier (owner ADM-008; S6 zeros also ADM-009)

- `backend/routes/admin_portal/dashboard.py:99-104`: `_safe` returns None on exception, and `_v` turns None into 0. `_partial` is set, but the card value is 0.
- `dashboard.py:67,106-153`: MRR is `$sum` of `$ifNull: ["$amount_cents", 0]` over `status == "active"`. There is no cycle normalisation and no catalog fallback.
- `backend/routes/admin_billing.py:87-124`: uses `amount_cents` if positive, otherwise the catalog `{cycle}_price_cents` by `plan_tier_code`, then divides by `CYCLE_MONTHS[cycle]`. It returns 0 for an unknown cycle or a missing amount.
- `backend/routes/admin_portal/reports.py:157-164` groups by `$tier`. `admin_billing.py:231-233` and `platform_assist.py:245` use `plan_tier_code`.

## S8: configuration-derived health (owner ADM-009, ADM-026)

`backend/routes/admin_portal/integrations.py`:
- Stripe: "healthy" if configured and stale count is 0 (`:108`).
- Resend: "healthy" if `RESEND_API_KEY` is present (`:117,129`).
- Webhooks: `configured: True` is hard-coded, and "healthy" if stale count is 0, including when the count query failed (`:155`).
- Jobs: "healthy" if `SCHEDULER_ENABLED`, which defaults to `"true"` (`:161-168`).

## S9: admin MFA (owner ADM-003)

- `frontend/src/pages/admin/AdminLogin.jsx:5` comment reads "no MFA in this phase". At `:41-67`, `const u = await login(...)` followed by `if (!isPlatformAdmin(u)) setSubmitting(false)`. The file never references `verifyMfa`, `mfa_required` or `challenge`.
- `frontend/src/context/AuthContext.jsx:58`: `if (data?.mfa_required) return { mfa_required: true, challenge }`. `:63-76` defines `verifyMfa`. The backend reply is at `routes/auth.py:760-761`.
- Effect: an MFA-enrolled admin's sign-in on `/admin/portal/login` stops with no error and no code field. It only works through a still-valid remembered-device token, or by signing in on `/login` (which handles MFA) and then opening the portal.
- Also: `AdminLayout.jsx:44` sends `?redirect=` to login, but `AdminLogin` ignores it and always goes to `/admin/portal/dashboard`.

## S12: audit fail-open (owner ADM-005)

`backend/core/audit.py:148-173` docstring: "**Fail-open** — never raises to the caller". `insert_one` is wrapped in `except Exception: logger.exception(...)`. Assist `record_access` (`platform_assist.py:101-109`) uses it, so an Assist read returns data even if its audit row was not stored.

## S2: Permissions placeholder (owner ADM-006 matrix data, ADM-047 UI)

`frontend/src/App.js:307` renders `<AdminPlaceholder section="Permissions" …/>`. It makes no server call, so any platform role can open it by URL.
