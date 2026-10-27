"""FF-39-R007: a queued daily-check amendment retried after a lost reply is
recognised even when someone amended the check in between, so it never
reapplies over their later edit. Real app and MongoDB (WS-D4 world)."""
from __future__ import annotations

from test_field_reliability_d4 import _cwid, _iso, _now, world  # noqa: F401  (fixture)


def _check(client, world):
    when = _iso(_now())
    created = client.post(f"/api/horse-ledger/{world['hid']}/daily-checks", headers=world["groom"],
                          json={"check_type": "water", "status": "ok", "notes": "start", "checked_at": when})
    assert created.status_code == 200, created.text
    return created.json()["id"]


def test_a_retried_amendment_does_not_overwrite_a_later_edit(client, world):
    hid, check_id = world["hid"], _check(client, world)
    url = f"/api/horse-ledger/{hid}/daily-checks/{check_id}"
    mine = {"notes": "topped up", "client_write_id": _cwid(), "queued_at": _iso(_now())}
    assert client.patch(url, json=mine, headers=world["groom"]).status_code == 200
    later = client.patch(url, json={"notes": "manager checked later", "client_write_id": _cwid(),
                                    "queued_at": _iso(_now())}, headers=world["mgr"])
    assert later.status_code == 200, later.text
    retry = client.patch(url, json=mine, headers=world["groom"])          # the lost reply's retry
    assert retry.status_code == 200 and retry.json().get("duplicate") is True
    row = world["db"].horse_daily_check_logs.find_one({"id": check_id}, {"_id": 0})
    assert row["notes"] == "manager checked later"
    assert mine["client_write_id"] in row["applied_amend_client_write_ids"]


def test_the_immediate_retry_and_a_plain_amendment_still_work(client, world):
    hid, check_id = world["hid"], _check(client, world)
    url = f"/api/horse-ledger/{hid}/daily-checks/{check_id}"
    body = {"notes": "once", "client_write_id": _cwid(), "queued_at": _iso(_now())}
    assert client.patch(url, json=body, headers=world["groom"]).status_code == 200
    assert client.patch(url, json=body, headers=world["groom"]).json().get("duplicate") is True
    plain = client.patch(url, json={"notes": "no client id"}, headers=world["groom"])
    assert plain.status_code == 200 and not plain.json().get("duplicate")
    assert world["db"].horse_daily_check_logs.find_one({"id": check_id})["notes"] == "no client id"


def test_the_applied_id_list_is_bounded(client, world):
    hid, check_id = world["hid"], _check(client, world)
    url = f"/api/horse-ledger/{hid}/daily-checks/{check_id}"
    for i in range(55):
        assert client.patch(url, json={"notes": f"n{i}", "client_write_id": _cwid()}, headers=world["groom"]).status_code == 200
    assert len(world["db"].horse_daily_check_logs.find_one({"id": check_id})["applied_amend_client_write_ids"]) == 50
