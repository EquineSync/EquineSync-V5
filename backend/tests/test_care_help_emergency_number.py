"""Founder, 8 Nov 2026 (item 9, FF-41-R003): "Call now" dials the barn's own emergency number.

Barn management saves the number with the Need help settings; an urgent request nobody has taken answers
``call_now_number`` beside ``call_now``. Behind CARE_HELP_EMERGENCY_NUMBER_ENABLED, off: the setting is refused and
never shown. Runs against real MongoDB.
"""
from __future__ import annotations

import pytest

from core import care_help as help_

from .test_care_help import BARN, JO, MANAGER, TRAINER, _help, _quiet_audit, _run, _turn_on  # noqa: F401

NUMBER = {"display": "+1 (555) 010-2000", "tel": "+15550102000"}
NUMBER_FIELDS = {"emergency_phone", "call_now_number"}


def _leaves(value, key=None):
    """Every (key, value) at any depth: a number can't hide in history or a nested row. Exact values, never a
    substring of the whole response, which also holds random ids (a hex id can contain "555")."""
    if isinstance(value, dict):
        for k, v in value.items():
            yield k, v
            yield from _leaves(v, k)
    elif isinstance(value, list):
        for item in value:
            yield from _leaves(item, key)
    else:
        yield key, value


def _carries_no_number(value, *numbers):
    leaves = list(_leaves(value))
    assert not [k for k, _ in leaves if k in NUMBER_FIELDS], leaves
    values = [v for _, v in leaves]
    assert not [n for n in (NUMBER, *NUMBER.values(), *numbers) if n in values], values


async def _save(call, user=MANAGER, **body):
    return await call(user, "PUT", "/api/care-help/settings",
                      json={"need_help_enabled": True, "recipient_user_ids": ["mgr", "tri"], **body})


@pytest.fixture
def number_on(monkeypatch):
    monkeypatch.setenv(help_.EMERGENCY_ENV, "1")


def test_the_switch_starts_off():
    assert help_.emergency_number_enabled({}) is False
    assert help_.emergency_number_enabled({help_.EMERGENCY_ENV: "on"}) is True


def test_while_off_the_number_is_refused_never_shown_and_never_dialled(_require_mongo, monkeypatch):
    monkeypatch.delenv(help_.EMERGENCY_ENV, raising=False)

    async def scenario(db, call):
        for value in ("555 010 2000", None):  # even an explicit null: the field itself is not offered
            refused = await _save(call, emergency_phone=value)
            assert refused.status_code == 422 and "cannot be saved here yet" in refused.text, refused.text
        await _turn_on(call, "mgr", "tri")
        # A number saved while the switch was on stays dormant, in the row and its history.
        await db[help_.SETTINGS].update_one({"barn_id": BARN}, {"$set": {"emergency_phone": NUMBER},
                                                                "$push": {"history": {"emergency_phone": NUMBER}}})
        shown = (await call(TRAINER, "GET", "/api/care-help/settings")).json()
        _carries_no_number(shown, "555 010 2000")
        sent = (await call(JO, "POST", "/api/care-help/requests", json=_help())).json()
        assert "call_now" in sent and "call_now_number" not in sent
        await _turn_on(call, "mgr", "tri")  # a save without the field keeps the dormant number
        monkeypatch.setenv(help_.EMERGENCY_ENV, "1")
        assert (await call(TRAINER, "GET", "/api/care-help/settings")).json()["emergency_phone"] == NUMBER
    _run(scenario)


def test_while_on_the_setting_is_always_present_and_null_until_saved(_require_mongo, number_on):
    async def scenario(db, call):
        fresh = (await call(TRAINER, "GET", "/api/care-help/settings")).json()
        assert "emergency_phone" in fresh and fresh["emergency_phone"] is None
    _run(scenario)


def test_barn_management_saves_the_number_and_call_now_dials_it_until_someone_takes_it(_require_mongo, number_on):
    async def scenario(db, call):
        saved = await _save(call, emergency_phone=" +1 (555) 010-2000 ")
        assert saved.status_code == 200, saved.text
        assert saved.json()["emergency_phone"] == NUMBER and saved.json()["missing_configuration"] == []
        assert (await call(TRAINER, "GET", "/api/care-help/settings")).json()["emergency_phone"] == NUMBER
        sent = (await call(JO, "POST", "/api/care-help/requests", json=_help())).json()
        assert sent["call_now_number"] == NUMBER and [c["user_id"] for c in sent["call_now"]] == ["mgr", "tri"]
        again = (await call(JO, "POST", "/api/care-help/requests", json=_help())).json()
        assert again["replayed"] is True and again["call_now_number"] == NUMBER  # a retry is told too
        routine = (await call(JO, "POST", "/api/care-help/requests",
                              json=_help(operation_id="op-help-2", urgency="routine"))).json()
        assert "call_now_number" not in routine
        rid = sent["record"]["id"]
        taken = (await call(MANAGER, "POST", f"/api/care-help/requests/{rid}/take")).json()
        assert "call_now" not in taken and "call_now_number" not in taken
    _run(scenario)


def test_a_save_without_the_number_keeps_it_and_null_or_blank_clears_it(_require_mongo, number_on):
    async def scenario(db, call):
        await _save(call, emergency_phone="555-010-2000")
        kept = (await _save(call)).json()
        assert kept["emergency_phone"] == {"display": "555-010-2000", "tel": "5550102000"}
        for empty in (None, "  "):
            await _save(call, emergency_phone="555-010-2000")
            cleared = (await _save(call, emergency_phone=empty)).json()
            assert cleared["emergency_phone"] is None
            assert cleared["missing_configuration"] == [
                "No barn emergency number is saved, so Call now has no number to dial"]
        sent = (await call(JO, "POST", "/api/care-help/requests", json=_help())).json()
        assert "call_now" in sent and "call_now_number" not in sent
    _run(scenario)


@pytest.mark.parametrize("written, tel", [
    ("(555) 010-2000", "5550102000"), ("555.010.2000", "5550102000"), ("+1 555 010 2000", "+15550102000"),
    ("+44 (0)20 7946 0958", "+442079460958"),  # the national trunk zero is not dialled from abroad
    ("555\u00a0010\u20132000", "5550102000"),   # pasted: a no-break space and an en dash
    ("555\u2009010\u22122000", "5550102000"),   # a thin space and a minus sign
    ("+20 2 2345 6789", "+20223456789"),        # a country code with a 0 in it is not a trunk zero
])
def test_numbers_as_people_write_them_are_saved_and_dialled_correctly(_require_mongo, number_on, written, tel):
    async def scenario(db, call):
        r = await _save(call, emergency_phone=written)
        assert r.status_code == 200, (written, r.text)
        assert r.json()["emergency_phone"]["tel"] == tel
    _run(scenario)


@pytest.mark.parametrize("bad", ["call the office", "555 01", "1234567890123456", "555+0102000", "-5550102000",
                                 "+0 555 010 2000", "+44 020 7946 0958", "+44 (00)20 7946 0958",
                                 "+44 20 (0)7946 0958", "(0)555 010 2000", "()555 010 2000", "(555 010 2000",
                                 "555) 010 2000", "x" * 33])
def test_a_value_that_is_not_a_phone_number_is_refused(_require_mongo, number_on, bad):
    async def scenario(db, call):
        r = await _save(call, emergency_phone=bad)
        assert r.status_code == 422, (bad, r.text)
        assert await db[help_.SETTINGS].find_one({"barn_id": BARN}) is None  # nothing saved
    _run(scenario)


def test_only_barn_management_saves_it(_require_mongo, number_on):
    async def scenario(db, call):
        await _save(call, emergency_phone="555 010 2000")
        for user in (TRAINER, JO):
            assert (await _save(call, user=user, emergency_phone="555 999 0000")).status_code == 403
        assert (await db[help_.SETTINGS].find_one({"barn_id": BARN}))["emergency_phone"]["tel"] == "5550102000"
    _run(scenario)


def test_the_audit_says_whether_a_number_is_saved_only_while_on(_require_mongo, monkeypatch):
    monkeypatch.delenv(help_.EMERGENCY_ENV, raising=False)
    seen = []

    async def record(**kwargs):
        seen.append(kwargs["metadata"])
    monkeypatch.setattr("core.audit.record", record)

    async def scenario(db, call):
        await _turn_on(call, "mgr", "tri")
        monkeypatch.setenv(help_.EMERGENCY_ENV, "1")
        await _save(call, emergency_phone="555 010 2000")
        await _save(call, emergency_phone=None)
        assert "emergency_number_saved" not in seen[0]
        assert [m["emergency_number_saved"] for m in seen[1:]] == [True, False]
        _carries_no_number(seen, "555 010 2000", "5550102000")  # the number itself is not audited
    _run(scenario)


def test_a_failed_settings_read_after_the_request_still_answers_call_now(_require_mongo, number_on, monkeypatch):
    async def scenario(db, call):
        await _save(call, emergency_phone="555 010 2000")
        real = help_.settings
        calls = {"n": 0}

        async def flaky(db_, barn_id):
            calls["n"] += 1
            if calls["n"] > 1:  # the request's own settings read works; the number's read fails
                raise RuntimeError("settings unavailable")
            return await real(db_, barn_id)
        monkeypatch.setattr(help_, "settings", flaky)
        sent = await call(JO, "POST", "/api/care-help/requests", json=_help())
        assert sent.status_code == 200 and "call_now" in sent.json() and "call_now_number" not in sent.json()
        assert calls["n"] == 2  # the request's own read, then the number's read, which failed
        monkeypatch.setattr(help_, "settings", real)
        control = (await call(JO, "POST", "/api/care-help/requests", json=_help(operation_id="op-help-9"))).json()
        assert control["call_now_number"]["tel"] == "5550102000"
    _run(scenario)


def test_the_history_records_each_change_of_number(_require_mongo, number_on):
    async def scenario(db, call):
        await _save(call, emergency_phone="555 010 2000")
        await _save(call)
        await _save(call, emergency_phone=None)
        row = await db[help_.SETTINGS].find_one({"barn_id": BARN})
        assert [("emergency_phone" in h, h.get("emergency_phone")) for h in row["history"]] == [
            (True, {"display": "555 010 2000", "tel": "5550102000"}), (False, None), (True, None)]
    _run(scenario)
