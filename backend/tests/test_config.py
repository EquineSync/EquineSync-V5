"""Unit tests for centralized config & startup validation (Phase 2A).

These are pure-function tests using explicit ``env`` mappings — they do not
touch the real process environment or hit the running server.
"""
import pytest

from core.config import (
    CANONICAL_PRODUCTION_CORS_ORIGINS,
    ConfigError,
    auth_rate_limit,
    get_cors_origins,
    is_production,
    rate_limit_enabled,
    resolve_jwt_secret,
    validate_config,
)

STRONG_SECRET = "a" * 46  # mimics the 46-char production-style secret

BASE_ENV = {"MONGO_URL": "mongodb://localhost:27017", "DB_NAME": "equinesync"}


# ---------------- is_production ----------------

def test_is_production_defaults_to_development():
    assert is_production({}) is False
    assert is_production({"APP_ENV": "development"}) is False


@pytest.mark.parametrize("val", ["production", "PROD", " Production "])
def test_is_production_true_variants(val):
    assert is_production({"APP_ENV": val}) is True


# ---------------- resolve_jwt_secret ----------------

def test_resolve_returns_strong_secret_unchanged():
    env = {**BASE_ENV, "JWT_SECRET": STRONG_SECRET}
    assert resolve_jwt_secret(env) == STRONG_SECRET


@pytest.mark.parametrize("bad", ["", "change-me", "secret", "short", "dev"])
def test_resolve_rejects_insecure_secret_in_production(bad):
    env = {**BASE_ENV, "APP_ENV": "production", "JWT_SECRET": bad}
    with pytest.raises(ConfigError):
        resolve_jwt_secret(env)


def test_resolve_generates_ephemeral_secret_in_development():
    env = {**BASE_ENV, "JWT_SECRET": "change-me"}  # insecure but dev
    secret = resolve_jwt_secret(env)
    assert secret and secret != "change-me"
    assert len(secret) >= 16


def test_resolve_missing_secret_in_development_does_not_raise():
    env = dict(BASE_ENV)  # no JWT_SECRET
    secret = resolve_jwt_secret(env)
    assert len(secret) >= 16


# ---------------- validate_config ----------------

def test_validate_passes_with_valid_dev_env():
    validate_config({**BASE_ENV, "JWT_SECRET": STRONG_SECRET})


def test_validate_passes_with_valid_production_env():
    validate_config({
        **BASE_ENV,
        "APP_ENV": "production",
        "JWT_SECRET": STRONG_SECRET,
        "CORS_ORIGINS": "https://app.equinesync.com",
    })


@pytest.mark.parametrize("missing", ["MONGO_URL", "DB_NAME"])
def test_validate_raises_when_required_var_missing(missing):
    env = {**BASE_ENV, "JWT_SECRET": STRONG_SECRET}
    env.pop(missing)
    with pytest.raises(ConfigError):
        validate_config(env)


def test_validate_production_requires_strong_jwt_secret():
    env = {**BASE_ENV, "APP_ENV": "production", "JWT_SECRET": "change-me"}
    with pytest.raises(ConfigError):
        validate_config(env)


def test_validate_production_requires_jwt_secret_present():
    env = {**BASE_ENV, "APP_ENV": "production"}  # no JWT_SECRET
    with pytest.raises(ConfigError):
        validate_config(env)


@pytest.mark.parametrize("secret", [None, "", "   ", "Bearer", "bEArer   "])
def test_enabled_revenuecat_webhook_requires_a_usable_secret(secret):
    env = {**BASE_ENV, "REVENUECAT_WEBHOOK_ENABLED": "true"}
    if secret is not None:
        env["REVENUECAT_WEBHOOK_SECRET"] = secret
    with pytest.raises(ConfigError, match="REVENUECAT_WEBHOOK_SECRET"):
        validate_config(env)


def test_revenuecat_webhook_rejects_unknown_enablement_values():
    with pytest.raises(ConfigError, match="REVENUECAT_WEBHOOK_ENABLED"):
        validate_config({**BASE_ENV, "REVENUECAT_WEBHOOK_ENABLED": "typo"})


def test_disabled_revenuecat_webhook_allows_startup_without_secret():
    validate_config({**BASE_ENV, "REVENUECAT_WEBHOOK_ENABLED": "false"})


# ---------------- CORS ----------------

def test_cors_dev_defaults_to_wildcard():
    assert get_cors_origins({}) == ["*"]


def test_cors_dev_parses_comma_list():
    assert get_cors_origins({"CORS_ORIGINS": "https://a.com/, https://b.com"}) == [
        "https://a.com",
        "https://b.com",
    ]


def test_cors_production_rejects_wildcard():
    with pytest.raises(ConfigError):
        get_cors_origins({"APP_ENV": "production", "CORS_ORIGINS": "*"})


def test_cors_production_rejects_empty():
    with pytest.raises(ConfigError):
        get_cors_origins({"APP_ENV": "production"})


def test_cors_production_accepts_explicit_origins():
    assert get_cors_origins({
        "APP_ENV": "production",
        "CORS_ORIGINS": "https://app.equinesync.com",
    }) == [
        "https://app.equinesync.com",
        "https://www.equine-sync.com",
        "capacitor://www.equine-sync.com",
        "https://app.equine-sync.com",
        "capacitor://app.equine-sync.com",
    ]


def test_cors_production_includes_canonical_launch_frontend():
    assert get_cors_origins({
        "APP_ENV": "production",
        "CORS_ORIGINS": "https://admin.equine-sync.com/",
    }) == [
        "https://admin.equine-sync.com",
        "https://www.equine-sync.com",
        "capacitor://www.equine-sync.com",
        "https://app.equine-sync.com",
        "capacitor://app.equine-sync.com",
        "https://app.equinesync.com",
    ]


def test_validate_production_rejects_wildcard_cors():
    env = {**BASE_ENV, "APP_ENV": "production", "JWT_SECRET": STRONG_SECRET, "CORS_ORIGINS": "*"}
    with pytest.raises(ConfigError):
        validate_config(env)


# ---------------- rate limiting config ----------------

def test_rate_limit_enabled_by_default():
    assert rate_limit_enabled({}) is True


@pytest.mark.parametrize("val", ["false", "0", "no", "off", "FALSE"])
def test_rate_limit_can_be_disabled(val):
    assert rate_limit_enabled({"RATE_LIMIT_ENABLED": val}) is False


def test_auth_rate_limit_is_strict_in_production():
    assert auth_rate_limit({"APP_ENV": "production"}) == "5/minute"


def test_auth_rate_limit_is_generous_in_development():
    assert auth_rate_limit({}) == "1000/minute"


def test_auth_rate_limit_honors_explicit_override():
    assert auth_rate_limit({"AUTH_RATE_LIMIT": "3/minute"}) == "3/minute"


# ---------------- shell origins (founder decisions, 12 and 14 Sep 2026) ----------------

def test_cors_production_admits_both_capacitor_shell_origins():
    """The shells serve the bundle as www.equine-sync.com (capacitor.config.json
    server.hostname; canonical host per cutover plan section 4.6). Android's origin
    is the https canonical host; iOS keeps the capacitor scheme because WKWebView
    reserves http and https. Both must pass the production allowlist without a
    per-service CORS_ORIGINS edit."""
    env = {**BASE_ENV, "APP_ENV": "production", "JWT_SECRET": "x" * 64, "CORS_ORIGINS": "https://www.equine-sync.com"}
    origins = get_cors_origins(env)
    assert "https://www.equine-sync.com" in origins  # Android shell and the web app
    assert "capacitor://www.equine-sync.com" in origins  # iOS shell
    assert "https://localhost" not in origins and "capacitor://localhost" not in origins  # no generic local origins


def test_cors_production_keeps_previous_shell_origin_for_one_release():
    """A shell installed before the hostname change still presents
    app.equine-sync.com as its origin (the hostname is baked into the build).
    Cutover plan section 4.6 keeps both old origins for one release so those
    installs keep working; remove them once the www-origin build ships."""
    env = {**BASE_ENV, "APP_ENV": "production", "JWT_SECRET": "x" * 64, "CORS_ORIGINS": "https://www.equine-sync.com"}
    origins = get_cors_origins(env)
    assert "https://app.equine-sync.com" in origins  # previous Android shell / old web host
    assert "capacitor://app.equine-sync.com" in origins  # previous iOS shell
    assert origins.index("https://www.equine-sync.com") < origins.index("https://app.equine-sync.com")  # canonical first


def test_shell_hostname_matches_canonical_cors_origin():
    import json
    from pathlib import Path
    config = json.loads((Path(__file__).resolve().parents[2] / "frontend" / "capacitor.config.json").read_text(encoding="utf-8"))
    assert config["server"]["hostname"] == "www.equine-sync.com"
    assert config["server"]["androidScheme"] == "https"
    assert "iosScheme" not in config["server"]  # iOS stays on the capacitor scheme by design
    assert f"https://{config['server']['hostname']}" == CANONICAL_PRODUCTION_CORS_ORIGINS[0]
    assert f"capacitor://{config['server']['hostname']}" in CANONICAL_PRODUCTION_CORS_ORIGINS
    assert f"capacitor://{config['server']['hostname']}" in CANONICAL_PRODUCTION_CORS_ORIGINS
