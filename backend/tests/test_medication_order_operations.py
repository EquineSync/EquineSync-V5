"""FF-10-R010 PR 1 (plan #1700): a medication order carries a request id, behind CARE_ORDER_OPERATIONS_ENABLED.

A retry with the same request id returns the one original order, and only after the person's authority for the horse
is decided again, as the first write decided it: someone who has since lost the horse learns nothing from a retry. The
same request id for other input, another horse or another barn is refused. Each person's request ids are their own.
The horse profile's order form keeps a private draft (core/input_recovery, adapter "medication_order"), offered only
where the write would succeed. With the switch off, a request id changes nothing. Real app and MongoDB."""
from __future__ import annotations

import asyncio
import json
import os

import pytest
from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorClient

from core import input_recovery as recovery
from core.retained_archive import NOT_ARCHIVED   # the old barn's removal archives its orders (#2298)
from core import medication_orders as orders
from test_c103_minor_owner_writes import BARN, _headers
from test_input_recovery import encrypted
from test_medication_order_authors import ORDER, barn  # noqa: F401  (barn is a fixture)

RID = "order-retry-0001"
OPERATIONS_ENV = "CARE_ORDER_OPERATIONS_ENABLED"


@pytest.fixture
def ops(barn, monkeypatch):
    monkeypatch.setenv(OPERATIONS_ENV, "1")
    return barn


@pytest.fixture
def ops_off(barn, monkeypatch):
    """The switch off whatever the shell exports (CodeRabbit on #2056): the barn fixture sets only C55's switch."""
    monkeypatch.delenv(OPERATIONS_ENV, raising=False)
    return barn


def _post(client, uid, role, horse="h_adult", request_id=RID, **fields):
    body = {"horse_id": horse, **ORDER, **fields}
    if request_id is not None:
        body["request_id"] = request_id
    return client.post("/api/medications", headers=_headers(uid, role), json=body)


def _audits(db):
    return db.audit_log.count_documents({"action": "medication.order_created"})


# --- the switch ------------------------------------------------------------------------------------------------------

def test_with_the_switch_off_a_request_id_changes_nothing(client, ops_off):
    barn = ops_off
    first, again = _post(client, "manager", "barn_manager"), _post(client, "manager", "barn_manager")
    assert first.status_code == again.status_code == 200, (first.text, again.text)
    assert first.json()["id"] != again.json()["id"]   # as today: a retry is a second order
    assert barn.medications.count_documents({}) == 2 and _audits(barn) == 2
    for row in barn.medications.find({}, {"_id": 0}):
        assert not {"request_id", "request_fingerprint"} & set(row)
    assert not {"request_id", "request_fingerprint"} & set(first.json())


def test_with_the_switch_off_an_unusable_request_id_is_ignored_as_today(client, ops_off):
    made = _post(client, "manager", "barn_manager", request_id="x")
    assert made.status_code == 200, made.text


def test_with_the_switch_off_the_probe_answers_as_today(client, ops_off, monkeypatch):
    monkeypatch.setenv(orders.QUICK_ENTRY_ENV, "1")
    answer = client.get("/api/care/order-entry", params={"horse_id": "h_adult"}, headers=_headers("manager", "barn_manager"))
    assert answer.status_code == 200 and "operations" not in answer.json()


def _ask(client, uid="manager", role="barn_manager"):
    return client.get("/api/care/order-entry", params={"horse_id": "h_adult"}, headers=_headers(uid, role)).json()


def test_the_probe_says_the_form_keeps_its_request_where_the_switch_is_on(client, drafts):
    assert _ask(client)["operations"] is True
    assert _ask(client, "groom", "groom") == {"can_order": False}   # a refusal says nothing more


@pytest.mark.parametrize("setting,value", [("INPUT_RECOVERY_ENABLED", "false"), ("INPUT_RECOVERY_KEYRING_JSON", "{}")])
def test_without_working_private_drafts_the_form_is_offered_as_before(client, drafts, monkeypatch, setting, value):
    """The form keeps its save in a private draft before sending it; where drafts aren't configured it would never send.
    So it isn't told to: it works as it does with the switch off. The write still honours a request id."""
    monkeypatch.setenv(setting, value)
    answer = _ask(client)
    assert answer["can_order"] is True and "operations" not in answer


# --- one order per request -------------------------------------------------------------------------------------------

@pytest.mark.parametrize("uid,role,horse", [
    ("manager", "barn_manager", "h_adult"), ("coach", "trainer", "h_adult"), ("vet", "veterinarian", "h_adult"),
    ("adult", "horse_owner", "h_adult"), ("guardian", "parent", "h_minor"),
])
def test_a_retry_returns_the_one_original_order(client, ops, uid, role, horse):
    first = _post(client, uid, role, horse)
    assert first.status_code == 200, first.text
    again = _post(client, uid, role, horse)
    assert again.status_code == 200, again.text
    assert again.json() == first.json()
    assert ops.medications.count_documents({}) == 1 and _audits(ops) == 1
    stored = ops.medications.find_one({"id": first.json()["id"]}, {"_id": 0})
    assert stored["request_id"] == RID and stored["created_by_user_id"] == uid
    assert "request_fingerprint" not in stored and "request_fingerprint" not in first.json()   # the order is its own proof


def test_a_retry_with_the_same_words_entered_differently_is_the_same_order(client, ops):
    first = _post(client, "manager", "barn_manager", route="IV")
    again = _post(client, "manager", "barn_manager", route=" IV ", dosage=" 1 g ")
    assert again.status_code == 200, again.text
    assert again.json() == first.json() and ops.medications.count_documents({}) == 1


def test_a_retry_spanning_a_stricter_dose_rule_still_returns_its_order(client, ops, monkeypatch):
    """A save sent before a deploy and retried after it is the same save: the order it made is found before today's dose
    rule is applied, and the rule still decides every new order."""
    import re
    first = _post(client, "manager", "barn_manager")
    monkeypatch.setattr(orders, "MEDICATION_DOSAGE_RE", re.compile(r"^\s*\d+\s*mg\s*$", re.IGNORECASE))
    again = _post(client, "manager", "barn_manager")
    assert again.status_code == 200, again.text
    assert again.json() == first.json()
    assert _post(client, "manager", "barn_manager", request_id="order-retry-0002").status_code == 422
    assert ops.medications.count_documents({}) == 1


def test_a_retry_spanning_a_new_order_field_still_returns_its_order(client, ops, monkeypatch):
    """A deploy that adds an order field, filled in on every new save, doesn't make a retry another order: which save it
    is reads a fixed list of fields, the same on the order made before as on the save sent again."""
    first = _post(client, "manager", "barn_manager")
    body = orders._order_body

    class _Later:   # the order a later deploy makes: one more field, with a value
        def __init__(self, inner):
            self.inner = inner

        def model_dump(self):
            return {**self.inner.model_dump(), "given_by": "barn staff"}
    monkeypatch.setattr(orders, "ORDER_FIELDS", orders.ORDER_FIELDS + ("given_by",))
    monkeypatch.setattr(orders, "_order_body", lambda horse_id, fields: _Later(body(horse_id, fields)))
    again = _post(client, "manager", "barn_manager")
    assert again.status_code == 200, again.text
    assert again.json() == first.json() and ops.medications.count_documents({}) == 1


def test_every_order_field_decides_which_save_a_retry_is():
    """The fixed list a retry is compared on holds every field an order has: a field added to orders and not to it would
    let a request id return an order that differs in that field. Adding one is a decision (and a FINGERPRINT_VERSION)."""
    assert {"horse_id", *orders.ORDER_FIELDS} == set(orders.FINGERPRINT_FIELDS)


def test_c55_off_barn_staff_retry_as_well(client, ops, monkeypatch):
    monkeypatch.delenv(orders.AUTHORS_ENV)
    first, again = _post(client, "groom", "groom"), _post(client, "groom", "groom")
    assert first.status_code == again.status_code == 200, (first.text, again.text)
    assert again.json() == first.json() and ops.medications.count_documents({}) == 1


# --- authority is decided again before anything is returned ----------------------------------------------------------

@pytest.mark.parametrize("uid,role,change,status", [
    ("manager", "barn_manager", ("horses", {"id": "h_adult"}, {"removed_custodian_user_ids": ["removed_manager", "manager"]}), 404),
    ("adult", "horse_owner", ("horses", {"id": "h_adult"}, {"owner_id": "buyer"}), 404),
    ("vet", "veterinarian", ("horse_access_grants", {"id": "g_vet"}, {"status": "revoked"}), 404),
    ("coach", "trainer", ("horses", {"id": "h_adult"}, {"trainer_id": "other_coach"}), 403),
    ("vet", "veterinarian", ("barns", {"id": BARN}, {"status": "disabled"}), 403),
])
def test_a_retry_by_someone_who_lost_the_horse_returns_nothing(client, ops, uid, role, change, status):
    first = _post(client, uid, role)
    assert first.status_code == 200, first.text
    collection, query, values = change
    ops[collection].update_one(query, {"$set": values})
    again = _post(client, uid, role)
    assert again.status_code == status, again.text
    assert first.json()["id"] not in again.text and "Bute" not in again.text
    assert ops.medications.count_documents({}) == 1 and _audits(ops) == 1


def test_c55_off_a_retry_by_someone_no_longer_barn_staff_returns_nothing(client, ops, monkeypatch):
    monkeypatch.delenv(orders.AUTHORS_ENV)
    first = _post(client, "groom", "groom")
    assert first.status_code == 200, first.text
    ops.users.update_one({"id": "groom"}, {"$set": {"role": "rider"}})   # the same account, now a rider
    again = _post(client, "groom", "rider")
    assert again.status_code == 403 and first.json()["id"] not in again.text
    assert ops.medications.count_documents({}) == 1


# --- the same request id for something else --------------------------------------------------------------------------

@pytest.mark.parametrize("change", [{"dosage": "2 g"}, {"name": "Banamine"}, {"frequency": "twice daily"},
                                    {"route": "oral"}, {"times": ["08:00"]}, {"notes": "with feed"},
                                    {"horse": "h_minor"}])
def test_the_same_request_id_for_another_order_is_refused(client, ops, change):
    first = _post(client, "manager", "barn_manager")
    assert first.status_code == 200, first.text
    horse = change.pop("horse", "h_adult")
    refused = _post(client, "manager", "barn_manager", horse=horse, **change)
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"] == {"code": "medication_request_reused", "message": orders.REQUEST_REUSED}
    assert first.json()["id"] not in refused.text
    assert ops.medications.count_documents({}) == 1 and _audits(ops) == 1
    assert ops.medications.find_one({"id": first.json()["id"]}, {"_id": 0})["dosage"] == "1 g"


def test_a_retry_after_the_horse_moved_barns_is_refused_not_repeated(client, ops):
    first = _post(client, "adult", "horse_owner")   # the owner side follows the horse
    assert first.status_code == 200, first.text
    ops.horses.update_one({"id": "h_adult"}, {"$set": {"barn_id": "barn_c103_b"}})
    refused = _post(client, "adult", "horse_owner")
    assert (refused.status_code, refused.json()["detail"]) == (
        409, {"code": "medication_request_other_barn", "message": orders.REQUEST_OTHER_BARN, "moved_copy": False})
    assert first.json()["id"] not in refused.text and ops.medications.count_documents({}) == 1


def test_each_persons_request_ids_are_their_own(client, ops):
    mine, theirs = _post(client, "manager", "barn_manager"), _post(client, "coach", "trainer")
    assert mine.status_code == theirs.status_code == 200, (mine.text, theirs.text)
    assert mine.json()["id"] != theirs.json()["id"] and ops.medications.count_documents({}) == 2
    assert _post(client, "manager", "barn_manager").json() == mine.json()


@pytest.mark.parametrize("request_id", ["short", "x" * 129, "has a space in it", "slash/in/the/id", 12345678, ["order-retry-0001"]])
def test_an_unusable_request_id_is_refused(client, ops, request_id):
    refused = _post(client, "manager", "barn_manager", request_id=request_id)
    assert (refused.status_code, refused.json()["detail"]) == (422, orders.REQUEST_ID_INVALID)
    assert ops.medications.count_documents({}) == 0


def test_without_a_request_id_each_save_is_its_own_order(client, ops):
    first, again = _post(client, "manager", "barn_manager", request_id=None), _post(client, "manager", "barn_manager", request_id=None)
    assert first.json()["id"] != again.json()["id"] and ops.medications.count_documents({}) == 2
    assert "request_id" not in ops.medications.find_one({"id": first.json()["id"]})


def _core(db, *calls, wrap=None):
    async def go():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        handle = wrap(mongo[db.name]) if wrap else mongo[db.name]
        try:
            async def one(actor, request_id, fields=ORDER):
                try:
                    return await orders.create_medication_order(handle, actor, horse={"id": "h_adult"}, fields=dict(fields),
                                                                request_id=request_id)
                except Exception as error:   # noqa: BLE001 - a refusal or a crash is an outcome the test reads
                    return error
            return await asyncio.gather(*(one(*call) for call in calls))
        finally:
            mongo.close()
    return asyncio.run(go())


MANAGER = {"id": "manager", "role": "barn_manager", "barn_id": BARN, "full_name": "manager"}


def test_two_retries_at_once_make_one_order(client, ops):
    outcomes = _core(ops, *[(MANAGER, RID)] * 4)
    assert all(isinstance(o, dict) for o in outcomes), outcomes
    assert len({o["id"] for o in outcomes}) == 1
    assert ops.medications.count_documents({}) == 1 and _audits(ops) == 1


def test_two_different_orders_at_once_under_one_request_id_make_one(client, ops):
    outcomes = _core(ops, (MANAGER, RID, ORDER), (MANAGER, RID, {**ORDER, "dosage": "2 g"}),
                     (MANAGER, RID, ORDER), (MANAGER, RID, {**ORDER, "dosage": "2 g"}))
    made = [o for o in outcomes if isinstance(o, dict)]
    refused = [o for o in outcomes if not isinstance(o, dict)]
    assert made and refused, outcomes
    assert len({o["id"] for o in made}) == 1 and len({o["dosage"] for o in made}) == 1
    assert all(isinstance(o, HTTPException) and o.status_code == 409 and o.detail["code"] == "medication_request_reused"
               for o in refused), refused
    assert ops.medications.count_documents({}) == 1 and _audits(ops) == 1


def test_a_request_id_and_a_source_together_are_a_callers_bug(client, ops):
    async def go():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            await orders.create_medication_order(mongo[ops.name], MANAGER, horse={"id": "h_adult"}, fields=dict(ORDER),
                                                 source={"kind": "provider_recommendation", "id": "r", "provider_user_id": "v"},
                                                 request_id=RID)
        finally:
            mongo.close()
    with pytest.raises(ValueError):
        asyncio.run(go())
    assert ops.medications.count_documents({}) == 0


def test_without_its_index_a_request_is_refused_not_written_twice(client, ops, monkeypatch):
    monkeypatch.setattr(orders, "_request_index_ready", set(), raising=False)

    class NoIndex:
        def __init__(self, db):
            self._db = db

        def __getattr__(self, name):
            target = getattr(self._db, name)
            if name != "medications":
                return target

            class Medications:
                def __getattr__(self, attr):
                    return getattr(target, attr)

                async def create_index(self, *args, **kwargs):
                    raise RuntimeError("no index")
            return Medications()

        def __getitem__(self, name):
            return self.__getattr__(name)

    (outcome,) = _core(ops, (MANAGER, RID), wrap=NoIndex)
    assert isinstance(outcome, HTTPException) and outcome.status_code == 503
    assert ops.medications.count_documents({}) == 0


# --- the order form's private draft ----------------------------------------------------------------------------------

@pytest.fixture
def drafts(ops, monkeypatch):
    monkeypatch.setenv(orders.QUICK_ENTRY_ENV, "1")
    monkeypatch.setenv("INPUT_RECOVERY_ENABLED", "true")
    monkeypatch.setenv("INPUT_RECOVERY_ACTIVE_KEY_ID", "test-v1")
    monkeypatch.setenv("INPUT_RECOVERY_KEYRING_JSON", json.dumps({"test-v1": recovery.b64(bytes(range(32)))}))
    monkeypatch.setenv("INPUT_RECOVERY_RETENTION_POLICY_ID", "test-only-not-production-authority")
    return ops


def _open(client, uid, role, horse="h_adult", **context):
    return client.post("/api/recovery-drafts/open", headers=_headers(uid, role),
                       json={"adapter": "medication_order", "subject_id": horse, **context})


FORM = {"name": "Bute", "dosage": "1 g", "frequency": "daily", "route": "", "times": ["08:00", ""]}
PENDING = {"state": "unknown", "request_id": RID, "body": {"name": "Bute", "dosage": "1 g", "frequency": "daily",
                                                           "route": None, "times": ["08:00"]}}


def _put(client, uid, role, opened, payload, **kwargs):
    return client.put(f'/api/recovery-drafts/{opened["draft_id"]}', headers=_headers(uid, role),
                      json=encrypted(opened, payload, **kwargs))


@pytest.mark.parametrize("uid,role,horse", [("manager", "barn_manager", "h_adult"), ("vet", "veterinarian", "h_adult"),
                                            ("guardian", "parent", "h_minor")])
def test_an_order_author_keeps_a_private_draft_with_its_pending_request(client, drafts, uid, role, horse):
    opened = _open(client, uid, role, horse)
    assert opened.status_code == 200, opened.text
    saved = _put(client, uid, role, opened.json(), {"form": FORM, "submission": PENDING})
    assert saved.status_code == 200, saved.text
    route = f'/api/recovery-drafts/{opened.json()["draft_id"]}'
    assert client.get(route, headers=_headers(uid, role)).status_code == 200
    discard = client.delete(route, params={"expected_revision": 1}, headers=_headers(uid, role))
    assert discard.status_code == 409   # an order whose save is unconfirmed is never thrown away unchecked
    assert drafts.medications.count_documents({}) == 0   # a draft writes no order


@pytest.mark.parametrize("uid,role,horse", [("groom", "groom", "h_adult"), ("removed_manager", "barn_manager", "h_adult"),
                                            ("minor", "horse_owner", "h_minor"), ("stranger", "parent", "h_adult"),
                                            ("manager", "barn_manager", "no-such-horse")])
def test_no_draft_where_the_write_would_be_refused(client, drafts, uid, role, horse):
    refused = _open(client, uid, role, horse)
    assert refused.status_code == 404, refused.text
    assert drafts.private_input_recovery.count_documents({}) == 0


@pytest.mark.parametrize("switch", [OPERATIONS_ENV, orders.QUICK_ENTRY_ENV])
def test_no_draft_while_either_switch_is_off_and_the_answer_is_as_before(client, drafts, monkeypatch, switch):
    monkeypatch.delenv(switch)
    refused = _open(client, "manager", "barn_manager")
    assert (refused.status_code, refused.json()["detail"]["code"]) == (422, "recovery_adapter_unknown")   # as an unknown form
    assert drafts.private_input_recovery.count_documents({}) == 0


def test_c55_off_the_draft_follows_barn_staff_as_the_write_does(client, drafts, monkeypatch):
    monkeypatch.delenv(orders.AUTHORS_ENV)
    assert _open(client, "groom", "groom").status_code == 200
    assert _open(client, "adult", "horse_owner").status_code == 404


def test_no_draft_in_a_barn_dunning_holds_read_only(client, drafts, monkeypatch):
    from core import dunning
    monkeypatch.setattr(dunning, "read_only_enabled", lambda: True)
    drafts.barns.update_one({"id": BARN}, {"$set": {"dunning_read_only": True}})
    assert _open(client, "manager", "barn_manager").status_code in (403, 404)
    assert drafts.private_input_recovery.count_documents({}) == 0


def test_the_draft_is_withheld_once_the_person_loses_the_horse(client, drafts):
    opened = _open(client, "manager", "barn_manager").json()
    assert _put(client, "manager", "barn_manager", opened, {"form": FORM}).status_code == 200
    drafts.horses.update_one({"id": "h_adult"}, {"$set": {"removed_custodian_user_ids": ["manager"]}})
    assert client.get(f'/api/recovery-drafts/{opened["draft_id"]}', headers=_headers("manager", "barn_manager")).status_code == 404


def test_the_draft_is_bound_to_the_horse_alone(client, drafts):
    for context in ({"record_id": "m-1"}, {"source_version": "v1"}):
        refused = _open(client, "manager", "barn_manager", **context)
        assert (refused.status_code, refused.json()["detail"]["code"]) == (422, "recovery_context_invalid"), refused.text
    assert drafts.private_input_recovery.count_documents({}) == 0


@pytest.mark.parametrize("payload", [
    {"form": {**FORM, "horse_id": "h_minor"}},                                  # the horse is the draft's subject
    {"form": {**FORM, "prescribing_vet": "Dr"}},                                 # not a field this form has
    {"submission": {**PENDING, "horse_id": "h_minor"}},
    {"submission": {**PENDING, "body": {**PENDING["body"], "horse_id": "h_minor"}}},
    {"submission": {**PENDING, "body": {**PENDING["body"], "request_id": "another-0001"}}},
    {"submission": {**PENDING, "request_id": "short"}},
    {"submission": {**PENDING, "request_id": 12345678}},
    {"submission": {**PENDING, "state": "done"}},
    {"submission": {"state": "unknown", "body": PENDING["body"]}},              # a pending save needs its request id
    {"pendingCreate": {"request_id": RID}},
    # CodeRabbit on #2056 (finding 4): each value is the form's own text, and a pending save holds what its POST needs.
    {"form": {**FORM, "name": {"text": "Bute"}}},
    {"form": {**FORM, "dosage": 1}},
    {"form": {**FORM, "route": ["IV"]}},
    {"form": {**FORM, "times": "08:00"}},
    {"form": {**FORM, "times": ["08:00", 8]}},
    {"form": {**FORM, "name": "B" * 121}},
    {"submission": {**PENDING, "body": {}}},
    {"submission": {**PENDING, "body": {key: value for key, value in PENDING["body"].items() if key != "frequency"}}},
    {"submission": {**PENDING, "body": {**PENDING["body"], "name": 5}}},
    {"submission": {**PENDING, "body": {**PENDING["body"], "name": "  "}}},
    {"submission": {**PENDING, "body": {**PENDING["body"], "route": 5}}},
    {"submission": {**PENDING, "body": {**PENDING["body"], "times": [None]}}},
    {"submission": {**PENDING, "body": None}},
])
def test_the_draft_keeps_only_the_forms_own_fields(client, drafts, payload):
    opened = _open(client, "manager", "barn_manager").json()
    refused = _put(client, "manager", "barn_manager", opened, payload)
    assert refused.status_code == 422, refused.text


# --- the user's answers of 15 Dec (#1700): a request's record outlives the order the old barn deletes, and a retry ---
# --- after a move says whether the horse's new barn holds the copy the move carried, so the form can offer it.   ---
DEST = "barn_c103_b"
MOVE = "move_r010_pr1"
NOW = "2026-12-15T12:00:00+00:00"


def _run(db, work):
    async def go():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await work(mongo[db.name])
        finally:
            mongo.close()
    return asyncio.run(go())


def _carry(db, source, destination):
    """What a move does to the horse's orders (core/horse_moves.carry_health_history), then the horse is there."""
    from core import horse_moves as hm
    _run(db, lambda m: hm.carry_health_history(m, "h_adult", source, destination, now=NOW, stamp={"move_id": MOVE}))
    db.horses.update_one({"id": "h_adult"}, {"$set": {"barn_id": destination}})


def _move(db, carry=True):
    """The horse moves from BARN to DEST, as a completed facility move, so the old barn may delete what it kept."""
    from core import horse_moves as hm
    if carry:
        _carry(db, BARN, DEST)
    else:
        db.horses.update_one({"id": "h_adult"}, {"$set": {"barn_id": DEST}})
    db[hm.COLLECTION].insert_one({"id": MOVE, "kind": hm.KIND_FACILITY, "status": "completed", "horse_id": "h_adult",
                                  "source_barn_id": BARN, "destination_barn_id": DEST, "initiated_by_user_id": "adult",
                                  "owner_user_ids": ["adult"], "created_at": NOW})


def _delete_retained(db):
    """The old barn's management deletes what it kept about the horse (core/horse_moves.delete_retained)."""
    from core import horse_moves as hm
    return _run(db, lambda m: hm.delete_retained(m, MANAGER, MOVE))


def test_a_retry_after_a_move_says_the_horses_new_barn_holds_the_copy_it_carried(client, ops):
    assert _post(client, "adult", "horse_owner").status_code == 200
    _move(ops)
    again = _post(client, "adult", "horse_owner")
    assert (again.status_code, again.json()["detail"]) == (
        409, {"code": "medication_request_other_barn", "message": orders.REQUEST_OTHER_BARN, "moved_copy": True})
    # The original, which the old barn keeps, and the copy the move carried: nothing new.
    assert ops.medications.count_documents({}) == 2 and ops.medications.count_documents({"barn_id": DEST}) == 1
    assert _audits(ops) == 1


@pytest.mark.parametrize("carry", [True, False])
def test_a_retry_after_the_old_barn_deleted_what_it_kept_is_never_saved_twice(client, ops, carry):
    assert _post(client, "adult", "horse_owner").status_code == 200
    _move(ops, carry=carry)
    _delete_retained(ops)
    assert ops.medications.count_documents({"barn_id": BARN, **NOT_ARCHIVED}) == 0
    again = _post(client, "adult", "horse_owner")
    assert (again.status_code, again.json()["detail"]) == (
        409, {"code": "medication_request_other_barn", "message": orders.REQUEST_OTHER_BARN, "moved_copy": carry}), again.text
    assert ops.medications.count_documents(NOT_ARCHIVED) == (1 if carry else 0) and _audits(ops) == 1


def test_another_order_under_a_request_id_whose_order_was_deleted_is_refused(client, ops):
    assert _post(client, "adult", "horse_owner").status_code == 200
    _move(ops)
    _delete_retained(ops)
    refused = _post(client, "adult", "horse_owner", dosage="2 g")
    assert (refused.status_code, refused.json()["detail"]) == (
        409, {"code": "medication_request_reused", "message": orders.REQUEST_REUSED}), refused.text
    assert ops.medications.count_documents(NOT_ARCHIVED) == 1 and _audits(ops) == 1


def test_a_retry_after_the_horse_came_back_is_answered_by_the_copy_it_brought(client, ops):
    assert _post(client, "adult", "horse_owner").status_code == 200
    _move(ops)
    _delete_retained(ops)
    _carry(ops, DEST, BARN)   # back again: the copy comes back with it, the original is gone
    again = _post(client, "adult", "horse_owner")
    assert (again.status_code, again.json()["detail"]) == (
        409, {"code": "medication_request_other_barn", "message": orders.REQUEST_OTHER_BARN, "moved_copy": True}), again.text
    assert ops.medications.count_documents({"barn_id": BARN, **NOT_ARCHIVED}) == 1 and _audits(ops) == 1


def test_a_requests_record_names_its_order_and_keeps_none_of_what_the_order_says(client, ops):
    first = _post(client, "adult", "horse_owner")
    assert first.status_code == 200
    assert _post(client, "adult", "horse_owner").status_code == 200   # a retry adds no second record
    records = list(ops[orders.REQUEST_RECORDS].find({}))
    assert len(records) == 1
    record = records[0]
    assert set(record) == {"_id", "created_by_user_id", "request_id", "order_id", "horse_id", "barn_id", "fingerprint",
                           "fingerprint_version", "created_at"}
    assert (record["created_by_user_id"], record["request_id"], record["order_id"], record["horse_id"], record["barn_id"]) \
        == ("adult", RID, first.json()["id"], "h_adult", BARN)
    kept = json.dumps(record, default=str)
    assert not [value for value in ORDER.values() if value in kept]


def test_with_the_switch_off_no_requests_record_is_kept(client, ops_off):
    assert _post(client, "adult", "horse_owner").status_code == 200
    assert ops_off[orders.REQUEST_RECORDS].count_documents({}) == 0


def test_a_record_missed_at_the_save_is_kept_before_the_old_barn_deletes_its_order(client, ops):
    assert _post(client, "adult", "horse_owner").status_code == 200
    ops[orders.REQUEST_RECORDS].delete_many({})   # the process stopped between the order and its record
    _move(ops)
    _delete_retained(ops)
    assert ops[orders.REQUEST_RECORDS].count_documents({"created_by_user_id": "adult", "request_id": RID}) == 1
    again = _post(client, "adult", "horse_owner")
    assert again.status_code == 409 and again.json()["detail"]["code"] == "medication_request_other_barn", again.text
    assert _audits(ops) == 1


def test_saving_it_again_after_a_move_makes_a_new_order_in_the_new_barn(client, ops):
    assert _post(client, "adult", "horse_owner").status_code == 200
    _move(ops)
    again = _post(client, "adult", "horse_owner", request_id="order-retry-0002")   # the form's "Save it again": a new id
    assert again.status_code == 200, again.text
    assert ops.medications.count_documents({"barn_id": DEST}) == 2 and _audits(ops) == 2


def test_a_record_from_an_earlier_fingerprint_version_is_matched_on_its_horse(client, ops):
    assert _post(client, "adult", "horse_owner").status_code == 200
    _move(ops)
    _delete_retained(ops)
    ops[orders.REQUEST_RECORDS].update_one({}, {"$set": {"fingerprint_version": "medication-order-request:v0",
                                                         "fingerprint": "computed another way"}})
    again = _post(client, "adult", "horse_owner")
    assert again.status_code == 409 and again.json()["detail"]["code"] == "medication_request_other_barn", again.text
    assert _audits(ops) == 1


# The independent review of 02b80a0b.
def test_a_duplicate_merge_moves_a_requests_record_with_its_order():
    from core import horse_merge_registry as registry
    assert registry.MOVES.get(orders.REQUEST_RECORDS) == registry.MOVES["medications"] == ("care", ("horse_id",))


def test_a_requests_record_keeps_a_keyed_fingerprint_that_cannot_be_checked_by_hashing_a_guess(client, ops):
    assert _post(client, "adult", "horse_owner").status_code == 200
    record = ops[orders.REQUEST_RECORDS].find_one({})
    stored = ops.medications.find_one({"request_id": RID}, {"_id": 0})
    assert record["fingerprint"] != orders._fingerprint(stored)   # the plain hash of what the order says
    assert record["fingerprint"] == orders._record_fingerprint(stored)
    assert record["fingerprint_version"] == orders._record_fingerprint_version()
    # The key's id is derived for its own purpose, apart from the fingerprint key (it says which key, nothing more).
    import hashlib
    assert hashlib.sha256(orders._record_key()).hexdigest()[:12] not in record["fingerprint_version"]


def test_a_record_kept_under_another_server_key_is_matched_on_its_horse(client, ops, monkeypatch):
    assert _post(client, "adult", "horse_owner").status_code == 200
    _move(ops)
    _delete_retained(ops)
    from core import config
    monkeypatch.setattr(config, "JWT_SECRET", "a-rotated-secret-for-this-test")
    again = _post(client, "adult", "horse_owner")
    assert again.status_code == 409 and again.json()["detail"]["code"] == "medication_request_other_barn", again.text
    assert _audits(ops) == 1


# The independent review of ba0ab9b4.
def test_a_duplicate_merge_moves_a_requests_record_whichever_barn_it_names(client, isolated_app_database, monkeypatch):
    from core import hlc_features
    from test_c81_merge_run import _finish, _merge, _seed as seed_merge
    monkeypatch.setenv(hlc_features.ENV_VAR, "merge_moves_records")
    db = isolated_app_database
    seed_merge(db)
    # A record whose order the barn the horse left has deleted: it names that barn, not the barn the merge is in.
    db[orders.REQUEST_RECORDS].insert_one({"_id": f"c81r_owner/{RID}", "created_by_user_id": "c81r_owner", "request_id": RID,
                                           "order_id": "med_gone", "horse_id": "h_dup", "barn_id": "barn_the_horse_left",
                                           "fingerprint": "f", "fingerprint_version": "v", "created_at": NOW})
    started = _merge(client)
    assert started.status_code == 200, started.text
    run = _finish(client, started.json()["run"]["id"])
    assert run["state"] == "completed", run
    assert db[orders.REQUEST_RECORDS].find_one({"_id": f"c81r_owner/{RID}"})["horse_id"] == "h_main"


# CodeRabbit on #2056 (finding 4): the types are checked, not the form's rules, which an unsent form doesn't meet yet and
# which a recovered save is not held to again: the dose rule may have changed since it was sent.
@pytest.mark.parametrize("payload", [
    {"form": {"name": "Bu"}},                                                        # a form only just started
    {"form": {**FORM, "dosage": "a scoop", "times": ["", "08:00"]}},
    {"form": FORM, "submission": {**PENDING, "body": {**PENDING["body"], "dosage": "a scoop"}}},
    {"form": FORM, "submission": {**PENDING, "body": {"name": "Bute", "dosage": "1 g", "frequency": "daily"}}},
    {"form": FORM, "submission": None},
    # The independent review: the form takes any number of times, so the draft does too.
    {"form": {**FORM, "times": ["08:00"] * 49},
     "submission": {**PENDING, "body": {**PENDING["body"], "times": ["08:00"] * 49}}},
])
def test_an_unsent_form_and_a_recovered_save_are_kept_as_they_are(client, drafts, payload):
    opened = _open(client, "manager", "barn_manager").json()
    saved = _put(client, "manager", "barn_manager", opened, payload)
    assert saved.status_code == 200, saved.text


# The lead on #2056 (7752235138): a retry after a duplicate merge, with the same words, saves nothing. #2056's known
# limits said both horses answer medication_request_reused; run, the horse the merge kept answers with the order
# itself, which the merge moved to it, and the horse merged away is refused as reused. Either way, nothing new.
@pytest.mark.parametrize("horse,status,code", [("h_dup", 409, "medication_request_reused"), ("h_main", 200, None)])
def test_a_retry_after_a_merge_with_the_same_words_saves_nothing(client, isolated_app_database, monkeypatch, horse,
                                                                 status, code):
    from core import hlc_features
    from core.auth import create_token
    from test_c81_merge_run import BARN as MERGE_BARN, _finish, _merge, _seed as seed_merge
    monkeypatch.setenv(hlc_features.ENV_VAR, "merge_moves_records")
    monkeypatch.setenv(orders.AUTHORS_ENV, "1")
    monkeypatch.setenv(OPERATIONS_ENV, "1")
    db = isolated_app_database
    seed_merge(db)
    owner = {"Authorization": f"Bearer {create_token('c81r_owner', 'horse_owner', MERGE_BARN)}"}
    post = lambda horse_id: client.post("/api/medications", headers=owner,
                                        json={"horse_id": horse_id, **ORDER, "request_id": RID})
    made = post("h_dup")
    assert made.status_code == 200, made.text
    started = _merge(client)
    assert started.status_code == 200, started.text
    assert _finish(client, started.json()["run"]["id"])["state"] == "completed"
    again = post(horse)
    assert again.status_code == status, again.text
    if code:
        assert again.json()["detail"] == {"code": code, "message": orders.REQUEST_REUSED}
    else:
        assert (again.json()["id"], again.json()["horse_id"]) == (made.json()["id"], "h_main")   # the order the merge moved
    assert db.medications.count_documents({}) == 1 and _audits(db) == 1


# CodeRabbit on #2056 (findings 2 and 3): an order a person's request made is deleted only once its record is kept.
def _request_made_orders(db, count):
    """``count`` orders a person's requests made for the horse in the old barn, whose records were all missed."""
    template = db.medications.find_one({"request_id": RID}, {"_id": 0})
    db.medications.insert_many([{**template, "id": f"med_bulk_{n}", "request_id": f"order-bulk-{n:06d}"}
                                for n in range(count)])
    db[orders.REQUEST_RECORDS].delete_many({})


def test_every_order_the_old_barn_deletes_keeps_its_record_past_five_thousand(client, ops):
    assert _post(client, "adult", "horse_owner").status_code == 200
    _request_made_orders(ops, 5001)
    _move(ops, carry=False)
    _delete_retained(ops)
    assert ops.medications.count_documents({"barn_id": BARN, **NOT_ARCHIVED}) == 0
    assert ops[orders.REQUEST_RECORDS].count_documents({}) == 5002
    again = _post(client, "adult", "horse_owner", request_id="order-bulk-005000")   # the last of them, sent again
    assert again.status_code == 409 and again.json()["detail"]["code"] == "medication_request_other_barn", again.text
    assert ops.medications.count_documents(NOT_ARCHIVED) == 0


def test_an_order_saved_while_the_old_barn_deletes_is_never_deleted_without_its_record(client, ops, monkeypatch):
    assert _post(client, "adult", "horse_owner").status_code == 200
    _move(ops, carry=False)
    late = {**ops.medications.find_one({"request_id": RID}, {"_id": 0}), "id": "med_late", "request_id": "order-late-0001"}
    keep, landed = orders._keep_request_record, []

    async def keep_while_a_save_lands(db, order):
        if not landed:   # a save authorized before the move lands in the old barn now; its own record write fails
            landed.append(await db.medications.insert_one(dict(late)))
            await db.medication_logs.insert_one({"id": "log_late", "barn_id": BARN, "horse_id": "h_adult",
                                                 "medication_id": "med_late"})   # and a dose is logged for it
        return await keep(db, order)
    monkeypatch.setattr(orders, "_keep_request_record", keep_while_a_save_lands)
    _delete_retained(ops)
    monkeypatch.setattr(orders, "_keep_request_record", keep)
    again = _post(client, "adult", "horse_owner", request_id="order-late-0001")
    assert again.status_code == 409, again.text   # never a second order: the late one is still where it was made
    assert again.json()["detail"]["code"] == "medication_request_other_barn"
    assert ops.medications.count_documents({"request_id": "order-late-0001"}) == 1 and _audits(ops) == 1
    assert ops.medication_logs.count_documents({"medication_id": "med_late"}) == 1   # its log stays with it (review)

