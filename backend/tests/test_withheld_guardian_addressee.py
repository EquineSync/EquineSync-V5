"""HLF-115: a withheld guardian is never a message's addressee.

The recipient rules drop a guardian under an open protected report about
the student from the participants and guardians; the addressee goes the same
way. The message is re-addressed to the next person it still names, and with
nobody left the send is refused, never stored unaddressed (an unaddressed
message reaches everyone in the barn). The refusal does not say why.
"""
import asyncio
import uuid

import pytest
from fastapi import HTTPException

from core import minor_communication as mc
from core.mongo import mongo_client_kwargs


def withheld_item(minor="kid", rule=None, guardians=(), withheld=("g",)):
    return {"user_id": minor, "student_profile_id": "sp-" + minor, "minor_status": "under_13",
            "rule": rule or mc.RULE_GUARDIAN_ONLY, "guardian_user_ids": list(guardians),
            "withheld_guardian_user_ids": list(withheld)}


def test_the_addressee_moves_to_the_next_person_still_named():
    doc, _ = mc.apply_minor_recipient_rules(
        {"to_user_id": "g", "participant_user_ids": ["g", "kid", "other-guardian"]},
        [withheld_item(guardians=["other-guardian"])], sender_user_id="trainer")
    assert doc["to_user_id"] == "other-guardian"
    assert "g" not in doc["participant_user_ids"] + doc["guardian_user_ids"]
    assert doc["minor_recipient_policy"]["addressee_withheld"] is True


def test_re_addressing_never_picks_someone_the_rules_added():
    """The sender chose only the withheld guardian and the child; the rules
    copy in another guardian. That guardian still receives it as a copy, but
    is never made the addressee: with nobody the sender chose left, there is
    no addressee (and the send is refused)."""
    doc, _ = mc.apply_minor_recipient_rules({"to_user_id": "g", "participant_user_ids": ["g", "kid"]},
                                            [withheld_item(guardians=["rule-added"])], sender_user_id="trainer")
    assert "rule-added" in doc["participant_user_ids"] and doc["minor_recipient_policy"]["guardian_copies_added"] == ["rule-added"]
    assert doc["to_user_id"] is None


def test_with_nobody_left_there_is_no_addressee_and_the_policy_says_so():
    doc, _ = mc.apply_minor_recipient_rules({"to_user_id": "g", "participant_user_ids": ["g", "kid"]},
                                            [withheld_item()], sender_user_id="trainer")
    assert doc["to_user_id"] is None and doc["participant_user_ids"] == []
    assert doc["minor_recipient_policy"]["addressee_withheld"] is True


def test_a_child_whose_only_guardian_is_withheld_is_left_with_no_addressee():
    """The guardian-only branch stands the child's guardians in as addressee;
    with the only one withheld there is nobody, and compose refuses (it does
    not depend on addressee_withheld, which only marks a withheld addressee)."""
    doc, _ = mc.apply_minor_recipient_rules({"to_user_id": "kid", "participant_user_ids": ["kid", "g"], "guardian_user_ids": ["g"]},
                                            [withheld_item()], sender_user_id="trainer")
    assert doc["to_user_id"] is None and doc["participant_user_ids"] == [] and doc["guardian_user_ids"] == []


def test_a_guardian_withheld_for_one_child_is_not_copied_back_in_through_another():
    """g is withheld for kid-a (open report) but a guardian of kid-b; a message
    naming both children neither copies g in through kid-b nor addresses g."""
    items = [withheld_item("kid-a", withheld=("g",)),
             withheld_item("kid-b", rule=mc.RULE_GUARDIAN_COPY, guardians=("g", "other"), withheld=())]
    doc, _ = mc.apply_minor_recipient_rules({"to_user_id": "g", "participant_user_ids": ["g", "kid-a", "kid-b", "other"]},
                                            items, sender_user_id="trainer")
    assert "g" not in doc["participant_user_ids"] + doc["guardian_user_ids"] + [doc["to_user_id"]]
    assert "g" not in doc["minor_recipient_policy"]["guardian_copies_added"]
    assert doc["to_user_id"] == "kid-b"


def test_an_addressee_who_is_not_withheld_is_untouched():
    doc, _ = mc.apply_minor_recipient_rules({"to_user_id": "parent", "participant_user_ids": ["parent", "kid"]},
                                            [withheld_item(guardians=["parent"])], sender_user_id="trainer")
    assert doc["to_user_id"] == "parent" and "addressee_withheld" not in doc["minor_recipient_policy"]


def test_a_list_for_a_sender_written_text_drops_a_withheld_guardian_even_when_named():
    """Broadcasts and Group Messaging: g is withheld for teen-a and named
    directly; g is dropped and not copied back in through teen-b, and teen-b,
    whose only guardian is g, is held rather than reached alone."""
    items = [withheld_item("teen-a", rule=mc.RULE_GUARDIAN_COPY, guardians=("other",), withheld=("g",)),
             withheld_item("teen-b", rule=mc.RULE_GUARDIAN_COPY, guardians=("g",), withheld=())]
    ids, policy = mc.apply_recipient_list_rules(["teen-a", "teen-b", "g", "owner"], items, drop_withheld_guardians=True)
    assert sorted(ids) == ["other", "owner", "teen-a"]
    assert policy["held_from_user_ids"] == ["teen-b"] and "g" not in policy["guardian_copies_added"]


def test_a_list_for_a_sender_written_text_holds_a_teen_whose_own_guardians_are_all_withheld():
    """Group Messaging had no hold for a 13-17 minor left with no guardian
    (broadcasts did); the flagged list rule holds them itself."""
    ids, policy = mc.apply_recipient_list_rules(
        ["teen-a", "owner"], [withheld_item("teen-a", rule=mc.RULE_GUARDIAN_COPY, guardians=(), withheld=("g",))],
        drop_withheld_guardians=True)
    assert ids == ["owner"] and policy["held_from_user_ids"] == ["teen-a"]


def test_a_minor_named_only_by_profile_counts_and_their_withheld_guardian_is_not_the_addressee():
    doc, summary = mc.apply_minor_recipient_rules({"to_user_id": "g", "participant_user_ids": ["g", "other"]}, [],
                                                  sender_user_id="trainer", named_minor=True, named_withheld=["g"])
    assert summary and doc["to_user_id"] == "other" and "g" not in doc["participant_user_ids"]
    untouched, none = mc.apply_minor_recipient_rules({"to_user_id": "g"}, [], sender_user_id="trainer")
    assert none == {} and untouched["to_user_id"] == "g"


def test_a_list_for_a_system_notice_keeps_a_named_withheld_guardian():
    """HLC notices about a person's own horse do not drop a co-owner who is
    withheld for a minor on the list (the default)."""
    ids, _ = mc.apply_recipient_list_rules(["teen-a", "g"], [withheld_item("teen-a", rule=mc.RULE_GUARDIAN_COPY,
                                                                          guardians=("other",), withheld=("g",))])
    assert sorted(ids) == ["g", "other", "teen-a"]


def test_compose_refuses_a_message_left_with_nobody_and_stores_nothing(mongo_url, _require_mongo, monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorClient
    from core import provider_messaging as pm

    async def no_audit(**kwargs):
        return None
    monkeypatch.setattr("core.audit.record", no_audit)

    async def rules(*, db, actor_user, message, request=None):
        return mc.apply_minor_recipient_rules(message, [withheld_item()], sender_user_id=actor_user["id"])
    monkeypatch.setattr(pm, "apply_message_minor_recipient_rules", rules)

    async def go():
        client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
        db = client["es_withheld_addressee_" + uuid.uuid4().hex]
        try:
            trainer = {"id": "trainer", "role": "trainer", "barn_id": "b", "full_name": "Tess"}
            with pytest.raises(HTTPException) as refused:
                await pm.compose_message(db, trainer, {"to_user_id": "g", "participant_user_ids": ["g"], "subject": "S", "body": "B"},
                                         None, new_id=lambda: "m-none")
            assert refused.value.status_code == 422 and refused.value.detail["code"] == "NO_ELIGIBLE_RECIPIENT"
            assert "report" not in str(refused.value.detail).lower() and "withheld" not in str(refused.value.detail).lower()
            assert await db.messages.count_documents({}) == 0 and await db.task_events.count_documents({}) == 0
        finally:
            await client.drop_database(db.name)
            client.close()
    asyncio.run(go())
