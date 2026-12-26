"""Owner updates from program work, truthful delivery, and goal links (FF-13-R006/R007/R009).

Behind ``TRAINING_FEATURES=programs``. Built on completed program work (core/training_program_work.py).

* **Purposeful publishing (R006).** An owner update starts from a completion's
  accepted brief update. Staff preview the exact text and the audience (the
  horse's current owners, read now), then publish that preview by its
  version. The completion's internal notes are never part of an update.
  A brief update made stale by a correction must be decided again first.
  A correction after publishing flags the owner's copy as changed since it
  was shared; once the trainer decides the update again it is published as a
  new revision that supersedes the old one, which stays in the history.
* **Truthful delivery (R007).** Publishing makes the update readable to the
  owners it was published to, while they remain current owners: a new owner
  does not inherit updates written for the previous one. ``published`` is
  never shown as ``delivered``. No notice is sent, and the record says so,
  unless routine owner-update email is on (COMMS_FEATURES owner_update_email;
  QR-029, 2 Oct, lead ruling 31 Oct): then each owner is told by email as they
  chose (each update, a daily digest, or none), naming the horse, never the
  text, and the record says ``per_reader_choice``. Whether an update is emailed
  is fixed when it is published and kept on its record, and the preview shows
  it, so a switch change between preview and publish asks for a new preview.
  The program's written-update cadence is shown beside it as the trainer's
  commitment, not as a delivery promise.
* **Linked goals (R009).** A completion may link to training-plan goals for
  the same horse that the session's trainer may use (their own plans, or any
  plan for management). Links keep who linked them and when, and every change
  is kept in a history. A rider's practice self-reports (FF-16) live apart and
  are never linked in. A completion may also link to current practice items
  (FF-16 checklists) on lists that the session's trainer keeps, so everyone
  who reads the work record may already read them; those links are for
  staff only. An owner update shows, beside its text, the linked goals of
  current plans for the horse (goals the owner's training page already
  shows), fixed when it is previewed and published.
"""
from __future__ import annotations

from typing import Any, Dict, List

from fastapi import HTTPException

UPDATES = "training_owner_updates"
HISTORY_LIMIT = 200
HISTORY_ORDER = [("date", -1), ("revision", -1), ("id", 1)]


NOTICE_NONE, NOTICE_PER_CHOICE = "not_sent", "per_reader_choice"


def _te():
    from core import training_events as te
    return te


def _notice_mode() -> str:
    """How owners are told of a published update: by email as each chose while Communications'
    routine owner-update email is on (QR-029, 2 Oct; lead ruling 31 Oct), otherwise not at all.

    Both must hold: the switch, and Communications' own TRAINING_UPDATES_AVAILABLE, which it sets when
    it sends training updates. Until then the record never says owners are told (review, 31 Oct)."""
    from core import owner_update_email
    sends = bool(getattr(owner_update_email, "TRAINING_UPDATES_AVAILABLE", False))
    return NOTICE_PER_CHOICE if sends and owner_update_email.enabled() else NOTICE_NONE


def _work():
    from core import training_program_work as work
    return work


def _tp():
    from core import training_programs as tp
    return tp


async def _completed(db, user, work_id: str) -> Dict[str, Any]:
    tp, work = _tp(), _work()
    row = await work._work(db, user, work_id)
    tp._require_program_actor(user, {"trainer_user_id": row["trainer_user_id"]})
    if row["state"] != work.COMPLETED:
        raise _te()._changed("not_completed", "An owner update follows a completed session.")
    return row


async def _audience(db, user, row) -> List[Dict[str, Any]]:
    """The horse's current owners, read on every call: a removed owner is no longer in it."""
    tp = _tp()
    horse = await tp._horse(db, user, row["horse_id"])
    ids = tp.owner_ids_of(horse)
    users = await db.users.find({"id": {"$in": ids}}, {"_id": 0, "id": 1, "full_name": 1, "name": 1}).to_list(len(ids) or 1)
    return sorted(({"user_id": u["id"], "name": u.get("full_name") or u.get("name")} for u in users), key=lambda u: u["user_id"])


async def _family_principal(db, account, barn_id):
    """Project an account into the same active barn and facility GET as the authenticated reader."""
    from core.account_memberships import principal_is_current
    from core.active_barn import apply_active_barn, strict_membership_reads
    from core.auth import pending_account_blocked
    from core.config import user_verification_ok
    from core.guardian_managed_login import guardian_managed
    from core.student_contact_authority import Store
    from core.tenancy import make_require_active_facility, resolve_barn_id

    if (not principal_is_current(account) or pending_account_blocked(account, None)
            or not user_verification_ok(account)
            or await guardian_managed(db, account, in_transaction=isinstance(db, Store))):
        return None
    reader = {**account, "barn_id": resolve_barn_id(account)}
    try:
        with strict_membership_reads():
            await apply_active_barn(db, reader, barn_id)
        await make_require_active_facility(db, lambda: None)(user=reader, request=None)
    except HTTPException as exc:
        if exc.status_code in (402, 403, 409):
            return None
        raise
    return reader


async def _family_audience(db, row, owners, sender_ok):
    """Return the public counts and the private relationships bound into the preview version."""
    from core import owner_update_readers as readers
    from core.minor_communication import resolve_minor_recipients

    barn = row["barn_id"]
    owner_ids = {owner["user_id"] for owner in owners}
    minors = []
    if sender_ok is not None:
        minors = await resolve_minor_recipients(db, barn_id=barn, user_ids=sorted(owner_ids))
    guardians = {minor["user_id"]: [] for minor in minors}
    candidates = {uid for minor in minors for uid in minor["guardian_user_ids"]}
    ids = sorted(owner_ids | candidates)
    accounts = await db.users.find({"id": {"$in": ids}}, {"_id": 0, "password_hash": 0}).sort("id", 1).to_list(len(ids))
    direct = set()
    all_readers = set()
    for account in accounts:
        reader = await _family_principal(db, account, barn)
        if not reader:
            continue
        uid = reader["id"]
        if sender_ok is False and (uid in guardians or
                                   (uid in candidates and await readers.is_minor_reader(db, reader))):
            continue
        if uid in owner_ids:
            direct.add(uid)
            all_readers.add(uid)
        if uid in candidates:
            # Use the family GET's standing check, including its legacy profile/link resolution.
            wards = (await readers.guardian_horses(db, reader, care=False, horse_ids=[row["horse_id"]])).get(
                row["horse_id"], [])
            for ward, _ in wards:
                if ward in guardians:
                    guardians[ward].append(uid)
                    all_readers.add(uid)
    display = {"owners": [owner for owner in owners if owner["user_id"] in direct],
               "wards": [{**owner, "guardian_count": len(guardians[owner["user_id"]])}
                         for owner in owners if owner["user_id"] in guardians],
               "reader_count": len(all_readers)}
    return display, guardians


def _choice_cursor(context, slot, work_id):
    digest = _te()._digest([context, slot, work_id])
    return f"{digest}.{slot}.{work_id}"


async def update_options(db, user, horse_id: str, day: str | None, cursor: str | None = None) -> Dict[str, Any]:
    """Completed, privately accepted decisions for the publisher's selected horse and day."""
    from core.tenancy import barn_filter
    tp, work = _tp(), _work()
    tp._require_program_actor(user)
    horse = await tp._horse(db, user, horse_id)
    day = await work._barn_today(db, horse["barn_id"]) if day is None else work._day(day, "date")
    scope = barn_filter(user, {"horse_id": horse["id"], "date": day, "state": work.COMPLETED,
                               "completion.brief_update.state": "accepted",
                               "completion.brief_update.stale": {"$in": [False, None]},
                               "completion.brief_update.published": {"$in": [False, None]}})
    if not tp._manages(user):
        scope["trainer_user_id"] = user["id"]
    context = [horse["barn_id"], horse["id"], day, user["id"], user["role"]]
    if cursor is not None:
        # This is a position within the freshly authorized result.
        parts = cursor.split(".", 2)
        if len(parts) != 3 or parts[1] not in {str(slot) for slot in work.SLOTS} or not parts[2]:
            raise HTTPException(422, "Invalid update options cursor.")
        slot, work_id = int(parts[1]), parts[2]
        if cursor != _choice_cursor(context, slot, work_id):
            raise HTTPException(422, "Invalid update options cursor.")
        scope["$or"] = [{"slot": {"$gt": slot}}, {"slot": slot, "id": {"$gt": work_id}}]
    # An older publication can be durable even if its work marker was interrupted.
    # Match the decision, so a freshly accepted replacement is still offered.
    current_decision = {"from": UPDATES, "localField": "id", "foreignField": "work_id",
                        "let": {"decision": "$completion.brief_update.decided_at"},
                        "pipeline": [{"$match": {"barn_id": horse["barn_id"], "superseded_by": None,
                                                 "$expr": {"$eq": ["$brief_decided_at", "$$decision"]}}},
                                     {"$project": {"_id": 1}}, {"$limit": 1}], "as": "publication"}
    limit = work.QUEUE_LIMIT
    rows = await db[work.WORK].aggregate([
        {"$match": scope}, {"$sort": {"slot": 1, "id": 1}},
        {"$lookup": current_decision}, {"$match": {"publication": {"$size": 0}}},
        {"$limit": limit + 1}, {"$project": {"_id": 0, "id": 1, "enrollment_id": 1, "date": 1, "slot": 1}},
    ]).to_list(limit + 1)
    page = {"horse_id": horse["id"], "date": day, "items": rows[:limit], "truncated": len(rows) > limit}
    if page["truncated"]:
        last = page["items"][-1]
        page["next_cursor"] = _choice_cursor(context, last["slot"], last["id"])
    return page


async def preview(db, user, work_id: str, *, goals_shown: bool = False) -> Dict[str, Any]:
    row = await _completed(db, user, work_id)
    shown, _, _ = await _prepare_preview(db, user, row, goals_shown)
    return shown


async def _current_publication(db, row):
    # A pre-transaction writer could store the successor but miss the forward marker.
    scope = {"barn_id": row["barn_id"], "work_id": row["id"], "superseded_by": None}
    cursor = db[UPDATES].find(scope, {"_id": 0}).sort("revision", 1)
    try:
        while batch := await cursor.to_list(HISTORY_LIMIT):
            replaced = await _replaced_ids(db, row["barn_id"], batch)
            for candidate in batch:
                if candidate["id"] not in replaced:
                    return candidate
    finally:
        await cursor.close()


async def _prepare_preview(db, user, row, goals_shown: bool = False):
    """``goals_shown``: the app shows the goal line (R009). An older app never shows it, so what it previews and
    publishes carries no goals, as before."""
    from core import minor_sender_policy
    te = _te()
    brief = (row.get("completion") or {}).get("brief_update") or {}
    if brief.get("state") != "accepted":
        raise te._changed("no_accepted_update", "Accept a brief update for this session first; declined updates are never published.")
    if brief.get("stale"):
        raise te._changed("update_stale", "The session was corrected after the update was accepted. Decide the update again.")
    current = await _current_publication(db, row)
    if current and current.get("brief_decided_at") == brief.get("decided_at"):
        raise te._changed("already_published", "This update is already published. Correct the session and decide the update again to replace it.",
                          update_view(current, staff=True))
    audience = await _audience(db, user, row)
    if not audience:
        raise te._changed("no_audience", "This horse has no current owner to share the update with.")
    sender_ok = None
    if minor_sender_policy.in_effect():
        sender_ok = await minor_sender_policy.eligible_to_message_minors(db, row["barn_id"], user)
    family, guardians = await _family_audience(db, row, audience, sender_ok)
    if not family["reader_count"]:
        raise te._changed("no_audience", "This update has no eligible in-app readers.")
    enrollment = await _tp()._enrollment(db, user, row["enrollment_id"])
    notice = _notice_mode()
    goals = await owner_goals(db, row) if goals_shown else []
    content = {"work_id": row["id"], "barn_id": row["barn_id"], "text": brief["text"], "date": row["date"],
               "audience": [a["user_id"] for a in audience], "in_app_audience": family, "guardian_ids_by_ward": guardians,
               "decided_at": brief.get("decided_at"), "replaces": (current or {}).get("id")}
    if notice != NOTICE_NONE:  # part of what was shown: a switch change between preview and publish asks for a new preview
        content["notice"] = notice
    if goals:  # shown beside the text, so a link or sharing change between preview and publish asks for a new preview
        content["goals"] = goals
    note = ("Publishing shares this text with the eligible family audience in EquineSync. "
            "Eligible notice recipients are told by email as they chose (each update, a daily digest, or none); "
            "the email names the horse, never the text. Internal notes are never included."
            if notice == NOTICE_PER_CHOICE else
            "Publishing shares this text with the eligible family audience in EquineSync. "
            "No notice is sent. Internal notes are never included.")
    shown = {"work_id": row["id"], "text": brief["text"], "brief_decided_at": brief.get("decided_at"),
             "date": row["date"], "audience": audience,
             "in_app_audience": family, "preview_version": te._digest(content), "replaces_update_id": (current or {}).get("id"),
             "cadence": enrollment["terms"]["update_cadence"], "will_send_notice": notice == NOTICE_PER_CHOICE, "note": note,
             "goals": goals}
    if notice != NOTICE_NONE:
        shown["notice"] = notice
    return shown, sender_ok, current


async def publish(db, user, work_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    from core.student_contact_authority import Store
    from pymongo.errors import DuplicateKeyError, PyMongoError
    from pymongo.read_concern import ReadConcern
    from pymongo.write_concern import WriteConcern

    request_id = _te().request_id_of(body.get("request_id"))
    await _completed(db, user, work_id)  # check authority before provisioning the collection
    update_id = _te()._new("tou")
    preview_version = body.get("preview_version")
    goals_shown = body.get("goals_shown") is True  # R009: only an app that showed the goal line publishes it

    async def apply(session):
        return await _publish_revision(Store(db, session), user, work_id, request_id, preview_version, update_id, goals_shown)

    try:
        await db[UPDATES].create_index([("barn_id", 1), ("request_id", 1)], unique=True, name="training_owner_updates_once")
        await db[UPDATES].create_index([("barn_id", 1), ("work_id", 1), ("revision", 1)], unique=True, name="training_owner_updates_one_per_revision")
        async with await db.client.start_session() as session:
            # A concurrent insert may win a unique key. Read its committed decision in a fresh transaction.
            for attempt in range(2):
                try:
                    return await session.with_transaction(apply, read_concern=ReadConcern("snapshot"),
                                                          write_concern=WriteConcern("majority"), max_commit_time_ms=10000)
                except DuplicateKeyError:
                    if attempt:
                        raise
    except PyMongoError:
        raise HTTPException(503, {"code": "publication_unconfirmed", "message": (
            "The owner update publication could not be confirmed. Retry the same preview with the same request ID.")}) from None


async def _publish_revision(db, user, work_id, request_id, preview_version, update_id, goals_shown=False):
    te = _te()
    row = await _completed(db, user, work_id)
    prior = await db[UPDATES].find_one({"barn_id": row["barn_id"], "request_id": request_id}, {"_id": 0})
    if prior:
        if prior["work_id"] != row["id"] or prior["preview_version"] != preview_version:
            raise te._changed("request_id_reused", "This request id was already used to publish something else.")
        predecessor_id = await _reconcile_predecessor(db, prior)
        if prior.get("superseded_by") is None and not await _replaced_ids(db, row["barn_id"], [prior]):
            await _mark_published(db, row["barn_id"], work_id, prior, version=row["version"], predecessor_id=predecessor_id)
        return update_view(prior, staff=True)  # an exact replay
    shown, sender_ok, predecessor = await _prepare_preview(db, user, row, goals_shown)
    if preview_version != shown["preview_version"]:
        raise te._changed("preview_changed", "The update or its audience changed since the preview. Preview it again.", shown)
    replaced = shown.get("replaces_update_id")
    revision = predecessor.get("revision", 1) + 1 if predecessor else 1
    brief = row["completion"]["brief_update"]
    doc = {"id": update_id, "barn_id": row["barn_id"], "work_id": row["id"], "horse_id": row["horse_id"],
           "enrollment_id": row["enrollment_id"], "date": row["date"], "text": shown["text"], "revision": revision,
           "replaces_update_id": replaced, "superseded_by": None, "brief_decided_at": brief.get("decided_at"),
           "audience_user_ids": [a["user_id"] for a in shown["audience"]], "preview_version": shown["preview_version"],
           "direct_reader_ids": [owner["user_id"] for owner in shown["in_app_audience"]["owners"]],
           "cadence": shown["cadence"], "goals": shown["goals"], "published_at": te._now(), "published_by_user_id": user.get("id"),
           "delivery": {"state": "published", "visible_in_app": True, "notice": shown.get("notice", NOTICE_NONE)},
           "request_id": request_id}
    from core import owner_update_readers as readers  # C47 row 13: may the author reach a minor reader
    if sender_ok is None:
        doc.update(await readers.stamp(db, row["barn_id"], user.get("id")))
    else:
        doc[readers.STAMP] = sender_ok
    await db[UPDATES].insert_one(dict(doc))
    predecessor_id = await _reconcile_predecessor(db, doc)
    marked = await _mark_published(db, row["barn_id"], work_id, doc, version=row["version"], predecessor_id=predecessor_id)
    if not marked.matched_count:
        raise te._changed("preview_changed", "The work changed. Preview the update again.")
    return update_view(doc, staff=True)


async def _reconcile_predecessor(db, doc):
    """Finish this receipt's retirement link, including on replay of a pre-transaction replacement."""
    replaced = doc.get("replaces_update_id")
    if not replaced:
        return
    previous_revision = doc["revision"] - 1
    # The publication path treats a missing revision as revision one.
    revision = {"$in": [1, None]} if previous_revision == 1 else previous_revision
    retired = await db[UPDATES].update_one(
        {"id": replaced, "work_id": doc["work_id"], "barn_id": doc["barn_id"], "revision": revision,
         "superseded_by": {"$in": [None, doc["id"]]}},
        {"$set": {"superseded_by": doc["id"], "superseded_at": doc["published_at"]}})
    if not retired.matched_count:
        raise _te()._changed("preview_changed", "The earlier publication changed. Preview the update again.")
    return replaced


async def _mark_published(db, barn_id: str, work_id: str, doc: Dict[str, Any], *, version: int, predecessor_id):
    """Mark the matching decision, including a replacement whose verified predecessor is still marked."""
    markers = [None, doc["id"]]
    if predecessor_id is not None:
        markers.append(predecessor_id)
    return await db[_work().WORK].update_one(
        {"id": work_id, "barn_id": barn_id, "version": version, "completion.brief_update.decided_at": doc.get("brief_decided_at"),
         "completion.brief_update.published_update_id": {"$in": markers}},
        {"$set": {"completion.brief_update.published": True, "completion.brief_update.published_update_id": doc["id"]}})


def update_view(doc: Dict[str, Any], *, staff: bool, changed_since: bool = False) -> Dict[str, Any]:
    view = {k: doc.get(k) for k in ("id", "work_id", "horse_id", "date", "text", "cadence", "published_at", "revision")}
    delivery = doc.get("delivery") or {}
    notice = delivery.get("notice", NOTICE_NONE)
    view["delivery"] = {"state": delivery.get("state", "published"), "visible_in_app": delivery.get("visible_in_app") is True,
                        "notice": notice,
                        "note": ("Readable in EquineSync. No notice was sent." if notice == NOTICE_NONE else
                                 "Readable in EquineSync. Owners are told by email as each chose; this does not record that anyone "
                                 "read it." if notice == NOTICE_PER_CHOICE else None)}
    view["cadence_note"] = "The trainer's written-update commitment; not a promise of delivery."
    # R009: the linked goals of current plans for the horse, as previewed and published (none on an older update)
    view["goals"] = [g for g in doc.get("goals") or [] if isinstance(g, str)]
    view["changed_since_shared"] = changed_since
    view["corrected"] = (doc.get("revision") or 1) > 1
    if staff:
        view.update({"audience_user_ids": doc.get("audience_user_ids"), "published_by_user_id": doc.get("published_by_user_id"),
                     "preview_version": doc.get("preview_version")})
    return view


async def _replaced_ids(db, barn_id, candidates):
    """A stored successor can retire a family copy even if its forward marker was never written."""
    links = []
    for row in candidates:
        revision = row.get("revision")
        if revision is None:
            revision = 1  # legacy first publication, as in _reconcile_predecessor
        if isinstance(revision, int) and not isinstance(revision, bool) and revision >= 1:
            links.append({"work_id": row["work_id"], "revision": revision + 1, "replaces_update_id": row["id"]})
    if not links:
        return set()
    # Each branch uses the unique barn/work/revision key. The successor may name a different family.
    return set(await db[UPDATES].distinct("replaces_update_id", {"barn_id": barn_id, "$or": links}))


def _addressed_directly(row, owner_id):
    addressed = row.get("audience_user_ids") or []
    # Old publications only recorded the addressed owners. An empty new stamp is authoritative.
    direct = row.get("direct_reader_ids", addressed)
    return bool(owner_id) and owner_id in addressed and isinstance(direct, list) and owner_id in direct


async def _family_rows(db, query, minor, direct_owner, ward_ids):
    from core import owner_update_readers as readers

    visible = []
    hidden = restricted = 0
    author_cache = {}
    barn_id = query["barn_id"]
    cursor = db[UPDATES].find(query, {"_id": 0}).sort(HISTORY_ORDER).batch_size(HISTORY_LIMIT)
    try:
        while len(visible) < HISTORY_LIMIT:
            batch = await cursor.to_list(HISTORY_LIMIT)
            if not batch:
                break
            replaced = await _replaced_ids(db, barn_id, batch)
            if len(author_cache) >= HISTORY_LIMIT:
                author_cache.clear()  # bound legacy sender decisions as well as the work rows
            for row in batch:
                if row["id"] in replaced:
                    continue
                why = await readers.minor_hides(db, minor, row, "published_by_user_id", author_cache)
                if why is not None:
                    restricted += why == readers.RESTRICTED
                    hidden += why == readers.POLICY
                    continue
                if not _addressed_directly(row, direct_owner) and ward_ids.isdisjoint(row["audience_user_ids"]):
                    continue
                visible.append(row)
                if len(visible) == HISTORY_LIMIT:
                    break
    finally:
        await cursor.close()
    return visible, hidden, restricted


async def owner_updates(db, user, horse_id: str, *, family: bool = False) -> Dict[str, Any]:
    """Published updates on a horse, for its current owners (read now) or staff. With C47 on (row 13), also for a
    guardian of a minor owner (the updates published to that minor, the child named), and never, for a minor owner,
    one whose author may not message minors."""
    from core import owner_update_readers as readers  # call time: harnesses stub core modules
    from core.account_memberships import principal_is_current
    from core.student_contact_authority import Store

    tp = _tp()
    if not family and _te().is_staff(user):
        horse = await tp._horse(db, user, horse_id)
        query = {"barn_id": horse["barn_id"], "horse_id": horse["id"]}
        rows = await db[UPDATES].find(query, {"_id": 0}).sort(HISTORY_ORDER).to_list(HISTORY_LIMIT)
        return await _history_view(db, horse, rows, staff=True)

    # The addressed rows, their successors and the work markers must describe
    # the same revision, even if a replacement commits during this request.
    async with await db.client.start_session(snapshot=True) as session:
        store = Store(db, session)
        horse = await tp._horse(store, user, horse_id)
        if not principal_is_current(user):
            raise HTTPException(404, "Horse not found")
        wards = (await readers.guardian_horses(store, user, care=False, horse_ids=[horse["id"]])).get(horse["id"], [])
        # Recheck against the owners on the scoped horse used for this read.
        owner_ids = tp.owner_ids_of(horse)
        wards = [(uid, name) for uid, name in wards if uid in owner_ids]
        addressed = [uid for uid, _ in wards]
        direct_owner = user["id"] if tp._is_owner(user, horse) else None
        if direct_owner:
            addressed.append(direct_owner)
        if not addressed:
            raise HTTPException(404, "Horse not found")
        query = {"barn_id": horse["barn_id"], "horse_id": horse["id"],
                 "superseded_by": None, "audience_user_ids": {"$in": addressed}}
        minor = await readers.minor_row(store, user)   # G-113: a contact restriction is read with C47 on or off
        rows, hidden, restricted = await _family_rows(store, query, minor, direct_owner, {uid for uid, _ in wards})
        history = await _history_view(store, horse, rows, staff=False, direct_owner=direct_owner, wards=wards)
    if hidden or restricted:
        await readers.record_hidden_updates(db, horse["barn_id"], "training", hidden, len(rows), restricted)
    return history


async def _history_view(db, horse, rows, *, staff, direct_owner=None, wards=()):
    from core import owner_update_readers as readers

    sessions = {w["id"]: w for w in await db[_work().WORK].find(
        {"barn_id": horse["barn_id"], "id": {"$in": sorted({r["work_id"] for r in rows})}}, {"_id": 0, "id": 1, "completion": 1}).to_list(len(rows) or 1)}

    def changed(r):  # the session was corrected after this was shared and not yet re-published
        brief = ((sessions.get(r["work_id"]) or {}).get("completion") or {}).get("brief_update") or {}
        return r.get("superseded_by") is None and (brief.get("stale") is True or brief.get("decided_at") != r.get("brief_decided_at"))
    items = []
    for row in rows:
        item = update_view(row, staff=staff, changed_since=changed(row))
        audience = row.get("audience_user_ids") or []
        if wards and not _addressed_directly(row, direct_owner):
            children = [(uid, name) for uid, name in wards if uid in audience]
            item = readers.for_child(item, children, "text")
        items.append(item)
    return {"horse_id": horse["id"], "items": items}


# ---------------------------------------------------------------- goal links (R009)

async def link_goals(db, user, work_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """Link a completed session to training-plan goals for the same horse, and to practice items its trainer keeps;
    links keep who and when. A request without ``practice_item_ids`` (an older app) leaves practice links as they are."""
    from core.tenancy import barn_filter
    te, work = _te(), _work()
    goal_ids = body.get("goal_ids")
    if not isinstance(goal_ids, list) or len(goal_ids) > 20 or any(not isinstance(g, str) or not g or len(g) > 100 for g in goal_ids):
        raise HTTPException(422, "goal_ids must list up to 20 training-plan ids.")
    item_ids = body.get("practice_item_ids") if "practice_item_ids" in body else None
    if item_ids is not None and (not isinstance(item_ids, list) or len(item_ids) > 20 or
                                 any(not isinstance(i, str) or not i or len(i) > 100 for i in item_ids)):
        raise HTTPException(422, "practice_item_ids must list up to 20 practice items.")

    async def change(row):
        if row["state"] != work.COMPLETED:
            raise te._changed("not_completed", "Goals link to a completed session.")
        wanted = sorted(set(goal_ids))
        plans = await db.training_plans.find(barn_filter(user, {"id": {"$in": wanted}, "archived_at": {"$exists": False}}),
                                             {"_id": 0, "id": 1, "data": 1, "horse_id": 1}).to_list(len(wanted) or 1)

        def permitted(p):  # this horse's plan, and the session's trainer's own unless management links it
            data = p.get("data") or {}
            mine = (data.get("trainer_user_id") or data.get("trainer_id")) == row["trainer_user_id"]
            return (data.get("horse_id") or p.get("horse_id")) == row["horse_id"] and (mine or _tp()._manages(user))
        found = {p["id"]: p for p in plans if permitted(p)}
        if any(g not in found for g in wanted):
            raise HTTPException(422, "Every goal must be a current training plan for this session's horse that its trainer may use.")
        kept = {l["goal_id"]: l for l in row.get("goal_links") or [] if l["goal_id"] in wanted}
        links = [kept.get(g) or {"goal_id": g, "goal": (found[g].get("data") or {}).get("goal"), "linked_by_user_id": user.get("id"),
                                 "linked_at": te._now()} for g in wanted]
        before = [l["goal_id"] for l in row.get("goal_links") or []]
        update: Dict[str, Any] = {"$set": {}, "$push": {}}
        if [l["goal_id"] for l in links] != before:
            update["$set"]["goal_links"] = links
            update["$push"]["goal_link_history"] = {"goal_ids": wanted, "previous": before, "by_user_id": user.get("id"), "at": te._now()}
        if item_ids is not None:
            await _link_practice(db, user, row, sorted(set(item_ids)), update)
        if not update["$set"]:
            raise te._changed("no_change", "Those goals are already linked." if item_ids is None else
                              "Those goals and practice items are already linked.")
        return update
    return await work._step(db, user, work_id, body, "link_goals", change)


# ---------------------------------------------------------------- practice links (R009)

PRACTICE_OPTION_LIMIT = 200


def _practice_on() -> bool:
    from core import training_features
    return training_features.enabled(training_features.PRACTICE)


def practice_links_view(row: Dict[str, Any]) -> Dict[str, Any]:
    """A work record's practice links, and who changed them when (as its goal links show theirs), while practice lists
    are on (FF-16 reads need that switch); otherwise none shown."""
    if not _practice_on():
        return {}
    return {"practice_links": row.get("practice_links") or [], "practice_link_history": row.get("practice_link_history") or []}


async def _linkable(db, row, item_ids: List[str]) -> Dict[str, Dict[str, Any]]:
    """The named items that are current and on a practice list the session's trainer keeps
    (core.practice_assignments.keeps_list), so the trainer and barn management may both already read them."""
    from core import practice_assignments as pa
    if not item_ids or not _practice_on():
        return {}
    items = await db[pa.ITEMS].find({"barn_id": row["barn_id"], "id": {"$in": item_ids}, "status": "active"},
                                    {"_id": 0, "id": 1, "rider_id": 1, "text": 1, "text_version": 1}).to_list(len(item_ids))
    rider_ids = sorted({i["rider_id"] for i in items})
    riders = await db.riders.find({"barn_id": row["barn_id"], "id": {"$in": rider_ids}}, {"_id": 0}).to_list(len(rider_ids) or 1)
    kept = {r["id"] for r in riders if await pa.keeps_list(db, row["barn_id"], row["trainer_user_id"], r)}
    return {i["id"]: i for i in items if i["rider_id"] in kept}


async def _link_practice(db, user, row, wanted: List[str], update: Dict[str, Any]) -> None:
    te = _te()
    found = await _linkable(db, row, wanted)
    if any(i not in found for i in wanted):
        raise HTTPException(422, "Every practice item must be a current item on a practice list this session's trainer keeps.")
    before = [l["item_id"] for l in row.get("practice_links") or []]
    if wanted == before:
        return
    kept = {l["item_id"]: l for l in row.get("practice_links") or [] if l["item_id"] in wanted}
    update["$set"]["practice_links"] = [kept.get(i) or {
        "item_id": i, "rider_id": found[i]["rider_id"], "text": found[i].get("text"), "text_version": found[i].get("text_version"),
        "linked_by_user_id": user.get("id"), "linked_at": te._now()} for i in wanted]
    update["$push"]["practice_link_history"] = {"item_ids": wanted, "previous": before, "by_user_id": user.get("id"), "at": te._now()}


async def practice_options(db, user, work_id: str) -> Dict[str, Any]:
    """Current items on the practice lists this session's trainer keeps, for linking; none while practice lists are off."""
    from core import practice_assignments as pa
    row = await _work()._work(db, user, work_id)
    _tp()._require_program_actor(user, {"trainer_user_id": row["trainer_user_id"]})
    if not _practice_on():
        return {"available": False, "items": [], "more": False}
    rider_ids = await pa.kept_rider_ids(db, row["barn_id"], row["trainer_user_id"])
    riders = {r["id"]: r for r in await db.riders.find({"barn_id": row["barn_id"], "id": {"$in": rider_ids}},
                                                       {"_id": 0, "id": 1, "full_name": 1}).to_list(len(rider_ids) or 1)}
    items = await db[pa.ITEMS].find({"barn_id": row["barn_id"], "rider_id": {"$in": sorted(riders)}, "status": "active"},
                                    {"_id": 0, "id": 1, "rider_id": 1, "text": 1, "text_version": 1}
                                    ).sort([("rider_id", 1), ("order", 1), ("id", 1)]).to_list(PRACTICE_OPTION_LIMIT + 1)
    return {"available": True, "more": len(items) > PRACTICE_OPTION_LIMIT,
            "items": [{**i, "rider_name": riders[i["rider_id"]].get("full_name")} for i in items[:PRACTICE_OPTION_LIMIT]]}


# ---------------------------------------------------------------- the owner's goal line (R009)

async def owner_goals(db, row: Dict[str, Any]) -> List[str]:
    """The session's linked goals that are current plans for this horse, each by its current goal. An owner already reads
    these on their training page (routes/backlog.py /owner-portal/training-performance lists every current plan for the
    owner's horse, by owner_plan_summary), so the line adds nothing an owner could not see."""
    ids = [l["goal_id"] for l in row.get("goal_links") or [] if isinstance(l.get("goal_id"), str)]
    if not ids:
        return []
    plans = await db.training_plans.find({"barn_id": row["barn_id"], "id": {"$in": ids}, "archived_at": {"$exists": False}},
                                         {"_id": 0, "id": 1, "data": 1, "horse_id": 1}).to_list(len(ids))
    by_id = {p["id"]: p for p in plans if ((p.get("data") or {}).get("horse_id") or p.get("horse_id")) == row["horse_id"]}
    goals = [" ".join(str((by_id[i].get("data") or {}).get("goal") or "").split())[:300] for i in ids if i in by_id]
    return [g for g in goals if g]
