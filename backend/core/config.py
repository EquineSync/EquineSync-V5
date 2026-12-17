"""Centralized environment configuration & validation.

Phase 2A security hardening (see /app/docs/PHASED_EXECUTION_PLAN.md and
/app/docs/KNOWN_TECH_DEBT.md item #1 "JWT Secret Fallback").

Single source of truth for security-critical settings. Behaviour:

- **Production** (`APP_ENV=production`): startup FAILS FAST when required
  variables are missing or when JWT_SECRET is missing/insecure. No fallbacks.
- **Development** (default): preserves usability. If JWT_SECRET is missing or
  insecure, an EPHEMERAL per-process secret is generated and a clear warning
  is logged (tokens won't survive a restart).

The helper functions accept an explicit ``env`` mapping so they can be unit
tested without mutating the real process environment.
"""
from __future__ import annotations

import logging
import os
import secrets
from typing import Mapping, Optional

from pydantic import HttpUrl

logger = logging.getLogger("equinesync.config")

JWT_ALG = "HS256"
REVENUECAT_WEBHOOK_SECRET_ENV = "REVENUECAT_WEBHOOK_SECRET"

# Required in every environment — the app cannot function without these.
REQUIRED_VARS = ("MONGO_URL", "DB_NAME")
# Additionally required when running in production.
PRODUCTION_REQUIRED_VARS = ("JWT_SECRET",)

# Values that must never be accepted as a real signing secret.
_INSECURE_SECRETS = {
    "", "change-me", "changeme", "secret", "dev", "development", "test", "password",
}
_MIN_SECRET_LEN = 16


class ConfigError(RuntimeError):
    """Raised when configuration is invalid or unsafe for the environment."""


def _env(env: Optional[Mapping[str, str]]) -> Mapping[str, str]:
    return os.environ if env is None else env


def is_production(env: Optional[Mapping[str, str]] = None) -> bool:
    e = _env(env)
    return (e.get("APP_ENV") or "development").strip().lower() in ("production", "prod")


def _is_insecure_secret(raw: str) -> bool:
    s = raw.strip()
    return s.lower() in _INSECURE_SECRETS or len(s) < _MIN_SECRET_LEN


def resolve_jwt_secret(env: Optional[Mapping[str, str]] = None) -> str:
    """Resolve the JWT signing secret.

    - Returns the configured ``JWT_SECRET`` when present and strong.
    - Production: raises :class:`ConfigError` if missing/insecure (fail fast).
    - Development: returns an ephemeral per-process secret with a warning.
    """
    e = _env(env)
    raw = (e.get("JWT_SECRET") or "").strip()
    if not _is_insecure_secret(raw):
        return raw
    if is_production(e):
        raise ConfigError(
            "JWT_SECRET is missing or insecure. Set a strong JWT_SECRET "
            "(>= 16 chars, not a placeholder like 'change-me') before starting "
            "EquineSync in production."
        )
    logger.warning(
        "JWT_SECRET is missing or insecure in development; using an EPHEMERAL "
        "secret generated for this process only. Sessions will be invalidated "
        "on restart. Set JWT_SECRET in backend/.env for stable dev sessions."
    )
    return secrets.token_urlsafe(48)


def revenuecat_credential(value: Optional[str]) -> str:
    """RevenueCat sends the dashboard value verbatim, with an optional Bearer scheme."""
    token = (value or "").strip()
    parts = token.split(maxsplit=1)
    if parts and parts[0].lower() == "bearer":
        token = parts[1] if len(parts) == 2 else ""
    return token if token.lower() != "bearer" else ""


def revenuecat_webhook_secret(env: Optional[Mapping[str, str]] = None) -> Optional[str]:
    """Return the configured header value, or None for an unused integration."""
    e = _env(env)
    secret = e.get(REVENUECAT_WEBHOOK_SECRET_ENV)
    enabled = e.get("REVENUECAT_WEBHOOK_ENABLED")
    if enabled is None:
        if not secret:  # Existing installations enable the receiver by setting the secret.
            return None
    else:
        enabled = enabled.strip().lower()
        if enabled == "false":
            return None
        if enabled != "true":
            raise ConfigError("REVENUECAT_WEBHOOK_ENABLED must be true or false.")
    if not revenuecat_credential(secret):
        raise ConfigError("Enabled RevenueCat webhooks require a usable REVENUECAT_WEBHOOK_SECRET.")
    return secret


def validate_config(env: Optional[Mapping[str, str]] = None) -> None:
    """Validate required configuration; raise :class:`ConfigError` on fatal issues.

    Call once at application startup. In production this also enforces JWT
    secret strength (delegating to :func:`resolve_jwt_secret`) and rejects a
    wildcard CORS policy (delegating to :func:`get_cors_origins`).
    """
    e = _env(env)
    missing = [v for v in REQUIRED_VARS if not (e.get(v) or "").strip()]
    if missing:
        raise ConfigError(
            f"Missing required environment variables: {', '.join(missing)}"
        )
    revenuecat_webhook_secret(e)
    if public_auth_service(e) and not rate_limit_enabled(e):
        raise ConfigError("RATE_LIMIT_ENABLED must be enabled on public services.")
    if is_production(e):
        prod_missing = [
            v for v in PRODUCTION_REQUIRED_VARS if not (e.get(v) or "").strip()
        ]
        if prod_missing:
            raise ConfigError(
                "Missing required production environment variables: "
                f"{', '.join(prod_missing)}"
            )
        # Raises in production if the secret is weak/placeholder.
        resolve_jwt_secret(e)
        # Raises in production if CORS is unset or wildcard.
        get_cors_origins(e)
    logger.info("Configuration validated (production=%s)", is_production(e))


# ---------------- CORS ----------------

CANONICAL_PRODUCTION_CORS_ORIGINS = (
    # Canonical web host from cutover (founder direction, 14 Sep 2026; cutover
    # plan section 4.6). The Capacitor shells serve the bundle as this host
    # (frontend/capacitor.config.json, server.hostname). Android uses the https
    # scheme, so its origin is the first entry. iOS cannot use http or https as
    # its local scheme (WKWebView reserves them), so its origin keeps the
    # capacitor scheme; only a Capacitor iOS app can present it.
    "https://www.equine-sync.com",
    "capacitor://www.equine-sync.com",
    # Transitional, one release only: an installed shell built before the
    # hostname change still presents app.equine-sync.com as its origin, and
    # Vercel answers the old web host with a 308 to www. Remove both entries
    # once the first www-origin shell build is on TestFlight and Play.
    "https://app.equine-sync.com",
    "capacitor://app.equine-sync.com",
    # Legacy spelling kept for bookmarks that predate the hyphenated domain.
    "https://app.equinesync.com",
)


def get_cors_origins(env: Optional[Mapping[str, str]] = None) -> list[str]:
    """Resolve allowed CORS origins from ``CORS_ORIGINS`` (comma-separated).

    - Production: a wildcard (``*``) or empty value is rejected with
      :class:`ConfigError` — explicit origins are mandatory.
    - Development: defaults to ``["*"]`` when unset to preserve local usability.
    """
    e = _env(env)
    raw = (e.get("CORS_ORIGINS") or "").strip()
    if is_production(e):
        if not raw or raw == "*":
            raise ConfigError(
                "CORS_ORIGINS must be set to explicit origin(s) in production; "
                "'*' is not allowed (security)."
            )
        origins = [o.strip().rstrip("/") for o in raw.split(",") if o.strip()]
        for canonical in CANONICAL_PRODUCTION_CORS_ORIGINS:
            if canonical not in origins:
                origins.append(canonical)
        return origins
    if not raw:
        return ["*"]
    return [o.strip().rstrip("/") for o in raw.split(",") if o.strip()]


# ---------------- Rate limiting ----------------

def public_auth_service(env: Optional[Mapping[str, str]] = None) -> bool:
    """Apply public auth defaults to Render services independently of feature mode."""
    e = _env(env)
    return is_production(e) or (e.get("RENDER") or "").strip().lower() == "true"


def rate_limit_enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    """Whether request rate limiting is active (default: enabled)."""
    e = _env(env)
    return (e.get("RATE_LIMIT_ENABLED") or "true").strip().lower() in (
        "1", "true", "yes", "on",
    )


def auth_rate_limit(env: Optional[Mapping[str, str]] = None) -> str:
    """Rate-limit string for auth-sensitive endpoints (slowapi format).

    Honors an explicit ``AUTH_RATE_LIMIT`` override. Otherwise defaults to a
    strict limit in production and a generous one in development so local use
    and the HTTP integration test suite are not throttled.
    """
    e = _env(env)
    explicit = (e.get("AUTH_RATE_LIMIT") or "").strip()
    if explicit:
        return explicit
    return "5/minute" if public_auth_service(e) else "1000/minute"


# ---------------- Destructive seed guards (Security Patch 2E + 2E hardening) ----------------

SEED_CONFIRM_TOKEN = "SEED"  # explicit confirmation required to run the seed route


def allow_seed_route(env: Optional[Mapping[str, str]] = None) -> bool:
    """Whether the public POST /api/seed route is reachable at all.

    Defaults to **False** so the destructive wipe-and-reseed route is not
    publicly accessible. The internal startup auto-seed does NOT use this flag
    (it calls the seed logic directly). The route is **always blocked in
    production** regardless of this flag (see :func:`evaluate_seed_access`).
    """
    e = _env(env)
    return (e.get("ALLOW_SEED_ROUTE") or "false").strip().lower() in (
        "1", "true", "yes", "on",
    )


def auto_seed_enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    """Whether startup may populate local development starter data.

    Policy: **default false everywhere**. Launch databases must never silently
    create accounts, horses, invoices, or other customer-visible records. Local
    development can opt in explicitly with ``ALLOW_AUTO_SEED=true``.
    """
    e = _env(env)
    # Production is a hard no — not overridable by ALLOW_AUTO_SEED.
    if is_production(e):
        return False
    explicit = (e.get("ALLOW_AUTO_SEED") or "").strip().lower()
    if explicit in ("1", "true", "yes", "on"):
        return True
    return False


def evaluate_seed_access(
    *,
    is_prod: bool,
    allow_route: bool,
    authenticated: bool,
    role: Optional[str],
    confirm_ok: bool,
    platform_ok: Optional[bool] = None,
):
    """Pure decision function for the POST /api/seed route.

    Returns ``(allowed: bool, status_code: Optional[int], detail: str)``.

    Policy (most-restrictive first):
    - **Production: always blocked** (404) — the destructive route is never
      reachable in production even with ``ALLOW_SEED_ROUTE=true``.
    - Route disabled (flag off): 404 (effectively invisible).
    - Unauthenticated: 401.
    - Authenticated non-admin: 403.
    - Admin without the explicit confirmation token: 400.
    - Admin + confirmation: allowed.

    "Admin" is the barn role ``admin`` unless the route passes ``platform_ok``
    (FF-42-R001 H1, ``IDENTITY_FEATURES=platform_role_matrix``): then it is
    whether the caller holds the APG-01 matrix's platform role (super_admin),
    and the barn role plays no part.
    """
    if is_prod:
        return (False, 404, "Not found")
    if not allow_route:
        return (False, 404, "Not found")
    if not authenticated:
        return (False, 401, "Not authenticated")
    if platform_ok is None and role != "admin":
        return (False, 403, "Admin access required")
    if platform_ok is not None and not platform_ok:
        return (False, 403, "Super admin access required")
    if not confirm_ok:
        return (False, 400, f'Confirmation required (send confirm="{SEED_CONFIRM_TOKEN}")')
    return (True, None, "")


def user_verification_ok(user: Mapping[str, object], env: Optional[Mapping[str, str]] = None) -> bool:
    """Whether ``user`` may access protected routes under the verification policy.

    When ``ENFORCE_EMAIL_VERIFICATION`` is off (default) this is always True.
    When on, the user must have ``email_verified`` truthy. A **missing**
    ``email_verified`` field is treated as verified so legacy/backfilled users
    are never locked out (defense-in-depth gate in get_current_user).
    """
    if not enforce_email_verification(env):
        return True
    return bool(user.get("email_verified", True))


def inbox_proven(user: Mapping[str, object]) -> bool:
    """Whether this account has shown it holds its email inbox, for binding anything addressed to that email to it (a
    horse share, a lease, a provider's request). Unlike ``user_verification_ok`` this doesn't depend on
    ENFORCE_EMAIL_VERIFICATION: something sent to an address goes to the person who reads that inbox, never to whoever
    signed up with the address first. Only an explicit ``email_verified: False`` is unproven. A missing field is proven,
    as for ``user_verification_ok``: legacy and backfilled accounts, and accounts made by accepting an emailed invite."""
    return user.get("email_verified") is not False


# Active signing secret, resolved at import time. server.py loads .env before
# importing this module, so os.environ is fully populated here.
JWT_SECRET = resolve_jwt_secret()


# ---------------- email verification & links (Phase 2C) ----------------

def app_base_url(env: Optional[Mapping[str, str]] = None) -> str:
    """Public base URL used to build email links (no trailing slash)."""
    e = _env(env)
    return (e.get("APP_BASE_URL") or e.get("PUBLIC_APP_URL") or "").strip().rstrip("/")


# Canonical web builds and their issuing APIs, from V5_PRODUCTION_CUTOVER_PLAN
# section 1 and CUTOVER_DAY_RECORD step 10. Render injects the service ID. One origin
# pairs one service: the main-branch web origin is keyed to the Gate D API (the pair
# core/google_calendar_sync.py uses for its callback) and to no other.
_RECOVERY_FRONTENDS = {
    "srv-d8uc4eraml3c73dd2mng": "https://www.equine-sync.com",
    "srv-dac5ttp5efls73flnsgg": "https://equine-sync-v5-git-main-equine-sync.vercel.app",
}
# Use the canonical web host for production, including when an operator supplies a custom pair.
_RECOVERY_ALIASES = {"equine-sync.com", "app.equine-sync.com", "app.equinesync.com", "equine-sync-v5.vercel.app"}


def _paired_recovery_origin(e: Mapping[str, str]) -> str:
    """The origin recovery links may use on this service, or "" when it has none. Decides only: nothing is logged."""
    service = e.get("RENDER_SERVICE_ID", "")
    attested_service = (e.get("RECOVERY_FRONTEND_SERVICE_ID") or "").strip()
    origin = (e.get("RECOVERY_FRONTEND_ORIGIN") or "").strip().rstrip("/")
    if origin or attested_service:
        eligible = bool(service) and service == attested_service
    else:
        origin = app_base_url(e)
        eligible = not (service or public_auth_service(e)) or _RECOVERY_FRONTENDS.get(service) == origin

    if eligible and origin:
        try:
            url = HttpUrl(origin)
        except ValueError:
            pass
        else:
            # Accept a canonical bare HTTPS origin. Credentials, paths, queries,
            # fragments, redirect aliases and alternative spellings cannot carry proofs.
            host = url.host or ""
            https_origin = f"https://{host}"
            port = f":{url.port}" if url.port != 443 else ""
            other_service = any(verified == https_origin and issuer != service
                                for issuer, verified in _RECOVERY_FRONTENDS.items())
            if (host and not host.endswith(".") and host not in _RECOVERY_ALIASES and not other_service
                    and origin == https_origin + port):
                return origin
    return ""


def recovery_frontend_url(env: Optional[Mapping[str, str]] = None) -> str:
    """Resolve a recovery-only origin. An explicit pair records a deployment owner's verified bundle/API binding."""
    origin = _paired_recovery_origin(_env(env))
    if not origin:
        logger.warning("Recovery email withheld: no paired HTTPS frontend configured")
    return origin


def recovery_mail_paired(env: Optional[Mapping[str, str]] = None) -> bool:
    """Whether this service has a paired frontend for recovery links: the decision ``recovery_frontend_url`` makes
    before every send, as a boolean for the readiness answer. False always means verification and password-reset
    mail is withheld. True means only that the pair is set, not that mail leaves: without a mail provider key the
    message is logged and not sent, and a provider can refuse it (``mailer.send``; readiness reports the key as
    ``mailer_configured``). It carries no origin, service ID or other value, and reading it logs nothing (a probe
    withholds no mail)."""
    return bool(_paired_recovery_origin(_env(env)))


def enforce_email_verification(env: Optional[Mapping[str, str]] = None) -> bool:
    """Whether unverified users are blocked at login (default: False — no lockout)."""
    e = _env(env)
    return (e.get("ENFORCE_EMAIL_VERIFICATION") or "false").strip().lower() in (
        "1", "true", "yes", "on",
    )


def email_verify_ttl_hours(env: Optional[Mapping[str, str]] = None) -> int:
    e = _env(env)
    try:
        return int(e.get("EMAIL_VERIFY_TTL_HOURS") or "48")
    except ValueError:
        return 48


def password_reset_ttl_hours(env: Optional[Mapping[str, str]] = None) -> int:
    e = _env(env)
    try:
        return int(e.get("PASSWORD_RESET_TTL_HOURS") or "1")
    except ValueError:
        return 1


# ---------------- brute-force lockout (Phase 2D) ----------------

def login_lockout_enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    e = _env(env)
    return (e.get("LOGIN_LOCKOUT_ENABLED") or "true").strip().lower() in (
        "1", "true", "yes", "on",
    )


def login_max_attempts(env: Optional[Mapping[str, str]] = None) -> int:
    e = _env(env)
    try:
        return max(1, int(e.get("LOGIN_MAX_ATTEMPTS") or "5"))
    except ValueError:
        return 5


def login_lockout_minutes(env: Optional[Mapping[str, str]] = None) -> int:
    e = _env(env)
    try:
        return max(1, int(e.get("LOGIN_LOCKOUT_MINUTES") or "15"))
    except ValueError:
        return 15


def login_attempt_window_minutes(env: Optional[Mapping[str, str]] = None) -> int:
    e = _env(env)
    try:
        return max(1, int(e.get("LOGIN_ATTEMPT_WINDOW_MINUTES") or "15"))
    except ValueError:
        return 15
