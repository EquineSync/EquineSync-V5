"""FF-02-R005 (a), the page's mirror: ``/auth/me`` names the home barn's role even when its list read answers none.

The rule reads the home role on the server (routes/adulthood.rider_age_missing), and the page reads it from the home
entry of ``barns`` (frontend/src/lib/billingAccess.js ``ownRole``). ``barns`` was sent only with more than one entry,
and ``home_role`` is stripped from the response. So when ``barns_for``'s read of the memberships answered none
(``core.active_barn.other_memberships`` answers ``[]`` on a failed read), a person standing in another barn got no
``barns``, and the page judged My Membership and the billing link on that barn's role.

``apply_active_barn`` has already read the memberships to put the request in that barn, so the home barn and the
barn stood in are both known: the response now lists them. No switch: it fixes a mirror. No new field and no words.
The real app over a real MongoDB; synthetic people only.
"""
from __future__ import annotations

import pytest

import core.active_barn as active_barn
from core.active_barn import HEADER
from core.auth import create_token
from routes.auth import _with_standing_barns

HOME, ELSEWHERE = "barn_entry_home", "barn_entry_elsewhere"


class _MembershipsUnreadable:
    """The store, but its memberships can't be read, as when that read fails."""

    def __init__(self, db):
        self._db = db

    def __getitem__(self, name):
        if name == "account_memberships":
            raise RuntimeError("the memberships could not be read")
        return self._db[name]

    def __getattr__(self, name):
        if name == "account_memberships":
            raise RuntimeError("the memberships could not be read")
        return getattr(self._db, name)


@pytest.fixture(autouse=True)
def _rider_rule(monkeypatch):
    """The FF-04-R008 rule, not IDENTITY_FEATURES=birthdate_required (which asks every account with no age)."""
    monkeypatch.setenv("IDENTITY_FEATURES", "")


@pytest.fixture
def people(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_many([{"id": HOME, "name": "Home Barn", "status": "active"},
                          {"id": ELSEWHERE, "name": "Other Barn", "status": "active"}])
    base = {"barn_id": HOME, "workspace": "barn", "email_verified": True, "account_status": "active",
            "role_status": "active", "session_version": 0}
    out = {}
    for uid, home, there in (("entry_rider", "rider", "horse_owner"), ("entry_owner", "horse_owner", "rider")):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.invalid", "full_name": uid, "role": home, **base})
        db.account_memberships.insert_one({"id": f"am_{uid}", "user_id": uid, "barn_id": ELSEWHERE,
                                           "account_id": ELSEWHERE, "account_type": "facility", "source": "invite",
                                           "role": there, "role_status": "active", "membership_status": "active"})
        token = create_token(uid, home, HOME)
        out[uid] = {"home": {"Authorization": f"Bearer {token}"},
                    "elsewhere": {"Authorization": f"Bearer {token}", HEADER: ELSEWHERE}}
    return out


@pytest.fixture
def list_read_fails(monkeypatch):
    """``barns_for`` reads the memberships from a store that can't answer that read; nothing else changes."""
    real = active_barn.barns_for

    async def barns_for(db, user, **kwargs):
        return await real(_MembershipsUnreadable(db), user, **kwargs)

    monkeypatch.setattr(active_barn, "barns_for", barns_for)


@pytest.fixture
def list_read_raises(monkeypatch):
    async def barns_for(db, user, **kwargs):
        raise RuntimeError("the barns could not be listed")

    monkeypatch.setattr(active_barn, "barns_for", barns_for)


def _entries(me):
    return [(b["barn_id"], b["role"], b["home"], b["active"], b["name"]) for b in me.get("barns", [])]


def test_a_rider_standing_elsewhere_is_listed_with_the_home_role_when_the_list_read_answers_none(
        client, people, list_read_fails):
    me = client.get("/api/auth/me", headers=people["entry_rider"]["elsewhere"]).json()
    assert (me["barn_id"], me["role"], me.get("needs_birthdate")) == (ELSEWHERE, "horse_owner", True)
    assert _entries(me) == [(HOME, "rider", True, False, "Home Barn"),
                            (ELSEWHERE, "horse_owner", False, True, "Other Barn")]
    assert "home_role" not in me            # still stripped: the page reads the home entry


def test_an_owner_standing_elsewhere_is_listed_with_the_home_role_when_the_list_read_answers_none(
        client, people, list_read_fails):
    me = client.get("/api/auth/me", headers=people["entry_owner"]["elsewhere"]).json()
    assert (me["role"], "needs_birthdate" in me) == ("rider", False)
    assert _entries(me) == [(HOME, "horse_owner", True, False, "Home Barn"),
                            (ELSEWHERE, "rider", False, True, "Other Barn")]


def test_the_two_barns_are_listed_when_the_list_cannot_be_built_at_all(client, people, list_read_raises):
    me = client.get("/api/auth/me", headers=people["entry_rider"]["elsewhere"]).json()
    # The home barn's name came from the list; the barn stood in still has its own (barn_name).
    assert _entries(me) == [(HOME, "rider", True, False, None), (ELSEWHERE, "horse_owner", False, True, "Other Barn")]


def test_at_home_nothing_is_added_when_the_list_read_answers_none(client, people, list_read_fails):
    me = client.get("/api/auth/me", headers=people["entry_rider"]["home"]).json()
    assert (me["barn_id"], me["role"], "barns" in me) == (HOME, "rider", False)


def test_when_the_list_read_answers_the_list_is_unchanged(client, people):
    me = client.get("/api/auth/me", headers=people["entry_rider"]["elsewhere"]).json()
    assert _entries(me) == [(HOME, "rider", True, False, "Home Barn"),
                            (ELSEWHERE, "horse_owner", False, True, "Other Barn")]


@pytest.mark.parametrize("user", [
    {"barn_id": HOME, "role": "rider"},                                          # sign-in: no request barn
    {"barn_id": HOME, "home_barn_id": HOME, "home_role": "rider", "role": "rider"},   # at home
])
def test_nothing_is_added_without_a_request_in_another_barn(user):
    assert _with_standing_barns(user, {}, []) == []
