"""FF-42-R004 (bounded support mode): the admin shell's support banner reads
when this privileged session ends from the server, and its End Session button
ends the session on the server.

Through the real application (the shared TestClient over the real database):
SB-1  /admin/portal/health carries ``session.expires_at``: 30 minutes after the
      row's last privileged activity when that comes first (``ends_by`` idle),
      and the poll itself never moves it
SB-2  12 hours after sign-in when that comes first (``ends_by`` absolute)
SB-3  End Session (the ordinary sign-out the banner calls) revokes the row: the
      next privileged call is refused with "Privileged session ended: sign in
      again" and the health poll is refused too
SB-4  ``session_window`` answers nothing for a missing or refused verdict, so a
      refused session never shows an end time
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT / "backend", ROOT / "backend" / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from core import privileged_session as ps  # noqa: E402
from test_privileged_session_p01d import (  # noqa: E402
    _bearer, _code, _iso, _now, _platform_account, _portal, _row, _sid,
)

HEALTH = "/api/admin/portal/health"


def _session(client, token):
    r = client.get(HEALTH, headers=_bearer(token))
    assert r.status_code == 200, r.text
    return r.json()["session"]


def test_sb1_the_end_time_is_thirty_minutes_after_the_last_activity_and_the_poll_never_moves_it(client, isolated_app_database):
    db = isolated_app_database
    _, _, _, sess = _platform_account(client, db)
    last = _now() - timedelta(minutes=5)
    db.privileged_sessions.update_one({"sid": _sid(sess["token"])},
                                      {"$set": {"auth_time": _iso(_now() - timedelta(hours=1)),
                                                "last_activity_at": _iso(last)}})
    first = _session(client, sess["token"])
    assert first["ends_by"] == "idle"
    assert datetime.fromisoformat(first["expires_at"]) == last + timedelta(minutes=ps.IDLE_MINUTES)
    assert _session(client, sess["token"]) == first, "reading the end time is not activity"
    assert _row(db, sess["token"])["last_activity_at"] == _iso(last)


def test_sb2_the_end_time_is_twelve_hours_after_sign_in_when_that_comes_first(client, isolated_app_database):
    db = isolated_app_database
    _, _, _, sess = _platform_account(client, db)
    started = _now() - timedelta(hours=11, minutes=50)
    db.privileged_sessions.update_one({"sid": _sid(sess["token"])},
                                      {"$set": {"auth_time": _iso(started), "last_activity_at": _iso(_now())}})
    window = _session(client, sess["token"])
    assert window["ends_by"] == "absolute"
    assert datetime.fromisoformat(window["expires_at"]) == started + timedelta(hours=ps.ABSOLUTE_HOURS)


def test_sb3_end_session_revokes_the_row_and_the_next_privileged_call_is_refused(client, isolated_app_database):
    db = isolated_app_database
    _, _, _, sess = _platform_account(client, db)
    h = _bearer(sess["token"])
    assert _portal(client, sess["token"]).status_code == 200
    assert client.post("/api/auth/logout", headers=h, json={"refresh_token": sess["refresh_token"]}).status_code == 200
    assert _row(db, sess["token"])["revoked_reason"] == "logout"
    refused = _portal(client, sess["token"])
    assert refused.status_code == 403 and _code(refused) == "revoked"
    assert refused.json()["detail"] == "Privileged session ended: sign in again"
    poll = client.get(HEALTH, headers=h)
    assert poll.status_code == 403 and _code(poll) == "revoked"


def test_sb4_a_missing_or_refused_verdict_has_no_end_time():
    assert ps.session_window(None) is None
    assert ps.session_window({"ok": False, "code": "revoked", "auth_time": _iso(_now())}) is None
    assert ps.session_window({"ok": True, "auth_time": None}) is None
