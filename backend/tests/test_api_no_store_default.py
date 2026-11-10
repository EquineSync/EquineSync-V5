"""FF-31-R006: an /api response that sets no Cache-Control of its own is never stored (lead, 10 Nov 2026).

SecurityHeadersMiddleware gives every /api response without a Cache-Control header "no-store, private": an
authenticated read or download (the QuickBooks, payroll and calendar exports, the account export, the transfer
preview, the admin CSV), a token-in-URL read (/api/invites/verify), and the public catalogs and health probes, which
set no freshness or validators and so were never stored anyway. A route that sets its own header keeps it, and paths
outside /api are untouched. The real app's middleware stack, MongoDB, synthetic people only.
"""
from __future__ import annotations

from datetime import datetime, timezone

from core.auth import create_token

BARN = "barn_no_store_default"
NO_STORE = "no-store, private"


def _iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _signed_in(db, uid: str = "no_store_admin", role: str = "admin"):
    db.barns.insert_one({"id": BARN, "name": "No Store Barn", "status": "active"})
    db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": "Ada Admin", "role": role,
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                         "minor_status": "adult", "created_at": _iso()})
    return {"Authorization": f"Bearer {create_token(uid, role, BARN)}"}


def _cache_control(response):
    return response.headers.get_list("cache-control")


def test_an_authenticated_get_is_never_stored(client, isolated_app_database):
    r = client.get("/api/account/export", headers=_signed_in(isolated_app_database))   # item d: a person's own data
    assert r.status_code == 200, r.text
    assert _cache_control(r) == [NO_STORE]


def test_an_authenticated_post_is_never_stored(client, isolated_app_database):
    r = client.post("/api/integrations/quickbooks/export", headers=_signed_in(isolated_app_database), json={})  # item a
    assert r.status_code == 200, r.text
    assert _cache_control(r) == [NO_STORE]


def test_a_token_in_the_url_read_is_never_stored(client, isolated_app_database):
    """Signed out, the token is the credential, and the reply names the invitee and the barn."""
    from datetime import timedelta
    from routes.invites import hash_token
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "No Store Barn", "status": "active"})
    token = "invite-" + "y" * 40
    db.invites.insert_one({"id": "inv_no_store", "token_hash": hash_token(token), "status": "pending",
                           "email": "invitee@example.test", "role": "horse_owner", "barn_id": BARN,
                           "expires_at": (datetime.now(timezone.utc) + timedelta(days=3)).isoformat()})
    r = client.get("/api/invites/verify", params={"token": token})
    assert r.status_code == 200, r.text
    assert r.json()["email"] == "invitee@example.test"
    assert _cache_control(r) == [NO_STORE]


def test_an_unauthenticated_catalog_and_health_probe_are_never_stored(client, isolated_app_database):
    for path in ("/api/membership/tiers", "/api/health/live"):
        r = client.get(path)
        assert r.status_code == 200, (path, r.text)
        assert _cache_control(r) == [NO_STORE], path


def test_a_route_that_sets_its_own_header_keeps_it(client, isolated_app_database):
    r = client.get("/api/billing/plans-public")
    assert r.status_code == 200, r.text
    assert _cache_control(r) == ["public, max-age=300"]


def test_paths_outside_api_are_untouched(client, isolated_app_database):
    r = client.get("/not-api/anything")
    assert r.status_code == 404
    assert _cache_control(r) == []
    assert r.headers.get("x-content-type-options") == "nosniff"   # the middleware did run


def test_the_api_boundary_and_error_replies(client, isolated_app_database):
    """The default is for /api and paths under it, whatever the status; a path that only starts with the letters
    "api" is outside it."""
    for path, status in (("/api/no-such-route", 404), ("/api/account/export", 401)):   # unsigned
        r = client.get(path)
        assert r.status_code == status, (path, r.text)
        assert _cache_control(r) == [NO_STORE], path
    for path in ("/apiary", "/api-docs/x"):
        r = client.get(path)
        assert r.status_code == 404, path
        assert _cache_control(r) == [], path
