"""A rider row and the student profile beside it can disagree on a rider's age: ``PUT /riders/{rider_id}/age``
(routes/care.py) writes ``age``, ``birthdate`` and ``minor_status`` on the riders row only. The message rules read the
stricter of the two: a row the barn records as a minor is a minor even while the profile still says adult, and the
profile's id is kept, so its guardians are the ones read. Beside a profile, the row counts for its recorded status and
date of birth only: a bare typed ``age`` with no status predates those writes. A row with no readable age says
nothing, and the profile decides.
"""
from __future__ import annotations

import asyncio
import itertools
import os
import sys
from datetime import date
from pathlib import Path

import pytest

os.environ.setdefault("MONGO_URL", "mongodb" + "://127.0.0.1:27017/?serverSelectionTimeoutMS=3000")
os.environ.setdefault("DB_NAME", "test_database")
BACKEND = Path(__file__).resolve().parents[1]
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from core import leasee_grants  # noqa: E402
from core.minor_safety import minor_status_for_student  # noqa: E402
from test_minor_messaging_rules import _db, mc  # noqa: E402

# Born on 1 January, each is that age all this year and stays inside its band for two more years.
_TEEN_BIRTHDATE = date(date.today().year - 15, 1, 1).isoformat()    # 15
_CHILD_BIRTHDATE = date(date.today().year - 10, 1, 1).isoformat()   # 10
_ADULT_BIRTHDATE = date(date.today().year - 30, 1, 1).isoformat()


def _world(row: dict, profile: dict | None):
    """One rider account, its barn row (linking ``sp-row``), and that profile with one guardian who may be copied."""
    db = _db()
    db.riders.rows.append({"id": "row-1", "barn_id": "barn-1", "user_id": "rider-row", "student_profile_id": "sp-row",
                           **row})
    if profile is not None:
        db.student_profiles.rows.append({"id": "sp-row", "barn_id": "barn-1", **profile})
    db.guardian_links.rows.append({"id": "gl-row", "barn_id": "barn-1", "student_profile_id": "sp-row",
                                   "guardian_user_id": "guardian-row", "status": "active",
                                   "authority_scopes": ["COMMUNICATION"], "version": 1})
    return db


def _status(db) -> str:
    rider = db.riders.rows[-1]
    student = asyncio.run(mc._student_from_rider_row(db, barn_id="barn-1", rider=dict(rider)))
    return minor_status_for_student(student)


def _resolved(db) -> dict:
    return {r["user_id"]: r for r in asyncio.run(mc.resolve_minor_recipients(db, barn_id="barn-1",
                                                                              user_ids=["rider-row"]))}


def test_a_row_the_barn_records_as_13_to_17_is_a_minor_though_its_profile_still_says_adult():
    db = _world({"age": 15, "minor_status": "minor_13_to_17"}, {"minor_status": "adult"})
    assert _status(db) == "minor_13_to_17"
    resolved = _resolved(db)
    assert resolved.get("rider-row", {}).get("rule") == "guardian_copy"
    assert resolved["rider-row"]["guardian_user_ids"] == ["guardian-row"]
    assert resolved["rider-row"]["student_profile_id"] == "sp-row"   # the guardian's link is to the profile


def test_a_row_recorded_under_13_wins_over_a_profile_that_says_13_to_17():
    db = _world({"birthdate": _CHILD_BIRTHDATE, "minor_status": "under_13"}, {"birthdate": _TEEN_BIRTHDATE})
    assert _status(db) == "under_13"
    assert _resolved(db).get("rider-row", {}).get("rule") == "guardian_only"


def test_the_profiles_date_basis_does_not_relax_the_rows_under_13():
    """A profile written as under 13 from its date reads 13 to 17 once the date says so (core/minor_safety). That
    basis describes the profile's own status, so it must not relax an under 13 the row records."""
    profile = {"birthdate": _TEEN_BIRTHDATE, "minor_status": "under_13", "minor_status_basis": "birthdate"}
    db = _world({"age": 10, "minor_status": "under_13"}, profile)
    assert _status(db) == "under_13"


def test_a_row_that_says_adult_never_loosens_a_profile_that_says_minor():
    db = _world({"birthdate": _ADULT_BIRTHDATE, "minor_status": "adult"}, {"birthdate": _TEEN_BIRTHDATE})
    assert _status(db) == "minor_13_to_17"
    assert _resolved(db)["rider-row"]["rule"] == "guardian_copy"


def test_a_row_with_no_age_leaves_the_profile_to_decide():
    """Unknown is protective, but a row that holds no age says nothing about the rider: it never turns a profile's
    adult into unknown."""
    db = _world({}, {"minor_status": "adult"})
    assert _status(db) == "adult"
    assert "rider-row" not in _resolved(db)


def test_a_row_whose_profile_cannot_be_read_still_stands_in_as_unknown_whatever_the_row_says():
    """core/missing_ages relies on this: with no profile in the row's barn the stand-in is unknown age."""
    db = _world({"birthdate": _ADULT_BIRTHDATE, "minor_status": "adult"}, None)
    assert _status(db) == "unknown"


def _login_world(row: dict, profile: dict, account_age: dict | None = None):
    """The same, but the rider's login links the profile (users.student_profile_id), and the profile names the login:
    the order most accounts are read in (core/minor_communication._student_for_user)."""
    db = _world(row, {**profile, "user_id": "rider-row"})
    db.users.rows.append({"id": "rider-row", "role": "horse_owner", "barn_id": "barn-1", "full_name": "Rider Row",
                          "account_status": "active", "student_profile_id": "sp-row", **(account_age or {})})
    return db


def test_a_login_that_links_an_adult_profile_is_a_minor_once_the_barn_records_one_on_its_row():
    db = _login_world({"birthdate": _TEEN_BIRTHDATE, "minor_status": "minor_13_to_17"}, {"minor_status": "adult"})
    resolved = _resolved(db)
    assert resolved.get("rider-row", {}).get("rule") == "guardian_copy"
    assert resolved["rider-row"]["student_profile_id"] == "sp-row"
    assert resolved["rider-row"]["guardian_user_ids"] == ["guardian-row"]


def test_an_account_that_records_its_own_adult_age_is_still_a_minor_the_barn_records_on_its_row():
    db = _login_world({"age": 10, "minor_status": "under_13"}, {"minor_status": "adult"}, {"minor_status": "adult"})
    assert _resolved(db).get("rider-row", {}).get("rule") == "guardian_only"


def test_a_login_row_with_no_age_leaves_the_linked_adult_profile_an_adult():
    db = _login_world({}, {"minor_status": "adult"})
    assert "rider-row" not in _resolved(db)


def test_a_login_row_that_says_adult_never_loosens_a_linked_profile_that_says_minor():
    db = _login_world({"birthdate": _ADULT_BIRTHDATE, "minor_status": "adult"}, {"birthdate": _TEEN_BIRTHDATE})
    assert _resolved(db)["rider-row"]["rule"] == "guardian_copy"


def test_a_login_row_that_records_13_to_17_never_loosens_a_linked_profile_under_13():
    db = _login_world({"birthdate": _TEEN_BIRTHDATE, "minor_status": "minor_13_to_17"},
                      {"birthdate": _CHILD_BIRTHDATE, "minor_status": "under_13"})
    assert _resolved(db)["rider-row"]["rule"] == "guardian_only"


def test_a_bare_rider_row_with_no_age_and_no_profile_never_makes_a_linked_adult_unknown():
    """Such a row stands in as unknown age, which is protective on its own, but it records nothing about this person's
    age: only a row that records a minor stands for them over the profile their login links."""
    db = _login_world({}, {"minor_status": "adult"})
    db.riders.rows[-1].pop("student_profile_id")
    assert "rider-row" not in _resolved(db)


def test_a_bare_typed_age_on_a_row_does_not_refuse_the_adult_its_profile_records():
    """A row holding only an ``age`` (no status: written before PUT /riders/{id}/age and POST /riders stored one)
    is not weighed against the profile it links (#1194: a stale age beside a recorded one mustn't refuse an adult)."""
    db = _world({"age": 16}, {"birthdate": _ADULT_BIRTHDATE, "minor_status": "adult"})
    assert _status(db) == "adult"
    assert "rider-row" not in _resolved(db)


def test_a_date_of_birth_on_a_row_counts_beside_its_profile_without_a_status():
    db = _world({"birthdate": _TEEN_BIRTHDATE}, {"minor_status": "adult"})
    assert _status(db) == "minor_13_to_17"


def _unlinked_row_world(row: dict, profile: dict):
    """The rider's login links the profile, the profile names the login, and the barn's rider row names the login
    but links no profile."""
    db = _login_world(row, profile)
    db.riders.rows[-1].pop("student_profile_id")
    return db


def test_a_row_linking_no_profile_that_records_a_minor_keeps_the_profiles_id_and_guardians():
    db = _unlinked_row_world({"birthdate": _TEEN_BIRTHDATE, "minor_status": "minor_13_to_17"}, {"minor_status": "adult"})
    resolved = _resolved(db)
    assert resolved.get("rider-row", {}).get("rule") == "guardian_copy"
    assert resolved["rider-row"]["student_profile_id"] == "sp-row"
    assert resolved["rider-row"]["guardian_user_ids"] == ["guardian-row"]


def test_a_bare_typed_age_on_a_row_linking_no_profile_does_not_refuse_the_adult_the_profile_records():
    db = _unlinked_row_world({"age": 16}, {"birthdate": _ADULT_BIRTHDATE, "minor_status": "adult"})
    assert "rider-row" not in _resolved(db)


def test_the_messaging_gate_keeps_the_stricter_read_of_a_profile_its_rider_row_names():
    """The gate reads the profile naming a participant, then the rider row naming them, which links that profile: the
    same student twice. The row records 13 to 17, so the gate holds a minor and asks for the guardian."""
    db = _login_world({"birthdate": _TEEN_BIRTHDATE, "minor_status": "minor_13_to_17"}, {"minor_status": "adult"})
    gate = asyncio.run(mc.message_guardian_minor_safeguarding_gate(
        db=db, actor_user={"id": "staff-1", "barn_id": "barn-1"}, message={"to_user_id": "rider-row", "body": "hi"}))
    assert gate["minor_involved"] is True
    assert gate["student_profile_ids"] == ["sp-row"]
    assert gate["decision"] == "require_guardian"   # the guardian is not in the conversation


# ---- every rider row linked to the login, in every barn (G-011 round 2 rulings 1-4) ----

def test_a_row_linked_to_the_logins_profile_only_is_read_for_the_login():
    """POST /riders links a row to a student profile only (routes/care.py: ``student_profile_id``, never a user id), so
    that is how most rows reach a login: through the profile the login links. The barn then records 15 on that row."""
    db = _login_world({"birthdate": _TEEN_BIRTHDATE, "minor_status": "minor_13_to_17"}, {"minor_status": "adult"})
    db.riders.rows[-1].pop("user_id")
    resolved = _resolved(db)
    assert resolved.get("rider-row", {}).get("rule") == "guardian_copy"
    assert resolved["rider-row"]["guardian_user_ids"] == ["guardian-row"]


def _other_barn(db, row: dict, profile: dict | None = None):
    """The same child in a second barn: that barn's profile names the login (linked_user_id, as issue-login writes),
    and that barn's rider row links that profile only, as POST /riders makes it."""
    db.student_profiles.rows.append({"id": "sp-there", "barn_id": "barn-2", "linked_user_id": "rider-row",
                                     **(profile or {"minor_status": "adult"})})
    db.riders.rows.append({"id": "row-there", "barn_id": "barn-2", "student_profile_id": "sp-there", **row})
    return db


def test_a_minor_age_recorded_on_a_row_in_another_barn_makes_the_login_a_minor_here():
    """An age is a fact about the person, not the barn: the row here records nothing, the profiles say adult, and the
    other barn's row records 15. Read for this barn, the login is a minor."""
    db = _other_barn(_login_world({}, {"minor_status": "adult"}),
                     {"birthdate": _TEEN_BIRTHDATE, "minor_status": "minor_13_to_17"})
    assert _resolved(db).get("rider-row", {}).get("rule") == "guardian_copy"


def test_the_strictest_age_recorded_on_any_row_wins():
    db = _other_barn(_login_world({"birthdate": _TEEN_BIRTHDATE, "minor_status": "minor_13_to_17"}, {"minor_status": "adult"}),
                     {"birthdate": _CHILD_BIRTHDATE, "minor_status": "under_13"})
    assert _resolved(db).get("rider-row", {}).get("rule") == "guardian_only"


def test_a_row_with_no_age_in_another_barn_never_makes_a_known_adult_unknown():
    db = _other_barn(_login_world({"birthdate": _ADULT_BIRTHDATE, "minor_status": "adult"}, {"minor_status": "adult"}),
                     {}, {})
    assert "rider-row" not in _resolved(db)


@pytest.mark.parametrize("linked_names_the_login", [True, False])
def test_another_profile_naming_the_login_never_stands_over_the_profile_it_links(linked_names_the_login):
    """The login links an adult profile and holds no age of its own. Another profile names the login and records 13
    to 17, and no row records anything. As on main, the message rules read the profile the login links: only an age a
    row records stands over it (test_ff28_r008_current_contact_replies.py reads the same shape)."""
    db = _login_world({}, {"minor_status": "adult"})
    if not linked_names_the_login:
        db.student_profiles.rows[-1].pop("user_id")
    db.student_profiles.rows.append({"id": "sp-other", "barn_id": "barn-1", "user_id": "rider-row",
                                     "minor_status": "minor_13_to_17"})
    db.guardian_links.rows.append({"id": "gl-other", "barn_id": "barn-1", "student_profile_id": "sp-other",
                                   "guardian_user_id": "guardian-other", "status": "active",
                                   "authority_scopes": ["COMMUNICATION"], "version": 1})
    assert "rider-row" not in _resolved(db)
    assert asyncio.run(mc._student_for_user(db, barn_id="barn-1", user_id="rider-row"))["id"] == "sp-row"


def test_the_strictest_profile_naming_the_login_is_its_barn_record_whichever_is_found_first():
    """Two barns' profiles name the login and no row records anything. The other barn's profile (linked_user_id, read
    first) says adult; this barn's says 13 to 17. The barn record of the person is the stricter one."""
    db = _other_barn(_login_world({}, {"minor_status": "minor_13_to_17"}), {}, {"minor_status": "adult"})
    db.riders.rows.clear()
    found = asyncio.run(mc._recorded_student_for_user(db, barn_id="barn-1", user_id="rider-row"))
    assert (found["id"], minor_status_for_student(found)) == ("sp-row", "minor_13_to_17")


@pytest.mark.parametrize("linked", [True, False])
def test_an_ended_row_says_nothing_over_a_live_profile(linked):
    """The lead's Training ruling (core/rider_access.is_live_record): an ended record says nothing about the person now.
    A minor recorded on an archived row doesn't stand over the live adult profile naming the login, for the message
    rules or for an owner's write (core/leasee_grants.known_minor, which reads a resolved minor's profile again)."""
    from core import leasee_grants
    row = {"birthdate": _TEEN_BIRTHDATE, "minor_status": "minor_13_to_17", "archived_at": "2026-11-01T00:00:00+00:00"}
    db = _login_world(row, {"minor_status": "adult"}) if linked else _unlinked_row_world(row, {"minor_status": "adult"})
    assert "rider-row" not in _resolved(db)
    assert asyncio.run(leasee_grants.known_minor(db, "rider-row", "barn-1")) is False


@pytest.mark.parametrize("birthdate,status,rule", [("03/14/2011", "minor_13_to_17", "guardian_copy"),
                                                   ("2099-01-01", "under_13", "guardian_only")])
def test_a_minor_status_on_a_row_stands_when_its_date_of_birth_cannot_be_read(birthdate, status, rule):
    """An older row can carry a recorded minor status beside a date no reader parses. The unreadable date never erases
    the minor (leasee_grants reads the status on its own too)."""
    db = _login_world({"birthdate": birthdate, "minor_status": status}, {"minor_status": "adult"})
    assert _resolved(db).get("rider-row", {}).get("rule") == rule


def test_a_row_linking_no_profile_never_loosens_the_under_13_profile_the_login_links():
    """No profile names the login; its row names it, links no profile and records 13 to 17; the login links an under-13
    profile. The row is weighed against that profile and is not stricter, so under 13 stands."""
    db = _world({"birthdate": _TEEN_BIRTHDATE, "minor_status": "minor_13_to_17"}, {"minor_status": "under_13"})
    db.riders.rows[-1].pop("student_profile_id")
    db.users.rows.append({"id": "rider-row", "role": "horse_owner", "barn_id": "barn-1", "full_name": "Rider Row",
                          "account_status": "active", "student_profile_id": "sp-row"})
    assert _resolved(db).get("rider-row", {}).get("rule") == "guardian_only"


_ROWS = {"no age": {}, "adult": {"birthdate": _ADULT_BIRTHDATE, "minor_status": "adult"},
         "13 to 17": {"birthdate": _TEEN_BIRTHDATE, "minor_status": "minor_13_to_17"},
         "under 13": {"birthdate": _CHILD_BIRTHDATE, "minor_status": "under_13"}}
_PROFILES = {"adult": {"minor_status": "adult"}, "13 to 17": {"minor_status": "minor_13_to_17"},
             "under 13": {"minor_status": "under_13"}}
_KNOWN = ("minor_13_to_17", "under_13")


@pytest.mark.parametrize("names_the_login", [True, False])
@pytest.mark.parametrize("row_age", list(_ROWS))
@pytest.mark.parametrize("profile_age", list(_PROFILES))
def test_every_reader_of_a_riders_age_gives_the_same_answer(profile_age, row_age, names_the_login):
    """G-011 ruling 2: one person, each row and profile age, and all four readers agree on whether they are a known
    minor: the rider row read on its own (_student_from_rider_row), the barn records for the login
    (_recorded_student_for_user), the login (_student_for_user, which the message rules and the emergency care clause
    read) and core/leasee_grants.known_minor (which the clause reads with HLC_KNOWN_MINORS_ONLY on). The row reaches the
    login either by naming it or through the profile only, as POST /riders links it. An explicit unknown age is left
    out on purpose: there the two rules differ by design (the message rules hold unknown guardian-only; an owner's write
    lets an account with no age act, leasee_grants.known_minor), and neither lets a known minor act for themselves."""
    from core import leasee_grants
    db = _login_world(dict(_ROWS[row_age]), dict(_PROFILES[profile_age]))
    if not names_the_login:
        db.riders.rows[-1].pop("user_id")
    row = dict(db.riders.rows[-1])
    answers = {
        "row": minor_status_for_student(asyncio.run(mc._student_from_rider_row(db, barn_id="barn-1", rider=row))),
        "records": minor_status_for_student(asyncio.run(
            mc._recorded_student_for_user(db, barn_id="barn-1", user_id="rider-row")) or {}),
        "login": minor_status_for_student(asyncio.run(
            mc._student_for_user(db, barn_id="barn-1", user_id="rider-row")) or {}),
    }
    said = {reader: status in _KNOWN for reader, status in answers.items()}
    said["owner writes"] = asyncio.run(leasee_grants.known_minor(db, "rider-row", "barn-1"))
    expected = profile_age != "adult" or row_age in ("13 to 17", "under 13")
    assert said == {reader: expected for reader in said}, answers


def _rows_only(*rows: dict):
    """A login no student profile names, and the rider rows that name it (a row links a profile only if it says so)."""
    db = _db()
    db.riders.rows.extend({"user_id": "rider-row", **row} for row in rows)
    return db


def _recorded(db, profile_id=None) -> dict | None:
    return asyncio.run(mc._recorded_student_for_user(db, barn_id="barn-1", user_id="rider-row", profile_id=profile_id))


@pytest.mark.parametrize("profile", [{"minor_status": "unknown"}, {}])
def test_a_profile_with_no_age_stands_over_a_row_under_13_by_the_gates_order(profile):
    """Beside a profile, a row's age is weighed by the gate's order (unknown, under 13, 13 to 17, adult;
    minor_safety.guardian_minor_workflow_gate blocks an unknown age). A profile with no age stays unknown beside a row
    recorded under 13, and the person is still held."""
    db = _world({"birthdate": _CHILD_BIRTHDATE, "minor_status": "under_13"}, profile)
    assert _status(db) == "unknown"
    assert _resolved(db).get("rider-row", {}).get("rule") == "guardian_only"


_ENDED = {"archived_at": "2026-11-01T00:00:00+00:00"}


def test_with_no_profile_and_no_live_row_an_ended_row_still_speaks():
    """No profile names the login and no row naming it is live: the ended row is the only record of an age, and it is
    read, as before G-011. The person stays a minor, and the barn can still record an age there."""
    db = _rows_only({"id": "row-1", "barn_id": "barn-1", "birthdate": _TEEN_BIRTHDATE, "minor_status": "minor_13_to_17",
                     **_ENDED})
    found = _recorded(db)
    assert found is not None and (found["id"], minor_status_for_student(found)) == ("rider:row-1", "minor_13_to_17")
    assert _resolved(db).get("rider-row", {}).get("rule") == "guardian_copy"


def test_with_no_profile_an_ended_row_says_nothing_beside_a_live_one():
    """With no profile, only live rows speak when one is live, whichever row was written first."""
    db = _rows_only({"id": "row-0", "barn_id": "barn-1", "birthdate": _CHILD_BIRTHDATE, "minor_status": "under_13",
                     **_ENDED},
                    {"id": "row-1", "barn_id": "barn-1", "birthdate": _ADULT_BIRTHDATE, "minor_status": "adult"})
    found = _recorded(db)
    assert (found["id"], minor_status_for_student(found)) == ("rider:row-1", "adult")


def test_a_missing_age_is_asked_for_on_the_live_row_the_messages_read():
    """core/missing_ages._target names the record an age is written on. Beside a live row an ended one says nothing,
    so the age goes on the live row, whichever was written first; with only an ended row, on that one."""
    from core import missing_ages
    ended = {"id": "row-0", "barn_id": "barn-1", **_ENDED}
    target = asyncio.run(missing_ages._target(_rows_only(ended, {"id": "row-1", "barn_id": "barn-1"}),
                                              {"id": "rider-row"}))
    assert target == (missing_ages.KIND_RIDER, "row-1")
    only_ended = asyncio.run(missing_ages._target(_rows_only(ended), {"id": "rider-row"}))
    assert only_ended == (missing_ages.KIND_RIDER, "row-0")


def test_with_no_profile_an_age_from_another_barns_row_goes_on_this_barns_row():
    """No profile names the login. This barn's row records no age; another barn's records 15. The age is the other
    row's, and the record it is read on is this barn's."""
    db = _rows_only({"id": "row-1", "barn_id": "barn-1"},
                    {"id": "row-there", "barn_id": "barn-2", "birthdate": _TEEN_BIRTHDATE,
                     "minor_status": "minor_13_to_17"})
    found = _recorded(db)
    read = (found["id"], found["barn_id"], minor_status_for_student(found))
    assert read == ("rider:row-1", "barn-1", "minor_13_to_17")


def test_an_age_from_another_barns_row_is_applied_to_this_barns_profile_and_its_guardians():
    """The other barn's row, linked to that barn's profile only, records 15; both profiles say adult. The person is a
    minor here, read on this barn's profile, so this barn's guardian is the one copied."""
    db = _other_barn(_login_world({}, {"minor_status": "adult"}),
                     {"birthdate": _TEEN_BIRTHDATE, "minor_status": "minor_13_to_17"})
    found = _recorded(db, profile_id="sp-row")
    assert (found["id"], minor_status_for_student(found)) == ("sp-row", "minor_13_to_17")
    resolved = _resolved(db)["rider-row"]
    assert (resolved["rule"], resolved["student_profile_id"]) == ("guardian_copy", "sp-row")


@pytest.mark.parametrize("there_first", [True, False])
def test_the_order_the_rows_were_written_in_never_decides(there_first):
    """Two barns' rows record the same age. Whichever was written first, the record read is this barn's."""
    rows = [{"id": "row-1", "barn_id": "barn-1", "birthdate": _TEEN_BIRTHDATE, "minor_status": "minor_13_to_17"},
            {"id": "row-there", "barn_id": "barn-2", "birthdate": _TEEN_BIRTHDATE, "minor_status": "minor_13_to_17"}]
    found = _recorded(_rows_only(*(rows[::-1] if there_first else rows)))
    assert (found["id"], minor_status_for_student(found)) == ("rider:row-1", "minor_13_to_17")


def test_a_stricter_profile_in_another_barn_is_read_as_it_is_but_never_stands_over_the_linked_profile():
    """Only a row's age moves to this barn's record (the lead's ruling 3): the barn records read the other barn's
    profile, which says 13 to 17, as it is, with its own id. This barn's profile, which the login links, says adult; no
    row records an age, and the account holds none. There another profile never stands over the linked one (ruling
    (A)), so the message rules read the login as an adult, as on main."""
    db = _other_barn(_login_world({}, {"minor_status": "adult"}), {}, {"minor_status": "minor_13_to_17"})
    found = _recorded(db, profile_id="sp-row")
    assert (found["id"], minor_status_for_student(found)) == ("sp-there", "minor_13_to_17")
    assert "rider-row" not in _resolved(db)
    assert asyncio.run(mc._student_for_user(db, barn_id="barn-1", user_id="rider-row"))["id"] == "sp-row"


def test_an_ended_profile_in_another_barn_is_not_carried_onto_this_barns_live_profile():
    """Another barn's profile naming the login says 13 to 17 and has ended; the login's own profile here is a live
    adult. The age stays on the ended profile, so an owner's write still reads it as saying nothing
    (core/leasee_grants.known_minor reads a resolved minor's profile again)."""
    from core import leasee_grants
    db = _login_world({}, {"minor_status": "adult"})
    db.student_profiles.rows.append({"id": "sp-there", "barn_id": "barn-2", "linked_user_id": "rider-row",
                                     "minor_status": "minor_13_to_17", **_ENDED})
    assert _recorded(db, profile_id="sp-row")["id"] == "sp-there"
    assert asyncio.run(leasee_grants.known_minor(db, "rider-row", "barn-1")) is False


def test_a_live_row_linking_an_ended_profile_in_another_barn_keeps_its_age_there():
    """Another barn's live row records 15 on a profile that has ended. The winning record has ended, so its age is
    not carried onto this barn's live profile: it stands as read."""
    db = _other_barn(_login_world({}, {"minor_status": "adult"}),
                     {"birthdate": _TEEN_BIRTHDATE, "minor_status": "minor_13_to_17"},
                     {"minor_status": "adult", **_ENDED})
    found = _recorded(db, profile_id="sp-row")
    assert (found["id"], minor_status_for_student(found)) == ("sp-there", "minor_13_to_17")


def test_with_no_live_row_an_ended_winner_in_another_barn_stands_as_it_is_read():
    """No profile names the login and no row naming it is live. This barn's ended row records adult; another barn's
    ended row records 15. The 15 is read where it is recorded: only a winning live row is carried onto this barn's
    record (the lead's ruling 3), and a row read without a profile carries no ended marker of its own."""
    db = _rows_only({"id": "row-1", "barn_id": "barn-1", "birthdate": _ADULT_BIRTHDATE, "minor_status": "adult",
                     **_ENDED},
                    {"id": "row-there", "barn_id": "barn-2", "birthdate": _TEEN_BIRTHDATE,
                     "minor_status": "minor_13_to_17", **_ENDED})
    found = _recorded(db)
    assert found is not None and (found["id"], minor_status_for_student(found)) == (
        "rider:row-there", "minor_13_to_17")


def test_with_no_live_row_an_ended_row_linking_a_live_profile_elsewhere_reads_that_profile_and_its_guardian():
    """No profile names the login and no row naming it is live. Another barn's ended row links a live profile there,
    which records 15 and has a guardian; this barn's ended row records adult and links nothing. The person is read on
    that profile, with its guardian, not carried onto this barn's row, which has none."""
    db = _rows_only({"id": "row-1", "barn_id": "barn-1", "birthdate": _ADULT_BIRTHDATE, "minor_status": "adult",
                     **_ENDED},
                    {"id": "row-there", "barn_id": "barn-2", "student_profile_id": "sp-x", **_ENDED})
    db.student_profiles.rows.append({"id": "sp-x", "barn_id": "barn-2", "birthdate": _TEEN_BIRTHDATE,
                                     "minor_status": "minor_13_to_17"})
    db.guardian_links.rows.append({"id": "gl-x", "barn_id": "barn-2", "student_profile_id": "sp-x",
                                   "guardian_user_id": "guardian-x", "status": "active",
                                   "authority_scopes": ["COMMUNICATION"], "version": 1})
    resolved = _resolved(db).get("rider-row", {})
    assert (resolved.get("student_profile_id"), resolved.get("guardian_user_ids")) == ("sp-x", ["guardian-x"])


@pytest.mark.parametrize("no_age_first", [True, False])
def test_with_no_live_row_an_ended_adult_row_beside_an_ended_row_with_no_age_reads_adult(no_age_first):
    """Changed from main (the lead's ruling (a) on G-011 round 6): with no profile and no live row, the ended rows are
    read as ruling 3 reads live ones, a recorded age first, then the strictest. An ended row with no age and an ended
    row recording adult read adult, whichever was written first. Main read the first row its lookup found, so its
    answer depended on the order the rows were written."""
    rows = [{"id": "row-1", "barn_id": "barn-1", **_ENDED},
            {"id": "row-2", "barn_id": "barn-1", "birthdate": _ADULT_BIRTHDATE, "minor_status": "adult", **_ENDED}]
    db = _rows_only(*(rows if no_age_first else rows[::-1]))
    found = _recorded(db)
    assert found is not None and (found["id"], minor_status_for_student(found)) == ("rider:row-2", "adult")
    assert "rider-row" not in _resolved(db)


def _ended_teen_elsewhere(no_age_first: bool):
    """No profile names the login and no row naming it is live: an ended row here with no age, and an ended row in
    another barn recording 15, which links no profile, so no guardian can be read for it."""
    rows = [{"id": "row-1", "barn_id": "barn-1", **_ENDED},
            {"id": "row-there", "barn_id": "barn-2", "birthdate": _TEEN_BIRTHDATE, "minor_status": "minor_13_to_17",
             **_ENDED}]
    return _rows_only(*(rows if no_age_first else rows[::-1]))


@pytest.mark.parametrize("no_age_first", [True, False])
def test_with_no_live_row_an_ended_13_to_17_row_elsewhere_beside_an_ended_row_with_no_age_here_is_guardian_copy(
        no_age_first):
    """Changed from main (the lead's ruling (a)): the recorded 15 is read, whichever row was written first, so the
    person is a minor whose messages copy a guardian. Main read the first row its lookup found: guardian_only (an
    unknown age) when the row with no age came first, guardian_copy when the other did."""
    resolved = _resolved(_ended_teen_elsewhere(no_age_first)).get("rider-row", {})
    assert (resolved.get("rule"), resolved.get("minor_status")) == ("guardian_copy", "minor_13_to_17")


@pytest.mark.parametrize("no_age_first", [True, False])
def test_that_ended_13_to_17_row_is_read_exactly_as_a_live_13_to_17_row_with_no_guardian_is(no_age_first):
    """The lead's condition on ruling (a): the person is read exactly as a live 13 to 17 row with no guardian is
    today. The same row, live and the only one, gives the very same answer; a live row here gives the same rule, age
    and guardians (none to copy), on its own record."""
    ended = _resolved(_ended_teen_elsewhere(no_age_first))
    same_row_live = _rows_only({"id": "row-there", "barn_id": "barn-2", "birthdate": _TEEN_BIRTHDATE,
                                "minor_status": "minor_13_to_17"})
    assert ended == _resolved(same_row_live)
    here_live = _resolved(_rows_only({"id": "row-live", "barn_id": "barn-1", "birthdate": _TEEN_BIRTHDATE,
                                      "minor_status": "minor_13_to_17"}))

    def without_record(entry: dict) -> dict:
        return {key: value for key, value in entry.items() if key != "student_profile_id"}
    assert without_record(ended["rider-row"]) == without_record(here_live["rider-row"])
    assert (here_live["rider-row"]["rule"], here_live["rider-row"]["guardian_user_ids"]) == ("guardian_copy", [])


def _own_profile_world(linked_row: dict, *other_rows: dict):
    """The login's own profile (users.student_profile_id is sp-row: adult, with a guardian) names no login. No route
    writes that today (issuing a login names it), but readers allow it (core/contact_blocks.py:292). The barn's row-1
    links it; the other rows name the login."""
    db = _world(linked_row, {"minor_status": "adult"})
    db.riders.rows[-1].pop("user_id")
    db.users.rows.append({"id": "rider-row", "role": "horse_owner", "barn_id": "barn-1", "full_name": "Rider Row",
                          "account_status": "active", "student_profile_id": "sp-row"})
    db.riders.rows.extend({"user_id": "rider-row", **row} for row in other_rows)
    return db


def _every_reader(db) -> dict:
    from core import leasee_grants
    resolved = _resolved(db).get("rider-row")
    return {"messages": (resolved or {}).get("rule"),
            "account": asyncio.run(mc.account_minor_status(db, barn_id="barn-1", user_id="rider-row")),
            "owner writes": asyncio.run(leasee_grants.known_minor(db, "rider-row", "barn-1"))}


def test_the_logins_own_profile_is_its_profile_though_it_names_no_login_so_ended_rows_say_nothing():
    """Only a live row competes with the person's profile (the lead's ruling 2), and the profile the login links is the
    person's profile whether or not it names the login. Every row has ended, one recording 15: every reader says adult,
    as the profile does, and as on main."""
    db = _own_profile_world({**_ENDED}, {"id": "row-2", "barn_id": "barn-1", "birthdate": _TEEN_BIRTHDATE,
                                         "minor_status": "minor_13_to_17", **_ENDED})
    assert _every_reader(db) == {"messages": None, "account": "adult", "owner writes": False}


def test_a_live_row_recording_a_minor_is_read_on_the_logins_own_profile_with_its_guardian():
    """The row linked to the profile has ended, and a live row naming the login records 15. The 15 is read on the
    profile the login links, so its guardian is the one copied."""
    db = _own_profile_world({**_ENDED}, {"id": "row-2", "barn_id": "barn-1", "birthdate": _TEEN_BIRTHDATE,
                                         "minor_status": "minor_13_to_17"})
    resolved = _resolved(db).get("rider-row", {})
    assert (resolved.get("rule"), resolved.get("student_profile_id"), resolved.get("guardian_user_ids")) == \
        ("guardian_copy", "sp-row", ["guardian-row"])


def test_an_ended_minor_age_in_another_barn_says_nothing_beside_the_logins_own_profile():
    """The same person, with an ended row in another barn recording 15 beside an ended row here: every reader says
    adult, as the person's live profile does."""
    db = _own_profile_world({**_ENDED}, {"id": "row-there", "barn_id": "barn-2", "birthdate": _TEEN_BIRTHDATE,
                                         "minor_status": "minor_13_to_17", **_ENDED})
    assert _every_reader(db) == {"messages": None, "account": "adult", "owner writes": False}


def test_an_age_from_another_barns_row_goes_on_the_profile_this_barns_row_links():
    """No profile here names the login, but this barn's live row names it and links a profile of its own. Another
    barn's row records 15. The age is read on the profile this barn's row links, so this barn's guardians are read."""
    db = _db()
    db.student_profiles.rows += [{"id": "sp-there", "barn_id": "barn-2", "linked_user_id": "rider-row",
                                  "minor_status": "adult"},
                                 {"id": "sp-m", "barn_id": "barn-1", "minor_status": "adult"}]
    db.riders.rows += [{"id": "row-1", "barn_id": "barn-1", "user_id": "rider-row", "student_profile_id": "sp-m"},
                       {"id": "row-there", "barn_id": "barn-2", "student_profile_id": "sp-there",
                        "birthdate": _TEEN_BIRTHDATE, "minor_status": "minor_13_to_17"}]
    found = _recorded(db)
    assert (found["id"], minor_status_for_student(found)) == ("sp-m", "minor_13_to_17")


def test_a_profile_under_13_in_another_barn_never_stands_over_the_linked_profile_with_no_age():
    """The login links a profile that records no age, and the account holds none; another barn's profile says under 13.
    There another profile never stands over the linked one (ruling (A)): the login is read on its own profile, of
    unknown age, so guardian-only, with that profile's guardians, as on main."""
    db = _other_barn(_login_world({}, {}), {}, {"minor_status": "under_13"})
    resolved = _resolved(db)["rider-row"]
    assert (resolved["rule"], resolved["student_profile_id"]) == ("guardian_only", "sp-row")


def test_with_an_age_on_the_account_a_profile_under_13_in_another_barn_stands_over_the_linked_profile_with_no_age():
    """Where the account holds an age of its own, a profile against the profile the login links is weighed as on main,
    by _stricter (under 13 over unknown); the gate's order is for a row against a profile only (the lead's ruling 1).
    The login's own profile records no age; another barn's says under 13, and stands, with its own id."""
    db = _other_barn(_login_world({}, {}, {"minor_status": "adult"}), {}, {"minor_status": "under_13"})
    resolved = _resolved(db)["rider-row"]
    assert (resolved["rule"], resolved["student_profile_id"]) == ("guardian_only", "sp-there")


def test_with_an_age_on_the_account_a_linked_profile_stating_under_13_beside_a_date_that_cant_be_read_reads_under_13():
    """The account records 13 to 17 for itself and links sp-own, which states under 13 beside a date that can't be
    read, so the profile alone reads unknown. The profile counts for the known minor it states (FF-04-R008, as
    leasee_grants.known_minor reads it), and a profile is weighed against the one the login links by _stricter, as on
    main, not by the gate's order, which is for a row: under 13 is stricter than unknown there, so the person reads
    under 13 on sp-own, guardian only, never unknown."""
    db = _login(_profile(_db(), "sp-own", "barn-1", **_NAMES, **_UNREADABLE_CHILD), role="rider",
                minor_status="minor_13_to_17", student_profile_id="sp-own")
    assert _read_from(db, "barn-1") == (("sp-own", "under_13"), ("guardian_only", "sp-own", ["guardian-sp-own"]))


def test_a_live_rows_age_stands_over_the_linked_profile_though_another_profile_is_stricter():
    """The login links an adult profile and holds no age of its own. Its live row records 13 to 17, and another barn's
    profile says under 13. The row is weighed against the profile the login links, so its 13 to 17 stands, with that
    profile's id and guardians: the other profile neither stands (ruling (A)) nor hides the row's age."""
    db = _login_world({"birthdate": _TEEN_BIRTHDATE, "minor_status": "minor_13_to_17"}, {"minor_status": "adult"})
    db.student_profiles.rows.append({"id": "sp-other", "barn_id": "barn-2", "user_id": "rider-row",
                                     "minor_status": "under_13"})
    found = _resolved(db)
    assert "rider-row" in found, f"the rider is a minor recipient, not {found}"
    resolved = found["rider-row"]
    assert (resolved["rule"], resolved["student_profile_id"], resolved["guardian_user_ids"]) == \
        ("guardian_copy", "sp-row", ["guardian-row"])


@pytest.mark.parametrize("other", [{"minor_status": "under_13"}, {"birthdate": _CHILD_BIRTHDATE},
                                   {"birthdate": "not a date"}],
                         ids=["under_13", "a_childs_date", "an_unreadable_date"])
def test_asked_from_the_other_profiles_barn_the_live_rows_age_stays_on_the_linked_profile(other):
    """The same login, asked from barn-2, where the other profile is. The row's 13 to 17 is read on the profile the
    login links whichever barn asks: the other profile never stands in for it, so neither its id, its guardians nor
    its date of birth come along, and an unreadable date there doesn't make the row's age unknown (ruling (A))."""
    db = _in_barn_2(_login_world({"birthdate": _TEEN_BIRTHDATE, "minor_status": "minor_13_to_17"},
                                 {"minor_status": "adult"}), other)
    student = asyncio.run(mc._student_for_user(db, barn_id="barn-2", user_id="rider-row"))
    assert (student["id"], minor_status_for_student(student)) == ("sp-row", "minor_13_to_17")
    [resolved] = asyncio.run(mc.resolve_minor_recipients(db, barn_id="barn-2", user_ids=["rider-row"]))
    assert (resolved["rule"], resolved["student_profile_id"], resolved["guardian_user_ids"]) == \
        ("guardian_copy", "sp-row", ["guardian-row"])


_TEEN_ROW = {"birthdate": _TEEN_BIRTHDATE, "minor_status": "minor_13_to_17"}


def _with_guardian(db, profile_id: str, barn_id: str, guardian: str):
    db.guardian_links.rows.append({"id": f"gl-{profile_id}", "barn_id": barn_id, "student_profile_id": profile_id,
                                   "guardian_user_id": guardian, "status": "active",
                                   "authority_scopes": ["COMMUNICATION"], "version": 1})
    return db


def _in_barn_2(db, record: dict):
    """A profile in barn-2 naming the login, with a guardian of its own."""
    db.student_profiles.rows.append({"id": "sp-other", "barn_id": "barn-2", "user_id": "rider-row", **record})
    return _with_guardian(db, "sp-other", "barn-2", "guardian-other")


def _linked_world(record: dict):
    """The account records adult; the profile it links (sp-row, barn-1) says adult; a live barn-1 row records 13 to
    17."""
    return _in_barn_2(_login_world(_TEEN_ROW, {"minor_status": "adult"}, {"minor_status": "adult"}), record)


def _unlinked_world(record: dict, account_age: dict):
    """The account links no profile; an adult profile in barn-1 (sp-a) names it; a live barn-1 row naming it records
    13 to 17."""
    db = _db()
    db.riders.rows.append({"id": "row-1", "barn_id": "barn-1", "user_id": "rider-row", **_TEEN_ROW})
    db.student_profiles.rows.append({"id": "sp-a", "barn_id": "barn-1", "user_id": "rider-row",
                                     "minor_status": "adult"})
    db.users.rows.append({"id": "rider-row", "role": "horse_owner", "barn_id": "barn-1", "account_status": "active",
                          **account_age})
    return _in_barn_2(_with_guardian(db, "sp-a", "barn-1", "guardian-a"), record)


def _read_from(db, barn_id: str):
    student = asyncio.run(mc._student_for_user(db, barn_id=barn_id, user_id="rider-row"))
    found = asyncio.run(mc.resolve_minor_recipients(db, barn_id=barn_id, user_ids=["rider-row"]))
    assert len(found) == 1, f"the rider is one minor recipient from {barn_id}, not {found}"
    [resolved] = found
    return ((student["id"], minor_status_for_student(student)),
            (resolved["rule"], resolved["student_profile_id"], resolved["guardian_user_ids"]))


_TEEN_HERE = {"barn-1": (("sp-row", "minor_13_to_17"), ("guardian_copy", "sp-row", ["guardian-row"])),
              "barn-2": (("sp-other", "minor_13_to_17"), ("guardian_copy", "sp-other", ["guardian-other"]))}


@pytest.mark.parametrize("barn", ["barn-1", "barn-2"])
@pytest.mark.parametrize("linked", [True, False], ids=["the_profile_it_links", "no_linked_profile"])
def test_with_an_age_on_the_account_a_rows_minor_age_on_a_record_whose_date_cant_be_read_still_stands(linked, barn):
    """Where the account holds an age of its own, the row's 13 to 17 is applied to the asking barn's record of the
    person, which keeps its id and guardians. Barn-2's record has a date that can't be read, so the copy read unknown
    there, and an unknown is dropped against the profile the login links or the account's own age: from barn-2 the
    login read adult. The row's known minor age stands on that record instead, so no barn reads the person looser
    than the row records (FF-04-R008; the lead's ruling on G-011's round 9)."""
    record = {"birthdate": "not a date"}
    db = _linked_world(record) if linked else _unlinked_world(record, {"minor_status": "adult"})
    expected = _TEEN_HERE[barn] if linked or barn == "barn-2" else \
        (("sp-a", "minor_13_to_17"), ("guardian_copy", "sp-a", ["guardian-a"]))
    assert _read_from(db, barn) == expected


@pytest.mark.parametrize("barn", ["barn-1", "barn-2"])
def test_a_known_date_on_the_other_barns_record_stricter_than_the_row_stays_stricter(barn):
    """Barn-2's profile has a child's date: it is the strictest record, under 13, read from either barn with its own
    guardian, and the row's 13 to 17 never loosens it."""
    db = _linked_world({"birthdate": _CHILD_BIRTHDATE})
    assert _read_from(db, barn) == (("sp-other", "under_13"), ("guardian_only", "sp-other", ["guardian-other"]))


@pytest.mark.parametrize("barn", ["barn-1", "barn-2"])
def test_a_known_date_on_the_other_barns_record_looser_than_the_row_gives_the_rows_age(barn):
    """Barn-2's profile has an adult's date: the row's 13 to 17 stands, read on the asking barn's record."""
    assert _read_from(_linked_world({"birthdate": _ADULT_BIRTHDATE}), barn) == _TEEN_HERE[barn]


@pytest.mark.parametrize("barn", ["barn-1", "barn-2"])
def test_with_no_age_on_the_account_and_no_linked_profile_a_date_here_that_cant_be_read_stays_unknown(barn):
    """Nothing is weighed against a linked profile or an account age here, so the copy that reads unknown on barn-2's
    record is the answer from barn-2, as before: unknown is stricter than 13 to 17 (_stricter), and it is not swapped
    for the row's age."""
    db = _unlinked_world({"birthdate": "not a date"}, {})
    expected = {"barn-1": (("sp-a", "minor_13_to_17"), ("guardian_copy", "sp-a", ["guardian-a"])),
                "barn-2": (("sp-other", "unknown"), ("guardian_only", "sp-other", ["guardian-other"]))}[barn]
    assert _read_from(db, barn) == expected


def test_with_an_age_on_the_account_a_rows_age_from_another_barn_lands_on_the_profile_the_login_links():
    """The account records adult and links sp-own (barn-1, adult), which does not name the login; sp-b (barn-1, adult)
    names it. A live barn-2 row naming the login links sp-there (barn-2) and records 13 to 17. Asked from barn-1, the
    row's age is applied to this barn's record of the person, and the profile the login links is that record, so its
    own guardian is copied, never sp-b's."""
    db = _db()
    db.student_profiles.rows += [{"id": "sp-own", "barn_id": "barn-1", "minor_status": "adult"},
                                 {"id": "sp-b", "barn_id": "barn-1", "user_id": "rider-row", "minor_status": "adult"},
                                 {"id": "sp-there", "barn_id": "barn-2", "minor_status": "adult"}]
    for profile_id, barn_id, guardian in (("sp-own", "barn-1", "guardian-own"), ("sp-b", "barn-1", "guardian-b"),
                                          ("sp-there", "barn-2", "guardian-there")):
        _with_guardian(db, profile_id, barn_id, guardian)
    db.riders.rows.append({"id": "row-2", "barn_id": "barn-2", "user_id": "rider-row", "student_profile_id": "sp-there",
                           **_TEEN_ROW})
    db.users.rows.append({"id": "rider-row", "role": "horse_owner", "barn_id": "barn-1", "account_status": "active",
                          "student_profile_id": "sp-own", "minor_status": "adult"})
    assert _read_from(db, "barn-1") == (("sp-own", "minor_13_to_17"), ("guardian_copy", "sp-own", ["guardian-own"]))


# ---- An ended record never loosens the answer (the lead's ruling on L3)

def _two_profiles(live: dict, far: dict):
    """No age on the account, and it links no profile. Two profiles name the login: sp-live (barn-1), which is live, and
    sp-3rd (barn-3), each with a guardian. (Not "sp-far": the shared harness already holds a profile with that id,
    in barn-2, and a profile id is unique in the app.)"""
    db = _db()
    db.student_profiles.rows += [{"id": "sp-live", "barn_id": "barn-1", "user_id": "rider-row", **live},
                                 {"id": "sp-3rd", "barn_id": "barn-3", "user_id": "rider-row", **far}]
    _with_guardian(db, "sp-live", "barn-1", "guardian-live")
    _with_guardian(db, "sp-3rd", "barn-3", "guardian-far")
    db.users.rows.append({"id": "rider-row", "role": "horse_owner", "barn_id": "barn-1", "account_status": "active"})
    return db


def _rule_from(db, barn_id: str) -> str:
    resolved = asyncio.run(mc.resolve_minor_recipients(db, barn_id=barn_id, user_ids=["rider-row"]))
    return resolved[0]["rule"] if resolved else "direct"


@pytest.mark.parametrize("barn", ["barn-1", "barn-3"])
def test_a_live_adult_profile_beside_a_live_profile_with_no_age_reads_adult(barn):
    """Only a record with a recorded age speaks (the lead's ruling (a)), whichever barn asks."""
    assert _rule_from(_two_profiles({}, {"birthdate": _ADULT_BIRTHDATE}), barn) == "direct"


@pytest.mark.parametrize("barn", ["barn-1", "barn-3"])
@pytest.mark.parametrize("ended_age", [{"birthdate": _ADULT_BIRTHDATE}, _TEEN_ROW], ids=["adult", "13_to_17"])
def test_an_archived_profile_never_loosens_a_live_profile_with_no_age(ended_age, barn):
    """The same with sp-3rd archived: an ended record may tighten the answer and never loosen it. The live record holds
    no age, so the login is of unknown age, guardian-only, on the live profile."""
    db = _two_profiles({}, {**ended_age, **_ENDED})
    assert _read_from(db, barn) == (("sp-live", "unknown"), ("guardian_only", "sp-live", ["guardian-live"]))


def test_an_archived_13_to_17_profile_still_tightens_a_live_adult_one():
    db = _two_profiles({"minor_status": "adult"}, {**_TEEN_ROW, **_ENDED})
    assert _read_from(db, "barn-1") == (("sp-3rd", "minor_13_to_17"), ("guardian_copy", "sp-3rd", ["guardian-far"]))


def test_with_every_profile_archived_the_recorded_age_speaks():
    """No live record is loosened here: the archived ones are weighed as live ones are, a recorded age first."""
    assert _rule_from(_two_profiles(_ENDED, {"birthdate": _ADULT_BIRTHDATE, **_ENDED}), "barn-1") == "direct"


def _two_rows(second_row: dict, no_age_first: bool):
    """No profile names the login. One live row names it, with no age and no profile; another live row naming it links
    an archived adult profile."""
    db = _db()
    rows = [{"id": "row-1", "barn_id": "barn-1", "user_id": "rider-row"},
            {"id": "row-3", "barn_id": "barn-3", "user_id": "rider-row", "student_profile_id": "sp-3rd", **second_row}]
    db.riders.rows += rows if no_age_first else rows[::-1]
    db.student_profiles.rows.append({"id": "sp-3rd", "barn_id": "barn-3", "birthdate": _ADULT_BIRTHDATE, **_ENDED})
    return db


@pytest.mark.parametrize("no_age_first", [True, False])
def test_an_archived_profile_behind_a_live_row_never_loosens_a_live_row_with_no_age(no_age_first):
    assert _rule_from(_two_rows({}, no_age_first), "barn-1") == "guardian_only"


@pytest.mark.parametrize("no_age_first", [True, False])
@pytest.mark.parametrize("row_age, rule", [({"minor_status": "adult"}, "direct"), (_TEEN_ROW, "guardian_copy")],
                         ids=["adult", "13_to_17"])
def test_an_age_a_live_row_records_itself_speaks_though_the_profile_it_links_is_archived(row_age, rule, no_age_first):
    assert _rule_from(_two_rows(row_age, no_age_first), "barn-1") == rule


def _login(db, **more):
    db.users.rows.append({"id": "rider-row", "role": "horse_owner", "barn_id": "barn-1", "account_status": "active",
                          **more})
    return db


def _profile(db, profile_id: str, barn_id: str, **more):
    db.student_profiles.rows.append({"id": profile_id, "barn_id": barn_id, **more})
    return _with_guardian(db, profile_id, barn_id, f"guardian-{profile_id}")


def _row(db, barn_id: str = "barn-1", **more):
    db.riders.rows.append({"id": f"row-{len(db.riders.rows)}", "barn_id": barn_id, **more})
    return db


_NAMES = {"user_id": "rider-row"}
_OLD_ADULT = {"minor_status": "adult", "birthdate": _ADULT_BIRTHDATE, **_ENDED}
_LIVE_WITH_NO_AGE = {
    "a_row_linking_no_profile": lambda db: _row(db, **_NAMES),
    "a_row_linking_the_archived_profile": lambda db: _row(db, **_NAMES, student_profile_id="sp-old"),
    "a_row_linking_a_live_profile_with_no_age": lambda db: _row(_profile(db, "sp-new", "barn-1"), **_NAMES,
                                                                student_profile_id="sp-new"),
}


@pytest.mark.parametrize("barn", ["barn-1", "barn-2"])
@pytest.mark.parametrize("login_links_it", [False, True])
@pytest.mark.parametrize("shape", list(_LIVE_WITH_NO_AGE))
def test_an_archived_adult_profile_never_loosens_a_live_row_with_no_age(shape, login_links_it, barn):
    """A live row is a live record too. It holds no age, so the login is of unknown age whatever the archived profile
    says, whether the login links that profile or only the profile names the login."""
    db = _LIVE_WITH_NO_AGE[shape](_profile(_db(), "sp-old", "barn-1", **_NAMES, **_OLD_ADULT))
    _login(db, **({"student_profile_id": "sp-old"} if login_links_it else {}))
    assert _rule_from(db, barn) == "guardian_only"


def _teen_on_a_live_row_for_an_adult_account(row_barn="barn-1"):
    """The account is adult by its own date and links sp-own, which is live; a live row linking it records 13 to 17."""
    db = _profile(_db(), "sp-own", row_barn, minor_status="adult")
    _row(db, row_barn, student_profile_id="sp-own", **_TEEN_ROW)
    return _adult_account(db, student_profile_id="sp-own")


@pytest.mark.parametrize("barn", ["barn-1", "barn-2"])
@pytest.mark.parametrize("row_barn, old_barn", [("barn-1", "barn-2"), ("barn-2", "barn-1")])
@pytest.mark.parametrize("old_age", [_OLD_ADULT, {**_TEEN_ROW, **_ENDED}], ids=["adult", "13_to_17"])
def test_an_archived_profile_never_takes_the_persons_identity(old_age, row_barn, old_barn, barn):
    """The archived profile naming the login gives no stricter age, so the live profile is the one read: its guardian is
    copied, and an owner's write (leasee_grants.known_minor, which drops an ended profile) sees the minor too."""
    db = _profile(_teen_on_a_live_row_for_an_adult_account(row_barn), "sp-old", old_barn, **_NAMES, **old_age)
    assert _read_from(db, barn) == (("sp-own", "minor_13_to_17"), ("guardian_copy", "sp-own", ["guardian-sp-own"]))
    assert asyncio.run(leasee_grants.known_minor(db, "rider-row", barn)) is True


def test_an_archived_profile_is_read_where_the_live_records_name_none():
    """The live row records 13 to 17 and links only the archived profile, which has the one guardian on file."""
    db = _row(_profile(_db(), "sp-old", "barn-1", **_NAMES, **_OLD_ADULT), student_profile_id="sp-old", **_NAMES,
              **_TEEN_ROW)
    assert _read_from(_login(db), "barn-1") == (("sp-old", "minor_13_to_17"),
                                                ("guardian_copy", "sp-old", ["guardian-sp-old"]))


def test_an_archived_profile_with_no_age_never_silences_a_live_rows_typed_age():
    """The row's date of birth says adult and its typed age 16. Alone it reads 13 to 17, and so it does beside an
    archived profile that records nothing."""
    row = {"birthdate": _ADULT_BIRTHDATE, "age": 16, **_NAMES}
    alone = _rule_from(_adult_account(_row(_db(), **row)), "barn-1")
    beside = _rule_from(_adult_account(_row(_profile(_db(), "sp-old", "barn-1", **_NAMES, **_ENDED), **row)), "barn-1")
    assert beside == alone


_AGES = {"no_age": {}, "adult": {"birthdate": _ADULT_BIRTHDATE}, "13_to_17": _TEEN_ROW,
         "under_13": {"minor_status": "under_13"}}


@pytest.mark.parametrize("ended_first", [True, False])
@pytest.mark.parametrize("account", [{}, {"student_profile_id": "sp-0"}, {"birthdate": _ADULT_BIRTHDATE},
                                     {"birthdate": _ADULT_BIRTHDATE, "student_profile_id": "sp-0"}],
                         ids=["no_age", "links_the_first", "adult", "adult_and_links_the_first"])
def test_taking_the_archived_records_away_never_makes_the_answer_stricter(account, ended_first):
    """The rule itself, over every pair of ages: one live record (a profile or a row naming the login), one archived
    profile naming it, in one barn or two. The answer with the archived profile is at least as strict as without it."""
    order = {"adult": 0, "minor_13_to_17": 1, "under_13": 2, "unknown": 3}

    def read(live_kind, live_age, ended_age, old_barn, barn):
        db = _db()
        for ended in ([True, False] if ended_first else [False, True]):
            if ended and ended_age is not None:
                _profile(db, "sp-0" if ended_first else "sp-1", old_barn, **_NAMES, **ended_age, **_ENDED)
            elif not ended and live_kind == "profile":
                _profile(db, "sp-1" if ended_first else "sp-0", "barn-1", **_NAMES, **live_age)
            elif not ended:
                _row(db, **_NAMES, **live_age)
        student = asyncio.run(mc._student_for_user(_login(db, **account), barn_id=barn, user_id="rider-row"))
        return order[minor_status_for_student(student) if student else "adult"]

    looser = [case for case in itertools.product(("profile", "row"), _AGES, _AGES, ("barn-1", "barn-2"), ("barn-1", "barn-2"))
              if read(case[0], _AGES[case[1]], _AGES[case[2]], *case[3:]) < read(case[0], _AGES[case[1]], None, *case[3:])]
    assert looser == []


@pytest.mark.parametrize("row_first", [True, False])
def test_a_row_linking_the_persons_profile_from_another_barn_is_read_on_it_whichever_row_came_first(row_first):
    """Writers refuse a link to another barn's profile (#1736), so only an older row has one. sp-own is the login's own
    (barn-2). Two live barn-3 rows name the login and record 13 to 17, and one links sp-own. Both are read on sp-own, so
    its guardian is copied in either order."""
    db = _profile(_db(), "sp-own", "barn-2", minor_status="adult")
    rows = [{**_NAMES, "student_profile_id": "sp-own", **_TEEN_ROW}, {**_NAMES, **_TEEN_ROW}]
    for row in rows if row_first else rows[::-1]:
        _row(db, "barn-3", **row)
    _adult_account(db, student_profile_id="sp-own")
    assert _read_from(db, "barn-1") == (("sp-own", "minor_13_to_17"), ("guardian_copy", "sp-own", ["guardian-sp-own"]))


# ---- An account's own adult age never outranks a known minor on a live record (FF-04-R008, the lead's ruling on M2)

_UNREADABLE_TEEN = {"minor_status": "minor_13_to_17", "birthdate": "03/14/2011"}
_UNREADABLE_CHILD = {"minor_status": "under_13", "birthdate": "03/14/2011"}


def _adult_account(db, **more):
    db.users.rows.append({"id": "rider-row", "role": "rider", "barn_id": "barn-1", "account_status": "active",
                          "minor_status": "adult", "birthdate": _ADULT_BIRTHDATE, **more})
    return db


def _linked_no_age(row: dict, profile: dict | None = None):
    """The account links sp-row (barn-1), which records no age; a live barn-1 row linking it records `row`."""
    return _adult_account(_world(row, profile or {}), student_profile_id="sp-row")


def _row_only(row: dict, **more):
    """No profile anywhere names the login, and the account links none: a live barn-1 row naming it is the record."""
    db = _db()
    db.riders.rows.append({"id": "row-1", "barn_id": "barn-1", "user_id": "rider-row", **row, **more})
    return _adult_account(db)


def _profile_only(record: dict):
    """A live barn-2 profile (sp-other) naming the login is the only record; the account links none."""
    return _adult_account(_in_barn_2(_db(), record))


def _beside_a_linked_no_age(record: dict):
    """The account links sp-row, which records no age; a live barn-2 profile (sp-other) naming it records `record`."""
    return _in_barn_2(_linked_no_age({}), record)


def _behind_an_ended_row(record: dict):
    """The account links sp-row, which says adult; an archived row naming it links a live profile (sp-behind)."""
    db = _linked_no_age({}, {"minor_status": "adult"})
    db.riders.rows.append({"id": "row-old", "barn_id": "barn-2", "user_id": "rider-row", "student_profile_id": "sp-behind",
                           **_ENDED})
    db.student_profiles.rows.append({"id": "sp-behind", "barn_id": "barn-2", **record})
    return _with_guardian(db, "sp-behind", "barn-2", "guardian-behind")


_ON_THE_LINKED = ("sp-row", ["guardian-row"])
_ON_THE_OTHER = ("sp-other", ["guardian-other"])
_HIDDEN_MINORS = {
    "a_linked_profile_with_no_age_and_a_row": (_linked_no_age, _TEEN_ROW, _ON_THE_LINKED),
    "a_linked_profile_marked_unknown_and_a_row": (lambda row: _linked_no_age(row, {"minor_status": "unknown"}),
                                                  _TEEN_ROW, _ON_THE_LINKED),
    "a_linked_profile_with_no_age_and_an_unreadable_row": (_linked_no_age, _UNREADABLE_TEEN, _ON_THE_LINKED),
    "a_linked_profile_with_no_age_and_a_child": (_linked_no_age, {"minor_status": "under_13"}, _ON_THE_LINKED),
    "a_linked_profile_with_no_age_and_a_typed_age": (_linked_no_age, {"age": 16}, _ON_THE_LINKED),
    "an_archived_adult_linked_profile_and_a_typed_age": (
        lambda row: _linked_no_age(row, {"minor_status": "adult", **_ENDED}), {"age": 16}, _ON_THE_LINKED),
    "a_row_with_an_unreadable_date": (_row_only, _UNREADABLE_TEEN, ("rider:row-1", [])),
    "a_childs_row_with_an_unreadable_date": (_row_only, _UNREADABLE_CHILD, ("rider:row-1", [])),
    "a_row_whose_profile_is_gone": (lambda row: _row_only(row, student_profile_id="sp-gone"), _TEEN_ROW,
                                    ("sp-gone", [])),
    "a_profile_with_an_unreadable_date": (_profile_only, _UNREADABLE_TEEN, _ON_THE_OTHER),
    "another_profile_beside_a_linked_one_with_no_age": (_beside_a_linked_no_age, _TEEN_ROW, _ON_THE_OTHER),
    "a_live_profile_behind_an_ended_row": (_behind_an_ended_row, _TEEN_ROW, ("sp-behind", ["guardian-behind"])),
}


@pytest.mark.parametrize("barn", ["barn-1", "barn-2"])
@pytest.mark.parametrize("shape", list(_HIDDEN_MINORS))
def test_an_accounts_own_adult_age_never_hides_a_minor_a_live_record_states(shape, barn):
    """leasee_grants.known_minor calls each of these a known minor. The record's own age read unknown, or didn't stand
    over a linked profile that records none; the account's adult age then answered, and messages went direct."""
    build, record, (profile_id, guardians) = _HIDDEN_MINORS[shape]
    db = build(dict(record))
    assert asyncio.run(leasee_grants.known_minor(db, "rider-row", barn)) is True
    status = "under_13" if "child" in shape else "minor_13_to_17"
    rule = "guardian_only" if status == "under_13" else "guardian_copy"
    assert _read_from(db, barn) == ((profile_id, status), (rule, profile_id, guardians))


@pytest.mark.parametrize("barn", ["barn-1", "barn-2"])
def test_a_linked_profile_marked_unknown_stays_guardian_only_beside_an_adult_status_with_no_date(barn):
    """The profile the account links says unknown, and the account's adult status has no date of birth to settle it, so
    the login reads unknown. The row's 13 to 17 doesn't loosen that: unknown is the stricter by the gate's order."""
    db = _linked_no_age(_TEEN_ROW, {"minor_status": "unknown"})
    db.users.rows[-1].pop("birthdate")
    assert _read_from(db, barn) == (("sp-row", "unknown"), ("guardian_only", "sp-row", ["guardian-row"]))


def test_a_typed_age_beside_a_profile_that_records_an_adult_does_not_refuse_the_adult():
    """A bare typed age speaks only where no live profile records an age (#1194), with an age on the account or
    without."""
    assert "rider-row" not in _resolved(_linked_no_age({"age": 16}, {"minor_status": "adult"}))


def test_a_typed_age_on_a_row_whose_own_profile_has_no_age_does_not_refuse_an_adult_another_live_profile_records():
    """The row links sp-row, which records no age, and its bare typed age is 16. A live barn-2 profile naming the login
    says adult, so the typed age stays silent. leasee_grants reads only the profile behind the row here, and refuses."""
    db = _in_barn_2(_adult_account(_world({"age": 16}, {})), {"minor_status": "adult"})
    assert _rule_from(db, "barn-1") == _rule_from(db, "barn-2") == "direct"


def test_an_ended_profile_behind_an_ended_row_says_nothing():
    """Neither record is live, and the profile doesn't name the login (leasee_grants.known_minor is False)."""
    db = _behind_an_ended_row({**_TEEN_ROW, **_ENDED})
    assert asyncio.run(leasee_grants.known_minor(db, "rider-row", "barn-1")) is False
    assert _rule_from(db, "barn-1") == _rule_from(db, "barn-2") == "direct"


@pytest.mark.parametrize("barn", ["barn-1", "barn-2"])
def test_a_rows_age_goes_on_the_linked_profile_not_on_an_adult_one_behind_an_ended_row(barn):
    """The account links sp-row, which records no age. A live row linking no profile records 13 to 17; an archived row
    links a live adult profile. The age is read on the profile the account links, with its guardian."""
    db = _behind_an_ended_row({"minor_status": "adult"})
    next(row for row in db.student_profiles.rows if row["id"] == "sp-row").pop("minor_status")
    db.riders.rows.append({"id": "row-new", "barn_id": "barn-1", "user_id": "rider-row", **_TEEN_ROW})
    assert _read_from(db, barn) == (("sp-row", "minor_13_to_17"), ("guardian_copy", "sp-row", ["guardian-row"]))


def test_another_barns_rows_under_13_is_read_on_the_persons_own_profile_here_not_on_the_one_that_row_links():
    """The account records 13 to 17 for itself and links no profile. In barn-1 the person's own profile (sp-own,
    archived, no age) is linked by their live row there, which records no age. In barn-2 a live row naming them states
    under 13 beside a date that can't be read and links sp-through, a live profile that records no age and doesn't name
    them. A profile read through a row counts beside the person's own only for a known minor it states, so sp-through is
    never the profile the rows are weighed against. Asked from barn-1, the under 13 is then read on sp-own, barn-1's
    record of the person, with barn-1's guardian, not on sp-through with barn-2's."""
    db = _login(_profile(_db(), "sp-own", "barn-1", **_NAMES, **_ENDED), role="rider", minor_status="minor_13_to_17")
    _row(db, "barn-1", **_NAMES, student_profile_id="sp-own")
    _row(_profile(db, "sp-through", "barn-2"), "barn-2", **_NAMES, **_UNREADABLE_CHILD, student_profile_id="sp-through")
    assert _read_from(db, "barn-1") == (("sp-own", "under_13"), ("guardian_only", "sp-own", ["guardian-sp-own"]))


def test_an_adult_account_with_only_adult_records_stays_direct():
    db = _in_barn_2(_linked_no_age({"minor_status": "adult"}, {"minor_status": "adult"}), {"birthdate": _ADULT_BIRTHDATE})
    assert _rule_from(db, "barn-1") == _rule_from(db, "barn-2") == "direct"


def test_the_messaging_gate_lets_an_ended_row_beside_its_adult_profile_say_nothing():
    """The gate reads the rider row naming a participant with the profile it links. The row has ended, so its 13 to
    17 says nothing beside the live adult profile, and the message is allowed, as for every other reader."""
    db = _login_world({"birthdate": _TEEN_BIRTHDATE, "minor_status": "minor_13_to_17", **_ENDED},
                      {"minor_status": "adult"})
    assert _status(db) == "adult"
    gate = asyncio.run(mc.message_guardian_minor_safeguarding_gate(
        db=db, actor_user={"id": "staff-1", "barn_id": "barn-1"}, message={"to_user_id": "rider-row", "body": "hi"}))
    assert (gate["decision"], gate["minor_involved"]) == ("allow", False)


def test_the_logins_own_profile_here_carries_an_age_from_another_barn():
    """Two profiles in this barn name the login: its own (users.student_profile_id) says adult, another says 13 to
    17. Another barn's row records under 13. The age goes on the login's own profile, so its guardians are read."""
    db = _other_barn(_login_world({}, {"minor_status": "adult"}),
                     {"birthdate": _CHILD_BIRTHDATE, "minor_status": "under_13"})
    db.student_profiles.rows.append({"id": "sp-also", "barn_id": "barn-1", "user_id": "rider-row",
                                     "minor_status": "minor_13_to_17"})
    found = _recorded(db, profile_id="sp-row")
    assert (found["id"], minor_status_for_student(found)) == ("sp-row", "under_13")


def test_on_a_tie_this_barns_record_stands_over_another_barns():
    """This barn's row naming the login links a third profile and records 13 to 17; another barn's row records 13 to
    17 too, and its profile's id sorts first. The tie goes to this barn's record, read on the profile its row links."""
    db = _other_barn(_login_world({}, {"minor_status": "adult"}),
                     {"birthdate": _TEEN_BIRTHDATE, "minor_status": "minor_13_to_17"})
    db.student_profiles.rows.append({"id": "sp-third", "barn_id": "barn-1", "minor_status": "adult"})
    db.riders.rows.append({"id": "row-3", "barn_id": "barn-1", "user_id": "rider-row", "student_profile_id": "sp-third",
                           "birthdate": _TEEN_BIRTHDATE, "minor_status": "minor_13_to_17"})
    found = _recorded(db, profile_id="sp-row")
    assert (found["id"], minor_status_for_student(found)) == ("sp-third", "minor_13_to_17")


@pytest.mark.parametrize("b_first", [True, False])
def test_the_order_two_rows_in_this_barn_were_written_in_never_decides(b_first):
    """Two rows in this barn name the login and record the same age: the lowest id stands, whichever came first."""
    rows = [{"id": "row-a", "barn_id": "barn-1", "birthdate": _TEEN_BIRTHDATE, "minor_status": "minor_13_to_17"},
            {"id": "row-b", "barn_id": "barn-1", "birthdate": _TEEN_BIRTHDATE, "minor_status": "minor_13_to_17"}]
    found = _recorded(_rows_only(*(rows[::-1] if b_first else rows)))
    assert found["id"] == "rider:row-a"


def test_at_most_20_records_are_read_for_each_query():
    """The lead's cap (G-011): each read of a login's age records takes at most 20 rows."""
    db = _rows_only(*({"id": f"row-{n:02d}", "barn_id": "barn-1"} for n in range(25)))
    assert len(asyncio.run(mc._age_sources(db, "riders", {"user_id": "rider-row"}))) == 20


@pytest.mark.parametrize("status", ["unknown", "TEEN"])
def test_an_account_marked_unknown_never_turns_a_recorded_minor_into_an_adult(status):
    """An account that says "unknown" itself is stricter than any profile (_stricter). The profile naming the login has
    an adult's date and a live row records 13 to 17: the date must not settle the account's unknown as an adult."""
    db = _row(_profile(_db(), "sp-a", "barn-1", minor_status="adult", birthdate=_ADULT_BIRTHDATE, **_NAMES), **_NAMES,
              **_TEEN_ROW)
    assert _rule_from(_login(db, minor_status=status), "barn-1") == "guardian_only"


def test_an_unreadable_date_takes_its_basis_with_it():
    """The linked profile says under 13 from a date that can't be read. The account's adult date must not stand in for
    that date and relax the under 13, which rests on the profile's own."""
    db = _profile(_db(), "sp-own", "barn-1", minor_status="under_13", minor_status_basis="birthdate",
                  birthdate="03/14/2016")
    assert _rule_from(_adult_account(db, student_profile_id="sp-own"), "barn-1") == "guardian_only"


def test_an_accounts_own_under_13_date_is_not_replaced_by_a_13_to_17_record():
    db = _row(_db(), **_NAMES, **_TEEN_ROW)
    assert _rule_from(_login(db, birthdate=_CHILD_BIRTHDATE), "barn-1") == "guardian_only"


@pytest.mark.parametrize("ended_row, read", [
    (_TEEN_ROW, ("rider:row-0", "minor_13_to_17", "guardian_copy")),
    ({"birthdate": _ADULT_BIRTHDATE, "minor_status": "adult"}, ("rider:row-0", "adult", "direct")),
], ids=["13_to_17", "adult"])
def test_a_rider_account_whose_only_row_is_archived_reads_that_rows_age(ended_row, read):
    """A rider account with no age of its own, linking no profile and named by no profile. Its one row has ended, so
    there is no live record and the ended one speaks (the lead's ruling (a)). What is read through that row is not a
    live record of its own."""
    db = _row(_login(_db(), role="rider"), **_NAMES, **ended_row, **_ENDED)
    student = asyncio.run(mc._student_for_user(db, barn_id="barn-1", user_id="rider-row"))
    assert (student["id"], minor_status_for_student(student), _rule_from(db, "barn-1")) == read


def test_a_rider_account_whose_only_row_has_ended_reads_the_live_profile_that_row_links():
    """The same through a row that links a live profile which does not name the login: the profile is read as the row
    links it, and is not a live record of the login beside the ended row."""
    db = _row(_profile(_login(_db(), role="rider"), "sp-new", "barn-1", **_TEEN_ROW), **_NAMES,
              student_profile_id="sp-new", **_ENDED)
    assert _read_from(db, "barn-1") == (("sp-new", "minor_13_to_17"),
                                        ("guardian_copy", "sp-new", ["guardian-sp-new"]))


def test_with_an_age_on_the_account_a_live_row_with_no_age_keeps_the_linked_archived_profiles_guardian():
    """The account records 13 to 17 itself and links sp-old, archived in barn-2. A live barn-1 row names the login and
    records no age. Without the archived profile the answer is the account's own age on no profile, which ties: the
    answer with every record is read, on sp-old, so its guardian is copied as on main."""
    db = _row(_profile(_login(_db(), birthdate=_TEEN_BIRTHDATE, student_profile_id="sp-old"), "sp-old", "barn-2",
                       **_ENDED), **_NAMES)
    assert _read_from(db, "barn-1") == (("sp-old", "minor_13_to_17"), ("guardian_copy", "sp-old", ["guardian-sp-old"]))


def test_on_a_tie_a_live_profile_only_the_live_records_reach_is_read():
    """The login links sp-old (archived), which records under 13 beside a date that can't be read. A live row names the
    login and links sp-new, a live profile with no age. Both answers are unknown. Without the archived profile the row
    is read on sp-new, a live profile, so sp-new's guardian is the one copied."""
    db = _login(_db(), role="rider", student_profile_id="sp-old")
    _profile(db, "sp-old", "barn-1", **_UNREADABLE_CHILD, **_ENDED)
    _row(_profile(db, "sp-new", "barn-1", minor_status="unknown"), **_NAMES, **_UNREADABLE_TEEN,
         student_profile_id="sp-new")
    assert _read_from(db, "barn-1") == (("sp-new", "unknown"), ("guardian_only", "sp-new", ["guardian-sp-new"]))


@pytest.mark.parametrize("adult_row", [{"minor_status": "adult"},
                                       {"minor_status": "adult", "birthdate": _ADULT_BIRTHDATE}],
                         ids=["adult_status", "adult_status_and_date"])
@pytest.mark.parametrize("ended", [False, True], ids=["live_rows", "every_row_ended"])
def test_a_row_stating_under_13_beside_a_date_that_cant_be_read_is_never_outweighed_by_an_adult_row(ended, adult_row):
    """The lead's ruling 3 on G-011: only a record with a recorded age speaks, as leasee_grants.known_minor reads it,
    then the strictest. A row that states under 13 beside a date that can't be read is such a record (known_minor
    counts it), so another barn's row recording an adult doesn't outweigh it. Its date can't be read, so from every
    barn the person reads unknown, guardian only: from barn-3 too, where the age is applied to barn-3's row, whose
    adult date of birth would otherwise settle that unknown as an adult. With every row ended, the ended rows are
    weighed as live ones are."""
    more = _ENDED if ended else {}
    db = _login(_db())
    _row(db, "barn-2", **_NAMES, **_UNREADABLE_CHILD, **more)
    _row(db, "barn-3", **_NAMES, **adult_row, **more)
    for barn in ("barn-1", "barn-2", "barn-3"):
        student = asyncio.run(mc._student_for_user(db, barn_id=barn, user_id="rider-row"))
        resolved = asyncio.run(mc.resolve_minor_recipients(db, barn_id=barn, user_ids=["rider-row"]))
        rule = resolved[0]["rule"] if resolved else None   # an adult is no minor recipient
        assert (barn, minor_status_for_student(student), rule) == (barn, "unknown", "guardian_only")
    if not ended:
        assert _every_reader(db)["owner writes"] is True


def test_a_profile_stating_under_13_beside_a_date_that_cant_be_read_is_never_outweighed_by_an_adult_profile():
    """The same for two profiles naming the login: the one recording an adult doesn't outweigh the one that states
    under 13 beside a date that can't be read, and the person reads unknown, guardian only."""
    db = _login(_db())
    _profile(db, "sp-adult", "barn-1", **_NAMES, minor_status="adult", birthdate=_ADULT_BIRTHDATE)
    _profile(db, "sp-child", "barn-2", **_NAMES, **_UNREADABLE_CHILD)
    for barn in ("barn-1", "barn-2"):
        student = asyncio.run(mc._student_for_user(db, barn_id=barn, user_id="rider-row"))
        resolved = asyncio.run(mc.resolve_minor_recipients(db, barn_id=barn, user_ids=["rider-row"]))
        rule = resolved[0]["rule"] if resolved else None   # an adult is no minor recipient
        assert (barn, minor_status_for_student(student), rule) == (barn, "unknown", "guardian_only")


def test_with_an_adult_age_on_the_account_a_recorded_under_13_beside_a_stated_one_still_stands():
    """Where the account holds an adult age, an answer that reads unknown is dropped for the account's own age, so a
    row stating under 13 beside a date that can't be read mustn't win a tie over a row that records under 13 with a date
    that can be read: the person reads under 13. Every row has ended, so the ended rows speak (the lead's ruling
    (a))."""
    db = _login(_db(), role="rider", minor_status="adult")
    _row(db, "barn-1", **_NAMES, **_UNREADABLE_CHILD, **_ENDED)
    _row(db, "barn-1", **_NAMES, minor_status="under_13", birthdate=_CHILD_BIRTHDATE, **_ENDED)
    student = asyncio.run(mc._student_for_user(db, barn_id="barn-1", user_id="rider-row"))
    assert minor_status_for_student(student) == "under_13"


def test_on_a_tie_the_row_that_reads_the_age_stands_over_one_that_only_states_it():
    """With no age on the account, two rows name the login: one states under 13 beside a date that can't be read, the
    other records under 13 with a date that can be read. Both say under 13, so the row that reads it stands, and the
    person reads under 13, guardian only, as before the stated minor was weighed."""
    db = _login(_db())
    _row(db, "barn-1", **_NAMES, **_UNREADABLE_CHILD)
    _row(db, "barn-1", **_NAMES, minor_status="under_13", birthdate=_CHILD_BIRTHDATE)
    student = asyncio.run(mc._student_for_user(db, barn_id="barn-1", user_id="rider-row"))
    [resolved] = asyncio.run(mc.resolve_minor_recipients(db, barn_id="barn-1", user_ids=["rider-row"]))
    assert (student["id"], minor_status_for_student(student), resolved["rule"]) == ("rider:row-1", "under_13",
                                                                                    "guardian_only")


@pytest.mark.parametrize("old", [{}, _ENDED], ids=["live", "archived"])
@pytest.mark.parametrize("stated", [_UNREADABLE_CHILD, _UNREADABLE_TEEN], ids=["under_13", "13_to_17"])
def test_a_row_recording_the_age_another_profile_only_states_is_read_on_the_profile_that_reads_an_age(stated, old):
    """With no age on the account, sp-live (barn-1) records an adult and names the login, and a live barn-1 row naming
    the login records under 13 with a date that can be read. sp-old (barn-2) names the login and states a minor beside
    a date that can't be read. The row records an age at least as strict as the one sp-old states, so it stands, as on
    a tie the record that reads the age does, and it is read on sp-live, whose guardian is the one reached. From barn-2
    the age is applied to sp-old, barn-2's record, where the date can't be read: unknown, sp-old's guardian. Archived,
    sp-old only states under 13 there, which gives the rule under 13 does, so the live sp-live is read."""
    db = _login(_db())
    _profile(db, "sp-live", "barn-1", **_NAMES, minor_status="adult", birthdate=_ADULT_BIRTHDATE)
    _profile(db, "sp-old", "barn-2", **_NAMES, **stated, **old)
    _row(db, "barn-1", **_NAMES, minor_status="under_13", birthdate=_CHILD_BIRTHDATE)
    on_live = (("sp-live", "under_13"), ("guardian_only", "sp-live", ["guardian-sp-live"]))
    assert _read_from(db, "barn-1") == on_live
    assert _read_from(db, "barn-2") == (on_live if old else
                                        (("sp-old", "unknown"), ("guardian_only", "sp-old", ["guardian-sp-old"])))


@pytest.mark.parametrize("old", [{}, _ENDED], ids=["live", "archived"])
def test_a_profile_stating_under_13_still_stands_over_a_row_recording_13_to_17(old):
    """The same records with the row recording 13 to 17: under 13, which sp-old states, is stricter, so sp-old stands,
    and its date can't be read: unknown, guardian only, sp-old's guardian, from either barn."""
    db = _login(_db())
    _profile(db, "sp-live", "barn-1", **_NAMES, minor_status="adult", birthdate=_ADULT_BIRTHDATE)
    _profile(db, "sp-old", "barn-2", **_NAMES, **_UNREADABLE_CHILD, **old)
    _row(db, "barn-1", **_NAMES, **_TEEN_ROW)
    for barn in ("barn-1", "barn-2"):
        assert _read_from(db, barn) == (("sp-old", "unknown"), ("guardian_only", "sp-old", ["guardian-sp-old"]))


def test_a_live_row_that_only_states_under_13_never_holds_what_the_ended_profile_delivers():
    """With no age on the account, the login links sp-0, an archived profile recording 13 to 17. Two live rows naming
    the login link it: one records 13 to 17, the other states under 13 beside a date that can't be read. With every
    record the person reads under 13 on sp-0. Without the ended one, the live rows give a stand-in that only states
    under 13, with no guardian. Both give guardian only, so neither is stricter, and sp-0's guardian is reached rather
    than the message held."""
    db = _login(_db(), student_profile_id="sp-0")
    _profile(db, "sp-0", "barn-2", **_TEEN_ROW, **_ENDED)
    _row(db, "barn-2", **_NAMES, minor_status="minor_13_to_17", birthdate=_ADULT_BIRTHDATE, student_profile_id="sp-0")
    _row(db, "barn-2", **_NAMES, **_UNREADABLE_CHILD, student_profile_id="sp-0")
    assert _read_from(db, "barn-1") == (("sp-0", "under_13"), ("guardian_only", "sp-0", ["guardian-sp-0"]))


def test_an_age_a_row_only_states_is_applied_to_this_barns_record_as_stated():
    """With no age on the account, the login links sp-0 (barn-1), an archived profile recording an adult date of
    birth. A live barn-1 row links it and records an adult; a live barn-3 row names the login and states under 13
    beside a date that can't be read. Without the ended profile, the barn-3 row's under 13 is applied to barn-1's row,
    which then states under 13 and reads unknown, as the barn-3 row does. That gives the rule under 13 on sp-0 does,
    so sp-0's guardian is reached rather than the message held."""
    db = _login(_db(), student_profile_id="sp-0")
    _profile(db, "sp-0", "barn-1", birthdate=_ADULT_BIRTHDATE, **_NAMES, **_ENDED)
    _row(db, "barn-1", **_NAMES, minor_status="adult", age=10, student_profile_id="sp-0")
    _row(db, "barn-3", **_NAMES, **_UNREADABLE_CHILD)
    assert _read_from(db, "barn-1") == (("sp-0", "under_13"), ("guardian_only", "sp-0", ["guardian-sp-0"]))


_UNDER_13_ROW = {"minor_status": "under_13", "birthdate": _CHILD_BIRTHDATE}


@pytest.mark.parametrize("old", [{}, _ENDED], ids=["live", "archived"])
@pytest.mark.parametrize("recorded", [_TEEN_ROW, _UNDER_13_ROW], ids=["x_13_to_17", "x_under_13"])
@pytest.mark.parametrize("stated", [_UNREADABLE_CHILD, _UNREADABLE_TEEN], ids=["under_13", "13_to_17"])
def test_with_no_profile_reading_an_age_a_profile_a_row_links_never_stands_over_a_stated_minor(stated, recorded, old):
    """With no age on the account, sp-old (barn-1) names the login and states a minor beside a date that can't be
    read; no profile naming the login reads an age. A live barn-1 row naming the login links sp-x, a live barn-1
    profile that records a minor and names nobody. sp-old reads unknown: guardian only, sp-old's guardian, as before
    the stated minor was weighed. Archived, the live records alone read sp-x: its under 13 gives the rule sp-old's
    unknown does, so the live sp-x is read; its 13 to 17 would copy the minor, so sp-old stands."""
    db = _login(_db())
    _profile(db, "sp-old", "barn-1", **_NAMES, **stated, **old)
    _profile(db, "sp-x", "barn-1", **recorded)
    _row(db, "barn-1", **_NAMES, student_profile_id="sp-x")
    on_old = (("sp-old", "unknown"), ("guardian_only", "sp-old", ["guardian-sp-old"]))
    on_x = (("sp-x", "under_13"), ("guardian_only", "sp-x", ["guardian-sp-x"]))
    assert _read_from(db, "barn-1") == (on_x if old and recorded is _UNDER_13_ROW else on_old)


@pytest.mark.parametrize("linked", ["absent", "in_another_barn"])
@pytest.mark.parametrize("old", [{}, {"birthdate": "03/14/2011"}, _UNREADABLE_CHILD, _UNREADABLE_TEEN],
                         ids=["no_age", "unreadable_date", "stated_under_13", "stated_13_to_17"])
def test_a_tie_is_never_read_on_a_profile_that_cant_be_found(old, linked):
    """With no age on the account, sp-1 (barn-1), archived, names the login and reads unknown. A live barn-1 row naming
    the login links sp-9, which can't be found in the row's barn (it doesn't exist, or it is in barn-2), so the row
    reads unknown with no guardian. Both weighings read unknown, a tie, and the person's own sp-1 is read: its guardian
    is reached rather than the message held."""
    db = _login(_db())
    _profile(db, "sp-1", "barn-1", **_NAMES, **old, **_ENDED)
    if linked == "in_another_barn":
        _profile(db, "sp-9", "barn-2", **_UNDER_13_ROW)
    _row(db, "barn-1", **_NAMES, student_profile_id="sp-9")
    assert _read_from(db, "barn-1") == (("sp-1", "unknown"), ("guardian_only", "sp-1", ["guardian-sp-1"]))


def test_a_live_row_that_only_states_13_to_17_never_holds_what_an_ended_under_13_delivers():
    """With no age on the account, sp-1 (barn-1), archived, names the login and records under 13. A live barn-1 row
    naming the login states 13 to 17 beside a date that can't be read, and links an archived profile, so it is read as
    a row that links none: unknown, with no guardian. Unknown and under 13 are both guardian only, so neither is
    stricter, and sp-1's guardian is reached rather than the message held."""
    db = _login(_db())
    _profile(db, "sp-1", "barn-1", **_NAMES, **_UNDER_13_ROW, **_ENDED)
    _profile(db, "sp-0", "barn-1", minor_status="adult", birthdate=_ADULT_BIRTHDATE, **_ENDED)
    _row(db, "barn-1", **_NAMES, **_UNREADABLE_TEEN, student_profile_id="sp-0")
    assert _read_from(db, "barn-1") == (("sp-1", "under_13"), ("guardian_only", "sp-1", ["guardian-sp-1"]))


@pytest.mark.parametrize("account", [{"minor_status": "adult", "birthdate": _ADULT_BIRTHDATE},
                                     {"birthdate": _TEEN_BIRTHDATE}], ids=["adult_account", "teen_account"])
@pytest.mark.parametrize("asking", ["barn-1", "barn-3"])
def test_a_tie_is_read_on_the_live_profile_a_row_links_in_another_barn(account, asking):
    """The account holds an age. sp-0, live in barn-1, records under 13 and names nobody; a live barn-2 row naming the
    login links it. sp-1, archived in barn-3, names the login and records under 13 too. Both weighings read under 13,
    a tie, so the live sp-0 is read, from whichever barn asks: its guardian, never the ended sp-1's."""
    db = _login(_db(), **account)
    _profile(db, "sp-0", "barn-1", minor_status="under_13", birthdate=_CHILD_BIRTHDATE)
    _profile(db, "sp-1", "barn-3", **_NAMES, minor_status="under_13", **_ENDED)
    _row(db, "barn-2", **_NAMES, student_profile_id="sp-0")
    assert _read_from(db, asking)[1] == ("guardian_only", "sp-0", ["guardian-sp-0"])


@pytest.mark.parametrize("asking, read", [
    ("barn-1", (("sp-1", "unknown"), ("guardian_only", "sp-1", ["guardian-sp-1"]))),
    ("barn-2", (("sp-9", "unknown"), ("guardian_only", "sp-9", ["guardian-sp-9"]))),
])
def test_a_stand_in_never_borrows_the_live_profile_it_shares_an_id_with(asking, read):
    """With no age on the account, sp-1 (barn-1), archived, names the login. sp-9, live in barn-2, names nobody. Live
    rows in barn-1 and barn-2 each name the login and link sp-9, which barn-1 can't find. From barn-1, the tie falls on
    the barn-1 stand-in for sp-9, which is no live profile though the real sp-9 shares its id, so the person's own sp-1
    is read: its guardian is reached rather than the message held. From barn-2 the real sp-9 is read."""
    db = _login(_db())
    _profile(db, "sp-1", "barn-1", **_NAMES, **_ENDED)
    _profile(db, "sp-9", "barn-2")
    _row(db, "barn-1", **_NAMES, student_profile_id="sp-9")
    _row(db, "barn-2", **_NAMES, student_profile_id="sp-9")
    assert _read_from(db, asking) == read
