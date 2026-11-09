"""Help on a horse's profile: who to turn to for this horse (founder, 8 Nov 2026, item 9).

The founder's words: "add an option for each horse's profile to have a help option which opens a list of the care
providers ... including trainer, vet, fairer, and other reoccurring care providers. If option is being viewed by a
profile type which is not the horse's owner, then the owner should be at the top of the list."

Who reads it: barn staff of the horse's barn, the horse's owner side (core.care_item_instructions.speaks_for_horse),
an active lessee, and a provider with a current grant on the horse (core.provider_access.provider_grants). Anyone
else gets the same 404 as a horse that is not there, and so does someone the owner removed (FD-27).

What it lists (Providers, 8 Nov 2026: four sources, read live):

- the owner first, for anyone who is not the owner side: the owner record's own people (never a payer or a linked
  account, B7-5), a minor owner's verified guardians in their place (core.hlc_notices.routed, as HLC's notices
  route). Not for a provider whose grant on the horse redacts the owner's identity (FD-27 ``owner_identity``);
- the horse's trainer (``trainer_id`` / ``trainer_user_id``);
- its providers: active ``horse_provider_assignments`` by ``provider_user_id``, by ``provider_user_ids`` (a practice's
  members) and by ``provider_id`` (the barn's catalogue entry, ``service_providers``), only where the horse is now; and
  active FD-27 ``provider`` ledger grants on the horse. Nobody the owner removed is listed.

Each entry is a name, the company or practice where one is recorded, and what they are to the horse. No phone number,
email or address: whether those reach the owner side is undecided (Providers, 8 Nov), so nothing here shows them, and a
name or company that holds one (an "@" or a run of digits, core.participant_inbox.safe_name's rule) is not shown.
Only current accounts are listed (core.barn_members.person_is_current): not a deleted, closed, suspended, pending or
rejected one. A minor is never named here: a minor owner's verified guardians are listed instead, and when none
stands, the owner is left out and the list says to contact the barn (``owner_note``; lead, 9 Nov 2026), so it never
reads as if the horse had no owner. The horse in a disabled barn answers 404 to everyone.

Behind ``CARE_HORSE_HELP_ENABLED``, off: the route is not mounted and the profile shows no Help.
"""
from __future__ import annotations

import os
from typing import Any, Dict, List, Mapping, Optional

from fastapi import HTTPException

ENV = "CARE_HORSE_HELP_ENABLED"
NOT_FOUND = "Horse not found"
# What each is to the horse, in the order the list shows them after the owner.
KINDS = ("owner", "trainer", "vet", "farrier", "dentist", "chiropractor", "body_worker", "massage", "acupuncturist",
         "saddle_fitter", "nutritionist", "other")
LABELS = {"owner": "Owner", "owner_guardian": "Owner's guardian", "trainer": "Trainer", "vet": "Vet",
          "farrier": "Farrier", "dentist": "Equine dentist", "chiropractor": "Chiropractor",
          "body_worker": "Body worker", "massage": "Massage therapist", "acupuncturist": "Acupuncturist",
          "saddle_fitter": "Saddle fitter", "nutritionist": "Nutritionist", "other": "Care provider"}
ROLE_KIND = {"veterinarian": "vet", "farrier": "farrier"}
OWNER_IDENTITY = "owner_identity"
OWNER_NOTE = "Contact the barn to reach this horse's owner."
MAX_ROWS = 200


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    value = (env if env is not None else os.environ).get(ENV) or ""
    return value.strip().lower() in ("1", "true", "yes", "on")


def _text(value: Any) -> Optional[str]:
    """Text a person may be shown by name: never one holding an email address or a phone number."""
    from core.participant_inbox import safe_name
    return safe_name(value, fallback=None) if isinstance(value, str) and value.strip() else None


def _kind(category: Any) -> str:
    category = str(category or "").strip().lower()
    return category if category in LABELS and category not in ("owner", "owner_guardian") else "other"


async def _reader(db, user: Dict[str, Any], horse_id: str):
    """(horse, how they read): "staff", "owner", "lessee" or "provider"; 404 for anyone else."""
    from core import barn_scope
    from core.provider_access import grant_redactions, is_provider_user, provider_grants
    if is_provider_user(user):
        grants = [g for g in await provider_grants(db, user) if g.get("horse_id") == horse_id]
        horse = await db.horses.find_one({"id": horse_id, "archived_at": {"$exists": False}}, {"_id": 0}) if grants else None
        here = [g for g in grants if horse and (not g.get("barn_id") or g.get("barn_id") == horse.get("barn_id"))]
        if here:
            await _require_active_barn(db, horse)
            return horse, "provider", grant_redactions(here, horse_id, horse.get("barn_id"))
        # No grant here: a provider who owns the horse reads it as its owner, below.
    from core.care_item_instructions import speaks_for_horse
    from core.care_owner_requests import horse_for
    from core.provider_lessee_reads import is_active_lessee
    from core.tenancy import resolve_barn_id
    barn_id = resolve_barn_id(user)
    horse = await horse_for(db, user, barn_id, horse_id)   # this barn, not archived, never to someone removed (FD-27)
    await _require_active_barn(db, horse)
    if await speaks_for_horse(db, user, horse, barn_id):
        return horse, "owner", []
    if barn_scope.is_barn_staff(user) and user.get("barn_id") == horse.get("barn_id"):
        return horse, "staff", []
    if not is_provider_user(user) and await is_active_lessee(db, user, horse):
        return horse, "lessee", []
    raise HTTPException(404, NOT_FOUND)


async def _require_active_barn(db, horse: Dict[str, Any]) -> None:
    barn = await db.barns.find_one({"id": horse.get("barn_id")}, {"_id": 0, "status": 1}) or {}
    if (barn.get("status") or "").strip().lower() == "disabled":
        raise HTTPException(404, NOT_FOUND)   # as provider_access: nothing reaches a disabled barn


async def _names(db, user_ids: List[str]) -> Dict[str, Dict[str, Any]]:
    from core.helpers import USER_SECRET_FIELDS
    ids = sorted({i for i in user_ids if isinstance(i, str) and i})
    if not ids:
        return {}
    from core.barn_members import person_is_current
    rows = await db.users.find({"id": {"$in": ids}}, {"_id": 0, **{f: 0 for f in USER_SECRET_FIELDS}}).to_list(MAX_ROWS)
    # Never a deleted, closed, suspended (account or role), pending or rejected account (core.barn_members).
    return {r["id"]: r for r in rows if person_is_current(r)}


def _person_name(person: Dict[str, Any]) -> Optional[str]:
    # A name only: an email address is never shown as one.
    return _text(person.get("display_name")) or _text(person.get("full_name")) or _text(person.get("name"))


async def _owners(db, horse: Dict[str, Any]) -> tuple:
    """([(user id, as_guardian)], held): the people who stand for the owner as HLC's notices reach them, less any minor,
    and whether a minor owner was held back."""
    from core import hlc_notices
    from core.leasee_grants import OWNER_FIELDS, OWNER_LIST_FIELDS, people_behind
    ids = [horse.get(f) for f in OWNER_FIELDS]
    for field in OWNER_LIST_FIELDS:
        ids.extend(horse.get(field) or [])
    from core.minor_communication import resolve_minor_recipients
    people = await people_behind(db, [i for i in ids if isinstance(i, str) and i])
    minors = {m.get("user_id") for m in await resolve_minor_recipients(db, barn_id=horse.get("barn_id") or "",
                                                                       user_ids=people)} if people else set()
    # Who a notice reaches, less any minor: a list shown to others names a minor owner's guardians, never the minor.
    routed = await hlc_notices.routed(db, barn_id=horse.get("barn_id"), user_ids=people)
    return [(uid, as_guardian) for uid, as_guardian in routed if uid not in minors], bool(minors)


async def _providers(db, horse: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Each provider of the horse once: {"user_id" or None, "kind", "name", "company"}."""
    from core import horse_ledger_grants as hlg
    rows = await db.horse_provider_assignments.find(
        {"horse_id": horse["id"], "status": "active"}, {"_id": 0}).to_list(MAX_ROWS)
    rows = [r for r in rows if not r.get("barn_id") or r.get("barn_id") == horse.get("barn_id")]
    catalog_ids = sorted({r["provider_id"] for r in rows if isinstance(r.get("provider_id"), str)})
    catalog = {c["id"]: c for c in await db.service_providers.find(
        {"id": {"$in": catalog_ids}, "status": {"$ne": "archived"}},   # as provider_access: an archived entry is no one's
        {"_id": 0, "id": 1, "name": 1, "business_name": 1, "company": 1,
                                       "provider_user_id": 1, "user_id": 1, "linked_user_id": 1}
    ).to_list(MAX_ROWS)} if catalog_ids else {}
    grants = await db[hlg.COLLECTION].find(
        {"horse_id": horse["id"], "grant_type": hlg.GRANT_TYPE, "category": hlg.CATEGORY_PROVIDER,
         "status": hlg.STATUS_ACTIVE}, {"_id": 0}).to_list(MAX_ROWS)
    grants = [g for g in grants if hlg.effective_status(g) == hlg.STATUS_ACTIVE
              and (not g.get("barn_id") or g.get("barn_id") == horse.get("barn_id"))]
    entries: List[Dict[str, Any]] = []
    for r in rows:
        kind = _kind(r.get("category"))
        members = ([r["provider_user_id"]] if isinstance(r.get("provider_user_id"), str) else []) + \
            [u for u in (r.get("provider_user_ids") or []) if isinstance(u, str)]
        listed = catalog.get(r.get("provider_id")) or {}
        linked = next((listed.get(f) for f in ("provider_user_id", "user_id", "linked_user_id")
                       if isinstance(listed.get(f), str) and listed.get(f)), None)
        company = _text(listed.get("company")) or _text(listed.get("business_name")) or _text(r.get("practice_name"))
        for uid in members:
            entries.append({"user_id": uid, "kind": kind, "company": company})
        if listed and not members:
            entries.append({"user_id": linked, "kind": kind, "name": _text(listed.get("name")), "company": company})
    ids = [e["user_id"] for e in entries] + [g.get("grantee_user_id") for g in grants]
    names = await _names(db, ids)
    # Accounts that exist at all: one that exists but is not current is left out; a catalogue entry linked to an id
    # with no account keeps its own name.
    accounts = {r["id"] for r in await db.users.find(
        {"id": {"$in": sorted({i for i in ids if isinstance(i, str)})}}, {"_id": 0, "id": 1}).to_list(MAX_ROWS)}
    assigned = {e["user_id"] for e in entries if e.get("user_id")}
    for g in grants:
        uid = g.get("grantee_user_id")
        if uid in assigned:
            continue   # already listed by what they do for the horse
        entries.append({"user_id": uid, "kind": ROLE_KIND.get(str((names.get(uid) or {}).get("role") or "")
                                                                  .strip().lower(), "other"), "company": None})
    out, seen = [], set()
    for e in entries:
        uid = e.get("user_id")
        if uid and hlg.is_removed_custodian({"id": uid}, horse):
            continue   # FD-27: never someone the owner removed (an owner is never fenced)
        if uid and uid in accounts and uid not in names:
            continue   # an account that is not current (deleted, suspended, pending)
        person = names.get(uid) or {}
        name = _person_name(person) or e.get("name")
        company = e.get("company") or _text(person.get("business_name"))
        key = (uid or name, e["kind"])
        if not name or key in seen:
            continue
        seen.add(key)
        out.append({"_uid": uid, "kind": e["kind"], "label": LABELS[e["kind"]], "name": name, "company": company})
    return out


async def help_list(db, user: Dict[str, Any], horse_id: str) -> Dict[str, Any]:
    horse, reads_as, redactions = await _reader(db, user, horse_id)
    items: List[Dict[str, Any]] = []
    owner_note = None
    if reads_as != "owner" and OWNER_IDENTITY not in redactions:
        owners, minor_held = await _owners(db, horse)
        people = await _names(db, [uid for uid, _ in owners])
        for uid, as_guardian in owners:
            name = _person_name(people.get(uid) or {})
            if name:
                kind = "owner_guardian" if as_guardian else "owner"
                items.append({"kind": kind, "label": LABELS[kind], "name": name, "company": None})
        if not items and minor_held and reads_as != "staff":
            # A minor owner with no standing guardian, never named: say who to ask. Barn staff are the barn.
            owner_note = OWNER_NOTE
    # trainer_id first, as horse_moves, care_lifecycle and community_help read it (a move writes trainer_id).
    trainer_id = next((horse.get(f) for f in ("trainer_id", "trainer_user_id") if isinstance(horse.get(f), str)), None)
    from core import horse_ledger_grants as hlg
    if trainer_id and not hlg.is_removed_custodian({"id": trainer_id}, horse):
        trainer = await _names(db, [trainer_id])
        name = _person_name(trainer.get(trainer_id) or {})
        if name:
            items.append({"kind": "trainer", "label": LABELS["trainer"], "name": name, "company": None})
    # The horse's trainer once, however they are linked.
    providers = [p for p in await _providers(db, horse) if not (p["kind"] == "trainer" and p["_uid"] == trainer_id)]
    for p in providers:
        p.pop("_uid")
    items.extend(sorted(providers, key=lambda p: (KINDS.index(p["kind"]) if p["kind"] in KINDS else len(KINDS),
                                                 p["name"].lower())))
    return {"horse_id": horse["id"], "horse_name": horse.get("name"), "items": items,
            **({"owner_note": owner_note} if owner_note else {})}
