"""Founder B7-5, lead 1 Nov 2026: a parent reaches a horse's owner surfaces (owner summary, owner service requests,
owner horse lists) only as a verified guardian of a minor who owns it, through a guardian link that still stands.
Being named on the horse record (guardian_user_id / guardian_user_ids) is not enough. Fake DB, no network."""
from __future__ import annotations

from typing import Any, Dict

import pytest

from test_owner_sees_everything import _client, _db

KID = "kid-1"
GOOD = {"id": "parent-ok", "role": "parent", "barn_id": "barn-1", "email": "ok@x.test"}
SUSPENDED = {"id": "parent-bad", "role": "parent", "barn_id": "barn-1", "email": "bad@x.test"}
RECORD_ONLY = {"id": "parent-rec", "role": "parent", "barn_id": "barn-1", "email": "rec@x.test"}
UNNAMED = {"id": "parent-new", "role": "parent", "barn_id": "barn-1", "email": "new@x.test"}
LINK = {"student_profile_id": "sp-kid", "barn_id": "barn-1", "status": "active", "authority_scopes": ["COMMUNICATION"]}


def _world(monkeypatch) -> Any:
    db = _db()
    db.users.rows += [dict(u) for u in (GOOD, SUSPENDED, RECORD_ONLY, UNNAMED)]
    db.users.rows.append({"id": KID, "role": "rider", "barn_id": "barn-1"})
    # The horse record names three parents; only the links decide.
    db.horses.rows.append({"id": "h-kid", "barn_id": "barn-1", "name": "Pip", "primary_owner_id": KID,
                           "guardian_user_ids": ["parent-ok", "parent-bad", "parent-rec"]})
    db.student_profiles.rows.append({"id": "sp-kid", "barn_id": "barn-1", "user_id": KID})
    db.guardian_links.rows += [
        {"id": "gl-ok", "guardian_user_id": "parent-ok", **LINK},
        {"id": "gl-bad", "guardian_user_id": "parent-bad", "suspended_at": "2026-10-01T00:00:00+00:00", **LINK},
        {"id": "gl-new", "guardian_user_id": "parent-new", **LINK},
    ]

    async def resolve(db_, *, barn_id, user_ids):  # the message path: active links, status alone
        return ([{"user_id": KID, "student_profile_id": "sp-kid",
                  "guardian_user_ids": ["parent-ok", "parent-bad", "parent-new"]}] if KID in list(user_ids) else [])
    monkeypatch.setattr("core.minor_communication.resolve_minor_recipients", resolve)
    return db


def _listed(db, user: Dict[str, Any]) -> list:
    r = _client(db, user).get("/api/owner/horses")
    assert r.status_code == 200, r.text
    return [h["id"] for h in r.json()["items"]]


@pytest.mark.parametrize("path", ["/api/horse-ledger/h-kid/owner-summary",
                                  "/api/horse-ledger/h-kid/owner-service-requests"])
def test_only_a_guardian_whose_link_stands_opens_the_owner_surfaces(monkeypatch, path):
    db = _world(monkeypatch)
    assert _client(db, GOOD).get(path).status_code == 200
    assert _client(db, UNNAMED).get(path).status_code == 200  # verified, though the record does not name them
    for user in (SUSPENDED, RECORD_ONLY):
        assert _client(db, user).get(path).status_code == 404, user["id"]  # no existence leak either


def test_the_owner_horse_lists_follow_the_links_not_the_horse_record(monkeypatch):
    db = _world(monkeypatch)
    assert "h-kid" in _listed(db, GOOD) and "h-kid" in _listed(db, UNNAMED)
    assert "h-kid" not in _listed(db, SUSPENDED)
    assert "h-kid" not in _listed(db, RECORD_ONLY)
    r = _client(db, GOOD).get("/api/owner-portal/horses")
    assert r.status_code == 200 and "h-kid" in [h["id"] for h in r.json()["items"]]


def test_a_parent_cannot_raise_an_owner_request_from_the_horse_record_alone(monkeypatch):
    db = _world(monkeypatch)
    body = {"request_type": "farrier", "details": "Loose shoe", "request_id": "req-rec-000001"}
    assert _client(db, RECORD_ONLY).post("/api/horse-ledger/h-kid/owner-service-requests", json=body).status_code == 404
    assert not [r for r in db.service_requests.rows if r.get("owner_user_id") == "parent-rec"]
