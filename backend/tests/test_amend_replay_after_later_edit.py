"""FF-39-R007: a queued daily-check amendment retried after a lost reply is
recognised even when someone amended the check in between, so it never
reapplies over their later edit. Real app and MongoDB (WS-D4 world)."""
from __future__ import annotations

from test_field_reliability_d4 import _cwid, _iso, _now, world  # noqa: F401  (fixture)

from core import field_reliability as _fr  # noqa: E402  (path set by the import above)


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
    ids = [_cwid() for _ in range(55)]
    for i, cwid in enumerate(ids):
        assert client.patch(url, json={"notes": f"n{i}", "client_write_id": cwid}, headers=world["groom"]).status_code == 200
    assert world["db"].horse_daily_check_logs.find_one({"id": check_id})["applied_amend_client_write_ids"] == ids[5:]
    # The bookkeeping never reaches readers.
    listed = client.get(f"/api/horse-ledger/{hid}/daily-checks", headers=world["groom"])
    assert listed.status_code == 200 and listed.json()["items"]
    assert all("applied_amend_client_write_ids" not in row for row in listed.json()["items"])


def test_a_concurrent_retry_that_lands_first_makes_this_one_a_no_op(client, world, monkeypatch):
    """The other retry commits between this request's read and its write:
    the conditional update matches nothing, and nothing runs twice."""
    hid, check_id = world["hid"], _check(client, world)
    url = f"/api/horse-ledger/{hid}/daily-checks/{check_id}"
    db, cwid = world["db"], _cwid()
    real = _fr.valid_client_write_id

    # Relies on the route validating the id after reading the check and
    # before writing it, which is where a concurrent retry can land.
    def other_retry_commits_first(value):
        db.horse_daily_check_logs.update_one({"id": check_id}, {"$set": {"notes": "the other retry"},
                                                                "$push": {"applied_amend_client_write_ids": cwid}})
        return real(value)

    audits = db.horse_ledger_audit.count_documents({"horse_id": hid})
    monkeypatch.setattr(_fr, "valid_client_write_id", other_retry_commits_first)
    raced = client.patch(url, json={"notes": "this retry", "client_write_id": cwid}, headers=world["groom"])
    assert raced.status_code == 200 and raced.json().get("duplicate") is True
    row = db.horse_daily_check_logs.find_one({"id": check_id})
    assert row["notes"] == "the other retry" and row["applied_amend_client_write_ids"] == [cwid]
    assert db.horse_ledger_audit.count_documents({"horse_id": hid}) == audits


def test_a_row_from_before_the_list_still_recognises_its_last_amendment(client, world):
    hid, check_id = world["hid"], _check(client, world)
    url = f"/api/horse-ledger/{hid}/daily-checks/{check_id}"
    old = _cwid()
    world["db"].horse_daily_check_logs.update_one({"id": check_id}, {"$set": {"last_amend_client_write_id": old}})
    assert client.patch(url, json={"notes": "x", "client_write_id": old}, headers=world["groom"]).json().get("duplicate")
    fresh = client.patch(url, json={"notes": "new", "client_write_id": _cwid()}, headers=world["groom"])
    assert fresh.status_code == 200 and not fresh.json().get("duplicate")
    # The old id is kept in the new list, so its late retry still cannot apply.
    late = client.patch(url, json={"notes": "late", "client_write_id": old}, headers=world["groom"])
    assert late.json().get("duplicate") is True
    assert world["db"].horse_daily_check_logs.find_one({"id": check_id})["notes"] == "new"
