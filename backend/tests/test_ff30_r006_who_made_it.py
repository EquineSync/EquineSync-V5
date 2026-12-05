"""#1747: barn management can see which trainers can open a child rider's signed agreement, and on what footing,
behind COMMS_FEATURES=docusign_signed_copies + signature_webhook_gate (the switch of the rule it explains).

Founder SC-3t (saved 2026-11-28T12:01:27Z): "SC-3t yes: it counts as approved". The option's text: "Each lesson and
place is recorded with who made it, so it can be checked afterwards. Nothing stops it at the time". Lead, 28 Nov 2026:
"for each ground a trainer qualifies on, management should see three things: the ground (lesson, standing place or
billing agreement), who made it, and who made the rider record or lesson field that ties it to this child."

One read, `GET /api/document-signatures/requests/{id}/trainer-grounds`, for the management of the request's barn. It
is built from the records the rule itself rests on (core/child_rider_trainers hands them back), so what it lists is
what the rule opens. Real Mongo; the agreement is the minor's kept one the SC-3 tests use.
"""
import pytest

from core import child_rider_trainers, lesson_openings
from core.document_workflows import DOCUMENT_REQUESTS_COLLECTION as REQUESTS
from test_docusign_sending import BARN, ds, on_mongo, user  # noqa: F401 - fixtures
from test_ff30_r006_child_rider_trainers import (CHILD, GUEST, RIDER, a_lesson, a_place, an_agreement, opens, refused,
                                                 the_childs_agreement, when)
from test_ff30_r006_f1c_readers import adult_kept, nothing_named, switched_on
from test_guardian_envelopes import voids  # noqa: F401 - a fixture
from test_signer_copies import as_person

MADE = "2026-11-20T09:00:00+00:00"                                   # when a seeded record was made
ADDED = "2026-10-01T08:00:00+00:00"                                  # when the seeded rider record was added
TIED = {**RIDER, "created_by": "mgr", "created_at": ADDED}           # the child's rider record, with its maker


def panel_path(rid="req-1"):
    return f"/api/document-signatures/requests/{rid}/trainer-grounds"


async def panel(db, who="mgr", rid="req-1"):
    return await as_person(db, who, path=panel_path(rid))


async def shown(db, who="mgr"):
    """The panel as this manager reads it: the answer's body, which must be a 200."""
    response = await panel(db, who)
    assert response.status_code == 200, response.text
    return response.json()


def only(rows):
    assert len(rows) == 1, rows
    return rows[0]


def person(name, here=True):
    return {"name": name, "here": here}


# ---------- each lesson, with who made it ----------

def test_each_lesson_is_shown_with_who_made_it_so_it_can_be_checked_afterwards(on_mongo, ds, voids, monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        start = when(2)
        await a_lesson(db, start_time=start, created_by_user_id="trina", created_at=MADE)
        body = await shown(db)
        assert body["applies"] is True
        trainer = only(body["trainers"])
        assert (trainer["name"], trainer["here"]) == ("Trina", True)
        ground = only(trainer["grounds"])
        assert ground["kind"] == "lesson"
        assert (ground["starts_at"], ground["rider_name"]) == (start, "Teen Rider")
        assert ground["made"] == {"how": "booked", "by": person("Trina"), "at": MADE, "recorded": True}
        assert ground.get("changed") == []
    on_mongo(scenario)


def test_a_lesson_management_booked_for_a_trainer_names_management_as_its_maker(on_mongo, ds, voids, monkeypatch):
    # The trainer is who takes the lesson. The maker is who booked it: they are not always the same person.
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await a_lesson(db, created_by_user_id="mgr", created_at=MADE, trainer_name="Trina")
        trainer = only((await shown(db))["trainers"])
        assert trainer["name"] == "Trina"
        assert only(trainer["grounds"])["made"]["by"] == person("Mia Manager")
    on_mongo(scenario)


def test_a_lesson_made_before_makers_were_kept_reads_not_recorded_and_never_names_the_trainer(on_mongo, ds, voids,
                                                                                               monkeypatch):
    # Lessons made before #1745 was deployed keep no maker. The panel says so. It does not guess from the trainer.
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await a_lesson(db, trainer_name="Trina", created_at=MADE)    # no created_by_user_id at all
        made = only(only((await shown(db))["trainers"])["grounds"])["made"]
        assert made == {"how": "booked", "by": None, "at": MADE, "recorded": False}
    on_mongo(scenario)


@pytest.mark.parametrize("how", ["approved_request", "waiting_list", "calendar_import"])
def test_the_words_follow_how_the_lesson_was_made_and_say_no_more_than_the_record(on_mongo, ds, voids, monkeypatch, how):
    # An approved request names its approver; a place filled from the waiting list names whoever put the rider on the
    # list; an import names the importer. The panel says which, so the name is not read as "booked it by hand".
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        fields = {"created_by_user_id": "mgr", "created_at": MADE}
        if how == "waiting_list":
            fields["group_waitlist_entry_id"] = "wl-1"
        elif how == "calendar_import":
            fields.update({"imported_from": "calendar", "imported_by_user_id": "mgr"})
        await a_lesson(db, **fields)
        if how == "approved_request":
            await db.lesson_booking_requests.insert_one({
                "id": "lbr-1", "barn_id": BARN, "status": "approved", "lesson_id": "les-1", "rider_id": "r-teen",
                "requested_by_user_id": "mom", "decided_by_user_id": "mgr", "decided_at": MADE})
        made = only(only((await shown(db))["trainers"])["grounds"])["made"]
        assert (made["how"], made["by"]) == (how, person("Mia Manager"))
    on_mongo(scenario)


# ---------- what was done to a lesson since it was made ----------

T1, T2 = "2026-11-22T12:00:00+00:00", "2026-11-23T09:00:00+00:00"


async def a_manager(db, uid="max", name="Max Manager"):
    """A second manager: who made a change, so the panel's name for it can only come from that change."""
    await db.users.insert_one({**user(uid, role="barn_manager"), "full_name": name})


async def substituted(db, at, by, **sent):
    """A substitution as the route records it: one lesson.substituted event with the ids that were sent (the Lessons
    screen sends the booked rider and horse unless another is picked), by whoever sent it."""
    await db.lesson_training_events.insert_one({
        "id": f"ev-{at}", "barn_id": BARN, "collection": "lessons", "record_id": "les-1", "event_type": "lesson.substituted",
        "metadata": {"reason": "cover", "substitute_trainer_id": sent.get("trainer"), "substitute_horse_id": sent.get("horse"),
                     "substitute_rider_id": sent.get("rider")},
        "created_at": at, "created_by_user_id": by})


def a_substitution(by, at, **fields):
    return {"substitution_state": "substituted", "substituted_by_user_id": by, "substituted_at": at, **fields}


@pytest.mark.parametrize("case", ["the-child-as-the-rider", "this-trainer-as-the-trainer",
                                  "the-child-whose-rider-record-has-no-name"])
def test_a_ground_a_substitution_made_shows_who_substituted(on_mongo, ds, voids, monkeypatch, case):
    # The rule gives a lesson to the rider and trainer it now has, substitutes first. So a substitution can be what
    # made the ground: management sees who substituted, beside who booked the lesson for someone else. The rows are
    # shapes the Lessons screen writes: it sends the booked rider unless another is picked.
    switched_on(monkeypatch)

    async def scenario(db, api):
        tied = dict(TIED, full_name="") if case == "the-child-whose-rider-record-has-no-name" else TIED
        await the_childs_agreement(db, api, monkeypatch, rider=tied)
        await a_manager(db)
        if case == "this-trainer-as-the-trainer":                   # booked with Tom; Trina made the substitute
            await a_lesson(db, trainer_id="tom", rider_name="Teen Rider", created_by_user_id="mgr", created_at=MADE,
                           **a_substitution("max", T1, substitute_trainer_id="trina", substitute_trainer_name="Trina",
                                            substitute_rider_id="r-teen", substitute_rider_name="Teen Rider"))
            await substituted(db, T1, "max", trainer="trina", rider="r-teen")
            expected = {"kind": "substituted", "rider": None, "trainer": "substituted", "by": person("Max Manager"),
                        "at": T1, "recorded": True}
        else:                                                       # booked for a guest; the child substituted in
            await db.riders.insert_one(dict(GUEST))
            await a_lesson(db, rider_id="r-guest", rider_name="Guest Rider", created_by_user_id="mgr", created_at=MADE,
                           **a_substitution("max", T1, substitute_rider_id="r-teen", substitute_rider_name="Teen R."))
            await substituted(db, T1, "max", rider="r-teen")
            expected = {"kind": "substituted", "rider": "substituted", "trainer": None, "by": person("Max Manager"),
                        "at": T1, "recorded": True}
        trainer = only((await shown(db))["trainers"])
        assert trainer["name"] == "Trina"
        ground = only(trainer["grounds"])
        assert ground["made"]["by"] == person("Mia Manager")
        assert ground.get("changed") == [expected]
        want = "Teen R." if case == "the-child-whose-rider-record-has-no-name" else "Teen Rider"
        assert ground["rider_name"] == want                         # never the rider it was booked for
        assert await opens(db) and await refused(db, "tom")
    on_mongo(scenario)


def test_a_substitution_that_changed_neither_the_rider_nor_the_trainer_is_not_said_to(on_mongo, ds, voids, monkeypatch):
    # A horse-only substitution from the screen sends the booked rider again (its default). That is not a substitute
    # rider, as the rest of the app reads it (core/lesson_outcome, core/lesson_move_requests).
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await a_manager(db)
        await a_lesson(db, created_by_user_id="mgr", created_at=MADE,
                       **a_substitution("max", T1, substitute_rider_id="r-teen", substitute_horse_id="h-2"))
        await substituted(db, T1, "max", rider="r-teen", horse="h-2")
        assert only(only((await shown(db))["trainers"])["grounds"]).get("changed") == []
    on_mongo(scenario)


def test_each_substitution_is_shown_with_who_made_it_not_only_the_last(on_mongo, ds, voids, monkeypatch):
    # Max substitutes the child into a guest's lesson; later Mia changes only the horse and picks the child again as
    # the rider. The row keeps Mia as the last to substitute. The events keep both, so the panel names Max for the
    # child and nothing for Mia's horse change.
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await a_manager(db)
        await db.riders.insert_one(dict(GUEST))
        await a_lesson(db, rider_id="r-guest", rider_name="Guest Rider", created_by_user_id="mgr", created_at=MADE,
                       **a_substitution("mgr", T2, substitute_rider_id="r-teen", substitute_horse_id="h-2"))
        await substituted(db, T1, "max", rider="r-teen")
        await substituted(db, T2, "mgr", rider="r-teen", horse="h-2")
        assert only(only((await shown(db))["trainers"])["grounds"]).get("changed") == [
            {"kind": "substituted", "rider": "substituted", "trainer": None, "by": person("Max Manager"), "at": T1,
             "recorded": True}]
    on_mongo(scenario)


def test_a_substitution_left_at_the_screens_defaults_puts_the_booked_rider_back_and_says_so(on_mongo, ds, voids,
                                                                                            monkeypatch):
    # The screen's rider field starts at the booked rider. Booked: the child, with Tom. Max substitutes a guest in
    # (the child no longer rides). Later Mia makes Trina the trainer and leaves the rider at its default, which puts
    # the child back. Trina now takes the lesson with the child: both acts are shown, each with who did it.
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await a_manager(db)
        await db.riders.insert_one(dict(GUEST))
        await a_lesson(db, trainer_id="tom", created_by_user_id="mgr", created_at=MADE,
                       **a_substitution("mgr", T2, substitute_rider_id="r-teen", substitute_trainer_id="trina"))
        await substituted(db, T1, "max", rider="r-guest")
        await substituted(db, T2, "mgr", rider="r-teen", trainer="trina")
        assert only(only((await shown(db))["trainers"])["grounds"]).get("changed") == [
            {"kind": "substituted", "rider": "substituted", "trainer": None, "by": person("Max Manager"), "at": T1,
             "recorded": True},
            {"kind": "substituted", "rider": "restored", "trainer": "substituted", "by": person("Mia Manager"), "at": T2,
             "recorded": True}]
        assert await opens(db) and await refused(db, "tom")
    on_mongo(scenario)


def test_a_trainer_put_back_and_a_trainer_replaced_by_another_are_each_said(on_mongo, ds, voids, monkeypatch):
    # Booked with Tom. Ted is made the trainer; Tom is put back; Ted again; then Trina in Ted's place. Each says what it
    # did to the trainer the lesson had just before it.
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await a_manager(db)
        await db.users.insert_one(user("ted", role="trainer"))
        t3, t4 = "2026-11-24T09:00:00+00:00", "2026-11-25T09:00:00+00:00"
        await a_lesson(db, trainer_id="tom", created_by_user_id="mgr", created_at=MADE,
                       **a_substitution("max", t4, substitute_rider_id="r-teen", substitute_trainer_id="trina"))
        await substituted(db, T1, "max", rider="r-teen", trainer="ted")
        await substituted(db, T2, "mgr", rider="r-teen", trainer="tom")
        await substituted(db, t3, "max", rider="r-teen", trainer="ted")
        await substituted(db, t4, "max", rider="r-teen", trainer="trina")
        assert only(only((await shown(db))["trainers"])["grounds"]).get("changed") == [
            {"kind": "substituted", "rider": None, "trainer": "substituted", "by": person("Max Manager"), "at": T1,
             "recorded": True},
            {"kind": "substituted", "rider": None, "trainer": "restored", "by": person("Mia Manager"), "at": T2,
             "recorded": True},
            {"kind": "substituted", "rider": None, "trainer": "substituted", "by": person("Max Manager"), "at": t3,
             "recorded": True},
            {"kind": "substituted", "rider": None, "trainer": "substituted", "by": person("Max Manager"), "at": t4,
             "recorded": True}]
    on_mongo(scenario)


def test_a_substitution_of_the_rider_and_the_trainer_at_once_is_one_line(on_mongo, ds, voids, monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await a_manager(db)
        await db.riders.insert_one(dict(GUEST))
        await a_lesson(db, rider_id="r-guest", trainer_id="tom", created_by_user_id="mgr", created_at=MADE,
                       **a_substitution("max", T1, substitute_rider_id="r-teen", substitute_trainer_id="trina"))
        await substituted(db, T1, "max", rider="r-teen", trainer="trina")
        assert only(only((await shown(db))["trainers"])["grounds"]).get("changed") == [
            {"kind": "substituted", "rider": "substituted", "trainer": "substituted", "by": person("Max Manager"),
             "at": T1, "recorded": True}]
    on_mongo(scenario)


def test_a_lesson_booked_under_the_older_trainer_field_is_replayed_from_that_trainer(on_mongo, ds, voids, monkeypatch):
    # A lesson may name its trainer only as trainer_user_id. Sending that same trainer again is not a change.
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await a_manager(db)
        await db.riders.insert_one(dict(GUEST))
        await db.lessons.insert_one({"id": "les-1", "barn_id": BARN, "rider_id": "r-guest", "trainer_user_id": "trina",
                                     "start_time": when(2), "duration_min": 45, "created_by_user_id": "mgr",
                                     "created_at": MADE,
                                     **a_substitution("max", T1, substitute_rider_id="r-teen", substitute_trainer_id="trina")})
        await substituted(db, T1, "max", rider="r-teen", trainer="trina")
        assert only(only((await shown(db))["trainers"])["grounds"]).get("changed") == [
            {"kind": "substituted", "rider": "substituted", "trainer": None, "by": person("Max Manager"), "at": T1,
             "recorded": True}]
    on_mongo(scenario)


@pytest.mark.parametrize("missing", ["a-later-trainer-substitution", "a-later-substitution-that-put-the-booked-rider-back"])
def test_when_a_substitution_is_missing_from_the_record_the_panel_says_so(on_mongo, ds, voids, monkeypatch, missing):
    # The substitution's event is written after its change has committed, so one can be missing. Where the events do
    # not lead to what the lesson is now, the panel says that not every substitution is on record, what the lesson
    # now has, and who made the last one (the row keeps that).
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await a_manager(db)
        await db.riders.insert_one(dict(GUEST))
        if missing == "a-later-trainer-substitution":               # booked: a guest, with Tom
            await a_lesson(db, rider_id="r-guest", trainer_id="tom", created_by_user_id="mgr", created_at=MADE,
                           **a_substitution("mgr", T2, substitute_rider_id="r-teen", substitute_trainer_id="trina"))
            await substituted(db, T1, "max", rider="r-teen")
            recorded = {"rider": "substituted", "trainer": None}
            now = {"rider": "substituted", "trainer": "substituted"}
        else:                                                       # booked: the child, with Tom
            await a_lesson(db, trainer_id="tom", created_by_user_id="mgr", created_at=MADE,
                           **a_substitution("mgr", T2, substitute_rider_id="r-teen", substitute_trainer_id="trina"))
            await substituted(db, T1, "max", rider="r-guest", trainer="trina")
            recorded = {"rider": "substituted", "trainer": "substituted"}
            now = {"rider": None, "trainer": "substituted"}
        assert only(only((await shown(db))["trainers"])["grounds"]).get("changed") == [
            {"kind": "substituted", **recorded, "by": person("Max Manager"), "at": T1, "recorded": True},
            {"kind": "substitutions_incomplete", **now, "by": person("Mia Manager"), "at": T2, "recorded": True}]
    on_mongo(scenario)


def test_a_substitution_with_no_event_on_record_is_said_to_be_missing_from_the_record(on_mongo, ds, voids,
                                                                                     monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await a_manager(db)
        await db.riders.insert_one(dict(GUEST))
        await a_lesson(db, rider_id="r-guest", created_by_user_id="mgr", created_at=MADE,
                       **a_substitution("max", T1, substitute_rider_id="r-teen"))
        assert only(only((await shown(db))["trainers"])["grounds"]).get("changed") == [
            {"kind": "substitutions_incomplete", "rider": "substituted", "trainer": None, "by": person("Max Manager"),
             "at": T1, "recorded": True}]
    on_mongo(scenario)


def test_every_change_of_a_lessons_time_is_shown_with_who_made_it(on_mongo, ds, voids, monkeypatch):
    # A lesson that took place can be moved into the future, and is then a ground again. That move need not be the
    # last one, so every move the row keeps is shown, in order.
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await a_manager(db)
        history = [{"from": when(-3), "to": when(1), "at": "2026-11-21T08:00:00+00:00", "by_user_id": "max"},
                   {"from": when(1), "to": when(2), "at": "2026-11-23T08:00:00+00:00", "by_user_id": "trina"}]
        await a_lesson(db, created_by_user_id="mgr", created_at=MADE, reschedule_history=history,
                       rescheduled_at="2026-11-23T08:00:00+00:00")
        ground = only(only((await shown(db))["trainers"])["grounds"])
        assert ground.get("changed") == [
            {"kind": "moved", "from": history[0]["from"], "to": history[0]["to"], "by": person("Max Manager"),
             "at": "2026-11-21T08:00:00+00:00", "recorded": True},
            {"kind": "moved", "from": history[1]["from"], "to": history[1]["to"], "by": person("Trina"),
             "at": "2026-11-23T08:00:00+00:00", "recorded": True}]
    on_mongo(scenario)


def test_past_twenty_changes_of_time_the_earlier_ones_are_counted(on_mongo, ds, voids, monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        history = [{"from": when(n), "to": when(n + 1), "at": f"2026-11-{n + 1:02d}T08:00:00+00:00", "by_user_id": "mgr"}
                   for n in range(22)]
        await a_lesson(db, created_by_user_id="mgr", created_at=MADE, reschedule_history=history)
        changed = only(only((await shown(db))["trainers"])["grounds"]).get("changed")
        assert changed[0] == {"kind": "earlier_moves", "count": 2}
        assert [c["at"] for c in changed[1:]] == [entry["at"] for entry in history[2:]]
    on_mongo(scenario)


def test_a_lesson_whose_completion_was_undone_shows_who_undid_it_last(on_mongo, ds, voids, monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await a_manager(db)
        await a_lesson(db, created_by_user_id="mgr", created_at=MADE, reopened_by_user_id="max",
                       reopened_at="2026-11-24T08:00:00+00:00")
        ground = only(only((await shown(db))["trainers"])["grounds"])
        assert ground.get("changed") == [{"kind": "reopened", "by": person("Max Manager"), "at": "2026-11-24T08:00:00+00:00",
                                          "recorded": True}]
    on_mongo(scenario)


@pytest.mark.parametrize("tie", ["the-lesson-itself-names-the-child", "the-lesson-names-another-child"])
def test_a_substitution_that_sends_the_booked_rider_again_keeps_the_tie_as_it_was(on_mongo, ds, voids, monkeypatch,
                                                                                    tie):
    # The rule: once a substitute rider takes a lesson, the lesson's own id (written for the rider it was booked for)
    # says nothing. A "substitute" who is the booked rider is no substitute, so the lesson's own id still counts:
    # it ties the child where the rider record does not, and two ids that differ still tie nobody.
    switched_on(monkeypatch)

    async def scenario(db, api):
        resent = a_substitution("mgr", T1, substitute_rider_id="r-teen", substitute_horse_id="h-2")
        if tie == "the-lesson-itself-names-the-child":
            untied = {key: value for key, value in TIED.items() if key != "student_profile_id"}
            await the_childs_agreement(db, api, monkeypatch, rider=untied)
            await a_lesson(db, student_profile_id=CHILD, created_by_user_id="trina", created_at=MADE, **resent)
            assert await opens(db)
            assert only(only((await shown(db))["trainers"])["grounds"])["tie"] == {"kind": "lesson"}
        else:
            await the_childs_agreement(db, api, monkeypatch, rider=TIED)
            await a_lesson(db, student_profile_id="sp-sib", created_by_user_id="trina", created_at=MADE, **resent)
            assert await refused(db)
            assert (await shown(db))["trainers"] == []
    on_mongo(scenario)


# ---------- each standing place, with who made it ----------

def test_each_standing_place_is_shown_with_who_made_it_so_it_can_be_checked_afterwards(on_mongo, ds, voids, monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await a_place(db)
        await db[lesson_openings.COMMITMENTS].update_one(
            {"id": "lsc-1"}, {"$set": {"created_by_user_id": "trina", "created_at": MADE}})
        # Making a place moves its opening's version and updated_by (lesson_openings._bump), as the app does. That is
        # not an edit of the opening, and is not shown as one.
        await db[lesson_openings.OPENINGS].update_one(
            {"id": "op-1"}, {"$set": {"updated_by_user_id": "trina", "updated_at": MADE, "request_log": []}})
        ground = only(only((await shown(db))["trainers"])["grounds"])
        assert ground["kind"] == "standing_place"
        assert (ground["weekday"], ground["start"], ground["held_from"]) == (2, "16:00", "2026-01-05")
        assert ground["made"] == {"how": "placed", "by": person("Trina"), "at": MADE, "recorded": True}
        assert ground["tie"]["kind"] == "rider_record"
        assert ground.get("changed") == []
    on_mongo(scenario)


def test_an_edit_of_the_opening_made_before_the_place_is_not_shown(on_mongo, ds, voids, monkeypatch):
    # An edit before the place was made cannot have touched it: the place was made inside the opening's dates as they
    # then stood. Only what was done since is shown. One made at the same moment as the place is shown: the records
    # cannot say which came first.
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await a_manager(db)
        await a_place(db, starts_on="2026-11-23")
        await db[lesson_openings.COMMITMENTS].update_one({"id": "lsc-1"}, {"$set": {"created_at": MADE}})
        log = [{"request_id": "rq-1", "op": "change_opening", "by_user_id": "max", "at": "2026-11-10T08:00:00+00:00",
                "body_hash": "h1"},
               {"request_id": "rq-2", "op": "change_opening", "by_user_id": "max", "at": MADE, "body_hash": "h2"},
               {"request_id": "rq-3", "op": "change_opening", "by_user_id": "mgr", "at": "2026-11-24T08:00:00+00:00",
                "body_hash": "h3"}]
        await db[lesson_openings.OPENINGS].update_one({"id": "op-1"}, {"$set": {"request_log": log}})
        assert only(only((await shown(db))["trainers"])["grounds"]).get("changed") == [
            {"kind": "opening_edited", "by": person("Max Manager"), "at": MADE, "recorded": True},
            {"kind": "opening_edited", "by": person("Mia Manager"), "at": "2026-11-24T08:00:00+00:00", "recorded": True}]
    on_mongo(scenario)


def test_past_ten_edits_of_the_opening_the_earlier_ones_are_counted(on_mongo, ds, voids, monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await a_place(db)
        log = [{"request_id": f"rq-{n}", "op": "change_opening", "by_user_id": "mgr",
                "at": f"2026-11-{n + 1:02d}T08:00:00+00:00", "body_hash": f"h{n}"} for n in range(12)]
        await db[lesson_openings.OPENINGS].update_one({"id": "op-1"}, {"$set": {"request_log": log}})
        changed = only(only((await shown(db))["trainers"])["grounds"]).get("changed")
        assert changed[0] == {"kind": "earlier_opening_edits", "count": 2}
        assert [c["at"] for c in changed[1:]] == [entry["at"] for entry in log[2:]]
    on_mongo(scenario)


EVENTS_KEYS = [("record_id", 1), ("event_type", 1), ("created_at", 1)]   # how the panel reads substitution events


async def events_indexes(db):
    """Each index on the lesson events, by name: its keys in order."""
    return {info["name"]: list(dict(info["key"]).items())
            for info in await db.lesson_training_events.list_indexes().to_list(50)}


def test_startup_makes_the_substitution_events_index_in_a_step_of_its_own():
    # Lead, 28 Nov 2026 22:05Z: "move _index_substitutions out of the request path into core/lifespan's startup block
    # (one _ensure_index_on_keys line in a step of its own), so a manager's first panel view never starts an index
    # build." Its own step, beside the other lesson indexes: a failure costs only speed, so it is logged (its type and
    # code, never its message, which can name the database) and never stops a boot. The keys are the ones the panel
    # reads the events by.
    import inspect
    from core import lifespan, signed_copy_footing
    assert getattr(signed_copy_footing, "EVENTS_INDEX", None) == EVENTS_KEYS
    assert ('            try:\n'
            '                await _ensure_index_on_keys(db.lesson_training_events, '
            '[("record_id", 1), ("event_type", 1), ("created_at", 1)])\n'
            '            except Exception as exc:  # noqa: BLE001 - its type and code only: a message can name the database\n'
            '                code = getattr(exc, "code", None)\n'
            '                logger.warning("substitution-events index creation failed: %s%s; the panel\'s reads stay correct, only slower",\n'
            '                               type(exc).__name__, f" (code {code})" if code is not None else "")\n') in inspect.getsource(lifespan)


def test_a_panel_read_makes_no_index(on_mongo, ds, voids, monkeypatch):
    # A manager's view never starts an index build: with no index on the events, a read that shows a lesson leaves the
    # indexes as they were. (Each scenario has a database of its own, made and dropped by on_mongo.)
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await a_lesson(db, created_by_user_id="trina", created_at=MADE)
        await substituted(db, T1, "mgr", trainer="trina")
        before = await events_indexes(db)
        assert EVENTS_KEYS not in before.values()
        assert [t["name"] for t in (await shown(db))["trainers"]] == ["Trina"]
        assert await events_indexes(db) == before
    on_mongo(scenario)


def test_with_the_startup_index_the_panels_events_read_is_an_index_scan(on_mongo, ds, voids, monkeypatch):
    # The read the panel makes for each shown lesson, through the index startup makes: only that lesson's
    # substitution events are examined, not every barn's, nor its other events.
    switched_on(monkeypatch)

    async def scenario(db, api):
        from core import lifespan, signed_copy_footing
        assert hasattr(signed_copy_footing, "EVENTS_INDEX") and hasattr(signed_copy_footing, "_substitutions_filter")
        await lifespan._ensure_index_on_keys(db.lesson_training_events, signed_copy_footing.EVENTS_INDEX)
        await db.lesson_training_events.insert_many(
            [{"id": f"ev-other-{n}", "barn_id": BARN, "collection": "lessons", "record_id": f"les-other-{n}",
              "event_type": "lesson.substituted", "created_at": T1, "metadata": {}} for n in range(40)]
            + [{"id": f"ev-{n}", "barn_id": BARN, "collection": "lessons", "record_id": "les-1",
                "event_type": "lesson.substituted", "created_at": at, "metadata": {}} for n, at in enumerate((T1, T2))]
            + [{"id": f"ev-moved-{n}", "barn_id": BARN, "collection": "lessons", "record_id": "les-1",
                "event_type": "lesson.moved", "created_at": T1, "metadata": {}} for n in range(3)])
        plan = await db.command("explain", {"find": "lesson_training_events",
                                            "filter": signed_copy_footing._substitutions_filter("les-1"),
                                            "sort": dict(signed_copy_footing.SUBSTITUTIONS_SORT)},
                                verbosity="executionStats")
        assert "COLLSCAN" not in str(plan["queryPlanner"]["winningPlan"]), plan["queryPlanner"]["winningPlan"]
        assert plan["executionStats"]["totalDocsExamined"] == 2
        assert [e["created_at"] for e in await signed_copy_footing._substitutions(db, {"id": "les-1"})] == [T1, T2]
    on_mongo(scenario)


def test_a_standing_place_shows_each_edit_of_its_opening(on_mongo, ds, voids, monkeypatch):
    # Clearing or moving the opening's last date can make a place in an opening that had run out count again. Each
    # edit of the opening is kept in its request log, with who made it.
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await a_manager(db)
        await a_place(db)
        log = [{"request_id": "rq-1", "op": "change_opening", "by_user_id": "max", "at": "2026-11-24T08:00:00+00:00",
                "body_hash": "h1"},
               {"request_id": "rq-2", "op": "change_opening", "by_user_id": "mgr", "at": "2026-11-25T08:00:00+00:00",
                "body_hash": "h2"}]
        await db[lesson_openings.OPENINGS].update_one(
            {"id": "op-1"}, {"$set": {"request_log": log, "updated_by_user_id": "trina", "updated_at": "2026-11-26T08:00:00+00:00"}})
        ground = only(only((await shown(db))["trainers"])["grounds"])
        assert ground.get("changed") == [
            {"kind": "opening_edited", "by": person("Max Manager"), "at": "2026-11-24T08:00:00+00:00", "recorded": True},
            {"kind": "opening_edited", "by": person("Mia Manager"), "at": "2026-11-25T08:00:00+00:00", "recorded": True}]
    on_mongo(scenario)


# ---------- each agreement, with who proposed and who accepted it ----------

def test_an_agreement_in_force_is_shown_with_who_proposed_and_accepted_it_and_none_of_its_terms(on_mongo, ds, voids,
                                                                                                 monkeypatch):
    # In force from and until, proposed by, accepted by. No money and no terms (lead, 28 Nov 2026).
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await an_agreement(db, beneficiary={"kind": "student", "id": CHILD}, reviewed_by="trina", reviewed_at=MADE,
                           responded_by="mom", responded_at="2026-11-21T10:00:00+00:00",
                           terms={"rate_cents": 987654, "note": "private-terms-text"}, beneficiary_name="Teen Rider")
        response = await panel(db)
        assert response.status_code == 200, response.text
        ground = only(only(response.json()["trainers"])["grounds"])
        assert ground == {
            "kind": "agreement", "in_force_from": "2026-01-01", "in_force_until": None,
            "proposed": {"by": person("Trina"), "at": MADE, "recorded": True},
            "accepted": {"by": person("Mom"), "at": "2026-11-21T10:00:00+00:00", "recorded": True},
            "tie": {"kind": "agreement"}}
        assert "987654" not in response.text and "private-terms-text" not in response.text
    on_mongo(scenario)


def test_an_agreement_tied_through_a_rider_record_shows_that_record_and_when_it_ends(on_mongo, ds, voids,
                                                                                   monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await an_agreement(db, beneficiary={"kind": "rider", "id": "r-teen"}, effective_through="2099-12-31",
                           reviewed_by="trina", reviewed_at=MADE)
        ground = only(only((await shown(db))["trainers"])["grounds"])
        assert (ground["in_force_from"], ground["in_force_until"]) == ("2026-01-01", "2099-12-31")
        assert ground["tie"] == {"kind": "rider_record", "rider_name": "Teen Rider", "by": person("Mia Manager"),
                                 "at": ADDED, "recorded": True}
    on_mongo(scenario)


# ---------- the tie, with who made it ----------

@pytest.mark.parametrize("tie", ["a-rider-record", "the-lesson-itself"])
def test_the_tie_to_the_child_is_shown_with_who_made_it(on_mongo, ds, voids, monkeypatch, tie):
    switched_on(monkeypatch)

    async def scenario(db, api):
        if tie == "a-rider-record":
            await the_childs_agreement(db, api, monkeypatch, rider=TIED)
            await a_lesson(db, created_by_user_id="trina", created_at=MADE)
            expected = {"kind": "rider_record", "rider_name": "Teen Rider", "by": person("Mia Manager"), "at": ADDED,
                        "recorded": True}
        else:                                                       # the rider record names no child; the lesson does
            untied = {key: value for key, value in TIED.items() if key != "student_profile_id"}
            await the_childs_agreement(db, api, monkeypatch, rider=untied)
            await a_lesson(db, student_profile_id=CHILD, created_by_user_id="trina", created_at=MADE)
            expected = {"kind": "lesson"}                           # made with the lesson: its maker is shown beside it
        ground = only(only((await shown(db))["trainers"])["grounds"])
        assert ground["tie"] == expected
        assert ground["made"]["by"] == person("Trina")
    on_mongo(scenario)


def test_a_rider_record_with_no_maker_reads_not_recorded(on_mongo, ds, voids, monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch)             # RIDER: no created_by, no created_at
        await a_lesson(db, created_by_user_id="trina", created_at=MADE)
        tie = only(only((await shown(db))["trainers"])["grounds"])["tie"]
        assert tie == {"kind": "rider_record", "rider_name": "Teen Rider", "by": None, "at": None, "recorded": False}
    on_mongo(scenario)


# ---------- names ----------

@pytest.mark.parametrize("maker", ["someone-who-has-left", "an-account-that-is-gone"])
def test_a_maker_who_is_no_longer_here_is_still_shown(on_mongo, ds, voids, monkeypatch, maker):
    # Checked afterwards means after people have left too. Someone who has left is named and marked; an account that
    # no longer exists has no name to show, and the panel still says a maker was recorded.
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        if maker == "someone-who-has-left":
            await db.users.insert_one({**user("old", role="trainer"), "barn_id": "barn-2", "full_name": "Olive Old"})
        await a_lesson(db, created_by_user_id="old", created_at=MADE)
        made = only(only((await shown(db))["trainers"])["grounds"])["made"]
        assert made["recorded"] is True
        assert made["by"] == (person("Olive Old", here=False) if maker == "someone-who-has-left" else person(None, here=False))
    on_mongo(scenario)


# ---------- what it lists is what the rule opens ----------

def test_what_the_panel_lists_is_what_the_rule_opens(on_mongo, ds, voids, monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        assert (await shown(db))["trainers"] == []                  # nothing on record: nobody listed, nobody opens
        assert await refused(db) and await refused(db, "tom")
        await a_lesson(db, created_by_user_id="trina", created_at=MADE)
        assert [t["name"] for t in (await shown(db))["trainers"]] == ["Trina"]
        assert await opens(db) and await refused(db, "tom")
        await db.lessons.update_one({"id": "les-1"}, {"$set": {"cancelled": True}})
        assert (await shown(db))["trainers"] == []                  # the ground ended: gone at the next read
        assert await refused(db)
    on_mongo(scenario)


def test_two_trainers_with_grounds_are_both_listed_each_with_their_own(on_mongo, ds, voids, monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await a_lesson(db, created_by_user_id="trina", created_at=MADE)
        await a_lesson(db, id="les-2", trainer_id="tom", created_by_user_id="mgr", created_at=MADE)
        listed = {t["name"]: [g["made"]["by"]["name"] for g in t["grounds"]] for t in (await shown(db))["trainers"]}
        assert listed == {"Tom": ["Mia Manager"], "Trina": ["Trina"]}
        assert await opens(db) and await opens(db, "tom")
    on_mongo(scenario)


def test_a_trainer_who_has_left_the_barn_is_not_listed(on_mongo, ds, voids, monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await a_lesson(db, created_by_user_id="trina", created_at=MADE)
        assert [t["name"] for t in (await shown(db))["trainers"]] == ["Trina"]
        await db.users.update_one({"id": "trina"}, {"$set": {"barn_id": "barn-2"}})      # gone; the lesson is left
        assert (await shown(db))["trainers"] == []
    on_mongo(scenario)


def test_only_a_trainer_is_listed_a_manager_who_takes_the_childs_lesson_opens_as_management(on_mongo, ds, voids,
                                                                                              monkeypatch):
    # The reader rule opens a child's agreement, as the child's own trainer, for the role "trainer" only. A manager who
    # teaches the lesson already opens every signed copy of the barn as its management, and is not listed here.
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await a_lesson(db, trainer_id="mgr", created_by_user_id="mgr", created_at=MADE)
        assert (await shown(db))["trainers"] == []
    on_mongo(scenario)


def test_a_child_whose_profile_does_not_stand_has_nobody_listed(on_mongo, ds, voids, monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await a_lesson(db, created_by_user_id="trina", created_at=MADE)
        await db.student_profiles.update_one({"id": CHILD}, {"$set": {"archived_at": "2026-11-01T00:00:00Z"}})
        assert (await shown(db))["trainers"] == []
        assert await refused(db)
    on_mongo(scenario)


def test_the_five_lessons_shown_are_the_nearest_whatever_order_they_were_made_in(on_mongo, ds, voids, monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        starts = {n: when(2 + n) for n in range(7)}
        for n in (6, 3, 0, 5, 1, 4, 2):                             # made out of order
            await a_lesson(db, id=f"les-{n}", start_time=starts[n], created_by_user_id="trina", created_at=MADE)
        grounds = only((await shown(db))["trainers"])["grounds"]
        assert [g["starts_at"] for g in grounds] == [starts[n] for n in range(5)]
    on_mongo(scenario)


def test_each_kind_of_ground_shows_five_and_says_there_are_more(on_mongo, ds, voids, monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        for n in range(7):
            await a_lesson(db, id=f"les-{n}", start_time=when(2 + n), created_by_user_id="trina", created_at=MADE)
        await a_place(db)
        body = await shown(db)
        trainer = only(body["trainers"])
        assert body["limit"] == 5
        assert [g["kind"] for g in trainer["grounds"]] == ["lesson"] * 5 + ["standing_place"]
        assert trainer["more"] == ["lesson"]
    on_mongo(scenario)


# ---------- who may read it ----------

@pytest.mark.parametrize("reader", ["the-barn-manager", "the-barn-owner", "an-admin"])
def test_the_management_of_the_requests_barn_reads_it(on_mongo, ds, voids, monkeypatch, reader):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await a_lesson(db, created_by_user_id="trina", created_at=MADE)
        who = "mgr"
        if reader != "the-barn-manager":
            who = "boss"
            await db.users.insert_one(user("boss", role="barn_owner" if reader == "the-barn-owner" else "admin"))
        assert [t["name"] for t in (await shown(db, who))["trainers"]] == ["Trina"]
    on_mongo(scenario)


@pytest.mark.parametrize("reader", ["the-trainer-who-qualifies", "the-childs-guardian", "another-barns-manager",
                                    "a-groom", "the-child"])
def test_nobody_else_reads_it_and_the_refusal_names_nothing(on_mongo, ds, voids, monkeypatch, reader):
    # Never the family, never a trainer. Everyone but the barn's own management gets the answer an unknown request gets.
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await a_lesson(db, created_by_user_id="trina", created_at=MADE)
        who = {"the-trainer-who-qualifies": "trina", "the-childs-guardian": "mom", "the-child": "teen"}.get(reader)
        if reader == "another-barns-manager":
            who = "far-mgr"
            await db.users.insert_one({**user("far-mgr", role="barn_manager"), "barn_id": "barn-2"})
        elif reader == "a-groom":
            who = "gina"
            await db.users.insert_one(user("gina", role="groom"))
        elif reader == "the-child" and not await db.users.find_one({"id": "teen"}):
            await db.users.insert_one(user("teen", role="rider"))
        unknown = await panel(db, who, rid="req-none")
        response = await panel(db, who)
        assert nothing_named(response) and response.content == unknown.content, reader
    on_mongo(scenario)


def test_with_the_switch_off_the_panel_answers_404(on_mongo, ds, voids, monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await a_lesson(db, created_by_user_id="trina", created_at=MADE)
        assert (await panel(db)).status_code == 200
        monkeypatch.delenv("COMMS_FEATURES", raising=False)
        assert nothing_named(await panel(db))
    on_mongo(scenario)


def test_asked_directly_the_panel_refuses_with_the_switch_off_and_anyone_who_is_not_this_barns_management(
        on_mongo, ds, voids, monkeypatch):
    # The read loads nothing while the switch is off, and reads only the signed-in barn. The panel does not rest on
    # either: asked directly, it makes both checks itself.
    from core import signed_copy_footing, signed_copy_readers
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await a_lesson(db, created_by_user_id="trina", created_at=MADE)
        request = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        manager = await db.users.find_one({"id": "mgr"}, {"_id": 0})
        trina = await db.users.find_one({"id": "trina"}, {"_id": 0})
        assert (await signed_copy_footing.panel(db, request=request, user=manager))["applies"] is True
        for refused_user in (trina, {**manager, "barn_id": "barn-2"}, {}):
            with pytest.raises(signed_copy_readers.NotFound):
                await signed_copy_footing.panel(db, request=request, user=refused_user)
        with pytest.raises(signed_copy_readers.NotFound):
            await signed_copy_footing.panel(db, request=None, user=manager)
        monkeypatch.delenv("COMMS_FEATURES", raising=False)
        with pytest.raises(signed_copy_readers.NotFound):
            await signed_copy_footing.panel(db, request=request, user=manager)
    on_mongo(scenario)


# ---------- where it does not apply ----------

@pytest.mark.parametrize("agreement", ["an-adults", "a-childs-lease"])
def test_for_an_agreement_the_childs_grounds_do_not_decide_it_says_so_in_words(on_mongo, ds, voids, monkeypatch,
                                                                               agreement):
    # An adult's agreement and a lease rest on other facts (the horse's roster, a client link). The grounds part does
    # not explain those; it says that it does not apply, and why. Who opened it is listed beside (#1747 PR 2): none.
    switched_on(monkeypatch)

    async def scenario(db, api):
        if agreement == "an-adults":
            await adult_kept(db, api, monkeypatch)
        else:
            await the_childs_agreement(db, api, monkeypatch, rider=TIED)
            await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {"horse_id": "h-1"}})
            await a_lesson(db, created_by_user_id="trina", created_at=MADE)
        body = await shown(db)
        assert body == {"applies": False, "why": "adult" if agreement == "an-adults" else "lease", "opened": []}
    on_mongo(scenario)


def test_before_a_signed_copy_is_kept_there_is_nothing_to_open(on_mongo, ds, voids, monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        from test_docusign_sending import minor_setup
        await minor_setup(db)                                       # the request exists; nothing signed, nothing kept
        assert await shown(db) == {"applies": False, "why": "not_kept"}
    on_mongo(scenario)


# ---------- the rule hands back what it rests on ----------

def test_the_rule_hands_back_the_records_it_rests_on_and_qualifies_is_at_least_one(on_mongo, ds, voids, monkeypatch):
    # One rule: each ground's yes or no is "is there such a record", and the panel is given those same records.
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        ask = dict(barn_id=BARN, student_profile_id=CHILD, riders={"r-teen": dict(TIED)}, trainer_id="trina")
        assert await child_rider_trainers.lessons_to_come(db, **ask) == []
        assert await child_rider_trainers.lesson_to_come(db, **ask) is False
        assert await child_rider_trainers.qualifies(db, barn_id=BARN, student_profile_id=CHILD, trainer_id="trina") is False
        await a_lesson(db)
        await a_lesson(db, id="les-2", start_time=when(3))
        await a_place(db)
        await an_agreement(db, beneficiary={"kind": "rider", "id": "r-teen"})
        lessons = await child_rider_trainers.lessons_to_come(db, **ask, limit=5)
        assert sorted(fact["record"]["id"] for fact in lessons) == ["les-1", "les-2"]
        assert {fact["kind"] for fact in lessons} == {"lesson"} and {fact["tie"]["kind"] for fact in lessons} == {"rider_record"}
        assert len(await child_rider_trainers.lessons_to_come(db, **ask)) == 1          # the rule asks for one
        place = only(await child_rider_trainers.standing_places(db, **ask, limit=5))
        assert (place["kind"], place["record"]["id"], place["opening"]["id"]) == ("standing_place", "lsc-1", "op-1")
        agreed = only(await child_rider_trainers.agreements_in_force(db, **ask, limit=5))
        assert (agreed["kind"], agreed["record"]["id"], agreed["tie"]["kind"]) == ("agreement", "tba-1", "rider_record")
        for ground in child_rider_trainers.GROUNDS:
            assert await ground(db, **ask) is True
        assert await child_rider_trainers.qualifies(db, barn_id=BARN, student_profile_id=CHILD, trainer_id="trina") is True
        other = {**ask, "trainer_id": "tom"}
        for finder in child_rider_trainers.FINDERS:
            assert await finder(db, **other, limit=5) == []
    on_mongo(scenario)
