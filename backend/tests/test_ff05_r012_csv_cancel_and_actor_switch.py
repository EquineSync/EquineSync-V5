"""FF-05-R012: cancelling the rest of a CSV import, and another person never seeing a private intake.

- Cancel: a finished batch's untouched rows become "cancelled" (never started, never retried); rows already saved
  keep their receipts; the batch takes no further retry (preview or commit); repeating the cancel changes nothing;
  another author cannot see or cancel it.
- Actor switch across source formats: a CSV batch, and an AI intake with an image source, a PDF source and a
  generated proposal from pasted text, are each invisible to another member of the same barn.

Real routes and isolated Mongo; the authenticated dependency is synthetic."""
import asyncio

import httpx
import pytest

from core import audit
from core import csv_import_receipts as receipts
from test_csv_selective_review import preview, selected_request
from test_onboarding_recovery_commands import actor, run_db, setup_app

TWO_READY = "name,barn_name,breed\nR012 Aster,Aster,Quarter Horse\nR012 Birch,Birch,Arabian\nR012 Cedar,Cedar,Morgan"


@pytest.fixture(autouse=True)
def local_audit_only(monkeypatch):
    async def noop(**kwargs):
        return None
    monkeypatch.setattr(audit, "record", noop)


async def _commit_first_only(client):
    plan = await preview(client, TWO_READY)
    assert [r["status"] for r in plan["row_reviews"]] == ["ready", "ready", "ready"]
    response = await client.post("/onboarding/commands/csv-horses", json=selected_request(plan, [0], "r012-commit-0001"))
    assert response.status_code == 200, response.text
    return response.json()["result"]


@pytest.mark.requires_mongo
def test_cancel_stops_the_untouched_rows_keeps_saved_ones_and_ends_retries(_require_mongo):
    async def check(db):
        user = actor()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=setup_app(db, user)), base_url="http://test") as client:
            result = await _commit_first_only(client)
            assert (result["created"], result["not_started"]) == (1, 2)
            batch = result["batch_id"]
            done = await client.post(f"/onboarding/csv-results/horses/{batch}/cancel")
            assert done.status_code == 200, done.text
            body = done.json()
            assert (body["created"], body["not_started"], body["cancelled"]) == (1, 0, 2)
            assert body["cancelled_at"] and body["complete"] is True
            assert [r["state"] for r in body["rows"]] == ["created", "cancelled", "cancelled"]
            assert await db.horses.count_documents({"name": "R012 Aster"}) == 1
            assert await db.horses.count_documents({"name": {"$in": ["R012 Birch", "R012 Cedar"]}}) == 0
            again = await client.post(f"/onboarding/csv-results/horses/{batch}/cancel")
            assert again.status_code == 200 and again.json()["rows"] == body["rows"]
            # No retry from a cancelled import: neither its preview nor its commit.
            retry = await client.post("/onboarding/csv-preview", json={"kind": "horses", "csv_text": TWO_READY,
                                                                      "retry_batch_id": batch})
            assert retry.status_code == 409
            # Another author in the same barn neither sees nor cancels it.
            user["id"] = "someone-else"
            assert (await client.get(f"/onboarding/csv-results/horses/{batch}")).status_code == 404
            assert (await client.post(f"/onboarding/csv-results/horses/{batch}/cancel")).status_code == 404
    run_db(check)


@pytest.mark.requires_mongo
def test_an_unknown_batch_cannot_be_cancelled(_require_mongo):
    async def check(db):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=setup_app(db, actor())), base_url="http://test") as client:
            assert (await client.post("/onboarding/csv-results/horses/no-such-batch/cancel")).status_code == 404
    run_db(check)


def test_another_member_sees_no_private_intake_in_any_format():
    """Image and PDF sources and a proposal generated from pasted text, in one AI intake: hidden from another manager
    of the same barn (list, read, create receipt), as the author's CSV batch is (above)."""
    from test_ai_workflow_coordinator import Harness

    async def run():
        async with Harness() as h:
            r = await h.http.post("/api/ai/workflows", json={
                "request_id": "r012_create_1", "title": "Synthetic intake",
                "sources": [{"client_id": "img", "label": "Tack room photo", "source_type": "photo_inventory"},
                            {"client_id": "pdf", "label": "Feed invoice", "source_type": "invoice"}]})
            assert r.status_code == 201, r.text
            h.w = r.json()["workflow"]
            await h.generate(0)   # a proposal from pasted text
            await h.refresh()
            assert len(h.w["sources"]) == 2 and h.w["units"]
            await h.db.users.insert_one({"id": "other", "barn_id": "barn-a", "role": "barn_manager",
                                         "email_verified": True})
            h.actor = {**h.user, "id": "other"}
            listed = await h.http.get("/api/ai/workflows")
            assert listed.status_code == 200 and listed.json()["workflows"] == []
            assert (await h.http.get("/api/ai/workflows/" + h.w["id"])).status_code == 404
            assert (await h.http.get("/api/ai/workflows/create-requests/r012_create_1")).status_code == 404
            h.actor = dict(h.user)
            assert (await h.http.get("/api/ai/workflows/" + h.w["id"])).status_code == 200

    asyncio.run(run())


WITH_ERROR = "name,barn_name,breed\nR012 Dahlia,Dahlia,Quarter Horse\n,Missing,Arabian\nR012 Elm,Elm,Morgan"


@pytest.mark.requires_mongo
def test_no_retry_of_a_cancelled_import_through_any_path_and_no_request_left_held(_require_mongo):
    async def check(db):
        user = actor()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=setup_app(db, user)), base_url="http://test") as client:
            plan = await preview(client, WITH_ERROR)
            assert [r["status"] for r in plan["row_reviews"]] == ["ready", "error", "ready"]
            first = await client.post("/onboarding/commands/csv-horses", json=selected_request(plan, [0], "r012-err-0001"))
            assert first.status_code == 200, first.text
            batch = first.json()["result"]["batch_id"]
            assert (await client.post(f"/onboarding/csv-results/horses/{batch}/cancel")).status_code == 200
            # The invalid row keeps its state and receipt, but no retry may claim it.
            row = await db[receipts.ROWS].find_one({"batch_id": batch, "index": 1})
            assert row["state"] == "error" and row["retry_claim"] == "batch_cancelled"
            # A retry through the command path is refused before it claims a receipt: the corrected row is ready,
            # so only the cancel can refuse it.
            fixed = {**plan["rows"][1], "name": "R012 Fern"}
            retry = {"kind": "horses", "rows": [fixed], "reviewed": True, "selected_indexes": [0],
                     "retry_batch_id": batch, "retry_indexes": [1]}
            from test_onboarding_recovery_commands import body
            from core import onboarding_commands as commands
            refused = await client.post("/onboarding/commands/csv-horses", json=body(
                retry, "r012-retry-0001", commands.version({"kind": "horses", "rows": retry["rows"]})))
            assert refused.status_code == 409 and "cancelled" in refused.text, refused.text
            assert await db[commands.COLLECTION].count_documents({"request_id": "r012-retry-0001"}) == 0
            assert await db.horses.count_documents({"name": "R012 Fern"}) == 0
            # And through the direct commit route.
            direct = await client.post("/onboarding/csv-commit", json=retry)
            assert direct.status_code == 409 and "cancelled" in direct.text, direct.text
            # Committing the identical file and selection again, as the panel does (the command path), answers with
            # the cancelled batch and says so.
            again = await client.post("/onboarding/commands/csv-horses", json=selected_request(plan, [0], "r012-again-0001"))
            assert again.status_code == 200, again.text
            assert again.json()["result"]["cancelled_at"] and again.json()["result"]["cancelled"] == 1
    run_db(check)
