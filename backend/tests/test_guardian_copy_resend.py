"""FF-30-R006 follow-up to #1379: a minor's agreement sent to each guardian can
leave copies unsent (a guardian's account has no email address, DocuSign was
unreachable for one copy). Barn management's request list says how many went
and how many did not (counts, never who), behind COMMS_FEATURES=docusign_send,
and sending the request again sends only the missing copies.

Real Mongo; DocuSign HTTP is faked (see test_docusign_sending.py).
"""
import httpx
from fastapi import FastAPI

from core import guardian_envelopes as fanout
from core.document_workflows import DOCUMENT_REQUESTS_COLLECTION as REQUESTS
from test_docusign_sending import MANAGER, ds, minor_setup, on_mongo, request_row, send  # noqa: F401


async def listed(db, rid="req-1"):
    from routes.document_signatures import build_router
    app = FastAPI()
    app.include_router(build_router(get_current_user=lambda: MANAGER, db=db, include_webhook=False), prefix="/api")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
        r = await client.get("/api/document-signatures/requests")
    assert r.status_code == 200, r.text
    return next(row for row in r.json()["requests"] if row["id"] == rid)


def test_the_list_counts_copies_not_sent_and_never_says_whose(on_mongo, ds):
    async def scenario(db, api):
        await minor_setup(db)
        await db.users.update_one({"id": "dad"}, {"$set": {"email": ""}})
        assert (await send(api)).json()["docusign_send"]["guardian_copies_not_sent"] == 1
        row = await listed(db)
        assert row["status"] == "sent"
        assert row["guardian_copies"] == {"sent": 1, "not_sent": 1}
        assert fanout.FANOUT_FIELD not in row
        assert "required_signer_user_ids" not in row
    on_mongo(scenario)


def test_sending_again_sends_only_the_missing_copy(on_mongo, ds):
    async def scenario(db, api):
        await minor_setup(db)
        await db.users.update_one({"id": "dad"}, {"$set": {"email": ""}})
        await send(api)
        assert len(ds.created) == 1
        mom_copy = await db[REQUESTS].find_one({fanout.PARENT_FIELD: "req-1", "guardian_user_id": "mom"}, {"_id": 0})
        await db.users.update_one({"id": "dad"}, {"$set": {"email": "dad@example.test"}})
        r = await send(api)
        assert r.status_code == 200, r.text
        assert r.json()["docusign_send"]["guardian_copies_sent"] == 2
        assert r.json()["docusign_send"]["guardian_copies_not_sent"] == 0
        assert len(ds.created) == 2                                    # one new envelope: dad's
        signers = [s["email"] for s in ds.created[1]["recipients"]["signers"]]
        assert signers == ["sandbox-inbox@example.test", "sandbox-inbox@example.test"]
        assert ds.created[1]["recipients"]["signers"][1]["name"] == "Dad"
        again = await db[REQUESTS].find_one({fanout.PARENT_FIELD: "req-1", "guardian_user_id": "mom"}, {"_id": 0})
        assert again["provider_envelope_id"] == mom_copy["provider_envelope_id"]
        assert (await listed(db))["guardian_copies"] == {"sent": 2, "not_sent": 0}
        told = await db.notifications.find({"event_type": "document_request.guardian_copies_sent"}, {"_id": 0}).to_list(10)
        assert sorted(n["user_id"] for n in told) == ["dad", "mom"]   # mom is not told twice
    on_mongo(scenario)


def test_a_retry_that_still_cannot_reach_a_guardian_keeps_the_count(on_mongo, ds):
    async def scenario(db, api):
        await minor_setup(db)
        await db.users.update_one({"id": "dad"}, {"$set": {"email": ""}})
        await send(api)
        r = await send(api)
        assert r.status_code == 200 and r.json()["docusign_send"]["guardian_copies_not_sent"] == 1
        assert len(ds.created) == 1
        assert (await listed(db))["guardian_copies"] == {"sent": 1, "not_sent": 1}
    on_mongo(scenario)


def test_no_count_with_sending_switched_off_or_for_an_adults_agreement(on_mongo, ds, monkeypatch):
    async def scenario(db, api):
        await minor_setup(db)
        await db.users.update_one({"id": "dad"}, {"$set": {"email": ""}})
        await send(api)
        await db[REQUESTS].insert_one(request_row(rid="req-adult"))
        await send(api, rid="req-adult")
        assert "guardian_copies" not in await listed(db, "req-adult")
        monkeypatch.setenv("COMMS_FEATURES", "")
        assert "guardian_copies" not in await listed(db)
    on_mongo(scenario)
