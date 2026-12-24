"""#1588: the disclaimer a person agrees to before a page shows them the emergency vet Authorization Record.

Approved 17 Dec 2026: the full text the first time; the short notice every 30 days after the last agreement; the full
text again after six months (180 days, six 30-day intervals), when the short notice due then is skipped and comes back
30 days later. An agreement needs the box ticked and is recorded against the person with the time, the version, a hash
of the text shown and the IP. In-process, real app; the clock is the module's own."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from core import vet_authorization_disclaimer as disclaimer
from core.auth import create_token

BARN = "vetdisc_barn"
STATUS = "/api/emergency-authorization/disclaimer"
AGREE = "/api/emergency-authorization/disclaimer/agree"
START = datetime(2026, 12, 17, 15, 0, tzinfo=timezone.utc)
DAY = timedelta(days=1)


@pytest.fixture
def clock(monkeypatch):
    now = {"at": START}
    monkeypatch.setattr(disclaimer, "_now", lambda: now["at"])
    return now


@pytest.fixture
def audit(monkeypatch):
    captured = []

    async def record(**kwargs):
        captured.append(kwargs)
        return kwargs

    monkeypatch.setattr("core.audit.record", record)
    monkeypatch.setattr("core.audit.record_required", record)
    return captured


def _person(db, uid, *, role="barn_manager", **extra):
    if not db.barns.find_one({"id": BARN}):
        db.barns.insert_one({"id": BARN, "name": "Disclaimer Barn", "status": "active", "owner_user_id": "vetdisc_owner"})
    db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role,
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                         "birthdate": "1985-01-01", "minor_status": "adult", **extra})
    return {"Authorization": f"Bearer {create_token(uid, role, BARN)}"}


def _agreement(kind, at, *, version=disclaimer.VERSION):
    return {"version": version, "agreed_at": at.isoformat(), "text_sha256": disclaimer.text_sha256(kind), "ip": "203.0.113.9"}


def _shown(client, headers):
    r = client.get(STATUS, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def _agree(client, headers, kind, **override):
    body = {"kind": kind, "version": disclaimer.VERSION, "text_sha256": disclaimer.text_sha256(kind), "agreed": True,
            **override}
    return client.post(AGREE, headers=headers, json=body)


# ------------------------------------------------------------------ the texts

def test_the_texts_are_the_approved_wording():
    full, short = disclaimer.TEXTS[disclaimer.FULL], disclaimer.TEXTS[disclaimer.SHORT]
    assert len(full) == 5 and len(short) == 1
    assert full[0].startswith("This Authorization Record holds the horse owner's own instructions for emergency")
    assert full[-1].endswith("Please confirm agreement and understanding of this disclosure to proceed.")
    assert short[0].startswith("Please confirm agreement and understanding to the following: EquineSync stores")
    assert short[0].endswith("involving users of EquineSync, the platform, or services.")
    assert disclaimer.text_sha256(disclaimer.FULL) != disclaimer.text_sha256(disclaimer.SHORT)
    # The approved wording's typing errors, corrected
    words = " ".join(full + short)
    for corrected in ("from any and all liability, and understands EquineSync is not a party", "and its services",
                      "a horse's care", "the owner's responsibility", "understood by the horse's care providers",
                      "the horse's owner's directives, and is not a party to any contract or agreement"):
        assert corrected in words, corrected


def test_the_version_names_these_exact_words():
    """Changed the words? Change VERSION with them (everyone is then asked for the full text again), then these hashes.
    An agreement counts only to the words it was given to, version or not (the next test)."""
    assert (disclaimer.VERSION, disclaimer.text_sha256(disclaimer.FULL), disclaimer.text_sha256(disclaimer.SHORT)) == (
        "2026-12-17", "5b48f99b3588db467cf071f4f53aa1c61a7041d144aeb1a5378afe78422bd6c0",
        "1d8cdcb5ad47ce5a3ea2fb0956abc0d34910be53401e2b9ec1c5109824cd7d96")


# ------------------------------------------------------------------ the schedule, without the app

def _due(full_at=None, short_at=None, *, now):
    user = {}
    if full_at is not None:
        user[disclaimer.FIELDS[disclaimer.FULL]] = _agreement(disclaimer.FULL, full_at)
    if short_at is not None:
        user[disclaimer.FIELDS[disclaimer.SHORT]] = _agreement(disclaimer.SHORT, short_at)
    return disclaimer.due(user, now)


@pytest.mark.parametrize(("days", "expected"), [
    (0, None), (29, None), (30, "short"), (179, "short"),
    # At 180 days the full text is due again; the short notice due then is skipped.
    (180, "full"), (400, "full"),
])
def test_after_the_full_text_the_short_notice_comes_at_30_days_and_the_full_text_at_180(days, expected):
    assert _due(START, now=START + days * DAY) == expected


@pytest.mark.parametrize(("short_day", "days", "expected"), [
    (30, 59, None), (30, 60, "short"),            # 30 days after the last short notice
    (150, 179, None), (150, 180, "full"),          # the sixth would land on day 180: the full text instead
    (175, 180, "full"),                            # a late short notice doesn't put off the full text
])
def test_the_short_notice_counts_from_the_last_agreement_and_never_puts_off_the_full_text(short_day, days, expected):
    assert _due(START, START + short_day * DAY, now=START + days * DAY) == expected


def test_after_the_full_text_again_the_short_notice_comes_back_30_days_later():
    again = START + 180 * DAY
    assert _due(again, START + 150 * DAY, now=again + 29 * DAY) is None
    assert _due(again, START + 150 * DAY, now=again + 30 * DAY) == "short"


def test_with_no_full_text_agreed_a_short_notice_alone_never_counts():
    assert _due(None, START, now=START + DAY) == "full"


REMOVE = object()


@pytest.mark.parametrize("damage", [
    None, "2026-12-17", ["2026-12-17"], {"version": REMOVE, "agreed_at": REMOVE, "text_sha256": REMOVE, "ip": REMOVE},
    {"agreed_at": REMOVE},
    {"agreed_at": "yesterday"},
    {"agreed_at": 1765983600},
    {"agreed_at": "2026-12-17T15:00:00"},                                   # no time zone
    {"agreed_at": (START + 3 * DAY).isoformat()},                           # after now (START + 2 days)
    {"version": "2026-01-01"},                                              # another version
    {"text_sha256": "0" * 64},                                              # other words
    {"text_sha256": REMOVE},
], ids=["none", "string", "list", "empty", "no-time", "bad-time", "number", "naive", "future", "older-version",
        "other-words", "no-hash"])
def test_an_agreement_that_cant_be_read_or_is_to_other_words_counts_as_none(damage):
    def damaged(kind, at):
        if not isinstance(damage, dict):
            return damage
        entry = {**_agreement(kind, at), **damage}
        return {k: v for k, v in entry.items() if v is not REMOVE}

    now = START + 2 * DAY
    assert disclaimer.due({disclaimer.FIELDS[disclaimer.FULL]: _agreement(disclaimer.FULL, START)}, now) is None
    assert disclaimer.due({disclaimer.FIELDS[disclaimer.FULL]: damaged(disclaimer.FULL, START)}, now) == "full"
    # A short notice that doesn't count either: the full text agreed 31 days ago makes the short notice due.
    full = _agreement(disclaimer.FULL, now - 31 * DAY)
    assert disclaimer.due({disclaimer.FIELDS[disclaimer.FULL]: full,
                           disclaimer.FIELDS[disclaimer.SHORT]: _agreement(disclaimer.SHORT, START)}, now) is None
    assert disclaimer.due({disclaimer.FIELDS[disclaimer.FULL]: full,
                           disclaimer.FIELDS[disclaimer.SHORT]: damaged(disclaimer.SHORT, START)}, now) == "short"


# ------------------------------------------------------------------ the routes

def test_signed_out_there_is_nothing_to_read_or_agree_to(client, isolated_app_database):
    assert client.get(STATUS).status_code == 401
    assert client.post(AGREE, json={"kind": "full", "version": disclaimer.VERSION, "text_sha256": "x",
                                    "agreed": True}).status_code == 401


def test_the_first_time_the_full_text_is_shown(client, isolated_app_database, clock):
    shown = _shown(client, _person(isolated_app_database, "vetdisc_first"))
    assert shown == {"due": "full", "version": disclaimer.VERSION, "paragraphs": list(disclaimer.TEXTS["full"]),
                     "text_sha256": disclaimer.text_sha256("full")}


def test_agreeing_records_the_text_the_time_and_the_ip_and_nothing_is_due(client, isolated_app_database, clock, audit):
    db = isolated_app_database
    headers = _person(db, "vetdisc_agree")
    r = _agree(client, headers, "full")
    assert r.status_code == 200, r.text
    assert r.json() == {"due": None, "version": disclaimer.VERSION, "paragraphs": [], "text_sha256": None}
    row = db.users.find_one({"id": "vetdisc_agree"})
    assert row["emergency_vet_disclaimer_full"] == {"version": disclaimer.VERSION, "agreed_at": START.isoformat(),
                                                    "text_sha256": disclaimer.text_sha256("full"), "ip": "testclient"}
    assert "emergency_vet_disclaimer_short" not in row
    assert _shown(client, headers)["due"] is None
    agreed = [c for c in audit if c.get("action") == "safeguarding.vet_disclaimer_agreed"]
    assert len(agreed) == 1
    assert agreed[0]["metadata"] == {"kind": "full", "version": disclaimer.VERSION, "was_due": "full"}
    assert agreed[0]["resource_id"] == "vetdisc_agree"


def test_an_agreement_whose_audit_row_cant_be_stored_is_not_recorded(client, isolated_app_database, clock, monkeypatch):
    from core.audit import AuditUnavailable

    async def unavailable(**kwargs):
        raise AuditUnavailable(kwargs["action"])

    monkeypatch.setattr("core.audit.record_required", unavailable)
    db = isolated_app_database
    headers = _person(db, "vetdisc_no_audit")
    r = _agree(client, headers, "full")
    assert r.status_code == 503 and r.json()["detail"]["code"] == "audit_unavailable"
    assert "emergency_vet_disclaimer_full" not in db.users.find_one({"id": "vetdisc_no_audit"})
    assert _shown(client, headers)["due"] == "full"


def test_a_year_of_notices_through_the_routes(client, isolated_app_database, clock):
    db = isolated_app_database
    headers = _person(db, "vetdisc_year")
    assert _agree(client, headers, "full").status_code == 200
    for month in range(1, 6):                                    # days 30, 60, 90, 120, 150: the short notice
        clock["at"] = START + (30 * month - 1) * DAY
        assert _shown(client, headers)["due"] is None
        clock["at"] = START + 30 * month * DAY
        shown = _shown(client, headers)
        assert shown["due"] == "short" and shown["paragraphs"] == list(disclaimer.TEXTS["short"])
        assert _agree(client, headers, "short").status_code == 200
    clock["at"] = START + 180 * DAY                              # day 180: the full text, not the short notice
    assert _shown(client, headers)["due"] == "full"
    refused = _agree(client, headers, "short")
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "full_disclaimer_due"
    assert db.users.find_one({"id": "vetdisc_year"})["emergency_vet_disclaimer_short"]["agreed_at"] == (
        (START + 150 * DAY).isoformat())                         # the refusal wrote nothing
    assert _agree(client, headers, "full").status_code == 200
    clock["at"] = START + 209 * DAY
    assert _shown(client, headers)["due"] is None
    clock["at"] = START + 210 * DAY
    assert _shown(client, headers)["due"] == "short"


@pytest.mark.parametrize(("override", "status", "code"), [
    ({"agreed": False}, 422, "disclaimer_not_agreed"),
    ({"version": "2026-01-01"}, 409, "disclaimer_changed"),
    ({"text_sha256": disclaimer.text_sha256("short")}, 409, "disclaimer_changed"),   # the hash of another text
    ({"kind": "short"}, 409, "full_disclaimer_due"),
], ids=["box-unticked", "another-version", "another-text", "short-for-full"])
def test_a_refused_agreement_records_nothing(client, isolated_app_database, clock, audit, request, override, status, code):
    db = isolated_app_database
    uid = f"vetdisc_refused_{request.node.callspec.id}"
    headers = _person(db, uid)
    kind = override.get("kind", "full")
    body = {"text_sha256": disclaimer.text_sha256(kind), **{k: v for k, v in override.items() if k != "kind"}}
    r = _agree(client, headers, kind, **body)
    assert r.status_code == status, r.text
    assert r.json()["detail"]["code"] == code
    row = db.users.find_one({"id": uid})
    assert "emergency_vet_disclaimer_full" not in row and "emergency_vet_disclaimer_short" not in row
    assert not [c for c in audit if c.get("action") == "safeguarding.vet_disclaimer_agreed"]
    assert _shown(client, headers)["due"] == "full"


@pytest.mark.parametrize("body", [
    {}, {"kind": "full"},
    {"kind": "full", "version": disclaimer.VERSION, "text_sha256": disclaimer.text_sha256("full")},     # no box
    {"kind": "full", "version": disclaimer.VERSION, "text_sha256": disclaimer.text_sha256("full"), "agreed": "true"},
    {"kind": "full", "version": disclaimer.VERSION, "text_sha256": disclaimer.text_sha256("full"), "agreed": 1},
    {"kind": "both", "version": disclaimer.VERSION, "text_sha256": disclaimer.text_sha256("full"), "agreed": True},
], ids=["empty", "kind-only", "no-box", "box-string", "box-number", "unknown-kind"])
def test_the_box_must_be_exactly_true_and_the_request_complete(client, isolated_app_database, clock, request, body):
    db = isolated_app_database
    uid = f"vetdisc_shape_{request.node.callspec.id}"
    headers = _person(db, uid)
    assert client.post(AGREE, headers=headers, json=body).status_code == 422
    assert "emergency_vet_disclaimer_full" not in db.users.find_one({"id": uid})


def test_a_short_notice_agreed_before_it_is_due_only_moves_its_own_clock(client, isolated_app_database, clock):
    headers = _person(isolated_app_database, "vetdisc_early")
    assert _agree(client, headers, "full").status_code == 200
    clock["at"] = START + 10 * DAY
    assert _agree(client, headers, "short").status_code == 200
    clock["at"] = START + 39 * DAY
    assert _shown(client, headers)["due"] is None
    clock["at"] = START + 40 * DAY
    assert _shown(client, headers)["due"] == "short"


def test_the_full_text_agreed_when_the_short_notice_is_due_restarts_both_clocks(client, isolated_app_database, clock):
    headers = _person(isolated_app_database, "vetdisc_full_for_short")
    assert _agree(client, headers, "full").status_code == 200
    clock["at"] = START + 30 * DAY
    assert _shown(client, headers)["due"] == "short"
    assert _agree(client, headers, "full").status_code == 200
    clock["at"] = START + 59 * DAY
    assert _shown(client, headers)["due"] is None
    clock["at"] = START + 60 * DAY
    assert _shown(client, headers)["due"] == "short"
    clock["at"] = START + 209 * DAY
    assert _shown(client, headers)["due"] == "short"
    clock["at"] = START + 210 * DAY
    assert _shown(client, headers)["due"] == "full"


def test_an_agreement_to_an_earlier_version_asks_for_the_full_text_again(client, isolated_app_database, clock):
    headers = _person(isolated_app_database, "vetdisc_older",
                      emergency_vet_disclaimer_full=_agreement("full", START - DAY, version="2026-01-01"))
    assert _shown(client, headers)["due"] == "full"


# ------------------------------------------------------------------ where the record goes

def test_the_agreements_are_secret_fields_returned_only_by_the_persons_own_export(client, isolated_app_database, clock):
    from core.account_lifecycle import _account_export_row
    from core.helpers import USER_SECRET_FIELDS, _user_safe

    db = isolated_app_database
    headers = _person(db, "vetdisc_secret")
    assert _agree(client, headers, "full").status_code == 200
    clock["at"] = START + 30 * DAY
    assert _agree(client, headers, "short").status_code == 200
    me = client.get("/api/auth/me", headers=headers)
    assert me.status_code == 200
    assert "emergency_vet_disclaimer" not in me.text and "testclient" not in me.text
    row = db.users.find_one({"id": "vetdisc_secret"}, {"_id": 0})
    for kind, field in disclaimer.FIELDS.items():
        assert field in USER_SECRET_FIELDS and field not in _user_safe(row)
        assert _account_export_row(row)[field] == row[field]
        assert set(row[field]) == {"version", "agreed_at", "text_sha256", "ip"}
        assert row[field]["text_sha256"] == disclaimer.text_sha256(kind)


def test_support_never_sees_an_agreement_and_its_evidence_script_forbids_it(monkeypatch):
    import pathlib
    from core import platform_assist
    row = {"id": "u1", "email": "who@example.com", **{f: {"ip": "203.0.113.9"} for f in disclaimer.FIELDS.values()}}
    assert platform_assist.scrub(row) == {"id": "u1", "email": "who@example.com"}
    monkeypatch.syspath_prepend(str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))
    import apg_p01a_staging_specimens as specimens
    assert set(disclaimer.FIELDS.values()) <= specimens.FORBIDDEN_RESPONSE_KEYS
