"""G-124: an owner or parent reads what an announcement says, not who it went to.

A message to a custom audience stores its recipient list, the recipient policy and the delivery policy on the row
(``_apply_group_message_minor_rules`` in ``routes.backlog``). The owner portal's announcements route returned each
row whole. An owner or parent now reads the announcement's own fields, and staff read the row as stored.
"""
from __future__ import annotations

import copy

import pytest

from test_rf13_messaging_notifications_delivery_truth import _client

SENT_AT = "2026-07-06T09:05:00Z"
OWNER = {"id": "owner-1", "barn_id": "barn-1", "role": "horse_owner"}
PARENT = {"id": "parent-1", "barn_id": "barn-1", "role": "parent"}
ADMIN = {"id": "admin-1", "barn_id": "barn-1", "role": "admin"}
# What a custom-audience send stores beside the message, and the other fields the route finds a reader by.
RECIPIENTS = {
    "recipient_user_ids": ["owner-1", "parent-1", "owner-2"],
    "minor_recipient_policy": {"guardians_added": ["parent-1"]},
    "delivery_recipient_policy": {"delivered_user_ids": ["owner-1"], "held": [{"user_id": "owner-2"}]},
    "delivery_state": "logged_and_held",
    "owner_user_ids": ["owner-1", "owner-2"],
    "guardian_user_ids": ["parent-1"],
}
SAYS = {"subject": "Farrier on Friday", "body": "Bring them in by eight.", "audience": "custom", "channel": "in_app",
        "status": "sent"}
ROW = {"id": "custom-sent", "barn_id": "barn-1", "created_at": SENT_AT, "updated_at": SENT_AT, "created_by": "admin-1",
       "updated_by": "admin-1", "written_later": "anything", "data": {**SAYS, **RECIPIENTS, "written_later": "anything"}}
ANNOUNCEMENT_KEYS = {"id", "created_at", "updated_at", "data"}
ANNOUNCEMENT_DATA_KEYS = set(SAYS)
READERS = pytest.mark.parametrize("user", [OWNER, PARENT], ids=["owner", "parent"])


def _rows(user):
    client, db = _client(user)
    db.group_messages.rows.append(copy.deepcopy(ROW))
    r = client.get("/api/owner-portal/announcements")
    assert r.status_code == 200, r.text
    rows = r.json()
    assert isinstance(rows, list) and all(isinstance(row, dict) and row.get("id") for row in rows), rows
    return rows


def _read(user):
    return {row["id"]: row for row in _rows(user)}


@READERS
def test_an_announcement_reaches_an_owner_or_parent_without_its_recipients_or_delivery_record(user):
    rows = _read(user)
    assert "custom-sent" in rows, sorted(rows)
    data = rows["custom-sent"].get("data")
    assert sorted(set(data if isinstance(data, dict) else {}) & set(RECIPIENTS)) == []


@READERS
def test_an_owner_or_parent_reads_only_what_an_announcement_says(user):
    extra = []
    for rid, row in _read(user).items():
        data = row.get("data") if isinstance(row.get("data"), dict) else {}
        extra += [(rid, k) for k in sorted(set(row) - ANNOUNCEMENT_KEYS)]
        extra += [(rid, "data." + k) for k in sorted(set(data) - ANNOUNCEMENT_DATA_KEYS)]
    assert extra == []


@pytest.mark.parametrize("user, ids", [(OWNER, ["custom-sent", "owner-targeted", "owners-all"]),
                                       (PARENT, ["custom-sent", "guardian-targeted"])], ids=["owner", "parent"])
def test_an_owner_or_parent_still_reads_each_announcement_sent_to_them_newest_first(user, ids):
    """Guard, passes on main: the same announcements, newest first, with what each says and when. It catches a list
    of keys that leaves out one an announcement needs, and a change that drops a row or its order."""
    rows = _rows(user)
    assert [row.get("id") for row in rows] == ids
    row = rows[0]
    assert (row.get("created_at"), row.get("updated_at")) == (SENT_AT, SENT_AT)
    data = row.get("data")
    assert {k: (data if isinstance(data, dict) else {}).get(k) for k in SAYS} == SAYS


@pytest.mark.parametrize("role", ["admin", "barn_manager", "trainer"])
def test_staff_still_read_the_announcement_as_stored(role):
    """Guard, passes on main: each staff role the route serves reads the row whole. It catches the list applied to
    any of them."""
    assert _read({**ADMIN, "id": f"{role}-1", "role": role}).get("custom-sent") == ROW
