"""Turning 18 must not end a parent's access: PR 1 (#1672, the Care and Safety lead's 7907057020 and 8019522190).

Product decision of 21 December 2026: when a rider turns 18, a guardian no longer has to be part of electronic messages
between the rider and the trainer, and nothing else changes until the rider takes over the billing. 24 December: the
rider can't end a parent's access before then, and a barn manager can still end a link by hand.

The pins here are the ones no older test file holds: the guardian's own account deletion, the manager's revoke route
on a link an earlier version made "continuing", the notices before the birthday (written first, the stage marked
last, each under a fixed id), and the words that went. Real MongoDB."""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from core import account_lifecycle, adulthood
from test_adulthood_transition import TODAY, _born, _case, _notices, _seed, on  # noqa: F401  (the switch fixture)
from test_care_editor_recovery import run_db
import test_rider_assessment_family as fixtures
from test_assessment_correction_completion import MANAGER

db = fixtures.db          # the rider-assessment family's fixtures, for the revoke route
family = fixtures.family

ADULT_BORN = (date.today() - timedelta(days=30 * 365)).isoformat()
MINOR_BORN = (date.today() - timedelta(days=15 * 365)).isoformat()
PARENT = {"id": "par-only", "role": "parent", "email": "par-only@example.test", "barn_id": "barn-1"}


# --- the guardian's own account deletion ------------------------------------------------------------------------------

def test_a_parent_whose_only_ward_is_an_adult_can_delete_their_account():
    """An adult's link is kept now, but an adult needs no guardian, so it doesn't hold up the parent's deletion (which
    still ends it). The only guardian of a minor is still asked for a co-guardian first."""
    async def check(db):
        await db.student_profiles.insert_one({"id": "sp-adult", "barn_id": "barn-1", "birthdate": ADULT_BORN,
                                              "minor_status": "adult"})
        await db.guardian_links.insert_one({"id": "gl-adult", "student_profile_id": "sp-adult", "barn_id": "barn-1",
                                            "guardian_user_id": PARENT["id"], "status": "active"})
        assert (await account_lifecycle.deletion_gate(db, PARENT))["decision"] == "allow"
        await db.student_profiles.insert_one({"id": "sp-minor", "barn_id": "barn-1", "birthdate": MINOR_BORN,
                                              "minor_status": "minor_13_to_17"})
        await db.guardian_links.insert_one({"id": "gl-minor", "student_profile_id": "sp-minor", "barn_id": "barn-1",
                                            "guardian_user_id": PARENT["id"], "status": "active"})
        gate = await account_lifecycle.deletion_gate(db, PARENT)
        assert (gate["decision"], gate["reason_code"]) == ("block", account_lifecycle.REASON_SOLE_GUARDIAN)
    run_db(check)


def test_a_link_to_a_profile_that_cant_be_found_still_counts_at_deletion():
    async def check(db):
        await db.guardian_links.insert_one({"id": "gl-gone", "student_profile_id": "sp-gone", "barn_id": "barn-1",
                                            "guardian_user_id": PARENT["id"], "status": "active"})
        gate = await account_lifecycle.deletion_gate(db, PARENT)
        assert gate["reason_code"] == account_lifecycle.REASON_SOLE_GUARDIAN
    run_db(check)


# --- a barn manager still ends a link by hand ------------------------------------------------------------------------

def test_a_barn_manager_can_still_end_a_continuing_link_by_hand(client, family):
    """8019522190 point 3: removing the rider's route doesn't take the manager's with it."""
    continuing = {"status": "continuing", "authority_scopes": [], "continuation": {"billing": True}}
    family.guardian_links.update_one({"id": "gl"}, {"$set": continuing})
    resp = client.post("/api/student-profiles/s_minor/guardian-links/gl/revoke", headers=fixtures.fh(MANAGER),
                       json={"reason": "Synthetic relationship ended"})
    assert resp.status_code == 200, resp.text
    link = family.guardian_links.find_one({"id": "gl"}, {"_id": 0})
    assert link["status"] == "revoked" and link["revoked_by_user_id"] == MANAGER


# --- the notices before the birthday (7904498756) --------------------------------------------------------------------

async def _own(db, user_id, event):
    """This person's own notices of the event: not a guardian's routed copy of a minor's (in_app_notices, C47)."""
    return [n for n in await _notices(db, user_id, event) if not n.get("guardian_copy_for")]


def test_a_stage_left_half_sent_is_finished_by_the_next_sweep_and_nobody_is_told_twice(on, monkeypatch):  # noqa: F811
    async def check(db):
        await _seed(db, born=_born(20))
        real = adulthood._notify
        sent = []

        async def stops_after_the_first(*args, **kwargs):
            if sent:
                raise RuntimeError("synthetic: the process stopped")
            sent.append(kwargs.get("event_type"))
            return await real(*args, **kwargs)
        monkeypatch.setattr(adulthood, "_notify", stops_after_the_first)
        assert (await adulthood.sweep(db, today=TODAY))["failed"] == 1
        assert "d30" not in ((await _case(db)) or {}).get("notices", {}), "the stage is marked only after the last"
        monkeypatch.setattr(adulthood, "_notify", real)
        await adulthood.sweep(db, today=TODAY)
        assert set((await _case(db))["notices"]) == {"d30"}
        for uid in ("g-a", "g-b", "u-rider"):
            assert len(await _own(db, uid, "adulthood_notice_30")) == 1, uid
    run_db(check)


def test_two_sweeps_at_once_write_one_notice_each(on):  # noqa: F811
    async def check(db):
        await _seed(db, born=_born(20))
        await db.notifications.create_index("id", unique=True)   # as the app's startup makes it (core/lifespan.py)
        profile = await db.student_profiles.find_one({"id": "sp1"}, {"_id": 0})
        case = await adulthood.open_case(db, profile, today=TODAY)
        stages = await asyncio.gather(adulthood._send_due_notice(db, case, today=TODAY),
                                      adulthood._send_due_notice(db, case, today=TODAY))
        assert sorted(stages, key=str) == [30, None], "one of them marks the stage"
        for uid in ("g-a", "g-b", "u-rider"):
            [note] = await _own(db, uid, "adulthood_notice_30")
            assert note["id"] == adulthood.notice_id(case["id"], "adulthood_notice_30", uid)
    run_db(check)


def test_a_notice_written_before_the_fixed_ids_still_counts(on):  # noqa: F811
    async def check(db):
        await _seed(db, born=_born(20))
        case = await adulthood.open_case(db, await db.student_profiles.find_one({"id": "sp1"}, {"_id": 0}), today=TODAY)
        await db.notifications.insert_one({"id": "legacy-1", "user_id": "g-a", "event_id": case["id"],
                                           "event_type": "adulthood_notice_30", "category": "adulthood_transition"})
        await adulthood._send_due_notice(db, case, today=TODAY)
        assert [n["id"] for n in await _own(db, "g-a", "adulthood_notice_30")] == ["legacy-1"]
    run_db(check)


def test_the_notices_before_the_birthday_say_what_changes_and_that_access_doesnt_end(on):  # noqa: F811
    async def check(db):
        await _seed(db, born=_born(20))
        await adulthood.sweep(db, today=TODAY)
        day = (TODAY + timedelta(days=20)).isoformat()
        [guardian] = await _own(db, "g-a", "adulthood_notice_30")
        assert (guardian["title"], guardian["summary"]) == (
            "Adulthood in 20 days", f"On {day} this rider reaches adulthood, and messages to them no longer copy a "
                                    "guardian. Guardian access doesn't end at 18.")
        [rider] = await _own(db, "u-rider", "adulthood_notice_30")
        assert rider["summary"] == (f"On {day} your account becomes an adult account, and messages to you no longer "
                                    "copy a guardian. Guardian access doesn't end at 18.")
    run_db(check)


# --- the words that went (8019522190 point 2) ----------------------------------------------------------------------

def test_no_words_say_the_rider_can_end_a_parents_access_or_that_it_ends_at_18():
    backend = Path(__file__).resolve().parents[1]
    for rel in ("core/adulthood.py", "core/barn_age_corrections.py", "core/birthdate_corrections.py",
                "routes/adulthood.py"):
        text = (backend / rel).read_text()
        for gone in ("end it at any time", "end that at any time", "You can end", "The rider can end",
                     "Guardian access ends", "Guardian access then ends", "access ends as it does at 18",
                     "chooses to continue", "Your continued access", "billing arrangement(s) still name"):
            assert gone not in text, (rel, gone)
    assert "guardian-continuations/{link_id}/end" not in (backend / "routes/adulthood.py").read_text()


def test_a_completed_case_never_ends_a_link_whatever_its_stored_continuations_say(on):  # noqa: F811
    async def check(db):
        await _seed(db, born=_born(-1))
        case = await adulthood.open_case(db, await db.student_profiles.find_one({"id": "sp1"}, {"_id": 0}), today=TODAY)
        await db.adulthood_transitions.update_one({"id": case["id"]}, {"$set": {"continuations": {
            "gl-a": {"billing": True, "horse_care": False}, "gl-b": {"billing": False, "horse_care": False}}}})
        stamp = datetime.now(timezone.utc).isoformat()
        assert await adulthood.complete(db, case["id"], today=TODAY)
        links = {link["id"]: link["status"] for link in await db.guardian_links.find({}).to_list(10)}
        assert links == {"gl-a": "active", "gl-b": "active"}
        assert await db.guardian_links.count_documents({"updated_at": {"$gte": stamp}}) == 0, "no link was written"
    run_db(check)


def test_a_guardian_a_protected_report_withholds_is_not_told_at_completion(on, monkeypatch):  # noqa: F811
    async def check(db):
        await _seed(db, born=_born(-1))
        case = await adulthood.open_case(db, await db.student_profiles.find_one({"id": "sp1"}, {"_id": 0}), today=TODAY)

        async def withheld(_db, _profile):
            return {"g-b"}
        monkeypatch.setattr(adulthood, "_withheld_for", withheld)
        assert await adulthood.complete(db, case["id"], today=TODAY)
        assert await _notices(db, "g-a", "adulthood_completed") and not await _notices(db, "g-b", "adulthood_completed")
        assert (await db.guardian_links.find_one({"id": "gl-b"}))["status"] == "active", "withheld, not ended"
    run_db(check)
