"""Which names on a deleted account's rider or guardian profile must stay (core/ai_minor_names.only_record_of_a_name;
founder, 16 Dec 2026): a name is cleared unless it is all that keeps a young rider's name out of what is sent to the AI
provider, and the hourly pass clears one that stayed once that is no longer so.

Every case is asked twice: which names are left on the profile, and whether the AI provider would be sent the same words
as before the deletion.
"""
import re

import pytest

from core import account_lifecycle as al
from core import retention
from core.ai_minor_names import THE_RIDER, barn_minor_names, redactor
from test_account_deletion_role_profiles import GUARDIANS, LEE, RIDERS, STEP, _profile, _rows, _told
from test_care_editor_recovery import run_db
from test_legal_hold_blocks_deletion import SUPPORT

ADULT, CHILD = "1990-01-01", "2016-04-01"
BARNS = ("b_far", "b_near")
SAID = ("Pip, Pippa Grant, Flip, Zoe and Charlie rode. Grant left. The user deleted the entry. 花子 waited. 花ちゃんと翔くんが来た。"
        "王先生も来た。花さんも来た。佐藤 翔が来た。김 수가 왔다. रीता आई।")


def _rider(rid="r-1", sid="s-1", barn="b_far", **over):
    return {"id": rid, "barn_id": barn, "full_name": "P. Grant", "student_profile_id": sid, **over}


def _student(sid="s-1", barn="b_far", **over):
    return {"id": sid, "barn_id": barn, "linked_user_id": "u-1", "display_name": "P. Grant", **over}


def _link(sid="s-1", barn="b_far", **over):
    return {"id": f"gl-{sid}-{barn}", "guardian_user_id": "u-1", "student_profile_id": sid, "barn_id": barn,
            "status": "active", **over}


async def _sent(db):
    """What each barn's AI drafts would be sent of one note. A name withheld part by part counts as withheld once."""
    async def of(barn):
        return redactor(await barn_minor_names(db, {"id": "m-1", "role": "barn_manager", "barn_id": barn}))(SAID)
    return {barn: re.sub(f"{THE_RIDER}(?: {THE_RIDER})+", THE_RIDER, await of(barn)) for barn in BARNS}


async def _seed(db, user, **rows):
    await db.users.insert_one(dict(user))
    for name, some in rows.items():
        if some:
            await db[name].insert_many([dict(row) for row in some])


async def _delete_and_compare(db, user):
    before = await _sent(db)
    await al.anonymize_and_deactivate_user(db, user, performed_by=user)
    assert await _sent(db) == before
    assert not (await db.users.find_one({"id": user["id"]})).get("deletion_cleanup_incomplete")


# ---- a rider's own names ---------------------------------------------------------------------------------------------

BOTH = {"full_name", "preferred_name"}
RIDER_CASES = {
    # case: (the barn's rows, what stays of "Pippa Grant" and "Pip")
    "the barn's records have neither": ({"riders": [_rider()], "student_profiles": [_student()]}, BOTH),
    "the rider record has the full name": (
        {"riders": [_rider(full_name="Grant, PIPPA")], "student_profiles": [_student()]}, {"preferred_name"}),
    "the rider record has the preferred name": (
        {"riders": [_rider(preferred_name="Pip")], "student_profiles": [_student()]}, {"full_name"}),
    "the student profile has the preferred name": (
        {"riders": [_rider()], "student_profiles": [_student(display_name="Pip (age 9)")]}, {"full_name"}),
    "the two records have a part each": (
        {"riders": [_rider()], "student_profiles": [_student(first_name="Pippa", nickname="Pip")]}, set()),
    "known to be an adult": (
        {"riders": [_rider(birthdate=ADULT)], "student_profiles": [_student(birthdate=ADULT)]}, set()),
    "an adult on the rider record only": (
        {"riders": [_rider(birthdate=ADULT)], "student_profiles": [_student()]}, BOTH),
    "a child on the rider record only": (
        {"riders": [_rider(birthdate=CHILD)], "student_profiles": [_student(birthdate=ADULT)]}, BOTH),
    "the usual records, with the full name on both": (
        {"riders": [_rider(full_name="Pippa Grant")], "student_profiles": [_student(display_name="Pippa Grant")]},
        {"preferred_name"}),
    "a student profile no rider record names": (   # the barn can link it again
        {"riders": [_rider(sid="s-other")], "student_profiles": [_student()]}, BOTH),
    "a student profile no rider record names, with the full name": (
        {"riders": [], "student_profiles": [_student(display_name="Pippa Grant")]}, {"preferred_name"}),
    "a student profile no rider record names, grown up": (
        {"riders": [], "student_profiles": [_student(birthdate=ADULT)]}, set()),
    "only a student profile no rider record names has the names": (   # nothing withholds them until it is linked
        {"riders": [_rider()],
         "student_profiles": [_student(), _student("s-2", display_name="Pip Pippa Grant")]}, BOTH),
    "no barn has the rider": ({"riders": [_rider()], "student_profiles": [_student(linked_user_id="u-9")]}, set()),
    "linked by an older field": (
        {"riders": [_rider()], "student_profiles": [_student(linked_user_id=None, rider_user_id="u-1")]}, BOTH),
    "another young rider in the barn has the name": (
        {"riders": [_rider(), _rider("r-2", "s-2", full_name="Pip Grant")],
         "student_profiles": [_student(), _student("s-2", linked_user_id="u-9")]}, BOTH),
    "one of two barns has the names": (
        {"riders": [_rider(full_name="Pippa Grant", preferred_name="Pip"), _rider("r-2", "s-2", "b_near")],
         "student_profiles": [_student(), _student("s-2", "b_near")]}, BOTH),
    "both of two barns have the names": (
        {"riders": [_rider(full_name="Pippa Grant", preferred_name="Pip"),
                    _rider("r-2", "s-2", "b_near", full_name="Pip Pippa Grant")],
         "student_profiles": [_student(), _student("s-2", "b_near")]}, set()),
}


@pytest.mark.parametrize("case", sorted(RIDER_CASES))
def test_a_riders_names_stay_only_while_the_barns_own_records_would_not_withhold_them(case):
    rows, stays = RIDER_CASES[case]

    async def check(db):
        user = {**LEE, "role": "rider", "full_name": "Pippa Grant"}
        mine = _profile(RIDERS, user)
        await _seed(db, user, **rows, **{RIDERS: [mine]})
        await _delete_and_compare(db, user)
        gone = dict.fromkeys(("email", "emergency_contact_name", "emergency_contact_phone", *(BOTH - stays)))
        assert await _rows(db, RIDERS) == [{**mine, **gone}]
    run_db(check)


def test_the_accounts_own_link_to_a_student_profile_counts():
    async def check(db):
        user = {**LEE, "role": "rider", "full_name": "Pippa Grant", "student_profile_id": "s-1"}
        await _seed(db, user, riders=[_rider()], student_profiles=[_student(linked_user_id=None)],
                    rider_profiles=[_profile(RIDERS, user)])
        await _delete_and_compare(db, user)
        left, = await _rows(db, RIDERS)
        assert (left["full_name"], left["preferred_name"]) == ("Pippa Grant", "Pip")
    run_db(check)


@pytest.mark.parametrize("typed, stays", [
    ("the kid", False),       # no name in it
    ("Charlie", True),        # a horse's name too, but the horse can leave
    ("花子", True),
    ("P", False),             # an initial is never withheld
], ids=["no name", "a horse's name too", "a script without spaces", "an initial"])
def test_what_counts_as_a_name(typed, stays):
    async def check(db):
        user = {**LEE, "role": "rider", "full_name": "Grant"}
        await _seed(db, user, riders=[_rider()], student_profiles=[_student()],
                    rider_profiles=[_profile(RIDERS, user, preferred_name=typed)],
                    horses=[{"id": "h-1", "barn_id": "b_far", "name": "Charlie"}])
        await _delete_and_compare(db, user)
        left, = await _rows(db, RIDERS)
        assert left["preferred_name"] == (typed if stays else None)
        assert left["full_name"] is None   # the barn's "P. Grant" has it
        await db.horses.delete_many({})
        assert ("Charlie" in (await _sent(db))["b_far"]) is (typed != "Charlie")
    run_db(check)


@pytest.mark.parametrize("held, typed, said, stays", [
    ("山田 花子", "花子", "花ちゃん", True),
    ("山田花子", "花子", "花ちゃん", True),
    ("佐々木翔", "翔", "翔くん", True),
    ("Wang Ming 王明", "王明", "王先生", True),
    ("山田花", "花", "花ちゃん", False),
    ("山田花子", "山田花子", "花子", False),
], ids=["given name of two characters", "the same, held without a space", "given name of one character",
        "held in two scripts", "a short name held whole", "the same name"])
def test_a_short_name_stays_if_the_barns_record_would_not_withhold_it_before_an_honorific(held, typed, said, stays):
    """花子 also withholds 花ちゃん, which the barn's longer 山田花子 does not."""
    async def check(db):
        user = {**LEE, "role": "rider", "full_name": "Grant"}
        await _seed(db, user, riders=[_rider(full_name=held)], student_profiles=[_student()],
                    rider_profiles=[_profile(RIDERS, user, preferred_name=typed)])
        await _delete_and_compare(db, user)
        left, = await _rows(db, RIDERS)
        assert left["preferred_name"] == (typed if stays else None)
        assert said in SAID and said not in (await _sent(db))["b_far"]
    run_db(check)


@pytest.mark.parametrize("held, shown, horse, typed, said", [
    ("佐藤翔", "P. Grant", None, "佐藤 翔", "佐藤 翔が来た"),
    ("Kim Su 김 수", "P. Grant", None, "김 수", "김 수가 왔다"),
    ("山田花子", "花ちゃん", None, "花子", "花さん"),
    ("रीत", "P. Grant", None, "रीता", "रीता"),
    ("Charlie Wang 王明", "P. Grant", "Charlie", "Charlie 王明", "王先生"),
], ids=["without the space", "in two scripts", "with one honorific", "without its last vowel", "beside a horse's name"])
def test_a_name_the_barn_writes_another_way_stays_if_that_withholds_less(held, shown, horse, typed, said):
    async def check(db):
        user = {**LEE, "role": "rider", "full_name": "Grant"}
        await _seed(db, user, riders=[_rider(full_name=held)], student_profiles=[_student(display_name=shown)],
                    rider_profiles=[_profile(RIDERS, user, preferred_name=typed)],
                    horses=[{"id": "h-1", "barn_id": "b_far", "name": horse}] if horse else [])
        await _delete_and_compare(db, user)
        left, = await _rows(db, RIDERS)
        assert left["preferred_name"] == typed
        assert said in SAID and said not in (await _sent(db))["b_far"]
    run_db(check)


# ---- a child's name a guardian typed ---------------------------------------------------------------------------------

MOTHER = {**LEE, "role": "parent"}
GUARDIAN_CASES = {
    # case: (the barn's rows, whether "Flip" stays)
    "the barn's records don't have it": (
        {"riders": [_rider()], "student_profiles": [_student()], "guardian_links": [_link()]}, True),
    "a link that had already ended": (
        {"riders": [_rider()], "student_profiles": [_student()], "guardian_links": [_link(status="revoked")]}, True),
    "the rider record has it": (
        {"riders": [_rider(full_name="Flip Grant")], "student_profiles": [_student()],
         "guardian_links": [_link()]}, False),
    "the record of one of two linked children has it": (
        {"riders": [_rider(), _rider("r-2", "s-2", full_name="Flip Grant")],
         "student_profiles": [_student(), _student("s-2")], "guardian_links": [_link(), _link("s-2")]}, False),
    "only a child no rider record names has it": (   # nothing withholds that child's names until the barn links it
        {"riders": [_rider(full_name="Bea Grant")],
         "student_profiles": [_student(display_name="Bea Grant"), _student("s-2", display_name="Flip Grant")],
         "guardian_links": [_link(), _link("s-2")]}, True),
    "the rider record has it, and no rider record names another child": (
        {"riders": [_rider(full_name="Flip Grant")],
         "student_profiles": [_student(), _student("s-2", display_name="Bea Grant")],
         "guardian_links": [_link(), _link("s-2")]}, False),
    "no rider record names either child, and one has it": (   # the barn may link the other one
        {"riders": [],
         "student_profiles": [_student(display_name="Flip Grant"), _student("s-2", display_name="Bea Grant")],
         "guardian_links": [_link(), _link("s-2")]}, True),
    "a child of somebody else has it": (
        {"riders": [_rider(), _rider("r-2", "s-2", full_name="Flip Moss")],
         "student_profiles": [_student(), _student("s-2")], "guardian_links": [_link()]}, True),
    "no record has it, and only one of two linked children might be a minor": (
        {"riders": [_rider(birthdate=ADULT), _rider("r-2", "s-2", full_name="Bea Grant")],
         "student_profiles": [_student(birthdate=ADULT), _student("s-2")],
         "guardian_links": [_link(), _link("s-2")]}, True),
    "the record of a grown-up child has it, and another child might be a minor": (   # it may mean either of them
        {"riders": [_rider(full_name="Flip Grant", birthdate=ADULT), _rider("r-2", "s-2", full_name="Bea Grant")],
         "student_profiles": [_student(birthdate=ADULT), _student("s-2")],
         "guardian_links": [_link(), _link("s-2")]}, True),
    "the child is grown up": (
        {"riders": [_rider(birthdate=ADULT)], "student_profiles": [_student(birthdate=ADULT)],
         "guardian_links": [_link()]}, False),
    "a link in a barn that does not have the child": (
        {"riders": [_rider()], "student_profiles": [_student()], "guardian_links": [_link(barn="b_near")]}, False),
    "no link at all": ({"riders": [_rider()], "student_profiles": [_student()]}, False),
}


@pytest.mark.parametrize("case", sorted(GUARDIAN_CASES))
def test_a_childs_name_stays_only_while_the_barns_own_records_would_not_withhold_it(case):
    rows, stays = GUARDIAN_CASES[case]

    async def check(db):
        rows_ = {**rows, "student_profiles": [{**s, "linked_user_id": None} for s in rows["student_profiles"]]}
        mine = _profile(GUARDIANS, MOTHER)
        await _seed(db, MOTHER, **rows_, **{GUARDIANS: [mine]})
        await _delete_and_compare(db, MOTHER)
        left, = await _rows(db, GUARDIANS)
        assert left["minor_display_name"] == ("Flip" if stays else None)
        assert [left[f] for f in ("minor_birthdate", "minor_age_range", "medical_allergy_notes")] == [None] * 3
        assert left["goals"] == mine["goals"]
    run_db(check)


# ---- the hourly pass, failures and races -----------------------------------------------------------------------------

async def _pass(db, **kw):
    return _told(await al.finish_removals_of_deleted_accounts(db, **kw))


async def _kept(db):
    """A young rider whose account was deleted, with both names still needed."""
    user = {**LEE, "role": "rider", "full_name": "Pippa Grant"}
    mine = _profile(RIDERS, user)
    await _seed(db, user, riders=[_rider()], student_profiles=[_student()], rider_profiles=[mine])
    await al.anonymize_and_deactivate_user(db, user, performed_by=user)
    return {**mine, "email": None, "emergency_contact_name": None, "emergency_contact_phone": None}


async def _link_another_record(db, full_name, sid="s-1"):
    """The barn unlinks the rider record it had and links one with ``full_name`` in its place."""
    await db.riders.update_many({"student_profile_id": sid}, {"$set": {"student_profile_id": None}})
    await db.riders.insert_one(_rider(f"r-{full_name}", sid, full_name=full_name))


async def _grown_up(db):
    for name in ("riders", "student_profiles"):
        await db[name].update_many({}, {"$set": {"birthdate": ADULT}})


def test_a_name_outlives_a_link_the_barn_takes_away_and_puts_back():
    async def check(db):
        kept = await _kept(db)
        before = await _sent(db)
        assert "Pip" not in before["b_far"]
        await db.riders.update_one({"id": "r-1"}, {"$set": {"student_profile_id": None}})
        assert "Pip" in (await _sent(db))["b_far"]    # no rider record names the profile now
        assert await _pass(db) == (0, 0, 0)
        assert await _rows(db, RIDERS) == [kept]
        await db.riders.update_one({"id": "r-1"}, {"$set": {"student_profile_id": "s-1"}})
        assert await _sent(db) == before
    run_db(check)


def test_the_hourly_pass_clears_each_name_once_it_is_no_longer_needed():
    async def check(db):
        kept = await _kept(db)
        assert await _pass(db) == (0, 0, 0)           # a name that must stay is not waiting to be cleared
        assert await _rows(db, RIDERS) == [kept]
        await _link_another_record(db, "Pip Grant")
        assert await _pass(db, apply=False) == (1, 0, 0)
        assert await _rows(db, RIDERS) == [kept]      # a dry run changes nothing
        before = await _sent(db)
        assert await _pass(db) == (1, 1, 0)
        assert await _sent(db) == before
        assert await _rows(db, RIDERS) == [{**kept, "preferred_name": None}]
        await _grown_up(db)
        assert await _pass(db) == (1, 1, 0)
        assert await _rows(db, RIDERS) == [{**kept, "preferred_name": None, "full_name": None}]
        assert await _pass(db) == (0, 0, 0)
    run_db(check)


@pytest.mark.parametrize("change", ["the younger one is an adult on every record", "the younger one's records have it"])
def test_a_childs_name_kept_for_one_of_two_children_goes_once_that_child_no_longer_needs_it(change):
    async def check(db):
        await _seed(db, MOTHER, riders=[_rider(birthdate=ADULT), _rider("r-2", "s-2", full_name="Bea Grant")],
                    student_profiles=[_student(linked_user_id=None, birthdate=ADULT),
                                      _student("s-2", linked_user_id=None)],
                    guardian_links=[_link(), _link("s-2")], **{GUARDIANS: [_profile(GUARDIANS, MOTHER)]})
        await _delete_and_compare(db, MOTHER)
        kept, = await _rows(db, GUARDIANS)
        assert kept["minor_display_name"] == "Flip"
        assert await _pass(db) == (0, 0, 0)
        assert await _rows(db, GUARDIANS) == [kept]
        if change == "the younger one is an adult on every record":
            await _grown_up(db)
        else:
            await _link_another_record(db, "Flip Moss", "s-2")
        before = await _sent(db)
        assert await _pass(db) == (1, 1, 0)
        assert await _sent(db) == before
        assert await _rows(db, GUARDIANS) == [{**kept, "minor_display_name": None}]
        assert await _pass(db) == (0, 0, 0)
    run_db(check)


def test_a_name_that_is_no_longer_needed_waits_for_a_legal_hold():
    async def check(db):
        kept = await _kept(db)
        await _grown_up(db)
        hold = await retention.place_legal_hold(
            db, reference="Notice synthetic", reason="Synthetic reason",
            scope={"record_id": kept["id"], "collection": RIDERS}, placed_by=SUPPORT)
        await db.users.update_one({"id": "u-1"}, {"$set": {"deletion_cleanup_incomplete": [STEP]}})
        assert await _pass(db) == (1, 0, 0)
        assert await _rows(db, RIDERS) == [kept]
        assert (await db.users.find_one({"id": "u-1"}))["deletion_cleanup_incomplete"] == [STEP]   # still to finish
        await retention.lift_legal_hold(db, hold["id"], lifted_by=SUPPORT)
        assert await _pass(db) == (1, 1, 0)
        assert await _rows(db, RIDERS) == [{**kept, "full_name": None, "preferred_name": None}]
        assert (await db.users.find_one({"id": "u-1"}))["deletion_cleanup_incomplete"] == []
    run_db(check)


class _Wrapped:
    """The real database, with ``method`` of one collection replaced by ``run(real_method, *args)``."""

    def __init__(self, real, collection, method, run):
        self._real, self._collection, self._method, self._run = real, collection, method, run

    def __getitem__(self, name):
        real = self._real[name]
        if name != self._collection:
            return real
        outer = self

        class _One:
            def __getattr__(_, attr):
                found = getattr(real, attr)
                return found if attr != outer._method else lambda *a, **kw: outer._run(found, *a, **kw)
        return _One()

    def __getattr__(self, name):
        return self[name]


def test_if_the_barns_records_cannot_be_read_everything_but_the_names_still_goes():
    """The names wait, recorded for the hourly pass, and nothing is guessed."""
    def unreadable(_find, *args, **kwargs):
        raise RuntimeError("synthetic database failure")

    async def check(db):
        user = {**LEE, "role": "rider", "full_name": "Pippa Grant"}
        mine = _profile(RIDERS, user)
        await _seed(db, user, riders=[_rider(full_name="Pip Pippa Grant")], student_profiles=[_student()],
                    rider_profiles=[mine])
        await al.anonymize_and_deactivate_user(
            _Wrapped(db, "student_profiles", "find", unreadable), user, performed_by=user)
        left = await db.users.find_one({"id": "u-1"})
        assert left["account_status"] == "deleted" and STEP in left["deletion_cleanup_incomplete"]
        waiting = {**mine, "email": None, "emergency_contact_name": None, "emergency_contact_phone": None}
        assert await _rows(db, RIDERS) == [waiting]
        assert await _pass(_Wrapped(db, "student_profiles", "find", unreadable)) == (0, 0, 1)
        assert await _rows(db, RIDERS) == [waiting]
        assert await _pass(db) == (1, 1, 0)
        assert await _rows(db, RIDERS) == [{**waiting, "full_name": None, "preferred_name": None}]
        assert STEP not in (await db.users.find_one({"id": "u-1"}))["deletion_cleanup_incomplete"]
    run_db(check)


def test_a_name_saved_after_the_old_one_was_judged_is_judged_itself():
    async def check(db):
        kept = await _kept(db)
        await _link_another_record(db, "Pip Grant")

        async def a_save_lands_first(update_one, query, change, *args, **kwargs):
            if "preferred_name" in change["$set"]:
                await update_one({"id": kept["id"]}, {"$set": {"preferred_name": "Zoe"}})
            return await update_one(query, change, *args, **kwargs)
        assert await _pass(_Wrapped(db, RIDERS, "update_one", a_save_lands_first)) == (1, 0, 0)
        assert await _rows(db, RIDERS) == [{**kept, "preferred_name": "Zoe"}]
        assert "Zoe" not in (await _sent(db))["b_far"]
        await _link_another_record(db, "Zoe Grant")
        assert await _pass(db) == (1, 1, 0)
        assert await _rows(db, RIDERS) == [{**kept, "preferred_name": None}]
    run_db(check)
