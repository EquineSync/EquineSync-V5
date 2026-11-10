"""A provider's words shared with the owner's approval (Providers FF-46-R008-F1; Care's side).

Providers records the owner's approval of one result version and calls share_approved_words. Care keeps the words
on that version only and shows them as shared by the owner; a newer version or a retraction clears them; a
withdrawal blanks them and keeps only the approval and withdrawal events. Fake DB, no network, no Mongo.
"""
from __future__ import annotations

import pytest
from fastapi import HTTPException

from core import care_provider_visits as cpv
from core import provider_visits

from .test_care_provider_visits import MANAGER, OWNER, _client, _record, run
from .test_community_help import _seeded_db

WORDS = {"notes": "Left fore heel bruise; re-check in 4 weeks", "service_performed": "Full reset, four shoes",
         "remaining_work": None}
APPROVAL = {"approval_id": "appr-1", "approved_by": "owner-1", "acting_for": None,
            "approved_at": "2026-11-06T10:00:00+00:00"}


def _share(db, version=1, approval=None, words=None):
    return run(cpv.share_approved_words(db, barn_id="barn-1", visit_id="visit-1", horse_id="horse-2",
                                        result_version=version, approval=approval or APPROVAL,
                                        words=WORDS if words is None else words))


def _withdraw(db, approval_id="appr-1"):
    return run(cpv.withdraw_approved_words(db, barn_id="barn-1", visit_id="visit-1", horse_id="horse-2",
                                           approval_id=approval_id, withdrawn_by="owner-1"))


def _code(fn):
    with pytest.raises(HTTPException) as err:
        fn()
    return err.value.status_code, (err.value.detail or {}).get("code") if isinstance(err.value.detail, dict) else None


def test_the_word_fields_are_providers_own():
    assert tuple(cpv.WORD_LIMITS) == provider_visits.PROVIDER_WORDS


def test_shared_words_show_on_the_entry_and_in_the_history_as_shared_by_the_owner():
    db = _seeded_db()
    _record(db)
    out = _share(db)
    assert out["replayed"] is False
    shared = out["entry"]["shared_words"]
    assert shared["notes"] == WORDS["notes"] and shared["service_performed"] == WORDS["service_performed"]
    assert shared["remaining_work"] is None and shared["shared_by"] == "owner" and shared["acting_for_minor"] is False
    assert "owner-1" not in str(shared)  # the role, never the approver
    for who in (MANAGER, OWNER):
        items = _client(db, who).get("/api/horse-ledger/horse-2/history").json()["items"]
        visit = next(i for i in items if i["entry_type"] == "provider_visit")
        assert visit["shared_words"]["notes"] == WORDS["notes"], who["id"]


def test_without_an_approval_the_history_shows_no_words():
    db = _seeded_db()
    _record(db)
    items = _client(db, MANAGER).get("/api/horse-ledger/horse-2/history").json()["items"]
    assert next(i for i in items if i["entry_type"] == "provider_visit")["shared_words"] is None


def test_the_same_approval_replays_and_another_is_refused_while_one_stands():
    db = _seeded_db()
    _record(db)
    _share(db)
    assert _share(db)["replayed"] is True
    assert _code(lambda: _share(db, approval={**APPROVAL, "approval_id": "appr-2"})) == (409, "provider_visit_words_already_shared")
    assert _code(lambda: _share(db, words={**WORDS, "notes": "Changed"})) == (409, "provider_visit_words_already_shared")


def test_only_the_current_version_and_never_a_retracted_entry():
    db = _seeded_db()
    _record(db, result_version=2)
    assert _code(lambda: _share(db, version=1)) == (409, "provider_visit_share_version_mismatch")
    assert _code(lambda: _share(db, version=3)) == (409, "provider_visit_share_version_mismatch")
    run(cpv.retract_completed_visit(db, barn_id="barn-1", visit_id="visit-1", horse_id="horse-2", result_version=3))
    assert _code(lambda: _share(db, version=3)) == (409, "provider_visit_retracted")
    assert _code(lambda: run(cpv.share_approved_words(db, barn_id="barn-1", visit_id="visit-9", horse_id="horse-2",
                                                      result_version=1, approval=APPROVAL, words=WORDS)))[0] == 404


def test_a_newer_version_clears_the_words_and_needs_its_own_approval():
    db = _seeded_db()
    _record(db)
    _share(db)
    newer = _record(db, result_version=2, follow_up={"due_date": "2027-01-07"})
    assert newer["superseded"] is True and newer["entry"]["shared_words"] is None
    row = db[cpv.COLLECTION].rows[0]
    assert row["approved_words"] is None  # cleared on the entry, not only hidden by the version check
    assert WORDS["notes"] not in str(row.get("previous_versions"))  # no words carried into earlier versions
    again = _share(db, version=2, approval={**APPROVAL, "approval_id": "appr-2"})
    assert again["entry"]["shared_words"]["approval_id"] == "appr-2"


def test_a_retraction_clears_the_words():
    db = _seeded_db()
    _record(db)
    _share(db)
    out = run(cpv.retract_completed_visit(db, barn_id="barn-1", visit_id="visit-1", horse_id="horse-2",
                                          result_version=2))
    assert out["entry"]["shared_words"] is None and db[cpv.COLLECTION].rows[0]["approved_words"] is None


def test_withdrawal_blanks_the_words_and_keeps_only_the_events():
    db = _seeded_db()
    _record(db)
    _share(db)
    out = _withdraw(db)
    assert out["withdrawn"] is True and out["entry"]["shared_words"] is None
    row = db[cpv.COLLECTION].rows[0]
    assert row["approved_words"] is None
    assert [e["event"] for e in row["approved_words_history"]] == ["shared", "withdrawn"]
    assert WORDS["notes"] not in str(row) and WORDS["service_performed"] not in str(row)
    assert _withdraw(db)["withdrawn"] is False  # again: nothing to do
    _share(db, approval={**APPROVAL, "approval_id": "appr-2"})
    assert _withdraw(db, approval_id="appr-1")["withdrawn"] is False  # an earlier approval no longer stands
    missing = run(cpv.withdraw_approved_words(db, barn_id="barn-1", visit_id="visit-9", horse_id="horse-2",
                                              approval_id="appr-1", withdrawn_by="owner-1"))
    assert missing == {"entry": None, "withdrawn": False}  # no entry: nothing shown, the withdrawal still kept


def test_a_guardian_acting_for_a_minor_is_said_as_such():
    db = _seeded_db()
    _record(db)
    out = _share(db, approval={**APPROVAL, "approved_by": "guardian-1", "acting_for": "minor-1"})
    assert out["entry"]["shared_words"]["acting_for_minor"] is True and "minor-1" not in str(out["entry"]["shared_words"])


@pytest.mark.parametrize("approval,words", [
    ({**APPROVAL, "extra": "x"}, WORDS),
    ({k: v for k, v in APPROVAL.items() if k != "approval_id"}, WORDS),
    ({**APPROVAL, "approved_at": "yesterday"}, WORDS),
    (APPROVAL, {**WORDS, "result": "free text"}),
    (APPROVAL, {"notes": "x" * 4001}),
    (APPROVAL, {"service_performed": "x" * 501}),
    (APPROVAL, {"notes": "  ", "service_performed": None}),
    (APPROVAL, {"notes": 7}),
])
def test_invalid_shares_are_refused_and_nothing_is_written(approval, words):
    db = _seeded_db()
    _record(db)
    assert _code(lambda: _share(db, approval=approval, words=words))[0] == 422
    assert db[cpv.COLLECTION].rows[0].get("approved_words") is None


def test_words_stored_for_another_version_are_never_shown():
    db = _seeded_db()
    _record(db, result_version=2)
    row = db[cpv.COLLECTION].rows[0]
    row["approved_words"] = {**APPROVAL, "result_version": 1, **WORDS}  # left over from an earlier version
    assert cpv.view(row)["shared_words"] is None
    items = _client(db, MANAGER).get("/api/horse-ledger/horse-2/history").json()["items"]
    assert WORDS["notes"] not in str(items)


def test_a_share_replayed_after_a_withdrawal_never_brings_the_words_back():
    db = _seeded_db()
    _record(db)
    _share(db)
    _withdraw(db)
    assert _code(lambda: _share(db)) == (409, "provider_visit_approval_withdrawn")
    row = db[cpv.COLLECTION].rows[0]
    assert row["approved_words"] is None and WORDS["notes"] not in str(row)


def test_a_withdrawal_that_arrives_before_the_share_still_holds():
    db = _seeded_db()
    _record(db)
    early = _withdraw(db)
    assert early["withdrawn"] is False  # nothing was shown yet, but the withdrawal is kept
    assert _code(lambda: _share(db)) == (409, "provider_visit_approval_withdrawn")
    assert db[cpv.COLLECTION].rows[0].get("approved_words") is None
    assert _withdraw(db)["withdrawn"] is False  # again: nothing more to do
    events = [e["event"] for e in db[cpv.COLLECTION].rows[0]["approved_words_history"]]
    assert events == ["withdrawn"]


def test_a_duplicate_share_holding_a_stale_read_neither_restores_words_nor_drops_events():
    import copy
    db = _seeded_db()
    _record(db)
    coll = db[cpv.COLLECTION]
    stale = copy.deepcopy(coll.rows[0])  # what a second delivery of the same share read before anything happened
    _share(db)
    _withdraw(db)
    real_find_one, served = coll.find_one, []

    async def stale_once(query, *a, **k):
        if not served:
            served.append(True)
            return copy.deepcopy(stale)
        return await real_find_one(query, *a, **k)
    coll.find_one = stale_once
    assert _code(lambda: _share(db)) == (409, "provider_visit_approval_withdrawn")
    coll.find_one = real_find_one
    row = coll.rows[0]
    assert row["approved_words"] is None and WORDS["notes"] not in str(row)
    assert [e["event"] for e in row["approved_words_history"]] == ["shared", "withdrawn"]


def test_the_same_approval_id_with_different_approval_details_is_not_a_replay():
    db = _seeded_db()
    _record(db)
    _share(db)
    assert _code(lambda: _share(db, approval={**APPROVAL, "approved_by": "someone-else"})) == \
        (409, "provider_visit_words_already_shared")


def test_a_new_approval_written_from_a_stale_read_keeps_every_earlier_event():
    import copy
    db = _seeded_db()
    _record(db)
    coll = db[cpv.COLLECTION]
    stale = copy.deepcopy(coll.rows[0])
    _share(db)
    _withdraw(db)
    real_find_one, served = coll.find_one, []

    async def stale_once(query, *a, **k):
        if not served:
            served.append(True)
            return copy.deepcopy(stale)
        return await real_find_one(query, *a, **k)
    coll.find_one = stale_once
    out = _share(db, approval={**APPROVAL, "approval_id": "appr-2"})
    coll.find_one = real_find_one
    assert out["entry"]["shared_words"]["approval_id"] == "appr-2"
    assert [(e["event"], e["approval_id"]) for e in coll.rows[0]["approved_words_history"]] == \
        [("shared", "appr-1"), ("withdrawn", "appr-1"), ("shared", "appr-2")]


def test_a_withdrawal_before_the_visit_reaches_the_ledger_holds_when_it_does():
    db = _seeded_db()
    assert _code(lambda: _share(db))[0] == 404  # the ledger write failed: no entry yet
    assert _withdraw(db) == {"entry": None, "withdrawn": False}
    _record(db)  # the ledger write heals
    assert _code(lambda: _share(db)) == (409, "provider_visit_approval_withdrawn")
    row = db[cpv.COLLECTION].rows[0]
    assert row.get("approved_words") is None
    assert not any(e["event"] == "shared" for e in row.get("approved_words_history") or [])  # never written, not even briefly


def test_a_withdrawal_landing_while_a_share_is_written_wins():
    db = _seeded_db()
    _record(db)
    coll = db[cpv.COLLECTION]
    real_update = coll.update_one

    async def withdraw_mid_write(query, update, *a, **k):
        result = await real_update(query, update, *a, **k)
        if (update.get("$set") or {}).get("approved_words") and not db[cpv.WITHDRAWALS].rows:
            db[cpv.WITHDRAWALS].rows.append({"_id": cpv._withdrawal_key("barn-1", "visit-1", "horse-2", "appr-1")})
        return result
    coll.update_one = withdraw_mid_write
    assert _code(lambda: _share(db)) == (409, "provider_visit_approval_withdrawn")
    coll.update_one = real_update
    row = coll.rows[0]
    assert row["approved_words"] is None and WORDS["notes"] not in str({k: v for k, v in row.items()})


def _sell_bella(db, to="owner-9"):
    next(h for h in db.horses.rows if h["id"] == "horse-2")["owner_id"] = to


def _history_words(db, who=MANAGER):
    items = _client(db, who).get("/api/horse-ledger/horse-2/history").json()["items"]
    return next(i for i in items if i["entry_type"] == "provider_visit")["shared_words"]


def test_words_a_previous_owner_released_follow_the_horse_and_say_so():
    """FD11 (founder, 10 Nov 2026): released words follow the horse, labelled as a previous owner's, by role only."""
    db = _seeded_db()
    _record(db)
    _share(db)
    assert _history_words(db)["shared_by"] == "owner"              # still the owner's horse
    _sell_bella(db)
    words = _history_words(db)
    assert words["notes"] == WORDS["notes"] and words["shared_by"] == "previous_owner"
    assert "owner-1" not in str(words) and words["approved_at"] == APPROVAL["approved_at"]


def test_a_previous_owners_guardian_release_never_says_a_minor_was_involved():
    db = _seeded_db()
    _record(db)
    _share(db, approval={**APPROVAL, "approved_by": "guardian-1", "acting_for": "owner-1"})
    assert _history_words(db)["acting_for_minor"] is True             # the current owner's guardian, said as such
    _sell_bella(db)
    words = _history_words(db)
    assert words["shared_by"] == "previous_owner" and words["acting_for_minor"] is False
    assert "guardian-1" not in str(words) and "owner-1" not in str(words)


def test_an_owner_behind_an_owner_record_is_the_current_owner():
    """Review finding 5: the horse names an owner record; the person behind it released the words, and still owns."""
    db = _seeded_db()
    db.owners.rows.append({"id": "orec-1", "barn_id": "barn-1", "user_id": "owner-1"})
    _sell_bella(db, to="orec-1")                         # the same person, now through their owner record
    _record(db)
    _share(db)
    assert _history_words(db)["shared_by"] == "owner"


def test_an_owner_records_adult_account_holder_is_the_current_owner():
    """Re-check finding 2: the adult account holder on the horse's owner record decides for it, so their release is
    the owner's, not a previous owner's."""
    db = _seeded_db()
    db.owners.rows.append({"id": "orec-2", "barn_id": "barn-1", "account_user_id": "owner-1"})
    _sell_bella(db, to="orec-2")
    _record(db)
    _share(db)
    assert _history_words(db)["shared_by"] == "owner"
