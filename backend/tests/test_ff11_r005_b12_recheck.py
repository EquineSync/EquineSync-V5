"""FF-11-R005, the B12 recheck of 93696836 (#1888, comment 7571253538) and the lead's review of 936968364e (#1888,
comment 7601250877).

The recheck's three corrections:
1. A save that publishes the owner update but cannot queue its email answers, the first time, that the publication is
   committed and its delivery is pending. Its held attempt recovers it: the receipt read writes nothing, and the identical
   command, sent by someone who may still tell the owner, queues the one email event.
2. A protected care-plan draft that holds a Tell-the-owner input is released (its snapshot, its key, its export) only to
   someone who may tell the owner now. Demoted to plan-only on the same account, its author reads none of it; a plain
   draft stays theirs.
3. Both publication surfaces name only the people who can read the update now: no suspended account, and no one whose
   role reads no owner updates. The audience recorded at publication stays as it was, so a reader reactivated later
   reads it again.

The review's backend items: a migrated legacy owner-only update records who could read it (item 2); each staff row says
whether this person may publish or approve it (item 4); a care-plan change tells no owner when it was published to no
one (item 5). And the CodeRabbit findings on 936968364e this successor fixes.

Real Mongo, private databases, the routes in process (the harnesses of test_ff11_r005_care_plan_tell_owner and
test_ff11_r005_owner_update_publication). Nothing is sent: the test delivery adapter records what it is handed.
"""
from datetime import datetime, timezone

import httpx
import pytest

from core import recovery_care_editors as registry
from test_input_recovery import config, encrypted  # noqa: F401  (autouse: input recovery on, test keys)
import test_ff11_r005_care_plan_tell_owner as care
import test_ff11_r005_owner_update_publication as pub

ADAPTER = care.ADAPTER
SAVE = f"/editor-commands/{ADAPTER}/save"
DELIVERY_PENDING = {"code": "owner_update_email_not_queued", "publication": "committed", "delivery": "pending",
                    "message": "The change is saved and the owner update is published, but its email is not queued "
                               "yet. Use Check saved action to finish it. Do not save the change again."}
OWNER = [{"id": "owner", "name": "Synthetic owner"}]


@pytest.fixture
def mongo(_require_mongo):
    """The scenarios here run on a real MongoDB: the shared gate skips locally without one and fails in CI."""


def _ack(change, update, readers=OWNER):
    return {"id": change["id"], "owner_told": True, "owner_update_id": update["id"], "owner_readers": readers}


# ---------------- Correction 1: a committed publication whose delivery is pending ----------------

@pytest.mark.requires_mongo
def test_a_published_tell_whose_email_did_not_queue_says_so_first_and_its_held_attempt_queues_it_once(mongo, monkeypatch):
    """The manager tells the owner through the saved editor; the update is published, and queuing its email event fails
    (a transient queue failure). The first answer is not a completion and not a plain failure: it says the publication
    is committed and its delivery is pending (503, owner_update_email_not_queued), and the command stays pending, so the
    editor keeps the exact attempt held. The change already links the update it published. The reload's receipt read
    answers with what was committed and writes nothing: no event, no change to the stored receipt. The held attempt,
    sent identically by the manager still allowed to tell the owner, queues the one event and completes; sent again it
    adds nothing. One change, one publication, one event, and the owner is sent the update once."""
    async def check(db):
        from core import owner_update_email as oue
        await care.seed(db)
        await care._owner_chooses_email(db, monkeypatch)
        failed = care._fails_once(monkeypatch, oue, "emit_care_update", error=RuntimeError("The queue is unavailable."))
        async with care._client(db) as client:
            body = await care._editor_body(client, "care-tell-pending", await care._tell(client))
            first = await client.post(SAVE, json=body)
            assert failed and first.status_code == 503, first.text
            assert first.json()["detail"] == DELIVERY_PENDING, first.text
            [change], [update], events = await care._effects(db)
            assert events == 0 and change["owner_update_id"] == update["id"], (change, update)
            stored = await care._stored_receipt(db, "care-tell-pending")
            assert stored["state"] == "pending", stored
            receipt = await client.get(f"{SAVE}/care-tell-pending")
            assert receipt.status_code == 200 and receipt.json()["state"] == "completed", receipt.text
            assert receipt.json()["result"] == _ack(change, update), receipt.text
            assert await care._stored_receipt(db, "care-tell-pending") == stored   # the read recorded nothing
            assert await care._effects(db) == ([change], [update], 0)              # and queued nothing
            again = await client.post(SAVE, json=body)
            third = await client.post(SAVE, json=body)
        assert again.status_code == 200 and again.json()["state"] == "completed", again.text
        assert again.json()["result"] == _ack(change, update) and third.json() == again.json(), (again.text, third.text)
        assert await care._effects(db) == ([change], [update], 1)
        assert (await care._stored_receipt(db, "care-tell-pending"))["state"] == "completed"
        assert await care._delivered(db, monkeypatch) == [("owner", update["id"])]
    care.run_db(check)


@pytest.mark.requires_mongo
def test_the_direct_care_plan_save_says_its_published_update_has_its_delivery_pending(mongo, monkeypatch):
    """The care-plan route without an editor command: the save stands, and its answer says the update it published has
    its delivery pending, rather than nothing. The identical save sent again queues the one event and no longer says
    so. The control: a save whose email queued says nothing of it."""
    async def check(db):
        from core import owner_update_email as oue
        await care.seed(db)
        await care._owner_chooses_email(db, monkeypatch)
        failed = care._fails_once(monkeypatch, oue, "emit_care_update", error=RuntimeError("The queue is unavailable."))
        async with care._client(db) as client:
            told = await care._tell(client)
            first = await client.post("/horse-ledger/horse/care-plan-changes", json=told)
            assert failed and first.status_code == 200, first.text
            assert first.json()["owner_update_delivery"] == "pending" and first.json()["owner_update_id"], first.text
            again = await client.post("/horse-ledger/horse/care-plan-changes", json=told)
            assert again.status_code == 200 and "owner_update_delivery" not in again.json(), again.text
            later = await client.post("/horse-ledger/horse/care-plan-changes",
                                      json=await care._tell(client, {**care.CHANGE, "reason": "Moved to senior feed"}))
        assert later.status_code == 200 and "owner_update_delivery" not in later.json(), later.text
        changes, updates, events = await care._effects(db)
        assert len(changes) == 2 and len(updates) == 2 and events == 2, (changes, updates, events)
    care.run_db(check)


# ---------------- Correction 2: a saved Tell input after its author is demoted to plan-only ----------------

PLAN_ONLY = {"code": "plan_fields_only", "message": "Ask a barn manager to tell the owner about this change."}
PLAIN = {**care.MOVED, "effective_date": "2026-12-10", "notify_owner": False}


def _drafts_client(db, user):
    """The care editors' app with the account export (routes/recovery_custody_operations) added."""
    from routes.recovery_custody_operations import build_router as custody_router
    app = care.make_app(db, dict(user))

    async def current():
        return dict(user)
    app.include_router(custody_router(db=db, get_current_user=current))
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


DESCRIPTOR = {"adapter": ADAPTER, "subject_id": "horse", "record_id": None, "source_version": registry.SOURCE_VERSION}


async def _held(client, data, request_id="care-held"):
    """The editor's protected draft holding an attempt sent once and not yet answered, with its exact input."""
    opened = await client.post("/recovery-drafts/open", json=DESCRIPTOR)
    assert opened.status_code == 200, opened.text
    pending = {**({"request_id": request_id} if request_id is not None else {}), "action": "save", "state": "unknown",
               "data": data}
    payload = {"form": {}, "baseVersion": "source-1", "pendingCreate": pending, "acknowledged": None,
               "submittedAction": None}
    saved = await client.put("/recovery-drafts/" + opened.json()["draft_id"], json=encrypted(opened.json(), payload))
    assert saved.status_code == 200, saved.text
    return opened.json()["draft_id"]


async def _read_every_way(client, draft_id):
    """The draft's snapshot (by id), its key (opened again by its context), its export and the account's export."""
    return {"snapshot": await client.get(f"/recovery-drafts/{draft_id}"),
            "key": await client.post("/recovery-drafts/open", json=DESCRIPTOR),
            "export": await client.get(f"/recovery-drafts/{draft_id}/export"),
            "account_export": await client.get("/account/private-export")}


@pytest.mark.requires_mongo
@pytest.mark.parametrize("saved", ["tell", "plain"])
def test_a_saved_tell_input_is_released_only_to_someone_who_may_tell_the_owner_now(mongo, monkeypatch, saved):
    """The manager's held care-plan save is kept in their protected draft with its exact input. Telling the owner: the
    owner's copy, the version it was reviewed at and its readers. The control: still a manager, they read the draft
    every way (its snapshot and key, its export, the account's export). Then their role here changes to trainer, with
    turnout-plan authority for the horse only. A draft holding a Tell input is released no way: the snapshot and its
    key, the export and the account's export (withheld there) are refused as telling the owner is refused to them now,
    and nothing of the copy, the version or the readers is in any answer. A plain draft (the change alone, not telling
    the owner) is still theirs every way."""
    monkeypatch.setenv("FACILITY_FEATURES", "turnout_plans")
    planner = {**care.MANAGER, "role": "trainer"}

    async def check(db):
        await care.seed(db)
        async with _drafts_client(db, care.MANAGER) as client:
            data = await care._tell(client, dict(care.MOVED, effective_date="2026-12-10")) if saved == "tell" else dict(PLAIN)
            draft_id = await _held(client, data)
            eligible = await _read_every_way(client, draft_id)
        for path, answer in eligible.items():   # the control
            assert answer.status_code == 200, (path, answer.text)
        assert eligible["snapshot"].json()["key_b64"] and eligible["key"].json()["key_b64"]
        assert eligible["export"].json()["input"]["pendingCreate"]["data"] == data
        assert eligible["account_export"].json()["withheld"] == 0
        await care._now_only_a_turnout_plan_editor(db, planner)
        async with _drafts_client(db, planner) as client:
            demoted = await _read_every_way(client, draft_id)
        if saved == "plain":
            for path, answer in demoted.items():
                assert answer.status_code == 200, (path, answer.text)
            assert demoted["export"].json()["input"]["pendingCreate"]["data"] == data
            assert demoted["account_export"].json()["withheld"] == 0
            return
        for path in ("snapshot", "key", "export"):
            assert demoted[path].status_code == 403, (path, demoted[path].text)
            assert demoted[path].json()["detail"] == PLAN_ONLY, (path, demoted[path].text)
        listed = demoted["account_export"]
        assert listed.status_code == 200 and listed.json()["drafts"] == [] and listed.json()["withheld"] == 1, listed.text
        for path, answer in demoted.items():
            for private in ("key_b64", "ciphertext_b64", data["owner_copy"], data["owner_reviewed_version"] or "never",
                            "owner_audience_user_ids", "pendingCreate"):
                assert private not in answer.text, (path, private, answer.text)
    care.run_db(check)


# The lead's ruling on 4015cd75 (#1888, comment 7629864790), item 2: a way out for the holder of a told save who may no
# longer tell the owner. The form will not open for them (the held input is the owner's copy), Check saved action and
# discarding are refused; this exit tells them whether their change was saved and clears the held save, and nothing more.
HELD_SAVE = "/recovery-drafts/held-save"


async def _disposal(db, row):
    """How disposition classifies a draft row now, and whether custody review blocks it as an unresolved command."""
    from core.recovery_custody_operations import review_draft
    from core.recovery_disposition import classify
    reviewed = await review_draft(db, row, [])
    return classify(row, [], now=datetime.now(timezone.utc)), "unresolved_command" in reviewed["blockers"]


@pytest.mark.requires_mongo
@pytest.mark.parametrize("outcome", ["saved", "not_saved"])
def test_a_demoted_holder_of_a_told_save_learns_whether_it_was_saved_clears_it_and_records_a_plain_change(
        mongo, monkeypatch, outcome):
    """The manager holds a save that tells the owner: sent, the change saved and the update published, its email not
    queued (the first answer 503, delivery pending), or never sent. Then their role here changes to trainer, with
    turnout-plan authority for the horse only. The form still does not open for them and Check saved action is still
    refused. The exit, by the form's own context: asked, it says whether their change was saved and leaves the held save
    as it is; asked to clear, it says the same and clears it. The form then opens empty, and they record a plain change.
    No answer carries the owner's copy, the version it was reviewed at, its readers or the held input. The publication
    stays as it was, and its email is not queued by anyone here."""
    monkeypatch.setenv("FACILITY_FEATURES", "turnout_plans")
    planner = {**care.MANAGER, "role": "trainer"}

    async def check(db):
        from core import editor_commands
        from core import owner_update_email as oue
        from core.input_recovery import CARE_PLAN_CHANGE, COLLECTION as DRAFTS
        await care.seed(db)
        await care._owner_chooses_email(db, monkeypatch)
        async with _drafts_client(db, care.MANAGER) as client:
            data = await care._tell(client, dict(care.MOVED, effective_date="2026-12-10"))
            draft_id = await _held(client, data)
            if outcome == "saved":
                care._fails_once(monkeypatch, oue, "emit_care_update", error=RuntimeError("The queue is unavailable."))
                first = await client.post(SAVE, json=await care._editor_body(client, "care-held", data))
                assert first.status_code == 503 and first.json()["detail"] == DELIVERY_PENDING, first.text
        before = await care._effects(db)
        assert len(before[0]) == (1 if outcome == "saved" else 0)
        await care._now_only_a_turnout_plan_editor(db, planner)
        async with _drafts_client(db, planner) as client:
            assert (await client.post("/recovery-drafts/open", json=DESCRIPTOR)).status_code == 403
            assert (await client.get(f"{SAVE}/care-held")).status_code == (403 if outcome == "saved" else 404)
            # The lead's ruling on 6c169ce1 (#1888, comment 7635444671): Not saved only where no claim exists. The
            # control: a save never sent left no claim of the held request.
            claim = await db[editor_commands.COLLECTION].find_one(
                editor_commands.identity(planner, CARE_PLAN_CHANGE, "save", "care-held"))
            assert (claim is None) is (outcome == "not_saved"), claim
            learned = await client.post(HELD_SAVE, json={**DESCRIPTOR, "clear": False})
            assert learned.status_code == 200, learned.text
            assert learned.json() == {"change": outcome, "cleared": False}, learned.text
            assert (await client.post("/recovery-drafts/open", json=DESCRIPTOR)).status_code == 403   # still held
            # The control: held, its command is unresolved, and disposition keeps it for that.
            held = await db[DRAFTS].find_one({"draft_id": draft_id})
            assert held["lifecycle"]["unresolved_command"] is True and await _disposal(db, held) == (
                "unresolved_command", True)
            cleared = await client.post(HELD_SAVE, json={**DESCRIPTOR, "clear": True})
            assert cleared.status_code == 200, cleared.text
            assert cleared.json() == {"change": outcome, "cleared": True}, cleared.text
            # The fresh review of ed8b7a82 (finding 1): the answer to the clear can be lost. Asked again, by Check or
            # by Clear, before the form opens again, the exit answers as it did: cleared, and whether it was saved.
            for clear in (True, False):
                again = await client.post(HELD_SAVE, json={**DESCRIPTOR, "clear": clear})
                assert again.status_code == 200 and again.json() == cleared.json(), (clear, again.text)
            reopened = await client.post("/recovery-drafts/open", json=DESCRIPTOR)
            assert reopened.status_code == 200, reopened.text
            assert reopened.json()["snapshot"] is None and reopened.json()["draft_id"] != draft_id
            # A plain change of its own: after a saved held save, its paddock is already the plan's.
            after = {**PLAIN, "sections": {"turnout": {"pasture_paddock_assignment": "South paddock"}}}
            plain = await client.post(SAVE, json=await care._editor_body(client, "care-plain-after", after))
            assert plain.status_code == 200 and plain.json()["state"] == "completed", plain.text
            # The fresh review of 1b928830 (finding 2): once the form has opened a new draft, the clear is no longer
            # answered, even when that new draft is discarded in its turn.
            dropped = await client.delete(f"/recovery-drafts/{reopened.json()['draft_id']}",
                                          params={"expected_revision": reopened.json()["revision"]})
            assert dropped.status_code == 200, dropped.text
            for clear in (False, True):
                gone = await client.post(HELD_SAVE, json={**DESCRIPTOR, "clear": clear})
                assert gone.status_code == 404 and gone.json()["detail"]["code"] == "recovery_not_found", (clear, gone.text)
        # The fresh review of 1b928830 (finding 1): the clear reconciles the held command. The cleared row is an ordinary
        # discard to disposition (its 30-day window), not a command still waiting on its outcome.
        tombstone = await db[DRAFTS].find_one({"draft_id": draft_id})
        assert tombstone["lifecycle"]["unresolved_command"] is False, tombstone["lifecycle"]
        assert await _disposal(db, tombstone) == ("soft_delete_window", False)
        for answer in (learned, cleared, again):
            for private in (data["owner_copy"], data["owner_reviewed_version"] or "never", "owner_audience_user_ids",
                            "owner_told", "owner_update", "owner_readers", "pendingCreate", "key_b64", "ciphertext_b64",
                            "care-held"):
                assert private not in answer.text, (private, answer.text)
        assert (await db[DRAFTS].find_one({"draft_id": draft_id}))["state"] == "discarded"
        changes, updates, events = await care._effects(db)
        assert len(changes) == len(before[0]) + 1 and updates == before[1] and events == 0
        assert not changes[-1].get("notify_owner") and not changes[-1].get("owner_update_id")
    care.run_db(check)


@pytest.mark.requires_mongo
def test_a_held_save_claimed_but_with_no_history_row_is_answered_not_confirmed(mongo, monkeypatch):
    """The fresh review of d12c6616 (finding 2), and the lead's ruling on 6c169ce1 (#1888, comment 7635444671): a save
    can be claimed and then stop before its history row is written (an error after the claim leaves the claim pending).
    Its change may be partly recorded, so the exit does not say it was not saved: asked, cleared and cleared again, it
    says not confirmed. The control: the claim is the held save's own (the same person, barn, action and request id),
    and no change of the horse is in its history."""
    monkeypatch.setenv("FACILITY_FEATURES", "turnout_plans")
    planner = {**care.MANAGER, "role": "trainer"}

    async def check(db):
        from core import editor_commands
        from core.input_recovery import CARE_PLAN_CHANGE
        await care.seed(db)
        async with _drafts_client(db, care.MANAGER) as client:
            data = await care._tell(client, dict(care.MOVED, effective_date="2026-12-10"))
            await _held(client, data)
        claim = editor_commands.identity(care.MANAGER, CARE_PLAN_CHANGE, "save", "care-held")
        # The fresh review of ee51e740 (T2): the control, checked. This is the claim the demoted holder's exit looks up.
        assert claim["_id"] == editor_commands.identity(planner, CARE_PLAN_CHANGE, "save", "care-held")["_id"]
        await db[editor_commands.COLLECTION].insert_one(
            {**claim, "state": "pending", "created_at": datetime.now(timezone.utc)})
        assert await db.care_plan_changes.count_documents({"horse_id": "horse"}) == 0
        await care._now_only_a_turnout_plan_editor(db, planner)
        async with _drafts_client(db, planner) as client:
            for clear in (False, True, True):
                answer = await client.post(HELD_SAVE, json={**DESCRIPTOR, "clear": clear})
                assert answer.status_code == 200, (clear, answer.text)
                assert answer.json() == {"change": "not_confirmed", "cleared": clear}, (clear, answer.text)
    care.run_db(check)


NOT_CONFIRMED = {"change": "not_confirmed"}


@pytest.mark.requires_mongo
@pytest.mark.parametrize("named, change", [("absent", "not_confirmed"), ("another_horse", "not_confirmed"),
                                           ("another_barn", "not_confirmed"), ("here", "saved")])
def test_a_completed_claim_is_saved_only_where_the_change_it_names_is_in_this_horses_history(
        mongo, monkeypatch, named, change):
    """The lead's ruling on 6c169ce1 (#1888, comment 7635444671): Saved as now, where it is proven. A claim completed
    naming its change, where the change's history row does not carry the command (a row recorded before changes carried
    it), is saved only if that change is in this horse's history here. Naming one that is not there, or one of another
    horse or another barn, it is claimed with no history row: not confirmed. The fresh review of e5c7b5e6 (finding 3):
    the other horse's or barn's row also carries the command, so the command's own lookup is held to this horse and
    barn too."""
    monkeypatch.setenv("FACILITY_FEATURES", "turnout_plans")
    planner = {**care.MANAGER, "role": "trainer"}

    async def check(db):
        from core import editor_commands
        from core.input_recovery import CARE_PLAN_CHANGE
        await care.seed(db)
        async with _drafts_client(db, care.MANAGER) as client:
            await _held(client, await care._tell(client, dict(care.MOVED, effective_date="2026-12-10")))
        claim = editor_commands.identity(care.MANAGER, CARE_PLAN_CHANGE, "save", "care-held")
        await db[editor_commands.COLLECTION].insert_one({**claim, "state": "completed", "result": {"id": "cpc_named"}})
        if named == "here":
            await db.care_plan_changes.insert_one({"id": "cpc_named", "barn_id": "barn", "horse_id": "horse"})
        elif named != "absent":
            elsewhere = {"horse_id": "another-horse", "barn_id": "barn"} if named == "another_horse" \
                else {"horse_id": "horse", "barn_id": "another-barn"}
            await db.care_plan_changes.insert_one({"id": "cpc_named", **elsewhere, "editor_command_id": claim["_id"]})
        await care._now_only_a_turnout_plan_editor(db, planner)
        async with _drafts_client(db, planner) as client:
            for clear in (False, True, True):
                answer = await client.post(HELD_SAVE, json={**DESCRIPTOR, "clear": clear})
                assert answer.status_code == 200 and answer.json() == {"change": change, "cleared": clear}, answer.text
    care.run_db(check)


@pytest.mark.requires_mongo
def test_a_cleared_held_save_whose_recorded_answer_is_not_one_of_the_three_is_answered_not_confirmed(
        mongo, monkeypatch):
    """The lead's ruling on 6c169ce1 (#1888, comment 7635444671): a cleared held save is answered again as its tombstone
    recorded it. A tombstone recording anything but one of the three answers (an earlier yes-or-no answer, or nothing)
    confirms nothing: answered again, it says not confirmed, neither saved nor not saved. The control: as recorded,
    the clear's own answer comes back."""
    monkeypatch.setenv("FACILITY_FEATURES", "turnout_plans")
    planner = {**care.MANAGER, "role": "trainer"}

    async def check(db):
        from core.input_recovery import COLLECTION as DRAFTS
        await care.seed(db)
        async with _drafts_client(db, care.MANAGER) as client:
            draft_id = await _held(client, await care._tell(client, dict(care.MOVED, effective_date="2026-12-10")))
        await care._now_only_a_turnout_plan_editor(db, planner)
        async with _drafts_client(db, planner) as client:
            cleared = await client.post(HELD_SAVE, json={**DESCRIPTOR, "clear": True})
            assert cleared.status_code == 200, cleared.text
            assert cleared.json() == {"change": "not_saved", "cleared": True}, cleared.text
            again = await client.post(HELD_SAVE, json={**DESCRIPTOR, "clear": False})
            assert again.status_code == 200 and again.json() == cleared.json(), again.text   # the control
            for recorded in ({"change_saved": True}, {"change_saved": False}, {}, {"change": "maybe"}):
                await db[DRAFTS].update_one({"draft_id": draft_id}, {"$set": {"held_save_cleared": recorded}})
                for clear in (False, True):
                    answer = await client.post(HELD_SAVE, json={**DESCRIPTOR, "clear": clear})
                    assert answer.status_code == 200, (recorded, answer.text)
                    assert answer.json() == {**NOT_CONFIRMED, "cleared": True}, (recorded, clear, answer.text)
    care.run_db(check)


async def _the_held_claim(db, person):
    from core import editor_commands
    from core.input_recovery import CARE_PLAN_CHANGE
    return await db[editor_commands.COLLECTION].find_one(
        editor_commands.identity(person, CARE_PLAN_CHANGE, "save", "care-held"))


@pytest.mark.requires_mongo
def test_a_told_save_stopped_after_its_profile_write_is_answered_not_confirmed(mongo, monkeypatch):
    """The lead's ruling on 6c169ce1 (#1888, comment 7635444671), the real save. The manager sends the held save that
    tells the owner, and it stops after it has written the care profile (the change and its told mark) and the horse's
    fields, before its history row (routes/horse_ledger.py: the horse-fields step fails once, after it has written).
    The answer is 503 and the claim stays pending. The change is partly recorded: on the profile, in no history, and no
    owner update. Demoted, the holder's exit does not say it was not saved: asked, cleared and cleared again, it says
    not confirmed."""
    monkeypatch.setenv("FACILITY_FEATURES", "turnout_plans")
    planner = {**care.MANAGER, "role": "trainer"}

    async def check(db):
        from fastapi import HTTPException
        from core import care_ledger_turnout
        await care.seed(db)
        real, stopped = care_ledger_turnout.write_horse_fields, []

        async def then_stop(*args, **kwargs):
            await real(*args, **kwargs)
            stopped.append(True)
            raise HTTPException(503, "The save stopped.")
        async with _drafts_client(db, care.MANAGER) as client:
            data = await care._tell(client, dict(care.MOVED, effective_date="2026-12-10"))
            await _held(client, data)
            body = await care._editor_body(client, "care-held", data)
            monkeypatch.setattr(care_ledger_turnout, "write_horse_fields", then_stop)
            first = await client.post(SAVE, json=body)
            monkeypatch.setattr(care_ledger_turnout, "write_horse_fields", real)
        assert stopped and first.status_code == 503, first.text
        profile = await db.horse_care_profiles.find_one({"horse_id": "horse"})
        assert profile["turnout"]["pasture_paddock_assignment"] == "North paddock", profile
        assert profile.get("_owner_told"), profile   # the told mark the save wrote with it
        assert await care._effects(db) == ([], [], 0)   # no history row, no owner update
        assert (await _the_held_claim(db, planner))["state"] == "pending"
        await care._now_only_a_turnout_plan_editor(db, planner)
        async with _drafts_client(db, planner) as client:
            for clear in (False, True, True):
                answer = await client.post(HELD_SAVE, json={**DESCRIPTOR, "clear": clear})
                assert answer.status_code == 200, (clear, answer.text)
                assert answer.json() == {**NOT_CONFIRMED, "cleared": clear}, (clear, answer.text)
    care.run_db(check)


@pytest.mark.requires_mongo
def test_held_tell_after_profile_write_preserves_unknown_on_clear_and_replay(mongo, monkeypatch):
    """From codex/b12-1888-held-save-regression (c3324d68), in the three answers of the lead's ruling on 6c169ce1
    (#1888, comment 7635444671). The held save that tells the owner stops at its horse-fields step, before it writes
    them: the care profile already holds the change and its told mark, and there is no history row, no owner update and
    no completed result. Demoted, the holder's Check, Clear and repeated Clear ("replay": the clear asked again) answer
    not confirmed, and leave the care profile, what the save wrote and its pending claim exactly as they were."""
    from core import care_ledger_turnout, editor_commands

    monkeypatch.setenv("FACILITY_FEATURES", "turnout_plans")
    request_id = "care-profile-written-history-missing"
    planner = {**care.MANAGER, "role": "trainer"}

    async def check(db):
        await care.seed(db)
        async with _drafts_client(db, care.MANAGER) as client:
            data = await care._tell(client, dict(care.MOVED))
            await _held(client, data, request_id=request_id)
            body = await care._editor_body(client, request_id, data)

            # The route has written the profile when it reaches this call.
            with monkeypatch.context() as fault:
                interrupted = care._fails_once(fault, care_ledger_turnout, "write_horse_fields")
                first = await client.post(SAVE, json=body)
            assert interrupted == [True]
            assert first.status_code == 503, first.text

        key = editor_commands.identity(care.MANAGER, ADAPTER, "save", request_id)
        claim = await db[editor_commands.COLLECTION].find_one(key)
        assert claim is not None and claim["state"] == "pending"
        assert not claim.get("result")

        profile = await db.horse_care_profiles.find_one({"horse_id": "horse"})
        assert profile is not None
        assert profile["turnout"]["pasture_paddock_assignment"] == "North paddock", profile   # the change
        mark = profile["_owner_told"]
        assert mark["by"] == care.MANAGER["id"]
        assert mark["reviewed_version"] == data["owner_reviewed_version"]
        assert mark["care_plan_change_id"]
        assert await care._effects(db) == ([], [], 0)

        await care._now_only_a_turnout_plan_editor(db, planner)
        answers = []
        async with _drafts_client(db, planner) as client:
            for clear in (False, True, True):
                response = await client.post(HELD_SAVE, json={**DESCRIPTOR, "clear": clear})
                assert response.status_code == 200, response.text
                answers.append(response.json())

        assert await db.horse_care_profiles.find_one({"horse_id": "horse"}) == profile
        assert await care._effects(db) == ([], [], 0)
        assert await db[editor_commands.COLLECTION].find_one(key) == claim   # still pending, with no result
        assert answers == [{**NOT_CONFIRMED, "cleared": False}, {**NOT_CONFIRMED, "cleared": True},
                           {**NOT_CONFIRMED, "cleared": True}]

    care.run_db(check)


@pytest.mark.requires_mongo
def test_a_told_save_still_running_in_another_request_is_answered_not_confirmed(mongo, monkeypatch):
    """The lead's ruling on 6c169ce1 (#1888, comment 7635444671), which closes the follow-up about a told save still
    running. The manager's held save that tells the owner is still running (claimed, its profile written, its history
    row not yet) when their role changes and the exit is asked in a second request: asked and cleared, it says not
    confirmed, not that the change was not saved. The save then finishes as it does for anyone demoted part way: its
    history row is written, and telling the owner is refused (403, plan_fields_only), so no owner update is published.
    A repeated clear answers as the clear did."""
    monkeypatch.setenv("FACILITY_FEATURES", "turnout_plans")
    planner = {**care.MANAGER, "role": "trainer"}

    async def check(db):
        import asyncio
        from core import care_ledger_turnout
        await care.seed(db)
        real, reached, go_on = care_ledger_turnout.write_horse_fields, asyncio.Event(), asyncio.Event()

        async def paused(*args, **kwargs):
            await real(*args, **kwargs)
            reached.set()
            await asyncio.wait_for(go_on.wait(), 10)
        async with _drafts_client(db, care.MANAGER) as manager, _drafts_client(db, planner) as demoted:
            data = await care._tell(manager, dict(care.MOVED, effective_date="2026-12-10"))
            await _held(manager, data)
            body = await care._editor_body(manager, "care-held", data)
            monkeypatch.setattr(care_ledger_turnout, "write_horse_fields", paused)
            saving = asyncio.ensure_future(manager.post(SAVE, json=body))
            waiting = asyncio.ensure_future(reached.wait())
            await asyncio.wait({saving, waiting}, timeout=10, return_when=asyncio.FIRST_COMPLETED)
            assert reached.is_set(), saving.result().text if saving.done() else "the save did not reach its pause"
            assert (await _the_held_claim(db, planner))["state"] == "pending"
            assert (await care._effects(db))[0] == []   # running: no history row yet
            await care._now_only_a_turnout_plan_editor(db, planner)
            asked = await demoted.post(HELD_SAVE, json={**DESCRIPTOR, "clear": False})
            cleared = await demoted.post(HELD_SAVE, json={**DESCRIPTOR, "clear": True})
            go_on.set()
            finished = await saving
            monkeypatch.setattr(care_ledger_turnout, "write_horse_fields", real)
            again = await demoted.post(HELD_SAVE, json={**DESCRIPTOR, "clear": True})
        assert asked.status_code == 200 and asked.json() == {**NOT_CONFIRMED, "cleared": False}, asked.text
        assert cleared.status_code == 200 and cleared.json() == {**NOT_CONFIRMED, "cleared": True}, cleared.text
        assert finished.status_code == 403 and finished.json()["detail"] == PLAN_ONLY, finished.text
        changes, updates, _ = await care._effects(db)
        assert len(changes) == 1 and updates == [], (changes, updates)   # its history row is written now; no update
        assert again.status_code == 200 and again.json() == cleared.json(), again.text
    care.run_db(check)


@pytest.mark.requires_mongo
@pytest.mark.parametrize("case", ["may_still_tell", "plain_draft", "no_draft"])
def test_the_exit_is_only_for_a_told_save_whose_holder_may_no_longer_tell_the_owner(mongo, monkeypatch, case):
    """The exit's controls. Someone who may still tell the owner opens the form and uses Check saved action: the exit
    refuses them (409) and clears nothing. A held plain save opens as before: refused (409), nothing cleared. With no
    held save there is nothing to answer (404)."""
    monkeypatch.setenv("FACILITY_FEATURES", "turnout_plans")
    planner = {**care.MANAGER, "role": "trainer"}

    async def check(db):
        await care.seed(db)
        async with _drafts_client(db, care.MANAGER) as client:
            if case != "no_draft":
                data = await care._tell(client, dict(care.MOVED, effective_date="2026-12-10")) if case == "may_still_tell" \
                    else dict(PLAIN)
                await _held(client, data)
        who = care.MANAGER if case == "may_still_tell" else planner
        if who is planner:
            await care._now_only_a_turnout_plan_editor(db, planner)
        async with _drafts_client(db, who) as client:
            for clear in (False, True):
                answer = await client.post(HELD_SAVE, json={**DESCRIPTOR, "clear": clear})
                code = {"may_still_tell": "held_save_still_yours", "plain_draft": "held_save_not_told",
                        "no_draft": "recovery_not_found"}[case]
                assert answer.status_code == (404 if case == "no_draft" else 409), answer.text
                assert answer.json()["detail"]["code"] == code, answer.text
            if case != "no_draft":
                opened = await client.post("/recovery-drafts/open", json=DESCRIPTOR)
                assert opened.status_code == 200 and opened.json()["snapshot"] is not None, opened.text
    care.run_db(check)


@pytest.mark.requires_mongo
def test_a_cleared_held_save_restored_in_its_window_is_held_again_and_is_not_answered_as_cleared(mongo, monkeypatch):
    """The fresh review of 1b928830 (finding 2). The demoted holder clears a held save that tells the owner. Restoring it
    is refused to them as opening it is (plan_fields_only). Made a manager again, they restore it within its 30-day
    window: it is the held save again, its command unresolved, and nothing on it says it was cleared. Demoted once more,
    the exit answers it as held, not as cleared, and its next clear is reconciled again."""
    monkeypatch.setenv("FACILITY_FEATURES", "turnout_plans")
    planner = {**care.MANAGER, "role": "trainer"}

    async def check(db):
        from core.input_recovery import COLLECTION as DRAFTS
        await care.seed(db)
        async with _drafts_client(db, care.MANAGER) as client:
            data = await care._tell(client, dict(care.MOVED, effective_date="2026-12-10"))
            draft_id = await _held(client, data)
        await care._now_only_a_turnout_plan_editor(db, planner)
        async with _drafts_client(db, planner) as client:
            cleared = await client.post(HELD_SAVE, json={**DESCRIPTOR, "clear": True})
            assert cleared.status_code == 200, cleared.text
            assert cleared.json() == {"change": "not_saved", "cleared": True}, cleared.text
            revision = (await db[DRAFTS].find_one({"draft_id": draft_id}))["revision"]
            refused = await client.post(f"/recovery-drafts/{draft_id}/restore", json={"expected_revision": revision})
            assert refused.status_code == 403 and refused.json()["detail"] == PLAN_ONLY, refused.text
        await db.users.update_one({"id": care.MANAGER["id"]}, {"$set": {"role": care.MANAGER["role"]}})
        async with _drafts_client(db, care.MANAGER) as client:
            restored = await client.post(f"/recovery-drafts/{draft_id}/restore", json={"expected_revision": revision})
            assert restored.status_code == 200, restored.text
            row = await db[DRAFTS].find_one({"draft_id": draft_id})
            assert row["state"] == "active" and "held_save_cleared" not in row, row
            assert row["lifecycle"]["unresolved_command"] is True and "outcome" not in row["lifecycle"], row["lifecycle"]
            mine = await client.post(HELD_SAVE, json={**DESCRIPTOR, "clear": False})
            assert mine.status_code == 409 and mine.json()["detail"]["code"] == "held_save_still_yours", mine.text
        await care._now_only_a_turnout_plan_editor(db, planner)
        async with _drafts_client(db, planner) as client:
            held = await client.post(HELD_SAVE, json={**DESCRIPTOR, "clear": False})
            assert held.status_code == 200 and held.json() == {"change": "not_saved", "cleared": False}, held.text
            again = await client.post(HELD_SAVE, json={**DESCRIPTOR, "clear": True})
            assert again.status_code == 200 and again.json() == {"change": "not_saved", "cleared": True}, again.text
        tombstone = await db[DRAFTS].find_one({"draft_id": draft_id})
        assert tombstone["state"] == "discarded" and await _disposal(db, tombstone) == ("soft_delete_window", False)
    care.run_db(check)


@pytest.mark.requires_mongo
def test_two_clears_at_once_are_both_answered_cleared(mongo, monkeypatch):
    """The fresh review of 21ec116f (finding 4). Two clears of the same held save arrive together (two tabs, or a retry
    sent while the first is still running): both read the held draft before either clears it. One clears it; the other
    finds it already cleared and is answered as the clear was, not told that the draft changed. The fresh review of
    e5c7b5e6 (finding 1): the two read different things, since the save's claim reaches the server between them (the
    first finds no claim, not saved; the second a claim with no history row, not confirmed). Both are answered the one
    word the clear recorded, as a repeated Clear is."""
    monkeypatch.setenv("FACILITY_FEATURES", "turnout_plans")
    planner = {**care.MANAGER, "role": "trainer"}

    async def check(db):
        import asyncio
        from core import editor_commands
        from core.input_recovery import CARE_PLAN_CHANGE, COLLECTION as DRAFTS, RecoveryStore
        await care.seed(db)
        async with _drafts_client(db, care.MANAGER) as client:
            draft_id = await _held(client, await care._tell(client, dict(care.MOVED, effective_date="2026-12-10")))
        await care._now_only_a_turnout_plan_editor(db, planner)
        claim = editor_commands.identity(care.MANAGER, CARE_PLAN_CHANGE, "save", "care-held")
        arrived, read, first_read, both = [], [], asyncio.Event(), asyncio.Event()
        original = RecoveryStore._held_change

        async def together(self, *args):
            arrived.append(1)
            if len(arrived) == 1:
                word = await original(self, *args)   # no claim yet
                first_read.set()
            else:
                await asyncio.wait_for(first_read.wait(), 10)
                await db[editor_commands.COLLECTION].insert_one({**claim, "state": "pending"})   # the save's claim
                word = await original(self, *args)
                both.set()
            read.append(word)
            await asyncio.wait_for(both.wait(), 10)   # each has read the held draft before either clears it
            return word
        monkeypatch.setattr(RecoveryStore, "_held_change", together)
        async with _drafts_client(db, planner) as client:
            answers = await asyncio.gather(*(client.post(HELD_SAVE, json={**DESCRIPTOR, "clear": True}) for _ in range(2)))
            monkeypatch.setattr(RecoveryStore, "_held_change", original)
            again = await client.post(HELD_SAVE, json={**DESCRIPTOR, "clear": True})
        assert sorted(read) == ["not_confirmed", "not_saved"], read   # the control: they read different things
        recorded = (await db[DRAFTS].find_one({"draft_id": draft_id}))["held_save_cleared"]["change"]
        for answer in (*answers, again):
            assert answer.status_code == 200 and answer.json() == {"change": recorded, "cleared": True}, answer.text
    care.run_db(check)


@pytest.mark.requires_mongo
def test_a_told_save_cannot_be_held_without_its_request_id_so_the_form_and_the_exit_agree(mongo, monkeypatch):
    """The fresh review of 21ec116f (finding 6) asked about a held save that tells the owner but carries no request id:
    the form's open would refuse it (plan_fields_only) while the exit answered that it held no told save. No such draft
    can be written: the draft refuses a held save without its request id (422, recovery_care_editors.validate_payload,
    there since the care editors' recovery began). Afterwards the form opens for the demoted holder and the exit, asked,
    says the form holds no told save: they agree."""
    monkeypatch.setenv("FACILITY_FEATURES", "turnout_plans")
    planner = {**care.MANAGER, "role": "trainer"}

    async def check(db):
        await care.seed(db)
        async with _drafts_client(db, care.MANAGER) as client:
            data = await care._tell(client, dict(care.MOVED, effective_date="2026-12-10"))
            opened = await client.post("/recovery-drafts/open", json=DESCRIPTOR)
            payload = {"form": {}, "baseVersion": "source-1", "acknowledged": None, "submittedAction": None,
                       "pendingCreate": {"action": "save", "state": "unknown", "data": data}}
            refused = await client.put("/recovery-drafts/" + opened.json()["draft_id"], json=encrypted(opened.json(), payload))
            assert refused.status_code == 422 and refused.json()["detail"]["message"] == "Invalid command identity.", refused.text
        await care._now_only_a_turnout_plan_editor(db, planner)
        async with _drafts_client(db, planner) as client:
            reopened = await client.post("/recovery-drafts/open", json=DESCRIPTOR)
            assert reopened.status_code == 200 and reopened.json()["snapshot"] is None, reopened.text
            asked = await client.post(HELD_SAVE, json={**DESCRIPTOR, "clear": False})
            assert asked.status_code == 409 and asked.json()["detail"]["code"] == "held_save_not_told", asked.text
    care.run_db(check)


def _older_mask(event, _hint):
    """The module and path lists on their own (core/monitoring._scrub_sensitive_data), apart from #2008's rule that no
    request sends any frame's variables. Kept apart so these lists stay proven if that rule ever changes."""
    from core import monitoring
    monitoring._scrub_sensitive_data(event)
    return event


def test_a_failing_recovery_frame_sends_sentry_none_of_its_variables():
    """The fresh reviews of 21ec116f (finding 2) and of 4cb684ee (finding 2). Private input recovery's frames hold
    decrypted drafts (a held save's owner copy, reviewed version and readers) and the recovery keys. An error there (a
    database failure becomes a 503; a malformed draft once answered 500) is reported to Sentry, whose SDK would send
    frame variables by default (the app now turns that off too). From these modules it sends none, wherever they run;
    and on a recovery request (the drafts, the account's private export and closure export) no frame sends any,
    FastAPI's own (which hold the parsed body and an open's key) included. These lists are checked on their own
    (``_scrub_sensitive_data``), where another module's frame on another request keeps its variables (the control).
    Since #2008 the whole hook sends no frame's variables on any request (test_sentry_no_record_content.py), and that is
    checked too."""
    from core import monitoring
    copy, key = "Synthetic owner copy 7f3e", "c3ludGhldGljLWtleQ=="
    secret = {"held": {"data": {"owner_copy": copy}}, "keys": {"k1": key}}
    modules = ("core.input_recovery", "core.recovery_custody", "core.recovery_custody_operations", "routes.input_recovery",
               "core.recovery_care_editors", "core.recovery_disposition", "core.recovery_attachments")

    def kept(url, *frame_modules, hook=_older_mask):
        frames = [{"module": m, "vars": dict(secret)} for m in frame_modules]
        out = hook({"request": {"url": url, "data": {"clear": True}},
                    "exception": {"values": [{"stacktrace": {"frames": frames}}]}}, {})
        return [f["module"] for f in out["exception"]["values"][0]["stacktrace"]["frames"] if "vars" in f], repr(out)

    for hook in (_older_mask, monitoring._before_send):
        names, text = kept("https://api.example/api/horses/h1", *modules, "core.other", hook=hook)
        assert names == (["core.other"] if hook is _older_mask else []), (hook, names)
        if hook is monitoring._before_send:
            assert copy not in text and key not in text
        for path in ("/api/recovery-drafts/held-save", "/api/recovery-drafts/0b7c5a1e-0000-4000-8000-000000000001",
                     "/api/account/private-export", "/api/account/private-closure-export/download"):
            names, text = kept("https://api.example" + path, "fastapi.routing", "starlette.routing", "core.other",
                               hook=hook)
            assert names == [] and copy not in text and key not in text, (hook, path, names)
    assert kept("https://api.example/api/horses/h1", "fastapi.routing")[0] == ["fastapi.routing"]   # the control
    assert kept("https://api.example/api/horses/h1", "fastapi.routing", hook=monitoring._before_send)[0] == []


def test_a_recovery_file_request_sends_sentry_neither_its_body_nor_any_frames_variables():
    """The fresh review of d12c6616 (finding 1): a private draft's file is served decrypted
    (routes/recovery_custody_operations: task_file and scan_file hold its bytes and its manifest). An error there sends
    Sentry none of that route module's frame variables, wherever it runs, and on a recovery-file request no frame sends
    any, FastAPI's own included. Checked on the lists alone (``_scrub_sensitive_data``), where another module's frame
    on another request keeps its variables and its body (the control), and through the whole hook, which since #2008
    sends no frame's variables and no body on any request."""
    from core import monitoring
    content, name = "Synthetic file bytes 5d1c", "synthetic-scan-name.pdf"
    secret = {"meta": {"name": name, "type": "application/pdf"}, "content": content}

    def kept(url, *frame_modules, transaction=None, hook=_older_mask):
        frames = [{"module": m, "vars": dict(secret)} for m in frame_modules]
        event = {"request": {"url": url, "data": {"note": name}},
                 "exception": {"values": [{"stacktrace": {"frames": frames}}]}}
        if transaction:   # an event that names the route only by its template (no URL of its own)
            event = {**event, "request": {"data": {"note": name}}, "transaction": transaction}
        out = hook(event, {})
        names = [f["module"] for f in out["exception"]["values"][0]["stacktrace"]["frames"] if "vars" in f]
        return names, out["request"]["data"], repr(out)

    names, data, _ = kept("https://api.example/api/horses/h1", "routes.recovery_custody_operations", "core.other")
    assert names == ["core.other"], names
    ids = "0b7c5a1e-0000-4000-8000-000000000001/0b7c5a1e-0000-4000-8000-000000000002"
    for path in (f"/api/recovery-files/{ids}/task_evidence/t1", f"/api/recovery-files/{ids}/document_scan/s1"):
        names, data, text = kept("https://api.example" + path, "fastapi.routing", "starlette.routing", "core.other")
        assert names == [] and data == "[Filtered]" and content not in text and name not in text, (path, names, data)
    # The fresh review of ee51e740 (T1): the route template alone (a transaction, no URL) is matched the same way.
    for template in ("/api/recovery-files/{draft_id}/{attachment_id}/task_evidence/{task_id}",
                     "/api/recovery-files/{draft_id}/{attachment_id}/document_scan/{scan_id}"):
        names, data, text = kept(None, "fastapi.routing", "core.other", transaction=template)
        assert names == [] and data == "[Filtered]" and name not in text, (template, names, data)
    # Its control (the review of 5627ae6f..a3cc5d88, F-1): another route's template alone keeps both.
    names, data, _ = kept(None, "fastapi.routing", transaction="/api/horses/{horse_id}")
    assert names == ["fastapi.routing"] and data == {"note": name}, (names, data)
    names, data, _ = kept("https://api.example/api/horses/h1", "fastapi.routing")   # the control
    assert names == ["fastapi.routing"] and data == {"note": name}, (names, data)
    # The whole hook: nothing from any of these, on any request (#2008).
    for args, extra in (((f"https://api.example/api/recovery-files/{ids}/task_evidence/t1", "fastapi.routing"), {}),
                        ((None, "fastapi.routing"), {"transaction": "/api/recovery-files/{draft_id}/{attachment_id}"
                                                                    "/document_scan/{scan_id}"}),
                        (("https://api.example/api/horses/h1", "routes.recovery_custody_operations",
                          "fastapi.routing"), {})):
        names, data, text = kept(*args, hook=monitoring._before_send, **extra)
        assert names == [] and data == "[Filtered]" and content not in text and name not in text, (args, names, data)


def test_a_private_draft_files_reader_sends_sentry_none_of_its_frames_variables():
    """The fresh review of ee51e740 (B1): three modules read a private draft's attachments for an official record (an
    invoice's, a document's, a provider's) and hold the draft's unwrapped key and the file's decrypted manifest in their
    frames (core/invoice_attachments.prepare and validate_selection, core/document_editor_commands' attach preflights,
    core/provider_editor_commands.checked and attach). An error there sends Sentry none of those frames' variables, on
    whichever request it runs. On the lists alone (``_scrub_sensitive_data``) another module's frame on the same request
    keeps its variables (the control); through the whole hook, since #2008, no frame keeps any."""
    from core import monitoring
    key, manifest = "b'synthetic-unwrapped-key-9e2a'", {"name": "synthetic-receipt.pdf", "sha256": "0" * 64}
    readers = ("core.invoice_attachments", "core.document_editor_commands", "core.provider_editor_commands")
    for hook, left in ((_older_mask, ["core.other"]), (monitoring._before_send, [])):
        for url in ("https://api.example/api/invoices", "https://api.example/api/editor-commands/document_editor/save"):
            frames = [{"module": m, "vars": {"key": key, "meta": dict(manifest)}} for m in (*readers, "core.other")]
            out = hook({"request": {"url": url}, "exception": {"values": [{"stacktrace": {"frames": frames}}]}}, {})
            kept = [f["module"] for f in out["exception"]["values"][0]["stacktrace"]["frames"] if "vars" in f]
            assert kept == left, (hook, url, kept)
            if not left:
                assert key not in repr(out), url


def test_a_malformed_held_state_is_refused_not_a_server_error():
    """The fresh review of 4cb684ee (finding 2): a held save's state that is not a string (a list) raised TypeError in
    the draft's check and answered 500, sending the frame to Sentry. It is refused like any invalid state (422)."""
    from fastapi import HTTPException
    from core.recovery_care_editors import validate_payload
    for state in ([], {}, ["unknown"]):
        with pytest.raises(HTTPException) as refused:
            validate_payload(ADAPTER, {"pendingCreate": {"request_id": "care-held", "state": state}})
        assert refused.value.status_code == 422, state
    validate_payload(ADAPTER, {"pendingCreate": {"request_id": "care-held", "state": "unknown"}})   # the control


@pytest.mark.requires_mongo
def test_the_exits_lookup_of_a_cleared_save_reads_an_index(mongo, monkeypatch):
    """The fresh review of 4cb684ee (finding 6): every plan-only Care Ledger asks the exit, and with no held save the exit
    looks for the context's newest discard. That lookup reads an index (the context, the state, newest first), not the
    whole private-draft collection."""
    monkeypatch.setenv("FACILITY_FEATURES", "turnout_plans")
    planner = {**care.MANAGER, "role": "trainer"}

    async def check(db):
        from core.input_recovery import COLLECTION as DRAFTS
        await care.seed(db)
        await care._now_only_a_turnout_plan_editor(db, planner)
        async with _drafts_client(db, planner) as client:
            asked = await client.post(HELD_SAVE, json={**DESCRIPTOR, "clear": False})
            assert asked.status_code == 404, asked.text
        keys = [list(index["key"]) for index in (await db[DRAFTS].index_information()).values()]
        assert [("scope_key", 1), ("state", 1), ("discarded_at", -1)] in keys, keys
        plan = await db[DRAFTS].find({"scope_key": "s", "user_id": "u", "barn_id": "b", "state": "discarded"}).sort(
            [("discarded_at", -1)]).limit(1).explain()
        assert "IXSCAN" in repr(plan["queryPlanner"]["winningPlan"]), plan["queryPlanner"]["winningPlan"]
    care.run_db(check)


# ---------------- Correction 3 and review item 3: who can read the update now ----------------

def _names(people):
    return [person["id"] for person in people]


async def _suspend(db, uid, suspended=True):
    await db.users.update_one({"id": uid}, {"$set": {"account_status": "suspended" if suspended else "active"}})


@pytest.mark.requires_mongo
@pytest.mark.parametrize("verb", ["publish", "approve"])
@pytest.mark.parametrize("case", ["role_reads_no_updates", "suspended_before_preview", "suspended_after_preview",
                                  "reactivated"])
def test_the_preview_and_the_publication_name_only_who_can_read_the_update_now(mongo, verb, case):
    """h1's owner and its lessee are who an update about it is published to, and both are recorded on it whatever
    happens next (the historical audience, which binds the publication). Named as its readers, in the preview and in the
    publication's answer, are only those who can read it now: not a lessee whose role here reads no owner updates (a
    rider), not an account suspended before the preview, and not one suspended after it (the publication's answer
    names who reads it as it is published). Reactivated, the suspended owner reads it again from the recorded
    audience."""
    async def check(db, as_):
        await pub._lease(db, "les")
        if case == "role_reads_no_updates":
            await db.users.update_one({"id": "les"}, {"$set": {"role": "rider"}})
        if case in ("suspended_before_preview", "reactivated"):
            await _suspend(db, "own")
        draft = await (pub._submitted(as_) if verb == "approve" else pub._draft(as_))
        preview = await pub._preview(as_, "mgr", draft["id"])
        assert preview["audience_user_ids"] == ["les", "own"], preview
        shown = {"role_reads_no_updates": ["own"], "suspended_before_preview": ["les"],
                 "suspended_after_preview": ["les", "own"], "reactivated": ["les"]}[case]
        assert _names(preview["audience"]) == shown, preview
        if case == "suspended_after_preview":
            await _suspend(db, "own")
        out = await as_("mgr").post(f"/api/owner-updates/{draft['id']}/{verb}", json=pub._reviewed(preview))
        assert out.status_code == 200, out.text
        now = {"role_reads_no_updates": ["own"]}.get(case, ["les"])
        assert _names(out.json()["audience"]) == now, out.text
        stored = await db.owner_updates.find_one({"id": draft["id"]}, {"_id": 0})
        assert stored["audience_user_ids"] == ["les", "own"] == stored["publication"]["audience_user_ids"], stored
        if case == "reactivated":
            await _suspend(db, "own", False)
            assert draft["id"] in await pub._listed(as_, "own")
        if case == "role_reads_no_updates":
            assert draft["id"] in await pub._listed(as_, "own")
            # Signed in as the rider they now are (the harness signs in from its own table, not the users row).
            assert (await as_("les", role="rider").get("/api/owner-updates")).status_code == 403
    pub._scenario(check)


@pytest.mark.requires_mongo
@pytest.mark.parametrize("case", ["no_account", "suspended_before_preview", "suspended_after_preview", "reactivated"])
def test_the_care_plan_preview_and_its_save_name_only_who_can_read_the_owner_update_now(mongo, monkeypatch, case):
    """The care-plan surface: the owner preview names, and the save's acknowledgment reports, only who can read the
    update now. The horse's owner is who it is published to (recorded, and bound by the preview) whether or not their
    account can read it: with no account here, or suspended before the preview, the preview names no one; suspended
    after the preview, the save reports no one; reactivated, the preview names them again. The change tells the owner
    (it was published to them) and its history says so."""
    async def check(db):
        await care.seed(db)
        if case != "no_account":
            await care._owner_chooses_email(db, monkeypatch)
        if case in ("suspended_before_preview", "reactivated"):
            await _suspend(db, "owner")
        async with care._client(db) as client:
            preview = await care._preview(client)
            assert preview["audience_user_ids"] == ["owner"], preview
            readers = OWNER if case == "suspended_after_preview" else []
            assert preview["audience"] == readers, preview
            if case == "reactivated":
                await _suspend(db, "owner", False)
                preview, readers = await care._preview(client), OWNER
                assert preview["audience_user_ids"] == ["owner"] and preview["audience"] == readers, preview
            if case == "suspended_after_preview":
                await _suspend(db, "owner")
                readers = []
            body = await care._editor_body(client, "care-readers", care._told(preview))
            saved = await client.post(SAVE, json=body)
            history = await client.get("/horse-ledger/horse/care-plan-changes")
        assert saved.status_code == 200 and saved.json()["state"] == "completed", saved.text
        [change], [update], _events = await care._effects(db)
        assert saved.json()["result"] == _ack(change, update, readers), saved.text
        assert update["audience_user_ids"] == ["owner"], update
        assert [(row["id"], row["owner_told"]) for row in history.json()["changes"]] == [(change["id"], True)]
    care.run_db(check)


# ---------------- Review item 5: told no one when the audience was empty ----------------

@pytest.mark.requires_mongo
def test_a_change_published_to_no_one_did_not_tell_the_owner_in_its_answer_or_its_history(mongo):
    """A horse with no owner and no lessee: telling the owner publishes an update recorded as published to no one. The
    save's acknowledgment and the care-plan history give one answer: the owner was not told."""
    async def check(db):
        await care.seed(db)
        await db.horses.update_one({"id": "horse"}, {"$unset": {"owner_id": ""}})
        async with care._client(db) as client:
            preview = await care._preview(client)
            assert preview["audience_user_ids"] == [] and preview["audience"] == [], preview
            saved = await client.post(SAVE, json=await care._editor_body(client, "care-no-one", care._told(preview)))
            direct = await client.post("/horse-ledger/horse/care-plan-changes",
                                       json=await care._tell(client, {**care.CHANGE, "reason": "Moved to senior feed"}))
            history = await client.get("/horse-ledger/horse/care-plan-changes")
        assert saved.status_code == 200 and saved.json()["state"] == "completed", saved.text
        result = saved.json()["result"]
        assert result["owner_told"] is False and result["owner_readers"] == [], result
        assert direct.status_code == 200 and direct.json()["owner_told"] is False, direct.text
        assert {row["id"]: row["owner_told"] for row in history.json()["changes"]} == {
            result["id"]: False, direct.json()["id"]: False}
    care.run_db(check)


# ---------------- Review item 2: a migrated legacy owner-only update ----------------

@pytest.mark.requires_mongo
def test_a_migrated_legacy_owner_only_update_reads_for_the_owner_who_read_it_before_and_no_later_owner(mongo):
    """A legacy owner media update, owner-only, on h1, read before the migration by its owner (routes/backlog's legacy
    list). Migrated by the launch migration's own builder, it records that owner as its audience: they still read it,
    and the owner who buys the horse after the migration does not. An internal legacy row is recorded as published to
    no one, and no owner reads it."""
    async def check(db, as_):
        from core import launch_migrations
        at = pub._ago(days=10)
        for rid, visibility in (("legacy-owner-only", "owner_only"), ("legacy-internal", "staff")):
            await db.owner_media_updates.insert_one({"id": rid, "barn_id": pub.BARN, "created_at": at,
                                                     "created_by": "mgr",
                                                     "data": {"horse_name": "Mercury", "visibility": visibility,
                                                              "caption": f"Mercury, {visibility}."}})
        report = await launch_migrations.migrate_owner_media_updates(db, dry_run=False)
        assert report["migrated"] == 2, report
        owner_only = await db.owner_updates.find_one({"legacy_record_id": "legacy-owner-only"}, {"_id": 0})
        internal = await db.owner_updates.find_one({"legacy_record_id": "legacy-internal"}, {"_id": 0})
        assert owner_only["audience_user_ids"] == ["own"] and internal["audience_user_ids"] == [], (owner_only, internal)
        assert await pub._listed(as_, "own") == [owner_only["id"]]
        assert await pub._single(as_, "own", owner_only["id"]) == 200
        await pub._sell(as_, db)
        assert owner_only["id"] not in await pub._listed(as_, "own2")
        assert await pub._single(as_, "own2", owner_only["id"]) == 404
    pub._scenario(check)


# ---------------- Review item 4: each staff row says whether this person may publish it ----------------

@pytest.mark.requires_mongo
def test_each_staff_row_says_whether_this_person_may_publish_or_approve_it(mongo):
    """The staff list marks each update with whether the person reading it may publish it (a draft) or approve it (one
    pending review), by the same authority the server checks: the horse's own trainer and barn management may; a
    trainer who is not this horse's may not (their preview is refused too). It is authority only: the rule that the
    author of a sensitive update may not approve their own stays where it is (the row's author, which the screen
    already reads), so the author's own sensitive row still says True. Nothing else changes in the rows."""
    async def check(db, as_):
        draft = await pub._draft(as_)
        pending = await pub._submitted(as_, body="Mercury had his teeth floated.")
        sensitive = await pub._draft(as_, author="mgr", body="Mercury was lame this morning.", sensitive=True)
        assert (await as_("mgr").post(f"/api/owner-updates/{sensitive['id']}/submit")).status_code == 200

        async def rows(who):
            out = await as_(who).get("/api/owner-updates")
            assert out.status_code == 200, out.text
            return {row["id"]: row.get("may_publish") for row in out.json()}
        assert await rows("tr_other") == {draft["id"]: False, pending["id"]: False, sensitive["id"]: False}
        assert (await as_("tr_other").get(f"/api/owner-updates/{draft['id']}/publication-preview")).status_code == 403
        assert await rows("tr_own") == {draft["id"]: True, pending["id"]: True, sensitive["id"]: True}
        assert await rows("mgr") == {draft["id"]: True, pending["id"]: True, sensitive["id"]: True}
        assert await rows("bo") == {draft["id"]: True, pending["id"]: True, sensitive["id"]: True}
        pending_only = await as_("tr_other").get("/api/owner-updates", params={"status": "pending_review"})
        assert {row["id"]: row["may_publish"] for row in pending_only.json()} == {pending["id"]: False,
                                                                                sensitive["id"]: False}
    pub._scenario(check)


# ---------------- CodeRabbit on 936968364e ----------------

@pytest.mark.requires_mongo
def test_the_repair_queues_no_email_for_an_update_archived_while_it_was_being_repaired(mongo, monkeypatch):
    """r4866141498: the held attempt's repair reads the update, and it is archived before the email would be queued.
    The repair queues from the update as it is stored then, so nothing is queued for the archived update; the command
    still completes from its publication."""
    async def check(db):
        from core import owner_update_email as oue, owner_update_publication as publication
        await care.seed(db)
        await care._owner_chooses_email(db, monkeypatch)
        failed = care._fails_once(monkeypatch, oue, "emit_care_update", error=RuntimeError("The queue is unavailable."))
        async with care._client(db) as client:
            body = await care._editor_body(client, "care-tell-archived", await care._tell(client))
            await client.post(SAVE, json=body)
            assert failed and (await care._effects(db))[2] == 0   # published, its email not queued
            real, calls = publication.confirm_publisher, []

            async def archived_meanwhile(*args, **kwargs):   # the recovery's authority check, then the repair's own
                calls.append(True)
                out = await real(*args, **kwargs)
                if len(calls) == 2:   # the repair has read the update: it is archived before its email is queued
                    await db.owner_updates.update_many({}, {"$set": {"status": "archived", "archived_by": "manager",
                                                                     "archived_at": "2026-12-10T12:00:00+00:00"}})
                return out
            monkeypatch.setattr(publication, "confirm_publisher", archived_meanwhile)
            again = await client.post(SAVE, json=body)
        assert len(calls) == 2 and again.status_code == 200 and again.json()["state"] == "completed", again.text
        assert (await care._effects(db))[2] == 0
        assert await care._delivered(db, monkeypatch) == []
    care.run_db(check)


@pytest.mark.requires_mongo
def test_a_direct_retry_finds_no_publication_of_another_barn_through_the_profiles_mark(mongo):
    """r4866141507: the identical direct save sent again finds the first one's change and update through the mark on
    the care profile. A change and update that are not of the horse's barn now (left in the barn it moved from) are not
    its answer: the retry is told the earlier save is unfinished, names neither, and restores no link on them. The
    control: in the same barn it answers with the first save's change."""
    async def check(db):
        await care.seed(db)
        async with care._client(db) as client:
            told = await care._tell(client)
            first = await client.post("/horse-ledger/horse/care-plan-changes", json=told)
            assert first.status_code == 200, first.text
            same = await client.post("/horse-ledger/horse/care-plan-changes", json=told)
            assert same.status_code == 200 and same.json()["id"] == first.json()["id"], same.text   # the control
            await db.care_plan_changes.update_many({}, {"$set": {"barn_id": "barn-before", "owner_update_id": None}})
            await db.owner_updates.update_many({}, {"$set": {"barn_id": "barn-before"}})
            moved = await client.post("/horse-ledger/horse/care-plan-changes", json=told)
        assert moved.status_code == 409 and moved.json()["detail"]["code"] == "care_plan_change_unfinished", moved.text
        assert first.json()["id"] not in moved.text and first.json()["owner_update_id"] not in moved.text
        [change] = await db.care_plan_changes.find({}, {"_id": 0}).to_list(None)
        assert change["owner_update_id"] is None, change
    care.run_db(check)


@pytest.mark.requires_mongo
def test_a_racing_command_is_not_completed_by_a_told_save_whose_review_was_not_recorded(mongo, monkeypatch):
    """r4866141517: two identical told saves from the same manager, under two editor commands, both checked before
    either writes. The first runs to its end once the second has read its source, publishes, and its material-change review
    fails to record, so it stays pending. The second then finds the first's publication and replays it; with no record
    of that review it is not completed either (503, pending), rather than completed from the first."""
    monkeypatch.setenv("CARE_INSTRUCTION_REVIEWS_ENABLED", "true")

    async def check(db):
        from core import care_editor_commands, care_instruction_reviews as cir
        await care.seed(db)
        care._fails_once(monkeypatch, cir, "record_change")
        async with care._client(db) as client:
            told = await care._tell(client)
            winner = await care._editor_body(client, "care-race-winner", told)
            loser = await care._editor_body(client, "care-race-loser", told)
            real, reads, inner = care_editor_commands.source_snapshot, [], []

            async def snapshot(*args, **kwargs):   # the loser's own read, as it executes: then the winner runs
                reads.append(True)
                out = await real(*args, **kwargs)
                if len(reads) == 2:
                    inner.append(await client.post(SAVE, json=winner))
                return out
            monkeypatch.setattr(care_editor_commands, "source_snapshot", snapshot)
            lost = await client.post(SAVE, json=loser)
        assert inner and inner[0].status_code == 503, inner
        assert lost.status_code == 503 and "completed" not in lost.text, lost.text
        assert (await care._stored_receipt(db, "care-race-loser"))["state"] == "pending"
        assert (await care._stored_receipt(db, "care-race-winner"))["state"] == "pending"
        changes, updates, _events = await care._effects(db)
        assert len(changes) == 1 and len(updates) == 1, (changes, updates)
    care.run_db(check)


@pytest.mark.requires_mongo
def test_an_owner_through_an_owner_record_reads_no_billing_note_written_before_they_bought(mongo):
    """r4866141555: h1 changed hands to an owner record linked to own2. A billing note written before that and published
    to own2 afterwards stays the previous owner's: own2, an owner now through the record, is judged as an owner, so the
    note is not theirs to read on the list or by itself, as it is not for someone who owns the horse directly. A
    billing note written after they bought it reads for them."""
    async def check(db, as_):
        bought = pub._ago(days=5)
        await pub._bought(db, "rec-own2", bought)
        await db.owners.insert_one({"id": "rec-own2", "barn_id": pub.BARN, "name": "Own2 record", "user_ids": ["own2"]})
        published = pub._ago(days=1)
        for uid, written in (("billing-before", pub._ago(days=9)), ("billing-after", pub._ago(days=2))):
            await db.owner_updates.insert_one({
                "id": uid, "horse_id": "h1", "barn_id": pub.BARN, "body": f"Billing {uid}", "kind": "billing",
                "visibility": "owner_facing", "status": "published", "sensitive": False, "author_user_id": "mgr",
                "published_by": "mgr", "published_at": published, "created_at": written, "updated_at": published,
                "archived_at": None, "audience_user_ids": ["own2"]})
        assert await pub._listed(as_, "own2") == ["billing-after"]
        assert await pub._single(as_, "own2", "billing-before") == 404
        assert await pub._single(as_, "own2", "billing-after") == 200
    pub._scenario(check)


# ---------------- The independent review of this successor ----------------

def _no_readers_named(change, update):
    return {"id": change["id"], "owner_told": True, "owner_update_id": update["id"]}


@pytest.mark.requires_mongo
def test_an_update_with_no_recorded_readers_is_answered_without_naming_anyone(mongo, monkeypatch):
    """Finding 3: an update published before readers were recorded is read by dated evidence, not by an empty list.
    Answering from one, the care-plan receipt and the owner-update replay name no one and claim nothing about who reads
    it, rather than saying no one can (the screens then say only that it is published)."""
    async def check(db):
        from core import owner_update_email as oue, owner_update_publication as publication
        await care.seed(db)
        await care._owner_chooses_email(db, monkeypatch)
        care._fails_once(monkeypatch, oue, "emit_care_update", error=RuntimeError("The queue is unavailable."))
        async with care._client(db) as client:
            body = await care._editor_body(client, "care-tell-legacy", await care._tell(client))
            first = await client.post(SAVE, json=body)
            assert first.status_code == 503, first.text
            [change], [update], _ = await care._effects(db)
            await db.owner_updates.update_one({"id": update["id"]}, {"$unset": {publication.AUDIENCE: ""}})
            receipt = await client.get(f"{SAVE}/care-tell-legacy")
            again = await client.post(SAVE, json=body)
        assert receipt.status_code == 200 and receipt.json()["result"] == _no_readers_named(change, update), receipt.text
        assert again.status_code == 200 and again.json()["result"] == _no_readers_named(change, update), again.text
    care.run_db(check)

    async def replay(db, as_):
        from core import owner_update_publication as publication
        await pub._everyone_on_the_horse(db, as_)
        draft = await pub._draft(as_, author="mgr")
        shown = await pub._preview(as_, "tr_own", draft["id"])
        url = f"/api/owner-updates/{draft['id']}/publish"
        first = await as_("tr_own").post(url, json=pub._reviewed(shown, "pub-legacy"))
        assert first.status_code == 200 and first.json()["audience"], first.text
        await db.owner_updates.update_one({"id": draft["id"]}, {"$unset": {publication.AUDIENCE: ""}})
        again = await as_("tr_own").post(url, json=pub._reviewed(shown, "pub-legacy"))
        assert again.status_code == 200 and "audience" not in again.json(), again.text
    pub._scenario(replay)


@pytest.mark.requires_mongo
@pytest.mark.parametrize("email", ["fails", "queued"])
def test_a_told_save_whose_review_did_not_record_says_whether_its_email_is_pending(mongo, monkeypatch, email):
    """Finding 4: the material-change review does not record (CARE_INSTRUCTION_REVIEWS_ENABLED on). Its first answer
    stays 503 care_plan_review_not_recorded, and, when the email event did not queue either, it also says the
    publication is committed and its delivery pending, as correction 1 requires of every first answer. The control:
    the email queued, so no delivery is said to be pending."""
    monkeypatch.setenv("CARE_INSTRUCTION_REVIEWS_ENABLED", "true")

    async def check(db):
        from core import care_instruction_reviews as cir, owner_update_email as oue
        await care.seed(db)
        await care._owner_chooses_email(db, monkeypatch)
        care._fails_once(monkeypatch, cir, "record_change")
        if email == "fails":
            care._fails_once(monkeypatch, oue, "emit_care_update", error=RuntimeError("The queue is unavailable."))
        async with care._client(db) as client:
            body = await care._editor_body(client, "care-tell-unreviewed", await care._tell(client))
            first = await client.post(SAVE, json=body)
        assert first.status_code == 503, first.text
        detail = first.json()["detail"]
        assert detail["code"] == "care_plan_review_not_recorded", detail
        if email == "fails":
            assert detail["publication"] == "committed" and detail["delivery"] == "pending", detail
            assert "email is not queued yet" in detail["message"], detail
        else:
            assert "delivery" not in detail and "email" not in detail["message"], detail
        assert (await care._stored_receipt(db, "care-tell-unreviewed"))["state"] == "pending"
        assert (await care._effects(db))[2] == (0 if email == "fails" else 1)
    care.run_db(check)


@pytest.mark.requires_mongo
def test_the_receipt_and_the_replay_still_answer_when_who_reads_now_cannot_be_read(mongo, monkeypatch):
    """Finding 5: who can read the update now is read for the answer only. If it cannot be read (a failing store or a
    broken guardian record), the care-plan receipt, its repair and the owner-update replay still answer, naming no one,
    and the repair still queues the one email event."""
    from core import owner_update_publication as publication
    real = publication.readers_now

    async def broken(*_args, **_kwargs):
        raise RuntimeError("guardian record unreadable")

    async def check(db):
        from core import owner_update_email as oue, owner_update_publication as publication
        await care.seed(db)
        await care._owner_chooses_email(db, monkeypatch)
        care._fails_once(monkeypatch, oue, "emit_care_update", error=RuntimeError("The queue is unavailable."))
        async with care._client(db) as client:
            body = await care._editor_body(client, "care-tell-unread", await care._tell(client))
            assert (await client.post(SAVE, json=body)).status_code == 503
            [change], [update], _ = await care._effects(db)
            monkeypatch.setattr(publication, "readers_now", broken)
            receipt = await client.get(f"{SAVE}/care-tell-unread")
            again = await client.post(SAVE, json=body)
        assert receipt.status_code == 200 and receipt.json()["result"] == _no_readers_named(change, update), receipt.text
        assert again.status_code == 200 and again.json()["result"] == _no_readers_named(change, update), again.text
        assert await care._effects(db) == ([change], [update], 1)
    care.run_db(check)
    monkeypatch.setattr(publication, "readers_now", real)   # the replay's publication reads them as usual

    async def replay(db, as_):
        from core import owner_update_publication as publication
        await pub._everyone_on_the_horse(db, as_)
        draft = await pub._draft(as_, author="mgr")
        shown = await pub._preview(as_, "tr_own", draft["id"])
        url = f"/api/owner-updates/{draft['id']}/publish"
        assert (await as_("tr_own").post(url, json=pub._reviewed(shown, "pub-unread"))).status_code == 200
        monkeypatch.setattr(publication, "readers_now", broken)
        again = await as_("tr_own").post(url, json=pub._reviewed(shown, "pub-unread"))
        assert again.status_code == 200 and again.json()["status"] == "published", again.text
        assert "audience" not in again.json(), again.text
    pub._scenario(replay)


# ---------------- The fresh review of this successor's head ----------------

@pytest.mark.requires_mongo
@pytest.mark.parametrize("left", ["lease_ended", "sold_on"])
def test_a_recorded_reader_no_longer_on_the_horse_is_not_named_as_reading_it_now(mongo, left):
    """Fresh review, finding 1: an update published to h1's owner, co-owner and lessee. Then one of them stops reading
    h1's updates while keeping a horse_owner account here: the lessee's lease ends, or the co-owner sells their share.
    The identical retry's answer names only who reads it now (the app shows it only to whoever owns or leases h1 now);
    the recorded audience stays as it was."""
    async def check(db, as_):
        await db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": ["own2"]}})
        await pub._lease(db, "les")
        draft = await pub._draft(as_, author="mgr")
        shown = await pub._preview(as_, "tr_own", draft["id"])
        url = f"/api/owner-updates/{draft['id']}/publish"
        first = await as_("tr_own").post(url, json=pub._reviewed(shown, "pub-left"))
        assert first.status_code == 200 and _names(first.json()["audience"]) == pub.READERS, first.text
        gone = "les" if left == "lease_ended" else "own2"
        if left == "lease_ended":
            await pub._lease_runs_out(db, "les", pub._ago(days=1))
        else:
            await db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": []}})
        again = await as_("tr_own").post(url, json=pub._reviewed(shown, "pub-left"))
        assert again.status_code == 200, again.text
        assert _names(again.json()["audience"]) == [uid for uid in pub.READERS if uid != gone], again.text
        stored = await db.owner_updates.find_one({"id": draft["id"]}, {"_id": 0})
        assert stored["audience_user_ids"] == pub.READERS, stored
    pub._scenario(check)


@pytest.mark.requires_mongo
@pytest.mark.parametrize("through", ["directly", "owner_record"])
def test_a_preview_names_no_owner_the_previous_owners_note_is_fenced_from(mongo, through):
    """Fresh review, finding 1: a billing note written before own2 bought h1 (directly, or through an owner record
    linked to them) is the previous owner's (FF-31-R009); the app does not show it to own2. Previewed for publishing
    now, it is published to own2 (they own h1), but they are not named as reading it. The control: a billing note
    written after they bought h1 names them."""
    async def check(db, as_):
        bought = pub._ago(days=5)
        if through == "directly":
            await pub._bought(db, "own2", bought)
        else:
            await pub._bought(db, "rec-own2", bought)
            await db.owners.insert_one({"id": "rec-own2", "barn_id": pub.BARN, "name": "Own2 record", "user_ids": ["own2"]})
        for uid, written in (("billing-before", pub._ago(days=9)), ("billing-after", pub._ago(days=2))):
            await db.owner_updates.insert_one({
                "id": uid, "horse_id": "h1", "barn_id": pub.BARN, "body": f"Billing {uid}", "kind": "billing",
                "visibility": "owner_facing", "status": "draft", "sensitive": False, "author_user_id": "mgr",
                "created_at": written, "updated_at": written, "archived_at": None})
        before = await pub._preview(as_, "mgr", "billing-before")
        after = await pub._preview(as_, "mgr", "billing-after")
        assert "own2" in before["audience_user_ids"] and "own2" in after["audience_user_ids"], (before, after)
        assert "own2" not in _names(before["audience"]), before
        assert "own2" in _names(after["audience"]), after
    pub._scenario(check)


@pytest.mark.requires_mongo
def test_a_care_plan_receipt_names_no_one_who_no_longer_owns_the_horse(mongo, monkeypatch):
    """Fresh review, finding 1, on the care-plan surface: the owner was told, then sold the horse while keeping their
    horse_owner account here. The pending save's receipt names no one as reading the update now."""
    async def check(db):
        from core import owner_update_email as oue
        await care.seed(db)
        await care._owner_chooses_email(db, monkeypatch)
        care._fails_once(monkeypatch, oue, "emit_care_update", error=RuntimeError("The queue is unavailable."))
        async with care._client(db) as client:
            body = await care._editor_body(client, "care-tell-sold", await care._tell(client))
            assert (await client.post(SAVE, json=body)).status_code == 503
            [change], [update], _ = await care._effects(db)
            await db.horses.update_one({"id": "horse"}, {"$set": {"owner_id": "someone-else"}})
            receipt = await client.get(f"{SAVE}/care-tell-sold")
        assert receipt.status_code == 200 and receipt.json()["result"] == _ack(change, update, readers=[]), receipt.text
    care.run_db(check)


@pytest.mark.requires_mongo
def test_a_told_save_completes_when_who_reads_now_cannot_be_read(mongo, monkeypatch):
    """Fresh review, finding 3: who reads the update now is read for the answer only. If it cannot be read when the
    save runs, the save still completes (one change, one publication, one event), its answer naming no one, and its
    claim is not left pending with nothing behind it."""
    async def check(db):
        from core import owner_update_publication as publication
        await care.seed(db)
        await care._owner_chooses_email(db, monkeypatch)
        async with care._client(db) as client:
            told = await care._tell(client)

            async def broken(*_args, **_kwargs):
                raise RuntimeError("guardian record unreadable")
            monkeypatch.setattr(publication, "readers_now", broken)
            body = await care._editor_body(client, "care-tell-blind", told)
            first = await client.post(SAVE, json=body)
        assert first.status_code == 200 and first.json()["state"] == "completed", first.text
        [change], [update], events = await care._effects(db)
        assert first.json()["result"] == _no_readers_named(change, update) and events == 1, first.text
    care.run_db(check)


@pytest.mark.requires_mongo
def test_the_history_and_the_receipt_agree_the_owner_was_told_when_the_link_was_lost(mongo, monkeypatch):
    """Fresh review, finding 4: the save published the owner update, but recording it on the change failed. The
    pending save's receipt finds the publication by the change it records, and says the owner was told; the history
    gives the same answer for that change before any retry restores the link."""
    async def check(db):
        await care.seed(db)
        await care._owner_chooses_email(db, monkeypatch)
        async with care._client(db) as client:
            body, first, change, update = await care._told_with_its_email_failing(
                db, monkeypatch, client, "care-tell-unlinked", link_lost=True)
            assert not change.get("owner_update_id"), change
            receipt = await client.get(f"{SAVE}/care-tell-unlinked")
            listed = await client.get("/horse-ledger/horse/care-plan-changes")
        assert receipt.status_code == 200 and receipt.json()["result"]["owner_told"] is True, receipt.text
        [row] = [row for row in listed.json()["changes"] if row["id"] == change["id"]]
        assert row["owner_told"] is True, row
    care.run_db(check)


# ---------------- The lead's ruling on 4015cd75 (#1888, comment 7629864790) ----------------
# Item 1: the previous owner's fence counts an owner-record link wherever it is decided, for each person it judges (the
# reader, or each ward a guardian reads for), so no caller can leave it out. One test per gate the ruling names.

def _sold_to(through):
    """h1 changed hands five days ago to own2: directly, or to an owner record of the barn linked to own2."""
    async def sell(db):
        bought = pub._ago(days=5)
        if through == "directly":
            await pub._bought(db, "own2", bought)
        else:
            await pub._bought(db, "rec-own2", bought)
            await db.owners.insert_one({"id": "rec-own2", "barn_id": pub.BARN, "name": "Own2 record", "user_ids": ["own2"]})
    return sell


@pytest.mark.requires_mongo
@pytest.mark.parametrize("through", ["directly", "owner_record"])
def test_the_email_of_media_written_before_a_sale_reaches_no_buyer_however_they_own(mongo, through):
    """Gate: who is sent the notice (core/owner_update_email.care_update_audience). Legacy owner media migrated after
    h1 was sold (core/launch_migrations: a routine update, its readers recorded as h1's owners at the migration, own2
    among them) but written before the sale is the previous owner's (FF-31-R009): no notice of it goes to own2, whether
    they bought h1 directly or through an owner record. Media written after the sale reach them."""
    async def check(db, as_):
        await _sold_to(through)(db)
        for uid, written in (("media-before", pub._ago(days=9)), ("media-after", pub._ago(days=2))):
            await db.owner_updates.insert_one({
                "id": uid, "horse_id": "h1", "barn_id": pub.BARN, "body": f"Media {uid}", "kind": "routine",
                "visibility": "owner_facing", "status": "published", "sensitive": False, "author_user_id": "mgr",
                "published_by": "mgr", "published_at": written, "created_at": pub._ago(days=1), "updated_at": written,
                "archived_at": None, "audience_user_ids": ["own2"], "legacy_source": "owner_media_updates",
                "legacy_record_id": f"legacy-{uid}", "legacy_created_at": written})
        assert await pub._email_audience(db, "media-before") == []
        assert await pub._email_audience(db, "media-after") == ["own2"]
    pub._scenario(check)


@pytest.mark.requires_mongo
@pytest.mark.parametrize("through", ["directly", "owner_record"])
def test_the_weeks_summary_holds_no_earlier_note_for_a_direct_buyer_and_is_refused_to_one_through_a_record(mongo, through):
    """Gate: what enters the AI horse-week summary (core/ai_horse_week.sources). A billing note written before own2
    bought h1 and published to them after it is the previous owner's. Bought directly, it is not among own2's summary
    sources, and a billing note written after the sale is. Bought through an owner record, the summary itself is not
    open to own2 (it reads only a horse that names the reader on its owner fields, core/leasee_grants.owner_clause), so
    nothing reaches them there today; the fence the summary applies, called as it calls it (the reader alone, no owner
    record passed), keeps the note from own2 all the same."""
    from fastapi import HTTPException
    from core import ownership_period

    async def check(db, as_):
        await _sold_to(through)(db)
        published = pub._ago(days=1)
        for uid, written in (("billing-before", pub._ago(days=9)), ("billing-after", pub._ago(days=2))):
            await db.owner_updates.insert_one({
                "id": uid, "horse_id": "h1", "barn_id": pub.BARN, "body": f"Billing {uid}", "kind": "billing",
                "visibility": "owner_facing", "status": "published", "sensitive": False, "author_user_id": "mgr",
                "published_by": "mgr", "published_at": published, "created_at": written, "updated_at": published,
                "archived_at": None, "audience_user_ids": ["own2"]})
        if through == "directly":
            assert await pub._ai_week(db, "own2") == ["update:billing-after"]
        else:
            with pytest.raises(HTTPException) as refused:
                await pub._ai_week(db, "own2")
            assert refused.value.status_code == 404
        rows = await db.owner_updates.find({"horse_id": "h1"}, {"_id": 0}).sort("id", 1).to_list(None)
        kept = await ownership_period.owner_updates_readable(db, rows, reader_ids=["own2"])
        assert [row["id"] for row in kept] == ["billing-after"]
    pub._scenario(check)


@pytest.mark.requires_mongo
@pytest.mark.parametrize("through", ["directly", "owner_record"])
def test_a_guardian_reads_no_note_written_before_their_ward_bought_however_the_ward_owns(mongo, through):
    """Gate: the guardian's copy (routes/owner_updates, C47 row 13). h1 changed hands five days ago to the minor kid,
    directly or through an owner record of the barn linked to them. A billing note written before that and published
    to kid after it is the previous owner's: neither kid nor their guardian mom reads it, on the list or by itself. A
    billing note written after the sale reads for both, mom's copy naming the child."""
    from datetime import datetime, timedelta, timezone
    import test_c47_owner_update_readers as c47

    def ago(**delta):
        return (datetime.now(timezone.utc) - timedelta(**delta)).isoformat()

    async def seed(db):
        owner = "kid" if through == "directly" else "rec_kid"
        if through == "owner_record":
            await db.owners.insert_one({"id": "rec_kid", "barn_id": c47.BARN, "linked_user_id": "kid"})
        sold = ago(days=5)
        await db.horse_transfer_requests.insert_one({
            "id": "tr-h1", "horse_id": "h1", "status": "accepted", "accepted_at": sold,
            "from_owner_people": ["earlier-owner"], "from_owner_user_id": "earlier-owner", "to_owner_user_id": owner})
        await db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": owner, "ownership_transfer_last_id": "tr-h1",
                                                           "ownership_transfer_last_at": sold}})
        published = ago(days=1)
        for uid, written in (("billing-before", ago(days=9)), ("billing-after", ago(days=2))):
            await db.owner_updates.insert_one({
                "id": uid, "horse_id": "h1", "barn_id": c47.BARN, "body": f"Billing {uid}", "kind": "billing",
                "visibility": "owner_facing", "status": "published", "sensitive": False, "author_user_id": "tr",
                "author_may_reach_minors": True, "published_by": "tr", "published_at": published, "created_at": written,
                "updated_at": published, "archived_at": None, "audience_user_ids": ["kid"]})

    async def check(db, as_):
        kid = (await as_("kid").get("/api/owner-updates")).json()
        assert [u["id"] for u in kid] == ["billing-after"], kid
        mom = (await as_("mom").get("/api/owner-updates")).json()
        assert [(u["id"], u["for_child"]) for u in mom] == [("billing-after", "Tia")], mom
        assert (await as_("mom").get("/api/owner-updates/billing-before")).status_code in (403, 404)
        assert (await as_("mom").get("/api/owner-updates/billing-after")).status_code == 200
        assert (await as_("kid").get("/api/owner-updates/billing-before")).status_code == 404
    c47._scenario(check, seed=seed)


# Item 3 (a question): may_tell_the_owner reads user["role"]; may_publish reads barn_scope.role_of(user). For a person
# working in a second barn, both read the role their membership there gives them, at the request and at the commit.

@pytest.mark.requires_mongo
@pytest.mark.parametrize("home_role, guest_role", [("trainer", "barn_manager"), ("barn_manager", "trainer")])
def test_in_a_second_barn_both_checks_read_the_role_the_membership_there_gives(mongo, monkeypatch, home_role, guest_role):
    """mgr_b's home barn is another, where their role is ``home_role``; here they work by a facility membership whose
    role is ``guest_role``. On the request (core/active_barn.apply_active_barn) and at the commit (``_publisher_now``
    inside ``confirm_publisher``), Tell the owner and publishing take the same verdict, and it is the guest role's:
    both allowed for a barn manager here, both refused for a trainer here (not h1's own). The home role decides
    neither."""
    from fastapi import HTTPException
    from core import active_barn
    from core import owner_update_publication as publication
    monkeypatch.setitem(pub.PEOPLE, "mgr_b", {"role": home_role, "barn_id": "barn-other"})

    async def verdict(call):
        try:
            result = call()
            if hasattr(result, "__await__"):
                await result
            return "allowed"
        except HTTPException as refused:
            return refused.status_code

    async def check(db, as_):
        await pub._guest_manager(db, "mgr_b", role=guest_role)
        user = pub._person("mgr_b")
        await active_barn.apply_active_barn(db, user, pub.BARN)
        assert user["role"] == guest_role and user["home_role"] == home_role
        horse = await db.horses.find_one({"id": "h1"}, {"_id": 0})
        expected = "allowed" if guest_role == "barn_manager" else 403
        seen = {
            "tell_on_request": await verdict(lambda: publication.may_tell_the_owner(user, horse)),
            "publish_on_request": await verdict(lambda: publication.may_publish(user, horse)),
            "tell_at_commit": await verdict(lambda: publication.confirm_publisher(
                db, user, "h1", may=publication.may_tell_the_owner, hold=False)),
            "publish_at_commit": await verdict(lambda: publication.confirm_publisher(
                db, user, "h1", may=publication.may_publish, hold=False)),
        }
        assert seen == dict.fromkeys(seen, expected), seen
    pub._scenario(check)



# The fresh review of ed8b7a82 (finding 4): the evidence that an update with no recorded readers reached an owner
# (core/owner_update_publication._owner_since) reads the previous owner's fence for its date. Counting an owner-record
# link there would newly show such an update to someone who owns only through a record; it is evidence for an owner
# named on the horse only, as before this change.

@pytest.mark.requires_mongo
@pytest.mark.parametrize("through", ["directly", "owner_record"])
def test_an_update_with_no_recorded_readers_is_proven_to_reach_only_an_owner_named_on_the_horse(mongo, through):
    """h1 changed hands five days ago in a change naming own2 as its new owner. h1 now names own2 on its owner fields,
    or an owner record of the barn linked to own2. An update with no recorded readers, published two days ago, is
    proven to have reached own2 when h1 names them (the change in effect then names them, ``_new_owner_then``), and not
    when they own it only through the record: unchanged by this round."""
    from core import owner_update_publication as publication

    async def check(db, as_):
        await pub._bought(db, "own2", pub._ago(days=5))
        if through == "owner_record":
            await db.owners.insert_one({"id": "rec-own2", "barn_id": pub.BARN, "name": "Own2 record", "user_ids": ["own2"]})
            await db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "rec-own2"}})
        doc = {"id": "older", "horse_id": "h1", "barn_id": pub.BARN, "kind": "routine", "status": "published",
               "published_at": pub._ago(days=2)}
        assert await publication.reaches(db, doc, ["own2"]) is (through == "directly")
    pub._scenario(check)
