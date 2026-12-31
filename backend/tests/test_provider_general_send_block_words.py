"""FF-28-R008 (G-141): the words a blocked sender reads on POST /api/messages.

compose_message answers a send that would reach someone who has blocked the sender with NO_ELIGIBLE_RECIPIENT. A
service provider is told instead that the barn's managers can still be written to (BLOCKED_PROVIDER, approved 27 Dec
2026). Their own route marks its send ``provider_message``; on POST /api/messages, which marks nothing, the sender's
role in the request says it. Every other sender keeps the plain words. No database: test_minor_messaging_rules'
in-memory harness, with the contact-block switch on.
"""
from core import contact_blocks
from test_minor_messaging_rules import _db, _messages_client

FARRIER = {"id": "farrier-1", "role": "farrier", "barn_id": "barn-1", "full_name": "Fern", "account_status": "active"}
GROOM = {"id": "groom-1", "role": "groom", "barn_id": "barn-1", "full_name": "Gil", "account_status": "active"}


def _send(monkeypatch, sender, *, blocked):
    """``sender`` writes again to the owner (grown-1), who wrote to them first in barn-1 (m0) and whom they have
    answered once (m1). With ``blocked`` the owner has blocked them there, as POST /contact-blocks does from m1's
    author. Returns the answer and the ids of the messages stored after it."""
    monkeypatch.setenv("COMMS_FEATURES", contact_blocks.GATE)
    db = _db()
    db.users.rows.append(dict(sender))
    db.barns.rows.append({"id": "barn-1", "status": "active"})
    db.horses.rows.append({"id": "h1", "barn_id": "barn-1", "name": "Comet", "owner_user_ids": ["grown-1"]})
    db.horse_provider_assignments.rows.append({"id": "g1", "status": "active", "provider_user_id": "farrier-1",
                                               "horse_id": "h1", "barn_id": "barn-1", "category": "farrier"})
    db.messages.rows.append({"id": "m0", "barn_id": "barn-1", "from_user_id": "grown-1", "to_user_id": sender["id"],
                             "subject": "Shoe", "body": "Lost a shoe", "visibility": "staff_only"})
    db.messages.rows.append({"id": "m1", "barn_id": "barn-1", "from_user_id": sender["id"], "to_user_id": "grown-1",
                             "subject": "Re: Shoe", "body": "Next week.", "visibility": "staff_only"})
    if blocked:
        db[contact_blocks.BLOCKS].rows.append({"id": "b1", "barn_id": "barn-1", "blocker_user_id": "grown-1",
                                               "blocked_user_id": sender["id"]})
    answer = _messages_client(db, sender).post(
        "/api/messages", json={"to_user_id": "grown-1", "subject": "Re: Shoe", "body": "Coming Tuesday."})
    return answer, [m["id"] for m in db.messages.rows]


def test_a_blocked_farriers_send_on_messages_is_told_the_barns_managers_can_still_be_written_to(monkeypatch):
    answer, stored = _send(monkeypatch, FARRIER, blocked=True)
    assert (answer.status_code, answer.json()["detail"], stored) == (422, {
        "code": "NO_ELIGIBLE_RECIPIENT",
        "message": "No one you chose can receive this message. You can still write to the barn's managers.",
    }, ["m0", "m1"])


def test_an_unblocked_farriers_send_on_messages_still_goes(monkeypatch):
    answer, stored = _send(monkeypatch, FARRIER, blocked=False)
    assert (answer.status_code, stored) == (200, ["m0", "m1", "msg-new"]), answer.text


def test_a_blocked_groom_on_messages_keeps_the_plain_words(monkeypatch):
    answer, stored = _send(monkeypatch, GROOM, blocked=True)
    assert (answer.status_code, answer.json()["detail"], stored) == (422, {
        "code": "NO_ELIGIBLE_RECIPIENT",
        "message": "No one you chose can receive this message. Choose another recipient."}, ["m0", "m1"])
