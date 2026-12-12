"""#1780, the fourth family (the acting lead's decision of 7 Dec on #1780): delegated authority reaches no further than
the delegator's own, for operations and training writes. This first slice is the six feature modules that are written
under a delegable capability and name a horse: stall map, waitlist and pasture schedule (``operations:write``), and
training plans, competitions and ride GPS (``training:write``).

With ``IDENTITY_FEATURES=delegated_reach``, creating, changing or archiving one of their records needs the module's
capability for every horse each version of the record may be about, each judged on its own
(``core.delegation.require_for_horse_ids``). So a delegate writes no record about a horse their delegator was removed
from (``core.module_reach`` says how a record's horses are read), and a delegator demoted to a role without the
capability passes on nothing. Names are read against this barn's horses only, and an id is that horse wherever it is
now: these modules have no fence, so the delegator writes their records by role whatever horse they name, and a name
left here by a horse now in another barn is open to the delegate as it is to the delegator. The stall-map and pasture
setup commands ask it before they claim a receipt. Someone who holds the capability by role is not asked.

Real app and MongoDB, with synthetic people, horses and records."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from core.auth import create_token

BARN = "barn_ops_reach"
OPS, TRAINING = "operations:write", "training:write"
USERS = {"owner_f": "horse_owner", "mgr_removed": "barn_manager", "mgr_other": "barn_manager",
         "mgr_demoted": "barn_manager", "tr_removed": "trainer", "tr_other": "trainer", "tr_demoted": "trainer",
         "ws_d": "working_student", "groom_d": "groom", "bo_d": "barn_owner"}
# For each capability: a delegator removed from Comet, one who reaches it, one to demote, and a delegate who holds the
# capability only by delegation (a working student writes no operations by role; a groom writes no training).
CAST = {OPS: ("mgr_removed", "mgr_other", "mgr_demoted", "ws_d"),
        TRAINING: ("tr_removed", "tr_other", "tr_demoted", "groom_d")}
REFUSED = "Insufficient permissions"   # core.permissions.require's refusal for both capabilities, word for word
MODULES = {
    "stall-map": ("stall_assignments", OPS, {"stall_id": "S1"}),
    "waitlist": ("waitlist_entries", OPS, {"client_name": "Pat"}),
    "pasture-schedule": ("pasture_schedules", OPS, {"pasture": "North"}),
    "training-plans": ("training_plans", TRAINING, {"goal": "Flatwork"}),
    "competitions": ("show_entries", TRAINING, {"show_name": "Spring Classic"}),
    "ride-gps": ("ride_gps_tracks", TRAINING, {"rider_name": "Pat"}),
}
MODULE_KEYS = sorted(MODULES)
HORSE_IDS = {"Comet": "h_fenced", "Dasher": "h_open", "Star": "h_star_a"}


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}"}


def _iso():
    return datetime.now(timezone.utc).isoformat()


def cap(key):
    return MODULES[key][1]


def name_field(key):
    return "horse_names" if key == "pasture-schedule" else "horse_name"


def named(key, name):
    """The data that names ``name`` as this module names a horse (a training plan also by its verified id)."""
    data = {name_field(key): name}
    if key == "training-plans" and name in HORSE_IDS:
        data["horse_id"] = HORSE_IDS[name]
    return data


@pytest.fixture
def db(isolated_app_database):
    """Comet is the horse mgr_removed and tr_removed were removed from. Two horses answer to Star."""
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": BARN, "status": "active", "timezone": "UTC"})
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role,
                             "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active"})
    db.horses.insert_many([
        {"id": "h_fenced", "barn_id": BARN, "name": "Comet", "status": "active", "owner_user_id": "owner_f",
         "removed_custodian_user_ids": ["mgr_removed", "tr_removed"]},
        {"id": "h_open", "barn_id": BARN, "name": "Dasher", "status": "active", "owner_user_id": "owner_f"},
        {"id": "h_star_a", "barn_id": BARN, "name": "Star", "status": "active", "owner_user_id": "owner_f"},
        {"id": "h_star_b", "barn_id": BARN, "name": "star ", "status": "active", "owner_user_id": "owner_f"}])
    for key in MODULE_KEYS:
        for tag, name in (("comet", "Comet"), ("dasher", "Dasher"), ("nobody", "Nobody Known")):
            fields = {}
            if key == "stall-map":   # stamped by the server when the row was saved (location_ids.stamp_stall)
                fields["horse_id"] = HORSE_IDS.get(name)
            if key == "pasture-schedule":   # resolved by the server, one id per name (turnout_plans)
                fields["horse_ids"] = [HORSE_IDS[name]] if name in HORSE_IDS else None
            extra = dict(MODULES[key][2])
            if key == "training-plans":
                extra.update({"trainer_user_id": "tr_removed", "trainer_name": "Tr_Removed"})
            add_record(db, MODULES[key][0], f"{key}-{tag}", {**extra, **named(key, name)}, **fields)
    return db


def add_record(db, collection, record_id, data, **fields):
    db[collection].insert_one({"id": record_id, "barn_id": BARN, "data": data, "created_at": _iso(),
                               "updated_at": _iso(), "created_by": "someone", "updated_by": "someone", **fields})


@pytest.fixture
def reach(monkeypatch):
    monkeypatch.setenv("IDENTITY_FEATURES", "delegated_reach")


def delegate(db, frm, to, caps, *, did=None):
    """A live delegation as core/delegation.grant stores it."""
    now = datetime.now(timezone.utc)
    db.delegations.insert_one({
        "id": did or f"dlg_{frm}_{to}", "barn_id": BARN, "status": "active", "from_user_id": frm,
        "from_role": USERS.get(frm), "to_user_id": to, "to_role": USERS.get(to), "capabilities": list(caps),
        "reason": "Away at a show", "starts_at": (now - timedelta(hours=1)).isoformat(),
        "ends_at": (now + timedelta(hours=24)).isoformat(), "created_at": now.isoformat()})


def create(client, key, uid, name, *, headers=None, trainer="tr_removed", **data):
    body = {**MODULES[key][2], **named(key, name), **data}
    if key == "training-plans":
        body.setdefault("trainer_user_id", trainer)
    return client.post(f"/api/feature-modules/{key}/records", headers={**h(uid), **(headers or {})}, json={"data": body})


def edit(client, key, record_id, uid, **data):
    return client.patch(f"/api/feature-modules/{key}/records/{record_id}", headers=h(uid), json={"data": data})


def archive(client, key, record_id, uid):
    return client.delete(f"/api/feature-modules/{key}/records/{record_id}", headers=h(uid))


def setup(client, module, uid, request_id, **data):
    return client.post(f"/api/onboarding/commands/{module}", headers=h(uid),
                       json={"request_id": request_id, "base_version": "new", "data": {"data": data}})


def refused(response):
    return response.status_code == 403 and response.json()["detail"] == REFUSED


def records_named(db, key, name):
    return db[MODULES[key][0]].count_documents({f"data.{name_field(key)}": name})


def row(db, key, record_id):
    return db[MODULES[key][0]].find_one({"id": record_id}, {"_id": 0})


def unanswering_store():
    async def unanswering(*args, **kwargs):
        raise RuntimeError("the store cannot answer")
    return unanswering


# ---------------- the six modules' writes ----------------

@pytest.mark.parametrize("key", MODULE_KEYS)
def test_a_delegate_of_a_removed_delegator_creates_no_record_for_that_horse_but_still_for_others(client, db, reach, key):
    removed, _, _, actor = CAST[cap(key)]
    delegate(db, removed, actor, (cap(key),))
    before = records_named(db, key, "Comet")
    response = create(client, key, actor, "Comet")
    assert refused(response), response.text
    assert records_named(db, key, "Comet") == before
    created = create(client, key, actor, "Dasher")   # the delegator still reaches this horse
    assert created.status_code == 200, created.text


@pytest.mark.parametrize("key", MODULE_KEYS)
def test_a_delegate_of_a_removed_delegator_changes_and_archives_no_record_for_that_horse(client, db, reach, key):
    removed, _, _, actor = CAST[cap(key)]
    delegate(db, removed, actor, (cap(key),))
    before = row(db, key, f"{key}-comet")
    for response in (edit(client, key, f"{key}-comet", actor, status="cancelled"),
                     archive(client, key, f"{key}-comet", actor)):
        assert refused(response), response.text
    assert row(db, key, f"{key}-comet") == before
    changed = edit(client, key, f"{key}-dasher", actor, status="cancelled")
    assert changed.status_code == 200, changed.text
    archived = archive(client, key, f"{key}-dasher", actor)
    assert archived.status_code == 200, archived.text


@pytest.mark.parametrize("key", MODULE_KEYS)
def test_a_record_is_moved_neither_onto_nor_off_a_horse_the_delegator_does_not_reach(client, db, reach, key):
    removed, _, _, actor = CAST[cap(key)]
    delegate(db, removed, actor, (cap(key),))
    onto = edit(client, key, f"{key}-dasher", actor, **named(key, "Comet"))
    off = edit(client, key, f"{key}-comet", actor, **named(key, "Dasher"))
    assert refused(onto) and refused(off), (onto.text, off.text)
    assert row(db, key, f"{key}-dasher")["data"][name_field(key)] == "Dasher"
    assert row(db, key, f"{key}-comet")["data"][name_field(key)] == "Comet"


def test_a_pasture_block_needs_the_reach_for_every_horse_it_lists(client, db, reach):
    delegate(db, "mgr_removed", "ws_d", (OPS,))
    for names in ("Dasher, Comet", "Dasher\nComet", " dasher ,  COMET "):   # split and read as turnout plans read them
        response = create(client, "pasture-schedule", "ws_d", names)
        assert refused(response), response.text
    assert db.pasture_schedules.count_documents({"data.horse_names": {"$regex": "(?i)comet"}}) == 1
    assert create(client, "pasture-schedule", "ws_d", "Dasher, Star").status_code == 200
    add_record(db, "pasture_schedules", "block-both", {"pasture": "South", "horse_names": "Dasher, Comet"})
    for response in (edit(client, "pasture-schedule", "block-both", "ws_d", status="cancelled"),
                     edit(client, "pasture-schedule", "block-both", "ws_d", horse_names="Dasher"),   # Comet taken off
                     archive(client, "pasture-schedule", "block-both", "ws_d")):
        assert refused(response), response.text
    assert row(db, "pasture-schedule", "block-both")["data"]["horse_names"] == "Dasher, Comet"
    response = edit(client, "pasture-schedule", "pasture-schedule-dasher", "ws_d", horse_names="Dasher, Comet")
    assert refused(response), response.text   # Comet added to a block


def test_a_pasture_blocks_stored_horses_are_its_horses(client, db, reach):
    # The ids the server resolved when the block was saved decide it, as they do for counting by horse.
    add_record(db, "pasture_schedules", "block-stored", {"pasture": "East", "horse_names": "Moonbeam"},
               horse_ids=["h_fenced"])
    # Its names answer to a horse the delegator reaches, so only the stored id says it is Comet's.
    add_record(db, "pasture_schedules", "block-stored-named", {"pasture": "East", "horse_names": "Dasher"},
               horse_ids=["h_fenced"])
    delegate(db, "mgr_removed", "ws_d", (OPS,))
    for response in (edit(client, "pasture-schedule", "block-stored", "ws_d", status="cancelled"),
                     archive(client, "pasture-schedule", "block-stored", "ws_d"),
                     archive(client, "pasture-schedule", "block-stored-named", "ws_d")):
        assert refused(response), response.text


def test_a_stall_rows_stored_horse_is_its_horse(client, db, reach):
    # A stall row keeps the horse the server stamped when it was saved, whatever the barn's horses are called since.
    add_record(db, "stall_assignments", "stall-stored", {"stall_id": "S7", "horse_name": "Dasher"}, horse_id="h_fenced")
    delegate(db, "mgr_removed", "ws_d", (OPS,))
    for response in (edit(client, "stall-map", "stall-stored", "ws_d", status="cancelled"),
                     archive(client, "stall-map", "stall-stored", "ws_d"),
                     # and a client naming a horse by id adds that horse
                     edit(client, "stall-map", "stall-map-dasher", "ws_d", horse_id="h_fenced")):
        assert refused(response), response.text


def test_a_change_counts_the_horses_its_names_answer_to_now_whatever_ids_the_row_stored(client, db, reach, monkeypatch):
    # A change may store the row's horses again from its names (turnout plans re-resolve a pasture block on every
    # change; a stall row is stamped again when renamed), so the names count as they read now, not only the stored ids.
    db.horses.update_one({"id": "h_fenced"}, {"$set": {"barn_name": "Moonbeam"}})
    # a horse that goes by Dasher in fullwidth letters, read as Dasher (the stall row is stamped again on that rename)
    db.horses.update_one({"id": "h_star_b"}, {"$set": {"barn_name": "\uff24\uff41\uff53\uff48\uff45\uff52",
                                                      "removed_custodian_user_ids": ["mgr_removed"]}})
    add_record(db, "pasture_schedules", "block-stale", {"pasture": "East", "horse_names": "Moonbeam", "status": "planned"},
               horse_ids=["h_open"])
    delegate(db, "mgr_removed", "ws_d", (OPS,))
    for response in (edit(client, "pasture-schedule", "block-stale", "ws_d", horse_names="moonbeam"),
                     edit(client, "stall-map", "stall-map-dasher", "ws_d", horse_name="\uff24\uff41\uff53\uff48\uff45\uff52")):
        assert refused(response), response.text
    monkeypatch.setenv("FACILITY_FEATURES", "turnout_plans")
    response = edit(client, "pasture-schedule", "block-stale", "ws_d", status="active")
    assert refused(response), response.text
    assert row(db, "pasture-schedule", "block-stale")["horse_ids"] == ["h_open"]


def test_a_training_plan_is_its_horses_by_id_after_the_horse_is_renamed(client, db, reach):
    db.horses.update_one({"id": "h_fenced"}, {"$set": {"name": "Comet II"}})
    delegate(db, "tr_removed", "groom_d", (TRAINING,))
    for response in (edit(client, "training-plans", "training-plans-comet", "groom_d", status="cancelled"),
                     archive(client, "training-plans", "training-plans-comet", "groom_d")):
        assert refused(response), response.text


def test_a_name_two_horses_answer_to_needs_the_reach_for_both(client, db, reach):
    db.horses.update_one({"id": "h_star_a"}, {"$set": {"removed_custodian_user_ids": ["tr_removed"]}})
    delegate(db, "tr_removed", "groom_d", (TRAINING,))
    for name in ("Star", "  STAR "):   # read as the fence reads a name
        response = create(client, "competitions", "groom_d", name)
        assert refused(response), response.text
    assert db.show_entries.count_documents({"data.horse_name": {"$in": ["Star", "  STAR "]}}) == 0
    db.horses.update_one({"id": "h_star_a"}, {"$set": {"removed_custodian_user_ids": []}})
    db.horses.update_one({"id": "h_star_b"}, {"$set": {"removed_custodian_user_ids": ["tr_removed"]}})
    response = create(client, "competitions", "groom_d", "Star")   # the other horse of that name, alone
    assert refused(response), response.text


def test_a_different_delegator_may_reach_each_horse_a_name_answers_to(client, db, reach):
    db.horses.update_one({"id": "h_star_a"}, {"$set": {"removed_custodian_user_ids": ["tr_removed"]}})
    db.horses.update_one({"id": "h_star_b"}, {"$set": {"removed_custodian_user_ids": ["tr_other"]}})
    delegate(db, "tr_removed", "groom_d", (TRAINING,))
    delegate(db, "tr_other", "groom_d", (TRAINING,))
    response = create(client, "competitions", "groom_d", "Star")
    assert response.status_code == 200, response.text


def test_a_barn_name_is_that_horses_name(client, db, reach):
    db.horses.update_one({"id": "h_fenced"}, {"$set": {"barn_name": "Sparky"}})
    delegate(db, "mgr_removed", "ws_d", (OPS,))
    response = create(client, "waitlist", "ws_d", "sparky")
    assert refused(response), response.text


def test_an_archived_horses_records_stay_its_own(client, db, reach):
    db.horses.insert_one({"id": "h_old", "barn_id": BARN, "name": "Old Timer", "status": "archived",
                          "archived_at": _iso(), "owner_user_id": "owner_f", "removed_custodian_user_ids": ["tr_other"]})
    add_record(db, "ride_gps_tracks", "ride-old", {"horse_name": "Old Timer", "rider_name": "Pat"})
    delegate(db, "tr_other", "groom_d", (TRAINING,))   # removed from the archived horse only
    for response in (create(client, "ride-gps", "groom_d", "Old Timer"),
                     archive(client, "ride-gps", "ride-old", "groom_d")):
        assert refused(response), response.text


def test_a_horse_merged_into_another_is_that_horse_too(client, db, reach):
    # A stall row stamped with a horse later merged into Comet is followed through the merge, as location_ids reads it.
    db.horses.insert_one({"id": "h_dup", "barn_id": BARN, "name": "Comet (duplicate)", "status": "archived",
                          "lifecycle_state": "merged", "merged_into_horse_id": "h_fenced", "owner_user_id": "owner_f"})
    add_record(db, "stall_assignments", "stall-merged", {"stall_id": "S8", "horse_name": "Comet (duplicate)"},
               horse_id="h_dup")
    delegate(db, "mgr_removed", "ws_d", (OPS,))
    for response in (edit(client, "stall-map", "stall-merged", "ws_d", status="cancelled"),
                     archive(client, "stall-map", "stall-merged", "ws_d")):
        assert refused(response), response.text


def test_a_merge_is_followed_through_every_hop_and_a_merge_cycle_ends(client, db, reach):
    # The review of 881386f6: a row stamped with a horse merged into one later merged into Comet is Comet's too; a row
    # stamped with a horse in a merge cycle that reaches no fenced horse is answered, not followed for ever.
    db.horses.insert_many([
        {"id": "h_dup1", "barn_id": BARN, "name": "Comet (first copy)", "status": "archived",
         "lifecycle_state": "merged", "merged_into_horse_id": "h_fenced", "owner_user_id": "owner_f"},
        {"id": "h_dup2", "barn_id": BARN, "name": "Comet (second copy)", "status": "archived",
         "lifecycle_state": "merged", "merged_into_horse_id": "h_dup1", "owner_user_id": "owner_f"},
        {"id": "h_loop_a", "barn_id": BARN, "name": "Loop A", "status": "archived", "lifecycle_state": "merged",
         "merged_into_horse_id": "h_loop_b", "owner_user_id": "owner_f"},
        {"id": "h_loop_b", "barn_id": BARN, "name": "Loop B", "status": "archived", "lifecycle_state": "merged",
         "merged_into_horse_id": "h_loop_a", "owner_user_id": "owner_f"}])
    add_record(db, "stall_assignments", "stall-two-hops", {"stall_id": "S8", "horse_name": "Comet (second copy)"},
               horse_id="h_dup2")
    add_record(db, "stall_assignments", "stall-loop", {"stall_id": "S9", "horse_name": "Loop A"}, horse_id="h_loop_a")
    delegate(db, "mgr_removed", "ws_d", (OPS,))
    for response in (edit(client, "stall-map", "stall-two-hops", "ws_d", status="cancelled"),
                     archive(client, "stall-map", "stall-two-hops", "ws_d")):
        assert refused(response), response.text
    assert row(db, "stall-map", "stall-two-hops").get("archived_at") is None
    response = archive(client, "stall-map", "stall-loop", "ws_d")
    assert response.status_code == 200, response.text


def test_an_archive_reads_a_stamped_row_by_its_stamp_not_its_name(client, db, reach):
    # The review of 881386f6. An archive reads the record as it stands, and a stored id decides it: a stall row stamped
    # Dasher whose name is Comet's, and a pasture block resolved to Dasher whose name answers to no horse here, are
    # Dasher's, which the delegator reaches. A change reads its names too, as it may store its horses again from them
    # (see the change test above), so it is refused here even when it only sets a status: conservative, not a leak.
    add_record(db, "stall_assignments", "stall-stamped-open", {"stall_id": "S6", "horse_name": "Comet"},
               horse_id="h_open")
    add_record(db, "pasture_schedules", "block-stored-open", {"pasture": "East", "horse_names": "Nobody Known"},
               horse_ids=["h_open"])
    delegate(db, "mgr_removed", "ws_d", (OPS,))
    assert refused(edit(client, "stall-map", "stall-stamped-open", "ws_d", status="cancelled"))
    for key, record_id in (("stall-map", "stall-stamped-open"), ("pasture-schedule", "block-stored-open")):
        response = archive(client, key, record_id, "ws_d")
        assert response.status_code == 200, (record_id, response.text)


def test_a_horse_a_client_names_by_id_must_be_reached_too(client, db, reach):
    delegate(db, "mgr_removed", "ws_d", (OPS,))
    for extra in ({"horse_id": "h_fenced"}, {"horse_ids": ["h_open", "h_fenced"]}):
        response = create(client, "waitlist", "ws_d", "Dasher", **extra)
        assert refused(response), response.text
    assert records_named(db, "waitlist", "Dasher") == 1   # only the one already on file


def test_a_name_that_is_not_text_is_read_for_the_horses_it_holds(client, db, reach):
    delegate(db, "mgr_removed", "ws_d", (OPS,))
    for value in (["Comet"], ["Dasher", "comet"]):
        response = client.post("/api/feature-modules/waitlist/records", headers=h("ws_d"),
                               json={"data": {"client_name": "Pat", "horse_name": value}})
        assert refused(response), response.text
    response = client.post("/api/feature-modules/waitlist/records", headers=h("ws_d"),
                           json={"data": {"client_name": "Pat", "horse_name": ["Prospect Pony"]}})
    assert response.status_code == 200, response.text   # a list's names are read as names: this one is no horse's
    # A name of no readable kind could be any horse here, so every horse someone was removed from.
    delegate(db, "tr_removed", "groom_d", (TRAINING,))
    response = client.post("/api/feature-modules/competitions/records", headers=h("groom_d"),
                           json={"data": {"show_name": "Spring Classic", "horse_name": {"name": "Dasher"}}})
    assert refused(response), response.text


# ---------------- whose authority counts ----------------

def test_another_current_delegator_who_reaches_the_horse_still_authorizes(client, db, reach):
    delegate(db, "mgr_removed", "ws_d", (OPS,))
    delegate(db, "mgr_other", "ws_d", (OPS,))
    assert create(client, "stall-map", "ws_d", "Comet").status_code == 200
    assert edit(client, "stall-map", "stall-map-comet", "ws_d", status="cancelled").status_code == 200


def test_writers_by_their_own_role_are_not_asked(client, db, reach):
    # These modules have no fence of their own, so someone who holds the capability by role writes as before, whoever
    # delegated to them and whichever horse the record names. A fence for these modules is not this family's.
    delegate(db, "mgr_removed", "groom_d", (OPS,))   # a groom writes operations by role
    delegate(db, "tr_removed", "mgr_other", (TRAINING,))   # a manager writes training by role
    assert create(client, "stall-map", "groom_d", "Comet").status_code == 200
    assert create(client, "competitions", "mgr_other", "Comet").status_code == 200
    assert archive(client, "ride-gps", "ride-gps-comet", "tr_removed").status_code == 200   # unchanged here


def test_a_delegate_removed_from_the_horse_holds_nothing_for_it_whoever_delegated(client, db, reach):
    db.horses.update_one({"id": "h_fenced"}, {"$push": {"removed_custodian_user_ids": "ws_d"}})
    delegate(db, "mgr_other", "ws_d", (OPS,))   # the delegator reaches Comet; the delegate was removed from it
    response = create(client, "waitlist", "ws_d", "Comet")
    assert refused(response), response.text
    assert create(client, "waitlist", "ws_d", "Dasher").status_code == 200


@pytest.mark.parametrize("key", ["stall-map", "competitions"])
def test_a_delegator_demoted_to_a_role_without_it_passes_on_nothing_while_it_lasts(client, db, reach, key):
    _, _, demoted, actor = CAST[cap(key)]
    delegate(db, demoted, actor, (cap(key),))
    db.users.update_one({"id": demoted}, {"$set": {"role": "horse_owner"}})   # neither capability there
    for response in (create(client, key, actor, "Dasher"),
                     edit(client, key, f"{key}-dasher", actor, status="cancelled"),
                     archive(client, key, f"{key}-dasher", actor)):
        assert refused(response), response.text
    grant = db.delegations.find_one({"id": f"dlg_{demoted}_{actor}"}, {"_id": 0})
    assert grant["status"] == "active" and grant["capabilities"] == [cap(key)]   # the grant itself is untouched
    db.users.update_one({"id": demoted}, {"$set": {"role": USERS[demoted]}})
    assert create(client, key, actor, "Dasher").status_code == 200


def test_a_record_naming_no_horse_here_is_fenced_by_no_removal(client, db, reach):
    # A waitlist entry may name a horse that isn't in the barn yet, and a misspelt name is no horse's. These modules have
    # no fence, so no horse here is read into such a name: the delegator's removal from Comet doesn't reach it.
    delegate(db, "mgr_removed", "ws_d", (OPS,))
    assert create(client, "waitlist", "ws_d", "Prospect Pony").status_code == 200
    assert edit(client, "waitlist", "waitlist-nobody", "ws_d", status="cancelled").status_code == 200
    response = client.post("/api/feature-modules/waitlist/records", headers=h("ws_d"), json={"data": {"client_name": "Pat"}})
    assert response.status_code == 200, response.text   # no horse named at all
    assert archive(client, "waitlist", "waitlist-nobody", "ws_d").status_code == 200


@pytest.mark.parametrize("key", ["stall-map", "pasture-schedule", "competitions", "ride-gps"])
def test_outside_the_waitlist_a_name_that_answers_to_no_horse_could_be_any_horse(client, db, reach, key):
    # These records are about horses in the barn, so a name that is no horse's here ("Comet." for Comet) could be any
    # of them: every horse here someone was removed from. (The health modules read it instead as every horse, in any
    # barn, that someone who delegates health writes here was removed from.)
    removed, other, _, actor = CAST[cap(key)]
    delegate(db, removed, actor, (cap(key),))
    for response in (create(client, key, actor, "Comet."),
                     edit(client, key, f"{key}-nobody", actor, status="cancelled"),
                     archive(client, key, f"{key}-nobody", actor)):
        assert refused(response), response.text
    assert row(db, key, f"{key}-nobody").get("archived_at") is None
    delegate(db, other, actor, (cap(key),))   # a delegator removed from no horse reaches it
    assert create(client, key, actor, "Comet.").status_code == 200


def test_a_training_plan_naming_no_horse_here_could_be_any_horse(client, db, reach):
    delegate(db, "tr_removed", "groom_d", (TRAINING,))
    for response in (edit(client, "training-plans", "training-plans-nobody", "groom_d", status="cancelled"),
                     archive(client, "training-plans", "training-plans-nobody", "groom_d")):
        assert refused(response), response.text


BARN2 = "barn_ops_reach_2"


def away(db):
    """Blaze, in another barn now, where the owner removed mgr_other and tr_other from it."""
    db.horses.insert_one({"id": "h_away", "barn_id": BARN2, "name": "Blaze", "status": "active",
                          "owner_user_id": "owner_f", "removed_custodian_user_ids": ["mgr_other", "tr_other"]})


@pytest.mark.parametrize("key", MODULE_KEYS)   # the waitlist too: it reads such a name as no horse because of the barn
def test_a_horse_in_another_barn_is_not_read_so_its_name_left_here_is_open_as_it_is_to_the_delegator(client, db, reach, key):
    """The lead's review of 831d74c2 on #1906 (wording 1, and #1895's any-barn question). These modules have no fence,
    so their records are written by role whatever horse they name, and names are read against this barn's horses only.
    Blaze moved to another barn, where the delegator was removed from it, and left its name behind here. That name
    answers to no horse here, so it counts as every horse here someone was removed from (Comet), which this delegator
    reaches, and as no horse elsewhere (on the waitlist, as no horse at all). So the delegate writes it, as the
    delegator does by role: the delegate does not exceed the delegator. The health modules differ: their fence closes
    such a name to the delegator, so the reach closes it to the delegate (#1895,
    test_a_removed_horse_that_moved_barns_leaves_its_name_only_records_closed_to_the_delegate)."""
    away(db)
    _, other, _, actor = CAST[cap(key)]
    extra = dict(MODULES[key][2])
    if key == "training-plans":
        extra.update({"trainer_user_id": "tr_other", "trainer_name": "Tr_Other"})   # the plan's trainer may archive it
    add_record(db, MODULES[key][0], f"{key}-blaze", {**extra, name_field(key): "Blaze"})
    delegate(db, other, actor, (cap(key),))
    responses = [edit(client, key, f"{key}-blaze", actor, status="cancelled"), archive(client, key, f"{key}-blaze", actor)]
    if key != "training-plans":   # a plan is created for a verified horse (see the plan tests above)
        responses = [create(client, key, other, "Blaze"), create(client, key, actor, "Blaze")] + responses
    for response in responses:
        assert response.status_code == 200, response.text


@pytest.mark.parametrize("key", ["stall-map", "pasture-schedule", "training-plans"])
def test_a_horse_named_by_id_is_that_horse_wherever_it_is_now(client, db, reach, key):
    """The review of 9facd49d. Only names are read against this barn's horses: an id is that horse wherever it is now
    (``core.delegation.require_for_horse_ids``, as in every family). Blaze moved to another barn, where its owner
    removed the delegator from it. A record here stamped with its id (a stall row, a pasture block), or holding it as a
    plan's verified horse, is Blaze's, and the delegator holds nothing for Blaze, so the delegate writes none of it.
    The delegator still does, by role: these modules have no fence, as for a horse here they were removed from. (A plan
    names only a horse here, so its edit is refused for anyone; its archive reads the stored horse.) The same record
    about Dasher, which the delegator reaches, the delegate writes: the delegation itself is live."""
    away(db)
    _, other, _, actor = CAST[cap(key)]
    for tag, horse, name in (("blaze-id", "h_away", "Blaze"), ("dasher-id", "h_open", "Dasher")):
        extra, fields = dict(MODULES[key][2]), {}
        if key == "stall-map":
            fields["horse_id"] = horse
        if key == "pasture-schedule":
            fields["horse_ids"] = [horse]
        if key == "training-plans":
            extra.update({"trainer_user_id": "tr_other", "trainer_name": "Tr_Other", "horse_id": horse})
        add_record(db, MODULES[key][0], f"{key}-{tag}", {**extra, name_field(key): name}, **fields)
    delegate(db, other, actor, (cap(key),))
    reached = edit(client, key, f"{key}-dasher-id", actor, status="cancelled")
    assert reached.status_code == 200, reached.text
    before = row(db, key, f"{key}-blaze-id")
    response = edit(client, key, f"{key}-blaze-id", actor, status="cancelled")
    if key == "training-plans":   # a plan names only a horse here: its edit is refused for anyone, before reach
        assert response.status_code == 422 and "Unknown horse" in response.text, response.text
    else:
        assert refused(response), response.text
    assert refused(archive(client, key, f"{key}-blaze-id", actor))
    assert row(db, key, f"{key}-blaze-id") == before
    if key == "training-plans":
        assert archive(client, key, f"{key}-blaze-id", other).status_code == 200
    else:
        assert edit(client, key, f"{key}-blaze-id", other, status="cancelled").status_code == 200


def test_a_horse_in_another_barn_a_client_names_by_id_must_be_reached_too(client, db, reach):
    away(db)
    delegate(db, "mgr_other", "ws_d", (OPS,))
    response = create(client, "waitlist", "ws_d", "Blaze", horse_id="h_away")
    assert refused(response), response.text
    assert create(client, "waitlist", "ws_d", "Blaze").status_code == 200   # the name alone names no horse here


def test_a_record_naming_no_horse_at_all_is_about_none(client, db, reach):
    delegate(db, "tr_removed", "groom_d", (TRAINING,))
    response = client.post("/api/feature-modules/competitions/records", headers=h("groom_d"),
                           json={"data": {"show_name": "Spring Classic", "rider_name": "Pat"}})
    assert response.status_code == 200, response.text
    response = client.post("/api/feature-modules/competitions/records", headers=h("groom_d"),
                           json={"data": {"show_name": "Spring Classic", "horse_name": "   "}})
    assert response.status_code == 200, response.text   # blank: no name
    delegate(db, "mgr_removed", "ws_d", (OPS,))
    response = client.post("/api/feature-modules/pasture-schedule/records", headers=h("ws_d"),
                           json={"data": {"pasture": "North", "horse_names": " , "}})
    assert response.status_code == 200, response.text


def test_a_record_naming_no_horse_here_still_needs_a_source_that_holds_it_now(client, db, reach):
    delegate(db, "mgr_demoted", "ws_d", (OPS,))
    db.users.update_one({"id": "mgr_demoted"}, {"$set": {"role": "horse_owner"}})   # passes on nothing
    for response in (create(client, "waitlist", "ws_d", "Prospect Pony"),
                     client.post("/api/feature-modules/waitlist/records", headers=h("ws_d"),
                                 json={"data": {"client_name": "Pat"}}),
                     archive(client, "waitlist", "waitlist-nobody", "ws_d")):
        assert refused(response), response.text
    assert row(db, "waitlist", "waitlist-nobody").get("archived_at") is None
    db.users.update_one({"id": "mgr_demoted"}, {"$set": {"role": "barn_manager"}})
    assert create(client, "waitlist", "ws_d", "Prospect Pony").status_code == 200


# ---------------- the rules that were already there ----------------

def test_the_training_plan_rules_still_apply_to_a_delegate(client, db, reach):
    delegate(db, "tr_other", "groom_d", (TRAINING,))
    response = create(client, "training-plans", "groom_d", "Dasher", trainer="tr_removed")
    assert response.status_code == 403, response.text
    assert response.json()["detail"] == "A plan can only be created for a trainer who delegated to you."
    response = edit(client, "training-plans", "training-plans-dasher", "groom_d", trainer_user_id="tr_other")
    assert response.status_code == 403 and response.json()["detail"] == "Barn management can move this plan."
    assert create(client, "training-plans", "groom_d", "Comet", trainer="tr_other").status_code == 200


def test_the_reach_refusal_comes_before_the_turnout_plan_authority(client, db, reach, monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "turnout_plans")
    delegate(db, "mgr_removed", "ws_d", (OPS,))
    for response in (create(client, "pasture-schedule", "ws_d", "Comet"),
                     edit(client, "pasture-schedule", "pasture-schedule-comet", "ws_d", start_time="08:00")):
        assert refused(response), response.text
    response = setup(client, "pasture-schedule", "ws_d", "reach-setup-turnout", pasture="West", horse_names="Comet")
    assert response.status_code == 403 and response.json()["detail"]["message"] == REFUSED, response.text
    # Where the delegator reaches the horse, the turnout plan's own authority still answers.
    response = create(client, "pasture-schedule", "ws_d", "Dasher")
    assert response.status_code == 403 and response.json()["detail"]["code"] == "plan_authority_required", response.text


def test_the_modules_with_no_horse_field_are_unchanged(client, db, reach):
    # Equipment's free-text "Assigned to" can hold a horse's name, as here, but it is not read as a horse: equipment is
    # written under operations:write with no horse asked about, as before.
    delegate(db, "mgr_removed", "ws_d", (OPS,))
    response = client.post("/api/feature-modules/equipment/records", headers=h("ws_d"),
                           json={"data": {"name": "Comet's saddle", "assigned_to": "Comet"}})
    assert response.status_code == 200, response.text
    record_id = response.json()["id"]
    changed = client.patch(f"/api/feature-modules/equipment/records/{record_id}", headers=h("ws_d"),
                           json={"data": {"location": "Tack room"}})
    assert changed.status_code == 200, changed.text
    assert client.delete(f"/api/feature-modules/equipment/records/{record_id}", headers=h("ws_d")).status_code == 200


# ---------------- the setup editor and Quick Add ----------------

@pytest.mark.parametrize("module,data", [("stall-map", {"stall_id": "S9", "horse_name": "Comet"}),
                                         ("pasture-schedule", {"pasture": "West", "horse_names": "Dasher, Comet"})])
def test_a_setup_command_is_refused_before_it_claims_its_receipt(client, db, reach, module, data):
    delegate(db, "mgr_removed", "ws_d", (OPS,))
    before = db[MODULES[module][0]].count_documents({})
    response = setup(client, module, "ws_d", f"reach-setup-{module}", **data)
    assert response.status_code == 403, response.text
    assert response.json()["detail"] == {"code": "onboarding_command_rejected", "message": REFUSED}
    assert db.onboarding_command_receipts.count_documents({}) == 0   # nothing held: it may be sent again
    assert db[MODULES[module][0]].count_documents({}) == before
    done = setup(client, module, "ws_d", f"reach-setup-{module}-2", **{**data, name_field(module): "Dasher"})
    assert done.status_code == 200 and done.json()["state"] == "completed", done.text


def test_a_setup_command_the_store_cannot_check_after_its_claim_releases_it(client, db, reach, monkeypatch):
    # Checked before the claim, then again by the create it runs: a store that cannot answer the second time writes
    # nothing, so the receipt is released rather than held as an outcome nobody can confirm.
    from core import module_reach
    original, calls = module_reach._barn_horses, []

    async def second_fails(*args, **kwargs):
        calls.append(1)
        if len(calls) > 1:
            raise RuntimeError("the store cannot answer")
        return await original(*args, **kwargs)
    monkeypatch.setattr(module_reach, "_barn_horses", second_fails)
    delegate(db, "mgr_other", "ws_d", (OPS,))
    response = setup(client, "stall-map", "ws_d", "reach-setup-race", stall_id="S9", horse_name="Comet")
    assert response.status_code == 503, response.text
    assert len(calls) == 2
    assert db.onboarding_command_receipts.count_documents({}) == 0
    assert records_named(db, "stall-map", "Comet") == 1


def test_a_setup_command_refused_after_its_claim_releases_it(client, db, reach, monkeypatch):
    # The delegation ends between the check before the claim and the create's own check: the create refuses before any
    # write, so the receipt is released rather than held as an outcome nobody can confirm.
    from core import module_reach
    original, calls = module_reach._barn_horses, []

    async def revoked_between(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            db.delegations.update_one({"id": "dlg_mgr_other_ws_d"}, {"$set": {"status": "revoked"}})
        return await original(*args, **kwargs)
    monkeypatch.setattr(module_reach, "_barn_horses", revoked_between)
    delegate(db, "mgr_other", "ws_d", (OPS,))
    response = setup(client, "stall-map", "ws_d", "reach-setup-revoked", stall_id="S9", horse_name="Comet")
    assert response.status_code == 403, response.text
    assert response.json()["detail"] == {"code": "onboarding_command_rejected", "message": REFUSED}
    assert len(calls) == 2
    assert db.onboarding_command_receipts.count_documents({}) == 0
    assert records_named(db, "stall-map", "Comet") == 1


def _released(monkeypatch):
    from core import quick_add_commands
    original, calls = quick_add_commands.release_claim, []

    async def counted(request):
        calls.append(request.headers.get("X-Editor-Request-ID"))
        return await original(request)
    monkeypatch.setattr(quick_add_commands, "release_claim", counted)
    return calls


def test_a_quick_add_is_refused_and_releases_its_claim(client, db, reach, monkeypatch):
    released = _released(monkeypatch)
    delegate(db, "tr_removed", "groom_d", (TRAINING,))
    response = create(client, "competitions", "groom_d", "Comet", headers={"X-Editor-Request-ID": "ops-quick-1"})
    assert refused(response), response.text
    assert records_named(db, "competitions", "Comet") == 1
    assert released == ["ops-quick-1"]   # claimed, then released, so it can be tried again
    assert db.quick_add_command_receipts.count_documents({}) == 0


@pytest.mark.parametrize("failing", ["the delegation search", "the horses"])
def test_a_quick_add_the_store_cannot_check_releases_its_claim(client, db, reach, monkeypatch, failing):
    from core import delegation, module_reach
    released = _released(monkeypatch)
    delegate(db, "mgr_other", "ws_d", (OPS,))
    if failing == "the horses":
        monkeypatch.setattr(module_reach, "_barn_horses", unanswering_store())
    else:
        monkeypatch.setattr(delegation, "holds_for_horse", unanswering_store())
    response = create(client, "waitlist", "ws_d", "Comet", headers={"X-Editor-Request-ID": "ops-quick-2"})
    assert response.status_code == 503, response.text   # "Try again": true, as nothing is held
    assert released == ["ops-quick-2"]
    assert db.quick_add_command_receipts.count_documents({}) == 0
    assert records_named(db, "waitlist", "Comet") == 1


# ---------------- the switch, and a store that cannot answer ----------------

def test_with_the_switch_off_nothing_changes(client, db, monkeypatch):
    monkeypatch.delenv("IDENTITY_FEATURES", raising=False)
    delegate(db, "mgr_removed", "ws_d", (OPS,))
    delegate(db, "tr_removed", "groom_d", (TRAINING,))
    for key, actor in (("waitlist", "ws_d"), ("competitions", "groom_d")):
        assert create(client, key, actor, "Comet").status_code == 200
        assert edit(client, key, f"{key}-comet", actor, status="cancelled").status_code == 200
        assert archive(client, key, f"{key}-comet", actor).status_code == 200
    response = setup(client, "stall-map", "ws_d", "reach-setup-off", stall_id="S9", horse_name="Comet")
    assert response.status_code == 200 and response.json()["state"] == "completed", response.text


def test_with_the_switch_off_the_check_reads_nothing(client, db, monkeypatch):
    from core import delegation, module_reach
    monkeypatch.delenv("IDENTITY_FEATURES", raising=False)
    monkeypatch.setattr(module_reach, "_barn_horses", unanswering_store())
    monkeypatch.setattr(delegation, "holds_for_horse", unanswering_store())
    delegate(db, "mgr_removed", "ws_d", (OPS,))
    assert create(client, "stall-map", "ws_d", "Comet").status_code == 200
    assert edit(client, "stall-map", "stall-map-comet", "ws_d", status="cancelled").status_code == 200
    assert archive(client, "stall-map", "stall-map-comet", "ws_d").status_code == 200
    response = setup(client, "stall-map", "ws_d", "reach-setup-off-2", stall_id="S9", horse_name="Comet")
    assert response.status_code == 200, response.text


def test_a_store_that_cannot_answer_the_delegation_search_refuses_with_503_and_writes_nothing(
        client, db, reach, monkeypatch):
    from core import delegation
    delegate(db, "mgr_other", "ws_d", (OPS,))
    monkeypatch.setattr(delegation, "holds_for_horse", unanswering_store())
    before = row(db, "waitlist", "waitlist-comet")
    for response in (create(client, "waitlist", "ws_d", "Comet"),
                     edit(client, "waitlist", "waitlist-comet", "ws_d", status="cancelled"),
                     archive(client, "waitlist", "waitlist-comet", "ws_d")):
        assert response.status_code == 503 and response.json()["detail"] == delegation.REACH_UNCHECKED, response.text
    assert records_named(db, "waitlist", "Comet") == 1
    assert row(db, "waitlist", "waitlist-comet") == before
    response = create(client, "pasture-schedule", "ws_d", "Dasher, Comet")
    assert response.status_code == 503 and response.json()["detail"] == delegation.REACH_UNCHECKED_HORSES, response.text
    response = setup(client, "stall-map", "ws_d", "reach-setup-503", stall_id="S9", horse_name="Comet")
    assert response.status_code == 503, response.text
    assert db.onboarding_command_receipts.count_documents({}) == 0


def test_a_store_that_cannot_say_which_horses_a_record_names_refuses_with_503_and_writes_nothing(
        client, db, reach, monkeypatch):
    from core import delegation, module_reach
    delegate(db, "tr_other", "groom_d", (TRAINING,))
    monkeypatch.setattr(module_reach, "_barn_horses", unanswering_store())
    before = row(db, "ride-gps", "ride-gps-dasher")
    for response in (create(client, "ride-gps", "groom_d", "Dasher"),
                     edit(client, "ride-gps", "ride-gps-dasher", "groom_d", rider_name="Sam"),
                     archive(client, "ride-gps", "ride-gps-dasher", "groom_d")):
        assert response.status_code == 503 and response.json()["detail"] == delegation.AUTHORITY_UNCHECKED, response.text
    assert records_named(db, "ride-gps", "Dasher") == 1
    assert row(db, "ride-gps", "ride-gps-dasher") == before
