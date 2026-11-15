"""C47's silent hold for invitations (founder 29; lead rulings, 15 Nov 2026; core/invite_holds.py). With
COMMS_FEATURES=minor_sender_policy on, no invitation goes to a minor's address, at any age, and the sender cannot tell
which addresses those are: create and resend answer the same for every address, before any mail, and every success
reads "saved". A real failed send still reads as failed. With the switch off, nothing changes. Real MongoDB."""
import uuid

from core import invite_holds
from test_c47_notice_templates import BARN, _invite_app, _world

ADDRESSES = ("teen@example.com", "adult@example.com", "nobody@example.com")   # a minor, an adult, no account


def _shape(body):
    """What a sender can compare between two answers: every key, with ids, times and the address taken out."""
    out = {k: v for k, v in body.items() if k not in ("id", "email", "created_at", "expires_at", "updated_at")}
    out["sends"] = [{k: v for k, v in s.items() if k != "at"} for s in body.get("sends") or []]
    return out


async def _make(db, email, sent):
    async with _invite_app(db, sent) as api:
        made = await api.post("/api/invites", json={"email": email, "role": "rider", "full_name": "Tia Rider"})
        await invite_holds.drain()
        again = await api.post(f"/api/invites/{made.json()['id']}/resend")
        await invite_holds.drain()
        listed = await api.get("/api/invites")
    return made, again, listed


def test_create_and_resend_answer_the_same_for_a_minor_an_adult_and_an_unknown_address():
    async def check(db):
        await db.barns.update_one({"id": BARN}, {"$set": {"name": "Sunny Barn"}}, upsert=True)
        answers = {}
        for email in ADDRESSES:
            made, again, _ = await _make(db, email, [])
            assert made.status_code == again.status_code == 200, (email, made.text, again.text)
            answers[email] = (_shape(made.json()), _shape(again.json()))
        assert answers["teen@example.com"] == answers["adult@example.com"] == answers["nobody@example.com"]
        made_body, again_body = answers["teen@example.com"]
        assert [s["status"] for s in made_body["sends"]] == ["saved"]
        assert [s["status"] for s in again_body["sends"]] == ["saved", "saved"]
        assert "held_for_guardian" not in str(answers)
    _world(check)


def test_only_the_minor_is_held_and_only_their_guardian_is_told():
    async def check(db):
        sent = []
        for email in ADDRESSES:
            await _make(db, email, sent)
        accept_mail = sorted(m["to"] for m in sent if "accept_url" in (m.get("variables") or {}))
        assert accept_mail == ["adult@example.com", "adult@example.com", "nobody@example.com", "nobody@example.com"]
        assert [m["to"] for m in sent if "variables" not in m] == ["mom@example.com", "mom@example.com"]
        held = await db.invites.find_one({"email": "teen@example.com"})
        assert held["held_for_guardian"] is True and {s["status"] for s in held["sends"]} == {"held_for_guardian"}
        for email in ("adult@example.com", "nobody@example.com"):
            row = await db.invites.find_one({"email": email})
            assert "held_for_guardian" not in row and {s["status"] for s in row["sends"]} == {"sent"}   # the truth stays
    _world(check)


def test_the_list_reads_saved_for_every_success_and_a_real_failure_still_fails():
    async def check(db):
        sent = []
        for email in ("teen@example.com", "adult@example.com"):
            await _make(db, email, sent)
        failed_id = uuid.uuid4().hex
        await db.invites.insert_one({"id": failed_id, "email": "bounced@example.com", "role": "rider", "barn_id": BARN,
                                     "status": "pending", "token_hash": "x", "invited_by_id": "boss", "created_at": "2026-11-15",
                                     "sends": [{"at": "2026-11-15T00:00:00+00:00", "status": "error"}]})
        async with _invite_app(db, sent) as api:
            rows = {r["email"]: r for r in (await api.get("/api/invites")).json()}
        assert [s["status"] for s in rows["teen@example.com"]["sends"]] == ["saved", "saved"]
        assert [s["status"] for s in rows["adult@example.com"]["sends"]] == ["saved", "saved"]
        assert [s["status"] for s in rows["bounced@example.com"]["sends"]] == ["error"]
        assert all("held_for_guardian" not in r for r in rows.values())
    _world(check)


def test_with_the_switch_off_today_s_statuses_and_mail_are_unchanged():
    async def check(db):
        sent = []
        made, _again, _ = await _make(db, "teen@example.com", sent)
        assert [s["status"] for s in made.json()["sends"]] == ["sent"]
        assert [m["to"] for m in sent] == ["teen@example.com", "teen@example.com"]   # C47 off: no guardian rule at all
        assert "held_for_guardian" not in await db.invites.find_one({"email": "teen@example.com"})
    _world(check, c47=False)


def test_a_held_row_never_reads_as_held_after_the_switch_is_turned_off():
    async def after(db):
        await db.invites.insert_one({"id": "h1", "email": "teen@example.com", "role": "rider", "barn_id": BARN, "status": "pending",
                                     "token_hash": "x", "invited_by_id": "boss", "created_at": "2026-11-15", "held_for_guardian": True,
                                     "sends": [{"at": "2026-11-15T00:00:00+00:00", "status": "held_for_guardian"}]})
        async with _invite_app(db, []) as api:
            row = next(r for r in (await api.get("/api/invites")).json() if r["id"] == "h1")
        assert "held_for_guardian" not in str(row) and [s["status"] for s in row["sends"]] == ["saved"]
    _world(after, c47=False)


def test_the_minors_delivery_row_is_filed_with_the_platform_not_the_barn(monkeypatch):
    """The resolver writes its delivery_resolved row only for a minor's address, so it is filed with the platform, never
    in the inviting barn's own log (as #1449 did). Captured at the call: this harness cannot write audit rows."""
    from core import audit, minor_communication
    seen = []
    real = minor_communication.resolve_delivery_recipients

    async def spy(*args, **kwargs):
        seen.append(kwargs.get("audit_barn_id"))
        return await real(*args, **kwargs)
    monkeypatch.setattr(minor_communication, "resolve_delivery_recipients", spy)

    async def check(db):
        await _make(db, "teen@example.com", [])
        assert seen and set(seen) == {audit.PLATFORM_AUDIT_BARN_ID}
    _world(check)


def test_an_address_that_cannot_be_classified_is_held(monkeypatch):
    async def check(db):
        from core import minor_communication

        async def broken(*_a, **_k):
            raise RuntimeError("down")
        monkeypatch.setattr(minor_communication, "resolve_minor_recipients", broken)
        sent = []
        made, _again, _ = await _make(db, "adult@example.com", sent)
        assert [s["status"] for s in made.json()["sends"]] == ["saved"]
        assert not [m for m in sent if "accept_url" in (m.get("variables") or {})]
        assert (await db.invites.find_one({"email": "adult@example.com"}))["held_for_guardian"] is True
    _world(check)


def test_the_editor_source_version_never_hashes_a_hold():
    async def check(db):
        await _make(db, "teen@example.com", [])
        from core.recovery_workspace import invitation_source
        rows = await invitation_source(db, {"id": "boss", "role": "barn_manager", "barn_id": BARN})
        assert rows and "held_for_guardian" not in str(rows)
    _world(check)


def test_the_guardian_invitation_route_holds_a_minors_address_too():
    """student_guardians' guardian invitation is an invitation too: none goes to a minor's address."""
    async def check(db):
        from routes import student_guardians
        source = __import__("inspect").getsource(student_guardians)
        assert "invite_holds.is_minor_address(db, email_l)" in source and "held=True" in source
        held = await invite_holds.is_minor_address(db, "teen@example.com")
        assert held is True and await invite_holds.is_minor_address(db, "adult@example.com") is False
    _world(check)
