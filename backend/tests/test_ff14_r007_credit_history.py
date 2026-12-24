"""FF-14-R007 (a): a lesson package purchase lists the lesson each credit was used on, and any credit given back.

Completing a lesson that spends a package credit appends an entry to the purchase's ``lesson_credit_events``, and
reopening that lesson marks the entry restored (routes/operations.py). Both purchase lists read that record and add the
lesson's own start time from the purchase's barn, while TRAINING_FEATURES names ``packages``.
"""
from __future__ import annotations

import pytest

from test_trainer_billing_packages import _FakeDB, _client, _owner, _trainer

TRAINER, FAMILY = "/api/trainer/package-purchases", "/api/trainer-package-purchases"


def _purchase(**overrides):
    row = {"id": "tpp-1", "barn_id": "barn-1", "trainer_user_id": "trainer-1", "purchased_by_user_id": "owner-1",
           "package_name": "10-Lesson Package", "price": 500.0, "status": "active", "lesson_credits_total": 10,
           "lesson_credits_remaining": 8, "created_at": "2026-12-01T00:00:00+00:00",
           # Stored in the order they happened to be written, not by time.
           "lesson_credit_events": [
               {"id": "l-2:e2", "lesson_id": "l-2", "completed_at": "2026-12-09T17:30:00+00:00", "restored": True,
                "restored_at": "2026-12-10T09:00:00+00:00"},
               {"id": "l-1:e1", "lesson_id": "l-1", "completed_at": "2026-12-02T17:30:00+00:00", "restored": False},
               {"id": "l-3:e3", "lesson_id": "l-3", "completed_at": "2026-12-16T17:30:00+00:00", "restored": False},
               "not an entry", {"id": "no-lesson"}]}
    row.update(overrides)
    return row


def _db(*purchases):
    db = _FakeDB()
    db.trainer_package_purchases.rows.extend(purchases or [_purchase()])
    db.barns.rows.extend([{"id": "barn-1", "timezone": "America/Denver"}, {"id": "barn-2", "timezone": "Europe/Dublin"}])
    db.lessons.rows.extend([
        {"id": "l-1", "barn_id": "barn-1", "start_time": "2026-12-02T16:00:00+00:00", "notes": "private"},
        {"id": "l-2", "barn_id": "barn-1", "start_time": "2026-12-09T16:00:00+00:00"},
        # The same id in another barn is never this purchase's lesson.
        {"id": "l-3", "barn_id": "barn-2", "start_time": "2026-12-16T16:00:00+00:00"},
    ])
    return db


USES = [
    {"lesson_id": "l-1", "kind": "lesson", "lesson_start": "2026-12-02T16:00:00+00:00", "used_at": "2026-12-02T17:30:00+00:00",
     "returned": False, "returned_at": None, "returned_to": None},
    {"lesson_id": "l-2", "kind": "lesson", "lesson_start": "2026-12-09T16:00:00+00:00", "used_at": "2026-12-09T17:30:00+00:00",
     "returned": True, "returned_at": "2026-12-10T09:00:00+00:00", "returned_to": "balance"},
    {"lesson_id": "l-3", "kind": "lesson", "lesson_start": None, "used_at": "2026-12-16T17:30:00+00:00", "returned": False, "returned_at": None,
     "returned_to": None},
]


@pytest.mark.parametrize("user,path", [(_trainer(), TRAINER), (_owner(), FAMILY)])
def test_each_credit_names_the_lesson_it_was_used_on_and_any_return(monkeypatch, user, path):
    monkeypatch.setenv("TRAINING_FEATURES", "packages")
    rows = _client(user, _db())[0].get(path).json()
    assert [row["credit_uses"] for row in rows] == [USES]
    assert rows[0]["barn_timezone"] == "America/Denver"  # lessons are shown on the barn's clock


@pytest.mark.parametrize("value", [None, "lessons", "credit_expiry"])
@pytest.mark.parametrize("user,path", [(_trainer(), TRAINER), (_owner(), FAMILY)])
def test_without_the_packages_switch_no_list_carries_the_history(monkeypatch, user, path, value):
    if value is None:
        monkeypatch.delenv("TRAINING_FEATURES", raising=False)
    else:
        monkeypatch.setenv("TRAINING_FEATURES", value)
    db = _db()
    rows = _client(user, db)[0].get(path).json()
    assert len(rows) == 1 and "credit_uses" not in rows[0]
    assert rows[0]["lesson_credit_events"] == _purchase()["lesson_credit_events"]  # the record itself is unchanged


def test_a_trainers_purchases_in_two_barns_each_read_their_own_barn(monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "packages")
    elsewhere = _purchase(id="tpp-2", barn_id="barn-2", created_at="2026-12-02T00:00:00+00:00")
    rows = _client(_trainer(), _db(_purchase(), elsewhere))[0].get(TRAINER).json()
    by_id = {row["id"]: row for row in rows}
    assert [use["lesson_start"] for use in by_id["tpp-1"]["credit_uses"]] == [USES[0]["lesson_start"], USES[1]["lesson_start"], None]
    assert [use["lesson_start"] for use in by_id["tpp-2"]["credit_uses"]] == [None, None, "2026-12-16T16:00:00+00:00"]
    assert (by_id["tpp-1"]["barn_timezone"], by_id["tpp-2"]["barn_timezone"]) == ("America/Denver", "Europe/Dublin")


def test_a_purchase_with_no_credit_used_has_an_empty_history(monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "packages")
    bare = _purchase()
    bare.pop("lesson_credit_events")
    rows = _client(_owner(), _db(bare))[0].get(FAMILY).json()
    assert rows[0]["credit_uses"] == []


def test_the_history_reads_only_the_lessons_start_time(monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "packages")
    db = _db()
    asked = []
    find = db.lessons.find

    def spy(query=None, projection=None, **kwargs):
        asked.append((query, projection))
        return find(query, projection, **kwargs)

    monkeypatch.setattr(db.lessons, "find", spy)
    rows = _client(_owner(), db)[0].get(FAMILY).json()
    assert asked == [({"barn_id": "barn-1", "id": {"$in": ["l-1", "l-2", "l-3"]}}, {"_id": 0, "id": 1, "start_time": 1})]
    assert "notes" not in str(rows[0]["credit_uses"])


def test_a_failed_read_of_the_lessons_answers_no_list(monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "packages")
    db = _db()

    def broken(*args, **kwargs):
        raise ConnectionError("lessons unreadable")

    monkeypatch.setattr(db.lessons, "find", broken)
    with pytest.raises(ConnectionError):
        _client(_owner(), db)[0].get(FAMILY)


@pytest.mark.parametrize("field,where", [("credit_forfeits", "forfeited"), ("refund_due", "refund_due")])
def test_a_lesson_reopened_after_the_credits_expired_is_never_shown_as_a_credit_returned(monkeypatch, field, where):
    """After expiry was applied, reopening a lesson sends its credit to credit_forfeits or refund_due
    (trainer_package_expiry.returned_credit), keyed by the lesson and the reopen time, while the event still reads
    restored. Here l-2 was reopened once before expiry (back to the balance), delivered again, and reopened after."""
    monkeypatch.setenv("TRAINING_FEATURES", "packages")
    after = "2027-02-01T09:00:00+00:00"
    events = [*_purchase()["lesson_credit_events"][:3],
              {"id": "l-2:e4", "lesson_id": "l-2", "completed_at": "2026-12-11T17:30:00+00:00", "restored": True,
               "restored_at": after}]
    held = [{"id": "x-1", "lesson_id": "l-1", "at": after, "credits": 1},  # another lesson at the same moment
            {"id": "x-2", "lesson_id": "l-2", "at": after, "credits": 1}]
    rows = _client(_owner(), _db(_purchase(lesson_credit_events=events, **{field: held})))[0].get(FAMILY).json()
    uses = {(use["lesson_id"], use["used_at"]): use["returned_to"] for use in rows[0]["credit_uses"]}
    assert uses == {("l-1", "2026-12-02T17:30:00+00:00"): None, ("l-2", "2026-12-09T17:30:00+00:00"): "balance",
                    ("l-2", "2026-12-11T17:30:00+00:00"): where, ("l-3", "2026-12-16T17:30:00+00:00"): None}


def test_a_late_cancels_credit_says_what_used_it(monkeypatch):
    """FF-14-R007 part b writes kind "late_cancel" on the credit a late cancel used; anything else reads as a lesson."""
    monkeypatch.setenv("TRAINING_FEATURES", "packages")
    events = [{"id": "l-1:late", "lesson_id": "l-1", "kind": "late_cancel", "cancelled_at": "2026-12-02T15:00:00+00:00",
               "completed_at": "2026-12-02T15:00:00+00:00", "restored": False},
              {"id": "l-2:e", "lesson_id": "l-2", "kind": "something new", "completed_at": "2026-12-09T17:30:00+00:00",
               "restored": False}]
    rows = _client(_owner(), _db(_purchase(lesson_credit_events=events)))[0].get(FAMILY).json()
    assert [(use["lesson_id"], use["kind"], use["used_at"]) for use in rows[0]["credit_uses"]] == [
        ("l-1", "late_cancel", "2026-12-02T15:00:00+00:00"), ("l-2", "lesson", "2026-12-09T17:30:00+00:00")]


def _spent(row):
    return row["lesson_credits_total"] - sum(row.get(field) or 0 for field in (
        "lesson_credits_remaining", "refunded_credits", "forfeited_credits", "refund_due_credits"))


@pytest.mark.parametrize("user,path", [(_trainer(), TRAINER), (_owner(), FAMILY)])
@pytest.mark.parametrize("counts,unlisted", [
    ({"lesson_credits_remaining": 4, "refunded_credits": 1}, 3),
    # Credits taken out at expiry were neither used nor listed: forfeited, or owed as a refund.
    ({"lesson_credits_remaining": 0, "forfeited_credits": 3, "refund_due_credits": 1}, 4),
])
def test_an_older_purchase_counts_the_credits_used_before_uses_were_listed(monkeypatch, user, path, counts, unlisted):
    """A purchase older than the per-lesson record spent some credits with no use listed. Those are one number, so
    the history adds up to what the purchase spent."""
    monkeypatch.setenv("TRAINING_FEATURES", "packages")
    row = _client(user, _db(_purchase(**counts)))[0].get(path).json()[0]
    assert row["credit_uses"] == USES and row.get("unlisted_credits") == unlisted  # .get: a missing count fails here
    assert unlisted + sum(1 for use in row["credit_uses"] if not use["returned"]) == _spent(row)


@pytest.mark.parametrize("counts", [
    {"lesson_credits_remaining": 9},  # two uses listed, one credit spent
    {"lesson_credits_remaining": "8"},
    {"lesson_credits_remaining": None},  # read as stored: never as none left, which would count every credit as used
    {"refunded_credits": None, "lesson_credits_total": 10.0},
])
def test_a_history_that_doesnt_add_up_is_not_sent(monkeypatch, counts):
    """More uses listed than credits spent, or a count this can't read: no list, never one that disagrees with the
    purchase."""
    monkeypatch.setenv("TRAINING_FEATURES", "packages")
    row = _client(_owner(), _db(_purchase(**counts)))[0].get(FAMILY).json()[0]
    assert row["credit_uses"] is None and "unlisted_credits" not in row


@pytest.mark.parametrize("user,path", [(_trainer(), TRAINER), (_owner(), FAMILY)])
def test_an_issued_purchase_without_its_credits_left_sends_no_list(monkeypatch, user, path):
    """Its count left is what says what it spent. Without it the purchase would read as having spent every credit
    ("10 credits used before uses were listed"), so it sends no list. The counts added later mean none when missing."""
    monkeypatch.setenv("TRAINING_FEATURES", "packages")
    stored = _purchase()
    del stored["lesson_credits_remaining"]
    row = _client(user, _db(stored))[0].get(path).json()[0]
    assert row["credit_uses"] is None and "unlisted_credits" not in row


def test_a_purchase_whose_credits_match_its_uses_sends_no_unlisted_count(monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "packages")
    row = _client(_owner(), _db())[0].get(FAMILY).json()[0]
    assert row["credit_uses"] == USES and "unlisted_credits" not in row


@pytest.mark.parametrize("status", ["pending", "failed"])
def test_a_purchase_never_given_its_credits_counts_none_as_used(monkeypatch, status):
    """A purchase not paid for, or whose payment failed, never had its credits: nothing was used."""
    monkeypatch.setenv("TRAINING_FEATURES", "packages")
    bare = _purchase(status=status, lesson_credits_remaining=0)
    bare.pop("lesson_credit_events")
    row = _client(_owner(), _db(bare))[0].get(FAMILY).json()[0]
    assert row["credit_uses"] == [] and "unlisted_credits" not in row


def test_the_helper_is_the_one_the_lists_use(monkeypatch):
    """One rule for the count, for every list that shows a purchase's uses."""
    from core import package_credit_history as history
    uses = [{"returned": False}, {"returned": True}]
    assert history.unlisted_credits({"status": "active", "lesson_credits_total": 5, "lesson_credits_remaining": 1}, uses) == 3
    assert history.unlisted_credits({"status": "depleted", "lesson_credits_total": 1, "lesson_credits_remaining": 0}, uses) == 0
    assert history.unlisted_credits({"status": "refunded", "lesson_credits_total": 1, "lesson_credits_remaining": 0,
                                     "refunded_credits": 1}, uses) is None
    assert history.unlisted_credits({"status": "pending", "lesson_credits_total": 5}, []) == 0
    assert history.unlisted_credits({"status": "active", "lesson_credits_total": True}, []) is None
