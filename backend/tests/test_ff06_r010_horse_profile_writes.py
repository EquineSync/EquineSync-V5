"""FF-06-R010: a horse-detail edit never overwrites what someone else changed, and lands once.

PATCH /horses/{id} with ``request_id`` and ``base`` (the value of each changed field as the editor read it):
edits to different fields both land; an edit to a field someone else changed is refused, naming it; a retry
with the same id returns the recorded outcome without writing twice, including after an interrupted attempt;
the same id for a different change is refused. Without request_id the earlier behaviour holds.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import pytest  # noqa: E402

from core import horse_profile_writes as hpw  # noqa: E402
from test_removed_custodian_fence import MANAGER, OWNER, _client, _db  # noqa: E402

URL = "/api/horses/h-duke"


@pytest.fixture(autouse=True)
def _quiet_audit(monkeypatch):
    async def record(**kwargs):
        return None
    monkeypatch.setattr("core.audit.record", record)


def _horse(db):
    return next(h for h in db.horses.rows if h["id"] == "h-duke")


def _edit(db, user, request_id, base, **fields):
    return _client(db, user).patch(URL, json={**fields, "request_id": request_id, "base": base})


def test_edits_to_different_fields_both_land():
    db = _db()
    read = dict(_horse(db))
    assert _edit(db, OWNER, "req-color-0001", {"color": read.get("color")}, color="bay").status_code == 200
    assert _edit(db, MANAGER, "req-stall-0001", {"stall": read.get("stall")}, stall="B-2").status_code == 200
    horse = _horse(db)
    assert (horse["color"], horse["stall"], horse[hpw.VERSION_FIELD]) == ("bay", "B-2", 2)


def test_an_edit_to_a_field_someone_else_changed_is_refused_and_names_it():
    db = _db()
    read = dict(_horse(db))
    assert _edit(db, OWNER, "req-color-0001", {"color": read.get("color")}, color="bay").status_code == 200
    late = _edit(db, MANAGER, "req-color-0002", {"color": read.get("color"), "stall": read.get("stall")},
                 color="black", stall="C-3")
    assert late.status_code == 409, late.text
    detail = late.json()["detail"]
    assert detail["code"] == hpw.CONFLICT_CODE and detail["changed_fields"] == ["color"]
    assert detail["current"] == {"color": "bay"}
    horse = _horse(db)
    assert horse["color"] == "bay" and horse.get("stall") == read.get("stall")     # nothing of the late edit landed
    # The same request again answers the same way, without writing.
    again = _edit(db, MANAGER, "req-color-0002", {"color": read.get("color"), "stall": read.get("stall")},
                  color="black", stall="C-3")
    assert again.status_code == 409 and again.json()["detail"]["changed_fields"] == ["color"]


def test_a_retry_with_the_same_id_lands_once():
    db = _db()
    read = dict(_horse(db))
    first = _edit(db, OWNER, "req-goal-00001", {"training_goals": read.get("training_goals")}, training_goals="flat")
    assert first.status_code == 200
    again = _edit(db, OWNER, "req-goal-00001", {"training_goals": read.get("training_goals")}, training_goals="flat")
    assert again.status_code == 200 and _horse(db)[hpw.VERSION_FIELD] == 1


def test_the_same_id_for_a_different_change_is_refused():
    db = _db()
    read = dict(_horse(db))
    assert _edit(db, OWNER, "req-reuse-0001", {"color": read.get("color")}, color="bay").status_code == 200
    reused = _edit(db, OWNER, "req-reuse-0001", {"color": read.get("color")}, color="grey")
    assert reused.status_code == 409 and _horse(db)["color"] == "bay"


def test_an_interrupted_attempt_is_reconciled_from_the_horse():
    # Landed, but the receipt was never marked: the retry sees the horse's stamp and does not write again.
    db = _db()
    read = dict(_horse(db))
    base = {"color": read.get("color")}
    fp = hpw._fingerprint("h-duke", OWNER["id"], {"color": "bay"}, base)
    db[hpw.RECEIPTS].rows.append({"_id": "req-int-00001", "horse_id": "h-duke", "user_id": OWNER["id"],
                                  "fingerprint": fp, "status": hpw.PENDING})
    _horse(db).update({"color": "bay", hpw.LAST_REQUEST_FIELD: "req-int-00001", hpw.VERSION_FIELD: 1})
    out = _edit(db, OWNER, "req-int-00001", base, color="bay")
    assert out.status_code == 200 and _horse(db)[hpw.VERSION_FIELD] == 1
    assert db[hpw.RECEIPTS].rows[0]["status"] == hpw.APPLIED
    # Claimed, but the write never landed: the retry applies it, once.
    db2 = _db()
    read2 = dict(_horse(db2))
    base2 = {"stall": read2.get("stall")}
    fp2 = hpw._fingerprint("h-duke", OWNER["id"], {"stall": "D-4"}, base2)
    db2[hpw.RECEIPTS].rows.append({"_id": "req-int-00002", "horse_id": "h-duke", "user_id": OWNER["id"],
                                   "fingerprint": fp2, "status": hpw.PENDING})
    assert _edit(db2, OWNER, "req-int-00002", base2, stall="D-4").status_code == 200
    assert _horse(db2)["stall"] == "D-4" and _horse(db2)[hpw.VERSION_FIELD] == 1


def test_the_write_controls_are_checked():
    db = _db()
    assert _edit(db, OWNER, "short", {"color": None}, color="bay").status_code == 422
    assert _edit(db, OWNER, "req-base-00001", {}, color="bay").status_code == 422          # base must cover the edit
    assert _client(db, OWNER).patch(URL, json={"color": "bay", "request_id": "req-nobase-001"}).status_code == 422


def test_without_request_id_the_earlier_behaviour_holds_and_the_version_moves():
    db = _db()
    assert _client(db, OWNER).patch(URL, json={"color": "chestnut"}).status_code == 200
    horse = _horse(db)
    assert horse["color"] == "chestnut" and horse[hpw.VERSION_FIELD] == 1
