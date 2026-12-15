"""Deleting an account blanks its address wherever it is a barn's contact email (core/account_lifecycle.py).

Creating a barn fills ``barns.contact_email`` from the person who creates it, and nothing else took it out again. Sent
as the screen sends it (POST /api/account/delete) over the real app and a real MongoDB.
"""
import httpx
import pytest

import test_onboarding_recovery_commands as setup
from core import account_lifecycle as al
from core import retention
from routes import account as account_routes
from test_account_deletion_billing import _delete, _deleted, _owner, _plan, stripe  # noqa: F401  (a fixture)
from test_care_editor_recovery import run_db
from test_legal_hold_blocks_deletion import _barn as _staffed_barn
from test_legal_hold_blocks_deletion import SUPPORT, _lift, _place

MEMBER = "member_21f@example.test"      # _staffed_barn's member, whom its manager may delete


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
              "b_two": f"{email}, office@example.com", "b_shared": "info@example.com", "b_none": "", "b_null": None,
              "b_number": 5, "b_object": {"email": email}}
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


def test_a_plan_already_cancelled_is_said_when_the_address_could_not_be_blanked(
        client, isolated_app_database, stripe, monkeypatch):     # noqa: F811
    db = isolated_app_database
    user, headers = _owner(client)
    _plan(db, stripe, user)
    _barn(db, "b_far", user["email"])
    real, tries = al.anonymize_and_deactivate_user, []

    async def first_write_fails(db_, *args, **kwargs):
        tries.append(1)
        return await real(_NoBarnWrites(db_, "barns") if len(tries) == 1 else db_, *args, **kwargs)
    monkeypatch.setattr(account_routes, "anonymize_and_deactivate_user", first_write_fails)
    r = _delete(client, headers)
    assert r.status_code == 409 and r.json()["detail"] == {
        "code": account_routes.REASON_DELETION_INCOMPLETE, "message": account_routes.DELETION_INCOMPLETE_MESSAGE,
        "plans_cancelled": 1}
    assert db.users.find_one({"id": user["id"]})["email"] == user["email"]
    assert not _deleted(db, user) and _contact(db, "b_far") == user["email"]
    assert _delete(client, headers).status_code == 200
    assert _deleted(db, user) and _contact(db, "b_far") == "" and len(stripe.cancels) == 1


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
                                   {"record_id": "b_far", "collection": "barns"}, {"user_id": "u_creator"}])
def test_a_hold_on_a_barn_that_gives_the_address_refuses_until_it_is_lifted(client, isolated_app_database, scope):
    db = isolated_app_database
    user, headers = _owner(client)
    address = user["email"].upper()         # the hold is looked for as the address is blanked
    _barn(db, "b_far", address)
    db.barns.update_one({"id": "b_far"}, {"$set": {"created_by": "u_creator"}})
    hold = _place(db, **scope)
    check = client.get("/api/account/deletion-check", headers=headers).json()
    assert (check["decision"], check["reason_code"]) == ("block", al.REASON_DELETION_UNAVAILABLE)
    r = _delete(client, headers)
    assert r.status_code == 409 and r.json()["detail"]["code"] == al.REASON_DELETION_UNAVAILABLE, r.text
    assert not _deleted(db, user) and _contact(db, "b_far") == address
    _lift(db, hold)
    assert _delete(client, headers).status_code == 200
    assert _contact(db, "b_far") == ""


def test_a_hold_that_does_not_cover_the_barn_giving_the_address_does_not_refuse(client, isolated_app_database):
    db = isolated_app_database
    user, headers = _owner(client)
    _barn(db, "b_far", user["email"])
    _barn(db, "b_other", "info@example.com")
    _place(db, barn_id="b_other")
    _place(db, barn_id="b_far", user_id="someone_else")      # a hold naming a person covers that person's rows only
    assert _delete(client, headers).status_code == 200
    assert _deleted(db, user) and (_contact(db, "b_far"), _contact(db, "b_other")) == ("", "info@example.com")


def test_the_deletions_own_hold_read_comes_before_the_address_is_blanked():
    """The routes read the holds first, so this is a hold placed between their read and the deletion's own."""
    async def check(db):
        user = {"id": "u-1", "email": "lee@example.com", "full_name": "Lee Leaver", "account_status": "active"}
        await db.users.insert_one(dict(user))
        await db.barns.insert_one({"id": "b-1", "contact_email": "lee@example.com"})
        await retention.place_legal_hold(db, reference="Notice synthetic", reason="Synthetic reason",
                                         scope={"barn_id": "b-1"}, placed_by=SUPPORT)
        with pytest.raises(al.AccountDeletionHeld):
            await al.anonymize_and_deactivate_user(db, user, performed_by=user)
        assert (await db.barns.find_one({"id": "b-1"}))["contact_email"] == "lee@example.com"
        assert await db.users.find_one({"id": "u-1"}, {"_id": 0}) == user
    run_db(check)


@pytest.mark.parametrize("record", ["barns", "barn"])
def test_the_barns_route_follows_the_hold_and_never_names_the_other_barn(client, isolated_app_database, record):
    """The barn's manager reads the answer, and the person is the contact of a barn that is not theirs."""
    db = isolated_app_database
    headers = _staffed_barn(db)
    _barn(db, "b_far", MEMBER, record)
    _barn(db, "b_other", "info@example.com", record)
    hold, _ = _place(db, barn_id="b_far"), _place(db, barn_id="b_other")
    refused = client.post("/api/account/member_21f/delete", headers=headers, json={"confirm": True})
    assert refused.status_code == 409 and _contact(db, "b_far", record) == MEMBER
    assert refused.json()["detail"] == {"code": al.REASON_DELETION_UNAVAILABLE,
                                        "message": account_routes.HELD_OTHER_MESSAGE}
    _lift(db, hold)
    done = client.post("/api/account/member_21f/delete", headers=headers, json={"confirm": True})
    assert done.status_code == 200 and _contact(db, "b_far", record) == ""
    log = client.get("/api/audit-logs", headers=headers, params={"limit": 200})
    assert log.status_code == 200
    audited = list(db.audit_log.find({"action": "account.deletion_completed"}, {"_id": 0}))
    assert audited
    for said in (done.text, log.text, str(audited)):
        assert "b_far" not in said
    assert set(done.json()) == {"ok", "deleted_at", "user_id", "performed_by_user_id", "reason",
                                "subscription_rows_marked", "store_subscription_rows",
                                "revenuecat_customer_deletion_required"}     # nothing says how many barns, either
    assert set(audited[0]["metadata"]) == {"initiated_by", "reason"}


def test_a_setup_form_opened_before_the_deletion_cannot_put_the_address_back(monkeypatch):
    """The form sends the whole profile, and a draft keeps the version it was started from."""
    async def no_audit(**kwargs):
        return None
    monkeypatch.setattr("core.audit.record", no_audit)

    async def check(db):
        manager = setup.actor()
        lee = {"id": "u-1", "email": "lee@example.com", "full_name": "Lee Leaver", "account_status": "active"}
        await db.users.insert_one(dict(lee))
        await db.barns.insert_one({"id": manager["barn_id"], "profile_in_barns": True, "name": "Before",
                                   "contact_email": "lee@example.com"})
        transport = httpx.ASGITransport(app=setup.setup_app(db, manager))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            async def opened():
                source = (await http.get("/onboarding/sources/barn")).json()
                return {"name": "After", "contact_email": source["data"]["contact_email"]}, source["source_version"]

            async def save(form, base, request_id):
                return await http.post("/onboarding/commands/barn", json=setup.body(form, request_id, base))
            form, base = await opened()
            assert form["contact_email"] == "lee@example.com"
            await al.anonymize_and_deactivate_user(db, lee, performed_by=lee)
            assert (await save(form, base, "before-deletion")).status_code == 409
            assert (await db.barns.find_one({}))["contact_email"] == ""
            assert (await save(*await opened(), "after-deletion")).status_code == 200
            barn = await db.barns.find_one({})
            assert (barn["name"], barn["contact_email"]) == ("After", "")
    run_db(check)


def test_the_preview_says_so():
    removed = next(s for s in al.DELETION_PREVIEW if s["kind"] == "removed")["items"]
    assert removed[1] == ("Your email address wherever a barn lists it as its contact email. That barn's contact email "
                          "is left blank.")
