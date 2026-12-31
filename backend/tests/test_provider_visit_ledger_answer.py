"""FF-10-R010 (G-064): a provider's visit result is saved even when its care-ledger entry isn't written
(core/provider_service_closure.sync_ledger), and the results answer now says so: ``care_ledger`` is "failed" where
sending the same result again can write it (the write failed, or Care's entry was busy), "refused" where it can't
(Care refused it, for one because the horse has left the visit's barn), and is left out when nothing went wrong.
Sending the same operation again writes the entry once, and a further send writes nothing twice.
Real application, normal JWT, test DB, as test_provider_visit_ledger.py."""
import pytest
from fastapi import HTTPException

from core import provider_service_closure as closure
from test_provider_visit_ledger import OTHER, ledger, on, plan, result, seed  # noqa: F401  (on: a fixture)


# ---- the answer's word, from what sync_ledger returned (no database) -------------------------------------------------

@pytest.mark.parametrize("synced, word", [
    (None, None),                                                                     # switch off, nothing to write
    ({"ledger": "recorded", "replayed": False}, None),
    ({"ledger": "recorded", "replayed": True}, None),
    ({"ledger": "retracted"}, None),
    ({"ledger": "failed"}, "failed"),
    ({"ledger": "refused", "status": 409, "code": "provider_visit_entry_busy"}, "failed"),   # busy: a resend helps
    ({"ledger": "refused", "status": 409, "code": "something_else"}, "refused"),
    ({"ledger": "refused", "status": 404}, "refused"),
    ({"ledger": "refused", "status": 422, "code": None}, "refused"),
    ({"ledger": "unknown"}, None),
    ("failed", None),
])
def test_the_answers_word_says_whether_sending_again_can_help(synced, word):
    assert closure.ledger_outcome(synced) == word


# ---- the results route -----------------------------------------------------------------------------------------------

def _flaky(monkeypatch, fail):
    """Care's writer fails the first time with ``fail`` (an exception), then writes as usual."""
    from core import care_provider_visits as care
    real, calls = care.record_completed_visit, {"n": 0}

    async def once(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            raise fail
        return await real(*a, **k)
    monkeypatch.setattr(care, "record_completed_visit", once)
    return calls


def _results(db, visit_id):
    return db.provider_visits.find_one({"id": visit_id})["results"]


@pytest.mark.parametrize("fail", [RuntimeError("database unreachable"),
                                  HTTPException(409, {"code": "provider_visit_entry_busy", "message": "busy"})],
                         ids=["failed", "busy"])
def test_a_result_saved_without_its_ledger_entry_says_so_and_the_same_send_heals_it_once(
        client, isolated_app_database, on, monkeypatch, fail):   # noqa: F811
    db = seed(isolated_app_database)
    _flaky(monkeypatch, fail)
    visit = plan(client)
    first = result(client, visit, operation_id="vl-op-ans-01")
    assert first["results"][0]["outcome"] == "completed" and first["care_ledger"] == "failed"
    assert ledger(client) == []
    again = result(client, visit, operation_id="vl-op-ans-01")          # Try Again: the identical request
    assert "care_ledger" not in again
    assert len(ledger(client)) == 1
    third = result(client, visit, operation_id="vl-op-ans-01")          # pressed again after it worked
    assert "care_ledger" not in third
    assert len(ledger(client)) == 1 and db.horse_provider_visit_entries.count_documents({}) == 1
    assert len(_results(db, visit["id"])) == 1


def test_a_result_care_refused_says_so(client, isolated_app_database, on):   # noqa: F811
    db = seed(isolated_app_database)
    visit = plan(client)
    db.provider_visits.update_one({"id": visit["id"]}, {"$set": {"barn_id": OTHER}})   # the horse has moved since
    out = result(client, visit, operation_id="vl-op-ans-02")
    assert out["results"][0]["outcome"] == "completed" and out["care_ledger"] == "refused"
    assert result(client, visit, operation_id="vl-op-ans-02")["care_ledger"] == "refused"   # a resend can't help


def test_nothing_went_wrong_leaves_the_word_out(client, isolated_app_database, on):   # noqa: F811
    seed(isolated_app_database)
    v1 = result(client, plan(client), operation_id="vl-op-ans-03")
    assert "care_ledger" not in v1 and len(ledger(client)) == 1                                      # written
    v2 = result(client, v1, outcome="partial", remaining_work="Rabies still due", corrects_version=1)
    assert "care_ledger" not in v2 and ledger(client) == []                                          # taken out
    assert "care_ledger" not in result(client, v2, outcome="deferred", remaining_work="Rabies next week",
                                       corrects_version=2)                                           # nothing to do


def test_with_the_switch_off_the_word_is_left_out(client, isolated_app_database, monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "provider_visits")
    seed(isolated_app_database)
    assert "care_ledger" not in result(client, plan(client), operation_id="vl-op-ans-05")
