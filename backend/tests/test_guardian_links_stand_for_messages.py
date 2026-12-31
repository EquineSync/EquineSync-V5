"""G-153: a guardian is reached for a minor only while their own link to the minor's student profile stands.

core/minor_communication's resolver took every guardian whose link row said "active". Each guardian's rows for the
student, in any barn, are now judged by the rule care_item_instructions.guardian_stands_for_minor applies
(core/minor_safety.guardians_who_stand): a row that is suspended, disputed or restricted outweighs a clean one, more
than 50 rows are refused, and one row must stand (proven to the barn, active, unexpired, an expiry that can be read,
authority granted, nothing restricted). Messages ask COMMUNICATION; an adult ward's list, a minor's lists and the
notices that reach a horse's owner side ask no scope, and missing_ages reads the guardians as recorded. The
communication gate on POST /api/messages and a correction's check of the current guardians read the same rule.

The teen (teen-1, 13 to 17) has two guardians: aunt-1, whose link stands, and gran-1, whose link each case refuses.
Two real writers: a trainer's POST /api/messages, and a farrier's send about a horse the teen owns, where the
teen's guardians are offered in the teen's place. No database: test_minor_messaging_rules' in-memory harness,
with C47 in effect.

A testimonial consent reads the guardian's media-release links instead, not the message list: authorizing asks the
MEDIA_RELEASE scope, and seeing, declining or revoking, which only stop something, ask none, so a restriction for
another scope leaves the guardian able to take it down. Each guardian's rows are still judged together.
"""
from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional

import pytest
from fastapi import HTTPException

import test_provider_kyc_eligibility as harness
from core import guardian_lists
from core import incident_owner_notices
from core import message_corrections as corrections
from core import minor_communication as mc
from core import provider_messaging as pm
from core import testimonial_consents
from core import turnout_approvals
from test_minor_messaging_rules import _ACCOUNTS, TRAINER, _db, _messages_client

FARRIER = {"id": "farrier-1", "role": "farrier", "barn_id": "barn-1", "full_name": "Fern", "account_status": "active"}
AUNT = {"id": "aunt-1", "role": "parent", "barn_id": "barn-1", "full_name": "aunt-1", "account_status": "active"}
GRAN = {"id": "gran-1", "role": "parent", "barn_id": "barn-1", "full_name": "gran-1", "account_status": "active"}
GRAN_LINK = {"id": "gl-g", "barn_id": "barn-1", "student_profile_id": "sp-teen", "guardian_user_id": "gran-1",
             "status": "active", "authority_scopes": ["COMMUNICATION"], "version": 1}

# Each refusal: the change to gran-1's own row, and a second row of theirs for the same student in another barn.
REFUSALS: Dict[str, tuple] = {
    "expired": ({"expires_at": "2020-01-01T00:00:00+00:00"}, None),
    "restricted_for_messages": ({"restricted_scopes": ["COMMUNICATION"]}, None),
    "restricted_for_billing_only": ({"restricted_scopes": ["BILLING_PAYMENT"]}, None),
    "an_expiry_that_cannot_be_read": ({"expires_at": "soon"}, None),
    "no_communication_granted": ({"authority_scopes": ["BILLING_PAYMENT"]}, None),
    "suspended_in_another_barn": ({}, {"suspended": True}),
    "disputed_in_another_barn": ({}, {"disputed": True}),
}
# The refusals the gate in front of POST /api/messages did not read before G-153: it read this barn's rows only and
# refused a restriction only for messaging (minor_communication_gate itself read the link's status only).
UNSEEN_BY_THE_COMMUNICATION_GATE = ("restricted_for_billing_only", "suspended_in_another_barn",
                                    "disputed_in_another_barn")


def _cursor_rows(self):
    async def rows():
        for row in await self.to_list(None):
            yield row
    return rows()


@pytest.fixture(autouse=True)
def _c47_in_effect_and_quiet(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")

    async def record(**_kwargs):
        return None

    monkeypatch.setattr("core.audit.record", record)
    # recipients_for_horse reads the barn's staff with ``async for``; the harness cursor gives only to_list.
    monkeypatch.setattr(harness._Cursor, "__aiter__", _cursor_rows, raising=False)


def _world(refusal: Optional[str] = None, *, gran_link: Optional[Dict[str, Any]] = None):
    db = _db()
    db.users.rows += [dict(FARRIER), dict(AUNT), dict(GRAN)]
    db.users.rows += [{"id": uid, "role": role, "barn_id": "barn-1", "full_name": uid, "account_status": "active"}
                      for uid, role in _ACCOUNTS if uid not in {u["id"] for u in db.users.rows}]
    db.barns.rows.append({"id": "barn-1", "status": "active"})
    db.horses.rows.append({"id": "h1", "barn_id": "barn-1", "name": "Comet", "owner_user_ids": ["teen-1"]})
    db.horse_provider_assignments.rows.append({"id": "g1", "status": "active", "provider_user_id": "farrier-1",
                                               "horse_id": "h1", "barn_id": "barn-1", "category": "farrier"})
    link = dict(gran_link or GRAN_LINK)
    if refusal:
        change, other_barn = REFUSALS[refusal]
        link.update(change)
        if other_barn:
            db.guardian_links.rows.append({**GRAN_LINK, "id": "gl-g2", "barn_id": "barn-2", **other_barn})
    db.guardian_links.rows.append(link)
    return db


def _refuse_aunt(db, change: Dict[str, Any]) -> None:
    for row in db.guardian_links.rows:
        if row["id"] == "gl-4":
            row.update(change)


def _trainer_writes_to_the_teen(db):
    """The trainer writes to the teen, naming the guardian the contact preview offers (aunt-1)."""
    return _messages_client(db, TRAINER).post("/api/messages", json={
        "to_user_id": "teen-1", "subject": "Show entry", "body": "Entries close Friday",
        "participant_user_ids": ["teen-1", "aunt-1"], "guardian_user_ids": ["aunt-1"], "student_profile_id": "sp-teen"})


def _offered_to_the_farrier(db) -> List[str]:
    return asyncio.run(pm.recipients_for_horse(db, FARRIER, "h1"))["recipient_ids"]


def _farrier_sends_to(db, uid: str):
    """The farrier's send about the teen's horse to ``uid``: (status, detail), or ("sent", the stored addressee)."""
    try:
        sent = asyncio.run(pm.send_provider_message(db, FARRIER, horse_id="h1", to_user_id=uid, subject="Shoe",
                                                    body="Lost a shoe", request=None, new_id=lambda: "pm-new"))
    except HTTPException as refused:
        return refused.status_code, refused.detail
    return "sent", sent.get("to_user_id")


NOT_OFFERED = (403, "You can write only to this horse's owner, trainer, or the barn's admin and managers.")


# ---- the copies: a guardian whose link doesn't stand is not reached, one whose link stands still is

@pytest.mark.parametrize("refusal", sorted(REFUSALS))
def test_a_trainers_message_to_the_teen_copies_only_the_guardian_whose_link_stands(refusal):
    db = _world(refusal)
    answer = _trainer_writes_to_the_teen(db)
    assert answer.status_code == 200, answer.text
    row = db.messages.rows[0]
    assert (row["guardian_user_ids"], row["participant_user_ids"]) == (["aunt-1"], ["teen-1", "aunt-1"]), refusal
    assert row["minor_recipient_policy"]["guardian_copies_added"] == [], refusal


@pytest.mark.parametrize("refusal", sorted(REFUSALS))
def test_a_farrier_is_offered_only_the_guardian_whose_link_stands_and_cannot_write_to_the_other(refusal):
    db = _world(refusal)
    offered = _offered_to_the_farrier(db)
    assert ("aunt-1" in offered, "gran-1" in offered, "teen-1" in offered) == (True, False, False), (refusal, offered)
    assert _farrier_sends_to(db, "gran-1") == NOT_OFFERED, refusal
    assert [m.get("to_user_id") for m in db.messages.rows] == [], refusal


def test_with_both_links_standing_both_guardians_are_copied_and_offered():
    db = _world()
    assert _trainer_writes_to_the_teen(db).status_code == 200
    assert db.messages.rows[0]["guardian_user_ids"] == ["aunt-1", "gran-1"]
    offered = _offered_to_the_farrier(db)
    assert ("aunt-1" in offered, "gran-1" in offered) == (True, True)
    assert _farrier_sends_to(db, "gran-1") == ("sent", "gran-1")



# ---- a guardian withheld from the teen stays off a message that names them, whether or not their own link stands

def _gran_withheld_from_the_teen(monkeypatch):
    async def withheld(_db, student_profile_id):
        return {"gran-1"} if student_profile_id == "sp-teen" else set()
    monkeypatch.setattr("core.safeguarding.guardian_notice_exceptions", withheld)


@pytest.mark.parametrize("refusal", [None, *sorted(REFUSALS)])
def test_a_guardian_withheld_from_the_teen_stays_off_a_message_that_names_them_whether_or_not_their_link_stands(
        refusal, monkeypatch):
    _gran_withheld_from_the_teen(monkeypatch)
    db = _world(refusal)
    answer = _messages_client(db, TRAINER).post("/api/messages", json={
        "to_user_id": "teen-1", "subject": "Show entry", "body": "Entries close Friday",
        "participant_user_ids": ["teen-1", "aunt-1", "gran-1"], "guardian_user_ids": ["aunt-1"],
        "student_profile_id": "sp-teen"})
    assert answer.status_code == 200, (refusal, answer.text)
    row = db.messages.rows[0]
    assert (row["guardian_user_ids"], row["participant_user_ids"]) == (["aunt-1"], ["teen-1", "aunt-1"]), refusal


@pytest.mark.parametrize("refusal", [None, *sorted(REFUSALS)])
def test_a_guardian_withheld_from_the_teen_stays_off_a_written_list_that_names_them_whether_or_not_their_link_stands(
        refusal, monkeypatch):
    _gran_withheld_from_the_teen(monkeypatch)
    db = _world(refusal)
    resolved = asyncio.run(mc.resolve_minor_recipients(db, barn_id="barn-1", user_ids=["teen-1", "gran-1"]))
    ids, _policy = mc.apply_recipient_list_rules(["teen-1", "gran-1"], resolved, drop_withheld_guardians=True)
    assert "gran-1" not in ids, (refusal, ids)

# ---- none left: the teen is never reached alone

@pytest.mark.parametrize("refusal", UNSEEN_BY_THE_COMMUNICATION_GATE)
def test_with_every_guardian_refused_a_trainers_message_to_the_teen_is_refused_and_nothing_is_stored(refusal):
    db = _world(refusal)
    change, other_barn = REFUSALS[refusal]
    _refuse_aunt(db, change)
    if other_barn:
        db.guardian_links.rows.append({**GRAN_LINK, "id": "gl-4b", "guardian_user_id": "aunt-1", "barn_id": "barn-2",
                                       **other_barn})
    answer = _trainer_writes_to_the_teen(db)
    assert (answer.status_code, db.messages.rows) == (403, []), (refusal, answer.text)


def test_with_every_guardian_refused_the_farrier_is_offered_no_one_of_the_teens_family():
    db = _world("restricted_for_billing_only")
    _refuse_aunt(db, {"restricted_scopes": ["BILLING_PAYMENT"]})
    offered = _offered_to_the_farrier(db)
    assert not {"teen-1", "aunt-1", "gran-1"} & set(offered), offered
    assert _farrier_sends_to(db, "aunt-1") == NOT_OFFERED
    assert db.messages.rows == []


# ---- the rows: more than can be read is refused, and a full read doesn't cost another guardian their place

def test_more_than_fifty_rows_for_one_guardian_refuses_that_guardian_only():
    db = _world()
    db.guardian_links.rows += [{**GRAN_LINK, "id": f"gl-g-{n}"} for n in range(50)]
    (teen,) = asyncio.run(mc.resolve_minor_recipients(db, barn_id="barn-1", user_ids=["teen-1"]))
    assert teen["guardian_user_ids"] == ["aunt-1"]


def test_a_guardian_with_many_rows_doesnt_push_the_other_guardians_rows_out_of_the_read():
    db = _world()
    # gran-1's rows in another barn come first and fill the one read for both guardians (two times 51), so
    # aunt-1's row is read on its own.
    db.guardian_links.rows[:0] = [{**GRAN_LINK, "id": f"gl-g-{n}", "barn_id": "barn-2"} for n in range(102)]
    (teen,) = asyncio.run(mc.resolve_minor_recipients(db, barn_id="barn-1", user_ids=["teen-1"]))
    assert teen["guardian_user_ids"] == ["aunt-1"]


# ---- the two gates

@pytest.mark.parametrize("refusal", sorted(REFUSALS))
def test_the_communication_gate_wants_a_guardian_whose_link_stands(refusal):
    db = _world(refusal)
    gate = asyncio.run(mc.message_minor_communication_gate(db=db, actor_user=TRAINER, message={
        "to_user_id": "teen-1", "participant_user_ids": ["teen-1", "gran-1"], "guardian_user_ids": ["gran-1"],
        "student_profile_id": "sp-teen"}))
    assert (gate["decision"], gate["required_guardian_user_ids"]) == ("require_guardian", ["aunt-1"]), refusal


@pytest.mark.parametrize("refusal", sorted(REFUSALS))
def test_the_last_guardian_whose_link_stands_cannot_be_removed_while_one_whose_link_doesnt_remains(refusal):
    db = _world(refusal)
    (profile,) = [p for p in db.student_profiles.rows if p["id"] == "sp-teen"]
    gate = mc.minor_communication_gate(
        actor_user=TRAINER, students=[profile], guardian_links=db.guardian_links.rows,
        message={"guardian_user_ids": ["aunt-1", "gran-1"], "remove_user_id": "aunt-1"},
        participants=["teen-1", "aunt-1", "gran-1"], action=mc.ACTION_REMOVE_PARTICIPANT)
    assert (gate["decision"], gate["reason_code"]) == ("block", mc.REASON_LAST_GUARDIAN_REMOVAL_BLOCKED), refusal


@pytest.mark.parametrize("refusal", sorted(REFUSALS))
def test_a_correction_counts_as_current_only_the_guardians_whose_links_stand(refusal):
    db = _world(refusal)
    current = asyncio.run(corrections._current_guardians(db, "barn-1", [], {"student_profile_id": "sp-teen"}))
    assert current == {"aunt-1"}, refusal


# ---- an adult ward: the same check, no scope asked

def _ward_world(change: Dict[str, Any]):
    db = _world()
    db.guardian_links.rows.append({"id": "gl-w", "barn_id": "barn-1", "student_profile_id": "sp-adult",
                                   "guardian_user_id": "aunt-1", "status": "active",
                                   "authority_scopes": ["COMMUNICATION", "BILLING_PAYMENT"], "version": 1, **change})
    return db


def _list_owner_status(db) -> Any:
    try:
        return asyncio.run(guardian_lists.list_owner(db, dict(AUNT), "grown-1", write=False))["id"]
    except HTTPException as refused:
        return refused.status_code


def test_an_adult_wards_guardian_whose_kept_link_expired_no_longer_reads_their_lists():
    db = _ward_world({"expires_at": "2020-01-01T00:00:00+00:00"})
    (ward,) = asyncio.run(mc.resolve_adult_wards(db, barn_id="barn-1", user_ids=["grown-1"]))
    assert (ward["adult_ward"], ward["guardian_user_ids"]) == (True, [])
    assert _list_owner_status(db) == 403


def test_an_adult_wards_kept_link_needs_no_communication_grant():
    db = _ward_world({"authority_scopes": ["BILLING_PAYMENT"]})
    (ward,) = asyncio.run(mc.resolve_adult_wards(db, barn_id="barn-1", user_ids=["grown-1"]))
    assert ward["guardian_user_ids"] == ["aunt-1"]
    assert _list_owner_status(db) == "grown-1"


# ---- a stop action: who may revoke a testimonial consent

REVOKES = {
    "restricted_for_billing_only": ({"restricted_scopes": ["BILLING_PAYMENT"]}, "revoked"),
    "restricted_for_messages": ({"restricted_scopes": ["COMMUNICATION"]}, "revoked"),
    "expired": ({"expires_at": "2020-01-01T00:00:00+00:00"}, 404),
    "restricted_for_the_media_release_scope": ({"restricted_scopes": ["MEDIA_RELEASE"]}, "revoked"),
    "restricted_from_the_media_release_workflow": ({"restricted_workflows": ["media_release"]}, 404),
    "no_authority_at_all": ({"authority_scopes": []}, 404),
}


@pytest.mark.parametrize("case", sorted(REVOKES))
def test_who_may_revoke_a_testimonial_consent_is_read_from_the_media_release_links(case):
    change, expected = REVOKES[case]
    db = _world(gran_link={**GRAN_LINK, **change})
    db.testimonial_consents.rows.append({"id": "tc-1", "subject_user_id": "teen-1", "status": "active", "version": 1})
    try:
        answer = asyncio.run(testimonial_consents.revoke(db, dict(GRAN), "tc-1", reason=None))["status"]
    except HTTPException as refused:
        answer = refused.status_code
    assert answer == expected, case


def _requested_consent(db) -> Dict[str, Any]:
    row = {"id": "tc-1", "subject_user_id": "teen-1", "status": "requested", "version": 1,
           "testimonial": "Comet is a star.", "media": ["quote"], "channels": ["site"], "ends_on": None}
    row["terms_hash"] = testimonial_consents.terms_hash(row)
    db.testimonial_consents.rows.append(row)
    return row


def _gran_authorizes(db, row):
    """Who the stored authorization names after gran-1 signs, or the status code that refused it."""
    try:
        out = asyncio.run(testimonial_consents.sign(db, dict(GRAN), row["id"], terms=row["terms_hash"],
                                                    typed_name="Gran"))
    except HTTPException as refused:
        return refused.status_code
    return (out.get("your_mark") or {}).get("by")


def _gran_revokes(db, row):
    try:
        return asyncio.run(testimonial_consents.revoke(db, dict(GRAN), row["id"], reason=None))["status"]
    except HTTPException as refused:
        return refused.status_code


AUTHORIZES = {
    "media_release_only": ({"authority_scopes": ["MEDIA_RELEASE"]}, "gran-1"),
    "restricted_for_billing_only": ({"authority_scopes": ["MEDIA_RELEASE"], "restricted_scopes": ["BILLING_PAYMENT"]},
                                    "gran-1"),
    "restricted_for_messages": ({"authority_scopes": ["MEDIA_RELEASE", "COMMUNICATION"],
                                 "restricted_scopes": ["COMMUNICATION"]}, "gran-1"),
    "restricted_for_the_media_release_scope": ({"authority_scopes": ["MEDIA_RELEASE"],
                                                "restricted_scopes": ["MEDIA_RELEASE"]}, 403),
    "no_media_release_granted": ({"authority_scopes": ["COMMUNICATION"]}, 403),
}


@pytest.mark.parametrize("case", sorted(AUTHORIZES))
def test_who_may_authorize_a_testimonial_consent_is_read_from_the_media_release_links(case):
    change, expected = AUTHORIZES[case]
    db = _world(gran_link={**GRAN_LINK, **change})
    assert _gran_authorizes(db, _requested_consent(db)) == expected, case


# A second row of gran-1's for the teen, beside a clean one granting MEDIA_RELEASE: what gran-1's authorizing,
# then revoking, give. A row that blocks media release outweighs the clean one; one restricted for the
# MEDIA_RELEASE scope stops authorizing only; one restricted for another scope stops neither.
DUPLICATES = {
    "disputed_here": ({"barn_id": "barn-1", "disputed": True}, (404, 404)),
    "disputed_in_another_barn": ({"barn_id": "barn-2", "disputed": True}, (404, 404)),
    "restricted_here_for_the_media_release_scope": ({"barn_id": "barn-1", "restricted_scopes": ["MEDIA_RELEASE"]},
                                                    (403, "revoked")),
    "restricted_here_for_billing_only": ({"barn_id": "barn-1", "restricted_scopes": ["BILLING_PAYMENT"]},
                                         ("gran-1", "revoked")),
}


@pytest.mark.parametrize("case", sorted(DUPLICATES))
def test_each_guardian_is_judged_on_all_their_rows_for_a_testimonial_consent(case):
    change, expected = DUPLICATES[case]
    db = _world(gran_link={**GRAN_LINK, "authority_scopes": ["COMMUNICATION", "MEDIA_RELEASE"]})
    db.guardian_links.rows.append({**GRAN_LINK, "id": "gl-g2", "authority_scopes": ["MEDIA_RELEASE"], **change})
    row = _requested_consent(db)
    assert (_gran_authorizes(db, row), _gran_revokes(db, row)) == expected, case


# ---- callers that judge each listed guardian again with their own scope: the list asks no scope for them

def _gran_counts_for(caller: str, db, scope: Optional[str] = None) -> bool:
    from core import care_item_instructions, hlc_notices, in_app_notices, lease_terms, missing_ages, provider_dormancy
    horse = next(h for h in db.horses.rows if h["id"] == "h1")
    if caller == "hlc_notices":            # a notice reaches them as the minor's guardian
        return ("gran-1", True) in asyncio.run(hlc_notices.routed(db, barn_id="barn-1", user_ids=["teen-1"]))
    if caller == "in_app_notices":         # the in-app notice's guardian copy (the harness's upsert keeps no fields)
        notice = {"id": "n1", "user_id": "teen-1", "barn_id": "barn-1", "title": "A note", "summary": "A note"}
        _changed, _keep, copies = asyncio.run(in_app_notices._decide(db, notice, "n1"))
        return any(c.get("user_id") == "gran-1" for c in copies)
    if caller == "lease_terms":            # their lease covers the minor's riding
        leases = [{"id": "l1", "grantee_user_id": "gran-1"}]
        return bool(asyncio.run(lease_terms.covering_guardian_leases(db, barn_id="barn-1", person_user_id="teen-1",
                                                                     leases=leases)))
    if caller == "provider_dormancy":      # they decide for the horse, ending a dormant provider's access
        async def distinct(key, query):     # the harness collection has no distinct; _owner_people asks one
            wanted = set(query["id"]["$in"])
            return sorted({row[key] for row in db.users.rows if row.get("id") in wanted})
        db.users.distinct = distinct
        return "gran-1" in asyncio.run(provider_dormancy.deciders(db, horse))
    if caller == "care_item_instructions":   # the owner side: a read (no scope) or an act with its own scope
        return asyncio.run(care_item_instructions.guardian_of_minor_owner(db, dict(GRAN), horse, "barn-1",
                                                                          guardian_scope=scope))
    if caller == "missing_ages":           # staff read "no guardian linked" for a rider with no age on file
        _refuse_aunt(db, {"status": "revoked"})
        for row in db.student_profiles.rows:
            if row["id"] == "sp-teen":
                row.pop("birthdate", None)
        admin = next(u for u in db.users.rows if u["id"] == "admin-1")
        found = asyncio.run(missing_ages.ages_to_record(db, "barn-1", admin))["items"]
        return next(i for i in found if i.get("user_id") == "teen-1")["has_guardian"]
    if caller == "guardian_lists":         # they read the teen's tack and Recurring order lists
        try:
            return asyncio.run(guardian_lists.list_owner(db, dict(GRAN), "teen-1", write=False))["id"] == "teen-1"
        except HTTPException:
            return False
    if caller == "owner_side_notices":     # the owner side's notices: turnout, hay, doses, ledger, incidents
        return "gran-1" in asyncio.run(turnout_approvals.owner_side_recipients(db, "barn-1", horse))
    if caller == "incident_notices":       # the in-app notice of an Urgent incident about the horse, as written
        return "gran-1" in asyncio.run(incident_owner_notices.tell_reported(db, dict(URGENT_INCIDENT)))
    raise AssertionError(caller)


URGENT_INCIDENT = {"id": "inc-1", "barn_id": "barn-1", "horse_id": "h1", "severity": "urgent",
                   "reported_by_user_id": "admin-1"}


# Each caller with the scope it asks of each guardian (None: no scope).
CALLERS_WHO_JUDGE = [pytest.param("care_item_instructions", None, id="owner_side_read"),
                     pytest.param("care_item_instructions", "RELATIONSHIP_ADMINISTRATION", id="owner_side_act"),
                     pytest.param("care_item_instructions", "DOCUMENT_SIGNATURE", id="emergency_care_clause"),
                     pytest.param("hlc_notices", None, id="hlc_notices"),
                     pytest.param("in_app_notices", None, id="in_app_notices"),
                     pytest.param("lease_terms", None, id="lease_terms"),
                     pytest.param("provider_dormancy", None, id="provider_dormancy")]
NO_COMMUNICATION = {**GRAN_LINK, "authority_scopes": ["RELATIONSHIP_ADMINISTRATION", "DOCUMENT_SIGNATURE",
                                                      "BILLING_PAYMENT"]}


@pytest.mark.parametrize("caller, scope", CALLERS_WHO_JUDGE)
def test_a_caller_that_judges_each_guardian_itself_still_counts_one_whose_link_grants_no_communication(caller, scope):
    assert _gran_counts_for(caller, _world(gran_link=NO_COMMUNICATION), scope) is True, caller


@pytest.mark.parametrize("caller, scope", CALLERS_WHO_JUDGE)
def test_a_caller_that_judges_each_guardian_itself_still_refuses_an_expired_link(caller, scope):
    expired = {**NO_COMMUNICATION, "expires_at": "2020-01-01T00:00:00+00:00"}
    assert _gran_counts_for(caller, _world(gran_link=expired), scope) is False, caller


# ---- callers whose rule asks no scope of a guardian's link, though it must still stand

ASK_NO_SCOPE = ["guardian_lists", "owner_side_notices", "incident_notices"]
# Every refusal but a grant that leaves COMMUNICATION out, which asks a scope these callers don't ask.
NOT_STANDING = sorted(set(REFUSALS) - {"no_communication_granted"})


@pytest.mark.parametrize("caller", ASK_NO_SCOPE)
def test_a_guardian_whose_link_grants_no_communication_still_reads_the_teens_lists_and_hears_the_owner_side(caller):
    assert _gran_counts_for(caller, _world(gran_link=NO_COMMUNICATION)) is True, caller


@pytest.mark.parametrize("refusal", NOT_STANDING)
@pytest.mark.parametrize("caller", ASK_NO_SCOPE)
def test_a_guardian_whose_link_does_not_stand_loses_the_teens_lists_and_the_owner_sides_notices(caller, refusal):
    assert _gran_counts_for(caller, _world(refusal, gran_link=NO_COMMUNICATION)) is False, (caller, refusal)


@pytest.mark.parametrize("refusal", NOT_STANDING)
def test_with_one_guardian_refused_an_urgent_incident_still_reaches_the_co_owner_and_the_guardian_whose_link_stands(
        refusal):
    db = _world(refusal, gran_link=NO_COMMUNICATION)
    db.users.rows.append({"id": "owner-2", "role": "horse_owner", "barn_id": "barn-1", "full_name": "owner-2",
                          "account_status": "active"})
    next(h for h in db.horses.rows if h["id"] == "h1")["owner_user_ids"] = ["teen-1", "owner-2"]
    told = asyncio.run(incident_owner_notices.tell_reported(db, dict(URGENT_INCIDENT)))
    assert sorted(told) == ["aunt-1", "owner-2"], refusal


# ---- missing_ages: "no guardian linked" states a fact about the record, so it reads the guardians as recorded

@pytest.mark.parametrize("refusal", [None, *sorted(REFUSALS)])
def test_missing_ages_counts_a_guardian_recorded_with_an_active_link_whether_or_not_it_stands(refusal):
    assert _gran_counts_for("missing_ages", _world(refusal)) is True, refusal


def _listed_for_the_teen(db) -> List[str]:
    found = asyncio.run(mc.resolve_minor_recipients(db, barn_id="barn-1", user_ids=["teen-1"]))
    return list(found[0]["guardian_user_ids"])


def test_the_list_asks_communication_again_after_the_block_even_when_it_ends_in_an_error():
    db = _world(gran_link=NO_COMMUNICATION)
    assert _listed_for_the_teen(db) == ["aunt-1"]
    with mc.guardians_judged_by_the_caller():
        assert _listed_for_the_teen(db) == ["aunt-1", "gran-1"]
    assert _listed_for_the_teen(db) == ["aunt-1"]
    with pytest.raises(RuntimeError):
        with mc.guardians_judged_by_the_caller():
            raise RuntimeError("the caller's own error")
    assert _listed_for_the_teen(db) == ["aunt-1"]


def test_the_list_judges_the_links_again_after_the_block_as_recorded_even_when_it_ends_in_an_error():
    db = _world("expired")
    assert _listed_for_the_teen(db) == ["aunt-1"]
    with mc.guardians_as_recorded():
        assert _listed_for_the_teen(db) == ["aunt-1", "gran-1"]
    assert _listed_for_the_teen(db) == ["aunt-1"]
    with pytest.raises(RuntimeError):
        with mc.guardians_as_recorded():
            raise RuntimeError("the caller's own error")
    assert _listed_for_the_teen(db) == ["aunt-1"]


def test_the_innermost_block_decides_whether_the_list_judges_the_links():
    db = _world("expired")
    with mc.guardians_as_recorded():
        with mc.guardians_judged_by_the_caller():   # a caller inside that judges the links: they are judged
            assert _listed_for_the_teen(db) == ["aunt-1"]
        assert _listed_for_the_teen(db) == ["aunt-1", "gran-1"]
    with mc.guardians_judged_by_the_caller():
        with mc.guardians_as_recorded():
            assert _listed_for_the_teen(db) == ["aunt-1", "gran-1"]
        assert _listed_for_the_teen(db) == ["aunt-1"]
    assert _listed_for_the_teen(db) == ["aunt-1"]


@pytest.mark.parametrize("caller", ASK_NO_SCOPE)
def test_inside_the_block_as_recorded_a_guardians_list_and_the_owner_sides_notices_still_judge_the_link(caller):
    db = _world("expired", gran_link=NO_COMMUNICATION)
    with mc.guardians_as_recorded():
        assert _gran_counts_for(caller, db) is False, caller


@pytest.mark.parametrize("caller", ASK_NO_SCOPE)
def test_inside_the_block_as_recorded_a_guardians_list_and_the_owner_sides_notices_still_ask_no_scope(caller):
    db = _world(gran_link=NO_COMMUNICATION)
    with mc.guardians_as_recorded():
        assert _gran_counts_for(caller, db) is True, caller
