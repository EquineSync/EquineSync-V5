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


def _person(db, role="barn_manager", barn=BARN, *, uid=None, **extra):
    uid = uid or f"ff01r003r_{role}_{uuid.uuid4().hex[:8]}"
    db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": "Ff Person", "role": role,
                         "barn_id": barn, "email_verified": True, "account_status": "active", "role_status": "active",
                         **extra})
    return {"Authorization": f"Bearer {create_token(uid, role, barn)}"}


def _barn(db, eligibility, *, synced=SYNCED, barn=BARN, **extra):
    # What checkout itself needs besides eligibility (routes/billing._barn_collection_policy): a named barn row with a
    # Connect account whose status is active.
    row = {"id": barn, "name": "Ff Barn", "payout_eligibility": eligibility,
           "stripe_connect_account_id": "acct_ff01r003r", "stripe_connect_status": "active", **extra}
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
    body = _read(client, headers)
    billing = body["areas"]["billing"]
    # The key is this deployment's setting, so it is EquineSync's, as of the read, not Stripe's last sync.
    assert (billing["state"], billing["words"], billing["source"], billing["as_of"]) == (
        "unavailable", "Test mode: no real payments", "platform", body["as_of"])
    monkeypatch.setenv("STRIPE_API_KEY", "sk_live_" + "x" * 24)
    monkeypatch.delenv("STRIPE_LIVE_BARN_INVOICES_ENABLED", raising=False)
    billing = _read(client, headers)["areas"]["billing"]
    assert (billing["state"], billing["words"]) == ("unavailable", "Live barn invoices are off")


@pytest.mark.parametrize("key", [None, "pk_live_" + "x" * 24, "pk_test_" + "x" * 24, "not-a-stripe-key"])
def test_eligible_with_no_usable_stripe_key_says_payments_are_not_set_up_not_test_mode(
        client, isolated_app_database, monkeypatch, key):
    headers = _person(isolated_app_database)
    _barn(isolated_app_database, {"stripe_status": "eligible"})
    monkeypatch.setenv("STRIPE_LIVE_BARN_INVOICES_ENABLED", "true")
    if key is None:
        monkeypatch.delenv("STRIPE_API_KEY", raising=False)
    else:
        monkeypatch.setenv("STRIPE_API_KEY", key)
    billing = _read(client, headers)["areas"]["billing"]
    assert (billing["state"], billing["words"]) == ("unavailable", "Payments are not set up")


@pytest.mark.parametrize("override,words", [
    ({"name": ""}, "Payment details need review"),
    ({"stripe_connect_status": "pending"}, "Payout setup not finished"),
    ({"stripe_connect_account_id": None}, "Payout setup not finished"),
])
def test_eligible_but_refused_by_checkout_is_never_configured(client, isolated_app_database, live_stripe, override, words):
    """Checkout's own gate (routes/billing._barn_collection_policy) also needs a named barn row, a Connect account and
    the legacy status active. Where it would refuse, the panel never says payouts are set up."""
    headers = _person(isolated_app_database)
    _barn(isolated_app_database, {"stripe_status": "eligible"}, **override)
    body = _read(client, headers)
    billing = body["areas"]["billing"]
    assert (billing["state"], billing["words"]) == ("unavailable", words)
    # A missing name is EquineSync's own record; an unfinished Connect account is what Stripe last said.
    expected = ("platform", body["as_of"]) if "name" in override else ("stripe_connect", SYNCED)
    assert (billing["source"], billing["as_of"]) == expected


@pytest.mark.parametrize("stored", ["not-a-date", "2026-13-45T99:00:00Z", 12345])
def test_a_stored_time_that_is_not_a_time_is_never_shown_as_one(client, isolated_app_database, live_stripe, stored):
    """CodeRabbit on #1678: a malformed stripe_connect_updated_at or placed_at is no source time. Eligible with no
    readable Stripe time is Unknown; any other state is EquineSync's own record, as of the read."""
    db = isolated_app_database
    headers = _person(db)
    _barn(db, {"stripe_status": "eligible"}, synced=None, stripe_connect_updated_at=stored)
    body = _read(client, headers)
    assert body["areas"]["billing"]["state"] == "unknown"
    db.barns.delete_many({})
    _barn(db, {"stripe_status": "restricted"}, synced=None, stripe_connect_updated_at=stored)
    body = _read(client, headers)
    billing = body["areas"]["billing"]
    assert (billing["words"], billing["source"], billing["as_of"]) == ("Stripe needs more information", "platform", body["as_of"])
    db.barns.delete_many({})
    _barn(db, {"stripe_status": "eligible", "admin_hold": {"active": True, "placed_at": stored}})
    body = _read(client, headers)
    assert body["areas"]["billing"]["as_of"] == body["as_of"]


def test_eligible_with_no_stripe_sync_on_record_is_never_green(client, isolated_app_database, live_stripe):
    """Green needs its source's time: an eligible record with no Stripe sync (only a seeded or migrated row could
    carry one) is not known to be current."""
    headers = _person(isolated_app_database)
    _barn(isolated_app_database, {"stripe_status": "eligible"}, synced=None)
    billing = _read(client, headers)["areas"]["billing"]
    assert (billing["state"], billing["words"]) == ("unknown", "Payout status could not be read")


@pytest.mark.parametrize("eligibility,words", [
    ({"stripe_status": "restricted"}, "Stripe needs more information"),
    ({"stripe_status": "not_started"}, "Payout setup not finished"),
])
def test_in_test_mode_the_barns_own_payout_state_is_said_first(client, isolated_app_database, monkeypatch, eligibility, words):
    """Test mode and the live switch are said only of a barn that is otherwise ready (eligible)."""
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_" + "x" * 24)
    headers = _person(isolated_app_database)
    _barn(isolated_app_database, eligibility)
    assert _read(client, headers)["areas"]["billing"]["words"] == words


def test_a_hold_is_equinesyncs_with_the_time_it_was_placed(client, isolated_app_database, live_stripe):
    headers = _person(isolated_app_database)
    placed = "2026-11-21T08:00:00+00:00"
    _barn(isolated_app_database, {"stripe_status": "eligible", "admin_hold": {"active": True, "placed_at": placed}})
    billing = _read(client, headers)["areas"]["billing"]
    assert (billing["state"], billing["words"], billing["source"], billing["as_of"]) == (
        "unavailable", "On hold by EquineSync", "platform", placed)


def test_with_no_stripe_sync_on_record_the_state_is_equinesyncs_own_as_of_now(client, isolated_app_database, live_stripe):
    """Only a Stripe sync writes stripe_connect_updated_at. The onboarding link writes a placeholder eligibility
    (provider_kyc.initial_eligibility), which is our own record, not anything Stripe said."""
    headers = _person(isolated_app_database)
    _barn(isolated_app_database, {"stripe_status": "onboarding"}, synced=None)
    body = _read(client, headers)
    billing = body["areas"]["billing"]
    assert (billing["words"], billing["source"], billing["as_of"]) == ("Payout setup not finished", "platform", body["as_of"])


def test_a_barn_kept_only_in_the_old_barn_collection_has_not_set_up_payouts(client, isolated_app_database):
    """routes/billing's Connect status reads a missing barns row as not started; a barn not yet moved to the barns
    collection is found by core.tenancy.find_barn_doc. That is a read that succeeded, not a missing one."""
    headers = _person(isolated_app_database)
    isolated_app_database.barn.insert_one({"id": BARN, "name": "Ff Old Barn"})
    billing = _read(client, headers)["areas"]["billing"]
    assert (billing["state"], billing["words"], billing["source"]) == ("unavailable", "Payout setup not finished", "platform")
    assert billing["as_of"]


@pytest.mark.parametrize("eligibility", ["broken", ["not", "a", "record"], "", [],
                                         {"stripe_status": "eligible", "admin_hold": "yes"}])
def test_a_malformed_payout_record_is_unknown_and_every_other_area_still_reads(client, isolated_app_database, live_stripe,
                                                                               eligibility):
    headers = _person(isolated_app_database)
    _barn(isolated_app_database, eligibility)
    body = _read(client, headers)
    billing = body["areas"]["billing"]
    assert (billing["state"], billing["words"]) == ("unknown", "Payout status could not be read")
    assert body["areas"]["permissions"]["words"] == "Not tracked yet" and body["counts"]["horses"]["count"] == 0


def test_a_payout_state_the_panel_does_not_know_is_unknown(client, isolated_app_database, live_stripe, monkeypatch):
    from core import provider_kyc
    monkeypatch.setattr(provider_kyc, "effective_status", lambda elig, now=None: "something_new")
    headers = _person(isolated_app_database)
    _barn(isolated_app_database, {"stripe_status": "eligible"})
    billing = _read(client, headers)["areas"]["billing"]
    assert (billing["state"], billing["words"]) == ("unknown", "Payout status could not be read")


def test_a_minor_account_is_never_shown_the_barns_payout_status(client, isolated_app_database, live_stripe, monkeypatch):
    """FD-2026-10-02-41: a minor sees no billing, whatever the role (routes/billing refuses Connect reads the same).
    The barn's row is not even read: a barns read that would fail changes nothing."""
    from core import facility_readiness
    db = isolated_app_database
    _barn(db, {"stripe_status": "restricted"})
    real_billing = facility_readiness.billing

    class Unreadable:
        async def find_one(self, *_a, **_k):
            raise AssertionError("a minor's readiness read the barn's payout row")

    async def billing_that_must_not_read(db, barn_id, now, env=None, **kw):
        class Db:
            barns = Unreadable()
        return await real_billing(Db(), barn_id, now, env, **kw)

    monkeypatch.setattr(facility_readiness, "billing", billing_that_must_not_read)
    billing = _read(client, _person(db, minor_status="minor"))["areas"]["billing"]
    assert (billing["state"], billing["words"], billing["source"]) == (
        "unavailable", "Billing is not available on this account", "platform")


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

    async def billing_with_a_broken_read(db, barn_id, now, env=None, **kw):
        class Db:
            barns = Broken()
        return await real_billing(Db(), barn_id, now, env, **kw)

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
    assert body["areas"]["permissions"] == {"state": "unavailable", "words": "Not tracked yet", "source": "platform",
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
    db.recurring_schedules.insert_many([{"id": "s1", "barn_id": BARN}, {"id": "s2", "barn_id": BARN},
                                        {"id": "s_other", "barn_id": "another_barn"}])
    body = _read(client, headers)
    counts = body["counts"]
    assert {k: v["count"] for k, v in counts.items()} == {
        "horses": 3, "owners": 1, "staff": 1, "schedules": 2, "emergency_contacts": 1}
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


@pytest.mark.parametrize("status", [{"membership_status": "ended"}, {"membership_status": "suspended"}])
def test_a_person_whose_place_in_the_barn_ended_is_refused(client, isolated_app_database, status):
    """As /dashboard/summary (routes/pulse._left_this_barn): the role still on the account does not read the barn."""
    db = isolated_app_database
    headers = _person(db, uid="ff01r003r_left")
    db.account_memberships.insert_one({"id": "m-left", "user_id": "ff01r003r_left", "account_type": "facility",
                                       "account_id": BARN, "barn_id": BARN, "role": "barn_manager",
                                       "role_status": "active", **status})
    assert client.get("/api/dashboard/readiness", headers=headers).status_code == 403


def test_a_place_ended_here_is_refused_even_while_active_in_another_barn(client, isolated_app_database):
    """The context is resolved for this barn (requested_account_id), never the person's first active place elsewhere."""
    db = isolated_app_database
    headers = _person(db, uid="ff01r003r_moved")
    row = {"user_id": "ff01r003r_moved", "account_type": "facility", "role": "barn_manager", "role_status": "active"}
    db.barns.insert_one({"id": "ff01r003r_elsewhere", "name": "Elsewhere", "status": "active"})
    db.account_memberships.insert_many([
        {"id": "m-here", **row, "account_id": BARN, "barn_id": BARN, "membership_status": "ended"},
        {"id": "m-there", **row, "account_id": "ff01r003r_elsewhere", "barn_id": "ff01r003r_elsewhere",
         "membership_status": "active"}])
    assert client.get("/api/dashboard/readiness", headers=headers).status_code == 403


def test_a_current_row_still_counts_beside_an_ended_one(client, isolated_app_database):
    db = isolated_app_database
    headers = _person(db, uid="ff01r003r_back")
    row = {"user_id": "ff01r003r_back", "account_type": "facility", "account_id": BARN, "barn_id": BARN,
           "role": "barn_manager", "role_status": "active"}
    db.account_memberships.insert_many([{"id": "m-old", **row, "membership_status": "ended"},
                                        {"id": "m-now", **row, "membership_status": "active"}])
    assert client.get("/api/dashboard/readiness", headers=headers).status_code == 200


def test_a_count_that_cannot_be_read_is_unknown_never_zero(client, isolated_app_database, monkeypatch):
    from core import facility_readiness
    real_counts = facility_readiness.counts

    class Broken:
        async def count_documents(self, *_a, **_k):
            raise RuntimeError("database unavailable")

    async def counts_with_one_broken_collection(db, barn_id, now):
        class Db:
            def __getattr__(self, name):
                return Broken() if name == "recurring_schedules" else getattr(db, name)
        return await real_counts(Db(), barn_id, now)

    monkeypatch.setattr(facility_readiness, "counts", counts_with_one_broken_collection)
    body = _read(client, _person(isolated_app_database))
    assert body["counts"]["schedules"] == {"count": None, "state": "unknown", "as_of": body["as_of"]}
    assert body["counts"]["horses"] == {"count": 0, "as_of": body["as_of"]}
