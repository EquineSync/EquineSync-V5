"""FD-2026-09-20-03, Requirement B: the minor recipient rule carried into
every email and SMS delivery path.

Acceptance (the directive): for email and SMS separately, a 13 to 17
recipient is delivered with a guardian copy; unknown age is held; no
deliverable guardian gives held_guardian_undeliverable; a restriction is
refused pre-delivery; an allowlisted notice bypasses the guardian copy and a
non-allowlisted one does not. Plus the source scan: every mailer or Twilio
call site with user-addressed recipients goes through the chokepoint.
"""
from __future__ import annotations

import asyncio
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List

os.environ.setdefault("MONGO_URL", "mongodb" + "://127.0.0.1:27017/?serverSelectionTimeoutMS=3000")
os.environ.setdefault("DB_NAME", "test_database")
BACKEND = Path(__file__).resolve().parents[1]
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from test_minor_messaging_rules import ADMIN, TRAINER, _backlog_client, _db, _messages_client  # noqa: E402
from core import minor_communication as mc  # noqa: E402
import notifications  # noqa: E402

AUNT = {"id": "aunt-1", "role": "parent", "barn_id": "barn-1", "full_name": "Aunt"}


def _capture(monkeypatch) -> List[Dict[str, Any]]:
    captured: List[Dict[str, Any]] = []

    async def record(**kwargs):
        captured.append(kwargs)

    monkeypatch.setattr("core.audit.record", record)
    return captured


def _seed(db):
    db.users.rows += [
        {"id": "teen-1", "role": "rider", "barn_id": "barn-1", "email": "teen@x.test"},
        {"id": "kid-1", "role": "rider", "barn_id": "barn-1", "email": "kid@x.test"},
        {"id": "mystery-1", "role": "rider", "barn_id": "barn-1", "email": "mystery@x.test"},
        {"id": "grown-1", "role": "rider", "barn_id": "barn-1", "email": "grown@x.test"},
        {"id": "aunt-1", "role": "parent", "barn_id": "barn-1", "email": "aunt@x.test"},
        {"id": "mom-1", "role": "parent", "barn_id": "barn-1", "email": "mom@x.test"},
        {"id": "dad-1", "role": "parent", "barn_id": "barn-1", "email": "dad@x.test"},
        {"id": "uncle-1", "role": "parent", "barn_id": "barn-1", "email": "uncle@x.test"},
        {"id": "admin-1", "role": "admin", "barn_id": "barn-1", "email": "ada@x.test", "full_name": "Ada"},
        {"id": "trainer-1", "role": "trainer", "barn_id": "barn-1", "email": "t@x.test", "full_name": "Tess"},
    ]
    db.notification_preferences.rows += [
        {"user_id": "teen-1", "sms_enabled": True, "sms_consent_status": "opted_in", "sms_phone_number": "+15550000001"},
        {"user_id": "aunt-1", "sms_enabled": True, "sms_consent_status": "opted_in", "sms_phone_number": "+15550000002"},
        {"user_id": "dad-1", "sms_enabled": True, "sms_consent_status": "opted_in", "sms_phone_number": "+15550000003"},
        {"user_id": "mom-1", "sms_enabled": True, "sms_consent_status": "opted_out", "sms_phone_number": "+15550000004"},
        {"user_id": "kid-1", "sms_enabled": True, "sms_consent_status": "opted_in", "sms_phone_number": "+15550000005"},
    ]
    return db


def _resolve(db, channel, ids, **kw):
    return asyncio.run(mc.resolve_delivery_recipients(
        db, channel=channel, recipient_user_ids=ids, source={"kind": "message", "id": "m-1"}, **kw))


def _delivered(result):
    return [(d["user_id"], d["as"]) for d in result["deliveries"]]


def _held(result):
    return {h["user_id"]: h["reason"] for h in result["held"]}


# ---------------------------------------------------------------- email

def test_email_13_to_17_is_delivered_with_the_guardian_copied(monkeypatch):
    _capture(monkeypatch)
    r = _resolve(_seed(_db()), "email", ["teen-1", "grown-1"])
    assert _delivered(r) == [("aunt-1", "guardian_copy"), ("teen-1", "recipient"), ("grown-1", "recipient")]
    assert r["held"] == []
    assert r["policy"]["policy_version"] == "FD-2026-09-20-03" and r["policy"]["channel"] == "email"
    assert r["policy"]["guardian_copies_added"] == ["aunt-1"]
    assert "address" not in str(r["policy"])
    assert r["deliveries"][1]["address"] == "teen@x.test"


def test_email_under_13_and_unknown_age_are_held_and_guardians_stand_in(monkeypatch):
    _capture(monkeypatch)
    r = _resolve(_seed(_db()), "email", ["kid-1", "mystery-1"])
    assert _delivered(r) == [("mom-1", "guardian_in_place"), ("dad-1", "guardian_in_place"), ("uncle-1", "guardian_in_place")]
    assert _held(r) == {"kid-1": "held_minor_rule", "mystery-1": "held_minor_rule"}


def test_email_no_deliverable_guardian_holds_the_minor(monkeypatch):
    captured = _capture(monkeypatch)
    db = _seed(_db())
    db.users.rows = [u for u in db.users.rows if u["id"] != "aunt-1"] + [{"id": "aunt-1", "role": "parent", "barn_id": "barn-1"}]
    r = _resolve(db, "email", ["teen-1"])
    assert r["deliveries"] == []
    assert _held(r) == {"teen-1": "held_guardian_undeliverable"}
    resolved_audit = [c for c in captured if c["action"] == "minor_communication.delivery_resolved"]
    assert resolved_audit and resolved_audit[-1]["metadata"]["held_reasons"] == ["held_guardian_undeliverable"]
    assert "teen@x.test" not in str(resolved_audit[-1]["metadata"])


def test_email_restricted_pair_is_refused_before_delivery(monkeypatch):
    _capture(monkeypatch)
    db = _seed(_db())
    db.minor_contact_restrictions.rows.append({"id": "mcr-1", "student_profile_id": "sp-teen", "guardian_user_id": "aunt-1",
                                               "scope": "adult", "adult_user_id": "trainer-1", "barn_id": "barn-1",
                                               "status": "active"})
    r = _resolve(db, "email", ["teen-1"], actor_user=TRAINER)
    assert r["deliveries"] == [] and _held(r) == {"teen-1": "guardian_contact_restriction"}
    # another adult is unaffected
    ok = _resolve(db, "email", ["teen-1"], actor_user=ADMIN)
    assert ("teen-1", "recipient") in _delivered(ok)


def test_email_allowlisted_notice_reaches_the_teen_alone_but_a_plain_template_does_not(monkeypatch):
    _capture(monkeypatch)
    db = _seed(_db())
    notice = _resolve(db, "email", ["teen-1"], template="verify_email")
    assert _delivered(notice) == [("teen-1", "recipient")] and notice["policy"]["notice_allowlisted"] is True
    plain = _resolve(db, "email", ["teen-1"], template="newsletter")
    assert _delivered(plain) == [("aunt-1", "guardian_copy"), ("teen-1", "recipient")]
    # an allowlisted notice never reaches an under-13 or unknown-age recipient alone
    kid = _resolve(db, "email", ["kid-1"], template="verify_email")
    assert ("kid-1", "recipient") not in _delivered(kid) and _held(kid) == {"kid-1": "held_minor_rule"}


# ---------------------------------------------------------------- sms

def test_sms_13_to_17_is_delivered_with_the_guardian_copied_by_phone(monkeypatch):
    _capture(monkeypatch)
    r = _resolve(_seed(_db()), "sms", ["teen-1"])
    assert _delivered(r) == [("aunt-1", "guardian_copy"), ("teen-1", "recipient")]
    assert {d["address"] for d in r["deliveries"]} == {"+15550000001", "+15550000002"}


def test_sms_under_13_goes_to_the_opted_in_guardian_only_and_opted_out_ones_are_skipped(monkeypatch):
    _capture(monkeypatch)
    r = _resolve(_seed(_db()), "sms", ["kid-1"])
    assert _delivered(r) == [("dad-1", "guardian_in_place")]  # mom opted out
    assert _held(r) == {"kid-1": "held_minor_rule"}


def test_sms_no_opted_in_guardian_holds_the_minor(monkeypatch):
    _capture(monkeypatch)
    db = _seed(_db())
    for p in db.notification_preferences.rows:
        if p["user_id"] == "aunt-1":
            p["sms_consent_status"] = "opted_out"
    r = _resolve(db, "sms", ["teen-1"])
    assert r["deliveries"] == [] and _held(r) == {"teen-1": "held_guardian_undeliverable"}


def test_sms_restriction_and_notice_rules_match_email(monkeypatch):
    _capture(monkeypatch)
    db = _seed(_db())
    db.minor_contact_restrictions.rows.append({"id": "mcr-1", "student_profile_id": "sp-teen", "guardian_user_id": "aunt-1",
                                               "scope": "organization", "adult_user_id": None, "barn_id": "barn-1",
                                               "status": "active"})
    assert _held(_resolve(db, "sms", ["teen-1"], actor_user=ADMIN)) == {"teen-1": "guardian_contact_restriction"}
    notice = _resolve(db, "sms", ["teen-1"], template="sms_privacy_safe_proof")
    assert _delivered(notice) == [("teen-1", "recipient")]


# ---------------------------------------------------------------- the paths

def test_the_dispatcher_sends_email_only_through_the_chokepoint_and_records_the_policy(monkeypatch):
    _capture(monkeypatch)
    db = _seed(_db())
    # a horse owned by the under-13: the medication event reaches the owner by email
    db.users.rows.append({"id": "kid-1-dup-guard", "role": "parent", "barn_id": "barn-1"})
    db.users.rows = [u for u in db.users.rows if u["id"] != "kid-1"] + [
        {"id": "kid-1", "role": "horse_owner", "barn_id": "barn-1", "email": "kid@x.test"}]
    db.horses.rows.append({"id": "h-1", "barn_id": "barn-1", "owner_id": "kid-1"})
    sent = []
    mailer = {"send": lambda **kw: sent.append(kw)}
    # task.skipped × medication is on the default email rules
    event = {"id": "ev-1", "event_type": "task.skipped", "category": "medication", "barn_id": "barn-1",
             "subject_horse_ids": ["h-1"], "actor_user_id": "trainer-1", "payload_snapshot": {"title": "Bute"}}
    db.task_events.rows.append(dict(event))
    asyncio.run(notifications._dispatch_event(db, event, mailer))
    addresses = sorted(s["to"] for s in sent)
    assert "kid@x.test" not in addresses            # under 13: never emailed alone
    assert {"mom@x.test", "dad@x.test"} <= set(addresses)  # guardians in the minor's place
    stored = db.task_events.rows[0]
    assert stored["delivery_recipient_policy"]["policy_version"] == "FD-2026-09-20-03"
    assert stored["delivery_recipient_policy"]["template"] == "task_event_notice"
    assert any(h["user_id"] == "kid-1" and h["reason"] == "held_minor_rule" for h in stored["delivery_recipient_policy"]["held"])


# ---------------------------------------------------------------- Directive 19 findings (staging proof, 20 Sep 2026)

def test_a_guardian_who_is_also_a_listed_recipient_is_delivered_once_and_never_held(monkeypatch):
    """F-19-4 (E1 on staging): the guardian was both a participant and the copy
    target and the record listed them as delivered *and* held_no_address."""
    _capture(monkeypatch)
    r = _resolve(_seed(_db()), "email", ["teen-1", "aunt-1"])
    assert _delivered(r) == [("aunt-1", "guardian_copy"), ("teen-1", "recipient")]
    assert r["held"] == []
    assert r["policy"]["guardians_copied"] == ["aunt-1"]
    assert r["policy"]["applied"][0]["outcome"] == "delivered_with_guardian_copy"
    # the other order: the guardian delivered first as a plain recipient still counts as the copy
    r2 = _resolve(_seed(_db()), "email", ["aunt-1", "teen-1"])
    assert _delivered(r2) == [("aunt-1", "recipient"), ("teen-1", "recipient")]
    assert r2["held"] == [] and r2["policy"]["applied"][0]["guardian_copies"] == ["aunt-1"]


def test_sms_minor_without_a_preference_is_held_and_the_outcome_says_so(monkeypatch):
    """F-19-4 (S1 on staging): the guardian's SMS went, the minor had no
    preference; the outcome read delivered_with_guardian_copy anyway."""
    _capture(monkeypatch)
    db = _seed(_db())
    db.notification_preferences.rows = [p for p in db.notification_preferences.rows if p["user_id"] != "teen-1"]
    r = _resolve(db, "sms", ["teen-1"])
    assert _delivered(r) == [("aunt-1", "guardian_copy")]
    assert _held(r) == {"teen-1": "held_no_address"}
    applied = r["policy"]["applied"][0]
    assert applied["outcome"] == "held_no_address" and applied["guardian_copies"] == ["aunt-1"]
    assert r["policy"]["delivered_user_ids"] == ["aunt-1"]


def test_two_users_sharing_an_address_are_delivered_once_under_their_own_reason(monkeypatch):
    _capture(monkeypatch)
    db = _seed(_db())
    # An adult rider: since FF-04-R008 a rider with no age at all is unknown age and held for that instead.
    db.users.rows.append({"id": "grown-2", "role": "rider", "barn_id": "barn-1", "email": "GROWN@x.test",
                          "minor_status": "adult"})
    r = _resolve(db, "email", ["grown-1", "grown-2"])
    assert _delivered(r) == [("grown-1", "recipient")]
    assert _held(r) == {"grown-2": "held_duplicate_address"}


def test_the_dispatcher_reaches_a_minor_owner_by_the_horse_not_by_the_role(monkeypatch):
    """F-19-2 (D1 on staging): the owner audience filtered on role horse_owner,
    so a rider-role minor who owns a horse never became a candidate."""
    _capture(monkeypatch)
    db = _seed(_db())
    db.horses.rows.append({"id": "h-2", "barn_id": "barn-1", "owner_id": "teen-1"})
    sent = []
    mailer = {"send": lambda **kw: sent.append(kw)}
    event = {"id": "ev-2", "event_type": "task.skipped", "category": "medication", "barn_id": "barn-1",
             "subject_horse_ids": ["h-2"], "actor_user_id": "trainer-1", "payload_snapshot": {"title": "Bute"}}
    db.task_events.rows.append(dict(event))
    asyncio.run(notifications._dispatch_event(db, event, mailer))
    assert "teen@x.test" in {s["to"] for s in sent}  # an allowlisted notice may reach a 13 to 17 owner alone
    stored = db.task_events.rows[0]["delivery_recipient_policy"]
    assert [a["user_id"] for a in stored["applied"]] == ["teen-1"]
    assert stored["applied"][0]["outcome"] == "notice_allowlisted" and stored["held"] == []


def test_a_minor_co_owner_is_reached_only_through_the_same_delivery_rules(monkeypatch):
    """C91 with C103: a co-owner is a candidate like any owner, and the chokepoint still decides for a minor."""
    _capture(monkeypatch)
    db = _seed(_db())
    db.horses.rows.append({"id": "h-3", "barn_id": "barn-1", "owner_id": "grown-1", "secondary_owner_ids": ["teen-1"]})
    sent = []
    mailer = {"send": lambda **kw: sent.append(kw)}
    event = {"id": "ev-3", "event_type": "task.skipped", "category": "medication", "barn_id": "barn-1",
             "subject_horse_ids": ["h-3"], "actor_user_id": "trainer-1", "payload_snapshot": {"title": "Bute"}}
    db.task_events.rows.append(dict(event))
    asyncio.run(notifications._dispatch_event(db, event, mailer))
    stored = db.task_events.rows[0]["delivery_recipient_policy"]
    assert [(a["user_id"], a["outcome"]) for a in stored["applied"]] == [("teen-1", "notice_allowlisted")]
    assert stored["held"] == [] and {"teen@x.test"} <= {s["to"] for s in sent}


def test_messages_and_group_records_carry_the_delivery_policy_beside_the_recipient_policy(monkeypatch):
    _capture(monkeypatch)
    db = _seed(_db())
    r = _messages_client(db, TRAINER).post("/api/messages", json={
        "to_user_id": "teen-1", "subject": "Show entry", "body": "Entries close Friday",
        "participant_user_ids": ["teen-1", "aunt-1"], "guardian_user_ids": ["aunt-1"], "student_profile_id": "sp-teen"})
    assert r.status_code == 200, r.text
    row = db.messages.rows[0]
    assert set(row["delivery_recipient_policy"]) == {"email", "sms"}
    assert row["delivery_recipient_policy"]["email"]["guardians_copied"] == ["aunt-1"]  # aunt was already a recipient
    assert "delivery_recipient_policy" not in r.json()  # private on the wire, like minor_recipient_policy
    g = _backlog_client(db, TRAINER).post("/api/feature-modules/group-messaging/records", json={
        "data": {"title": "Barn news", "subject": "Barn news", "body": "Turnout moves to 7am.",
                 "recipient_user_ids": ["kid-1", "grown-1"], "status": "sent"}})
    assert g.status_code == 200, g.text
    rec = g.json().get("data") or g.json()
    assert rec["delivery_state"] == "logged_and_held"
    assert rec["delivery_recipient_policy"]["email"]["policy_version"] == "FD-2026-09-20-03"
    # the audience rule already replaced the under-13 with the guardians; the
    # delivery policy then covers the rewritten audience
    assert rec["minor_recipient_policy"]["held_from_user_ids"] == ["kid-1"]
    assert set(rec["delivery_recipient_policy"]["email"]["delivered_user_ids"]) >= {"mom-1", "dad-1", "grown-1"}
    assert "kid-1" not in rec["delivery_recipient_policy"]["email"]["delivered_user_ids"]


# ---------------------------------------------------------------- source scan

_SEND_PATTERNS = re.compile(r'send_email\(|mailer_send\(|mailer\["send"\]\(|Messages\.json|resend\.Emails\.send')
# Every file that may hand an address to Resend or Twilio, with why.
KNOWN_DELIVERY_CALL_SITES = {
    "mailer.py": "sink: the Resend call itself, no recipient choice",
    "notifications.py": "chokepoint: the dispatcher resolves recipients through resolve_delivery_recipients; the SMS proof route sends the founder's privacy-safe proof text",
    "owner_digest.py": "chokepoint: the daily digest and weekly recap resolve the owner through resolve_delivery_recipients",
    "routes/auth.py": "notices: verify_email, email_verified_app_download, password_reset to the account holder",
    "routes/invites.py": "notice: onboarding_invite to the invitee",
    "routes/student_guardians.py": "notice: onboarding_invite to a guardian",
    "routes/reports.py": "notice: onboarding_nudge to a facility admin",
    "core/provider_kyc.py": "notice: provider_kyc_notice to a provider",
    "routes/billing.py": "chokepoint: the barn invoice sent notice to an owner resolves through resolve_delivery_recipients under the barn's name (founder notes 30 Sep 2026)",
    "routes/service_provider_payments.py": "chokepoint: invoice-created notices and payment reminders to an owner resolve through resolve_delivery_recipients under the provider's name (FD-2026-09-28-38 item 5)",
    "routes/provider_care_reminders.py": "chokepoint: care reminders to an owner resolve through resolve_delivery_recipients under the provider's name (FD-2026-09-28-38 item 4)",
    "routes/provider_client_requests.py": "chokepoint: the client-request email to a known owner resolves through resolve_delivery_recipients; the signup link to an address with no account is the allowlisted provider_client_request_signup notice (FD-2026-09-28-38 item 3)",
    "services/subscription_email_dispatcher.py": "notice: subscription_lifecycle to the account holder",
    "core/document_handoff_notices.py": "chokepoint: a document handoff's email to each named recipient (FF-26-R006) resolves through resolve_delivery_recipients, with their email switch honoured",
    "core/tack_loans.py": "chokepoint: loan notices (FF-25-R008) email only people whose notification settings ask for tack_loan events, resolved through resolve_delivery_recipients",
    "core/guardian_first_joins.py": "chokepoint: the join ask to each guardian who counts goes through minor_communication.notice_addresses, which with C47 on resolves through resolve_delivery_recipients; its template is not on NOTICE_TEMPLATE_ALLOWLIST",
}


def test_every_delivery_call_site_is_a_notice_on_the_allowlist_or_goes_through_the_chokepoint():
    hits: Dict[str, List[int]] = {}
    for path in BACKEND.rglob("*.py"):
        rel = path.relative_to(BACKEND).as_posix()
        if rel.startswith("tests/") or "__pycache__" in rel or rel.startswith("scripts/"):
            continue
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if _SEND_PATTERNS.search(line) and not line.strip().startswith(("def ", "async def ", "#")):
                hits.setdefault(rel, []).append(n)
    unknown = sorted(set(hits) - set(KNOWN_DELIVERY_CALL_SITES))
    assert not unknown, f"new email or SMS call sites must go through resolve_delivery_recipients or be an allowlisted notice: {unknown} {hits}"
    for rel, why in KNOWN_DELIVERY_CALL_SITES.items():
        text = (BACKEND / rel).read_text(encoding="utf-8")
        if why.startswith("notice"):
            templates = set(re.findall(r'template="([a-z_]+)"', text))
            assert templates <= mc.NOTICE_TEMPLATE_ALLOWLIST or rel in ("core/provider_kyc.py", "services/subscription_email_dispatcher.py"), (rel, templates)
        if why.startswith("chokepoint"):
            assert "resolve_delivery_recipients" in text
    dispatcher = (BACKEND / "notifications.py").read_text(encoding="utf-8")
    assert 'template="task_event_notice"' in dispatcher and "task_event_notice" in mc.NOTICE_TEMPLATE_ALLOWLIST


def test_group_messaging_stays_logged_and_held_and_docs_record_the_requirement():
    from routes import backlog
    assert backlog.GROUP_MESSAGE_DELIVERY_STATE_HELD == "logged_and_held"
    rules = (BACKEND.parent / "docs" / "MINOR_MESSAGING_RULES.md").read_text(encoding="utf-8")
    for needle in ("resolve_delivery_recipients", "held_guardian_undeliverable", "NOTICE_TEMPLATE_ALLOWLIST",
                   "delivery_recipient_policy", "FD-2026-09-20-03"):
        assert needle in rules, needle
    legal = (BACKEND.parent / "docs" / "LEGAL_PAGES.md").read_text(encoding="utf-8")
    assert "stop" in legal.lower() and "guardian" in legal.lower()
    assert "SafeSport" not in legal and "MAAPP" not in legal
    trace = (BACKEND.parent / "docs" / "SAFEGUARDING_COMMUNICATION_TRACEABILITY.md").read_text(encoding="utf-8")
    for needle in ("FD-2026-09-09-16", "FD-2026-09-20-02", "FD-2026-09-20-03", "BN5-C", "§27", "§29", "§31",
                   "test_minor_contact_restrictions.py", "test_minor_delivery_recipient_rules.py", "makes no claim"):
        assert needle in trace, needle


def test_the_owner_digest_goes_through_the_chokepoint(monkeypatch):
    _capture(monkeypatch)
    from owner_digest import send_digest_to_owner
    db = _seed(_db())
    payload = {"horse_count": 1, "sections": [{"horse_name": "Valencia"}], "for_date": "2026-09-20", "updates_count": 1}

    async def fake_build(db_, owner_user_id, now=None):
        return payload

    monkeypatch.setattr("owner_digest.build_digest_for_owner", fake_build)
    monkeypatch.setattr("owner_digest.render_digest_html", lambda p, app_base_url="": "<p>x</p>")
    monkeypatch.setattr("owner_digest.render_digest_text", lambda p: "x")
    sent = []
    mailer = {"send": lambda **kw: sent.append(kw) or {"status": "sent"}}
    # a 13 to 17 owner: delivered with the guardian copied
    out = asyncio.run(send_digest_to_owner(db, mailer, "teen-1"))
    assert out.get("sent") is not False and sorted(s["to"] for s in sent) == ["aunt@x.test", "teen@x.test"]
    # an under-13 owner whose guardians have no email: held, nothing sent
    sent.clear()
    db.users.rows = [u for u in db.users.rows if u["id"] not in ("mom-1", "dad-1")]
    held = asyncio.run(send_digest_to_owner(db, mailer, "kid-1"))
    assert held == {"sent": False, "reason": "held_guardian_undeliverable", "delivery_recipient_policy": held["delivery_recipient_policy"]}
    assert sent == []


def test_an_async_mailer_is_actually_awaited_by_the_dispatcher_and_the_digest(monkeypatch):
    """Directive 19 finding: mailer.send is async and was called without await
    since the V5 import, so nothing ever left. Both paths now await it."""
    _capture(monkeypatch)
    db = _seed(_db())
    db.users.rows = [u for u in db.users.rows if u["id"] != "kid-1"] + [
        {"id": "kid-1", "role": "horse_owner", "barn_id": "barn-1", "email": "kid@x.test"}]
    db.horses.rows.append({"id": "h-1", "barn_id": "barn-1", "owner_id": "kid-1"})
    sent = []

    async def send(**kw):
        sent.append(kw["to"])
        return {"status": "sent"}

    event = {"id": "ev-2", "event_type": "task.skipped", "category": "medication", "barn_id": "barn-1",
             "subject_horse_ids": ["h-1"], "actor_user_id": "trainer-1", "payload_snapshot": {"title": "Bute"}}
    db.task_events.rows.append(dict(event))
    asyncio.run(notifications._dispatch_event(db, event, {"send": send}))
    assert {"mom@x.test", "dad@x.test"} <= set(sent)

    from owner_digest import send_digest_to_owner
    monkeypatch.setattr("owner_digest.build_digest_for_owner", lambda db_, owner_user_id, now=None: _coro(
        {"horse_count": 1, "sections": [{"horse_name": "V"}], "for_date": "2026-09-20", "updates_count": 1}))
    monkeypatch.setattr("owner_digest.render_digest_html", lambda p, app_base_url="": "<p>x</p>")
    monkeypatch.setattr("owner_digest.render_digest_text", lambda p: "x")
    sent.clear()
    out = asyncio.run(send_digest_to_owner(db, {"send": send}, "teen-1"))
    assert out.get("sent") is not False and sorted(sent) == ["aunt@x.test", "teen@x.test"]


async def _coro(value):
    return value
