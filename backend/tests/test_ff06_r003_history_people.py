"""FF-06-R003 (Q6, Q7, ruled 24 Dec): the horse's Activity & History says who did each thing and who recorded it.

- Staff read both; the owner side (an owner in their own right) reads both while historical attribution is on; a
  lessee reads neither. The owner side reads a name, never an identity entry's account.
- An accepted member report reads the member as the one who did it and the reviewer as the one who recorded it; a
  superseded report credits nobody else. A deleted account reads "Deleted User"; the system names nobody.
- A message notice about the horse, written by its own writer, is not on the staff list at all: its writer keeps it
  under its own tenant (core/message_notices.TENANT), and the staff read lists the task engine's.
In-process, on the real app and its database."""
from __future__ import annotations

import asyncio
import os

from core import hlc_features
from core.account_lifecycle import DELETED_NAME
from core.auth import create_token

BARN = "barn_r003p"
OWNER, ADMIN, MEMBER, LESSEE = "r003p_owner", "r003p_admin", "r003p_member", "r003p_lessee"
NAMES = {OWNER: "Olive Owner", ADMIN: "Ada Admin", MEMBER: "Max Member", LESSEE: "Lee Lessee"}
URL = "/api/horses/h_star/timeline"


def _headers(user_id: str, role: str):
    return {"Authorization": f"Bearer {create_token(user_id, role, BARN)}"}


def _seed(db):
    db.barns.insert_one({"id": BARN, "name": "R003 People Barn", "status": "active", "timezone": "America/Denver"})
    for uid, role in ((OWNER, "horse_owner"), (ADMIN, "admin"), (MEMBER, "groom"), (LESSEE, "rider")):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": NAMES[uid], "role": role,
                             "barn_id": BARN, "email_verified": True, "account_status": "active",
                             "role_status": "active", "minor_status": "adult"})
    db.horses.insert_one({"id": "h_star", "barn_id": BARN, "name": "Star", "status": "active", "owner_id": OWNER,
                          "primary_owner_id": OWNER})


def _task_event(db, event_id, occurred_at, *, actor=ADMIN, completion=None, event_type="task.completed"):
    snap = {"title": "AM feed", "outcome": "done", **({"completion_id": completion} if completion else {})}
    db.task_events.insert_one({"id": event_id, "tenant_id": "default", "barn_id": BARN, "event_type": event_type,
                               "category": "feed", "subject_horse_ids": ["h_star"], "occurred_at": occurred_at,
                               "actor_user_id": actor, "payload_snapshot": snap})


def _report(db, completion, member=MEMBER, **extra):
    db.community_help_reports.insert_one({"id": f"rep-{completion}-{member}", "barn_id": BARN, "completion_id": completion,
                                          "status": "approved", "reported_by_user_id": member, **extra})


def _passport(db):
    db.horse_lifecycle_events.insert_one({"id": "e-passport", "horse_id": "h_star", "barn_id": BARN,
                                          "event_type": "horse.passport_recorded", "payload": {"passport_number": "P-9"},
                                          "actor_user_id": ADMIN, "created_at": "2026-10-21T15:00:00+00:00"})


def _message_notice(monkeypatch):
    """A message about the horse, its notice written by core/message_notices.emit (delivery itself stubbed)."""
    import motor.motor_asyncio
    import notifications
    from core import message_notices

    async def no_dispatch(*_args, **_kwargs):
        return None
    monkeypatch.setattr(notifications, "dispatch_now", no_dispatch)

    async def write():
        mongo = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            message = {"id": "m-r003p", "barn_id": BARN, "horse_id": "h_star", "from_user_id": OWNER,
                       "subject": "About Star", "created_at": "2026-10-26T15:00:00+00:00"}
            return await message_notices.emit(mongo[os.environ["DB_NAME"]], message, {"full_name": NAMES[OWNER]},
                                              audience=[ADMIN])
        finally:
            mongo.close()
    return asyncio.run(write())


def _by_id(response):
    assert response.status_code == 200, response.text
    return {e["id"]: e for e in response.json()["items"]}


def test_staff_read_who_did_each_thing_and_who_recorded_it(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    _passport(db)
    _task_event(db, "fed", "2026-10-23T15:00:00+00:00")
    _task_event(db, "reported", "2026-10-24T15:00:00+00:00", completion="c-rep")
    _report(db, "c-rep")
    _task_event(db, "system", "2026-10-25T15:00:00+00:00", actor=None, event_type="task.created")
    notice = _message_notice(monkeypatch)
    assert db.task_events.count_documents({"id": notice, "subject_horse_ids": "h_star"}) == 1   # it was written
    items = _by_id(client.get(URL, headers=_headers(ADMIN, "admin")))
    assert items["fed"].get("people") == {"by": "Ada Admin"}
    assert items["reported"].get("people") == {"done_by": "Max Member", "recorded_by": "Ada Admin"}
    assert items["identity-e-passport"].get("people") == {"by": "Ada Admin"}
    assert "people" not in items["system"]
    assert notice not in items   # never on the staff list, so nobody on it is looked up or named
    assert items["fed"]["actor_user_id"] == ADMIN   # staff keep the account, as before


def test_a_superseded_or_doubled_report_credits_nobody_else(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _task_event(db, "superseded", "2026-10-23T15:00:00+00:00", completion="c-old")
    _report(db, "c-old", superseded_by_staff_completion=True)
    _task_event(db, "doubled", "2026-10-24T15:00:00+00:00", completion="c-two")
    _report(db, "c-two")
    _report(db, "c-two", member=OWNER)
    _task_event(db, "voided", "2026-10-25T15:00:00+00:00", completion="c-void", event_type="task.voided")
    _report(db, "c-void")
    items = _by_id(client.get(URL, headers=_headers(ADMIN, "admin")))
    assert items["superseded"]["people"] == items["doubled"]["people"] == items["voided"]["people"] == {"by": "Ada Admin"}


def test_a_deleted_account_reads_deleted_user(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _task_event(db, "reported", "2026-10-24T15:00:00+00:00", completion="c-rep")
    _report(db, "c-rep")
    db.users.update_one({"id": MEMBER}, {"$set": {"account_status": "deleted"}})   # before its name is scrubbed
    items = _by_id(client.get(URL, headers=_headers(ADMIN, "admin")))
    assert items["reported"]["people"] == {"done_by": DELETED_NAME, "recorded_by": "Ada Admin"}
    assert "Max Member" not in str(items)


def test_the_owner_side_reads_names_while_attribution_is_on_and_never_an_identity_account(
        client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    _passport(db)
    _task_event(db, "fed", "2026-10-23T15:00:00+00:00")
    monkeypatch.setenv(hlc_features.ENV_VAR, hlc_features.HISTORICAL_ATTRIBUTION)
    items = _by_id(client.get(URL, headers=_headers(OWNER, "horse_owner")))
    assert items["fed"].get("people") == {"by": "Ada Admin"}
    assert items["identity-e-passport"].get("people") == {"by": "Ada Admin"}
    assert "actor_user_id" not in items["identity-e-passport"]
    assert items["identity-e-passport"]["payload_snapshot"] == {"title": "Passport recorded"}

    monkeypatch.setenv(hlc_features.ENV_VAR, "")
    items = _by_id(client.get(URL, headers=_headers(OWNER, "horse_owner")))
    assert "people" not in items["fed"] and "people" not in items["identity-e-passport"]
    assert "actor_user_id" not in items["identity-e-passport"]   # the shape owners read before


def test_a_lessee_reads_no_names(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    _task_event(db, "fed", "2026-10-23T15:00:00+00:00")
    db.horses.update_one({"id": "h_star"}, {"$set": {"lessee_user_ids": [LESSEE]}})
    db.horse_access_grants.insert_one({"id": "g1", "horse_id": "h_star", "barn_id": BARN, "grant_type": "lessee",
                                       "grantee_user_id": LESSEE, "status": "active"})
    monkeypatch.setenv(hlc_features.ENV_VAR, hlc_features.HISTORICAL_ATTRIBUTION)
    items = _by_id(client.get(URL, headers=_headers(LESSEE, "rider")))
    assert list(items) == ["fed"]   # the lease was read: the work is there
    assert "people" not in items["fed"] and "Ada Admin" not in str(items)


def test_a_life_fact_names_who_recorded_it_for_the_owner_side(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    db.horse_life_facts.insert_one({"id": "f-birth", "horse_id": "h_star", "barn_id": BARN, "event": "birth",
                                    "asserted_date": "2015-04-02", "recorded_at": "2026-10-01T15:00:00+00:00",
                                    "recorded_by_user_id": OWNER})
    monkeypatch.setenv(hlc_features.ENV_VAR, f"{hlc_features.HISTORICAL_ATTRIBUTION},lifecycle_facts")
    items = _by_id(client.get(URL, headers=_headers(OWNER, "horse_owner")))
    assert items["identity-f-birth"].get("people") == {"by": "Olive Owner"}
    assert "actor_user_id" not in items["identity-f-birth"]
