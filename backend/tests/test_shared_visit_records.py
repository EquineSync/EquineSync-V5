"""G-071 and G-082: a vet or farrier visit for several horses is one record, and each horse's side reads only its own.

Completing a vet or farrier task on Willow and Bella writes one record: horse_id is the first horse, horse_ids both,
and the title, note, cost and document are the whole visit's. Bella's owner (Olive) gets the date, type, vet or farrier
and follow-up; the title "Vet visit" or "Farrier visit"; no cost or document; part D's sentence for the note; only
Bella's id; and the record under Bella even when Willow is first. Barn staff read it as before. Each read is pinned.

Fake DB, no network, no Mongo.
"""
from __future__ import annotations

import asyncio
import copy
import json
from types import SimpleNamespace
from datetime import datetime, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from routes import care as care_routes
from test_owner_sees_everything import MANAGER, OWNER, TRAINER, _client as ledger_client, _db as ledger_db
from test_owner_sees_everything import _matches

SENTENCE = "The barn recorded a note on a task shared with other horses. Ask the barn about it."
SHARED = "shared_task"
WREN = {"id": "owner-2", "role": "horse_owner", "barn_id": "barn-1", "email": "wren@x.test"}
VET = {"id": "prov-vet", "role": "veterinarian", "barn_id": "barn-1", "email": "vet@x.test", "full_name": "Dr Vale"}
TODAY = datetime.now(timezone.utc).date().isoformat()

# What was typed or paid once for the whole visit: none of it reaches Olive's side.
PRIVATE = ("PRIVATE", "Willow", "willow.pdf", "450", "300")


def _vet(first="h-willow", **extra):
    horses = [first, "h-bella" if first == "h-willow" else "h-willow"]
    return {"id": "vr-shared", "barn_id": "barn-1", "horse_id": horses[0], "horse_ids": horses, "type": "dental",
            "title": "Floats for Willow and Bella, Willow's owner pays", "date": TODAY, "vet_name": "Dr Vale",
            "notes": "PRIVATE Willow has a mouth ulcer", "document_url": "https://files.example.test/willow.pdf",
            "cost": 450.0, "follow_up_due": "2026-12-30", "linked_task_id": "task-1", "linked_completion_id": "c-1",
            "source": "task_engine", "created_at": "2026-12-20T09:00:00+00:00", **extra}


def _farrier(first="h-willow"):
    horses = [first, "h-bella" if first == "h-willow" else "h-willow"]
    return {"id": "fh-shared", "barn_id": "barn-1", "horse_id": horses[0], "horse_ids": horses, "farrier_name": "Fay",
            "shoes_on": ["front"], "trim_notes": "PRIVATE Willow's crack needs a bar shoe", "cost": 300.0,
            "date": TODAY, "next_visit_due": "2027-01-31", "linked_task_id": "task-2", "linked_completion_id": "c-2",
            "source": "task_engine", "created_at": "2026-12-20T10:00:00+00:00"}


def _world(first="h-willow", *, owns_both=False, vet=None):
    """Olive's Bella (h-bella, the shared test world's horse) and Willow, Wren's unless Olive owns both."""
    db = ledger_db()
    db.users.rows.append(dict(WREN))
    db.horses.rows.append({"id": "h-willow", "barn_id": "barn-1", "name": "Willow",
                           "primary_owner_id": "owner-1" if owns_both else "owner-2"})
    db.vet_records.rows.append(vet or _vet(first))
    db.farrier_history.rows.append(_farrier(first))
    return db


def _care(db, user) -> TestClient:
    async def get_current_user():
        return dict(user)

    async def list_collection(coll, query=None, sort_field=None, limit=500):
        cursor = db[coll].find(query or {}, {"_id": 0})
        if sort_field:
            cursor = cursor.sort(sort_field, -1)
        return await cursor.to_list(limit)

    app = FastAPI()
    app.include_router(care_routes.build_router(db=db, get_current_user=get_current_user,
                                                list_collection=list_collection, clean=lambda doc: doc,
                                                new_id=lambda: "new-id"), prefix="/api")
    return TestClient(app)


def _get(client, path, **params):
    r = client.get(path, params=params)
    assert r.status_code == 200, r.text
    return r.json()


def _one(rows, record_id):
    found = [r for r in rows if isinstance(r, dict) and r.get("id") == record_id]
    assert len(found) == 1, rows
    return found[0]


def _held(row, *, note_field="notes", title="Vet visit"):
    """What a reader who may not read every horse gets: the facts of the visit, and nothing typed for all of it."""
    assert not any(word in str(row) for word in PRIVATE), row
    assert row["horse_id"] == "h-bella"
    if "horse_ids" in row:
        assert row["horse_ids"] == ["h-bella"]
    assert row.get("cost") is None
    if title is not None:
        assert row["title"] == title
    if note_field is not None:
        assert row[note_field] == SENTENCE
        assert row["notes_state"] == SHARED


@pytest.fixture(autouse=True)
def _quiet_audit(monkeypatch):
    async def record(**kwargs):
        return None
    monkeypatch.setattr("core.audit.record", record)


# ---------------- /vet-records and /farrier-history ----------------

@pytest.mark.parametrize("first", ["h-willow", "h-bella"])
def test_the_owner_of_either_horse_reads_the_shared_vet_visit_held(first):
    """Willow first: on main Olive didn't get the visit at all. Bella first: she got the whole visit's note, cost and
    document."""
    row = _one(_get(_care(_world(first), OWNER), "/api/vet-records"), "vr-shared")
    _held(row)
    assert row["document_url"] is None
    facts = (row["date"], row["type"], row["vet_name"], row["follow_up_due"])
    assert facts == (TODAY, "dental", "Dr Vale", "2026-12-30")


def test_the_shared_vet_visit_lists_under_the_second_horse_asked_for_by_id():
    _held(_one(_get(_care(_world(), OWNER), "/api/vet-records", horse_id="h-bella"), "vr-shared"))


@pytest.mark.parametrize("first", ["h-willow", "h-bella"])
def test_the_owner_of_either_horse_reads_the_shared_farrier_visit_held(first):
    """shoes_on stays (the Care and Safety lead, Q2): it says what was done to this owner's horse."""
    row = _one(_get(_care(_world(first), OWNER), "/api/farrier-history"), "fh-shared")
    _held(row, note_field="trim_notes", title=None)
    assert "title" not in row
    assert (row["farrier_name"], row["shoes_on"], row["next_visit_due"]) == ("Fay", ["front"], "2027-01-31")


def test_an_owner_of_every_horse_on_the_visit_reads_it_whole():
    db = _world(owns_both=True)
    assert _one(_get(_care(db, OWNER), "/api/vet-records"), "vr-shared") == _vet()
    assert _one(_get(_care(db, OWNER), "/api/farrier-history"), "fh-shared") == _farrier()


def test_barn_staff_read_the_shared_visit_as_before():
    db = _world()
    assert _one(_get(_care(db, MANAGER), "/api/vet-records"), "vr-shared")["notes"] == _vet()["notes"]
    assert _one(_get(_care(db, MANAGER), "/api/vet-records"), "vr-shared")["cost"] == 450.0
    assert _one(_get(_care(db, MANAGER), "/api/farrier-history"), "fh-shared")["trim_notes"] == _farrier()["trim_notes"]


def test_a_correction_on_the_shared_visit_shows_no_earlier_held_value():
    """A correction's history carries the fields it changed and the reason typed for the whole visit."""
    corrected = _vet("h-bella", correction_state="corrected", correction_version=1, corrections=[
        {"kind": "corrected", "corrected_at": "2026-12-21T09:00:00+00:00",
         "reason": "PRIVATE Willow's owner disputed it",
         "before": {"cost": 300.0, "notes": "PRIVATE first note", "vet_name": "Dr Vail"},
         "after": {"cost": 450.0, "notes": "PRIVATE Willow has a mouth ulcer", "vet_name": "Dr Vale"}}])
    row = _one(_get(_care(_world(vet=corrected), OWNER), "/api/vet-records"), "vr-shared")
    _held(row)
    assert row["corrections"][0]["before"] == {"vet_name": "Dr Vail"}
    assert row["corrections"][0]["after"] == {"vet_name": "Dr Vale"}


# ---------------- G-082: a provider granted one horse on the visit ----------------

def _vet_granted_bella(db):
    db.users.rows.append(dict(VET))
    db.horse_provider_assignments.rows.append({"id": "hpa-vet", "horse_id": "h-bella", "barn_id": "barn-1",
                                               "category": "vet", "provider_user_id": VET["id"], "status": "active"})
    return db


@pytest.mark.parametrize("first", ["h-willow", "h-bella"])
def test_a_provider_granted_one_horse_reads_the_shared_vet_visit_held(first):
    """The provider's own vet list carried the whole visit's note and cost on the first horse's grant."""
    row = _one(_get(_care(_vet_granted_bella(_world(first)), VET), "/api/vet-records"), "vr-shared")
    _held(row)


@pytest.mark.parametrize("first", ["h-willow", "h-bella"])
def test_the_operating_center_shows_a_provider_granted_one_horse_the_visit_untitled(first):
    from routes import service_provider_center as center

    db = _vet_granted_bella(_world(first))

    async def get_current_user():
        return dict(VET)

    app = FastAPI()
    app.include_router(center.build_router(db=db, get_current_user=get_current_user, new_id=lambda: "x"), prefix="/api")
    got = _get(TestClient(app), "/api/service-provider/operating-center")
    row = _one(got["recent_vet_records"], "vr-shared")
    assert row["horse_id"] == "h-bella" and row["title"] == "Vet visit", row
    assert not any(word in str(row) for word in PRIVATE), row
    assert _one(got["recent_farrier_records"], "fh-shared")["horse_id"] == "h-bella"


# ---------------- the horse ledger, its owner summary, the AI week and a share ----------------

@pytest.mark.parametrize("first", ["h-willow", "h-bella"])
def test_the_owner_ledger_lists_the_shared_visit_held(first):
    health = _get(ledger_client(_world(first), OWNER), "/api/horse-ledger/h-bella")["health"]
    _held(_one(health["vet_records_recent"], "vr-shared"))


@pytest.mark.parametrize("path", ["/api/horse-ledger/h-bella", "/api/horse-ledger/h-bella/owner-summary"])
def test_a_visit_for_the_horse_alone_stays_whole_where_the_own_horse_list_leaves_it_out(monkeypatch, path):
    """The ledger reads a horse at a barn it has left, where the reader's own-horse list (which is per barn) may not
    name it. The horse read is the reader's to read there, so only the other horses on a visit are checked."""
    from core import shared_visit_records as svr

    async def none_of_them(*_a, **_k):
        return set()

    monkeypatch.setattr(svr, "own_horses", none_of_them)
    answer = _get(ledger_client(_world(vet=_vet("h-bella", horse_ids=["h-bella"])), OWNER), path)
    row = _one((answer.get("visible_sections") or answer)["health"]["vet_records_recent"], "vr-shared")
    assert row["cost"] == 450.0 and row["title"].startswith("Floats")


def test_the_staff_ledger_reads_the_shared_visit_as_before():
    health = _get(ledger_client(_world("h-bella"), MANAGER), "/api/horse-ledger/h-bella")["health"]
    assert _one(health["vet_records_recent"], "vr-shared")["cost"] == 450.0


@pytest.mark.parametrize("first", ["h-willow", "h-bella"])
def test_the_owner_summary_lists_the_shared_visit_held(first):
    summary = _get(ledger_client(_world(first), OWNER), "/api/horse-ledger/h-bella/owner-summary")
    health = summary["visible_sections"]["health"]
    row = _one(health["vet_records_recent"], "vr-shared")
    _held(row)
    assert row["document_url"] is None


@pytest.mark.parametrize("first", ["h-willow", "h-bella"])
def test_the_ai_horse_week_reads_the_shared_visit_untitled(first):
    from core import ai_horse_week

    got = asyncio.run(ai_horse_week.sources(_world(first), dict(OWNER), "h-bella"))
    rows = [r for r in got["sources"] if r.get("id") == "vet:vr-shared"]
    assert len(rows) == 1, got
    assert rows[0]["values"]["title"] == "Vet visit"
    assert "PRIVATE" not in str(rows[0]) and "Willow" not in str(rows[0])


@pytest.mark.parametrize("first", ["h-willow", "h-bella"])
def test_a_share_of_one_horse_carries_the_shared_visit_held(first):
    from core import horse_ledger_grants as hlg

    db = _world(first)
    bella = copy.deepcopy(next(h for h in db.horses.rows if h["id"] == "h-bella"))
    packet = asyncio.run(hlg.compose_granted_view(db, bella, {"id": "g1", "horse_id": "h-bella", "redactions": []}))
    _held(_one(packet["health"]["vet_records"], "vr-shared"))
    _held(_one(packet["farrier_history"], "fh-shared"), note_field="trim_notes", title=None)


# ---------------- Q3: a correction request on the shared visit ----------------

def _answer(call):
    """Runs an app call and returns what it answered, or its refusal (an HTTPException) as a value: raised, a refusal
    would end the test before any assert of its own reads it."""
    from fastapi import HTTPException
    try:
        return asyncio.run(call)
    except HTTPException as refused:
        return refused


def _taken(answer):
    """``answer`` (see _answer) is not a refusal: one fails here, on this file's assert, and shows."""
    from fastapi import HTTPException
    assert not isinstance(answer, HTTPException), answer
    return answer


def _refusal(answer):
    """``answer`` (see _answer) is a refusal: a call the app took fails here, on this file's assert."""
    from fastapi import HTTPException
    assert isinstance(answer, HTTPException), answer
    return answer


def _ask(monkeypatch, db, changes):
    """The owner side asks for a correction (core/clinical_correction_requests.ask), stopped short of storing it.
    Returns its answer, or its refusal (_answer)."""
    from core import clinical_correction_requests as ccr

    async def nothing(*_a, **_k):
        return None

    async def saved(_db, row, *_a, **_k):   # _after_saving(db, row, horse, now=...)
        return row

    async def as_built(_db, _user, row, *_a, **_k):   # for_requester(db, user, row)
        return row

    async def deciders(*_a, **_k):
        return [MANAGER["id"]]

    monkeypatch.setattr(ccr, "enabled", lambda: True)
    for name, stub in (("_ensure_indexes", nothing), ("_save", nothing), ("_after_saving", saved),
                       ("for_requester", as_built), ("barn_deciders", deciders)):
        monkeypatch.setattr(ccr, name, stub)
    body = {"collection": "vet_records", "record_id": "vr-shared", "kind": "typed_wrong", "changes": changes,
            "reason": "It reads wrong."}
    return _answer(ccr.ask(db, dict(OWNER), "h-bella", body, now="2026-12-24T09:00:00+00:00"))


@pytest.mark.parametrize("field", ["cost", "notes", "document_url", "title"])
def test_a_correction_request_never_confirms_what_a_held_field_holds(monkeypatch, field):
    """A request equal to what is stored is refused as asking nothing. On the shared visit Olive was shown none of
    these, so that refusal would confirm a value she guessed. Her request is read against what she was shown."""
    stored = _vet("h-bella")[field]
    receipt, created = _taken(_ask(monkeypatch, _world("h-bella"), {field: stored}))
    assert (created, receipt["changes"]) == (True, {field: stored})


def test_a_correction_request_on_a_visit_for_her_horse_alone_is_read_as_before(monkeypatch):
    alone = _vet("h-bella", horse_ids=["h-bella"])
    refused = _refusal(_ask(monkeypatch, _world(vet=alone), {"cost": 450.0}))
    assert refused.status_code == 422


@pytest.mark.parametrize("field", ["cost", "notes", "document_url", "title"])
def test_the_owner_of_the_second_horse_can_ask_for_a_correction_and_is_shown_nothing_held(monkeypatch, field):
    """Bella is second on the visit, which is stored under Willow. Olive may still ask about it from Bella's side, her
    request is read against what she was shown, and nothing held comes back to her."""
    stored = _vet("h-willow")[field]
    receipt, created = _taken(_ask(monkeypatch, _world("h-willow"), {field: stored}))
    assert (created, receipt["changes"], receipt["horse_id"]) == (True, {field: stored}, "h-bella")
    told = {k: v for k, v in receipt.items() if k != "changes"}   # what she typed comes back to her as typed
    assert not [w for w in PRIVATE if w in str(told)], told


def test_a_request_from_the_second_horse_is_on_the_visit_and_one_from_neither_is_not():
    """At decision time a request whose horse is anywhere on the visit can be applied; one whose horse is on neither
    place (a duplicate merge moved the entry) still reads as merged."""
    from core import clinical_correction_requests as ccr
    entry, bella = _vet("h-willow"), {"id": "h-bella", "barn_id": "barn-1"}
    asked = {"horse_id": "h-bella", "record_version": 0}
    assert ccr._cant_apply(asked, entry, bella) == ""
    assert ccr._cant_apply({**asked, "horse_id": "h-other"}, entry, bella) == "merged"
    assert ccr._cant_apply(asked, {**entry, "horse_ids": "h-bella"}, bella) == "merged"   # not a list: not on it


def test_staff_apply_a_request_from_the_second_horse(monkeypatch):
    """The barn corrects the visit from the record itself, whose own horse is Willow: the request Olive asked from
    Bella's side is still the one it answers."""
    from core import clinical_correction_requests as ccr
    db = _world("h-willow")
    db.clinical_correction_requests.rows.append({
        "id": "req-1", "collection": "vet_records", "record_id": "vr-shared", "horse_id": "h-bella", "route": "barn",
        "status": "pending", "record_version": 0, "kind": "typed_wrong", "changes": {"vet_name": "Dr Vail"}})
    willow = next(h for h in db.horses.rows if h["id"] == "h-willow")
    row = asyncio.run(ccr.to_apply(db, dict(MANAGER), "vet_records", _vet("h-willow"), willow, "req-1",
                                   now="2026-12-24T09:00:00+00:00"))
    assert row["id"] == "req-1"


@pytest.mark.parametrize("asked_from, moved", [("h-bella", "h-willow"), ("h-willow", "h-bella")])
def test_a_request_made_stale_by_the_other_horses_move_tells_its_asker_with_the_stale_sentence(
        monkeypatch, asked_from, moved):
    """A move's copy moves the visit's version on (clinical_corrections.carry_copy), so a request asked from the other
    horse's side before the move can't be applied as asked. The next read makes it stale and tells its asker with the
    sentence for an entry that changed. It is never dropped, and it never gets the words for a merge or a move."""
    from core import clinical_correction_requests as ccr
    db = _world("h-willow")
    next(r for r in db.vet_records.rows if r["id"] == "vr-shared")["correction_version"] = 1   # the copy's raise
    next(h for h in db.horses.rows if h["id"] == moved)["barn_id"] = "barn-2"   # the original stays at barn-1
    asker = "owner-1" if asked_from == "h-bella" else "owner-2"
    row = {"id": "req-1", "collection": "vet_records", "record_id": "vr-shared", "horse_id": asked_from,
           "route": "barn", "status": "pending", "record_version": 0, "kind": "typed_wrong",
           "changes": {"vet_name": "Dr Vail"}, "requested_by_user_id": asker, "reason": "It reads wrong."}
    db.clinical_correction_requests.rows.append(dict(row))
    sent = []

    async def tell(_db, _row, *, user_ids, summary, **_kw):
        sent.append((user_ids, summary))
        return True

    async def limited(*_a, **_k):
        return False

    monkeypatch.setattr(ccr, "_tell", tell)
    monkeypatch.setattr(ccr, "_limited", limited)
    stored = asyncio.run(ccr._repaired(db, dict(row)))
    assert stored["status"] == "stale" and not stored.get("stale_because"), stored
    assert sent == [([asker], ccr.STALE_WORDS)]


def test_the_staff_ledger_lists_the_shared_visit_in_full_under_the_second_horse():
    """Vet history missing from a horse's own ledger is a care risk: staff read the visit under every horse on it."""
    health = _get(ledger_client(_world("h-willow"), MANAGER), "/api/horse-ledger/h-bella")["health"]
    row = _one(health["vet_records_recent"], "vr-shared")
    assert (row["cost"], row["notes"], row["title"]) == (450.0, _vet()["notes"], _vet()["title"])



def test_staff_list_the_shared_visit_in_full_under_the_second_horse():
    """The same on the care routes a horse's records are read from: the visit lists in full under Bella, its second
    horse, for barn staff, and a staff read of the whole barn lists it once."""
    db = _world("h-willow")
    vet = _one(_get(_care(db, MANAGER), "/api/vet-records", horse_id="h-bella"), "vr-shared")
    assert (vet["notes"], vet["cost"]) == (_vet()["notes"], 450.0)
    farrier = _one(_get(_care(db, MANAGER), "/api/farrier-history", horse_id="h-bella"), "fh-shared")
    assert farrier["trim_notes"] == _farrier()["trim_notes"]
    _one(_get(_care(db, MANAGER), "/api/vet-records"), "vr-shared")


@pytest.mark.parametrize("owns_both", [False, True])
@pytest.mark.parametrize("first", ["h-willow", "h-bella"])
def test_the_manager_preview_of_the_owner_summary_reads_the_shared_visit_as_the_owner_does(first, owns_both):
    """A manager's preview of the owner page equals the owner's own read, held fields included, under either horse."""
    def row(user):
        client = ledger_client(_world(first, owns_both=owns_both), user)
        summary = _get(client, "/api/horse-ledger/h-bella/owner-summary")
        return _one(summary["visible_sections"]["health"]["vet_records_recent"], "vr-shared")
    preview = row(MANAGER)
    assert preview == row(OWNER)
    if owns_both:
        assert preview["cost"] == 450.0
    else:
        _held(preview)


# ---------------- from the independent review of #2256 ----------------

FARRIER = {"id": "prov-farrier", "role": "farrier", "barn_id": "barn-1", "email": "farrier@x.test", "full_name": "Fay"}


@pytest.mark.parametrize("first", ["h-willow", "h-bella"])
def test_a_farrier_granted_one_horse_reads_the_shared_farrier_visit_held(first):
    """The provider's /farrier-history carried the whole visit's trim notes and cost on the first horse's grant."""
    db = _world(first)
    db.users.rows.append(dict(FARRIER))
    db.horse_provider_assignments.rows.append({"id": "hpa-farrier", "horse_id": "h-bella", "barn_id": "barn-1",
                                               "category": "farrier", "provider_user_id": FARRIER["id"],
                                               "status": "active"})
    row = _one(_get(_care(db, FARRIER), "/api/farrier-history"), "fh-shared")
    _held(row, note_field="trim_notes", title=None)


def test_a_record_for_another_familys_horse_alone_still_lists_nowhere_for_her():
    """Widening the listing adds only the reader's own horses on a record: Willow's own visits stay Wren's."""
    db = _world()
    db.vet_records.rows += [_vet("h-willow", id="vr-willow", horse_ids=["h-willow"]),
                            {**_vet("h-willow", id="vr-willow-legacy"), "horse_ids": None}]
    ids = [r["id"] for r in _get(_care(db, OWNER), "/api/vet-records")]
    assert "vr-willow" not in ids and "vr-willow-legacy" not in ids and "vr-shared" in ids


def test_a_provider_granted_the_other_horse_at_another_barn_only_reads_the_visit_held():
    """A grant covers its horse at its own barn: one for Willow at another barn does not let the provider read a
    barn-1 visit for Willow and Bella whole."""
    db = _vet_granted_bella(_world())
    db.horse_provider_assignments.rows.append({"id": "hpa-vet-2", "horse_id": "h-willow", "barn_id": "barn-2",
                                               "category": "vet", "provider_user_id": VET["id"], "status": "active"})
    _held(_one(_get(_care(db, VET), "/api/vet-records"), "vr-shared"))


def _willow_moved_to_another_barn_and_hers(db):
    willow = next(h for h in db.horses.rows if h["id"] == "h-willow")
    willow.update(barn_id="barn-2", primary_owner_id=OWNER["id"])
    return db


def test_an_owner_of_every_horse_on_the_visit_reads_it_whole_after_one_has_moved_barns():
    """Her own-horse list reads one barn, so Willow at barn-2 read as another family's: the visit was held."""
    db = _willow_moved_to_another_barn_and_hers(_world())
    assert _one(_get(_care(db, OWNER), "/api/vet-records"), "vr-shared") == _vet()
    health = _get(ledger_client(db, OWNER), "/api/horse-ledger/h-bella")["health"]
    assert _one(health["vet_records_recent"], "vr-shared")["cost"] == 450.0


def test_the_owner_ledger_names_the_horse_read_when_she_owns_two_horses_on_the_visit():
    """Willow (Wren's) first, then Hazel and Bella (both Olive's): Bella's ledger names Bella, not Hazel."""
    db = _world(vet=_vet(horse_ids=["h-willow", "h-hazel", "h-bella"]))
    db.horses.rows.append({"id": "h-hazel", "barn_id": "barn-1", "name": "Hazel", "primary_owner_id": OWNER["id"]})
    health = _get(ledger_client(db, OWNER), "/api/horse-ledger/h-bella")["health"]
    row = _one(health["vet_records_recent"], "vr-shared")
    assert row["horse_id"] == "h-bella" and row["horse_ids"] == ["h-hazel", "h-bella"] and row["cost"] is None


def test_a_correction_request_on_her_horses_own_visit_is_read_whole_where_her_own_horse_list_leaves_it_out(monkeypatch):
    """A requester who may ask about the horse (a guardian, say) may not be on its own-horse list. The horse asked
    about is theirs to ask about, so a visit for it alone is read whole: a request equal to it asks nothing."""
    from core import shared_visit_records as svr

    async def none_of_them(*_a, **_k):
        return set()

    monkeypatch.setattr(svr, "own_horses", none_of_them)
    refused = _refusal(_ask(monkeypatch, _world(vet=_vet("h-bella", horse_ids=["h-bella"])), {"cost": 450.0}))
    assert refused.status_code == 422


@pytest.mark.parametrize("first", ["horse-2", "horse-1"])
def test_the_provider_care_export_carries_the_shared_visit_untitled_under_the_granted_horse(monkeypatch, first):
    """The export read the same grants as the operating center without the hold: the whole visit's title, under the
    first horse only."""
    from report_cursor_fixture import install
    from test_service_provider_advanced_reporting import _capture_audit, _center_client, _premium_db, _premium_user
    from test_service_provider_premium_readiness import _Cursor

    install(monkeypatch, _Cursor)   # the report's cursor calls, as test_service_provider_advanced_reporting does
    _capture_audit(monkeypatch)
    db = _premium_db()
    db.vet_records.rows.append({"id": "vr-shared", "barn_id": "barn-1", "horse_id": first,
                                "horse_ids": [first, "horse-1" if first == "horse-2" else "horse-2"],
                                "type": "dental", "title": "Floats for Nimbus and Comet, Nimbus's owner pays",
                                "date": "2026-09-03", "vet_name": "Dr Vale", "cost": 450.0,
                                "notes": "PRIVATE Nimbus has a mouth ulcer"})
    client = _center_client(_premium_user(), db)
    care = client.post("/api/service-provider/reports/care/export", json={"format": "manifest"}).json()
    rows = care["sections"][0]["rows"]
    assert sorted(r["id"] for r in rows) == ["vr-1", "vr-shared"]
    shared = _one(rows, "vr-shared")
    assert shared["title"] == "Vet visit" and shared["horse_id"] == "horse-1"
    assert "Nimbus" not in json.dumps(care) and "PRIVATE" not in json.dumps(care)


# ---------------- a move or sale carries the visit cut for the horse that goes ----------------

def _carry(monkeypatch, db, horse_id="h-bella", source="barn-1", destination="barn-2"):
    from core import authorship, clinical_corrections, horse_moves

    async def nothing(*_a, **_k):
        return None

    monkeypatch.setattr(authorship, "keep_for_the_owner", nothing)
    monkeypatch.setattr(clinical_corrections, "enabled", lambda: False)
    asyncio.run(horse_moves.carry_health_history(db, horse_id, source, destination, now="2026-12-24T09:00:00+00:00",
                                                 stamp={"carried_from_move_id": "mv-1"}))
    return [r for r in db.vet_records.rows if r.get("barn_id") == destination and r.get("horse_id") == horse_id
            and r.get("carried_origin_id") == "vr-shared"]


def _words(row):
    """The row as text, less its id: a new copy's id is random hex, which can hold a held cost's digits."""
    return str({k: v for k, v in row.items() if k != "id"})


@pytest.mark.parametrize("first", ["h-willow", "h-bella"])
def test_a_horse_that_moves_takes_the_shared_visit_cut_for_it_alone(monkeypatch, first):
    """Bella first: the copy named Bella alone with the whole visit's title and note, so every reader at the new barn
    read them. Willow first: the visit stayed behind."""
    copies = _carry(monkeypatch, _world(first))
    assert len(copies) == 1, copies
    copy_ = copies[0]
    assert copy_["title"] == "Vet visit" and copy_["notes"] == SENTENCE and "horse_ids" not in copy_
    assert copy_["notes_state"] == "shared_task"   # the sentence travels as the note's state, never as a typed note
    assert (copy_["type"], copy_["vet_name"], copy_["date"]) == ("dental", "Dr Vale", TODAY)
    assert not any(word in _words(copy_) for word in PRIVATE), copy_


def test_a_shared_visits_earlier_versions_travel_without_a_held_value(monkeypatch):
    corrected = _vet("h-bella", correction_state="corrected", correction_version=1, corrections=[
        {"kind": "corrected", "corrected_at": "2026-12-21T09:00:00+00:00", "reason": "PRIVATE Willow's owner disputed",
         "before": {"title": "PRIVATE Willow only", "notes": "PRIVATE first note", "vet_name": "Dr Vail"},
         "after": {"title": "Floats", "notes": "PRIVATE Willow has a mouth ulcer", "vet_name": "Dr Vale"}}])
    [copy_] = _carry(monkeypatch, _world(vet=corrected))
    assert copy_["corrections"][0]["before"] == {"vet_name": "Dr Vail"}
    assert not any(word in _words(copy_) for word in PRIVATE), copy_


def test_a_visit_for_the_horse_alone_travels_as_before(monkeypatch):
    [copy_] = _carry(monkeypatch, _world(vet=_vet("h-bella", horse_ids=["h-bella"])))
    assert copy_["title"] == _vet()["title"] and copy_["notes"] == _vet()["notes"]


# ---------------- from the second review of #2256 ----------------

def test_a_horse_that_comes_back_does_not_bring_the_shared_visit_twice(monkeypatch):
    """Willow first: Bella goes to barn-2 with the visit cut for her, then comes back. Barn-1 still lists the original
    under her (it names her), so a second copy there would list the visit twice."""
    db = _world("h-willow")
    assert len(_carry(monkeypatch, db, "h-bella")) == 1
    assert _carry(monkeypatch, db, "h-bella", source="barn-2", destination="barn-1") == []
    assert [r["id"] for r in db.vet_records.rows if r.get("barn_id") == "barn-1"].count("vr-shared") == 1


def test_a_visit_already_at_the_barn_under_the_horse_as_first_is_not_brought_again(monkeypatch):
    """Control, as before #2256: Bella first; the original names her as its horse."""
    db = _world("h-bella")
    assert len(_carry(monkeypatch, db, "h-bella")) == 1
    assert _carry(monkeypatch, db, "h-bella", source="barn-2", destination="barn-1") == []


def test_the_vet_records_of_one_horse_name_that_horse_where_she_owns_another_horse_on_the_visit():
    """Hazel and Bella are Olive's, Willow is Wren's, and Hazel is first: read for Bella, the row names Bella."""
    db = _world(vet=_vet("h-hazel", horse_ids=["h-hazel", "h-willow", "h-bella"]))
    db.horses.rows.append({"id": "h-hazel", "barn_id": "barn-1", "name": "Hazel", "primary_owner_id": OWNER["id"]})
    row = _one(_get(_care(db, OWNER), "/api/vet-records", horse_id="h-bella"), "vr-shared")
    assert row["horse_id"] == "h-bella" and row["horse_ids"] == ["h-hazel", "h-bella"] and row["cost"] is None
    health = _get(ledger_client(db, OWNER), "/api/horse-ledger/h-bella")["health"]
    assert _one(health["vet_records_recent"], "vr-shared")["horse_id"] == "h-bella"


# ---------------- the review of a6e6201f and bdd4b544 ----------------

class _TxColl:
    """A collection the guarded write (clinical_corrections._write_in_transaction) writes in its transaction: each
    filter is matched by the harness's own rules and recorded, and nothing is changed."""

    def __init__(self, rows):
        self.rows, self.writes, self.many = rows, [], []

    async def find_one(self, query, projection=None, session=None):
        return next((dict(r) for r in self.rows if _matches(r, query)), None)

    async def update_one(self, query, update, session=None):
        self.writes.append((query, update))
        return SimpleNamespace(matched_count=sum(1 for r in self.rows if _matches(r, query)))

    async def update_many(self, query, update, session=None):
        self.many.append((query, update))
        return SimpleNamespace(matched_count=0)


class _TxSession:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def with_transaction(self, apply, **_kw):
        return await apply(self)


class _Tx:
    """The shared world, with a transaction for the visit and its requests; every other read is the world's."""

    def __init__(self, world):
        self._world, self.client = world, self
        self._tx = {name: _TxColl(getattr(world, name).rows)
                    for name in ("vet_records", "clinical_correction_requests")}

    def __getitem__(self, name):
        return self._tx.get(name) or self._world[name]

    def __getattr__(self, name):
        return getattr(self._world, name)

    async def start_session(self):
        return _TxSession()


def _corrected_from_a_request(world, *, asked, values, asked_from="h-bella", asker="owner-1"):
    """Staff correct the shared visit (stored under its first horse) from a request asked on ``asked_from``. Returns
    the request's decision, or the refusal (_answer)."""
    from fastapi import HTTPException
    from core import clinical_corrections as cc
    request = {"id": "req-1", "collection": "vet_records", "record_id": "vr-shared", "horse_id": asked_from,
               "route": "barn", "status": "pending", "record_version": 0, "kind": "typed_wrong", "changes": asked,
               "requested_by_user_id": asker, "reason": "It reads wrong."}
    world.clinical_correction_requests.rows.append(dict(request))
    tx = _Tx(world)
    entry = next(r for r in world.vet_records.rows if r["id"] == "vr-shared")
    first = next(h for h in world.horses.rows if h["id"] == entry["horse_id"])
    answer = _answer(cc.correct(tx, dict(MANAGER), "vet_records", dict(entry), first, values={**entry, **values},
                                reason="The vet's name was misspelt.", evidence_on_file=True, expected_version=0,
                                now="2026-12-24T12:00:00+00:00", request=request))
    if isinstance(answer, HTTPException):
        return answer
    answered = [u for q, u in tx["clinical_correction_requests"].writes if q.get("id") == "req-1"]
    assert answered, "the request was not answered"
    return answered[-1]["$set"]["decision"]


@pytest.mark.parametrize("first", ["h-willow", "h-bella"])
def test_a_correction_asked_from_either_horse_is_written_on_the_shared_visit(first):
    """The guarded write names the horse the request was asked on. A visit stored under Willow is Bella's too, so a
    request asked from Bella's side is answered on it, not refused as changed every time."""
    decision = _taken(_corrected_from_a_request(_world(first), asked={"vet_name": "Dr Vail"},
                                                values={"vet_name": "Dr Vail"}))
    assert decision["result"] == "corrected"


def test_a_correction_from_a_horse_a_merge_moved_off_the_visit_is_refused_as_changed():
    """A merge rewrites the visit's horses too: a request whose horse is no longer on it writes nothing."""
    merged = _vet("h-willow", horse_ids=["h-willow", "h-kept"])
    refused = _refusal(_corrected_from_a_request(_world(vet=merged), asked={"vet_name": "Dr Vail"},
                                                 values={"vet_name": "Dr Vail"}))
    assert refused.status_code == 409


@pytest.mark.parametrize("first", ["h-bella", "h-willow"])
@pytest.mark.parametrize("asked_cost", [450.0, 999.0], ids=["stored", "other"])
def test_whether_a_correction_was_as_asked_is_judged_on_what_the_asker_reads(asked_cost, first):
    """Olive was shown no cost on the shared visit. Whatever cost she asked for, her receipt never says it now reads as
    she asked, so it never tells her whether she guessed the stored one."""
    decision = _taken(_corrected_from_a_request(_world(first), asked={"vet_name": "Dr Vail", "cost": asked_cost},
                                                values={"vet_name": "Dr Vail"}))
    assert decision["as_asked"] is False


@pytest.mark.parametrize("first", ["h-bella", "h-willow"])
def test_an_owner_of_every_horse_on_the_visit_is_told_it_was_as_asked(first):
    decision = _taken(_corrected_from_a_request(_world(first, owns_both=True),
                                                asked={"vet_name": "Dr Vail", "cost": 450.0},
                                                values={"vet_name": "Dr Vail"}))
    assert decision["as_asked"] is True


TRAINER_OF_WILLOW = {"id": "trainer-2", "role": "trainer", "barn_id": "barn-1", "email": "t2@x.test"}
NOW = "2026-12-24T12:00:00+00:00"


def _horse(world, horse_id):
    return next(h for h in world.horses.rows if h["id"] == horse_id)


def _decide(world, user, *, values=None, state=None, asked=None, tx=None):
    """As the route does it (routes/care.py, _correct_clinical and _mark_clinical): the visit is read under its first
    horse, the request it answers is checked (to_apply), then the correction or marking is written with it. Olive's
    request is asked from Bella, for ``asked`` (by default, the ``values`` applied). Returns the request's decision, or
    the refusal (_answer)."""
    from fastapi import HTTPException
    from core import clinical_correction_requests as ccr
    from core import clinical_corrections as cc
    kind = {"kind": "marking", "state": state} if state else {"kind": "typed_wrong",
                                                              "changes": values if asked is None else asked}
    world.clinical_correction_requests.rows.append({
        "id": "req-1", "collection": "vet_records", "record_id": "vr-shared", "horse_id": "h-bella", "route": "barn",
        "status": "pending", "record_version": 0, "requested_by_user_id": OWNER["id"], "reason": "It reads wrong.",
        **kind})
    tx = tx or _Tx(world)
    entry = next(r for r in world.vet_records.rows if r["id"] == "vr-shared")
    first = _horse(world, entry["horse_id"])

    async def apply():
        request = await ccr.to_apply(tx, dict(user), "vet_records", dict(entry), first, "req-1", now=NOW)
        if state:
            return await cc.mark(tx, dict(user), "vet_records", dict(entry), first, state=state,
                                 reason="It was entered in error.", expected_version=0, now=NOW, request=request)
        return await cc.correct(tx, dict(user), "vet_records", dict(entry), first, values={**entry, **values},
                                reason="The visit record was typed wrong.", evidence_on_file=True, expected_version=0,
                                now=NOW, request=request)

    answer = _answer(apply())
    if isinstance(answer, HTTPException):
        return answer
    answered = [u for q, u in tx["clinical_correction_requests"].writes if q.get("id") == "req-1"]
    assert answered, "the request was not answered"
    return answered[-1]["$set"]["decision"]


def _applied(world, user, **kw):
    """The request's decision (_decide): a refusal fails on _taken's assert."""
    return _taken(_decide(world, user, **kw))


def _refused(world, user, **kw):
    """The refusal (_decide): a request the app applied fails on _refusal's assert."""
    return _refusal(_decide(world, user, **kw))


HELD_CHANGES = {"notes": "Floats done, no ulcer.", "cost": 500.0, "title": "Floats",
                "document_url": "https://files.example.test/floats.pdf"}


@pytest.mark.parametrize("first", ["h-willow", "h-bella"])
def test_a_shared_fact_asked_from_one_horse_is_applied_by_that_horses_trainer(first):
    """3b (Care and Safety lead, 24 Dec): the visit's shared facts (type, date, vet) are the request's horse's to
    correct. Bella's trainer applies Olive's request, whichever horse the visit is stored under."""
    decision = _applied(_world(first), TRAINER, values={"vet_name": "Dr Vail"})
    assert decision["result"] == "corrected"


@pytest.mark.parametrize("first", ["h-willow", "h-bella"])
def test_a_shared_fact_asked_from_one_horse_is_not_applied_by_the_other_horses_trainer(first):
    """Willow's trainer manages Willow's care, not Bella's: they don't apply a request about Bella's record."""
    world = _world(first)
    _horse(world, "h-willow")["trainer_id"] = TRAINER_OF_WILLOW["id"]
    refused = _refused(world, TRAINER_OF_WILLOW, values={"vet_name": "Dr Vail"})
    assert refused.status_code == 403


@pytest.mark.parametrize("first", ["h-willow", "h-bella"])
@pytest.mark.parametrize("field", sorted(HELD_CHANGES))
def test_a_held_field_is_applied_only_by_someone_who_may_correct_every_horse_on_the_visit(field, first):
    """The title, note, document and cost are held from Olive because they are the whole visit's, Willow's family's
    too: a change to one rewrites Willow's record, so Bella's trainer alone may not apply it."""
    refused = _refused(_world(first), TRAINER, values={field: HELD_CHANGES[field]})
    assert refused.status_code == 403


@pytest.mark.parametrize("first", ["h-willow", "h-bella"])
@pytest.mark.parametrize("who", ["management", "trainer of both"])
def test_management_and_a_trainer_of_both_horses_apply_a_held_field(who, first):
    world = _world(first)
    if who == "trainer of both":
        _horse(world, "h-willow")["trainer_id"] = TRAINER["id"]
    decision = _applied(world, MANAGER if who == "management" else TRAINER, values={"notes": "Floats done."})
    assert decision["result"] == "corrected"


@pytest.mark.parametrize("first", ["h-willow", "h-bella"])
@pytest.mark.parametrize("kind", ["correction", "marking"])
def test_a_held_field_is_not_held_up_by_a_horse_that_left_the_barn(kind, first):
    """Willow moved away and took her own copy of the visit (horse_moves.carry_health_history); the original stays
    here as Bella's record, so Bella's trainer applies the change to it, or marks it."""
    world = _world(first)
    _horse(world, "h-willow")["barn_id"] = "barn-2"
    if kind == "marking":
        assert _applied(world, TRAINER, state="entered_in_error")["result"] == "entered_in_error"
    else:
        assert _applied(world, TRAINER, values={"notes": "Floats done."})["result"] == "corrected"


@pytest.mark.parametrize("first", ["h-willow", "h-bella"])
def test_a_marking_asked_from_one_horse_is_applied_only_by_someone_who_may_correct_every_horse(first):
    """A marking labels the whole visit, Willow's record too, so it is applied as a held field is."""
    assert _refused(_world(first), TRAINER, state="entered_in_error").status_code == 403
    assert _applied(_world(first), MANAGER, state="entered_in_error")["result"] == "entered_in_error"


@pytest.mark.parametrize("first", ["h-willow", "h-bella"])
def test_someone_with_only_the_requests_horse_may_still_decline_a_held_field_request(first, monkeypatch):
    """3b: Bella's trainer may decline Olive's request about the note, though they may not apply it."""
    from core import clinical_correction_requests as ccr
    from core import hlc_features
    monkeypatch.setenv(hlc_features.ENV_VAR, hlc_features.CLINICAL_CORRECTIONS)
    world = _world(first)
    world.clinical_correction_requests.rows.append({
        "id": "req-1", "collection": "vet_records", "record_id": "vr-shared", "horse_id": "h-bella", "route": "barn",
        "status": "pending", "record_version": 0, "requested_by_user_id": OWNER["id"], "reason": "It reads wrong.",
        "kind": "typed_wrong", "changes": {"notes": "Floats done."}})

    async def tell(*_a, **_k):
        return True

    monkeypatch.setattr(ccr, "_tell", tell)
    asyncio.run(ccr.decline(world, dict(TRAINER), "req-1", "The note is as the vet wrote it.", now=NOW))
    assert next(r for r in world.clinical_correction_requests.rows if r["id"] == "req-1")["status"] == "declined"


def _removed_from_willow(db, user_id):
    next(h for h in db.horses.rows if h["id"] == "h-willow")["removed_custodian_user_ids"] = [user_id]
    return db


@pytest.mark.parametrize("first", ["h-willow", "h-bella"])
def test_staff_the_owner_removed_from_the_other_horse_read_no_shared_visit_under_this_one(first):
    """FD-27, as core/health_module_fence closes a visit to several horses: Willow's owner removed Bella's trainer, so
    the visit Willow is on is closed to them under Bella too, whichever horse is first on it."""
    db = _removed_from_willow(_world(first), TRAINER["id"])
    assert "vr-shared" not in [r["id"] for r in _get(_care(db, TRAINER), "/api/vet-records", horse_id="h-bella")]
    assert "vr-shared" not in [r["id"] for r in _get(_care(db, TRAINER), "/api/vet-records")]


@pytest.mark.parametrize("first", ["h-willow", "h-bella"])
def test_an_owner_once_removed_from_the_other_horse_still_reads_the_visit_held_under_her_own(first):
    """FD-27 fences barn staff, as core/horse_scope.care_read_filter does: the owner side reads only its own horses,
    and the visit is held for it. So Willow's owner removing Olive from Willow leaves the visit under Bella, held."""
    db = _removed_from_willow(_world(first), OWNER["id"])
    _held(_one(_get(_care(db, OWNER), "/api/vet-records", horse_id="h-bella"), "vr-shared"))
    ledger = _get(ledger_client(db, OWNER), "/api/horse-ledger/h-bella")["health"]["vet_records_recent"]
    _held(_one(ledger, "vr-shared"))
    summary = _get(ledger_client(db, OWNER), "/api/horse-ledger/h-bella/owner-summary")
    _held(_one(summary["visible_sections"]["health"]["vet_records_recent"], "vr-shared"))


def test_staff_not_removed_still_read_the_shared_visit_in_full_under_either_horse():
    db = _removed_from_willow(_world("h-willow"), "someone-else")
    row = _one(_get(_care(db, TRAINER), "/api/vet-records", horse_id="h-bella"), "vr-shared")
    assert row["cost"] == 450.0 and row["notes"] == _vet()["notes"]


@pytest.mark.parametrize("first", ["h-willow", "h-bella"])
def test_a_manager_removed_from_the_other_horse_reads_no_shared_visit_on_the_ledger_or_the_preview(first):
    """The staff ledger, and the manager's preview of the owner summary, which otherwise reads as the owner does: a
    visit closed to the manager by FD-27 stays closed there."""
    db = _removed_from_willow(_world(first, owns_both=True), MANAGER["id"])
    client = ledger_client(db, MANAGER)
    ledger = _get(client, "/api/horse-ledger/h-bella")["health"]["vet_records_recent"]
    preview = _get(client, "/api/horse-ledger/h-bella/owner-summary")
    assert "vr-shared" not in [r["id"] for r in ledger]
    assert "vr-shared" not in json.dumps(preview)


def test_the_preview_finds_the_owners_an_owner_record_names():
    """Bella's owner is named by an owner record (Olive) and by account (Wren, who also owns Willow). Olive reads the
    visit held, so the manager's preview reads it held too, never whole as Wren alone would."""
    db = _world("h-willow")
    bella = next(h for h in db.horses.rows if h["id"] == "h-bella")
    bella.update(primary_owner_id="own-olive", owner_user_ids=["owner-2"])
    db.owners.rows.append({"id": "own-olive", "barn_id": "barn-1", "user_id": OWNER["id"]})
    summary = _get(ledger_client(db, MANAGER), "/api/horse-ledger/h-bella/owner-summary")
    _held(_one(summary["visible_sections"]["health"]["vet_records_recent"], "vr-shared"))


def test_a_request_whose_horse_left_the_barn_goes_stale_when_applied_from_the_visit(monkeypatch):
    """Applying is judged on the horse the request was asked on, as reading it is: Bella left the barn, so Olive's
    request is stale with the words for a move, though Willow, first on the visit, is still here."""
    from fastapi import HTTPException
    from core import clinical_correction_requests as ccr
    db = _world("h-willow")
    next(h for h in db.horses.rows if h["id"] == "h-bella")["barn_id"] = "barn-2"
    db.clinical_correction_requests.rows.append({
        "id": "req-1", "collection": "vet_records", "record_id": "vr-shared", "horse_id": "h-bella", "route": "barn",
        "status": "pending", "record_version": 0, "kind": "typed_wrong", "changes": {"vet_name": "Dr Vail"},
        "requested_by_user_id": OWNER["id"], "reason": "It reads wrong."})
    sent = []

    async def tell(_db, _row, *, user_ids, summary, **_kw):
        sent.append((user_ids, summary))
        return True

    async def limited(*_a, **_k):
        return False

    monkeypatch.setattr(ccr, "_tell", tell)
    monkeypatch.setattr(ccr, "_limited", limited)
    willow = next(h for h in db.horses.rows if h["id"] == "h-willow")
    with pytest.raises(HTTPException) as refused:
        asyncio.run(ccr.to_apply(db, dict(MANAGER), "vet_records", _vet("h-willow"), willow, "req-1",
                                 now="2026-12-24T12:00:00+00:00"))
    stored = next(r for r in db.clinical_correction_requests.rows if r["id"] == "req-1")
    assert refused.value.status_code == 409 and stored["status"] == "stale" and stored["stale_because"] == "moved"
    assert sent and sent[0][0] == [OWNER["id"]]


# ---------------- 3b without a request, and what each reader is told they may apply ----------------
# Care and Safety lead, 24 Dec 2026 (8032318937, 8032633812): a correction or marking made directly follows the request
# path's rule, judged from the horse the writer acts from; each row and each request says "all" or "shared" (can_apply).

NOT_YOURS = "Only the person who recorded this, or the barn's owner, manager or the horse's trainer, can correct it."


def _with_willows_trainer(world):
    _horse(world, "h-willow")["trainer_id"] = TRAINER_OF_WILLOW["id"]
    return world


def _direct(monkeypatch, world, user, *, changes=None, state=None, **body):
    """A correction (``changes``) or marking (``state``) of the shared visit through the route, with no request."""
    from core import hlc_features
    monkeypatch.setenv(hlc_features.ENV_VAR, hlc_features.CLINICAL_CORRECTIONS)
    if state:
        payload, path = {"version": 0, "state": state, "reason": "It was entered in error.", **body}, "marking"
    else:
        payload = {"version": 0, "changes": changes, "reason": "It was typed wrong.", "evidence_on_file": True, **body}
        path = "correction"
    return _care(world, user).post(f"/api/vet-records/vr-shared/{path}", json=payload)


def _stored(world):
    return next(r for r in world.vet_records.rows if r["id"] == "vr-shared")


@pytest.mark.parametrize("first", ["h-willow", "h-bella"])
@pytest.mark.parametrize("acting", ["h-willow", "h-bella"])
def test_a_shared_fact_is_corrected_directly_from_a_horse_by_that_horses_trainer(monkeypatch, acting, first):
    """The visit lists under each horse; corrected from Willow's page by Willow's trainer, or Bella's by Bella's, the
    shared facts are theirs to correct, whichever horse it is stored under."""
    world = _with_willows_trainer(_world(first))
    user = TRAINER_OF_WILLOW if acting == "h-willow" else TRAINER
    saved = _direct(monkeypatch, world, user, changes={"vet_name": "Dr Vail"}, horse_id=acting)
    assert saved.status_code == 200, saved.text
    assert _stored(world)["vet_name"] == "Dr Vail" and _stored(world)["correction_state"] == "corrected"


@pytest.mark.parametrize("first", ["h-willow", "h-bella"])
def test_a_direct_correction_from_a_horse_the_writer_doesnt_manage_is_refused(monkeypatch, first):
    world = _with_willows_trainer(_world(first))
    refused = _direct(monkeypatch, world, TRAINER_OF_WILLOW, changes={"vet_name": "Dr Vail"}, horse_id="h-bella")
    assert (refused.status_code, refused.json().get("detail")) == (403, NOT_YOURS)
    assert _stored(world)["vet_name"] == "Dr Vale"


@pytest.mark.parametrize("first", ["h-willow", "h-bella"])
def test_an_older_copy_that_names_no_horse_is_judged_on_the_horse_the_visit_is_stored_under(monkeypatch, first):
    world = _with_willows_trainer(_world(first))
    saved = _direct(monkeypatch, world, TRAINER_OF_WILLOW, changes={"vet_name": "Dr Vail"})
    assert saved.status_code == (200 if first == "h-willow" else 403), saved.text


def test_a_direct_correction_from_a_horse_not_on_the_visit_is_refused(monkeypatch):
    world = _world("h-willow")
    world.horses.rows.append({"id": "h-other", "barn_id": "barn-1", "name": "Other"})
    refused = _direct(monkeypatch, world, MANAGER, changes={"vet_name": "Dr Vail"}, horse_id="h-other")
    assert (refused.status_code, refused.json().get("detail")) == (403, NOT_YOURS)
    assert _stored(world)["vet_name"] == "Dr Vale"


@pytest.mark.parametrize("first", ["h-willow", "h-bella"])
@pytest.mark.parametrize("change", [*sorted(HELD_CHANGES), "marking"])
def test_a_direct_held_field_or_marking_is_refused_to_a_trainer_of_one_horse(monkeypatch, change, first):
    """Both horses are here: Bella's trainer, acting from Bella, may not rewrite what Willow's record holds."""
    world = _world(first)
    kw = {"state": "entered_in_error"} if change == "marking" else {"changes": {change: HELD_CHANGES[change]}}
    refused = _direct(monkeypatch, world, TRAINER, horse_id="h-bella", **kw)
    assert (refused.status_code, refused.json().get("detail")) == (403, NOT_YOURS)
    assert "correction_state" not in _stored(world)


@pytest.mark.parametrize("first", ["h-willow", "h-bella"])
@pytest.mark.parametrize("who", ["management", "trainer of both"])
@pytest.mark.parametrize("change", ["notes", "marking"])
def test_management_and_a_trainer_of_both_horses_make_a_held_change_directly(monkeypatch, change, who, first):
    world = _world(first)
    if who == "trainer of both":
        _horse(world, "h-willow")["trainer_id"] = TRAINER["id"]
    kw = {"state": "entered_in_error"} if change == "marking" else {"changes": {"notes": "Floats done."}}
    saved = _direct(monkeypatch, world, MANAGER if who == "management" else TRAINER, horse_id="h-bella", **kw)
    assert saved.status_code == 200, saved.text
    assert _stored(world)["correction_state"] == ("entered_in_error" if change == "marking" else "corrected")


@pytest.mark.parametrize("first", ["h-willow", "h-bella"])
@pytest.mark.parametrize("who", ["management", "trainer of the horse still here"])
@pytest.mark.parametrize("change", ["notes", "marking"])
def test_with_one_horse_moved_away_a_held_change_is_made_directly(monkeypatch, change, who, first):
    """Willow left, with her own copy: this row is Bella's record now, so management, or Bella's trainer, changes it
    or marks it from Bella's page."""
    world = _world(first)
    _horse(world, "h-willow")["barn_id"] = "barn-2"
    kw = {"state": "entered_in_error"} if change == "marking" else {"changes": {"notes": "Floats done."}}
    saved = _direct(monkeypatch, world, MANAGER if who == "management" else TRAINER, horse_id="h-bella", **kw)
    assert saved.status_code == 200, saved.text
    assert _stored(world)["correction_state"] == ("entered_in_error" if change == "marking" else "corrected")


@pytest.mark.parametrize("first", ["h-willow", "h-bella"])
@pytest.mark.parametrize("change", ["vet_name", "marking"])
def test_staff_the_owner_removed_from_the_other_horse_cannot_change_the_shared_visit(monkeypatch, change, first):
    """FD-27: a visit closed to them under every horse on it is closed to their corrections too, as to their reads."""
    world = _removed_from_willow(_world(first), MANAGER["id"])
    kw = {"state": "entered_in_error"} if change == "marking" else {"changes": {"vet_name": "Dr Vail"}}
    refused = _direct(monkeypatch, world, MANAGER, horse_id="h-bella", **kw)
    assert refused.status_code == 404
    assert "correction_state" not in _stored(world)


def _listed(monkeypatch, world, user, **params):
    from core import hlc_features
    monkeypatch.setenv(hlc_features.ENV_VAR, hlc_features.CLINICAL_CORRECTIONS)
    return _one(_get(_care(world, user), "/api/vet-records", **params), "vr-shared")


@pytest.mark.parametrize("first", ["h-willow", "h-bella"])
@pytest.mark.parametrize("reader, page, level", [
    ("willow", "h-willow", "shared"), ("bella", "h-bella", "shared"), ("manager", "h-bella", "all"),
    ("manager", "h-willow", "all"), ("willow", "h-bella", None), ("bella", "h-willow", None)])
def test_each_row_says_how_much_its_reader_may_apply_from_the_horse_they_read_it_under(
        monkeypatch, reader, page, level, first):
    """can_apply is "all" or "shared", judged from the horse the page is about, and sent as null when neither, so the
    new app never falls back to can_correct. can_correct is judged on the horse the visit is stored under, as an older
    copy's save is (8034060683): a trainer of one horse has it only where the visit is stored under that horse."""
    world = _with_willows_trainer(_world(first))
    user = {"willow": TRAINER_OF_WILLOW, "bella": TRAINER, "manager": MANAGER}[reader]
    row = _listed(monkeypatch, world, user, horse_id=page)
    assert "can_apply" in row and row["can_apply"] == level
    assert row["can_correct"] is (reader == "manager" or first == f"h-{reader}")


@pytest.mark.parametrize("first", ["h-willow", "h-bella"])
@pytest.mark.parametrize("page", ["h-willow", "h-bella"])
@pytest.mark.parametrize("reader", ["willow", "bella", "manager"])
def test_an_older_copy_shows_correct_only_where_its_save_of_a_shared_fact_succeeds(monkeypatch, reader, page, first):
    """An older copy reads can_correct and names no horse when it saves. So wherever it shows Correct, a shared fact
    saves, and wherever a save would be refused, it shows no Correct: no button that fails every time."""
    world = _with_willows_trainer(_world(first))
    user = {"willow": TRAINER_OF_WILLOW, "bella": TRAINER, "manager": MANAGER}[reader]
    shown = _listed(monkeypatch, world, user, horse_id=page)["can_correct"]
    saved = _direct(monkeypatch, world, user, changes={"vet_name": "Dr Vail"})
    assert saved.status_code == (200 if shown else 403), saved.text


def test_a_visit_for_one_horse_reads_all_for_its_trainer(monkeypatch):
    world = _world(vet=_vet("h-bella", horse_ids=["h-bella"]))
    row = _listed(monkeypatch, world, TRAINER, horse_id="h-bella")
    assert (row["can_apply"], row["can_correct"]) == ("all", True)


def test_a_marked_visit_offers_nothing(monkeypatch):
    world = _world(vet=_vet("h-bella", correction_state="entered_in_error", correction_version=1))
    row = _listed(monkeypatch, world, MANAGER, horse_id="h-bella")
    assert "can_apply" not in row and row["can_correct"] is False


def _decider_view(monkeypatch, world, user, *, kind="typed_wrong", changes=None):
    from core import clinical_correction_requests as ccr
    from core import hlc_features
    monkeypatch.setenv(hlc_features.ENV_VAR, hlc_features.CLINICAL_CORRECTIONS)
    body = {"kind": "marking", "state": "entered_in_error"} if kind == "marking" \
        else {"kind": "typed_wrong", "changes": changes or {"vet_name": "Dr Vail"}}
    row = {"id": "req-1", "collection": "vet_records", "record_id": "vr-shared", "horse_id": "h-bella", "route": "barn",
           "status": "pending", "record_version": 0, "requested_by_user_id": OWNER["id"], "reason": "It reads wrong.",
           "created_at": NOW, **body}
    world.clinical_correction_requests.rows.append(dict(row))
    return asyncio.run(ccr.for_decider(world, dict(user), row))


@pytest.mark.parametrize("first", ["h-willow", "h-bella"])
@pytest.mark.parametrize("kind, reader, level", [
    ("typed_wrong", "bella", "shared"), ("typed_wrong", "manager", "all"), ("typed_wrong", "willow", None),
    ("marking", "bella", None), ("marking", "manager", "all")])
def test_each_request_says_how_much_of_it_its_reader_may_apply(monkeypatch, kind, reader, level, first):
    """Judged on the request's horse (Bella), as applying it is; a marking needs every horse, so it is "all" or
    nothing."""
    world = _with_willows_trainer(_world(first))
    user = {"willow": TRAINER_OF_WILLOW, "bella": TRAINER, "manager": MANAGER}[reader]
    assert _decider_view(monkeypatch, world, user, kind=kind).get("can_apply") == level


# ---------------- the review of a5b2d6a3 ----------------

def _willows_copy_at_her_new_barn(world, *, back=False):
    """Willow moved with her own copy of the visit stored under her (horse_moves.carry_health_history cuts it for her
    alone). ``back``: she has since come back, and the copy stays with the barn she left."""
    _horse(world, "h-willow")["barn_id"] = "barn-1" if back else "barn-2"
    copy = {**_stored(world), "id": "vr-willow-copy", "barn_id": "barn-2", "horse_id": "h-willow",
            "horse_ids": ["h-willow"], "carried_origin_id": "vr-shared"}
    world.vet_records.rows.append(copy)
    return copy


def _marked_wrong_horse(world, user, *, path):
    """On the wrong horse, from Bella: answering Olive's request, or directly from Bella's page (the route passes the
    horse it acts from, _acting_horse). Returns the transaction's writes to the visits."""
    from core import clinical_corrections as cc
    tx = _Tx(world)
    if path == "request":
        _applied(world, user, state="wrong_horse", tx=tx)
    else:
        asyncio.run(cc.mark(tx, dict(user), "vet_records", dict(_stored(world)), _horse(world, "h-bella"),
                            state="wrong_horse", reason="It was recorded on the wrong horse.", expected_version=0,
                            now=NOW))
    return tx["vet_records"]


@pytest.mark.parametrize("path", ["request", "direct"])
@pytest.mark.parametrize("who", ["management", "trainer of the horse still here"])
def test_a_wrong_horse_marking_made_from_the_horse_still_here_leaves_the_moved_horses_copy_alone(path, who):
    """Willow left. Her new barn holds its own copy of the visit stored under her, and the moved horse is skipped
    (8032318937) because that copy is her record now. So marking this barn's row as on the wrong horse, from Bella,
    marks this row and labels no copy her new barn holds."""
    world = _world("h-willow")
    copy = _willows_copy_at_her_new_barn(world)
    visits = _marked_wrong_horse(world, MANAGER if who == "management" else TRAINER, path=path)
    marked = [u for q, u in visits.writes if q.get("id") == "vr-shared" and "$push" in u]
    assert marked and marked[-1]["$set"]["correction_state"] == "wrong_horse"
    assert not any(_matches(copy, q) for q, _ in visits.many), visits.many


def test_with_the_horse_it_is_stored_under_back_here_a_wrong_horse_marking_labels_its_copies_as_before():
    """Control: Willow came back. Whoever marks was checked for her, so the copy a move carried is labelled, as for a
    visit for one horse."""
    world = _world("h-willow")
    copy = _willows_copy_at_her_new_barn(world, back=True)
    visits = _marked_wrong_horse(world, MANAGER, path="direct")
    assert any(_matches(copy, q) for q, _ in visits.many), visits.many


NOTE_ONLY = {"notes": "Floats done, no ulcer."}


@pytest.mark.parametrize("first", ["h-willow", "h-bella"])
def test_a_request_for_a_held_field_alone_is_not_applied_by_someone_with_its_horse_alone(first):
    """A trainer of Bella alone may decline Olive's request for a note, not apply it (8031264596): a change to the
    type, date or vet would close it as applied while the note it asks for stays as it is."""
    refused = _refused(_world(first), TRAINER, values={"vet_name": "Dr Vail"}, asked=NOTE_ONLY)
    assert (refused.status_code, refused.detail) == (403, NOT_YOURS)


@pytest.mark.parametrize("first", ["h-willow", "h-bella"])
def test_a_request_for_a_held_field_alone_is_applied_by_management(first):
    assert _applied(_world(first), MANAGER, values={"vet_name": "Dr Vail"}, asked=NOTE_ONLY)["result"] == "corrected"


@pytest.mark.parametrize("first", ["h-willow", "h-bella"])
def test_the_shared_facts_of_a_mixed_request_are_applied_by_someone_with_its_horse_alone(first):
    """Control: the vet's name is a shared fact, so Bella's trainer applies that part; the request closes as not as
    asked, since its note is not changed."""
    mixed = {"vet_name": "Dr Vail", **NOTE_ONLY}
    decision = _applied(_world(first), TRAINER, values={"vet_name": "Dr Vail"}, asked=mixed)
    assert decision["result"] == "corrected" and decision["as_asked"] is False


@pytest.mark.parametrize("first", ["h-willow", "h-bella"])
def test_the_held_part_of_a_mixed_request_is_not_applied_by_someone_with_its_horse_alone(first):
    """Olive asks for the vet's name and the note together. Bella's trainer may apply the vet's name (the control
    above), not the note with it: the note is Willow's family's too, so changing it needs someone who may correct
    every horse on the visit, whatever else the request asks."""
    mixed = {"vet_name": "Dr Vail", **NOTE_ONLY}
    refused = _refused(_world(first), TRAINER, values=mixed, asked=mixed)
    assert (refused.status_code, refused.detail) == (403, NOT_YOURS)


@pytest.mark.parametrize("first", ["h-willow", "h-bella"])
@pytest.mark.parametrize("asked, reader, level", [
    (NOTE_ONLY, "bella", None), (NOTE_ONLY, "manager", "all"),
    ({"vet_name": "Dr Vail", **NOTE_ONLY}, "bella", "shared"), ({"date": "2026-12-01"}, "bella", "shared")],
    ids=["note-bella", "note-manager", "mixed-bella", "date-bella"])
def test_a_request_for_a_held_field_alone_offers_its_horses_trainer_decline_only(
        monkeypatch, asked, reader, level, first):
    world = _world(first)
    user = {"bella": TRAINER, "manager": MANAGER}[reader]
    assert _decider_view(monkeypatch, world, user, changes=asked).get("can_apply") == level


@pytest.mark.parametrize("first", ["h-willow", "h-bella"])
@pytest.mark.parametrize("reader", ["manager", "bella"])
def test_a_request_offers_nothing_to_apply_to_staff_the_owner_removed_from_another_horse_on_the_visit(
        monkeypatch, reader, first):
    """FD-27, as the write reads it: the visit is closed to their corrections under every horse on it, so the request
    from Bella is not offered for applying, only as before."""
    user = {"manager": MANAGER, "bella": TRAINER}[reader]
    world = _removed_from_willow(_world(first), user["id"])
    assert "can_apply" not in _decider_view(monkeypatch, world, user)
