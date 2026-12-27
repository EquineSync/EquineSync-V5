"""Add forms, PR 3 of 4: the people a barn-wide draft names (the lead on #1700, 18 Dec 2026, 7825164368, item 2), on
the real app and MongoDB.

Staff scheduling, time clock and handoff reports name staff; Add lesson names a rider and, when the person booking
isn't a trainer, who teaches it; Add training plan names a trainer; a document request names a template, its subject, a
countersigner and guardians. Once one of these left the barn (or a staff member stopped holding a staff role), opening
the form answered 404 and the form was locked for everyone. Now each is asked only of a save that newly names it, as the
horse is (PR 2): never on opening, reading, export or restore; each command still asks on submit.

What each draft holds: the person's typed words, the app's defaults (a date or time, a status, "normal", "unknown")
and ids they picked or typed (a guardian list is typed as comma-separated ids). The staff screens add ``staff_name``,
``outgoing_staff`` and ``incoming_staff`` only to the record they create (``transform``), never to the draft. None of
these forms holds barn-supplied content.
"""
from __future__ import annotations

import json
import secrets
from datetime import datetime, timedelta, timezone

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from core import input_recovery as recovery
from core.auth import create_token

BARN = "barn_people_named"
ELSEWHERE = "barn_people_elsewhere"
UNAVAILABLE = {"code": "recovery_denied", "message": "This recovery context is unavailable."}


def h():
    return {"Authorization": f"Bearer {create_token('mgr', 'barn_manager', BARN)}"}


def person(uid, role, barn=BARN):
    return {"id": uid, "email": f"{uid}@example.test", "full_name": uid.upper(), "role": role, "barn_id": barn,
            "email_verified": True, "account_status": "active", "role_status": "active"}


def seed(db):
    db.barns.insert_many([{"id": BARN, "name": "People Barn", "status": "active", "timezone": "UTC"},
                          {"id": ELSEWHERE, "name": "Elsewhere", "status": "active", "timezone": "UTC"}])
    db.users.insert_many([person("mgr", "barn_manager"), person("s1", "groom"), person("s9", "groom", ELSEWHERE),
                          person("t1", "trainer"), person("t9", "trainer", ELSEWHERE),
                          person("u1", "horse_owner"), person("u9", "horse_owner", ELSEWHERE),
                          person("g1", "horse_owner"), person("g9", "horse_owner", ELSEWHERE)])
    db.riders.insert_many([{"id": "r1", "barn_id": BARN, "full_name": "Rider One"},
                           {"id": "r9", "barn_id": ELSEWHERE, "full_name": "Rider Nine"}])
    db.student_profiles.insert_many([{"id": "p1", "barn_id": BARN}, {"id": "p9", "barn_id": ELSEWHERE}])
    db.document_templates.insert_many([
        {"id": "tpl1", "barn_id": BARN, "name": "Liability", "document_type": "waiver"},
        {"id": "tpl2", "barn_id": BARN, "name": "Photo", "document_type": "waiver"},
        {"id": "tpl9", "barn_id": ELSEWHERE, "name": "Other", "document_type": "waiver"}])


def moves(collection, uid):
    return lambda db: db[collection].update_one({"id": uid}, {"$set": {"barn_id": ELSEWHERE}})


def demoted(uid):
    return lambda db: db.users.update_one({"id": uid}, {"$set": {"role": "horse_owner"}})


def form(fields):
    return lambda value, text: {"form": {**fields(value), **text}}


# adapter, the field, a name that is good now, how it is lost, a name never good here, the draft around it.
CASES = {
    "staff-scheduling-left": ("quick_add_staff_scheduling", "staff_user_id", "s1", moves("users", "s1"), "s9",
                              form(lambda v: {"staff_user_id": v, "area": "Barn A"})),
    "staff-scheduling-demoted": ("quick_add_staff_scheduling", "staff_user_id", "s1", demoted("s1"), "s9",
                                 form(lambda v: {"staff_user_id": v, "area": "Barn A"})),
    "time-clock": ("quick_add_time_clock", "staff_user_id", "s1", moves("users", "s1"), "s9",
                   form(lambda v: {"staff_user_id": v, "break_minutes": 0})),
    "handoff-outgoing": ("quick_add_handoff_reports", "outgoing_staff_user_id", "s1", moves("users", "s1"), "s9",
                         form(lambda v: {"outgoing_staff_user_id": v, "priority": "normal"})),
    "handoff-incoming": ("quick_add_handoff_reports", "incoming_staff_user_id", "s1", moves("users", "s1"), "s9",
                         form(lambda v: {"incoming_staff_user_id": v, "priority": "normal"})),
    "lesson-rider": ("quick_add_lesson", "rider_id", "r1", moves("riders", "r1"), "r9",
                     form(lambda v: {"rider_id": v, "duration_min": 60})),
    "lesson-trainer": ("quick_add_lesson", "trainer_id", "t1", moves("users", "t1"), "t9",
                       form(lambda v: {"trainer_id": v, "duration_min": 60})),
    "plan-trainer": ("quick_add_training_plans", "trainer_user_id", "t1", moves("users", "t1"), "t9",
                     form(lambda v: {"trainer_user_id": v, "status": "planned"})),
    "document-template": ("quick_add_document_request", "template_id", "tpl1", moves("document_templates", "tpl1"),
                          "tpl9", form(lambda v: {"template_id": v, "minor_status": "unknown"})),
    "document-subject": ("quick_add_document_request", "subject_user_id", "u1", moves("users", "u1"), "u9",
                         form(lambda v: {"template_id": "tpl2", "subject_user_id": v})),
    "document-profile": ("quick_add_document_request", "subject_student_profile_id", "p1",
                         moves("student_profiles", "p1"), "p9",
                         form(lambda v: {"template_id": "tpl2", "subject_student_profile_id": v})),
    "document-countersigner": ("quick_add_document_request", "facility_countersigner_user_id", "u1",
                               moves("users", "u1"), "u9",
                               form(lambda v: {"template_id": "tpl2", "facility_countersigner_user_id": v})),
    "document-guardians": ("quick_add_document_request", "guardian_user_ids", "g1", moves("users", "g1"), "g1, g9",
                           form(lambda v: {"template_id": "tpl2", "guardian_user_ids": v})),
}
WORDS = {"quick_add_staff_scheduling": "notes", "quick_add_time_clock": "notes", "quick_add_handoff_reports": "summary",
         "quick_add_lesson": "focus", "quick_add_training_plans": "goal", "quick_add_document_request": "note"}


def draft(case, value, text):
    adapter, *_, build = CASES[case]
    return build(value, {WORDS[adapter]: text})


def open_form(client, adapter):
    return client.post("/api/recovery-drafts/open", headers=h(), json={"adapter": adapter})


def save(client, opened, payload, headers=None):
    nonce = secrets.token_bytes(12)
    aad = recovery.canonical({**opened["binding"], "revision": opened["revision"] + 1})
    cipher = AESGCM(recovery.unb64(opened["key_b64"])).encrypt(nonce, recovery.canonical(payload), aad)
    return client.put(f"/api/recovery-drafts/{opened['draft_id']}", headers=headers or h(), json={
        "expected_revision": opened["revision"], "write_id": f"w-{secrets.token_hex(4)}",
        "nonce_b64": recovery.b64(nonce), "ciphertext_b64": recovery.b64(cipher)})


def snapshot(opened):
    snap = opened["snapshot"]
    aad = recovery.canonical({**opened["binding"], "revision": snap["revision"]})
    plain = AESGCM(recovery.unb64(opened["key_b64"])).decrypt(
        recovery.unb64(snap["nonce_b64"]), recovery.unb64(snap["ciphertext_b64"]), aad)
    return json.loads(plain)


def reopened(client, adapter):
    response = open_form(client, adapter)
    assert response.status_code == 200, response.text
    return response.json()


def locked(client, db, case):
    """A draft naming the case's person (or template), saved while it was good; then it is lost."""
    adapter, _field, good, lose, _never, _build = CASES[case]
    payload = draft(case, good, "Before the change")
    first = save(client, reopened(client, adapter), payload)
    assert first.status_code == 200, first.text
    lose(db)
    return adapter, payload


@pytest.mark.parametrize("case", CASES)
def test_a_draft_naming_someone_who_left_still_opens_with_their_own_words(client, isolated_app_database, case):
    seed(isolated_app_database)
    adapter, payload = locked(client, isolated_app_database, case)
    response = open_form(client, adapter)
    assert response.status_code == 200, response.text   # the lock was a 404 here
    assert snapshot(response.json()) == payload


@pytest.mark.parametrize("case", CASES)
def test_the_draft_can_be_changed_while_it_keeps_naming_them(client, isolated_app_database, case):
    seed(isolated_app_database)
    adapter, _ = locked(client, isolated_app_database, case)
    changed = save(client, reopened(client, adapter), draft(case, CASES[case][2], "Changed after they left"))
    assert changed.status_code == 200, changed.text


@pytest.mark.parametrize("case", CASES)
def test_a_save_that_newly_names_someone_not_here_is_refused(client, isolated_app_database, case):
    seed(isolated_app_database)
    adapter, _ = locked(client, isolated_app_database, case)
    refused = save(client, reopened(client, adapter), draft(case, CASES[case][4], "Someone never here"))
    assert (refused.status_code, refused.json().get("detail")) == (404, UNAVAILABLE)


@pytest.mark.parametrize("case", CASES)
def test_the_first_save_naming_someone_not_here_is_refused(client, isolated_app_database, case):
    seed(isolated_app_database)
    adapter = CASES[case][0]
    first = save(client, reopened(client, adapter), draft(case, CASES[case][4], "First save"))
    assert (first.status_code, first.json().get("detail")) == (404, UNAVAILABLE)


@pytest.mark.parametrize("case", CASES)
def test_export_and_restore_do_not_ask_who_it_names(client, isolated_app_database, case):
    seed(isolated_app_database)
    adapter, payload = locked(client, isolated_app_database, case)
    row = reopened(client, adapter)
    exported = client.get(f"/api/recovery-drafts/{row['draft_id']}/export", headers=h())
    assert exported.status_code == 200, exported.text
    assert exported.json()["input"] == payload
    assert client.delete(f"/api/recovery-drafts/{row['draft_id']}", headers=h(),
                         params={"expected_revision": row["revision"]}).status_code == 200
    gone = client.get("/api/recovery-drafts/catalogue", headers=h(), params={"state": "discarded"}).json()["items"]
    discarded = next(item for item in gone if item["draft_id"] == row["draft_id"])
    restored = client.post(f"/api/recovery-drafts/{row['draft_id']}/restore", headers=h(),
                           json={"expected_revision": discarded["revision"]})
    assert restored.status_code == 200, restored.text
    assert snapshot(reopened(client, adapter)) == payload


@pytest.mark.parametrize("case", ["staff-scheduling-left", "time-clock", "handoff-outgoing", "handoff-incoming"])
def test_a_staff_field_newly_naming_a_member_without_a_staff_role_is_refused(client, isolated_app_database, case):
    seed(isolated_app_database)
    adapter = CASES[case][0]
    refused = save(client, reopened(client, adapter), draft(case, "u1", "An owner, not staff"))
    assert (refused.status_code, refused.json().get("detail")) == (404, UNAVAILABLE)


def test_a_trainer_names_only_themselves_on_a_training_plan(client, isolated_app_database):
    """A trainer's plan names its trainer; one naming another trainer is refused, as before (403)."""
    seed(isolated_app_database)
    isolated_app_database.users.insert_one(person("t2", "trainer"))
    as_t1 = {"Authorization": f"Bearer {create_token('t1', 'trainer', BARN)}"}
    opened = client.post("/api/recovery-drafts/open", headers=as_t1, json={"adapter": "quick_add_training_plans"})
    assert opened.status_code == 200, opened.text
    body = opened.json()
    nonce = secrets.token_bytes(12)
    aad = recovery.canonical({**body["binding"], "revision": body["revision"] + 1})
    payload = draft("plan-trainer", "t2", "Someone else's plan")
    cipher = AESGCM(recovery.unb64(body["key_b64"])).encrypt(nonce, recovery.canonical(payload), aad)
    refused = client.put(f"/api/recovery-drafts/{body['draft_id']}", headers=as_t1, json={
        "expected_revision": body["revision"], "write_id": "w-plan", "nonce_b64": recovery.b64(nonce),
        "ciphertext_b64": recovery.b64(cipher)})
    assert (refused.status_code, refused.json().get("detail")) == (403, UNAVAILABLE)


@pytest.mark.parametrize("trainer, accepted", [
    ("t1", True), ("visiting", True), ("visit-ended", False), ("not-current", False), ("s1", False), ("t9", False)])
def test_a_lesson_draft_names_exactly_the_trainers_the_booking_accepts(
        client, isolated_app_database, trainer, accepted):
    """A trainer whose home is here or who visits; not one whose visit ended or who isn't current, a groom or another
    barn's trainer. The draft's answer and the booking's are read side by side, so the two can't drift apart."""
    db = isolated_app_database
    seed(db)
    db.riders.update_one({"id": "r1"}, {"$set": {"minor_status": "adult"}})
    db.users.insert_many([person("visiting", "trainer", ELSEWHERE), person("visit-ended", "trainer", ELSEWHERE),
                          {**person("not-current", "trainer"), "role_status": "pending_review"}])
    db.account_memberships.insert_many([
        {"id": f"m_{uid}", "user_id": uid, "barn_id": BARN, "account_id": BARN, "account_type": "facility",
         "membership_status": state, "source": "invite", "role": "trainer"}
        for uid, state in (("visiting", "active"), ("visit-ended", "ended"))])
    kept = save(client, reopened(client, "quick_add_lesson"), {"form": {"trainer_id": trainer, "duration_min": 60}})
    start = (datetime.now(timezone.utc) + timedelta(days=5)).isoformat()
    booked = client.post("/api/lessons", headers=h(), json={"rider_id": "r1", "start_time": start, "duration_min": 60,
                                                            "trainer_id": trainer})
    assert (kept.status_code, booked.status_code) == ((200, 200) if accepted else (404, 422)), (kept.text, booked.text)


@pytest.mark.parametrize("trainer, status", [("t1", 200), ("t2", 404)])
def test_a_trainers_lesson_draft_names_only_themselves(client, isolated_app_database, trainer, status):
    seed(isolated_app_database)
    isolated_app_database.users.insert_one(person("t2", "trainer"))
    as_t1 = {"Authorization": f"Bearer {create_token('t1', 'trainer', BARN)}"}
    opened = client.post("/api/recovery-drafts/open", headers=as_t1, json={"adapter": "quick_add_lesson"})
    assert opened.status_code == 200, opened.text
    saved = save(client, opened.json(), {"form": {"trainer_id": trainer, "duration_min": 60}}, headers=as_t1)
    assert saved.status_code == status, saved.text


@pytest.mark.parametrize("trainer", ["t1", "__none__"], ids=["a-trainer-here", "nobody-chosen"])
def test_a_lesson_draft_keeps_its_trainer_choice(client, isolated_app_database, trainer):
    """Schedule Lesson holds its empty trainer choice as ``__none__``, which names nobody, so a save keeps it."""
    seed(isolated_app_database)
    payload = {"form": {"trainer_id": trainer, "duration_min": 60, "focus": "Canter work"}}
    kept = save(client, reopened(client, "quick_add_lesson"), payload)
    assert kept.status_code == 200, kept.text
    assert snapshot(reopened(client, "quick_add_lesson")) == payload


def test_a_template_less_request_newly_naming_someone_not_here_is_bad_input(client, isolated_app_database):
    """A proposed edit of a request with no template (or a boarding one) answers 422, as before."""
    seed(isolated_app_database)
    adapter = "quick_add_document_request"
    refused = save(client, reopened(client, adapter), {"form": {"subject_user_id": "u9", "note": "No template yet"}})
    assert (refused.status_code, refused.json().get("detail")) == (422, {
        "code": "boarding_draft_input_invalid", "message": "Check the boarding request input and try again."})


@pytest.mark.parametrize("before, after", [
    ("g1", "g1, g2"),            # the lost guardian, unchanged, beside a new one who is here
    ("g1", ["g1", "g2"]),        # the same names, now as a list
    (["g1"], "g1"),              # a list typed back as a string
])
def test_a_lost_guardian_kept_in_the_list_is_not_asked_again(client, isolated_app_database, before, after):
    seed(isolated_app_database)
    isolated_app_database.users.insert_one(person("g2", "horse_owner"))
    adapter = "quick_add_document_request"
    first = save(client, reopened(client, adapter), {"form": {"template_id": "tpl2", "guardian_user_ids": before}})
    assert first.status_code == 200, first.text
    moves("users", "g1")(isolated_app_database)
    kept = save(client, reopened(client, adapter), {"form": {"template_id": "tpl2", "guardian_user_ids": after}})
    assert kept.status_code == 200, kept.text


def test_a_guardian_named_in_any_shape_is_asked(client, isolated_app_database):
    seed(isolated_app_database)
    adapter = "quick_add_document_request"
    payload = {"form": {"template_id": "tpl2", "guardian_user_ids": {"g9": 1}}}
    refused = save(client, reopened(client, adapter), payload)
    assert (refused.status_code, refused.json().get("detail")) == (404, UNAVAILABLE)


def test_a_subject_is_asked_again_when_the_template_changes(client, isolated_app_database):
    """The subject's check reads the template (a boarding agreement's eligible guest), so a new template asks it
    again."""
    seed(isolated_app_database)
    adapter, payload = locked(client, isolated_app_database, "document-subject")   # u1 left, template tpl2
    changed = save(client, reopened(client, adapter), {"form": {**payload["form"], "template_id": "tpl1"}})
    assert (changed.status_code, changed.json().get("detail")) == (404, UNAVAILABLE)


def test_a_template_no_longer_here_is_answered_before_a_new_subject(client, isolated_app_database):
    """As before: with the draft's template gone, a newly named subject not here is a 404, not the boarding 422."""
    seed(isolated_app_database)
    adapter, payload = locked(client, isolated_app_database, "document-template")   # tpl1 left
    refused = save(client, reopened(client, adapter), {"form": {**payload["form"], "subject_user_id": "u9"}})
    assert (refused.status_code, refused.json().get("detail")) == (404, UNAVAILABLE)


def test_a_manager_made_trainer_keeps_their_plan_draft_naming_another_trainer(client, isolated_app_database):
    """A trainer names only themselves, but only on a new name: a draft from before their role changed opens."""
    seed(isolated_app_database)
    adapter, payload = locked(client, isolated_app_database, "plan-trainer")   # names t1, who then left
    isolated_app_database.users.update_one({"id": "mgr"}, {"$set": {"role": "trainer"}})
    as_trainer = {"Authorization": f"Bearer {create_token('mgr', 'trainer', BARN)}"}
    opened = client.post("/api/recovery-drafts/open", headers=as_trainer, json={"adapter": adapter})
    assert opened.status_code == 200, opened.text
    assert snapshot(opened.json()) == payload
