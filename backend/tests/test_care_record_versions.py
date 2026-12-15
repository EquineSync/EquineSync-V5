"""FF-10-R010: Health Care Logs status changes and archives name the version they read
(CARE_RECORD_VERSIONS_ENABLED), so a change someone else saved in between is not overwritten.
Real app and MongoDB."""
from __future__ import annotations

import pytest

from core.auth import create_token

BARN = "barn_crv"
ENV = "CARE_RECORD_VERSIONS_ENABLED"

# module key -> (collection, starting data, someone else's change, the screen's change)
STORES = {
    "farrier-history": ("farrier_history",
                        {"horse_name": "Comet", "farrier_name": "Sam", "status": "scheduled"},
                        {"notes": "Pulled a front shoe"}, {"status": "complete"}),
    "medication-logs": ("medication_administration_logs",
                        {"horse_name": "Comet", "medication_name": "Bute", "dosage": "1 g", "status": "scheduled"},
                        {"dosage": "2 g"}, {"notes": "Given with feed"}),
    "injury-tracking": ("injury_lameness_cases",
                        {"horse_name": "Comet", "case_title": "Left fore heat", "status": "open"},
                        {"severity": "moderate"}, {"status": "resolved"}),
}


def h(**extra):
    return {"Authorization": f"Bearer {create_token('mgr_crv', 'barn_manager', BARN)}",
            "Content-Type": "application/json", **extra}


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Care Versions Barn", "status": "active"})
    db.users.insert_one({"id": "mgr_crv", "email": "mgr_crv@example.test", "full_name": "Manager", "role": "barn_manager",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active"})
    for key, (collection, data, _other, _mine) in STORES.items():
        db[collection].insert_one({"id": f"rec-{key}", "barn_id": BARN, "data": dict(data),
                                   "created_at": "2026-11-01T00:00:00+00:00", "updated_at": "2026-11-01T00:00:00+00:00"})
    return db


def _listed(client, key):
    return client.get(f"/api/feature-modules/{key}", headers=h()).json()["records"][0]


@pytest.mark.parametrize("key", sorted(STORES))
def test_without_the_switch_writes_are_unchanged(client, db, monkeypatch, key):
    monkeypatch.delenv(ENV, raising=False)
    collection, _data, _other, mine = STORES[key]
    assert "record_version" not in _listed(client, key)
    assert client.patch(f"/api/feature-modules/{key}/records/rec-{key}", headers=h(),
                        json={"data": mine}).status_code == 200
    assert client.delete(f"/api/feature-modules/{key}/records/rec-{key}", headers=h()).status_code == 200
    assert db[collection].find_one({"id": f"rec-{key}"})["archived_at"]


@pytest.mark.parametrize("key", sorted(STORES))
def test_with_the_switch_a_change_saved_in_between_is_shown_not_overwritten(client, db, monkeypatch, key):
    monkeypatch.setenv(ENV, "true")
    collection, _data, other, mine = STORES[key]
    url = f"/api/feature-modules/{key}/records/rec-{key}"
    seen = _listed(client, key)["record_version"]
    assert client.patch(url, headers=h(), json={"data": mine}).status_code == 428
    # Someone else saves first, from the same version.
    assert client.patch(url, headers=h(**{"If-Match": seen}), json={"data": other}).status_code == 200
    stale = client.patch(url, headers=h(**{"If-Match": seen}), json={"data": mine})
    assert stale.status_code == 409
    detail = stale.json()["detail"]
    assert detail["code"] == "record_changed"
    current = detail["current"]
    for field, value in other.items():
        assert current["data"][field] == value
    assert current["record_version"] != seen
    stored = db[collection].find_one({"id": f"rec-{key}"})["data"]
    assert all(stored.get(field) != value for field, value in mine.items())
    # From the version it now shows, the person's change goes through.
    assert client.patch(url, headers=h(**{"If-Match": current["record_version"]}), json={"data": mine}).status_code == 200
    latest = _listed(client, key)["record_version"]
    assert client.delete(url, headers=h()).status_code == 428
    assert client.delete(url, headers=h(**{"If-Match": seen})).status_code == 409
    assert client.delete(url, headers=h(**{"If-Match": f'"{latest}"'})).status_code == 200
    assert db[collection].find_one({"id": f"rec-{key}"})["archived_at"]


def test_the_care_switch_leaves_other_modules_alone(client, db, monkeypatch):
    monkeypatch.setenv(ENV, "true")
    monkeypatch.delenv("FACILITY_FEATURES", raising=False)
    db.equipment_items.insert_one({"id": "eq1", "barn_id": BARN, "data": {"name": "Saddle", "condition": "good"},
                                   "created_at": "2026-11-01T00:00:00+00:00", "updated_at": "2026-11-01T00:00:00+00:00"})
    assert client.patch("/api/feature-modules/equipment/records/eq1", headers=h(),
                        json={"data": {"condition": "repair"}}).status_code == 200
    assert "record_version" not in client.get("/api/feature-modules/equipment", headers=h()).json()["records"][0]


@pytest.mark.parametrize("value,on", [("1", True), ("on", True), (" YES ", True), ("false", False), ("", False)])
def test_switch_values(monkeypatch, value, on):
    from routes import backlog
    monkeypatch.setenv(ENV, value)
    assert backlog._care_record_versions_on() is on
    assert backlog._versions_required("medication-logs") is on


@pytest.mark.parametrize("method", ["PATCH", "DELETE"])
def test_stale_health_write_requires_current_reach_before_returning_record(client, db, monkeypatch, method):
    from core import module_reach

    monkeypatch.setenv(ENV, "true")

    async def refused(*args, **kwargs):
        raise module_reach.ReachRefused("Permission denied")

    monkeypatch.setattr(module_reach, "require_reach", refused)
    url = "/api/feature-modules/farrier-history/records/rec-farrier-history"
    body = {"data": {"status": "complete"}} if method == "PATCH" else None
    answer = client.request(method, url, headers=h(**{"If-Match": "outdated"}), json=body)
    assert answer.status_code == 403
    assert answer.json() == {"detail": "Permission denied"}
    row = db.farrier_history.find_one({"id": "rec-farrier-history"})
    assert row["data"]["status"] == "scheduled" and "archived_at" not in row


def test_farrier_lost_response_retries_saved_operation_once(client, db, monkeypatch, tmp_path):
    import json

    import httpx

    monkeypatch.setenv(ENV, "true")
    key = "farrier-history"
    record_id = "rec-farrier-history"
    url = f"/api/feature-modules/{key}/records/{record_id}"
    original_version = _listed(client, key)["record_version"]
    held_path = tmp_path / "held-farrier-edit.json"
    held_path.write_text(json.dumps({
        "url": url,
        "headers": {"If-Match": original_version, "X-Editor-Request-ID": "farrier-lost-answer-001"},
        "body": {"data": {"status": "complete"}},
    }), encoding="utf-8")

    def submit(attempt):
        return client.patch(attempt["url"], headers=h(**attempt["headers"]), json=attempt["body"])

    def lose_acknowledgment(response):
        assert response.status_code == 200
        raise httpx.ReadError("lost save acknowledgment", request=response.request)

    # Drop only the return path, after the real PATCH handler has finished.
    with monkeypatch.context() as fault:
        fault.setitem(client.event_hooks, "response", [lose_acknowledgment])
        with pytest.raises(httpx.ReadError, match="lost save acknowledgment"):
            submit(json.loads(held_path.read_text(encoding="utf-8")))

    record = {"id": record_id, "barn_id": BARN}
    audit = {"barn_id": BARN, "module_key": key, "record_id": record_id, "action": "record_updated"}
    committed = db.farrier_history.find_one(record)
    assert committed["data"]["status"] == "complete"
    assert db.backlog_audit_events.count_documents(audit) == 1

    # Rehydrate the original command after a fresh list read. The new version
    # describes what the server shows now, not what the caller originally edited.
    reloaded = _listed(client, key)
    assert reloaded["id"] == record_id
    assert reloaded["record_version"] != original_version
    recovered = json.loads(held_path.read_text(encoding="utf-8"))
    replay = submit(recovered)
    assert replay.status_code == 200, replay.text
    assert replay.json()["id"] == record_id
    assert replay.json()["data"]["status"] == "complete"

    # A distinct stale edit must still conflict, even with the same payload.
    recovered["headers"]["X-Editor-Request-ID"] = "farrier-distinct-edit-002"
    refused = submit(recovered)
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "record_changed"
    assert _listed(client, key)["record_version"] == reloaded["record_version"]
    assert db.farrier_history.find_one(record) == committed
    assert db.backlog_audit_events.count_documents(audit) == 1


# FF-10-R010 (B11: one effect after a lost answer). A versioned write with X-Editor-Request-ID is saved at most once.
RECEIPTS = "care_record_write_receipts"
AUDIT_ACTION = {"PATCH": "record_updated", "DELETE": "record_archived"}


def _lose_the_answer(client, fault):
    def lose(response):
        raise __import__("httpx").ReadError("lost answer", request=response.request)
    fault.setitem(client.event_hooks, "response", [lose])


def _send(client, method, key, headers):
    _collection, _data, _other, mine = STORES[key]
    return client.request(method, f"/api/feature-modules/{key}/records/rec-{key}", headers=h(**headers),
                          json={"data": mine} if method == "PATCH" else None)


def _audits(db, key, method):
    return db.backlog_audit_events.count_documents({"barn_id": BARN, "module_key": key, "record_id": f"rec-{key}",
                                                    "action": AUDIT_ACTION[method]})


@pytest.mark.parametrize("method", ["PATCH", "DELETE"])
@pytest.mark.parametrize("key", sorted(STORES))
def test_a_write_whose_answer_was_lost_sent_again_is_answered_as_saved_and_saved_once(client, db, monkeypatch, key,
                                                                                         method):
    import httpx

    monkeypatch.setenv(ENV, "true")
    collection, _data, _other, mine = STORES[key]
    headers = {"If-Match": _listed(client, key)["record_version"], "X-Editor-Request-ID": f"lost-{key}-{method}"}
    with monkeypatch.context() as fault:
        _lose_the_answer(client, fault)
        with pytest.raises(httpx.ReadError):
            _send(client, method, key, headers)
    saved = db[collection].find_one({"id": f"rec-{key}"})
    assert _audits(db, key, method) == 1
    if method == "PATCH":
        assert all(saved["data"][field] == value for field, value in mine.items())
    else:
        assert saved["archived_at"]

    again = _send(client, method, key, headers)
    assert again.status_code == 200, again.text
    if method == "PATCH":
        assert again.json()["id"] == f"rec-{key}"
        assert all(again.json()["data"][field] == value for field, value in mine.items())
    else:
        assert again.json() == {"ok": True, "archived": True}
    assert db[collection].find_one({"id": f"rec-{key}"}) == saved
    assert _audits(db, key, method) == 1
    receipt = db[RECEIPTS].find_one({"request_id": headers["X-Editor-Request-ID"]})
    assert receipt["state"] == "completed"
    # A receipt keeps the request's fingerprint and a safe acknowledgement, never what the entry says.
    assert set(receipt["result"]) <= {"id", "version", "ok", "archived"}
    assert "data" not in receipt and "body" not in receipt


def test_the_same_request_id_with_another_change_is_refused_and_writes_nothing(client, db, monkeypatch):
    monkeypatch.setenv(ENV, "true")
    url = "/api/feature-modules/farrier-history/records/rec-farrier-history"
    first = {"If-Match": _listed(client, "farrier-history")["record_version"], "X-Editor-Request-ID": "same-id-001"}
    assert client.patch(url, headers=h(**first), json={"data": {"status": "complete"}}).status_code == 200
    before = db.farrier_history.find_one({"id": "rec-farrier-history"})
    other = client.patch(url, headers=h(**first), json={"data": {"status": "cancelled"}})
    assert other.status_code == 409
    assert other.json()["detail"]["code"] == "record_request_mismatch"
    assert db.farrier_history.find_one({"id": "rec-farrier-history"}) == before


def test_a_refusal_before_the_write_releases_the_request_id(client, db, monkeypatch):
    monkeypatch.setenv(ENV, "true")
    url = "/api/feature-modules/farrier-history/records/rec-farrier-history"
    seen = _listed(client, "farrier-history")["record_version"]
    assert client.patch(url, headers=h(**{"X-Editor-Request-ID": "released-001"}),
                        json={"data": {"status": "complete"}}).status_code == 428
    assert db[RECEIPTS].count_documents({}) == 0
    assert client.patch(url, headers=h(**{"If-Match": seen}), json={"data": {"notes": "Someone else"}}).status_code == 200
    stale = client.patch(url, headers=h(**{"If-Match": seen, "X-Editor-Request-ID": "released-001"}),
                         json={"data": {"status": "complete"}})
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "record_changed"
    assert db[RECEIPTS].count_documents({}) == 0
    # Nothing was saved under the id, so a change from the version shown now may use it.
    now = _listed(client, "farrier-history")["record_version"]
    assert client.patch(url, headers=h(**{"If-Match": now, "X-Editor-Request-ID": "released-001"}),
                        json={"data": {"status": "complete"}}).status_code == 200
    assert db.farrier_history.find_one({"id": "rec-farrier-history"})["data"]["status"] == "complete"


def test_a_write_not_confirmed_after_it_began_is_held_not_run_again(client, db, monkeypatch):
    from fastapi import HTTPException

    from core import turnout_approvals

    monkeypatch.setenv(ENV, "true")
    url = "/api/feature-modules/farrier-history/records/rec-farrier-history"
    headers = {"If-Match": _listed(client, "farrier-history")["record_version"], "X-Editor-Request-ID": "held-001"}
    with monkeypatch.context() as fault:
        async def fails(*_args, **_kwargs):
            raise HTTPException(503, "Try again in a moment.")
        fault.setattr(turnout_approvals, "send_owner_notices", fails)
        assert client.patch(url, headers=h(**headers), json={"data": {"status": "complete"}}).status_code == 503
    written = db.farrier_history.find_one({"id": "rec-farrier-history"})
    assert written["data"]["status"] == "complete"
    held = client.patch(url, headers=h(**headers), json={"data": {"status": "complete"}})
    assert held.status_code == 409
    assert held.json()["detail"]["code"] == "record_request_pending"
    assert db.farrier_history.find_one({"id": "rec-farrier-history"}) == written
    assert db[RECEIPTS].find_one({"request_id": "held-001"})["state"] == "pending"


def test_an_answer_sent_again_rechecks_reach_before_returning_the_entry(client, db, monkeypatch):
    import httpx

    from core import module_reach

    monkeypatch.setenv(ENV, "true")
    headers = {"If-Match": _listed(client, "farrier-history")["record_version"], "X-Editor-Request-ID": "reach-001"}
    with monkeypatch.context() as fault:
        _lose_the_answer(client, fault)
        with pytest.raises(httpx.ReadError):
            _send(client, "PATCH", "farrier-history", headers)

    async def refused(*args, **kwargs):
        raise module_reach.ReachRefused("Permission denied")

    monkeypatch.setattr(module_reach, "require_reach", refused)
    again = _send(client, "PATCH", "farrier-history", headers)
    assert again.status_code == 403
    assert again.json() == {"detail": "Permission denied"}


def test_without_the_switch_a_request_id_changes_nothing(client, db, monkeypatch):
    monkeypatch.delenv(ENV, raising=False)
    url = "/api/feature-modules/farrier-history/records/rec-farrier-history"
    for _ in range(2):
        assert client.patch(url, headers=h(**{"X-Editor-Request-ID": "switch-off-001"}),
                            json={"data": {"status": "complete"}}).status_code == 200
    assert _audits(db, "farrier-history", "PATCH") == 2
    assert db[RECEIPTS].count_documents({}) == 0


def test_a_request_id_the_app_does_not_accept_is_refused_before_anything(client, db, monkeypatch):
    monkeypatch.setenv(ENV, "true")
    headers = {"If-Match": _listed(client, "farrier-history")["record_version"], "X-Editor-Request-ID": "no good!"}
    answer = _send(client, "PATCH", "farrier-history", headers)
    assert answer.status_code == 422
    assert answer.json()["detail"]["code"] == "invalid_request_id"
    assert db.farrier_history.find_one({"id": "rec-farrier-history"})["data"]["status"] == "scheduled"
    assert db[RECEIPTS].count_documents({}) == 0


def test_a_request_id_on_another_module_is_left_to_that_module(client, db, monkeypatch):
    monkeypatch.setenv(ENV, "true")
    monkeypatch.delenv("FACILITY_FEATURES", raising=False)
    db.equipment_items.insert_one({"id": "eq1", "barn_id": BARN, "data": {"name": "Saddle", "condition": "good"},
                                   "created_at": "2026-11-01T00:00:00+00:00", "updated_at": "2026-11-01T00:00:00+00:00"})
    for _ in range(2):
        assert client.patch("/api/feature-modules/equipment/records/eq1", headers=h(**{"X-Editor-Request-ID": "eq-001"}),
                            json={"data": {"condition": "repair"}}).status_code == 200
    assert db[RECEIPTS].count_documents({}) == 0


# The independent review of 9fdc52f6: a claim left pending resolves, a refused or hidden entry shows nothing, and an
# answer already given is kept when the switch goes off.
def _age_claim(db, request_id, minutes=30):
    from datetime import datetime, timedelta, timezone
    old = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()
    aged = db[RECEIPTS].update_one({"request_id": request_id, "state": "pending"}, {"$set": {"claimed_at": old}})
    assert aged.modified_count == 1


def test_a_claim_left_pending_with_nothing_written_is_taken_over_and_saved_once(client, db, monkeypatch):
    from core import onboarding_commands

    monkeypatch.setenv(ENV, "true")
    headers = {"If-Match": _listed(client, "farrier-history")["record_version"],
               "X-Editor-Request-ID": "stale-none-001"}
    # The process stops after the claim, as the write starts, before anything is written.
    with monkeypatch.context() as fault:
        async def stops(*_args, **_kwargs):
            raise RuntimeError("process stopped")
        fault.setattr(onboarding_commands, "cas_fields", stops)
        try:
            stopped = _send(client, "PATCH", "farrier-history", headers).status_code
        except RuntimeError:
            stopped = None
    assert stopped in (None, 500)
    assert db.farrier_history.find_one({"id": "rec-farrier-history"})["data"]["status"] == "scheduled"
    # While it could still be running, it is not run again.
    held = _send(client, "PATCH", "farrier-history", headers)
    assert held.status_code == 409 and held.json()["detail"]["code"] == "record_request_pending"
    _age_claim(db, "stale-none-001")
    # The entry is still the version the write was made from, so nothing was written: it runs now, once.
    again = _send(client, "PATCH", "farrier-history", headers)
    assert again.status_code == 200, again.text
    assert again.json()["data"]["status"] == "complete"
    assert _audits(db, "farrier-history", "PATCH") == 1
    assert db[RECEIPTS].find_one({"request_id": "stale-none-001"})["state"] == "completed"
    saved = db.farrier_history.find_one({"id": "rec-farrier-history"})
    assert _send(client, "PATCH", "farrier-history", headers).status_code == 200
    assert db.farrier_history.find_one({"id": "rec-farrier-history"}) == saved
    assert _audits(db, "farrier-history", "PATCH") == 1


def test_a_claim_left_pending_after_its_write_says_it_may_be_saved_and_shows_the_entry(client, db, monkeypatch):
    from fastapi import HTTPException

    from core import turnout_approvals

    monkeypatch.setenv(ENV, "true")
    headers = {"If-Match": _listed(client, "farrier-history")["record_version"],
               "X-Editor-Request-ID": "stale-done-001"}
    with monkeypatch.context() as fault:
        async def fails(*_args, **_kwargs):
            raise HTTPException(503, "Try again in a moment.")
        fault.setattr(turnout_approvals, "send_owner_notices", fails)
        assert _send(client, "PATCH", "farrier-history", headers).status_code == 503
    written = db.farrier_history.find_one({"id": "rec-farrier-history"})
    _age_claim(db, "stale-done-001")
    aged = db[RECEIPTS].find_one({"request_id": "stale-done-001"})
    unknown = _send(client, "PATCH", "farrier-history", headers)
    assert unknown.status_code == 409, unknown.text
    detail = unknown.json()["detail"]
    assert detail["code"] == "record_request_unconfirmed"
    assert detail["current"]["data"]["status"] == "complete" and detail["current"]["record_version"]
    assert db.farrier_history.find_one({"id": "rec-farrier-history"}) == written
    # Answered from the entry alone: the claim is not taken over, so the same request sent again is answered the same.
    assert db[RECEIPTS].find_one({"request_id": "stale-done-001"}) == aged
    again = _send(client, "PATCH", "farrier-history", headers)
    assert again.status_code == 409 and again.json()["detail"]["code"] == "record_request_unconfirmed", again.text


def test_a_write_whose_conditional_write_matched_nothing_frees_its_request_id(client, db, monkeypatch):
    from core import onboarding_commands

    monkeypatch.setenv(ENV, "true")
    headers = {"If-Match": _listed(client, "farrier-history")["record_version"],
               "X-Editor-Request-ID": "matched-none-001"}
    with monkeypatch.context() as fault:
        async def matched_nothing(*_args, **_kwargs):
            raise onboarding_commands.FieldConflict()
        fault.setattr(onboarding_commands, "cas_fields", matched_nothing)
        assert _send(client, "PATCH", "farrier-history", headers).status_code == 409
    assert db[RECEIPTS].count_documents({}) == 0
    assert _send(client, "PATCH", "farrier-history", headers).status_code == 200
    assert db.farrier_history.find_one({"id": "rec-farrier-history"})["data"]["status"] == "complete"


def test_an_answer_sent_again_for_an_entry_hidden_or_archived_since_shows_nothing(client, db, monkeypatch):
    import httpx

    from core import health_module_fence

    monkeypatch.setenv(ENV, "true")
    url = "/api/feature-modules/farrier-history/records/rec-farrier-history"
    headers = {"If-Match": _listed(client, "farrier-history")["record_version"], "X-Editor-Request-ID": "gone-001"}
    with monkeypatch.context() as fault:
        _lose_the_answer(client, fault)
        with pytest.raises(httpx.ReadError):
            _send(client, "PATCH", "farrier-history", headers)
    latest = _listed(client, "farrier-history")["record_version"]

    class Hides:
        @staticmethod
        def hides(_record):
            return True

    with monkeypatch.context() as fence:
        async def hidden(*_args, **_kwargs):
            return Hides()
        fence.setattr(health_module_fence, "for_store", hidden)
        answer = _send(client, "PATCH", "farrier-history", headers)
        assert answer.status_code == 404 and answer.json() == {"detail": "Current record not found"}
    assert client.delete(url, headers=h(**{"If-Match": latest})).status_code == 200   # archived since
    answer = _send(client, "PATCH", "farrier-history", headers)
    assert answer.status_code == 404 and answer.json() == {"detail": "Current record not found"}


def test_an_answer_already_given_is_still_answered_from_its_receipt_after_the_switch_goes_off(client, db, monkeypatch):
    import httpx

    monkeypatch.setenv(ENV, "true")
    headers = {"If-Match": _listed(client, "farrier-history")["record_version"], "X-Editor-Request-ID": "switch-001"}
    with monkeypatch.context() as fault:
        _lose_the_answer(client, fault)
        with pytest.raises(httpx.ReadError):
            _send(client, "PATCH", "farrier-history", headers)
    saved = db.farrier_history.find_one({"id": "rec-farrier-history"})
    monkeypatch.delenv(ENV)
    again = _send(client, "PATCH", "farrier-history", headers)
    assert again.status_code == 200 and again.json()["data"]["status"] == "complete"
    assert db.farrier_history.find_one({"id": "rec-farrier-history"}) == saved
    assert _audits(db, "farrier-history", "PATCH") == 1
    # With the switch off, a request id with no receipt still writes as before, and claims nothing.
    other = _send(client, "PATCH", "farrier-history", {"X-Editor-Request-ID": "switch-002"})
    assert other.status_code == 200 and _audits(db, "farrier-history", "PATCH") == 2
    assert db[RECEIPTS].count_documents({"request_id": "switch-002"}) == 0


def test_a_fingerprint_takes_any_body_json_accepts():
    from core import care_record_receipts
    # JSON as parsed accepts NaN, so a body the route reads can always be fingerprinted (the route's own answer to it
    # is unchanged by the receipt; this checks only that the fingerprint does not raise).
    assert care_record_receipts.fingerprint("farrier-history", "rec", "v1", {"data": {"notes": float("nan")}})


# The independent review of 3fd891cd.
def _held_after_its_write(client, monkeypatch, request_id, method="PATCH"):
    # The write is made, then the request fails (a 503 from the owner notices), so its claim stays pending.
    from fastapi import HTTPException

    from core import turnout_approvals

    headers = {"If-Match": _listed(client, "farrier-history")["record_version"], "X-Editor-Request-ID": request_id}
    with monkeypatch.context() as fault:
        async def fails(*_args, **_kwargs):
            raise HTTPException(503, "Try again in a moment.")
        fault.setattr(turnout_approvals, "send_owner_notices", fails)
        assert _send(client, method, "farrier-history", headers).status_code == 503
    return headers


def test_with_the_switch_off_a_write_still_pending_is_not_run_again(client, db, monkeypatch):
    monkeypatch.setenv(ENV, "true")
    headers = _held_after_its_write(client, monkeypatch, "off-held-001")
    written = db.farrier_history.find_one({"id": "rec-farrier-history"})
    audits = _audits(db, "farrier-history", "PATCH")
    monkeypatch.delenv(ENV)
    held = _send(client, "PATCH", "farrier-history", headers)
    assert held.status_code == 409 and held.json()["detail"]["code"] == "record_request_pending", held.text
    _age_claim(db, "off-held-001")
    unknown = _send(client, "PATCH", "farrier-history", headers)
    assert unknown.status_code == 409 and unknown.json()["detail"]["code"] == "record_request_unconfirmed", unknown.text
    assert db.farrier_history.find_one({"id": "rec-farrier-history"}) == written
    assert _audits(db, "farrier-history", "PATCH") == audits


def test_a_write_that_may_be_saved_shows_the_entry_only_to_who_may_see_it_now(client, db, monkeypatch):
    from core import health_module_fence, module_reach

    monkeypatch.setenv(ENV, "true")
    headers = _held_after_its_write(client, monkeypatch, "shown-001")
    _age_claim(db, "shown-001")

    class Hides:
        @staticmethod
        def hides(_record):
            return True

    with monkeypatch.context() as fence:
        async def hidden(*_args, **_kwargs):
            return Hides()
        fence.setattr(health_module_fence, "for_store", hidden)
        answer = _send(client, "PATCH", "farrier-history", headers)
        assert answer.status_code == 404 and answer.json() == {"detail": "Current record not found"}
    with monkeypatch.context() as reach:
        async def refused(*_args, **_kwargs):
            raise module_reach.ReachRefused("Permission denied")
        reach.setattr(module_reach, "require_reach", refused)
        answer = _send(client, "PATCH", "farrier-history", headers)
        assert answer.status_code == 403 and answer.json() == {"detail": "Permission denied"}
    assert db[RECEIPTS].find_one({"request_id": "shown-001"})["state"] == "pending"   # kept through both refusals
    shown = _send(client, "PATCH", "farrier-history", headers)   # the control
    assert shown.status_code == 409 and shown.json()["detail"]["code"] == "record_request_unconfirmed", shown.text
    assert shown.json()["detail"]["current"]["data"]["status"] == "complete"


def test_two_requests_taking_over_one_stale_claim_run_it_once():
    import asyncio
    from types import SimpleNamespace

    from fastapi import HTTPException
    from pymongo.errors import DuplicateKeyError

    from core import care_record_receipts as receipts
    from core.editor_commands import identity

    class Receipts:
        # The receipt collection in memory, with the calls run() makes; each call lets the other request run first.
        def __init__(self):
            self.rows = {}

        @staticmethod
        def _matches(row, query):
            return all(row.get(key) == value for key, value in query.items())

        async def find_one(self, query):
            await asyncio.sleep(0)
            return next((dict(row) for row in self.rows.values() if self._matches(row, query)), None)

        async def insert_one(self, doc):
            if doc["_id"] in self.rows:
                raise DuplicateKeyError("taken")
            self.rows[doc["_id"]] = dict(doc)

        async def update_one(self, query, change):
            for row in self.rows.values():
                if self._matches(row, query):
                    row.update(change["$set"])
                    return SimpleNamespace(modified_count=1)
            return SimpleNamespace(modified_count=0)

        async def delete_one(self, query):
            for key, row in list(self.rows.items()):
                if self._matches(row, query):
                    del self.rows[key]
                    return

    user = {"id": "u-race", "barn_id": "b-race"}
    entry = {"id": "rec", "barn_id": "b-race", "data": {"status": "scheduled"}}
    seen = receipts.record_version(entry)
    body = b'{"data": {"status": "complete"}}'
    request_id = "race-001"
    key = identity(user, receipts.ADAPTER, "update", request_id)
    rows = Receipts()
    rows.rows[key["_id"]] = {**key, "module_key": "farrier-history", "record_id": "rec", "if_match": seen,
                             "fingerprint": receipts.fingerprint("farrier-history", "rec", seen,
                                                                 {"data": {"status": "complete"}}),
                             "claim_token": "first", "state": "pending", "claimed_at": "2026-01-01T00:00:00+00:00"}
    writes = []

    def request():
        async def sent():
            return body
        return SimpleNamespace(headers={receipts.HEADER: request_id, "if-match": seen}, body=sent,
                               state=SimpleNamespace())

    async def current():
        await asyncio.sleep(0)
        return dict(entry)

    async def write():
        writes.append(1)
        for _ in range(3):
            await asyncio.sleep(0)
        return {**entry, "data": {"status": "complete"}}

    async def replay(_result):
        return dict(entry)

    async def both():
        return await asyncio.gather(*(receipts.run({receipts.COLLECTION: rows}, user, module_key="farrier-history",
                                                   record_id="rec", action="update", request=request(), write=write,
                                                   replay=replay, current=current) for _ in range(2)),
                                    return_exceptions=True)

    answers = asyncio.run(both())
    assert len(writes) == 1, answers
    refused = [answer for answer in answers if isinstance(answer, HTTPException)]
    assert len(refused) == 1 and refused[0].status_code == 409 and refused[0].detail == receipts.PENDING, answers
    assert rows.rows[key["_id"]]["state"] == "completed"


# The independent review of ee6a3596.
def _stopped_before_its_write(client, monkeypatch, request_id):
    # The process stops after the claim, as the write starts, before anything is written; the claim is then aged.
    from core import onboarding_commands

    headers = {"If-Match": _listed(client, "farrier-history")["record_version"], "X-Editor-Request-ID": request_id}
    with monkeypatch.context() as fault:
        async def stops(*_args, **_kwargs):
            raise RuntimeError("process stopped")
        fault.setattr(onboarding_commands, "cas_fields", stops)
        try:
            _send(client, "PATCH", "farrier-history", headers)
        except RuntimeError:
            pass
    return headers


def test_with_the_switch_off_a_claim_left_pending_with_nothing_written_is_taken_over_and_saved_once(client, db,
                                                                                                   monkeypatch):
    monkeypatch.setenv(ENV, "true")
    headers = _stopped_before_its_write(client, monkeypatch, "off-none-001")
    assert db.farrier_history.find_one({"id": "rec-farrier-history"})["data"]["status"] == "scheduled"
    _age_claim(db, "off-none-001")
    monkeypatch.delenv(ENV)
    again = _send(client, "PATCH", "farrier-history", headers)
    assert again.status_code == 200, again.text
    assert again.json()["data"]["status"] == "complete"
    assert _audits(db, "farrier-history", "PATCH") == 1
    assert db[RECEIPTS].find_one({"request_id": "off-none-001"})["state"] == "completed"
    saved = db.farrier_history.find_one({"id": "rec-farrier-history"})
    assert _send(client, "PATCH", "farrier-history", headers).status_code == 200
    assert db.farrier_history.find_one({"id": "rec-farrier-history"}) == saved
    assert _audits(db, "farrier-history", "PATCH") == 1


@pytest.mark.parametrize("switch", ["on", "off"])
def test_a_taken_over_write_whose_entry_changed_before_it_ran_is_not_confirmed_and_stays_claimed(client, db,
                                                                                               monkeypatch, switch):
    from core import module_reach

    monkeypatch.setenv(ENV, "true")
    headers = _stopped_before_its_write(client, monkeypatch, "moved-001")
    _age_claim(db, "moved-001")
    if switch == "off":
        monkeypatch.delenv(ENV)
    reach = module_reach.require_reach
    moved = []

    async def then_someone_saves(*args, **kwargs):
        # The takeover reads the entry at the version the claim was made from; someone else saves just after.
        answer = await reach(*args, **kwargs)
        if not moved:
            moved.append(1)
            db.farrier_history.update_one({"id": "rec-farrier-history"},
                                          {"$set": {"data.notes": "Someone else",
                                                    "updated_at": "2026-12-15T09:00:00+00:00"}})
        return answer

    monkeypatch.setattr(module_reach, "require_reach", then_someone_saves)
    token = db[RECEIPTS].find_one({"request_id": "moved-001"})["claim_token"]
    answer = _send(client, "PATCH", "farrier-history", headers)
    assert moved, "the takeover read the entry"
    theirs = db.farrier_history.find_one({"id": "rec-farrier-history"})
    assert answer.status_code == 409, answer.text
    assert answer.json()["detail"]["code"] == "record_request_unconfirmed"
    assert theirs["data"]["status"] == "scheduled" and theirs["data"]["notes"] == "Someone else"
    assert _audits(db, "farrier-history", "PATCH") == 0
    claim = db[RECEIPTS].find_one({"request_id": "moved-001"})
    assert claim["state"] == "pending"
    assert claim["claim_token"] != token, "the claim was taken over before the write was refused"


# The independent review of fd3de333.
@pytest.mark.parametrize("switch", ["on", "off"])
def test_a_taken_over_write_whose_entry_changed_as_it_wrote_is_not_confirmed_and_stays_claimed(client, db,
                                                                                             monkeypatch, switch):
    from core import onboarding_commands

    monkeypatch.setenv(ENV, "true")
    headers = _stopped_before_its_write(client, monkeypatch, "raced-001")
    _age_claim(db, "raced-001")
    token = db[RECEIPTS].find_one({"request_id": "raced-001"})["claim_token"]
    if switch == "off":
        monkeypatch.delenv(ENV)
    cas_fields = onboarding_commands.cas_fields
    raced = []

    async def someone_saves_first(*args, **kwargs):
        # Someone else's save lands after the route read the entry, just before this write: a real conflict.
        if not raced:
            raced.append(1)
            db.farrier_history.update_one({"id": "rec-farrier-history"},
                                          {"$set": {"data.notes": "Someone else",
                                                    "updated_at": "2026-12-15T09:00:00+00:00"}})
        return await cas_fields(*args, **kwargs)

    monkeypatch.setattr(onboarding_commands, "cas_fields", someone_saves_first)
    answer = _send(client, "PATCH", "farrier-history", headers)
    assert raced, "the takeover reached its write"
    theirs = db.farrier_history.find_one({"id": "rec-farrier-history"})
    assert answer.status_code == 409, answer.text
    assert answer.json()["detail"]["code"] == "record_request_unconfirmed"
    assert answer.json()["detail"]["current"]["data"]["notes"] == "Someone else"
    assert theirs["data"]["status"] == "scheduled" and theirs["data"]["notes"] == "Someone else"
    assert _audits(db, "farrier-history", "PATCH") == 0
    claim = db[RECEIPTS].find_one({"request_id": "raced-001"})
    assert claim["state"] == "pending" and claim["claim_token"] != token


@pytest.mark.parametrize("switch", ["on", "off"])
def test_a_taken_over_write_refused_before_it_wrote_with_its_entry_unchanged_gets_that_refusal(client, db,
                                                                                              monkeypatch, switch):
    from fastapi import HTTPException
    from core import turnout_plans

    monkeypatch.setenv(ENV, "true")
    headers = _stopped_before_its_write(client, monkeypatch, "held-002")
    _age_claim(db, "held-002")
    token = db[RECEIPTS].find_one({"request_id": "held-002"})["claim_token"]
    before = db.farrier_history.find_one({"id": "rec-farrier-history"})
    if switch == "off":
        monkeypatch.delenv(ENV)
    refusal = {"code": "refused_before_writing", "message": "This change needs a review first. Nothing was saved."}

    async def refuses(*_args, **_kwargs):
        # A refusal the route makes before it writes (as an urgent instruction's hold on a dose does).
        raise HTTPException(409, refusal)

    monkeypatch.setattr(turnout_plans, "check", refuses)
    answer = _send(client, "PATCH", "farrier-history", headers)
    assert answer.status_code == 409, answer.text
    assert answer.json()["detail"] == refusal  # the reason, not "may have been saved" beside an unchanged entry
    assert db.farrier_history.find_one({"id": "rec-farrier-history"}) == before
    assert _audits(db, "farrier-history", "PATCH") == 0
    claim = db[RECEIPTS].find_one({"request_id": "held-002"})
    assert claim["state"] == "pending" and claim["claim_token"] != token
