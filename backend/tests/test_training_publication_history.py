"""A correction to one session's stored visibility preserves its real publication history."""

import pytest

from tests.test_training_ledger_publication import LEDGER, events, historical, share
from tests.test_training_programs import OTHER_BARN, db, h, ok, on  # noqa: F401 (shared fixtures)


@pytest.mark.parametrize("choice", [True, False], ids=["shared", "withdrawn"])
def test_correcting_visibility_preserves_the_previous_managers_action(client, db, choice):
    historical(db, owner_visible=False, visibility="internal")
    original = ok(share(client, "older", True, "manager_tp"))
    if not choice:
        original = ok(share(client, "older", False, "manager_tp"))
    history = events(db, "older")
    # Model a historical mismatch after a genuine manager action. A different authorized
    # actor confirms the existing publication choice on this one session.
    db.training.update_one({"id": "older"}, {"$set": {"visibility": "internal" if choice else "owner_visible"}})
    repaired = ok(share(client, "older", choice))
    assert repaired["visibility"] == original["visibility"]
    stamps = ("owner_shared_at", "owner_shared_by_user_id", "owner_unshared_at", "owner_unshared_by_user_id")
    assert {k: repaired.get(k) for k in stamps} == {k: original.get(k) for k in stamps}
    assert events(db, "older") == history


def test_confirming_private_on_a_text_only_session_creates_no_publication_history(client, db):
    historical(db, visibility="shared_with_owner")
    repaired = ok(share(client, "older", False))
    assert repaired.get("owner_visible") is False and repaired.get("visibility") == "internal"
    assert not {"owner_shared_at", "owner_shared_by_user_id", "owner_unshared_at", "owner_unshared_by_user_id"} & repaired.keys()
    assert events(db, "older") == []


def test_recent_ledger_keeps_six_newest_shared_logs_for_this_horse_at_this_barn(client, db):
    for day in range(1, 8):
        historical(db, f"here-{day}", date=f"2026-11-{day:02d}", owner_visible=True)
    # The horse's session at a different barn and a stablemate's session here are both published.
    historical(db, "away", barn_id=OTHER_BARN, trainer_id=None, trainer_name="other_bm",
               date="2026-11-08", owner_visible=True)
    historical(db, "stablemate", horse_id="h2", date="2026-11-09", owner_visible=True)
    ledger = ok(client.get(LEDGER, headers=h("owner_tp")))
    ids = [row["id"] for row in ledger["training_summary"]["recent_training"]]
    assert ids == ["here-7", "here-6", "here-5", "here-4", "here-3", "here-2"]
