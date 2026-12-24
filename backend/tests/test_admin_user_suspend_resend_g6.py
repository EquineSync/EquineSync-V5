"""G6: a suspension whose session end failed, resent after the account was reactivated.

The suspension landed and its answer was uncertain (ending the privileged sessions failed). The account was then
reactivated. Sending the suspension's key again settles it: the sessions are ended again (a safety step that changes
no status), the account stays active, and no second suspension is written or recorded.
"""
import sys
from pathlib import Path

from pymongo.errors import AutoReconnect

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT / "backend", Path(__file__).resolve().parent):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from core import privileged_session  # noqa: E402
from test_admin_user_runner_g6 import (  # noqa: E402,F401
    ACTIONS, _admin_target, _key, _row, _send, _sessions_open, acct)


def test_a_resent_suspension_after_a_reactivation_ends_the_sessions_and_leaves_the_account_active(acct, monkeypatch):  # noqa: F811
    _admin_target(acct)
    key, original, state = _key("resend"), privileged_session.revoke_all, {"armed": True}

    async def fails_once(*args, **kwargs):
        if state["armed"]:
            state["armed"] = False
            raise AutoReconnect("synthetic: the session write failed")
        return await original(*args, **kwargs)
    monkeypatch.setattr(privileged_session, "revoke_all", fails_once)
    first = _send(acct, "suspend", key)
    assert first.status_code == 503 and first.json()["detail"]["code"] == "admin_action_uncertain", first.text
    suspended = _row(acct)
    assert suspended["account_status"] == "suspended" and _sessions_open(acct) == 1

    back = _send(acct, "reactivate", _key("back"))
    assert back.status_code == 200 and back.json()["account_status"] == "active", back.text
    active = _row(acct)

    settled = _send(acct, "suspend", key)
    assert settled.status_code == 200 and settled.json()["reconciled"] is True, settled.text
    assert _sessions_open(acct) == 0  # ended again: a safety step
    now = _row(acct)
    assert now["account_status"] == "active"
    assert now == active  # nothing of the account changed, its proofs included
    assert now["suspended_at"] == suspended["suspended_at"]  # no second suspension written
    assert acct.db.audit_log.count_documents({"action": ACTIONS["suspend"] + ".intent",
                                              "resource_id": acct.target}) == 1  # nor recorded
    rows = sorted((r["action"], r["metadata"]["phase"]) for r in acct.db.audit_log.find({"resource_id": acct.target}))
    assert rows == sorted([(ACTIONS["suspend"] + ".intent", "intent"), (ACTIONS["suspend"], "outcome"),
                           (ACTIONS["suspend"], "resolution"),  # the settle: no second outcome
                           (ACTIONS["reactivate"] + ".intent", "intent"), (ACTIONS["reactivate"], "outcome")]), rows
