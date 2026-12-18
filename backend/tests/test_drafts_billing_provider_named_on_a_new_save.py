"""Add forms, PR 4 of 4: billing and provider references, and the decision drafts' request (the lead on #1700, 18 Dec
2026, 7825164368, item 2; on #2111, 7830347890, for the decision drafts).

Each of these barn-wide drafts named a record that could leave the person's reach: a service request that left the
barn (the decision drafts), an invoice that did (invoice send attempts), a payer or beneficiary (billing
responsibility), a program, agreement, payer or beneficiary (trainer billing), a horse or a message recipient (the
provider editors). Opening then answered 404 (or 403, 409) and the form was locked for every record. Now each is asked
only of a save that newly names it, as the horses and people are (PRs 2 and 3): never on opening, reading, export or
restore; each command still asks on submit.

The decision drafts and invoice send attempts run on the real app and MongoDB. Billing responsibility, trainer billing
and the provider editors run their recovery checks directly on MongoDB with the domain checks they call stubbed to
answer "lost" for chosen names: the domain checks themselves are unchanged and keep their own tests; what changed is
when they are asked. A record that depends on another (a trainer agreement on its program, a beneficiary on its payer,
a message recipient on its horse) is asked again when that other changes.

What each draft holds: typed words (a reason, a subject and message, a title, reviewed terms, a source reference),
dates, amounts and counts the person typed, the app's defaults, and ids they picked. A trainer's program name is filled
from their own program when they pick it. None holds barn-supplied content.
"""
from __future__ import annotations

import asyncio
import json
import os
import secrets
import uuid

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorClient

from core import input_recovery as recovery
from core.auth import create_token

BARN = "barn_billing_named"
ELSEWHERE = "barn_billing_elsewhere"
UNAVAILABLE = {"code": "recovery_denied", "message": "This recovery context is unavailable."}
REQUEST_GONE = {"code": "recovery_denied", "message": "This service request is unavailable."}


# ---- On the real app: the decision drafts and invoice send attempts ----

def h():
    return {"Authorization": f"Bearer {create_token('mgr', 'barn_manager', BARN)}"}


def seed(db):
    db.barns.insert_many([{"id": BARN, "name": "Billing Barn", "status": "active", "timezone": "UTC"},
                          {"id": ELSEWHERE, "name": "Elsewhere", "status": "active", "timezone": "UTC"}])
    db.users.insert_one({"id": "mgr", "email": "mgr@example.test", "full_name": "Mgr", "role": "barn_manager",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active"})
    db.horses.insert_one({"id": "h2", "barn_id": BARN, "name": "Two", "status": "active", "owner_user_id": "o"})
    db.service_requests.insert_many([
        {"id": rid, "barn_id": barn, "horse_id": "h2", "type": "farrier", "status": "pending"}
        for rid, barn in (("sr1", BARN), ("sr2", BARN), ("sr9", ELSEWHERE))])
    db.invoices.insert_many([{"id": iid, "barn_id": barn, "status": "draft"}
                             for iid, barn in (("inv1", BARN), ("inv2", BARN), ("inv9", ELSEWHERE))])


def moves(collection, rid):
    return lambda db: db[collection].update_one({"id": rid}, {"$set": {"barn_id": ELSEWHERE}})


DECISION = {"adapter": "service_decision_portal", "subject_id": BARN, "source_version": "everyday-editor:v1"}
SENDS = {"adapter": "invoice_send_attempts"}
# context, a name good now, how it is lost, a name never good here, the draft around it, the refusal.
CASES = {
    "decision": (DECISION, "sr1", moves("service_requests", "sr1"), "sr9",
                 lambda v, words: {"form": {"target_id": v, "reason": words}}, REQUEST_GONE),
    "send-attempts": (SENDS, "inv1", moves("invoices", "inv1"), "inv9",
                      lambda v, words: {"attempts": {v: {"request_id": f"send-{v}-0001", "due_date": words}}},
                      UNAVAILABLE),
}
WORDS = {"decision": ("Booked elsewhere", "Not this week", "Someone never here"),
         "send-attempts": ("2026-12-31", "2027-01-15", "2027-02-01")}


def open_form(client, context):
    return client.post("/api/recovery-drafts/open", headers=h(), json=context)


def reopened(client, context):
    response = open_form(client, context)
    assert response.status_code == 200, response.text
    return response.json()


def save(client, opened, payload):
    nonce = secrets.token_bytes(12)
    aad = recovery.canonical({**opened["binding"], "revision": opened["revision"] + 1})
    cipher = AESGCM(recovery.unb64(opened["key_b64"])).encrypt(nonce, recovery.canonical(payload), aad)
    return client.put(f"/api/recovery-drafts/{opened['draft_id']}", headers=h(), json={
        "expected_revision": opened["revision"], "write_id": f"w-{secrets.token_hex(4)}",
        "nonce_b64": recovery.b64(nonce), "ciphertext_b64": recovery.b64(cipher)})


def snapshot(opened):
    snap = opened["snapshot"]
    aad = recovery.canonical({**opened["binding"], "revision": snap["revision"]})
    plain = AESGCM(recovery.unb64(opened["key_b64"])).decrypt(
        recovery.unb64(snap["nonce_b64"]), recovery.unb64(snap["ciphertext_b64"]), aad)
    return json.loads(plain)


def locked(client, db, case):
    context, good, lose, _never, build, _refusal = CASES[case]
    payload = build(good, WORDS[case][0])
    first = save(client, reopened(client, context), payload)
    assert first.status_code == 200, first.text
    lose(db)
    return context, payload


@pytest.mark.parametrize("case", CASES)
def test_a_draft_naming_a_record_that_left_still_opens_with_its_words(client, isolated_app_database, case):
    seed(isolated_app_database)
    context, payload = locked(client, isolated_app_database, case)
    response = open_form(client, context)
    assert response.status_code == 200, response.text   # the lock was a 404 here
    assert snapshot(response.json()) == payload


@pytest.mark.parametrize("case", CASES)
def test_the_draft_can_be_changed_while_it_keeps_naming_it(client, isolated_app_database, case):
    seed(isolated_app_database)
    context, _ = locked(client, isolated_app_database, case)
    _c, good, _l, _n, build, _r = CASES[case]
    changed = save(client, reopened(client, context), build(good, WORDS[case][1]))
    assert changed.status_code == 200, changed.text


@pytest.mark.parametrize("case", CASES)
def test_a_save_that_newly_names_a_record_not_here_is_refused(client, isolated_app_database, case):
    seed(isolated_app_database)
    context, _ = locked(client, isolated_app_database, case)
    _c, _g, _l, never, build, refusal = CASES[case]
    refused = save(client, reopened(client, context), build(never, WORDS[case][2]))
    assert (refused.status_code, refused.json().get("detail")) == (404, refusal)


@pytest.mark.parametrize("case", CASES)
def test_the_first_save_naming_a_record_not_here_is_refused(client, isolated_app_database, case):
    seed(isolated_app_database)
    context, _g, _l, never, build, refusal = CASES[case]
    first = save(client, reopened(client, context), build(never, WORDS[case][2]))
    assert (first.status_code, first.json().get("detail")) == (404, refusal)


@pytest.mark.parametrize("case", CASES)
def test_export_and_restore_do_not_ask_the_record(client, isolated_app_database, case):
    seed(isolated_app_database)
    context, payload = locked(client, isolated_app_database, case)
    row = reopened(client, context)
    exported = client.get(f"/api/recovery-drafts/{row['draft_id']}/export", headers=h())
    assert exported.status_code == 200, exported.text
    assert exported.json()["input"] == payload
    if case == "send-attempts":
        return   # a draft holding send attempts is not discarded (its sends are held), so it is never restored
    assert client.delete(f"/api/recovery-drafts/{row['draft_id']}", headers=h(),
                         params={"expected_revision": row["revision"]}).status_code == 200
    gone = client.get("/api/recovery-drafts/catalogue", headers=h(), params={"state": "discarded"}).json()["items"]
    discarded = next(item for item in gone if item["draft_id"] == row["draft_id"])
    restored = client.post(f"/api/recovery-drafts/{row['draft_id']}/restore", headers=h(),
                           json={"expected_revision": discarded["revision"]})
    assert restored.status_code == 200, restored.text
    assert snapshot(reopened(client, context)) == payload


# ---- Directly on MongoDB, domain checks stubbed: billing responsibility, trainer billing, provider editors ----

ACTOR = {"id": "mgr", "barn_id": BARN, "role": "barn_manager"}
TRAINER = {"id": "tr", "barn_id": BARN, "role": "trainer"}
PROVIDER = {"id": "pv", "barn_id": BARN, "role": "service_provider"}


def direct(run):
    async def go():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=3000)
        store = client["es_billing_named_" + uuid.uuid4().hex[:10]]
        try:
            await store.horses.insert_many([{"id": "hb", "barn_id": BARN}, {"id": "hb2", "barn_id": BARN},
                                            {"id": "h9", "barn_id": ELSEWHERE}])
            await store.trainer_billing_agreements.insert_many([
                {"id": "ag1", "barn_id": BARN, "program_id": "pg1", "status": "active"},
                {"id": "ag2", "barn_id": BARN, "program_id": "pg2", "status": "active"}])
            return await run(store)
        finally:
            await client.drop_database(store.name)
            client.close()
    return asyncio.run(go())


@pytest.fixture
def lost(monkeypatch):
    """The names the stubbed domain checks answer as lost (as their real checks would after a removal or end)."""
    names = set()
    from core import billing_responsibility, provider_messaging, recovery_provider_editors, trainer_billing_authority

    async def adult(db, user, payer_id):
        if payer_id in names:
            raise HTTPException(409, "The payer must confirm adult billing age eligibility and be available here")

    async def owner(db, user, program_id, **_):
        if program_id in names:
            raise HTTPException(404, "Program unavailable")

    async def beneficiary(db, user, payer_id, kind, subject_id, **_):
        if subject_id in names or payer_id in names:
            raise HTTPException(404, "Service beneficiary unavailable")

    async def trainer(db, user):
        return None

    async def horse_access(db, user, horse_id):
        if horse_id in names:
            raise HTTPException(403, "Horse access unavailable")

    async def recipients(db, user, horse_id):
        return {"recipient_ids": [] if horse_id == "hb2" else [r for r in ("r1", "r2") if r not in names]}

    monkeypatch.setattr(billing_responsibility, "require_adult", adult)
    monkeypatch.setattr(trainer_billing_authority, "require_program_owner", owner)
    monkeypatch.setattr(trainer_billing_authority, "subject", beneficiary)
    monkeypatch.setattr(trainer_billing_authority, "require_trainer", trainer)
    monkeypatch.setattr(recovery_provider_editors, "require_provider_horse_access", horse_access)
    monkeypatch.setattr(provider_messaging, "recipients_for_horse", recipients)
    return names


# adapter, the actor, the draft as saved, the name then lost, a change that keeps it, a change that names a lost one.
DIRECT = {
    "responsibility-payer": ("billing_responsibility", ACTOR,
                             {"form": {"payer_user_id": "p1", "subject": "horse:hb", "reviewed_terms": "Board"}}, "p1",
                             {"reviewed_terms": "Board and hay"}, {"payer_user_id": "p9"}),
    "responsibility-subject": ("billing_responsibility", ACTOR,
                               {"form": {"payer_user_id": "p1", "subject": "horse:hb", "reviewed_terms": "Board"}},
                               "horse:hb", {"reviewed_terms": "Board and hay"}, {"subject": "horse:h9"}),
    "trainer-program": ("trainer_billing_binding", TRAINER,
                        {"form": {"program_id": "pg1", "program_name": "Jumpers", "reviewed_terms": "Weekly"}}, "pg1",
                        {"reviewed_terms": "Weekly lessons"}, {"program_id": "pg9"}),
    "trainer-agreement": ("trainer_billing_binding", TRAINER,
                          {"form": {"program_id": "pg1", "agreement_id": "ag1", "reviewed_terms": "Weekly"}}, "ag1",
                          {"reviewed_terms": "Weekly lessons"}, {"agreement_id": "ag9"}),
    "trainer-payer": ("trainer_billing_binding", TRAINER,
                      {"form": {"payer_user_id": "p1", "subject": "horse:hb", "reviewed_terms": "Weekly"}}, "p1",
                      {"reviewed_terms": "Weekly lessons"}, {"payer_user_id": "p9"}),
    "provider-reminder-horse": ("provider_reminder_editor", PROVIDER,
                                {"form": {"horse_id": "hb", "kind": "farrier", "interval_days": "42"}}, "hb",
                                {"interval_days": "35"}, {"horse_id": "h9"}),
    "provider-document-horse": ("provider_document_editor", PROVIDER,
                                {"form": {"horse_id": "hb", "kind": "invoice", "title": "Shoeing"}}, "hb",
                                {"title": "Shoeing, front"}, {"horse_id": "h9"}),
    "provider-message-recipient": ("provider_message_editor", PROVIDER,
                                   {"form": {"horse_id": "hb", "to_user_id": "r1", "subject": "Hi", "body": "Due"}},
                                   "r1", {"body": "Due Friday"}, {"to_user_id": "r9"}),
}


def lose(names, store, case, name):
    """A trainer agreement is lost by ending it; a billing subject by its horse leaving; the rest through the stubs."""
    if case == "trainer-agreement":
        return store.trainer_billing_agreements.update_one({"id": name}, {"$set": {"status": "ended"}})
    if case == "responsibility-subject":
        return store.horses.update_one({"id": "hb"}, {"$set": {"barn_id": ELSEWHERE}})
    names.add(name)
    return None


def with_form(payload, change):
    return {**payload, "form": {**payload["form"], **change}}


@pytest.mark.usefixtures("_require_mongo")
@pytest.mark.parametrize("case", DIRECT)
def test_a_billing_or_provider_draft_naming_a_lost_record_still_opens(lost, case):
    adapter, actor, payload, name, *_ = DIRECT[case]

    async def run(store):
        row = {"barn_id": BARN, "adapter": adapter}
        await recovery.refuse_a_new_name(store, actor, row, {}, payload)   # saved while it was good
        pending = lose(lost, store, case, name)
        if pending is not None:
            await pending
        try:
            await recovery.validate_subject_fields(store, actor, row, payload)   # opening: the lock raised here
        except HTTPException as refused:
            pytest.fail(f"opening the draft was refused ({refused.status_code}): the lock")
    direct(run)


@pytest.mark.usefixtures("_require_mongo")
@pytest.mark.parametrize("case", DIRECT)
def test_a_billing_or_provider_draft_keeps_a_lost_name_and_refuses_a_new_lost_one(lost, case):
    adapter, actor, payload, name, keep, anew = DIRECT[case]

    async def run(store):
        row = {"barn_id": BARN, "adapter": adapter}
        pending = lose(lost, store, case, name)
        if pending is not None:
            await pending
        lost.update({"p9", "pg9", "h9", "r9"})
        await recovery.refuse_a_new_name(store, actor, row, payload, with_form(payload, keep))
        with pytest.raises(HTTPException) as refused:
            await recovery.refuse_a_new_name(store, actor, row, payload, with_form(payload, anew))
        assert refused.value.status_code in (403, 404, 409)
        with pytest.raises(HTTPException):
            await recovery.refuse_a_new_name(store, actor, row, {}, payload)   # a first save naming the lost one
    direct(run)


@pytest.mark.usefixtures("_require_mongo")
@pytest.mark.parametrize("change, refused", [
    ({"program_id": "pg2"}, True),             # a new program: its agreement is asked again (ag1 is pg1's)
    ({"payer_user_id": "p2"}, True),           # a new payer: the beneficiary is asked again (hb is lost)
    ({"reviewed_terms": "Changed"}, False),    # neither: nothing is asked again
])
def test_a_trainer_agreement_or_beneficiary_is_asked_again_when_what_it_depends_on_changes(lost, change, refused):
    payload = {"form": {"program_id": "pg1", "agreement_id": "ag1", "payer_user_id": "p1", "subject": "horse:hb",
                        "reviewed_terms": "Weekly"}}

    async def run(store):
        row = {"barn_id": BARN, "adapter": "trainer_billing_binding"}
        lost.add("hb")   # the beneficiary is lost for any payer
        changed = with_form(payload, change)
        if refused:
            with pytest.raises(HTTPException):
                await recovery.refuse_a_new_name(store, TRAINER, row, payload, changed)
        else:
            await recovery.refuse_a_new_name(store, TRAINER, row, payload, changed)
    direct(run)


@pytest.mark.usefixtures("_require_mongo")
def test_a_provider_message_recipient_is_asked_again_when_the_horse_changes(lost):
    """r1 is a recipient for hb, none is for hb2: keeping r1 while moving to hb2 is refused, as before (403)."""
    payload = {"form": {"horse_id": "hb", "to_user_id": "r1", "subject": "Hi", "body": "Due"}}

    async def run(store):
        row = {"barn_id": BARN, "adapter": "provider_message_editor"}
        with pytest.raises(HTTPException) as refused:
            await recovery.refuse_a_new_name(store, PROVIDER, row, payload, with_form(payload, {"horse_id": "hb2"}))
        assert refused.value.status_code == 403
    direct(run)


@pytest.mark.usefixtures("_require_mongo")
def test_a_newly_named_agreement_asks_that_the_trainer_still_owns_its_program(lost):
    """A draft keeping a program the trainer has since lost may not newly name one of its agreements."""
    payload = {"form": {"program_id": "pg1", "agreement_id": "", "reviewed_terms": "Weekly"}}

    async def run(store):
        row = {"barn_id": BARN, "adapter": "trainer_billing_binding"}
        lost.add("pg1")
        with pytest.raises(HTTPException) as refused:
            await recovery.refuse_a_new_name(store, TRAINER, row, payload, with_form(payload, {"agreement_id": "ag1"}))
        assert refused.value.status_code == 404
    direct(run)
