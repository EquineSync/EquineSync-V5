"""FF-41-R005 / FF-41-AC005: biosecurity, evacuation and regulatory handoffs.

Given a qualified isolation instruction for Juniper, a separate proposed
evacuation plan and no external filing evidence: record the plan, an actual
move and a report draft, then let time pass. Only an entered instruction
changes the restriction; the actual move keeps its time and performer; the
draft is not a regulator acknowledgement; nothing clears by elapsed time.
Runs against real MongoDB.
"""
from __future__ import annotations

import asyncio
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from core import specialist_incidents as si  # noqa: E402
from routes.specialist_incidents import build_router  # noqa: E402

BARN = "barn-a"
LEAD = {"id": "lee", "role": "barn_manager", "barn_id": BARN, "full_name": "Lee Lead"}
JO = {"id": "jo", "role": "groom", "barn_id": BARN, "full_name": "Jo Groom"}
OWNER = {"id": "alex", "role": "horse_owner", "barn_id": BARN}
PAT = {"id": "pat", "role": "barn_manager", "barn_id": "barn-z"}


def _ago(minutes):
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()


def _run(scenario):
    from motor.motor_asyncio import AsyncIOMotorClient

    async def main():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=3000)
        name = "es_specialist_" + uuid.uuid4().hex[:12]
        db = mongo[name]
        await db.horses.insert_many([{"id": "juniper", "barn_id": BARN}, {"id": "aster", "barn_id": BARN}])
        await db.incidents.insert_one({"id": "inc-1", "barn_id": BARN, "type": "illness", "status": "open"})

        async def call(user, method, path, **kwargs):
            async def current_user():
                return dict(user)
            app = FastAPI()
            app.include_router(build_router(db=db, get_current_user=current_user), prefix="/api")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                return await client.request(method, path, **kwargs)
        try:
            await scenario(db, call)
        finally:
            await mongo.drop_database(name)
            mongo.close()
    asyncio.run(main())


@pytest.fixture(autouse=True)
def _quiet_audit(monkeypatch):
    async def record(**kwargs):
        return None
    monkeypatch.setattr("core.audit.record", record)


async def _create(call, **changes):
    body = {"operation_id": "op-report-1", "incident_id": "inc-1", "kind": "disease_biosecurity",
            "observed_at": _ago(30), "observation": "Juniper has a nasal discharge and a temperature of 39.4 C",
            "affected_horse_ids": ["juniper"], "affected_locations": ["Barn A stall 4"]}
    body.update(changes)
    r = await call(JO, "POST", "/api/specialist-incidents", json=body)
    assert r.status_code == 200, r.text
    return r.json()["report"]


async def _post(call, user, report, path, **body):
    body.setdefault("expected_version", report["version"])
    return await call(user, "POST", f"/api/specialist-incidents/{report['id']}/{path}", json=body)


def test_switch_is_off_unless_the_environment_turns_it_on():
    assert si.enabled({}) is False
    assert si.enabled({"CARE_SPECIALIST_INCIDENTS_ENABLED": "1"}) is True


def test_server_does_not_mount_specialist_reports_by_default():
    import server
    assert not any("specialist-incident" in getattr(r, "path", "") for r in server.app.routes)


def test_switching_it_on_mounts_every_route_behind_the_facility_gate():
    import subprocess
    script = ("import server; from fastapi.routing import APIRoute; "
              "deps={d.dependency for d in server.PRODUCT_FACILITY_DEPS}; "
              "rows=sorted((sorted(r.methods-{'HEAD'})[0], r.path, bool({d.call for d in r.dependant.dependencies} & deps)) "
              "for r in server.app.routes if isinstance(r, APIRoute) and 'specialist' in r.path); print(rows)")
    env = {**os.environ, "CARE_SPECIALIST_INCIDENTS_ENABLED": "true"}
    out = subprocess.run([sys.executable, "-c", script], cwd=BACKEND, env=env, capture_output=True, text=True,
                         timeout=120)
    assert out.returncode == 0, out.stderr[-2000:]
    rows = eval(out.stdout.strip().splitlines()[-1])  # noqa: S307 - our own subprocess output
    assert [(m, p) for m, p, _ in rows] == [
        ("GET", "/api/incidents/{incident_id}/specialist-reports"),
        ("GET", "/api/specialist-incidents/{report_id}"),
        ("POST", "/api/specialist-incidents"),
        ("POST", "/api/specialist-incidents/{report_id}/handoff"),
        ("POST", "/api/specialist-incidents/{report_id}/instructions"),
        ("POST", "/api/specialist-incidents/{report_id}/observations"),
        ("POST", "/api/specialist-incidents/{report_id}/performed-moves"),
        ("POST", "/api/specialist-incidents/{report_id}/planned-moves"),
    ]
    assert all(gated for _, _, gated in rows)


def test_ac005_isolation_plan_move_and_draft_with_no_automatic_clearance(_require_mongo):
    async def scenario(db, call):
        report = await _create(call)
        assert report["filing_status"] == "not filed" and report["restrictions"] == {}
        assert report["clinical_clearance_recorded"] is False
        r = await _post(call, LEAD, report, "instructions", operation_id="op-isolate", kind="restriction_start",
                        text="Isolate Juniper in the far stall until reviewed", issued_by_name="Dr Vale",
                        issued_by_role="Veterinarian", issued_at=_ago(20), instruction_ref="call 07:40",
                        horse_ids=["juniper"])
        assert r.status_code == 200, r.text
        report = r.json()["report"]
        isolate = report["instructions"][0]
        assert isolate["provenance"] == "declared_by_recorder" and isolate["recorded_by"]["user_id"] == "lee"
        assert report["restrictions"]["juniper"]["restricted"] is True
        r = await _post(call, LEAD, report, "planned-moves", operation_id="op-plan", horse_id="juniper",
                        from_location="Barn A stall 4", to_location="Isolation stall", planned_for=_ago(-60),
                        instruction_id=isolate["id"])
        report = r.json()["report"]
        plan = report["planned_moves"][0]
        moved_at = _ago(5)
        r = await _post(call, JO, report, "performed-moves", operation_id="op-move", horse_id="juniper",
                        from_location="Barn A stall 4", to_location="Isolation stall", performed_at=moved_at,
                        planned_move_id=plan["id"])
        assert r.status_code == 200, r.text
        report = r.json()["report"]
        move = report["performed_moves"][0]
        assert move["performed_by"]["user_id"] == "jo" and move["performed_at"] == datetime.fromisoformat(moved_at).isoformat()
        assert report["planned_moves"] == [plan]  # the plan is unchanged by the move
        r = await _post(call, LEAD, report, "handoff", operation_id="op-draft", authority_name="State vet office",
                        state="draft")
        report = r.json()["report"]
        assert report["handoff"]["state"] == "draft" and report["filing_status"] == "not filed"
        # Time passes. Nothing clears or files itself on read.
        stored = await db[si.COLLECTION].find_one({"_id": report["id"]})
        stored["created_at"] = stored["updated_at"] = "2020-01-01T00:00:00+00:00"
        for item in stored["instructions"]:
            item["issued_at"] = "2020-01-01T00:00:00+00:00"
        await db[si.COLLECTION].replace_one({"_id": report["id"]}, stored)
        later = (await call(LEAD, "GET", f"/api/specialist-incidents/{report['id']}")).json()
        assert later["restrictions"]["juniper"]["restricted"] is True
        assert later["filing_status"] == "not filed"
    _run(scenario)


def test_only_an_authorized_instruction_ends_a_restriction(_require_mongo):
    async def scenario(db, call):
        report = await _create(call)
        report = (await _post(call, LEAD, report, "instructions", operation_id="op-isolate", kind="restriction_start",
                              text="Isolate", issued_by_name="Dr Vale", issued_by_role="Veterinarian",
                              issued_at=_ago(20), horse_ids=["juniper"])).json()["report"]
        # Staff cannot enter an instruction; ending needs an instruction, not a flag.
        denied = await _post(call, JO, report, "instructions", operation_id="op-end-staff", kind="restriction_end",
                             text="Looks fine now", issued_by_name="Jo", issued_by_role="Groom",
                             issued_at=_ago(1), horse_ids=["juniper"])
        assert denied.status_code == 403
        never = await _post(call, LEAD, report, "instructions", operation_id="op-end-aster", kind="restriction_end",
                            text="End", issued_by_name="Dr Vale", issued_by_role="Veterinarian",
                            issued_at=_ago(1), horse_ids=["aster"])
        assert never.status_code == 422  # Aster is not on this report
        r = await _post(call, LEAD, report, "instructions", operation_id="op-end", kind="restriction_end",
                        text="Release from isolation after negative test", issued_by_name="Dr Vale",
                        issued_by_role="Veterinarian", issued_at=_ago(1), horse_ids=["juniper"])
        assert r.status_code == 200, r.text
        report = r.json()["report"]
        assert report["restrictions"]["juniper"]["restricted"] is False
        again = await _post(call, LEAD, report, "instructions", operation_id="op-end-2", kind="restriction_end",
                            text="End again", issued_by_name="Dr Vale", issued_by_role="Veterinarian",
                            issued_at=_ago(1), horse_ids=["juniper"])
        assert again.status_code == 409
    _run(scenario)


def test_handoff_needs_send_and_acknowledgement_evidence_and_never_goes_back(_require_mongo):
    async def scenario(db, call):
        report = await _create(call)
        bare = await _post(call, LEAD, report, "handoff", operation_id="op-sent-bare", authority_name="State vet",
                           state="sent")
        assert bare.status_code == 422
        r = await _post(call, LEAD, report, "handoff", operation_id="op-sent", authority_name="State vet",
                        state="sent", channel="phone", sent_at=_ago(10), evidence_ref="call log 08:10")
        report = r.json()["report"]
        assert report["filing_status"] == "sent, not yet acknowledged"
        no_ack = await _post(call, LEAD, report, "handoff", operation_id="op-ack-bare", authority_name="State vet",
                             state="acknowledged", channel="phone", sent_at=_ago(10), evidence_ref="call log 08:10")
        assert no_ack.status_code == 422
        r = await _post(call, LEAD, report, "handoff", operation_id="op-ack", authority_name="State vet",
                        state="acknowledged", channel="phone", sent_at=_ago(10), evidence_ref="call log 08:10",
                        acknowledged_at=_ago(2), acknowledgement_ref="case 4471")
        report = r.json()["report"]
        assert report["filing_status"] == "acknowledged by the authority"
        assert [h["state"] for h in report["handoff_history"]] == ["sent", "acknowledged"]
        back = await _post(call, LEAD, report, "handoff", operation_id="op-back", authority_name="State vet",
                           state="draft")
        assert back.status_code == 409
    _run(scenario)


def test_stale_version_and_replays(_require_mongo):
    async def scenario(db, call):
        report = await _create(call)
        assert (await call(JO, "POST", "/api/specialist-incidents", json={
            "operation_id": "op-report-1", "incident_id": "inc-1", "kind": "disease_biosecurity",
            "observed_at": report["observations"][0]["observed_at"],
            "observation": "Juniper has a nasal discharge and a temperature of 39.4 C",
            "affected_horse_ids": ["juniper"], "affected_locations": ["Barn A stall 4"]})).json()["replayed"] is True
        first = await _post(call, JO, report, "observations", operation_id="op-obs", observed_at=_ago(3),
                            observation="Discharge clearer")
        assert first.status_code == 200 and first.json()["report"]["version"] == 2
        replay = await _post(call, JO, report, "observations", operation_id="op-obs",
                             observed_at=first.json()["report"]["observations"][1]["observed_at"],
                             observation="Discharge clearer")
        assert replay.status_code == 200 and replay.json()["replayed"] is True
        stale = await _post(call, JO, report, "observations", operation_id="op-obs-2", observed_at=_ago(2),
                            observation="Eating")
        assert stale.status_code == 409 and stale.json()["detail"]["code"] == "specialist_incident_stale"
        stored = await db[si.COLLECTION].find_one({"_id": report["id"]})
        assert len(stored["observations"]) == 2 and stored["version"] == 2
    _run(scenario)


def test_concurrent_appends_at_one_version_have_one_winner(_require_mongo):
    async def scenario(db, call):
        report = await _create(call)
        stored = await db[si.COLLECTION].find_one({"_id": report["id"]})
        bodies = [si.ObservationIn(operation_id=f"op-race-{i}", expected_version=1, observed_at=_ago(1),
                                   observation=f"note {i}") for i in range(5)]
        results = await asyncio.gather(*[si.add_observation(db, user=JO, report=stored, body=b) for b in bodies],
                                       return_exceptions=True)
        assert sum(1 for r in results if isinstance(r, dict)) == 1
        assert all(getattr(r, "status_code", None) == 409 for r in results if not isinstance(r, dict))
        assert (await db[si.COLLECTION].find_one({"_id": report["id"]}))["version"] == 2
    _run(scenario)


def test_access_and_validation(_require_mongo):
    async def scenario(db, call):
        assert (await call(OWNER, "POST", "/api/specialist-incidents", json={})).status_code in (403, 422)
        body = {"operation_id": "op-x-12345", "incident_id": "inc-1", "kind": "fire", "observed_at": _ago(1),
                "observation": "Smoke in hay store", "affected_locations": ["Hay store"]}
        assert (await call(OWNER, "POST", "/api/specialist-incidents", json=body)).status_code == 403
        assert (await call(PAT, "POST", "/api/specialist-incidents", json=body)).status_code == 404
        assert (await call(JO, "POST", "/api/specialist-incidents", json={**body, "affected_locations": []})).status_code == 422
        assert (await call(JO, "POST", "/api/specialist-incidents", json={**body, "kind": "staff_injury"})).status_code == 422
        future = {**body, "operation_id": "op-future-1", "observed_at": _ago(-120)}
        assert (await call(JO, "POST", "/api/specialist-incidents", json=future)).status_code == 422
        ghost = {**body, "operation_id": "op-ghost-1", "affected_horse_ids": ["ghost"]}
        assert (await call(JO, "POST", "/api/specialist-incidents", json=ghost)).status_code == 404
        r = await call(JO, "POST", "/api/specialist-incidents", json=body)
        assert r.status_code == 200
        rid = r.json()["report"]["id"]
        assert (await call(PAT, "GET", f"/api/specialist-incidents/{rid}")).status_code == 404
        listed = await call(JO, "GET", "/api/incidents/inc-1/specialist-reports")
        assert [row["id"] for row in listed.json()] == [rid]
        # The ordinary incident itself is untouched.
        assert await db.incidents.find_one({"id": "inc-1"}, {"_id": 0}) == {
            "id": "inc-1", "barn_id": BARN, "type": "illness", "status": "open"}
    _run(scenario)


def test_retries_of_a_saved_restriction_end_or_handoff_replay(_require_mongo):
    # A lost response must not turn the retry into a state conflict.
    async def scenario(db, call):
        report = await _create(call)
        report = (await _post(call, LEAD, report, "instructions", operation_id="op-isolate", kind="restriction_start",
                              text="Isolate", issued_by_name="Dr Vale", issued_by_role="Veterinarian",
                              issued_at=_ago(20), horse_ids=["juniper"])).json()["report"]
        end = dict(operation_id="op-end-1", kind="restriction_end", text="Release", issued_by_name="Dr Vale",
                   issued_by_role="Veterinarian", issued_at=_ago(5), horse_ids=["juniper"])
        first = await _post(call, LEAD, report, "instructions", **end)
        assert first.status_code == 200
        retry = await _post(call, LEAD, report, "instructions", **end)  # same version as first sent
        assert retry.status_code == 200 and retry.json()["replayed"] is True
        report = first.json()["report"]
        sent = dict(operation_id="op-sent-1", authority_name="State vet", state="sent", channel="phone",
                    sent_at=_ago(4), evidence_ref="call log")
        report = (await _post(call, LEAD, report, "handoff", **sent)).json()["report"]
        report = (await _post(call, LEAD, report, "handoff", operation_id="op-ack-1", authority_name="State vet",
                              state="acknowledged", channel="phone", sent_at=_ago(4), evidence_ref="call log",
                              acknowledged_at=_ago(1), acknowledgement_ref="case 9")).json()["report"]
        late = await _post(call, LEAD, report, "handoff", **{**sent, "expected_version": 3})
        assert late.status_code == 200 and late.json()["replayed"] is True
        assert late.json()["report"]["handoff"]["state"] == "acknowledged"
        changed = await _post(call, LEAD, report, "handoff", **{**sent, "evidence_ref": "other"})
        assert changed.status_code == 409
        assert changed.json()["detail"]["code"] == "specialist_incident_operation_reused"
    _run(scenario)


@pytest.mark.parametrize("handoff", [
    {"state": "sent", "channel": "phone", "sent_at": None, "evidence_ref": "   "},
    {"state": "sent", "channel": "  ", "evidence_ref": "call log"},
    {"state": "sent", "channel": "phone", "evidence_ref": "call log", "acknowledgement_ref": "case 9"},
    {"state": "acknowledged", "channel": "phone", "evidence_ref": "call log", "acknowledgement_ref": " "},
    {"state": "draft", "channel": "phone"},
])
def test_handoff_evidence_must_be_real(_require_mongo, handoff):
    async def scenario(db, call):
        report = await _create(call)
        body = {"operation_id": "op-handoff", "authority_name": "State vet", "sent_at": _ago(5),
                "acknowledged_at": _ago(1), **handoff}
        if body["state"] == "draft":
            body.pop("sent_at"), body.pop("acknowledged_at")
        if body["state"] == "sent" and "acknowledgement_ref" not in handoff:
            body.pop("acknowledged_at")
        r = await _post(call, LEAD, report, "handoff", **{k: v for k, v in body.items() if v is not None})
        assert r.status_code == 422, r.text
    _run(scenario)


def test_reused_operation_and_cross_barn_and_provider_are_refused(_require_mongo):
    async def scenario(db, call):
        report = await _create(call)
        reused = await call(JO, "POST", "/api/specialist-incidents", json={
            "operation_id": "op-report-1", "incident_id": "inc-1", "kind": "fire", "observed_at": _ago(1),
            "observation": "Different", "affected_locations": ["Hay store"]})
        assert reused.status_code == 409
        assert reused.json()["detail"]["code"] == "specialist_incident_operation_reused"
        foreign = await _post(call, PAT, report, "observations", operation_id="op-foreign", observed_at=_ago(1),
                              observation="x")
        assert foreign.status_code == 404
        provider = {"id": "farrier", "role": "service_provider", "barn_id": BARN}
        assert (await call(provider, "GET", f"/api/specialist-incidents/{report['id']}")).status_code == 403
        edge = await call(JO, "POST", "/api/specialist-incidents", json={
            "operation_id": "op-edge-1", "incident_id": "inc-1", "kind": "fire",
            "observed_at": "0001-01-01T00:00:00+05:00", "observation": "x", "affected_locations": ["Hay store"]})
        assert edge.status_code == 422
    _run(scenario)


def test_a_custodian_the_owner_removed_reports_on_and_reads_no_incident_about_that_horse(_require_mongo):
    """FD-27 (#1700): the incident lookups read the incident as the incident routes do."""
    async def scenario(db, call):
        await db.horses.insert_one({"id": "fenced", "barn_id": BARN, "removed_custodian_user_ids": ["jo"]})
        await db.incidents.insert_one({"id": "inc-fenced", "barn_id": BARN, "horse_id": "fenced", "status": "open"})
        await db[si.COLLECTION].insert_one({"id": "sir-existing", "barn_id": BARN, "incident_id": "inc-fenced",
                                            "kind": "disease_biosecurity", "version": 1,
                                            "observation": "Discharge noted", "created_at": _ago(5)})
        body = {"operation_id": "op-fenced-1", "incident_id": "inc-fenced", "kind": "disease_biosecurity",
                "observed_at": _ago(30), "observation": "A cough in the far barn",
                "affected_horse_ids": ["juniper"], "affected_locations": ["Barn A stall 4"]}
        refused = await call(JO, "POST", "/api/specialist-incidents", json=body)
        assert refused.status_code == 404 and refused.json()["detail"] == "Incident not found", refused.text
        assert await db[si.COLLECTION].count_documents({"incident_id": "inc-fenced"}) == 1
        listed = await call(JO, "GET", "/api/incidents/inc-fenced/specialist-reports")
        assert listed.status_code == 200 and listed.json() == [], listed.text
        # Barn management, whom the owner did not remove, works as before.
        assert len((await call(LEAD, "GET", "/api/incidents/inc-fenced/specialist-reports")).json()) == 1
        assert (await call(LEAD, "POST", "/api/specialist-incidents",
                           json={**body, "operation_id": "op-fenced-2"})).status_code == 200
    _run(scenario)


def test_a_report_made_before_the_removal_is_not_read_or_added_to_by_its_id_afterwards(_require_mongo):
    """FD-27 (#1700): a report id the person already holds opens nothing about that horse's incident."""
    async def scenario(db, call):
        await db.horses.insert_one({"id": "fenced", "barn_id": BARN})
        await db.incidents.insert_one({"id": "inc-fenced", "barn_id": BARN, "horse_id": "fenced", "status": "open"})
        report = await _create(call, operation_id="op-before-removal", incident_id="inc-fenced")
        await db.horses.update_one({"id": "fenced"}, {"$set": {"removed_custodian_user_ids": ["jo"]}})
        read = await call(JO, "GET", f"/api/specialist-incidents/{report['id']}")
        assert read.status_code == 404 and read.json()["detail"] == "Specialist report not found", read.text
        added = await _post(call, JO, report, "observations", operation_id="op-after-removal", observed_at=_ago(1),
                            observation="Still coughing")
        assert added.status_code == 404 and "coughing" not in added.text, added.text
        stored = await db[si.COLLECTION].find_one({"_id": report["id"]})
        assert len(stored["observations"]) == 1 and stored["version"] == report["version"]
        # Barn management, whom the owner did not remove, reads and adds as before.
        assert (await call(LEAD, "GET", f"/api/specialist-incidents/{report['id']}")).status_code == 200
        ok = await _post(call, LEAD, report, "observations", operation_id="op-lead-obs", observed_at=_ago(1),
                         observation="Isolated")
        assert ok.status_code == 200, ok.text
    _run(scenario)


def test_a_report_on_an_incident_with_no_horse_that_names_that_horse_is_not_shown_or_added_to(_require_mongo):
    """FD-27 (#1700): every horse a report covers is in its affected horses, so those are what the fence reads."""
    async def scenario(db, call):
        await db.horses.insert_one({"id": "fenced", "barn_id": BARN, "removed_custodian_user_ids": ["jo"]})
        base = {"kind": "disease_biosecurity", "incident_id": "inc-1", "observed_at": _ago(30),
                "affected_locations": ["Barn A"]}
        named = await call(LEAD, "POST", "/api/specialist-incidents", json={
            **base, "operation_id": "op-lead-fenced", "observation": "Fenced horse coughing",
            "affected_horse_ids": ["fenced", "juniper"]})
        assert named.status_code == 200, named.text
        other = await call(LEAD, "POST", "/api/specialist-incidents", json={
            **base, "operation_id": "op-lead-juniper", "observation": "Juniper clear", "affected_horse_ids": ["juniper"]})
        assert other.status_code == 200, other.text
        report = named.json()["report"]
        listed = await call(JO, "GET", "/api/incidents/inc-1/specialist-reports")
        assert [row["id"] for row in listed.json()] == [other.json()["report"]["id"]], listed.text
        assert "coughing" not in listed.text
        read = await call(JO, "GET", f"/api/specialist-incidents/{report['id']}")
        assert read.status_code == 404 and read.json()["detail"] == "Specialist report not found", read.text
        added = await _post(call, JO, report, "observations", operation_id="op-jo-obs", observed_at=_ago(1),
                            observation="Still coughing")
        assert added.status_code == 404, added.text
        made = await call(JO, "POST", "/api/specialist-incidents", json={
            **base, "operation_id": "op-jo-fenced", "observation": "Coughing", "affected_horse_ids": ["fenced"]})
        assert made.status_code == 404 and made.json()["detail"] == "An affected horse was not found in this barn"
        assert await db[si.COLLECTION].count_documents({}) == 2
        # Barn management, whom the owner did not remove, sees both reports as before.
        assert len((await call(LEAD, "GET", "/api/incidents/inc-1/specialist-reports")).json()) == 2
    _run(scenario)
