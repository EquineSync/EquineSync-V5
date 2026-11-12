"""Providers 5a (lead, 11 Nov 2026, option C): the owner side extends a provider's ledger access in place, instead of
revoking and reissuing it. Only provider access, only while it is active, only with an end date to move, and only
later: the same grant, the same terms and view, a later end, recorded in the grant's history and audited, and the
provider is told. Behind PROVIDER_FEATURES=grant_extension. Care areas were not built: every care record a grant shows
is material under FD-27 (the no-hide rule), which only the founder can change.

The FD-27 grants harness: the real router over the fake DB."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from core import horse_ledger_grants as hlg
from test_horse_ledger_grants import MANAGER, OWNER, TRAINER, VET, _client, _db, _grant, _quiet_audit  # noqa: F401

NOW = datetime.now(timezone.utc)
END = (NOW + timedelta(days=10)).replace(microsecond=0)
LATER = (NOW + timedelta(days=40)).replace(microsecond=0)


@pytest.fixture(autouse=True)
def on(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "grant_extension")


def _vet_grant(db, by=OWNER, ends_at=END.isoformat()):
    made = _grant(db, by, user_id="vet-1", **({"ends_at": ends_at} if ends_at else {}))
    assert made.status_code == 200, made.text
    return made.json()["grant"]


def _extend(db, grant_id, ends_at, by=OWNER, confirmed=True):
    return _client(db, by).post(f"/api/horses/h-bella/ledger-access/{grant_id}/extend",
                                json={"ends_at": ends_at, "confirmed": confirmed})


def _row(db, grant_id):
    return next(r for r in getattr(db, hlg.COLLECTION).rows if r["id"] == grant_id)


def test_off_offers_nothing_and_the_route_is_404(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "")
    db = _db()
    grant = _vet_grant(db)
    assert _extend(db, grant["id"], LATER.isoformat()).status_code == 404
    items = _client(db, OWNER).get("/api/horses/h-bella/ledger-access").json()["items"]
    assert [i["can_extend"] for i in items] == [False]


def test_the_owner_extends_a_providers_access_in_place(_quiet_audit):
    db = _db()
    grant = _vet_grant(db)
    listed = _client(db, OWNER).get("/api/horses/h-bella/ledger-access").json()["items"]
    assert [i["can_extend"] for i in listed] == [True]
    done = _extend(db, grant["id"], LATER.isoformat())
    assert done.status_code == 200, done.text
    after = done.json()["grant"]
    assert after["id"] == grant["id"] and after["status"] == "active"
    assert hlg.parse_iso(after["ends_at"]) == LATER and after["redactions"] == grant["redactions"]
    last = after["history"][-1]
    assert last["event"] == "extended" and hlg.parse_iso(last["previous_ends_at"]) == END
    assert hlg.parse_iso(last["ends_at"]) == LATER and "actor_user_id" not in last   # no account ids in the answer
    assert _row(db, grant["id"])["history"][-1]["actor_user_id"] == OWNER["id"]      # the record keeps who did it
    [audited] = [a for a in _quiet_audit if a["action"] == "ledger_grant.extended"]
    assert audited["resource_id"] == grant["id"] and hlg.parse_iso(audited["metadata"]["ends_at"]) == LATER
    told = [n for n in db.notifications.rows if n.get("event_type") == "ledger_grant.extended"]
    assert [n["user_id"] for n in told] == ["vet-1"] and "was set to end on" in told[0]["summary"]
    # the provider's read lasts past the old end date
    between = END + timedelta(days=5)
    rows = asyncio.run(hlg.active_grants_for_user(db, VET, between))
    assert [r["id"] for r in rows] == [grant["id"]]


@pytest.mark.parametrize("when", ["same", "earlier", "past", "garbage"])
def test_only_a_later_end_date_is_taken(when):
    db = _db()
    grant = _vet_grant(db)
    value = {"same": END.isoformat(), "earlier": (END - timedelta(days=2)).isoformat(),
             "past": (NOW - timedelta(days=1)).isoformat(), "garbage": "next tuesday!"}[when]
    refused = _extend(db, grant["id"], value)
    assert refused.status_code == 422, refused.text
    assert hlg.parse_iso(_row(db, grant["id"])["ends_at"]) == END


def test_only_active_provider_access_with_an_end_date_is_extended():
    db = _db()
    open_ended = _vet_grant(db, ends_at=None)
    assert _extend(db, open_ended["id"], LATER.isoformat()).status_code == 409   # nothing to extend
    db2 = _db()
    ended = _vet_grant(db2)
    assert _client(db2, OWNER).post(f"/api/horses/h-bella/ledger-access/{ended['id']}/revoke",
                                    json={"reason": "No longer needed"}).status_code == 200
    assert _extend(db2, ended["id"], LATER.isoformat()).status_code == 409
    db3 = _db()
    other = hlg.new_grant(horse={"id": "h-bella", "barn_id": "barn-1"}, grantor=OWNER, grantor_kind="owner",
                          category=hlg.CATEGORY_BOARDING_FACILITY, grantee_user_id="mgr-1", grantee_email=None,
                          redactions=[], ends_at=END.isoformat(), note=None, now=NOW)
    getattr(db3, hlg.COLLECTION).rows.append(other)
    assert _extend(db3, other["id"], LATER.isoformat()).status_code == 409   # provider access only


@pytest.mark.parametrize("who", ["manager", "trainer"])
def test_only_the_owner_side_extends(who):
    db = _db()
    grant = _vet_grant(db)
    refused = _extend(db, grant["id"], LATER.isoformat(), by={"manager": MANAGER, "trainer": TRAINER}[who])
    assert refused.status_code == 403
    listed = _client(db, MANAGER).get("/api/horses/h-bella/ledger-access").json()["items"]
    assert [i.get("can_extend") for i in listed] == [False]


def test_two_extensions_from_one_reading_never_both_apply(monkeypatch):
    """The write is conditional on the end date it read. The harness's fake refuses an update that matches nothing
    (real Mongo reports matched_count 0, which extend turns into a 409): both are checked."""
    db = _db()
    grant = _vet_grant(db)
    stale = dict(_row(db, grant["id"]))
    asyncio.run(hlg.extend(db, grant_row=stale, actor=OWNER, ends_at=LATER.isoformat(), confirmed=True))
    with pytest.raises(AssertionError, match="matched nothing"):   # the stale reading's filter matches no row
        asyncio.run(hlg.extend(db, grant_row=stale, actor=OWNER, ends_at=(LATER + timedelta(days=30)).isoformat(),
                               confirmed=True))
    assert hlg.parse_iso(_row(db, grant["id"])["ends_at"]) == LATER

    class Missed:
        matched_count = 0

    async def no_match(*args, **kwargs):
        return Missed()

    monkeypatch.setattr(hlg, "access_update", no_match)   # as Mongo answers a conditional write that matched nothing
    with pytest.raises(hlg.ShareRefused) as refused:
        asyncio.run(hlg.extend(db, grant_row=dict(_row(db, grant["id"])), actor=OWNER,
                               ends_at=(LATER + timedelta(days=30)).isoformat(), confirmed=True))
    assert refused.value.status == 409


@pytest.mark.parametrize("change", [{"account_status": "deleted"}, {"role": "horse_owner"}])
def test_a_recipient_who_may_no_longer_hold_it_gets_no_more_time(change):
    """As check_share requires at issue: an ended account, or one no longer in a role this access is for."""
    db = _db()
    grant = _vet_grant(db)
    next(u for u in db.users.rows if u["id"] == "vet-1").update(change)
    refused = _extend(db, grant["id"], LATER.isoformat())
    assert refused.status_code == 409, refused.text
    assert hlg.parse_iso(_row(db, grant["id"])["ends_at"]) == END


def test_the_person_extending_confirms_what_the_review_showed_and_the_first_review_is_never_stretched():
    """Lead, 11 Nov 2026: the extension is confirmed against exactly what the review showed for this grant (the new
    end, records added later included, its limitations), stored as extended_review. The first review's stamp stays as
    it was, and no read says that review covered the extension."""
    db = _db()
    grant = _vet_grant(db)
    unconfirmed = _extend(db, grant["id"], LATER.isoformat(), confirmed=False)
    assert unconfirmed.status_code == 422 and hlg.parse_iso(_row(db, grant["id"])["ends_at"]) == END
    shown = _client(db, OWNER).get(f"/api/horses/h-bella/ledger-access/{grant['id']}/extension",
                                   params={"ends_at": LATER.isoformat()})
    assert shown.status_code == 200, shown.text
    terms = shown.json()
    assert terms["limitations"] == [hlg.NO_HIDE_RULE, hlg.LIVE_VIEW_NOTE, hlg.REVOCATION_LIMIT]   # as the review showed
    assert hlg.parse_iso(terms["ends_at"]) == LATER and hlg.parse_iso(terms["previous_ends_at"]) == END
    assert terms["purpose"] == "Synthetic share purpose"
    assert _client(db, MANAGER).get(f"/api/horses/h-bella/ledger-access/{grant['id']}/extension",
                                    params={"ends_at": LATER.isoformat()}).status_code == 403
    first_stamp = (_row(db, grant["id"])["projection_version"], _row(db, grant["id"])["reviewed_generated_at"])
    done = _extend(db, grant["id"], LATER.isoformat()).json()["grant"]
    stored = _row(db, grant["id"])
    assert (stored["projection_version"], stored["reviewed_generated_at"]) == first_stamp   # the first review, unchanged
    confirmation = stored["extended_review"]
    assert confirmation["by_user_id"] == OWNER["id"] and hlg.parse_iso(confirmation["ends_at"]) == LATER
    assert hlg.parse_iso(confirmation["previous_ends_at"]) == END and stored["history"][-1]["confirmed"] is True
    review = done["review"]
    assert hlg.parse_iso(review["first_review_ends_at"]) == END   # never stretched to the extension
    assert hlg.parse_iso(review["extension_confirmed_until"]) == LATER and hlg.parse_iso(review["covers_until"]) == LATER
