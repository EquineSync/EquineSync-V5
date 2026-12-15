"""Deleting an account clears the person from barns' lists of who is interested in an opening
(core/account_lifecycle.py, core/service_openings.py; lead, 15 Dec 2026).

A barn types a name, an address and the person's needs into ``service_opening_interests``, with or without a link to an
account. Deleted as the screen does it (POST /api/account/delete) over the real app and a real MongoDB. The feature's
switch is off in most of these: an entry made while it was on must still be cleared.
"""
import pytest

from core import account_lifecycle as al
from core import retention
from core import service_openings as so
from test_account_deletion_billing import _delete, _deleted, _owner
from test_care_editor_recovery import run_db
from test_legal_hold_blocks_deletion import SUPPORT, _lift, _place
from test_service_openings import BARN, OWNER, enabled, interest, opening, seed  # noqa: F401  (a fixture)

ROWS = so.INTERESTS
GONE = {"contact_name": "Deleted User", "contact_email": None, "needs": None}
LEE = {"id": "u-1", "email": "Lee@Example.com", "full_name": "Lee Leaver", "account_status": "active"}


def _row(rid, *, user_id=None, email=None, **over):
    return {"id": rid, "opening_id": "o-1", "barn_id": "b_far", "contact_name": "Lee Leaver", "contact_email": email,
            "user_id": user_id, "horse_id": None, "rider_id": None, "desired_start": "2027-01-04", "desired_end": None,
            "needs": "Ground floor stall, bad knee", "priority": "high", "status": "accepted_pending_steps",
            "offer": {"offered_at": "2026-12-02T00:00:00+00:00", "offered_by": "m-1", "deadline": None,
                      "exception_reason": "Asked first by phone"},
            "acceptance": {"at": "2026-12-03T00:00:00+00:00", "recorded_by": "m-1", "note": "Starts in January",
                           "pending_steps": ["agreement", "payer"]},
            "created_at": "2026-12-01T00:00:00+00:00",
            "history": [{"at": "2026-12-01T00:00:00+00:00", "event": "recorded", "by": "m-1"}], **over}


def _read(db, rid):
    return db[ROWS].find_one({"id": rid}, {"_id": 0})


def test_the_persons_own_entries_lose_the_name_the_address_and_the_needs_and_nothing_else(
        client, isolated_app_database):
    db = isolated_app_database
    user, headers = _owner(client)
    linked = _row("linked", user_id=user["id"], email="other@example.com")
    unlinked = _row("unlinked", email=user["email"])
    db[ROWS].insert_many([dict(linked), dict(unlinked)])
    assert _delete(client, headers).status_code == 200
    assert _deleted(db, user)
    assert _read(db, "linked") == {**linked, **GONE}
    assert _read(db, "unlinked") == {**unlinked, **GONE}


@pytest.mark.parametrize("typed", [str.upper, str.title, lambda e: f"  {e} "], ids=["capitals", "title", "spaces"])
def test_an_unlinked_entry_is_found_however_the_address_was_typed(client, isolated_app_database, typed):
    db = isolated_app_database
    user, headers = _owner(client)
    db[ROWS].insert_one(_row("typed", email=typed(user["email"])))
    assert _delete(client, headers).status_code == 200
    assert {k: _read(db, "typed")[k] for k in GONE} == GONE


def test_an_account_address_with_capitals_finds_the_entry_the_route_saved_in_lower_case():
    async def check(db):
        await db.users.insert_one(dict(LEE))
        await db[ROWS].insert_one(_row("lower", email="lee@example.com"))
        await al.anonymize_and_deactivate_user(db, LEE, performed_by=LEE)
        row = await db[ROWS].find_one({"id": "lower"})
        assert {k: row[k] for k in GONE} == GONE
    run_db(check)


def test_someone_elses_entry_giving_this_address_loses_only_the_address(client, isolated_app_database):
    db = isolated_app_database
    user, headers = _owner(client)
    theirs = _row("theirs", user_id="u-child", email=user["email"], contact_name="Sam Rider", needs="A quiet pony")
    db[ROWS].insert_one(dict(theirs))
    assert _delete(client, headers).status_code == 200
    assert _read(db, "theirs") == {**theirs, "contact_email": None}


def test_an_entry_saved_with_an_empty_link_is_the_persons_own(client, isolated_app_database):
    db = isolated_app_database
    user, headers = _owner(client)
    db[ROWS].insert_one(_row("empty", user_id="", email=user["email"]))
    assert _delete(client, headers).status_code == 200
    assert {k: _read(db, "empty")[k] for k in GONE} == GONE


def test_no_other_entry_changes(client, isolated_app_database):
    db = isolated_app_database
    user, headers = _owner(client)
    email = user["email"]
    others = [_row("longer", email=f"x{email}"), _row("domain", email=f"{email}.au"),
              _row("dot", email=email.replace(".com", "xcom")), _row("no-address"),
              _row("someone", user_id="u-other", email="other@example.com")]
    db[ROWS].insert_many([dict(r) for r in others])
    assert _delete(client, headers).status_code == 200
    assert [_read(db, r["id"]) for r in others] == others


@pytest.mark.parametrize("address", [None, "", "  "])
def test_an_account_with_no_address_clears_only_its_linked_entries(address):
    async def check(db):
        user = {**LEE, "email": address}
        kept = [_row("none"), _row("blank", email="  ")]
        await db.users.insert_one(dict(user))
        await db[ROWS].insert_many([_row("linked", user_id="u-1"), *(dict(r) for r in kept)])
        await al.anonymize_and_deactivate_user(db, user, performed_by=user)
        assert (await db[ROWS].find_one({"id": "linked"}))["contact_name"] == "Deleted User"
        assert [await db[ROWS].find_one({"id": r["id"]}, {"_id": 0}) for r in kept] == kept
    run_db(check)


class _NoInterestWrites:
    """The real database, except that one write to the entries fails: the first, unless ``fails`` says which."""

    def __init__(self, real, fails=1):
        self._real, self._fails, self._writes = real, fails, 0

    def __getitem__(self, name):
        real = self._real[name]
        if name != ROWS:
            return real

        class _Failing:
            async def update_many(_, *args, **kwargs):
                self._writes += 1
                if self._writes == self._fails:
                    raise RuntimeError("synthetic database failure")
                return await real.update_many(*args, **kwargs)

            def __getattr__(_, attr):
                return getattr(real, attr)
        return _Failing()

    def __getattr__(self, name):
        return self[name]


@pytest.mark.parametrize("fails", [1, 2], ids=["own", "someone-else"])
def test_when_an_entry_cannot_be_cleared_the_account_is_not_deleted_and_a_second_try_finishes(fails):
    async def check(db):
        await db.users.insert_one(dict(LEE))
        await db[ROWS].insert_many([_row("unlinked", email="lee@example.com"),
                                    _row("theirs", user_id="u-child", email="lee@example.com")])
        with pytest.raises(RuntimeError):
            await al.anonymize_and_deactivate_user(_NoInterestWrites(db, fails), LEE, performed_by=LEE)
        assert await db.users.find_one({"id": "u-1"}, {"_id": 0}) == LEE
        await al.anonymize_and_deactivate_user(db, LEE, performed_by=LEE)
        assert await db[ROWS].distinct("contact_email") == [None]
        assert (await db.users.find_one({"id": "u-1"}))["account_status"] == "deleted"
    run_db(check)


@pytest.mark.parametrize("scope", [{"barn_id": "b_far"}, {"record_id": "entry", "collection": ROWS}],
                         ids=["barn", "record"])
@pytest.mark.parametrize("how", ["linked", "unlinked", "someone-else"])
def test_a_hold_on_an_entry_refuses_the_deletion_until_it_is_lifted(client, isolated_app_database, how, scope):
    db = isolated_app_database
    user, headers = _owner(client)
    entry = _row("entry", user_id={"linked": user["id"], "unlinked": None, "someone-else": "u-child"}[how],
                 email=None if how == "linked" else user["email"])
    db[ROWS].insert_one(dict(entry))
    hold = _place(db, **scope)
    r = _delete(client, headers)
    assert (r.status_code, _read(db, "entry")) == (409, entry)
    assert r.json()["detail"]["code"] == al.REASON_DELETION_UNAVAILABLE
    assert not _deleted(db, user)
    _lift(db, hold)
    assert _delete(client, headers).status_code == 200
    assert _read(db, "entry")["contact_email"] is None


def test_a_hold_naming_the_other_person_covers_their_entry_that_gives_this_address(client, isolated_app_database):
    db = isolated_app_database
    user, headers = _owner(client)
    theirs = _row("theirs", user_id="u-child", email=user["email"])
    db[ROWS].insert_one(dict(theirs))
    _place(db, user_id="u-child")
    assert (_delete(client, headers).status_code, _read(db, "theirs")) == (409, theirs)


def test_an_entry_linked_while_the_account_was_being_deleted_is_cleared_by_the_hourly_pass():
    async def check(db):
        await db.users.insert_many([{**LEE, "id": uid, "email": f"{uid}@example.com"}
                                    for uid in ("u-late", "u-held", "u-active")])
        for uid in ("u-late", "u-held"):
            user = await db.users.find_one({"id": uid}, {"_id": 0})
            await al.anonymize_and_deactivate_user(db, user, performed_by=user)
        rows = {uid: _row(uid, user_id=uid, email=f"{uid}@example.com") for uid in ("u-late", "u-held", "u-active")}
        await db[ROWS].insert_many([dict(r) for r in rows.values()])
        hold = await retention.place_legal_hold(
            db, reference="Notice synthetic", reason="Synthetic reason",
            scope={"record_id": "u-held", "collection": ROWS}, placed_by=SUPPORT)

        async def read(uid):
            return await db[ROWS].find_one({"id": uid}, {"_id": 0})

        async def run(**kw):
            counts = await al.finish_removals_of_deleted_accounts(db, **kw)
            return tuple(counts.get(f"interests_{k}") for k in ("open", "cleared", "held"))
        assert await run(apply=False) == (2, 0, 1)
        assert await read("u-late") == rows["u-late"]
        assert await run() == (2, 1, 1)
        assert await read("u-late") == {**rows["u-late"], **GONE}
        assert (await read("u-held"), await read("u-active")) == (rows["u-held"], rows["u-active"])
        await retention.lift_legal_hold(db, hold["id"], lifted_by=SUPPORT)
        assert await run() == (1, 1, None)
        assert await read("u-held") == {**rows["u-held"], **GONE}
        assert await run() == (0, 0, None)
    run_db(check)


def test_a_failure_on_one_account_is_counted_and_the_hourly_pass_goes_on_to_the_next():
    async def check(db):
        for uid in ("u-a", "u-b"):
            await db.users.insert_one({**LEE, "id": uid, "account_status": "deleted"})
            await db[ROWS].insert_one(_row(uid, user_id=uid))
        counts = await al.finish_removals_of_deleted_accounts(_NoInterestWrites(db))
        assert (counts["failed"], counts["interests_cleared"]) == (1, 1)
        assert sorted(await db[ROWS].distinct("contact_name")) == ["Deleted User", "Lee Leaver"]
        counts = await al.finish_removals_of_deleted_accounts(db)
        assert (counts["failed"], counts["interests_cleared"]) == (0, 1)
    run_db(check)


def test_a_deleted_account_cannot_be_linked_and_reads_as_an_unknown_one(
        client, isolated_app_database, enabled):  # noqa: F811
    db = seed(isolated_app_database)
    oid = opening(client).json()["id"]
    assert interest(client, oid, user_id=OWNER).status_code == 201
    assert interest(client, oid, user_id="").json()["user_id"] is None   # an empty link is stored as none
    unknown = interest(client, oid, user_id="u-nobody")
    db.users.update_one({"id": OWNER, "barn_id": BARN}, {"$set": {"account_status": "deleted"}})
    refused = interest(client, oid, user_id=OWNER)
    assert (refused.status_code, refused.json()) == (unknown.status_code, unknown.json())
    assert refused.status_code == 404 and refused.json()["detail"] == "Person not found in this barn"
    assert db[ROWS].count_documents({}) == 2


def test_the_preview_says_so():
    removed = next(s for s in al.DELETION_PREVIEW if s["kind"] == "removed")["items"]
    assert ("Your name, your email address and the needs written on the entry, where a barn has you down as interested "
            "in one of its openings and the entry is linked to your account or gives your email address. Its dates and "
            "the barn's own notes stay with the barn.") in removed
