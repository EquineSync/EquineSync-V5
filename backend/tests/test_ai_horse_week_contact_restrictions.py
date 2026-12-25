"""G-113: a stored "How was my horse's week?" summary (core/ai_horse_week.py) made before a guardian's contact
restriction can hold the restricted author's update. For the minor the restriction protects it is stale, with C47 on or
off: not served, listed, replayed or opened as its original source, and the next ask rebuilds it without that update.
An adult reader keeps theirs, and once the restriction is withdrawn the stored week is served again.

Actual routes with the in-memory DB of test_ai_horse_week.py. The reader is resolved as a minor by patching
core/owner_update_readers.py's minor and is_minor_reader lookups, as that file's C47 tests do.
"""
import pytest

from test_ai_care_checklists import environment  # noqa: F401  (autouse key setup)
from test_ai_horse_week import ROOT, _prepare, setup

KID = {"user_id": "owner-a", "student_profile_id": "sp-a", "guardian_user_ids": ["mom"],
       "minor_status": "minor_13_to_17"}


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("AI_FEATURES", "assistant_horse_week")


def _reader(monkeypatch, state):
    """The reader owner-a is resolved as a minor while ``state["minor"]`` is true."""
    from core import owner_update_readers as readers

    async def row(_db, user):
        return dict(KID) if state["minor"] and user.get("id") == "owner-a" else None

    async def is_minor(_db, user):
        return bool(state["minor"]) and user.get("id") == "owner-a"
    monkeypatch.setattr(readers, "minor_row", row, raising=False)
    monkeypatch.setattr(readers, "is_minor_reader", is_minor)


def _week(monkeypatch, *, c47=False, minor=True):
    state = {"minor": minor}
    if c47:
        monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
    else:
        monkeypatch.delenv("COMMS_FEATURES", raising=False)
    _reader(monkeypatch, state)
    db, _extractor, client = setup()
    db.users.rows.append({"id": "tr", "barn_id": "barn", "role": "trainer", "minor_status": "adult"})
    db.owner_updates.rows[0].update({"author_user_id": "tr", "author_may_reach_minors": True})
    return db, client, state


def _restrict(db, *, status="active"):
    """The guardian (mom) asks that the trainer who wrote u1 not contact the reader (sp-a)."""
    db.minor_contact_restrictions.rows.append({
        "id": "restriction-tr", "student_profile_id": "sp-a", "barn_id": "barn", "scope": "adult",
        "adult_user_id": "tr", "guardian_user_id": "mom", "status": status})


def _original(client, job_id):
    return client.get(f"/api/ai/draft-jobs/{job_id}/original-source")


@pytest.mark.parametrize("c47", [True, False])
def test_a_week_stored_before_a_restriction_is_stale_for_the_minor_and_the_next_ask_leaves_the_update_out(
        on, monkeypatch, c47):
    db, client, _state = _week(monkeypatch, c47=c47)
    old = _prepare(client, "week-before")
    assert "June was a star" in _original(client, old).text
    _restrict(db)
    refused = client.get(f"{ROOT}/jobs/{old}")
    assert refused.status_code == 409 and "June was a star" not in refused.text
    opened = _original(client, old)
    assert opened.status_code == 409 and "June was a star" not in opened.text
    assert client.get(ROOT + "/create-receipts/week-before").status_code == 409
    replay = client.get(ROOT + "/context?subject=h1").json()
    assert client.post(ROOT + "/prepare", json={"request_id": "week-before", "source_version": replay["source_version"],
                                                "subject": "h1"}).status_code == 409
    assert client.get(ROOT + "/jobs?subject=h1").json()["jobs"] == []
    assert "update:u1" not in [s["id"] for s in replay["sources"]]
    new = _prepare(client, "week-after")
    assert client.get(f"{ROOT}/jobs/{new}").status_code == 200
    fresh = _original(client, new)
    assert fresh.status_code == 200 and "June was a star" not in fresh.text
    assert [j["id"] for j in client.get(ROOT + "/jobs?subject=h1").json()["jobs"]] == [new]


def test_the_stored_week_is_held_from_the_minor_the_restriction_protects_only(on, monkeypatch):
    db, client, state = _week(monkeypatch, minor=False)
    old = _prepare(client, "week-reader")
    _restrict(db)
    assert client.get(f"{ROOT}/jobs/{old}").status_code == 200              # an adult reader keeps it
    assert [j["id"] for j in client.get(ROOT + "/jobs?subject=h1").json()["jobs"]] == [old]
    state["minor"] = True                                                    # read as the minor it protects
    assert client.get(f"{ROOT}/jobs/{old}").status_code == 409


def test_a_withdrawn_restriction_serves_the_stored_week_again(on, monkeypatch):
    db, client, _state = _week(monkeypatch)
    old = _prepare(client, "week-withdrawn")
    _restrict(db)
    assert client.get(f"{ROOT}/jobs/{old}").status_code == 409
    db.minor_contact_restrictions.rows[0]["status"] = "withdrawn"
    assert client.get(f"{ROOT}/jobs/{old}").status_code == 200
    assert "June was a star" in _original(client, old).text
