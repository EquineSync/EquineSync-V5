"""One read of everyone a horse is related to (FF-07-R001, the relationships half).

Before this, a horse's relationships were split across the Leasee and Ledger tabs, the provider pages and the
identity panel, and owners had no view of them at all. ``relationships`` gathers them from the records that hold
them, without changing any:

- owner: the owner fields on the horse (a user, or an owner record and its own people), and past owners from
  accepted transfers;
- custodian: the horse's barn, its assigned trainer, and custodians removed by an approved transfer of care;
- lessee and ledger_grantee: the lease and FD-27 grants (a provider-category grant reads as a provider);
- provider: the barn's provider assignments. A provider, from an assignment or a provider-category grant, is named
  and given their role, never their account id (the lead, 11 Nov 2026, under Providers 4b).

Each entry says whether it is ``current``, ``pending``, ``suspended`` (on record, but giving nothing now: a
withdrawn listing, a lease no longer on the horse) or ``historical``, since and until when, its scope, the record
it comes from, and what it lets the person do (``authority``). "Current" follows the same rules as the access
itself (the horse's lessee and viewer lists, the horse's own barn).

``full`` is for whoever acts as the owner and the grantor roles of the horse's barn. Anyone else on the owner side
(a paying-account link, a guardian, a minor owner) sees current owners and custodians only, by name and kind
with no account ids or roles; a known minor's name only if it is their own; and never the name of an owner record
with nobody on it, which could be a minor's (lead, 2 Nov 2026, under C27: paying is not owning). Authority follows the owner rules of
``leasee_grants.owner_standing``: a known minor owner reads and does not act; a paying-account link on an owner
record is not the owner. Seeing a relationship never confers authority: every action rechecks at call time.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from core import horse_ledger_grants as hlg
from core import leasee_grants as fd08

CURRENT, PENDING, SUSPENDED, HISTORICAL = "current", "pending", "suspended", "historical"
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


def _as_provider(person: Dict[str, Any]) -> Dict[str, Any]:
    """A provider as the owner side and the barn read them: by name and role, never their account id (the lead,
    11 Nov 2026, under Providers 4b's ruling that a decider never reads a provider's account id). The id is None, as
    for a provider known only by the barn's catalogue; the name, role and a pending invitee's masked address stay.
    The entry's own source_record names the record."""
    return {**person, "id": None}


def _grant_status(row: Dict[str, Any], horse: Dict[str, Any], now: datetime, lessees: List[str]) -> str:
    """By the access rules themselves: a lease is current only for a lessee the horse lists now
    (``active_lessee_ids``, FF-07-R004); a ledger grant only while in effect and on the viewer list."""
    status = fd08.effective_status(row, now)
    if status == fd08.STATUS_ACTIVE:
        if row.get("grant_type") == fd08.GRANT_TYPE:
            return CURRENT if row.get("grantee_user_id") in lessees else SUSPENDED
        listed = row.get("grantee_user_id") in (horse.get(hlg.HORSE_FIELD) or [])
        return CURRENT if hlg.in_effect(row, horse, now) and listed else SUSPENDED
    if status in (fd08.STATUS_PENDING, fd08.STATUS_HELD):
        return PENDING
    return HISTORICAL


def _withheld(what: str = "a minor co-owner") -> Dict[str, Any]:
    return {"id": None, "name": None, "role": None, "withheld": what}


def _limited(entry: Dict[str, Any]) -> Dict[str, Any]:
    """An entry for a reader who does not act: the person's name and kind, no account id or role."""
    person = entry.get("person") or {}
    if entry["source_record"].endswith(":trainer"):
        kind = "trainer"
    elif person.get("role") == "facility":
        kind = "facility"
    else:
        kind = entry["type"]
    shown = {"name": person.get("name"), "kind": kind}
    if person.get("withheld"):
        shown["withheld"] = person["withheld"]
    # The kind of record only (owner_record, barn, horse), never its id.
    return {**entry, "person": shown, "source_record": entry["source_record"].split(":", 1)[0]}


def _recorded_role(entry: Dict[str, Any]) -> Optional[str]:
    """The role the source record gives the person here, never their home role (the lead, 15 Nov 2026, with the move
    gap): owner for an owner, trainer for the assigned trainer, the role a removal records, lessee for a lease, and a
    provider assignment's category. A ledger grant records none."""
    source = entry["source_record"]
    if entry["type"] == "owner":
        return "owner_record" if (entry.get("person") or {}).get("role") == "owner_record" else "owner"
    if source.endswith(":trainer"):
        return "trainer"
    if source.startswith(("custodian_removal", "provider_assignment:")):
        return next(iter(entry.get("scope") or []), None)
    return "lessee" if entry["type"] == "lessee" else None


def _as_recorded(entries: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """For a full reader who does not act as the owner: each person without an account id, and with the role their
    record gives them here. The horse's own barn stays as it is (it is the barn, not a person)."""
    out = []
    for e in entries:
        if e["source_record"].startswith("barn:"):
            out.append(e)
            continue
        out.append({**e, "person": {**(e.get("person") or {}), "id": None, "role": _recorded_role(e)}})
    return out


def _limited_view(entries: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """What a reader who does not act sees: current and pending entries only, each limited. (Past owners are
    also never gathered for them; each rule holds on its own.)"""
    return [_limited(e) for e in entries if e["status"] != HISTORICAL]


async def relationships(db, horse: Dict[str, Any], *, now: datetime, full: bool = True,
                        viewer_id: Optional[str] = None, acts_as_owner: bool = False) -> List[Dict[str, Any]]:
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
        if oid in records and not holders:  # a record with nobody on it yet (a company, say): shown by name
            record_name = records[oid].get("full_name") or records[oid].get("name")
            # Its person cannot be checked for age, so a reader who does not act never sees its name.
            shown = {"id": None, "name": record_name, "role": "owner_record"} if full else _withheld("an owner record")
            out.append({"type": "owner", "person": shown,
                        "status": CURRENT, "since": None, "until": None, "scope": ["owner"],
                        "source_record": f"owner_record:{oid}", "authority": [],
                        "note": "No person is on this owner record, so nobody acts for it here."})
        for uid in holders or []:
            if uid in seen_owner_people:
                continue
            seen_owner_people.add(uid)
            acts, _reads = await fd08.owner_standing(db, {"id": uid}, horse)
            person = _person(people, uid)
            if not full and uid != viewer_id and not acts and await fd08._known_minor(db, uid, horse.get("barn_id") or ""):
                person = _withheld()
            out.append({
                "type": "owner", "person": person, "status": CURRENT,
                "since": since_owner.get(uid), "until": None,
                "scope": ["owner"],
                "source_record": f"owner_record:{oid}" if oid in records else f"horse:{hid}:owner",
                "authority": list(OWNER_AUTHORITY) if acts else ["read"],
                **({} if acts else {"note": "Reads the horse's access; a guardian acts for a minor owner."}),
            })
    past: Dict[str, Dict[str, Any]] = {}
    for t in transfers:  # oldest first: an owner who sold more than once keeps their latest sale
        prior = t.get("from_owner_user_id")
        if prior and prior not in seen_owner_people:
            past[prior] = {"type": "owner", "person": _person(people, prior), "status": HISTORICAL,
                           "since": None, "until": t.get("accepted_at"), "scope": ["owner"],
                           # No row id for a reader who does not act as the owner (the lead, 15 Nov 2026).
                           "source_record": f"transfer:{t.get('id')}" if acts_as_owner else "transfer",
                           "authority": []}
    if full:
        out.extend(past.values())

    # --- custodians: the barn, the assigned trainer, and custodians removed by a transfer of care ---------------
    barn = await db.barns.find_one({"id": horse.get("barn_id")}, {"_id": 0, "id": 1, "name": 1}) \
        if horse.get("barn_id") else None
    if barn:
        out.append({"type": "custodian", "person": {"id": barn["id"], "name": barn.get("name"), "role": "facility"},
                    "status": CURRENT, "since": None, "until": None, "scope": ["care", "facility"],
                    "source_record": f"barn:{barn['id']}", "authority": list(BARN_AUTHORITY)})
    trainer_id = next((horse.get(f) for f in fd08.TRAINER_FIELDS if horse.get(f)), None)
    removals = await db[hlg.REMOVAL_COLLECTION].find(
        # An undone removal still ended that custody: the transfer of care stands, only the fence was lifted.
        {"horse_id": hid, "status": {"$in": [hlg.REMOVAL_APPROVED, hlg.REMOVAL_UNDONE]}}, {"_id": 0}).to_list(100)
    people.update(await _people(db, [trainer_id, *(r.get("target_user_id") for r in removals)]))
    if trainer_id and not hlg.is_removed_custodian({"id": trainer_id}, horse):
        trainer = _person(people, trainer_id)
        out.append({"type": "custodian", "person": trainer, "status": CURRENT,
                    "since": None, "until": None, "scope": ["care", "training"],
                    "source_record": f"horse:{hid}:trainer",
                    # As custodian_role_of: an assigned trainer acts only with a trainer account.
                    "authority": list(TRAINER_AUTHORITY) if (trainer.get("role") or "") == "trainer" else []})
    for r in removals:
        # The move gap (the lead, 15 Nov 2026): a removal another barn wrote names nobody to a reader who does not
        # act as the owner; its role and date stay.
        hidden = not acts_as_owner and hlg.written_elsewhere(r, horse)
        person = {"id": None, "name": None, "role": None, "withheld": "removed at another barn"} if hidden \
            else _person(people, r.get("target_user_id"))
        out.append({"type": "custodian", "person": person, "status": HISTORICAL,
                    "since": None, "until": r.get("effective_at") or r.get("approved_at"),
                    "scope": [r.get("target_role") or "custodian"],
                    # A hidden removal gives no row id either: the record's kind only.
                    "source_record": "custodian_removal" if hidden else f"custodian_removal:{r.get('id')}",
                    "authority": []})

    if not full:
        return _limited_view(out)

    # --- lessees, ledger grantees and providers ----------------------------------------------------------------
    lessees = await fd08.active_lessee_ids(db, horse, now)
    grants = await db[fd08.COLLECTION].find({"horse_id": hid}, {"_id": 0}).sort("created_at", 1).to_list(500)
    assignments = await db.horse_provider_assignments.find({"horse_id": hid}, {"_id": 0}).to_list(200)
    for a in assignments:  # linked by a user id, a list of them, or a catalog provider
        a["_uid"] = a.get("provider_user_id") or next(iter(a.get("provider_user_ids") or []), None)
    catalog = {r["id"]: r for r in await db.service_providers.find(
        {"id": {"$in": sorted({a["provider_id"] for a in assignments if a.get("provider_id")})}},
        {"_id": 0, "id": 1, "name": 1, "business_name": 1}).to_list(200)} if any(a.get("provider_id") for a in assignments) else {}
    people.update(await _people(db, [*(g.get("grantee_user_id") for g in grants), *(a["_uid"] for a in assignments)]))
    for g in grants:
        status = _grant_status(g, horse, now, lessees)
        lease = g.get("grant_type") == fd08.GRANT_TYPE
        provider = not lease and g.get("category") == hlg.CATEGORY_PROVIDER
        kind = "lessee" if lease else ("provider" if provider else "ledger_grantee")
        scope = list(g.get("scope") or []) if lease else [g.get("category")]
        if not lease and g.get("redactions"):
            scope.append("redacted: " + ", ".join(sorted(g["redactions"])))
        person = _person(people, g.get("grantee_user_id"), g.get("grantee_email"))
        source = f"grant:{g.get('id')}"
        # The move gap (the lead, 15 Nov 2026): a ledger grant another barn wrote, for a reader who does not act as
        # the owner. Still in effect: the grantee by name (as the listing's stub). Otherwise nobody named, no scope
        # and no row id: what it was and when.
        if not lease and not acts_as_owner and hlg.written_elsewhere(g, horse):
            if fd08.effective_status(g, now) not in (fd08.STATUS_ACTIVE, fd08.STATUS_PENDING):
                person, scope, source = {"id": None, "name": None, "role": None, "withheld": "given at another barn"}, [], "grant"
            else:   # still in effect: by name alone, never another barn's invitee address (CodeRabbit on #1483)
                person = {k: v for k, v in person.items() if k != "invited_as"}
        out.append({
            "type": kind, "person": _as_provider(person) if provider else person,
            "status": status, "since": g.get("activated_at") or g.get("starts_at") or g.get("created_at"),
            "until": g.get("revoked_at") or g.get("ends_at"), "scope": scope,
            "source_record": source,
            "authority": (list(LEASE_AUTHORITY) if lease else list(READ_AUTHORITY)) if status == CURRENT else [],
        })
    for a in assignments:
        # An assignment counts where the horse is now: one from a barn it has left gives nothing here.
        here = not a.get("barn_id") or a.get("barn_id") == horse.get("barn_id")
        active = (a.get("status") or "").strip().lower() == "active"
        current = active and here
        listed = catalog.get(a.get("provider_id")) or {}
        person = _as_provider(_person(people, a["_uid"])) if a["_uid"] else {
            "id": None, "name": listed.get("business_name") or listed.get("name"), "role": "service_provider"}
        scope = [a.get("category")] if a.get("category") else []
        source = f"provider_assignment:{a.get('id')}"
        # The lead's ruling, 15 Nov 2026: the old barn's provider is not the new barn's to see. For a reader who does
        # not act as the owner, an assignment another barn made names nobody and gives no row id, as an ended grant.
        if not acts_as_owner and not current and hlg.written_elsewhere(a, horse):
            person, scope, source = {"id": None, "name": None, "role": None, "withheld": "provided at another barn"}, [], \
                "provider_assignment"
        out.append({
            "type": "provider", "person": person,
            "status": CURRENT if current else (SUSPENDED if active else HISTORICAL), "since": a.get("created_at"),
            "until": None if current else (a.get("ended_at") or a.get("updated_at")),
            "scope": scope,
            "source_record": source,
            "authority": list(READ_AUTHORITY) if current else [],
        })
    return out if acts_as_owner else _as_recorded(out)
