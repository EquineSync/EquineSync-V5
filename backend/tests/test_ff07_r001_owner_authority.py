"""FF-07-R001: who acts as a horse's owner for access grants, revocations and approvals.

- A person on an owner record the horse names acts as its owner (as #756 and #899 read the owner side), where
  before only user ids written on the horse itself counted.
- A minor owner (or unknown-age rider) reads the horse's access but does not grant, revoke, set the listing or
  approve; management and the assigned trainer keep their own authority.
- A minor owner's guardian acts only through a link that stands and grants ``GUARDIAN_GRANT_AUTHORITY_SCOPE``, and not at
  all while that scope is unnamed (as GUARDIAN_VISIT_REQUEST_SCOPE).
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import test_horse_ledger_grants as fd27  # noqa: E402
import test_leasee_grants as fd08t  # noqa: E402
from core import leasee_grants as lg  # noqa: E402

_quiet_audit = fd08t._quiet_audit
REC_PERSON = {"id": "rec-person", "role": "horse_owner", "barn_id": "barn-1", "email": "rec@x.test",
              "full_name": "Reese"}
KID = {"id": "kid-owner", "role": "horse_owner", "barn_id": "barn-1", "email": "kid@x.test", "full_name": "Kit",
       "minor_status": "under_13", "student_profile_id": "sp-kid"}
DAD = {"id": "dad-1", "role": "parent", "barn_id": "barn-1", "email": "dad@x.test", "full_name": "Dan"}
SCOPE = "RELATIONSHIP_ADMINISTRATION"


def _record_owned(db, horse_id="h-bella"):
    """The horse names an owner record, not a user id; Reese is that record's person."""
    db.users.rows.append(dict(REC_PERSON))
    db.owners.rows.append({"id": "rec-1", "barn_id": "barn-1", "user_id": "rec-person", "name": "Reese"})
    horse = next(h for h in db.horses.rows if h["id"] == horse_id)
    for f in ("owner_id", "primary_owner_id", "owner_user_id", "owner_user_ids", "secondary_owner_ids"):
        horse.pop(f, None)
    horse["primary_owner_id"] = "rec-1"
    return horse


def _minor_owned(db, horse_id="h-bella", **link_changes):
    """A minor owns the horse; Dan is their guardian through a link (valid unless changed)."""
    db.users.rows += [dict(KID), dict(DAD)]
    db.student_profiles.rows.append({"id": "sp-kid", "barn_id": "barn-1", "user_id": "kid-owner",
                                     "linked_user_id": "kid-owner", "minor_status": "under_13"})
    link = {"id": "gl-kid", "student_profile_id": "sp-kid", "guardian_user_id": "dad-1", "barn_id": "barn-1",
            "status": "active", "authority_scopes": [SCOPE], **link_changes}
    db.guardian_links.rows.append({k: v for k, v in link.items() if v is not None})
    horse = next(h for h in db.horses.rows if h["id"] == horse_id)
    for f in ("owner_id", "primary_owner_id", "owner_user_id", "owner_user_ids", "secondary_owner_ids"):
        horse.pop(f, None)
    horse["owner_id"] = "kid-owner"
    return horse


# --- owner records ---------------------------------------------------------------------------

def test_a_person_on_the_horses_owner_record_grants_and_revokes_ledger_access():
    db = fd27._db()
    _record_owned(db)
    made = fd27._grant(db, REC_PERSON, category="provider", user_id="vet-1")
    assert made.status_code == 200, made.text
    gid = made.json()["grant"]["id"]
    listed = fd27._client(db, REC_PERSON).get("/api/horses/h-bella/ledger-access").json()
    assert listed["viewer_role"] == "owner" and listed["owner_controls"] is True
    revoked = fd27._client(db, REC_PERSON).post(f"/api/horses/h-bella/ledger-access/{gid}/revoke",
                                                json={"reason": "No longer needed"})
    assert revoked.status_code == 200, revoked.text


def test_a_person_on_the_horses_owner_record_grants_and_revokes_a_lease():
    db = fd08t._db()
    _record_owned(db)
    made = fd08t._grant(db, REC_PERSON, user_id="lessee-1")
    assert made.status_code == 200, made.text
    gid = made.json()["grant"]["id"]
    revoked = fd08t._client(db, REC_PERSON).post(f"/api/horses/h-bella/leasee-grants/{gid}/revoke",
                                                 json={"reason": "Lease over"})
    assert revoked.status_code == 200, revoked.text


def test_the_owner_named_on_the_horse_still_acts():
    db = fd27._db()
    assert fd27._grant(db, fd27.OWNER, category="provider", user_id="vet-1").status_code == 200


# --- minor owners and their guardians ----------------------------------------------------------

def test_a_minor_owner_reads_the_horses_access_but_does_not_grant_revoke_or_list_it():
    db = fd27._db()
    _minor_owned(db)
    by_manager = fd27._grant(db, fd27.MANAGER, category="provider", user_id="vet-1")
    assert by_manager.status_code == 200, by_manager.text   # management keeps its own authority
    gid = by_manager.json()["grant"]["id"]
    kid = fd27._client(db, KID)
    listed = kid.get("/api/horses/h-bella/ledger-access")
    assert listed.status_code == 200, listed.text
    assert listed.json()["owner_controls"] is False and listed.json()["custodian_candidates"] is None
    assert fd27._grant(db, KID, category="provider", user_id="farrier-1").status_code == 403
    assert kid.post(f"/api/horses/h-bella/ledger-access/{gid}/revoke", json={"reason": "Mine"}).status_code == 403
    assert kid.put("/api/horses/h-bella/listing", json={"state": "for_sale"}).status_code == 403


def test_a_minor_owner_does_not_grant_a_lease():
    db = fd08t._db()
    _minor_owned(db)
    assert fd08t._grant(db, KID, user_id="lessee-1").status_code == 403
    assert fd08t._client(db, KID).get("/api/horses/h-bella/leasee-grants").status_code == 200


def test_while_the_scope_is_unnamed_a_guardian_with_a_fully_standing_link_neither_grants_nor_revokes():
    # Shipped closed: lead, 2 Nov 2026, pending founder C20.
    assert lg.GUARDIAN_GRANT_AUTHORITY_SCOPE is None
    db = fd27._db()
    _minor_owned(db)  # active, barn-proven, unrestricted, and it carries the scope a named constant would ask for
    gid = fd27._grant(db, fd27.MANAGER, category="provider", user_id="vet-1").json()["grant"]["id"]
    dad = fd27._client(db, DAD)
    assert fd27._grant(db, DAD, category="provider", user_id="farrier-1").status_code == 403
    assert dad.post(f"/api/horses/h-bella/ledger-access/{gid}/revoke", json={"reason": "As guardian"}).status_code == 403
    assert fd08t._grant(_lease_world(), DAD, user_id="lessee-1").status_code == 403


def _lease_world():
    db = fd08t._db()
    _minor_owned(db)
    return db


def test_management_and_the_assigned_trainer_keep_their_authority_on_a_minor_owned_horse():
    db = fd27._db()
    _minor_owned(db)
    for who in (fd27.MANAGER, fd27.TRAINER):
        made = fd27._grant(db, who, category="provider", user_id="vet-1" if who is fd27.MANAGER else "farrier-1")
        assert made.status_code == 200, (who["id"], made.text)
        gid = made.json()["grant"]["id"]
        out = fd27._client(db, who).post(f"/api/horses/h-bella/ledger-access/{gid}/revoke", json={"reason": "Done"})
        assert out.status_code == 200, (who["id"], out.text)
    lease = _lease_world()
    for who in (fd08t.MANAGER, fd08t.TRAINER):
        made = fd08t._grant(lease, who, user_id="lessee-1")
        assert made.status_code == 200, (who["id"], made.text)
        gid = made.json()["grant"]["id"]
        out = fd08t._client(lease, who).post(f"/api/horses/h-bella/leasee-grants/{gid}/revoke",
                                              json={"reason": "Done"})
        assert out.status_code == 200, (who["id"], out.text)


def test_a_guardian_acts_once_the_scope_is_named_through_a_link_that_stands(monkeypatch):
    monkeypatch.setattr(lg, "GUARDIAN_GRANT_AUTHORITY_SCOPE", SCOPE)
    db = fd27._db()
    _minor_owned(db)
    made = fd27._grant(db, DAD, category="provider", user_id="vet-1")
    assert made.status_code == 200, made.text
    assert fd27._client(db, DAD).get("/api/horses/h-bella/ledger-access").json()["owner_controls"] is True


def test_a_guardian_whose_link_is_disputed_or_lacks_the_scope_does_not_act(monkeypatch):
    monkeypatch.setattr(lg, "GUARDIAN_GRANT_AUTHORITY_SCOPE", SCOPE)
    for change in ({"disputed": True}, {"authority_scopes": ["COMMUNICATION"]}):
        db = fd27._db()
        _minor_owned(db, **change)
        assert fd27._grant(db, DAD, category="provider", user_id="vet-1").status_code == 403, change


# --- review cases: nothing reaches past the owner side ---------------------------------------------

def test_a_guardian_who_manages_another_barn_reads_but_never_acts_through_that_role():
    db = fd27._db()
    _minor_owned(db)
    gid = fd27._grant(db, fd27.MANAGER, category="provider", user_id="vet-1").json()["grant"]["id"]
    elsewhere = {**DAD, "role": "barn_manager", "barn_id": "barn-9"}
    next(u for u in db.users.rows if u["id"] == "dad-1").update(elsewhere)
    dad = fd27._client(db, elsewhere)
    listed = dad.get("/api/horses/h-bella/ledger-access")
    assert listed.status_code == 200 and listed.json()["viewer_role"] == "owner"
    assert listed.json()["owner_controls"] is False and listed.json()["custodian_candidates"] is None
    assert dad.put("/api/horses/h-bella/listing", json={"state": "for_sale"}).status_code == 404
    assert dad.post(f"/api/horses/h-bella/ledger-access/{gid}/revoke", json={"reason": "As guardian, elsewhere"}).status_code == 404
    assert fd27._grant(db, elsewhere, category="provider", user_id="farrier-1").status_code == 404


def test_a_payer_on_a_minors_owner_record_does_not_act():
    db = fd27._db()
    db.users.rows += [dict(KID), {"id": "payer-1", "role": "horse_owner", "barn_id": "barn-1", "email": "p@x.test"}]
    db.owners.rows.append({"id": "rec-kid", "barn_id": "barn-1", "user_id": "kid-owner", "account_user_id": "payer-1"})
    horse = next(h for h in db.horses.rows if h["id"] == "h-bella")
    for f in ("owner_id", "primary_owner_id", "owner_user_id", "owner_user_ids", "secondary_owner_ids"):
        horse.pop(f, None)
    horse["primary_owner_id"] = "rec-kid"
    payer = {"id": "payer-1", "role": "horse_owner", "barn_id": "barn-1"}
    assert fd27._grant(db, payer, category="provider", user_id="vet-1").status_code == 403
    assert fd27._client(db, payer).get("/api/horses/h-bella/ledger-access").status_code == 403


def test_a_record_the_horse_no_longer_names_gives_nothing():
    db = fd27._db()
    db.users.rows.append(dict(REC_PERSON))
    db.owners.rows.append({"id": "rec-old", "barn_id": "barn-1", "user_id": "rec-person"})  # Bella names owner-1
    assert fd27._grant(db, REC_PERSON, category="provider", user_id="vet-1").status_code == 403


def test_a_person_on_the_owner_record_sets_the_listing():
    db = fd27._db()
    _record_owned(db)
    out = fd27._client(db, REC_PERSON).put("/api/horses/h-bella/listing", json={"state": "for_sale"})
    assert out.status_code == 200 and out.json()["listing"]["set_by_role"] == "owner"


# --- founder C26 / C27 (2 Nov 2026) ---------------------------------------------------------------

def test_an_owner_whose_age_is_not_recorded_acts_as_an_adult():
    # C26 "Known minors only": an unknown age (a rider account with no age) is not refused here,
    # although messaging still treats it as a minor (FF-04-R008).
    db = fd27._db()
    owner = next(u for u in db.users.rows if u["id"] == "owner-1")
    owner.update({"role": "rider"})
    owner.pop("minor_status", None)
    owner.pop("birthdate", None)
    rider_owner = dict(owner)
    made = fd27._grant(db, rider_owner, category="provider", user_id="vet-1")
    assert made.status_code == 200, made.text
    assert fd27._client(db, rider_owner).get("/api/horses/h-bella/ledger-access").json()["owner_controls"] is True


def test_a_known_minor_owner_does_not_act():
    for status in ("under_13", "minor_13_to_17"):
        db = fd27._db()
        _minor_owned(db)
        kid = next(u for u in db.users.rows if u["id"] == "kid-owner")
        kid["minor_status"] = status
        assert fd27._grant(db, dict(kid), category="provider", user_id="vet-1").status_code == 403, status


def test_a_paying_account_on_an_adults_owner_record_is_not_the_owner():
    # C27 "Owners only": account_user_id gives no owner authority; the record's own people do.
    db = fd27._db()
    _record_owned(db)
    db.users.rows.append({"id": "payer-1", "role": "horse_owner", "barn_id": "barn-1", "email": "p@x.test"})
    next(r for r in db.owners.rows if r["id"] == "rec-1")["account_user_id"] = "payer-1"
    payer = {"id": "payer-1", "role": "horse_owner", "barn_id": "barn-1"}
    assert fd27._grant(db, payer, category="provider", user_id="vet-1").status_code == 403
    assert fd27._client(db, payer).put("/api/horses/h-bella/listing", json={"state": "for_sale"}).status_code == 403
    assert fd27._grant(db, REC_PERSON, category="provider", user_id="vet-1").status_code == 200


def test_owner_side_reads_elsewhere_still_count_a_paying_account_on_an_adults_record():
    # C27 narrows acting on access only; the shared owner-side read (#899) is unchanged.
    import asyncio
    from core import care_item_instructions as cii
    db = fd27._db()
    horse = _record_owned(db)
    next(r for r in db.owners.rows if r["id"] == "rec-1")["account_user_id"] = "payer-1"
    basis = asyncio.run(cii.owner_side_basis(db, {"id": "payer-1"}, horse, "barn-1"))
    assert basis == cii.OWNER_SIDE_RECORD


def test_a_role_held_elsewhere_does_not_preview_a_grant():
    db = fd27._db()
    gid = fd27._grant(db, fd27.OWNER, category="provider", user_id="vet-1").json()["grant"]["id"]
    elsewhere = fd27.FACILITY  # an admin of another barn
    out = fd27._client(db, elsewhere).get(f"/api/horses/h-bella/ledger-view?grant_id={gid}")
    assert out.status_code == 404
    assert fd27._client(db, fd27.MANAGER).get(f"/api/horses/h-bella/ledger-view?grant_id={gid}").status_code == 200


def _adult_named_owner(db, **user_changes):
    """Olive owns Bella; her own row has no age unless changed."""
    owner = next(u for u in db.users.rows if u["id"] == "owner-1")
    owner.pop("minor_status", None)
    owner.pop("birthdate", None)
    owner.update(user_changes)
    return dict(owner)


def test_a_known_minor_is_refused_even_when_another_record_reads_unknown():
    # C26 counts any record that says minor; mixed data never turns a minor into "unknown".
    cases = {
        "explicit minor plus an unreadable birthdate":
            lambda db: _adult_named_owner(db, minor_status="under_13", birthdate="2015/03/04"),
        "account says 13 to 17, its linked profile says unknown": lambda db: (
            db.student_profiles.rows.append({"id": "sp-o", "barn_id": "barn-1", "minor_status": "unknown"}),
            _adult_named_owner(db, minor_status="minor_13_to_17", student_profile_id="sp-o"))[1],
        "no age on the account; a rider row elsewhere has an under-13 birthdate": lambda db: (
            db.riders.rows.append({"id": "rider-x", "barn_id": "barn-2", "user_id": "owner-1",
                                   "birthdate": "2018-05-01"}),
            _adult_named_owner(db))[1],
    }
    for name, setup in cases.items():
        db = fd27._db()
        who = setup(db)
        assert fd27._grant(db, who, category="provider", user_id="vet-1").status_code == 403, name



def test_only_who_acts_or_a_grantor_role_here_previews_a_grant(monkeypatch):
    # Lead, 2 Nov 2026 (under C27): the preview is for whoever acts as the owner, or a grantor role in the
    # horse's own barn; never a reader only, nor a role elsewhere.
    db = fd27._db()
    _record_owned(db)
    db.users.rows.append({"id": "payer-1", "role": "horse_owner", "barn_id": "barn-1", "email": "p@x.test"})
    next(r for r in db.owners.rows if r["id"] == "rec-1")["account_user_id"] = "payer-1"
    gid = fd27._grant(db, REC_PERSON, category="provider", user_id="vet-1").json()["grant"]["id"]
    preview = f"/api/horses/h-bella/ledger-view?grant_id={gid}"
    payer = {"id": "payer-1", "role": "horse_owner", "barn_id": "barn-1"}
    assert fd27._client(db, payer).get(preview).status_code == 404               # a payer reads the list only
    assert fd27._client(db, REC_PERSON).get(preview).status_code == 200          # the record's own person
    assert fd27._client(db, fd27.MANAGER).get(preview).status_code == 200        # a grantor role here


def test_a_guardian_does_not_preview_a_grant_here_or_elsewhere():
    for barn, role in (("barn-1", "parent"), ("barn-9", "barn_manager")):
        db = fd27._db()
        _minor_owned(db)
        gid = fd27._grant(db, fd27.MANAGER, category="provider", user_id="vet-1").json()["grant"]["id"]
        dad = {**DAD, "role": role, "barn_id": barn}
        next(u for u in db.users.rows if u["id"] == "dad-1").update(dad)
        out = fd27._client(db, dad).get(f"/api/horses/h-bella/ledger-view?grant_id={gid}")
        assert out.status_code == 404, (barn, role)
