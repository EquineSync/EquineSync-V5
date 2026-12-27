"""FF-30-R011 PR A (#1701 item 8), switched behind COMMS_FEATURES=retention_hold_trace: a retention run says which
legal hold kept what.

With the switch on, the run record (and the answer to POST /admin/retention/run) carries ``hold_trace``: one entry
per active hold with its id, reference, reason and scope, how many rows it kept from this pass (``held``), and those
counts by phase and collection (``by_phase``). Counts only, never the rows. A row two holds cover counts under each;
the run's own ``held`` counts and everything else in the record are unchanged. With the switch off the record has no
``hold_trace`` and nothing is counted for it. RETENTION_JOB_APPLY stays off, so no row is purged live either way.

Fake-DB harness, as test_retention_job.py.
"""
from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from typing import Any, Dict

import pytest

from core import retention
from test_community_help import _capture_audit  # noqa: F401
from test_retention_job import (  # noqa: F401 -- the storage fixture and the shared world
    NOW, PLATFORM, SUPER, _ago, _client, _pending, _run, _seeded, storage,
)
from audit_test_support import fake_audit_store


@pytest.fixture(autouse=True)
def _acknowledging_audit_store(monkeypatch):
    """D-08a (G1c): the retention runs and legal-holds lists are fail-closed reads; their access row must be acknowledged before the answer leaves, so the fake
    app gets an in-memory acknowledging audit store. The read is refused with 503 otherwise."""
    return fake_audit_store(monkeypatch)

SWITCH = "retention_hold_trace"
UNTRACED = {"rider_health_consent_events"}   # rider health read by a traced pass
# Every phase that reads holds but rider health: which hold kept a person's rider-health records would say that the
# person used rider health, which more roles can read in a run than may be told it.
PHASES = ("soft_delete_recovery_expired", "deleted_accounts", "legal_records_expired", "clinical_records_expired",
          "abandoned_uploads")
HOLDS = {
    "record": {"collection": "health_documents", "record_id": "hd-old"},
    "person": {"user_id": "u-gone"},
    "barn": {"barn_id": "barn-1"},
    "uploader": {"user_id": "u-owner"},
    "nothing": {"barn_id": "barn-elsewhere"},
}


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", SWITCH)
    monkeypatch.setenv("RETENTION_UPLOAD_SWEEP", "true")
    monkeypatch.delenv("RETENTION_JOB_APPLY", raising=False)


@pytest.fixture
def off(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "broadcasts")
    monkeypatch.setenv("RETENTION_UPLOAD_SWEEP", "true")
    monkeypatch.delenv("RETENTION_JOB_APPLY", raising=False)


def _world():
    """test_retention_job's world, plus an abandoned upload and a deleted person's rider-health records, so every
    phase that reads holds has something a hold can keep."""
    db = _seeded()
    db.seed("horse_documents", [_pending("up-old")])                      # barn-1, uploaded by u-owner, 8 days
    db.users.rows.append({"id": "u-gone-2", "account_status": "deleted", "deleted_at": _ago(95), "barn_id": "barn-1"})
    # u-gone (deleted 91 days ago) and u-gone-2, both barn-1: two people the barn hold keeps in the rider-health pass.
    db.seed("rider_health_consent_seq", [{"_id": "u-gone", "seq": 3}, {"_id": "u-gone-2", "seq": 1}])
    db.seed("rider_health_consent_state", [{"subject_user_id": "u-gone", "readings": []},
                                           {"subject_user_id": "u-gone-2", "readings": []}])
    eight_years = (NOW - timedelta(days=8 * 365)).isoformat()
    db.audit_log.rows.append({"id": "al-gone", "ts": eight_years, "action": "login", "actor_user_id": "u-gone"})
    db.seed("medication_administration_logs", [
        {"id": "mal-old", "barn_id": "barn-1", "archived_at": eight_years, "data": {"status": "administered"}}])
    # u-gone's rider-health consent ledger, past its seven years: the legal pass reads it, and the person hold keeps it.
    db.seed("rider_health_consent_events", [
        {"id": "rce-grant", "subject_user_id": "u-gone", "event": "grant", "retention_from": eight_years},
        {"id": "rce-revoke", "subject_user_id": "u-gone", "event": "revoke", "retention_from": eight_years}])
    return db


def _place(db, name: str) -> Dict[str, Any]:
    return asyncio.run(retention.place_legal_hold(db, reference=f"Notice {name}", reason=f"Reason for {name}",
                                                  scope=HOLDS[name], placed_by=SUPER))


def _held_by_phase(run) -> Dict[str, Dict[str, int]]:
    """What the run's own stats say was held, in the trace's shape (only what something held)."""
    out: Dict[str, Dict[str, int]] = {}
    for phase in PHASES:
        block = run["phases"][phase]
        if phase == "abandoned_uploads" and block.get("counted_only"):
            continue                    # an apply run with RETENTION_JOB_APPLY off only counts these, as its totals do
        if phase == "deleted_accounts":
            counts = {"users": block["held"]}
        else:
            counts = {name: stats["held"] for name, stats in block["collections"].items() if name not in UNTRACED}
        counts = {name: n for name, n in counts.items() if n}
        if counts:
            out[phase] = counts
    return out


def _traced_total(run) -> int:
    """The run's held total less rider health, which is never traced: its own pass and the consent ledger."""
    ledger = run["phases"]["legal_records_expired"]["collections"]["rider_health_consent_events"]["held"]
    return run["totals"]["held"] - run["phases"]["rider_health_person_records"]["held"] - ledger


def _alone(name: str, *, apply: bool = False) -> Dict[str, Any]:
    db = _world()
    _place(db, name)
    return _run(db, apply=apply, actor=SUPER)


def test_each_holds_count_is_what_it_keeps_on_its_own_and_two_holds_count_a_shared_row_under_each(
        on, storage, monkeypatch):
    _capture_audit(monkeypatch)
    db = _world()
    placed = {name: _place(db, name) for name in HOLDS}
    run = _run(db, actor=SUPER)
    trace = {entry["hold_id"]: entry for entry in run["hold_trace"]}
    assert set(trace) == {hold["id"] for hold in placed.values()}
    for name, hold in placed.items():
        alone = _alone(name)
        entry = trace[hold["id"]]
        assert entry["by_phase"] == _held_by_phase(alone), name
        assert entry["held"] == _traced_total(alone) == sum(n for c in entry["by_phase"].values() for n in c.values())
        assert (entry["reference"], entry["reason"], entry["scope"]) == (
            hold["reference"], hold["reason"], hold["scope"])
    # Every phase that reads holds is in some hold's count.
    assert {phase for entry in trace.values() for phase in entry["by_phase"]} == set(PHASES)
    # The barn hold and the person hold both keep u-gone's account in barn-1: each counts it.
    assert trace[placed["barn"]["id"]]["by_phase"]["deleted_accounts"] == {"users": 2}
    assert trace[placed["person"]["id"]]["by_phase"]["deleted_accounts"] == {"users": 1}
    assert run["phases"]["deleted_accounts"]["held"] == 2
    # Rider health is never attributed to a hold, though the person and barn holds keep both people's records in its
    # own pass and the person hold keeps u-gone's consent ledger in the legal pass; the run's own counts stand.
    assert all("rider_health_person_records" not in entry["by_phase"] for entry in trace.values())
    assert run["phases"]["rider_health_person_records"]["held"] == 2
    assert "rider_health_consent_events" not in json.dumps(run["hold_trace"])
    assert run["phases"]["legal_records_expired"]["collections"]["rider_health_consent_events"]["held"] == 2
    # A hold that keeps nothing is still listed.
    assert trace[placed["nothing"]["id"]]["held"] == 0 and trace[placed["nothing"]["id"]]["by_phase"] == {}


def test_counts_only_never_the_rows(on, storage, monkeypatch):
    _capture_audit(monkeypatch)
    db = _world()
    _place(db, "barn")
    _place(db, "uploader")
    run = _run(db, actor=SUPER)
    for entry in run["hold_trace"]:
        assert set(entry) == {"hold_id", "reference", "reason", "scope", "held", "by_phase"}
        assert all(isinstance(n, int) for counts in entry["by_phase"].values() for n in counts.values())
    words = json.dumps(run["hold_trace"])
    for row_id in ("ou-old", "omu-old", "up-old", "u-gone", "exp-archived"):
        assert row_id not in words


def test_the_trace_changes_nothing_else_in_the_run(on, storage, monkeypatch):
    _capture_audit(monkeypatch)
    traced = _world()
    for name in HOLDS:
        _place(traced, name)
    with_trace = _run(traced, actor=SUPER)
    monkeypatch.setenv("COMMS_FEATURES", "broadcasts")
    untraced = _world()
    for name in HOLDS:
        _place(untraced, name)
    without = _run(untraced, actor=SUPER)
    assert with_trace["phases"] == without["phases"] and with_trace["totals"] == without["totals"]
    assert with_trace["active_legal_holds"] == without["active_legal_holds"] == len(HOLDS)


def test_an_apply_run_is_traced_too(on, storage, monkeypatch):
    _capture_audit(monkeypatch)
    db = _world()
    hold = _place(db, "barn")
    run = _run(db, apply=True, actor=SUPER)
    [entry] = run["hold_trace"]
    assert entry["hold_id"] == hold["id"] and entry["by_phase"] == _held_by_phase(_alone("barn", apply=True))
    # RETENTION_JOB_APPLY is off, so the uploads are only counted: like the run's totals, the trace leaves them out.
    assert run["phases"]["abandoned_uploads"]["counted_only"] is True
    assert "abandoned_uploads" not in entry["by_phase"] and entry["held"] == _traced_total(run)


def test_switched_off_the_run_has_no_trace_and_counts_nothing_for_one(off, storage, monkeypatch):
    _capture_audit(monkeypatch)

    async def never(*args, **kwargs):
        raise AssertionError("counted a hold trace with the switch off")
    monkeypatch.setattr(retention, "_count_by_hold", never)

    def never_tally(*args, **kwargs):
        raise AssertionError("tallied a hold trace with the switch off")
    monkeypatch.setattr(retention, "_tally", never_tally)
    db = _world()
    for name in HOLDS:
        _place(db, name)
    run = _run(db, actor=SUPER)
    assert "hold_trace" not in run
    assert run["totals"]["held"] > 0
    assert "hold_trace" not in asyncio.run(retention.recent_runs(db))[0]


def test_the_trace_is_kept_with_the_run_and_returned_to_who_ran_it(on, storage, monkeypatch):
    _capture_audit(monkeypatch)
    db = _world()
    hold = _place(db, "uploader")
    client = _client(SUPER, db)
    answer = client.post("/api/admin/retention/run", json={"apply": False})
    assert answer.status_code == 200, answer.text
    [entry] = answer.json()["hold_trace"]
    assert entry["hold_id"] == hold["id"] and entry["held"] >= 2
    [listed] = client.get("/api/admin/retention/runs").json()["runs"]
    assert listed["hold_trace"] == answer.json()["hold_trace"]


def _counting(monkeypatch):
    """How many count_documents calls the fake database answers."""
    from test_community_help import _Coll
    calls = {"n": 0}
    real = _Coll.count_documents

    async def counted(self, query):
        calls["n"] += 1
        return await real(self, query)
    monkeypatch.setattr(_Coll, "count_documents", counted)
    return calls


@pytest.mark.parametrize("holds", [["nothing"] * 20, ["barn"]], ids=["twenty-keeping-nothing", "one-hold"])
def test_the_trace_counts_nothing_more_where_nothing_is_held_or_one_hold_could_hold_it(on, storage, monkeypatch, holds):
    """Each hold keeps a subset of a phase's held rows: where none are held there is nothing to count, and where only
    one hold could hold any, its count is the phase's own."""
    _capture_audit(monkeypatch)
    calls = _counting(monkeypatch)
    traced = _world()
    for name in holds:
        _place(traced, name)
    _run(traced, actor=SUPER)
    with_trace = calls["n"]
    monkeypatch.setenv("COMMS_FEATURES", "broadcasts")
    untraced = _world()
    for name in holds:
        _place(untraced, name)
    calls["n"] = 0
    _run(untraced, actor=SUPER)
    assert with_trace == calls["n"]


def _hold_row(hold_id, placed_at, scope, status=None):
    return {"id": hold_id, "status": status or retention.HOLD_ACTIVE, "reference": f"Notice {hold_id}",
            "reason": f"Reason {hold_id}", "scope": scope, "placed_at": placed_at}


def test_a_lifted_hold_is_not_in_the_trace_and_the_oldest_hold_comes_first(on, storage, monkeypatch):
    _capture_audit(monkeypatch)
    db = _world()
    # Stored newest first, so only the sort puts them oldest first.
    db.seed(retention.LEGAL_HOLDS_COLLECTION, [
        _hold_row("h-newest", (NOW - timedelta(days=1)).isoformat(), {"barn_id": "barn-1"}),
        _hold_row("h-lifted", (NOW - timedelta(days=2)).isoformat(), {"user_id": "u-gone"}, retention.HOLD_LIFTED),
        _hold_row("h-oldest", (NOW - timedelta(days=3)).isoformat(), {"user_id": "u-owner"}),
    ])
    run = _run(db, actor=SUPER)
    assert [entry["hold_id"] for entry in run["hold_trace"]] == ["h-oldest", "h-newest"]


def test_two_holds_placed_at_the_same_moment_come_in_id_order(on, storage, monkeypatch):
    _capture_audit(monkeypatch)
    db = _world()
    moment = NOW.isoformat()
    db.seed(retention.LEGAL_HOLDS_COLLECTION, [_hold_row("h-b", moment, {"barn_id": "barn-1"}),
                                               _hold_row("h-a", moment, {"user_id": "u-owner"})])
    assert [entry["hold_id"] for entry in _run(db, actor=SUPER)["hold_trace"]] == ["h-a", "h-b"]


def test_one_hold_per_collection_among_several_is_counted_as_it_keeps_alone(on, storage, monkeypatch):
    _capture_audit(monkeypatch)
    scoped = {"docs": {"collection": "health_documents", "barn_id": "barn-1"},
              "updates": {"collection": "owner_updates", "barn_id": "barn-1"}}

    def placed(names):
        db = _world()
        holds = {name: asyncio.run(retention.place_legal_hold(db, reference=f"Notice {name}", reason=f"Reason {name}",
                                                              scope=scoped[name], placed_by=SUPER)) for name in names}
        return _run(db, actor=SUPER), holds
    both, holds = placed(["docs", "updates"])
    trace = {entry["hold_id"]: entry for entry in both["hold_trace"]}
    for name in scoped:
        alone, _ = placed([name])
        assert trace[holds[name]["id"]]["by_phase"] == _held_by_phase(alone) != {}


def test_two_holds_without_ids_are_counted_apart(on, storage, monkeypatch):
    _capture_audit(monkeypatch)
    db = _world()
    db.seed(retention.LEGAL_HOLDS_COLLECTION, [
        {"status": retention.HOLD_ACTIVE, "reference": "Notice x", "reason": "Imported", "placed_at": NOW.isoformat(),
         "scope": {"collection": "health_documents", "barn_id": "barn-1"}},
        {"status": retention.HOLD_ACTIVE, "reference": "Notice y", "reason": "Imported", "placed_at": NOW.isoformat(),
         "scope": {"collection": "owner_updates", "barn_id": "barn-1"}}])
    run = _run(db, actor=SUPER)
    by_reference = {entry["reference"]: entry["by_phase"] for entry in run["hold_trace"]}
    assert by_reference == {"Notice x": {"soft_delete_recovery_expired": {"health_documents": 1}},
                            "Notice y": {"soft_delete_recovery_expired": {"owner_updates": 1}}}


def test_a_hold_row_without_an_id_never_stops_the_run(on, storage, monkeypatch):
    _capture_audit(monkeypatch)
    db = _world()
    db.seed(retention.LEGAL_HOLDS_COLLECTION, [{"status": retention.HOLD_ACTIVE, "reference": "Notice x",
                                                "reason": "Imported without an id", "scope": {"barn_id": "barn-1"},
                                                "placed_at": NOW.isoformat()}])
    run = _run(db, actor=SUPER)
    [entry] = run["hold_trace"]
    assert entry["hold_id"] is None and entry["held"] == _traced_total(run) > 0


def test_two_holds_stored_with_the_same_id_are_counted_apart(on, storage, monkeypatch):
    _capture_audit(monkeypatch)
    db = _world()
    db.seed(retention.LEGAL_HOLDS_COLLECTION, [
        _hold_row("dup", NOW.isoformat(), {"collection": "health_documents", "barn_id": "barn-1"}),
        {**_hold_row("dup", NOW.isoformat(), {"collection": "owner_updates", "barn_id": "barn-1"}),
         "reference": "Notice dup 2"}])
    by_reference = {entry["reference"]: entry["by_phase"] for entry in _run(db, actor=SUPER)["hold_trace"]}
    assert by_reference == {"Notice dup": {"soft_delete_recovery_expired": {"health_documents": 1}},
                            "Notice dup 2": {"soft_delete_recovery_expired": {"owner_updates": 1}}}


# Every collection the trace counts, by name. A collection a traced pass starts reading fails the test below until it
# is put here, or in _UNTRACED_COLLECTIONS if counting it per hold would say something about a person that not everyone
# who reads a run may know. A rider's ride entries are rider health (an entry comes only from a saved ride): left out,
# never here.
TRACED_COLLECTIONS = frozenset({
    "arena_schedule_blocks", "assistant_answer_reports", "assistant_daily_counts", "audit_log",
    "automation_suggestions", "billing_actions", "digital_forms",
    "document_scan_jobs", "emergency_contacts", "emergency_workflows", "equipment_items", "expenses", "farrier_history",
    "financial_import_observations", "group_messages", "health_documents", "health_reminders", "horse_documents",
    "injuries", "injury_lameness_cases", "integration_connections", "lease_agreement_copies", "media_attachments",
    "medication_administration_logs", "medication_logs", "medications", "message_attachments", "offline_sync_queue",
    "owner_media_updates",
    "owner_updates", "pasture_schedules",
    "payment_profiles", "provider_billing_actions", "provider_credentials", "provider_documents",
    "provider_kyc_reviews", "qr_horse_ids",
    "recurring_billing_rules", "ride_gps_tracks", "shift_handoff_reports", "show_entries", "staff_shifts",
    "staff_task_assignments", "stall_assignments", "supply_inventory_items", "time_clock_entries", "training_plans",
    "users", "vet_records", "waitlist_entries", "weight_condition_entries", "wellness",
})   # injuries, medication_logs, medications, vet_records and wellness: the clinical archive's pass (#2298)


def test_every_collection_the_trace_counts_is_traced_or_left_out_as_rider_health(on, storage, monkeypatch):
    """What a traced run actually hands the trace, so a new pass is caught as well as a new collection in an old one.
    That rests on each traced pass calling _count_by_hold for every collection it applies holds to, held or not."""
    from core import rider_health
    _capture_audit(monkeypatch)
    counted = set()
    count_by_hold = retention._count_by_hold

    async def recording(db, collection, *args, **kwargs):
        counted.add(collection)
        return await count_by_hold(db, collection, *args, **kwargs)

    monkeypatch.setattr(retention, "_count_by_hold", recording)
    db = _world()
    for name in HOLDS:                  # held rows in every phase, as _world() seeds them
        _place(db, name)
    _run(db, actor=SUPER)
    traced = counted - retention._UNTRACED_COLLECTIONS
    assert traced == TRACED_COLLECTIONS, "class each: " + ", ".join(sorted(traced ^ TRACED_COLLECTIONS))
    assert counted & retention._UNTRACED_COLLECTIONS == {rider_health.CONSENT_EVENTS}


def test_rider_health_is_left_out_by_the_names_core_rider_health_gives_it():
    from core import rider_health
    assert retention._UNTRACED_COLLECTIONS == {
        rider_health.CONSENT_EVENTS, rider_health.CONSENT_STATE, rider_health.CONSENT_SEQ,
        rider_health.SESSIONS, rider_health.SAMPLES}
    # A rider-health collection core/rider_health names later is caught here. A rider_health_* constant there that is
    # not a collection would be too: leave it out of this set by name.
    named = {value for value in vars(rider_health).values()
             if isinstance(value, str) and value.startswith("rider_health_")}
    assert named == retention._UNTRACED_COLLECTIONS, sorted(named ^ retention._UNTRACED_COLLECTIONS)
