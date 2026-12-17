"""What holds for every kind of request test_account_deletion_requests.py does not cover: requests to a barn, care
messages, care requests, and requests about a horse's health records, identity, documents and turnout, and to a
provider in the directory (core/account_lifecycle._request_modules).

Nobody else's row changes, a legal hold on a row or on a copy of it stops the deletion, a failure leaves the account in
place, and the hourly pass clears what accounts already deleted left behind. Each kind's own rules are in its own file.
"""
import json
from datetime import datetime, timedelta, timezone

import pytest

from core import account_lifecycle as al
from core import care_owner_requests as cor
from core import clinical_correction_requests as ccr
from core import hlc_features
from core import horse_documents as docs
from core import horse_identity_requests as hir
from core import provider_booking_requests as pbr
from core import retention
from core import service_request_deletion as srd
from core import turnout_approvals as ta
from test_account_deletion_billing import _delete, _deleted, _owner
from test_account_deletion_requests import _NoWrites
from test_care_editor_recovery import run_db
from test_legal_hold_blocks_deletion import SUPPORT, _lift, _place

NAME, LEAVER, WORDS = "Deleted User", "Lee Leaver", "Call me on 555-0100"
THEN = "2026-12-01T00:00:00+00:00"
LEE = {"id": "u-1", "email": "lee@example.com", "full_name": LEAVER, "role": "horse_owner", "account_status": "active"}


def _barn(rid, uid, **over):
    """As routes/operations.py stores a request to the barn."""
    return {"id": rid, "barn_id": "b_far", "type": "farrier_visit", "details": WORDS, "horse_id": "h-1",
            "horse_name": "Bella", "requested_by": uid, "requester_name": LEAVER, "status": "pending",
            "created_at": THEN, **over}


def _care(rid, uid, **over):
    """As routes/horse_ledger.py stores an owner's care message."""
    return {"id": rid, "source": srd.CARE, "horse_id": "h-1", "barn_id": "b_far", "owner_user_id": uid,
            "request_type": "care_follow_up", "message": f"Service type: grooming\nDetails: {WORDS}",
            "preferred_contact": "phone", "status": "new", "staff_note": "Friday is free.", "created_at": THEN,
            "updated_at": THEN, "resolved_at": None, "resolved_by_user_id": None, **over}


def _typed(rid, uid, **over):
    """As core/care_owner_requests.submit stores one."""
    return {"id": rid, "barn_id": "b_far", "horse_id": "h-1", "category": "care_change", "details": WORDS,
            "duration": None, "temporary": None, "service": None, "visibility": None, "price": None, "attachments": [],
            "status": "submitted", "requested_by": {"user_id": uid, "name": LEAVER}, "request_id": f"req-{rid}",
            "created_at": THEN, "status_history": [{"status": "submitted", "at": THEN, "by": uid}], **over}


def _clinical(rid, uid, **over):
    return {"id": rid, "barn_id": "b_far", "horse_id": "h-1", "horse_name": "Bella", "collection": "injuries",
            "record_id": "i-1", "kind": "typed_wrong", "changes": {"title": "Heel bruise"}, "reason": WORDS,
            "requested_by_user_id": uid, "requested_by_name": LEAVER, "requested_as": "owner",
            "operation_id": f"op-{rid}", "status": "pending", "created_at": THEN, "updated_at": THEN, **over}


def _identity(rid, uid, **over):
    return {"id": rid, "barn_id": "b_far", "horse_id": "h-1", "horse_name": "Bella", "fields": ["breed"],
            "updates": {"breed": "Arabian"}, "previous": {"breed": "Morgan"}, "reason": "The registry paper says so",
            "requester_user_id": uid, "requester_name": LEAVER, "requester_role": "trainer", "status": "pending",
            "created_at": THEN, "decided_at": None, "decided_by_user_id": None, "decision_note": None, **over}


def _document(rid, uid, **over):
    return {"id": rid, "barn_id": "b_far", "horse_id": "h-1", "horse_name": "Bella", "kind": "cvi",
            "note": "For the show", "due_date": None, "status": "open", "requested_by_user_id": uid,
            "requested_by_name": LEAVER, "created_at": THEN, **over}


def _turnout(rid, uid, **over):
    return {"id": rid, "barn_id": "b_far", "horse_id": "h-1", "horse_name": "Bella", "target": "horse",
            "field": "turnout_schedule", "value": "night", "base": None, "state": "pending", "version": 1,
            "requested_by_user_id": uid, "requested_by_name": LEAVER, "requested_at": THEN, "decided_by_user_id": None,
            "decided_at": None, "reason": None, "owner_side_request": False, **over}


def _booking(rid, uid, **over):
    return {"id": rid, "provider_user_id": "p-1", "provider_name": "Dr Avery", "listing_id": "l-1", "barn_id": "b_far",
            "horse_ids": ["h-1"], "horse_names": ["Bella"], "category": "vet", "custom_title": "Help for Lee's mare",
            "details": WORDS, "note": WORDS, "preferred_timing": {"mode": "day", "day": "2099-01-04"},
            "respond_by": (datetime.now(timezone.utc) + timedelta(days=3)).isoformat(), "requester_user_id": uid,
            "requester_name": LEAVER, "requested_as": "owner", "status": "requested", "visit_id": None, "version": 1,
            "created_at": THEN, "updated_at": THEN, **over}


# kind -> its collection, how one waiting is stored, what the deletion changes on it, and how an answered one differs.
KINDS = {
    "barn": (srd.COLLECTION, _barn, {"requester_name": NAME, "details": None, "status": "declined",
                                     "declined_by_user_id": None, "decline_reason": None}, {"status": "approved"}),
    "care": (srd.COLLECTION, _care, {"message": "Service type: grooming", "preferred_contact": "app",
                                     "status": "resolved"}, {"status": "resolved", "resolved_by_user_id": "m-1"}),
    "typed": (cor.COLLECTION, _typed, {"details": None, "status": "withdrawn"}, {"status": "cancelled"}),
    "clinical": (ccr.COLLECTION, _clinical, {"requested_by_name": NAME, "reason": None, "status": "withdrawn"},
                 {"status": "declined"}),
    "identity": (hir.COLLECTION, _identity, {"requester_name": NAME, "status": "withdrawn"}, {"status": "declined"}),
    "document": (docs.REQUESTS_COLLECTION, _document, {"requested_by_name": NAME}, {"status": "fulfilled"}),
    "turnout": (ta.REQUESTS, _turnout, {"requested_by_name": NAME, "state": "withdrawn", "version": 2},
                {"state": "declined"}),
    "booking": (pbr.COLLECTION, _booking, {"requester_name": NAME, "custom_title": None, "details": None, "note": None,
                                           "status": "withdrawn", "version": 2}, {"status": "declined"}),
}
EACH = pytest.mark.parametrize("kind", list(KINDS))
# When it was closed, which each kind's own tests read.
STAMPS = {srd.CLEARED_AT, "declined_at", "resolved_at", "withdrawn_at", "decided_at", "updated_at", "closed",
          "status_history", "resolved_by_user_id"}


def _plain(row):
    return {key: value for key, value in row.items() if key not in STAMPS}


def _cleared(kind, row):
    out = {**row, **KINDS[kind][2]}
    if kind == "typed":
        out["requested_by"] = {**row["requested_by"], "name": NAME}
    return _plain(out)


def _assert_cleared(kind, before, after):
    assert _plain(after) == _cleared(kind, before)
    assert LEAVER not in json.dumps(after, default=str) and WORDS not in json.dumps(after, default=str)


# ---- the deletion ----------------------------------------------------------------------------------------------------

@EACH
def test_it_runs_with_every_feature_off_and_changes_no_one_elses_row(monkeypatch, kind):
    for switch in ("PROVIDER_FEATURES", "FACILITY_FEATURES", cor.ENV, hlc_features.ENV_VAR):
        monkeypatch.delenv(switch, raising=False)
    name, build = KINDS[kind][:2]

    async def check(db):
        await db.users.insert_one(dict(LEE))
        mine, theirs = build("mine", "u-1"), build("theirs", "u-2")
        await db[name].insert_many([dict(mine), dict(theirs)])
        await al.anonymize_and_deactivate_user(db, LEE, performed_by=LEE)
        _assert_cleared(kind, mine, await db[name].find_one({"id": "mine"}, {"_id": 0}))
        assert await db[name].find_one({"id": "theirs"}, {"_id": 0}) == theirs
        assert await db.notifications.count_documents({}) == 0
    run_db(check)


# (kind, which write to its collection fails). A booking request's second takes its mark off, and never stops one
# (tests/test_account_deletion_booking_requests.py).
@pytest.mark.parametrize("kind, fails", [
    ("barn", 1), ("barn", 2), ("barn", 3), ("care", 1), ("care", 2), ("care", 3), ("typed", 1), ("typed", 2),
    ("clinical", 1), ("clinical", 2), ("identity", 1), ("identity", 2), ("document", 1), ("turnout", 1),
    ("turnout", 2), ("booking", 1), ("booking", 3), ("booking", 4)])
def test_when_a_row_cannot_be_cleared_the_account_is_not_deleted_and_a_second_try_finishes(kind, fails):
    name, build, changed, answer = KINDS[kind]
    state = "state" if kind == "turnout" else "status"

    class _Fails(_NoWrites):
        @property
        def client(self):   # for a transaction's session
            return self._real.client

    async def check(db):
        await db.users.insert_one(dict(LEE))
        await db[name].insert_many([build("waiting", "u-1"), build("answered", "u-1", **answer)])
        with pytest.raises(RuntimeError):
            await al.anonymize_and_deactivate_user(_Fails(db, name, fails), LEE, performed_by=LEE)
        assert await db.users.find_one({"id": "u-1"}, {"_id": 0}) == LEE
        await al.anonymize_and_deactivate_user(db, LEE, performed_by=LEE)
        assert (await db.users.find_one({"id": "u-1"}))["account_status"] == "deleted"
        rows = {row["id"]: row async for row in db[name].find({}, {"_id": 0})}
        assert rows["waiting"][state] == changed.get(state, "open") and rows["answered"][state] == answer[state]
        stored = json.dumps(list(rows.values()), default=str)
        assert LEAVER not in stored and WORDS not in stored
    run_db(check)


# ---- legal holds -----------------------------------------------------------------------------------------------------

@EACH
@pytest.mark.parametrize("by", ["barn", "record"])
def test_a_hold_on_a_row_refuses_the_deletion_until_it_is_lifted(client, isolated_app_database, kind, by):
    db, (name, build) = isolated_app_database, KINDS[kind][:2]
    user, headers = _owner(client)
    row = build("held", user["id"])
    db[name].insert_one(dict(row))
    hold = _place(db, **({"barn_id": "b_far"} if by == "barn" else {"record_id": "held", "collection": name}))
    refused = _delete(client, headers)
    assert (refused.status_code, db[name].find_one({"id": "held"}, {"_id": 0})) == (409, row)
    assert refused.json()["detail"]["code"] == al.REASON_DELETION_UNAVAILABLE
    assert not _deleted(db, user)
    _lift(db, hold)
    assert _delete(client, headers).status_code == 200
    _assert_cleared(kind, row, db[name].find_one({"id": "held"}, {"_id": 0}))


TITLE = f"Arena rental · {LEAVER}"


def _entry():
    """The calendar entry an approval made from request ``r``."""
    return {"id": "entry", "barn_id": "b_far", "created_at": THEN, "updated_at": THEN,
            "data": {"source_request_id": "r", "title": TITLE, "owner_name": LEAVER, "notes": WORDS,
                     "arena_name": "Indoor", "date": "2027-01-04", "start_time": "09:00", "status": "reserved"}}


def _overlapping():
    """What another booking keeps of the one it overlaps."""
    return {"conflict_details": {"overlaps": [{"id": "entry", "title": TITLE, "status": "reserved"}]}}


# what is held -> the kind of request, how it stands, the copy's collection, and the copy.
COPIES = {
    "calendar-entry": ("barn", {"type": "arena_use", "status": "approved"}, srd.CALENDAR, _entry),
    "another-booking": ("barn", {"type": "arena_use", "status": "approved"}, srd.CALENDAR, lambda: {
        "id": "clinic", "barn_id": "b_far", "data": {"title": "Barn clinic", **_overlapping()}}),
    "another-persons-request": ("barn", {"type": "arena_use", "status": "approved"}, srd.COLLECTION, lambda: {
        **_barn("other", "u-2", type="arena_use", status="approved", requester_name="Sam Stays", details=None),
        "arena_projection": {"state": "complete", "block": {"id": "entry-2", "data": _overlapping()}}}),
    "change-log": ("barn", {"type": "arena_use", "status": "approved"}, srd.LOG, lambda: {
        "id": "line", "barn_id": "b_far", "collection": srd.CALENDAR, "record_id": "entry", "before": _entry(),
        "after": {**_entry(), "data": {**_entry()["data"], "notes": "Gate B"}}, "created_at": THEN}),
    "change-log-of-another-booking": ("barn", {"type": "arena_use", "status": "approved"}, srd.LOG, lambda: {
        "id": "line", "barn_id": "b_far", "collection": srd.CALENDAR, "record_id": "clinic", "before": None,
        "after": {"id": "clinic", "data": {"title": "Barn clinic", **_overlapping()}}, "created_at": THEN}),
    "document": ("document", {"status": "fulfilled"}, docs.COLLECTION, lambda: {
        "id": "doc", "barn_id": "b_far", "horse_id": "h-1", "kind": "cvi", "status": "uploaded", "request_id": "r",
        "document_editor_effects": {"k1": {"state": "complete", "steps": [
            {"collection": docs.REQUESTS_COLLECTION, "before": _document("r", "u-1"), "set": {}}]}}}),
    "planned-visit": ("booking", {"status": "accepted"}, pbr.pv.COLLECTION, lambda: {
        "id": "pvisit", "operation_id": "booking-r", "provider_user_id": "p-1", "barn_id": "b_far",
        "horse_ids": ["h-1"], "service": "Spring vaccinations", "timing": {"mode": "day", "day": "2099-01-04"},
        "timing_history": [], "status": "planned", "results": [], "revision": 0, "created_at": THEN,
        "updated_at": THEN}),
}
EACH_COPY = pytest.mark.parametrize("copy", list(COPIES))


def _untouched_by_name(copy, row):
    """The copy as it was made; the planned visit holds no name, and is cancelled instead."""
    return row["status"] == "planned" if copy == "planned-visit" else LEAVER in json.dumps(row, ensure_ascii=False)


@EACH_COPY
def test_a_hold_on_a_copy_refuses_the_deletion_until_it_is_lifted(client, isolated_app_database, copy):
    db, (kind, over, where, build) = isolated_app_database, COPIES[copy]
    user, headers = _owner(client)
    name = KINDS[kind][0]
    request, row = KINDS[kind][1]("r", user["id"], **over), build()
    if copy == "document":
        row["document_editor_effects"]["k1"]["steps"][0]["before"]["requested_by_user_id"] = user["id"]
    db[name].insert_one(dict(request))
    if kind == "barn" and copy != "calendar-entry":
        db[srd.CALENDAR].insert_one(_entry())
    db[where].insert_one(dict(row))
    hold = _place(db, record_id=row["id"], collection=where)
    assert _delete(client, headers).status_code == 409
    assert (db[name].find_one({"id": "r"}, {"_id": 0}), db[where].find_one({"id": row["id"]}, {"_id": 0})) \
        == (request, row)
    _lift(db, hold)
    assert _delete(client, headers).status_code == 200
    assert not _untouched_by_name(copy, db[where].find_one({"id": row["id"]}, {"_id": 0}))


@EACH_COPY
def test_in_the_hourly_pass_a_hold_on_a_copy_holds_back_that_kind_of_request_and_no_other(copy):
    kind, over, where, build = COPIES[copy]
    held_name = KINDS[kind][0]

    async def check(db):
        await db.users.insert_one({**LEE, "account_status": "deleted"})
        for other, (name, make, _changed, _answer) in KINDS.items():
            if other != kind and name != held_name:   # a barn request and a care message are kept in one collection
                await db[name].insert_one(make(f"r-{other}", "u-1"))
        request = KINDS[kind][1]("r", "u-1", **over)
        await db[held_name].insert_one(dict(request))
        if kind == "barn" and copy != "calendar-entry":
            await db[srd.CALENDAR].insert_one(_entry())
        await db[where].insert_one(build())
        hold = await retention.place_legal_hold(
            db, reference="Notice synthetic", reason="Synthetic reason",
            scope={"record_id": build()["id"], "collection": where}, placed_by=SUPPORT)
        counts = await al.finish_removals_of_deleted_accounts(db)
        assert (counts["failed"], counts["requests_held"]) == (0, 1)
        assert await db[held_name].find_one({"id": "r"}, {"_id": 0}) == request
        assert await db[where].find_one({"id": build()["id"]}, {"_id": 0}) == build()
        for other, (name, _make, _changed, _answer) in KINDS.items():
            if other != kind and name != held_name:
                assert LEAVER not in json.dumps(await db[name].find_one({"id": f"r-{other}"}), default=str), other
        await retention.lift_legal_hold(db, hold["id"], lifted_by=SUPPORT)
        counts = await al.finish_removals_of_deleted_accounts(db)
        assert (counts["failed"], counts.get("requests_held")) == (0, None)
        assert not _untouched_by_name(copy, await db[where].find_one({"id": build()["id"]}, {"_id": 0}))
        assert (await al.finish_removals_of_deleted_accounts(db))["requests_open"] == 0
    run_db(check)


def test_the_deletion_names_every_field_its_filters_use_and_every_collection_it_can_change():
    rows = al.deletion_rows()
    assert rows[srd.COLLECTION] == ("requested_by", "owner_user_id")
    assert rows[cor.COLLECTION] == ("requested_by.user_id",)
    assert rows[hir.COLLECTION] == ("requester_user_id",)
    assert "requester_user_id" in rows[pbr.COLLECTION]
    for name in (ccr.COLLECTION, docs.REQUESTS_COLLECTION, ta.REQUESTS):
        assert rows[name] == ("requested_by_user_id",), name
    assert {srd.CALENDAR, srd.LOG, docs.COLLECTION, pbr.pv.COLLECTION} <= set(rows) | al._other_collections()


# ---- the hourly pass: accounts deleted before this shipped -----------------------------------------------------------

@EACH
def test_the_hourly_pass_clears_the_rows_of_accounts_already_deleted(kind):
    name, build = KINDS[kind][:2]

    async def check(db):
        for uid, status in (("u-old", "deleted"), ("u-held", "deleted"), ("u-active", "active")):
            await db.users.insert_one({**LEE, "id": uid, "account_status": status})
        rows = {uid: build(uid, uid) for uid in ("u-old", "u-held", "u-active")}
        await db[name].insert_many([dict(row) for row in rows.values()])
        hold = await retention.place_legal_hold(
            db, reference="Notice synthetic", reason="Synthetic reason",
            scope={"record_id": "u-held", "collection": name}, placed_by=SUPPORT)

        async def read(uid):
            return await db[name].find_one({"id": uid}, {"_id": 0})

        async def run(**kw):
            counts = await al.finish_removals_of_deleted_accounts(db, **kw)
            assert counts["failed"] == 0
            return tuple(counts.get(f"requests_{k}") for k in ("open", "cleared", "held"))
        assert await run(apply=False) == (2, 0, 1)
        assert await read("u-old") == rows["u-old"]
        assert await run() == (2, 1, 1)
        _assert_cleared(kind, rows["u-old"], await read("u-old"))
        assert (await read("u-held"), await read("u-active")) == (rows["u-held"], rows["u-active"])
        await retention.lift_legal_hold(db, hold["id"], lifted_by=SUPPORT)
        assert await run() == (1, 1, None)
        _assert_cleared(kind, rows["u-held"], await read("u-held"))
        assert await run() == (0, 0, None)
        assert await db.notifications.count_documents({}) == 0
    run_db(check)


@EACH
def test_a_failure_on_one_account_is_counted_and_the_hourly_pass_goes_on_to_the_next(kind):
    name, build = KINDS[kind][:2]

    class _Fails(_NoWrites):
        @property
        def client(self):
            return self._real.client

    async def check(db):
        rows = {}
        for uid in ("u-a", "u-b"):
            await db.users.insert_one({**LEE, "id": uid, "account_status": "deleted"})
            rows[uid] = build(uid, uid)
            await db[name].insert_one(dict(rows[uid]))
        counts = await al.finish_removals_of_deleted_accounts(_Fails(db, name))
        assert (counts["failed"], counts["requests_cleared"]) == (1, 1)
        _assert_cleared(kind, rows["u-b"], await db[name].find_one({"id": "u-b"}, {"_id": 0}))
        counts = await al.finish_removals_of_deleted_accounts(db)
        assert (counts["failed"], counts["requests_cleared"]) == (0, 1)
        _assert_cleared(kind, rows["u-a"], await db[name].find_one({"id": "u-a"}, {"_id": 0}))
    run_db(check)


def test_the_hourly_pass_leaves_open_what_the_deletion_leaves_open():
    """A request barn staff raised for the barn, and a care change in effect that the barn still has to review."""
    today = datetime.now(timezone.utc).date()

    async def check(db):
        await db.users.insert_many([{**LEE, "account_status": "deleted"},
                                    {**LEE, "id": "u-staff", "role": "barn_manager", "barn_id": "b_far",
                                     "account_status": "deleted"}])
        barns = _barn("barns", "u-staff")
        change = _typed("change", "u-1", duration="temporary", temporary={
            "start_date": (today - timedelta(days=5)).isoformat(), "end_date": (today + timedelta(days=5)).isoformat(),
            "timezone": "America/Denver", "afterward": "review"})
        await db[srd.COLLECTION].insert_one(dict(barns))
        await db[cor.COLLECTION].insert_one(dict(change))
        counts = await al.finish_removals_of_deleted_accounts(db)
        assert (counts["requests_open"], counts["requests_cleared"], counts["failed"]) == (2, 2, 0)
        after = await db[srd.COLLECTION].find_one({}, {"_id": 0})
        assert after == {**barns, "requester_name": NAME, srd.CLEARED_AT: after[srd.CLEARED_AT]}
        assert await db[cor.COLLECTION].find_one({}, {"_id": 0}) == {
            **change, "details": None, "requested_by": {"user_id": "u-1", "name": NAME}}
        assert (await al.finish_removals_of_deleted_accounts(db))["requests_open"] == 0
    run_db(check)


# ---- what the person is told before they delete ----------------------------------------------------------------------

def test_the_preview_says_what_goes_and_what_stays():
    removed, kept = [next(s for s in al.DELETION_PREVIEW if s["kind"] == k)["items"] for k in ("removed", "kept")]
    for line in (
            "Your name and the details you wrote on requests you sent to a barn, such as one for the arena, and the "
            "copies of them on the barn's calendar and in the barn's change log, unless staff have rewritten them. One "
            "still waiting is declined. A booking the barn made from one stays, with its horse, dates and times. On "
            "one you sent as barn staff about a horse that isn't yours, only your name goes, and one still waiting "
            "stays open.",
            "What you wrote in the care requests and care messages you sent about a horse, and your name on them. The "
            "request itself stays with the horse: its type, its dates, and what the barn answered or noted. One still "
            "open is closed, except a change for set dates that have started and whose end the barn hasn't reviewed.",
            "Your name on changes you asked for to a horse's turnout, identity or health records, and on documents you "
            "asked a horse's owner for. A change still waiting is withdrawn, and a document request stays open. Why "
            "you asked for a health record to be corrected goes too, unless the correction was made: then the request "
            "stays whole, as part of that record."):
        assert line in removed
    assert ("Messages you sent and reports you filed, other than the care messages above, and notices already "
            "delivered to other people: they stay with the people they were sent to. A notice that quotes what you "
            "wrote still does, and where they name you, your name stays as it was written.") in kept
