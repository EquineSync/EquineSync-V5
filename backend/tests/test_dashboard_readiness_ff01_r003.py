"""FF-01-R003 (R003-2b): GET /dashboard/readiness says, area by area, what is ready, each from its own source.

Requirement: "Readiness cards state configured / awaiting review / unavailable, with an as-of time. Operational
readiness is never inferred from setup completeness." AC003: "One integration has unknown health ... The integration
shows Unknown with its source as-of time and no green-ready claim."

The lead's rulings (22 Nov 2026) give each area's words. Billing reads the barn's Stripe Connect payout eligibility;
documents read DocuSign's mode; permissions are not tracked; counts are facts, never configured; any failed or missing
source read is unknown with an as-of time.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from core.auth import create_token

BARN = "ff01r003r_barn"
SYNCED = "2026-11-20T09:15:00+00:00"


def _person(db, role="barn_manager", barn=BARN):
    uid = f"ff01r003r_{role}_{uuid.uuid4().hex[:8]}"
    db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": "Ff Person", "role": role,
                         "barn_id": barn, "email_verified": True, "account_status": "active", "role_status": "active"})
    return {"Authorization": f"Bearer {create_token(uid, role, barn)}"}


def _barn(db, eligibility, *, synced=SYNCED, barn=BARN):
    row = {"id": barn, "name": "Ff Barn", "payout_eligibility": eligibility}
    if synced:
        row["stripe_connect_updated_at"] = synced
    db.barns.insert_one(row)


def _read(client, headers):
    response = client.get("/api/dashboard/readiness", headers=headers)
    assert response.status_code == 200, response.text[:300]
    return response.json()


@pytest.fixture
def live_stripe(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_live_" + "x" * 24)
    monkeypatch.setenv("STRIPE_LIVE_BARN_INVOICES_ENABLED", "true")


@pytest.mark.parametrize("eligibility,state,words", [
    ({"stripe_status": "pending_verification"}, "awaiting_review", "Stripe is reviewing the payout details"),
    ({"stripe_status": "not_started"}, "unavailable", "Payout setup not finished"),
    ({"stripe_status": "onboarding"}, "unavailable", "Payout setup not finished"),
    ({"stripe_status": "restricted"}, "unavailable", "Stripe needs more information"),
    ({"stripe_status": "disabled"}, "unavailable", "Payouts disabled"),
    ({"stripe_status": "eligible", "admin_hold": {"active": True}}, "unavailable", "On hold by EquineSync"),
])
def test_billing_says_each_payout_state_in_its_own_words(client, isolated_app_database, live_stripe, eligibility, state, words):
    headers = _person(isolated_app_database)
    _barn(isolated_app_database, eligibility)
    billing = _read(client, headers)["areas"]["billing"]
    assert (billing["state"], billing["words"], billing["source"]) == (state, words, "stripe_connect")
    assert billing["as_of"] == SYNCED   # when Stripe last told us about this account


def test_billing_is_configured_only_when_eligible_on_a_live_key_with_live_invoices_on(client, isolated_app_database, live_stripe):
    headers = _person(isolated_app_database)
    _barn(isolated_app_database, {"stripe_status": "eligible"})
    billing = _read(client, headers)["areas"]["billing"]
    assert (billing["state"], billing["words"]) == ("configured", "Payouts are set up")


def test_an_expired_hold_is_lifted(client, isolated_app_database, live_stripe):
    headers = _person(isolated_app_database)
    expired = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    _barn(isolated_app_database, {"stripe_status": "eligible", "admin_hold": {"active": True, "expires_at": expired}})
    assert _read(client, headers)["areas"]["billing"]["state"] == "configured"


def test_eligible_in_test_mode_or_with_live_invoices_off_is_not_configured(client, isolated_app_database, monkeypatch):
    headers = _person(isolated_app_database)
    _barn(isolated_app_database, {"stripe_status": "eligible"})
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_" + "x" * 24)
    monkeypatch.setenv("STRIPE_LIVE_BARN_INVOICES_ENABLED", "true")
    billing = _read(client, headers)["areas"]["billing"]
    assert (billing["state"], billing["words"]) == ("unavailable", "Test mode: no real payments")
    monkeypatch.setenv("STRIPE_API_KEY", "sk_live_" + "x" * 24)
    monkeypatch.delenv("STRIPE_LIVE_BARN_INVOICES_ENABLED", raising=False)
    billing = _read(client, headers)["areas"]["billing"]
    assert (billing["state"], billing["words"]) == ("unavailable", "Live barn invoices are off")


def test_ac003_a_stripe_connect_read_that_fails_or_finds_nothing_is_unknown_with_its_as_of_and_never_green(
        client, isolated_app_database, live_stripe, monkeypatch):
    headers = _person(isolated_app_database)
    # No barn row at all: a missing read.
    body = _read(client, headers)
    billing = body["areas"]["billing"]
    assert (billing["state"], billing["words"]) == ("unknown", "Payout status could not be read")
    assert billing["as_of"] == body["as_of"]
    # A read that fails.
    _barn(isolated_app_database, {"stripe_status": "eligible"})
    from core import facility_readiness

    class Broken:
        async def find_one(self, *_a, **_k):
            raise RuntimeError("database unavailable")

    real_billing = facility_readiness.billing

    async def billing_with_a_broken_read(db, barn_id, now, env=None):
        class Db:
            barns = Broken()
        return await real_billing(Db(), barn_id, now, env)

    monkeypatch.setattr(facility_readiness, "billing", billing_with_a_broken_read)
    billing = _read(client, headers)["areas"]["billing"]
    assert billing["state"] == "unknown" and billing["as_of"]


@pytest.mark.parametrize("mode,state,words", [
    ("live", "configured", "Signing is live"),
    ("sandbox", "unavailable", "Test mode: signatures are not binding"),
    ("off", "unavailable", "Not set up"),
    ("misconfigured", "unavailable", "Set up incorrectly"),
    ("something-new", "unknown", "Signing status could not be read"),
])
def test_documents_say_docusign_mode_in_words_and_only_live_is_configured(client, isolated_app_database, monkeypatch, mode, state, words):
    from core import docusign_envelopes
    monkeypatch.setattr(docusign_envelopes, "mode", lambda env=None: mode)
    headers = _person(isolated_app_database)
    documents = _read(client, headers)["areas"]["documents"]
    assert (documents["state"], documents["words"], documents["source"]) == (state, words, "docusign")


def test_documents_are_unknown_if_docusign_mode_cannot_be_read(client, isolated_app_database, monkeypatch):
    """mode() only reads the environment, so in practice it cannot fail; if it ever did, the area is unknown."""
    from core import docusign_envelopes

    def broken(env=None):
        raise RuntimeError("cannot read")

    monkeypatch.setattr(docusign_envelopes, "mode", broken)
    headers = _person(isolated_app_database)
    documents = _read(client, headers)["areas"]["documents"]
    assert (documents["state"], documents["words"]) == ("unknown", "Signing status could not be read")


def test_documents_with_nothing_set_up_say_so(client, isolated_app_database, monkeypatch):
    monkeypatch.delenv("COMMS_FEATURES", raising=False)
    headers = _person(isolated_app_database)
    documents = _read(client, headers)["areas"]["documents"]
    assert (documents["state"], documents["words"]) == ("unavailable", "Not set up")


def test_permissions_are_not_tracked_yet(client, isolated_app_database):
    headers = _person(isolated_app_database)
    body = _read(client, headers)
    assert body["areas"]["permissions"] == {"state": "unavailable", "words": "Not tracked yet", "source": "equinesync",
                                            "as_of": body["as_of"]}


def test_counts_are_facts_with_an_as_of_and_never_a_readiness_state(client, isolated_app_database):
    db = isolated_app_database
    headers = _person(db)
    db.horses.insert_many([{"id": f"h{n}", "barn_id": BARN, "name": f"Horse {n}"} for n in range(3)])
    db.horses.insert_one({"id": "h_other", "barn_id": "another_barn", "name": "Elsewhere"})
    db.owners.insert_one({"id": "o1", "barn_id": BARN, "full_name": "Olive"})
    db.invites.insert_many([
        {"id": "i1", "barn_id": BARN, "status": "accepted", "role": "groom"},
        {"id": "i2", "barn_id": BARN, "status": "pending", "role": "groom"},          # not yet joined
        {"id": "i3", "barn_id": BARN, "status": "accepted", "role": "horse_owner"},   # not staff
    ])
    db.emergency_contacts.insert_many([
        {"id": "e1", "barn_id": BARN}, {"id": "e2", "barn_id": BARN, "archived_at": "2026-11-01T00:00:00+00:00"}])
    body = _read(client, headers)
    counts = body["counts"]
    assert {k: v["count"] for k, v in counts.items()} == {
        "horses": 3, "owners": 1, "staff": 1, "schedules": 0, "emergency_contacts": 1}
    assert all(v["as_of"] == body["as_of"] for v in counts.values())
    assert not any("state" in v for v in counts.values())   # a count is never configured, ready or otherwise


def test_only_setup_roles_read_readiness(client, isolated_app_database):
    for role in ("groom", "trainer", "horse_owner", "rider"):
        response = client.get("/api/dashboard/readiness", headers=_person(isolated_app_database, role=role))
        assert response.status_code == 403, (role, response.status_code)
    for role in ("admin", "barn_owner", "barn_manager"):
        assert client.get("/api/dashboard/readiness", headers=_person(isolated_app_database, role=role)).status_code == 200


def test_readiness_reads_the_barn_the_person_is_in(client, isolated_app_database, live_stripe):
    db = isolated_app_database
    _barn(db, {"stripe_status": "eligible"}, barn="ff01r003r_other")
    _barn(db, {"stripe_status": "restricted"})
    billing = _read(client, _person(db))["areas"]["billing"]
    assert billing["words"] == "Stripe needs more information"
