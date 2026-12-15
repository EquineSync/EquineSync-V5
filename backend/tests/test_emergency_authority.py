"""Emergency vet records end on a change of ownership. The optional provenance switch adds the current
setter's capacity. The sale rule applies to every reader, with the switch on or off."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))
from test_horse_documents_a9 import world  # noqa: E402,F401
from test_horse_documents_minor_owner import guardian, minor  # noqa: E402

from core import safeguarding as sg  # noqa: E402

BODY = {"authorized": True, "max_amount": 500, "call_owner_first": True}


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv(sg.EMERGENCY_AUTHORITY_ENV, "1")


def _url(world):
    return f"/api/horses/{world['hid']}/emergency-authorization"


def _read(client, world, headers=None):
    got = client.get(_url(world), headers=headers or world["owner"])
    assert got.status_code == 200, got.text
    return got.json()


def _set(client, world, headers=None):
    put = client.put(_url(world), json=BODY, headers=headers or world["owner"])
    assert put.status_code == 200, put.text
    return put.json()


def test_with_the_switch_off_the_read_is_shaped_as_before(client, world):
    _set(client, world)
    assert not {"state", "set_as", "owner_changed_at"} & set(_read(client, world))


def test_nothing_set_says_so(client, world, on):
    read = _read(client, world)
    assert (read["set"], read["state"], read["set_as"]) == (False, "not_set", None)


def test_the_owner_sets_it_as_the_owner(client, world, on):
    assert _set(client, world)["state"] == "set"
    read = _read(client, world)
    assert (read["state"], read["set_as"]) == ("set", "owner")


def test_a_minor_owners_guardian_sets_it_as_the_guardian(client, world, on):
    headers, _ = guardian(client, world)
    _set(client, world, headers)
    assert _read(client, world, headers)["set_as"] == "guardian"
    minor(world)
    assert _read(client, world)["set_as"] == "guardian"   # the minor owner reads who set it for them


def test_one_set_before_slice_1_does_not_claim_a_capacity(client, world, on):
    _set(client, world)
    world["db"].horses.update_one({"id": world["hid"]}, {"$unset": {"emergency_vet_authorization.set_as": ""}})
    read = _read(client, world)
    assert (read["state"], read["set_as"]) == ("set", None)


def _sold(world, at):
    world["db"].horses.update_one({"id": world["hid"]}, {"$set": {"ownership_transfer_last_at": at}})


@pytest.mark.parametrize("switch_on", [False, True], ids=["off", "on"])
def test_a_sale_ends_the_old_instruction_in_every_read_shape(client, world, monkeypatch, switch_on):
    monkeypatch.setenv(sg.EMERGENCY_AUTHORITY_ENV, "1" if switch_on else "0")
    _set(client, world)
    _sold(world, "2999-01-01T00:00:00+00:00")
    read = _read(client, world)
    assert read["state"] == "lapsed"
    assert read["set"] is False and not read["authorized"]
    assert read["max_amount"] is None and read["preferred_vet"] is None
    assert not read.get("owner_change_confirmed") and not read.get("owner_changed_at")


def test_setting_it_again_after_the_change_of_owner_is_current(client, world, on):
    _sold(world, "2000-01-01T00:00:00Z")
    assert _set(client, world)["state"] == "set"
    assert _read(client, world)["state"] == "set"


@pytest.mark.parametrize("set_at,change_at", [
    ("unreadable", "2000-01-01T00:00:00Z"),
    ("2000-01-01T00:00:00Z", "unreadable"),
    ("2000-01-01T00:00:00Z", "2000-01-01T00:00:00Z"),
])
def test_a_legacy_instruction_must_be_verifiably_newer_than_the_sale(set_at, change_at):
    horse = {"emergency_vet_authorization": {**BODY, "updated_at": set_at, "notes": "Old owner"},
             "ownership_transfer_last_at": change_at}
    result = sg.authorization_view(horse)
    assert result["state"] == "lapsed" and result["set"] is False
    assert not result["authorized"] and result["notes"] is None


def test_no_change_of_owner_on_record_is_current(client, world, on):
    _set(client, world)
    world["db"].horses.update_one({"id": world["hid"]}, {"$set": {"emergency_vet_authorization.updated_at": "not a time"}})
    assert _read(client, world)["state"] == "set"


def test_withholding_who_owns_the_horse_also_withholds_in_what_capacity_it_was_set():
    """A guardian's capacity says the owner is a minor: the owner_identity redaction drops it with the name."""
    from core import horse_ledger_grants as hlg
    row = {"authorized": True, "max_amount": 500, "updated_by_name": "Gail", "updated_by_user_id": "u-g", "set_as": "guardian"}
    assert hlg.redact_horse({"emergency_vet_authorization": row}, ["owner_identity"]) == \
        {"emergency_vet_authorization": {"authorized": True, "max_amount": 500}}
    assert sg.authorization_view(hlg.redact_horse({"emergency_vet_authorization": row}, ["owner_identity"]))["set"] is True


def test_a_managed_note_restating_the_same_owner_preserves_the_current_record(client, world):
    _set(client, world)
    note = client.post(f"/api/horses/{world['hid']}/transfer", headers=world["mgr"],
                       json={"transfer_status": "completed", "to_owner_id": world["owner_id"], "reason": "Same owner"})
    assert note.status_code == 200, note.text
    assert _read(client, world)["authorized"] is True


def test_existing_sold_horse_is_sanitized_for_generic_reads_and_editor_reviews():
    from core import care_editor_review
    from core.emergency_vet_record import for_horse_response
    horse = {"id": "h", "owner_id": "buyer", "ownership_transfer_last_at": "2004-01-01T00:00:00Z",
             "emergency_vet_authorization": {**BODY, "updated_at": "2001-01-01T00:00:00Z", "notes": "Seller only"}}
    assert for_horse_response(horse)["emergency_vet_authorization"] is None
    review = care_editor_review.project({"horse": horse}, {"adapter": "care_editor_emergency"})
    assert all(item["label"] != "Emergency veterinary authorization" for item in review)


@pytest.mark.parametrize("change", ["sale", "barn-move"])
def test_sale_between_permission_check_and_save_rejects_previous_owner(client, world, monkeypatch, change):
    from core import care_editor_commands
    original = care_editor_commands.update_one

    async def sell_then_save(db, collection, query, updates):
        # A committed ownership write between the owner lookup and the actual save.
        changed = {"owner_id": "new-owner", "ownership_transfer_last_id": "sale-1",
                   "ownership_transfer_last_at": "2001-01-01T00:00:00Z"} if change == "sale" else {"barn_id": "another-barn"}
        await db.horses.update_one({"id": world["hid"]}, {"$set": changed})
        return await original(db, collection, query, updates)

    monkeypatch.setattr(care_editor_commands, "update_one", sell_then_save)
    response = client.put(_url(world), json=BODY, headers=world["owner"])
    assert response.status_code == 409, response.text
    assert response.json()["detail"] == "This horse's record changed. Reload and try again."
    assert not world["db"].horses.find_one({"id": world["hid"]}).get("emergency_vet_authorization")


def test_new_owner_sets_fresh_instructions_after_the_sale_and_the_lapse_stays_recorded(client, world):
    _set(client, world)
    buyer = world["db"].users.find_one({"barn_id": world["bid"], "role": "horse_owner",
                                        "id": {"$ne": world["owner_id"]}})
    sale = client.post(f"/api/horses/{world['hid']}/transfer", headers=world["mgr"],
                       json={"transfer_status": "completed", "to_owner_id": buyer["id"], "reason": "Sold"})
    assert sale.status_code == 200, sale.text
    lapsed = _read(client, world, world["other"])
    assert lapsed["state"] == "lapsed" and lapsed.get("owner_change_confirmed") is True
    assert lapsed["owner_changed_at"] == sale.json()["created_at"]
    assert client.put(_url(world), json=BODY, headers=world["owner"]).status_code in (403, 404)
    fresh = {**BODY, "max_amount": 800, "conditions": "Call the current owner"}
    put = client.put(_url(world), json=fresh, headers=world["other"])
    assert put.status_code == 200, put.text
    read = _read(client, world, world["other"])
    assert (read["authorized"], read["max_amount"], read["conditions"]) == (True, 800, "Call the current owner")
    horse = world["db"].horses.find_one({"id": world["hid"]})
    assert horse["emergency_vet_owner_change"]["transfer_id"] == sale.json()["id"]
    assert horse["emergency_vet_owner_change"]["ended_record"] is True


def test_a_later_ownership_stamp_from_an_older_writer_ends_the_buyers_record():
    # A restored older release, or a merge that carries a newer ownership stamp,
    # can write the standard transfer fields without the care-specific metadata.
    previous = {"transfer_id": "sale-1", "at": "2001-01-01T00:00:00Z", "ended_record": True}
    horse = {"emergency_vet_owner_change": previous, "ownership_transfer_last_id": "sale-2",
             "ownership_transfer_last_at": "2002-01-01T00:00:00Z",
             "emergency_vet_authorization": {**BODY, "owner_period": [previous["transfer_id"], previous["at"]]}}
    assert sg.authorization_view(horse)["state"] == "lapsed"
    assert not sg.authorization_view(horse)["authorized"]


@pytest.fixture
def historical_note(world):
    db, hid, owner = world["db"], world["hid"], world["owner_id"]
    grant = {**BODY, "notes": "Owner instruction", "updated_at": "2024-01-01T00:00:00Z",
             "updated_by_user_id": owner, "set_as": "owner"}
    note = {"id": hid + "-note", "horse_id": hid, "from_owner_id": owner, "to_owner_id": owner,
            "created_at": "2024-01-03T00:00:00Z", "status": "completed", "from_owner_people": [owner]}
    db.horses.update_one({"id": hid}, {"$set": {"emergency_vet_authorization": grant,
                         "ownership_transfer_last_id": note["id"], "ownership_transfer_last_at": note["created_at"]}})
    db.horse_transfers.insert_one(dict(note))
    return note


@pytest.mark.parametrize("origin", ["legacy", "no-prior-sale", "recorded-sale"])
def test_historical_same_owner_notes_preserve_the_record_across_reads(client, world, historical_note, origin):
    db, hid = world["db"], world["hid"]
    if origin == "recorded-sale":
        previous = {"id": hid + "-acquisition", "horse_id": hid, "status": "accepted", "accepted_at": "2023-12-01T00:00:00Z"}
        db.horse_transfer_requests.insert_one(dict(previous))
        bound = [previous["id"], previous["accepted_at"]]
    elif origin == "no-prior-sale":
        bound = [None, None]
    if origin != "legacy":
        db.horses.update_one({"id": hid}, {"$set": {"emergency_vet_authorization.owner_period": bound}})
    for role in ("owner", "mgr", "prov"):
        view = _read(client, world, world[role])
        assert view["set"] is True and view["authorized"] is True, role
        assert view["max_amount"] == 500, role
    assert client.get(f"/api/horses/{hid}", headers=world["owner"]).json()["emergency_vet_authorization"]["authorized"]
    review = client.get("/api/editor-sources/care_editor_emergency",
                        params={"subject_id": hid, "review": True}, headers=world["owner"])
    assert review.status_code == 200, review.text
    assert any(r["values"].get("notes") == "Owner instruction" for r in review.json()["review"])


def test_return_to_an_earlier_owner_never_restores_their_old_instruction(client, world, historical_note):
    db, hid = world["db"], world["hid"]
    db.horse_transfers.insert_one({**historical_note, "id": hid + "-away", "created_at": "2024-01-02T00:00:00Z",
                                   "to_owner_id": "B"})
    db.horse_transfer_requests.insert_one({"id": hid + "-back", "horse_id": hid, "status": "accepted",
                                          "accepted_at": "2024-01-02T12:00:00Z", "from_owner_user_id": "B",
                                          "to_owner_user_id": world["owner_id"]})
    assert _read(client, world).get("state") == "lapsed"
    assert not client.get(f"/api/horses/{hid}", headers=world["owner"]).json().get("emergency_vet_authorization")


def test_inconclusive_historical_ownership_keeps_the_legacy_record_lapsed(client, world, historical_note):
    db, hid, owner = world["db"], world["hid"], world["owner_id"]
    note = {"id": historical_note["id"]}
    # An incomplete before-list could hide a removed co-owner, even if the issuer remained.
    db.horse_transfers.update_one(note, {"$unset": {"from_owner_people": ""}})
    assert _read(client, world).get("state") == "lapsed"
    db.horse_transfers.update_one(note, {"$set": {"from_owner_people": [owner, "co-owner"]}})
    assert _read(client, world).get("state") == "lapsed"
    db.horse_transfers.update_one(note, {"$set": {"from_owner_people": [owner]}})
    db.horses.update_one({"id": hid}, {"$set": {"secondary_owner_ids": ["new-owner-without-history"]}})
    assert _read(client, world).get("state") == "lapsed"
    db.horses.update_one({"id": hid}, {"$unset": {"secondary_owner_ids": ""}})
    db.horses.update_one({"id": hid}, {"$set": {"emergency_vet_owner_change": {
        "transfer_id": "verified-sale", "at": "2024-01-02T00:00:00Z", "ended_record": True}}})
    assert _read(client, world).get("state") == "lapsed"
    db.horses.update_one({"id": hid}, {"$unset": {"emergency_vet_owner_change": ""}})
    # Today's contact link cannot establish what an older, differently named transfer actually did.
    historical_contact = hid + "-historical-owner"
    db.owners.insert_one({"id": historical_contact, "barn_id": world["bid"], "user_id": owner})
    db.horse_transfers.update_one(note, {"$set": {"from_owner_id": historical_contact}})
    assert _read(client, world).get("state") == "lapsed"
    db.horse_transfers.update_one(note, {"$unset": {"from_owner_id": ""}})
    assert _read(client, world).get("state") == "lapsed"
    db.horse_transfers.delete_one(note)
    assert _read(client, world).get("state") == "lapsed"


def test_a_new_sale_records_the_end_of_a_proven_historical_instruction(client, world, historical_note):
    db, hid = world["db"], world["hid"]
    buyer = db.users.find_one({"barn_id": world["bid"], "role": "horse_owner", "id": {"$ne": world["owner_id"]}})
    response = client.post(f"/api/horses/{hid}/transfer", headers=world["mgr"],
                           json={"transfer_status": "completed", "to_owner_id": buyer["id"], "reason": "Sale"})
    assert response.status_code == 200, response.text
    view = _read(client, world, world["other"])
    assert view.get("state") == "lapsed" and view.get("owner_change_confirmed") is True
    assert view.get("owner_changed_at") == response.json()["created_at"]
    horse = db.horses.find_one({"id": hid})
    assert horse["emergency_vet_owner_change"]["ended_record"] is True
    assert horse["emergency_vet_authorization"] is None

    # No fresh instruction was issued before the second sale. The returning owner still needs one.
    returned = client.post(f"/api/horses/{hid}/transfer", headers=world["mgr"],
                           json={"transfer_status": "completed", "to_owner_id": world["owner_id"], "reason": "Sale"})
    assert returned.status_code == 200, returned.text
    again = _read(client, world)
    assert again.get("state") == "lapsed" and not again["set"]
    assert not again.get("owner_change_confirmed") and not again.get("owner_changed_at")


@pytest.mark.parametrize("write_mode", ["ordinary", "with-request-id"])
def test_horse_edit_returns_only_the_current_emergency_record(client, world, historical_note, write_mode):
    db, hid = world["db"], world["hid"]
    db.horses.update_one({"id": hid}, {"$set": {"emergency_vet_authorization.owner_period": [None, None]}})

    def edit(before, after):
        body = {"training_goals": after}
        if write_mode == "with-request-id":
            body.update({"base": {"training_goals": before}, "request_id": "profile-care-" + after})
        response = client.patch(f"/api/horses/{hid}", headers=world["mgr"], json=body)
        assert response.status_code == 200, response.text
        assert response.json()["training_goals"] == after
        return response.json()

    first = edit(None, "first")
    assert first["emergency_vet_authorization"]["authorized"] is True
    assert first["emergency_vet_authorization"]["max_amount"] == 500
    # A synthetic historical sale predates the current reader's ownership. An ordinary profile edit
    # must give the same effective instruction as the dedicated card and the general horse read.
    db.horse_transfers.update_one({"id": historical_note["id"]}, {"$set": {"from_owner_id": "previous-owner"}})
    db.horses.update_one({"id": hid}, {"$set": {"emergency_vet_owner_change": {
        "transfer_id": historical_note["id"], "at": historical_note["created_at"], "ended_record": True}}})
    second = edit("first", "second")
    assert not second.get("emergency_vet_authorization")
    assert "emergency_vet_owner_change" not in second
    assert _read(client, world, world["mgr"]).get("state") == "lapsed"
    assert second.get("emergency_vet_authorization") == client.get(
        f"/api/horses/{hid}", headers=world["mgr"]).json().get("emergency_vet_authorization")
    assert "owner_period" not in first["emergency_vet_authorization"]
    if write_mode == "with-request-id":
        replayed = edit("first", "second")
        assert not replayed.get("emergency_vet_authorization")
        assert "emergency_vet_owner_change" not in replayed
        initial = client.patch(f"/api/horses/{hid}", headers=world["mgr"], json={
            "training_goals": "first", "base": {"training_goals": None}, "request_id": "profile-care-first"})
        assert initial.status_code == 200 and initial.json()["training_goals"] == "second"
        assert not initial.json().get("emergency_vet_authorization")
        assert "emergency_vet_owner_change" not in initial.json()


def test_edit_keeps_an_empty_response_if_the_horse_is_gone_at_the_final_read(client, world, monkeypatch):
    from core import care_ledger_turnout

    async def remove_before_read(db, horse_id, existing, updates):
        await db.horses.delete_one({"id": horse_id, "barn_id": world["bid"]})

    monkeypatch.setattr(care_ledger_turnout, "horse_record_written", remove_before_read)
    response = client.patch(f"/api/horses/{world['hid']}", headers=world["mgr"], json={"training_goals": "first"})
    assert response.status_code == 200 and response.json() is None


@pytest.mark.parametrize("shape,keep", [
    ("record-to-user", True), ("user-to-record", True), ("mixed", True), ("two-records", True), ("moved-contact", True),
    ("billing-only", False), ("unlinked", False), ("co-owner", False), ("unknown-co-owner", False),
    ("different-user", False), ("contact-with-unknown-person", False), ("colliding-id", False), ("wrong-field", False),
    ("malformed-contact", False), ("list-in-scalar", False), ("scalar-in-list", False), ("new-colliding-contact-field", False),
])
def test_a_transfer_preserves_only_the_same_verified_owner_through_record_aliases(client, world, shape, keep):
    db, hid, user = world["db"], world["hid"], world["owner_id"]
    other = db.users.find_one({"barn_id": world["bid"], "role": "horse_owner", "id": {"$ne": user}})["id"]
    _set(client, world)
    contact, second = hid + "-owner", hid + "-second"
    links = {"user_id": user}
    if shape == "billing-only":
        links = {"account_user_id": user, "payer_user_id": user}
    if shape == "unlinked":
        links = {}
    if shape == "list-in-scalar":
        links = {"user_id": [user]}
    if shape == "scalar-in-list":
        links = {"user_ids": user}
    if shape == "malformed-contact":
        links = {"user_ids": [user, 7]}
    if shape == "contact-with-unknown-person":
        links = {"user_ids": [user, "unresolved"]}
    original_barn = "previous-barn" if shape == "moved-contact" else world["bid"]
    db.owners.insert_many([{"id": contact, "barn_id": original_barn, **links},
                           {"id": second, "barn_id": world["bid"], "linked_user_id": user}])
    if shape == "colliding-id":
        db.users.insert_one({"id": contact, "email": hid + "@example.invalid", "barn_id": world["bid"]})
    source = user if shape == "user-to-record" else contact
    target = second if shape in ("user-to-record", "two-records") else (other if shape == "different-user" else user)
    previous = {"owner_id": source, "primary_owner_id": source}
    if shape == "mixed":
        previous.update({"owner_user_id": user, "owner_user_ids": [user]})
    if shape == "wrong-field":
        previous.update({"owner_id": user, "primary_owner_id": user, "owner_user_id": contact})
    if shape in ("co-owner", "unknown-co-owner"):
        previous["secondary_owner_ids"] = [other if shape == "co-owner" else "unresolved"]
    if shape == "new-colliding-contact-field":
        db.owners.insert_one({"id": user, "barn_id": world["bid"], "user_id": other})
        previous = {"owner_user_id": user, "owner_user_ids": [user]}
        db.horses.update_one({"id": hid}, {"$unset": {"owner_id": "", "primary_owner_id": ""}})
    db.horses.update_one({"id": hid}, {"$set": previous})
    result = client.post(f"/api/horses/{hid}/transfer", headers=world["mgr"],
                         json={"transfer_status": "completed", "to_owner_id": target, "reason": "Owner record"})
    assert result.status_code == 200, result.text
    view = _read(client, world, world["mgr"])
    if keep:
        assert view["set"] and view["authorized"] and view["max_amount"] == 500
    else:
        assert view.get("state") == "lapsed" and not view["authorized"]
        if shape == "different-user":
            assert view.get("owner_change_confirmed") is True and view.get("owner_changed_at")
        else:
            assert not view.get("owner_change_confirmed") and not view.get("owner_changed_at")


@pytest.mark.parametrize("shape", ["string", "empty-list", "false"])
def test_staff_horse_list_survives_a_malformed_legacy_record(client, world, shape):
    from core.emergency_vet_record import RECORD

    db, hid = world["db"], world["hid"]
    db.horses.update_one({"id": hid}, {"$set": {RECORD: {"authorized": True, "max_amount": 150}}})
    bad = {"string": "private legacy text", "empty-list": [], "false": False}[shape]
    other = hid + "-invalid"
    db.horses.insert_one({"id": other, "name": "Old profile", "status": "active", "owner_id": world["owner_id"],
                          "barn_id": world["bid"], RECORD: bad})
    listing = client.get("/api/horses", headers=world["mgr"])
    assert listing.status_code == 200, listing.text
    rows = {row["id"]: row for row in listing.json()}
    assert rows[hid][RECORD]["max_amount"] == 150
    assert rows[other][RECORD] is None
    card = client.get(f"/api/horses/{other}/emergency-authorization", headers=world["mgr"])
    assert card.status_code == 200, card.text
    assert card.json().get("state") == "lapsed" and not card.json()["set"]
    assert not card.json().get("owner_changed_at")
    assert "private legacy text" not in card.text


@pytest.mark.parametrize("resource", ["list", "detail"])
@pytest.mark.parametrize("history", ["same-owner", "sale"])
def test_provider_horse_routes_keep_proven_notes_and_hide_seller_instructions(client, world, historical_note, resource, history):
    from core.emergency_vet_record import CHANGE, RECORD

    db, hid = world["db"], world["hid"]
    url = "/api/horses" if resource == "list" else f"/api/horses/{hid}"
    db.horses.update_one({"id": hid}, {"$set": {RECORD + ".owner_period": [None, None]}})

    def get_horse():
        response = client.get(url, headers=world["prov"])
        assert response.status_code == 200, response.text
        body = response.json()
        return next(row for row in body if row["id"] == hid) if resource == "list" else body

    if history == "sale":
        db.horse_transfers.update_one({"id": historical_note["id"]}, {"$set": {
            "from_owner_id": "previous-owner", "from_owner_people": ["previous-owner"]}})
        row = get_horse()
        assert not row.get(RECORD), "the provider must not receive the seller's standing instruction"
    else:
        row = get_horse()
        assert row[RECORD] and row[RECORD]["max_amount"] == 500, "the provider sees the verified same-owner instruction"
        assert "owner_period" not in row[RECORD]
    assert CHANGE not in row


@pytest.mark.parametrize("collision", [False, True], ids=["unlinked-record", "user-and-record-collision"])
def test_a_fallback_contact_id_cannot_prove_historical_continuity(client, world, historical_note, collision):
    db, hid = world["db"], world["hid"]
    ref = hid + "-unresolved"
    db.owners.insert_one({"id": ref, "barn_id": world["bid"]})
    if collision:
        db.users.insert_one({"id": ref, "email": hid + "@example.invalid", "barn_id": world["bid"]})
    db.horses.update_one({"id": hid}, {"$set": {"owner_id": ref}})
    db.horse_transfers.update_one({"id": historical_note["id"]}, {"$set": {
        "from_owner_id": ref, "to_owner_id": ref, "from_owner_people": [ref]}})
    view = _read(client, world, world["mgr"])
    assert view.get("state") == "lapsed" and not view["set"]
    assert not view.get("owner_change_confirmed") and not view.get("owner_changed_at")


def test_historical_direct_user_note_can_match_the_same_person_named_twice_today(client, world, historical_note):
    db, hid, owner = world["db"], world["hid"], world["owner_id"]
    contact = hid + "-owner-contact"
    db.owners.insert_one({"id": contact, "barn_id": world["bid"], "user_id": owner})
    db.horses.update_one({"id": hid}, {"$set": {"owner_id": contact, "owner_user_id": owner}})
    view = _read(client, world, world["mgr"])
    assert view["set"] and view["max_amount"] == 500
    # A dated note naming the contact instead of the account is not proof of who it represented then.
    db.horse_transfers.update_one({"id": historical_note["id"]}, {"$set": {"from_owner_id": contact, "to_owner_id": contact}})
    assert _read(client, world, world["mgr"]).get("state") == "lapsed"
