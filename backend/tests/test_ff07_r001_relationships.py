"""FF-07-R001, the relationships half: GET /horses/{id}/relationships.

One read of everyone a horse is related to (owners, custodians, lessees, ledger grantees, providers), current,
pending and past, each with its scope, source record and what it lets the person do. For the horse's owner side
(a minor owner and a standing guardian included) and the grantor roles of its own barn; seeing a relationship
confers nothing.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import test_ff07_r001_owner_authority as r001  # noqa: E402
import test_horse_ledger_grants as fd27  # noqa: E402
import test_leasee_grants as fd08t  # noqa: E402

_quiet_audit = fd08t._quiet_audit
URL = "/api/horses/h-bella/relationships"


def _world():
    db = fd27._db()
    db.barns.rows.append({"id": "barn-1", "name": "Willow Barn"})
    return db


def _read(db, who):
    return fd27._client(db, who).get(URL)


def _by(items, kind, status=None):
    return [i for i in items if i["type"] == kind and (status is None or i["status"] == status)]


def test_the_owner_sees_every_current_relationship_with_what_it_allows():
    db = _world()
    gid = fd27._grant(db, fd27.OWNER, category="provider", user_id="vet-1").json()["grant"]["id"]
    db.horse_provider_assignments.rows.append({"id": "pa-1", "horse_id": "h-bella", "barn_id": "barn-1",
                                               "provider_user_id": "farrier-1", "status": "active",
                                               "category": "farrier", "created_at": "2026-10-01T00:00:00+00:00"})
    out = _read(db, fd27.OWNER)
    assert out.status_code == 200, out.text
    body = out.json()
    assert body["generated_at"] and "no authority" in body["notice"]
    items = body["items"]
    (owner,) = _by(items, "owner", "current")
    assert owner["person"]["id"] == "owner-1" and "grant_access" in owner["authority"]
    custodians = {(c["person"]["id"], c["person"]["role"]) for c in _by(items, "custodian", "current")}
    assert ("barn-1", "facility") in custodians and ("trainer-1", "trainer") in custodians
    providers = {p["source_record"]: p for p in _by(items, "provider", "current")}
    assert f"grant:{gid}" in providers and providers[f"grant:{gid}"]["authority"] == ["read_ledger"]
    assert "provider_assignment:pa-1" in providers and providers["provider_assignment:pa-1"]["scope"] == ["farrier"]


def test_past_and_pending_relationships_are_shown_and_give_nothing():
    db = _world()
    gid = fd27._grant(db, fd27.OWNER, category="provider", user_id="vet-1").json()["grant"]["id"]
    fd27._client(db, fd27.OWNER).post(f"/api/horses/h-bella/ledger-access/{gid}/revoke",
                                      json={"reason": "No longer needed"})
    pending = fd27._grant(db, fd27.OWNER, category="provider", email="newvet@x.test")
    assert pending.status_code == 200, pending.text
    db.horse_transfer_requests.rows.append({"id": "t-old", "horse_id": "h-bella", "status": "accepted",
                                            "from_owner_user_id": "prior-1", "to_owner_user_id": "owner-1",
                                            "accepted_at": "2026-06-01T00:00:00+00:00"})
    db.custodian_removal_requests.rows.append({"id": "cr-1", "horse_id": "h-bella", "status": "approved",
                                               "target_user_id": "trainer-2", "target_role": "trainer",
                                               "effective_at": "2026-07-01T00:00:00+00:00"})
    items = _read(db, fd27.OWNER).json()["items"]
    gone = {i["source_record"]: i for i in items if i["status"] == "historical"}
    assert gone[f"grant:{gid}"]["authority"] == [] and gone[f"grant:{gid}"]["until"]
    assert gone["transfer:t-old"]["person"]["id"] == "prior-1" and gone["transfer:t-old"]["until"]
    assert gone["custodian_removal:cr-1"]["person"]["id"] == "trainer-2"
    (invited,) = [i for i in items if i["status"] == "pending"]
    assert invited["person"]["id"] is None and invited["person"]["invited_as"] == "n…@x.test"
    assert invited["authority"] == []
    (owner,) = _by(items, "owner", "current")
    assert owner["since"] == "2026-06-01T00:00:00+00:00"


def test_an_owner_record_lists_its_own_people_never_a_paying_account():
    db = _world()
    r001._record_owned(db)
    db.users.rows.append({"id": "payer-1", "role": "horse_owner", "barn_id": "barn-1", "email": "p@x.test"})
    next(r for r in db.owners.rows if r["id"] == "rec-1")["account_user_id"] = "payer-1"
    items = _read(db, r001.REC_PERSON).json()["items"]
    owners = _by(items, "owner", "current")
    assert [o["person"]["id"] for o in owners] == ["rec-person"]
    assert owners[0]["source_record"] == "owner_record:rec-1" and "grant_access" in owners[0]["authority"]


def test_a_minor_owner_reads_their_horses_relationships_and_is_shown_as_reading_only():
    db = _world()
    r001._minor_owned(db)
    out = _read(db, r001.KID)
    assert out.status_code == 200, out.text
    (owner,) = _by(out.json()["items"], "owner", "current")
    assert owner["person"] == {"name": "Kit", "kind": "owner"} and owner["authority"] == ["read"] and owner["note"]


def test_who_may_read_the_relationships():
    db = _world()
    assert _read(db, fd27.MANAGER).status_code == 200                      # a grantor role here
    assert _read(db, fd27.TRAINER).status_code == 200                      # the assigned trainer
    assert _read(db, fd27.GROOM).status_code == 403                        # staff without grantor authority
    assert _read(db, fd27.FACILITY).status_code == 404                     # an admin of another barn
    db2 = _world()
    r001._minor_owned(db2)
    elsewhere = {**r001.DAD, "role": "barn_manager", "barn_id": "barn-9"}
    next(u for u in db2.users.rows if u["id"] == "dad-1").update(elsewhere)
    assert _read(db2, elsewhere).status_code == 200                        # the owner side, from another barn


# --- review: who sees the whole roster, and "current" by the access rules ---------------------------------------

def test_a_reader_who_does_not_act_sees_owners_and_custodians_only_and_no_minor_names():
    db = _world()
    r001._minor_owned(db, authority_scopes=["COMMUNICATION"])
    db.users.rows.append({"id": "lessee-x", "role": "horse_owner", "barn_id": "barn-1", "full_name": "Lex"})
    fd27._grant(db, fd27.MANAGER, category="provider", user_id="vet-1")
    elsewhere = {**r001.DAD, "role": "barn_manager", "barn_id": "barn-9"}
    next(u for u in db.users.rows if u["id"] == "dad-1").update(elsewhere)
    items = _read(db, elsewhere).json()["items"]
    assert {i["type"] for i in items} <= {"owner", "custodian"}
    (owner,) = _by(items, "owner", "current")
    assert owner["person"] == {"name": None, "kind": "owner", "withheld": "a minor co-owner"}
    assert all("id" not in i["person"] and "role" not in i["person"] for i in items)   # names and kinds only
    full = _read(db, fd27.MANAGER).json()["items"]                         # a grantor role here sees everything
    # The lead, 15 Nov 2026 (with the move gap): by name and the role the record gives, no account id unless the
    # reader acts as the owner.
    assert _by(full, "provider") and _by(full, "owner")[0]["person"]["id"] is None
    assert _by(full, "owner")[0]["person"]["role"] == "owner" and _by(full, "owner")[0]["person"]["name"]
    mine = _read(db, r001.KID).json()["items"]                             # the minor sees their own name
    assert _by(mine, "owner")[0]["person"]["name"] == "Kit"


def test_a_paying_account_reads_owners_and_custodians_only():
    db = _world()
    r001._record_owned(db)
    db.users.rows.append({"id": "payer-1", "role": "horse_owner", "barn_id": "barn-1", "email": "p@x.test"})
    next(r for r in db.owners.rows if r["id"] == "rec-1")["account_user_id"] = "payer-1"
    fd27._grant(db, r001.REC_PERSON, category="provider", user_id="vet-1")
    items = _read(db, {"id": "payer-1", "role": "horse_owner", "barn_id": "barn-1"}).json()["items"]
    assert {i["type"] for i in items} == {"owner", "custodian"}


def test_current_follows_the_access_rules():
    import datetime as dt
    db = _world()
    horse = next(h for h in db.horses.rows if h["id"] == "h-bella")
    now = dt.datetime.now(dt.timezone.utc).isoformat()
    db.horse_access_grants.rows += [
        # a lease the horse does not list (granted under another barn): on record, giving nothing
        {"id": "lease-old", "horse_id": "h-bella", "barn_id": "barn-0", "grant_type": "lessee", "status": "active",
         "grantee_user_id": "lessee-x", "created_at": now},
        # a prospective-buyer grant whose listing was withdrawn
        {"id": "buyer-g", "horse_id": "h-bella", "barn_id": "barn-1", "grant_type": "ledger_view",
         "category": "prospective_buyer", "status": "active", "grantee_user_id": "buyer-1", "created_at": now},
    ]
    horse["ledger_viewer_user_ids"] = ["buyer-1"]
    db.horse_provider_assignments.rows.append({"id": "pa-old", "horse_id": "h-bella", "barn_id": "barn-0",
                                               "provider_user_id": "farrier-1", "status": "active"})
    items = {i["source_record"]: i for i in _read(db, fd27.OWNER).json()["items"]}
    assert items["grant:lease-old"]["status"] == "suspended" and items["grant:lease-old"]["authority"] == []
    assert items["grant:buyer-g"]["status"] == "suspended"
    assert items["provider_assignment:pa-old"]["status"] == "suspended"


def test_an_owner_record_with_nobody_on_it_is_shown_by_name_and_past_owners_appear_once():
    db = _world()
    db.owners.rows.append({"id": "rec-co", "barn_id": "barn-1", "full_name": "Smith LLC"})
    horse = next(h for h in db.horses.rows if h["id"] == "h-bella")
    horse["secondary_owner_ids"] = ["rec-co"]
    db.horse_transfer_requests.rows += [
        {"id": f"t-{n}", "horse_id": "h-bella", "status": "accepted", "from_owner_user_id": "prior-1",
         "to_owner_user_id": "owner-1", "accepted_at": f"2026-0{n}-01T00:00:00+00:00"} for n in (3, 5)]
    items = _read(db, fd27.OWNER).json()["items"]
    (company,) = [i for i in items if i["source_record"] == "owner_record:rec-co"]
    assert company["person"]["name"] == "Smith LLC" and company["authority"] == []
    past = [i for i in items if i["type"] == "owner" and i["status"] == "historical"]
    assert len(past) == 1 and past[0]["until"] == "2026-05-01T00:00:00+00:00"



# --- lead's review of a5c94749 -----------------------------------------------------------------------------------

def _accepted_transfer(db):
    db.horse_transfer_requests.rows.append({"id": "t-prior", "horse_id": "h-bella", "status": "accepted",
                                            "from_owner_user_id": "prior-1", "to_owner_user_id": "x",
                                            "accepted_at": "2026-06-01T00:00:00+00:00"})


def test_a_reader_who_does_not_act_sees_no_past_owners():
    db = _world()
    r001._minor_owned(db, authority_scopes=["COMMUNICATION"])
    _accepted_transfer(db)
    elsewhere = {**r001.DAD, "role": "barn_manager", "barn_id": "barn-9"}
    next(u for u in db.users.rows if u["id"] == "dad-1").update(elsewhere)
    assert not [i for i in _read(db, elsewhere).json()["items"] if i["status"] == "historical"]
    db2 = _world()
    r001._record_owned(db2)
    _accepted_transfer(db2)
    db2.users.rows.append({"id": "payer-1", "role": "horse_owner", "barn_id": "barn-7", "email": "p@x.test"})
    next(r for r in db2.owners.rows if r["id"] == "rec-1")["account_user_id"] = "payer-1"
    payer_items = _read(db2, {"id": "payer-1", "role": "horse_owner", "barn_id": "barn-7"}).json()["items"]
    assert payer_items and not [i for i in payer_items if i["status"] == "historical"]
    assert [i for i in _read(db2, r001.REC_PERSON).json()["items"] if i["source_record"] == "transfer:t-prior"]


def test_a_ledger_grant_whose_grantee_the_horse_does_not_list_is_suspended():
    import datetime as dt
    db = _world()
    db.horse_access_grants.rows.append({
        "id": "vet-unlisted", "horse_id": "h-bella", "barn_id": "barn-1", "grant_type": "ledger_view",
        "category": "provider", "status": "active", "grantee_user_id": "vet-1",
        "created_at": dt.datetime.now(dt.timezone.utc).isoformat()})
    next(h for h in db.horses.rows if h["id"] == "h-bella")["ledger_viewer_user_ids"] = []
    items = {i["source_record"]: i for i in _read(db, fd27.OWNER).json()["items"]}
    assert items["grant:vet-unlisted"]["status"] == "suspended" and items["grant:vet-unlisted"]["authority"] == []


def test_an_empty_owner_record_never_shows_its_name_to_a_reader_who_does_not_act():
    # Its person cannot be checked for age, so it could be a minor's.
    db = _world()
    r001._minor_owned(db)
    db.owners.rows.append({"id": "rec-kid-empty", "barn_id": "barn-1", "full_name": "Kit Minor"})
    next(h for h in db.horses.rows if h["id"] == "h-bella")["secondary_owner_ids"] = ["rec-kid-empty"]
    (shown,) = [i for i in _read(db, r001.KID).json()["items"]
                if i["person"].get("withheld") == "an owner record"]       # limited readers see the record kind only
    assert shown["person"] == {"name": None, "kind": "owner", "withheld": "an owner record"}
    assert shown["source_record"] == "owner_record"
    (full,) = [i for i in _read(db, fd27.MANAGER).json()["items"] if i["source_record"] == "owner_record:rec-kid-empty"]
    assert full["person"]["name"] == "Kit Minor"


def test_providers_linked_by_a_user_list_or_a_catalog_entry_are_named():
    db = _world()
    db.service_providers.rows.append({"id": "sp-cat", "business_name": "Hoof & Co"})
    db.horse_provider_assignments.rows += [
        {"id": "pa-list", "horse_id": "h-bella", "barn_id": "barn-1", "provider_user_ids": ["farrier-1"],
         "status": "active", "category": "farrier"},
        {"id": "pa-cat", "horse_id": "h-bella", "barn_id": "barn-1", "provider_id": "sp-cat",
         "status": "active", "category": "farrier"}]
    items = {i["source_record"]: i for i in _read(db, fd27.OWNER).json()["items"]}
    # named, and never by account id (the lead, 11 Nov 2026): the list's id goes as provider_user_id does
    assert items["provider_assignment:pa-list"]["person"] == {"id": None, "name": "Fay", "role": "farrier"}
    assert items["provider_assignment:pa-cat"]["person"]["name"] == "Hoof & Co"


def test_a_removed_trainer_is_no_current_custodian_unless_the_horse_names_them_owner():
    db = _world()
    horse = next(h for h in db.horses.rows if h["id"] == "h-bella")
    horse["removed_custodian_user_ids"] = ["trainer-1"]

    def custodians():
        return {c["person"]["id"] for c in _by(_read(db, fd27.OWNER).json()["items"], "custodian", "current")}
    assert "trainer-1" not in custodians()
    horse["secondary_owner_ids"] = ["trainer-1"]
    assert "trainer-1" in custodians()


def _strings(value):
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return [value] if isinstance(value, str) else []


def test_a_provider_is_named_and_never_given_by_account_id():
    """The lead, 11 Nov 2026, under Providers 4b's ruling that a decider never reads a provider's account id: a
    provider, from a provider-category grant or a provider assignment, reads by name and role, as one known only by
    the barn's catalogue already did. Owners keep theirs: the ruling is about providers."""
    db = _world()
    gid = fd27._grant(db, fd27.OWNER, category="provider", user_id="vet-1").json()["grant"]["id"]
    pending = fd27._grant(db, fd27.OWNER, category="provider", email="newvet@x.test")
    assert pending.status_code == 200, pending.text
    db.service_providers.rows.append({"id": "sp-cat", "barn_id": "barn-1", "name": "Shoeing", "business_name": "Cedar Shoeing"})
    db.horse_provider_assignments.rows += [
        {"id": "pa-1", "horse_id": "h-bella", "barn_id": "barn-1", "provider_user_id": "farrier-1", "status": "active",
         "category": "farrier", "created_at": "2026-10-01T00:00:00+00:00"},
        {"id": "pa-2", "horse_id": "h-bella", "barn_id": "barn-1", "provider_id": "sp-cat", "status": "active",
         "category": "farrier", "created_at": "2026-10-02T00:00:00+00:00"}]
    for who in (fd27.OWNER, fd27.MANAGER):
        items = _read(db, who).json()["items"]
        providers = {p["source_record"]: p for p in _by(items, "provider")}
        # The lead, 15 Nov 2026: a reader who does not act as the owner reads the role the record gives, and a
        # ledger grant records none; the owner side keeps the provider's own.
        role = "veterinarian" if who is fd27.OWNER else None
        assert providers[f"grant:{gid}"]["person"] == {"id": None, "name": "Vic", "role": role}, who
        assert providers[f"grant:{pending.json()['grant']['id']}"]["person"] == {
            "id": None, "name": None, "role": None, "invited_as": "n…@x.test"}, who
        assert providers["provider_assignment:pa-1"]["person"] == {"id": None, "name": "Fay", "role": "farrier"}, who
        assert providers["provider_assignment:pa-2"]["person"] == {   # the assignment's category, for the barn
            "id": None, "name": "Cedar Shoeing", "role": "service_provider" if who is fd27.OWNER else "farrier"}, who
        assert {"vet-1", "farrier-1"}.isdisjoint(_strings(list(providers.values()))), who
        assert len({p["source_record"] for p in providers.values()}) == len(providers) == 4, who
        (owner,) = _by(items, "owner", "current")
        assert owner["person"]["id"] == ("owner-1" if who is fd27.OWNER else None), who
