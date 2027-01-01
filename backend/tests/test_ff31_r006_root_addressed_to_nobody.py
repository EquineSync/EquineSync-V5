"""FF-31-R006 PR 1, the lead's Q1: a root message addressed to nobody.

A root message with no to_user_id or to_role is barn-wide under barn_scope.message_visible_to: every staff member
reads it, and every member when it is not staff-only. So taking someone off it (dropping them from
participant_user_ids) changes nothing for GET /messages or for the staff conversation, which is for staff only. These
tests pin who can read such a message on main today, before and after someone is taken off it.

The lead's Q1 rule: when removal is built, it refuses to take anyone off a message that names nobody. These tests
change with that refusal. No fault-kit row names this file (the lead's answers 8066885399 and 8067742647 on #2354).
"""
from __future__ import annotations

import test_ff31_r006_owner_notice_access_lost as owner_side
from test_ff31_r006_owner_notice_access_lost import (
    GUS, HAL, MANAGER, OLIVE, PAT, ROOT_BODY, SUBJECT, SWITCHES, TRAINER, bell, headers, seed, send, take_off, told)

# The owner side's fixture: a client that answers a server error as 500.
answering = owner_side.answering

EVERYONE = (TRAINER, MANAGER, GUS, HAL, OLIVE, PAT)   # the barn's people, all with an active membership in it
STAFF = {TRAINER, MANAGER, GUS, HAL}                   # barn_scope.BARN_STAFF_ROLES


def who_reads(client, root):
    """For each person in the barn: (GET /messages lists the root, the staff conversation opens it with its body)."""
    out = {}
    for person in EVERYONE:
        listed = client.get("/api/messages", headers=headers(person))
        assert listed.status_code == 200, (person, listed.text)
        opened = client.get(f"/api/messages/{root}/conversation", headers=headers(person))
        assert opened.status_code in (200, 404), (person, opened.status_code, opened.text)
        out[person[2]] = (root in {m["id"] for m in listed.json()},
                          opened.status_code == 200 and ROOT_BODY in opened.text)
    return out


def test_an_owner_taken_off_a_root_addressed_to_nobody_still_reads_it_through_get_messages(
        answering, isolated_app_database, mongo_url, monkeypatch):
    """An owner-visible root that names nobody: every member of the barn lists it, before and after an owner is taken
    off it, and every staff member opens it. Q1: when removal is built, it refuses to take anyone off a message that
    names nobody; this test changes with that refusal."""
    monkeypatch.setenv("COMMS_FEATURES", SWITCHES)
    client, db = answering, isolated_app_database
    seed(db, mongo_url)
    root = send(client, MANAGER, participant_user_ids=[OLIVE[0], PAT[0]])   # management only: it names no addressee
    assert told([MANAGER[2]], root) == bell(client, OLIVE)
    expected = {person[2]: (True, person in STAFF) for person in EVERYONE}
    before = who_reads(client, root)
    assert before == expected, before
    take_off(db, OLIVE, [root])
    # The participant inbox follows the people named, so it no longer shows it to Olive ...
    inbox = client.get("/api/messages/inbox", headers=headers(OLIVE))
    assert inbox.status_code == 200 and inbox.json()["items"] == [], inbox.text
    # ... but GET /messages reads an unaddressed message as the barn's, so nobody's reading changes.
    after = who_reads(client, root)
    assert after == before, (before, after)


def test_a_groom_taken_off_a_staff_only_root_addressed_to_nobody_can_still_open_it(
        answering, isolated_app_database, mongo_url, monkeypatch):
    """A staff-only root that names nobody: every staff member lists it and opens it, before and after a groom is taken
    off it, and no owner reads it. Q1: when removal is built, it refuses to take anyone off a message that names
    nobody; this test changes with that refusal."""
    monkeypatch.setenv("COMMS_FEATURES", SWITCHES)
    client, db = answering, isolated_app_database
    seed(db, mongo_url)
    sent = client.post("/api/messages", headers=headers(MANAGER), json={
        "subject": SUBJECT, "body": ROOT_BODY, "visibility": "staff_only", "participant_user_ids": [GUS[0], HAL[0]]})
    assert sent.status_code == 200, sent.text
    root = sent.json()["id"]
    assert told([MANAGER[2]], root) == bell(client, GUS)
    expected = {person[2]: (person in STAFF, person in STAFF) for person in EVERYONE}
    before = who_reads(client, root)
    assert before == expected, before
    take_off(db, GUS, [root])
    after = who_reads(client, root)
    assert after == before, (before, after)
