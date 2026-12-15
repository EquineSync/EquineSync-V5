"""FF-22-R010 (FACILITY_FEATURES=staff_reviews). Founder, 1 Nov 2026: staff job-performance
reviews rated "exceeding expectations, meeting expectations, improvement needed, or does not
apply", with no numbers. Founder, 2 Nov 06:10Z: the staff member's supervisor or superior writes
the review; the staff member sees it only if that supervisor makes it visible; "does not apply"
is allowed overall; the reviewed person has no comment section; former staff keep no access.
Reviews stay off owner-facing surfaces, exports and AI context. Real app and MongoDB."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from core import staff_reviews as sr
from core.auth import create_token

BARN, OTHER = "barn_sr", "barn_sr_other"
ROOT = "/api/staff-reviews"
USERS = {"owner_s": ("barn_owner", BARN), "mgr_s": ("barn_manager", BARN), "mgr2_s": ("barn_manager", BARN),
         "trainer_s": ("trainer", BARN), "groom_s": ("groom", BARN), "groom2_s": ("groom", BARN),
         "ws_s": ("working_student", BARN), "horse_owner_s": ("horse_owner", BARN), "rider_s": ("rider", BARN),
         "mgr_x": ("barn_manager", OTHER), "owner_x": ("barn_owner", OTHER), "admin_s": ("admin", BARN)}
AREAS = {k: "meeting_expectations" for k in sr.AREAS}
REPO = Path(__file__).resolve().parents[2]


def h(user):
    role, barn = USERS[user]
    return {"Authorization": f"Bearer {create_token(user, role, barn)}", "Content-Type": "application/json"}


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_many([{"id": BARN, "name": "Review Barn", "status": "active"},
                          {"id": OTHER, "name": "Other Barn", "status": "active"}])
    for uid, (role, barn) in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.replace("_", " ").title(),
                             "role": role, "barn_id": barn, "email_verified": True, "account_status": "active",
                             "role_status": "active"})
    return db


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "staff_reviews")


def line(client, actor, staff, supervisor, version=0):
    return client.put(f"{ROOT}/supervisors/{staff}", headers=h(actor), json={"supervisor_user_id": supervisor, "version": version})


@pytest.fixture
def lined(client, db, on):
    """trainer_s supervises groom_s; mgr_s supervises ws_s."""
    assert line(client, "owner_s", "groom_s", "trainer_s").status_code == 200
    assert line(client, "mgr_s", "ws_s", "mgr_s").status_code == 200


def draft(client, user="trainer_s", subject="groom_s", **extra):
    body = {"subject_user_id": subject, "period_start": "2026-10-01", "period_end": "2026-10-31",
            "overall": "exceeding_expectations", "areas": dict(AREAS), "comment": "Steady with the young horses.", **extra}
    return client.post(ROOT, headers=h(user), json=body)


def shared(client, user="trainer_s", **extra):
    made = draft(client, user=user, **extra).json()
    out = client.post(f"{ROOT}/{made['id']}/share", headers=h(user), json={"version": made["version"]})
    assert out.status_code == 200, out.text
    return out.json()


def show(client, review, visible=True, user="trainer_s"):
    return client.post(f"{ROOT}/{review['id']}/visibility", headers=h(user), json={"version": review["version"], "visible": visible})


def test_without_the_switch_every_route_but_capabilities_is_not_found(client, db):
    assert client.get(f"{ROOT}/capabilities", headers=h("owner_s")).json()["enabled"] is False
    assert draft(client, user="owner_s").status_code == 404
    assert line(client, "owner_s", "groom_s", "trainer_s").status_code == 404
    for path in (ROOT, f"{ROOT}/mine", f"{ROOT}/staff", f"{ROOT}/supervisors"):
        assert client.get(path, headers=h("owner_s")).status_code == 404


@pytest.mark.parametrize("user,write,lines,read_own", [
    ("owner_s", True, True, False), ("mgr_s", True, True, True), ("mgr2_s", True, True, True),
    ("trainer_s", True, False, True), ("groom_s", False, False, True), ("groom2_s", False, False, True),
    ("horse_owner_s", False, False, False), ("rider_s", False, False, False)])
def test_superiors_write_management_sets_lines_and_staff_read_their_own(client, db, lined, user, write, lines, read_own):
    caps = client.get(f"{ROOT}/capabilities", headers=h(user)).json()
    assert (caps["can_write"], caps["can_set_supervisors"], caps["can_read_own"]) == (write, lines, read_own)
    assert [r["label"] for r in caps["ratings"]] == [
        "Exceeding expectations", "Meeting expectations", "Improvement needed", "Does not apply"]
    assert [a["label"] for a in caps["areas"]] == [
        "Job knowledge and skills", "Quality of work", "Reliability, attendance and punctuality", "Horse care and safety",
        "Communication and teamwork", "Initiative", "Following barn procedures"]
    assert caps["overall_allows_does_not_apply"] is True


def test_the_supervisor_the_owner_and_no_one_else_reviews_a_person(client, db, lined):
    assert draft(client, user="trainer_s", subject="groom_s").status_code == 200
    assert draft(client, user="owner_s", subject="groom_s").status_code == 200
    assert draft(client, user="trainer_s", subject="groom2_s").status_code == 403   # not their supervisor
    assert draft(client, user="mgr2_s", subject="groom_s").status_code == 200       # a manager is a superior of non-manager staff (C44)
    assert draft(client, user="mgr_s", subject="ws_s").status_code == 200
    assert draft(client, user="groom2_s", subject="groom_s").status_code == 403
    assert draft(client, user="mgr_s", subject="mgr_s").status_code == 403          # nobody reviews themselves
    assert draft(client, user="owner_s", subject="horse_owner_s").status_code == 422
    assert draft(client, user="mgr_x", subject="groom_s").status_code == 422        # another barn's manager
    assert {p["user_id"] for p in client.get(f"{ROOT}/staff", headers=h("trainer_s")).json()["staff"]} == {"groom_s"}
    assert {p["user_id"] for p in client.get(f"{ROOT}/staff", headers=h("owner_s")).json()["staff"]} == {
        "mgr_s", "mgr2_s", "trainer_s", "groom_s", "groom2_s", "ws_s"}


def test_a_barn_manager_is_reviewed_by_the_owner_or_their_assigned_supervisor(client, db, lined):
    assert draft(client, user="mgr_s", subject="mgr2_s").status_code == 403
    assert line(client, "mgr_s", "mgr2_s", "mgr_s").status_code == 403    # a manager does not set a peer's line
    assert line(client, "mgr_s", "mgr_s", "owner_s").status_code == 403   # nor their own
    assert line(client, "owner_s", "mgr2_s", "mgr_s").status_code == 200
    assert draft(client, user="mgr_s", subject="mgr2_s").status_code == 200


def test_supervisor_lines_are_set_by_management_and_checked(client, db, lined):
    assert line(client, "groom_s", "groom2_s", "groom_s").status_code == 403
    assert line(client, "trainer_s", "groom2_s", "trainer_s").status_code == 403
    assert line(client, "mgr_s", "groom2_s", "horse_owner_s").status_code == 422
    assert line(client, "mgr_s", "groom2_s", "groom2_s").status_code == 422
    assert line(client, "mgr_s", "ws_s", "trainer_s").json()["detail"]["code"] == "review_changed"   # stale version
    assert line(client, "mgr_s", "ws_s", "trainer_s", version=1).status_code == 200
    assert draft(client, user="trainer_s", subject="ws_s").status_code == 200   # the new supervisor reviews them
    assert line(client, "mgr_s", "groom_s", "mgr_s", version=1).status_code == 403   # the owner set this line
    listed = {p["user_id"]: p for p in client.get(f"{ROOT}/supervisors", headers=h("mgr_s")).json()["staff"]}
    assert (listed["ws_s"]["supervisor_name"], listed["groom_s"]["can_change"], listed["mgr2_s"]["can_change"],
            listed["mgr_s"]["can_change"]) == ("Trainer S", False, False, False)
    assert line(client, "owner_s", "groom_s", "mgr_s", version=1).status_code == 200
    row = db.audit_log.find_one({"action": "staff_supervisor.set", "resource_id": "groom_s", "metadata.supervisor_user_id": "mgr_s"})
    assert row["metadata"]["previous_supervisor_user_id"] == "trainer_s"
    assert draft(client, user="trainer_s", subject="groom_s").status_code == 403   # the old (non-manager) supervisor lost them
    assert line(client, "mgr_s", "ws_s", "mgr_s", version=2).status_code == 200    # and trainer_s supervises no one now
    assert client.get(ROOT, headers=h("trainer_s")).status_code == 403
    assert client.get(f"{ROOT}/capabilities", headers=h("trainer_s")).json()["can_write"] is False


def test_a_shared_review_stays_hidden_until_the_supervisor_makes_it_visible(client, db, lined):
    made = draft(client).json()
    assert made["state"] == "draft" and made["visible_to_employee"] is False and made["author_user_id"] == "trainer_s"
    edited = client.put(f"{ROOT}/{made['id']}", headers=h("trainer_s"), json={
        "version": 1, "period_start": "2026-10-01", "period_end": "2026-10-31",
        "overall": "does_not_apply", "areas": dict(AREAS, quality="improvement_needed"), "comment": ""}).json()
    assert edited["version"] == 2 and edited["overall"] == "does_not_apply"
    out = client.post(f"{ROOT}/{made['id']}/share", headers=h("trainer_s"), json={"version": 2}).json()
    assert out["state"] == "shared" and out["visible_to_employee"] is False
    assert client.get(f"{ROOT}/mine", headers=h("groom_s")).json()["reviews"] == []          # hidden by default
    assert db.notifications.find_one({"user_id": "groom_s"}) is None
    assert show(client, out, user="mgr2_s").status_code == 403                                 # a manager, but not the author, owner or admin
    visible = show(client, out).json()
    assert visible["visible_to_employee"] is True and visible["notice"] == "delivered"
    mine = client.get(f"{ROOT}/mine", headers=h("groom_s")).json()["reviews"]
    assert [(r["id"], r["overall_label"], r["area_labels"]["quality"]) for r in mine] == [
        (made["id"], "Does not apply", "Improvement needed")]
    assert not {"author_user_id", "version", "visible_to_employee"} & set(mine[0])
    assert client.get(f"{ROOT}/mine", headers=h("groom2_s")).json()["reviews"] == []          # another groom sees nothing
    notice = db.notifications.find_one({"user_id": "groom_s", "event_type": "staff_review.visible"})
    words = json.dumps(notice, default=str).lower()
    assert notice["title"] == "A job-performance review was shared with you" and notice["barn_id"] == BARN
    assert not any(label.lower() in words for label in sr.RATINGS.values()) and "expectation" not in words
    assert show(client, visible, visible=False).json()["visible_to_employee"] is False
    assert db.notifications.count_documents({"user_id": "groom_s", "event_type": "staff_review.visible"}) == 0  # hidden: notice gone
    assert client.get(f"{ROOT}/mine", headers=h("groom_s")).json()["reviews"] == []
    actions = [r["metadata"].get("visible") for r in db.audit_log.find({"action": "staff_review.visibility_changed"}).sort("ts", 1)]
    assert actions == [True, False]


def test_drafts_are_never_visible_and_only_shared_reviews_can_be_shown(client, db, lined):
    made = draft(client).json()
    assert show(client, made).status_code == 409
    db.staff_reviews.update_one({"id": made["id"]}, {"$set": {"visible_to_employee": True}})  # even if a draft carried the flag
    assert client.get(f"{ROOT}/mine", headers=h("groom_s")).json()["reviews"] == []


def test_supervisors_see_only_their_peoples_reviews_and_drafts_stay_with_the_author(client, db, lined):
    by_trainer = shared(client)
    owner_draft = draft(client, user="owner_s").json()
    mgr_review = shared(client, user="mgr_s", subject="ws_s")
    assert {r["id"] for r in client.get(ROOT, headers=h("trainer_s")).json()["reviews"]} == {by_trainer["id"]}
    # A manager reads every shared review of non-manager staff here (C44), never someone else's draft.
    assert {r["id"] for r in client.get(ROOT, headers=h("mgr_s")).json()["reviews"]} == {by_trainer["id"], mgr_review["id"]}
    assert {r["id"] for r in client.get(ROOT, headers=h("owner_s")).json()["reviews"]} == {
        by_trainer["id"], owner_draft["id"], mgr_review["id"]}
    assert client.get(ROOT, headers=h("mgr_x")).json()["reviews"] == []   # another barn's manager sees none of these


@pytest.mark.parametrize("user", ["groom_s", "groom2_s", "horse_owner_s", "rider_s"])
def test_no_one_who_supervises_nobody_lists_reviews(client, db, lined, user):
    shared(client)
    assert client.get(ROOT, headers=h(user)).status_code == 403


def test_owners_and_riders_have_no_reviews_of_their_own(client, db, lined):
    for user in ("horse_owner_s", "rider_s", "owner_s"):
        assert client.get(f"{ROOT}/mine", headers=h(user)).status_code == 403


@pytest.mark.parametrize("change", [
    {"overall": 3}, {"overall": "excellent"},
    {"areas": dict(AREAS, quality=2)}, {"areas": {k: v for k, v in AREAS.items() if k != "quality"}},
    {"areas": dict(AREAS, punctuality_score="meeting_expectations")},
    {"period_start": "2026-11-01", "period_end": "2026-10-01"}, {"period_start": "October"},
    {"comment": "x" * (sr.COMMENT_MAX + 1)}])
def test_ratings_are_the_four_words_only(client, db, lined, change):
    assert draft(client, **change).status_code == 422


def test_does_not_apply_is_allowed_overall_and_on_any_area(client, db, lined):
    assert draft(client, overall="does_not_apply", areas={k: "does_not_apply" for k in sr.AREAS}).status_code == 200


def test_a_shared_review_is_replaced_never_edited(client, db, lined):
    first = shared(client)
    body = {"version": first["version"], "period_start": "2026-10-01", "period_end": "2026-10-31",
            "overall": "meeting_expectations", "areas": dict(AREAS)}
    assert client.put(f"{ROOT}/{first['id']}", headers=h("trainer_s"), json=body).status_code == 409
    assert client.post(f"{ROOT}/{first['id']}/discard", headers=h("trainer_s"), json={"version": first["version"]}).status_code == 409
    first = show(client, first).json()
    second = draft(client, supersedes=first["id"], overall="meeting_expectations").json()
    rival = draft(client, user="owner_s", supersedes=first["id"]).json()
    assert client.post(f"{ROOT}/{second['id']}/share", headers=h("trainer_s"), json={"version": 1}).status_code == 200
    old = db.staff_reviews.find_one({"id": first["id"]})
    assert (old["state"], old["superseded_by"]) == ("superseded", second["id"])
    assert client.post(f"{ROOT}/{rival['id']}/share", headers=h("owner_s"), json={"version": 1}).status_code == 409
    assert db.staff_reviews.find_one({"id": rival["id"]})["state"] == "draft"
    assert client.get(f"{ROOT}/mine", headers=h("groom_s")).json()["reviews"] == []   # replaced; the new one starts hidden
    listed = {r["id"]: r["state"] for r in client.get(ROOT, headers=h("trainer_s")).json()["reviews"]}
    assert listed[first["id"]] == "superseded"  # the barn keeps the history


def test_a_draft_is_its_authors_to_change_share_or_discard(client, db, lined):
    made = draft(client).json()
    for path in (f"{ROOT}/{made['id']}/share", f"{ROOT}/{made['id']}/discard"):
        assert client.post(path, headers=h("owner_s"), json={"version": 1}).status_code == 403
    assert client.post(f"{ROOT}/{made['id']}/share", headers=h("trainer_s"), json={"version": 9}).json()["detail"]["code"] == "review_changed"
    assert client.post(f"{ROOT}/{made['id']}/discard", headers=h("trainer_s"), json={"version": 1}).status_code == 200
    assert client.get(ROOT, headers=h("trainer_s")).json()["reviews"] == []


def test_former_staff_lose_all_access(client, db, lined):
    made = show(client, shared(client)).json()
    db.users.update_one({"id": "groom_s"}, {"$set": {"role": "horse_owner"}})            # the reviewed person left
    assert client.get(f"{ROOT}/mine", headers=h("groom_s")).status_code == 403
    assert [r["id"] for r in client.get(ROOT, headers=h("owner_s")).json()["reviews"]] == [made["id"]]  # stays with the barn
    assert client.get(ROOT, headers=h("trainer_s")).json()["reviews"] == []
    assert client.get(ROOT, headers=h("mgr2_s")).json()["reviews"] == []                # nor a manager with no line (C44)
    db.users.update_one({"id": "groom_s"}, {"$set": {"role": "groom"}})
    db.users.update_one({"id": "trainer_s"}, {"$set": {"role": "horse_owner"}})         # the supervisor left
    assert client.get(ROOT, headers=h("trainer_s")).status_code == 403
    assert draft(client).status_code == 403


def _numbers(value, path=""):
    if isinstance(value, bool):
        return []
    if isinstance(value, (int, float)):
        return [path]
    if isinstance(value, dict):
        return [p for k, v in value.items() for p in _numbers(v, f"{path}.{k}")]
    if isinstance(value, list):
        return [p for i, v in enumerate(value) for p in _numbers(v, f"{path}[{i}]")]
    return []


def test_no_numbers_scores_or_averages_anywhere(client, db, lined):
    show(client, shared(client))
    draft(client, user="mgr_s", subject="ws_s", overall="improvement_needed")
    bodies = [client.get(ROOT, headers=h("owner_s")).json(), client.get(f"{ROOT}/mine", headers=h("groom_s")).json(),
              client.get(f"{ROOT}/capabilities", headers=h("owner_s")).json(),
              client.get(f"{ROOT}/supervisors", headers=h("owner_s")).json()]
    numbers = [p for b in bodies for p in _numbers(b)]
    assert all(p.endswith(".version") or p == ".comment_max" for p in numbers), numbers
    text = json.dumps(bodies).lower()
    for word in ("score", "average", "mean", "rank", "percent", "total", "count"):
        assert word not in text, word
    for review in bodies[0]["reviews"]:
        assert review["overall"] in sr.RATINGS and set(review["areas"].values()) <= set(sr.RATINGS)


def test_audit_rows_carry_ids_never_ratings_or_comments(client, db, lined):
    show(client, shared(client, comment="PRIVATE REVIEW COMMENT"))
    rows = list(db.audit_log.find({"action": {"$regex": "^staff_review\\."}}, {"_id": 0}))
    assert {r["action"] for r in rows} == {"staff_review.drafted", "staff_review.shared", "staff_review.visibility_changed"}
    text = json.dumps(rows, default=str)
    assert "PRIVATE REVIEW COMMENT" not in text and not any(k in text for k in sr.RATINGS)


# Reviews and reporting lines are read only through their own module and card. Any other
# source naming the collections, the routes or the card (an owner page, a report, an export,
# AI context, search, messaging) fails here and needs a deliberate decision.
ALLOWED = {
    "backend/core/staff_reviews.py", "backend/routes/staff_reviews.py", "backend/server.py",
    "backend/tests/test_staff_reviews.py",
    "backend/core/staff_offboarding_apply.py",  # clears a leaver's review notices
    "frontend/src/components/StaffReviewsCard.jsx", "frontend/src/components/StaffReviewsCard.test.jsx",
    "frontend/src/pages/StaffScheduling.jsx", "frontend/src/pages/MyWork.jsx",
    "frontend/src/features/dashboards/TrainerDashboard.jsx",
    # The three pages' own tests of what the card says when a read fails (FF-01-R006, R006-1c-5).
    "frontend/src/features/dashboards/TrainerDashboard.readStates.test.jsx",
    "frontend/src/pages/MyWork.staffReviews.test.jsx", "frontend/src/pages/StaffScheduling.staffReviews.test.jsx",
}


def test_only_the_reviews_own_module_and_staff_pages_name_them():
    pattern = re.compile(r"staff_reviews|staff-reviews|staff_supervisors|StaffReviewsCard")
    found = set()
    for root, suffixes in (("backend", (".py",)), ("frontend/src", (".js", ".jsx", ".ts", ".tsx"))):
        for path in (REPO / root).rglob("*"):
            if path.suffix in suffixes and "node_modules" not in path.parts and pattern.search(path.read_text(errors="ignore")):
                found.add(path.relative_to(REPO).as_posix())
    assert found == ALLOWED, sorted(found ^ ALLOWED)


def test_only_the_author_or_a_superior_decides_who_sees_a_review(client, db, lined):
    by_owner = shared(client, user="owner_s")
    assert show(client, by_owner, user="trainer_s").status_code == 403   # the supervisor did not write it
    assert show(client, by_owner, user="owner_s").status_code == 200
    by_trainer = shared(client)
    assert show(client, by_trainer, user="owner_s").status_code == 200
    flags = {r["id"]: r["can_set_visibility"] for r in client.get(ROOT, headers=h("trainer_s")).json()["reviews"]}
    assert flags == {by_owner["id"]: False, by_trainer["id"]: True}


def test_showing_again_sends_a_fresh_notice(client, db, lined):
    made = show(client, shared(client)).json()
    first = db.notifications.find_one({"user_id": "groom_s", "event_type": "staff_review.visible"})["id"]
    hidden = show(client, made, visible=False).json()
    shown = show(client, hidden).json()
    notices = [n["id"] for n in db.notifications.find({"user_id": "groom_s", "event_type": "staff_review.visible"})]
    assert shown["notice"] == "delivered" and len(notices) == 1 and notices != [first]   # the hidden one's notice is gone


@pytest.mark.parametrize("step", ["update", "discard", "visibility"])
def test_a_stale_version_is_refused(client, db, lined, step):
    made = draft(client).json()
    if step == "update":
        out = client.put(f"{ROOT}/{made['id']}", headers=h("trainer_s"), json={
            "version": 7, "period_start": "2026-10-01", "period_end": "2026-10-31", "overall": "meeting_expectations",
            "areas": dict(AREAS)})
    elif step == "discard":
        out = client.post(f"{ROOT}/{made['id']}/discard", headers=h("trainer_s"), json={"version": 7})
    else:
        made = client.post(f"{ROOT}/{made['id']}/share", headers=h("trainer_s"), json={"version": 1}).json()
        out = show(client, {**made, "version": 1})
    assert out.json()["detail"]["code"] == "review_changed"


@pytest.mark.parametrize("user", ["owner_x", "mgr_x"])
def test_another_barns_management_cannot_act_on_a_review_here(client, db, lined, user):
    made = draft(client).json()
    body = {"version": 1, "period_start": "2026-10-01", "period_end": "2026-10-31", "overall": "meeting_expectations",
            "areas": dict(AREAS)}
    assert client.put(f"{ROOT}/{made['id']}", headers=h(user), json=body).status_code == 404
    for step in ("share", "discard", "visibility"):
        assert client.post(f"{ROOT}/{made['id']}/{step}", headers=h(user), json={"version": 1, "visible": True}).status_code == 404
    assert client.get(ROOT, headers=h("owner_x")).json()["reviews"] == []
    assert line(client, user, "groom_s", user).status_code == 422
    assert db.staff_reviews.find_one({"id": made["id"]})["state"] == "draft"


def test_offboarding_to_a_private_workspace_or_a_suspension_ends_access(client, db, lined):
    shown = show(client, shared(client)).json()
    db.users.update_one({"id": "groom_s"}, {"$set": {"barn_id": "private_groom_s"}})   # what ending staff membership does
    mine = client.get(f"{ROOT}/mine", headers=h("groom_s"))   # now acting in their own workspace
    assert (mine.status_code, mine.json()["reviews"]) == (200, [])
    assert shown["id"] and db.staff_reviews.count_documents({"barn_id": "private_groom_s"}) == 0
    db.users.update_one({"id": "groom_s"}, {"$set": {"barn_id": BARN, "account_status": "suspended"}})
    assert client.get(f"{ROOT}/mine", headers=h("groom_s")).status_code == 401


def test_a_supervising_manager_never_reads_reviews_about_themselves(client, db, lined):
    about_mgr = shared(client, user="owner_s", subject="mgr_s")
    listed = {r["id"] for r in client.get(ROOT, headers=h("mgr_s")).json()["reviews"]}
    assert about_mgr["id"] not in listed
    assert client.get(ROOT, headers=h("mgr_s"), params={"subject_user_id": "mgr_s"}).json()["reviews"] == []


def test_a_busy_barn_never_crowds_out_a_supervisors_own_people(client, db, lined):
    mine = shared(client)
    db.staff_reviews.insert_many([{**{k: v for k, v in db.staff_reviews.find_one({"id": mine["id"]}).items() if k != "_id"},
                                   "id": f"srv_bulk_{i}", "subject_user_id": "groom2_s", "subject_name": "Groom2 S",
                                   "author_user_id": "owner_s", "updated_at": "2099-01-01T00:00:00+00:00"}
                                  for i in range(sr.LIMIT + 5)])
    assert [r["id"] for r in client.get(ROOT, headers=h("trainer_s")).json()["reviews"]] == [mine["id"]]
    owner_view = client.get(ROOT, headers=h("owner_s")).json()
    assert owner_view["truncated"] is True and len(owner_view["reviews"]) == sr.LIMIT
    one = client.get(ROOT, headers=h("owner_s"), params={"subject_user_id": "groom_s"}).json()   # one person's: complete
    assert (one["truncated"], [r["id"] for r in one["reviews"]]) == (False, [mine["id"]])


def test_a_draft_about_someone_who_left_can_still_be_discarded(client, db, lined):
    made = draft(client).json()
    owner_draft = draft(client, user="owner_s").json()
    db.users.update_one({"id": "groom_s"}, {"$set": {"role": "horse_owner"}})
    assert client.post(f"{ROOT}/{made['id']}/share", headers=h("trainer_s"), json={"version": 1}).status_code == 422
    assert client.post(f"{ROOT}/{made['id']}/discard", headers=h("trainer_s"), json={"version": 1}).status_code == 200
    assert client.post(f"{ROOT}/{owner_draft['id']}/discard", headers=h("owner_s"), json={"version": 1}).status_code == 200


def test_after_someone_leaves_only_the_author_or_a_superior_discards_a_draft_about_them(client, db, lined):
    first, second = draft(client).json(), draft(client).json()
    db.users.update_one({"id": "groom_s"}, {"$set": {"role": "horse_owner"}})
    assert client.post(f"{ROOT}/{first['id']}/discard", headers=h("mgr_s"), json={"version": 1}).status_code == 403
    assert client.post(f"{ROOT}/{first['id']}/discard", headers=h("owner_s"), json={"version": 1}).status_code == 200
    assert client.post(f"{ROOT}/{second['id']}/share", headers=h("owner_s"), json={"version": 1}).status_code == 403


def test_an_owner_cleared_line_is_managements_to_set_again(client, db, lined):
    assert line(client, "owner_s", "groom_s", None, version=1).status_code == 200
    assert line(client, "mgr_s", "groom_s", "mgr_s", version=2).status_code == 200


@pytest.mark.parametrize("now", ["horse_owner", "working_student"])
def test_an_owner_set_line_unlocks_when_its_supervisor_leaves(client, db, lined, now):
    db.users.update_one({"id": "trainer_s"}, {"$set": {"role": now}})
    listed = {p["user_id"]: p for p in client.get(f"{ROOT}/supervisors", headers=h("mgr_s")).json()["staff"]}
    assert (listed["groom_s"]["supervisor_user_id"], listed["groom_s"]["can_change"]) == (None, True)
    assert line(client, "mgr_s", "groom_s", "mgr_s", version=1).status_code == 200


def test_exactly_the_limit_is_not_truncated(client, db, lined):
    base = {k: v for k, v in db.staff_reviews.find_one({"id": shared(client)["id"]}).items() if k != "_id"}
    db.staff_reviews.insert_many([{**base, "id": f"srv_fill_{i}"} for i in range(sr.LIMIT - 1)])
    out = client.get(ROOT, headers=h("owner_s")).json()
    assert (len(out["reviews"]), out["truncated"]) == (sr.LIMIT, False)


def test_legacy_staff_with_no_barn_recorded_count_in_the_primary_barn(client, db, on):
    from core.tenancy import PRIMARY_BARN_ID
    db.barns.insert_one({"id": PRIMARY_BARN_ID, "name": "Primary", "status": "active"})
    db.users.insert_one({"id": "owner_p", "email": "owner_p@example.test", "full_name": "Owner P", "role": "barn_owner",
                         "barn_id": PRIMARY_BARN_ID, "email_verified": True, "account_status": "active", "role_status": "active"})
    db.users.insert_one({"id": "groom_legacy", "email": "groom_legacy@example.test", "full_name": "Groom Legacy", "role": "groom",
                         "email_verified": True, "account_status": "active", "role_status": "active"})
    headers = {"Authorization": f"Bearer {create_token('owner_p', 'barn_owner', PRIMARY_BARN_ID)}", "Content-Type": "application/json"}
    assert "groom_legacy" in {p["user_id"] for p in client.get(f"{ROOT}/staff", headers=headers).json()["staff"]}
    assert "groom_legacy" in {p["user_id"] for p in client.get(f"{ROOT}/supervisors", headers=headers).json()["staff"]}


def test_only_the_author_or_a_superior_replaces_a_review(client, db, lined):
    by_owner = show(client, shared(client, user="owner_s"), user="owner_s").json()
    assert draft(client, user="trainer_s", supersedes=by_owner["id"]).status_code == 403   # the supervisor did not write it
    assert [r["id"] for r in client.get(f"{ROOT}/mine", headers=h("groom_s")).json()["reviews"]] == [by_owner["id"]]
    own = shared(client)
    replacement = draft(client, supersedes=own["id"]).json()                               # the author replaces their own
    assert client.post(f"{ROOT}/{replacement['id']}/share", headers=h("trainer_s"), json={"version": 1}).status_code == 200
    # A draft that came to name the owner's review cannot be shared over it either.
    sneaky = draft(client).json()
    db.staff_reviews.update_one({"id": sneaky["id"]}, {"$set": {"supersedes": by_owner["id"]}})
    assert client.post(f"{ROOT}/{sneaky['id']}/share", headers=h("trainer_s"), json={"version": 1}).status_code == 403
    assert db.staff_reviews.find_one({"id": by_owner["id"]})["state"] == "shared"
    edited = client.put(f"{ROOT}/{sneaky['id']}", headers=h("trainer_s"), json={      # nor be edited to name it
        "version": 1, "period_start": "2026-10-01", "period_end": "2026-10-31", "overall": "meeting_expectations",
        "areas": dict(AREAS), "supersedes": by_owner["id"]})
    assert edited.status_code == 403


def test_replacing_a_shown_review_clears_its_notice(client, db, lined):
    first = show(client, shared(client)).json()
    assert db.notifications.count_documents({"event_id": first["id"]}) == 1
    second = draft(client, supersedes=first["id"]).json()
    client.post(f"{ROOT}/{second['id']}/share", headers=h("trainer_s"), json={"version": 1})
    assert db.notifications.count_documents({"event_id": first["id"]}) == 0


def test_an_admin_is_a_superior_of_everyone_here(client, db, lined):
    assert {p["user_id"] for p in client.get(f"{ROOT}/staff", headers=h("admin_s")).json()["staff"]} == {
        "mgr_s", "mgr2_s", "trainer_s", "groom_s", "groom2_s", "ws_s"}
    by_trainer = shared(client)
    assert show(client, by_trainer, user="admin_s").status_code == 200
    by_admin = shared(client, user="admin_s", subject="mgr_s")
    replacement = draft(client, user="admin_s", subject="groom_s", supersedes=by_trainer["id"]).json()
    assert client.post(f"{ROOT}/{replacement['id']}/share", headers=h("admin_s"), json={"version": 1}).status_code == 200
    assert line(client, "admin_s", "mgr2_s", "mgr_s").status_code == 200
    assert {r["id"] for r in client.get(ROOT, headers=h("admin_s")).json()["reviews"]} >= {by_admin["id"], replacement["id"]}


def test_a_barn_manager_reviews_unassigned_non_manager_staff_in_their_own_barn_only(client, db, lined):
    # Founder, 2 Nov ~12:59Z (C44): no supervisor line needed for a manager over trainers, grooms and working students.
    assert line(client, "owner_s", "groom_s", None, version=1).status_code == 200            # the groom has no supervisor
    for subject in ("groom_s", "groom2_s", "trainer_s", "ws_s"):
        assert draft(client, user="mgr2_s", subject=subject).status_code == 200, subject
    assert {p["user_id"] for p in client.get(f"{ROOT}/staff", headers=h("mgr2_s")).json()["staff"]} == {
        "trainer_s", "groom_s", "groom2_s", "ws_s"}                                           # not the other manager
    assert draft(client, user="mgr2_s", subject="mgr_s").status_code == 403                  # a manager needs an assignment
    assert draft(client, user="mgr2_s", subject="owner_s").status_code == 422                # the owner and admins are not reviewed
    assert draft(client, user="mgr2_s", subject="admin_s").status_code == 422
    assert draft(client, user="mgr_x", subject="groom_s").status_code == 422                 # not staff of mgr_x's barn
    assert client.get(f"{ROOT}/capabilities", headers=h("mgr_x")).json()["can_write"] is True
    assert client.get(f"{ROOT}/staff", headers=h("mgr_x")).json()["staff"] == []


def test_a_manager_still_cannot_show_hide_or_replace_someone_elses_review(client, db, lined):
    by_trainer = shared(client)
    trainer_draft = draft(client).json()
    listed = {r["id"]: r for r in client.get(ROOT, headers=h("mgr2_s")).json()["reviews"]}
    assert by_trainer["id"] in listed and trainer_draft["id"] not in listed
    assert listed[by_trainer["id"]]["can_set_visibility"] is False
    assert show(client, by_trainer, user="mgr2_s").status_code == 403
    assert draft(client, user="mgr2_s", supersedes=by_trainer["id"]).status_code == 403
    own = shared(client, user="mgr2_s")
    assert show(client, own, user="mgr2_s").status_code == 200                                # their own review is theirs to show
    about_peer = shared(client, user="owner_s", subject="mgr_s")                               # a review about the other manager
    assert about_peer["id"] not in {r["id"] for r in client.get(ROOT, headers=h("mgr2_s")).json()["reviews"]}


def test_a_large_barn_never_silently_drops_staff(client, db, on, monkeypatch):
    many = [{"id": f"groom_bulk_{i:03d}", "email": f"groom_bulk_{i:03d}@example.test", "full_name": f"Bulk Groom {i:03d}",
             "role": "groom", "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active"}
            for i in range(505)]
    db.users.insert_many(many)
    from core import facility_maintenance as fm
    single, calls = fm.barn_principal, []

    async def counted(*args, **kwargs):
        calls.append(1)
        return await single(*args, **kwargs)
    monkeypatch.setattr(fm, "barn_principal", counted)
    listed = {p["user_id"] for p in client.get(f"{ROOT}/staff", headers=h("owner_s")).json()["staff"]}
    assert len(calls) <= 2, len(calls)                                                        # batched, not one lookup per person
    monkeypatch.setattr(fm, "barn_principal", single)
    assert {m["id"] for m in many} <= listed                                                 # all 505, past the old 500 cap
    lines = {p["user_id"] for p in client.get(f"{ROOT}/supervisors", headers=h("owner_s")).json()["staff"]}
    assert {m["id"] for m in many} <= lines
    last = shared(client, user="owner_s", subject=many[-1]["id"])                              # a manager's own people, read in full
    assert last["id"] in {r["id"] for r in client.get(ROOT, headers=h("mgr_s")).json()["reviews"]}


def test_the_batched_lookup_applies_barn_principals_rules_to_everyone(db):
    """barn_principals must say exactly what barn_principal says, person by person."""
    import asyncio
    import os
    from motor.motor_asyncio import AsyncIOMotorClient
    from core import facility_maintenance as fm
    db.users.insert_many([
        {"id": "pending_s", "full_name": "Pending", "role": "groom", "barn_id": BARN, "account_status": "active", "role_status": "pending_review"},
        {"id": "rejected_s", "full_name": "Rejected", "role": "groom", "barn_id": BARN, "account_status": "active", "role_status": "rejected"},
        {"id": "ended_s", "full_name": "Ended", "role": "groom", "barn_id": BARN, "disabled": True},
        {"id": "suspended_s", "full_name": "Suspended", "role": "groom", "barn_id": BARN, "account_status": "suspended", "role_status": "active"},
        {"id": "visitor_s", "full_name": "Visitor", "role": "trainer", "barn_id": OTHER, "account_status": "active", "role_status": "active"},
        {"id": "mirror_s", "full_name": "Mirror only", "role": "groom", "barn_id": OTHER, "account_status": "active", "role_status": "active"},
        {"id": "outsider_s", "full_name": "Outsider", "role": "groom", "barn_id": OTHER, "account_status": "active", "role_status": "active"},
        {"id": "acct_s", "full_name": "By account id", "role": "groom", "barn_id": OTHER},
        {"id": "personal_s", "full_name": "Personal account", "role": "groom", "barn_id": OTHER},
        {"id": "norole_s", "full_name": "No role", "role": "working_student", "barn_id": OTHER},
        {"id": "pendmem_s", "full_name": "Pending membership", "role": "groom", "barn_id": OTHER},
        {"id": "double_s", "full_name": "Two memberships", "role": "groom", "barn_id": OTHER},
        {"id": "dupe_s", "full_name": "Duplicate first", "role": "groom", "barn_id": BARN, "account_status": "suspended"},
        {"id": "dupe_s", "full_name": "Duplicate second", "role": "groom", "barn_id": BARN, "account_status": "active"},
    ])
    db.users.update_one({"id": "groom2_s"}, {"$set": {"delegated_capabilities": ["staff:read"]}})
    db.account_memberships.insert_many([
        {"id": "am_visitor_s", "user_id": "visitor_s", "barn_id": BARN, "membership_status": "active", "account_type": "facility", "role": "groom", "source": "invite"},
        {"id": "am_mirror_s", "user_id": "mirror_s", "barn_id": BARN, "membership_status": "active", "account_type": "facility", "role": "groom", "source": "users_mirror"},
        {"id": "am_outsider_s", "user_id": "outsider_s", "barn_id": BARN, "membership_status": "ended", "account_type": "facility", "role": "groom", "source": "invite"},
        {"id": "am_acct_s", "user_id": "acct_s", "account_id": BARN, "membership_status": "active", "account_type": "facility", "role": "trainer", "source": "invite"},
        {"id": "am_personal_s", "user_id": "personal_s", "barn_id": BARN, "membership_status": "active", "account_type": "personal", "role": "groom", "source": "invite"},
        {"id": "am_norole_s", "user_id": "norole_s", "barn_id": BARN, "membership_status": "active", "account_type": "facility", "source": "invite"},
        {"id": "am_pendmem_s", "user_id": "pendmem_s", "barn_id": BARN, "membership_status": "pending", "account_type": "facility", "role": "groom", "source": "invite"},
        {"id": "am_double_1", "user_id": "double_s", "barn_id": BARN, "membership_status": "active", "account_type": "facility", "role": "groom", "source": "invite"},
        {"id": "am_double_2", "user_id": "double_s", "account_id": BARN, "membership_status": "active", "account_type": "facility", "role": "trainer", "source": "invite"},
        {"id": "am_home_s", "user_id": "groom_s", "barn_id": BARN, "membership_status": "active", "account_type": "facility", "role": "trainer", "source": "invite"},
    ])
    ids = list(USERS) + ["pending_s", "rejected_s", "ended_s", "suspended_s", "visitor_s", "mirror_s", "outsider_s",
                         "acct_s", "personal_s", "norole_s", "pendmem_s", "double_s", "dupe_s", "visitor_s",
                         "nobody", "", "x" * 101, 7, None]

    async def compare():
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            mdb = motor[db.name]
            one = {u: await fm.barn_principal(mdb, BARN, u) for u in ids}
            many = await fm.barn_principals(mdb, BARN, ids)
            return {u: p for u, p in one.items() if p}, many
        finally:
            motor.close()
    one, many = asyncio.run(compare())
    assert many == one
    assert many["acct_s"]["role"] == "trainer"
    assert "norole_s" not in many   # barn_principal reads a membership with no role field as none; the batch must agree
    assert many["double_s"]["role"] == "groom" and many["groom_s"]["role"] == "groom"           # oldest membership; home role wins
    assert many["groom2_s"]["delegated_capabilities"] == ["staff:read"]
    assert {"personal_s", "pendmem_s", "dupe_s"}.isdisjoint(many)                              # dupe_s: the oldest row is suspended
    assert many["visitor_s"]["role"] == "groom" and {
        "pending_s", "rejected_s", "ended_s", "suspended_s", "mirror_s", "outsider_s", "mgr_x"}.isdisjoint(many)


def test_the_batched_lookup_counts_legacy_staff_in_the_primary_barn(db):
    import asyncio
    import os
    from motor.motor_asyncio import AsyncIOMotorClient
    from core import facility_maintenance as fm
    from core.tenancy import PRIMARY_BARN_ID
    db.users.insert_many([{"id": "legacy_s", "full_name": "Legacy", "role": "groom"},
                          {"id": "blank_s", "full_name": "Blank barn", "role": "groom", "barn_id": ""}])
    ids = ["legacy_s", "blank_s", "groom_s"]

    async def compare():
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            mdb = motor[db.name]
            one = {u: await fm.barn_principal(mdb, PRIMARY_BARN_ID, u) for u in ids}
            return {u: p for u, p in one.items() if p}, await fm.barn_principals(mdb, PRIMARY_BARN_ID, ids)
        finally:
            motor.close()
    one, many = asyncio.run(compare())
    assert many == one and set(many) == {"legacy_s", "blank_s"}


# ------------------- founder C47 PR 2 + C78 (3 Nov): a minor staff member's notice goes with their guardians, and the
# show response says what happened ("delivered" only when the staff member's own row was written)

def _minor_groom(db, birthdate, status, guardian):
    db.users.update_one({"id": "groom_s"}, {"$set": {"minor_status": status, **({"birthdate": birthdate} if birthdate else {})}})
    if guardian:
        db.users.insert_one({"id": "mom_s", "email": "mom_s@example.test", "full_name": "Mo Groom", "role": "parent",
                             "barn_id": BARN, "account_status": "active", "birthdate": "1980-01-01", "minor_status": "adult"})
        db.student_profiles.insert_one({"id": "sp_groom_s", "barn_id": BARN, "user_id": "groom_s", "birthdate": birthdate,
                                        "minor_status": status})
        db.guardian_links.insert_one({"id": "gl_groom_s", "barn_id": BARN, "student_profile_id": "sp_groom_s",
                                      "guardian_user_id": "mom_s", "status": "active", "authority_scopes": ["COMMUNICATION"],
                                      "version": 1})


@pytest.mark.parametrize("birthdate,status,guardian,notice,readers", [
    ("1990-05-01", "adult", False, "delivered", ["groom_s"]),                     # an adult is unchanged with C47 on
    ("2011-05-01", "minor_13_to_17", True, "delivered", ["groom_s", "mom_s"]),   # C78: the teen keeps it, a copy to mom
    ("2018-05-01", "under_13", True, "guardian_copies", ["mom_s"]),
    (None, "unknown", False, "held", []),                                       # no guardian who may receive it
])
def test_a_minor_staff_members_notice_goes_with_their_guardians(client, db, lined, monkeypatch, birthdate, status, guardian,
                                                                 notice, readers):
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
    _minor_groom(db, birthdate, status, guardian)
    shown = show(client, shared(client)).json()
    assert shown["visible_to_employee"] is True and shown["notice"] == notice
    rows = list(db.notifications.find({"event_type": "staff_review.visible"}, {"_id": 0}))
    assert sorted(r["user_id"] for r in rows) == readers
    assert all(r.get("guardian_copy_for") == "groom_s" for r in rows if r["user_id"] == "mom_s")


def test_a_leavers_notices_include_their_guardians_copies(client, db, lined, monkeypatch):
    import asyncio
    import os
    from motor.motor_asyncio import AsyncIOMotorClient
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
    _minor_groom(db, "2011-05-01", "minor_13_to_17", True)
    show(client, shared(client))
    db.notifications.insert_one({"id": "other", "user_id": "mom_s", "barn_id": BARN, "event_type": "staff_review.visible",
                                 "guardian_copy_for": "groom2_s"})      # another staff member's copy stays

    async def clear():
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await sr.clear_notices(motor[db.name], BARN, user_id="groom_s")
        finally:
            motor.close()
    assert asyncio.run(clear()) == 2
    assert [r["id"] for r in db.notifications.find({"event_type": "staff_review.visible"})] == ["other"]
