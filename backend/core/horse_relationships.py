"""One read of everyone a horse is related to (FF-07-R001, the relationships half).

Before this, a horse's relationships were split across the Leasee and Ledger tabs, the provider pages and the
identity panel, and owners had no view of them at all. ``relationships`` gathers them from the records that hold
them, without changing any:

- owner: the owner fields on the horse (a user, or an owner record and its own people), and past owners from
  accepted transfers;
- custodian: the horse's barn, its assigned trainer, and custodians removed by an approved transfer of care;
- lessee and ledger_grantee: the lease and FD-27 grants (a provider-category grant reads as a provider);
- provider: the barn's provider assignments.

Each entry says whether it is ``current``, ``pending`` or ``historical``, since and until when, its scope, the
record it comes from, and what it lets the person do (``authority``). Authority follows the owner rules of
``leasee_grants.owner_standing``: a known minor owner reads and does not act; a paying-account link on an owner
record is not the owner. Seeing a relationship never confers authority: every action rechecks at call time.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from core import horse_ledger_grants as hlg
from core import leasee_grants as fd08

CURRENT, PENDING, HISTORICAL = "current", "pending", "historical"
OWNER_AUTHORITY = ["grant_access", "revoke_access", "set_listing", "approve_transfer_of_care"]
TRAINER_AUTHORITY = ["grant_access", "revoke_own_grants"]
BARN_AUTHORITY = ["grant_access", "revoke_access", "set_listing"]
READ_AUTHORITY = ["read_ledger"]
LEASE_AUTHORITY = ["read_horse", "request_care"]


def _mask(email: Optional[str]) -> Optional[str]:
    """An invitee not yet signed up, named without their full address."""
    if not email or "@" not in email:
        return None
    local, domain = email.split("@", 1)
    return f"{local[:1]}…@{domain}"


async def _people(db, ids) -> Dict[str, Dict[str, Any]]:
    wanted = sorted({i for i in ids if isinstance(i, str) and i})
    if not wanted:
        return {}
    rows = await db.users.find({"id": {"$in": wanted}}, {"_id": 0, "id": 1, "full_name": 1, "role": 1}).to_list(500)
    return {r["id"]: {"id": r["id"], "name": r.get("full_name"), "role": r.get("role")} for r in rows}


def _person(people: Dict[str, Dict[str, Any]], uid: Optional[str], email: Optional[str] = None) -> Dict[str, Any]:
    if uid and uid in people:
        return dict(people[uid])
    if uid:
        return {"id": uid, "name": None, "role": None}
    return {"id": None, "name": None, "role": None, "invited_as": _mask(email)}


def _grant_status(row: Dict[str, Any], horse: Dict[str, Any], now: datetime) -> str:
    status = fd08.effective_status(row, now)
    if status == fd08.STATUS_ACTIVE:
        return CURRENT if row.get("grant_type") != hlg.GRANT_TYPE or hlg.in_effect(row, horse, now) else HISTORICAL
    if status in (fd08.STATUS_PENDING, fd08.STATUS_HELD):
        return PENDING
    return HISTORICAL


async def relationships(db, horse: Dict[str, Any], *, now: datetime) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    hid = horse["id"]

    # --- owners: the horse's owner fields (a user, or an owner record), then past owners ---------------------------
    named: List[str] = []
    for f in fd08.OWNER_FIELDS:
        if isinstance(horse.get(f), str) and horse.get(f) and horse.get(f) not in named:
            named.append(horse[f])
    for f in fd08.OWNER_LIST_FIELDS:
        for i in horse.get(f) or []:
            if isinstance(i, str) and i and i not in named:
                named.append(i)
    records = {r["id"]: r for r in await db.owners.find({"id": {"$in": named}}, {"_id": 0}).to_list(50)} if named else {}
    record_people = {rid: [v for f in fd08.RECORD_PEOPLE_FIELDS
                           for v in ((r.get(f) or []) if f == "user_ids" else [r.get(f)]) if isinstance(v, str) and v]
                     for rid, r in records.items()}
    transfers = await db.horse_transfer_requests.find(
        {"horse_id": hid, "status": "accepted"}, {"_id": 0}).sort("accepted_at", 1).to_list(100)
    people = await _people(db, [*named, *(p for ps in record_people.values() for p in ps),
                                *(t.get("from_owner_user_id") for t in transfers),
                                *(t.get("to_owner_user_id") for t in transfers)])
    since_owner = {t.get("to_owner_user_id"): t.get("accepted_at") for t in transfers}
    seen_owner_people = set()
    for oid in named:
        holders = record_people.get(oid) if oid in records else [oid]
        for uid in holders or []:
            if uid in seen_owner_people:
                continue
            seen_owner_people.add(uid)
            acts, _reads = await fd08.owner_standing(db, {"id": uid}, horse)
            out.append({
                "type": "owner", "person": _person(people, uid), "status": CURRENT,
                "since": since_owner.get(uid), "until": None,
                "scope": ["owner"],
                "source_record": f"owner_record:{oid}" if oid in records else f"horse:{hid}:owner",
                "authority": list(OWNER_AUTHORITY) if acts else ["read"],
                **({} if acts else {"note": "Reads the horse's access; a guardian acts for a minor owner."}),
            })
    for t in transfers:
        prior = t.get("from_owner_user_id")
        if prior and prior not in seen_owner_people:
            out.append({"type": "owner", "person": _person(people, prior), "status": HISTORICAL,
                        "since": None, "until": t.get("accepted_at"), "scope": ["owner"],
                        "source_record": f"transfer:{t.get('id')}", "authority": []})

    # --- custodians: the barn, the assigned trainer, and custodians removed by a transfer of care ---------------
    barn = await db.barns.find_one({"id": horse.get("barn_id")}, {"_id": 0, "id": 1, "name": 1}) \
        if horse.get("barn_id") else None
    if barn:
        out.append({"type": "custodian", "person": {"id": barn["id"], "name": barn.get("name"), "role": "facility"},
                    "status": CURRENT, "since": None, "until": None, "scope": ["care", "facility"],
                    "source_record": f"barn:{barn['id']}", "authority": list(BARN_AUTHORITY)})
    trainer_id = next((horse.get(f) for f in fd08.TRAINER_FIELDS if horse.get(f)), None)
    removals = await db[hlg.REMOVAL_COLLECTION].find(
        {"horse_id": hid, "status": hlg.REMOVAL_APPROVED}, {"_id": 0}).to_list(100)
    people.update(await _people(db, [trainer_id, *(r.get("target_user_id") for r in removals)]))
    if trainer_id and trainer_id not in (horse.get(hlg.REMOVED_FIELD) or []):
        out.append({"type": "custodian", "person": _person(people, trainer_id), "status": CURRENT,
                    "since": None, "until": None, "scope": ["care", "training"],
                    "source_record": f"horse:{hid}:trainer", "authority": list(TRAINER_AUTHORITY)})
    for r in removals:
        out.append({"type": "custodian", "person": _person(people, r.get("target_user_id")), "status": HISTORICAL,
                    "since": None, "until": r.get("effective_at") or r.get("approved_at"),
                    "scope": [r.get("target_role") or "custodian"],
                    "source_record": f"custodian_removal:{r.get('id')}", "authority": []})

    # --- lessees, ledger grantees and providers ----------------------------------------------------------------
    grants = await db[fd08.COLLECTION].find({"horse_id": hid}, {"_id": 0}).sort("created_at", 1).to_list(500)
    assignments = await db.horse_provider_assignments.find({"horse_id": hid}, {"_id": 0}).to_list(200)
    people.update(await _people(db, [*(g.get("grantee_user_id") for g in grants),
                                     *(a.get("provider_user_id") for a in assignments)]))
    for g in grants:
        status = _grant_status(g, horse, now)
        lease = g.get("grant_type") == fd08.GRANT_TYPE
        provider = not lease and g.get("category") == hlg.CATEGORY_PROVIDER
        kind = "lessee" if lease else ("provider" if provider else "ledger_grantee")
        scope = list(g.get("scope") or []) if lease else [g.get("category")]
        if not lease and g.get("redactions"):
            scope.append("redacted: " + ", ".join(sorted(g["redactions"])))
        out.append({
            "type": kind, "person": _person(people, g.get("grantee_user_id"), g.get("grantee_email")),
            "status": status, "since": g.get("activated_at") or g.get("starts_at") or g.get("created_at"),
            "until": g.get("revoked_at") or g.get("ends_at"), "scope": scope,
            "source_record": f"grant:{g.get('id')}",
            "authority": (list(LEASE_AUTHORITY) if lease else list(READ_AUTHORITY)) if status == CURRENT else [],
        })
    for a in assignments:
        current = (a.get("status") or "").strip().lower() == "active"
        out.append({
            "type": "provider", "person": _person(people, a.get("provider_user_id")),
            "status": CURRENT if current else HISTORICAL, "since": a.get("created_at"),
            "until": None if current else (a.get("ended_at") or a.get("updated_at")),
            "scope": [a.get("category")] if a.get("category") else [],
            "source_record": f"provider_assignment:{a.get('id')}",
            "authority": list(READ_AUTHORITY) if current else [],
        })
    return out
