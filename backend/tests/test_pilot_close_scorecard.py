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
    state = {"overall": "ready_for_founder_uat_review",
             "rows": [{"key": "j1", "area": "Care", "status": "ready", "blocker": ""},
                      {"key": "j2", "area": "Billing", "status": "ready", "blocker": ""}]}
    monkeypatch.setattr(scorecard.rf19, "build_rf19_staging_uat_evidence_capture",
                        lambda: {"overall_status": state["overall"], "uat_rows": state["rows"]})
    return state


def rows(body):
    return {r["key"]: r["status"] for r in body["rows"]}


def test_the_scorecard_is_404_while_the_switch_is_off(client, isolated_app_database, monkeypatch):
    monkeypatch.delenv("PROVIDER_FEATURES", raising=False)
    seed(isolated_app_database)
    assert client.get(URL, headers=h(STAFF)).status_code == 404


@pytest.mark.parametrize("role,status", [("platform_admin", 200), ("super_admin", 200), ("support_admin", 403),
                                         ("billing_admin", 403), ("read_only_auditor", 403)])
def test_only_super_and_platform_admins_read_it(client, isolated_app_database, enabled, journeys, role, status):
    db = seed(isolated_app_database)
    db.users.update_one({"id": STAFF}, {"$set": {"platform_role": role}})
    assert client.get(URL, headers=h(STAFF)).status_code == status
    assert client.get(URL, headers=h(OWNER)).status_code == 403


def test_a_platform_admin_without_a_privileged_session_is_refused(client, isolated_app_database, monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "pilot_scorecard")
    seed(isolated_app_database)
    assert client.get(URL, headers=h(STAFF)).status_code in (401, 403)


def test_open_blockers_hold_the_pilot_open_and_bodies_are_never_shown(
        client, isolated_app_database, enabled, journeys):
    db = seed(isolated_app_database)
    ticket(db, "t-1", "Invoice paid twice", "The payment was taken twice from my card")
    ticket(db, "t-22", "Button colour", "Some visual polish on the button")
    ticket(db, "t-333", "Odd thing", "Something feels off")
    ticket(db, "t-4444", "Medication record lost", "secret detail", status="resolved")
    body = client.get(URL, headers=h(STAFF)).json()
    f = body["findings"]
    assert f["counts"] == {"blocker": 1, "review": 1, "non_blocking": 1}
    assert [t["subject"] for t in f["blocker"]] == ["Invoice paid twice"]
    assert [t["subject"] for t in f["non_blocking"]] == ["Button colour"]          # listed, so the founder can check
    assert all(t["admin_ref"].startswith("st_") and "id" not in t and "_id" not in t for t in f["blocker"])
    assert "description" not in f["blocker"][0] and "secret detail" not in str(body)
    assert rows(body)["hard_launch_blockers"] == "not_met" and body["verdict"] == "not_ready"
    assert len(body["rows"][0]["classes"]) == 9
    assert db.audit_log.find_one({"action": "admin.pilot_close_scorecard.read"})["metadata"]["blocker"] == 1


def test_the_blocker_row_is_never_met_from_the_app_alone(client, isolated_app_database, enabled, journeys):
    db = seed(isolated_app_database)
    empty = client.get(URL, headers=h(STAFF)).json()                               # no tickets at all
    assert rows(empty)["hard_launch_blockers"] == "review" and "not here" in empty["rows"][0]["evidence"]
    ticket(db, "t-1", "Wording", "terminology on the invoice page")
    body = client.get(URL, headers=h(STAFF)).json()
    assert rows(body)["hard_launch_blockers"] == "review"
    assert body["verdict"] == "ready_for_founder_review"
    assert body["founder_checks"] == ["hard_launch_blockers", "rf19_journeys", "observability", "real_workflows",
                                      "founder_decision"]


@pytest.mark.parametrize("severity", ["urgent", "High ", "URGENT"])
def test_an_urgent_ticket_is_never_left_non_blocking(client, isolated_app_database, enabled, journeys, severity):
    db = seed(isolated_app_database)
    ticket(db, "t-1", "Barn report shows another barn's horses", "after the filter change", severity=severity)
    f = client.get(URL, headers=h(STAFF)).json()["findings"]
    assert f["counts"]["non_blocking"] == 0 and f["counts"]["review"] + f["counts"]["blocker"] == 1


def test_an_odd_stored_severity_does_not_break_the_scorecard(client, isolated_app_database, enabled, journeys):
    db = seed(isolated_app_database)
    ticket(db, "t-1", "Wording", "terminology", severity=3)
    assert client.get(URL, headers=h(STAFF)).status_code == 200


def test_truncation_is_said_and_never_hides_a_blocker_row(client, isolated_app_database, enabled, journeys,
                                                          monkeypatch):
    db = seed(isolated_app_database)
    monkeypatch.setattr(scorecard, "TICKET_LIMIT", 2)
    ticket(db, "t-1", "Payment taken twice", "payment")                            # the oldest
    ticket(db, "t-22", "Wording", "terminology")
    ticket(db, "t-333", "Wording again", "terminology")
    body = client.get(URL, headers=h(STAFF)).json()
    assert body["findings"]["truncated"] is True and rows(body)["hard_launch_blockers"] == "review"
    assert "older ones were not" in body["rows"][0]["evidence"]


def test_stripe_ids_in_subjects_are_scrubbed(client, isolated_app_database, enabled, journeys):
    db = seed(isolated_app_database)
    ticket(db, "t-1", "charged twice cus_ABC123def456ghi7 payment", "")
    assert "cus_ABC123def456ghi7" not in str(client.get(URL, headers=h(STAFF)).json())


def test_rf19_reaches_founder_acceptance_at_best(client, isolated_app_database, enabled, journeys, monkeypatch):
    seed(isolated_app_database)
    assert rows(client.get(URL, headers=h(STAFF)).json())["rf19_journeys"] == "founder"
    journeys["overall"] = "blocked_pending_official_staging_evidence"                # rows ready, report not
    assert rows(client.get(URL, headers=h(STAFF)).json())["rf19_journeys"] == "not_met"
    journeys["overall"] = "ready_for_founder_uat_review"
    journeys["rows"][1]["status"] = "blocked_pending_official_staging_evidence"
    body = client.get(URL, headers=h(STAFF)).json()
    assert rows(body)["rf19_journeys"] == "not_met" and body["journeys"]["ready"] == 1
    assert body["verdict"] == "not_ready"
    journeys["rows"].clear()
    assert rows(client.get(URL, headers=h(STAFF)).json())["rf19_journeys"] == "not_met"   # no journeys is not a pass

    def broken():
        raise FileNotFoundError("docs/RF18_QA_UAT_PUBLIC_LAUNCH_READINESS.md")
    monkeypatch.setattr(scorecard.rf19, "build_rf19_staging_uat_evidence_capture", broken)
    assert rows(client.get(URL, headers=h(STAFF)).json())["rf19_journeys"] == "not_met"


def test_the_real_rf19_report_feeds_it(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    body = client.get(URL, headers=h(STAFF)).json()
    assert body["journeys"]["available"] is True and body["journeys"]["total"] >= 1
    assert rows(body)["rf19_journeys"] == "not_met"                                # today every journey is blocked


def test_it_writes_nothing_but_its_audit_row(client, isolated_app_database, enabled, journeys):
    db = seed(isolated_app_database)
    ticket(db, "t-1", "Invoice paid twice", "payment")
    before = {name: db[name].count_documents({}) for name in db.list_collection_names() if name != "audit_log"}
    audits = db.audit_log.count_documents({})
    client.get(URL, headers=h(STAFF))
    after = {name: db[name].count_documents({}) for name in db.list_collection_names() if name != "audit_log"}
    assert after == before and db.audit_log.count_documents({}) == audits + 1
