"""Barn staff's rider/profile directory and management's atomic link changes (#1751)."""
from datetime import datetime, timezone

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError, PyMongoError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from core import barn_scope, in_app_notices, quick_add_commands, student_profile_ties, student_reach
from core.account_memberships import principal_is_current
from core.care_item_instructions import guardian_stands_for_minor
from core.editor_commands import identity, version
from core.rider_access import is_live_record
from core.safeguarding import advance_admission_fence, guardian_notice_exceptions, later_rider_notice_holds
from core.student_contact_authority import Store, current_actor, fence
from core.tenancy import barn_filter, resolve_barn_id

HISTORY = "rider_student_profile_links"
RECEIPTS = "rider_student_profile_link_receipts"
LIVE_FIELDS = {"deleted_at": 1, "archived_at": 1, "status": 1}
PROFILE_FIELDS = {**LIVE_FIELDS, "_id": 0, "id": 1, "display_name": 1, "full_name": 1}
RIDER_FIELDS = {**LIVE_FIELDS, "_id": 0, "id": 1, "full_name": 1, "student_profile_id": 1}


def _record_identity(row):
    names = (row.get("display_name"), row.get("full_name"))
    name = next((value.strip() for value in names if isinstance(value, str) and value.strip()), "Name not recorded")
    return {"id": row["id"], "name": name}


async def _page(collection, user, fields, after, limit, clause):
    # The fence is in the query, so a page and its cursor never count a fenced student's row.
    query = student_reach.fenced(barn_filter(user, {"id": {"$type": "string", "$gt": after or ""}}), clause)
    rows = []
    async for row in collection.find(query, fields).sort("id", 1).batch_size(limit + 1):
        if is_live_record(row):
            rows.append(row)
            if len(rows) > limit:
                return rows[:limit], rows[limit - 1]["id"]
    return rows, None


async def students(db, user, after, limit):
    barn_scope.require_barn_management(user)
    withheld = await student_reach.withheld_from(db, user_id=user.get("id"), unread=student_reach.RIDER_UNREAD)
    rows, cursor = await _page(db.student_profiles, user, PROFILE_FIELDS, after, limit,
                               student_reach.profiles_clause(withheld))
    return {"items": [_record_identity(row) for row in rows], "next_after": cursor}


def _change(row):
    return {"by": row.get("maker_name"), "at": row["at"], "action": row["action"]}


async def link_provenance(db, barn_id, rider):
    row = await db[HISTORY].find_one({"_id": version([barn_id, rider["id"]]), "profile_id": rider["student_profile_id"]})
    return _change(row) if row else None


async def directory(db, user, after, limit, rider_id=None):
    barn_scope.require_barn_lead(user)
    withheld = await student_reach.withheld_from(db, user_id=user.get("id"), unread=student_reach.RIDER_UNREAD)
    # The visible link and its edit version must describe the same instant.
    async with await db.client.start_session(snapshot=True) as session:
        return await _directory(Store(db, session), user, after, limit, rider_id, withheld)


async def _directory(db, user, after, limit, rider_id, withheld):
    if rider_id:
        rider = await db.riders.find_one(barn_filter(user, {"id": rider_id}), RIDER_FIELDS)
        if not rider or not is_live_record(rider) or withheld.holds_rider(rider):
            raise HTTPException(404, "Rider record not found.")
        rows, cursor = [rider], None
    else:
        rows, cursor = await _page(db.riders, user, RIDER_FIELDS, after, limit, student_reach.riders_clause(withheld))
    profiles = {p["id"]: _record_identity(p) async for p in db.student_profiles.find(
        barn_filter(user, {"id": {"$in": [r["student_profile_id"] for r in rows if r.get("student_profile_id")]}}),
        PROFILE_FIELDS) if is_live_record(p)}
    history = {h["rider_id"]: h async for h in db[HISTORY].find(barn_filter(user, {
        "_id": {"$in": [version([resolve_barn_id(user), r["id"]]) for r in rows]}}))}
    items = []
    for rider in rows:
        target = rider.get("student_profile_id")
        h = history.get(rider["id"])
        items.append({**_record_identity(rider),
                      "profile": (profiles.get(target) or {"id": None, "name": "Profile unavailable"}) if target else None,
                      "version": h["version"] if h else 0, "last_change": _change(h) if h and h["profile_id"] == target else None})
    return {"items": items, "next_after": cursor}


async def _audience(store, barn_id, profile_id):
    if not profile_id:
        return set(), set()
    # Guardian records name a profile by its global id. An ambiguous or foreign
    # historical tie must never authorize sending to a different household.
    rows = await store.student_profiles.find({"id": profile_id}).to_list(2)
    if len(rows) != 1 or rows[0].get("barn_id") != barn_id:
        return set(), await guardian_notice_exceptions(store, profile_id)
    profile = rows[0]
    await fence(store, "student_profiles", profile)
    withheld = await guardian_notice_exceptions(store, profile_id)
    if not is_live_record(profile):
        return set(), withheld
    eligible = set()
    links = store.guardian_links.find({"student_profile_id": profile_id, "status": "active"}, {"guardian_user_id": 1})
    candidates = {link["guardian_user_id"] async for link in links if link.get("guardian_user_id")}
    for uid in sorted(candidates - withheld):
        if await guardian_stands_for_minor(store, uid, {"student_profile_id": profile_id}):
            person = await store.users.find_one({"id": uid})
            if principal_is_current(person):
                await fence(store, "users", person)
                eligible.add(uid)
    withheld |= await later_rider_notice_holds(store, barn_id, profile_id, eligible)
    return eligible, withheld


async def _notices(store, barn, rider, before, after, revision, stamp):
    # A newly opened hold and these notices must serialize even when the
    # profile had no protected report when our transaction began.
    for pid in sorted({before, after} - {None}):
        if await store.student_profiles.find_one({"id": pid, "barn_id": barn["id"]}, {"_id": 1}):
            await advance_admission_fence(store.db, barn["id"], pid, session=store.session)
    old, old_held = await _audience(store, barn["id"], before)
    new, new_held = await _audience(store, barn["id"], after)
    name = (rider.get("full_name") or "").strip() or "Unnamed rider"
    barn_name = (barn.get("name") or "").strip() or "The barn"
    for uid in sorted((old | new) - old_held - new_held):
        if uid in old and uid in new:
            words = f"{barn_name} changed the student profile link for the rider record {name}."
        elif uid in new:
            words = f"{barn_name} linked the rider record {name} to your child’s profile."
        else:
            words = f"{barn_name} removed the link between the rider record {name} and your child’s profile."
        event = version([barn["id"], rider["id"], revision])
        notice_id = "rider-link-" + version([event, uid])
        notice = {"id": notice_id, "user_id": uid, "event_id": event, "event_type": "rider.student_profile_link",
                  "category": "account", "title": f"Rider record at {barn_name}", "summary": words,
                  "barn_id": barn["id"], "subject_horse_ids": [], "occurred_at": stamp, "created_at": stamp, "read_at": None}
        await in_app_notices.update_one(store, {"_id": notice_id}, {"$setOnInsert": notice},
                                        upsert=True, already_routed=True)


class NoRiderInsert(HTTPException):
    """The current transaction attempt stopped before its rider insert; earlier attempts aborted."""


async def write(db, user, rider_id, target, *, expected=0, request_id=None, new_rider=None):
    """Create with its checked tie, or edit an existing rider. A receipt and all notices commit with the effect."""
    barn_scope.require_barn_management(user)
    barn_id = resolve_barn_id(user)
    withheld = await student_reach.withheld_from(db, user_id=user.get("id"), unread=student_reach.RIDER_UNREAD)
    history_id = version([barn_id, rider_id])
    target = (target or "").strip() or None
    key = identity(user, "rider_profile_link", "change", request_id) if request_id else None
    fingerprint = version([rider_id, target, expected])
    stamp = datetime.now(timezone.utc).isoformat()

    insert_started = False

    async def execute(session):
        nonlocal insert_started
        if new_rider is not None:
            # Motor re-enters this callback only after the prior transaction aborted.
            # An unknown commit retries the commit itself and keeps these witnesses.
            insert_started = False
            request = quick_add_commands.CURRENT_REQUEST.get()
            if request is not None:
                request.scope.pop("quick_add_insert_started", None)
        store = Store(db, session)
        authority = await current_actor(store, user, barn_id, "facility")
        if key:
            receipt = await store[RECEIPTS].find_one({"_id": key["_id"]})
            if receipt:
                if receipt["fingerprint"] != fingerprint:
                    raise HTTPException(409, "This request was already used for a different change.")
                return receipt["result"]
        for collection, row in authority:
            await fence(store, collection, row)
        actor = next(row for collection, row in authority if collection == "users")
        barn = next(row for collection, row in authority if collection == "barns")
        rider = new_rider if new_rider is not None else await store.riders.find_one(barn_filter(user, {"id": rider_id}))
        if not rider or not is_live_record(rider) or (new_rider is None and withheld.holds_rider(rider)):
            raise HTTPException(404, "Rider record not found.")
        history = await store[HISTORY].find_one({"_id": history_id})
        revision = history["version"] if history else 0
        if revision != expected:
            raise HTTPException(409, "The link changed. Review the current rider record.")
        await student_profile_ties.check(store, user, target, record="rider record")
        if target and len(await store.student_profiles.find({"id": target}, {"_id": 1}).to_list(2)) != 1:
            raise HTTPException(422, student_profile_ties.NO_SUCH_PROFILE)
        before = None if new_rider is not None else rider.get("student_profile_id")
        if before != target:
            revision += 1
            if new_rider is None:
                await store.riders.update_one({"_id": rider["_id"]}, {"$set": {"student_profile_id": target}})
            action = ("change" if before else "set") if target else "remove"
            await store[HISTORY].update_one({"_id": history_id}, {"$set": {
                "barn_id": barn_id, "rider_id": rider_id, "profile_id": target, "version": revision, "at": stamp,
                "action": action, "maker_id": actor["id"], "maker_name": actor.get("full_name") or actor.get("name")}}, upsert=True)
            await _notices(store, barn, rider, before, target, revision, stamp)
        if new_rider is not None:
            # Quick Add recovers from this insert. Its existence must prove the
            # link history and guardian notices were committed in the same transaction.
            insert_started = True
            await quick_add_commands.insert_record(db, "riders", rider, session=session)
        result = {"id": rider_id, "version": revision}
        if key:
            await store[RECEIPTS].insert_one({**key, "fingerprint": fingerprint, "result": result})
        return result

    try:
        async with await db.client.start_session() as session:
            return await session.with_transaction(execute, read_concern=ReadConcern("snapshot"),
                                                  write_concern=WriteConcern("majority"), max_commit_time_ms=10000)
    except DuplicateKeyError:
        raise HTTPException(409, "A change is already in progress. Check the current rider record.") from None
    except PyMongoError:
        if new_rider is not None:
            if not insert_started:
                raise NoRiderInsert(503, "The rider was not created. Retry the original action.") from None
            raise HTTPException(503, "Creation could not be confirmed. Check the rider records before creating another.") from None
        raise HTTPException(503, "The change could not be confirmed. Retry the same action.") from None
