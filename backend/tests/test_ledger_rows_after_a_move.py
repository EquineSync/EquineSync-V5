"""What a horse's new barn reads of the ledger rows its old barn wrote (the lead, 15 Nov 2026: the move gap).

A facility move (unswitched, in production since promotion 77) or a sale leaves the horse's ledger-access grants and
custodian removals on the horse, each with the barn it was written in. Before this, the new barn's full readers (its
owner or manager, the assigned trainer) read those rows whole: the old barn's id, its staff by name, reasons as typed,
the history, and who was fenced from the horse. Now a row written in another barn (its barn_id isn't the horse's
barn now, or it has none) reaches a reader who does not act as the owner as a stub:

- a grant still in effect (active or pending): its id, status, category, redactions, start and end, whether it is in
  effect, and the grantee by name alone, so the new barn can see who reads the horse and end it;
- an ended grant or a held one, and every custodian removal: its kind, status and dates only;
- the fence: how many people were removed elsewhere and when, not who.

Owners, and anyone acting as owner, keep the full rows. No stored row is rewritten. The relationships read follows
the same rule, and names nobody by account id or home role unless the reader acts as owner.

The FD-27 grants harness: the real router over the fake DB."""
from __future__ import annotations

from test_horse_ledger_grants import MANAGER, OWNER, TRAINER, _client, _db, _grant, _horse, _quiet_audit, _removal  # noqa: F401

ACCESS = "/api/horses/h-bella/ledger-access"
# The horse's new barn and its manager; barn-1 is the barn it left.
NEW_MANAGER = {"id": "mgr-5", "role": "barn_manager", "barn_id": "barn-5", "email": "m5@x.test", "full_name": "Nell"}
LIVE_STUB = {"id", "status", "category", "category_label", "redactions", "redacted_fields", "starts_at", "ends_at",
             "in_effect", "grantee", "granted_by_me", "written_elsewhere"}
ENDED_STUB = {"kind", "status", "created_at", "starts_at", "ends_at", "revoked_at", "written_elsewhere"}
REMOVAL_STUB = {"kind", "status", "created_at", "approved_at", "effective_at", "cancelled_at", "undone_at",
                "written_elsewhere"}


def _strings(value):
    if isinstance(value, dict):
        return [s for k, v in value.items() for s in (k, *_strings(v))]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return [value] if isinstance(value, str) else []


def _seeded():
    """At barn-1: a trainer's grant to the vet (still in effect), a manager's grant to the farrier ended with a typed
    reason, and the trainer removed by the owner with a typed reason (so fenced). Then the horse moves to barn-5."""
    db = _db()
    db.users.rows.append(dict(NEW_MANAGER))
    live = _grant(db, TRAINER, user_id="vet-1", redactions=["billing_identity"])
    assert live.status_code == 200, live.text
    ended = _grant(db, MANAGER, user_id="farrier-1")
    assert ended.status_code == 200, ended.text
    gone = _client(db, MANAGER).post(f"{ACCESS}/{ended.json()['grant']['id']}/revoke",
                                     json={"reason": "Rude to the yard staff"})
    assert gone.status_code == 200, gone.text
    asked = _removal(db, OWNER, target_user_id="trainer-1", reason="Missed three shoeing visits")
    assert asked.status_code == 200, asked.text
    done = _client(db, OWNER).post(f"/api/horses/h-bella/custodian-removals/{asked.json()['removal']['id']}/approve",
                                   json={"successor_user_id": "trainer-2"})
    assert done.status_code == 200, done.text
    _horse(db)["barn_id"] = "barn-5"
    return db, live.json()["grant"]["id"], ended.json()["grant"]["id"], done.json()["removal"]


def _list(db, who):
    got = _client(db, who).get(ACCESS)
    assert got.status_code == 200, got.text
    return got.json()


def test_the_new_barn_reads_the_old_barns_rows_as_stubs():
    db, live_id, ended_id, removal = _seeded()
    body = _list(db, NEW_MANAGER)
    assert body["people_shown"] is True                 # rows written here would still be read whole
    live = next(i for i in body["items"] if i.get("id") == live_id)
    assert set(live) == LIVE_STUB
    assert live["grantee"] == {"full_name": "Vic"} and live["status"] == "active" and live["category"] == "provider"
    assert live["redactions"] == ["billing_identity"] and live["in_effect"] is True and live["written_elsewhere"] is True
    assert live["granted_by_me"] is False
    (ended,) = [i for i in body["items"] if i.get("status") == "revoked"]
    assert set(ended) == ENDED_STUB and ended["kind"] == "ledger_grant" and ended["revoked_at"]
    (gone,) = body["custodian_removals"]
    assert set(gone) == REMOVAL_STUB and gone["kind"] == "custodian_removal" and gone["status"] == "approved"
    assert gone["effective_at"] == removal["effective_at"]
    # The fence: how many and when, not who.
    assert body["removed_custodian_user_ids"] == []
    assert body["removed_elsewhere"] == {"count": 1, "dates": [removal["effective_at"]]}
    said = _strings(body)
    for word in ("barn-1", "Rude to the yard staff", "Missed three shoeing visits", "Tess", "Mo", "trainer-1",
                 "mgr-1", "owner-1", "vet-1", "farrier-1", ended_id, removal["id"]):
        assert word not in said, word


def test_a_grant_still_in_effect_from_the_old_barn_stays_endable_and_its_answer_is_a_stub():
    db, live_id, _ended, _removal_row = _seeded()
    r = _client(db, NEW_MANAGER).post(f"{ACCESS}/{live_id}/revoke", json={"reason": "Not our vet"})
    assert r.status_code == 200, r.text
    grant = r.json()["grant"]
    assert set(grant) == ENDED_STUB and grant["status"] == "revoked" and grant["written_elsewhere"] is True
    again = _client(db, NEW_MANAGER).post(f"{ACCESS}/{live_id}/revoke", json={"reason": "Not our vet"})
    assert again.status_code == 200 and again.json()["noop"] is True
    assert set(again.json()["grant"]) == ENDED_STUB
    assert "barn-1" not in _strings(r.json()) + _strings(again.json())


def test_the_owner_reads_every_row_whole_after_the_move():
    db, live_id, ended_id, removal = _seeded()
    body = _list(db, OWNER)
    by_id = {i["id"]: i for i in body["items"]}
    assert by_id[live_id]["barn_id"] == "barn-1" and by_id[live_id]["grantee"]["full_name"] == "Vic"
    assert by_id[ended_id]["revoke_reason"] == "Rude to the yard staff" and "written_elsewhere" not in by_id[ended_id]
    (gone,) = body["custodian_removals"]
    assert gone["reason"] == "Missed three shoeing visits" and gone["target"]["full_name"] == "Tess"
    assert body["removed_custodian_user_ids"] == ["trainer-1"] and "removed_elsewhere" not in body
    r = _client(db, OWNER).post(f"{ACCESS}/{live_id}/revoke", json={"reason": "Changed vets"})
    assert r.status_code == 200 and r.json()["grant"]["barn_id"] == "barn-1"


def test_a_row_with_no_barn_on_it_counts_as_another_barns():
    db = _db()
    made = _grant(db, MANAGER, user_id="vet-1")
    assert made.status_code == 200, made.text
    row = next(g for g in db.horse_access_grants.rows if g["id"] == made.json()["grant"]["id"])
    row.pop("barn_id")
    (item,) = _list(db, MANAGER)["items"]
    assert set(item) == LIVE_STUB and item["grantee"] == {"full_name": "Vic"}
    row["barn_id"] = None
    (item,) = _list(db, MANAGER)["items"]
    assert set(item) == LIVE_STUB
    (item,) = _list(db, OWNER)["items"]
    assert "written_elsewhere" not in item and item["grantee"]["full_name"] == "Vic"


def test_moved_away_and_back_each_barn_reads_its_own_rows_whole():
    db, live_id, ended_id, _removal_row = _seeded()
    there = _grant(db, NEW_MANAGER, user_id="farrier-1")         # written at barn-5
    assert there.status_code == 200, there.text
    there_id = there.json()["grant"]["id"]
    by_id = {i.get("id"): i for i in _list(db, NEW_MANAGER)["items"]}
    assert by_id[there_id]["barn_id"] == "barn-5" and "written_elsewhere" not in by_id[there_id]
    _horse(db)["barn_id"] = "barn-1"                              # and back
    body = _list(db, MANAGER)
    by_id = {i.get("id"): i for i in body["items"]}
    assert by_id[live_id]["barn_id"] == "barn-1" and "written_elsewhere" not in by_id[live_id]
    assert by_id[there_id].keys() == LIVE_STUB and by_id[there_id]["grantee"] == {"full_name": "Fay"}
    assert any(i.get("revoke_reason") == "Rude to the yard staff" for i in body["items"])
    (gone,) = body["custodian_removals"]
    assert gone["reason"] == "Missed three shoeing visits" and "written_elsewhere" not in gone
    assert body["removed_custodian_user_ids"] == ["trainer-1"] and body["removed_elsewhere"] == {"count": 0, "dates": []}
    assert "barn-5" not in _strings(body)


def test_the_relationships_read_names_nobody_by_account_or_home_role_for_the_new_barn():
    db, live_id, ended_id, removal_row = _seeded()
    got = _client(db, NEW_MANAGER).get("/api/horses/h-bella/relationships")
    assert got.status_code == 200, got.text
    items = got.json()["items"]
    people = [i["person"] for i in items if not i["source_record"].startswith("barn:")]
    assert people and all(p.get("id") is None for p in people)
    said = _strings(items)
    for word in ("barn-1", "trainer-1", "owner-1", "vet-1", "horse_owner", "Tess", "Fay", ended_id,
                 f"grant:{ended_id}", f"custodian_removal:{removal_row['id']}", removal_row["id"]):
        assert word not in said, word
    trainer = next(i for i in items if i["source_record"].endswith(":trainer"))
    assert trainer["person"]["role"] == "trainer"                # the assignment, not a home role
    (gone,) = [i for i in items if i["source_record"].startswith("custodian_removal")]
    assert gone["person"] == {"id": None, "name": None, "role": "trainer", "withheld": "removed at another barn"}
    assert gone["source_record"] == "custodian_removal"
    grant = next(i for i in items if i["type"] == "provider" and i["status"] == "current")
    assert grant["person"]["name"] == "Vic" and grant["source_record"] == f"grant:{live_id}"
    (ended,) = [i for i in items if i["source_record"] == "grant"]
    assert ended["person"] == {"id": None, "name": None, "role": None, "withheld": "given at another barn"}
    assert ended["scope"] == [] and ended["status"] == "historical"
    # The owner still reads everyone, by account id.
    owner_items = _client(db, OWNER).get("/api/horses/h-bella/relationships").json()["items"]
    assert next(i for i in owner_items if i["source_record"].startswith("custodian_removal"))["person"]["id"] == "trainer-1"


def _review(db, who):
    """The access editor's review (GET /editor-sources/care_editor_access_ledger?review=true), as the route builds it."""
    import asyncio

    from core import recovery_access_editors as editors
    from core.care_editor_review import project
    from core.recovery_care_editors import SOURCE_VERSION
    context = {"adapter": "care_editor_access_ledger", "subject_id": "h-bella", "record_id": None,
               "source_version": SOURCE_VERSION}
    snapshot = asyncio.run(editors.snapshot(db, dict(who), context))
    return snapshot, project(snapshot, context)


def test_the_access_editor_review_shows_the_new_barn_the_same_stubs():
    db, live_id, ended_id, removal = _seeded()
    snapshot, review = _review(db, NEW_MANAGER)
    said = _strings(review)
    for word in ("Missed three shoeing visits", "trainer-1", "trainer-2", "vet-1", "farrier-1", ended_id,
                 removal["id"]):
        assert word not in said, word
    grants = [r["values"] for r in review if r["label"] == "horse access grants"]
    assert {"id": live_id, "grant_type": "ledger_view", "category": "provider", "status": "active",
            "redactions": ["billing_identity"], "written_elsewhere": True} in grants
    assert {"label": "custodian removal requests",
            "values": {"status": "approved", "created_at": removal["created_at"], "written_elsewhere": True}} in review
    (horse,) = [r["values"] for r in review if r["label"] == "horses"]
    assert horse["removed_custodian_user_ids"] == [] and horse["removed_elsewhere"]["count"] == 1
    assert horse["ledger_viewer_user_ids"] == []          # another barn's grantee by name only, never by account
    # The rows stay whole in the evidence, which guards the write; the owner's review is whole and carries no stubs.
    assert any(r.get("reason") == "Missed three shoeing visits" for r in snapshot["_access_rows"]["custodian_removal_requests"])
    owner_snapshot, owner_review = _review(db, OWNER)
    assert "_review_stubs" not in owner_snapshot and "Missed three shoeing visits" in _strings(owner_review)


def test_the_assigned_trainer_reads_as_trainer_never_by_their_home_role():
    db, _live, _ended, _removal_row = _seeded()
    _horse(db)["trainer_id"] = "mgr-1"               # assigned as trainer; a manager of the barn the horse left
    items = _client(db, NEW_MANAGER).get("/api/horses/h-bella/relationships").json()["items"]
    trainer = next(i for i in items if i["source_record"].endswith(":trainer"))
    assert trainer["person"] == {"id": None, "name": "Mo", "role": "trainer"}
    assert "barn_manager" not in _strings(items)


def test_a_grant_past_its_end_reads_as_ended_in_the_listing_and_the_editor_review():
    db, live_id, _ended, _removal_row = _seeded()
    row = next(g for g in db.horse_access_grants.rows if g["id"] == live_id)
    row["ends_at"] = "2026-01-01T00:00:00+00:00"           # still stored active, but over
    items = _list(db, NEW_MANAGER)["items"]
    assert all(i.get("id") != live_id for i in items)
    assert sum(1 for i in items if i.get("status") == "expired" and set(i) == ENDED_STUB) == 1
    _snapshot, review = _review(db, NEW_MANAGER)
    grants = [r["values"] for r in review if r["label"] == "horse access grants"]
    assert {"grant_type": "ledger_view", "status": "expired", "created_at": row["created_at"],
            "written_elsewhere": True} in grants
    assert live_id not in _strings(review)


def test_a_trainer_who_moved_with_the_horse_can_still_end_a_grant_they_gave_at_the_old_barn():
    """CodeRabbit on #1483: the live stub says whether this reader gave the grant (a boolean about the reader, naming
    nobody), so the panel offers End to the trainer who gave it, as revoking allows."""
    db = _db()
    made = _grant(db, TRAINER, user_id="vet-1")
    assert made.status_code == 200, made.text
    gid = made.json()["grant"]["id"]
    _horse(db)["barn_id"] = "barn-5"                                  # the horse moves, and its trainer with it
    next(u for u in db.users.rows if u["id"] == "trainer-1")["barn_id"] = "barn-5"
    moved = {**TRAINER, "barn_id": "barn-5"}
    (item,) = _list(db, moved)["items"]
    assert set(item) == LIVE_STUB and item["granted_by_me"] is True and item["written_elsewhere"] is True
    assert _client(db, moved).post(f"{ACCESS}/{gid}/revoke", json={"reason": "Done"}).status_code == 200


def test_another_barns_pending_invite_names_no_address_in_relationships():
    """CodeRabbit on #1483: a pending grant to someone not yet signed up reads by name alone, as the listing does: no
    masked address from another barn."""
    db = _db()
    db.users.rows.append(dict(NEW_MANAGER))
    invited = _grant(db, MANAGER, email="newvet@private-practice.test")
    assert invited.status_code == 200, invited.text
    _horse(db)["barn_id"] = "barn-5"
    items = _client(db, NEW_MANAGER).get("/api/horses/h-bella/relationships").json()["items"]
    entry = next(i for i in items if i["source_record"] == f"grant:{invited.json()['grant']['id']}")
    assert "invited_as" not in entry["person"] and entry["status"] == "pending"
    assert not any("private-practice.test" in w for w in _strings(items))
    owner_items = _client(db, OWNER).get("/api/horses/h-bella/relationships").json()["items"]
    assert any(i["person"].get("invited_as") == "n…@private-practice.test" for i in owner_items)


# ---- the #1483 follow-up (the lead, 15 Nov 2026) ----------------------------------------------------------------

def _moved_with(db, *people):
    """The horse moves to barn-5, and these people's accounts with it."""
    _horse(db)["barn_id"] = "barn-5"
    for p in people:
        next(u for u in db.users.rows if u["id"] == p["id"])["barn_id"] = "barn-5"
    return [{**p, "barn_id": "barn-5"} for p in people]


def test_the_removal_impact_shows_a_non_owner_another_barns_grants_as_stubs_and_no_email(_quiet_audit):
    db = _db()
    db.users.rows.append(dict(NEW_MANAGER))
    named = _grant(db, TRAINER, user_id="vet-1")
    invited = _grant(db, TRAINER, email="newvet@private-practice.test")
    assert named.status_code == 200 and invited.status_code == 200, (named.text, invited.text)
    _moved_with(db, TRAINER)                                   # the trainer comes too, and is a custodian here
    asked = _removal(db, NEW_MANAGER, target_user_id="trainer-1", reason="Starting with a new trainer here")
    assert asked.status_code == 200, asked.text
    rid = asked.json()["removal"]["id"]
    impact = _client(db, NEW_MANAGER).get(f"/api/horses/h-bella/custodian-removals/{rid}/impact")
    assert impact.status_code == 200, impact.text
    grants = {g["id"]: g for g in impact.json()["issued_grants"]}
    assert grants[named.json()["grant"]["id"]] == {
        "id": named.json()["grant"]["id"], "grant_type": "ledger_view", "category": "provider", "status": "active",
        "ends_at": None, "grantee": {"full_name": "Vic"}, "written_elsewhere": True}
    assert grants[invited.json()["grant"]["id"]]["grantee"] is None
    said = _strings(impact.json())
    assert not any("private-practice.test" in w for w in said) and "barn-1" not in said
    whole = _client(db, OWNER).get(f"/api/horses/h-bella/custodian-removals/{rid}/impact").json()
    assert {g.get("grantee_email") for g in whole["issued_grants"]} >= {"newvet@private-practice.test"}
    assert all("written_elsewhere" not in g and "barn_id" not in g for g in whole["issued_grants"])


def test_relationships_hide_another_barns_provider_and_past_owner_row_ids():
    db, _live, _ended, _removal_row = _seeded()
    db.horse_provider_assignments.rows.append({"id": "pa-old", "horse_id": "h-bella", "barn_id": "barn-1",
                                               "provider_user_id": "farrier-1", "status": "active", "category": "farrier"})
    db.horse_transfer_requests.rows.append({"id": "t-old", "horse_id": "h-bella", "status": "accepted",
                                            "from_owner_user_id": "prior-1", "to_owner_user_id": "owner-1",
                                            "accepted_at": "2026-09-01T00:00:00+00:00"})
    db.users.rows.append({"id": "prior-1", "role": "horse_owner", "barn_id": "barn-1", "full_name": "Pip"})
    items = _client(db, NEW_MANAGER).get("/api/horses/h-bella/relationships").json()["items"]
    said = _strings(items)
    assert "provider_assignment:pa-old" not in said and "transfer:t-old" not in said and "Fay" not in said
    (old,) = [i for i in items if i["source_record"] == "provider_assignment"]
    assert old["person"] == {"id": None, "name": None, "role": None, "withheld": "provided at another barn"}
    assert old["scope"] == [] and old["status"] == "suspended"
    assert any(i["source_record"] == "transfer" and i["person"]["name"] == "Pip" for i in items)
    mine = {i["source_record"] for i in _client(db, OWNER).get("/api/horses/h-bella/relationships").json()["items"]}
    assert {"provider_assignment:pa-old", "transfer:t-old"} <= mine


def test_cancelling_another_barns_removal_answers_with_a_stub_and_files_here(_quiet_audit):
    db = _db()
    asked = _removal(db, MANAGER, target_user_id="trainer-1", reason="Missed three shoeing visits")
    assert asked.status_code == 200, asked.text
    (moved,) = _moved_with(db, MANAGER)                       # the manager who opened it now works at barn-5
    done = _client(db, moved).post(f"/api/horses/h-bella/custodian-removals/{asked.json()['removal']['id']}/cancel",
                                   json={"reason": "Not needed after the move"})
    assert done.status_code == 200, done.text
    assert set(done.json()["removal"]) == REMOVAL_STUB and done.json()["removal"]["status"] == "cancelled"
    (event,) = [a for a in _quiet_audit if a["action"] == "custodian_removal.cancelled"]
    assert event["barn_id"] == "barn-5"


def test_ending_another_barns_grant_is_filed_under_the_barn_that_ended_it(_quiet_audit):
    db, live_id, _ended, _removal_row = _seeded()
    _quiet_audit.clear()
    assert _client(db, NEW_MANAGER).post(f"{ACCESS}/{live_id}/revoke", json={"reason": "Not our vet"}).status_code == 200
    (event,) = [a for a in _quiet_audit if a["action"] == "ledger_grant.revoked"]
    assert event["barn_id"] == "barn-5"


def test_the_move_editors_review_shows_no_account_id_lists_of_the_horse():
    from core.care_editor_review import project
    horse = {"id": "h-bella", "name": "Bella", "owner_id": "owner-1", "removed_custodian_user_ids": ["trainer-1"],
             "ledger_viewer_user_ids": ["vet-1"], "leasee_user_ids": ["lessee-1"], "listing_status": "not_listed"}
    for form in ("horse_move", "horse_move_action"):
        review = project({"_access_rows": {"horses": [horse]}}, {"adapter": f"care_editor_{form}"})
        (row,) = [r["values"] for r in review if r["label"] == "horses"]
        assert row["name"] == "Bella"
        assert not {"removed_custodian_user_ids", "ledger_viewer_user_ids", "leasee_user_ids"} & set(row), form


def test_ending_grants_with_an_approval_files_them_where_it_was_approved_and_names_no_old_grantee(_quiet_audit):
    """Independent review of #1500: the approval's own grant endings are filed under the horse's barn too, and an event
    filed away from the grant's barn carries no grantee account id."""
    db = _db()
    issued = _grant(db, TRAINER, user_id="vet-1")
    assert issued.status_code == 200, issued.text
    gid = issued.json()["grant"]["id"]
    asked = _removal(db, OWNER, target_user_id="trainer-1", reason="Moving to a new trainer")
    assert asked.status_code == 200, asked.text
    _horse(db)["barn_id"] = "barn-5"
    next(u for u in db.users.rows if u["id"] == "trainer-2")["barn_id"] = "barn-5"
    _quiet_audit.clear()
    done = _client(db, OWNER).post(f"/api/horses/h-bella/custodian-removals/{asked.json()['removal']['id']}/approve",
                                   json={"successor_user_id": "trainer-2", "end_issued_grant_ids": [gid]})
    assert done.status_code == 200, done.text
    (event,) = [a for a in _quiet_audit if a["action"] == "ledger_grant.revoked"]
    assert event["barn_id"] == "barn-5" and "grantee_user_id" not in event["metadata"]


def test_a_grant_written_here_shows_a_non_owner_no_invitee_address_in_the_impact(_quiet_audit):
    db = _db()
    invited = _grant(db, TRAINER, email="newvet@private-practice.test")
    assert invited.status_code == 200, invited.text
    asked = _removal(db, MANAGER, target_user_id="trainer-1", reason="Starting with a new trainer")
    assert asked.status_code == 200, asked.text
    impact = _client(db, MANAGER).get(f"/api/horses/h-bella/custodian-removals/{asked.json()['removal']['id']}/impact")
    (g,) = impact.json()["issued_grants"]
    assert "grantee_email" not in g and "written_elsewhere" not in g and g["id"] == invited.json()["grant"]["id"]


def test_a_current_provider_here_stays_named_and_the_owners_cancel_answers_whole(_quiet_audit):
    db = _db()
    db.horse_provider_assignments.rows.append({"id": "pa-here", "horse_id": "h-bella", "barn_id": "barn-1",
                                               "provider_user_id": "farrier-1", "status": "active", "category": "farrier"})
    items = _client(db, MANAGER).get("/api/horses/h-bella/relationships").json()["items"]
    here = next(i for i in items if i["source_record"] == "provider_assignment:pa-here")
    assert here["person"]["name"] == "Fay" and here["status"] == "current"
    asked = _removal(db, OWNER, target_user_id="trainer-1", reason="Moving to a new trainer")
    _horse(db)["barn_id"] = "barn-5"
    _quiet_audit.clear()
    done = _client(db, OWNER).post(f"/api/horses/h-bella/custodian-removals/{asked.json()['removal']['id']}/cancel",
                                   json={"reason": "Changed my mind"})
    assert done.status_code == 200, done.text
    assert done.json()["removal"]["reason"] == "Moving to a new trainer" and "written_elsewhere" not in done.json()["removal"]
    (event,) = [a for a in _quiet_audit if a["action"] == "custodian_removal.cancelled"]
    assert event["barn_id"] == "barn-5"


def test_the_access_reviews_still_show_the_horses_id_lists():
    from core.care_editor_review import project
    horse = {"id": "h-bella", "name": "Bella", "removed_custodian_user_ids": ["trainer-1"],
             "ledger_viewer_user_ids": ["vet-1"]}
    review = project({"_access_rows": {"horses": [horse]}}, {"adapter": "care_editor_access_ledger"})
    (row,) = [r["values"] for r in review if r["label"] == "horses"]
    assert row["removed_custodian_user_ids"] == ["trainer-1"] and row["ledger_viewer_user_ids"] == ["vet-1"]
