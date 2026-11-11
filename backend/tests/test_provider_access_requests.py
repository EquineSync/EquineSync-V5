"""Providers 5b (founder 20d, 20e, 20f; founder 19f through the lead, 11 Nov 2026): a provider asks for more time.

A provider whose FD-27 provider access to a horse is active and has an end date asks the owner side for a later end
date, and nothing else (19f dropped care areas for good; 20d: nothing about who owns the horse is requestable). The
owner side decides; barn management can't widen an owner's grant. Approving is the owner's 5a extension, reviewed and
confirmed, which answers the request with the date given. A decline may carry an explanation, sent to the provider and
never naming who declined. One open request per provider per horse. After a decline the provider asks again only after
their next completed visit with the horse (20f). Behind PROVIDER_FEATURES=provider_access_requests with
grant_extension.

Real application, normal JWT, test DB; the provider-visits screen contract's world."""
from datetime import datetime, timedelta, timezone

import pytest

from core import horse_ledger_grants as hlg
from core import provider_access_requests as par
from test_provider_recommendations_decisions import BARN_OWNER, ELSEWHERE, STRANGER, TRAINER, _visit, _world, h
from test_provider_visits_screen_contract import FREE, MANAGER, OWNER, VET

ON = "provider_access_requests,grant_extension"
MINE = "/api/service-provider/access-requests"
NOW = datetime.now(timezone.utc)
END = (NOW + timedelta(days=10)).replace(microsecond=0)
LATER = (NOW + timedelta(days=40)).replace(microsecond=0)


@pytest.fixture(autouse=True)
def on(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", ON)


def _grant(client, ends_at=END, user_id=VET, horse="pvs-h1", by=OWNER):
    body = {"category": "provider", "purpose": "Lameness work-up", "user_id": user_id,
            **({"ends_at": ends_at.isoformat()} if ends_at else {})}
    reviewed = client.post(f"/api/horses/{horse}/ledger-access/review", headers=h(by), json=body)
    assert reviewed.status_code == 200, reviewed.text
    made = client.post(f"/api/horses/{horse}/ledger-access", headers=h(by),
                       json={**body, "projection_version": reviewed.json()["projection_version"]})
    assert made.status_code == 200, made.text
    return made.json()["grant"]


def _ask(client, grant_id, ends_at=LATER, uid=VET, note=None):
    body = {"grant_id": grant_id, "ends_at": ends_at if isinstance(ends_at, str) else ends_at.isoformat(),
            **({"note": note} if note is not None else {})}
    return client.post(MINE, headers=h(uid), json=body)


def _asked(client, grant_id, **over):
    made = _ask(client, grant_id, **over)
    assert made.status_code == 201, made.text
    return made.json()


def _mine(client, uid=VET):
    got = client.get(MINE, headers=h(uid))
    assert got.status_code == 200, got.text
    return got.json()["items"]


def _waiting(client, uid=OWNER, horse="pvs-h1"):
    return client.get(f"/api/horses/{horse}/access-requests", headers=h(uid))


def _decline(client, rid, uid=OWNER, explanation=None):
    return client.post(f"/api/access-requests/{rid}/decline", headers=h(uid),
                       json={} if explanation is None else {"explanation": explanation})


def _extend(client, grant_id, ends_at, uid=OWNER):
    """The owner's 5a extension, as the panel does it: the review of what it means, then confirmed."""
    review = client.get(f"/api/horses/pvs-h1/ledger-access/{grant_id}/extension", headers=h(uid),
                        params={"ends_at": ends_at.isoformat()})
    if review.status_code != 200:
        return review
    return client.post(f"/api/horses/pvs-h1/ledger-access/{grant_id}/extend", headers=h(uid),
                       json={"ends_at": review.json()["ends_at"], "confirmed": True})


def _stored(db, rid):
    return db[par.COLLECTION].find_one({"id": rid}, {"_id": 0})


def _notices(db, uid, event):
    return list(db.notifications.find({"user_id": uid, "event_type": event}, {"_id": 0}))


@pytest.mark.parametrize("features", ["", "provider_access_requests", "grant_extension"])
def test_every_route_is_404_unless_both_switches_are_on(client, isolated_app_database, monkeypatch, features):
    db = isolated_app_database
    _world(db)
    grant = _grant(client)
    monkeypatch.setenv("PROVIDER_FEATURES", features)
    assert client.get(MINE, headers=h(VET)).status_code == 404
    assert _ask(client, grant["id"]).status_code == 404
    assert client.post(f"{MINE}/pareq_x/withdraw", headers=h(VET)).status_code == 404
    assert _waiting(client).status_code == 404
    assert _decline(client, "pareq_x").status_code == 404
    assert db[par.COLLECTION].count_documents({}) == 0


def test_a_provider_asks_and_the_owner_side_is_told(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    grant = _grant(client)
    [before] = _mine(client)
    assert before["grant_id"] == grant["id"] and before["can_ask"] is True and before["request"] is None
    asked = _asked(client, grant["id"], note="Recheck after the nerve block.")
    assert asked["status"] == "open" and hlg.parse_iso(asked["ends_at"]) == LATER
    assert asked["note"] == "Recheck after the nerve block." and asked["explanation"] is None
    stored = _stored(db, asked["id"])
    assert stored["open_key"] == f"{VET}:pvs-h1" and hlg.parse_iso(stored["current_ends_at"]) == END
    [told] = _notices(db, OWNER, "provider.access_request.created")
    assert told["link"] == "/owner/horses/pvs-h1" and "Bella" in told["title"]
    # never who: some owner-side readers see access without who holds it (FF-07-R001, C27); the panel names them
    assert "Pvs-Vet" not in told["title"] + told["summary"] and told["title"].startswith("A provider asked")
    assert "Nothing changes until you extend it." in told["summary"]
    assert _notices(db, MANAGER, "provider.access_request.created") == []   # not barn management's to decide
    [waiting] = _waiting(client).json()["items"]
    assert waiting["id"] == asked["id"] and waiting["provider"]["full_name"] == "Pvs-Vet"
    assert waiting["note"] == "Recheck after the nerve block." and hlg.parse_iso(waiting["ends_at"]) == LATER
    assert "provider_user_id" not in waiting and "open_key" not in waiting
    [after] = _mine(client)
    assert after["request"]["id"] == asked["id"] and after["can_ask"] is False
    audited = db.audit_log.find_one({"action": "provider.access_request.created", "resource_id": asked["id"]})
    assert audited and audited["metadata"]["grant_id"] == grant["id"]


def test_approving_is_the_owners_extension_and_answers_the_request(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    grant = _grant(client)
    asked = _asked(client, grant["id"])
    done = _extend(client, grant["id"], LATER)
    assert done.status_code == 200, done.text
    assert hlg.parse_iso(done.json()["grant"]["ends_at"]) == LATER
    stored = _stored(db, asked["id"])
    assert stored["status"] == "extended" and hlg.parse_iso(stored["extended_to"]) == LATER
    assert stored["open_key"] is None and stored["decided_by_user_id"] == OWNER
    assert _waiting(client).json()["items"] == []
    [mine] = _mine(client)
    assert mine["request"]["status"] == "extended" and mine["can_ask"] is True   # they may ask for more again
    # the provider hears it through 5a's own notice, with the new date
    assert len(_notices(db, VET, "ledger_grant.extended")) == 1


def test_the_owner_may_give_a_different_later_date_and_it_answers_the_request(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    grant = _grant(client)
    asked = _asked(client, grant["id"])
    shorter = END + timedelta(days=7)
    assert _extend(client, grant["id"], shorter).status_code == 200
    stored = _stored(db, asked["id"])
    assert stored["status"] == "extended" and hlg.parse_iso(stored["extended_to"]) == shorter
    assert hlg.parse_iso(stored["ends_at"]) == LATER   # what was asked stays on the record


def test_one_open_request_per_provider_per_horse_and_withdrawing_frees_it(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    grant = _grant(client)
    first = _asked(client, grant["id"])
    again = _ask(client, grant["id"], ends_at=LATER + timedelta(days=5))
    assert again.status_code == 409 and again.json()["detail"] == par.ALREADY_OPEN
    assert client.post(f"{MINE}/{first['id']}/withdraw", headers=h(FREE)).status_code == 404   # only theirs
    gone = client.post(f"{MINE}/{first['id']}/withdraw", headers=h(VET))
    assert gone.status_code == 200 and gone.json()["status"] == "withdrawn"
    assert client.post(f"{MINE}/{first['id']}/withdraw", headers=h(VET)).status_code == 409
    assert _decline(client, first["id"]).status_code == 409   # nothing to decide
    assert _waiting(client).json()["items"] == []
    assert _ask(client, grant["id"], ends_at=LATER + timedelta(days=5)).status_code == 201
    assert db[par.COLLECTION].count_documents({"status": "open"}) == 1


def test_only_whoever_decides_as_the_owner_reads_and_declines(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    grant = _grant(client)
    asked = _asked(client, grant["id"])
    for uid in (MANAGER, BARN_OWNER, TRAINER, STRANGER, ELSEWHERE, VET, FREE):
        assert _waiting(client, uid).status_code == 404, uid
        assert _decline(client, asked["id"], uid).status_code == 404, uid
    # nor may barn management widen it by extending (5a: the owner side only)
    assert _extend(client, grant["id"], LATER, uid=MANAGER).status_code == 403
    assert _stored(db, asked["id"])["status"] == "open"
    assert _decline(client, "pareq_none").status_code == 404


def test_a_decline_sends_the_explanation_never_who_and_holds_the_next_ask_until_a_visit(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    grant = _grant(client)
    asked = _asked(client, grant["id"])
    refused = _decline(client, asked["id"], explanation="  The work-up is done; ask again if it flares.  ")
    assert refused.status_code == 200 and refused.json() == {"id": asked["id"], "status": "declined"}
    stored = _stored(db, asked["id"])
    assert stored["explanation"] == "The work-up is done; ask again if it flares." and stored["open_key"] is None
    assert hlg.parse_iso(db.horse_access_grants.find_one({"id": grant["id"]})["ends_at"]) == END   # nothing changed
    [told] = _notices(db, VET, "provider.access_request.declined")
    assert told["summary"].startswith("They said: The work-up is done; ask again if it flares.")
    assert "next completed visit" in told["summary"] and told["link"] == par.PROVIDER_LINK
    assert "Pvs-Owner" not in told["title"] + told["summary"]
    [mine] = _mine(client)
    assert mine["request"]["status"] == "declined" and mine["request"]["explanation"].startswith("The work-up")
    assert mine["can_ask"] is False and mine["ask_after_visit"] is True
    assert "decided_by_user_id" not in mine["request"]
    held = _ask(client, grant["id"])
    assert held.status_code == 409 and "next completed visit" in held.json()["detail"]
    declined_at = stored["decided_at"]
    _visit(db, "v-before", "2020-01-01T00:00:00+00:00", ["completed"])   # before the decline: no new visit
    after = (datetime.fromisoformat(declined_at) + timedelta(seconds=1)).isoformat()
    _visit(db, "v-undone", after, ["completed", "partial"])               # corrected to partial: not completed
    assert _ask(client, grant["id"]).status_code == 409
    _visit(db, "v-after", after, ["completed"])
    assert _mine(client)[0]["can_ask"] is True
    assert _ask(client, grant["id"]).status_code == 201


def test_a_decline_without_words_says_none_were_given(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    grant = _grant(client)
    asked = _asked(client, grant["id"])
    assert _decline(client, asked["id"], explanation="   ").status_code == 200
    [told] = _notices(db, VET, "provider.access_request.declined")
    assert told["summary"].startswith("No explanation was given.")
    assert _stored(db, asked["id"])["explanation"] is None


@pytest.mark.parametrize("when", ["same", "earlier", "past", "garbage"])
def test_only_a_later_end_date_may_be_asked_for(client, isolated_app_database, when):
    db = isolated_app_database
    _world(db)
    grant = _grant(client)
    value = {"same": END.isoformat(), "earlier": (END - timedelta(days=2)).isoformat(),
             "past": (NOW - timedelta(days=1)).isoformat(), "garbage": "next tuesday!"}[when]
    refused = _ask(client, grant["id"], ends_at=value)
    assert refused.status_code == 422, refused.text
    assert db[par.COLLECTION].count_documents({}) == 0


def test_only_the_providers_own_active_provider_access_with_an_end(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    grant = _grant(client)
    assert _ask(client, grant["id"], uid=FREE).status_code == 404       # someone else's access
    assert _ask(client, "grant_none").status_code == 404
    assert _ask(client, grant["id"], note="x" * (par.NOTE_LIMIT + 1)).status_code == 422
    open_ended = _grant(client, ends_at=None, horse="pvs-h2")
    assert _ask(client, open_ended["id"]).status_code == 409             # nothing to extend
    assert [i["grant_id"] for i in _mine(client)] == [grant["id"]]       # only access with an end date is offered
    assert db[par.COLLECTION].count_documents({}) == 0


def test_a_request_whose_access_ended_lapses_and_the_next_ask_closes_it(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    grant = _grant(client)
    asked = _asked(client, grant["id"])
    ended = client.post(f"/api/horses/pvs-h1/ledger-access/{grant['id']}/revoke", headers=h(OWNER),
                        json={"reason": "Work-up finished"})
    assert ended.status_code == 200, ended.text
    assert _waiting(client).json()["items"] == []                         # nothing left to decide
    assert _decline(client, asked["id"]).status_code == 409
    assert _mine(client) == []                                            # no access, nothing to ask about
    regranted = _grant(client)
    [offer] = _mine(client)
    assert offer["grant_id"] == regranted["id"] and offer["can_ask"] is True and offer["request"] is None
    fresh = _asked(client, regranted["id"])
    assert _stored(db, asked["id"])["status"] == "lapsed" and _stored(db, asked["id"])["open_key"] is None
    assert _stored(db, fresh["id"])["status"] == "open"


def test_a_press_beaten_to_the_open_slot_is_told_it_is_already_asked(client, isolated_app_database, monkeypatch):
    """Two asks at once: the other press records first (pinned here, after this one's check), so this one meets the
    unique key and is told, and one request stands: the other press's."""
    db = isolated_app_database
    _world(db)
    grant = _grant(client)
    real = par.ensure_indexes
    other = {}

    async def other_press_first(store):
        await real(store)
        if not other:
            other["row"] = {"id": "pareq_other", "grant_id": grant["id"], "horse_id": "pvs-h1", "barn_id": "pvs-barn",
                            "provider_user_id": VET, "ends_at": LATER.isoformat(), "current_ends_at": grant["ends_at"],
                            "note": None, "status": "open", "open_key": f"{VET}:pvs-h1", "created_at": NOW.isoformat(),
                            "updated_at": NOW.isoformat(), "decided_at": None, "decided_by_user_id": None,
                            "explanation": None, "extended_to": None, "version": 1}
            await store[par.COLLECTION].insert_one(dict(other["row"]))

    monkeypatch.setattr(par, "ensure_indexes", other_press_first)
    lost = _ask(client, grant["id"], ends_at=LATER + timedelta(days=1))
    assert lost.status_code == 409 and lost.json()["detail"] == par.ALREADY_OPEN
    assert [r["id"] for r in db[par.COLLECTION].find({}, {"_id": 0, "id": 1})] == ["pareq_other"]
    assert _notices(db, OWNER, "provider.access_request.created") == []   # the losing press told nobody


def test_a_request_made_of_the_owners_before_a_sale_lapses_even_if_the_new_owner_keeps_the_access(client, isolated_app_database):
    """A sale holds the grant; a new owner who keeps it makes the same grant active again. The request was made of the
    owners before, so it no longer asks anything of anyone: the new owner isn't shown it and can't decline it, the
    provider reads it as lapsed and may ask the new owners, and an extension by the new owner doesn't answer it."""
    db = isolated_app_database
    _world(db)
    grant = _grant(client)
    asked = _asked(client, grant["id"], note="Written to the owner before the sale.")
    sold = datetime.now(timezone.utc).isoformat()
    # as a transfer leaves the horse (core/horse_ownership_transfers), and as keeping a held grant leaves it: active
    db.horses.update_one({"id": "pvs-h1"}, {"$set": {"owner_id": STRANGER, "ownership_transfer_last_at": sold}})
    assert _waiting(client, STRANGER).json()["items"] == []
    assert _decline(client, asked["id"], STRANGER).status_code == 409
    [mine] = _mine(client)
    assert mine["request"]["status"] == "lapsed" and mine["can_ask"] is True
    assert _extend(client, grant["id"], LATER, uid=STRANGER).status_code == 200
    assert _stored(db, asked["id"])["status"] == "open"   # not answered by the new owner's extension; reads lapsed
    assert _mine(client)[0]["request"]["status"] == "lapsed"
    again = _asked(client, grant["id"], ends_at=LATER + timedelta(days=10))   # asking the new owners closes it
    assert _stored(db, asked["id"])["status"] == "lapsed" and _stored(db, again["id"])["status"] == "open"
    assert [i["id"] for i in _waiting(client, STRANGER).json()["items"]] == [again["id"]]


def test_a_decline_by_the_owners_before_a_sale_holds_nothing_back_from_the_new_owners(client, isolated_app_database):
    """As a request made of the owners before a sale asks nothing of the new ones, their decline holds nothing back:
    the provider may ask the new owners at once, with no visit first."""
    db = isolated_app_database
    _world(db)
    grant = _grant(client)
    asked = _asked(client, grant["id"])
    assert _decline(client, asked["id"], explanation="Not this season.").status_code == 200
    assert _ask(client, grant["id"]).status_code == 409   # the owners who declined: a visit first
    sold = datetime.now(timezone.utc).isoformat()   # after the decline, before the new request
    db.horses.update_one({"id": "pvs-h1"}, {"$set": {"owner_id": STRANGER, "ownership_transfer_last_at": sold}})
    [mine] = _mine(client)
    assert mine["can_ask"] is True and mine["ask_after_visit"] is False
    fresh = _asked(client, grant["id"])
    assert [i["id"] for i in _waiting(client, STRANGER).json()["items"]] == [fresh["id"]]


def test_the_decline_audit_keeps_the_owner_sides_words_out_and_only_the_deciders_are_told(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    grant = _grant(client)
    asked = _asked(client, grant["id"])
    for uid in (MANAGER, BARN_OWNER, TRAINER):
        assert _notices(db, uid, "provider.access_request.created") == [], uid   # barn roles never decide this
    assert _decline(client, asked["id"], explanation="Private reasons about the horse.").status_code == 200
    audited = db.audit_log.find_one({"action": "provider.access_request.declined", "resource_id": asked["id"]})
    assert audited and "explanation" not in audited["metadata"]
    assert "Private reasons" not in str(audited)


def test_an_extension_stands_when_answering_the_requests_fails(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _world(db)
    grant = _grant(client)
    asked = _asked(client, grant["id"])

    async def broken(*_args, **_kwargs):
        raise RuntimeError("the requests store is down")

    monkeypatch.setattr(par, "answer_with_extension", broken)
    done = _extend(client, grant["id"], LATER)
    assert done.status_code == 200, done.text   # saved and audited before the hook; the hook never fails it
    assert hlg.parse_iso(db.horse_access_grants.find_one({"id": grant["id"]})["ends_at"]) == LATER
    assert _stored(db, asked["id"])["status"] == "open"
    assert _mine(client)[0]["request"]["status"] == "lapsed"   # it already lasts as long as asked
