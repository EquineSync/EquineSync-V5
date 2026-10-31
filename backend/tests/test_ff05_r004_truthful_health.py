"""FF-05-R004: setup health tells the truth, and nudges reach exactly who was previewed.

- The readiness checklist says when it was read (``generated_at``), and each blocker carries the
  ``reason`` the page now shows (it printed ``item.message``, which the server never sent, so every
  blocker card was blank, on production too).
- The nudge preview says how each person is reached and who the send will skip by the cooldown, and
  the page sends the previewed ``user_ids`` rather than a list recomputed at send time.
"""
from __future__ import annotations

import asyncio
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from test_build_next_16b_setup_readiness_contract import FakeDb, _app, _user  # noqa: E402
from test_provider_kyc_eligibility import _DB  # noqa: E402
from routes.reports import build_reports_module  # noqa: E402

STEPS = [{"id": "barn", "label": "Barn Profile"}, {"id": "horses", "label": "Horses"}]


def _ago(**delta):
    return (datetime.now(timezone.utc) - timedelta(**delta)).isoformat()


def test_readiness_says_when_it_was_read_and_every_blocker_has_its_reason():
    before = datetime.now(timezone.utc)
    data = _app(FakeDb(), _user("admin")).get("/onboarding/readiness").json()
    generated = datetime.fromisoformat(data["generated_at"])
    assert before <= generated <= datetime.now(timezone.utc)
    assert data["blockers"] and all(b["reason"] and b["label"] and b["step_id"] for b in data["blockers"])


def _reports(db, sent):
    async def mailer_send(**kw):
        sent.append(kw["to"])
        return {"status": "sent", "id": "m"}

    async def track(*_a, **_k):
        return None

    return build_reports_module(db=db, onboarding_steps=STEPS, mailer_send=mailer_send, track=track,
                                base_url_from_request=lambda r: "https://app.test", require_setup_role=lambda u: None)


def _stalled_barn():
    db = _DB()
    db.users.rows += [{"id": "u1", "email": "one@x.test", "full_name": "One", "barn_id": "b1"},
                      {"id": "u2", "email": "two@x.test", "full_name": "Two", "barn_id": "b1"},
                      {"id": "u3", "email": "three@x.test", "full_name": "Three", "barn_id": "b1"}]
    db.onboarding_progress.rows += [
        {"user_id": "u1", "barn_id": "b1", "steps": {}, "updated_at": _ago(days=5)},
        {"user_id": "u2", "barn_id": "b1", "steps": {}, "updated_at": _ago(days=5), "last_nudged_at": _ago(hours=2)},
        {"user_id": "u3", "barn_id": "b1", "steps": {}, "updated_at": _ago(days=5), "last_nudged_at": _ago(hours=30)},
    ]
    return db


def test_the_preview_names_the_channel_and_who_the_cooldown_will_skip():
    helpers = _reports(_stalled_barn(), [])
    rows = {c["user_id"]: c for c in asyncio.run(helpers["nudge_candidates"](3, "b1"))}
    assert {uid: (c["channel"], c["will_skip_reason"]) for uid, c in rows.items()} == {
        "u1": ("email", None), "u2": ("email", "cooldown"), "u3": ("email", None)}


def test_the_send_matches_the_preview_skip_and_reaches_only_the_previewed_ids():
    db = _stalled_barn()
    sent = []
    helpers = _reports(db, sent)
    preview = asyncio.run(helpers["nudge_candidates"](3, "b1"))
    # A person who stalls after the preview is not mailed: the page sends the previewed ids.
    db.users.rows.append({"id": "u4", "email": "four@x.test", "full_name": "Four", "barn_id": "b1"})
    db.onboarding_progress.rows.append({"user_id": "u4", "barn_id": "b1", "steps": {}, "updated_at": _ago(days=9)})
    result = asyncio.run(helpers["send_nudges"](None, "Admin", 3, 24, ["u1", "u2"], "b1"))
    assert sorted(sent) == ["one@x.test"]
    assert (result["sent"], result["skipped"]) == (1, 1)
    assert [c["user_id"] for c in preview if c["will_skip_reason"]] == ["u2"]


def test_the_pages_show_the_reason_the_as_of_the_channel_and_send_the_previewed_ids():
    onboarding = (ROOT / "frontend/src/pages/Onboarding.jsx").read_text()
    assert "{item.reason || item.message}" in onboarding
    assert 'data-testid={`setup-blocker-${item.step_id}`}' in onboarding
    assert "leave(() => setCurrent(item.step_id))" in onboarding
    assert 'data-testid="setup-readiness-as-of"' in onboarding
    reports = (ROOT / "frontend/src/pages/Reports.jsx").read_text()
    assert "user_ids: candidates.map((c) => c.user_id)" in reports
    assert 'c.will_skip_reason === "cooldown"' in reports and "Email to ${c.email}" in reports
    panel = (ROOT / "frontend/src/components/onboarding/SetupCompletePanel.jsx").read_text()
    assert "Provider connections, care routines and AI features are set up separately." in panel
