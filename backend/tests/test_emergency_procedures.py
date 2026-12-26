"""#1588: emergency procedure approvals on the Authorization Record (design 7899218163, the owner's answers 7899354199).

Behind CARE_EMERGENCY_PROCEDURES_ENABLED (off unless set). Eight items sit inside horses.emergency_vet_authorization,
so the record's rules are theirs: the owner or a minor owner's verified guardian writes them, whoever the record's
reader rule admits reads them (a provider with a grant included, insurance too), and a sale ends them with the rest.
The switch gates writing them; it never hides what is stored. With it on, a save that authorizes emergency treatment
names who may approve it (the barn's owner, manager, trainers: the clause's own words). In-process, real app."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))
from test_horse_documents_a9 import world  # noqa: E402,F401

from core import emergency_procedures as procedures  # noqa: E402
from core import recovery_care_editors  # noqa: E402

BODY = {"authorized": True, "max_amount": 2500, "call_owner_first": True}
ITEMS = {
    "approvers": ["owner", "trainers"],
    "surgery_or_referral": "after_reaching_owner",
    "referral_hospital": {"name": "Valley Equine Hospital", "phone": "555-0199"},
    "transport": "The barn manager, or a hauler the trainer books.",
    "insurance": {"insurer": "Mane Mutual", "policy_number": "MM-4411", "emergency_phone": "555-0123"},
    "alternate_contact": {"name": "Sam Rivers", "phone": "555-0177", "relationship": "Sister"},
    "euthanasia_if_unreachable": "permitted",
    "drug_reactions": "Penicillin: hives.",
    # The lead's 8022975030 on #1588: the owner's own instructions.
    "euthanasia_wait_minutes": 120,
    "aftercare_plan": "Call Hill Equine Hospital for collection; cremation, ashes to the owner.",
    "other_instructions": "Keep her companion pony with her.",
}
STORED = {**ITEMS, "referral_hospital": {"name": "Valley Equine Hospital", "phone": "555-0199"},
          "insurance": {"insurer": "Mane Mutual", "policy_number": "MM-4411", "emergency_phone": "555-0123"}}


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv(procedures.ENV, "1")


def _url(world):
    return f"/api/horses/{world['hid']}/emergency-authorization"


def _read(client, world, who="owner"):
    got = client.get(_url(world), headers=world[who])
    assert got.status_code == 200, got.text
    return got.json()


def _put(client, world, body):
    return client.put(_url(world), json=body, headers=world["owner"])


def _stored(world):
    return world["db"].horses.find_one({"id": world["hid"]})["emergency_vet_authorization"]


# --- the switch -------------------------------------------------------------------------------------------------

def test_off_nothing_is_offered_and_a_save_stores_none(client, world):
    read = _read(client, world)
    assert "procedures_offered" not in read and not set(procedures.FIELDS) & set(read)
    put = _put(client, world, {**BODY, **ITEMS})
    assert put.status_code == 200, put.text
    assert not set(procedures.FIELDS) & set(_stored(world))


def test_off_a_save_keeps_what_is_stored_and_the_read_still_shows_it(client, world, monkeypatch):
    monkeypatch.setenv(procedures.ENV, "1")
    assert _put(client, world, {**BODY, **ITEMS}).status_code == 200
    monkeypatch.delenv(procedures.ENV)
    put = _put(client, world, {**BODY, "approvers": ["manager"], "drug_reactions": None})
    assert put.status_code == 200, put.text
    stored = _stored(world)
    assert {k: stored[k] for k in procedures.FIELDS} == STORED
    read = _read(client, world)
    assert {k: read[k] for k in procedures.FIELDS} == STORED and "procedures_offered" not in read


# --- with the switch on ------------------------------------------------------------------------------------------

def test_on_the_owner_saves_every_item_and_each_reader_the_rule_admits_reads_them(client, world, on):
    assert _read(client, world)["procedures_offered"] is True
    put = _put(client, world, {**BODY, **ITEMS})
    assert put.status_code == 200, put.text
    for who in ("owner", "mgr", "prov"):
        read = _read(client, world, who)
        # The owner's answer 7899354199: a provider with a grant reads insurance too.
        assert {k: read[k] for k in procedures.FIELDS} == STORED, who


def test_a_save_that_leaves_an_item_out_keeps_the_stored_one(client, world, on):
    assert _put(client, world, {**BODY, **ITEMS}).status_code == 200
    put = _put(client, world, {**BODY, "drug_reactions": "None known."})
    assert put.status_code == 200, put.text
    assert _stored(world)["drug_reactions"] == "None known."
    assert _stored(world)["insurance"] == STORED["insurance"] and _stored(world)["approvers"] == ["owner", "trainers"]


def test_an_empty_value_clears_an_item(client, world, on):
    assert _put(client, world, {**BODY, **ITEMS}).status_code == 200
    put = _put(client, world, {**BODY, "transport": "", "referral_hospital": {"name": "", "phone": ""}})
    assert put.status_code == 200, put.text
    assert "transport" not in _stored(world) and "referral_hospital" not in _stored(world)


def test_authorizing_names_who_may_approve(client, world, on):
    refused = _put(client, world, BODY)
    assert refused.status_code == 422, refused.text
    assert "Choose who may approve" in refused.json()["detail"]
    assert _put(client, world, {**BODY, "approvers": []}).status_code == 422
    # Not authorized, no roles are needed.
    assert _put(client, world, {"authorized": False}).status_code == 200


def test_a_record_saved_before_the_roles_reads_without_them(client, world, monkeypatch):
    assert _put(client, world, BODY).status_code == 200          # switch off: no roles asked for
    monkeypatch.setenv(procedures.ENV, "1")
    read = _read(client, world)
    assert read["authorized"] is True and "approvers" not in read and read["procedures_offered"] is True


@pytest.mark.parametrize("body,words", [
    ({"approvers": ["owner", "groom"]}, "barn's owner, manager or trainers"),
    ({"approvers": ["owner", "owner"]}, "once"),
    ({"approvers": "owner"}, "barn's owner, manager or trainers"),
    ({"surgery_or_referral": "sometimes"}, "Surgery or referral"),
    ({"euthanasia_if_unreachable": "yes"}, "Humane euthanasia"),
    ({"referral_hospital": {"phone": "555-0199"}}, "needs a name"),
    ({"alternate_contact": {"name": "Sam Rivers"}}, "name and a phone"),
    ({"alternate_contact": {"phone": "555-0177"}}, "name and a phone"),
    ({"insurance": {"insurer": "Mane Mutual", "agent": "Pat"}}, "Unknown"),
    ({"insurance": "Mane Mutual"}, "Insurance"),
    ({"transport": "x" * 301}, "300"),
    ({"drug_reactions": "x" * 1001}, "1000"),
    ({"referral_hospital": {"name": "x" * 121}}, "120"),
    ({"euthanasia_wait_minutes": 241}, "The wait before euthanasia is at most 240 minutes (4 hours)."),
    ({"euthanasia_wait_minutes": -1}, "whole number of minutes"),
    ({"euthanasia_wait_minutes": 1.5}, "whole number of minutes"),
    ({"euthanasia_wait_minutes": "an hour"}, "whole number of minutes"),
    ({"euthanasia_wait_minutes": True}, "whole number of minutes"),
    ({"aftercare_plan": "x" * 1001}, "1000"),
    ({"other_instructions": "x" * 1001}, "1000"),
])
def test_an_item_outside_its_limits_is_refused_and_nothing_is_stored(client, world, on, body, words):
    refused = _put(client, world, {**BODY, "approvers": ["owner"], **body})
    assert refused.status_code == 422, refused.text
    assert words in refused.json()["detail"]
    assert world["db"].horses.find_one({"id": world["hid"]}).get("emergency_vet_authorization") is None


def test_roles_are_kept_in_the_clauses_order():
    clean = procedures.validate({"approvers": ["trainers", "owner"]})
    assert clean["approvers"] == ["owner", "trainers"]


def test_staff_and_another_owner_write_nothing(client, world, on):
    for who, status in (("mgr", 403), ("other", 404)):
        got = client.put(_url(world), json={**BODY, **ITEMS}, headers=world[who])
        assert got.status_code == status, got.text
    assert world["db"].horses.find_one({"id": world["hid"]}).get("emergency_vet_authorization") is None


def test_the_audit_names_which_items_were_set_never_their_values(client, world, on):
    assert _put(client, world, {**BODY, **ITEMS}).status_code == 200
    row = world["db"].audit_log.find_one({"action": "horse.emergency_authorization_set"}, sort=[("_id", -1)])
    assert row["metadata"]["procedures"] == sorted(procedures.FIELDS)
    assert "MM-4411" not in str(row) and "Sam Rivers" not in str(row) and "Penicillin" not in str(row)


# --- what the record's rules give them ---------------------------------------------------------------------------

def test_an_earlier_owners_items_never_show_or_carry():
    from core import safeguarding as sg
    horse = {"id": "h", "owner_id": "buyer", "ownership_transfer_last_id": "tr-2",
             "ownership_transfer_last_at": "2026-12-10T00:00:00+00:00",
             "emergency_vet_authorization": {**BODY, **STORED, "owner_period": ["tr-1", "2026-11-01T00:00:00+00:00"]}}
    view = sg.authorization_view(horse)
    assert not set(procedures.FIELDS) & set(view)
    clean = procedures.keep_stored({"authorized": False}, {})
    assert not set(procedures.FIELDS) & set(clean)


def test_the_alternate_contact_follows_the_owner_identity_redaction():
    from core import horse_ledger_grants as hlg
    row = {**BODY, **STORED, "updated_by_name": "Ann"}
    redacted = hlg.redact_horse({"emergency_vet_authorization": row}, ["owner_identity"])["emergency_vet_authorization"]
    assert "alternate_contact" not in redacted and "updated_by_name" not in redacted
    assert redacted["insurance"] == STORED["insurance"] and redacted["approvers"] == STORED["approvers"]


def test_a_saved_draft_of_the_form_keeps_every_item():
    assert set(procedures.FIELDS) <= recovery_care_editors.FORMS["emergency"]


# --- the card's save, through its care editor command ----------------------------------------------------------

def _command(client, world, data, request_id):
    """A save as the card makes it: through the care editor's command, whose checks run before it is claimed."""
    source = client.get("/api/editor-sources/care_editor_emergency", headers=world["owner"], params={"subject_id": world["hid"]})
    assert source.status_code == 200, source.text
    return client.post("/api/editor-commands/care_editor_emergency/save", headers=world["owner"], json={
        "request_id": request_id, "base_version": source.json()["source_version"], "data": data,
        "context": {"subject_id": world["hid"], "record_id": None, "source_version": recovery_care_editors.SOURCE_VERSION}})


def test_the_cards_save_through_its_editor_command_stores_every_item(client, world, on):
    saved = _command(client, world, {**BODY, **ITEMS}, "procedures-save")
    assert saved.status_code == 200, saved.text
    assert {k: _stored(world)[k] for k in procedures.FIELDS} == STORED


def test_the_cards_save_keeps_an_item_it_leaves_out_and_is_refused_without_roles(client, world, on):
    assert _put(client, world, {**BODY, **ITEMS}).status_code == 200
    kept = _command(client, world, {**BODY, "max_amount": 900}, "procedures-absent")      # an older page sends none
    assert kept.status_code == 200, kept.text
    assert {k: _stored(world)[k] for k in procedures.FIELDS} == STORED
    from core.editor_commands import COLLECTION as COMMAND_RECEIPTS
    receipts = world["db"][COMMAND_RECEIPTS].count_documents({})
    refused = _command(client, world, {**BODY, "approvers": []}, "procedures-no-roles")
    assert refused.status_code == 422, refused.text
    assert "Choose who may approve" in str(refused.json()["detail"])
    assert world["db"][COMMAND_RECEIPTS].count_documents({}) == receipts   # refused before its claim
    assert _stored(world)["approvers"] == ["owner", "trainers"]


def test_the_switch_is_registered_with_the_others_and_off_unless_set(monkeypatch):
    env = (TESTS.parent / ".env.example").read_text(encoding="utf-8")
    assert env.count(f"{procedures.ENV}=\n") == 1
    monkeypatch.delenv(procedures.ENV, raising=False)
    assert procedures.enabled() is False
    for value in ("1", "true", "TRUE", " on "):
        monkeypatch.setenv(procedures.ENV, value)
        assert procedures.enabled() is True, value
    for value in ("", "0", "false", "off"):
        monkeypatch.setenv(procedures.ENV, value)
        assert procedures.enabled() is False, value


# --- a provider's grant redactions (the lead's review of #2215, point 1) ----------------------------------------

def _granted_horse(db, redactions):
    """A horse with every item stored, shared with a provider on a grant that withholds ``redactions``."""
    from test_provider_visits_screen_contract import BARN, OWNER, VET
    db.horses.insert_one({"id": "proc-h1", "barn_id": BARN, "name": "Willow", "owner_id": OWNER,
                          "emergency_vet_authorization": {**BODY, **STORED, "updated_at": "2026-11-01T10:00:00+00:00",
                                                          "updated_by_user_id": OWNER, "updated_by_name": "Olive"}})
    db.horse_access_grants.insert_one({
        "id": "proc-g1", "barn_id": BARN, "horse_id": "proc-h1", "grant_type": "ledger_view", "category": "provider",
        "grantee_user_id": VET, "granted_by_user_id": OWNER, "granted_by_role": "owner", "status": "active",
        "scope": ["read"], "redactions": redactions, "ends_at": None,
        "starts_at": "2026-01-01T00:00:00+00:00", "created_at": "2026-01-01T00:00:00+00:00"})


@pytest.mark.parametrize("redactions,hidden", [
    ([], set()),
    (["billing_identity"], {"insurance"}),               # "Billing and insurance identity"
    (["emergency_contacts"], {"alternate_contact"}),     # "Emergency contacts"
    (["owner_identity"], {"alternate_contact"}),         # a person close to the owner
])
def test_each_grant_redaction_drops_only_its_own_item_for_a_provider(client, isolated_app_database, redactions, hidden):
    from test_provider_visits_screen_contract import VET, h, seed
    db = isolated_app_database
    seed(db)
    _granted_horse(db, redactions)
    view = client.get("/api/horses/proc-h1/emergency-authorization", headers=h(VET))
    assert view.status_code == 200, view.text
    assert view.json()["viewer"] == "provider"
    horse = client.get("/api/horses/proc-h1", headers=h(VET))        # core/provider_access.provider_horse_view
    assert horse.status_code == 200, horse.text
    on_horse = horse.json()["emergency_vet_authorization"]
    for read in (view.json(), on_horse):
        assert {k for k in procedures.FIELDS if k not in read} == hidden
        assert {k: read[k] for k in procedures.FIELDS if k not in hidden} == \
            {k: STORED[k] for k in procedures.FIELDS if k not in hidden}
    for words in (["MM-4411", "Mane Mutual"] if "insurance" in hidden else []) + \
            (["Sam Rivers", "555-0177"] if "alternate_contact" in hidden else []):
        assert words not in view.text and words not in horse.text, words


def test_the_nested_redactions_name_the_new_items_under_their_own_redactions():
    from core import horse_ledger_grants as hlg
    row = {**BODY, **STORED}
    for key, gone in (("billing_identity", {"insurance"}), ("emergency_contacts", {"alternate_contact"}),
                      ("owner_identity", {"alternate_contact"})):
        redacted = hlg.redact_horse({"emergency_vet_authorization": row}, [key])["emergency_vet_authorization"]
        assert set(row) - set(redacted) == gone, key



# --- the owner's own instructions (the lead's 8022975030 on #1588) ----------------------------------------------

@pytest.mark.parametrize("sent,stored", [(90, 90), ("90", 90), (" 45 ", 45), (240, 240), (0, None), ("0", None), ("", None)])
def test_the_wait_is_whole_minutes_and_zero_or_empty_means_no_extra_wait(client, world, on, sent, stored):
    assert _put(client, world, {**BODY, **ITEMS}).status_code == 200
    put = _put(client, world, {**BODY, "euthanasia_wait_minutes": sent})
    assert put.status_code == 200, put.text
    assert _stored(world).get("euthanasia_wait_minutes") == stored
    assert _read(client, world).get("euthanasia_wait_minutes") == stored


def test_a_save_that_leaves_the_instructions_out_keeps_them_and_empty_clears_them(client, world, on):
    assert _put(client, world, {**BODY, **ITEMS}).status_code == 200
    kept = _put(client, world, {**BODY, "euthanasia_wait_minutes": None, "max_amount": 900})
    assert kept.status_code == 200, kept.text
    assert {k: _stored(world)[k] for k in ("euthanasia_wait_minutes", "aftercare_plan", "other_instructions")} == \
        {k: ITEMS[k] for k in ("euthanasia_wait_minutes", "aftercare_plan", "other_instructions")}
    cleared = _put(client, world, {**BODY, "aftercare_plan": "", "other_instructions": "  "})
    assert cleared.status_code == 200, cleared.text
    assert "aftercare_plan" not in _stored(world) and "other_instructions" not in _stored(world)
    assert _stored(world)["euthanasia_wait_minutes"] == 120


def test_the_instructions_need_no_new_redaction():
    from core import horse_ledger_grants as hlg
    row = {**BODY, **STORED}
    for key in hlg.REDACTIONS:
        redacted = hlg.redact_horse({"emergency_vet_authorization": row}, [key])["emergency_vet_authorization"]
        assert {k: redacted[k] for k in ("euthanasia_wait_minutes", "aftercare_plan", "other_instructions")} == \
            {k: row[k] for k in ("euthanasia_wait_minutes", "aftercare_plan", "other_instructions")}, key


# --- a save that races another (the lead's 8061578772 on #1588) --------------------------------------------------

RACED = "This horse's record changed. Reload and try again."


def _race(monkeypatch, world, change):
    """Land another save in the window between the route's read and its write: just before the route's guarded write,
    the competing change is written to the horse on the app's own database."""
    from core import care_editor_commands

    original = care_editor_commands.update_one

    async def racing(db, collection, query, updates, **kwargs):
        if collection == "horses" and query.get("id") == world["hid"]:
            await db.horses.update_one({"id": world["hid"]}, change)
        return await original(db, collection, query, updates, **kwargs)

    monkeypatch.setattr(care_editor_commands, "update_one", racing)


@pytest.mark.parametrize("field,theirs", [
    ("aftercare_plan", "Bury her at the farm."),
    ("euthanasia_wait_minutes", 30),
    ("approved_vets", [{"name": "Dr Ada Hart", "practice": "Hart Equine", "phone": "555-0100"}]),
])
def test_a_save_that_races_another_is_refused_and_the_other_save_stands(client, world, on, monkeypatch, field, theirs):
    """Save A leaves the item out, so it would copy what it read; save B changes the item after A read. A is refused
    with the record's own 409, B's change stays, and nothing of A is stored."""
    assert _put(client, world, {**BODY, **ITEMS}).status_code == 200
    _race(monkeypatch, world, {"$set": {f"emergency_vet_authorization.{field}": theirs}})
    raced = _put(client, world, {**BODY, "max_amount": 900})
    assert raced.status_code == 409, raced.text
    assert raced.json()["detail"] == RACED
    stored = _stored(world)
    assert stored[field] == theirs and stored["max_amount"] == 2500


def test_a_first_save_that_races_another_first_save_is_refused(client, world, on, monkeypatch):
    world["db"].horses.update_one({"id": world["hid"]}, {"$unset": {"emergency_vet_authorization": ""}})
    theirs = {**BODY, "max_amount": 700, "updated_at": "2026-12-25T00:00:00Z", "aftercare_plan": "Theirs."}
    _race(monkeypatch, world, {"$set": {"emergency_vet_authorization": theirs}})
    raced = _put(client, world, {**BODY, **ITEMS})
    assert raced.status_code == 409, raced.text
    assert raced.json()["detail"] == RACED
    assert _stored(world) == theirs


@pytest.mark.parametrize("none", ["absent", "null"])
def test_a_save_with_no_record_stored_still_saves(client, world, on, none):
    """With nothing stored, the field absent or cleared to null, an unraced save goes through."""
    change = {"$unset": {"emergency_vet_authorization": ""}} if none == "absent" else {"$set": {"emergency_vet_authorization": None}}
    world["db"].horses.update_one({"id": world["hid"]}, change)
    put = _put(client, world, {**BODY, **ITEMS})
    assert put.status_code == 200, put.text
    assert _stored(world)["aftercare_plan"] == ITEMS["aftercare_plan"]
