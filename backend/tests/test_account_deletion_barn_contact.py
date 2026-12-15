"""Deleting an account blanks its address wherever it is a barn's contact email (core/account_lifecycle.py).

Creating a barn fills ``barns.contact_email`` from the person who creates it, and nothing else took it out again. Sent
as the screen sends it (POST /api/account/delete) over the real app and a real MongoDB.
"""
import pytest

from core import account_lifecycle as al
from test_account_deletion_billing import _delete, _deleted, _owner
from test_care_editor_recovery import run_db
from test_legal_hold_blocks_deletion import _lift, _place


def _barn(db, barn_id, email, record="barns"):
    db[record].insert_one({"id": barn_id, "name": "Synthetic", "contact_email": email, "contact_phone": "555-0100"})


def _contact(db, barn_id, record="barns"):
    return db[record].find_one({"id": barn_id})["contact_email"]


@pytest.mark.parametrize("record", ["barns", "barn"])
def test_the_address_goes_from_every_barn_that_gives_it_and_no_other(client, isolated_app_database, record):
    """The person is at home in none of these barns."""
    db = isolated_app_database
    user, headers = _owner(client)
    email = user["email"]
    given = {"b_same": email, "b_capitals": email.upper(), "b_spaces": f" {email} "}
    others = {"b_longer": f"x{email}", "b_domain": f"{email}.au", "b_dot": email.replace(".com", "xcom"),
              "b_two": f"{email}, office@example.com", "b_shared": "info@example.com", "b_none": ""}
    for barn_id, address in {**given, **others}.items():
        _barn(db, barn_id, address, record)
    assert _delete(client, headers).status_code == 200
    assert _deleted(db, user)
    assert {b: _contact(db, b, record) for b in given} == dict.fromkeys(given, "")
    assert {b: _contact(db, b, record) for b in others} == others
    assert db[record].find_one({"id": "b_same"}, {"_id": 0}) == {
        "id": "b_same", "name": "Synthetic", "contact_email": "", "contact_phone": "555-0100"}


class _NoBarnWrites:
    """The real database, except that one barn record cannot be written."""

    def __init__(self, real, record):
        self._real, self._record = real, record

    def __getitem__(self, name):
        real = self._real[name]
        if name != self._record:
            return real

        class _Failing:
            async def update_many(self, *args, **kwargs):
                raise RuntimeError("synthetic database failure")

            def __getattr__(self, attr):
                return getattr(real, attr)
        return _Failing()

    def __getattr__(self, name):
        return self[name]


@pytest.mark.parametrize("record", ["barns", "barn"])
def test_when_the_address_cannot_be_blanked_the_account_is_not_deleted_and_a_second_try_finishes(record):
    """After the deletion the address is gone from the account, so a later pass could not find the barn."""
    async def check(db):
        user = {"id": "u-1", "email": "lee@example.com", "full_name": "Lee Leaver", "account_status": "active"}
        await db.users.insert_one(dict(user))
        await db[record].insert_one({"id": "b-1", "contact_email": "lee@example.com"})
        await db.guardian_links.insert_one({"id": "gl-1", "guardian_user_id": "u-1", "status": "active"})
        with pytest.raises(RuntimeError):
            await al.anonymize_and_deactivate_user(_NoBarnWrites(db, record), user, performed_by=user)
        assert await db.users.find_one({"id": "u-1"}, {"_id": 0}) == user
        assert (await db.guardian_links.find_one({"id": "gl-1"}))["status"] == "active"
        await al.anonymize_and_deactivate_user(db, user, performed_by=user)
        assert (await db[record].find_one({"id": "b-1"}))["contact_email"] == ""
        assert (await db.users.find_one({"id": "u-1"}))["account_status"] == "deleted"
    run_db(check)


@pytest.mark.parametrize("address", [None, "", "  "])
def test_an_account_with_no_address_blanks_no_barn(address):
    async def check(db):
        user = {"id": "u-1", "email": address, "full_name": "Lee Leaver", "account_status": "active"}
        await db.users.insert_one(dict(user))
        await db.barns.insert_many([{"id": "b-1", "contact_email": "info@example.com"},
                                    {"id": "b-2", "contact_email": "  "}])
        await al.anonymize_and_deactivate_user(db, user, performed_by=user)
        assert [b["contact_email"] async for b in db.barns.find({}).sort("id", 1)] == ["info@example.com", "  "]
    run_db(check)


@pytest.mark.parametrize("scope", [{"barn_id": "b_far"}, {"barn_id": "b_far", "collection": "barns"},
                                   {"record_id": "b_far", "collection": "barns"}])
def test_a_hold_on_a_barn_that_gives_the_address_refuses_until_it_is_lifted(client, isolated_app_database, scope):
    db = isolated_app_database
    user, headers = _owner(client)
    _barn(db, "b_far", user["email"])
    hold = _place(db, **scope)
    r = _delete(client, headers)
    assert r.status_code == 409 and r.json()["detail"]["code"] == al.REASON_DELETION_UNAVAILABLE, r.text
    assert not _deleted(db, user) and _contact(db, "b_far") == user["email"]
    _lift(db, hold)
    assert _delete(client, headers).status_code == 200
    assert _contact(db, "b_far") == ""


def test_a_hold_on_a_barn_that_gives_another_address_does_not_refuse(client, isolated_app_database):
    db = isolated_app_database
    user, headers = _owner(client)
    _barn(db, "b_far", "info@example.com")
    _place(db, barn_id="b_far")
    assert _delete(client, headers).status_code == 200
    assert _deleted(db, user) and _contact(db, "b_far") == "info@example.com"


def test_the_preview_says_so():
    removed = next(s for s in al.DELETION_PREVIEW if s["kind"] == "removed")["items"]
    assert "Your email address where it is a barn's contact email: the barn's contact email is left blank." in removed
