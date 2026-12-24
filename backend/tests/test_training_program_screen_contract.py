"""FF-13-R001 C2: the program editor (frontend/src/pages/TrainingPrograms.jsx) is tested against what the program
routes really return. This drives the real application, with normal JWTs and a test database, through every write the
page makes, as management, a trainer and a delegate, and compares each answer's shape with
frontend/src/pages/__fixtures__/training_program_routes.json, which the Jest tests read. The fixture also keeps each
request body the routes took (less its request id, which the page makes afresh), and the Jest tests check the page
builds exactly those. Each write is sent twice under one request id, and the repeat must change nothing.
To regenerate after a deliberate change:
  UPDATE_TRAINING_PROGRAM_FIXTURE=1 python -m pytest backend/tests/test_training_program_screen_contract.py
"""
import json
import os
from pathlib import Path

from test_provider_visits_screen_contract import shape
from test_training_programs import TERMS, db, h, ok, on  # noqa: F401  (db and on are fixtures)

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "frontend" / "src" / "pages" / "__fixtures__" / "training_program_routes.json"
DELEGATE, OTHER = "groom_tp", "groom_2"
# The shared terms, with the days in week order as the page sends them (and the server stores them).
BASE = {**TERMS, "commitment": {"sessions_per_week": 5, "days": ["mon", "tue"]}}


def _refused(answer, status):
    assert answer.status_code == status, answer.text
    return {"status": answer.status_code, "detail": answer.json()["detail"]}


def test_the_program_editor_fixture_is_what_the_routes_return(client, db, monkeypatch):  # noqa: F811
    captured, sent = {}, {}

    def write(name, method, path, body, rid, user="trainer_tp", status=200):
        """Send one write twice under one request id: the second is a replay, with the same answer and no new write."""
        sent[name] = body
        first = ok(getattr(client, method)(path, headers=h(user), json={**body, "request_id": rid}), status)
        again = ok(getattr(client, method)(path, headers=h(user), json={**body, "request_id": rid}), status)
        assert again == first, name
        captured[name] = first
        return first

    captured["list_empty"] = ok(client.get("/api/training-programs", headers=h()))
    # Management names the program's trainer from the staff directory.
    captured["directory"] = ok(client.get("/api/staff-portal/staff-directory", headers=h("manager_tp")))
    assert "trainer_2" in [row["id"] for row in captured["directory"]["items"]]

    created = write("create", "post", "/api/training-programs", dict(BASE), "tpc-create-01")
    assert created["status"] == "active" and created["terms_version"] == 1
    assert db.training_programs.count_documents({}) == 1
    changed = write("terms", "put", f"/api/training-programs/{created['id']}/terms",
                    {"name": "Three-day jumping program", "discipline": "Show jumping",
                     "commitment": {"sessions_per_week": 3, "days": ["mon", "wed", "fri"]},
                     "update_cadence": "after_each_session",
                     "exception_policy": "A missed session is not made up.", "version": created["version"]},
                    "tpc-terms-01")
    assert changed["terms_version"] == 2 and [row["terms_version"] for row in changed["earlier_terms"]] == [1]

    # Refusals the page shows in the server's words.
    captured["stale"] = _refused(client.put(f"/api/training-programs/{created['id']}/terms", headers=h(), json={
        **dict(BASE), "version": created["version"], "request_id": "tpc-stale-01"}), 409)
    captured["bad_terms"] = _refused(client.post("/api/training-programs", headers=h(), json={
        **dict(BASE), "commitment": {"sessions_per_week": 0}, "request_id": "tpc-bad-01"}), 422)

    # A delegate: training:write delegated by the trainer, as core/delegation.grant stores it.
    db.delegations.insert_one({"id": "dlg_tpc", "barn_id": "barn_tp", "status": "active", "from_user_id": "trainer_tp",
                               "from_name": "trainer_tp", "from_role": "trainer", "to_user_id": DELEGATE,
                               "to_name": DELEGATE, "to_role": "groom", "capabilities": ["training:write"],
                               "reason": "Away at a show", "starts_at": "2026-01-01T00:00:00+00:00",
                               "ends_at": "2099-01-01T00:00:00+00:00", "created_at": "2026-01-01T00:00:00+00:00"})
    captured["delegations"] = ok(client.get("/api/delegations", headers=h(DELEGATE)))
    drafted = write("delegate_terms", "put", f"/api/training-programs/{changed['id']}/terms",
                    {**dict(BASE), "exception_policy": "A session the trainer cancels is made up the next week.",
                     "version": changed["version"]}, "tpc-dterms-01", user=DELEGATE)
    assert drafted["draft_by_user_id"] == DELEGATE and drafted["terms_version"] == 2
    captured["delegate_list"] = ok(client.get("/api/training-programs", headers=h(DELEGATE)))
    applied = write("apply", "post", f"/api/training-programs/{drafted['id']}/draft-terms/decision",
                    {"decision": "apply", "version": drafted["version"]}, "tpc-apply-01")
    assert applied["terms_version"] == 3 and applied["draft_terms"] is None
    redrafted = write("delegate_terms_again", "put", f"/api/training-programs/{applied['id']}/terms",
                      {**dict(BASE), "name": "Five-day flat program, spring", "version": applied["version"]},
                      "tpc-dterms-02", user=DELEGATE)
    discarded = write("discard", "post", f"/api/training-programs/{redrafted['id']}/draft-terms/decision",
                      {"decision": "discard", "version": redrafted["version"]}, "tpc-discard-01", user=DELEGATE)
    assert discarded["draft_terms"] is None and discarded["terms_version"] == 3
    draft = write("delegate_create", "post", "/api/training-programs",
                  {**dict(BASE), "name": "Two-day groundwork program",
                   "commitment": {"sessions_per_week": 2, "days": []}, "update_cadence": "none"},
                  "tpc-dcreate-01", user=DELEGATE)
    assert draft["status"] == "draft" and draft["trainer_user_id"] == "trainer_tp"
    # Publishing commits the trainer to terms, so it stays with the trainer.
    refused = client.post(f"/api/training-programs/{draft['id']}/publish", headers=h(DELEGATE),
                          json={"version": draft["version"], "request_id": "tpc-dpub-01"})
    captured["delegate_publish"] = _refused(refused, 403)
    published = write("publish", "post", f"/api/training-programs/{draft['id']}/publish",
                      {"version": draft["version"]}, "tpc-publish-01")
    assert published["status"] == "active"

    # Management writes a program for another trainer, then the first program is archived.
    managed = write("manager_create", "post", "/api/training-programs",
                    {**dict(BASE), "name": "Hack and hill program", "trainer_user_id": "trainer_2"},
                    "tpc-mcreate-01", user="manager_tp")
    assert managed["trainer_user_id"] == "trainer_2"
    archived = write("archive", "post", f"/api/training-programs/{discarded['id']}/archive",
                     {"version": discarded["version"]}, "tpc-archive-01")
    assert archived["status"] == "archived"
    edit = client.put(f"/api/training-programs/{archived['id']}/terms", headers=h(),
                      json={**dict(BASE), "version": archived["version"], "request_id": "tpc-aedit-01"})
    captured["archived_edit"] = _refused(edit, 409)
    captured["list"] = ok(client.get("/api/training-programs", headers=h("manager_tp")))
    assert len(captured["list"]["items"]) == 3 and db.training_programs.count_documents({}) == 3

    # Who is let in: someone else is refused, and with the switch off there is nothing to read.
    captured["refused"] = _refused(client.get("/api/training-programs", headers=h(OTHER)), 403)
    monkeypatch.setenv("TRAINING_FEATURES", "")
    captured["off"] = _refused(client.get("/api/training-programs", headers=h()), 404)

    recorded = {"responses": captured, "sent": sent}
    if os.environ.get("UPDATE_TRAINING_PROGRAM_FIXTURE"):
        FIXTURE.parent.mkdir(parents=True, exist_ok=True)
        FIXTURE.write_text(json.dumps(recorded, indent=2, sort_keys=True) + "\n")
    stored = json.loads(FIXTURE.read_text())
    assert set(stored["responses"]) == set(captured)
    for name, response in captured.items():
        assert shape(response) == shape(stored["responses"][name]), name
    for name in ("stale", "bad_terms", "delegate_publish", "archived_edit", "refused"):
        assert stored["responses"][name]["detail"] == captured[name]["detail"], name
    assert stored["sent"] == sent
