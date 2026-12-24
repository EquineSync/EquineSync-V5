"""FF-36-R001: an estimate shared for planning and left unanswered expires 30 days after it was shared. The family
member who sent it is told once in the app and may send it again; no money moves and no invoice changes. The
fixtures are test_event_estimate_review's: the real app on a real database."""
import asyncio
import os
from datetime import datetime, timedelta, timezone

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

from core import event_estimate_reviews as reviews, in_app_notices
from test_event_estimate_review import (  # noqa: F401
    accept, accepted_personal_review, nominate, nomination_path, planning_records, post_with_retry,
    response_body, show, two_guardians,
)
from test_training_event_costs import ITEMS, db, event, h, ok, on, set_items  # noqa: F401

KEYS = {"estimate_version", "state", "lines", "total_cents", "shared_at", "responded_at"}
NOTICE = "event_estimate.expired"


def run(db, call):
    async def go():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await call(client[db.name])
        finally:
            client.close()
    return asyncio.run(go())


def sweep(db):
    return run(db, reviews.expire_unanswered)


def current_id(db):
    row, = db.event_estimate_designations.find({})
    return row["current"]


def age(db, by, share_id=None):
    """The share was made ``by`` ago: time passing, nothing else."""
    sid = share_id or current_id(db)
    shared = datetime.now(timezone.utc) - by
    db.event_estimate_shares.update_one({"_id": sid}, {"$set": {"shared_at": shared.isoformat()}})
    return sid, (shared + timedelta(days=30)).isoformat()


def review(client, path):
    return ok(client.get(path, headers=h("sam_tc")))


def choices(client, show):
    return ok(client.get(nomination_path(show, "r_adult") + "/choices", headers=h("ada_tc")))


def notices(db):
    return list(db.notifications.find({"event_type": NOTICE}))


def test_an_estimate_left_unanswered_expires_30_days_after_it_was_shared(client, show, db, accepted_personal_review):
    row, path, version = accepted_personal_review
    shared = review(client, path)["current"]
    age(db, timedelta(days=30) - timedelta(minutes=1))
    view = review(client, path)
    assert view["current"]["estimate_version"] == shared["estimate_version"] and set(view["current"]) == KEYS
    assert "estimate_expired_at" not in choices(client, show)

    sid, due = age(db, timedelta(days=30, minutes=1))
    view = review(client, path)
    assert (view["current"], len(view["history"]), set(view)) == (None, 1, {"current", "history"})
    expired = view["history"][0]
    assert set(expired) == KEYS | {"expired_at"}, "older screens read the same keys and the same three states"
    assert (expired["estimate_version"], expired["state"], expired["responded_at"], expired["expired_at"]) == (
        sid, "shared", None, due)
    assert choices(client, show)["estimate_expired_at"] == due
    assert db.event_estimate_shares.find_one({"_id": sid}).get("expired_at") is None, "worked out at the read"

    stored = planning_records(db)
    late = client.post(path, headers=h("sam_tc"), json=response_body(version, shared, "reviewed_for_planning", "late-after-expiry"))
    assert (late.status_code, late.json().get("detail")) == (409, "This estimate expired. The family can send it again.")
    assert planning_records(db) == stored
    assert notices(db) == []


def test_the_sweep_records_it_once_and_tells_the_family_member_who_sent_it_once(
        client, show, db, accepted_personal_review):
    _, path, _ = accepted_personal_review
    sid, due = age(db, timedelta(days=31))
    assert sweep(db) == {"expired": 1}
    share = db.event_estimate_shares.find_one({"_id": sid})
    assert (share["expired_at"], share["expiry_notices_owed"], share["state"], share["responded_at"]) == (
        due, [], "shared", None)
    found = list(notices(db))
    assert len(found) == 1, found
    notice = found[0]
    assert (notice["_id"], notice["user_id"], notice["barn_id"]) == (f"event-estimate-expired-{sid}-ada_tc", "ada_tc", "barn_tc")
    assert (notice["title"], notice["summary"], notice["link"]) == (
        "Estimate Expired", "The estimate for Ada at Show expired after 30 days with no answer. You can send it again.",
        "/estimate-reviews")
    assert notice["occurred_at"] == due
    assert sweep(db) == {} and len(notices(db)) == 1
    assert review(client, path)["history"][-1]["expired_at"] == due
    # The payer sees it expired but is not told.
    assert db.notifications.count_documents({"user_id": "sam_tc", "event_type": NOTICE}) == 0


def test_a_notice_that_was_not_written_is_written_by_the_next_pass(client, show, db, monkeypatch, accepted_personal_review):
    sid, _ = age(db, timedelta(days=31))
    written = in_app_notices.update_one

    async def down(*args, **kwargs):
        raise RuntimeError("notice store unavailable")
    monkeypatch.setattr(in_app_notices, "update_one", down)
    assert sweep(db) == {"expired": 1, "notice_pending": 1}
    found = list(db.event_estimate_shares.find_one({"_id": sid})["expiry_notices_owed"])
    assert len(found) == 1, found
    owed = found[0]
    assert owed["user_id"] == "ada_tc" and notices(db) == []
    monkeypatch.setattr(in_app_notices, "update_one", written)
    assert sweep(db) == {}
    assert db.event_estimate_shares.find_one({"_id": sid})["expiry_notices_owed"] == []
    assert [n["user_id"] for n in notices(db)] == ["ada_tc"]


def test_an_answer_that_lands_before_the_sweep_writes_is_kept(client, show, db, monkeypatch, accepted_personal_review):
    row, path, version = accepted_personal_review
    shared = review(client, path)["current"]
    ok(client.post(path, headers=h("sam_tc"), json=response_body(version, shared, "declined", "answer-first")))
    sid = current_id(db)
    # The sweep read the estimate as due before the answer landed: only its compare-and-set stands in the way.
    monkeypatch.setattr(reviews, "expired_at", lambda share, now=None, **_: "2026-01-01T00:00:00+00:00")
    outcome = run(db, lambda d: reviews._expire(d, row["id"], sid, datetime.now(timezone.utc)))
    assert outcome == "conflict"
    share = db.event_estimate_shares.find_one({"_id": sid})
    assert (share["state"], "expired_at" in share, "expiry_notices_owed" in share) == ("declined", False, False)
    assert notices(db) == []


def test_an_expiry_that_lands_before_the_answer_writes_keeps_the_answer_out(
        client, show, db, monkeypatch, accepted_personal_review):
    _, path, version = accepted_personal_review
    shared = review(client, path)["current"]
    sid, due = age(db, timedelta(days=31))
    assert sweep(db) == {"expired": 1}
    stored = planning_records(db)
    # The answer read the estimate before the expiry landed: only its compare-and-set stands in the way.
    worked_out = reviews.expired_at
    monkeypatch.setattr(reviews, "expired_at", lambda share, now=None, **_: None)
    late = client.post(path, headers=h("sam_tc"), json=response_body(version, shared, "declined", "late-answer"))
    assert late.status_code == 409
    assert planning_records(db) == stored
    monkeypatch.setattr(reviews, "expired_at", worked_out)
    late = client.post(path, headers=h("sam_tc"), json=response_body(version, shared, "declined", "late-answer"))
    assert (late.status_code, late.json().get("detail")) == (409, "This estimate expired. The family can send it again.")
    share = db.event_estimate_shares.find_one({"_id": sid})
    assert (share["state"], share["responded_at"], share["expired_at"]) == ("shared", None, due)


def test_the_family_member_who_sent_it_sends_it_again_as_a_new_estimate_with_its_own_30_days(
        client, show, db, accepted_personal_review):
    row, path, version = accepted_personal_review
    first = review(client, path)["current"]
    sid, due = age(db, timedelta(days=31))
    nominated = choices(client, show)
    assert nominated["estimate_expired_at"] == due
    again = nomination_path(show, "r_adult") + "/send-again"
    sent = post_with_retry(client, db, again, "ada_tc", {"request_id": "send-again-1", "version": nominated["version"]})
    assert sent == {"id": row["id"], "version": version, "status": "active"}

    view = review(client, path)
    fresh = view["current"]
    assert fresh["estimate_version"] != sid and set(fresh) == KEYS
    assert (fresh["state"], fresh["responded_at"], fresh["lines"], fresh["total_cents"]) == (
        "shared", None, first["lines"], first["total_cents"])
    assert datetime.fromisoformat(fresh["shared_at"]) > datetime.now(timezone.utc) - timedelta(minutes=5)
    assert [(s["estimate_version"], s.get("expired_at")) for s in view["history"]] == [(sid, due)]
    old = db.event_estimate_shares.find_one({"_id": sid})
    assert (old["expired_at"], "expiry_notices_owed" in old) == (due, False), "sending it again tells nobody"
    assert "estimate_expired_at" not in choices(client, show)

    stored = planning_records(db)
    twice = client.post(again, headers=h("ada_tc"), json={"request_id": "send-again-2", "version": nominated["version"]})
    assert twice.status_code == 409 and planning_records(db) == stored
    answered = ok(client.post(path, headers=h("sam_tc"), json=response_body(version, fresh, "reviewed_for_planning", "fresh-answer")))
    assert answered["state"] == "reviewed_for_planning"
    assert sweep(db) == {} and notices(db) == []


@pytest.mark.parametrize("actor", ["sam_tc", "other_tc", "trainer_tc"])
def test_only_a_family_member_whose_nomination_named_the_payer_may_send_it_again(
        client, show, db, actor, accepted_personal_review):
    _, _, version = accepted_personal_review
    age(db, timedelta(days=31))
    stored = planning_records(db)
    refused = client.post(nomination_path(show, "r_adult") + "/send-again", headers=h(actor),
                          json={"request_id": "not-mine", "version": version})
    assert refused.status_code in {403, 404, 409}
    assert planning_records(db) == stored


def test_a_guardian_who_did_not_send_it_is_neither_told_nor_able_to_send_it_again(client, show, db, monkeypatch):
    # Robin named Lee; Lee, a guardian too, is the payer and never nominated anyone.
    two_guardians(client, show, db, monkeypatch)
    row = nominate(client, db, show, "r_teen", "robin_tc", "Lee")
    _, version = accept(client, db, row, "guardian_tc", "Tia")
    sid, due = age(db, timedelta(days=31))
    party = nomination_path(show, "r_teen")
    lee = ok(client.get(party + "/choices", headers=h("guardian_tc")))
    assert lee["status"] == "active" and "estimate_expired_at" not in lee
    stored = planning_records(db)
    refused = client.post(party + "/send-again", headers=h("guardian_tc"), json={"request_id": "lee-send-again", "version": version})
    assert refused.status_code == 404 and planning_records(db) == stored
    assert ok(client.get(party + "/choices", headers=h("robin_tc")))["estimate_expired_at"] == due
    assert sweep(db) == {"expired": 1}
    assert [n["user_id"] for n in notices(db)] == ["robin_tc"]
    sent = ok(client.post(party + "/send-again", headers=h("robin_tc"), json={"request_id": "robin-send-again", "version": version}))
    assert sent["status"] == "active" and current_id(db) != sid


def test_an_estimate_superseded_before_it_expired_is_never_expired_or_announced(
        client, show, db, accepted_personal_review):
    _, path, _ = accepted_personal_review
    first = review(client, path)["current"]
    # A cost edit shares the changed estimate at once: the first one is superseded, still unanswered.
    raised = [{**ITEMS[0], "amount_cents": ITEMS[0]["amount_cents"] + 5000}, *ITEMS[1:]]
    ok(set_items(client, show, rid="raise-before-expiry", items=raised))
    second = review(client, path)["current"]
    assert second["estimate_version"] != first["estimate_version"]
    age(db, timedelta(days=31), share_id=first["estimate_version"])
    found = [s for s in review(client, path)["history"] if s["estimate_version"] == first["estimate_version"]]
    assert len(found) == 1, found
    earlier = found[0]
    assert set(earlier) == KEYS and (earlier["state"], earlier["responded_at"]) == ("shared", None), "superseded, never expired"
    assert sweep(db) == {}
    stored = db.event_estimate_shares.find_one({"_id": first["estimate_version"]})
    assert "expired_at" not in stored and "expiry_notices_owed" not in stored
    assert "expiry_not_current_at" in stored, "passed over once, never read again"
    assert sweep(db) == {} and notices(db) == [] and "estimate_expired_at" not in choices(client, show)
    assert review(client, path)["current"] == second


def test_an_adult_who_named_themselves_payer_sees_it_expired_and_is_not_told(client, show, db):
    row = nominate(client, db, show, "r_adult", "ada_tc", "Ada")
    path, version = accept(client, db, row, "ada_tc", "Ada")
    sid, due = age(db, timedelta(days=31))
    assert sweep(db) == {"expired": 1}
    assert db.event_estimate_shares.find_one({"_id": sid})["expiry_notices_owed"] == [] and notices(db) == []
    assert ok(client.get(path, headers=h("ada_tc")))["history"][-1]["expired_at"] == due
    assert choices(client, show)["estimate_expired_at"] == due, "and may send it again"


def test_an_assignment_ended_before_the_expiry_is_written_is_not_expired(client, show, db, accepted_personal_review):
    row, path, version = accepted_personal_review
    sid, _ = age(db, timedelta(days=31))
    ended = post_with_retry(client, db, path.removesuffix("/review") + "/end", "sam_tc",
                            {"version": version, "request_id": "end-before-expiry"})
    assert ended["status"] == "ended"
    # The sweep read the assignment as active; by its write it had ended.
    assert run(db, lambda d: reviews._expire(d, row["id"], sid, datetime.now(timezone.utc))) == "conflict"
    assert sweep(db) == {}
    assert "expired_at" not in db.event_estimate_shares.find_one({"_id": sid}) and notices(db) == []


def test_with_estimate_review_off_nothing_expires_and_the_first_pass_after_records_the_wait(
        client, show, db, monkeypatch, accepted_personal_review):
    _, _, version = accepted_personal_review
    sid, due = age(db, timedelta(days=45))
    monkeypatch.delenv("FINANCE_FEATURES")
    assert sweep(db) == {}
    assert client.post(nomination_path(show, "r_adult") + "/send-again", headers=h("ada_tc"),
                       json={"request_id": "while-off", "version": version}).status_code == 404
    assert "expired_at" not in db.event_estimate_shares.find_one({"_id": sid}) and notices(db) == []
    monkeypatch.setenv("FINANCE_FEATURES", "estimate_review")
    assert sweep(db) == {"expired": 1}
    assert db.event_estimate_shares.find_one({"_id": sid})["expired_at"] == due
    assert [n["user_id"] for n in notices(db)] == ["ada_tc"]


def test_the_sweep_builds_the_indexes_it_reads(client, show, db, accepted_personal_review):
    for collection, name in (("event_estimate_designations", "current_1"), ("event_estimate_shares", "state_1_responded_at_1_shared_at_1"),
                             ("event_estimate_shares", "expiry_notices_owed.user_id_1")):
        db[collection].drop_index(name)
    sweep(db)
    assert ("current", 1) in [tuple(i["key"].items())[0] for i in db.event_estimate_designations.list_indexes()]
    shares = {i["name"]: i for i in db.event_estimate_shares.list_indexes()}
    assert "state_1_responded_at_1_shared_at_1" in shares and shares["expiry_notices_owed.user_id_1"].get("sparse") is True
