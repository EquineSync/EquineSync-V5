"""#1811. Who can open a horse's recorded training week through the real application."""
from datetime import date, datetime, timezone

import pytest

from core import training_programs as tp
from tests.test_training_programs import BARN, OTHER_BARN, db, decide, h, ok, on, person, program, propose  # noqa: F401

MON = "2026-11-02"
TUE = "2026-11-03"
WED = "2026-11-04"
THU = "2026-11-05"
FRI = "2026-11-06"
SUN = "2026-11-08"
INSTANT = datetime(2026, 11, 5, 2, 15, tzinfo=timezone.utc)  # Still Wednesday in Chicago.


@pytest.fixture
def clock(db, monkeypatch):
    db.barns.update_one({"id": BARN}, {"$set": {"timezone": "America/Chicago"}})

    def set_instant(instant):
        monkeypatch.setattr(tp, "_utc_now", lambda: instant)

        # The existing accept command separately checks the host calendar for past periods.
        class HostDate(date):
            @classmethod
            def today(cls):
                return instant.date()

        monkeypatch.setattr(tp, "date", HostDate)

    set_instant(INSTANT)
    return set_instant


def week(client, actor="owner_tp", horse="h1", monday=MON, headers=None):
    return client.get(f"/api/horses/{horse}/training-week", params={"week_of": monday},
                      headers=h(actor) if headers is None else headers)


def refuse(client, actor, horse="h1", monday=MON, headers=None):
    denied = week(client, actor, horse, monday, headers)
    missing = week(client, actor, "absent-horse", monday, headers)
    assert denied.status_code in (403, 404), denied.text
    assert (denied.status_code, denied.json()) == (missing.status_code, missing.json())


def enrollment(client, trainer="trainer_tp", start=MON, end=None, decision="accept", label="first"):
    # Management can create a program for any current trainer here, including a guest or a manager.
    prog = ok(program(client, rid=f"program-{label}", user="manager_tp", trainer_user_id=trainer))
    offered = ok(propose(client, prog, rid=f"proposal-{label}", user="manager_tp",
                         effective_from=start, effective_to=end))
    if decision is None:
        return offered
    return ok(decide(client, offered, decision=decision, rid=f"decision-{label}"))


def end_on(client, row, last):
    return ok(client.post(f"/api/training-enrollments/{row['id']}/end", headers=h("owner_tp"), json={
        "request_id": "end-current-program", "version": row["version"],
        "effective_to": last, "reason": "Program finished",
    }))


def plan(client, row, day=MON, actor="manager_tp"):
    return client.post(f"/api/training-enrollments/{row['id']}/work", headers=h(actor), json={
        "request_id": f"plan-{actor}-{day}", "date": day, "planned_category": "ride",
    })


def log(row_id, day=MON, trainer="trainer_tp", **fields):
    return {"id": row_id, "horse_id": "h1", "barn_id": BARN, "date": day,
            "trainer_id": trainer, "discipline": "Flatwork", **fields}


def lesson(row_id, start, trainer="trainer_tp", **fields):
    return {"id": row_id, "horse_id": "h1", "barn_id": BARN, "start_time": start,
            "trainer_id": trainer, "trainer_name": trainer, "duration_min": 30,
            "rider_id": "synthetic-rider", **fields}


def days(view):
    return {day["date"]: day for day in view["days"]}


def withheld(view, day):
    # An omitted date is also distinct from an authorized, genuinely empty day.
    entry = days(view).get(day)
    if entry is not None:
        assert entry.get("withheld") is True, entry
        assert not entry.get("sessions") and not entry.get("review")


def test_programs_off_hides_week_even_from_a_named_owner_and_assigned_trainer(client, db, clock, monkeypatch):
    enrollment(client)
    monkeypatch.delenv("TRAINING_FEATURES", raising=False)
    for actor in ("owner_tp", "trainer_tp", "manager_tp"):
        response = week(client, actor)
        assert response.status_code == 404 and response.json() == {"detail": "Not found"}


@pytest.mark.parametrize("role", ["horse_owner", "trainer", "barn_owner", "barn_manager", "admin"])
def test_programs_on_bare_role_is_not_horse_week_standing(client, db, person, role):
    person("unrelated", role)
    refuse(client, "unrelated")


@pytest.mark.parametrize("role", ["horse_owner", "trainer", "barn_owner", "barn_manager", "admin"])
def test_current_direct_ownership_uses_the_owner_projection_for_any_role(client, db, person, role):
    person("co-owner", role)
    db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": ["co-owner"]}})
    db.training.insert_many([log("shared", owner_visible=True), log("internal", owner_visible=False)])
    view = ok(week(client, "co-owner"))
    assert [s.get("id") for s in days(view)[MON]["sessions"]] == ["shared"]
    assert days(view)[MON]["review"] is None


@pytest.mark.parametrize("field", ["user_id", "owner_user_id", "linked_user_id", "user_ids"])
def test_named_owner_record_people_keep_own_standing_and_lose_it_when_unlinked(client, db, person, field):
    person("same-barn-payer", "horse_owner", barn_id=BARN)
    value = ["trainer_2"] if field == "user_ids" else "trainer_2"
    # Owner records stay in the original barn when the horse moves.
    db.owners.insert_one({"id": "own-record", "barn_id": OTHER_BARN, field: value,
                          "account_user_id": "same-barn-payer"})
    db.horses.update_one({"id": "h1"}, {"$set": {"primary_owner_id": "own-record",
                                                  "removed_custodian_user_ids": ["trainer_2"]}})
    token = h("trainer_2")
    assert ok(week(client, headers=token))["horse"]["id"] == "h1"
    refuse(client, "same-barn-payer")  # Current in this barn; only the paying-account link.
    db.owners.update_one({"id": "own-record"}, {"$unset": {field: ""}})
    refuse(client, "trainer_2", headers=token)


def test_guardians_and_people_on_an_unnamed_record_have_no_independent_week_read(client, db, person):
    from tests.test_training_enrollment_decide_owner_side import _kid_horse

    _kid_horse(client, db, person)  # Real guardian-link command; h4 belongs to the linked minor.
    db.owners.insert_one({"id": "unrelated-record", "barn_id": BARN, "user_id": "parent_tp"})
    refuse(client, "parent_tp", horse="h4")
    assert ok(week(client, "kid_tp", horse="h4"))["horse"]["id"] == "h4"


@pytest.mark.parametrize("state", ["invited", "active", "ended"])
def test_a_client_relationship_with_the_owner_is_not_an_assignment(client, db, monkeypatch, state):
    monkeypatch.setenv("FACILITY_FEATURES", "trainer_authority")
    db.trainer_client_links.insert_one({"id": "link", "barn_id": BARN, "client_user_id": "owner_tp",
                                        "trainer_user_id": "trainer_2", "live": state != "ended", "state": state})
    refuse(client, "trainer_2")


@pytest.mark.parametrize("active", [True, False], ids=["current", "revoked"])
def test_care_permission_never_grants_training_week_access(client, db, monkeypatch, active):
    monkeypatch.setenv("FACILITY_FEATURES", "trainer_authority")
    db.trainer_horse_grants.insert_one({"id": "care", "barn_id": BARN, "horse_id": "h1",
                                        "trainer_user_id": "trainer_2", "granted_by_user_id": "owner_tp",
                                        "kind": "care_changes", "active": active})
    refuse(client, "trainer_2")


def test_teaching_the_rider_and_profile_sharing_do_not_grant_week_access(client, db):
    db.riders.insert_one({"id": "r-ace", "barn_id": BARN, "full_name": "Avery", "account_user_id": "owner_tp"})
    db.lessons.insert_one(lesson("lesson-client", MON + "T14:00:00Z", trainer="trainer_2", rider_id="r-ace"))
    db.horses.update_one({"id": "h1"}, {"$set": {"member_sharing.training": True, "rider_id": "r-ace"}})
    refuse(client, "trainer_2")
    refuse(client, "owner_other")


def test_covering_lessons_or_holding_delegated_work_writes_does_not_grant_week_standing(client, db, monkeypatch):
    from core import delegation

    monkeypatch.setattr(delegation, "_now", lambda: INSTANT)
    db.barn_privilege_grants.insert_one({"id": "cover", "barn_id": BARN, "kind": "lesson_cover",
                                         "grantor_user_id": "trainer_tp", "grantee_user_id": "trainer_2", "status": "active"})
    db.delegations.insert_one({"id": "write", "barn_id": BARN, "from_user_id": "trainer_tp", "to_user_id": "groom_tp",
                               "status": "active", "capabilities": ["training:write"],
                               "starts_at": MON + "T00:00:00+00:00", "ends_at": SUN + "T00:00:00+00:00"})
    refuse(client, "trainer_2")
    refuse(client, "groom_tp")


@pytest.mark.parametrize("state", ["proposed", "declined", "future", "expired", "ended-from-proposed", "ended-in-past"])
def test_only_a_current_accepted_assignment_grants_a_read_even_for_an_old_week(client, db, clock, state):
    clock(datetime(2026, 10, 19, 12, tzinfo=timezone.utc))
    start = THU if state == "future" else "2026-10-19"
    last = "2026-10-30" if state == "expired" else None
    decision = {"declined": "decline", "proposed": None, "ended-from-proposed": None}.get(state, "accept")
    row = enrollment(client, start=start, end=last, decision=decision)
    if state.startswith("ended-"):
        end_on(client, row, "2026-10-30" if state == "ended-in-past" else FRI)
    clock(INSTANT)
    for monday in ("2026-10-26", MON):
        refuse(client, "trainer_tp", monday=monday)


def test_ended_from_accepted_runs_through_its_barn_local_end_day_then_only_independent_ownership_remains(
        client, db, clock):
    row = enrollment(client)
    item = ok(plan(client, row))["items"][0]
    end_on(client, row, WED)
    token = h("trainer_tp")
    assert days(ok(week(client, headers=token)))[MON]["sessions"][0]["id"] == item["id"]
    unchanged = db.training_program_work.find_one({"id": item["id"]})
    clock(datetime(2026, 11, 5, 6, 0, tzinfo=timezone.utc))  # Midnight Thursday in this barn.
    refuse(client, "trainer_tp", headers=token)
    db.horses.update_one({"id": "h1"}, {"$set": {"owner_user_ids": ["trainer_tp"]}})
    db.training.insert_one(log("private-former-trainer-log", owner_visible=False))
    entries = days(ok(week(client, headers=token)))[MON]["sessions"]
    assert [s["id"] for s in entries] == [item["id"]]
    assert db.training_program_work.find_one({"id": item["id"]}) == unchanged


def test_assigned_manager_can_read_the_horse_without_gain_on_other_horses(client, db, clock):
    enrollment(client, trainer="manager_tp")
    db.training.insert_many([log("manager-work", trainer="manager_tp"), log("another-trainer-work")])
    view = ok(week(client, "manager_tp"))
    items = days(view)[MON]["sessions"]
    assert {s.get("id") for s in items} == {"manager-work", None}
    assert [s for s in items if s["kind"] == "other_trainer_session"] == [
        {"kind": "other_trainer_session", "counts_toward_review": True}]
    refuse(client, "manager_tp", horse="h2")


def test_removed_custodian_loses_an_active_assignment_read(client, db, clock):
    enrollment(client)
    token = h("trainer_tp")
    assert ok(week(client, headers=token))["horse"]["id"] == "h1"
    db.horses.update_one({"id": "h1"}, {"$addToSet": {"removed_custodian_user_ids": "trainer_tp"}})
    refuse(client, "trainer_tp", headers=token)


def test_guest_trainer_is_limited_to_the_selected_current_membership_and_role(client, db, person, clock):
    person("guest", "trainer", barn_id=OTHER_BARN)
    db.account_memberships.insert_one({"id": "guest-membership", "user_id": "guest", "barn_id": BARN,
                                      "account_type": "facility", "role": "trainer",
                                      "role_status": "active", "membership_status": "active"})
    enrollment(client, trainer="guest")
    from core.auth import create_token
    home = {"Authorization": f"Bearer {create_token('guest', 'trainer', OTHER_BARN)}"}
    local = {**home, "X-Active-Barn": BARN}
    refuse(client, "guest", headers=home)
    assert ok(week(client, headers=local))["horse"]["id"] == "h1"
    db.account_memberships.update_one({"id": "guest-membership"}, {"$set": {"role": "groom"}})
    refuse(client, "guest", headers=local)
    db.account_memberships.update_one({"id": "guest-membership"}, {"$set": {"role": "trainer", "membership_status": "ended"}})
    assert week(client, headers=local).status_code == 403


@pytest.mark.parametrize("actor", ["trainer_tp", "owner_tp"])
def test_a_changed_account_is_checked_again_with_the_same_session(client, db, clock, actor):
    enrollment(client)
    token = h(actor)
    assert week(client, headers=token).status_code == 200
    db.users.update_one({"id": actor}, {"$set": {"role_status": "suspended"}})
    assert week(client, headers=token).status_code in (401, 403, 404)
    db.users.update_one({"id": actor}, {"$set": {"role_status": "active", "account_status": "disabled"}})
    assert week(client, headers=token).status_code == 401


def test_week_read_never_grants_work_writes_and_existing_management_write_stays_valid(client, db, clock):
    row = enrollment(client)
    # Bare management can plan this program. The same role still cannot read the horse week.
    item = ok(plan(client, row))["items"][0]
    refuse(client, "manager_tp")
    assert ok(week(client))["horse"]["id"] == "h1"
    original = db.training_program_work.find_one({"id": item["id"]})
    assert client.get("/api/training-work/queue", params={"date": MON}, headers=h("owner_tp")).status_code == 403
    assert plan(client, row, TUE, actor="owner_tp").status_code == 403
    actions = [("POST", "complete", {"performer_user_id": "trainer_tp", "segments": [{"category": "ride"}]}),
               ("PUT", "notes", {"notes": "A note"}), ("POST", "brief-update", {"decision": "decline"}),
               ("POST", "exception", {"kind": "weather", "reason": "Snow"}),
               ("POST", "correction", {"field": "notes", "value": "A note", "reason": "Correction"}),
               ("POST", "goals", {"goal_ids": []}), ("POST", "owner-update", {"preview_version": "unpublished"})]
    for method, path, fields in actions:
        response = client.request(method, f"/api/training-work/{item['id']}/{path}", headers=h("owner_tp"),
                                  json={"request_id": "owner-attempt-" + path, "version": item["version"], **fields})
        assert response.status_code == 403, (path, response.text)
    assert db.training_program_work.find_one({"id": item["id"]}) == original
    assert db.training_program_work.count_documents({"enrollment_id": row["id"]}) == 1


def test_a_current_lessee_with_ledger_read_scope_does_not_gain_the_week(client, db, person):
    person("lease-reader", "rider")
    db.horse_access_grants.insert_one({"id": "lease", "barn_id": BARN, "horse_id": "h1",
                                       "grant_type": "lessee", "grantee_user_id": "lease-reader", "status": "active",
                                       "scope": ["read", "request"], "ends_at": "2099-12-31T00:00:00+00:00"})
    db.horses.update_one({"id": "h1"}, {"$set": {"lessee_user_ids": ["lease-reader"]}})
    refuse(client, "lease-reader")
