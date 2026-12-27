"""The owner side is told once of each hay instruction saved (FF-08-R003), and a notice not written stays owed."""
from __future__ import annotations

import asyncio
import copy
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from core import care_hay_notices as notices  # noqa: E402
from core import care_instruction_reviews as reviews  # noqa: E402
from core import care_instruction_versions as w1  # noqa: E402
from core import care_item_instructions as ci  # noqa: E402
from core import minor_communication  # noqa: E402
from tests.test_care_hay_view import BARN, LEAD, _at, _fake, _instruction, _read  # noqa: E402

VERSION, SAVE = "bind-1-v1", "receipt-1"   # the version saved, and the save that owes the notice
_real_notify = notices._notify


class _Rows:
    """Owner records read with ``async for``, as core/turnout_approvals reads them; the shared fake's cursor can't."""
    def __init__(self, rows):
        self.rows = list(rows)

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self.rows:
            raise StopAsyncIteration
        return self.rows.pop(0)


def _setup(monkeypatch, *, owners=("owner-1",), minors=None, speaks=None, fail=()):
    db = _fake()
    _instruction(db, [(_at(days=1), _at(days=3))])
    db.horses.rows[0].update(owner_id=owners[0], secondary_owner_ids=list(owners[1:]))
    db.seed("users", [{"id": o, "role": "horse_owner"} for o in owners]
            + [{"id": "trainer-owner", "role": "trainer"}, {"id": "parent-1", "role": "parent"}])
    sent = []
    db.owners.find = lambda query, projection=None: _Rows([])   # owners named on the horse itself, no owner records

    async def resolve(db_, *, barn_id, user_ids):
        return [{"user_id": m, "guardian_user_ids": g} for m, g in (minors or {}).items() if m in list(user_ids)]

    async def speaks_for(db_, user, horse, barn_id):
        return user["id"] in speaks if speaks is not None else True

    async def notify(db_, user_ids, **notice):
        written = [u for u in user_ids if u not in fail]
        sent.extend((u, notice["event_id"], (notice["link"], notice["link_label"]), notice["title"], notice["summary"])
                    for u in written)
        return written
    monkeypatch.setattr(minor_communication, "resolve_minor_recipients", resolve)
    monkeypatch.setattr(ci, "speaks_for_horse", speaks_for)
    monkeypatch.setattr(notices, "_notify", notify)
    return db, sent


def _owe(db, actor=LEAD, *, version=VERSION, before=None, starts=None, name="Lee Lead", **plan):
    """The row a save writes inside its own transaction, then the sender's check of that save."""
    if not db[notices.OWED].rows:
        _, _, row = w1.owed_notice(
            {"receipt_id": SAVE, "barn_id": BARN, "horse_id": "horse-1", "version_id": version,
             "before_version_id": before, "effective_from": starts or _at(days=1), **plan},
            actor_id=actor["id"], actor_name=name, staged_at=_at(days=-9))
        db.seed(notices.OWED, [row])
    return asyncio.run(notices.settle(db, barn_id=BARN, receipt_id=SAVE))


def test_each_reader_is_told_once_what_it_is_and_was_who_set_it_and_when(monkeypatch):
    db, sent = _setup(monkeypatch, owners=("owner-1", "trainer-owner"))
    row = _owe(db)
    assert row["state"] == "written" and row["told"] == ["owner-1", "trainer-owner"]
    links = {who: link for who, _v, link, _t, _s in sent}
    # The owner's own horse page shows no feed yet, so its label names the horse and promises no feed view.
    assert links == {"owner-1": ("/owner/horses/horse-1", "Open Comet"),
                     "trainer-owner": ("/horses/horse-1?tab=feed", "Open Feed")}
    (_, event, _, title, summary) = sent[0]
    assert (event, title) == (SAVE, "Hay Instruction Set")
    assert summary == ("Lee Lead set Comet's morning hay on Dec 12. Before: no hay instruction. From Dec 22 to Dec 24: "
                       "3.5 lb Orchard at 6:30 AM.")


def test_a_new_one_in_force_at_once_says_so(monkeypatch):
    db, sent = _setup(monkeypatch)
    db.care_instruction_versions.rows[0]["effective_from"] = _at(days=-9)
    _owe(db, starts=_at(days=-9))
    assert sent[0][4].endswith("Before: no hay instruction. Now: 3.5 lb Orchard at 6:30 AM, Dec 12 to Dec 24.")


def test_who_and_when_survive_any_cut(monkeypatch):
    db, sent = _setup(monkeypatch)
    db.horses.rows[0]["name"] = "Northern Starlight Dancer of the Western Ridge"
    db.care_instruction_versions.rows[0]["source"]["content"]["hay_type"] = "Orchard Grass and Alfalfa Mix, " * 4
    _owe(db, name="Alexandra Montgomery-Whitfield")
    summary = sent[0][4]
    assert len(summary) <= 200 and summary.startswith(
        "Alexandra Montgomery-Whitfield set Northern Starlight Dancer of the Western Ridge's morning hay on Dec 12.")


def _changed(monkeypatch, *, hay=("Orchard", 3.5), to=("Timothy", 2), ends=False, starts=None, names=None):
    """A second version replacing the first, or the first one ended."""
    db, sent = _setup(monkeypatch)
    if names:
        db.horses.rows[0]["name"] = names[1]
    if not ends:
        old = db.care_instruction_versions.rows[0]
        new = copy.deepcopy(old)
        new.update(id="v-new", local_time="07:15", effective_from=starts or _at(days=-9), effective_until=_at(days=5))
        new["source"]["content"].update(hay_type=to[0], hay_lbs=to[1])
        old["source"]["content"].update(hay_type=hay[0], hay_lbs=hay[1])
        db.care_instruction_versions.rows.append(new)
    _owe(db, version=None if ends else "v-new", before=VERSION, starts=starts or _at(days=-9),
         name=names[0] if names else "Lee Lead")
    return sent


def test_a_change_says_what_the_hay_really_was(monkeypatch):
    (_, event, _, title, summary), = _changed(monkeypatch)
    assert (event, title) == (SAVE, "Hay Instruction Changed")
    assert summary == ("Lee Lead changed Comet's morning hay on Dec 12. Before: 3.5 lb Orchard at 6:30 AM. Now: 2 lb "
                       "Timothy at 7:15 AM, Dec 12 to Dec 26.")


def test_a_change_still_to_come_never_says_it_is_the_hay_now(monkeypatch):
    (_, _, _, _, summary), = _changed(monkeypatch, starts=_at(days=2))
    assert summary == ("Lee Lead changed Comet's morning hay on Dec 12. Before: 3.5 lb Orchard at 6:30 AM. From Dec 23 "
                       "to Dec 26: 2 lb Timothy at 7:15 AM.")


@pytest.mark.parametrize("starts,said", [(None, "at 7:15 AM, Dec 12 to Dec 26."), (2, "at 7:15 AM.")], ids=["now", "later"])
def test_a_long_hay_type_is_shortened_and_its_time_and_days_are_still_read(monkeypatch, starts, said):
    (_, _, _, _, summary), = _changed(monkeypatch, to=("Orchard Grass and Alfalfa Mix, " * 6, 2),
                                      starts=starts and _at(days=starts))
    assert len(summary) <= 200 and summary.endswith(said) and "Orchard Grass and Alfalfa Mix" in summary
    assert "… " in summary and "Dec 26" in summary and "Before:" not in summary


@pytest.mark.parametrize("starts,said", [(None, " at 7:15 AM, Dec 12 to Dec 26."), (2, " at 7:15 AM.")], ids=["now", "later"])
@pytest.mark.parametrize("long", [60, 300])
@pytest.mark.parametrize("hay", ["Timothy", "Orchard Grass and Alfalfa Mix, " * 6], ids=["short_hay", "long_hay"])
def test_long_names_never_cut_the_time_or_the_days(monkeypatch, starts, said, long, hay):
    """A date cut short is a wrong date: "Dec 3" for Dec 30."""
    (_, _, _, _, summary), = _changed(monkeypatch, to=(hay, 12.25), starts=starts and _at(days=starts),
                                      names=(("Alexandra " * 30)[:long], ("Starlight " * 30)[:long]))
    assert len(summary) <= 200 and summary.endswith(said) and " on Dec 12. " in summary
    assert summary.startswith("Alexandra ") and "'s morning hay" in summary and "12.25 lb " + hay[:7] in summary
    if starts:
        assert "From Dec 23 to Dec 26: " in summary


def test_long_names_never_cut_when_an_end_starts(monkeypatch):
    (_, _, _, _, summary), = _changed(monkeypatch, ends=True, starts=_at(days=3), names=("Alexandra " * 30, "Starlight " * 30))
    assert len(summary) <= 200 and summary.endswith("hay instruction on Dec 12. From Dec 24: no hay instruction.")


@pytest.mark.parametrize("starts,said", [(None, " Now: no hay instruction."), (3, " From Dec 24: no hay instruction.")],
                         ids=["now", "later"])
def test_an_end_is_always_said_to_its_full_stop(monkeypatch, starts, said):
    for long in range(60, 110):   # wherever the whole sentence is one letter too long, a name gives way and not its end
        (_, _, _, _, summary), = _changed(monkeypatch, ends=True, starts=starts and _at(days=starts),
                                          names=(("Alexandra " * 4)[:40], ("Starlight " * 11)[:long]))
        assert len(summary) <= 200 and summary.endswith(said), long


def test_a_change_too_long_for_a_notice_still_says_what_the_hay_is_now(monkeypatch):
    (_, _, _, _, summary), = _changed(monkeypatch, hay=("Orchard Grass and Alfalfa Mix, " * 4, 3.5))
    assert summary == ("Lee Lead changed Comet's morning hay on Dec 12. Now: 2 lb Timothy at 7:15 AM, Dec 12 to "
                       "Dec 26.")


def test_an_end_in_force_says_there_is_no_hay_instruction_now(monkeypatch):
    (_, event, _, title, summary), = _changed(monkeypatch, ends=True)
    assert (event, title) == (SAVE, "Hay Instruction Ended")
    assert summary == ("Lee Lead ended Comet's morning hay instruction on Dec 12. Before: 3.5 lb Orchard at 6:30 AM. "
                       "Now: no hay instruction.")


def test_an_end_still_to_come_never_says_it_is_over_now(monkeypatch):
    (_, _, _, _, summary), = _changed(monkeypatch, ends=True, starts=_at(days=3))
    assert summary.endswith("Before: 3.5 lb Orchard at 6:30 AM. From Dec 24: no hay instruction.")


@pytest.mark.parametrize("missing", ["the_new_one", "the_one_before"])
def test_a_notice_whose_versions_cannot_be_read_stays_owed_and_says_nothing(monkeypatch, missing):
    db, sent = _setup(monkeypatch)
    new, before = ("gone", VERSION) if missing == "the_new_one" else (VERSION, "gone")
    with pytest.raises(w1.CareAssignmentHeld):
        _owe(db, version=new, before=before)
    assert sent == [] and db[notices.OWED].rows[0]["state"] == "owed"


def test_a_notice_the_writer_held_back_is_not_counted_as_told(monkeypatch):
    db, _ = _setup(monkeypatch)
    from core import in_app_notices

    async def held(db_, query, update, upsert=False, **kwargs):
        return in_app_notices._Result(held=True)
    monkeypatch.setattr(notices, "_notify", _real_notify)
    monkeypatch.setattr(in_app_notices, "update_one", held)
    assert _owe(db)["state"] == "owed"


def test_two_tries_at_once_never_turn_written_back_into_owed(monkeypatch):
    db, _ = _setup(monkeypatch)
    _owe(db)
    db[notices.OWED].rows[0]["state"] = "written"
    asyncio.run(notices._record(db, SAVE, people=["owner-1", "owner-9"], written={"owner-1"}))
    assert db[notices.OWED].rows[0]["state"] == "written"


def test_a_retry_writes_nothing_more(monkeypatch):
    db, sent = _setup(monkeypatch)
    _owe(db)
    _owe(db)
    asyncio.run(notices.settle_for_horse(db, barn_id=BARN, horse_id="horse-1"))
    assert [who for who, *_ in sent] == ["owner-1"]
    assert len(db[notices.OWED].rows) == 1


def test_a_notice_not_written_stays_owed_and_the_next_read_writes_it(monkeypatch):
    db, sent = _setup(monkeypatch, owners=("owner-1", "owner-2"), fail={"owner-2"})
    row = _owe(db)
    assert row["state"] == "owed" and row["told"] == ["owner-1"]
    told = _read(db)["meals"][0]["scheduled"][0]["owner_side"]
    assert told["state"] == "owed"   # the screen never says "told" before every notice is written
    monkeypatch.setattr(notices, "_notify", _writes_all(sent))
    told = _read(db)["meals"][0]["scheduled"][0]["owner_side"]
    # Compared whole, so a read that never tried again fails here, on this check, and not on a missing field.
    assert told == {"state": "told", "people": 2, "at": db[notices.OWED].rows[0].get("written_at")}
    assert told["at"] is not None
    assert [who for who, *_ in sent] == ["owner-1", "owner-2"]   # the one told before is not told again


def _writes_all(sent):
    async def notify(db_, user_ids, **notice):
        sent.extend((u, notice["event_id"], (notice["link"], notice["link_label"]), notice["title"], notice["summary"])
                    for u in user_ids)
        return list(user_ids)
    return notify


def test_a_minor_owners_guardians_are_told_and_never_the_minor(monkeypatch):
    db, sent = _setup(monkeypatch, owners=("minor-1",), minors={"minor-1": ["parent-1", "parent-gone"]},
                      speaks={"parent-1", "minor-1"})
    db.users.rows.append({"id": "parent-gone", "role": "parent"})
    _owe(db)
    assert [who for who, *_ in sent] == ["parent-1"]   # a guardian whose link no longer stands is not told either


def test_the_person_who_set_it_is_not_told_and_another_barn_owes_nothing(monkeypatch):
    db, sent = _setup(monkeypatch, owners=("owner-1",))
    row = _owe(db, actor={"id": "owner-1"})
    assert row["state"] == "written" and row["told"] == [] and sent == []
    assert asyncio.run(notices.settle(db, barn_id="other-barn", receipt_id=SAVE)) is None


# ---------------------------------------------------------------- the staff's review of it (FF-08-R005)

def _asks(monkeypatch, *, on=True, fails=False):
    """What staff are asked to review, as core/care_instruction_reviews is called."""
    asked = []

    async def record_once(db_, **change):
        if fails:
            raise RuntimeError("the review could not be written")
        asked.append(change)
    monkeypatch.setenv(reviews.ENV, "true" if on else "false")
    monkeypatch.setattr(reviews, "record_once", record_once)
    return asked


def _review(db):
    return db[notices.OWED].rows[0].get("review")


@pytest.mark.parametrize("plan, urgent, reason", [
    ({}, False, None), ({"urgent": False, "reason": "Losing weight"}, False, "Losing weight"),
    ({"urgent": True, "reason": "Colic"}, True, "Colic")], ids=["a_new_one", "a_change", "an_urgent_change"])
def test_staff_are_asked_once_to_review_what_was_saved(monkeypatch, plan, urgent, reason):
    db, sent = _setup(monkeypatch)
    asked = _asks(monkeypatch)
    _owe(db, **plan)
    [one] = asked
    assert (one["horse"]["id"], one["actor"]) == ("horse-1", {"id": LEAD["id"], "full_name": "Lee Lead"})
    assert (one["source"], one["source_id"], one["paths"]) == ("hay_instruction", SAVE, ["hay.morning"])
    assert (one["urgent"], one["reason"]) == (urgent, reason)
    assert _review(db) == "written" and len(sent) == 1
    _owe(db)
    asyncio.run(notices.settle_for_horse(db, barn_id=BARN, horse_id="horse-1"))
    assert len(asked) == 1 and len(sent) == 1


def test_an_end_asks_about_the_meal_whose_hay_ended(monkeypatch):
    db, _ = _setup(monkeypatch)
    asked = _asks(monkeypatch)
    _owe(db, version=None, before=VERSION, urgent=True, reason="Sold")
    assert [(a["paths"], a["urgent"]) for a in asked] == [(["hay.morning"], True)]


def test_a_meals_own_dots_do_not_read_as_a_paths(monkeypatch):
    """A path is a section and a field, with a dot between."""
    db, _ = _setup(monkeypatch)
    db.care_instruction_versions.rows[0]["source"]["content"]["meal"] = "a.m. hay"
    asked = _asks(monkeypatch)
    _owe(db)
    assert asked[0]["paths"] == ["hay.am hay"]


def test_a_try_that_read_the_save_earlier_leaves_a_review_written_since(monkeypatch):
    """Reviews went off in between."""
    db, _ = _setup(monkeypatch)
    _asks(monkeypatch)
    _owe(db)
    row, horse = {**db[notices.OWED].rows[0], "review": "owed"}, db.horses.rows[0]   # as that try read it
    monkeypatch.setenv(reviews.ENV, "false")
    assert asyncio.run(notices._ask_staff(db, row, horse)) == "not_asked" and _review(db) == "written"


def test_with_reviews_off_nobody_is_asked_then_or_once_they_are_on(monkeypatch):
    db, sent = _setup(monkeypatch)
    asked = _asks(monkeypatch, on=False)
    _owe(db, urgent=True, reason="Colic")
    assert asked == [] and _review(db) == "not_asked" and len(sent) == 1
    asked = _asks(monkeypatch)
    asyncio.run(notices.settle_for_horse(db, barn_id=BARN, horse_id="horse-1"))
    assert asked == [] and _review(db) == "not_asked"


def test_a_review_not_written_holds_back_no_notice_and_is_asked_for_at_the_next_read(monkeypatch):
    db, sent = _setup(monkeypatch)
    _asks(monkeypatch, fails=True)
    row = _owe(db, urgent=True, reason="Colic")
    assert (row["state"], row["review"], _review(db)) == ("written", "owed", "owed") and len(sent) == 1
    asked = _asks(monkeypatch)
    _read(db)
    assert len(asked) == 1 and _review(db) == "written" and len(sent) == 1


def test_a_notice_not_written_holds_back_no_review_and_never_asks_again(monkeypatch):
    db, _ = _setup(monkeypatch, fail={"owner-1"})
    asked = _asks(monkeypatch)
    assert _owe(db)["state"] == "owed" and _review(db) == "written"
    asyncio.run(notices.settle_for_horse(db, barn_id=BARN, horse_id="horse-1"))
    assert len(asked) == 1


def test_staff_are_asked_though_the_notice_cannot_say_what_changed(monkeypatch):
    db, sent = _setup(monkeypatch)
    asked = _asks(monkeypatch)
    with pytest.raises(w1.CareAssignmentHeld):
        _owe(db, version="gone", before=VERSION, urgent=True, reason="Colic")
    assert [a["paths"] for a in asked] == [["hay.morning"]] and sent == [] and _review(db) == "written"


@pytest.mark.parametrize("horse", [{"barn_id": "other-barn"}, {"moved_at": _at(days=-2)}], ids=["left", "left_and_back"])
def test_staff_are_not_asked_about_a_stay_that_is_over(monkeypatch, horse):
    db, _ = _setup(monkeypatch)
    asked = _asks(monkeypatch)
    db.horses.rows[0].update(horse)
    _owe(db, urgent=True, reason="Colic")
    assert asked == [] and _review(db) == "not_asked"


def test_the_earlier_save_is_asked_about_first(monkeypatch):
    """The horse's current version is then the later one's."""
    db, _ = _setup(monkeypatch)
    _asks(monkeypatch, fails=True)
    _owe(db)
    first = db[notices.OWED].rows[0]
    db[notices.OWED].rows.insert(0, {**first, "_id": "receipt-2", "id": "receipt-2", "created_at": _at(days=-8)})
    asked = _asks(monkeypatch)
    asyncio.run(notices.settle_for_horse(db, barn_id=BARN, horse_id="horse-1"))
    assert [a["source_id"] for a in asked] == [SAVE, "receipt-2"]


def _two_more_owed(monkeypatch, db, **plan):
    """Three saves whose review is still owed, stored the latest first."""
    _asks(monkeypatch, fails=True)
    _owe(db, **plan)
    first = db[notices.OWED].rows[0]
    db[notices.OWED].rows[:0] = [{**first, "_id": f"receipt-{n}", "id": f"receipt-{n}", "created_at": _at(days=n - 10)}
                                 for n in (3, 2)]
    return [SAVE, "receipt-2", "receipt-3"]


def test_an_earlier_saves_owed_review_goes_before_a_new_saves_own(monkeypatch):
    """The new save is settled by itself, and nobody has opened the horse's instructions in between."""
    db, _ = _setup(monkeypatch)
    saves = _two_more_owed(monkeypatch, db)
    asked = _asks(monkeypatch)
    row = asyncio.run(notices.settle(db, barn_id=BARN, receipt_id="receipt-3"))
    assert [a["source_id"] for a in asked] == saves and row["review"] == "written"
    assert {r["review"] for r in db[notices.OWED].rows} == {"written"}


@pytest.mark.parametrize("barn, finished", [(None, True), (BARN, True), ("other-barn", False)],
                         ids=["every_barn", "this_barn", "another_barn"])
def test_the_sweep_asks_about_each_save_whose_review_is_still_owed(monkeypatch, barn, finished):
    """Nobody opened the horse's instructions, and the sender never checked."""
    db, sent = _setup(monkeypatch)
    saves = _two_more_owed(monkeypatch, db, urgent=True, reason="Colic")
    asked = _asks(monkeypatch)
    for _ in range(2):
        asyncio.run(notices.ask_again(db, barn_id=barn))
        assert [a["source_id"] for a in asked] == (saves if finished else [])
    assert {r["review"] for r in db[notices.OWED].rows} == {"written" if finished else "owed"} and len(sent) == 1


@pytest.mark.parametrize("state", ["owed", "written"])
def test_how_many_were_told_and_never_whether_they_read_it(monkeypatch, state):
    db, _ = _setup(monkeypatch)
    db.seed(notices.OWED, [{"_id": SAVE, "id": SAVE, "version_id": VERSION, "barn_id": BARN, "horse_id": "horse-1", "state": state,
                            "told": ["owner-1"], "written_at": "2026-12-12T00:00:00Z"}])
    assert set(asyncio.run(notices.told(db, barn_id=BARN, version_ids=[VERSION]))[VERSION]) == {"state", "people", "at"}
