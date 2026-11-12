"""Staff notes on a horse, outside care notes (owner transparency T3), behind CARE_STAFF_NOTES_ENABLED.

Founder, 31 Oct 2026 15:21Z: notes held from the owner are written outside care notes. Barn staff read and
write them (a trainer on horses assigned to them); the author or management edits and archives; each note keeps
its history; nothing on an owner, AI, digest, export or provider path reads them.
Fake DB, no network, no Mongo.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import care_staff_notes as notes_
from routes.care_staff_notes import build_router

from .test_community_help import (ADMIN, GROOM, MANAGER, OWNER, PARENT, RIDER, TRAINER, TRAINER_2, _capture_audit,
                                  _seeded_db, _user)

COMET = "/api/horses/horse-1/staff-notes"  # assigned to trainer-1
DUKE = "/api/horses/horse-3/staff-notes"  # trainer-2's
BACKEND = Path(__file__).resolve().parents[1]


@pytest.fixture
def audit(monkeypatch):
    monkeypatch.setenv(notes_.ENV, "1")
    return _capture_audit(monkeypatch)


def _client(db, user):
    async def current():
        return dict(user)
    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=current), prefix="/api")
    return TestClient(app)


def _write(db, user=GROOM, url=COMET, text="Kicks out when girthed quickly; go slow", request_id="note-000001"):
    return _client(db, user).post(url, json={"request_id": request_id, "text": text})


def test_staff_write_and_read_a_note_that_keeps_its_history(audit):
    db = _seeded_db()
    r = _write(db)
    assert r.status_code == 200, r.text
    note = r.json()["note"]
    assert note["text"].startswith("Kicks out") and note["version"] == 1 and note["written_by"]["user_id"] == "groom-1"
    assert [h["action"] for h in note["history"]] == ["written"]
    assert r.headers["cache-control"] == "no-store, private"
    for reader in (GROOM, MANAGER, ADMIN, TRAINER):
        items = _client(db, reader).get(COMET).json()["items"]
        assert [n["id"] for n in items] == [note["id"]], reader["id"]
    assert [a["action"] for a in audit] == ["care.staff_note.written"]
    assert "Kicks" not in str(audit)  # the audit names the horse and the note, never its text
    assert db.written == {notes_.COLLECTION}


def test_a_resend_replays_and_a_reused_id_for_other_text_is_refused(audit):
    db = _seeded_db()
    first = _write(db).json()
    again = _write(db)
    assert again.status_code == 200 and again.json()["replayed"] is True
    assert again.json()["note"]["id"] == first["note"]["id"] and len(db[notes_.COLLECTION].rows) == 1
    clash = _write(db, text="Something else")
    assert clash.status_code == 409 and clash.json()["detail"]["code"] == "staff_note_id_reused"
    assert len(audit) == 1  # a replay is not a second write


def test_owners_riders_guardians_and_other_barns_never_reach_a_note(audit):
    db = _seeded_db()
    _write(db)
    db.horses.rows[0]["owner_id"] = "owner-1"  # even the horse's own owner
    other_barn = _user("manager-9", "barn_manager", barn_id="barn-2")
    for outsider in (OWNER, RIDER, PARENT, other_barn):
        c = _client(db, outsider)
        assert c.get(COMET).status_code == 404, outsider["id"]
        assert c.post(COMET, json={"request_id": "note-000002", "text": "x"}).status_code == 404, outsider["id"]


def test_staff_who_speak_for_the_horse_or_lease_it_are_who_the_notes_are_kept_from(audit):
    db = _seeded_db()
    _write(db, MANAGER, request_id="note-000009")
    comet = db.horses.rows[0]
    comet["owner_id"] = "groom-1"  # a groom boarding her own horse where she works
    assert _client(db, GROOM).get(COMET).status_code == 404
    assert _write(db, GROOM, request_id="note-000010").status_code == 404
    comet["owner_id"] = None
    comet["lessee_user_ids"] = ["groom-1"]  # listed as leasing it, whatever the lease's state
    assert _client(db, GROOM).get(COMET).status_code == 404
    comet["lessee_user_ids"] = []
    comet["secondary_owner_ids"] = ["own-rec-1"]  # a linked owner record whose person is the groom
    db.seed("owners", [{"id": "own-rec-1", "barn_id": "barn-1", "user_id": "groom-1"}])
    assert _client(db, GROOM).get(COMET).status_code == 404
    comet["secondary_owner_ids"] = []
    comet["trainer_id"] = "trainer-1"
    comet["owner_id"] = "trainer-1"  # an assigned trainer who owns the horse
    assert _client(db, TRAINER).get(COMET).status_code == 404
    comet["owner_id"] = "manager-1"  # the barn's horses are often in management's name
    assert _client(db, MANAGER).get(COMET).status_code == 200
    comet["owner_id"] = None
    assert _client(db, GROOM).get(COMET).status_code == 200  # no longer linked: reads as staff again


def test_a_trainer_works_only_the_horses_assigned_to_them(audit):
    db = _seeded_db()
    assert _write(db, TRAINER, COMET).status_code == 200
    assert _write(db, TRAINER, DUKE, request_id="note-000002").status_code == 404
    assert _client(db, TRAINER_2).get(COMET).status_code == 404
    assert _write(db, TRAINER_2, DUKE, request_id="note-000003").status_code == 200


def test_only_the_author_or_management_edits_and_a_stale_version_never_overwrites(audit):
    db = _seeded_db()
    note = _write(db).json()["note"]
    url = f"{COMET}/{note['id']}"
    other_staff = _client(db, _user("groom-2", "groom"))
    assert other_staff.patch(url, json={"version": 1, "text": "Mine now"}).status_code == 403
    assert _client(db, GROOM).patch(url, json={"text": "No version"}).status_code == 422
    edited = _client(db, GROOM).patch(url, json={"version": 1, "text": "Kicks out when girthed; go slow, one hole"})
    assert edited.status_code == 200, edited.text
    assert edited.json()["note"]["version"] == 2
    stale = _client(db, MANAGER).patch(url, json={"version": 1, "text": "Overwrite"})
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "staff_note_changed"
    assert stale.json()["detail"]["note"]["text"].endswith("one hole")  # the editor sees what changed
    by_manager = _client(db, MANAGER).patch(url, json={"version": 2, "text": "Girth slowly, one hole at a time"})
    assert by_manager.status_code == 200
    history = by_manager.json()["note"]["history"]
    assert [h["action"] for h in history] == ["written", "edited", "edited"]
    assert history[1]["previous_text"].startswith("Kicks out when girthed quickly")
    assert history[2]["by"]["user_id"] == "manager-1" and [h["version"] for h in history] == [1, 2, 3]


def test_archiving_keeps_the_note_and_closes_it(audit):
    db = _seeded_db()
    note = _write(db).json()["note"]
    url = f"{COMET}/{note['id']}"
    done = _client(db, GROOM).post(f"{url}/archive", json={"version": 1, "reason": "Resolved with new girth"})
    assert done.status_code == 200 and done.json()["note"]["archived"]["reason"] == "Resolved with new girth"
    assert _client(db, GROOM).get(COMET).json()["items"] == []
    kept = _client(db, MANAGER).get(COMET, params={"include_archived": "true"}).json()["items"]
    assert [n["id"] for n in kept] == [note["id"]] and kept[0]["text"].startswith("Kicks out")
    again = _client(db, GROOM).patch(url, json={"version": 2, "text": "Back"})
    assert again.status_code == 409 and again.json()["detail"]["code"] == "staff_note_archived"
    assert [a["action"] for a in audit] == ["care.staff_note.written", "care.staff_note.archived"]


def test_text_is_required_and_bounded(audit):
    db = _seeded_db()
    assert _write(db, text="   ").status_code == 422
    assert _write(db, text="x" * (notes_.MAX_TEXT + 1)).status_code == 422
    assert _client(db, GROOM).post(COMET, json={"text": "no id"}).status_code == 422


def test_off_by_default():
    assert notes_.enabled({}) is False and notes_.enabled({notes_.ENV: "true"}) is True


def test_nothing_else_in_the_backend_reads_staff_notes():
    """No owner, AI, digest, export or provider path may read the collection or the module."""
    allowed = {BACKEND / "core" / "care_staff_notes.py", BACKEND / "routes" / "care_staff_notes.py",
               BACKEND / "server.py", BACKEND / "core" / "care_capability_matrix.py",
               BACKEND / "core" / "care_note_review.py",  # T5 moves a legacy note in through write() only; it reads none
               BACKEND / "core" / "horse_merge_registry.py"}  # a name in a list of collections reads nothing and moves nothing
    pattern = re.compile(r"horse_staff_notes|care_staff_notes")
    readers = sorted(str(p.relative_to(BACKEND)) for p in BACKEND.rglob("*.py")
                     if "tests" not in p.parts and p not in allowed and pattern.search(p.read_text(errors="ignore")))
    assert readers == []
