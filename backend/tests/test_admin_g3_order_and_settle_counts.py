"""G3: what the runner's order alone decides for a fee and for a hold and its lift, and how many ledger rows a lost
one leaves once the other has settled it.

Each write is fenced twice: on what it found when it was planned, and on the order the runner keeps on the record.
The two suites beside this one let either fence refuse. Here what was found is the same again, or the answer is one
only the order gives, so each case fails if the order is not asked.
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT / "backend", Path(__file__).resolve().parent):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import routes.admin_billing_actions as billing  # noqa: E402
import test_admin_fee_routes_runner_g3 as fees  # noqa: E402
import test_admin_kyc_routes_runner_g3 as holds  # noqa: E402
from core import admin_action_claims as claims  # noqa: E402
from core import barn_platform_fee as barn_fee  # noqa: E402
from test_admin_audit_p01e2 import _super_admin  # noqa: E402
from test_admin_fee_routes_runner_g3 import fee  # noqa: E402,F401
from test_admin_kyc_routes_runner_g3 import pay  # noqa: E402,F401
from test_admin_webhook_note_runner_g2 import _entered, _install  # noqa: E402


def test_an_older_assignment_is_refused_when_newer_ones_left_exactly_the_terms_it_found(fee, monkeypatch):  # noqa: F811
    """The terms go first, second, first again, and the clock reads the same throughout (it was set back, or two
    servers disagree), so when they were set is the same again too. Only the runner's order knows the late write
    is the older one."""
    at = datetime.now(timezone.utc).isoformat()
    monkeypatch.setattr(billing, "_now_iso", lambda: at)
    tier = ("provider_billing_tier", "provider_billing_fee_bps_override", "provider_billing_tier_updated_at")

    def found():
        row = fees._row(fee)
        return {k: row[barn_fee.POLICY_FIELD].get(k) for k in ("mode", "bps", "cap_cents", "set_at")} \
            if fee.name == "barn" else {k: row.get(k) for k in tier}

    assert fees._put(fee, fees._key("a"), fee.kind.first).status_code == 200
    planned_over = found()

    async def scenario(send):
        stop = fees._writes(fee, "late")
        _install(monkeypatch, [stop])
        late = send(fees._key("late"), {**fee.kind.second, "reason": "late"})
        await _entered(stop, late)
        assert (await send(fees._key("b"), fee.kind.second)).status_code == 200
        assert (await send(fees._key("c"), {**fee.kind.first, "reason": "newest"})).status_code == 200
        assert found() == planned_over  # what the late write was planned over is there again, to the letter
        stop.go.set()
        return await late

    late = fees._overlap(fee, scenario)
    assert late.status_code == 409 and late.json()["detail"]["code"] == "admin_action_not_applied", late.text
    assert found() == planned_over and fees._reason(fee) == "newest"
    assert sorted(e["reason"] for e in fees._ledger(fee)) == sorted([fees.FIRST, fees.SECOND, "newest"])
    [claim] = [c for c in fees._claims(fee) if c["action_id"] == late.json()["detail"]["action_id"]]
    assert claim["state"] == claims.SUPERSEDED


def test_a_late_lift_is_closed_by_a_newer_hold_alone(pay, monkeypatch):  # noqa: F811
    """No other lift lands: the first hold expires and a second is placed, while the lift of the first is on its way.
    That the newer hold stays is also what the lift found; that the lift is closed for good, and not let go to be sent
    again, is the order a hold and a lift share."""
    until = datetime.now(timezone.utc) + timedelta(hours=1)
    assert holds._send(pay, holds._key("one"), {**holds.HOLD, "expires_at": until.isoformat()}).status_code == 200
    key = holds._key("late")

    class Later(datetime):
        @classmethod
        def now(cls, tz=None):
            return until + timedelta(hours=1)

    async def scenario(send):
        stop = holds._writes(pay, "late lift")
        _install(monkeypatch, [stop])
        late = send(key, {**holds.LIFT, "reason": "late lift"})
        await _entered(stop, late)
        with monkeypatch.context() as clock:
            clock.setattr(billing, "datetime", Later)
            newer = await send(holds._key("two"), {**holds.HOLD, "reason": "second report"})
        assert newer.status_code == 200 and "noop" not in newer.json(), newer.text
        stop.go.set()
        return await late

    late = holds._overlap(pay, scenario)
    assert late.status_code == 409 and late.json()["detail"]["code"] == "admin_action_not_applied", late.text
    assert holds._claim(pay, late.json()["detail"]["action_id"])["state"] == claims.SUPERSEDED
    again = holds._send(pay, key, {**holds.LIFT, "reason": "late lift"})
    assert again.status_code == 409 and again.json()["detail"]["code"] == "admin_action_not_applied", again.text
    hold = holds._elig(pay)["admin_hold"]
    assert (hold["active"], hold["reason"]) == (True, "second report")
    assert sorted(e["reason"] for e in holds._ledger(pay)) == sorted([holds.HOLD["reason"], "second report"])


@holds.BOTH_WAYS
def test_a_lost_hold_or_lift_has_its_ledger_row_once_the_other_has_been_saved(pay, monkeypatch, lost, following):  # noqa: F811
    before = holds._held_first(pay, lost)
    holds._uncertain(pay, monkeypatch, lost, landed=True)
    assert len(holds._ledger(pay)) == before
    _other, _barn, headers = _super_admin(pay.db)
    r = holds._send(pay, holds._key("following"), following, headers)
    assert r.status_code == 200, r.text
    rows = [(e["action"], e["reason"]) for e in holds._ledger(pay)[before:]]
    assert len(rows) == 2, rows
    assert rows == [(f"kyc.override.{body['action']}", body["reason"]) for body in (lost, following)]
