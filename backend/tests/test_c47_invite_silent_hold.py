"""C47's silent hold for invitations (founder 29; lead rulings, 15 Nov 2026; core/invite_holds.py). With
COMMS_FEATURES=minor_sender_policy on, no invitation goes to a minor's address, at any age, and the sender cannot tell
which addresses those are: create and resend answer the same for every address, before any mail, and every success
reads "saved". A real failed send still reads as failed. With the switch off, nothing changes. Real MongoDB."""
import uuid

import pytest

from core import invite_holds
from test_c47_notice_templates import BARN, _invite_app, _world

ADDRESSES = ("teen@example.com", "adult@example.com", "nobody@example.com")   # a minor, an adult, no account


def _shape(body):
    """What a sender can compare between two answers: every key, with the row's own id, address and times taken out.
    Sends are compared whole: a sender reads no time or provider id on a send."""
    return {k: v for k, v in body.items() if k not in ("id", "email", "created_at", "expires_at", "updated_at")}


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
        assert "invite_holds.classify_and_send(" in source and "held=True" in source
        held = await invite_holds.is_minor_address(db, "teen@example.com")
        assert held is True and await invite_holds.is_minor_address(db, "adult@example.com") is False
    _world(check)


def test_rows_written_under_the_policy_read_alike_after_it_is_turned_off():
    """Turning the policy off later must not list the minors' invitations: every send written while it was on reads
    the same, held or sent (review of #1516)."""
    import os

    async def check(db):
        for email in ADDRESSES:
            await _make(db, email, [])
        os.environ["COMMS_FEATURES"] = ""
        try:
            async with _invite_app(db, []) as api:
                rows = {r["email"]: r for r in (await api.get("/api/invites")).json()}
        finally:
            os.environ["COMMS_FEATURES"] = "minor_sender_policy"
        assert rows["teen@example.com"]["sends"] == rows["adult@example.com"]["sends"] == rows["nobody@example.com"]["sends"]
        assert rows["teen@example.com"]["sends"] == [{"status": "saved"}, {"status": "saved", "resend": True}]
    _world(check)


def test_a_resend_decides_the_hold_again(monkeypatch):
    """An adult held by a passing failure of the age check is mailed on the next reminder."""
    async def check(db):
        from core import minor_communication
        real = minor_communication.resolve_minor_recipients
        calls = {"n": 0}

        async def flaky(*a, **k):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("down")
            return await real(*a, **k)
        monkeypatch.setattr(minor_communication, "resolve_minor_recipients", flaky)
        sent = []
        await _make(db, "adult@example.com", sent)
        assert [m["to"] for m in sent if "accept_url" in (m.get("variables") or {})] == ["adult@example.com"]   # the reminder
        statuses = [s["status"] for s in (await db.invites.find_one({"email": "adult@example.com"}))["sends"]]
        assert statuses == ["held_for_guardian", "sent"]
    _world(check)


def test_a_send_that_raises_is_recorded_and_reads_saved(monkeypatch):
    async def check(db):
        import httpx
        from fastapi import FastAPI
        from routes import invites

        async def broken(**_kwargs):
            raise RuntimeError("provider down")

        async def track(*_a, **_k):
            return None
        admin = {"id": "boss", "role": "barn_manager", "barn_id": BARN, "full_name": "Bo Ss"}
        app = FastAPI()
        app.include_router(invites.build_router(
            db=db, get_current_user=lambda: admin, require_setup_role=lambda _u: None, roles=["rider"],
            role_labels={"rider": "Rider"}, onboarding_steps=[], mailer_send=broken, track=track,
            base_url_from_request=lambda _r: "http://app.test", create_token=lambda *a, **k: "t", hash_pwd=lambda p: p,
            verify_pwd=lambda *a: True, user_safe=lambda u: u, client_meta=lambda _r: {}, issue_refresh_token=None,
            jwt_exp_hours=1, new_id=lambda: uuid.uuid4().hex, include_public=False), prefix="/api")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
            made = await api.post("/api/invites", json={"email": "adult@example.com", "role": "rider", "full_name": "A"})
            await invite_holds.drain()
            listed = (await api.get("/api/invites")).json()
        assert made.status_code == 200
        row = await db.invites.find_one({"email": "adult@example.com"})
        assert [s["status"] for s in row["sends"]] == ["unknown"]
        assert [s["status"] for s in listed[0]["sends"]] == ["saved"]
    _world(check)


def test_the_guardian_invitation_route_holds_a_minors_address_through_the_real_app(client, isolated_app_database, monkeypatch):
    """The student guardian invitation, called for real: a minor's address and an adult's get the same answer, and only
    the adult's is mailed."""
    import time
    from test_invite_existence_answers import KNOWN, MANAGER, _alike, _seed_known
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
    monkeypatch.setenv("RESEND_API_KEY", "")
    db = isolated_app_database
    _seed_known(db, client)
    db.users.update_one({"id": "minor"}, {"$set": {"email": "minor-person@example.com"}})

    def invite(email):
        return client.post("/api/student-profiles/stu_minor/guardian-invites", headers=MANAGER,
                           json={"email": email, "relationship": "parent"})
    minor, adult = _alike(invite("minor-person@example.com"), invite(KNOWN))
    assert minor["sends"] == adult["sends"] == [{"status": "saved"}]
    assert "dev_accept_url" not in minor and "dev_accept_url" not in adult   # no private link while the policy is on
    deadline = time.time() + 10

    def settled(row_id):   # the entry written before the answer has been settled by the task after it
        sends = (db.invites.find_one({"id": row_id}) or {}).get("sends") or []
        return bool(sends) and all(s.get("status") != invite_holds.QUEUED for s in sends)
    while time.time() < deadline and not all(settled(r["id"]) for r in (minor, adult)):
        time.sleep(0.1)
    held, mailed = db.invites.find_one({"id": minor["id"]}), db.invites.find_one({"id": adult["id"]})
    assert held.get("held_for_guardian") is True and [s["status"] for s in held["sends"]] == ["held_for_guardian"]
    assert not mailed.get("held_for_guardian") and [s["status"] for s in mailed["sends"]] == ["dev_logged"]
    # Asked again once both settled, the reused invitation reads alike too (CodeRabbit on #1516).
    minor_again, adult_again = _alike(invite("minor-person@example.com"), invite(KNOWN))
    assert minor_again["id"] == minor["id"] and adult_again["id"] == adult["id"]
    assert "held_for_guardian" not in str(minor_again)
    assert [s["status"] for s in minor_again["sends"]] == ["saved"]


@pytest.mark.parametrize("route", ["create", "resend", "guardian"])
def test_a_template_that_fails_to_render_reads_saved_and_stays_counted_for_an_adult_as_for_a_held_minor(
        client, isolated_app_database, monkeypatch, caplog, route):
    """FF-29-R007 review: the mailer answers a template that fails to render as "error" (render_failed) instead of
    raising. A render failure meets every address the policy does not hold, so settled as a failure it would read "Not
    delivered" with its send given back for an adult, while a held minor's reads "saved" and stays counted: the sender
    could tell the two apart. While the policy is on it is settled as a send that raised is (as on main, where the render
    raised): unknown, which reads "saved", with its send still counted. Nothing reaches the provider either way. With the
    policy off, test_outbound_invite_limits keeps "error" and the send given back."""
    import time
    import mailer
    import resend
    from core import minor_communication, outbound_invites as oi
    from test_c103_minor_owner_writes import BARN as C103_BARN
    from test_invite_existence_answers import KNOWN, MANAGER, _seed_known
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")   # sends are counted only with limits on
    monkeypatch.setenv("RESEND_API_KEY", "")   # the seed mails nothing
    db = isolated_app_database
    _seed_known(db, client)
    minor = "minor-person@example.com"
    db.users.update_one({"id": "minor"}, {"$set": {"email": minor}})
    monkeypatch.setenv("RESEND_API_KEY", "re_test_placeholder")
    handed = []
    monkeypatch.setattr(resend.Emails, "send", lambda params: handed.append(params["to"]) or {"id": "recorded"})
    told = []

    async def tell(*_a, **kwargs):   # the guardians' notice is html, not this template: kept off the provider here
        told.append((kwargs.get("email"), bool(kwargs.get("held"))))
        return 0
    monkeypatch.setattr(minor_communication, "tell_guardians_of_invite", tell)

    def invite(email):
        if route == "guardian":
            return client.post("/api/student-profiles/stu_minor/guardian-invites", headers=MANAGER,
                               json={"email": email, "relationship": "parent"})
        return client.post("/api/invites", headers=MANAGER, json={"email": email, "role": "horse_owner",
                                                                   "barn_id": C103_BARN})

    def settled(answers):   # each entry written before the answer is settled by the task after it
        ids = {email: r.json()["id"] for email, r in answers.items()}
        deadline = time.time() + 10
        while time.time() < deadline and any(s.get("status") == invite_holds.QUEUED for i in ids.values()
                                             for s in db.invites.find_one({"id": i}).get("sends") or []):
            time.sleep(0.1)
        return ids

    def break_template():
        real = mailer._load_template
        monkeypatch.setattr(mailer, "_load_template",
                            lambda name: "<style>p { color: red }</style>" if name == "onboarding_invite" else real(name))

    if route == "resend":   # both made with the template intact (the adult's mailed), then reminded with it broken
        made = {email: invite(email) for email in (KNOWN, minor)}
        ids = settled(made)
        assert handed == [[KNOWN]]
        handed.clear()
        told.clear()
        break_template()
        answers = {email: client.post(f"/api/invites/{ids[email]}/resend", headers=MANAGER) for email in (KNOWN, minor)}
    else:
        break_template()
        answers = {email: invite(email) for email in (KNOWN, minor)}
    assert all(r.status_code == 200 for r in answers.values()), [r.text for r in answers.values()]
    ids = settled(answers)

    rows = {r["id"]: r for r in client.get("/api/invites", headers=MANAGER).json()}
    sends = 2 if route == "resend" else 1
    for email in (KNOWN, minor):
        assert [s["status"] for s in rows[ids[email]]["sends"]] == ["saved"] * sends, (email, rows[ids[email]]["sends"])
        key = dict(oi._keys({"id": "manager"}, C103_BARN, email))["address"]
        hits = len(((db.outbound_invite_limits.find_one({"_id": key})) or {}).get("hits") or [])
        assert hits == sends, (email, hits)   # the broken send stays counted, for the adult as for the held minor
    stored = {email: [s["status"] for s in db.invites.find_one({"id": ids[email]})["sends"]] for email in (KNOWN, minor)}
    assert stored[KNOWN][-1] == "unknown" and stored[minor][-1] == invite_holds.HELD
    assert handed == [] and told == [(minor, True)]

    # The Care and Safety owner's condition 1 on Q1 (8055676453): a broken template doesn't fail silently. It logs one
    # error line for operators, with the send's ids and the reason only: never an address, a name or the template's
    # text, and no second line (a traceback) for the same send. The held minor's send never rendered, so it has none.
    import logging
    send_id = db.invites.find_one({"id": ids[KNOWN]})["sends"][-1][invite_holds.SEND_ID]
    lines = [r.getMessage() for r in caplog.records if r.name == "core.invite_holds" and r.levelno >= logging.ERROR]
    assert lines == [f"invite hold: a template failed to render under the minor sender policy, settled as unknown; "
                     f"invite_id={ids[KNOWN]} send_id={send_id} reason=render_failed"], lines
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR and r.exc_info], "no traceback for this send"
    everything = "\n".join(r.getMessage() for r in caplog.records if r.name == "core.invite_holds")
    for private in (KNOWN, minor, "color: red", "invited"):
        assert private not in everything, private


def test_every_row_has_its_one_send_before_the_answer_and_keeps_it_after():
    """When a row's send appears, and how many it has, must not depend on the address (second review of #1516): the
    entry is written before the answer for every address, and the task after it settles that entry, never adds one."""
    import asyncio

    async def check(db):
        import httpx
        from fastapi import FastAPI
        from routes import invites
        provider = asyncio.Event()
        sent = []

        async def slow(**kwargs):   # the provider has not answered yet
            await provider.wait()
            sent.append(kwargs)
            return {"status": "sent", "id": "m"}

        async def track(*_a, **_k):
            return None
        admin = {"id": "boss", "role": "barn_manager", "barn_id": BARN, "full_name": "Bo Ss"}
        app = FastAPI()
        app.include_router(invites.build_router(
            db=db, get_current_user=lambda: admin, require_setup_role=lambda _u: None, roles=["rider"],
            role_labels={"rider": "Rider"}, onboarding_steps=[], mailer_send=slow, track=track,
            base_url_from_request=lambda _r: "http://app.test", create_token=lambda *a, **k: "t", hash_pwd=lambda p: p,
            verify_pwd=lambda *a: True, user_safe=lambda u: u, client_meta=lambda _r: {}, issue_refresh_token=None,
            jwt_exp_hours=1, new_id=lambda: uuid.uuid4().hex, include_public=False), prefix="/api")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
            for email in ("teen@example.com", "adult@example.com"):
                made = await api.post("/api/invites", json={"email": email, "role": "rider", "full_name": "Tia Rider"})
                assert made.status_code == 200, made.text
            await asyncio.sleep(0.05)   # the minor's hold has had time to land; the adult's provider is still out
            during = {r["email"]: r["sends"] for r in (await api.get("/api/invites")).json()}
            provider.set()
            await invite_holds.drain()
            after = {r["email"]: r["sends"] for r in (await api.get("/api/invites")).json()}
        assert during["teen@example.com"] == during["adult@example.com"] == [{"status": "saved"}]
        assert after["teen@example.com"] == after["adult@example.com"] == [{"status": "saved"}]
        teen = await db.invites.find_one({"email": "teen@example.com"})
        adult = await db.invites.find_one({"email": "adult@example.com"})
        assert [s["status"] for s in teen["sends"]] == ["held_for_guardian"]   # settled in place: the truth stays
        assert [s["status"] for s in adult["sends"]] == ["sent"] and adult["sends"][0]["id"] == "m"
    _world(check)


def test_the_age_check_and_the_send_start_only_after_the_handler_is_done(monkeypatch):
    """CodeRabbit on #1516: the send must not run while the handler is still awaiting analytics or the audit row."""
    import asyncio

    async def check(db):
        import httpx
        from fastapi import FastAPI
        from routes import invites
        started, seen_during_track = [], []
        real = invite_holds.is_minor_address

        async def spy(*a, **k):
            started.append(True)
            return await real(*a, **k)
        monkeypatch.setattr(invite_holds, "is_minor_address", spy)

        async def mailer_send(**_kwargs):
            return {"status": "sent", "id": "m"}

        async def track(*_a, **_k):
            await asyncio.sleep(0.05)   # long enough for a task started earlier to have run
            seen_during_track.append(len(started))
        admin = {"id": "boss", "role": "barn_manager", "barn_id": BARN, "full_name": "Bo Ss"}
        app = FastAPI()
        app.include_router(invites.build_router(
            db=db, get_current_user=lambda: admin, require_setup_role=lambda _u: None, roles=["rider"],
            role_labels={"rider": "Rider"}, onboarding_steps=[], mailer_send=mailer_send, track=track,
            base_url_from_request=lambda _r: "http://app.test", create_token=lambda *a, **k: "t", hash_pwd=lambda p: p,
            verify_pwd=lambda *a: True, user_safe=lambda u: u, client_meta=lambda _r: {}, issue_refresh_token=None,
            jwt_exp_hours=1, new_id=lambda: uuid.uuid4().hex, include_public=False), prefix="/api")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
            made = await api.post("/api/invites", json={"email": "adult@example.com", "role": "rider", "full_name": "A"})
            await invite_holds.drain()
            again = await api.post(f"/api/invites/{made.json()['id']}/resend")
            await invite_holds.drain()
        assert made.status_code == again.status_code == 200
        assert seen_during_track == [0, 1]   # during create none had started; during resend only the create's
        assert len(started) == 2
    _world(check)


def test_a_settled_send_is_not_taken_for_an_edit_by_resend_or_revoke():
    """CodeRabbit on #1516: a send settling between the read and the write changes only the send entries and the
    hold flag, so the compare-and-set still matches the invitation."""
    async def check(db):
        row = {"id": "s1", "email": "adult@example.com", "role": "rider", "barn_id": BARN, "status": "pending",
               "token_hash": "x", "sends": [{"send_id": "a", "status": invite_holds.QUEUED, invite_holds.MARKER: True}]}
        await db.invites.insert_one(dict(row))
        read = await db.invites.find_one({"id": "s1"})
        await db.invites.update_one({"id": "s1"}, {"$set": {"sends.0.status": invite_holds.HELD, invite_holds.HELD: True}})
        hit = await db.invites.update_one(invite_holds.without_settlement(read), {"$set": {"status": "revoked"}})
        assert hit.matched_count == 1
        await db.invites.update_one({"id": "s1"}, {"$set": {"role": "trainer"}})   # a real edit still conflicts
        missed = await db.invites.update_one(invite_holds.without_settlement(read), {"$set": {"status": "pending"}})
        assert missed.matched_count == 0
    _world(check)


def test_a_send_waits_for_the_whole_response_even_when_the_handler_awaits_after_asking():
    """CodeRabbit on #1516: an editor command awaits its receipt after the invitation code has asked for the send
    (core/editor_commands: execute, then deliver), so the send waits for the response's last body chunk."""
    import asyncio
    import httpx
    from fastapi import FastAPI

    async def go():
        events = []

        async def the_send():
            events.append("send started")
        app = FastAPI()

        @app.post("/ask")
        async def ask():
            invite_holds.after_response(the_send())
            await asyncio.sleep(0.05)        # as deliver() does after execute()
            events.append("handler done")
            return {"status": "saved"}

        @app.post("/fail")
        async def fail():
            invite_holds.after_response(the_send())
            raise RuntimeError("after asking")
        wrapped = invite_holds.SendsAfterResponse(app)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=wrapped, raise_app_exceptions=False),
                                     base_url="http://t") as api:
            assert (await api.post("/ask")).status_code == 200
            await invite_holds.drain()
            assert events == ["handler done", "send started"]
            events.clear()
            assert (await api.post("/fail")).status_code == 500
            await invite_holds.drain()
            assert events == ["send started"]   # a request that fails still settles its queued entry
    asyncio.run(go())


def test_the_app_holds_invitation_sends_until_its_responses_are_sent():
    import server
    from core.client_ip import ClientIpMiddleware
    classes = [m.cls for m in server.app.user_middleware]
    assert classes[0] is ClientIpMiddleware and classes[1] is invite_holds.SendsAfterResponse


def test_a_request_that_ends_without_any_response_still_starts_its_send():
    """Behind the production stack an unhandled error leaves this middleware with no body sent (the 500 is written
    outside it, by Starlette's ServerErrorMiddleware), so its finally is what starts the queued send."""
    import asyncio

    async def go():
        events = []

        async def the_send():
            events.append("send started")

        async def raw_app(scope, receive, send):
            invite_holds.after_response(the_send())
            raise RuntimeError("no response at all")

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(_message):
            events.append("a message was sent")
        try:
            await invite_holds.SendsAfterResponse(raw_app)({"type": "http", "method": "POST", "path": "/x", "headers": []},
                                                           receive, send)
        except RuntimeError:
            pass
        await invite_holds.drain()
        assert events == ["send started"]
    asyncio.run(go())


class _Recorder:
    """Outermost: notes when the response's last body chunk leaves the app, beside the age checks the spy notes."""

    def __init__(self, app, events):
        self.app, self.events = app, events

    async def __call__(self, scope, receive, send):
        import asyncio

        async def noting(message):
            await asyncio.sleep(0.01)   # a real server's write yields: a send started too early would run here
            await send(message)
            if message.get("type") == "http.response.body" and not message.get("more_body", False):
                self.events.append(f"response {self.status} sent")

        async def status(message):
            if message.get("type") == "http.response.start":
                self.status = message["status"]
            await noting(message)
        self.status = None
        await self.app(scope, receive, status)


def _spy_on_the_age_check(monkeypatch, events):
    real = invite_holds.is_minor_address

    async def spy(*a, **k):
        events.append("age check")
        return await real(*a, **k)
    monkeypatch.setattr(invite_holds, "is_minor_address", spy)


def test_through_the_real_editor_command_route_the_age_check_waits_for_the_whole_response(monkeypatch, _require_mongo):
    """CodeRabbit on #1516 (lead ruling, 15 Nov 2026): the editor command route, which awaits its receipt after the
    invitation code, answers before the age check starts."""
    import httpx
    from test_onboarding_recovery_commands import actor, run_db, setup_app
    from test_workspace_editor_commands import command, source
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
    events = []
    _spy_on_the_age_check(monkeypatch, events)

    async def check(db):
        user = actor()
        app = setup_app(db, user)
        invite_holds.hold_outside_error_handler(app)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_Recorder(app, events)), base_url="http://test") as c:
            version = await source(c, "workspace_invite", user["barn_id"])
            events.clear()
            made = await c.post("/editor-commands/workspace_invite/create", json=command(
                "workspace_invite", user["barn_id"], {"email": "someone@example.com", "role": "horse_owner"}, version,
                request="hold-after-response-1"))
            await invite_holds.drain()
        assert made.status_code == 200, made.text
        assert events == ["response 200 sent", "age check"]
    run_db(check)


def test_an_unhandled_error_sends_its_500_before_the_age_check_starts(monkeypatch, _require_mongo):
    """The 500 for an unhandled error is written by Starlette's ServerErrorMiddleware, outside every user middleware;
    hold_outside_error_handler wraps it too, so the send still waits for that response."""
    import httpx
    from core import audit
    from test_onboarding_recovery_commands import actor, run_db, setup_app
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
    events = []
    _spy_on_the_age_check(monkeypatch, events)

    async def boom(*_a, **_k):
        raise RuntimeError("the audit row could not be written")

    async def check(db):
        user = actor()
        app = setup_app(db, user)
        invite_holds.hold_outside_error_handler(app)
        monkeypatch.setattr(audit, "record", boom)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_Recorder(app, events), raise_app_exceptions=False),
                                     base_url="http://test") as c:
            made = await c.post("/invites", json={"email": "someone@example.com", "role": "horse_owner"})
            await invite_holds.drain()
        assert made.status_code == 500
        assert events == ["response 500 sent", "age check"]
    run_db(check)


def test_the_app_holds_sends_outside_its_error_handler_and_the_inner_holder_steps_aside():
    import asyncio
    import server
    from starlette.middleware.errors import ServerErrorMiddleware
    stack = server.app.build_middleware_stack()
    assert isinstance(stack, invite_holds.SendsAfterResponse) and isinstance(stack.app, ServerErrorMiddleware)

    async def go():
        events = []

        async def the_send():
            events.append("send started")

        async def raw_app(scope, receive, send):
            invite_holds.after_response(the_send())
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"{}", "more_body": False})
            events.append("inner app done")

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            if message["type"] == "http.response.body":
                events.append("body out")
        both = invite_holds.SendsAfterResponse(invite_holds.SendsAfterResponse(raw_app))
        await both({"type": "http", "method": "POST", "path": "/x", "headers": []}, receive, send)
        await invite_holds.drain()
        assert events.count("send started") == 1 and events.index("body out") < events.index("send started")
    asyncio.run(go())


def test_with_both_holders_an_unhandled_errors_500_goes_out_before_the_send_starts():
    """As the app is built: the outer holder, Starlette's ServerErrorMiddleware, then the in-stack holder. The inner one
    steps aside, so its finally cannot start the send before the 500 is written."""
    import asyncio
    from starlette.middleware.errors import ServerErrorMiddleware

    async def go():
        events = []

        async def the_send():
            events.append("send started")

        async def raw_app(scope, receive, send):
            invite_holds.after_response(the_send())
            raise RuntimeError("unhandled")

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            await asyncio.sleep(0.01)   # a real server's write yields: a send started too early would run here
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                events.append("500 out")
        app = invite_holds.SendsAfterResponse(ServerErrorMiddleware(invite_holds.SendsAfterResponse(raw_app)))
        try:
            await app({"type": "http", "method": "POST", "path": "/x", "headers": []}, receive, send)
        except RuntimeError:
            pass
        await invite_holds.drain()
        assert events == ["500 out", "send started"]
    asyncio.run(go())


def test_a_send_that_asks_for_another_send_starts_it():
    """A started send runs outside its request's held list, so a send it asks for is never put in a list already
    released (review of #1537)."""
    import asyncio

    async def go():
        events = []

        async def second():
            events.append("second started")

        async def first():
            events.append("first started")
            invite_holds.after_response(second())

        async def raw_app(scope, receive, send):
            invite_holds.after_response(first())
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"{}", "more_body": False})

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(_message):
            await asyncio.sleep(0)
        await invite_holds.SendsAfterResponse(raw_app)({"type": "http", "method": "POST", "path": "/x", "headers": []},
                                                       receive, send)
        await invite_holds.drain()
        assert events == ["first started", "second started"]
    asyncio.run(go())
