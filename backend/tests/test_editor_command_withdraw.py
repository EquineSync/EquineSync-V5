"""Withdrawing an editor action that never arrived, and the refusals that say nothing was sent.

An editor holds its form while an action's outcome is unknown. When the server holds no receipt for that action, the
person can withdraw it: the server takes the action's own claim with a closed receipt, so whichever of the two arrives
first wins and the other does nothing. These run against a real MongoDB, because the unique claim is what decides it.
"""
import asyncio
import os
import sys
from pathlib import Path

import httpx
import pytest
from fastapi import APIRouter, Depends, FastAPI, HTTPException
from motor.motor_asyncio import AsyncIOMotorClient
from pydantic import BaseModel
from pymongo import monitoring

from core import editor_commands as commands
from test_onboarding_recovery_commands import run_db

PATH = "/editor-commands/synthetic_editor/save"
WITHDRAW = PATH + "/withdraw"
REQUEST = "request-once"
WITHDRAWN = {"state": "withdrawn", "request_id": REQUEST, "adapter": "synthetic_editor", "action": "save",
             "rejection_code": "withdrawn_before_claim",
             "message": "This action was not sent. Your input is still here."}


class Input(BaseModel):
    name: str


def app_for(db, user, *, before_claim=None, after_claim=None, refusal=None, fail_after_effect=False,
            adapter="synthetic_editor", **options):
    """One registered editor. ``before_claim`` runs after the server looked for an earlier claim and before it takes
    its own; ``after_claim`` runs once the claim is taken and before anything is written."""
    router = APIRouter()

    async def actor():
        return user

    async def authorize(_db, current, context):
        if current.get("access_off"):
            raise refusal or HTTPException(403, "This is switched off.")

    async def preflight(parsed, current, context, base):
        if before_claim:
            await before_claim()
        if base != "new":
            raise HTTPException(409, "Changed source")

    async def execute(parsed, request, current, context, base, request_id):
        if after_claim:
            await after_claim()
        await db.effects.insert_one({"id": request_id, "name": parsed.name})
        if fail_after_effect:
            raise HTTPException(409, "Interrupted after effect")
        return {"id": request_id}

    async def reconcile(current, context, row):
        effect = await db.effects.find_one({"id": row["request_id"]})
        return {"state": "completed", "result": {"id": effect["id"]}} if effect else None

    if options.pop("reconciles", False):
        options["reconcile"] = reconcile
    commands.register_editor_command(
        router, db=db, get_current_user=actor, adapter=adapter, action="save",
        model=Input, authorize=authorize, execute=execute, preflight=preflight, **options)
    app = FastAPI()
    app.include_router(router)
    return app


def client_for(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


CONTEXT = {"subject_id": "subject", "record_id": None, "source_version": "synthetic:v1"}


def original(**extra):
    return {"request_id": REQUEST, "base_version": "new", "context": CONTEXT, "data": {"name": "Private raw name"}, **extra}


def withdrawal(**extra):
    return {"request_id": REQUEST, "barn_id": "barn-a", "context": CONTEXT, **extra}


def person(**extra):
    return {"id": "author", "role": "barn_manager", "barn_id": "barn-a", **extra}


async def receipts(db):
    return await db[commands.COLLECTION].find({}).to_list(100)


# ---------------------------------------------------------------- an action that never arrived

@pytest.mark.requires_mongo
def test_an_action_that_never_arrived_is_closed_and_can_never_be_applied_later(_require_mongo):
    async def check(db):
        async with client_for(app_for(db, person())) as client:
            unknown = await client.get(f"{PATH}/{REQUEST}")
            assert unknown.status_code == 404
            assert unknown.json()["detail"]["code"] == "editor_receipt_unknown"
            assert unknown.json()["detail"]["can_withdraw"] is True

            reply = await client.post(WITHDRAW, json=withdrawal())
            assert reply.status_code == 200 and reply.json() == WITHDRAWN
            assert reply.headers["cache-control"] == "no-store"

            late = await client.post(PATH, json=original())
            assert late.status_code == 409 and late.json()["detail"]["code"] == "editor_command_mismatch"
            assert await db.effects.count_documents({}) == 0
            [row] = await receipts(db)
            assert row["state"] == "withdrawn" and "result" not in row
            assert row["context"] == {"adapter": "synthetic_editor", **CONTEXT}
            assert isinstance(row["fingerprint"], str) and len(row["fingerprint"]) != 64  # never a command's own
            assert {row["actor_id"], row["barn_id"]} == {"author", "barn-a"}
            assert (await client.get(f"{PATH}/{REQUEST}")).json() == WITHDRAWN  # Check settles it from now on
    run_db(check)


@pytest.mark.requires_mongo
def test_asking_twice_gives_the_same_answer_and_changes_nothing(_require_mongo):
    async def check(db):
        async with client_for(app_for(db, person())) as client:
            assert (await client.post(WITHDRAW, json=withdrawal())).json() == WITHDRAWN
            before = await receipts(db)
            again = await client.post(WITHDRAW, json=withdrawal())
            assert again.status_code == 200 and again.json() == WITHDRAWN
            assert await receipts(db) == before
    run_db(check)


@pytest.mark.requires_mongo
def test_a_new_request_id_still_works_after_a_withdraw(_require_mongo):
    async def check(db):
        async with client_for(app_for(db, person())) as client:
            await client.post(WITHDRAW, json=withdrawal())
            sent = await client.post(PATH, json=original(request_id="request-next"))
            assert sent.status_code == 200 and sent.json()["state"] == "completed"
            assert await db.effects.count_documents({}) == 1
    run_db(check)


# ---------------------------------------------------------------- racing the original

@pytest.mark.requires_mongo
def test_the_withdraw_wins_while_the_original_is_about_to_claim(_require_mongo):
    """The original looked for an earlier claim, found none, and is still on its way to taking its own."""
    async def check(db):
        waiting, go = asyncio.Event(), asyncio.Event()

        async def before_claim():
            waiting.set()
            await go.wait()
        async with client_for(app_for(db, person(), before_claim=before_claim)) as client:
            sent = asyncio.create_task(client.post(PATH, json=original()))
            await asyncio.wait_for(waiting.wait(), 10)
            assert (await client.post(WITHDRAW, json=withdrawal())).json() == WITHDRAWN
            go.set()
            late = await asyncio.wait_for(sent, 10)
            assert late.status_code == 409 and late.json()["detail"]["code"] == "editor_command_mismatch"
            assert await db.effects.count_documents({}) == 0
            assert [row["state"] for row in await receipts(db)] == ["withdrawn"]
    run_db(check)


@pytest.mark.requires_mongo
def test_the_original_wins_once_it_has_claimed(_require_mongo):
    """Claimed, and nothing written yet: the withdraw must not say it wasn't sent."""
    async def check(db):
        claimed, go = asyncio.Event(), asyncio.Event()

        async def after_claim():
            claimed.set()
            await go.wait()
        async with client_for(app_for(db, person(), after_claim=after_claim)) as client:
            sent = asyncio.create_task(client.post(PATH, json=original()))
            await asyncio.wait_for(claimed.wait(), 10)
            reply = await client.post(WITHDRAW, json=withdrawal())
            assert reply.status_code == 200 and reply.json()["state"] == "pending"
            assert "not yet confirmed" in reply.json()["message"]
            go.set()
            assert (await asyncio.wait_for(sent, 10)).json()["state"] == "completed"
            assert await db.effects.count_documents({}) == 1
            assert [row["state"] for row in await receipts(db)] == ["completed"]
    run_db(check)


@pytest.mark.requires_mongo
def test_racing_them_many_times_never_says_not_sent_about_an_applied_action(_require_mongo):
    async def check(db):
        outcomes = set()
        async with client_for(app_for(db, person())) as client:
            for turn in range(40):
                request_id = f"request-race-{turn}"

                async def close(after):
                    await asyncio.sleep(after)
                    return await client.post(WITHDRAW, json=withdrawal(request_id=request_id))
                send = client.post(PATH, json=original(request_id=request_id))
                if turn == 0:     # the withdraw is done before the original is sent
                    closed, sent = await close(0), await send
                elif turn == 39:  # and the other way round
                    sent, closed = await send, await close(0)
                else:             # together, the withdraw starting a little later each time
                    sent, closed = await asyncio.gather(send, close(turn / 2000))
                applied = await db.effects.count_documents({"id": request_id})
                [row] = await db[commands.COLLECTION].find({"request_id": request_id}).to_list(5)
                assert closed.status_code == 200
                if closed.json()["state"] == "withdrawn":
                    assert applied == 0 and sent.status_code == 409 and row["state"] == "withdrawn"
                else:
                    assert applied == 1 and sent.status_code == 200 and row["state"] == "completed"
                outcomes.add(closed.json()["state"] == "withdrawn")
        assert outcomes == {True, False}  # each won at least once, and the answers always agreed with what was written
    run_db(check)


# ---------------------------------------------------------------- an action the server already has

@pytest.mark.requires_mongo
def test_a_completed_action_is_returned_and_left_as_it_is(_require_mongo):
    async def check(db):
        async with client_for(app_for(db, person())) as client:
            done = (await client.post(PATH, json=original())).json()
            before = await receipts(db)
            reply = await client.post(WITHDRAW, json=withdrawal())
            assert reply.status_code == 200 and reply.json() == done and done["state"] == "completed"
            assert await receipts(db) == before and await db.effects.count_documents({}) == 1
    run_db(check)


@pytest.mark.requires_mongo
def test_an_action_held_after_its_claim_stays_held(_require_mongo):
    async def check(db):
        async def after_claim():
            raise HTTPException(409, "Refused part-way")
        async with client_for(app_for(db, person(), after_claim=after_claim)) as client:
            assert (await client.post(PATH, json=original())).status_code == 409
            before = await receipts(db)
            reply = await client.post(WITHDRAW, json=withdrawal())
            assert reply.status_code == 200 and reply.json()["state"] == "pending"
            assert await receipts(db) == before and before[0]["state"] == "pending"
    run_db(check)


@pytest.mark.requires_mongo
def test_a_claimed_action_that_landed_is_settled_as_check_settles_it(_require_mongo):
    async def check(db):
        async with client_for(app_for(db, person(), reconciles=True, fail_after_effect=True)) as client:
            assert (await client.post(PATH, json=original())).status_code == 409
            reply = await client.post(WITHDRAW, json=withdrawal())
            assert reply.json()["state"] == "completed" and reply.json()["result"] == {"id": REQUEST}
    run_db(check)


@pytest.mark.requires_mongo
def test_another_persons_action_is_untouched(_require_mongo):
    async def check(db):
        async with client_for(app_for(db, person())) as mine, client_for(app_for(db, person(id="other"))) as theirs:
            assert (await theirs.post(WITHDRAW, json=withdrawal())).json() == WITHDRAWN
            assert (await mine.post(PATH, json=original())).json()["state"] == "completed"
            assert await db.effects.count_documents({}) == 1
            # and the other way round: someone else's finished action is never shown or changed
            assert (await theirs.post(WITHDRAW, json=withdrawal())).json() == WITHDRAWN
            assert {row["actor_id"]: row["state"] for row in await receipts(db)} == {"author": "completed", "other": "withdrawn"}
    run_db(check)


# ---------------------------------------------------------------- the barn it was sent from

@pytest.mark.requires_mongo
def test_a_withdraw_from_another_barn_is_refused_and_writes_nothing(_require_mongo):
    """The claim's key holds the barn. From another barn the withdraw would close a different key, win, and say "not
    sent" about an action that was applied in the first one."""
    async def check(db):
        user = person()
        async with client_for(app_for(db, user)) as client:
            assert (await client.post(PATH, json=original())).json()["state"] == "completed"
            user["barn_id"] = "barn-b"
            before = await receipts(db)
            refused = await client.post(WITHDRAW, json=withdrawal(barn_id="barn-a"))
            assert refused.status_code == 409
            assert refused.json()["detail"]["code"] == "editor_withdraw_other_barn"
            assert await receipts(db) == before
            user["barn_id"] = "barn-a"
            assert (await client.post(WITHDRAW, json=withdrawal(barn_id="barn-b"))).status_code == 409
            assert (await client.post(WITHDRAW, json=withdrawal(barn_id=None))).status_code == 409
            assert await receipts(db) == before
            assert (await client.post(WITHDRAW, json=withdrawal(barn_id="barn-a"))).json()["state"] == "completed"
    run_db(check)


@pytest.mark.requires_mongo
def test_an_account_with_no_barn_names_none(_require_mongo):
    """The server reads an account with no barn as the primary one; a page with no barn says so and is read the same."""
    async def check(db):
        async with client_for(app_for(db, person(barn_id=None))) as client:
            assert (await client.post(WITHDRAW, json=withdrawal(barn_id="barn-a"))).status_code == 409
            assert (await client.post(WITHDRAW, json=withdrawal(barn_id=None))).json() == WITHDRAWN
            assert [row["barn_id"] for row in await receipts(db)] == ["primary"]
    run_db(check)


@pytest.mark.requires_mongo
def test_the_barn_the_id_and_the_context_are_all_required(_require_mongo):
    async def check(db):
        async with client_for(app_for(db, person())) as client:
            for missing in ("barn_id", "request_id", "context"):
                body = withdrawal()
                del body[missing]
                assert (await client.post(WITHDRAW, json=body)).status_code == 422, missing
            for bad in ({"request_id": "short"}, {"request_id": "has space in it"}, {"request_id": "x" * 129},
                        {"barn_id": "x" * 257}, {"data": {"name": "Private raw name"}}):
                assert (await client.post(WITHDRAW, json=withdrawal(**bad))).status_code == 422, bad
            assert await receipts(db) == []
    run_db(check)


# ---------------------------------------------------------------- access

@pytest.mark.requires_mongo
def test_access_switched_off_does_not_stop_a_withdraw_but_still_hides_a_real_receipt(_require_mongo):
    async def check(db):
        user = person()
        async with client_for(app_for(db, user)) as client:
            assert (await client.post(PATH, json=original(request_id="request-done"))).json()["state"] == "completed"
            user["access_off"] = True
            assert (await client.post(WITHDRAW, json=withdrawal())).json() == WITHDRAWN
            assert (await client.get(f"{PATH}/{REQUEST}")).json() == WITHDRAWN  # it says nothing but that
            hidden = await client.post(WITHDRAW, json=withdrawal(request_id="request-done"))
            assert hidden.status_code == 403 and "result" not in hidden.text
            assert (await client.get(f"{PATH}/request-done")).status_code == 403
    run_db(check)


@pytest.mark.requires_mongo
def test_a_receipt_with_its_own_recovery_check_is_still_checked_and_a_withdrawn_one_is_not(_require_mongo):
    async def check(db):
        user, asked = person(), []

        async def recovery_authorize(_db, current, row, reading=False):
            asked.append((row["state"], reading))
            if current.get("reading_off"):
                raise HTTPException(403, "This record is no longer yours to read.")
        async with client_for(app_for(db, user, recovery_authorize=recovery_authorize)) as client:
            assert (await client.post(PATH, json=original(request_id="request-done"))).json()["state"] == "completed"
            assert (await client.post(WITHDRAW, json=withdrawal())).json() == WITHDRAWN
            assert (await client.get(f"{PATH}/{REQUEST}")).json() == WITHDRAWN
            assert asked == []
            shown = await client.post(WITHDRAW, json=withdrawal(request_id="request-done"))
            assert shown.json()["state"] == "completed" and asked == [("completed", True)]
            user["reading_off"] = True
            hidden = await client.post(WITHDRAW, json=withdrawal(request_id="request-done"))
            assert hidden.status_code == 403 and "result" not in hidden.text
    run_db(check)


@pytest.mark.requires_mongo
def test_the_editors_own_route_gates_do_not_stop_a_withdraw(_require_mongo):
    """A gate on the route refuses before the command runs, so its refusal carries no word on what was sent. The
    withdraw is the way out of that, and the gate must not stand in front of it too."""
    async def check(db):
        async def switched_off():
            raise HTTPException(403, "This plan does not include it.")
        async with client_for(app_for(db, person(), dependencies=[Depends(switched_off)])) as client:
            refused = await client.post(PATH, json=original())
            assert refused.status_code == 403 and refused.json()["detail"] == "This plan does not include it."
            assert (await client.post(WITHDRAW, json=withdrawal())).json() == WITHDRAWN
    run_db(check)


@pytest.mark.requires_mongo
def test_the_closed_receipt_is_written_to_a_majority(_require_mongo):
    """Told "not sent", the person sends it again. A closed receipt lost in a failover would let the first one in."""
    seen = []

    class Watch(monitoring.CommandListener):
        def started(self, event):
            if event.command_name == "insert":
                seen.append((event.command.get("insert"), event.command.get("writeConcern")))

        def succeeded(self, event):
            pass

        def failed(self, event):
            pass

    async def check(db):
        watched = AsyncIOMotorClient(os.environ["MONGO_URL"], directConnection=True, event_listeners=[Watch()])
        try:
            async with client_for(app_for(watched[db.name], person())) as client:
                assert (await client.post(WITHDRAW, json=withdrawal())).json() == WITHDRAWN
        finally:
            watched.close()
    run_db(check)
    assert seen == [(commands.COLLECTION, {"w": "majority"})]


# ---------------------------------------------------------------- who offers it

def mounted(**options):
    app = app_for(None, person(), **options)
    return {route.path for route in app.routes if getattr(route, "path", "").endswith("/withdraw")}


async def _handler(*args, **kwargs):
    return None


def test_only_the_generic_protocol_offers_a_withdraw():
    assert mounted() == {WITHDRAW}
    assert mounted(reconcile=_handler) == {WITHDRAW}
    assert mounted(withdrawable=False) == set()
    assert mounted(protected_receipt_handler=_handler, project_result=lambda row: row) == set()
    assert mounted(reconcile=_handler, repair=_handler) == set()
    assert mounted(receipt_handler=_handler) == set()


@pytest.mark.requires_mongo
def test_an_editor_without_one_says_so(_require_mongo):
    async def check(db):
        async with client_for(app_for(db, person(), withdrawable=False)) as client:
            unknown = await client.get(f"{PATH}/{REQUEST}")
            assert unknown.json()["detail"]["can_withdraw"] is False
            assert (await client.post(WITHDRAW, json=withdrawal())).status_code in (404, 405)
            assert await receipts(db) == []
    run_db(check)


# Commands that settle another way, or whose receipts are read as something else.
WITHOUT = {
    "care_hay_assignment",          # its own receipt protocol (core/care_w1_activation.py)
    "horse_ownership_completion",   # its own receipt protocol (core/horse_ownership_transfers.py)
    "care_editor_plan_change",      # sends its identical command again (#1888)
    "care_editor_barn_create",      # claimed under the person's private workspace; its page lists its receipts
    # A platform admin's: their write routes are a founder-approved list, and this adds none.
    "admin_facility_editor", "admin_facility_status_editor", "admin_support_editor", "admin_user_action_editor",
    "notification_sms_proof",
}


def test_every_other_editor_the_app_mounts_offers_one(client):
    import server
    commands_, withdraws = {}, set()

    def walk(routes):
        for route in routes:
            name = getattr(route, "name", "") or ""
            if name.startswith("editor_command_"):
                commands_[route.path] = route.path.split("/editor-commands/")[1].split("/")[0]
            elif name.startswith("editor_withdraw_"):
                assert route.methods == {"POST"}
                withdraws.add(route.path)
            walk(getattr(route, "routes", None) or [])
    walk(server.app.routes)
    assert len(commands_) > 60
    offered = {path for path, adapter in commands_.items() if path + "/withdraw" in withdraws}
    assert {adapter for path, adapter in commands_.items() if path not in offered} <= WITHOUT
    assert not {commands_[path] for path in offered} & WITHOUT
    assert {path.removesuffix("/withdraw") for path in withdraws} == offered


def test_an_editor_kept_open_by_the_payment_gates_keeps_its_withdraw_open():
    """Sharing, horse transfers and restricting a guardian stay open in an unpaid or read-only workspace. Their withdraw
    has to as well, or a lost answer there would hold the form until someone pays."""
    from core import tenancy
    for group in (tenancy.SHARING_ROUTES, tenancy.HORSE_CONTINUITY_WHILE_READ_ONLY, tenancy.ALLOWED_WHILE_READ_ONLY):
        sends = {path for method, path in group if method == "POST" and "/editor-commands/" in path
                 and not path.endswith("/withdraw")}
        assert sends and {("POST", path + "/withdraw") for path in sends} <= group


# ---------------------------------------------------------------- refusals that say nothing was sent

@pytest.mark.requires_mongo
@pytest.mark.parametrize("refusal,status,message", [
    (HTTPException(403, "This is switched off."), 403, "This is switched off."),
    (HTTPException(404, {"code": "recovery_denied", "message": "This is unavailable."}), 404, "This is unavailable."),
    (HTTPException(403), 403, "Forbidden"),
    (HTTPException(403, {"code": "no_words"}), 403, "Review the current requirements before trying again."),
], ids=["words", "code-and-words", "bare", "code-only"])
def test_the_access_check_refusing_says_nothing_was_sent(_require_mongo, refusal, status, message):
    async def check(db):
        async with client_for(app_for(db, person(access_off=True), refusal=refusal)) as client:
            reply = await client.post(PATH, json=original())
            assert reply.status_code == status
            assert reply.json()["detail"] == {"code": "editor_command_rejected", "message": message}
            assert await receipts(db) == [] and await db.effects.count_documents({}) == 0
    run_db(check)


@pytest.mark.requires_mongo
@pytest.mark.parametrize("made_by", ["access", "checks"])
def test_a_refusal_keeps_its_headers_and_its_wait(_require_mongo, made_by):
    """The admin screens open the authenticator prompt from this header and nothing else in the answer."""
    from core.privileged_session import HEADER
    step_up = HTTPException(403, "Confirm your authenticator code.", headers={HEADER: "step_up_required"})
    wait = HTTPException(429, {"code": "slow_down", "message": "Try again shortly.", "retry_after_seconds": 30},
                         headers={"Retry-After": "5"})  # the wait the body names is the one that is sent

    async def check(db):
        for refusal in (step_up, wait):
            async def refuse():
                raise refusal
            app = (app_for(db, person(access_off=True), refusal=refusal) if made_by == "access"
                   else app_for(db, person(), before_claim=refuse))
            async with client_for(app) as client:
                reply = await client.post(PATH, json=original())
            assert reply.status_code == refusal.status_code
            assert reply.json()["detail"]["code"] == "editor_command_rejected"
            if refusal is step_up:
                assert reply.headers[HEADER] == "step_up_required"
            else:
                assert reply.headers["retry-after"] == "30" and reply.json()["detail"]["retry_after_seconds"] == 30
    run_db(check)


@pytest.mark.requires_mongo
def test_the_checks_never_say_it_about_an_action_another_copy_claimed_meanwhile(_require_mongo):
    """One request delivered twice: the second copy finds no claim, the first is applied, and the second is then
    refused because the first changed the source. That refusal must not read as "nothing was sent"."""
    async def check(db):
        checking, go, copies = asyncio.Event(), asyncio.Event(), []

        async def before_claim():
            copies.append(1)
            if len(copies) == 1:
                checking.set()
                await go.wait()
                raise HTTPException(409, "Changed source")
        async with client_for(app_for(db, person(), before_claim=before_claim)) as client:
            second = asyncio.create_task(client.post(PATH, json=original()))
            await asyncio.wait_for(checking.wait(), 10)
            assert (await client.post(PATH, json=original())).json()["state"] == "completed"
            go.set()
            reply = await asyncio.wait_for(second, 10)
            assert reply.status_code == 409 and reply.json()["detail"]["code"] == "editor_receipt_pending"
            assert await db.effects.count_documents({}) == 1
    run_db(check)


@pytest.mark.requires_mongo
@pytest.mark.parametrize("claimed_meanwhile", [False, True])
def test_an_invoices_evidence_never_says_a_claimed_action_was_refused_before_it_ran(_require_mongo, monkeypatch, claimed_meanwhile):
    from core import financial_evidence
    recorded, body = [], original(context={**CONTEXT, "record_id": "invoice-1"})
    path = PATH.replace("synthetic_editor", "financial_disclosure")

    async def record(_db, invoice, *, action, **_details):
        recorded.append((invoice["id"], action))
    monkeypatch.setattr(financial_evidence, "record_audit", record)

    async def check(db):
        copies = []

        async def before_claim():
            copies.append(1)
            if len(copies) == 1:
                if claimed_meanwhile:
                    assert (await client.post(path, json=body)).json()["state"] == "completed"
                raise HTTPException(409, "Changed source")
        async with client_for(app_for(db, person(), before_claim=before_claim, adapter="financial_disclosure")) as client:
            reply = await client.post(path, json=body)
        assert reply.status_code == 409
        refused = ("invoice-1", "invoice.editor_rejected_before_effect")
        assert (refused in recorded) is not claimed_meanwhile
    run_db(check)


@pytest.mark.requires_mongo
def test_the_access_check_never_says_it_about_an_action_already_claimed(_require_mongo):
    """The same request can be delivered twice. If the first copy was applied and access then ended, refusing the
    second must not read as "nothing was sent"."""
    async def check(db):
        user = person()
        async with client_for(app_for(db, user)) as client:
            assert (await client.post(PATH, json=original())).json()["state"] == "completed"
            user["access_off"] = True
            reply = await client.post(PATH, json=original())
            assert reply.status_code == 403 and reply.json()["detail"] == "This is switched off."
    run_db(check)


# ---------------------------------------------------------------- what reads these receipts

def test_the_count_of_held_actions_names_the_same_state():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import held_editor_receipt_count as counter
    assert counter.WITHDRAWN_STATE == commands.WITHDRAWN_STATE == "withdrawn"
