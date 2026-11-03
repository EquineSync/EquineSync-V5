"""FF-05-R001: resumable setup progress that is honest about what is done.

- Progress is kept per person and barn: setting up a second barn never shows or overwrites the first barn's
  steps; a record from before, with no barn on it, is adopted by the barn being read.
- PATCH /onboarding/progress is for the barn's setup roles, takes only known steps and statuses, carries only the
  current step's data, and marks a step complete only when the barn's saved records show it (review once every
  other required step is).
- The staff step counts people who accepted their invitation; an invitation still waiting is listed apart as a
  pending approval and never counts as done.
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path
from typing import Any, Dict

from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from test_owner_sees_everything import _RichDB  # noqa: E402
from core.permissions import require_setup_role  # noqa: E402
from routes import onboarding  # noqa: E402

OWNER_A = {"id": "u-setup", "role": "barn_owner", "barn_id": "barn-a", "email": "o@x.test"}
OWNER_B = {**OWNER_A, "barn_id": "barn-b"}            # the same person, signed in to a second barn
GROOM = {"id": "u-groom", "role": "groom", "barn_id": "barn-a", "email": "g@x.test"}


def _db() -> _RichDB:
    db = _RichDB()
    db.barns.rows += [{"id": "barn-a", "name": "Alpha"}, {"id": "barn-b", "name": "Beta"}]
    return db


def _client(db: _RichDB, user: Dict[str, Any]) -> TestClient:
    async def get_current_user():
        return dict(user)

    def clean(doc):
        if doc:
            doc.pop("_id", None)
        return doc

    async def list_collection(coll, query=None, sort_field=None, limit=500):
        return [clean(r) for r in await db[coll].find(query or {}, {"_id": 0}).to_list(limit)]

    app = FastAPI()
    app.include_router(onboarding.build_router(db=db, get_current_user=get_current_user, list_collection=list_collection,
                                               clean=clean, new_id=lambda: str(uuid.uuid4()),
                                               require_setup_role=require_setup_role, roles=[]), prefix="/api")
    return TestClient(app)


def _patch(db, user, body):
    return _client(db, user).patch("/api/onboarding/progress", json=body)


def test_a_second_barn_has_its_own_progress_and_never_overwrites_the_first():
    db = _db()
    db.locations.rows.append({"id": "loc-a", "barn_id": "barn-a", "name": "Barn A"})
    assert _patch(db, OWNER_A, {"step_id": "locations", "status": "complete"}).status_code == 200
    assert _patch(db, OWNER_A, {"current_step": "owners"}).status_code == 200
    second = _client(db, OWNER_B).get("/api/onboarding/progress").json()
    assert second["barn_id"] == "barn-b" and second["steps"]["locations"] == "pending" and second["current_step"] == "barn"
    assert _patch(db, OWNER_B, {"current_step": "horses"}).status_code == 200
    first = _client(db, OWNER_A).get("/api/onboarding/progress").json()
    assert (first["steps"]["locations"], first["current_step"]) == ("complete", "owners")
    assert len([r for r in db.onboarding_progress.rows if r["user_id"] == "u-setup"]) == 2


def test_a_record_from_before_with_no_barn_is_adopted_by_the_barn_read():
    db = _db()
    db.onboarding_progress.rows.append({"user_id": "u-setup", "steps": {"barn": "complete"}, "current_step": "owners",
                                        "data": {}, "completed": False})
    got = _client(db, OWNER_A).get("/api/onboarding/progress").json()
    assert got["current_step"] == "owners" and got["barn_id"] == "barn-a"
    assert [r["barn_id"] for r in db.onboarding_progress.rows] == ["barn-a"]


def test_only_known_steps_and_statuses_and_only_the_current_steps_data():
    db = _db()
    assert _patch(db, OWNER_A, {"step_id": "nonsense", "status": "in_progress"}).status_code == 422
    assert _patch(db, OWNER_A, {"step_id": "owners", "status": "done"}).status_code == 422
    assert _patch(db, OWNER_A, {"current_step": "nowhere"}).status_code == 422
    assert _patch(db, OWNER_A, {"step_id": "owners", "status": "in_progress",
                                "data": {"owners": {"draft": 1}}}).status_code == 200
    assert _patch(db, OWNER_A, {"current_step": "owners", "data": {"horses": {"x": 1}}}).status_code == 422
    assert _patch(db, OWNER_A, {"step_id": "owners", "status": "skipped"}).status_code == 200


def test_a_step_is_complete_only_when_the_saved_records_show_it():
    db = _db()
    refused = _patch(db, OWNER_A, {"step_id": "horses", "status": "complete"})
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "step_not_complete"
    db.horses.rows.append({"id": "h-1", "barn_id": "barn-a", "name": "Duke"})
    assert _patch(db, OWNER_A, {"step_id": "horses", "status": "complete"}).status_code == 200
    # A step with no records behind it cannot be declared complete; review waits for every other required step.
    assert _patch(db, OWNER_A, {"step_id": "operations_setup", "status": "complete"}).status_code == 409
    assert _patch(db, OWNER_A, {"step_id": "review", "status": "complete"}).status_code == 409


def test_progress_is_written_only_by_the_barns_setup_roles():
    db = _db()
    assert _patch(db, GROOM, {"current_step": "owners"}).status_code == 403
    assert _client(db, GROOM).post("/api/onboarding/reset").status_code == 403


def test_staff_counts_people_who_accepted_and_lists_invitations_still_waiting():
    db = _db()
    db.invites.rows += [{"id": "inv-p", "barn_id": "barn-a", "email": "wait@x.test", "role": "groom", "status": "pending"},
                        {"id": "inv-x", "barn_id": "barn-b", "email": "other@x.test", "role": "groom", "status": "pending"}]
    ready = _client(db, OWNER_A).get("/api/onboarding/readiness").json()
    staff = next(s for s in ready["optional_steps"] if s["id"] == "staff")
    assert staff["status"] == "pending"
    assert [p["id"] for p in ready["pending_approvals"]] == ["inv-p"]                 # this barn's only
    assert _patch(db, OWNER_A, {"step_id": "staff", "status": "complete"}).status_code == 409
    db.invites.rows.append({"id": "inv-a", "barn_id": "barn-a", "email": "in@x.test", "role": "groom", "status": "accepted"})
    staff = next(s for s in _client(db, OWNER_A).get("/api/onboarding/readiness").json()["optional_steps"]
                 if s["id"] == "staff")
    assert staff["status"] == "complete"


def test_expired_or_non_staff_invitations_neither_count_nor_wait():
    db = _db()
    db.invites.rows += [
        {"id": "inv-old", "barn_id": "barn-a", "email": "old@x.test", "role": "groom", "status": "pending",
         "expires_at": "2000-01-01T00:00:00+00:00"},
        {"id": "inv-own", "barn_id": "barn-a", "email": "own@x.test", "role": "horse_owner", "status": "accepted"},
        {"id": "inv-par", "barn_id": "barn-a", "email": "par@x.test", "role": "parent", "status": "pending"}]
    ready = _client(db, OWNER_A).get("/api/onboarding/readiness").json()
    assert next(s for s in ready["optional_steps"] if s["id"] == "staff")["status"] == "pending"
    assert ready["pending_approvals"] == []


def test_a_step_already_saved_complete_can_be_saved_again_and_reads_make_one_record():
    db = _db()
    client = _client(db, OWNER_A)
    for _ in range(3):
        assert client.get("/api/onboarding/progress").status_code == 200
    assert len([r for r in db.onboarding_progress.rows if r["user_id"] == "u-setup"]) == 1
    db.onboarding_progress.rows[0]["steps"]["operations_setup"] = "complete"     # saved by an earlier version
    assert _patch(db, OWNER_A, {"step_id": "operations_setup", "status": "complete"}).status_code == 200


def _me(db: _RichDB, user_id: str, role: str, barn: str) -> Dict[str, Any]:
    import asyncio
    import httpx
    from routes.auth import build_router as auth_router, create_token

    async def scenario():
        app = FastAPI()
        app.include_router(auth_router(db), prefix="/api")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://isolated") as c:
            r = await c.get("/api/auth/me", headers={"Authorization": "Bearer " + create_token(user_id, role, barn)})
            assert r.status_code == 200, r.text
            return r.json()
    return asyncio.run(scenario())


def test_me_counts_setup_done_only_for_this_barn_and_never_from_a_joining_members_row():
    db = _db()
    db.users.rows += [{"id": "u-setup", "full_name": "Ola", "role": "barn_owner", "barn_id": "barn-a", "email_verified": True},
                      {"id": "u-new", "full_name": "Ned", "role": "barn_owner", "barn_id": "barn-b", "email_verified": True}]
    # A trainer who accepted an invitation to barn-b gets a progress row marked completed, never launched.
    db.onboarding_progress.rows.append({"user_id": "u-trainer", "barn_id": "barn-b", "completed": True, "steps": {}})
    assert _me(db, "u-new", "barn_owner", "barn-b")["facility_setup_complete"] is False
    # Barn-a's setup was launched by its owner: complete there, and for anyone else managing barn-a.
    db.onboarding_progress.rows.append({"user_id": "u-setup", "barn_id": "barn-a", "completed": True,
                                        "completed_at": "2026-11-01T00:00:00+00:00", "steps": {}})
    assert _me(db, "u-setup", "barn_owner", "barn-a")["facility_setup_complete"] is True
    db.users.rows.append({"id": "u-admin", "full_name": "Ada", "role": "admin", "barn_id": "barn-a", "email_verified": True})
    assert _me(db, "u-admin", "admin", "barn-a")["onboarding_completed"] is True
    # The same owner working in a second barn that was never set up is sent to its setup.
    db.users.rows[0]["barn_id"] = "barn-b"
    assert _me(db, "u-setup", "barn_owner", "barn-b")["facility_setup_complete"] is False


def test_me_reads_a_completed_record_from_before_with_no_barn():
    db = _db()
    db.users.rows.append({"id": "u-old", "full_name": "Olga", "role": "admin", "barn_id": "barn-a", "email_verified": True})
    db.onboarding_progress.rows.append({"user_id": "u-old", "completed": True, "steps": {}})
    assert _me(db, "u-old", "admin", "barn-a")["facility_setup_complete"] is True


def test_c66_a_horse_with_no_owner_is_a_to_do_until_an_owner_is_set():
    """Founder C66 (b): an imported horse may have no owner; management sees it until an owner is set."""
    db = _db()
    db.horses.rows += [{"id": "h-none", "barn_id": "barn-a", "name": "Nobody's"},
                       {"id": "h-owned", "barn_id": "barn-a", "name": "Owned", "owner_id": "own-1"},
                       {"id": "h-listed", "barn_id": "barn-a", "name": "Listed", "owner_user_ids": ["u-1"]},
                       {"id": "h-gone", "barn_id": "barn-a", "name": "Gone", "status": "archived"},
                       {"id": "h-other", "barn_id": "barn-b", "name": "Elsewhere"}]
    ready = _client(db, OWNER_A).get("/api/onboarding/readiness").json()
    assert [h["horse_id"] for h in ready["owner_needed"]] == ["h-none"]
    db.horses.rows[0]["primary_owner_id"] = "own-2"          # an owner set by any path clears it
    assert _client(db, OWNER_A).get("/api/onboarding/readiness").json()["owner_needed"] == []


def test_c66_owner_needed_clears_by_any_owner_field_and_reaches_only_setup_roles():
    db = _db()
    db.horses.rows += [{"id": f"h-{f}", "barn_id": "barn-a", "name": f} for f in
                       ("owner_id", "primary_owner_id", "owner_user_id", "secondary_owner_ids", "owner_user_ids")]
    ready = _client(db, OWNER_A).get("/api/onboarding/readiness").json()
    assert len(ready["owner_needed"]) == 5
    for row in db.horses.rows:
        field = row["name"]
        row[field] = ["someone"] if field.endswith("_ids") else "someone"   # each path a horse can get an owner
    assert _client(db, OWNER_A).get("/api/onboarding/readiness").json()["owner_needed"] == []
    db.horses.rows.append({"id": "h-new", "barn_id": "barn-a", "name": "New"})
    assert [h["horse_id"] for h in _client(db, OWNER_A).get("/api/onboarding/progress").json()["owner_needed"]] == ["h-new"]
    assert "owner_needed" not in _client(db, GROOM).get("/api/onboarding/progress").json()   # not a setup role
    assert _client(db, GROOM).get("/api/onboarding/readiness").status_code == 403


def test_c66_horses_no_longer_in_the_barns_care_are_not_owner_to_dos_and_empty_values_are_no_owner():
    db = _db()
    db.horses.rows += [
        {"id": "h-empty", "barn_id": "barn-a", "name": "Empty", "owner_id": "", "owner_user_ids": []},
        {"id": "h-archived", "barn_id": "barn-a", "name": "Archived", "archived_at": "2026-10-01T00:00:00+00:00"},
        {"id": "h-merged", "barn_id": "barn-a", "name": "Merged", "lifecycle_state": "merged"},
        {"id": "h-deceased", "barn_id": "barn-a", "name": "Deceased", "life_status": "deceased"},
        {"id": "h-inactive", "barn_id": "barn-a", "name": "Inactive", "status": "inactive"},
        {"id": "h-retired", "barn_id": "barn-a", "name": "Retired", "status": "retired"}]   # retired still needs one
    ready = _client(db, OWNER_A).get("/api/onboarding/readiness").json()
    assert [h["horse_id"] for h in ready["owner_needed"]] == ["h-empty", "h-retired"]
