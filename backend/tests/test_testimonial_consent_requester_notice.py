"""FF-43-R005 (b), the lead on #1672 (8131759562): the person who asked for a testimonial consent is told when the
subject or a guardian revokes or declines it, behind PROVIDER_FEATURES=testimonial_consents (core/testimonial_consents).

- A revoke: "A testimonial consent was revoked", and the words ask for it to be taken down wherever it appears.
- A decline: "A testimonial request was declined".
- With no name recorded, the words say "The person" (the person's own revoke or decline) or "the person" (a guardian's).
- A deletion that ends a consent in force: "A testimonial consent ended" (B5).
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


def test_with_no_name_recorded_the_words_say_the_person(client, isolated_app_database, enabled):
    # The product answer of 29 Dec 2026 (8175279150, card 2): "The person" in B1 and B3, "the person" in B2 and B4.
    db = tcs.seed(isolated_app_database)
    adult_active, adult_waiting = _active(client), _requested(client)
    kid_active, kid_waiting = _active(client, subject=KID), _requested(client, subject=KID)
    db.testimonial_consents.update_many({}, {"$unset": {"subject_name": ""}})
    for row, uid, action in ((adult_active, ADULT, "revoke"), (adult_waiting, ADULT, "decline"),
                             (kid_active, PARENT, "revoke"), (kid_waiting, PARENT, "decline")):
        assert _party(client, row, uid, action).status_code == 200
    assert sorted(n["summary"] for n in _notices(db)) == sorted([
        "The person revoked their permission to use their testimonial. Take it down wherever it appears.",
        "The person declined the request to use their testimonial.",
        "A guardian revoked the permission to use the person's testimonial. Take it down wherever it appears.",
        "A guardian declined the request to use the person's testimonial."])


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


# B5 (the lead, 8135494029): a consent in force that the subject's account deletion ends (FF-43-R005 (e),
# core/testimonial_consents.end_for_deleted_account) tells whoever asked for it to take it down. One still waiting for a
# signature was never usable, so nothing is sent for it.
B5 = "A testimonial consent ended because the account was closed. Take it down wherever it appears."


def test_a_deletion_that_ends_a_consent_in_force_tells_the_requester(monkeypatch):
    from test_care_editor_recovery import run_db
    from core import testimonial_consents as tc

    async def check(db):
        base = {"subject_user_id": "gone", "version": 3, "requested_by": STAFF, "subject_name": "Gone Person"}
        await db.testimonial_consents.insert_many([{"id": "c-active", "status": tc.ACTIVE, **base},
                                                   {"id": "c-waiting", "status": tc.REQUESTED, **base}])
        assert await tc.end_for_deleted_account(db, "gone", at="2026-12-28T00:00:00+00:00") == 2
        notices = await db.notifications.find({"user_id": STAFF}, {"_id": 0}).to_list(None)
        assert [(n["event_id"], n["event_type"], n["title"], n["summary"], n["link"]) for n in notices] == [
            ("c-active", "testimonial_consent.ended", "A testimonial consent ended", B5, None)]
    run_db(check)


def test_a_notice_that_cannot_be_written_never_stops_the_deletion_step(monkeypatch):
    from test_care_editor_recovery import run_db
    from core import testimonial_consents as tc

    async def down(*args, **kwargs):
        raise RuntimeError("synthetic: the notice store is down")
    monkeypatch.setattr(in_app_notices, "insert_one", down)

    async def check(db):
        await db.testimonial_consents.insert_one({"id": "c-active", "status": tc.ACTIVE, "subject_user_id": "gone",
                                                  "version": 3, "requested_by": STAFF})
        assert await tc.end_for_deleted_account(db, "gone", at="2026-12-28T00:00:00+00:00") == 1
        assert (await db.testimonial_consents.find_one({"id": "c-active"}))["status"] == tc.REVOKED
    run_db(check)
