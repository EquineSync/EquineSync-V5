"""FF-30-R006: which trainer may open a child rider's signed agreement that is not a lease, behind
COMMS_FEATURES=docusign_signed_copies + signature_webhook_gate.

Founder SC-3 (first read 2026-11-27T22:41:48Z): "C, lesson on record". SC-3r (2026-11-27T22:44:54Z): "SC-3r: A" (only a
current enrolment or a lesson still to come). SC-3s (27 Nov 2026): "Yes, it counts" (a training agreement in force that
names the child). The lead's rulings of 27 and 28 Nov 2026: three grounds, each read again at every open and tied to
the child by a stored id only; a trainer who has left does not count; the refusal names nothing.

Real Mongo. The agreement is a minor's, signed by a guardian and kept by the real check (the F1c tests' helpers). The
child is student profile "sp-teen"; the child's rider record is "r-teen".
"""
from datetime import date, datetime, timedelta, timezone

import pytest

from core import lesson_openings
from core.document_workflows import DOCUMENT_REQUESTS_COLLECTION as REQUESTS
from test_docusign_sending import BARN, ds, on_mongo  # noqa: F401 - fixtures
from test_ff30_r006_f1c_readers import (a_client_link, a_roster, minor_kept, nothing_named, reads, staff_side,
                                         switched_on, trainers)
from test_ff30_r006_signed_copies import PDF
from test_guardian_envelopes import voids  # noqa: F401 - a fixture
from test_signer_copies import as_person

CHILD = "sp-teen"
RIDER = {"id": "r-teen", "barn_id": BARN, "full_name": "Teen Rider", "student_profile_id": CHILD,
         "minor_status": "minor_13_to_17"}
SIBLING = {"id": "r-sib", "barn_id": BARN, "full_name": "Sib Rider", "student_profile_id": "sp-sib",
           "minor_status": "minor_13_to_17"}
GUEST = {"id": "r-guest", "barn_id": BARN, "full_name": "Guest Rider"}       # a rider record with no student profile


def when(days):
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()


async def the_childs_agreement(db, api, monkeypatch, rider=RIDER):
    """Two trainers, the child's kept agreement, and the child's rider record. Returns the counted guardian copy."""
    await trainers(db)
    kept = await minor_kept(db, api, monkeypatch)
    if rider:
        await db.riders.insert_one(dict(rider))
    return kept


async def a_lesson(db, **fields):
    await db.lessons.insert_one({"id": "les-1", "barn_id": BARN, "rider_id": "r-teen", "trainer_id": "trina",
                                 "start_time": when(2), "duration_min": 45, **fields})


async def a_place(db, *, trainer="trina", rider="r-teen", starts_on="2026-01-05", ends_on=None, status="active",
                  valid_to=None):
    await db[lesson_openings.OPENINGS].insert_one({
        "id": "op-1", "barn_id": BARN, "trainer_user_id": trainer, "status": "active", "weekday": 2, "start": "16:00",
        "duration_min": 45, "valid_from": "2026-01-01", "valid_to": valid_to})
    await db[lesson_openings.COMMITMENTS].insert_one({
        "id": "lsc-1", "barn_id": BARN, "opening_id": "op-1", "rider_id": rider, "status": status,
        "starts_on": starts_on, "ends_on": ends_on})


async def an_agreement(db, *, beneficiary, trainer="trina", payer="mom", version_status="accepted",
                       agreement_status="active", effective_from="2026-01-01", effective_through=None, **version):
    """A trainer billing agreement as the billing routes store it: the trainer proposed it, the payer answered."""
    await db.users.update_one({"id": payer}, {"$set": {"minor_status": "adult"}})
    await db.trainer_billing_programs.insert_one({"id": "prog-1", "barn_id": BARN, "trainer_user_id": trainer,
                                                  "status": "active", "name": "Weekly lessons"})
    accepted = version_status == "accepted"
    await db.trainer_billing_agreements.insert_one({
        "id": "tba-1", "barn_id": BARN, "program_id": "prog-1", "trainer_user_id": trainer, "status": agreement_status,
        "versions": [{"version": 1, "status": version_status, "effective_from": effective_from,
                      "effective_through": effective_through, "beneficiary": beneficiary, "payer_user_id": payer,
                      "accepted_by": payer if accepted else None, "source_hash": "terms-1",
                      "accepted_source_hash": "terms-1" if accepted else None, **version}]})


async def opens(db, who="trina"):
    response = await as_person(db, who, path=staff_side())
    return response.status_code == 200 and response.content == PDF


async def refused(db, who="trina"):
    """The one refusal: the answer an unknown request gets, and nothing more."""
    unknown = await as_person(db, who, path=staff_side("req-none"))
    response = await as_person(db, who, path=staff_side())
    return nothing_named(response) and response.content == unknown.content


# ---------- with no ground ----------

def test_a_trainer_with_nothing_on_record_for_the_child_gets_a_404_that_names_nothing(on_mongo, ds, voids, monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch)
        await a_client_link(db, client="mom")                       # the parent is trina's client: not a ground
        assert await refused(db)
        assert await refused(db, "tom")
        assert await reads(db) == []
    on_mongo(scenario)


# ---------- a lesson still to come ----------

def test_a_lesson_still_to_come_makes_its_trainer_the_childs_own_trainer(on_mongo, ds, voids, monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        mom = await the_childs_agreement(db, api, monkeypatch)
        await a_lesson(db)
        assert await opens(db)
        assert await refused(db, "tom")                             # another trainer in the barn
        assert [(r["actor_user_id"], r["metadata"]["reader"], r["metadata"]["copy_request_id"])
                for r in await reads(db)] == [("trina", "trainer", mom["id"])]
        await db.lessons.update_one({"id": "les-1"}, {"$set": {"status": "cancelled", "cancelled": True}})
        assert await refused(db)                                    # read again at the next open
    on_mongo(scenario)


def test_the_lessons_own_student_id_ties_it_to_the_child_when_the_rider_record_has_none(on_mongo, ds, voids, monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        untied = {key: value for key, value in RIDER.items() if key != "student_profile_id"}
        await the_childs_agreement(db, api, monkeypatch, rider=untied)
        await a_lesson(db, student_profile_id=CHILD)
        assert await opens(db)
    on_mongo(scenario)


def test_the_trainer_who_takes_the_lesson_is_the_one_who_qualifies(on_mongo, ds, voids, monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch)
        await a_lesson(db, trainer_id="tom", substitute_trainer_id="trina")   # trina substitutes for tom
        assert await opens(db)
        assert await refused(db, "tom")
    on_mongo(scenario)


def test_a_child_who_rides_as_the_substitute_is_the_lessons_rider(on_mongo, ds, voids, monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch)
        await db.riders.insert_one(dict(SIBLING))
        await a_lesson(db, rider_id="r-sib", student_profile_id="sp-sib", substitute_rider_id="r-teen")
        assert await opens(db)
    on_mongo(scenario)


def test_a_lesson_that_names_its_trainer_only_as_trainer_user_id_counts(on_mongo, ds, voids, monkeypatch):
    # Lessons written before trainer_id was used name their trainer as trainer_user_id.
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch)
        await a_lesson(db, trainer_id=None, trainer_user_id="trina")
        assert await opens(db)
        assert await refused(db, "tom")
    on_mongo(scenario)


@pytest.mark.parametrize("case", [
    "a-lesson-that-already-took-place", "a-cancelled-lesson", "a-familys-late-cancel",
    "a-late-cancel-the-trainer-recorded", "a-completed-lesson", "a-lesson-another-trainer-takes",
    "a-lesson-with-no-trainer", "a-lesson-in-another-barn", "a-rider-record-without-the-tie",
    "the-lessons-id-and-the-riders-id-differ", "an-ended-rider-record", "a-substitute-rider-took-the-lesson",
    "a-lesson-with-a-time-that-cannot-be-read"])
def test_a_lesson_that_is_not_a_ground_opens_nothing(on_mongo, ds, voids, monkeypatch, case):
    switched_on(monkeypatch)

    async def scenario(db, api):
        rider = dict(RIDER)
        lesson = {}
        if case == "a-lesson-that-already-took-place":
            lesson = {"start_time": when(-1)}
        elif case == "a-cancelled-lesson":
            lesson = {"status": "cancelled", "cancelled": True}
        elif case == "a-familys-late-cancel":                       # core/lesson_client_cancel: the lesson is cancelled
            lesson = {"status": "cancelled", "cancelled": True, "cancel_late": True, "attendance": "late_cancel"}
        elif case == "a-late-cancel-the-trainer-recorded":          # the actuals route: the row stays not cancelled
            lesson = {"attendance": "late_cancel"}
        elif case == "a-completed-lesson":
            lesson = {"completed": True}
        elif case == "a-lesson-another-trainer-takes":
            lesson = {"trainer_id": "tom"}
        elif case == "a-lesson-with-no-trainer":
            lesson = {"trainer_id": None}
        elif case == "a-lesson-in-another-barn":
            lesson = {"barn_id": "barn-2"}
        elif case == "a-rider-record-without-the-tie":
            rider.pop("student_profile_id")
        elif case == "the-lessons-id-and-the-riders-id-differ":
            lesson = {"student_profile_id": "sp-sib"}
        elif case == "an-ended-rider-record":
            rider["archived_at"] = "2026-11-01T00:00:00Z"
            lesson = {"student_profile_id": CHILD}
        elif case == "a-substitute-rider-took-the-lesson":          # booked for the child; a guest rides it. The
            lesson = {"student_profile_id": CHILD, "substitute_rider_id": "r-guest"}   # lesson's own id is the booked rider's
        elif case == "a-lesson-with-a-time-that-cannot-be-read":
            lesson = {"start_time": "next Tuesday"}
        await the_childs_agreement(db, api, monkeypatch, rider=rider)
        await db.riders.insert_many([dict(SIBLING), dict(GUEST)])
        await a_lesson(db, **lesson)
        assert await refused(db), case
        assert await reads(db) == []
    on_mongo(scenario)


# ---------- a standing place that has not ended ----------

def test_a_standing_place_in_a_trainers_lessons_makes_them_the_childs_own_trainer(on_mongo, ds, voids, monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch)
        await a_place(db)
        assert await opens(db)
        assert await refused(db, "tom")
        yesterday = (date.fromisoformat(await lesson_openings._barn_today(db, BARN)) - timedelta(days=1)).isoformat()
        await db[lesson_openings.COMMITMENTS].update_one({"id": "lsc-1"}, {"$set": {"status": "ended", "ends_on": yesterday}})
        assert await refused(db)                                    # ended: refused at the next open
    on_mongo(scenario)


def test_a_standing_place_that_starts_later_has_not_ended(on_mongo, ds, voids, monkeypatch):
    # core/lesson_openings._holding has no start bound: a place is held from the day it is made.
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch)
        await a_place(db, starts_on="2099-01-05")
        assert await opens(db)
    on_mongo(scenario)


def test_a_standing_place_holds_through_its_last_day(on_mongo, ds, voids, monkeypatch):
    # "Today or later", on a day held still so the test does not depend on the hour it runs.
    switched_on(monkeypatch)

    async def the_20th(db, barn_id):
        return "2026-11-20"
    monkeypatch.setattr(lesson_openings, "_barn_today", the_20th)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch)
        await a_place(db, status="ended", ends_on="2026-11-20")
        assert await opens(db)
        await db[lesson_openings.COMMITMENTS].update_one({"id": "lsc-1"}, {"$set": {"ends_on": "2026-11-19"}})
        assert await refused(db)
    on_mongo(scenario)


def test_a_standing_place_counts_through_its_openings_last_day_and_not_after(on_mongo, ds, voids, monkeypatch):
    # A place is made open-ended. If its opening has a last date, none of the opening's weeks run after it, though the
    # place itself was never ended. The place is a ground through that day and not after. The day is held still.
    switched_on(monkeypatch)

    async def the_20th(db, barn_id):
        return "2026-11-20"
    monkeypatch.setattr(lesson_openings, "_barn_today", the_20th)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch)
        await a_place(db, valid_to="2026-11-20")
        assert await opens(db)
        await db[lesson_openings.OPENINGS].update_one({"id": "op-1"}, {"$set": {"valid_to": "2026-11-19"}})
        assert await refused(db)
    on_mongo(scenario)


@pytest.mark.parametrize("case", [
    "a-place-that-ended-yesterday", "a-place-in-another-trainers-lessons", "a-rider-record-without-the-tie",
    "another-childs-place", "a-place-in-another-barn", "an-ended-rider-record",
    "the-childs-rider-record-is-another-barns", "the-childs-place-ended-and-another-child-holds-the-opening"])
def test_a_standing_place_that_is_not_a_ground_opens_nothing(on_mongo, ds, voids, monkeypatch, case):
    switched_on(monkeypatch)

    async def scenario(db, api):
        rider = dict(RIDER)
        place = {}
        if case == "a-rider-record-without-the-tie":
            rider.pop("student_profile_id")
        elif case == "a-place-in-another-trainers-lessons":
            place = {"trainer": "tom"}
        elif case == "another-childs-place":
            place = {"rider": "r-sib"}
        elif case == "an-ended-rider-record":
            rider["archived_at"] = "2026-11-01T00:00:00Z"
        elif case == "the-childs-rider-record-is-another-barns":
            rider["barn_id"] = "barn-2"
        await the_childs_agreement(db, api, monkeypatch, rider=rider)
        await db.riders.insert_one(dict(SIBLING))
        today = date.fromisoformat(await lesson_openings._barn_today(db, BARN))
        if case in ("a-place-that-ended-yesterday", "the-childs-place-ended-and-another-child-holds-the-opening"):
            place = {"status": "ended", "ends_on": (today - timedelta(days=1)).isoformat()}
        await a_place(db, **place)
        if case == "the-childs-place-ended-and-another-child-holds-the-opening":
            await db[lesson_openings.COMMITMENTS].insert_one({
                "id": "lsc-2", "barn_id": BARN, "opening_id": "op-1", "rider_id": "r-sib", "status": "active",
                "starts_on": today.isoformat(), "ends_on": None})
        if case == "a-place-in-another-barn":
            await db[lesson_openings.COMMITMENTS].update_one({"id": "lsc-1"}, {"$set": {"barn_id": "barn-2"}})
            await db[lesson_openings.OPENINGS].update_one({"id": "op-1"}, {"$set": {"barn_id": "barn-2"}})
        assert await refused(db), case
    on_mongo(scenario)


# ---------- a training agreement in force that names the child ----------

def test_an_agreement_in_force_that_names_the_child_by_student_id_is_a_ground(on_mongo, ds, voids, monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        mom = await the_childs_agreement(db, api, monkeypatch, rider=None)       # no rider record is needed
        await an_agreement(db, beneficiary={"kind": "student", "id": CHILD})
        assert await opens(db)
        assert await refused(db, "tom")
        assert [(r["actor_user_id"], r["metadata"]["reader"], r["metadata"]["copy_request_id"])
                for r in await reads(db)] == [("trina", "trainer", mom["id"])]
        await db.trainer_billing_agreements.update_one({"id": "tba-1"}, {"$set": {"status": "revoked"}})
        assert await refused(db)                                    # ended: refused at the next open
    on_mongo(scenario)


def test_an_agreement_in_force_that_names_the_childs_rider_record_is_a_ground(on_mongo, ds, voids, monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch)
        await an_agreement(db, beneficiary={"kind": "rider", "id": "r-teen"})
        assert await opens(db)
    on_mongo(scenario)


@pytest.mark.parametrize("case", [
    "it-names-a-rider-record-without-the-tie", "it-is-proposed-and-not-accepted", "it-was-declined",
    "the-agreement-was-ended", "its-term-is-over", "it-has-not-started", "it-names-another-child-of-the-family",
    "it-is-another-trainers", "someone-other-than-the-payer-accepted-it", "the-accepted-terms-are-not-these-terms",
    "the-payer-is-no-longer-the-childs-guardian", "its-program-is-closed", "it-is-another-barns",
    "a-later-version-in-force-names-another-child", "it-is-another-trainers-under-this-trainers-program",
    "its-program-is-another-trainers", "its-beneficiary-id-is-not-an-id", "its-beneficiary-is-not-a-record",
    "one-of-its-versions-is-not-a-record"])
def test_an_agreement_that_is_not_in_force_for_the_child_opens_nothing(on_mongo, ds, voids, monkeypatch, case):
    switched_on(monkeypatch)

    async def scenario(db, api):
        rider = dict(RIDER)
        terms = {"beneficiary": {"kind": "student", "id": CHILD}}
        if case == "it-names-a-rider-record-without-the-tie":
            rider.pop("student_profile_id")
            terms = {"beneficiary": {"kind": "rider", "id": "r-teen"}}
        elif case == "it-is-proposed-and-not-accepted":
            terms["version_status"] = "pending"
        elif case == "it-was-declined":
            terms["version_status"] = "declined"
        elif case == "the-agreement-was-ended":
            terms["agreement_status"] = "revoked"
        elif case == "its-term-is-over":
            terms["effective_through"] = "2026-06-30"
        elif case == "it-has-not-started":
            terms["effective_from"] = "2099-01-01"
        elif case == "it-names-another-child-of-the-family":
            terms = {"beneficiary": {"kind": "student", "id": "sp-sib"}}
        elif case == "it-is-another-trainers":
            terms["trainer"] = "tom"
        elif case == "someone-other-than-the-payer-accepted-it":
            terms["accepted_by"] = "trina"
        elif case == "the-accepted-terms-are-not-these-terms":
            terms["accepted_source_hash"] = "terms-0"
        await the_childs_agreement(db, api, monkeypatch, rider=rider)
        await db.student_profiles.insert_one({"id": "sp-sib", "barn_id": BARN, "minor_status": "minor_13_to_17"})
        await db.guardian_links.insert_one({"id": "gl-mom-sib", "barn_id": BARN, "student_profile_id": "sp-sib",
                                            "guardian_user_id": "mom", "status": "active", "version": 1,
                                            "authority_scopes": ["DOCUMENT_SIGNATURE"]})
        await an_agreement(db, **terms)
        if case == "the-payer-is-no-longer-the-childs-guardian":
            await db.guardian_links.update_one({"id": "gl-mom"}, {"$set": {"status": "revoked"}})
        elif case == "its-program-is-closed":
            await db.trainer_billing_programs.update_one({"id": "prog-1"}, {"$set": {"status": "archived"}})
        elif case == "it-is-another-barns":
            await db.trainer_billing_agreements.update_one({"id": "tba-1"}, {"$set": {"barn_id": "barn-2"}})
        elif case == "it-is-another-trainers-under-this-trainers-program":
            await db.trainer_billing_agreements.update_one({"id": "tba-1"}, {"$set": {"trainer_user_id": "tom"}})
        elif case == "its-program-is-another-trainers":
            await db.trainer_billing_programs.update_one({"id": "prog-1"}, {"$set": {"trainer_user_id": "tom"}})
        elif case == "its-beneficiary-id-is-not-an-id":             # a list that holds the rider's id: refused, no error
            await db.trainer_billing_agreements.update_one(
                {"id": "tba-1"}, {"$set": {"versions.0.beneficiary": {"kind": "rider", "id": ["r-teen"]}}})
        elif case == "its-beneficiary-is-not-a-record":             # a bare id where a record belongs: refused, no error
            # (the pending version pushed below names the child properly, so the read still returns the agreement)
            await db.trainer_billing_agreements.update_one({"id": "tba-1"}, {"$set": {"versions.0.beneficiary": CHILD}})
            await db.trainer_billing_agreements.update_one({"id": "tba-1"}, {"$push": {"versions": {
                "version": 2, "status": "pending", "effective_from": "2099-01-01", "beneficiary": {"kind": "student", "id": CHILD}}}})
        elif case == "one-of-its-versions-is-not-a-record":         # the version in force is real; a stray value sits beside it
            await db.trainer_billing_agreements.update_one({"id": "tba-1"}, {"$push": {"versions": "terms-1"}})
        elif case == "a-later-version-in-force-names-another-child":    # the older version named this child
            await db.trainer_billing_agreements.update_one({"id": "tba-1"}, {"$push": {"versions": {
                "version": 2, "status": "accepted", "effective_from": "2026-06-01", "effective_through": None,
                "beneficiary": {"kind": "student", "id": "sp-sib"}, "payer_user_id": "mom", "accepted_by": "mom",
                "source_hash": "terms-2", "accepted_source_hash": "terms-2"}}})
        assert await refused(db), case
        assert await reads(db) == []
    on_mongo(scenario)


# ---------- what the rule never reads ----------


@pytest.mark.parametrize("fact", ["a-package-purchase", "a-group-openings-eligible-list", "a-client-link-to-the-parent"])
def test_what_the_rule_never_reads_is_not_a_ground(on_mongo, ds, voids, monkeypatch, fact):
    # The lead's ruling of 27 Nov 2026: a package purchase and a group opening's eligible list do not count. Nor does a
    # client link to the child's parent, which does not say which child. The rule reads none of the three.
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch)
        if fact == "a-package-purchase":                            # the child holds lesson credits with trina
            await db.trainer_package_purchases.insert_one({
                "id": "tpp-1", "barn_id": BARN, "trainer_user_id": "trina", "rider_id": "r-teen",
                "purchased_by_user_id": "mom", "package_name": "Ten lessons", "status": "active",
                "lesson_credits_total": 10, "lesson_credits_remaining": 10})
        elif fact == "a-group-openings-eligible-list":              # the child may join trina's group; no place is held
            await db[lesson_openings.OPENINGS].insert_one({
                "id": "op-g", "barn_id": BARN, "trainer_user_id": "trina", "status": "active", "weekday": 2,
                "start": "16:00", "duration_min": 45, "valid_from": "2026-01-01", "valid_to": None,
                "audience": {"kind": "group"}, "group": True, "capacity": 4, "show_names": True,
                "eligible": [{"rider_id": "r-teen", "starts_on": None}]})
        else:
            await a_client_link(db, client="mom")
        assert await refused(db), fact
        assert await reads(db) == []
    on_mongo(scenario)


# ---------- whatever the ground ----------

@pytest.mark.parametrize("ground", ["a-lesson", "a-standing-place", "an-agreement"])
def test_a_trainer_who_has_left_the_barn_is_refused_whatever_is_on_record(on_mongo, ds, voids, monkeypatch, ground):
    # Offboarding touches neither lessons nor standing places, and an agreement stays active until it is ended, so
    # the rule asks whether the trainer is a current member of the barn at every read.
    from core import signed_copy_readers
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch)
        if ground == "a-lesson":
            await a_lesson(db)
        elif ground == "a-standing-place":
            await a_place(db)
        else:
            await an_agreement(db, beneficiary={"kind": "student", "id": CHILD})
        assert await opens(db)                                      # through the route, while trina is still here
        # Asked directly from here on, with trina as she was signed in: once her account has moved, the route would
        # not find the request at all, and it is the rule's own check that this test is about.
        request = await db[REQUESTS].find_one({"id": "req-1"}, {"_id": 0})
        trina = await db.users.find_one({"id": "trina"}, {"_id": 0})
        data, _ = await signed_copy_readers.open_part(db, request=request, user=trina, part="document")
        assert data == PDF
        await db.users.update_one({"id": "trina"}, {"$set": {"barn_id": "barn-2"}})      # gone; the record is left
        with pytest.raises(signed_copy_readers.NotFound):
            await signed_copy_readers.open_part(db, request=request, user=trina, part="document")
    on_mongo(scenario)


@pytest.mark.parametrize("case", ["the-profile-is-another-barns", "no-such-profile", "the-profile-has-ended"])
def test_an_id_with_no_profile_of_this_barn_behind_it_ties_nothing(on_mongo, ds, voids, monkeypatch, case):
    # The rider form stores whatever student_profile_id it is given. Inside this rule the id ties only while a student
    # profile with that id exists in the agreement's barn and has not ended (lead, 28 Nov 2026).
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch)
        await a_lesson(db)
        await a_place(db)
        assert await opens(db)
        if case == "the-profile-is-another-barns":
            await db.student_profiles.update_one({"id": CHILD}, {"$set": {"barn_id": "barn-2"}})
        elif case == "no-such-profile":
            await db.student_profiles.delete_one({"id": CHILD})
        else:
            await db.student_profiles.update_one({"id": CHILD}, {"$set": {"archived_at": "2026-11-01T00:00:00Z"}})
        assert await refused(db), case
    on_mongo(scenario)


@pytest.mark.parametrize("case", ["the-profile-is-another-barns", "no-such-profile", "the-profile-has-ended"])
def test_a_lessons_own_id_with_no_profile_of_this_barn_behind_it_ties_nothing(on_mongo, ds, voids, monkeypatch, case):
    # A lesson's own student_profile_id is sent by whoever books the lesson and is stored as given. Inside this rule it
    # ties exactly as a rider record's does: only while a student profile with that id exists in the barn of the lesson
    # and the agreement, and has not ended (lead, 28 Nov 2026).
    switched_on(monkeypatch)

    async def scenario(db, api):
        untied = {key: value for key, value in RIDER.items() if key != "student_profile_id"}
        await the_childs_agreement(db, api, monkeypatch, rider=untied)
        await a_lesson(db, student_profile_id=CHILD)
        assert await opens(db)
        if case == "the-profile-is-another-barns":
            await db.student_profiles.update_one({"id": CHILD}, {"$set": {"barn_id": "barn-2"}})
        elif case == "no-such-profile":
            await db.student_profiles.delete_one({"id": CHILD})
        else:
            await db.student_profiles.update_one({"id": CHILD}, {"$set": {"archived_at": "2026-11-01T00:00:00Z"}})
        assert await refused(db), case
    on_mongo(scenario)


@pytest.mark.parametrize("named", ["nothing", "a-value-that-is-not-an-id"])
def test_an_agreement_that_names_no_child_gives_no_trainer_a_ground(on_mongo, ds, voids, monkeypatch, named):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch)
        await a_lesson(db)
        value = None if named == "nothing" else {"id": CHILD}
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {"subject_student_profile_id": value}})
        assert await refused(db), named
    on_mongo(scenario)


def test_a_query_shaped_value_in_place_of_an_id_qualifies_nobody(on_mongo, ds, voids, monkeypatch):
    # The rule compares stored ids. A value shaped like a query ("any profile at all") is not an id: asked of the
    # database as one, the first two values below would match this child's profile and rider record. The rule
    # answers no for any value that is not a string.
    from core import child_rider_trainers
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch)
        await a_place(db)
        assert await child_rider_trainers.qualifies(db, barn_id=BARN, student_profile_id=CHILD, trainer_id="trina") is True
        for any_at_all in ({"$ne": None}, {"$exists": True}, ["sp-teen"], 7):
            assert await child_rider_trainers.qualifies(
                db, barn_id=BARN, student_profile_id=any_at_all, trainer_id="trina") is False, any_at_all
            assert await child_rider_trainers.qualifies(
                db, barn_id=BARN, student_profile_id=CHILD, trainer_id=any_at_all) is False, any_at_all
    on_mongo(scenario)


@pytest.mark.parametrize("shape", ["no-version-is-in-force", "a-stray-value-among-the-versions",
                                   "a-bare-id-where-the-beneficiarys-record-belongs"])
def test_an_agreement_with_no_readable_terms_in_force_gives_no_ground_and_raises_nothing(on_mongo, ds, voids, monkeypatch,
                                                                                         shape):
    # Asked directly, the agreement ground answers "no ground" for an agreement with no version in force, and for stored
    # data the billing routes never write. It does not raise: a trainer would meet that as an error page, and the open
    # would fail for a reason that is not the rule's. In the third shape a second, pending version names the child
    # properly: without it the read would not return the agreement at all, and the guard would not be reached.
    from core import child_rider_trainers
    switched_on(monkeypatch)
    real = {"version": 1, "status": "accepted", "effective_from": "2026-01-01", "effective_through": None,
            "beneficiary": {"kind": "student", "id": CHILD}, "payer_user_id": "mom", "accepted_by": "mom",
            "source_hash": "terms-1", "accepted_source_hash": "terms-1"}
    later = {"version": 2, "status": "pending", "effective_from": "2099-01-01",
             "beneficiary": {"kind": "student", "id": CHILD}}
    versions = {"no-version-is-in-force": [{**real, "effective_through": "2026-06-30"}],
                "a-stray-value-among-the-versions": [real, "terms-1"],
                "a-bare-id-where-the-beneficiarys-record-belongs": [{**real, "beneficiary": CHILD}, later]}[shape]

    async def answer(db):
        try:
            return await child_rider_trainers.agreement_in_force(
                db, barn_id=BARN, student_profile_id=CHILD, riders={"r-teen": dict(RIDER)}, trainer_id="trina")
        except AttributeError as raised:
            return raised

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch)
        await an_agreement(db, beneficiary={"kind": "student", "id": CHILD})
        assert await answer(db) is True                             # as the billing routes store it, it is a ground
        await db.trainer_billing_agreements.update_one({"id": "tba-1"}, {"$set": {"versions": versions}})
        assert await answer(db) is False, shape
    on_mongo(scenario)


def test_with_the_switch_off_a_ground_opens_nothing(on_mongo, ds, voids, monkeypatch):
    switched_on(monkeypatch)

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch)
        await a_lesson(db)
        assert await opens(db)
        monkeypatch.setenv("COMMS_FEATURES", "docusign_send,signature_webhook_gate")    # signed copies off
        assert await refused(db)
    on_mongo(scenario)


def test_a_childs_lease_is_opened_through_the_horse_only(on_mongo, ds, voids, monkeypatch):
    # The founder's answers are about a child's agreement that is not a lease. One that names a horse stays with
    # that horse's own trainer: a lesson with the child does not open it.
    switched_on(monkeypatch)
    a_roster(monkeypatch, {"h-9"})                                  # trina's roster does not hold the lease's horse

    async def scenario(db, api):
        await the_childs_agreement(db, api, monkeypatch)
        await a_lesson(db)
        assert await opens(db)                                      # no horse on it: the lesson is a ground
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {"horse_id": "h-1"}})
        assert await refused(db)
    on_mongo(scenario)


def test_an_adults_agreement_does_not_use_the_childs_grounds(on_mongo, ds, monkeypatch):
    # An adult rider's own trainer is the one with an active client link (F1c). A lesson on record is not a ground.
    from test_ff30_r006_f1c_readers import adult_kept
    switched_on(monkeypatch)
    a_roster(monkeypatch, set())

    async def scenario(db, api):
        await trainers(db)
        await adult_kept(db, api, monkeypatch)
        await db.student_profiles.insert_one({"id": "sp-owner", "barn_id": BARN, "minor_status": "adult"})
        await db[REQUESTS].update_one({"id": "req-1"}, {"$set": {"subject_student_profile_id": "sp-owner"}})
        await db.riders.insert_one({"id": "r-owner", "barn_id": BARN, "full_name": "Owner", "student_profile_id": "sp-owner"})
        await a_lesson(db, rider_id="r-owner")
        assert await refused(db)
    on_mongo(scenario)
