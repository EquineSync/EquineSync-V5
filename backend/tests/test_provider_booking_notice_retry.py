"""FF-27-R009 B2: a retried booking notice writes nothing at all (core/provider_booking_requests._notify).

A booking notice goes once per person, request and event. Its stable id already makes the store refuse a second row
for its reader. The check before the write also keeps a retry away from the minor-communication routing
(core/in_app_notices, founder C47), which writes each guardian's copy before the reader's own row. Without that check,
a retry would give a guardian linked since then a copy of the old notice, and no routing audit, because the store
then refuses the reader's row."""
import pytest

from tests.test_provider_booking_accept import ON, accept, premium
from tests.test_provider_booking_requests import MANAGER, OWNER, ready, seed, send, step_ups  # noqa: F401 (autouse)

ASKED = "provider_booking_request.share_asked_on_accept"


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", ON)


def _notices(db, rid):
    return sorted((n["user_id"], n["event_type"], n.get("guardian_copy_for") or "")
                  for n in db.notifications.find({"event_id": rid}, {"_id": 0}))


def test_a_retried_accept_writes_no_notice_even_for_a_guardian_linked_since(client, isolated_app_database, enabled,
                                                                            monkeypatch):
    db = seed(isolated_app_database)
    premium(db)
    lid = ready(client)
    # The barn's management asks; nothing is shared, so the accept stays accepted and a retry tells everyone again.
    rid = send(client, lid, MANAGER, horse_ids=["bk-h1"]).json()["id"]
    from core import care_item_instructions, minor_communication
    guardians = ["bk-guardian-1"]

    async def resolve(_db, *, barn_id, user_ids):   # the horse's owner is a minor with a guardian (C47)
        return [{"user_id": u, "rule": "guardian_copy", "guardian_user_ids": list(guardians)}
                for u in user_ids if u == OWNER]

    async def stands(_db, uid, _minor, scope=None):
        return True
    monkeypatch.setattr(minor_communication, "resolve_minor_recipients", resolve)
    monkeypatch.setattr(care_item_instructions, "guardian_stands_for_minor", stands)
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")

    r = accept(client, rid)
    assert r.status_code == 200, r.text
    first = _notices(db, rid)
    assert (OWNER, ASKED, "") in first and ("bk-guardian-1", ASKED, OWNER) in first, first

    guardians.append("bk-guardian-2")   # a second guardian is linked after the notices went
    r = accept(client, rid)             # a retry of the accept
    assert r.status_code == 200, r.text
    assert db.provider_booking_requests.find_one({"id": rid})["status"] == "accepted"
    assert _notices(db, rid) == first   # nothing new, not even a late copy for the guardian linked since
