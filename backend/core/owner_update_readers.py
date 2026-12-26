"""Who reads an owner update in the app when a horse's owner is a minor (founder C47, design row 13; lead
rulings 3 Nov 2026). The guardian and sender rules below are behind ``COMMS_FEATURES=minor_sender_policy``: with it
off, they change no read. A guardian's contact restriction (G-113, last below) is read whether it is on or off.

- **Guardians read.** A guardian whose own link to a minor owner (or lessee) stands, with the COMMUNICATION
  scope, reads that horse's published owner-facing care updates and the training updates published to the minor.
  These are the rows messaging uses: core.minor_communication.resolve_minor_recipients, then
  care_item_instructions.guardian_stands_for_minor. A guardian of an adult owner whose link was kept past 18 reads
  as before (guardian access doesn't end at 18: the owner, 21 Dec 2026; the lead on #1672, 7907057020), found by
  core.minor_communication.resolve_adult_wards. Their view names the child, first name only ("For Tia: ...").
  A guardian never reads more than the child could: care updates only for a minor whose own role is horse_owner
  (the care owner view's rule), training updates only for a minor who owns the horse.
- **A minor does not read an ineligible author.** A minor reader (13 to 17, under 13 or unknown age, as the
  recipient rules class them) does not read an update whose author may not message minors
  (core.minor_sender_policy.eligible_to_message_minors).
  - The answer is stamped on the update at publish (``author_may_reach_minors``: the owner-update publish and
    approve routes, a care-plan change told to owners, a training update). Owners and guardians never see it.
  - An older update with no stamp is decided at read time from the author's current standing, once per author
    per request. A missing stamp is never taken as eligible.
  - Each read that hides any leaves one ids-free audit row with the count, so the switch-on read can size it.
- **A minor does not read an author a guardian's contact restriction keeps from them** (G-113,
  core.minor_contact_restrictions), with C47 on or off: one naming the author, or one on the update's barn as a whole.
  It is read when the update is read, never stamped. An update with no author (or one the launch migration
  recorded without its author) is held from a minor while a restriction naming any adult, or one on the update's
  barn, protects them, since it can't be shown not to be the restricted adult's. Nobody is told in the minor's place
  unless C47 hides the update from them too. A read that hides any this way leaves its own ids-free audit row
  (``owner_update_restricted``), so the sender rule's count above stays its own.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Tuple

STAMP = "author_may_reach_minors"


def in_effect() -> bool:
    from core.minor_sender_policy import in_effect as on  # call time: harnesses stub core modules
    return on()


async def _eligible(db, barn_id: Optional[str], author_id: Any) -> bool:
    if not author_id:
        return False
    from core import minor_sender_policy
    return await minor_sender_policy.eligible_to_message_minors(db, barn_id, {"id": str(author_id)})


async def stamp(db, barn_id: Optional[str], author_id: Any) -> Dict[str, bool]:
    """The publish-time stamp, whether or not C47 is on (it must hold once it is). A failed read leaves the update
    unstamped, to be decided when it is read; publishing is never refused for it."""
    try:
        return {STAMP: await _eligible(db, barn_id, author_id)}
    except Exception:  # noqa: BLE001
        return {}


async def minor_row(db, user: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The reader as the recipient rules resolve a minor (core.minor_communication.resolve_minor_recipients), or None
    when they are not one."""
    from core.minor_communication import resolve_minor_recipients
    uid = str(user.get("id") or "")
    if not uid:
        return None
    rows = await resolve_minor_recipients(db, barn_id=str(user.get("barn_id") or "primary"), user_ids=[uid])
    return rows[0] if rows else None


async def is_minor_reader(db, user: Dict[str, Any]) -> bool:
    return await minor_row(db, user) is not None


async def author_restricted(db, minor: Dict[str, Any], doc: Dict[str, Any], author_field: str,
                            cache: Dict[Any, Any]) -> bool:
    """G-113: a guardian's contact restriction (core.minor_contact_restrictions) stands between this update's author
    and this minor: one naming the author, or one on the update's barn as a whole. Read when the update is read, never
    stamped, since a restriction can come after the publish, and whether or not the minor sender policy is on. The
    update is the author's word in its own barn, so a barn-wide restriction is read for that barn.

    Whether any restriction protects the minor is read once per ``cache``, and with none no author is looked up;
    find_violations reads the minor's restrictions again for each author it judges. An update with no author, or one
    the launch migration recorded without its author (core/launch_migrations.ACTOR), is withheld while a restriction
    naming any adult, or one on its barn, stands. A failed read withholds."""
    student = str(minor.get("student_profile_id") or "")
    if not student:
        return False
    author = str(doc.get(author_field) or "")
    key = ("restricted", doc.get("barn_id"), author, str(minor.get("user_id") or ""))
    if key not in cache:
        try:
            from core import minor_contact_restrictions as mcr
            from core.launch_migrations import ACTOR as MIGRATED_WITHOUT_AUTHOR
            rules_key = ("restrictions", student)
            if rules_key not in cache:
                cache[rules_key] = await mcr.active_for_students(db, [student])
            rules = cache[rules_key]
            barn = doc.get("barn_id") or "primary"
            if not rules:
                cache[key] = False
            elif not author or author == MIGRATED_WITHOUT_AUTHOR:
                cache[key] = any(rule.get("scope") == mcr.SCOPE_ADULT or (
                    rule.get("scope") == mcr.SCOPE_ORGANIZATION and (rule.get("barn_id") or "primary") == barn)
                    for rule in rules)
            else:
                account = await db.users.find_one({"id": author}, {"_id": 0, "id": 1, "minor_status": 1}) or {"id": author}
                actor = {**account, "id": author, "barn_id": barn}
                cache[key] = bool(await mcr.find_violations(db, actor_user=actor, resolved=[minor]))
        except Exception:  # noqa: BLE001 - an unknown restriction withholds this update
            cache[key] = True
    return cache[key]


POLICY = "policy"           # C47: the author may not message minors
RESTRICTED = "restricted"   # G-113: a guardian's contact restriction keeps the author from this minor


async def minor_hides(db, minor: Optional[Dict[str, Any]], doc: Dict[str, Any], author_field: str,
                      cache: Dict[Any, Any]) -> Optional[str]:
    """Why this reader does not read this update (POLICY or RESTRICTED), or None when they do. Anyone but a minor
    (``minor`` None) does. A minor does unless, with the minor sender policy on, its author may not message minors, or
    a contact restriction stands between its author and them (G-113, whether the policy is on or off)."""
    if minor is None:
        return None
    if in_effect() and not await minor_may_read_update(db, doc, author_field, cache):
        return POLICY
    if await author_restricted(db, minor, doc, author_field, cache):
        return RESTRICTED
    return None


async def minor_reads(db, minor: Optional[Dict[str, Any]], doc: Dict[str, Any], author_field: str,
                      cache: Dict[Any, Any]) -> bool:
    return await minor_hides(db, minor, doc, author_field, cache) is None


async def visible_to_minor(db, docs: Iterable[Dict[str, Any]], *, author_field: str, kind: str,
                           barn_id: Optional[str], minor: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The updates this minor reader (``minor``, from minor_row) may read, by minor_hides: with the policy on, their
    author may message minors (stamped, else decided now and cached per author for this call; a failed read hides the
    update), and no contact restriction stands between the author and them. Hidden ones are counted by why, never named.

    The audit counts reads, not updates or summaries: the same hidden update counts again on each read, and the
    AI weekly summary (kind ``ai_week``) rebuilds its sources on context, prepare and every re-read, so its totals
    run above the number of distinct summaries."""
    cache: Dict[Any, Any] = {}
    kept = []
    hidden = restricted = 0
    for doc in docs:
        why = await minor_hides(db, minor, doc, author_field, cache)
        if why is None:
            kept.append(doc)
        elif why == RESTRICTED:
            restricted += 1
        else:
            hidden += 1
    await record_hidden_updates(db, barn_id, kind, hidden, len(kept), restricted)
    return kept


async def minor_may_read_update(db, doc, author_field, cache):
    ok = doc.get(STAMP)
    if ok is None:
        key = (doc.get("barn_id"), doc.get(author_field))
        if key not in cache:
            try:
                cache[key] = await _eligible(db, key[0], key[1])
            except Exception:  # noqa: BLE001 - an unknown sender decision withholds this update
                cache[key] = False
        ok = cache[key]
    return ok is True


async def record_hidden_updates(db, barn_id, kind, hidden, shown, restricted=0):
    """One ids-free audit row for the updates C47's sender rule hid on this read (``hidden``), and another for those a
    contact restriction hid (``restricted``, G-113), so each count stays its own."""
    from core import audit
    if hidden:
        await audit.record(action="minor_communication.owner_update_hidden", user=None, request=None, barn_id=barn_id,
                           resource_type="owner_update", resource_id=None,
                           metadata={"kind": kind, "hidden": hidden, "shown": shown}, _db=db)
    if restricted:
        await audit.record(action="minor_communication.owner_update_restricted", user=None, request=None,
                           barn_id=barn_id, resource_type="owner_update", resource_id=None,
                           metadata={"kind": kind, "restricted": restricted, "shown": shown}, _db=db)


async def email_audience(db, doc: Dict[str, Any], audience: List[str], *, author_field: str, care: bool) -> List[str]:
    """The same rule for who is told about an update by email, digest or bell (core/owner_update_email; lead, 3 Nov).
    A minor reader to whom this update is hidden is not told, and their guardians are told in their place exactly
    where the app shows it to them (``guardian_horses``: a standing COMMUNICATION link, the guardian's own barn, and
    for care a ward whose role is horse_owner). A minor it is not hidden from stays: the delivery rules already copy
    their guardians (or reach them instead), so nobody is told twice. With C47 off, none of that applies.

    G-113, with C47 on or off: a minor whom a contact restriction keeps from the update's author (author_restricted)
    is not told either. Where C47 does not hide the update from them, nobody is told in their place; where it does,
    their guardians are told as above."""
    if not audience:
        return audience
    from core.minor_communication import resolve_minor_recipients
    resolved = await resolve_minor_recipients(db, barn_id=str(doc.get("barn_id") or "primary"), user_ids=audience)
    if not resolved:
        return audience
    cache: Dict[Any, Any] = {}
    restricted = {item["user_id"] for item in resolved if await author_restricted(db, item, doc, author_field, cache)}
    ok = doc.get(STAMP) if in_effect() else True
    if ok is None:
        try:
            ok = await _eligible(db, doc.get("barn_id"), doc.get(author_field))
        except Exception:  # noqa: BLE001 - fail closed: the update is hidden from the minor
            ok = False
    if ok is True:
        return [uid for uid in audience if uid not in restricted]
    hidden = {item["user_id"] for item in resolved}
    candidates = sorted({str(g) for item in resolved for g in item.get("guardian_user_ids") or []} - hidden)
    guardians = set()
    for gid in candidates:
        guardian = await db.users.find_one({"id": gid}, {"_id": 0})
        wards = (await guardian_horses(db, guardian, care=care, horse_ids=[doc.get("horse_id")])).get(
            doc.get("horse_id"), []) if guardian else []
        if any(uid in hidden for uid, _name in wards):   # the app shows it to them for one of the hidden minors
            guardians.add(gid)
    return sorted((set(audience) - hidden) | guardians)


async def _first_name(db, user_id: str) -> str:
    row = await db.users.find_one({"id": user_id}, {"_id": 0, "full_name": 1, "name": 1})
    name = str((row or {}).get("full_name") or (row or {}).get("name") or "").strip()
    return name.split()[0] if name else "your rider"



def _recorded_adult(account: Dict[str, Any]) -> bool:
    from core import minor_safety
    if minor_safety.normalize_minor_status(account.get("minor_status")) == minor_safety.MINOR_STATUS_ADULT:
        return True
    return bool(account.get("birthdate")) and minor_safety.minor_status_from_birthdate(
        account["birthdate"]) == minor_safety.MINOR_STATUS_ADULT

async def guardian_minors(db, reader: Dict[str, Any]) -> Dict[str, str]:
    """The minors this reader stands for with the COMMUNICATION scope, and the adults whose link was kept past 18: user
    id -> first name. A ward is found through the linked profile, an account naming it, or a rider row carrying it (the
    places the recipient rules read a minor from); the rules then decide."""
    from core import minor_safety
    from core.care_item_instructions import guardian_stands_for_minor
    from core.minor_communication import (_RIDER_USER_FIELDS, _STUDENT_USER_FIELDS, resolve_adult_wards,
                                          resolve_minor_recipients)
    rid = str(reader.get("id") or "")
    if not rid:
        return {}
    # Every link, rider row and profile is read (#1888 item 4: a ward past any count is still theirs).
    links = await db[minor_safety.GUARDIAN_LINK_COLLECTION].find(
        {"guardian_user_id": rid}, {"_id": 0, "student_profile_id": 1}).to_list(None)
    sids = sorted({str(link["student_profile_id"]) for link in links if link.get("student_profile_id")})
    if not sids:
        return {}
    candidates = set()
    for profile in await db[minor_safety.STUDENT_PROFILE_COLLECTION].find({"id": {"$in": sids}}, {"_id": 0}).to_list(len(sids)):
        candidates.update(str(profile[f]) for f in _STUDENT_USER_FIELDS if profile.get(f))
    for row in await db.users.find({"student_profile_id": {"$in": sids}}, {"_id": 0, "id": 1}).to_list(len(sids) * 2):
        candidates.add(str(row["id"]))
    rider_only = set()
    riders = getattr(db, "riders", None)
    if riders is not None:   # C47 row 13 follow-up: a minor linked to the profile only through a rider row
        for row in await riders.find({"student_profile_id": {"$in": sids}},
                                     {"_id": 0, **{f: 1 for f in _RIDER_USER_FIELDS}}).to_list(None):
            rider_only.update(str(row[f]) for f in _RIDER_USER_FIELDS if row.get(f))
        rider_only -= candidates
    candidates = (candidates | rider_only) - {rid}
    if candidates:           # accounts only: a rider row's own id is not one
        accounts = {str(u["id"]): u for u in await db.users.find(
            {"id": {"$in": sorted(candidates)}}, {"_id": 0, "id": 1, "student_profile_id": 1, "minor_status": 1,
                                                  "birthdate": 1}).to_list(len(candidates))}
        # Lead, 3 Nov: a rider row alone never makes someone a ward who has a student profile of their own or is
        # recorded as an adult (a mis-keyed imported or legacy row fails toward privacy).
        own = set()
        if rider_only:
            for profile in await db[minor_safety.STUDENT_PROFILE_COLLECTION].find(
                    {"$or": [{f: {"$in": sorted(rider_only)}} for f in _STUDENT_USER_FIELDS]}, {"_id": 0}).to_list(None):
                own.update(str(profile[f]) for f in _STUDENT_USER_FIELDS if profile.get(f))
        candidates = {uid for uid, account in accounts.items()
                      if uid not in rider_only or not (account.get("student_profile_id") or uid in own or _recorded_adult(account))}
    out: Dict[str, str] = {}
    barn = str(reader.get("barn_id") or "primary")
    wards = await resolve_minor_recipients(db, barn_id=barn, user_ids=sorted(candidates))
    wards += await resolve_adult_wards(db, barn_id=barn, user_ids=sorted(candidates - {w.get("user_id") for w in wards}))
    for item in wards:
        if rid in (item.get("guardian_user_ids") or []) and await guardian_stands_for_minor(
                db, rid, item, scope=minor_safety.AUTHORITY_SCOPE_COMMUNICATION):
            out[item["user_id"]] = await _first_name(db, item["user_id"])
    return out


async def guardian_horses(db, reader: Dict[str, Any], *, care: bool = True,
                          horse_ids: Optional[List[str]] = None) -> Dict[str, List[Tuple[str, str]]]:
    """Horses in the reader's barn whose owner (or, for care, lessee) is a minor they stand for: horse id ->
    [(minor id, first name)], every such minor. A guardian never reads more than the child could: for care updates,
    whose owner view is a horse_owner's, only a minor whose own role is horse_owner counts; training updates go to
    owners only (core.training_programs.owner_ids_of), so leases do not count there. Empty with C47 off.

    Every owner record and horse that matches is read (#1888 item 4: one past any count still counts), before any
    caller's limit. ``horse_ids``: only those horses (a read of one update, by its exact subject)."""
    if not in_effect():
        return {}
    minors = await guardian_minors(db, reader)
    if not minors:
        return {}
    from core import leasee_grants as fd08
    from core.tenancy import barn_filter
    ids: List[str] = []
    leased: Dict[str, List[str]] = {}
    for uid in sorted(minors):
        minor_user = await db.users.find_one({"id": uid}, {"_id": 0})
        if not minor_user or (care and str(minor_user.get("role") or "").strip().lower() != "horse_owner"):
            continue
        ids.append(uid)
        leased[uid] = await fd08.leased_horse_ids(db, minor_user) if care else []
    if not ids:
        return {}
    clauses: List[Dict[str, Any]] = [{f: {"$in": ids}} for f in fd08.OWNER_FIELDS + fd08.OWNER_LIST_FIELDS]
    # #1888 (owner-record recipients): for care, a ward who owns the horse through an owner record of the reader's barn
    # linked to them now, as the publication reads the horse's owners (fd08.people_named_here). Training updates read
    # their owners their own way (core.training_programs.owner_ids_of).
    behind: Dict[str, List[str]] = {}
    if care:
        from core.tenancy import resolve_barn_id
        for record in await db.owners.find(
                {"barn_id": resolve_barn_id(reader), "$or": [{f: {"$in": ids}} for f in fd08.RECORD_PEOPLE_FIELDS]},
                {"_id": 0, "id": 1, **{f: 1 for f in fd08.RECORD_PEOPLE_FIELDS}}).to_list(None):
            linked = {v for f in fd08.RECORD_PEOPLE_FIELDS for value in [record.get(f)]
                      for v in (value if isinstance(value, list) else [value]) if v in ids}
            if isinstance(record.get("id"), str) and record["id"] and linked:
                behind[record["id"]] = sorted(linked)
        if behind:
            clauses += [{f: {"$in": sorted(behind)}} for f in fd08.OWNER_FIELDS + fd08.OWNER_LIST_FIELDS]
    every_leased = sorted({h for hs in leased.values() for h in hs})
    if every_leased:
        clauses.append(fd08.lessee_ids_clause(every_leased))
    only = {"id": {"$in": list(horse_ids)}} if horse_ids is not None else {}
    horses = await db.horses.find(barn_filter(reader, {**only, "$or": clauses}), {"_id": 0}).to_list(None)
    out: Dict[str, List[Tuple[str, str]]] = {}
    for horse in horses:
        # Every owner field read as ownership_period reads it: a list, or one id alone; anything else names nobody.
        values = [horse.get(f) for f in fd08.OWNER_FIELDS + fd08.OWNER_LIST_FIELDS]
        owners = {v for value in values
                  for v in (value if isinstance(value, list) else [value]) if isinstance(v, str) and v}
        through = {uid for owner in owners for uid in behind.get(owner, ())}
        wards = [(uid, minors[uid]) for uid in ids if uid in owners or uid in through or horse["id"] in leased[uid]]
        if wards:
            out[horse["id"]] = wards
    return out


# FF-11-R005: the fields of a care update (``owner_updates``) an owner or guardian reads. A list of what is kept,
# so a staff field added later stays with staff. Never theirs: the reviewer's note and who reviewed it, who wrote
# and published it, the sensitive flag, request receipts, where it came from (``source``), the migration fields,
# and the stamp (whether an author may message minors).
OWNER_FIELDS = ("id", "horse_id", "kind", "body", "visibility", "status", "published_at", "created_at")


def owner_view(doc: Dict[str, Any]) -> Dict[str, Any]:
    """A care update as an owner or guardian reads it: OWNER_FIELDS only. Applied after every rule that decides
    whether they read it (those rules read the author and the dates)."""
    return {k: doc[k] for k in OWNER_FIELDS if k in doc}


def for_child(doc: Dict[str, Any], wards: List[Tuple[str, str]], field: str) -> Dict[str, Any]:
    """A guardian's view of an update already in its owner shape (a care update through owner_view, a training
    update through core.training_program_updates.update_view): the child (or children) named, first name only."""
    names = [name for _uid, name in wards]
    label = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    return {**{k: v for k, v in doc.items() if k != STAMP}, "for_child": label, field: f"For {label}: {doc.get(field) or ''}"}
