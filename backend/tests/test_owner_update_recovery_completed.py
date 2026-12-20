"""G-017 (k), G-042: a finished owner-update command is discovered as finished (FF-11-R005).

A reviewer's send-back and an author's edit of a draft each keep a private recovery draft
(``owner_update_review`` and ``owner_update_edit``). Once the command is done, the client saves a completion
marker (``useCommunicationDraft`` calls ``complete()``), which the server records as lifecycle kind
``completion_marker``. The policy keeps such a row active (``preserve_for_late_branches``: another device may still
hold an unsent branch of it), so discovery keeps listing it. It now says the row is finished (``completed: true``),
so the page can leave it out unless this device still holds an unsent branch. A row holding only unfinished words
says nothing of the kind, and a finished row still opens with its key, so a late branch can still be recovered.

Real Mongo, as test_communication_recovery_receipts: the owner-update and input-recovery routers in process on a
private database.
"""
import asyncio
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI

from routes.input_recovery import build_router as recovery_router
from test_communication_recovery_receipts import ACTOR, api_for, database
from test_input_recovery import config, encrypted  # noqa: F401  (config: the recovery settings, autouse)

REVIEW = {"adapter": "owner_update_review", "subject_id": "horse", "record_id": "update", "source_version": "version-1"}
EDIT = {**REVIEW, "adapter": "owner_update_edit"}


def _update(status):
    return {"id": "update", "horse_id": "horse", "barn_id": ACTOR["barn_id"], "body": "Evening hand-walk done.",
            "sensitive": False, "kind": "routine", "visibility": "owner_facing", "author_user_id": ACTOR["id"],
            "status": status, "updated_at": "version-1", "created_at": "version-1"}


@asynccontextmanager
async def recovery_api(db):
    app = FastAPI()
    app.include_router(recovery_router(db=db, get_current_user=lambda: ACTOR), prefix="/api")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        yield client


async def _opened(rec, context):
    response = await rec.post("/api/recovery-drafts/open", json=context)
    assert response.status_code == 200, response.text
    return response.json()


async def _save(rec, opened, payload, *, revision, write_id):
    response = await rec.put(f'/api/recovery-drafts/{opened["draft_id"]}',
                             json=encrypted(opened, payload, revision=revision, write_id=write_id))
    assert response.status_code == 200, response.text


async def _discovered(rec, adapter):
    response = await rec.get("/api/recovery-drafts", params={"adapter": adapter})
    assert response.status_code == 200, response.text
    return response.json()["drafts"]


async def _send_back(updates):
    response = await updates.post("/owner-updates/update/request-changes",
                                  json={"review_note": "Say when the farrier comes back.", "request_id": "review-note-01",
                                        "source_version": "version-1"})
    assert response.status_code == 200, response.text


async def _edit(updates):
    response = await updates.patch("/owner-updates/update", json={"body": "Evening hand-walk done, 20 minutes.",
                                                                  "request_id": "edit-body-0001", "source_version": "version-1"})
    assert response.status_code == 200, response.text


def _finished(context, status, command):
    async def scenario():
        async with database() as db, api_for(db) as updates, recovery_api(db) as rec:
            await db.owner_updates.insert_one(_update(status))
            opened = await _opened(rec, context)
            form = {"review_note": "Say when the farrier comes back."} if context is REVIEW else {"body": "Evening hand-walk done, 20 minutes."}
            await _save(rec, opened, {"form": form}, revision=0, write_id="words-0001")
            await command(updates)
            await _save(rec, opened, {"_recovery_completed": True}, revision=1, write_id="marker-0001")
            # The marker keeps the row and its key: a late branch of the same draft still opens and is recovered.
            again = await _opened(rec, context)
            assert again["draft_id"] == opened["draft_id"] and again["key_b64"] == opened["key_b64"]
            assert await db.private_input_recovery.count_documents({"draft_id": opened["draft_id"], "state": "active"}) == 1
            drafts = await _discovered(rec, context["adapter"])
            assert drafts == [{"draft_id": opened["draft_id"], "subject_id": "horse", "record_id": "update",
                               "source_version": "version-1", "completed": True}]
    asyncio.run(scenario())


def test_a_finished_send_back_is_discovered_as_completed():
    _finished(REVIEW, "pending_review", _send_back)


def test_a_finished_draft_edit_is_discovered_as_completed():
    _finished(EDIT, "draft", _edit)


def test_a_draft_holding_only_unfinished_words_is_not_called_completed():
    async def scenario():
        async with database() as db, recovery_api(db) as rec:
            await db.owner_updates.insert_one(_update("pending_review"))
            opened = await _opened(rec, REVIEW)
            await _save(rec, opened, {"form": {"review_note": "Half a note"}}, revision=0, write_id="words-0002")
            drafts = await _discovered(rec, "owner_update_review")
            assert [d["draft_id"] for d in drafts] == [opened["draft_id"]]
            assert "completed" not in drafts[0]
    asyncio.run(scenario())
