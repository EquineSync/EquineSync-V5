"""Providers 5a through the editor command the access panel uses (access_ledger / extend), on the recovery harness:
a mistake is refused before the receipt is claimed, never held pending; access whose end has passed is never revived;
and the saved notice plan has its repair route, as create and revoke do. Real Mongo."""
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from core.recovery_care_editors import SOURCE_VERSION
from test_access_editor_recovery import _reviewed, access_app, access_seed
from test_care_editor_recovery import quiet_audit, run_db  # noqa: F401

ADAPTER = "care_editor_access_ledger"
OWNER = {"id": "owner", "barn_id": "barn", "role": "horse_owner"}
END = (datetime.now(timezone.utc) + timedelta(days=10)).replace(microsecond=0)
LATER = (datetime.now(timezone.utc) + timedelta(days=40)).replace(microsecond=0)


@pytest.fixture(autouse=True)
def on(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "grant_extension")


async def _run(client, action, data, request_id):
    source = (await client.get(f"/editor-sources/{ADAPTER}", params={"subject_id": "horse"})).json()["source_version"]
    body = {"request_id": request_id, "context": {"subject_id": "horse", "record_id": None, "source_version": SOURCE_VERSION},
            "base_version": source, "data": await _reviewed(client, "", "access_ledger", action, "horse", data)}
    return await client.post(f"/editor-commands/{ADAPTER}/{action}", json=body)


async def _grant(db, client):
    made = await _run(client, "create", {"category": "provider", "user_id": "vet", "redactions": [], "ends_at": END.isoformat()},
                      "create-to-extend")
    assert made.status_code == 200, made.text
    return made.json()["result"]["id"]


@pytest.mark.requires_mongo
def test_an_extension_through_the_editor_completes_and_has_its_notice_repair(_require_mongo):
    async def check(db):
        await access_seed(db)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=access_app(db, OWNER)), base_url="http://test") as client:
            grant_id = await _grant(db, client)
            done = await _run(client, "extend", {"grant_id": grant_id, "ends_at": LATER.isoformat(), "confirmed": True}, "extend-1")
            assert done.status_code == 200, done.text
            stored = await db.horse_access_grants.find_one({"id": grant_id})
            assert datetime.fromisoformat(stored["ends_at"]) == LATER and stored["history"][-1]["event"] == "extended"
            assert await db.notifications.count_documents({"user_id": "vet", "event_type": "ledger_grant.extended"}) == 1
            repair = await client.get(f"/editor-commands/{ADAPTER}/extend/extend-1/local-notices")
            assert repair.status_code == 200, repair.text   # the route exists for extend, as for create and revoke
    run_db(check)


@pytest.mark.requires_mongo
@pytest.mark.parametrize("case", ["not_later", "ended", "unconfirmed"])
def test_a_mistake_is_refused_before_the_claim_never_held_pending(_require_mongo, case):
    async def check(db):
        await access_seed(db)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=access_app(db, OWNER)), base_url="http://test") as client:
            grant_id = await _grant(db, client)
            if case == "ended":   # stored active, its end passed: no expiry pass rewrites ledger grants
                await db.horse_access_grants.update_one({"id": grant_id}, {"$set": {
                    "ends_at": (datetime.now(timezone.utc) - timedelta(days=1)).replace(microsecond=0).isoformat()}})
            value = (END - timedelta(days=1)).isoformat() if case == "not_later" else LATER.isoformat()
            refused = await _run(client, "extend", {"grant_id": grant_id, "ends_at": value, "confirmed": case != "unconfirmed"},
                                 f"extend-{case}")
            assert refused.status_code == (409 if case == "ended" else 422), refused.text
            assert await db.registered_editor_command_receipts.count_documents({"request_id": f"extend-{case}"}) == 0
            stored = await db.horse_access_grants.find_one({"id": grant_id})
            assert stored["history"][-1]["event"] != "extended"
    run_db(check)


def test_the_panel_offers_notice_repair_for_an_extension():
    hook = (Path(__file__).resolve().parents[2] / "frontend" / "src" / "hooks" / "useCareEditor.js").read_text()
    line = next(l for l in hook.splitlines() if "const eligibleNotices" in l)
    assert '"extend"' in line
