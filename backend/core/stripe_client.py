"""Stripe client helpers.

Keep Stripe API keys scoped to a client instance instead of mutating the
process-global ``stripe.api_key`` value.
"""
from __future__ import annotations

import os
from typing import Any, Mapping, Optional, Sequence

import stripe


_TRUE_ENV_VALUES = {"1", "true", "yes", "on", "enabled"}
_LIVE_KEY_MODES = {"restricted_live", "secret_live"}


def stripe_api_key() -> Optional[str]:
    return os.environ.get("STRIPE_API_KEY")


def stripe_client(api_key: Optional[str] = None, *, timeout: Optional[float] = None) -> stripe.StripeClient:
    """``timeout`` ends a slow call at the socket, with no retries, so it hands its thread back. The default is 80
    seconds with retries, and ``asyncio.wait_for`` only abandons the wait: the thread stays stuck in the call."""
    key = api_key or stripe_api_key()
    if not key:
        raise ValueError("STRIPE_API_KEY is required")
    if timeout is None:
        return stripe.StripeClient(key)
    return stripe.StripeClient(key, http_client=stripe.RequestsClient(timeout=timeout), max_network_retries=0)


def stripe_value(obj: Any, key: str, default: Any = None) -> Any:
    """Read ``key`` off a Stripe response object regardless of shape.

    Newer stripe-python objects expose ``to_dict_recursive``; older/mocked
    ones behave like plain dicts or attribute-bearing objects. Shared by every
    route that has to unwrap a Stripe API response.
    """
    if hasattr(obj, "to_dict_recursive"):
        obj = obj.to_dict_recursive()
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def construct_webhook_event(
    *,
    payload: bytes,
    sig_header: str,
    secret: str,
    api_key: Optional[str] = None,
):
    # Signature verification is local; it should not require an API-capable key
    # in non-production test/dev webhook paths.
    key = api_key or stripe_api_key() or "sk_test_webhook_signature_verification_only"
    return stripe.StripeClient(key).construct_event(payload, sig_header, secret)


def construct_webhook_event_any(
    *,
    payload: bytes,
    sig_header: str,
    secrets,
    api_key: Optional[str] = None,
):
    """Verify ``payload`` against the first of ``secrets`` that matches.

    A router that serves both a platform webhook endpoint and a connected-account
    ("Listen to events on Connected accounts") endpoint receives two signing
    secrets: Stripe sends ``checkout.session.completed`` for destination charges
    to the platform endpoint and ``account.updated`` for Express accounts to the
    connected-account endpoint, and each endpoint signs with its own secret.
    Falsy entries are skipped. Raises the last verification error when none
    matches, or ``ValueError`` when no secret was supplied.
    """
    last: Optional[Exception] = None
    for secret in secrets:
        if not secret:
            continue
        try:
            return construct_webhook_event(payload=payload, sig_header=sig_header, secret=secret, api_key=api_key)
        except Exception as ex:  # signature mismatch for this secret; try the next
            last = ex
    if last is None:
        raise ValueError("No webhook signing secret configured.")
    raise last


def stripe_key_mode(value: Optional[str]) -> str:
    key = (value or "").strip()
    if not key:
        return "missing"
    if key.startswith("rk_test_"):
        return "restricted_test"
    if key.startswith("sk_test_"):
        return "secret_test"
    if key.startswith("rk_live_"):
        return "restricted_live"
    if key.startswith("sk_live_"):
        return "secret_live"
    if key.startswith("pk_test_"):
        return "publishable_test"
    if key.startswith("pk_live_"):
        return "publishable_live"
    return "configured_unknown"


def stripe_env_flag_enabled(
    name: str,
    *,
    env: Optional[Mapping[str, str]] = None,
) -> bool:
    source = os.environ if env is None else env
    return (source.get(name) or "").strip().lower() in _TRUE_ENV_VALUES


def stripe_live_session_enabled(
    session_kind: str,
    *,
    env: Optional[Mapping[str, str]] = None,
) -> bool:
    source = os.environ if env is None else env
    api_mode = stripe_key_mode(source.get("STRIPE_API_KEY"))
    if api_mode not in _LIVE_KEY_MODES:
        return True
    if session_kind == "checkout":
        return stripe_env_flag_enabled("STRIPE_LIVE_CHECKOUT_ENABLED", env=source)
    if session_kind == "portal":
        return stripe_env_flag_enabled("STRIPE_LIVE_PORTAL_ENABLED", env=source)
    # Platform-admin refund/void/credit authority (FD-OPS-024) — each action
    # gets its own kill switch, same shape as checkout/portal above, so one
    # can be proven and enabled independently of the others.
    if session_kind == "refund":
        return stripe_env_flag_enabled("STRIPE_LIVE_REFUND_ENABLED", env=source)
    if session_kind == "void":
        return stripe_env_flag_enabled("STRIPE_LIVE_VOID_ENABLED", env=source)
    if session_kind == "credit":
        return stripe_env_flag_enabled("STRIPE_LIVE_CREDIT_ENABLED", env=source)
    # Dunning-engine reinstatement fee (G1 staged nonpayment policy).
    if session_kind == "dunning_fee":
        return stripe_env_flag_enabled("STRIPE_LIVE_DUNNING_ENABLED", env=source)
    # Provider payments (G1) — Stripe Connect onboarding links and the
    # owner-facing Checkout Session that pays a provider invoice.
    if session_kind == "provider_payments":
        return stripe_env_flag_enabled("STRIPE_LIVE_PROVIDER_PAYMENTS_ENABLED", env=source)
    # Trainer billing packages (G1) — Stripe Connect onboarding links and the
    # owner-facing Checkout Session that buys a lesson package.
    if session_kind == "trainer_agreement_invoices":
        return stripe_env_flag_enabled("STRIPE_LIVE_TRAINER_AGREEMENT_INVOICES_ENABLED", env=source)
    if session_kind == "trainer_agreement_ach":
        return stripe_env_flag_enabled("STRIPE_LIVE_TRAINER_AGREEMENT_ACH_ENABLED", env=source)
    if session_kind == "trainer_packages":
        return stripe_env_flag_enabled("STRIPE_LIVE_TRAINER_PACKAGES_ENABLED", env=source)
    # Bank transfer (ACH Direct Debit) as a second rail for trainer packages
    # (FD-2026-09-27-36/-37): its own kill switch because credits on this rail
    # wait for settlement and the platform webhook endpoint must carry the two
    # async Checkout events before it is turned on.
    if session_kind == "trainer_package_ach":
        return stripe_env_flag_enabled("STRIPE_LIVE_TRAINER_PACKAGE_ACH_ENABLED", env=source)
    # Bank transfer on the other two Connect surfaces (FD-2026-09-28-39), each
    # with its own kill switch like the trainer-package one.
    if session_kind == "provider_invoice_ach":
        return stripe_env_flag_enabled("STRIPE_LIVE_PROVIDER_INVOICE_ACH_ENABLED", env=source)
    if session_kind == "barn_invoice_ach":
        return stripe_env_flag_enabled("STRIPE_LIVE_BARN_INVOICE_ACH_ENABLED", env=source)
    # Barn invoice collection (G1) — the barn's own Stripe Connect onboarding
    # link and the owner-facing Checkout Session that pays a barn invoice
    # (routes/billing.py). Closes the founder-flagged gap that barn invoicing
    # was bookkeeping-only while every other G1 money surface was real.
    if session_kind == "barn_invoices":
        return stripe_env_flag_enabled("STRIPE_LIVE_BARN_INVOICES_ENABLED", env=source)
    return False


def stripe_live_payment_readiness_snapshot(
    *,
    env: Optional[Mapping[str, str]] = None,
) -> dict:
    """Return a redacted live-payment readiness view without calling Stripe."""
    source = os.environ if env is None else env
    api_mode = stripe_key_mode(source.get("STRIPE_API_KEY"))
    publishable_mode = stripe_key_mode(
        source.get("STRIPE_PUBLISHABLE_KEY") or source.get("REACT_APP_STRIPE_PUBLISHABLE_KEY")
    )
    webhook_secret_configured = bool((source.get("STRIPE_WEBHOOK_SECRET") or "").strip())
    live_checkout_enabled = stripe_env_flag_enabled("STRIPE_LIVE_CHECKOUT_ENABLED", env=source)
    live_portal_enabled = stripe_env_flag_enabled("STRIPE_LIVE_PORTAL_ENABLED", env=source)
    live_founder_checkout_proof_enabled = stripe_env_flag_enabled(
        "STRIPE_LIVE_FOUNDER_CHECKOUT_PROOF_ENABLED",
        env=source,
    )
    live_automatic_tax_enabled = stripe_env_flag_enabled("STRIPE_LIVE_AUTOMATIC_TAX_ENABLED", env=source)
    return {
        "provider": "stripe",
        "activation_target": "live_payment_readiness",
        "api_key_mode": api_mode,
        "publishable_key_mode": publishable_mode,
        "webhook_secret_configured": webhook_secret_configured,
        "live_key_configured": api_mode in _LIVE_KEY_MODES,
        "live_checkout_enabled": live_checkout_enabled,
        "live_portal_enabled": live_portal_enabled,
        "live_founder_checkout_proof_enabled": live_founder_checkout_proof_enabled,
        "live_automatic_tax_enabled": live_automatic_tax_enabled,
        "live_money_enabled": live_checkout_enabled or live_portal_enabled,
    }


def stripe_test_mode_activation_snapshot(
    *,
    env: Optional[Mapping[str, str]] = None,
    allowed_origins: Optional[Sequence[str]] = None,
    catalog_ready: bool = False,
) -> dict:
    """Return a redacted test-mode readiness view for activation proof packets."""
    source = os.environ if env is None else env
    api_mode = stripe_key_mode(source.get("STRIPE_API_KEY"))
    publishable_mode = stripe_key_mode(
        source.get("STRIPE_PUBLISHABLE_KEY") or source.get("REACT_APP_STRIPE_PUBLISHABLE_KEY")
    )
    webhook_secret_configured = bool((source.get("STRIPE_WEBHOOK_SECRET") or "").strip())
    origin_count = len([origin for origin in (allowed_origins or []) if origin])
    test_mode_ready = (
        api_mode in {"restricted_test", "secret_test"}
        and webhook_secret_configured
        and origin_count > 0
        and bool(catalog_ready)
    )
    return {
        "provider": "stripe",
        "activation_target": "test_mode",
        "api_key_mode": api_mode,
        "publishable_key_mode": publishable_mode,
        "webhook_secret_configured": webhook_secret_configured,
        "allowed_origin_count": origin_count,
        "catalog_ready": bool(catalog_ready),
        "test_mode_ready": test_mode_ready,
        "live_money_enabled": False,
        "live_checkout_enabled": False,
        "live_portal_enabled": False,
    }
