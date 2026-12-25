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
    assert all(item["label"] != "Authorization Record" for item in review)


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


def _shown(row):
    """The amount a horse read shows, or "none" when it carries no instruction at all (the field null or absent)."""
    from core.emergency_vet_record import RECORD

    return "none" if row.get(RECORD) is None else row[RECORD].get("max_amount")


def _instruction_on_every_read(client, world):
    """What each product read this PR guards shows of the instruction: the card and incident read (owner, manager,
    provider), the horse detail (owner, manager), the staff horse list, the provider's list and detail, and the editor
    review."""
    from core.emergency_vet_record import CHANGE, RECORD

    hid, seen = world["hid"], {}
    for role in ("owner", "mgr", "prov"):
        view = _read(client, world, world[role])
        seen["card:" + role] = (view.get("state"), view["set"], view.get("authorized"), view.get("max_amount"),
                                bool(view.get("owner_change_confirmed")), view.get("owner_changed_at"))
    for role in ("owner", "mgr"):
        detail = client.get(f"/api/horses/{hid}", headers=world[role])
        assert detail.status_code == 200, detail.text
        seen["detail:" + role] = _shown(detail.json())
        assert CHANGE not in detail.json()
    listing = client.get("/api/horses", headers=world["mgr"])
    assert listing.status_code == 200, listing.text
    seen["list:mgr"] = _shown(next(row for row in listing.json() if row["id"] == hid))
    for name, url in (("provider-list", "/api/horses"), ("provider-detail", f"/api/horses/{hid}")):
        got = client.get(url, headers=world["prov"])
        assert got.status_code == 200, got.text
        row = next(r for r in got.json() if r["id"] == hid) if name == "provider-list" else got.json()
        seen[name] = _shown(row)
        assert CHANGE not in row and "owner_period" not in (row.get(RECORD) or {})
    review = client.get("/api/editor-sources/care_editor_emergency",
                        params={"subject_id": hid, "review": True}, headers=world["owner"])
    assert review.status_code == 200, review.text
    seen["review"] = any(r["values"].get("notes") == "Owner instruction" for r in review.json()["review"])
    return seen


ENDED = {**{"card:" + r: ("lapsed", False, None, None, False, None) for r in ("owner", "mgr", "prov")},
         "detail:owner": "none", "detail:mgr": "none", "list:mgr": "none", "provider-list": "none", "provider-detail": "none",
         "review": False}


@pytest.mark.parametrize("origin", ["legacy", "no-prior-sale", "recorded-sale"])
def test_an_older_instruction_with_a_same_owner_note_after_it_reads_as_ended(client, world, historical_note, origin):
    """The lead's ruling on #2024: an instruction saved before the horse's latest ownership stamp has ended, whatever
    the transfer notes say. A note naming the same owner before and after cannot show a co-owner removed with it whose
    record has no linked account; the card says what a change of owner without confirmation says."""
    db, hid = world["db"], world["hid"]
    if origin == "recorded-sale":
        previous = {"id": hid + "-acquisition", "horse_id": hid, "status": "accepted", "accepted_at": "2023-12-01T00:00:00Z"}
        db.horse_transfer_requests.insert_one(dict(previous))
        bound = [previous["id"], previous["accepted_at"]]
    elif origin == "no-prior-sale":
        bound = [None, None]
    if origin != "legacy":
        db.horses.update_one({"id": hid}, {"$set": {"emergency_vet_authorization.owner_period": bound}})
    assert _instruction_on_every_read(client, world) == ENDED


@pytest.mark.parametrize("stamp", ["none-and-no-recorded-change", "unstamped-change-before-it", "before-the-instruction"])
def test_an_older_instruction_with_no_ownership_stamp_after_it_stays_current(client, world, historical_note, stamp):
    """Set by a current owner, with no stamp or recorded change of hands at or after it."""
    db, hid = world["db"], world["hid"]
    unstamp = {"$unset": {"ownership_transfer_last_id": "", "ownership_transfer_last_at": ""}}
    if stamp == "none-and-no-recorded-change":
        db.horses.update_one({"id": hid}, unstamp)
        db.horse_transfers.delete_one({"id": historical_note["id"]})
    elif stamp == "unstamped-change-before-it":
        db.horses.update_one({"id": hid}, unstamp)
        db.horse_transfers.update_one({"id": historical_note["id"]}, {"$set": {"created_at": "2023-12-31T00:00:00Z"}})
    else:
        db.horses.update_one({"id": hid}, {"$set": {"ownership_transfer_last_at": "2023-12-31T00:00:00Z"}})
        db.horse_transfers.update_one({"id": historical_note["id"]}, {"$set": {"created_at": "2023-12-31T00:00:00Z"}})
    assert _instruction_on_every_read(client, world) == _current()


def _current():
    state = ("set" if sg.emergency_authority_enabled() else None, True, True, 500, False, None)
    return {**{"card:" + r: state for r in ("owner", "mgr", "prov")},
            "detail:owner": 500, "detail:mgr": 500, "list:mgr": 500, "provider-list": 500, "provider-detail": 500,
            "review": True}


def _note(client, world, to_owner_id):
    response = client.post(f"/api/horses/{world['hid']}/transfer", headers=world["mgr"],
                           json={"transfer_status": "completed", "to_owner_id": to_owner_id, "reason": "Recorded"})
    assert response.status_code == 200, response.text
    return response.json()


def test_a_same_owner_note_on_an_unstamped_horse_keeps_a_current_instruction_until_a_later_sale(client, world, historical_note):
    """The note stamps the horse and carries its empty period through. The instruction is bound to that period in the
    same update, so the note itself never reads as a change of hands that ended it; a later sale still ends it."""
    from core.emergency_vet_record import RECORD

    db, hid = world["db"], world["hid"]
    db.horses.update_one({"id": hid}, {"$unset": {"ownership_transfer_last_id": "", "ownership_transfer_last_at": ""}})
    db.horse_transfers.delete_one({"id": historical_note["id"]})
    assert _instruction_on_every_read(client, world) == _current()
    same = _note(client, world, world["owner_id"])
    stored = db.horses.find_one({"id": hid})
    assert stored["ownership_transfer_last_id"] == same["id"]
    assert stored[RECORD]["owner_period"] == [None, None] and stored[RECORD]["max_amount"] == 500
    assert _instruction_on_every_read(client, world) == _current()
    buyer = db.users.find_one({"barn_id": world["bid"], "role": "horse_owner", "id": {"$ne": world["owner_id"]}})
    _note(client, world, buyer["id"])
    view = _read(client, world, world["other"])
    assert view.get("state") == "lapsed" and view.get("owner_change_confirmed") is True and not view["set"]
    assert db.horses.find_one({"id": hid})[RECORD] is None


@pytest.mark.parametrize("ended_by", ["an-unstamped-sale", "its-setter-no-longer-an-owner"])
def test_a_same_owner_note_after_an_unstamped_sale_clears_the_instruction_it_ended(client, world, historical_note, ended_by):
    """An earlier change of hands with no stamp, or a setter who can no longer write as the owner, has already ended the
    instruction; a same-owner note now clears it in the same update rather than leaving the end to a later read."""
    from core.emergency_vet_record import CHANGE, RECORD

    db, hid = world["db"], world["hid"]
    db.horses.update_one({"id": hid}, {"$unset": {"ownership_transfer_last_id": "", "ownership_transfer_last_at": ""}})
    if ended_by == "its-setter-no-longer-an-owner":
        db.horse_transfers.delete_one({"id": historical_note["id"]})
        db.horses.update_one({"id": hid}, {"$set": {RECORD + ".updated_by_user_id": "previous-owner"}})
    _note(client, world, world["owner_id"])
    stored = db.horses.find_one({"id": hid})
    assert stored[RECORD] is None and stored[CHANGE]["ended_record"] is True
    assert _instruction_on_every_read(client, world) == ENDED


@pytest.mark.parametrize("history", ["completed-note-after-it", "accepted-request-after-it", "undated-note",
                                     "set-by-someone-no-longer-an-owner", "change-on-a-profile-merged-into-it"])
def test_an_unstamped_horses_older_instruction_ends_on_a_later_or_undated_change(client, world, historical_note, history):
    """Management notes wrote no ownership stamp before #1083, so a horse sold then has none. On such a horse, an
    instruction saved before ownership periods were recorded has ended when any recorded change of hands is dated at or
    after it or cannot be dated, or when the person who set it can no longer write as the owner."""
    db, hid = world["db"], world["hid"]
    db.horses.update_one({"id": hid}, {"$unset": {"ownership_transfer_last_id": "", "ownership_transfer_last_at": ""}})
    note = {"id": historical_note["id"]}
    if history == "accepted-request-after-it":
        db.horse_transfers.delete_one(note)
        db.horse_transfer_requests.insert_one({"id": hid + "-request", "horse_id": hid, "status": "accepted",
                                               "accepted_at": "2024-01-02T00:00:00Z"})
    elif history == "undated-note":
        db.horse_transfers.update_one(note, {"$set": {"created_at": "not a date"}})
    elif history == "set-by-someone-no-longer-an-owner":
        db.horse_transfers.delete_one(note)
        db.horses.update_one({"id": hid}, {"$set": {"emergency_vet_authorization.updated_by_user_id": "previous-owner"}})
    elif history == "change-on-a-profile-merged-into-it":
        # A profile merged into this one keeps its own recorded changes; the change is on it, not on this horse.
        db.horses.insert_one({"id": hid + "-merged", "barn_id": world["bid"], "name": "Old profile", "status": "active",
                              "lifecycle_state": "merged", "merged_into_horse_id": hid})
        db.horse_transfers.update_one(note, {"$set": {"horse_id": hid + "-merged"}})
    assert _instruction_on_every_read(client, world) == ENDED


def test_return_to_an_earlier_owner_never_restores_their_old_instruction(client, world, historical_note):
    db, hid = world["db"], world["hid"]
    db.horse_transfers.insert_one({**historical_note, "id": hid + "-away", "created_at": "2024-01-02T00:00:00Z",
                                   "to_owner_id": "B"})
    db.horse_transfer_requests.insert_one({"id": hid + "-back", "horse_id": hid, "status": "accepted",
                                          "accepted_at": "2024-01-02T12:00:00Z", "from_owner_user_id": "B",
                                          "to_owner_user_id": world["owner_id"]})
    assert _read(client, world).get("state") == "lapsed"
    assert not client.get(f"/api/horses/{hid}", headers=world["owner"]).json().get("emergency_vet_authorization")


def test_a_new_sale_after_an_older_instruction_ended_records_the_end_without_confirming_a_change(client, world, historical_note):
    db, hid = world["db"], world["hid"]
    buyer = db.users.find_one({"barn_id": world["bid"], "role": "horse_owner", "id": {"$ne": world["owner_id"]}})
    response = client.post(f"/api/horses/{hid}/transfer", headers=world["mgr"],
                           json={"transfer_status": "completed", "to_owner_id": buyer["id"], "reason": "Sale"})
    assert response.status_code == 200, response.text
    view = _read(client, world, world["other"])
    # The instruction had already ended at the same-owner note, so this sale ends nothing in force.
    assert view.get("state") == "lapsed" and not view["set"]
    assert not view.get("owner_change_confirmed") and not view.get("owner_changed_at")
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
    # Current at first: saved with no sale before it, and no ownership stamp since.
    db.horses.update_one({"id": hid}, {"$set": {"emergency_vet_authorization.owner_period": [None, None]},
                                       "$unset": {"ownership_transfer_last_id": "", "ownership_transfer_last_at": ""}})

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
    db.horses.update_one({"id": hid}, {"$set": {
        "ownership_transfer_last_id": historical_note["id"], "ownership_transfer_last_at": historical_note["created_at"],
        "emergency_vet_owner_change": {"transfer_id": historical_note["id"], "at": historical_note["created_at"],
                                       "ended_record": True}}})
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


# #1597 paragraph 10: with CARE_EMERGENCY_CLAUSE_ENABLED on, the owner chooses on the horse's emergency vet authorization
# which emergency care clause applies where its barn and its trainer both have one, and staff read the choice.

@pytest.fixture
def clause_on(monkeypatch):
    from core import emergency_care_clause_records as records
    monkeypatch.setenv(records.SWITCH_ENV, "1")


def _set_with(client, world, **extra):
    return client.put(_url(world), json={**BODY, **extra}, headers=world["owner"])


def test_with_the_clause_switch_off_no_choice_is_read_or_stored(client, world):
    assert _set_with(client, world, clause_applies="barn").status_code == 200
    assert not {"clause_applies", "clause_choice_offered"} & set(_read(client, world))
    stored = world["db"].horses.find_one({"id": world["hid"]})["emergency_vet_authorization"]
    assert "clause_applies" not in stored


def test_the_owner_chooses_which_clause_applies_and_staff_read_it(client, world, clause_on):
    read = _read(client, world)
    assert (read["clause_choice_offered"], read["clause_applies"]) == (True, None)      # nothing chosen: the trainer's
    assert _set_with(client, world, clause_applies="barn").json()["clause_applies"] == "barn"
    assert _read(client, world, world["mgr"])["clause_applies"] == "barn"               # staff, on the incident
    assert _set_with(client, world, clause_applies="trainer").status_code == 200
    assert _read(client, world)["clause_applies"] == "trainer"
    assert _set_with(client, world, clause_applies=None).status_code == 200            # null keeps it (8021765743)
    assert _read(client, world)["clause_applies"] == "trainer"
    assert _set_with(client, world, clause_applies="").status_code == 200              # an empty value clears it
    assert _read(client, world)["clause_applies"] is None
    rows = list(world["db"].audit_log.find({"action": "horse.emergency_authorization_set"}, {"_id": 0, "metadata": 1}))
    assert sorted(str(r["metadata"]["clause_applies"]) for r in rows) == ["None", "barn", "trainer", "trainer"]   # each save logs it


@pytest.mark.parametrize("choice", ["both", "Barn", 1, True, ["barn"]], ids=["both", "capitalised", "number", "bool", "list"])
def test_a_choice_other_than_the_barns_or_the_trainers_is_refused(client, world, clause_on, choice):
    assert _set_with(client, world, clause_applies="barn").status_code == 200
    assert _set_with(client, world, clause_applies=choice).status_code == 422
    assert _read(client, world)["clause_applies"] == "barn"                             # nothing changed


def test_a_sale_ends_the_choice_with_the_rest_of_the_instruction(client, world, clause_on):
    assert _set_with(client, world, clause_applies="barn").status_code == 200
    _sold(world, "2099-01-01T00:00:00+00:00")
    read = _read(client, world)
    assert read["state"] == "lapsed" and read["clause_choice_offered"] is True and "clause_applies" not in read


# The lead on #1588 (8021765743): an owner's Update from an older copy of the app sends no clause_applies, and the route
# replaces the whole record, so the stored choice was cleared and the trainer's clause then applied unseen. A save that
# leaves the choice out, or sends null, now keeps the current owner's stored choice; an empty value clears it; an earlier
# owner's never carries. Both save paths: the record's PUT and the card's care editor command.

def _stored(world):
    return world["db"].horses.find_one({"id": world["hid"]})["emergency_vet_authorization"]


def _command(client, world, data, request_id):
    """A save as the card makes it: through the care editor's command, whose checks run before it is claimed."""
    from core import recovery_care_editors
    source = client.get("/api/editor-sources/care_editor_emergency", headers=world["owner"], params={"subject_id": world["hid"]})
    assert source.status_code == 200, source.text
    return client.post("/api/editor-commands/care_editor_emergency/save", headers=world["owner"], json={
        "request_id": request_id, "base_version": source.json()["source_version"], "data": data,
        "context": {"subject_id": world["hid"], "record_id": None, "source_version": recovery_care_editors.SOURCE_VERSION}})


def _save(path, client, world, request_id, **extra):
    if path == "put":
        return client.put(_url(world), json={**BODY, **extra}, headers=world["owner"])
    return _command(client, world, {**BODY, **extra}, request_id)


PATHS = ["put", "command"]


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("sent", ["absent", "null"])
def test_a_save_that_leaves_the_choice_out_keeps_the_stored_one(client, world, clause_on, path, sent):
    assert _set_with(client, world, clause_applies="barn").status_code == 200
    extra = {} if sent == "absent" else {"clause_applies": None}
    saved = _save(path, client, world, f"choice-{path}-{sent}", max_amount=900, **extra)
    assert saved.status_code == 200, saved.text
    assert (_stored(world)["max_amount"], _stored(world)["clause_applies"]) == (900, "barn")
    assert _read(client, world)["clause_applies"] == "barn"
    assert _read(client, world, world["mgr"])["clause_applies"] == "barn"              # staff read the owner's choice


@pytest.mark.parametrize("path", PATHS)
def test_an_empty_choice_clears_the_stored_one(client, world, clause_on, path):
    assert _set_with(client, world, clause_applies="barn").status_code == 200
    saved = _save(path, client, world, f"choice-{path}-empty", clause_applies="")
    assert saved.status_code == 200, saved.text
    assert _stored(world)["clause_applies"] is None
    assert _read(client, world)["clause_applies"] is None                               # the trainer's applies


@pytest.mark.parametrize("path", PATHS)
def test_an_earlier_owners_choice_never_carries(client, world, clause_on, path):
    assert _set_with(client, world, clause_applies="barn").status_code == 200
    _sold(world, "2099-01-01T00:00:00+00:00")
    saved = _save(path, client, world, f"choice-{path}-sold")                          # the new period's first save
    assert saved.status_code == 200, saved.text
    assert _stored(world)["clause_applies"] is None
    assert _read(client, world)["clause_applies"] is None


def test_a_first_save_with_no_choice_records_none_chosen(client, world, clause_on):
    """Nothing stored and nothing sent: the record says none was chosen (the trainer's applies), and the save's audit row
    names it, as every save's does while the choice is offered."""
    assert client.put(_url(world), json=BODY, headers=world["owner"]).status_code == 200
    assert "clause_applies" in _stored(world) and _stored(world)["clause_applies"] is None
    [row] = list(world["db"].audit_log.find({"action": "horse.emergency_authorization_set"}, {"_id": 0, "metadata": 1}))
    assert "clause_applies" in row["metadata"] and row["metadata"]["clause_applies"] is None


def test_with_the_clause_switch_off_a_save_keeps_the_stored_choice(client, world, clause_on, monkeypatch):
    """As with the procedure items: off, a save reads no choice from its body, and the stored one stays as it is."""
    from core import emergency_care_clause_records as records
    assert _set_with(client, world, clause_applies="barn").status_code == 200
    monkeypatch.delenv(records.SWITCH_ENV)
    assert _set_with(client, world, clause_applies="trainer").status_code == 200
    assert _stored(world)["clause_applies"] == "barn"
    monkeypatch.setenv(records.SWITCH_ENV, "1")
    assert _read(client, world)["clause_applies"] == "barn"


# #1588: the record's name is "Authorization Record" wherever the app names it.

def test_the_owner_only_refusal_names_the_authorization_record(client, world):
    put = client.put(_url(world), json=BODY, headers=world["mgr"])
    assert put.status_code == 403, put.text
    assert put.json()["detail"] == "Only the horse's owner sets the Authorization Record"


def test_the_care_editor_review_lists_a_current_record_as_the_authorization_record():
    from core import care_editor_review
    horse = {"id": "h", "owner_id": "owner",
             "emergency_vet_authorization": {**BODY, "updated_at": "2026-12-01T00:00:00Z"}}
    labels = [item["label"] for item in care_editor_review.project({"horse": horse}, {"adapter": "care_editor_emergency"})]
    assert "Authorization Record" in labels
    assert "Emergency veterinary authorization" not in labels


def test_the_capability_matrix_names_the_authorization_record():
    from core import care_capability_matrix as matrix
    assert matrix.action("emergency_authorization").label == "Save the owner's Authorization Record"


def test_the_owner_replaces_an_instruction_a_recorded_change_of_hands_ended(client, world, historical_note):
    """end_by_recorded_changes ends a legacy instruction in what it returns but leaves it stored, so the save's
    compare-and-set (the lead's 8061578772 on #1588) pins what is stored, and the owner's new instruction replaces it."""
    from core.emergency_vet_record import RECORD

    db, hid = world["db"], world["hid"]
    db.horses.update_one({"id": hid}, {"$unset": {"ownership_transfer_last_id": "", "ownership_transfer_last_at": ""}})
    assert _instruction_on_every_read(client, world) == ENDED
    assert db.horses.find_one({"id": hid})[RECORD]["notes"] == "Owner instruction"
    put = client.put(_url(world), json={**BODY, "max_amount": 800}, headers=world["owner"])
    assert put.status_code == 200, put.text
    stored = db.horses.find_one({"id": hid})[RECORD]
    assert stored["max_amount"] == 800 and stored.get("notes") != "Owner instruction"
