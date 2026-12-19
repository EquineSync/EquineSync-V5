"""#1587 PR 4: a verified guardian agrees to the Terms of Service and the Privacy Policy for a child's login, behind
IDENTITY_FEATURES=guardian_terms (with terms_prompt, which asks the guardian for themselves).

The lead's answers (#1587, comment 7797977793, on the proposal in 7797868362):
- The guardian agrees, signed in to their own account. Staff can't agree for them.
- A guardian counts by the rule that lets staff issue the child's login: an active link holding ACCOUNT_CREATION, not
  restricted, suspended or disputed for it (minor_safety.guardian_counts_for_login), unless they are a known minor
  (leasee_grants._known_minor; the lead, #1587 comment 7866281758).
- One row per guardian, child and pair of versions, held by a unique index, so a double press writes one.
- One agreement covers the child while the guardian who gave it still counts. If their link ends, the record stays as
  history and the child's remaining guardians who count are asked.
- It's a reminder for each child with a login and no agreement to the current versions, in every barn. It never holds
  anyone, and the child's own status stays "not asked".
- The child's export says that a guardian agreed, when and to which versions, without the guardian's address, email or
  account id. The guardian's own export has their full record.

Real app over a real MongoDB. Both clocks the rule reads are pinned to 15 Dec 2026: the day ages are read on
(minor_safety._today_utc) and the time links' dates are read against (guardian_terms._now), so a dated link here
counts or not whatever day the tests run.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timezone

import pytest

from core import account_lifecycle
from core import guardian_terms
from core import identity_duplicates
from core import minor_safety
from core import retention
from core import signup_requirements as rules
from core import terms_prompt
from core.auth import create_token

BARN, OTHER = "gt_barn", "gt_other_barn"
CURRENT = {"terms_version": rules.TERMS_VERSION, "privacy_version": rules.PRIVACY_VERSION}
ACCEPT = {"accept_terms": True, "accept_privacy": True, **CURRENT}
EARLIER = {"terms_version": "2026-01-01", "privacy_version": "2026-02-02"}
TEEN, CHILD, ADULT = "2010-05-01", "2018-05-01", "1985-01-01"   # on 15 Dec 2026: 16, 8, 41
ROUTE = "/api/me/guardian-terms"
NOT_LISTED = {"code": "guardian_terms_not_listed",
              "message": "This child isn't on your list. Reload the page to see the current list."}
HELD = (403, terms_prompt.HOLD_REFUSAL)


@pytest.fixture(autouse=True)
def _switches_off_and_a_fixed_day(monkeypatch):
    monkeypatch.delenv("IDENTITY_FEATURES", raising=False)
    monkeypatch.setattr(terms_prompt, "_LOGGED", set())
    monkeypatch.setattr(minor_safety, "_today_utc", lambda: date(2026, 12, 15))
    monkeypatch.setattr(guardian_terms, "_now", lambda: datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc))


@pytest.fixture
def earlier_versions(monkeypatch):
    """Terms 2026-01-01 and Privacy 2026-02-02 published before the current ones."""
    monkeypatch.setattr(rules, "PUBLISHED_TERMS_VERSIONS", ("2026-01-01", *rules.PUBLISHED_TERMS_VERSIONS))
    monkeypatch.setattr(rules, "PUBLISHED_PRIVACY_VERSIONS", ("2026-02-02", *rules.PUBLISHED_PRIVACY_VERSIONS))


def _on(monkeypatch, *more):
    monkeypatch.setenv("IDENTITY_FEATURES", ", ".join(["barn_staff_end", "terms_prompt", "guardian_terms", *more]))


def _barn(db, barn=BARN):
    if not db.barns.find_one({"id": barn}):
        db.barns.insert_one({"id": barn, "name": barn.replace("_", " ").title(), "status": "active",
                             "owner_user_id": "someone"})


def _person(db, uid, *, role="parent", barn=BARN, agreed=True, **extra):
    """An adult account, with its own agreement to the current versions unless ``agreed`` is False."""
    _barn(db, barn)
    row = {"id": uid, "email": f"{uid}@example.test", "full_name": uid.replace("_", " ").title(), "role": role,
           "barn_id": barn, "email_verified": True, "account_status": "active", "role_status": "active",
           "birthdate": ADULT, "minor_status": "adult", **extra}
    if agreed:
        row["signup_consent"] = {**CURRENT, "terms_accepted_at": "2026-12-01T00:00:00+00:00",
                                 "privacy_accepted_at": "2026-12-01T00:00:00+00:00", "ip": "198.51.100.1"}
    db.users.insert_one(row)
    return {"Authorization": f"Bearer {create_token(uid, role, barn)}"}


def _child(db, sid, name, *, barn=BARN, login=True, own_age=None, profile_age=None, **user_extra):
    """A rider profile and, with ``login``, the child's own login, as issue-login writes them: the profile's
    linked_user_id and the login's student_profile_id. Both record a 16-year-old's date of birth unless told otherwise."""
    _barn(db, barn)
    uid = f"u_{sid}"
    profile = {"birthdate": TEEN} if profile_age is None else profile_age
    db.student_profiles.insert_one({"id": sid, "barn_id": barn, "display_name": name, "status": "lesson_ready",
                                    "linked_user_id": uid if login else None, **profile})
    if login:
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": name, "role": "rider",
                             "barn_id": barn, "student_profile_id": sid, "email_verified": True,
                             "account_status": "active", "role_status": "active",
                             **({"birthdate": TEEN} if own_age is None else own_age), **user_extra})
    return uid


def _link(db, guardian, sid, *, barn=BARN, **change):
    row = {"id": f"gl_{guardian}_{sid}", "guardian_user_id": guardian, "student_profile_id": sid, "barn_id": barn,
           "status": "active", "authority_scopes": ["ACCOUNT_CREATION", "COMMUNICATION", "LESSON_PARTICIPATION"],
           "created_at": "2026-09-01T00:00:00+00:00", **change}
    db.guardian_links.insert_one({key: value for key, value in row.items() if value is not ...})
    return row["id"]


def _listed(client, headers):
    r = client.get(ROUTE, headers=headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["terms_version"], body["privacy_version"]) == (rules.TERMS_VERSION, rules.PRIVACY_VERSION)
    return body["items"]


def _agree(client, headers, sid, body=None):
    return client.post(f"{ROUTE}/{sid}", headers=headers, json=ACCEPT if body is None else body)


def _family(db):
    """parent_pat counts for Ava (16, her own login)."""
    headers = _person(db, "parent_pat")
    child = _child(db, "sp_ava", "Ava")
    _link(db, "parent_pat", "sp_ava")
    return headers, child


# ------------------------------------------------------------------ the switch

def test_the_switch_needs_the_prompt_too():
    assert guardian_terms.enabled({}) is False
    assert guardian_terms.enabled({"IDENTITY_FEATURES": "guardian_terms"}) is False
    assert guardian_terms.enabled({"IDENTITY_FEATURES": "terms_prompt"}) is False
    assert guardian_terms.enabled({"IDENTITY_FEATURES": "barn_staff_end, Terms_Prompt , GUARDIAN_TERMS"}) is True


@pytest.mark.parametrize("switches", [None, "barn_staff_end, terms_prompt", "barn_staff_end, guardian_terms"])
def test_without_both_switches_the_routes_are_not_found_and_nothing_is_written(client, isolated_app_database,
                                                                               monkeypatch, switches):
    if switches:
        monkeypatch.setenv("IDENTITY_FEATURES", switches)
    headers, _ = _family(isolated_app_database)
    assert client.get(ROUTE, headers=headers).status_code == 404
    assert _agree(client, headers, "sp_ava").status_code == 404
    assert isolated_app_database[guardian_terms.COLLECTION].count_documents({}) == 0


@pytest.mark.parametrize("switches", [None, "barn_staff_end, terms_prompt", "barn_staff_end, guardian_terms",
                                      "barn_staff_end, terms_prompt, guardian_terms"])
def test_the_account_read_says_so_only_while_both_switches_are_on(client, isolated_app_database, monkeypatch, switches):
    if switches:
        monkeypatch.setenv("IDENTITY_FEATURES", switches)
    headers, _ = _family(isolated_app_database)
    me = client.get("/api/auth/me", headers=headers).json()
    if switches and "guardian_terms" in switches and "terms_prompt" in switches:
        assert me["guardian_terms"] is True
    else:
        assert "guardian_terms" not in me
    # #2091: a person with no colors chosen is offered the choice; both flags come together when both apply.
    assert me["choose_look"] is True


# ------------------------------------------------------------------ who is asked, and for whom

def test_a_guardian_who_counts_is_asked_for_each_child_with_a_login(client, isolated_app_database, monkeypatch):
    _on(monkeypatch)
    headers, _ = _family(isolated_app_database)
    _child(isolated_app_database, "sp_ben", "Ben")
    _link(isolated_app_database, "parent_pat", "sp_ben")
    assert _listed(client, headers) == [{"student_profile_id": "sp_ava", "name": "Ava", "state": "none"},
                                        {"student_profile_id": "sp_ben", "name": "Ben", "state": "none"}]


@pytest.mark.parametrize("change", [
    {"authority_scopes": ["COMMUNICATION", "LESSON_PARTICIPATION"]},       # no ACCOUNT_CREATION
    {"authority_scopes": []},
    {"restricted_scopes": ["ACCOUNT_CREATION"]},
    {"restricted_workflows": ["account_creation"]},
    {"status": "revoked"},
    {"status": "pending"},
    {"suspended_at": "2026-12-01T00:00:00+00:00"},
    {"suspended": True},
    {"disputed": True},
    {"expires_at": "2026-12-01T00:00:00+00:00"},                           # ended before 15 Dec
    {"expires_at": "next spring"},                                          # can't be read
    {"barn_id": OTHER},                                                     # another barn's link
    {"barn_id": ...},                                                       # no barn, provenance unproven
], ids=lambda change: next(iter(change)) + "=" + str(next(iter(change.values()))))
def test_a_link_that_would_not_let_staff_issue_the_login_is_not_asked(client, isolated_app_database, monkeypatch,
                                                                       change):
    _on(monkeypatch)
    headers = _person(isolated_app_database, "parent_pat")
    _child(isolated_app_database, "sp_ava", "Ava")
    _link(isolated_app_database, "parent_pat", "sp_ava", **change)
    assert _listed(client, headers) == []
    r = _agree(client, headers, "sp_ava")
    assert (r.status_code, r.json()["detail"]) == (404, NOT_LISTED)
    assert isolated_app_database[guardian_terms.COLLECTION].count_documents({}) == 0


@pytest.mark.parametrize("change", [
    {"restricted_scopes": ["MEDIA_RELEASE"]},
    {"restricted_workflows": ["media_release"]},
    {"expires_at": "2027-06-01T00:00:00+00:00"},
    {"barn_id": ..., "migration_verified_barn_id": BARN},
])
def test_a_link_restricted_or_dated_for_something_else_still_counts(client, isolated_app_database, monkeypatch, change):
    """Point 2 is the issue-login rule, which reads only account creation's own restrictions."""
    _on(monkeypatch)
    headers = _person(isolated_app_database, "parent_pat")
    _child(isolated_app_database, "sp_ava", "Ava")
    _link(isolated_app_database, "parent_pat", "sp_ava", **change)
    assert [item["student_profile_id"] for item in _listed(client, headers)] == ["sp_ava"]


@pytest.mark.parametrize("child", [
    {"login": False},                                                      # a profile with no login
    {"own_age": {"birthdate": "2008-12-01", "minor_status": "minor_13_to_17"}},   # turned 18 on 1 Dec: asked herself
    {"own_age": {"minor_status": "adult"}, "profile_age": {"minor_status": "adult"}},
    {"own_age": {}, "profile_age": {}},                                    # no age anywhere: asked as an adult
    {"account_status": "deleted"},
])
def test_a_child_with_no_login_or_one_asked_for_itself_is_not_listed(client, isolated_app_database, monkeypatch, child):
    _on(monkeypatch)
    headers = _person(isolated_app_database, "parent_pat")
    _child(isolated_app_database, "sp_ava", "Ava", **child)
    _link(isolated_app_database, "parent_pat", "sp_ava")
    assert _listed(client, headers) == []
    assert _agree(client, headers, "sp_ava").status_code == 404


def test_a_login_that_points_at_no_account_is_not_listed(client, isolated_app_database, monkeypatch):
    _on(monkeypatch)
    headers = _person(isolated_app_database, "parent_pat")
    _child(isolated_app_database, "sp_ava", "Ava", login=False)
    isolated_app_database.student_profiles.update_one({"id": "sp_ava"}, {"$set": {"linked_user_id": "u_gone"}})
    _link(isolated_app_database, "parent_pat", "sp_ava")
    assert _listed(client, headers) == []


@pytest.mark.parametrize(("own_age", "profile_age"), [
    ({"birthdate": TEEN}, {"birthdate": TEEN}),
    ({"minor_status": "minor_13_to_17"}, {}),
    ({}, {"birthdate": TEEN}),                       # the age is only on the profile (#2090, point 9)
    ({}, {"minor_status": "minor_13_to_17"}),
    ({"birthdate": CHILD}, {"birthdate": CHILD}),    # under 13: not asked either, so their guardian is
])
def test_a_childs_login_is_read_by_the_age_rule_the_prompt_uses(client, isolated_app_database, monkeypatch, own_age,
                                                                 profile_age):
    _on(monkeypatch)
    headers = _person(isolated_app_database, "parent_pat")
    child = _child(isolated_app_database, "sp_ava", "Ava", own_age=own_age, profile_age=profile_age)
    _link(isolated_app_database, "parent_pat", "sp_ava")
    assert [item["student_profile_id"] for item in _listed(client, headers)] == ["sp_ava"]
    # The child is never asked for themselves.
    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {create_token(child, 'rider', BARN)}"}).json()
    assert me["terms_status"]["state"] == "not_asked"


def test_a_child_whose_age_cant_be_read_is_left_off_and_logged_once(client, isolated_app_database, monkeypatch, caplog):
    _on(monkeypatch)
    headers = _person(isolated_app_database, "parent_pat")
    _child(isolated_app_database, "sp_ava", "Ava", own_age={}, profile_age={"birthdate": TEEN})
    _link(isolated_app_database, "parent_pat", "sp_ava")

    async def unreachable(db, user):
        raise RuntimeError("profiles unreachable")
    monkeypatch.setattr(account_lifecycle, "find_linked_minor_profile", unreachable)
    with caplog.at_level(logging.WARNING, logger="core.guardian_terms"):
        assert _listed(client, headers) == []
        assert _listed(client, headers) == []
        assert _agree(client, headers, "sp_ava").status_code == 404
    warnings = [r for r in caplog.records if r.name == "core.guardian_terms"]
    assert len(warnings) == 1 and "u_sp_ava" in warnings[0].getMessage()


def test_children_are_listed_from_every_barn_not_only_the_one_signed_in_to(client, isolated_app_database, monkeypatch):
    """Pat is signed in to gt_barn and has no membership in the other barn, where Cal rides."""
    _on(monkeypatch)
    headers, _ = _family(isolated_app_database)
    _child(isolated_app_database, "sp_cal", "Cal", barn=OTHER)
    _link(isolated_app_database, "parent_pat", "sp_cal", barn=OTHER)
    assert [item["name"] for item in _listed(client, headers)] == ["Ava", "Cal"]
    assert _agree(client, headers, "sp_cal").status_code == 200
    assert [item["name"] for item in _listed(client, headers)] == ["Ava"]


def test_an_agreement_for_a_child_in_another_barn_is_audited_in_the_childs_barn(client, isolated_app_database,
                                                                               monkeypatch):
    """Pat is signed in to gt_barn; Cal rides in the other barn. gt_barn's audit readers don't see Cal."""
    _on(monkeypatch)
    headers, _ = _family(isolated_app_database)
    _child(isolated_app_database, "sp_cal", "Cal", barn=OTHER)
    _link(isolated_app_database, "parent_pat", "sp_cal", barn=OTHER)
    assert _agree(client, headers, "sp_cal").status_code == 200
    audit = isolated_app_database.audit_log.find_one({"action": "guardian.terms_accepted_for_child"}, {"_id": 0})
    assert (audit["resource_id"], audit["barn_id"]) == ("sp_cal", OTHER)
    assert isolated_app_database.audit_log.count_documents({"barn_id": BARN, "resource_id": "sp_cal"}) == 0


def test_staff_and_other_families_cannot_agree_for_a_child(client, isolated_app_database, monkeypatch):
    _on(monkeypatch)
    _family(isolated_app_database)
    owner = _person(isolated_app_database, "barn_owner_olly", role="barn_owner")
    isolated_app_database.barns.update_one({"id": BARN}, {"$set": {"owner_user_id": "barn_owner_olly"}})
    neighbour = _person(isolated_app_database, "parent_nia")
    _child(isolated_app_database, "sp_nell", "Nell")
    _link(isolated_app_database, "parent_nia", "sp_nell")
    for headers in (owner, neighbour):
        r = _agree(client, headers, "sp_ava")
        assert (r.status_code, r.json()["detail"]) == (404, NOT_LISTED)
    assert _listed(client, owner) == []
    assert isolated_app_database[guardian_terms.COLLECTION].count_documents({}) == 0


# ------------------------------------------------------------------ agreeing

def test_agreeing_records_one_row_and_leaves_the_childs_own_account_alone(client, isolated_app_database, monkeypatch):
    _on(monkeypatch)
    headers, child = _family(isolated_app_database)
    before = isolated_app_database.users.find_one({"id": child}, {"_id": 0})
    r = _agree(client, headers, "sp_ava")
    assert r.status_code == 200, r.text
    assert r.json()["items"] == []
    row = isolated_app_database[guardian_terms.COLLECTION].find_one({}, {"_id": 0})
    assert row.pop("id")
    at = row.pop("terms_accepted_at")
    assert at and row.pop("privacy_accepted_at") == at
    assert row == {"guardian_user_id": "parent_pat", "student_profile_id": "sp_ava", "child_user_id": child,
                   "barn_id": BARN, "guardian_link_id": "gl_parent_pat_sp_ava", **CURRENT, "versions_presented": True,
                   "source": "guardian_prompt", "prior_state": "none", "ip": "testclient"}
    assert isolated_app_database.users.find_one({"id": child}, {"_id": 0}) == before
    audit = isolated_app_database.audit_log.find_one({"action": "guardian.terms_accepted_for_child"}, {"_id": 0})
    assert audit["actor_user_id"] == "parent_pat" and audit["resource_id"] == "sp_ava"
    assert audit["metadata"] == {**CURRENT, "prior_state": "none"}
    assert _listed(client, headers) == []


def test_a_double_press_writes_one_row(client, isolated_app_database, monkeypatch):
    _on(monkeypatch)
    headers, _ = _family(isolated_app_database)
    assert _agree(client, headers, "sp_ava").status_code == 200
    second = _agree(client, headers, "sp_ava")
    assert second.status_code == 200 and second.json()["items"] == []
    assert isolated_app_database[guardian_terms.COLLECTION].count_documents({}) == 1
    assert isolated_app_database.audit_log.count_documents({"action": "guardian.terms_accepted_for_child"}) == 1


def test_the_unique_index_holds_one_row_per_guardian_child_and_versions(mongo_url, _require_mongo):
    """Built on a database of its own, so no index left from another run stands in for it."""
    import asyncio
    import uuid
    from motor.motor_asyncio import AsyncIOMotorClient
    from pymongo.errors import DuplicateKeyError
    from core.mongo import mongo_client_kwargs

    async def go():
        client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
        db = client["es_guardian_terms_test_" + uuid.uuid4().hex]
        try:
            await guardian_terms.ensure_indexes(db)
            indexes = await db[guardian_terms.COLLECTION].index_information()
            assert [spec["key"] for spec in indexes.values() if spec.get("unique")] == [
                [("guardian_user_id", 1), ("student_profile_id", 1), ("terms_version", 1), ("privacy_version", 1)]]
            row = {"guardian_user_id": "g", "student_profile_id": "s", **CURRENT}
            await db[guardian_terms.COLLECTION].insert_one({**row, "id": "one"})
            with pytest.raises(DuplicateKeyError):
                await db[guardian_terms.COLLECTION].insert_one({**row, "id": "two"})
            await db[guardian_terms.COLLECTION].insert_one({**row, "id": "three", "terms_version": "2026-01-01"})
        finally:
            await client.drop_database(db.name)
            client.close()
    asyncio.run(go())


def test_startup_builds_the_index():
    import ast
    from pathlib import Path
    from core import lifespan
    tree = ast.parse(Path(lifespan.__file__).read_text())
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Await) and isinstance(node.value, ast.Call)
             and ast.unparse(node.value.func) == "guardian_terms.ensure_indexes"]
    assert len(calls) == 1


def test_an_index_that_cant_be_made_is_logged_and_leaves_the_safeguarding_indexes_and_readiness_alone():
    """The real startup handler, with every dependency stubbed (test_dunning_test_environment's probe). The agreement
    store's index failing must not skip the safeguarding reports' indexes after it or fail the block readiness reads."""
    import asyncio
    from types import SimpleNamespace
    from .test_dunning_test_environment import _Probe

    async def fails(database):
        raise RuntimeError("synthetic guardian_terms index failure")

    async def go():
        probe = _Probe("true", False, core_modules={"guardian_terms": SimpleNamespace(ensure_indexes=fails)})
        try:
            await probe.start_handlers()
            assert ("safeguarding_reports", "create_index") in probe.db.operations
            assert ("minor_safety", True) in probe.index_results
            assert probe.runtime.snapshot()["index_blocks_failed"] == []
            assert len(probe.errors) == 1 and "guardian_terms" in probe.errors[0]
        finally:
            await probe.cleanup()
    asyncio.run(go())


def test_the_versions_shown_and_each_yes_are_checked_before_anything_is_written(client, isolated_app_database,
                                                                               monkeypatch, earlier_versions):
    _on(monkeypatch)
    headers, _ = _family(isolated_app_database)
    stale = _agree(client, headers, "sp_ava", {"accept_terms": True, "accept_privacy": True, **EARLIER})
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "legal_versions_changed"
    for body, missing in (({"accept_terms": True, **CURRENT}, ["accept_privacy"]),
                          ({"accept_terms": "true", "accept_privacy": 1, **CURRENT}, ["accept_terms", "accept_privacy"])):
        r = _agree(client, headers, "sp_ava", body)
        assert r.status_code == 422 and r.json()["detail"]["missing"] == missing
    assert isolated_app_database[guardian_terms.COLLECTION].count_documents({}) == 0


def test_a_held_guardian_agrees_for_themselves_first(client, isolated_app_database, monkeypatch):
    _on(monkeypatch, "terms_hold")
    headers = _person(isolated_app_database, "parent_pat", agreed=False)
    _child(isolated_app_database, "sp_ava", "Ava")
    _link(isolated_app_database, "parent_pat", "sp_ava")
    r = client.get(ROUTE, headers=headers)
    assert (r.status_code, r.json()["detail"]) == HELD
    r = _agree(client, headers, "sp_ava")
    assert (r.status_code, r.json()["detail"]) == HELD
    assert client.post("/api/auth/terms/accept", headers=headers, json=ACCEPT).status_code == 200
    assert [item["name"] for item in _listed(client, headers)] == ["Ava"]


# ------------------------------------------------------------------ who it covers, and for how long

def test_one_guardians_agreement_covers_the_child_for_the_others(client, isolated_app_database, monkeypatch):
    _on(monkeypatch)
    pat, _ = _family(isolated_app_database)
    quinn = _person(isolated_app_database, "parent_quinn")
    _link(isolated_app_database, "parent_quinn", "sp_ava")
    assert [item["name"] for item in _listed(client, quinn)] == ["Ava"]
    assert _agree(client, pat, "sp_ava").status_code == 200
    assert _listed(client, quinn) == []
    # Quinn can still agree from a page loaded before: a second record, kept for when Pat's link ends.
    assert _agree(client, quinn, "sp_ava").status_code == 200
    assert isolated_app_database[guardian_terms.COLLECTION].count_documents({"student_profile_id": "sp_ava"}) == 2


@pytest.mark.parametrize("ended", [{"status": "revoked"}, {"suspended": True}, {"restricted_workflows": ["account_creation"]},
                                   {"authority_scopes": ["COMMUNICATION"]}])
def test_when_the_agreeing_guardian_stops_counting_the_others_are_asked_and_the_record_stays(
        client, isolated_app_database, monkeypatch, ended):
    _on(monkeypatch)
    pat, _ = _family(isolated_app_database)
    quinn = _person(isolated_app_database, "parent_quinn")
    _link(isolated_app_database, "parent_quinn", "sp_ava")
    assert _agree(client, pat, "sp_ava").status_code == 200
    isolated_app_database.guardian_links.update_one({"id": "gl_parent_pat_sp_ava"}, {"$set": ended})
    assert _listed(client, quinn) == [{"student_profile_id": "sp_ava", "name": "Ava", "state": "none"}]
    assert _listed(client, pat) == []
    assert isolated_app_database[guardian_terms.COLLECTION].count_documents({"guardian_user_id": "parent_pat"}) == 1


# ------------------------------------------------------------------ a guardian who is a known minor

TEEN_AGE = {"birthdate": TEEN, "minor_status": "minor_13_to_17"}


def _known_minor_guardian(db, uid="sibling_sam", sid="sp_ava"):
    """A 16-year-old holding a link that would otherwise count for the child (the review of #2102, point 1)."""
    headers = _person(db, uid, **TEEN_AGE)
    _link(db, uid, sid)
    return headers


def test_a_guardian_who_is_a_known_minor_is_not_listed_and_cannot_agree(client, isolated_app_database, monkeypatch):
    """A known minor acts for nobody, a guardian link included (leasee_grants._known_minor; founder #1191 option C)."""
    _on(monkeypatch)
    _family(isolated_app_database)
    teen = _known_minor_guardian(isolated_app_database)
    assert _listed(client, teen) == []
    r = _agree(client, teen, "sp_ava")
    assert (r.status_code, r.json()["detail"]) == (404, NOT_LISTED)
    assert isolated_app_database[guardian_terms.COLLECTION].count_documents({}) == 0


def test_a_known_minors_record_covers_nothing_and_the_adult_is_still_asked(client, isolated_app_database, monkeypatch):
    _on(monkeypatch)
    pat, child = _family(isolated_app_database)
    _known_minor_guardian(isolated_app_database)
    isolated_app_database[guardian_terms.COLLECTION].insert_one({
        "id": "gta_sibling", "guardian_user_id": "sibling_sam", "student_profile_id": "sp_ava", "child_user_id": child,
        "barn_id": BARN, **CURRENT, "terms_accepted_at": "2026-12-10T00:00:00+00:00",
        "privacy_accepted_at": "2026-12-10T00:00:00+00:00", "source": "guardian_prompt", "prior_state": "none"})
    assert _listed(client, pat) == [{"student_profile_id": "sp_ava", "name": "Ava", "state": "none"}]


def test_a_guardian_known_as_a_minor_only_by_a_profile_of_their_own_doesnt_count(client, isolated_app_database,
                                                                                monkeypatch):
    """The app's reading, not the account's alone: a guardian whose account records no age, with a live profile of
    their own (its linked_user_id) recording a 16-year-old, is a known minor (leasee_grants._known_minor). Not listed,
    refused, and their row covers nothing (the review of the follow-up, point 2)."""
    _on(monkeypatch)
    pat, child = _family(isolated_app_database)
    teen = _person(isolated_app_database, "sibling_sam", birthdate=None, minor_status=None)
    isolated_app_database.student_profiles.insert_one({"id": "sp_sam", "barn_id": BARN, "display_name": "Sam",
                                                       "status": "lesson_ready", "linked_user_id": "sibling_sam",
                                                       "birthdate": TEEN})
    _link(isolated_app_database, "sibling_sam", "sp_ava")
    assert _listed(client, teen) == []
    r = _agree(client, teen, "sp_ava")
    assert (r.status_code, r.json()["detail"]) == (404, NOT_LISTED)
    isolated_app_database[guardian_terms.COLLECTION].insert_one({
        "id": "gta_sibling", "guardian_user_id": "sibling_sam", "student_profile_id": "sp_ava", "child_user_id": child,
        "barn_id": BARN, **CURRENT, "terms_accepted_at": "2026-12-10T00:00:00+00:00",
        "privacy_accepted_at": "2026-12-10T00:00:00+00:00", "source": "guardian_prompt", "prior_state": "none"})
    assert _listed(client, pat) == [{"student_profile_id": "sp_ava", "name": "Ava", "state": "none"}]


def test_each_guardians_age_is_read_once_per_request_not_once_per_child(client, isolated_app_database, monkeypatch):
    """The list reads every co-guardian of every child; a guardian of two children is one person, read once."""
    from core import leasee_grants
    _on(monkeypatch)
    pat, _ = _family(isolated_app_database)
    _person(isolated_app_database, "parent_quinn")
    _child(isolated_app_database, "sp_ben", "Ben")
    for guardian, sid in (("parent_quinn", "sp_ava"), ("parent_pat", "sp_ben"), ("parent_quinn", "sp_ben")):
        _link(isolated_app_database, guardian, sid)
    read, real = [], leasee_grants._known_minor

    async def counted(db, uid, barn_id):
        read.append(uid)
        return await real(db, uid, barn_id)
    monkeypatch.setattr(leasee_grants, "_known_minor", counted)
    assert [item["name"] for item in _listed(client, pat)] == ["Ava", "Ben"]
    assert sorted(read) == ["parent_pat", "parent_quinn"]


def test_a_guardian_whose_age_is_unknown_counts(client, isolated_app_database, monkeypatch):
    """Someone of unknown age may be an adult, as leasee_grants reads it: treating them as a minor would drop adults
    whose age simply isn't recorded (the lead, #1587 comment 7866281758)."""
    _on(monkeypatch)
    _child(isolated_app_database, "sp_ava", "Ava")
    headers = _person(isolated_app_database, "parent_unrecorded", birthdate=None, minor_status="unknown")
    _link(isolated_app_database, "parent_unrecorded", "sp_ava")
    assert [item["name"] for item in _listed(client, headers)] == ["Ava"]
    assert _agree(client, headers, "sp_ava").status_code == 200


def test_a_guardian_who_becomes_a_known_minor_after_agreeing_stops_covering_the_child(client, isolated_app_database,
                                                                                    monkeypatch):
    _on(monkeypatch)
    pat, _ = _family(isolated_app_database)
    quinn = _person(isolated_app_database, "parent_quinn")
    _link(isolated_app_database, "parent_quinn", "sp_ava")
    assert _agree(client, pat, "sp_ava").status_code == 200
    assert _listed(client, quinn) == []
    # Support corrects Pat's date of birth to a 16-year-old's: Pat's record stays, and covers nothing now.
    isolated_app_database.users.update_one({"id": "parent_pat"}, {"$set": TEEN_AGE})
    assert _listed(client, quinn) == [{"student_profile_id": "sp_ava", "name": "Ava", "state": "none"}]
    assert _listed(client, pat) == []
    assert isolated_app_database[guardian_terms.COLLECTION].count_documents({"guardian_user_id": "parent_pat"}) == 1


def test_a_record_from_a_guardian_of_the_same_name_elsewhere_does_not_cover_the_child(client, isolated_app_database,
                                                                                    monkeypatch):
    """Only a row for this child's profile counts, by a guardian whose link to this profile still counts."""
    _on(monkeypatch)
    pat, _ = _family(isolated_app_database)
    _child(isolated_app_database, "sp_ben", "Ben")
    _link(isolated_app_database, "parent_pat", "sp_ben")
    assert _agree(client, pat, "sp_ben").status_code == 200
    assert [item["name"] for item in _listed(client, pat)] == ["Ava"]


def test_a_new_version_asks_again(client, isolated_app_database, monkeypatch, earlier_versions):
    _on(monkeypatch)
    pat, child = _family(isolated_app_database)
    isolated_app_database[guardian_terms.COLLECTION].insert_one({
        "id": "gta_old", "guardian_user_id": "parent_pat", "student_profile_id": "sp_ava", "child_user_id": child,
        "barn_id": BARN, **EARLIER, "terms_accepted_at": "2026-03-01T00:00:00+00:00",
        "privacy_accepted_at": "2026-03-01T00:00:00+00:00"})
    assert _listed(client, pat) == [{"student_profile_id": "sp_ava", "name": "Ava", "state": "older",
                                     "agreed_terms_version": "2026-01-01", "agreed_privacy_version": "2026-02-02"}]
    assert _agree(client, pat, "sp_ava").status_code == 200
    newest = isolated_app_database[guardian_terms.COLLECTION].find_one({"terms_version": rules.TERMS_VERSION})
    assert newest["prior_state"] == "older"
    assert _listed(client, pat) == []


def test_an_older_record_by_a_guardian_who_no_longer_counts_reads_as_none(client, isolated_app_database, monkeypatch,
                                                                          earlier_versions):
    _on(monkeypatch)
    _person(isolated_app_database, "parent_pat")
    child = _child(isolated_app_database, "sp_ava", "Ava")
    _link(isolated_app_database, "parent_pat", "sp_ava", status="revoked")
    quinn = _person(isolated_app_database, "parent_quinn")
    _link(isolated_app_database, "parent_quinn", "sp_ava")
    isolated_app_database[guardian_terms.COLLECTION].insert_one({
        "id": "gta_old", "guardian_user_id": "parent_pat", "student_profile_id": "sp_ava", "child_user_id": child,
        "barn_id": BARN, **EARLIER, "terms_accepted_at": "2026-03-01T00:00:00+00:00",
        "privacy_accepted_at": "2026-03-01T00:00:00+00:00"})
    assert _listed(client, quinn) == [{"student_profile_id": "sp_ava", "name": "Ava", "state": "none"}]


# ------------------------------------------------------------------ exports and registers

def _export(client, headers):
    r = client.get("/api/account/export", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def test_the_guardian_export_has_the_full_record_and_the_childs_only_that_a_guardian_agreed(client,
                                                                                           isolated_app_database,
                                                                                           monkeypatch):
    _on(monkeypatch)
    pat, child = _family(isolated_app_database)
    assert _agree(client, pat, "sp_ava").status_code == 200
    row = isolated_app_database[guardian_terms.COLLECTION].find_one({}, {"_id": 0})
    given = _export(client, pat)
    assert given["guardian_terms_agreements_given"] == [row]
    assert given["guardian_terms_agreements_about_me"] == []
    about = _export(client, {"Authorization": f"Bearer {create_token(child, 'rider', BARN)}"})
    assert about["guardian_terms_agreements_about_me"] == [
        {**CURRENT, "agreed_at": row["terms_accepted_at"], "agreed_by": "a parent or guardian"}]
    assert about["guardian_terms_agreements_given"] == []
    text = str(about)
    for private in ("parent_pat", "testclient", "gl_parent_pat_sp_ava", row["id"]):
        assert private not in text
    assert about["cut_off"]["guardian_terms_agreements_about_me"] is False
    assert given["cut_off"]["guardian_terms_agreements_given"] is False
    # The file's own note names them when it has the sections (the lead's review of #2102).
    assert "agreements to the Terms you gave for a child or that a guardian gave for you" in given["note"] and "agreements to the Terms you gave for a child or that a guardian gave for you" in about["note"]


def test_with_the_switch_off_the_export_is_unchanged_unless_there_is_a_record(client, isolated_app_database,
                                                                              monkeypatch):
    pat, child = _family(isolated_app_database)
    body = _export(client, pat)
    assert "guardian_terms_agreements_given" not in body and "guardian_terms_agreements_about_me" not in body
    assert not any(key.startswith("guardian_terms") for key in body["cut_off"])
    assert "agreements to the Terms you gave for a child or that a guardian gave for you" not in body["note"]
    isolated_app_database[guardian_terms.COLLECTION].insert_one({
        "id": "gta_1", "guardian_user_id": "parent_pat", "student_profile_id": "sp_ava", "child_user_id": child,
        "barn_id": BARN, **CURRENT, "terms_accepted_at": "2026-12-10T00:00:00+00:00",
        "privacy_accepted_at": "2026-12-10T00:00:00+00:00", "ip": "198.51.100.7"})
    kept = _export(client, pat)
    assert len(kept["guardian_terms_agreements_given"]) == 1 and "agreements to the Terms you gave for a child or that a guardian gave for you" in kept["note"]
    about = _export(client, {"Authorization": f"Bearer {create_token(child, 'rider', BARN)}"})
    assert about["guardian_terms_agreements_about_me"] == [
        {**CURRENT, "agreed_at": "2026-12-10T00:00:00+00:00", "agreed_by": "a parent or guardian"}]


def test_the_record_is_in_the_duplicate_review_preview_and_no_clean_up_removes_it():
    """Nothing merges accounts in the product; the duplicate-account review's preview lists what refers to each
    account (core/identity_duplicates.IMPACT_REFERENCES). Deleting an account leaves the record, as it leaves a
    person's own agreement on their row."""
    refs = {(c, f) for c, f, _ in identity_duplicates.IMPACT_REFERENCES}
    assert {(guardian_terms.COLLECTION, "guardian_user_id"), (guardian_terms.COLLECTION, "child_user_id")} <= refs
    removable = set(retention.SOFT_DELETE_COLLECTIONS) | set(retention.DELETED_ACCOUNT_COLLECTIONS) | \
        set(retention.LEGAL_RECORD_COLLECTIONS)
    assert guardian_terms.COLLECTION not in removable
    assert guardian_terms.COLLECTION not in account_lifecycle.deletion_rows()


def test_deleting_either_account_and_the_later_clean_up_keep_the_record(monkeypatch):
    """The lead (point 3): deleting either account keeps the record, under the rule #2070 sets for a person's own
    agreement, which the 90-day clean-up of deleted accounts leaves where it is."""
    from datetime import datetime, timedelta, timezone
    from test_care_editor_recovery import run_db

    async def quiet(**kwargs):
        return None
    monkeypatch.setattr("core.audit.record", quiet)

    async def no_purge(db_, user_id, *, at):
        return {}
    monkeypatch.setattr("core.rider_health.purge_for_account", no_purge)
    past = (datetime.now(timezone.utc) - timedelta(days=retention.DELETED_ACCOUNT_PURGE_DAYS + 1)).isoformat()
    row = {"id": "gta_kept", "guardian_user_id": "dg-parent", "student_profile_id": "sp_kept", "child_user_id": "dg-child",
           "barn_id": "barn-dg", "guardian_link_id": "gl_kept", **CURRENT, "versions_presented": True,
           "terms_accepted_at": past, "privacy_accepted_at": past, "source": "guardian_prompt", "prior_state": "none",
           "ip": "203.0.113.9"}

    async def check(db):
        await db[guardian_terms.COLLECTION].insert_one(dict(row))
        for uid in ("dg-parent", "dg-child"):
            await db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": "Synthetic Person",
                                       "role": "rider", "barn_id": "barn-dg", "account_status": "active"})
            person = await db.users.find_one({"id": uid}, {"_id": 0})
            await account_lifecycle.anonymize_and_deactivate_user(db, person, performed_by=person)
            await db.users.update_one({"id": uid}, {"$set": {"deleted_at": past}})
        await retention.run_retention_job(db, apply=True, trigger="admin",
                                          actor={"id": "support-1", "role": "super_admin", "full_name": "Support"})
        assert await db.users.count_documents({"retention_purged_at": {"$exists": True}}) == 2
        assert await db[guardian_terms.COLLECTION].find_one({}, {"_id": 0}) == row
    run_db(check)
