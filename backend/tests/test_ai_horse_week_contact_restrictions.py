"""G-113: a stored "How was my horse's week?" summary (core/ai_horse_week.py) made before a guardian's contact
restriction can hold the restricted author's update. For the minor the restriction protects it is stale, with C47 on or
off: not served, listed, replayed or opened as its original source, and the next ask rebuilds it without that update.
An adult reader keeps theirs, and once the restriction is withdrawn the stored week is served again. A stored week that
can't name its updates (stored before they were kept, or holding one no longer found) is stale for a minor any active
restriction protects, and so is one whose check can't be read.

Actual routes with the in-memory DB of test_ai_horse_week.py. The reader is resolved as a minor by patching
core/owner_update_readers.py's minor and is_minor_reader lookups, as that file's C47 tests do.
"""
import pytest

from test_ai_care_checklists import environment  # noqa: F401  (autouse key setup)
from test_ai_horse_week import ROOT, _prepare, setup
from core.ai_cited_summaries import CONTEXT_KEY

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


def _restrict(db, *, status="active", adult="tr"):
    """The guardian (mom) asks that an adult, by default the trainer who wrote u1, not contact the reader (sp-a)."""
    db.minor_contact_restrictions.rows.append({
        "id": "restriction-" + adult, "student_profile_id": "sp-a", "barn_id": "barn", "scope": "adult",
        "adult_user_id": adult, "guardian_user_id": "mom", "status": status})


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
    listed = client.get(ROOT + "/jobs?subject=h1").json()["jobs"]
    assert [j["id"] for j in listed] == [new] and CONTEXT_KEY not in listed[0]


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


@pytest.mark.parametrize("held", ["no update ids", "an update gone"])
def test_a_stored_week_that_cannot_name_its_updates_is_stale_for_a_minor_any_restriction_protects(on, monkeypatch, held):
    """A week stored before its update ids were kept, or holding an update no longer found, can't show that its
    updates' authors are unrestricted, so a restriction naming any adult makes it stale for the minor."""
    db, client, _state = _week(monkeypatch)
    old = _prepare(client, "week-" + held.replace(" ", "-"))
    if held == "no update ids":
        job = next(row for row in db.ai_draft_jobs.rows if row["id"] == old)
        job[CONTEXT_KEY].pop("kept", None)
    else:
        db.owner_updates.rows = [row for row in db.owner_updates.rows if row["id"] != "u1"]
    assert client.get(f"{ROOT}/jobs/{old}").status_code == 200              # no restriction stands
    _restrict(db, adult="someone-else")
    assert client.get(f"{ROOT}/jobs/{old}").status_code == 409
    assert client.get(ROOT + "/jobs?subject=h1").json()["jobs"] == []
    db.minor_contact_restrictions.rows[0]["status"] = "withdrawn"
    assert client.get(f"{ROOT}/jobs/{old}").status_code == 200


def test_a_stored_week_whose_check_cannot_be_read_is_neither_served_nor_listed(on, monkeypatch):
    """Only the stored week's own check fails (its read of the week's updates by id); every other read works, so a
    check that let the week through on a failed read would serve it. An error that escapes the route is read as its
    reply, not raised, so it fails at the asserts too."""
    db, client, _state = _week(monkeypatch)
    old = _prepare(client, "week-unreadable")
    read = db.owner_updates.find

    def check_unreadable(query, projection=None, **kwargs):
        if isinstance(query.get("id"), dict) and "$in" in query["id"]:
            raise RuntimeError("the stored week's updates cannot be read")
        return read(query, projection, **kwargs)
    monkeypatch.setattr(db.owner_updates, "find", check_unreadable)
    monkeypatch.setattr(client._transport, "raise_server_exceptions", False)
    assert client.get(f"{ROOT}/jobs/{old}").status_code == 409
    listed = client.get(ROOT + "/jobs?subject=h1")
    assert listed.status_code == 200 and listed.json()["jobs"] == []
