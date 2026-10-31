"""FF-11-R006 (founder, 31 Oct 2026 15:21Z): the owner summary's care_state says only what is open and
when care was last recorded, never a conclusion from what is missing. care_status stays beside it,
unchanged (its existing pins hold). Real app and local Mongo."""
import pytest

from test_owner_care_read_boundaries import headers, seed

BARN = "owner_care_read_fixture"


def summary(client):
    response = client.get("/api/horse-ledger/Juniper/owner-summary", headers=headers("alex", "horse_owner"))
    assert response.status_code == 200, response.text
    return response.json()


def test_nothing_open_and_nothing_recorded_says_exactly_that(client, isolated_app_database):
    seed(isolated_app_database)
    body = summary(client)
    assert body["care_state"] == {"state": "nothing_open", "last_recorded_at": None}
    assert body["care_status"] == "all_clear"  # unchanged beside it, for older clients


def test_last_recorded_is_the_newest_care_record_across_sources(client, isolated_app_database):
    db = isolated_app_database
    seed(db)
    db.task_events.insert_one({"id": "ev1", "tenant_id": "default", "barn_id": BARN, "subject_horse_ids": ["Juniper"], "event_type": "task.completed",
                               "category": "turnout_out", "occurred_at": "2026-11-08T12:00:00+00:00"})
    db.task_events.insert_one({"id": "ev2", "tenant_id": "default", "barn_id": BARN, "subject_horse_ids": ["Juniper"], "event_type": "task.created",
                               "category": "feed", "occurred_at": "2026-11-12T12:00:00+00:00"})  # not a record of care
    db.horse_daily_check_logs.insert_one({"id": "c1", "barn_id": BARN, "horse_id": "Juniper", "check_type": "water",
                                          "status": "ok", "checked_at": "2026-11-09T08:00:00+00:00"})
    db.horse_provider_visit_entries.insert_one({"id": "v1", "barn_id": BARN, "horse_id": "Juniper", "category": "vet",
                                                "retracted": True, "completed_at": "2026-11-11T08:00:00+00:00"})
    db.horse_daily_check_logs.insert_one({"id": "c-other", "barn_id": BARN, "horse_id": "Someone", "check_type": "water",
                                          "status": "ok", "checked_at": "2026-11-11T09:00:00+00:00"})
    assert summary(client)["care_state"] == {"state": "nothing_open", "last_recorded_at": "2026-11-09T08:00:00+00:00"}


@pytest.mark.parametrize("alert,open_request,state", [(True, True, "alerts_open"), (False, True, "owner_request_open"),
                                                      (False, False, "nothing_open")])
def test_care_state_follows_what_is_open(client, isolated_app_database, alert, open_request, state):
    db = isolated_app_database
    seed(db)
    if alert:
        db.horse_ledger_alerts.insert_one({"id": "a1", "horse_id": "Juniper", "barn_id": BARN, "status": "open"})
    if open_request:
        db.service_requests.insert_one({"id": "r1", "horse_id": "Juniper", "barn_id": BARN, "source": "owner_care_ledger",
                                        "owner_user_id": "alex", "status": "new"})
    body = summary(client)
    assert body["care_state"]["state"] == state
    assert "all_clear" not in str(body["care_state"])  # the new field never states a conclusion


def test_a_voided_completion_or_a_malformed_check_is_never_the_latest_record(client, isolated_app_database):
    db = isolated_app_database
    seed(db)
    db.task_events.insert_one({"id": "ev-good", "tenant_id": "default", "barn_id": BARN, "subject_horse_ids": ["Juniper"],
                               "event_type": "task.completed", "category": "feed", "occurred_at": "2026-11-05T12:00:00+00:00",
                               "task_id": "t-good", "payload_snapshot": {"completion_id": "c-good"}})
    db.task_events.insert_one({"id": "ev-voided", "tenant_id": "default", "barn_id": BARN, "subject_horse_ids": ["Juniper"],
                               "event_type": "task.completed", "category": "medication",
                               "occurred_at": "2026-11-10T12:00:00+00:00", "task_id": "t-void",
                               "payload_snapshot": {"completion_id": "c-void"}})
    db.task_completions.insert_one({"id": "c-void", "task_id": "t-void", "voided": True})
    db.horse_daily_check_logs.insert_one({"id": "c-bad", "barn_id": BARN, "horse_id": "Juniper", "check_type": "water",
                                          "status": "ok", "checked_at": "not a time"})
    db.horse_daily_check_logs.insert_one({"id": "c-ok", "barn_id": BARN, "horse_id": "Juniper", "check_type": "water",
                                          "status": "ok", "checked_at": "2026-11-04T08:00:00+00:00"})
    assert summary(client)["care_state"]["last_recorded_at"] == "2026-11-05T12:00:00+00:00"
