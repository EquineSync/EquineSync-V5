"""FF-43-R005 (b), the lead on #1672 (8131759562): the person who asked for a testimonial consent is told when the
subject or a guardian revokes or declines it, behind PROVIDER_FEATURES=testimonial_consents (core/testimonial_consents).

- A revoke: "A testimonial consent was revoked", and the words ask for it to be taken down wherever it appears.
- A decline: "A testimonial request was declined".
- A guardian is never named; the words name the child, as the guardian's other notices do.
- Staff revoking or withdrawing tell no one here: they are the ones acting.
- A notice that can't be written never stops the revoke or the decline.
Real application, normal JWT, test DB; the helpers and the seeded barn are test_testimonial_consents.py's.
"""
from __future__ import annotations

import test_testimonial_consents as tcs
from core import in_app_notices

enabled = tcs.enabled   # the switch on, and the privileged session stubbed, as a fixture of this file
STAFF, ADULT, KID, PARENT = tcs.STAFF, tcs.ADULT, tcs.KID, tcs.PARENT


def _notices(db, uid=STAFF):
    return list(db.notifications.find({"user_id": uid, "event_type": {"$regex": "^testimonial_consent\\."}},
                                      {"_id": 0}))


def _requested(client, subject=ADULT):
    r = tcs.ask(client, subject=subject)
    assert r.status_code == 201, r.text
    return r.json()


def _active(client, subject=ADULT):
    row = _requested(client, subject)
    assert tcs.sign(client, row, subject).status_code == 200
    if subject == KID:
        assert tcs.sign(client, row, PARENT).status_code == 200
    return row


def _party(client, row, uid, action):
    return client.post(f"{tcs.MINE}/{row['id']}/{action}", headers=tcs.h(uid), json={"reason": "Synthetic reason"})


def test_the_requester_is_told_when_the_person_revokes(client, isolated_app_database, enabled):
    db = tcs.seed(isolated_app_database)
    row = _active(client)
    assert _party(client, row, ADULT, "revoke").status_code == 200
    [notice] = _notices(db)
    assert {k: notice[k] for k in ("event_type", "event_id", "category", "title", "summary", "link")} == {
        "event_type": "testimonial_consent.revoked", "event_id": row["id"], "category": "account",
        "title": "A testimonial consent was revoked",
        "summary": "Tc-Adult revoked their permission to use their testimonial. Take it down wherever it appears.",
        "link": None}


def test_the_requester_is_told_when_the_person_declines(client, isolated_app_database, enabled):
    db = tcs.seed(isolated_app_database)
    row = _requested(client)
    assert _party(client, row, ADULT, "decline").status_code == 200
    [notice] = _notices(db)
    assert (notice["event_type"], notice["title"], notice["summary"]) == (
        "testimonial_consent.declined", "A testimonial request was declined",
        "Tc-Adult declined the request to use their testimonial.")


def test_a_guardian_is_not_named_and_the_child_is(client, isolated_app_database, enabled):
    db = tcs.seed(isolated_app_database)
    active = _active(client, subject=KID)
    waiting = _requested(client, subject=KID)
    assert _party(client, active, PARENT, "revoke").status_code == 200
    assert _party(client, waiting, PARENT, "decline").status_code == 200
    told = {n["event_type"]: n["summary"] for n in _notices(db)}
    assert told == {
        "testimonial_consent.revoked":
            "A guardian revoked the permission to use Tc-Kid's testimonial. Take it down wherever it appears.",
        "testimonial_consent.declined": "A guardian declined the request to use Tc-Kid's testimonial."}
    assert not any("Tc-Parent" in summary for summary in told.values())


def test_staff_revoking_or_withdrawing_tell_no_one_here(client, isolated_app_database, enabled):
    db = tcs.seed(isolated_app_database)
    active = _active(client)
    waiting = _requested(client)
    assert client.post(f"{tcs.URL}/{active['id']}/revoke", headers=tcs.h(STAFF),
                       json={"reason": "Asked by phone"}).status_code == 200
    assert client.post(f"{tcs.URL}/{waiting['id']}/withdraw", headers=tcs.h(STAFF), json={}).status_code == 200
    assert _notices(db) == []


def test_a_notice_that_cannot_be_written_never_stops_the_revoke(client, isolated_app_database, enabled, monkeypatch):
    db = tcs.seed(isolated_app_database)
    row = _active(client)

    async def down(*args, **kwargs):
        raise RuntimeError("synthetic: the notice store is down")
    monkeypatch.setattr(in_app_notices, "insert_one", down)
    assert _party(client, row, ADULT, "revoke").status_code == 200
    assert db.testimonial_consents.find_one({"id": row["id"]})["status"] == "revoked"
    assert _notices(db) == []
