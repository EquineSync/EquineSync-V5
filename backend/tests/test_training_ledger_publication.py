"""#1812: a trainer's per-session publication choice across both owner reads."""

import pytest

from tests.test_training_programs import BARN, db, h, ok, on  # noqa: F401 (shared fixtures)


PERFORMANCE = "/api/owner-portal/training-performance"
LEDGER = "/api/horse-ledger/h1/owner-summary"
PRIVATE_NOTE = "Synthetic staff-only observation"
WORK = {"date": "2026-11-03", "discipline": "Flatwork", "exercises": "Circles",
        "rating": 4, "homework": "Practice transitions", "notes": PRIVATE_NOTE}


def historical(db, session_id="older", **fields):
    db.training.insert_one({"id": session_id, "horse_id": "h1", "barn_id": BARN,
                            "trainer_id": "trainer_tp", **WORK, **fields})


def share(client, session_id, choice, actor="trainer_tp"):
    return client.post(f"/api/training/{session_id}/share", headers=h(actor),
                       json={"owner_visible": choice})


def owner_reads(client):
    headers = h("owner_tp")
    ledger = ok(client.get(LEDGER, headers=headers))
    performance = ok(client.get(PERFORMANCE, headers=headers))
    return ledger["training_summary"]["recent_training"], performance["ride_logs"]


def events(db, session_id):
    return list(db.lesson_training_events.find({"collection": "training", "record_id": session_id},
                                               {"_id": 0}).sort("_id", 1))


def test_trainer_shares_withdraws_and_repeats_without_losing_history(client, db):
    created = ok(client.post("/api/training", headers=h("trainer_tp"), json={"horse_id": "h1", **WORK}))
    session_id = created["id"]
    assert created["trainer_id"] == "trainer_tp"
    assert owner_reads(client) == ([], [])

    shared = ok(share(client, session_id, True))
    assert shared["id"] == session_id and shared["owner_visible"] is True
    assert shared["visibility"] == "owner_visible" and shared["notes"] == PRIVATE_NOTE
    assert shared["owner_shared_by_user_id"] == "trainer_tp" and shared["owner_shared_at"]
    for logs in owner_reads(client):
        assert [log["id"] for log in logs] == [session_id]
        assert {k: logs[0][k] for k in ("exercises", "rating", "homework")} == {
            "exercises": "Circles", "rating": 4, "homework": "Practice transitions",
        }
        assert logs[0]["shared_at"] == shared["owner_shared_at"]
        assert "notes" not in logs[0] and PRIVATE_NOTE not in str(logs)

    withdrawn = ok(share(client, session_id, False))
    assert withdrawn["id"] == session_id and withdrawn["owner_visible"] is False
    assert withdrawn["visibility"] == "internal" and withdrawn["notes"] == PRIVATE_NOTE
    assert withdrawn["owner_shared_at"] == shared["owner_shared_at"]
    assert withdrawn["owner_unshared_by_user_id"] == "trainer_tp" and withdrawn["owner_unshared_at"]
    assert owner_reads(client) == ([], [])
    history = events(db, session_id)
    assert [(e["event_type"], e["created_by_user_id"]) for e in history] == [
        ("training.shared_with_owner", "trainer_tp"), ("training.unshared_from_owner", "trainer_tp"),
    ]

    assert ok(share(client, session_id, False)) == withdrawn
    assert owner_reads(client) == ([], [])
    assert events(db, session_id) == history
    assert ok(client.get(PERFORMANCE, headers=h("trainer_tp")))["ride_logs"] == [withdrawn]


@pytest.mark.parametrize("stored,published", [
    pytest.param({}, False, id="missing"),
    pytest.param({"visibility": "owner_visible"}, False, id="text-only-owner-visible"),
    pytest.param({"visibility": "shared_with_owner"}, False, id="text-only-shared"),
    pytest.param({"owner_visible": False, "visibility": "owner_visible"}, False, id="withdrawn-with-text"),
    pytest.param({"owner_visible": None, "visibility": "shared_with_owner"}, False, id="null-with-text"),
    pytest.param({"owner_visible": "true", "visibility": "owner_visible"}, False, id="string-with-text"),
    pytest.param({"owner_visible": 1}, False, id="integer-one"),
    pytest.param({"owner_visible": [True]}, False, id="array-containing-true"),
    pytest.param({"owner_visible": True}, True, id="boolean-only"),
    pytest.param({"owner_visible": True, "visibility": "internal"}, True, id="boolean-with-stale-text"),
])
def test_owner_reads_require_scalar_boolean_without_rewriting_history(client, db, stored, published):
    historical(db, **stored)
    before = db.training.find_one({"id": "older"})
    results = owner_reads(client)
    assert db.training.find_one({"id": "older"}) == before
    expected = ["older"] if published else []
    assert [[row["id"] for row in logs] for logs in results] == [expected, expected]


def test_recent_ledger_window_counts_only_published_sessions(client, db):
    historical(db, "published", owner_visible=True)
    for day in range(4, 10):
        historical(db, f"array-{day}", date=f"2026-11-{day:02d}", owner_visible=[True])
    ledger, performance = owner_reads(client)
    assert [row["id"] for row in performance] == ["published"]
    assert [row["id"] for row in ledger] == ["published"]


@pytest.mark.parametrize("stored,choice", [
    pytest.param({"visibility": "shared_with_owner"}, False, id="withdraw-text-only"),
    pytest.param({"owner_visible": False, "visibility": "owner_visible"}, False, id="withdraw-stale-text"),
    pytest.param({"owner_visible": "false", "visibility": "internal"}, True, id="share-string"),
    pytest.param({"owner_visible": 1, "visibility": "owner_visible"}, True, id="share-integer-one"),
    pytest.param({"owner_visible": True, "visibility": "internal"}, True, id="share-stale-text"),
])
def test_explicit_trainer_choice_reconciles_the_selected_session(client, db, stored, choice):
    historical(db, **stored)
    historical(db, "untouched", visibility="shared_with_owner")
    other = db.training.find_one({"id": "untouched"})
    visibility = "owner_visible" if choice else "internal"
    changed = ok(share(client, "older", choice))
    assert changed.get("owner_visible") is choice and changed.get("visibility") == visibility
    assert changed["id"] == "older" and changed["notes"] == PRIVATE_NOTE
    saved = db.training.find_one({"id": "older"}, {"_id": 0})
    assert saved.get("owner_visible") is choice and saved.get("visibility") == visibility
    expected = ["older"] if choice else []
    assert [[row["id"] for row in logs] for logs in owner_reads(client)] == [expected, expected]
    history = events(db, "older")
    assert ok(share(client, "older", choice)) == changed
    assert events(db, "older") == history
    assert db.training.find_one({"id": "untouched"}) == other


def test_only_authorized_writers_may_change_publication(client, db):
    historical(db, owner_visible=False, visibility="internal")
    before = db.training.find_one({"id": "older"})
    for actor, status in (("trainer_2", 404), ("owner_tp", 403), ("other_bm", 404)):
        assert share(client, "older", True, actor).status_code == status
    assert db.training.find_one({"id": "older"}) == before
    assert events(db, "older") == []
    shared = ok(share(client, "older", True, "manager_tp"))
    assert shared["owner_shared_by_user_id"] == "manager_tp"
    assert client.get(LEDGER, headers=h("owner_other")).status_code == 404
    assert ok(client.get(PERFORMANCE, headers=h("owner_other")))["ride_logs"] == []


def test_cancelled_published_history_keeps_owner_projection_and_staff_detail(client, db):
    cancelled_at = "2026-11-04T12:00:00+00:00"
    historical(db, owner_visible=True, status="cancelled", cancelled_at=cancelled_at,
               cancel_reason="Synthetic private cancellation reason")
    before = db.training.find_one({"id": "older"}, {"_id": 0})
    assert share(client, "older", False).status_code == 409
    assert db.training.find_one({"id": "older"}, {"_id": 0}) == before
    for logs in owner_reads(client):
        assert [row["id"] for row in logs] == ["older"]
        assert logs[0]["cancelled"] is True and logs[0]["cancelled_at"] == cancelled_at
        assert "cancel_reason" not in logs[0] and "notes" not in logs[0]
    assert ok(client.get(PERFORMANCE, headers=h("trainer_tp")))["ride_logs"] == [before]
