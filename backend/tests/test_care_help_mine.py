"""G-078 (CARE-WF-006, CARE-BR-008): the person who asked for help reads their own requests after the page reloads.

``GET /care-help/requests/mine`` answers the caller's own requests in their barn: the open ones, and those closed in the
last 24 hours, newest first. Each is the answer asking gave (``core/care_help._answer``): the recorded request, who to
contact directly while it reached nobody for sure, and, while nobody has taken an urgent one, who to call or find (with
the barn's emergency number where one is saved). Nobody else's requests; the leads' list doesn't change; it reads
whether or not the barn has Need Help on, and the person who asked can still close theirs.

In-memory, no database: a small fake of the one collection's reads and writes these calls make.
"""
from __future__ import annotations

import asyncio
import copy
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import care_help as help_
from routes.care_help import build_router

NOW = datetime.now(timezone.utc)
GROOM = {"id": "g1", "role": "groom", "barn_id": "b1", "full_name": "Gale Groom"}
OTHER_GROOM = {"id": "g2", "role": "groom", "barn_id": "b1", "full_name": "Glen Groom"}
STUDENT = {"id": "ws1", "role": "working_student", "barn_id": "b1", "full_name": "Wes Student"}
MANAGER = {"id": "m1", "role": "barn_manager", "barn_id": "b1", "full_name": "Morgan Lee"}
OWNER = {"id": "o1", "role": "horse_owner", "barn_id": "b1"}
FARRIER = {"id": "f1", "role": "farrier", "barn_id": "b1"}
RECIPIENTS = [{"user_id": "m1", "name": "Morgan Lee", "role": "barn_manager"}]


# ---------------- the fake ----------------

def _value(doc, path):
    for part in path.split("."):
        if not isinstance(doc, dict):
            return None
        doc = doc.get(part)
    return doc


def _matches(doc, query):
    for key, want in query.items():
        if key == "$or":
            if not any(_matches(doc, q) for q in want):
                return False
        elif key == "$and":
            if not all(_matches(doc, q) for q in want):
                return False
        elif isinstance(want, dict) and any(k.startswith("$") for k in want):
            have = _value(doc, key)
            for op, arg in want.items():
                if op == "$gte" and not (have is not None and have >= arg):
                    return False
                if op == "$in" and have not in arg:
                    return False
                if op not in ("$gte", "$in"):
                    raise AssertionError(f"the fake doesn't know {op}")
        elif _value(doc, key) != want:
            return False
    return True


class _Cursor:
    def __init__(self, rows):
        self.rows = rows

    def sort(self, key, direction=1):
        self.rows.sort(key=lambda r: _value(r, key) or "", reverse=direction == -1)
        return self

    async def to_list(self, length):
        return [copy.deepcopy(r) for r in self.rows[:length]]


class _Collection:
    def __init__(self):
        self.rows = []

    def find(self, query, projection=None):
        return _Cursor([r for r in self.rows if _matches(r, query)])

    async def find_one(self, query, projection=None):
        for r in self.rows:
            if _matches(r, query):
                out = copy.deepcopy(r)
                return {k: v for k, v in out.items() if k != "_id"} if projection == {"_id": 0} else out
        return None

    async def find_one_and_update(self, query, update, return_document=False):
        for r in self.rows:
            if _matches(r, query):
                r.update(copy.deepcopy(update["$set"]))
                return copy.deepcopy(r)
        return None

    async def update_one(self, query, update):
        await self.find_one_and_update(query, update)


class _DB:
    def __init__(self):
        self.collections = {}

    def __getitem__(self, name):
        return self.collections.setdefault(name, _Collection())


def _request(rid, by=GROOM, *, barn="b1", urgency="routine", state="sent", ago=timedelta(minutes=30), **extra):
    at = (NOW - ago).isoformat()
    return {"_id": rid, "id": rid, "barn_id": barn, "task_id": None, "horse_id": "h1", "operation_id": f"op-{rid}",
            "urgency": urgency, "message": "Comet is cast in his stall",
            "requested_by": {"user_id": by["id"], "name": by.get("full_name"), "role": by["role"]},
            "requested_at": at, "recipients": list(RECIPIENTS), "state": state, "sent_at": at,
            "acknowledged_at": None, "acknowledged_by": None,
            "delivery_attempts": [{"user_id": "m1", "channel": "in_app", "at": at, "result": "written"}],
            "responsibility": None, "closure": None, "fingerprint": "fp", **extra}


def _closure(ago, by=GROOM):
    return {"kind": "resolved", "outcome": "Got him up.", "at": (NOW - ago).isoformat(),
            "by": {"user_id": by["id"], "name": by.get("full_name"), "role": by["role"]}}


def _world(*rows, need_help_on=True, emergency_phone=None):
    db = _DB()
    db[help_.SETTINGS].rows.append({"_id": "b1", "barn_id": "b1", "need_help_enabled": need_help_on,
                                    "recipient_user_ids": ["m1"], **({"emergency_phone": emergency_phone}
                                                                     if emergency_phone else {})})
    db[help_.REQUESTS].rows.extend(copy.deepcopy(list(rows)))
    return db


def _client(db, user):
    app = FastAPI()

    async def current():
        return dict(user)

    app.include_router(build_router(db=db, get_current_user=current), prefix="/api")
    return TestClient(app)


def _mine(db, user):
    r = _client(db, user).get("/api/care-help/requests/mine")
    assert r.status_code == 200, (r.status_code, r.text)
    return r.json()


@pytest.fixture(autouse=True)
def _quiet_audit(monkeypatch):
    from core import audit

    async def nothing(*_a, **_k):
        return None

    monkeypatch.setattr(audit, "record", nothing)


# ---------------- what the person who asked reads ----------------

def test_the_person_who_asked_reads_their_request_after_a_reload():
    """On main nothing answers this read: the request was in the page's state only, and gone once it reloaded."""
    acked = (NOW - timedelta(minutes=20)).isoformat()
    row = _request("help_1", state="acknowledged", acknowledged_at=acked,
                   acknowledged_by={"user_id": "m1", "name": "Morgan Lee", "role": "barn_manager"})
    got = _mine(_world(row), GROOM)
    assert [a["record"]["id"] for a in got] == ["help_1"]
    record = got[0]["record"]
    for key in ("recipients", "acknowledged_by", "acknowledged_at", "responsibility", "closure", "state",
                "delivery_attempts", "message", "urgency", "horse_id", "requested_at"):
        assert key in record, key
    assert record["acknowledged_by"]["name"] == "Morgan Lee" and record["acknowledged_at"] == acked
    assert "fingerprint" not in record and "_id" not in record


@pytest.mark.parametrize("reader", [OTHER_GROOM, STUDENT, MANAGER], ids=["groom", "working_student", "manager"])
def test_nobody_else_reads_it_there(reader):
    """Another groom or working student sees nothing of it, and a manager reads it in the leads' list, not here."""
    assert _mine(_world(_request("help_1")), reader) == []


def test_a_request_of_theirs_in_another_barn_is_not_read():
    assert _mine(_world(_request("help_b2", barn="b2")), GROOM) == []


def test_their_open_requests_come_newest_first():
    rows = [_request("old", ago=timedelta(hours=30)), _request("new", ago=timedelta(minutes=5))]
    assert [a["record"]["id"] for a in _mine(_world(*rows), GROOM)] == ["new", "old"]


def test_a_closed_request_stays_for_a_day_and_then_leaves():
    rows = [_request("closed_today", closure=_closure(timedelta(hours=23))),
            _request("closed_before", ago=timedelta(days=3), closure=_closure(timedelta(hours=25))),
            _request("open_for_days", ago=timedelta(days=3))]
    assert [a["record"]["id"] for a in _mine(_world(*rows), GROOM)] == ["closed_today", "open_for_days"]


def test_the_day_is_counted_from_the_close():
    db = _world(_request("r", closure=_closure(timedelta(hours=1))))
    closed_at = NOW - timedelta(hours=1)
    just_in = asyncio.run(help_.my_requests(db, user=GROOM, barn_id="b1", now=closed_at + timedelta(hours=24)))
    just_out = asyncio.run(help_.my_requests(db, user=GROOM, barn_id="b1",
                                             now=closed_at + timedelta(hours=24, seconds=1)))
    assert [a["record"]["id"] for a in just_in] == ["r"] and just_out == []


# ---------------- each answer says only what was recorded ----------------

def _answer_for(row, **world):
    got = _mine(_world(row, **world), GROOM)
    assert len(got) == 1
    return got[0]


def test_an_urgent_request_nobody_has_taken_says_who_to_call_or_find():
    answer = _answer_for(_request("u", urgency="urgent"))
    assert answer["call_now"] == RECIPIENTS and "direct_contact" not in answer


def test_once_someone_has_taken_it_nobody_is_named_to_call():
    taken = {"by": {"user_id": "m1", "name": "Morgan Lee", "role": "barn_manager"}, "at": NOW.isoformat()}
    answer = _answer_for(_request("u", urgency="urgent", responsibility=taken))
    assert "call_now" not in answer and answer["record"]["responsibility"]["by"]["name"] == "Morgan Lee"


def test_a_routine_request_shows_its_recorded_state_and_nothing_to_call():
    answer = _answer_for(_request("r"))
    assert "call_now" not in answer and "direct_contact" not in answer and answer["record"]["state"] == "sent"


@pytest.mark.parametrize("state", ["delivery_failed", "no_recipient", "pending_send"])
def test_a_request_that_reached_nobody_for_sure_says_who_to_contact(state):
    assert _answer_for(_request("r", state=state))["direct_contact"] == RECIPIENTS


def test_a_closed_request_names_nobody_to_call_or_contact():
    answer = _answer_for(_request("u", urgency="urgent", state="delivery_failed", closure=_closure(timedelta(hours=1))))
    assert "call_now" not in answer and "direct_contact" not in answer
    assert answer["record"]["closure"]["outcome"] == "Got him up."


def test_the_barns_emergency_number_goes_with_call_now_only(monkeypatch):
    monkeypatch.setenv(help_.EMERGENCY_ENV, "true")
    number = {"display": "+1 555 010 0100", "tel": "+15550100100"}
    assert _answer_for(_request("u", urgency="urgent"), emergency_phone=number)["call_now_number"] == number
    assert "call_now_number" not in _answer_for(_request("r"), emergency_phone=number)


# ---------------- with Need Help off, and who may read ----------------

def test_with_need_help_off_the_list_reads_and_the_person_who_asked_can_close_it():
    db = _world(_request("help_1"), need_help_on=False)
    assert [a["record"]["id"] for a in _mine(db, GROOM)] == ["help_1"]
    r = _client(db, GROOM).post("/api/care-help/requests/help_1/close",
                                json={"kind": "no_longer_needed", "outcome": "Sorted it myself."})
    assert r.status_code == 200, r.text
    closed = _mine(db, GROOM)
    assert closed[0]["record"]["closure"]["kind"] == "no_longer_needed"


@pytest.mark.parametrize("reader", [OWNER, FARRIER], ids=["owner", "provider"])
def test_only_barn_staff_read_their_requests(reader):
    r = _client(_world(_request("help_1")), reader).get("/api/care-help/requests/mine")
    assert r.status_code == 403


def test_the_leads_list_is_unchanged():
    """Control: the leads' list still needs a barn lead and still reads every request in the barn."""
    db = _world(_request("mine"), _request("theirs", by=OTHER_GROOM, closure=_closure(timedelta(days=5))))
    refused = _client(db, GROOM).get("/api/care-help/requests")
    assert refused.status_code == 403
    assert refused.json()["detail"] == "Barn management or a trainer coordinates help requests"
    listed = _client(db, MANAGER).get("/api/care-help/requests")
    assert listed.status_code == 200 and sorted(row["id"] for row in listed.json()) == ["mine", "theirs"]
