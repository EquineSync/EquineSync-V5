"""FF-05-R003: a CSV import states what it will do before it does it, and commits the way the add form does.

- The preview carries a dry run: destination (barn and record type), which uploaded column fills which field,
  which columns are ignored and which template fields are absent, who may commit, side effects, and the
  rollback constraint (no bulk undo; receipts reconcile uncertain rows).
- The preview asks the commit's authority, since it reads the barn's records to review the rows.
- A horse's owner is an owner record or a member of this barn, as on the add-horse form; a named owner that is
  not found is an error instead of being dropped.

Real routes, isolated Mongo; the authenticated dependency is synthetic.
"""
import httpx
import pytest

from core import audit
from test_onboarding_recovery_commands import actor, body, run_db, setup_app


@pytest.fixture(autouse=True)
def local_audit_only(monkeypatch):
    async def noop(**kwargs):
        return None
    monkeypatch.setattr(audit, "record", noop)


def _client(db, user):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=setup_app(db, user)), base_url="http://test")


async def _preview(client, kind, text):
    return await client.post("/onboarding/csv-preview", json={"kind": kind, "csv_text": text})


@pytest.mark.requires_mongo
def test_preview_states_destination_mapping_authority_effects_and_constraints(_require_mongo):
    async def check(db):
        user = actor()
        await db.barns.insert_one({"id": user["barn_id"], "name": "Synthetic Setup Barn"})
        async with _client(db, user) as client:
            response = await _preview(client, "horses", "name,owner_name,shoe_size\nR003 Aster,,9")
            assert response.status_code == 200, response.text
            dry = response.json()["dry_run"]
            assert dry["destination"] == {"barn_id": "setup-barn", "barn_name": "Synthetic Setup Barn",
                                          "kind": "horses", "record_type": "Horse profiles"}
            assert dry["mapping"] == [{"column": "name", "field": "name"}, {"column": "owner_name", "field": "owner"},
                                      {"column": "shoe_size", "field": None}]
            assert dry["ignored_columns"] == ["shoe_size"]
            assert "breed" in dry["absent_fields"] and "name" not in dry["absent_fields"]
            assert "owner" not in dry["absent_fields"]
            assert dry["permission"] == {"who_may_commit": "Barn management or a trainer.", "actor_may_commit": True}
            assert any("owner record or a member of this barn" in e for e in dry["side_effects"])
            assert dry["constraints"]["undo"] is False and dry["constraints"]["reconciliation"] == "receipt"
            assert "no bulk undo" in dry["constraints"]["statement"]
            staff = (await _preview(client, "staff", "email,role\nr003-invitee@example.com,groom")).json()["dry_run"]
            assert any("No mail is sent" in e for e in staff["side_effects"])
    run_db(check)


@pytest.mark.requires_mongo
def test_preview_asks_the_commits_authority(_require_mongo):
    async def check(db):
        groom = {**actor(), "id": "r003-groom", "role": "groom"}
        async with _client(db, groom) as client:
            assert (await _preview(client, "horses", "name\nR003 Aster")).status_code == 403
        owner = {**actor(), "id": "r003-owner", "role": "horse_owner"}
        async with _client(db, owner) as client:
            assert (await _preview(client, "medications",
                                   "horse,name,dosage,frequency\nR003 Aster,Bute,1 g,daily")).status_code == 403
    run_db(check)


@pytest.mark.requires_mongo
def test_horse_owner_is_an_owner_record_or_member_and_an_unknown_owner_is_an_error(_require_mongo):
    async def check(db):
        user = actor()
        await db.owners.insert_one({"id": "r003-owner-record", "barn_id": user["barn_id"], "full_name": "Rhea Record"})
        await db.users.insert_one({"id": "r003-member", "barn_id": user["barn_id"], "role": "horse_owner",
                                   "full_name": "Mo Member", "email": "r003-member@example.com"})
        await db.users.insert_one({"id": "r003-elsewhere", "barn_id": "other-barn", "role": "horse_owner",
                                   "full_name": "Elsie Elsewhere", "email": "r003-elsewhere@example.com"})
        text = ("name,owner\nR003 One,Rhea Record\nR003 Two,r003-member@example.com\nR003 Three,Nobody Here\n"
                "R003 Four,\nR003 Five,Elsie Elsewhere")
        async with _client(db, user) as client:
            response = await _preview(client, "horses", text)
            assert response.status_code == 200, response.text
            plan = response.json()
            assert [r["status"] for r in plan["row_reviews"]] == ["ready", "ready", "error", "ready", "error"]
            assert "not found in this barn" in plan["row_reviews"][2]["messages"][0]
            assert "No owner named" in plan["row_reviews"][3]["messages"][0]
            data = {"kind": "horses", "rows": plan["rows"], "reviewed": True, "selected_indexes": [0, 1, 3]}
            committed = await client.post("/onboarding/commands/csv-horses",
                                          json=body(data, "r003-horses-0001", plan["source_version"]))
            assert committed.status_code == 200, committed.text
            assert committed.json()["result"]["created"] == 3
        owners = {h["name"]: h.get("owner_id") async for h in db.horses.find({"barn_id": user["barn_id"]})}
        assert owners == {"R003 One": "r003-owner-record", "R003 Two": "r003-member", "R003 Four": None}
    run_db(check)
