"""The dashboard feed leaves out served reads only, by the recent lists' clause (after G1a-2).

The feed (`GET /api/admin/portal/activity`) took every `admin.` action and then left out each
action that began with one of `_ACTIVITY_EXCLUDE_PREFIXES`, whatever its outcome. Assist stores a
refused read and a missing-id lookup under `admin.assist.read.<scope>` with outcome `denied` or
`not_found`, so the feed hid both; and its `admin.portal.me` entry was a prefix, so any action
that only began with those letters was hidden too. The feed now leaves rows out with
`core/audit.not_a_served_read()`, the clause G1a-2 gave the five recent lists: a row goes only when
its action is a read action and its outcome is exactly `success`.

FD-0 holds the reported list to that clause (it reads the list, not the query). FD-1 makes the refusals through the routes, older
than more served reads than the feed's limit, and reads the feed. FD-2 holds the user page's
match on the user's own rows to a real email.
"""
from __future__ import annotations

import re
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest


ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from core import audit  # noqa: E402
from routes.admin_portal._helpers import _ACTIVITY_EXCLUDE_PREFIXES, _ACTIVITY_PREFIXES  # noqa: E402
from test_admin_audit_p01e2 import _super_admin  # noqa: E402
from test_admin_read_rows_and_references_g1a2 import (  # noqa: E402
    LONGER, _load_portal, _older_rows, _pairs, _served_read, _ticket, _view,
)

LIMIT = 25


@pytest.fixture
def actor(client, isolated_app_database):
    """A super admin with a support ticket, as in the G1a-2 tests."""
    db = isolated_app_database
    uid, barn, headers = _super_admin(db)
    email = db.users.find_one({"id": uid})["email"]
    ticket = _ticket(client, db, uid, headers)
    return SimpleNamespace(db=db, client=client, uid=uid, barn=barn, headers=headers, email=email, ticket=ticket)


def _feed(actor, limit: int = LIMIT) -> dict:
    r = actor.client.get(f"/api/admin/portal/activity?limit={limit}", headers=actor.headers)
    assert r.status_code == 200, r.text[:200]
    return r.json()


def _in_allowlist(action: str) -> bool:
    return any(re.match("^" + p, action, re.I) for p in _ACTIVITY_PREFIXES)


def test_fd0_every_entry_the_feed_reports_as_left_out_is_a_read_action_under_the_shared_clause():
    action_arm = re.compile(audit.not_a_served_read()["$or"][0]["action"]["$regex"])
    for entry in _ACTIVITY_EXCLUDE_PREFIXES:
        assert not action_arm.search(entry), f"{entry!r} is reported as left out but is not a read action"
    assert action_arm.search(LONGER), "an action that only starts with admin.portal.me is not a read"


def test_fd1_the_feed_keeps_refusals_and_leaves_out_served_reads(actor, monkeypatch):
    """Older rows first: the portal refusing the administrator (two permission.denied rows),
    Assist finding no such account (not_found), Assist refusing a facility read without an
    emergency-access grant (denied), and an action that only starts with admin.portal.me. Then
    more served reads than the feed's limit. The feed shows every older kind its allowlist
    takes, and no served read."""
    kept = {pair for pair in _older_rows(actor, monkeypatch) if _in_allowlist(pair[0])}
    assert kept == {("permission.denied", "denied"), (LONGER, "success"),
                    ("admin.assist.read.account", "not_found"), ("admin.assist.read.facility", "denied")}, kept
    _load_portal(actor, LIMIT + 1)
    _view(actor, 2)
    r = actor.client.get(f"/api/admin/portal/assist/accounts/{actor.uid}", headers=actor.headers,
                         params={"reason": "feed check"})
    assert r.status_code == 200, r.text[:200]
    served = {"actor_user_id": actor.uid, "outcome": "success",
              "action": {"$in": ["admin.portal.me", "admin.assist.read.account"]}}
    assert actor.db.audit_log.count_documents(served) > LIMIT    # more served reads than the feed shows
    listed = _pairs(_feed(actor)["items"])
    assert kept <= set(listed), listed
    assert not [x for x in listed if _served_read(x)], listed


def test_fd2_the_user_page_matches_rows_by_the_user_only_through_a_real_email(actor):
    """The account is seeded as a row because no route makes an account without an email today
    (every route that creates a user takes one, and deletion leaves a tombstone address). If one
    existed, an {"actor_email": None} arm would match every row with no actor email; this holds
    the guard against that."""
    uid = uuid.uuid4().hex
    actor.db.users.insert_one({"id": uid, "full_name": "No Email", "role": "rider", "barn_id": actor.barn,
                               "account_status": "active", "created_at": "2026-12-01T00:00:00+00:00"})
    stranger = {"id": uuid.uuid4().hex, "ts": "2026-12-02T00:00:00+00:00", "action": "user.status.changed",
                "outcome": "success", "barn_id": actor.barn, "resource_type": "user",
                "resource_id": uuid.uuid4().hex, "metadata": {}}
    actor.db.audit_log.insert_one(dict(stranger))    # about someone else, with no actor email
    own = dict(stranger, id=uuid.uuid4().hex, resource_id=uid)
    actor.db.audit_log.insert_one(dict(own))         # about this account
    r = actor.client.get(f"/api/admin/portal/users/{uid}", headers=actor.headers)
    assert r.status_code == 200, r.text[:200]
    ids = [row["id"] for row in r.json()["recent_audit"]]
    assert own["id"] in ids and stranger["id"] not in ids, ids

