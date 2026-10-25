"""FF-06-R006 life events and FF-06-R011 identity capabilities. A life fact
keeps event, observed-or-reported, asserted date and source apart; nothing is
inferred; a correction is a successor that keeps the original."""
from __future__ import annotations

import asyncio
import os
from unittest.mock import AsyncMock
from urllib.parse import urlparse
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from motor.motor_asyncio import AsyncIOMotorClient

from core import hlc_features
from core import horse_life_facts as life
from routes import horse_life_facts as life_routes


def _u(uid, role, barn):
    return {"id": uid, "role": role, "barn_id": barn, "email": f"{uid}@x.test", "full_name": uid.title()}


USERS = {u["id"]: u for u in (_u("olive", "horse_owner", "barn-a"), _u("mgr", "barn_manager", "barn-a"),
                              _u("groom", "groom", "barn-a"), _u("mgr-b", "barn_manager", "barn-b"),
                              _u("sam", "horse_owner", "barn-a"))}


def _run(callback, monkeypatch, *, features="lifecycle_facts"):
    url = os.getenv("HLC_TEST_MONGO_URL") or os.getenv("PAYER_TEST_MONGO_URL")
    if not url:
        pytest.skip("Set HLC_TEST_MONGO_URL to an isolated loopback replica set")
    parsed = urlparse(url)
    if parsed.hostname not in {"127.0.0.1", "localhost"} or parsed.username or "," in parsed.netloc:
        raise RuntimeError("Only isolated loopback Mongo is permitted")
    monkeypatch.setenv(hlc_features.ENV_VAR, features)
    monkeypatch.setattr("routes.horse_life_facts.audit.record", AsyncMock())

    async def main():
        client = AsyncIOMotorClient(url, serverSelectionTimeoutMS=2000)
        db = client["es_hlc_life_" + uuid4().hex]
        await db.users.insert_many([dict(u) for u in USERS.values()])
        # A 31-year-old horse nobody has seen in months, with an unpaid account.
        await db.horses.insert_one({"id": "h-1", "barn_id": "barn-a", "name": "Old Tom", "owner_id": "olive",
                                    "primary_owner_id": "olive", "age": 31, "status": "inactive"})
        await db.invoices.insert_one({"id": "inv-1", "horse_id": "h-1", "status": "overdue", "amount": 900})
        holder = {"user": USERS["olive"]}

        async def current():
            return dict(holder["user"])
        app = FastAPI()
        app.include_router(life_routes.build_router(db=db, get_current_user=current), prefix="/api")
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
                def as_user(uid):
                    holder["user"] = USERS[uid]
                    return c
                await callback(as_user, db)
        finally:
            await client.drop_database(db.name)
            client.close()

    asyncio.run(main())


def _fact(rid, event, date, source="reported", detail="Owner's statement", **extra):
    return {"request_id": rid, "event": event, "source": source, "asserted_date": date, "source_detail": detail, **extra}


def test_nothing_is_inferred_from_age_inactivity_or_debt(monkeypatch):
    async def check(as_user, db):
        state = (await as_user("olive").get("/api/horses/h-1/life-facts")).json()
        assert state["facts"] == [] and state["effective"]["life_status"] == "unknown"
        assert "Nothing is assumed" in state["effective"]["meaning"]
        horse = await db.horses.find_one({"id": "h-1"})
        assert "life_status" not in horse and horse["status"] == "inactive"
    _run(check, monkeypatch)


def test_facts_keep_event_source_and_asserted_date_apart(monkeypatch):
    async def check(as_user, db):
        url = "/api/horses/h-1/life-facts"
        assert (await as_user("groom").post(url, json=_fact("fact-0001", "retirement", "2024"))).status_code == 403
        assert (await as_user("mgr-b").post(url, json=_fact("fact-0002", "retirement", "2024"))).status_code == 404
        assert (await as_user("olive").post(url, json=_fact("fact-0003", "retirement", "2999"))).status_code == 422
        assert (await as_user("olive").post(url, json=_fact("fact-0004", "retirement", "2024-02-30"))).status_code == 422
        assert (await as_user("olive").post(url, json=_fact("fact-0005", "retirement", "2024", source="guess"))).status_code == 422
        assert (await as_user("olive").post(url, json=_fact("fact-0006", "retirement", "2024", detail=" "))).status_code == 422
        assert (await as_user("olive").post(url, json=_fact("fact-0007", "sold", "2024"))).status_code == 422
        born = await as_user("olive").post(url, json=_fact("fact-0010", "birth", "1995-04", detail="Breed registry"))
        assert born.status_code == 200, born.text
        retired = await as_user("mgr").post(url, json=_fact("fact-0011", "retirement", "2024", source="observed",
                                                            detail="Barn manager"))
        assert retired.status_code == 200
        body = retired.json()
        assert body["effective"]["life_status"] == "retired"
        assert [(f["event"], f["source"], f["asserted_date"]) for f in body["facts"]] == [
            ("birth", "reported", "1995-04"), ("retirement", "observed", "2024")]
        horse = await db.horses.find_one({"id": "h-1"})
        assert horse["life_status"] == "retired" and horse["status"] == "inactive"  # operational status untouched
        # A second birth, and an event before birth, are refused.
        assert (await as_user("olive").post(url, json=_fact("fact-0012", "birth", "1996"))).status_code == 409
        assert (await as_user("olive").post(url, json=_fact("fact-0013", "disappearance", "1990"))).status_code == 422
        # A late record of an earlier event does not override a later one.
        late = await as_user("olive").post(url, json=_fact("fact-0014", "return_to_work", "2020"))
        assert late.json()["effective"]["life_status"] == "retired"
        # The same request again is the same fact.
        again = await as_user("olive").post(url, json=_fact("fact-0014", "return_to_work", "2020"))
        assert again.status_code == 200 and len(again.json()["facts"]) == 3
        groom = (await as_user("groom").get(url)).json()
        assert groom["can_record"] is False and len(groom["facts"]) == 3
    _run(check, monkeypatch)


def test_death_is_terminal_and_corrections_keep_the_original(monkeypatch):
    async def check(as_user, db):
        url = "/api/horses/h-1/life-facts"
        died = await as_user("mgr").post(url, json=_fact("fact-0001", "death", "2026-10-01", source="observed",
                                                         detail="Barn manager; vet attended"))
        assert died.json()["effective"]["life_status"] == "deceased"
        assert (await as_user("olive").post(url, json=_fact("fact-0002", "retirement", "2026-10-02"))).status_code == 409
        earlier = await as_user("olive").post(url, json=_fact("fact-0003", "retirement", "2025"))
        assert earlier.status_code == 200 and earlier.json()["effective"]["life_status"] == "deceased"
        death_id = died.json()["facts"][0]["id"]
        assert (await as_user("olive").post(f"{url}/{death_id}/correct", json={
            "request_id": "corr-0001", "reason": " ", "asserted_date": "2026-09-30"})).status_code == 422
        fixed = await as_user("olive").post(f"{url}/{death_id}/correct", json={
            "request_id": "corr-0002", "reason": "Vet report gives 30 Sept", "asserted_date": "2026-09-30",
            "source_detail": "Vet report"})
        assert fixed.status_code == 200, fixed.text
        facts = {f["id"]: f for f in fixed.json()["facts"]}
        assert facts[death_id]["superseded_by"] and facts[death_id]["asserted_date"] == "2026-10-01"
        successor = facts[facts[death_id]["superseded_by"]]
        assert successor["supersedes"] == death_id and successor["asserted_date"] == "2026-09-30"
        assert successor["correction_reason"] == "Vet report gives 30 Sept"
        assert fixed.json()["effective"]["basis_fact_id"] == successor["id"]
        assert (await as_user("olive").post(f"{url}/{death_id}/correct", json={
            "request_id": "corr-0003", "reason": "Again", "asserted_date": "2026-09-29"})).status_code == 409
        # The death was recorded wrongly: correcting it to a disappearance makes the horse missing.
        missing = await as_user("mgr").post(f"{url}/{successor['id']}/correct", json={
            "request_id": "corr-0004", "reason": "Not found dead; the horse is missing", "event": "disappearance"})
        assert missing.json()["effective"]["life_status"] == "missing"
        reused = await as_user("mgr").post(url, json=_fact("corr-0004", "found", "2026-10-20"))
        assert reused.status_code == 409 and reused.json()["detail"]["code"] == "request_id_reused"
    _run(check, monkeypatch)


def test_two_births_at_once_record_one(monkeypatch):
    async def check(as_user, db):
        owner, manager = dict(USERS["olive"]), dict(USERS["mgr"])
        results = await asyncio.gather(
            life.record(db, owner, "h-1", request_id="birth-0001", event="birth", source="reported",
                        asserted_date="1995", source_detail="Registry"),
            life.record(db, manager, "h-1", request_id="birth-0002", event="birth", source="reported",
                        asserted_date="1996", source_detail="Old file"),
            return_exceptions=True)
        assert sum(not isinstance(r, BaseException) for r in results) == 1, results
        assert await db.horse_life_facts.count_documents({"event": "birth"}) == 1
    _run(check, monkeypatch)


def test_capability_table_is_truthful_per_viewer_and_mode(monkeypatch):
    async def check(as_user, db):
        assert (await as_user("mgr").get("/api/horses/h-1/life-facts")).status_code == 404
        table = {r["action"]: r for r in (await as_user("mgr").get("/api/horses/h-1/identity-capabilities")).json()["actions"]}
        assert table["identity_correction"]["available_to_you"] is True
        assert table["ownership_transfer"]["available_to_you"] is False
        assert table["life_events"]["available"] is False and table["life_events"]["reason"]
        assert table["ownership_recorded_by_management"]["available"] is True
        assert table["breeding_records"]["available"] is False and "no adopted design" in table["breeding_records"]["reason"]
        owner = {r["action"]: r for r in (await as_user("olive").get("/api/horses/h-1/identity-capabilities")).json()["actions"]}
        assert owner["ownership_transfer"]["available_to_you"] and not owner["identity_correction"]["available_to_you"]
        assert (await as_user("mgr-b").get("/api/horses/h-1/identity-capabilities")).status_code == 404
    _run(check, monkeypatch, features="")

    async def staged(as_user, db):
        table = {r["action"]: r for r in (await as_user("mgr").get("/api/horses/h-1/identity-capabilities")).json()["actions"]}
        assert table["ownership_recorded_by_management"]["available"] is False
        assert table["life_events"]["available_to_you"] is True
    _run(staged, monkeypatch, features="staged_transfers,lifecycle_facts")


def test_two_corrections_at_once_make_one_successor(monkeypatch):
    async def check(as_user, db):
        owner, manager = dict(USERS["olive"]), dict(USERS["mgr"])
        state = await life.record(db, owner, "h-1", request_id="fact-0001", event="retirement", source="reported",
                                  asserted_date="2024", source_detail="Owner")
        fact_id = state["facts"][0]["id"]
        results = await asyncio.gather(
            life.correct(db, owner, "h-1", fact_id, request_id="corr-0001", reason="Was 2023", asserted_date="2023"),
            life.correct(db, manager, "h-1", fact_id, request_id="corr-0002", reason="Was 2022", asserted_date="2022"),
            return_exceptions=True)
        assert sum(not isinstance(r, BaseException) for r in results) == 1, results
        assert await db.horse_life_facts.count_documents({"supersedes": fact_id}) == 1
    _run(check, monkeypatch)


def test_partial_dates_are_ranges(monkeypatch):
    async def check(as_user, db):
        url = "/api/horses/h-1/life-facts"
        assert (await as_user("olive").post(url, json=_fact("fact-0001", "birth", "1995"))).status_code == 200
        # Same year as a year-only birth is not "before" it.
        assert (await as_user("olive").post(url, json=_fact("fact-0002", "retirement", "1995-06-01"))).status_code == 200
        later = await as_user("olive").post(url, json=_fact("fact-0003", "return_to_work", "1995-09"))
        assert later.json()["effective"]["life_status"] == "alive"
        year_only = await as_user("olive").post(url, json=_fact("fact-0004", "disappearance", "1996"))
        assert year_only.json()["effective"]["life_status"] == "missing"
    _run(check, monkeypatch)


def test_a_death_cannot_be_dated_before_standing_events(monkeypatch):
    async def check(as_user, db):
        url = "/api/horses/h-1/life-facts"
        assert (await as_user("olive").post(url, json=_fact("fact-0001", "retirement", "2024"))).status_code == 200
        early = await as_user("olive").post(url, json=_fact("fact-0002", "death", "2020"))
        assert early.status_code == 409 and "after that date" in early.text
        same_year = await as_user("olive").post(url, json=_fact("fact-0003", "death", "2024-12"))
        assert same_year.status_code == 200 and same_year.json()["effective"]["life_status"] == "deceased"
    _run(check, monkeypatch)


def test_a_removed_custodian_cannot_read_or_record(monkeypatch):
    async def check(as_user, db):
        await db.horses.update_one({"id": "h-1"}, {"$set": {"removed_custodian_user_ids": ["mgr"]}})
        assert (await as_user("mgr").get("/api/horses/h-1/life-facts")).status_code == 404
        assert (await as_user("mgr").post("/api/horses/h-1/life-facts", json=_fact("fact-0001", "death", "2026"))
                ).status_code == 404
        assert (await as_user("mgr").get("/api/horses/h-1/identity-capabilities")).status_code == 404
    _run(check, monkeypatch)


def test_concurrent_births_conflict_even_when_status_does_not_change(monkeypatch):
    async def check(as_user, db):
        owner, manager = dict(USERS["olive"]), dict(USERS["mgr"])
        await life.record(db, owner, "h-1", request_id="fact-0001", event="retirement", source="reported",
                          asserted_date="2024", source_detail="Owner")
        original = life._facts

        async def slow(db_, horse_id, session=None):  # both transactions read before either writes
            rows = await original(db_, horse_id, session)
            if session is not None:
                await asyncio.sleep(0.3)
            return rows
        monkeypatch.setattr(life, "_facts", slow)
        results = await asyncio.gather(
            life.record(db, owner, "h-1", request_id="birth-0001", event="birth", source="reported",
                        asserted_date="1995", source_detail="Registry"),
            life.record(db, manager, "h-1", request_id="birth-0002", event="birth", source="reported",
                        asserted_date="1996", source_detail="Old file"),
            return_exceptions=True)
        assert sum(not isinstance(r, BaseException) for r in results) == 1, results
        assert await db.horse_life_facts.count_documents({"event": "birth"}) == 1
    _run(check, monkeypatch)


def test_a_repeated_correction_replays_and_a_note_can_be_cleared(monkeypatch):
    async def check(as_user, db):
        owner = dict(USERS["olive"])
        state = await life.record(db, owner, "h-1", request_id="fact-0001", event="retirement", source="reported",
                                  asserted_date="2024", source_detail="Owner", note="Lame")
        fact_id = state["facts"][0]["id"]
        results = await asyncio.gather(*[life.correct(db, owner, "h-1", fact_id, request_id="corr-0001",
                                                      reason="No note", note="") for _ in range(2)],
                                       return_exceptions=True)
        assert not [r for r in results if isinstance(r, BaseException)], results
        successor = [f for f in results[0]["facts"] if f["supersedes"] == fact_id]
        assert len(successor) == 1 and successor[0]["note"] is None
    _run(check, monkeypatch)
