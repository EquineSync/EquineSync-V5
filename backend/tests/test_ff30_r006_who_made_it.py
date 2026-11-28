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

@pytest.mark.parametrize("substituted", ["the-child-as-the-rider", "this-trainer-as-the-trainer",
                                         "the-child-whose-rider-record-has-no-name"])
def test_a_ground_a_substitution_made_shows_who_substituted(on_mongo, ds, voids, monkeypatch, substituted):
    # The rule gives a lesson to the rider and trainer it now has, substitutes first. So a substitution can be what
    # made the ground: management sees who substituted, beside who booked the lesson for someone else.
    switched_on(monkeypatch)

    async def scenario(db, api):
        tied = dict(TIED, full_name="") if substituted == "the-child-whose-rider-record-has-no-name" else TIED
        await the_childs_agreement(db, api, monkeypatch, rider=tied)
        sub = {"substitution_state": "substituted", "substituted_by_user_id": "trina",
               "substituted_at": "2026-11-22T12:00:00+00:00"}
        if substituted == "this-trainer-as-the-trainer":
            await a_lesson(db, trainer_id="tom", substitute_trainer_id="trina", substitute_trainer_name="Trina",
                           rider_name="Teen Rider", created_by_user_id="mgr", created_at=MADE,
                           **{**sub, "substituted_by_user_id": "mgr"})
            expected = {"kind": "substituted", "rider": False, "trainer": True, "by": person("Mia Manager"),
                        "at": "2026-11-22T12:00:00+00:00", "recorded": True}
        else:                                                       # booked for a guest; the child substituted in
            await db.riders.insert_one(dict(GUEST))
            await a_lesson(db, rider_id="r-guest", rider_name="Guest Rider", substitute_rider_id="r-teen",
                           substitute_rider_name="Teen R.", created_by_user_id="mgr", created_at=MADE, **sub)
            expected = {"kind": "substituted", "rider": True, "trainer": False, "by": person("Trina"),
                        "at": "2026-11-22T12:00:00+00:00", "recorded": True}
        trainer = only((await shown(db))["trainers"])
        assert trainer["name"] == "Trina"
        ground = only(trainer["grounds"])
        assert ground["made"]["by"] == person("Mia Manager")
        assert ground.get("changed") == [expected]
        want = {"the-child-whose-rider-record-has-no-name": "Teen R.", "the-child-as-the-rider": "Teen Rider",
                "this-trainer-as-the-trainer": "Teen Rider"}[substituted]
        assert ground["rider_name"] == want                         # never the rider it was booked for
        assert await opens(db) and await refused(db, "tom")
    on_mongo(scenario)


def test_a_lesson_moved_to_a_new_time_shows_who_moved_it_last(on_mongo, ds, voids, monkeypatch):
    # A lesson that took place can be moved into the future, and is then a ground again.
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        history = [{"from": when(-3), "to": when(-1), "at": "2026-11-21T08:00:00+00:00", "by_user_id": "mgr"},
                   {"from": when(-1), "to": when(2), "at": "2026-11-23T08:00:00+00:00", "by_user_id": "trina"}]
        await a_lesson(db, created_by_user_id="mgr", created_at=MADE, reschedule_history=history,
                       rescheduled_at="2026-11-23T08:00:00+00:00")
        ground = only(only((await shown(db))["trainers"])["grounds"])
        assert ground.get("changed") == [{"kind": "moved", "times": 2, "by": person("Trina"),
                                      "at": "2026-11-23T08:00:00+00:00", "recorded": True}]
    on_mongo(scenario)


def test_a_lesson_whose_completion_was_undone_shows_who_undid_it(on_mongo, ds, voids, monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await a_lesson(db, created_by_user_id="mgr", created_at=MADE, reopened_by_user_id="trina",
                       reopened_at="2026-11-24T08:00:00+00:00")
        ground = only(only((await shown(db))["trainers"])["grounds"])
        assert ground.get("changed") == [{"kind": "reopened", "by": person("Trina"), "at": "2026-11-24T08:00:00+00:00",
                                      "recorded": True}]
    on_mongo(scenario)


# ---------- each standing place, with who made it ----------

def test_each_standing_place_is_shown_with_who_made_it_so_it_can_be_checked_afterwards(on_mongo, ds, voids, monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch, rider=TIED)
        await a_place(db)
        await db[lesson_openings.COMMITMENTS].update_one(
            {"id": "lsc-1"}, {"$set": {"created_by_user_id": "trina", "created_at": MADE}})
        ground = only(only((await shown(db))["trainers"])["grounds"])
        assert ground["kind"] == "standing_place"
        assert (ground["weekday"], ground["start"], ground["held_from"]) == (2, "16:00", "2026-01-05")
        assert ground["made"] == {"how": "placed", "by": person("Trina"), "at": MADE, "recorded": True}
        assert ground["tie"]["kind"] == "rider_record"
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
    # An adult's agreement and a lease rest on other facts (the horse's roster, a client link). The panel does not
    # explain those; it says that it does not apply, and why.
    switched_on(monkeypatch)

    async def scenario(db, api):
        if agreement == "an-adults":
            await adult_kept(db, api, monkeypatch)
        else:
            await the_childs_agreement(db, api, monkeypatch, rider=TIED)
            await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {"horse_id": "h-1"}})
            await a_lesson(db, created_by_user_id="trina", created_at=MADE)
        body = await shown(db)
        assert body == {"applies": False, "why": "adult" if agreement == "an-adults" else "lease"}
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
