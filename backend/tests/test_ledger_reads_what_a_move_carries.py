"""FD-2026-10-05-49: after a move the old barn keeps its rows and the new barn holds copies of what travels
(horse_moves.CARRIED_FIELDS). The horse ledger and the owner summary read what the horse's current barn holds, never the old
barn's originals, whose untravelled fields (a vet bill's cost) stay with that barn. Seeded as a move leaves them."""
from __future__ import annotations

import asyncio
import os

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

from core import horse_ledger_grants as hlg
from test_c103_minor_owner_writes import BARN, _headers, _seed

OLD = "barn_c103_b"


def _moved(db):
    db.horses.update_one({"id": "h_adult"}, {"$set": {"moved_from_barn_id": OLD}})
    db.vet_records.insert_many([
        {"id": "vet_old", "barn_id": OLD, "horse_id": "h_adult", "type": "exam", "title": "Spring vaccines", "date": "2026-04-01",
         "cost": 420, "linked_task_id": "task_old"},
        {"id": "vet_copy", "barn_id": BARN, "horse_id": "h_adult", "type": "exam", "title": "Spring vaccines", "date": "2026-04-01",
         "carried_origin_id": "vet_old", "carried_from_move_id": "mv_1"}])
    db.medications.insert_many([
        {"id": "med_old", "barn_id": OLD, "horse_id": "h_adult", "name": "Bute", "dosage": "1 g", "frequency": "daily",
         "pharmacy_account": "old-barn-account"},
        {"id": "med_copy", "barn_id": BARN, "horse_id": "h_adult", "name": "Bute", "dosage": "1 g", "frequency": "daily",
         "carried_origin_id": "med_old"}])
    db.horse_provider_assignments.insert_one({"id": "pa_old", "barn_id": OLD, "horse_id": "h_adult", "category": "vet",
                                               "provider_id": "old_vet"})


def test_the_new_barns_ledger_reads_what_the_move_carried(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    _moved(db)
    page = client.get("/api/horse-ledger/h_adult", headers=_headers("manager", "barn_manager"))
    assert page.status_code == 200, page.text
    body = page.json()
    assert [r["id"] for r in body["health"]["vet_records_recent"]] == ["vet_copy"]
    assert [r["id"] for r in body["health"]["medications"]] == ["med_copy"]
    assert "old-barn-account" not in page.text and "task_old" not in page.text and '"cost"' not in page.text
    assert "old_vet" not in page.text


def test_the_owner_summary_reads_the_same(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    _moved(db)
    page = client.get("/api/horse-ledger/h_adult/owner-summary", headers=_headers("adult"))
    assert page.status_code == 200, page.text
    assert [r["id"] for r in page.json()["visible_sections"]["health"]["vet_records_recent"]] == ["vet_copy"]
    assert "old-barn-account" not in page.text and "task_old" not in page.text


def test_a_sale_to_another_barn_carries_what_a_move_carries(client, isolated_app_database):
    """The accept path with staged_transfers off: the new barn gets the cleaned copies, the old barn keeps its originals,
    and the new owner's summary reads the copies."""
    db = isolated_app_database
    _seed(db, client)
    db.users.update_one({"id": "buyer"}, {"$set": {"barn_id": OLD}})
    db.vet_records.insert_one({"id": "vet_here", "barn_id": BARN, "horse_id": "h_adult", "type": "exam", "title": "Spring vaccines",
                               "date": "2026-04-01", "cost": 420})
    db.injuries.insert_one({"id": "inj_here", "barn_id": BARN, "horse_id": "h_adult", "title": "Heel cut", "status": "active",
                            "treatment_cost": 90})
    sale = client.post("/api/horse-transfers", headers=_headers("adult"),
                       json={"horse_id": "h_adult", "new_owner_user_id": "buyer", "destination_barn_id": OLD})
    assert sale.status_code in (200, 201), sale.text
    assert client.post(f"/api/horse-transfers/{sale.json()['id']}/barn-approve", headers=_headers("manager", "barn_manager"),
                       json={"reason": "Sold"}).status_code == 200
    accepted = client.post(f"/api/horse-transfers/{sale.json()['id']}/accept", headers=_headers("buyer"), json={"request_id": "sale-0001"})
    assert accepted.status_code == 200, accepted.text
    copy = db.vet_records.find_one({"horse_id": "h_adult", "barn_id": OLD})
    assert copy and copy["title"] == "Spring vaccines" and "cost" not in copy and copy["carried_origin_id"] == "vet_here"
    assert db.vet_records.find_one({"id": "vet_here"})["barn_id"] == BARN   # the original stays
    assert "treatment_cost" not in db.injuries.find_one({"horse_id": "h_adult", "barn_id": OLD})
    page = client.get("/api/horse-ledger/h_adult/owner-summary", headers=_headers("buyer"))
    assert page.status_code == 200, page.text
    assert [r["title"] for r in page.json()["visible_sections"]["health"]["vet_records_recent"]] == ["Spring vaccines"]
    assert '"cost"' not in page.text


def _sell_across(client, db):
    db.users.update_one({"id": "buyer"}, {"$set": {"barn_id": OLD}})
    db.vet_records.insert_one({"id": "vet_here", "barn_id": BARN, "horse_id": "h_adult", "type": "exam", "title": "Spring vaccines",
                               "date": "2026-04-01", "cost": 420})
    sale = client.post("/api/horse-transfers", headers=_headers("adult"),
                       json={"horse_id": "h_adult", "new_owner_user_id": "buyer", "destination_barn_id": OLD})
    assert sale.status_code in (200, 201), sale.text
    assert client.post(f"/api/horse-transfers/{sale.json()['id']}/barn-approve", headers=_headers("manager", "barn_manager"),
                       json={"reason": "Sold"}).status_code == 200
    return sale.json()["id"]


def _motor(db, work):
    async def run():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await work(mongo[db.name])
        finally:
            mongo.close()
    return asyncio.run(run())


def _accept_with_a_failing_copy(client, db, monkeypatch, request_id):
    from core import horse_moves
    tid = _sell_across(client, db)
    real = horse_moves.carry_health_history

    async def cut_short(*args, **kwargs):
        raise RuntimeError("lost the database mid-copy")
    monkeypatch.setattr(horse_moves, "carry_health_history", cut_short)
    accepted = client.post(f"/api/horse-transfers/{tid}/accept", headers=_headers("buyer"), json={"request_id": request_id})
    monkeypatch.setattr(horse_moves, "carry_health_history", real)
    return tid, accepted


def _settled(db, tid):  # the sweep leaves a just-accepted transfer a moment
    db.horse_transfer_requests.update_one({"id": tid}, {"$set": {"accepted_at": "2026-01-01T00:00:00+00:00"}})


def test_a_failed_copy_leaves_the_acceptance_whole_and_the_sweep_finishes_it(client, isolated_app_database, monkeypatch):
    from core import horse_moves
    db = isolated_app_database
    _seed(db, client)
    tid, accepted = _accept_with_a_failing_copy(client, db, monkeypatch, "sale-0002")
    assert accepted.status_code == 200, accepted.text            # the acceptance is committed; the copy is owed
    row = db.horse_transfer_requests.find_one({"id": tid})
    assert row["status"] == "accepted" and row["arrival"] == "due"
    assert db.audit_log.find_one({"action": "horse_transfer.accepted", "resource_id": tid})
    assert not db.vet_records.find_one({"horse_id": "h_adult", "barn_id": OLD})
    assert _motor(db, horse_moves.sweep_sale_arrivals)["arrived"] == 0   # just accepted: left a moment
    _settled(db, tid)
    assert _motor(db, horse_moves.sweep_sale_arrivals) == {"arrived": 1, "closed": 0, "stalled": 0, "failed": 0}
    copies = list(db.vet_records.find({"horse_id": "h_adult", "barn_id": OLD}))
    assert len(copies) == 1 and copies[0]["carried_from_transfer_id"] == tid and "cost" not in copies[0]
    assert db.horse_transfer_requests.find_one({"id": tid})["arrival"] == "done"
    db.vet_records.insert_one({"id": "vet_after", "barn_id": BARN, "horse_id": "h_adult", "title": "Old barn's late entry",
                               "date": "2026-11-02"})
    assert _motor(db, horse_moves.sweep_sale_arrivals)["arrived"] == 0
    client.post(f"/api/horse-transfers/{tid}/accept", headers=_headers("buyer"), json={"request_id": "sale-0002"})
    assert db.vet_records.count_documents({"horse_id": "h_adult", "barn_id": OLD}) == 1   # never twice, nor rescanned


def test_the_new_owners_retry_also_finishes_a_copy_a_failure_cut_short(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db, client)
    tid, accepted = _accept_with_a_failing_copy(client, db, monkeypatch, "sale-0005")
    assert accepted.status_code == 200, accepted.text
    client.post(f"/api/horse-transfers/{tid}/accept", headers=_headers("buyer"), json={"request_id": "sale-0005"})
    assert db.vet_records.count_documents({"horse_id": "h_adult", "barn_id": OLD, "carried_from_transfer_id": tid}) == 1
    assert db.horse_transfer_requests.find_one({"id": tid})["arrival"] == "done"


def test_a_horse_moved_on_before_the_sweep_still_gets_its_history_where_it_is_now(client, isolated_app_database, monkeypatch):
    from core import horse_moves
    db = isolated_app_database
    _seed(db, client)
    tid, _ = _accept_with_a_failing_copy(client, db, monkeypatch, "sale-0006")
    _settled(db, tid)
    db.horse_equipment.insert_one({"id": "eq_sold", "barn_id": BARN, "horse_id": "h_adult", "status": "active", "label": "Rug"})
    db.horses.update_one({"id": "h_adult"}, {"$set": {"barn_id": "barn_elsewhere"}})
    assert _motor(db, horse_moves.sweep_sale_arrivals) == {"arrived": 1, "closed": 0, "stalled": 0, "failed": 0}
    copy = db.vet_records.find_one({"horse_id": "h_adult", "barn_id": "barn_elsewhere"})
    assert copy and copy["carried_from_transfer_id"] == tid and "cost" not in copy
    assert db.horse_equipment.find_one({"id": "eq_sold"})["barn_id"] == "barn_elsewhere"   # not stranded
    assert not db.vet_records.find_one({"horse_id": "h_adult", "barn_id": OLD})


def test_a_horse_back_where_it_was_sold_from_needs_nothing(client, isolated_app_database, monkeypatch):
    from core import horse_moves
    db = isolated_app_database
    _seed(db, client)
    tid, _ = _accept_with_a_failing_copy(client, db, monkeypatch, "sale-0009")
    _settled(db, tid)
    db.horses.update_one({"id": "h_adult"}, {"$set": {"barn_id": BARN}})
    assert _motor(db, horse_moves.sweep_sale_arrivals) == {"arrived": 0, "closed": 1, "stalled": 0, "failed": 0}
    assert db.horse_transfer_requests.find_one({"id": tid})["arrival"] == "closed"
    assert db.vet_records.count_documents({"horse_id": "h_adult"}) == 1


def test_an_acceptance_that_never_rewrote_its_horse_is_held_not_closed(client, isolated_app_database, monkeypatch):
    from core import horse_moves
    db = isolated_app_database
    _seed(db, client)
    tid, _ = _accept_with_a_failing_copy(client, db, monkeypatch, "sale-0010")
    _settled(db, tid)
    db.horses.update_one({"id": "h_adult"}, {"$set": {"ownership_transfer_last_id": "an_earlier_transfer",
                                                      "ownership_transfer_last_at": "2025-06-01T00:00:00+00:00"}})
    assert _motor(db, horse_moves.sweep_sale_arrivals) == {"arrived": 0, "closed": 0, "stalled": 1, "failed": 0}
    assert db.horse_transfer_requests.find_one({"id": tid})["arrival"] == "stalled"
    assert _motor(db, horse_moves.sweep_sale_arrivals)["stalled"] == 0          # held once, not rescanned


def test_a_horse_sold_on_again_still_gets_the_first_sales_history(client, isolated_app_database, monkeypatch):
    from core import horse_moves
    db = isolated_app_database
    _seed(db, client)
    tid, _ = _accept_with_a_failing_copy(client, db, monkeypatch, "sale-0011")
    _settled(db, tid)
    db.horse_transfer_requests.insert_one({"id": "t_later", "horse_id": "h_adult", "status": "accepted",
                                           "accepted_at": "2026-06-01T00:00:00+00:00", "arrival": "none"})
    db.horses.update_one({"id": "h_adult"}, {"$set": {"ownership_transfer_last_id": "t_later", "barn_id": "barn_third",
                                                      "ownership_transfer_last_at": "2026-06-01T00:00:00+00:00"}})
    assert _motor(db, horse_moves.sweep_sale_arrivals)["arrived"] == 1
    assert db.vet_records.find_one({"horse_id": "h_adult", "barn_id": "barn_third", "carried_from_transfer_id": tid})


def test_a_management_transfer_after_the_sale_isnt_a_stalled_acceptance(client, isolated_app_database, monkeypatch):
    """routes/horses.py's management transfer stamps the horse with an id from another collection, at a later time."""
    from core import horse_moves
    db = isolated_app_database
    _seed(db, client)
    tid, _ = _accept_with_a_failing_copy(client, db, monkeypatch, "sale-0012")
    _settled(db, tid)
    db.horses.update_one({"id": "h_adult"}, {"$set": {"ownership_transfer_last_id": "htr_management",
                                                      "ownership_transfer_last_at": "2026-06-01T00:00:00+00:00"}})
    assert _motor(db, horse_moves.sweep_sale_arrivals) == {"arrived": 1, "closed": 0, "stalled": 0, "failed": 0}
    assert db.vet_records.find_one({"horse_id": "h_adult", "barn_id": OLD, "carried_from_transfer_id": tid})


def test_a_claim_is_stamped_when_it_is_taken_not_with_the_callers_time(client, isolated_app_database, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from core import horse_moves
    db = isolated_app_database
    _seed(db, client)
    tid, _ = _accept_with_a_failing_copy(client, db, monkeypatch, "sale-0013")
    seen = {}
    real = horse_moves.carry_health_history

    async def look(m, *args, **kwargs):
        seen["claimed_at"] = (await m.horse_transfer_requests.find_one({"id": tid}))["arrival_claimed_at"]
        return await real(m, *args, **kwargs)
    monkeypatch.setattr(horse_moves, "carry_health_history", look)
    an_hour_ago = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    assert _motor(db, lambda m: horse_moves.arrive_after_sale(m, tid, "h_adult", BARN, OLD, an_hour_ago)) is True
    assert seen["claimed_at"] > an_hour_ago   # a long sweep's later claims never start out stale


def test_the_arrival_runs_after_the_audit_row_and_the_hold():
    import pathlib
    source = (pathlib.Path(__file__).resolve().parents[1] / "routes" / "horse_transfers.py").read_text()
    start = source.index('arrived_from = here if transfer.get("destination_barn_id")')
    body = source[start:source.index("    async def _notify_accepted(", start)]
    # The audit row is in _acceptance_effects since #1560 (a retry finishes it); it still runs before the hold and arrival.
    assert body.index("await _acceptance_effects(") < body.index("hold_prior_owner_grants(") < body.index("await _arrive(")
    helper = source[source.index("    async def _acceptance_effects("):source.index("    async def _finish_acceptance_effects(")]
    assert 'action="horse_transfer.accepted"' in helper
    # A retry finishes them in the same order: the steps, then the hold, then the arrival.
    retry = source[source.index("await _finish_acceptance_effects(transfer, user)"):]
    assert retry.index("await _finish_acceptance_effects(") < retry.index("await _finish_grant_hold(") < retry.index("await _finish_arrival(")


def test_a_stale_claim_is_taken_over(client, isolated_app_database, monkeypatch):
    from core import horse_moves
    db = isolated_app_database
    _seed(db, client)
    tid, _ = _accept_with_a_failing_copy(client, db, monkeypatch, "sale-0007")
    _settled(db, tid)
    db.horse_transfer_requests.update_one({"id": tid}, {"$set": {"arrival": "carrying", "arrival_claimed_at": "2026-01-01T00:00:00+00:00"}})
    assert _motor(db, horse_moves.sweep_sale_arrivals)["arrived"] == 1
    assert db.vet_records.count_documents({"horse_id": "h_adult", "barn_id": OLD}) == 1


def test_a_pass_already_carrying_isnt_doubled_by_an_overlapping_retry(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    tid = _sell_across(client, db)
    assert client.post(f"/api/horse-transfers/{tid}/accept", headers=_headers("buyer"), json={"request_id": "sale-0004"}).status_code == 200
    db.vet_records.delete_many({"horse_id": "h_adult", "barn_id": OLD})
    from datetime import datetime, timezone
    db.horse_transfer_requests.update_one({"id": tid}, {"$set": {"arrival": "carrying", "arrival_claimed_at": datetime.now(timezone.utc).isoformat()}})
    client.post(f"/api/horse-transfers/{tid}/accept", headers=_headers("buyer"), json={"request_id": "sale-0004"})
    assert not db.vet_records.find_one({"horse_id": "h_adult", "barn_id": OLD})   # the live pass owns it
    from core import horse_moves
    _settled(db, tid)
    assert _motor(db, horse_moves.sweep_sale_arrivals)["arrived"] == 0          # nor does the sweep take a live claim
    assert not db.vet_records.find_one({"horse_id": "h_adult", "barn_id": OLD})


def test_a_share_after_a_sale_shows_each_record_once_without_what_stayed_behind(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    tid = _sell_across(client, db)
    assert client.post(f"/api/horse-transfers/{tid}/accept", headers=_headers("buyer"), json={"request_id": "sale-0003"}).status_code == 200
    horse = db.horses.find_one({"id": "h_adult"}, {"_id": 0})

    async def view():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await hlg.compose_granted_view(mongo[db.name], horse, {"id": "g1", "category": "provider", "redactions": []})
        finally:
            mongo.close()
    shared = asyncio.run(view())
    assert [r["title"] for r in shared["health"]["vet_records"]] == ["Spring vaccines"]
    assert "cost" not in shared["health"]["vet_records"][0]



def test_a_share_after_a_move_reads_only_what_the_new_barn_holds(client, isolated_app_database):
    """The share matches the owner's own ledger: the old barn's checks, open alerts, equipment and provider
    assignments are its working notes and stay with it."""
    db = isolated_app_database
    _seed(db, client)
    _moved(db)
    db.horse_daily_check_logs.insert_one({"id": "dc_old", "barn_id": OLD, "horse_id": "h_adult", "checked_at": "2026-10-01T08:00:00Z"})
    db.horse_ledger_alerts.insert_one({"id": "al_old", "barn_id": OLD, "horse_id": "h_adult", "status": "open"})
    db.horse_equipment.insert_one({"id": "eq_old", "barn_id": OLD, "horse_id": "h_adult", "status": "active", "label": "Old barn's rug"})
    db.injuries.insert_many([{"id": "inj_old", "barn_id": OLD, "horse_id": "h_adult", "title": "Heel cut", "treatment_cost": 90},
                             {"id": "inj_copy", "barn_id": BARN, "horse_id": "h_adult", "title": "Heel cut", "carried_origin_id": "inj_old"}])
    db.wellness.insert_one({"id": "w_old", "barn_id": OLD, "horse_id": "h_adult", "created_at": "2026-10-01T08:00:00Z"})
    horse = db.horses.find_one({"id": "h_adult"}, {"_id": 0})
    shared = _motor(db, lambda m: hlg.compose_granted_view(m, horse, {"id": "g2", "category": "provider", "redactions": []}))
    assert [r["id"] for r in shared["health"]["medications"]] == ["med_copy"]
    assert [r["id"] for r in shared["health"]["vet_records"]] == ["vet_copy"]
    assert [r["id"] for r in shared["health"]["injuries"]] == ["inj_copy"]
    assert shared["health"]["wellness"] == []
    for section in ("daily_checks", "alerts", "equipment", "service_providers"):
        assert shared[section] == [], section


def test_equinesync_support_still_reads_every_barns_rows(client, isolated_app_database):
    """Support's horse view (platform_assist) is the whole ledger: it reads what each barn holds, the old barn's
    originals included, as it did before the current-barn scoping. Only that caller asks for every barn."""
    from core import platform_assist
    db = isolated_app_database
    _seed(db, client)
    _moved(db)
    view = _motor(db, lambda m: platform_assist.horse_view(m, "h_adult"))
    assert {r["id"] for r in view["ledger"]["health"]["vet_records"]} == {"vet_old", "vet_copy"}
    assert {r["id"] for r in view["ledger"]["health"]["medications"]} == {"med_old", "med_copy"}
    assert [r["id"] for r in view["ledger"]["service_providers"]] == ["pa_old"]
    horse = db.horses.find_one({"id": "h_adult"}, {"_id": 0})
    shared = _motor(db, lambda m: hlg.compose_granted_view(m, horse, {"id": "g3", "category": "provider", "redactions": []}))
    assert [r["id"] for r in shared["health"]["vet_records"]] == ["vet_copy"]


def test_the_ai_week_reads_what_the_new_barn_holds(client, isolated_app_database):
    from core import ai_horse_week
    db = isolated_app_database
    _seed(db, client)
    _moved(db)
    reader = db.users.find_one({"id": "adult"}, {"_id": 0})
    found = _motor(db, lambda m: ai_horse_week.sources(m, reader, "h_adult"))
    ids = {row["id"] for row in found["sources"]}
    assert "medication:med_copy" in ids and "medication:med_old" not in ids


# --- sales accepted before #1219 (HLC_LEGACY_SALE_CARRY) -----------------------------------------------------------

def _old_sale(db, tid, *, horse_barn="barn_dest", last=None, source="barn_src", destination="barn_dest", **extra):
    db.horses.insert_one({"id": f"h_{tid}", "name": tid, "barn_id": horse_barn, "ownership_transfer_last_id": last or tid})
    db.horse_transfer_requests.insert_one({"id": tid, "horse_id": f"h_{tid}", "status": "accepted", "source_barn_id": source,
                                           "destination_barn_id": destination, "accepted_at": "2026-10-01T00:00:00+00:00", **extra})
    db.vet_records.insert_one({"id": f"vet_{tid}", "barn_id": source, "horse_id": f"h_{tid}", "title": "Spring vaccines",
                               "date": "2026-04-01", "cost": 420})


def test_the_legacy_marker_marks_only_old_cross_barn_sales_still_where_they_were_sold(client, isolated_app_database):
    from core import horse_moves
    db = isolated_app_database
    _old_sale(db, "t_old")                                                  # qualifies
    _old_sale(db, "t_moved_on", horse_barn="barn_later")                     # the horse has moved on since
    _old_sale(db, "t_resold", last="t_later", horse_barn="barn_far")       # sold on again, to another barn
    _old_sale(db, "t_mgmt", last="htr_management")                          # an owner change since, still at the barn
    db.horses.update_one({"id": "h_t_mgmt"}, {"$set": {"ownership_transfer_last_at": "2026-10-20T00:00:00+00:00"}})
    _old_sale(db, "t_unstamped", last="an_earlier_transfer")                # never rewritten: no later owner change
    _old_sale(db, "t_earlier_change", last="an_earlier_transfer")           # an owner change stamped before the sale
    db.horses.update_one({"id": "h_t_earlier_change"}, {"$set": {"ownership_transfer_last_at": "2026-09-01T00:00:00+00:00"}})
    _old_sale(db, "t_same", source="barn_dest", destination="barn_dest")     # no barn change
    _old_sale(db, "t_arrived", arrival="done", arrived_from_barn_id="barn_src")  # already arrived
    _old_sale(db, "t_none", arrival="none")                                 # accepted after #1219 within one barn
    _old_sale(db, "t_pending", status="pending_acceptance")                 # not accepted
    _old_sale(db, "t_staged", continuity={"stages": {}})                     # staged: its move carries
    _old_sale(db, "t_no_dest", destination=None, horse_barn=None)            # no destination recorded
    _old_sale(db, "t_move_mid", created_at="2026-09-01T00:00:00+00:00")       # moved barns while the sale was open
    db.horse_move_requests.insert_one({"id": "mv_mid", "horse_id": "h_t_move_mid", "kind": "facility", "status": "completed",
                                       "completed_at": "2026-09-15T00:00:00+00:00"})
    off = _motor(db, lambda m: horse_moves.mark_legacy_sale_arrivals(m, mark=False))
    assert off == {"eligible": 2, "marked": [], "moved_during_sale": ["t_move_mid"]}
    assert "arrival" not in db.horse_transfer_requests.find_one({"id": "t_old"})   # off changes nothing
    on = _motor(db, lambda m: horse_moves.mark_legacy_sale_arrivals(m, mark=True))
    assert on["eligible"] == 2 and sorted(on["marked"]) == ["t_mgmt", "t_old"] and on["moved_during_sale"] == ["t_move_mid"]
    row = db.horse_transfer_requests.find_one({"id": "t_old"})
    assert row["arrival"] == "due" and row["arrived_from_barn_id"] == "barn_src" and row["legacy_carry_marked_at"]
    for tid in ("t_moved_on", "t_resold", "t_unstamped", "t_earlier_change", "t_same", "t_pending", "t_staged", "t_no_dest", "t_move_mid"):
        assert "arrival" not in db.horse_transfer_requests.find_one({"id": tid}), tid
    assert db.horse_transfer_requests.find_one({"id": "t_arrived"})["arrival"] == "done"
    assert db.horse_transfer_requests.find_one({"id": "t_none"})["arrival"] == "none"
    again = _motor(db, lambda m: horse_moves.mark_legacy_sale_arrivals(m, mark=True))
    assert again["eligible"] == 0 and again["marked"] == []                  # a second run marks nothing


def test_a_marked_old_sale_is_carried_once_by_the_sweep(client, isolated_app_database):
    from core import horse_moves
    db = isolated_app_database
    _old_sale(db, "t_old")
    _motor(db, lambda m: horse_moves.mark_legacy_sale_arrivals(m, mark=True))
    assert _motor(db, horse_moves.sweep_sale_arrivals) == {"arrived": 1, "closed": 0, "stalled": 0, "failed": 0}
    copies = list(db.vet_records.find({"horse_id": "h_t_old", "barn_id": "barn_dest"}))
    assert len(copies) == 1 and "cost" not in copies[0] and copies[0]["carried_from_transfer_id"] == "t_old"
    assert db.vet_records.find_one({"id": "vet_t_old"})["barn_id"] == "barn_src"   # the original stays
    _motor(db, lambda m: horse_moves.mark_legacy_sale_arrivals(m, mark=True))
    assert _motor(db, horse_moves.sweep_sale_arrivals)["arrived"] == 0
    assert db.vet_records.count_documents({"horse_id": "h_t_old", "barn_id": "barn_dest"}) == 1


def test_a_sale_within_one_barn_is_recorded_as_nothing_to_carry(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    sale = client.post("/api/horse-transfers", headers=_headers("adult"), json={"horse_id": "h_adult", "new_owner_user_id": "buyer"})
    assert sale.status_code in (200, 201), sale.text
    tid = sale.json()["id"]
    row = db.horse_transfer_requests.find_one({"id": tid})
    if row.get("requires_barn_approval"):
        assert client.post(f"/api/horse-transfers/{tid}/barn-approve", headers=_headers("manager", "barn_manager"),
                           json={"reason": "Sold"}).status_code == 200
    accepted = client.post(f"/api/horse-transfers/{tid}/accept", headers=_headers("buyer"), json={"request_id": "sale-0008"})
    assert accepted.status_code == 200, accepted.text
    assert db.horse_transfer_requests.find_one({"id": tid})["arrival"] == "none"


def test_the_legacy_setting_starts_off():
    from core import horse_moves
    assert horse_moves.legacy_sale_carry_on({}) is False
    assert horse_moves.legacy_sale_carry_on({"HLC_LEGACY_SALE_CARRY": "true"}) is True
    assert horse_moves.legacy_sale_carry_on({"HLC_LEGACY_SALE_CARRY": "0"}) is False
