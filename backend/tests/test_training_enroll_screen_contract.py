"""FF-13-R001 C3: Enroll in Program on the horse's Training tab (frontend/src/features/trainingPrograms/EnrollInProgram.jsx)
is tested against what the enrollment route really returns. This drives the real application, with normal JWTs and a
test database, as a program's trainer and as management, and compares each answer's shape with
frontend/src/pages/__fixtures__/training_enroll_routes.json, which the Jest tests read. The fixture also keeps each
request body the route took (less its request id, which the form makes afresh), and the Jest tests check the form
builds exactly those. Each write is sent twice under one request id, and the repeat must change nothing.
To regenerate after a deliberate change:
  UPDATE_TRAINING_ENROLL_FIXTURE=1 python -m pytest backend/tests/test_training_enroll_screen_contract.py
"""
import json
import os
from pathlib import Path

from test_provider_visits_screen_contract import shape
from test_training_programs import TERMS, db, h, ok, on  # noqa: F401  (db and on are fixtures)

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "frontend" / "src" / "pages" / "__fixtures__" / "training_enroll_routes.json"
# The shared terms, with the days in week order as the program editor sends them (and the server stores them).
BASE = {**TERMS, "commitment": {"sessions_per_week": 5, "days": ["mon", "tue"]}}
REFUSALS = ("terms_changed", "overlap", "archived", "bad_dates", "refused", "off")


def _refused(answer, status):
    assert answer.status_code == status, answer.text
    return {"status": answer.status_code, "detail": answer.json()["detail"]}


def test_the_enroll_fixture_is_what_the_route_returns(client, db, monkeypatch):  # noqa: F811
    captured, sent = {}, {}

    def enroll(name, body, rid, user="trainer_tp"):
        """Send one proposal twice under one request id: the second is a replay, with the same answer and no new row."""
        sent[name] = body
        before = db.training_enrollments.count_documents({})
        first = ok(client.post("/api/training-enrollments", headers=h(user), json={**body, "request_id": rid}))
        again = ok(client.post("/api/training-enrollments", headers=h(user), json={**body, "request_id": rid}))
        assert again == first, name
        assert db.training_enrollments.count_documents({}) == before + 1, name
        captured[name] = first
        return first

    def program(body, rid, user="trainer_tp"):
        return ok(client.post("/api/training-programs", headers=h(user), json={**body, "request_id": rid}))

    flat = program(dict(BASE), "tec-prog-01")
    spare = program({**BASE, "name": "Two-day groundwork program"}, "tec-prog-02")
    ok(client.post(f"/api/training-programs/{spare['id']}/archive", headers=h(),
                   json={"version": spare["version"], "request_id": "tec-arch-01"}))
    hacking = program({**BASE, "name": "Hack and hill program", "trainer_user_id": "trainer_2"}, "tec-prog-03",
                      user="manager_tp")
    # What the form lists from: a trainer reads their own programs (one archived), management reads the barn's.
    captured["programs"] = ok(client.get("/api/training-programs", headers=h()))
    assert [p["status"] for p in captured["programs"]["items"]] == ["active", "archived"]
    captured["manager_programs"] = ok(client.get("/api/training-programs", headers=h("manager_tp")))
    assert len(captured["manager_programs"]["items"]) == 3

    proposed = enroll("enroll", {"horse_id": "h1", "program_id": flat["id"], "terms_version": flat["terms_version"],
                                 "effective_from": "2026-11-02"}, "tec-enroll-01")
    assert proposed["state"] == "proposed" and proposed["terms_version"] == 1
    captured["horse_list"] = ok(client.get("/api/horses/h1/training-enrollments", headers=h()))
    assert [row["id"] for row in captured["horse_list"]["items"]] == [proposed["id"]]
    # The same horse in another program: overlap is per program, so this one is allowed.
    managed = enroll("manager_enroll", {"horse_id": "h1", "program_id": hacking["id"],
                                        "terms_version": hacking["terms_version"], "effective_from": "2026-11-02",
                                        "effective_to": "2027-02-26"}, "tec-enroll-02", user="manager_tp")
    assert managed["trainer_user_id"] == "trainer_2" and managed["effective_to"] == "2027-02-26"

    # Refusals the form shows in the server's words. The terms moved on: the answer carries the program as it is now.
    changed = ok(client.put(f"/api/training-programs/{flat['id']}/terms", headers=h(), json={
        **BASE, "update_cadence": "after_each_session", "version": flat["version"], "request_id": "tec-terms-01"}))
    assert changed["terms_version"] == 2
    stale = {"horse_id": "h2", "program_id": flat["id"], "terms_version": 1, "effective_from": "2026-11-02"}
    captured["terms_changed"] = _refused(client.post("/api/training-enrollments", headers=h(),
                                                     json={**stale, "request_id": "tec-stale-01"}), 409)
    assert captured["terms_changed"]["detail"]["current"]["terms_version"] == 2
    captured["programs_after"] = ok(client.get("/api/training-programs", headers=h()))
    captured["overlap"] = _refused(client.post("/api/training-enrollments", headers=h(), json={
        "horse_id": "h1", "program_id": flat["id"], "terms_version": 2, "effective_from": "2026-12-07",
        "request_id": "tec-overlap-01"}), 409)
    captured["archived"] = _refused(client.post("/api/training-enrollments", headers=h(), json={
        "horse_id": "h2", "program_id": spare["id"], "terms_version": spare["terms_version"],
        "effective_from": "2026-11-02", "request_id": "tec-archived-01"}), 409)
    captured["bad_dates"] = _refused(client.post("/api/training-enrollments", headers=h(), json={
        "horse_id": "h2", "program_id": flat["id"], "terms_version": 2, "effective_from": "2026-11-02",
        "effective_to": "2026-11-01", "request_id": "tec-dates-01"}), 422)
    # Someone without training:write is refused; with the switch off there is no route.
    captured["refused"] = _refused(client.post("/api/training-enrollments", headers=h("groom_tp"), json={
        "horse_id": "h2", "program_id": flat["id"], "terms_version": 2, "effective_from": "2026-11-02",
        "request_id": "tec-groom-01"}), 403)
    assert db.training_enrollments.count_documents({}) == 2
    monkeypatch.setenv("TRAINING_FEATURES", "")
    captured["off"] = _refused(client.post("/api/training-enrollments", headers=h(), json={
        "horse_id": "h2", "program_id": flat["id"], "terms_version": 2, "effective_from": "2026-11-02",
        "request_id": "tec-off-01"}), 404)

    recorded = {"responses": captured, "sent": sent}
    if os.environ.get("UPDATE_TRAINING_ENROLL_FIXTURE"):
        FIXTURE.parent.mkdir(parents=True, exist_ok=True)
        FIXTURE.write_text(json.dumps(recorded, indent=2, sort_keys=True) + "\n")
    stored = json.loads(FIXTURE.read_text())
    assert set(stored["responses"]) == set(captured)
    for name, response in captured.items():
        assert shape(response) == shape(stored["responses"][name]), name
    for name in REFUSALS:
        detail, kept = captured[name]["detail"], stored["responses"][name]["detail"]
        if isinstance(detail, dict):   # a 409 says what changed in a code and a sentence, the same every time
            assert (kept["code"], kept["message"]) == (detail["code"], detail["message"]), name
        else:
            assert kept == detail, name
    # A sent body names its program by the id this run's server gave it, so two runs' bodies are compared with each
    # program named instead; each recorded body's program is one the recorded list holds, as the screen reads it there.
    assert _by_program_name(stored["sent"], stored["responses"]) == _by_program_name(sent, captured)


def _by_program_name(sent, responses):
    names = {p["id"]: p["terms"]["name"] for p in responses["manager_programs"]["items"]}
    assert all(body["program_id"] in names for body in sent.values())
    return {key: {**body, "program_id": names[body["program_id"]]} for key, body in sent.items()}
