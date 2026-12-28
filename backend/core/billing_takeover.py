"""Turning 18 PR 3 (#1672): a guardian link ends once the adult rider takes over their own billing.

The product decisions of 21 and 24 December 2026, and the Care and Safety lead's 7904482934 and 8019522190: turning 18
ends no guardian link. What ends one is the adult rider taking over the billing, as core.rider_billing.guardian_stops
(#2204) says: their own login has accepted, and still holds, a billing responsibility or a trainer agreement for them,
and this guardian pays nothing for them (no accepted, current record of their own, and not the account the barn bills).
``riders.account_user_id`` alone never ends a link: staff set it, and the rider accepts nothing.

``settle`` ends each such link of an adult rider's profile, as the adulthood transition did before PR 1 (#2225):
- the link is revoked (``revoked_reason``: ``rider_took_over_billing``), with the guardian's granted consents for that
  rider at that barn, and the guardian comes off the horses the rider owns there;
- the guardian is told, unless a protected report withholds them from this rider's notices, and so is the rider;
- each ended link is audited.
Each guardian is asked once, before anything is written. A read that fails raises, so nothing ends: the answer is not
known, never a yes. Only an adult rider's links end; a minor's, or one whose age isn't known, are never asked about.

It runs where the rider's own acceptance is recorded (``after_acceptance``: a billing responsibility, a trainer
agreement), and in a bounded sweep (``sweep``) for acceptances made before it and reads that failed. Behind
IDENTITY_FEATURES=billing_takeover_ends_link: off, nothing here runs.
"""
from __future__ import annotations

import logging
import os
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional, Tuple

logger = logging.getLogger(__name__)

ENV_VAR = "IDENTITY_FEATURES"
FEATURE = "billing_takeover_ends_link"
REASON = "rider_took_over_billing"
CHECKS = "billing_takeover_checks"     # one row per rider profile: when the sweep last asked about it
# Set on the link by the revoke, cleared once its notices and audit row are written; the sweep finishes any left.
NOTICE_OWED = "notice_owed"
AUDIT_ENTRY = "takeover_audit_entry_id"   # the audit row named at the revoke, so a retry stores it once
SWEEP_LIMIT = 200
AUDIT_ACTION = "identity.guardian_link.ended_billing_takeover"
GUARDIAN_EVENT = "billing_takeover_guardian_ended"
RIDER_EVENT = "billing_takeover_rider_told"


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    raw = (env if env is not None else os.environ).get(ENV_VAR) or ""
    return FEATURE in {part.strip().lower() for part in raw.split(",") if part.strip()}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _adult(profile: Dict[str, Any]) -> bool:
    from core.minor_safety import requires_guardian
    return not requires_guardian(profile.get("minor_status"))   # an unknown age needs a guardian: never asked about


def _name(person: Optional[Dict[str, Any]], fallback: str) -> str:
    return ((person or {}).get("display_name") or (person or {}).get("full_name") or fallback).strip() or fallback


async def settle(db, profile: Dict[str, Any], *, barn_id: Optional[str] = None) -> Dict[str, List[str]]:
    """End each active guardian link of this adult rider whose guardian ``guardian_stops`` says stops. ``barn_id``
    limits it to that barn's links (an acceptance there); each link is asked about its own barn's billing."""
    from core import adulthood, rider_billing
    from core.minor_safety import (CONSENT_GRANTED, GUARDIAN_LINK_ACTIVE, GUARDIAN_LINK_COLLECTION,
                                   GUARDIAN_LINK_REVOKED, GUARDIAN_WORKFLOW_CONSENT_COLLECTION)
    out: Dict[str, List[str]] = {"ended": [], "kept": []}
    if not _adult(profile):
        return out
    query: Dict[str, Any] = {"student_profile_id": profile["id"], "status": GUARDIAN_LINK_ACTIVE}
    if barn_id:
        query["barn_id"] = barn_id
    links = await db[GUARDIAN_LINK_COLLECTION].find(query, {"_id": 0}).to_list(100)
    # Asked once for each guardian at each barn, before anything is written: a read that raises ends nothing.
    stops: Dict[Tuple[Any, Any], bool] = {}
    for link in links:
        key = (link.get("barn_id"), link.get("guardian_user_id"))
        if key[1] and key not in stops:
            stops[key] = bool(await rider_billing.guardian_stops(db, key[0], profile, key[1]))
    ending = [link for link in links if stops.get((link.get("barn_id"), link.get("guardian_user_id")))]
    out["kept"] = [link["id"] for link in links if link not in ending]
    if not ending:
        return out
    withheld = await adulthood._withheld_for(db, profile)     # read before any write, so a failure ends nothing
    riders = await adulthood.rider_user_ids(db, profile)
    guardians = {row["id"]: row for row in await db.users.find(
        {"id": {"$in": sorted({link["guardian_user_id"] for link in ending})}},
        {"_id": 0, "id": 1, "full_name": 1, "display_name": 1}).to_list(100)}
    # Read before any write too: the riders each ending guardian still has an active link for at that barn.
    siblings: Dict[Tuple[Any, Any], List[str]] = {}
    for link in ending:
        key = (link.get("barn_id"), link["guardian_user_id"])
        if riders and key not in siblings:
            siblings[key] = await _sibling_riders(db, profile["id"], *key)
    rider_name = _name(profile, "The rider")
    for link in ending:
        now = _now()
        guardian, link_barn = link["guardian_user_id"], link.get("barn_id")
        # The consents and the horse's fields first, the link last: a failure part-way leaves the link active, so the
        # next settle (the hook's retry, or the sweep) finds it and finishes. Both writes are safe to repeat.
        await db[GUARDIAN_WORKFLOW_CONSENT_COLLECTION].update_many(
            {"student_profile_id": profile["id"], "barn_id": link_barn, "guardian_user_id": guardian,
             "status": CONSENT_GRANTED},
            {"$set": {"status": "revoked", "revoked_at": now, "updated_at": now}, "$inc": {"version": 1}})
        if riders:
            from core.leasee_grants import OWNER_FIELDS, OWNER_LIST_FIELDS
            # A co-owner list counts as ownership too ($in matches a list field holding any of the riders).
            fields = (*OWNER_FIELDS, *OWNER_LIST_FIELDS)
            owned: Dict[str, Any] = {"barn_id": link_barn, "$or": [{field: {"$in": riders}} for field in fields]}
            shared = siblings.get((link_barn, guardian))
            if shared:
                # A horse another of their riders here owns or co-owns keeps them: their access comes from that link.
                owned["$nor"] = [{field: {"$in": shared}} for field in fields]
            await db.horses.update_many({**owned, "guardian_user_ids": guardian},
                                        {"$pull": {"guardian_user_ids": guardian}})
            await db.horses.update_many({**owned, "guardian_user_id": guardian}, {"$set": {"guardian_user_id": None}})
        # The revoke marks the link as owing its notices and audit row (the lead on #2307, 8061504833): a failure
        # after it leaves the mark, and the sweep finishes them. Never the notices first: a revoke that then missed
        # would have told them access ended when it hadn't.
        entry_id = f"{AUDIT_ACTION}:{link['id']}:{uuid.uuid4().hex}"
        ended = await db[GUARDIAN_LINK_COLLECTION].update_one(
            {"id": link["id"], "status": GUARDIAN_LINK_ACTIVE},
            {"$set": {"status": GUARDIAN_LINK_REVOKED, "revoked_at": now, "revoked_reason": REASON, "updated_at": now,
                      NOTICE_OWED: True, AUDIT_ENTRY: entry_id},
             "$inc": {"version": 1}})
        if ended.modified_count != 1:
            continue     # ended meanwhile (a manager, or another run): it has gone already, so nobody is told twice
        await _tell(db, profile, {**link, AUDIT_ENTRY: entry_id}, withheld=withheld, riders=riders,
                    guardian_name=_name(guardians.get(guardian), ""), rider_name=rider_name)
        out["ended"].append(link["id"])
    return out


async def _tell(db, profile: Dict[str, Any], link: Dict[str, Any], *, withheld: set, riders: List[str],
                guardian_name: str, rider_name: str) -> None:
    """An ended link's notices and audit row, then its owed mark cleared. Safe to repeat: the notice ids are fixed
    (adulthood._notify), and the audit row was named at the revoke and is required (audit.record_required stores it
    once, and raises if it can't, so the mark stays and the sweep tries again)."""
    from core import adulthood, audit
    from core.minor_safety import GUARDIAN_LINK_COLLECTION
    guardian, link_barn = link["guardian_user_id"], link.get("barn_id")
    if guardian not in withheld:
        await adulthood._notify(db, guardian, case_id=link["id"], event_type=GUARDIAN_EVENT, barn_id=link_barn,
                                title=f"{rider_name}'s guardian access has ended",
                                summary=f"{rider_name} has taken over their own billing, so your guardian access "
                                        "has ended.")
    # With no name stored (or the account gone), a sentence of its own, never "A guardian's guardian access".
    rider_summary = (f"You've taken over your own billing, so {guardian_name}'s guardian access has ended."
                     if guardian_name else "You've taken over your own billing, so a guardian's access has ended.")
    for rider in riders:
        await adulthood._notify(db, rider, case_id=link["id"], event_type=RIDER_EVENT, barn_id=link_barn,
                                title="A guardian's access has ended", summary=rider_summary)
    await audit.record_required(action=AUDIT_ACTION, actor_email="(system)", actor_role="(system)", barn_id=link_barn,
                                resource_type="guardian_link", resource_id=link["id"], entry_id=link.get(AUDIT_ENTRY),
                                metadata={"reason": REASON, "student_profile_id": profile["id"]}, _db=db)
    await db[GUARDIAN_LINK_COLLECTION].update_one({"id": link["id"], NOTICE_OWED: True}, {"$unset": {NOTICE_OWED: ""}})


async def _finish(db, profile: Dict[str, Any], link: Dict[str, Any]) -> None:
    """A link the revoke marked as still owing its notices and audit row: read who is told, then tell them."""
    from core import adulthood
    guardian = link["guardian_user_id"]
    person = await db.users.find_one({"id": guardian}, {"_id": 0, "id": 1, "full_name": 1, "display_name": 1})
    await _tell(db, profile, link, withheld=await adulthood._withheld_for(db, profile),
                riders=await adulthood.rider_user_ids(db, profile), guardian_name=_name(person, ""),
                rider_name=_name(profile, "The rider"))


async def _sibling_riders(db, profile_id: str, barn_id: Any, guardian: str) -> List[str]:
    """The accounts of every other rider this guardian still has an active link for at this barn
    (adulthood.rider_user_ids of each). A failed read raises, before anything is written."""
    from core import adulthood
    from core.minor_safety import GUARDIAN_LINK_ACTIVE, GUARDIAN_LINK_COLLECTION
    others = await db[GUARDIAN_LINK_COLLECTION].find(
        {"guardian_user_id": guardian, "barn_id": barn_id, "status": GUARDIAN_LINK_ACTIVE,
         "student_profile_id": {"$ne": profile_id}}, {"_id": 0, "student_profile_id": 1}).to_list(100)
    ids = sorted({row["student_profile_id"] for row in others if row.get("student_profile_id")})
    if not ids:
        return []
    accounts: set = set()
    for other in await db.student_profiles.find({"id": {"$in": ids}}, {"_id": 0}).to_list(100):
        accounts.update(await adulthood.rider_user_ids(db, other))
    return sorted(accounts)


async def _profiles_of(db, user_id: str) -> List[Dict[str, Any]]:
    """The rider profiles this login is (adulthood.rider_user_ids, read the other way)."""
    user = await db.users.find_one({"id": user_id}, {"_id": 0, "student_profile_id": 1}) or {}
    ids = {user.get("student_profile_id")} if user.get("student_profile_id") else set()
    found = await db.student_profiles.find(
        {"$or": [{"linked_user_id": user_id}, {"id": {"$in": sorted(ids)}}]}, {"_id": 0}).to_list(20)
    return found


async def after_acceptance(db, *, barn_id: Optional[str], payer_user_id: Optional[str]) -> None:
    """The rider's own acceptance has been recorded at ``barn_id``: settle each rider profile this login is, there.
    A parent accepting is no login of the rider's, so nothing is asked. The acceptance stands whatever happens here:
    a read that fails ends nothing and is logged, and the sweep asks again."""
    if not enabled() or not payer_user_id:
        return
    try:
        for profile in await _profiles_of(db, payer_user_id):
            await settle(db, profile, barn_id=barn_id)
    except Exception:
        logger.exception("Billing takeover: the guardian links for %s weren't settled; the sweep asks again",
                         payer_user_id)


async def _pending_item(db, *, user_id: str, barn_id: str, responsibility_id: Optional[str],
                        agreement_id: Optional[str], version: Optional[int]) -> Optional[Dict[str, Any]]:
    """The item a notice read names, if it is this login's own pending item at this barn: a billing responsibility
    (``{"bill": row}``) or a trainer agreement's version (``{"version": v}``). Anything else, a missing one included,
    is None, so every such read answers alike."""
    from core import billing_responsibility as br, trainer_billing_authority as tba
    if responsibility_id and agreement_id is None and version is None:
        row = await db[br.COLLECTION].find_one({"id": responsibility_id, "barn_id": barn_id, "payer_user_id": user_id,
                                                "status": "pending"}, {"_id": 0})
        return {"bill": row} if row else None
    if agreement_id and responsibility_id is None and isinstance(version, int):
        agreement = await db[tba.AGREEMENTS].find_one({"id": agreement_id, "barn_id": barn_id, "status": "active"},
                                                      {"_id": 0}) or {}
        found = next((v for v in agreement.get("versions") or [] if v.get("version") == version
                      and v.get("payer_user_id") == user_id and v.get("status") == "pending"), None)
        return {"version": found} if found else None
    return None


async def notice_applies(db, *, user_id: Optional[str], barn_id: Optional[str], responsibility_id: Optional[str] = None,
                         agreement_id: Optional[str] = None, version: Optional[int] = None) -> bool:
    """Whether the acceptance screens show this login the financial-independence line before it accepts here (the words
    approved on 27 December 2026, #2367 8113098092). Only where they're true: while the switch is on, for an adult
    rider's login with an active guardian link at this barn, since accepting here settles only this barn's links
    (after_acceptance). A parent accepting is no login of the rider's, so is never shown it.

    A read that names the item being accepted (a responsibility's id, or an agreement and version; the Care and Safety
    lead on #2367, 8143254977) is answered for that item: true only for this login's own pending item (_pending_item)
    that, once accepted, is counted as the rider's own takeover, today or from its start date
    (rider_billing.counted_once_accepted). Any other item, a missing one, or a read naming only part of an item,
    answers false. A read that names nothing answers by login and barn, as before, for an app from before."""
    if not enabled() or not user_id or not barn_id:
        return False
    from core import rider_billing
    from core.minor_safety import GUARDIAN_LINK_ACTIVE, GUARDIAN_LINK_COLLECTION
    item = None
    if responsibility_id is not None or agreement_id is not None or version is not None:
        item = await _pending_item(db, user_id=user_id, barn_id=barn_id, responsibility_id=responsibility_id,
                                   agreement_id=agreement_id, version=version)
        if item is None:
            return False
    for profile in await _profiles_of(db, user_id):
        if _adult(profile) and await db[GUARDIAN_LINK_COLLECTION].find_one(
                {"student_profile_id": profile["id"], "barn_id": barn_id, "status": GUARDIAN_LINK_ACTIVE}, {"_id": 1}):
            if item is None or await rider_billing.counted_once_accepted(db, barn_id, profile, **item):
                return True
    return False


async def sweep(db, *, limit: int = SWEEP_LIMIT) -> Dict[str, int]:
    """Up to ``limit`` adult riders with an active guardian link, those asked about longest ago first (never asked
    first), so each pass moves on and every rider comes round. A read that fails is counted as unknown and not marked
    asked, so the next pass comes back to it first."""
    if not enabled():
        return {}
    from core.minor_safety import GUARDIAN_LINK_ACTIVE, GUARDIAN_LINK_COLLECTION, GUARDIAN_LINK_REVOKED
    counts = {"checked": 0, "ended": 0, "unknown": 0, "told": 0}
    # First, links a revoke left owing their notices and audit row (a failure after the revoke).
    for link in await db[GUARDIAN_LINK_COLLECTION].find(
            {"status": GUARDIAN_LINK_REVOKED, "revoked_reason": REASON, NOTICE_OWED: True},
            {"_id": 0}).to_list(max(limit, 0)):
        try:
            profile = await db.student_profiles.find_one({"id": link.get("student_profile_id")}, {"_id": 0})
            if profile:
                await _finish(db, profile, link)
                counts["told"] += 1
        except Exception:
            counts["unknown"] += 1
            logger.exception("Billing takeover sweep: link %s still owes its notices; tried again next pass",
                             link.get("id"))
    ids = sorted(i for i in await db[GUARDIAN_LINK_COLLECTION].distinct(
        "student_profile_id", {"status": GUARDIAN_LINK_ACTIVE}) if i)
    # Only adult riders take a place in a pass (an unknown age counts as a minor, as _adult says).
    adults = {row["id"] for row in await db.student_profiles.find(
        {"id": {"$in": ids}}, {"_id": 0, "id": 1, "minor_status": 1}).to_list(None) if _adult(row)}
    ids = [i for i in ids if i in adults]
    asked = {row["id"]: row.get("checked_at") or "" for row in await db[CHECKS].find(
        {"id": {"$in": ids}}, {"_id": 0, "id": 1, "checked_at": 1}).to_list(None)}
    for pid in sorted(ids, key=lambda i: (asked.get(i, ""), i))[:max(limit, 0)]:
        counts["checked"] += 1
        profile = await db.student_profiles.find_one({"id": pid}, {"_id": 0})
        try:
            if profile:
                counts["ended"] += len((await settle(db, profile))["ended"])
        except Exception:
            counts["unknown"] += 1
            logger.exception("Billing takeover sweep: profile %s not settled; asked again next pass", pid)
            continue
        await db[CHECKS].update_one({"id": pid}, {"$set": {"id": pid, "checked_at": _now()}}, upsert=True)
    return counts
