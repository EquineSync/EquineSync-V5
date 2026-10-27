"""FF-45-R006: the read-only pilot-close scorecard (core/pilot_close_scorecard.py),
behind PROVIDER_FEATURES=pilot_scorecard. Founder decisions 27 Oct 2026, A12 = B11.
Real application, normal JWT, test DB; the privileged session is stubbed."""
import pytest

from core import pilot_close_scorecard as scorecard
from core import privileged_session
from core.auth import create_token

BARN = "psc-barn"
STAFF, SUPPORT, OWNER = "psc-staff", "psc-support", "psc-owner"
ROLES = {STAFF: "admin", SUPPORT: "admin", OWNER: "horse_owner"}
PLATFORM = {STAFF: "platform_admin", SUPPORT: "support_admin"}
URL = "/api/admin/pilot-close-scorecard"


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "pilot_scorecard")
    monkeypatch.setattr(privileged_session, "enforce", lambda user: {"ok": True})
    monkeypatch.setattr(privileged_session, "touch_activity", lambda user, db=None: None)


def h(uid):
    return {"Authorization": "Bearer " + create_token(uid, ROLES[uid], BARN), "X-Active-Barn": BARN}


def seed(db):
    db.barns.insert_one({"id": BARN, "name": "Pilot barn", "status": "active"})
    for uid, role in ROLES.items():
        row = {"id": uid, "barn_id": BARN, "role": role, "full_name": uid.title(), "email": uid + "@example.invalid",
               "email_verified": True, "account_status": "active", "role_status": "active"}
        if uid in PLATFORM:
            row["platform_role"] = PLATFORM[uid]
        db.users.insert_one(row)
        db.account_memberships.insert_one({"id": f"m-{uid}", "user_id": uid, "account_id": BARN, "barn_id": BARN,
                                           "account_type": "facility", "role": role, "role_status": "active",
                                           "membership_status": "active"})
    return db


def ticket(db, tid, subject, description="", status="new", severity="medium"):
    db.support_tickets.insert_one({"id": tid, "subject": subject, "description": description, "status": status,
                                   "severity": severity, "category": "bug",
                                   "created_at": f"2030-01-0{len(tid) % 9 + 1}"})


@pytest.fixture
def journeys(monkeypatch):
    state = {"rows": [{"key": "j1", "area": "Care", "status": "ready", "blocker": ""},
                      {"key": "j2", "area": "Billing", "status": "ready", "blocker": ""}]}
    monkeypatch.setattr(scorecard.rf19, "build_rf19_staging_uat_evidence_capture",
                        lambda: {"overall_status": "x", "uat_rows": state["rows"]})
    return state


def rows(body):
    return {r["key"]: r["status"] for r in body["rows"]}


def test_the_scorecard_is_404_while_the_switch_is_off(client, isolated_app_database, monkeypatch):
    monkeypatch.delenv("PROVIDER_FEATURES", raising=False)
    seed(isolated_app_database)
    assert client.get(URL, headers=h(STAFF)).status_code == 404


def test_only_super_and_platform_admins_read_it(client, isolated_app_database, enabled, journeys):
    seed(isolated_app_database)
    assert client.get(URL, headers=h(STAFF)).status_code == 200
    assert client.get(URL, headers=h(SUPPORT)).status_code == 403
    assert client.get(URL, headers=h(OWNER)).status_code == 403


def test_open_blockers_hold_the_pilot_open_and_bodies_are_never_shown(
        client, isolated_app_database, enabled, journeys):
    db = seed(isolated_app_database)
    ticket(db, "t-1", "Invoice paid twice", "The payment was taken twice from my card")
    ticket(db, "t-22", "Button colour", "Some visual polish on the button")
    ticket(db, "t-333", "Odd thing", "Something feels off")
    ticket(db, "t-4444", "Medication record lost", "secret detail", status="resolved")
    body = client.get(URL, headers=h(STAFF)).json()
    assert body["findings"]["counts"] == {"blocker": 1, "review": 1, "non_blocking": 1}
    assert [t["id"] for t in body["findings"]["blocker"]] == ["t-1"]
    assert [t["id"] for t in body["findings"]["review"]] == ["t-333"]
    assert "description" not in body["findings"]["blocker"][0] and "secret detail" not in str(body)
    assert rows(body)["hard_launch_blockers"] == "not_met" and body["verdict"] == "not_ready"
    assert len(body["rows"][0]["classes"]) == 9


def test_review_tickets_need_the_founder_before_the_row_is_met(client, isolated_app_database, enabled, journeys):
    db = seed(isolated_app_database)
    ticket(db, "t-1", "Odd thing", "Something feels off")
    body = client.get(URL, headers=h(STAFF)).json()
    assert rows(body)["hard_launch_blockers"] == "review" and body["verdict"] == "not_ready"


def test_ready_for_founder_review_never_closed(client, isolated_app_database, enabled, journeys):
    db = seed(isolated_app_database)
    ticket(db, "t-1", "Wording", "terminology on the invoice page")
    body = client.get(URL, headers=h(STAFF)).json()
    assert rows(body) == {"hard_launch_blockers": "met", "rf19_journeys": "met", "observability": "manual",
                          "real_workflows": "manual", "founder_decision": "founder"}
    assert body["verdict"] == "ready_for_founder_review"


def test_an_unpassed_or_unreadable_rf19_journey_holds_it_open(
        client, isolated_app_database, enabled, journeys, monkeypatch):
    seed(isolated_app_database)
    journeys["rows"][1]["status"] = "blocked_pending_official_staging_evidence"
    body = client.get(URL, headers=h(STAFF)).json()
    assert rows(body)["rf19_journeys"] == "not_met" and body["journeys"]["passed"] == 1
    journeys["rows"].clear()
    assert rows(client.get(URL, headers=h(STAFF)).json())["rf19_journeys"] == "not_met"   # no journeys is not a pass

    def broken():
        raise FileNotFoundError("docs/RF18_QA_UAT_PUBLIC_LAUNCH_READINESS.md")
    monkeypatch.setattr(scorecard.rf19, "build_rf19_staging_uat_evidence_capture", broken)
    body = client.get(URL, headers=h(STAFF)).json()
    assert rows(body)["rf19_journeys"] == "unavailable" and body["verdict"] == "not_ready"


def test_the_real_rf19_report_feeds_it(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    body = client.get(URL, headers=h(STAFF)).json()
    assert body["journeys"]["available"] is True and body["journeys"]["total"] >= 1


def test_it_writes_nothing(client, isolated_app_database, enabled, journeys):
    db = seed(isolated_app_database)
    ticket(db, "t-1", "Invoice paid twice", "payment")
    before = {name: db[name].count_documents({}) for name in db.list_collection_names()}
    client.get(URL, headers=h(STAFF))
    after = {name: db[name].count_documents({}) for name in db.list_collection_names() if name != "audit_log"}
    assert after == {k: v for k, v in before.items() if k != "audit_log"}
