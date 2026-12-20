"""#1588: a horse owner's lists of approved and excluded vets, kept in the emergency veterinary authorization.

Behind CARE_EMERGENCY_VET_LISTS_ENABLED (off unless set). The switch gates writing the lists, and offering paragraph 3 of
the emergency care clause ("not listed as excluded"); it never hides lists already stored, since a clause in force may
name them. The lists sit inside the authorization object, so its rules apply to them: the owner or a minor owner's
verified guardian writes them, whoever reads the record reads them, and a sale ends them (test_horse_transfer_continuity).
A provider reads the approved vets but never the excluded ones: the provider reading can be the vet the owner excluded.
In-process, real app and database."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))
from test_horse_documents_a9 import world  # noqa: E402,F401
from test_horse_documents_minor_owner import guardian, minor  # noqa: E402

from core import emergency_vet_lists as vet_lists  # noqa: E402
from core import recovery_care_editors  # noqa: E402
from core.editor_commands import COLLECTION as COMMAND_RECEIPTS  # noqa: E402

BODY = {"authorized": True, "max_amount": 500, "call_owner_first": True, "preferred_vet": "Dr Cy Lane"}
ADA = {"name": "Dr Ada Hart", "phone": "555-0101", "practice": "Hart Equine"}
BO = {"name": "Dr Bo Crane"}
LISTS = {"approved_vets": [ADA], "excluded_vets": [BO]}
STORED = {"approved_vets": [ADA], "excluded_vets": [{"name": "Dr Bo Crane", "phone": None, "practice": None}]}
KEYS = {"approved_vets", "excluded_vets", "vet_lists_offered"}


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv(vet_lists.ENV, "1")


def _url(world):
    return f"/api/horses/{world['hid']}/emergency-authorization"


def _read(client, world, who="owner", headers=None):
    got = client.get(_url(world), headers=headers or world[who])
    assert got.status_code == 200, got.text
    return got.json()


def _put(client, world, body, headers=None):
    return client.put(_url(world), json=body, headers=headers or world["owner"])


def _saved(client, world, body=None, headers=None):
    put = _put(client, world, body or {**BODY, **LISTS}, headers)
    assert put.status_code == 200, put.text
    return put.json()


def _stored(world):
    return world["db"].horses.find_one({"id": world["hid"]})["emergency_vet_authorization"]


# ------------------------------------------------------------------ the switch

def test_off_with_nothing_stored_the_read_has_no_list_keys(client, world):
    _saved(client, world, BODY)
    for who in ("owner", "mgr", "prov"):
        assert not KEYS & set(_read(client, world, who)), who


def test_off_a_put_stores_no_lists(client, world):
    _saved(client, world)
    assert not {"approved_vets", "excluded_vets"} & set(_stored(world))


def test_on_with_nothing_stored_the_read_offers_the_lists_and_has_no_list_keys(client, world, on):
    read = _read(client, world)
    assert read["vet_lists_offered"] is True and not {"approved_vets", "excluded_vets"} & set(read)


def test_a_stored_list_shows_whatever_the_switch_says(client, world, monkeypatch, on):
    _saved(client, world)
    monkeypatch.delenv(vet_lists.ENV)
    for who in ("owner", "mgr"):
        read = _read(client, world, who)
        assert (read["approved_vets"], read["excluded_vets"]) == (STORED["approved_vets"], STORED["excluded_vets"]), who
        assert "vet_lists_offered" not in read


def test_off_a_put_ignores_list_keys_and_keeps_the_stored_lists(client, world, monkeypatch, on):
    _saved(client, world)
    monkeypatch.delenv(vet_lists.ENV)
    changed = _saved(client, world, {**BODY, "max_amount": 900, "approved_vets": [], "excluded_vets": [ADA]})
    assert changed["max_amount"] == 900.0
    assert (changed["approved_vets"], changed["excluded_vets"]) == (STORED["approved_vets"], STORED["excluded_vets"])
    assert {k: _stored(world)[k] for k in STORED} == STORED
    _saved(client, world, BODY)                                     # a body without lists erases nothing either
    assert {k: _stored(world)[k] for k in STORED} == STORED


def test_off_a_put_never_carries_lists_from_an_ended_ownership_period(client, world):
    db = world["db"]
    db.horses.update_one({"id": world["hid"]}, {"$set": {
        "ownership_transfer_last_id": "t-new", "ownership_transfer_last_at": "2026-06-01T00:00:00+00:00",
        "emergency_vet_authorization": {**BODY, **STORED, "updated_at": "2026-01-01T00:00:00+00:00",
                                        "owner_period": ["t-old", "2025-01-01T00:00:00+00:00"]}}})
    assert not KEYS & set(_read(client, world))                     # the earlier period's lists are not shown
    _saved(client, world, BODY)
    assert not {"approved_vets", "excluded_vets"} & set(_stored(world))


# ------------------------------------------------------------------ who writes and who reads

def test_on_the_owner_saves_both_lists_and_staff_read_both(client, world, on):
    saved = _saved(client, world)
    assert (saved["approved_vets"], saved["excluded_vets"]) == (STORED["approved_vets"], STORED["excluded_vets"])
    assert {k: _stored(world)[k] for k in STORED} == STORED
    staff = _read(client, world, "mgr")
    assert staff["viewer"] == "facility" and staff["can_edit"] is False
    assert (staff["approved_vets"], staff["excluded_vets"]) == (STORED["approved_vets"], STORED["excluded_vets"])


def test_staff_another_owner_and_a_minor_owner_write_no_lists(client, world, on):
    assert _put(client, world, {**BODY, **LISTS}, world["mgr"]).status_code == 403
    assert _put(client, world, {**BODY, **LISTS}, world["other"]).status_code == 404
    _saved(client, world)
    minor(world)
    assert _put(client, world, {**BODY, "approved_vets": [], "excluded_vets": []}).status_code == 403
    read = _read(client, world)
    assert read["viewer"] == "minor_owner" and read["can_edit"] is False
    assert (read["approved_vets"], read["excluded_vets"]) == (STORED["approved_vets"], STORED["excluded_vets"])
    assert {k: _stored(world)[k] for k in STORED} == STORED


def test_a_minor_owners_verified_guardian_writes_the_lists(client, world, on):
    headers, _ = guardian(client, world)
    saved = _saved(client, world, headers=headers)
    assert saved["excluded_vets"] == STORED["excluded_vets"] and _stored(world)["set_as"] == "guardian"


def test_a_provider_reads_the_approved_vets_but_not_the_excluded_ones_on_the_record(client, world, on):
    _saved(client, world)
    read = _read(client, world, "prov")
    assert read["viewer"] == "provider" and read["approved_vets"] == STORED["approved_vets"]
    assert "excluded_vets" not in read and "Dr Bo Crane" not in str(read)


def test_a_providers_horse_reads_carry_no_excluded_vets(client, world, on):
    _saved(client, world)
    one = client.get(f"/api/horses/{world['hid']}", headers=world["prov"])
    assert one.status_code == 200, one.text
    listed = client.get("/api/horses", headers=world["prov"])
    assert listed.status_code == 200, listed.text
    for horse in (one.json(), next(h for h in listed.json() if h["id"] == world["hid"])):
        record = horse["emergency_vet_authorization"]
        assert record["approved_vets"] == STORED["approved_vets"] and "excluded_vets" not in record
        assert "Dr Bo Crane" not in str(horse)


def test_the_audit_row_counts_the_lists_and_names_no_vet(client, world, on):
    _saved(client, world)
    row = world["db"].audit_log.find_one({"action": "horse.emergency_authorization_set", "resource_id": world["hid"]})
    assert (row["metadata"]["approved_vets"], row["metadata"]["excluded_vets"]) == (1, 1)
    assert "Dr Ada Hart" not in str(row) and "Dr Bo Crane" not in str(row)


def test_the_care_editor_keeps_the_lists_in_its_draft():
    assert {"approved_vets", "excluded_vets"} <= recovery_care_editors.FORMS["emergency"]


# ------------------------------------------------------------------ what a list may hold

def _vets(n, phone="555-0100"):
    return [{"name": f"Dr Vet {i}", "phone": phone} for i in range(n)]


@pytest.mark.parametrize("lists,words", [
    ({"approved_vets": [{"name": "Dr Ada Hart"}]}, "phone"),
    ({"approved_vets": [{"name": "Dr Ada Hart", "phone": "  "}]}, "phone"),
    ({"approved_vets": [{"phone": "555-0101"}]}, "name"),
    ({"excluded_vets": [{"name": " ", "phone": "555-0101"}]}, "name"),
    ({"approved_vets": _vets(11)}, "Approved Vets holds at most 10"),
    ({"excluded_vets": _vets(11, phone=None)}, "Excluded Vets holds at most 10"),
    ({"approved_vets": [{**ADA, "email": "ada@example.test"}]}, "email"),
    ({"approved_vets": "Dr Ada Hart"}, "Approved Vets"),
    ({"excluded_vets": ["Dr Bo Crane"]}, "Excluded Vets"),
    ({"approved_vets": [{**ADA, "phone": 5550101}]}, "phone"),
    ({"approved_vets": [{**ADA, "name": "D" * 121}]}, "120"),
    ({"excluded_vets": [{**BO, "practice": "P" * 121}]}, "120"),
    ({"excluded_vets": [{**BO, "phone": "5" * 41}]}, "40"),
    ({"approved_vets": [ADA], "excluded_vets": [{"name": " dr ada hart ", "practice": "HART EQUINE"}]}, "both"),
    ({"approved_vets": [ADA], "excluded_vets": [{"name": "Dr  Ada   Hart", "practice": "Hart  Equine"}]}, "both"),
    ({"approved_vets": [ADA], "excluded_vets": [{"name": "Dr Ada Hart"}]}, "both"),        # no practice: any practice
    ({"approved_vets": [{"name": "Dr Ada Hart", "phone": "555-0101"}], "excluded_vets": [{"name": "Dr Ada Hart", "practice": "Other Clinic"}]},
     "both"),
    ({"excluded_vets": [{"name": "dr cy lane"}]}, "preferred"),
    ({"excluded_vets": [{"name": "Dr  Cy  Lane", "practice": "Lane Vets"}]}, "preferred"),
])
def test_a_list_that_breaks_a_rule_is_refused_in_words_and_nothing_is_stored(client, world, on, lists, words):
    refused = _put(client, world, {**BODY, **lists})
    assert refused.status_code == 422, refused.text
    assert words in refused.json()["detail"]
    assert world["db"].horses.find_one({"id": world["hid"]}).get("emergency_vet_authorization") is None


def test_ten_a_list_an_excluded_vet_without_a_phone_and_one_name_in_two_practices_are_accepted(client, world, on):
    lists = {"approved_vets": [*_vets(9), ADA],
             "excluded_vets": [*({"name": f"Dr Out {i}"} for i in range(9)), {"name": "Dr Ada Hart", "practice": "Other Clinic"}]}
    saved = _saved(client, world, {**BODY, **lists})
    assert len(saved["approved_vets"]) == len(saved["excluded_vets"]) == 10
    assert saved["excluded_vets"][0] == {"name": "Dr Out 0", "phone": None, "practice": None}


def test_a_list_the_save_leaves_out_stays_as_stored_and_an_empty_one_clears_it(client, world, on):
    first = _saved(client, world, BODY)                             # nothing stored, none sent: none stored
    assert not {"approved_vets", "excluded_vets"} & set(first) and not {"approved_vets", "excluded_vets"} & set(_stored(world))
    _saved(client, world)
    kept = _saved(client, world, {**BODY, "max_amount": 900})          # an older page or draft sends no lists
    assert (kept["approved_vets"], kept["excluded_vets"]) == (STORED["approved_vets"], STORED["excluded_vets"])
    _saved(client, world, {**BODY, "approved_vets": None})          # null is left out too
    assert {k: _stored(world)[k] for k in STORED} == STORED
    cleared = _saved(client, world, {**BODY, "approved_vets": []})
    assert (cleared["approved_vets"], cleared["excluded_vets"]) == ([], STORED["excluded_vets"])
    assert (_stored(world)["approved_vets"], _stored(world)["excluded_vets"]) == ([], STORED["excluded_vets"])


def test_a_save_is_checked_against_the_list_it_leaves_as_stored(client, world, on):
    _saved(client, world)                                           # Dr Bo Crane is excluded
    both = _put(client, world, {**BODY, "approved_vets": [{"name": "Dr Bo Crane", "phone": "555-0199"}]})
    assert both.status_code == 422 and "Dr Bo Crane is on both Approved Vets and Excluded Vets" in both.json()["detail"]
    preferred = _put(client, world, {**BODY, "preferred_vet": "dr bo crane"})
    assert preferred.status_code == 422 and preferred.json()["detail"] == "Your preferred vet is listed as excluded. Change one of them."
    assert _stored(world)["preferred_vet"] == "Dr Cy Lane" and {k: _stored(world)[k] for k in STORED} == STORED


def _command(client, world, data, request_id):
    """A save as the card makes it: through the care editor's command, whose checks run before it is claimed."""
    source = client.get("/api/editor-sources/care_editor_emergency", headers=world["owner"], params={"subject_id": world["hid"]})
    assert source.status_code == 200, source.text
    return client.post("/api/editor-commands/care_editor_emergency/save", headers=world["owner"], json={
        "request_id": request_id, "base_version": source.json()["source_version"], "data": data,
        "context": {"subject_id": world["hid"], "record_id": None, "source_version": recovery_care_editors.SOURCE_VERSION}})


@pytest.mark.parametrize("switch, words", [("on", "Your preferred vet is listed as excluded. Change one of them."),
                                           ("off", "Dr Bo Crane is on your Excluded Vets list. Choose another preferred vet.")])
def test_the_cards_save_is_refused_before_its_claim_when_its_preferred_vet_is_a_stored_excluded_one(client, world, monkeypatch, on,
                                                                                                    switch, words):
    _saved(client, world)                                           # Dr Bo Crane is excluded
    if switch == "off":
        monkeypatch.delenv(vet_lists.ENV)
    receipts = world["db"][COMMAND_RECEIPTS].count_documents({})
    refused = _command(client, world, {**BODY, "preferred_vet": "Dr Bo Crane"}, f"vet-lists-preferred-{switch}")  # holds no lists
    assert refused.status_code == 422, refused.text
    assert words in str(refused.json()["detail"])
    assert world["db"][COMMAND_RECEIPTS].count_documents({}) == receipts   # nothing claimed: the editor shows and releases it
    assert _stored(world)["preferred_vet"] == "Dr Cy Lane" and {k: _stored(world)[k] for k in STORED} == STORED


def test_the_cards_save_through_its_editor_command_stores_the_lists(client, world, on):
    saved = _command(client, world, {**BODY, **LISTS}, "vet-lists-save")
    assert saved.status_code == 200, saved.text
    assert {k: _stored(world)[k] for k in STORED} == STORED


def test_the_cards_save_keeps_a_list_it_leaves_out_and_clears_an_empty_one(client, world, on):
    _saved(client, world)
    for request_id, data in (("vet-lists-absent", {**BODY, "max_amount": 900}),    # an older page sends no lists
                             ("vet-lists-null", {**BODY, "approved_vets": None})):  # null is left out too
        kept = _command(client, world, data, request_id)
        assert kept.status_code == 200, kept.text
        assert {k: _stored(world)[k] for k in STORED} == STORED, request_id
    cleared = _command(client, world, {**BODY, "approved_vets": []}, "vet-lists-empty")
    assert cleared.status_code == 200, cleared.text
    assert (_stored(world)["approved_vets"], _stored(world)["excluded_vets"]) == ([], STORED["excluded_vets"])


def test_off_the_preferred_vet_cannot_be_one_the_stored_lists_exclude(client, world, monkeypatch, on):
    _saved(client, world)                                           # Dr Bo Crane is excluded
    monkeypatch.delenv(vet_lists.ENV)
    refused = _put(client, world, {**BODY, "preferred_vet": " Dr  Bo Crane "})
    assert refused.status_code == 422
    assert refused.json()["detail"] == "Dr Bo Crane is on your Excluded Vets list. Choose another preferred vet."
    assert _stored(world)["preferred_vet"] == "Dr Cy Lane"
    assert _saved(client, world, {**BODY, "preferred_vet": "Dr Ada Hart"})["preferred_vet"] == "Dr Ada Hart"   # approved: fine


def test_the_switch_is_registered_with_the_others_and_off_unless_set(monkeypatch):
    env = (TESTS.parent / ".env.example").read_text(encoding="utf-8")
    assert env.count(f"{vet_lists.ENV}=\n") == 1
    monkeypatch.delenv(vet_lists.ENV, raising=False)
    assert vet_lists.enabled() is False
    for value, on in (("true", True), ("1", True), ("on", True), ("", False), ("false", False), ("no", False)):
        monkeypatch.setenv(vet_lists.ENV, value)
        assert vet_lists.enabled() is on, value
