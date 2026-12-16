"""Deleting an account clears the person from their requests to a barn and from their care messages about a horse
(core/service_request_deletion.py). The words and the name go, from the barn's calendar too. A booking stays, and so do
the horse's request and all the barn wrote on it.

Through the real app and a real MongoDB wherever a route is what matters. The races and the failures call the code on a
fresh database each, with the row as it was read before the other change landed.
"""
import json

import pytest
from fastapi import HTTPException

import test_owner_arena_request_becomes_booking as booked
import test_owner_record_pages as portal
import test_owner_request_status_type_and_staff_note as care
from core import account_lifecycle as al
from core import arena_admission
from core import service_request_deletion as srd
from core.service_editor_commands import arena_reservation_data
from test_account_deletion_billing import _delete
from test_care_editor_recovery import run_db

REQUESTS, CALENDAR, LOG = srd.COLLECTION, srd.CALENDAR, srd.LOG
NAME = "Deleted User"
WORDS = booked.ARENA["details"]
THEN = "2026-12-01T00:00:00+00:00"
DAY = "2027-01-04"
LEE = {"id": "u-1", "email": "lee@example.com", "full_name": "Lee Leaver", "role": "horse_owner",
       "barn_id": "barn", "account_status": "active"}


def _olive():
    return booked._headers("a14_owner", "horse_owner")


def _ada():
    return booked._headers("a14_admin", "admin")


def _ask(client, headers, **over):
    asked = client.post("/api/service-requests", headers=headers, json={**booked.ARENA, **over})
    assert asked.status_code == 200, asked.text
    return asked.json()["id"]


def _approve(client, rid, headers=None):
    return client.post(f"/api/service-requests/{rid}/approve", headers=headers or _ada())


def _row(db, rid):
    return db[REQUESTS].find_one({"id": rid}, {"_id": 0})


def _left(db, *words):
    """Which of the words any request, calendar entry or line of the change log still holds, in any field."""
    stored = json.dumps([list(db[name].find({})) for name in (REQUESTS, CALENDAR, LOG)], default=str,
                        ensure_ascii=False)
    return [word for word in words if word in stored]


def _second_admin(db):
    """So the one leaving is not the barn's only manager."""
    db.users.insert_one({"id": "a14_stays", "email": "a14_stays@example.test", "full_name": "Stays", "role": "admin",
                         "barn_id": booked.BARN, "email_verified": True, "account_status": "active",
                         "role_status": "active"})
    return booked._headers("a14_stays", "admin")


# ---- a request to the barn, through the app --------------------------------------------------------------------------

def test_a_waiting_request_is_declined_with_no_name_or_words_and_cannot_be_approved(client, isolated_app_database):
    db = isolated_app_database
    booked._seed(db)
    rid = _ask(client, _olive())
    before, notices = _row(db, rid), db.notifications.count_documents({})
    assert _delete(client, _olive()).status_code == 200
    after = _row(db, rid)
    assert after["declined_at"] and after[srd.CLEARED_AT]
    assert after == {**before, "requester_name": NAME, "details": None, "status": "declined",
                     "declined_at": after["declined_at"], "declined_by_user_id": None, "decline_reason": None,
                     srd.CLEARED_AT: after[srd.CLEARED_AT]}
    assert _left(db, "Olive Owner", WORDS) == []
    listed = client.get("/api/service-requests", headers=_ada()).json()
    assert [(r["id"], r["status"], r["requester_name"], r["details"]) for r in listed] \
        == [(rid, "declined", NAME, None)]
    refused = _approve(client, rid)
    assert (refused.status_code, refused.json()["detail"]) == (409, "Request is already declined")
    assert (db[CALENDAR].count_documents({}), db.notifications.count_documents({})) == (0, notices)
    [logged] = db.audit_log.find({"action": "service_request.declined", "resource_id": rid})
    assert logged["metadata"]["because"] == "requester_account_deleted"
    assert "Olive Owner" not in json.dumps(logged, default=str)


def test_a_booking_made_from_a_request_stays_without_the_name_or_the_words(client, isolated_app_database):
    db = isolated_app_database
    booked._seed(db)
    rid = _ask(client, _olive())
    assert _approve(client, rid).status_code == 200
    request, [entry] = _row(db, rid), list(db[CALENDAR].find({}))
    assert _left(db, "Olive Owner", WORDS) == ["Olive Owner", WORDS]
    assert _delete(client, _olive()).status_code == 200
    gone = {"title": f"Arena rental · {NAME}", "owner_name": NAME, "notes": ""}
    [after] = list(db[CALENDAR].find({}))
    assert after == {**entry, "data": {**entry["data"], **gone}}   # its arena, horse, date and times included
    row, kept = _row(db, rid), request["arena_projection"]
    block = {**kept["block"], "data": {**kept["block"]["data"], **gone}}
    assert row == {**request, "requester_name": NAME, "details": None, srd.CLEARED_AT: row[srd.CLEARED_AT],
                   "arena_projection": {**kept, "block": block}}
    assert row["status"] == "approved"
    assert _left(db, "Olive Owner", WORDS) == []
    assert db.audit_log.count_documents({"action": "service_request.declined"}) == 0


def test_what_staff_changed_on_the_booking_stays_as_they_wrote_it(client, isolated_app_database):
    db = isolated_app_database
    booked._seed(db)
    assert _approve(client, _ask(client, _olive())).status_code == 200
    db[CALENDAR].update_one({}, {"$set": {"data.title": "Clinic day", "data.notes": "Gate B is locked"}})
    assert _delete(client, _olive()).status_code == 200
    data = db[CALENDAR].find_one({})["data"]
    assert (data["title"], data["notes"], data["owner_name"]) == ("Clinic day", "Gate B is locked", NAME)


def test_a_request_that_is_not_for_the_arena_is_cleared_and_answered_ones_keep_their_answer(
        client, isolated_app_database):
    db = isolated_app_database
    booked._seed(db)
    waiting, declined = [_ask(client, _olive(), type="farrier_visit", details=words) for words in ("One", "Two")]
    assert client.post(f"/api/service-requests/{declined}/decline", headers=_ada(),
                       json={"reason": "The farrier is away"}).status_code == 200
    answered = _row(db, declined)
    assert _delete(client, _olive()).status_code == 200
    assert (_row(db, waiting)["status"], _row(db, waiting)["details"]) == ("declined", None)
    after = _row(db, declined)
    assert after == {**answered, "requester_name": NAME, "details": None, srd.CLEARED_AT: after[srd.CLEARED_AT]}
    assert (after["decline_reason"], after["declined_by_user_id"]) == ("The farrier is away", "a14_admin")


def test_a_request_raised_by_barn_staff_stays_open_with_its_words_and_loses_only_the_name(
        client, isolated_app_database):
    db = isolated_app_database
    booked._seed(db)
    stays = _second_admin(db)
    rid = _ask(client, _ada())
    before = _row(db, rid)
    assert _delete(client, _ada()).status_code == 200
    after = _row(db, rid)
    assert after == {**before, "requester_name": NAME, srd.CLEARED_AT: after[srd.CLEARED_AT]}
    assert (after["status"], after["details"]) == ("pending", WORDS)
    assert _approve(client, rid, stays).status_code == 200   # the barn's request can still be answered
    data = db[CALENDAR].find_one({})["data"]
    assert (data["title"], data["owner_name"], data["notes"]) == (f"Arena rental · {NAME}", NAME, WORDS)
    assert _left(db, "Ada Admin") == []


def test_another_persons_request_is_left_alone(client, isolated_app_database):
    db = isolated_app_database
    booked._seed(db)
    db.horses.insert_one({"id": "horse_other", "barn_id": booked.BARN, "name": "Juno", "status": "active",
                          "owner_user_id": "a14_other"})
    rid = _ask(client, booked._headers("a14_other", "horse_owner"), horse_id="horse_other")
    _ask(client, _olive(), requested_time="15:00")
    assert _approve(client, rid).status_code == 200
    before, entry = _row(db, rid), db[CALENDAR].find_one({"data.source_request_id": rid})
    assert _delete(client, _olive()).status_code == 200
    assert (_row(db, rid), db[CALENDAR].find_one({"data.source_request_id": rid})) == (before, entry)


# ---- the calendar's copies -------------------------------------------------------------------------------------------

def _request(rid="r", **over):
    """As routes/operations.py stores a request for the arena."""
    return {"id": rid, "barn_id": "barn", "type": "arena_use", "details": WORDS, "arena_name": "Indoor",
            "requested_date": DAY, "requested_time": "09:00", "rental_duration": "1_hour", "horse_id": "h-1",
            "horse_name": "Bella", "requested_by": "u-1", "requester_name": "Lee Leaver", "status": "pending",
            "created_at": THEN, **over}


async def _approved(db, rid="r", row=None):
    """Approve as the route does: the request's copy and the calendar entry in one arena transaction. ``row`` is the
    request as the route read it, when that was earlier."""
    row = row or await db[REQUESTS].find_one({"id": rid}, {"_id": 0})
    entry = f"entry-{rid}"
    block = {"_id": entry, "id": entry, "barn_id": "barn", "data": arena_reservation_data(row), "created_at": THEN,
             "updated_at": THEN}
    await arena_admission.approve_request(
        db, row, {"status": "approved", "approved_at": THEN, "approved_by_user_id": "m-1"},
        {"state": "pending", "block": block})
    return entry


async def _all_words(db):
    rows = [row for name in (REQUESTS, CALENDAR, LOG) for row in await db[name].find({}).to_list(None)]
    return json.dumps(rows, default=str, ensure_ascii=False)


def test_a_booking_that_overlaps_theirs_loses_its_copy_of_the_title_and_nothing_else():
    async def check(db):
        await db.users.insert_one(dict(LEE))
        await db[REQUESTS].insert_one(_request())
        entry = await _approved(db)
        await arena_admission.create(db, {"id": "clinic", "barn_id": "barn", "created_at": THEN, "updated_at": THEN,
                                          "data": {"arena_name": "Indoor", "title": "Barn clinic", "date": DAY,
                                                   "start_time": "09:30", "end_time": "10:30", "status": "reserved",
                                                   "conflict_override_reason": "Both agreed to share"}})
        path = "data.conflict_details.overlaps"
        before = await db[CALENDAR].find_one({"id": "clinic"}, {"_id": 0})
        [copied] = before["data"]["conflict_details"]["overlaps"]
        assert (copied["id"], copied["title"]) == (entry, "Arena rental · Lee Leaver")
        # A booking of someone with the same name, and one whose title staff had changed before this copied it.
        others = [{"id": "entry-other", "title": "Arena rental · Lee Leaver", "status": "reserved"},
                  {"id": entry, "title": "Clinic day", "status": "reserved"}]
        await db[CALENDAR].update_one({"id": "clinic"}, {"$push": {path: {"$each": others}}})
        # A request that was approved while it overlapped theirs keeps the same copy in its own row.
        own_copy = {"id": "entry-later", "data": {"conflict_details": {"overlaps": [dict(copied), *others]}}}
        await db[REQUESTS].insert_one(_request(
            "later", requested_by="u-2", requester_name="Sam Stays", status="approved",
            arena_projection={"state": "complete", "block": own_copy}))
        await al.anonymize_and_deactivate_user(db, LEE, performed_by=LEE)
        left = [{**copied, "title": f"Arena rental · {NAME}"}, *others]
        after = await db[CALENDAR].find_one({"id": "clinic"}, {"_id": 0})
        assert after["data"].pop("conflict_details")["overlaps"] == left
        before["data"].pop("conflict_details")
        assert after == before
        later = await db[REQUESTS].find_one({"id": "later"})
        assert later["arena_projection"]["block"]["data"]["conflict_details"]["overlaps"] == left
        assert (later["requester_name"], later["details"]) == ("Sam Stays", WORDS)
    run_db(check)


def test_a_title_copied_from_an_entry_that_has_since_left_the_calendar_is_still_cleared():
    """An archived entry is removed a month later (core/retention.py). The booking that overlapped it stays."""
    async def check(db):
        await db.users.insert_one(dict(LEE))
        await db[REQUESTS].insert_one(_request())
        entry = await _approved(db)
        overlap = {"id": entry, "title": "Arena rental · Lee Leaver", "status": "reserved"}
        await db[CALENDAR].insert_one({"id": "clinic", "barn_id": "barn", "created_at": THEN, "updated_at": THEN,
                                       "data": {"title": "Barn clinic", "conflict_details": {"overlaps": [overlap]}}})
        await db[CALENDAR].delete_one({"id": entry})
        await al.anonymize_and_deactivate_user(db, LEE, performed_by=LEE)
        [clinic] = await db[CALENDAR].find({}).to_list(None)
        assert clinic["data"]["conflict_details"]["overlaps"] == [{**overlap, "title": f"Arena rental · {NAME}"}]
        assert "Lee Leaver" not in await _all_words(db)
    run_db(check)


def test_staffs_booking_loses_the_name_and_keeps_the_note():
    async def check(db):
        await db.users.insert_one({**LEE, "role": "barn_manager"})
        await db[REQUESTS].insert_one(_request())
        await _approved(db)
        await srd.forget_person(db, "u-1")
        data = (await db[CALENDAR].find_one({}))["data"]
        assert (data["title"], data["owner_name"], data["notes"]) == (f"Arena rental · {NAME}", NAME, WORDS)
        row = await db[REQUESTS].find_one({})
        assert (row["status"], row["details"], row["requester_name"]) == ("approved", WORDS, NAME)
        assert "Lee Leaver" not in await _all_words(db)
    run_db(check)


def test_a_request_with_no_name_on_it_still_loses_its_words_and_gains_no_name():
    async def check(db):
        await db.users.insert_one(dict(LEE))
        await db[REQUESTS].insert_one(_request(requester_name=None))
        entry = await _approved(db)
        line = _clinic_line({"id": entry, "title": "Arena rental · Owner", "status": "reserved"})
        await db[LOG].insert_one(dict(line))
        await srd.forget_person(db, "u-1")
        assert await db[LOG].find_one({}, {"_id": 0}) == line   # that title names nobody
        data, row = (await db[CALENDAR].find_one({}))["data"], await db[REQUESTS].find_one({})
        assert (data["title"], data["owner_name"], data["notes"]) == ("Arena rental · Owner", "", "")
        assert (row["requester_name"], row["details"]) == (None, None)
    run_db(check)


# ---- the calendar's change log ---------------------------------------------------------------------------------------

ENTRIES = "/api/feature-modules/arena-schedule/records"


def test_the_calendars_change_log_loses_the_name_and_the_words_and_keeps_every_line(client, isolated_app_database):
    """Staff change the booking, after another that overlaps it was made: the line about that one has the old title.
    The log keeps who did what and all that staff wrote."""
    db = isolated_app_database
    booked._seed(db)
    db.horses.insert_one({"id": "horse_other", "barn_id": booked.BARN, "name": "Juno", "status": "active",
                          "owner_user_id": "a14_other"})
    hers = _ask(client, _olive())
    his = _ask(client, booked._headers("a14_other", "horse_owner"), horse_id="horse_other", requested_time="15:00")
    for rid in (hers, his):
        assert _approve(client, rid).status_code == 200
    clinic = client.post(ENTRIES, headers=_ada(), json={"data": {
        "arena_name": "Indoor", "title": "Barn clinic", "date": booked.ARENA["requested_date"], "start_time": "09:30",
        "end_time": "10:30", "status": "reserved", "conflict_override_reason": "Both agreed to share"}})
    assert clinic.status_code == 200, clinic.text
    for rid in (hers, his):
        entry = db[CALENDAR].find_one({"data.source_request_id": rid})["id"]
        changed = client.patch(f"{ENTRIES}/{entry}", headers=_ada(), json={"data": {
            "title": "Clinic day", "notes": "Gate B is locked", "conflict_override_reason": "Both agreed to share"}})
        assert changed.status_code == 200, changed.text
    made, edited, other = list(db[LOG].find({}).sort("created_at", 1))
    [copied] = made["after"]["data"]["conflict_details"]["overlaps"]
    assert copied["title"] == "Arena rental · Olive Owner"
    for line, name in ((edited, "Olive Owner"), (other, "Oscar Other")):
        was, now = line["before"]["data"], line["after"]["data"]
        assert (was["title"], was["owner_name"], was["notes"]) == (f"Arena rental · {name}", name, WORDS)
        assert (now["title"], now["owner_name"], now["notes"]) == ("Clinic day", name, "Gate B is locked")
    assert _delete(client, _olive()).status_code == 200
    after = {line["id"]: line for line in db[LOG].find({})}
    copied["title"] = f"Arena rental · {NAME}"
    assert after.pop(made["id"]) == made
    assert after.pop(other["id"]) == other   # another person's, whose words are the same
    [(line_id, line)] = after.items()
    gone = {"title": f"Arena rental · {NAME}", "owner_name": NAME, "notes": ""}
    assert line_id == edited["id"] and edited["actor_name"] == "Ada Admin"
    assert line == {
        **edited, "before": {**edited["before"], "data": {**edited["before"]["data"], **gone}},
        "after": {**edited["after"], "data": {**edited["after"]["data"], "owner_name": NAME}}}


def _line(entry, **after):
    """A line of the log, as routes/backlog.py writes one for an edit."""
    return {"id": "line", "barn_id": "barn", "action": "record_updated", "module_key": "arena-schedule",
            "collection": CALENDAR, "record_id": entry["id"], "actor_id": "m-1", "actor_name": "Mo Manager",
            "before": entry, "after": {**entry, "data": {**entry["data"], **after}}, "created_at": THEN}


def _clinic_line(*overlaps):
    """The same, about another booking, which lists the ones it overlaps."""
    return {**_line({"id": "clinic", "data": {"title": "Barn clinic", "conflict_details": {
        "overlaps": [dict(overlap) for overlap in overlaps]}}}, start_time="09:45"), "id": "line-2"}


def test_another_bookings_line_loses_only_the_title_it_copied_though_staff_have_since_changed_the_booking():
    async def check(db):
        await db.users.insert_one(dict(LEE))
        await db[REQUESTS].insert_one(_request())
        entry = await _approved(db)
        await db[CALENDAR].update_one({"id": entry}, {"$set": {"data.title": "Clinic day"}})
        copied = {"id": entry, "title": "Arena rental · Lee Leaver", "status": "reserved"}
        # A booking of someone with the same name, and this one again as staff had renamed it.
        others = [{**copied, "id": "entry-other"}, {**copied, "title": "Clinic day"}]
        await db[LOG].insert_one(_clinic_line(copied, *others))
        await srd.forget_person(db, "u-1")
        line = await db[LOG].find_one({}, {"_id": 0})
        assert line == _clinic_line({**copied, "title": f"Arena rental · {NAME}"}, *others)
        assert line["before"]["data"]["conflict_details"] == line["after"]["data"]["conflict_details"]
        assert (await db[CALENDAR].find_one({"id": entry}))["data"]["title"] == "Clinic day"
    run_db(check)


def test_staffs_request_keeps_its_note_in_the_log_and_loses_the_name():
    async def check(db):
        await db.users.insert_one({**LEE, "role": "barn_manager"})
        await db[REQUESTS].insert_one(_request())
        await _approved(db)
        entry = await db[CALENDAR].find_one({}, {"_id": 0})
        await db[LOG].insert_one(_line(entry, start_time="10:00"))
        await srd.forget_person(db, "u-1")
        line = await db[LOG].find_one({}, {"_id": 0})
        gone = {"title": f"Arena rental · {NAME}", "owner_name": NAME}
        assert line == _line({**entry, "data": {**entry["data"], **gone}}, start_time="10:00")
        assert line["before"]["data"]["notes"] == WORDS
    run_db(check)


def test_a_line_written_just_after_the_calendar_was_cleared_is_cleared_too(monkeypatch):
    """An edit saves the entry first and its line after, so the line can arrive once the deletion has the calendar. So
    can one about a booking that overlaps it."""
    real = arena_admission.transaction

    async def then_logged(db, barn_id, callback):
        entry = await db[CALENDAR].find_one({}, {"_id": 0})
        result = await real(db, barn_id, callback)
        await db[LOG].insert_many([_line(entry, start_time="10:00"), _clinic_line(
            {"id": entry["id"], "title": entry["data"]["title"], "status": "reserved"})])
        return result

    async def check(db):
        await db.users.insert_one(dict(LEE))
        await db[REQUESTS].insert_one(_request())
        await _approved(db)
        monkeypatch.setattr(arena_admission, "transaction", then_logged)
        await srd.forget_person(db, "u-1")
        assert await db[LOG].count_documents({}) == 2
        stored = await _all_words(db)
        assert "Lee Leaver" not in stored and WORDS not in stored
    run_db(check)


def test_an_edit_that_read_the_booking_before_it_was_cleared_is_refused_and_writes_no_line(
        client, isolated_app_database, monkeypatch):
    db, real = isolated_app_database, arena_admission.update
    booked._seed(db)
    assert _approve(client, _ask(client, _olive())).status_code == 200
    entry = db[CALENDAR].find_one({})["id"]

    async def cleared_first(db_, current, fields):
        await srd.forget_person(db_, "a14_owner")
        return await real(db_, current, fields)
    monkeypatch.setattr(arena_admission, "update", cleared_first)
    refused = client.patch(f"{ENTRIES}/{entry}", headers=_ada(), json={"data": {"start_time": "11:00"}})
    assert refused.status_code == 409, refused.text
    assert db[LOG].count_documents({}) == 0
    assert _left(db, "Olive Owner", WORDS) == []


class _Stops:
    """The real database, except that the write to a request or to the log that ``at`` picks fails."""

    def __init__(self, real, at):
        self._real, self._at = real, at

    def __getattr__(self, name):
        return getattr(self._real, name)

    def __getitem__(self, name):
        real, at = self._real[name], self._at
        if name not in (REQUESTS, LOG):
            return real

        class Rows:
            def __getattr__(self, attr):
                return getattr(real, attr)

            async def update_one(self, query, change, **kwargs):
                if at(name, change.get("$set", {})):
                    raise RuntimeError("synthetic database failure")
                return await real.update_one(query, change, **kwargs)

            async def update_many(self, query, change, **kwargs):
                if at(name, change.get("$set", {})):
                    raise RuntimeError("synthetic database failure")
                return await real.update_many(query, change, **kwargs)
        return Rows()


def _logs(name, change, part):
    return name == LOG and any(part in field for field in change)


# Where the run stops -> the write that fails, and which copies in the log still have the name: the booking's own line
# as it was before and after the edit, and the line about a booking that overlaps it.
STOPS = {
    "after the calendar": (lambda *write: _logs(*write, "before."), ["before", "after", "other"]),
    "half way through the log": (lambda *write: _logs(*write, "after."), ["after", "other"]),
    "before the lines about other bookings": (lambda *write: _logs(*write, ".overlaps"), ["other"]),
    "before the request's own words": (lambda name, change: name == REQUESTS and srd.CLEARED_AT in change, []),
}


@pytest.mark.parametrize("by", ["deletion", "hourly-pass"])
@pytest.mark.parametrize("stop", list(STOPS), ids=lambda name: name.replace(" ", "-").replace("'", ""))
def test_a_run_that_stops_part_way_still_has_the_words_it_needs_to_finish(stop, by):
    """The calendar is cleared first, then the log, and the request's own name and words last."""
    at, still_named = STOPS[stop]
    person = {**LEE, "account_status": "deleted" if by == "hourly-pass" else "active"}

    async def run(db):
        if by == "deletion":
            return await al.anonymize_and_deactivate_user(db, person, performed_by=person)
        return await al.finish_removals_of_deleted_accounts(db)

    async def check(db):
        await db.users.insert_one(dict(person))
        await db[REQUESTS].insert_one(_request())
        await _approved(db)
        entry = await db[CALENDAR].find_one({}, {"_id": 0})
        title = {"id": entry["id"], "title": entry["data"]["title"], "status": "reserved"}
        await db[LOG].insert_many([_line(entry, start_time="10:00"), _clinic_line(title)])
        if by == "deletion":
            with pytest.raises(RuntimeError, match="synthetic"):
                await run(_Stops(db, at))
            assert await db.users.find_one({"id": "u-1"}, {"_id": 0}) == person
        else:
            assert (await run(_Stops(db, at)))["failed"] == 1
        booking, row = [await db[name].find_one({}) for name in (CALENDAR, REQUESTS)]
        line, other = [await db[LOG].find_one({"id": line_id}) for line_id in ("line", "line-2")]
        assert (booking["data"]["owner_name"], booking["data"]["notes"]) == (NAME, "")
        copies = {"before": line["before"], "after": line["after"], "other": other}
        assert [kept for kept, copy in copies.items() if "Lee Leaver" in json.dumps(copy, default=str)] == still_named
        assert (row["requester_name"], row["details"], row.get(srd.CLEARED_AT)) == ("Lee Leaver", WORDS, None)
        done = await run(db)
        if by == "hourly-pass":
            assert (done["requests_cleared"], done["failed"]) == (1, 0)
        stored = await _all_words(db)
        assert "Lee Leaver" not in stored and WORDS not in stored
        assert (await db[REQUESTS].find_one({}))[srd.CLEARED_AT]
        assert await db[LOG].count_documents({}) == 2
    run_db(check)


# ---- another change at the same moment -------------------------------------------------------------------------------

def test_a_request_approved_just_before_the_deletion_declines_it_stays_approved_and_its_booking_is_cleared():
    async def check(db):
        await db.users.insert_one(dict(LEE))
        await db[REQUESTS].insert_one(_request())
        as_read = await db[REQUESTS].find_one({})
        await _approved(db)
        await srd._forget_barn_request(db, as_read, staff=False)
        row = await db[REQUESTS].find_one({})
        assert (row["status"], row["requester_name"], row["details"]) == ("approved", NAME, None)
        assert row[srd.CLEARED_AT] and "declined_at" not in row
        assert await db.audit_log.count_documents({}) == 0
        stored = await _all_words(db)
        assert "Lee Leaver" not in stored and WORDS not in stored
        assert await db[CALENDAR].count_documents({}) == 1
    run_db(check)


def test_staffs_request_approved_while_it_is_being_cleared_leaves_no_name_on_the_calendar(monkeypatch):
    clear_copies, approvals = srd._clear_copies, []

    async def then_approved(db, row, *, words):
        await clear_copies(db, row, words=words)
        if not approvals:   # between the copies being cleared and the row being stamped
            approvals.append(await _approved(db))
    monkeypatch.setattr(srd, "_clear_copies", then_approved)

    async def check(db):
        await db.users.insert_one({**LEE, "role": "barn_manager"})
        await db[REQUESTS].insert_one(_request())
        await srd.forget_person(db, "u-1")
        assert approvals == ["entry-r"]
        row = await db[REQUESTS].find_one({})
        assert (row["status"], row["requester_name"], row["details"]) == ("approved", NAME, WORDS)
        assert "Lee Leaver" not in await _all_words(db)
        assert await db[REQUESTS].count_documents(srd.unforgotten("u-1")) == 0
    run_db(check)


@pytest.mark.parametrize("role", ["horse_owner", "barn_manager"])
def test_an_approval_that_read_the_name_before_it_was_cleared_is_refused_and_writes_nothing(role):
    async def check(db):
        await db.users.insert_one({**LEE, "role": role})
        await db[REQUESTS].insert_one(_request())
        as_read = await db[REQUESTS].find_one({}, {"_id": 0})
        await srd.forget_person(db, "u-1")
        with pytest.raises(HTTPException) as refused:
            await _approved(db, row=as_read)
        assert refused.value.status_code == 409
        assert await db[CALENDAR].count_documents({}) == 0
        assert "Lee Leaver" not in await _all_words(db)
    run_db(check)


@pytest.mark.parametrize("role", ["horse_owner", "barn_manager"])
def test_the_hourly_pass_clears_what_an_approval_wrote_after_the_deletion_had_passed(role):
    """A request sent while the deletion ran, approved, and overlapped by another booking before the next pass."""
    async def check(db):
        person = {**LEE, "role": role}
        await db.users.insert_one(dict(person))
        await al.anonymize_and_deactivate_user(db, person, performed_by=person)
        await db[REQUESTS].insert_one(_request())
        entry = await _approved(db)
        await arena_admission.create(db, {"id": "clinic", "barn_id": "barn", "created_at": THEN, "updated_at": THEN,
                                          "data": {"arena_name": "Indoor", "title": "Barn clinic", "date": DAY,
                                                   "start_time": "09:30", "end_time": "10:30", "status": "reserved",
                                                   "conflict_override_reason": "Both agreed to share"}})
        path = "data.conflict_details.overlaps"
        named = {path: {"$elemMatch": {"id": entry, "title": "Arena rental · Lee Leaver"}}}
        assert await db[CALENDAR].count_documents(named) == 1
        counts = await al.finish_removals_of_deleted_accounts(db)
        assert (counts["requests_open"], counts["requests_cleared"], counts["failed"]) == (1, 1, 0)
        assert "Lee Leaver" not in await _all_words(db)
        clinic = await db[CALENDAR].find_one({"id": "clinic"})
        assert [(o["id"], o["title"]) for o in clinic["data"]["conflict_details"]["overlaps"]] == [
            (entry, f"Arena rental · {NAME}")]
        assert await db[CALENDAR].count_documents({}) == 2
        assert (await al.finish_removals_of_deleted_accounts(db))["requests_open"] == 0
    run_db(check)


def test_when_the_calendar_cannot_be_cleared_the_account_is_not_deleted_and_a_second_try_finishes(monkeypatch):
    real = arena_admission.transaction

    async def busy(db, barn_id, callback):
        raise HTTPException(503, "synthetic: the arena is busy")

    async def check(db):
        await db.users.insert_one(dict(LEE))
        await db[REQUESTS].insert_one(_request())
        await _approved(db)
        before = await _all_words(db)
        monkeypatch.setattr(arena_admission, "transaction", busy)
        with pytest.raises(RuntimeError, match="arena calendar"):
            await al.anonymize_and_deactivate_user(db, LEE, performed_by=LEE)
        assert await db.users.find_one({"id": "u-1"}, {"_id": 0}) == LEE
        assert await _all_words(db) == before
        monkeypatch.setattr(arena_admission, "transaction", real)
        await al.anonymize_and_deactivate_user(db, LEE, performed_by=LEE)
        assert (await db.users.find_one({"id": "u-1"}))["account_status"] == "deleted"
        stored = await _all_words(db)
        assert "Lee Leaver" not in stored and WORDS not in stored
    run_db(check)


# ---- a care message about a horse ------------------------------------------------------------------------------------

URL = "/api/horse-ledger/h_lows/owner-service-requests"
GROOMING = "Service type: grooming\nDetails: Do her mane, and call me on 555-0100"


def _owner():
    return care._headers(*care.OWNER)


def _manager():
    return care._headers(*care.ADMIN)


def _say(client, message, **over):
    said = client.post(URL, headers=_owner(), json={"request_type": "care_follow_up", "message": message, **over})
    assert said.status_code == 200, said.text
    return said.json()["id"]


def test_an_open_care_message_loses_its_words_and_is_resolved_and_the_barns_note_stays(client, isolated_app_database):
    db = isolated_app_database
    question = care._world(client, db)
    grooming = _say(client, GROOMING, preferred_contact="phone")
    assert client.patch(f"{URL}/{grooming}", headers=_manager(),
                        json={"status": "in_progress", "staff_note": "The groom has Friday free."}).status_code == 200
    before = {rid: _row(db, rid) for rid in (question, grooming)}
    assert {row["status"] for row in before.values()} == {"new", "in_progress"}
    notices = db.notifications.count_documents({})
    assert _delete(client, _owner()).status_code == 200
    for rid, kept in ((question, ""), (grooming, "Service type: grooming")):
        after = _row(db, rid)
        assert after == {**before[rid], "message": kept, "preferred_contact": "app", "status": "resolved",
                         "resolved_at": after["resolved_at"], "resolved_by_user_id": None,
                         "updated_at": after["updated_at"], srd.CLEARED_AT: after[srd.CLEARED_AT]}
        assert after["resolved_at"] == after["updated_at"] == after[srd.CLEARED_AT]
    assert _row(db, grooming)["staff_note"] == "The groom has Friday free."
    assert db.notifications.count_documents({}) == notices
    shown = client.get(URL, headers=_manager())
    assert shown.status_code == 200, shown.text
    assert {r["id"]: (r["message"], r["status"], bool(r[srd.CLEARED_AT])) for r in shown.json()["items"]} \
        == {question: ("", "resolved", True), grooming: ("Service type: grooming", "resolved", True)}


def test_a_resolved_message_keeps_when_and_by_whom_and_another_owners_message_stays_word_for_word(
        client, isolated_app_database):
    db = isolated_app_database
    rid = care._world(client, db)
    assert client.patch(f"{URL}/{rid}", headers=_manager(), json={"status": "resolved"}).status_code == 200
    before = _row(db, rid)
    assert before["resolved_at"] and before["resolved_by_user_id"] == care.ADMIN[0]
    theirs = {**before, "id": "osr_other", "owner_user_id": "lows_other", "message": "Please check her feet",
              "status": "new", "resolved_at": None, "resolved_by_user_id": None}
    db[REQUESTS].insert_one(dict(theirs))
    assert _delete(client, _owner()).status_code == 200
    after = _row(db, rid)
    assert after == {**before, "message": "", srd.CLEARED_AT: after[srd.CLEARED_AT]}
    assert _row(db, "osr_other") == theirs


def test_the_barn_can_still_note_and_reopen_a_cleared_message(client, isolated_app_database):
    db = isolated_app_database
    rid = care._world(client, db)
    assert _delete(client, _owner()).status_code == 200
    reopened = care._editor(client, {"request_id": rid, "status": "in_progress", "staff_note": "Passed to the vet."},
                            "lows-editor-cleared-0001")
    assert reopened.status_code == 200, reopened.text
    row = _row(db, rid)
    assert (row["status"], row["staff_note"], row["message"]) == ("in_progress", "Passed to the vet.", "")


def test_the_hourly_pass_leaves_a_message_the_barn_reopened_open():
    async def check(db):
        await db.users.insert_one({**LEE, "account_status": "deleted"})
        row = {"id": "osr_1", "source": srd.CARE, "horse_id": "h-1", "barn_id": "barn", "owner_user_id": "u-1",
               "request_type": "question", "message": "", "preferred_contact": "app", "status": "in_progress",
               "staff_note": "Passed to the vet.", "created_at": THEN, "updated_at": THEN, srd.CLEARED_AT: THEN}
        await db[REQUESTS].insert_one(dict(row))
        counts = await al.finish_removals_of_deleted_accounts(db)
        assert (counts["requests_open"], counts["failed"]) == (0, 0)
        assert await db[REQUESTS].find_one({}, {"_id": 0}) == row
    run_db(check)


def test_a_message_resolved_at_the_same_moment_keeps_the_barns_decision():
    async def check(db):
        row = {"id": "osr_1", "source": srd.CARE, "horse_id": "h-1", "barn_id": "barn", "owner_user_id": "u-1",
               "request_type": "question", "message": "Call me on 555-0100", "preferred_contact": "phone",
               "status": "new", "staff_note": None, "resolved_at": None, "resolved_by_user_id": None}
        await db[REQUESTS].insert_one(dict(row))
        as_read = await db[REQUESTS].find_one({})
        barns = {"status": "resolved", "resolved_at": THEN, "resolved_by_user_id": "m-1", "staff_note": "Done."}
        await db[REQUESTS].update_one({}, {"$set": barns})
        await srd._forget_care_message(db, as_read)
        after = await db[REQUESTS].find_one({}, {"_id": 0})
        assert after == {**row, **barns, "message": "", "preferred_contact": "app",
                         srd.CLEARED_AT: after[srd.CLEARED_AT]}
    run_db(check)


@pytest.mark.parametrize("kind", ["extra_ride", "grooming", "body_clip", "hand_walk", "lesson", "hauling", "show_prep"])
def test_each_type_the_owner_portal_sends_is_kept_and_the_details_under_it_go(client, isolated_app_database, kind):
    db = isolated_app_database
    portal._seed(db, client)
    horse = portal._on_record(db, "person")
    sent = portal._portal_request(client, horse, "person", "horse_owner", kind=kind, details="Call me on 555-0100")
    assert sent.status_code == 200, sent.text
    [row] = list(db[REQUESTS].find({}))
    line = "Service type: " + kind.replace("_", " ")
    assert row["message"] == f"{line}\nDetails: Call me on 555-0100"
    assert srd.kept_message(row["message"]) == line


@pytest.mark.parametrize("message", [
    "Service type: grooming, and call me on 555-0100", "Service type: braiding\nDetails: for the show",
    "service type: grooming", "Please do her mane\nService type: grooming", "Service type: ", "", None, 5],
    ids=["more-on-the-line", "not-a-type", "typed-by-hand", "not-first", "no-type", "empty", "none", "number"])
def test_any_other_first_line_is_the_owners_own_words_and_goes(message):
    assert srd.kept_message(message) == ""
