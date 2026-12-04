"""FF-36-R001. An accepted event-party designation covers planning only."""
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError, PyMongoError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from core import audit, finance_features, training_features
from core import training_event_costs as costs, training_events as te
from core.config import inbox_proven, rate_limit_enabled
from core.event_estimate_authority import Authority, changed, choice, display_name, limited, one, open_choice, unavailable
from core.student_contact_authority import Store
from core.tenancy import resolve_barn_id

PARTIES = "event_estimate_designations"
SHARES = "event_estimate_shares"
COMMANDS = "event_estimate_commands"
PUBLIC = ("estimate_version", "state", "lines", "total_cents", "shared_at", "responded_at")


def enabled():
    return training_features.enabled(training_features.EVENTS) and finance_features.enabled(finance_features.ESTIMATE_REVIEW)


async def transaction(db, run):
    try:
        async with await db.client.start_session() as session:
            async def attempt(s):
                return await run(Store(db, s))
            return await session.with_transaction(attempt, read_concern=ReadConcern("snapshot"),
                                                  write_concern=WriteConcern("majority"), max_commit_time_ms=10000)
    except DuplicateKeyError:
        changed()
    except PyMongoError:
        raise HTTPException(503, "Check the current assignment before retrying the same action.") from None


async def indexes(db):
    await db[te.ENTRIES].create_index([("rider_id", 1), ("barn_id", 1), ("state", 1), ("active", 1), ("event_id", 1)])
    await db[PARTIES].create_index([("barn_id", 1), ("event_id", 1), ("rider_id", 1)], unique=True)
    await db[PARTIES].create_index([("barn_id", 1), ("payer", 1)])
    await db[SHARES].create_index([("designation", 1), ("version", 1), ("payer", 1), ("sequence", 1)], unique=True)
    await db[COMMANDS].create_index([("barn_id", 1), ("actor", 1), ("request", 1)], unique=True)


def summary(row):
    return {"id": row["_id"], "version": row["version"], "status": row["status"]}


async def load_party(db, user, event, rider):
    auth = Authority(db, resolve_barn_id(user))
    await auth.party(event, rider)
    key = {"barn_id": auth.barn, "event_id": event, "rider_id": rider}
    row = await db[PARTIES].find_one(key)
    return auth, row or {**key, "_id": te._digest([auth.barn, event, rider]), "version": 0,
                         "status": "unassigned", "votes": [], "payer": None}


def context(row, auth, uid, proof):
    return [row["_id"], row["version"], row.get("vote_revision", 0), te._digest(sorted(auth.entries)), uid, proof]


async def limit_lookup(db, uid):
    """The 30/hour exact-address limit, shared by all API workers. Store no address."""
    if not rate_limit_enabled():
        return
    now = datetime.now(timezone.utc)
    limits = db.event_estimate_lookup_limits
    try:
        await limits.update_one({"_id": uid}, {"$setOnInsert": {"attempts": []}}, upsert=True)
    except DuplicateKeyError:
        pass  # Another worker initialized this same person's window.
    result = await limits.update_one(
        {"_id": uid, "$or": [{"attempts.29": {"$exists": False}}, {"attempts.0": {"$lte": now - timedelta(hours=1)}}]},
        {"$push": {"attempts": {"$each": [now], "$sort": 1, "$slice": -30}}})
    if not result.matched_count:
        raise HTTPException(429, "Too many lookups. Try again later.") from None


async def choices(db, user, event, rider, query="", email=None):
    counted = False

    async def read(store):
        nonlocal counted
        auth, row = await load_party(store, user, event, rider)
        uid = user["id"]
        scope = context(row, auth, uid, await auth.proof(uid, nominator=True))
        if email is not None:
            if not auth.adult_party:
                unavailable()
            if not counted:
                await limit_lookup(db, user["id"])
                counted = True
            address = email.strip().lower() if isinstance(email, str) else ""
            if not address or "@" not in address or len(address) > 320:
                raise HTTPException(422, "Enter a complete email address.")
            target = await one(store, "users", {"email": address}, {"id": 1, "full_name": 1, "email_verified": 1})
            if not inbox_proven(target):
                unavailable()
            proof = await auth.proof(target["id"], nominator=False)
            # Bind the addressed inbox to this one confirmation as well as its account.
            return choice(scope, target, [proof, te._digest(address)])
        ids = {user["id"]}
        if not auth.adult_party:
            links = await limited(store.guardian_links.find({"student_profile_id": auth.student["id"],
                "barn_id": {"$in": [auth.barn, None]}, "status": "active"}))
            ids = {link["guardian_user_id"] for link in links if link.get("guardian_user_id")}
        items = []
        for uid in sorted(ids):
            try:
                proof = await auth.proof(uid, nominator=False)
                person, _ = await auth.adult(uid)
            except HTTPException as exc:
                if exc.status_code != 404:
                    raise
                continue
            if query.casefold() in display_name(person).casefold():
                items.append(choice(scope, person, [proof, None]))
        own = next((v for v in row["votes"] if v["by"] == user["id"]), None)
        own_name = None
        if own and await valid_vote(auth, own):
            person, _ = await auth.adult(own["to"])
            own_name = display_name(person)
        return {"items": items, "can_address": auth.adult_party, "version": row["version"],
                "status": await visible_status(auth, row),
                "own_nomination": bool(own), "own_nominee_name": own_name}
    return await transaction(db, read)


async def valid_vote(auth, vote):
    try:
        return (vote["by_proof"] == await auth.proof(vote["by"], nominator=True)
                and vote["to_proof"] == await auth.proof(vote["to"], nominator=False))
    except HTTPException as exc:
        if exc.status_code != 404:
            raise
        return False


async def visible_status(auth, row):
    if row["status"] in {"active", "pending"}:
        if not row["payer"] or {v["to"] for v in row["votes"]} != {row["payer"]}:
            return "unavailable"
        if row["status"] == "active" and not row.get("accepted_at"):
            return "unavailable"
    if row["votes"] and not auth.entries.intersection(row.get("entry_ids", [])):
        return "unavailable"
    for vote in row["votes"]:
        if not await valid_vote(auth, vote):
            return "unavailable"
    return row["status"]


async def require_payer(auth, row, uid, statuses):
    if row["payer"] != uid or await visible_status(auth, row) not in statuses:
        unavailable()


async def listings(db, user, capability=False):
    async def read(store):
        barn = resolve_barn_id(user)
        items = []
        async for row in store[PARTIES].find({"barn_id": barn, "payer": user["id"], "status": {"$in": ["pending", "active"]}}):
            auth = Authority(store, barn)
            try:
                await auth.party(row["event_id"], row["rider_id"])
                await require_payer(auth, row, user["id"], {"pending", "active"})
            except HTTPException as exc:
                if exc.status_code != 404:
                    raise
                continue
            if capability:
                return {"available": True}
            items.append({**summary(row), "event_title": auth.event["title"], "barn_name": auth.barn_name,
                          "rider_name": auth.rider.get("full_name") or "Rider"})
        if capability:
            async for _ in subjects_for(store, user):
                return {"available": True}
            return {"available": False}
        return {"items": items}
    return await transaction(db, read)


async def source(store, event):
    scope = {"barn_id": event["barn_id"], "event_id": event["id"]}
    record = await store[costs.COSTS].find_one(scope, {"version": 1, "items": 1}) or {"version": 0, "items": []}
    active = await limited(store[te.ENTRIES].find({**scope, "active": True},
        {"_id": 0, "id": 1, "rider_id": 1, "horse_id": 1, "state": 1}), 5000)
    entries = [entry for entry in active if entry["state"] == te.ENTERED]
    basis = costs.estimate_version(record, entries)
    entry_ids = {}
    for entry in entries:
        entry_ids.setdefault(entry["rider_id"], []).append(entry["id"])
    parties = costs.party_estimates(record["items"], entries)
    for party in parties.values():
        for line in party["lines"]:
            line["inputs"].pop("horse_id", None)
    return basis, parties, entry_ids


def public_snapshot(doc):
    return {k: doc[k] for k in PUBLIC}


async def share(store, row, basis, party):
    fingerprint = te._digest(party)
    if not party["lines"]:
        if row.get("current"):
            await store[PARTIES].update_one({"_id": row["_id"]}, {"$set": {"fingerprint": None, "current": None}})
        return
    if row.get("fingerprint") == fingerprint:
        return
    stamp = te._now()
    revision = te._new("share")
    sequence = row.get("share_sequence", 0) + 1
    snapshot = {"_id": revision, "estimate_version": revision, "sequence": sequence, "designation": row["_id"], "version": row["version"],
                "barn_id": row["barn_id"], "event_id": row["event_id"], "rider_id": row["rider_id"], "payer": row["payer"],
                "source_estimate_version": basis, "lines": party["lines"], "total_cents": party["total_cents"], "state": "shared",
                "shared_at": stamp, "responded_at": None}
    await store[SHARES].insert_one(snapshot)
    await store[PARTIES].update_one({"_id": row["_id"]}, {"$set": {
        "current": revision, "fingerprint": fingerprint, "share_sequence": sequence}})


async def source_changed(db, event, session):
    if not enabled():
        return
    store = Store(db, session)
    query = {"barn_id": event["barn_id"], "event_id": event["id"],
             "status": {"$in": ["active", "pending", "disputed", "unavailable"]}}
    if not await store[PARTIES].find_one(query, {"_id": 1}):
        return
    try:
        basis, parties, entries = await source(store, event)
    except HTTPException as exc:
        if exc.status_code != 404:
            raise
        # Training caps its estimate inputs. A partial roster cannot prove
        # a new share or a withdrawal, and must not block a Training change.
        return
    async for row in store[PARTIES].find(query):
        party = parties.get(row["rider_id"])
        current_ids = sorted(entries.get(row["rider_id"], []))
        if party is None or not set(current_ids).intersection(row.get("entry_ids", [])):
            await store[PARTIES].update_one({"_id": row["_id"]}, {"$inc": {"version": 1}, "$set": {
                "status": "unassigned", "votes": [], "payer": None, "current": None, "fingerprint": None,
                "entry_ids": [], "accepted_at": None}})
        else:
            if current_ids != row.get("entry_ids"):
                await store[PARTIES].update_one({"_id": row["_id"]}, {"$set": {"entry_ids": current_ids}})
            fingerprint = te._digest(party) if party["lines"] else None
            if row["status"] == "active" and row.get("fingerprint") != fingerprint:
                auth = Authority(store, row["barn_id"])
                try:
                    await auth.party(row["event_id"], row["rider_id"])
                    await require_payer(auth, row, row["payer"], {"active"})
                except HTTPException as exc:
                    if exc.status_code != 404:
                        raise
                    continue
                await auth.lock()
                await share(store, row, basis, party)


async def current_snapshot(store, auth, row):
    _, parties, _ = await source(store, auth.event)
    party = parties.get(row["rider_id"])
    if party is not None and not party["lines"] and not row.get("current"):
        return None
    if not party or te._digest(party) != row.get("fingerprint"):
        changed()
    return await one(store, SHARES, {"_id": row["current"], "designation": row["_id"], "version": row["version"],
                                     "payer": row["payer"], "barn_id": auth.barn})


async def assigned(store, user, identity):
    barn = resolve_barn_id(user)
    row = await one(store, PARTIES, {"_id": identity, "barn_id": barn, "payer": user["id"]})
    auth = Authority(store, barn)
    await auth.party(row["event_id"], row["rider_id"])
    return auth, row


async def review(db, user, identity):
    async def read(store):
        auth, row = await assigned(store, user, identity)
        await require_payer(auth, row, user["id"], {"active"})
        current = await current_snapshot(store, auth, row)
        cursor = store[SHARES].find({"designation": identity, "version": row["version"], "payer": user["id"]}).sort("sequence", 1)
        history = [public_snapshot(s) async for s in cursor if not current or s["_id"] != current["_id"] or s["responded_at"]]
        return {"current": public_snapshot(current) if current else None, "history": history}
    return await transaction(db, read)


async def command(db, user, op, body, *, identity=None, event=None, rider=None):
    uid = user["id"]
    rid = te.request_id_of(body.get("request_id"))
    request = {"barn_id": resolve_barn_id(user), "actor": uid, "request": rid}
    payload = te._digest([op, identity, event, rider, body])
    await indexes(db)

    async def apply(store):
        receipt = await store[COMMANDS].find_one(request)
        if op == "end" and receipt and receipt["payload"] == payload:
            ended = await one(store, PARTIES, {"_id": identity, "barn_id": request["barn_id"]})
            if receipt["version"] != ended["version"] or ended["status"] != "ended":
                changed()
            auth = Authority(store, request["barn_id"])
            await auth.party(ended["event_id"], ended["rider_id"])
            await auth.proof(uid, nominator=False)
            return receipt["result"]
        if identity is None:
            auth, row = await load_party(store, user, event, rider)
            await auth.proof(uid, nominator=True)
        else:
            auth, row = await assigned(store, user, identity)
            await require_payer(auth, row, uid, {"pending", "active"})
        if receipt:
            if receipt["payload"] != payload or receipt["version"] != row["version"]:
                changed()
            if op == "nominate" and (await visible_status(auth, row) == "unavailable"
                    or not any(v["by"] == uid for v in row["votes"])):
                unavailable()
            if op == "respond":
                saved = await current_snapshot(store, auth, row)
                if not saved or saved["estimate_version"] != receipt["estimate_version"]:
                    changed()
                return public_snapshot(saved)
            return receipt["result"]
        # All five writers and the Training source transitions serialize on this event.
        await store[te.EVENTS].update_one({"_id": auth.event["_id"]}, {"$inc": {"estimate_review_revision": 1}})
        if op in {"nominate", "withdraw", "end"}:
            result = await designate(store, auth, row, uid, op, body)
        elif op == "accept":
            if te._version(body) != row["version"] or row["status"] != "pending":
                changed()
            if body.get("accept") is not True:
                raise HTTPException(422, "Explicitly accept the assignment.")
            row["status"] = "active"
            await store[PARTIES].update_one({"_id": identity}, {"$set": {"status": "active", "accepted_at": te._now()}})
            basis, parties, _ = await source(store, auth.event)
            await share(store, row, basis, parties[row["rider_id"]])
            result = summary(row)
        else:
            if row["status"] != "active" or row["version"] != te._version({"version": body.get("designation_version")}):
                changed()
            snap = await current_snapshot(store, auth, row)
            if not snap or snap["estimate_version"] != body.get("estimate_version") or snap["responded_at"]:
                changed()
            decision = body.get("decision")
            if decision not in ("reviewed_for_planning", "declined"):
                raise HTTPException(422, "Choose a planning response.")
            response = {"state": decision, "responded_at": te._now()}
            await store[SHARES].update_one({"_id": snap["_id"]}, {"$set": response})
            result = public_snapshot({**snap, **response})
        await auth.lock()
        receipt_data = {"estimate_version": result["estimate_version"]} if op == "respond" else {"result": result}
        if op == "nominate":
            receipt_data["named"] = next(v["to"] for v in row["votes"] if v["by"] == uid)
        await store[COMMANDS].insert_one({**request, **receipt_data, "payload": payload,
            "version": row["version"], "designation": row["_id"], "operation": op, "resolved_payer": row["payer"]})
        # Avoid recording request bodies, contact details or estimate figures.
        await store.audit_log.insert_one(audit.build_entry(action=f"event_estimate.{op}",
            user={"id": uid, "role": user.get("role"), "barn_id": auth.barn}, resource_type="event_estimate",
            resource_id=row["_id"], metadata={"version": row["version"]}))
        return result
    return await transaction(db, apply)


async def designate(store, auth, row, uid, op, body):
    votes = row["votes"]
    prior_status = await visible_status(auth, row)
    if votes and not auth.entries.intersection(row.get("entry_ids", [])):
        votes = []
    if op == "nominate":
        scope, target, (target_proof, inbox) = open_choice(body.get("choice_id"))
        by_proof = await auth.proof(uid, nominator=True)
        if scope != context(row, auth, uid, by_proof):
            changed()
        proof = await auth.proof(target, nominator=False)
        if proof != target_proof:
            changed()
        if inbox:
            person = await one(store, "users", {"id": target}, {"email": 1, "email_verified": 1})
            if not inbox_proven(person) or te._digest(person.get("email")) != inbox:
                changed()
        new = {"by": uid, "to": target, "by_proof": by_proof, "to_proof": proof}
        votes = [v for v in votes if v["by"] != uid and await valid_vote(auth, v)] + [new]
    else:
        if te._version(body) != row["version"]:
            changed()
        if op == "withdraw" and not any(v["by"] == uid for v in votes):
            unavailable()
        if op == "withdraw":
            votes = [v for v in votes if v["by"] != uid]
    targets = {v["to"] for v in votes}
    payer = next(iter(targets)) if len(targets) == 1 else None
    status = "pending" if payer else ("disputed" if targets else "unassigned")
    if op == "withdraw":
        for vote in votes:
            if not await valid_vote(auth, vote):
                payer, status = None, "unavailable"
                break
    if op == "end":
        # The named person has declined this assignment. Another person's old
        # vote cannot bring it back. Their original command remains recorded.
        payer, status, votes = None, "ended", []
    keep_acceptance = payer and payer == row["payer"] and prior_status == "active"
    if keep_acceptance:
        try:
            await current_snapshot(store, auth, row)
        except HTTPException as exc:
            if exc.status_code != 409:
                raise
            # A source change while the switch was off was never shared.
            # A new nomination/acceptance can establish an honest first share.
            keep_acceptance = False
    row.update(votes=votes, entry_ids=sorted(auth.entries), vote_revision=row.get("vote_revision", 0) + 1)
    if not keep_acceptance:
        row.update(payer=payer, version=row["version"] + 1, status=status,
                   current=None, fingerprint=None, accepted_at=None)
    await store[PARTIES].replace_one({"_id": row["_id"]}, row, upsert=True)
    return summary(row)


async def subjects_for(store, user, event_id=None, rider_ids=None):
    """Only entered parties reached from the actor's own profile or current guardian links."""
    barn, uid = resolve_barn_id(user), user["id"]
    profiles = {p["id"] async for p in store.student_profiles.find({"barn_id": barn, "linked_user_id": uid}, {"id": 1})}
    if user.get("student_profile_id"):
        profiles.add(user["student_profile_id"])
    async for link in store.guardian_links.find(
            {"guardian_user_id": uid, "barn_id": {"$in": [barn, None]}, "status": "active"}, {"student_profile_id": 1}):
        if link.get("student_profile_id"):
            profiles.add(link["student_profile_id"])
    if not profiles:
        return
    query = {"barn_id": barn, "student_profile_id": {"$in": list(profiles)}}
    if rider_ids is not None:
        query["id"] = {"$in": list(rider_ids)}
    async for rider in store.riders.find(query, {"id": 1}):
        events = [event_id] if event_id else await store[te.ENTRIES].distinct("event_id", {
            "barn_id": barn, "rider_id": rider["id"], "active": True, "state": te.ENTERED})
        for event in events:
            auth = Authority(store, barn)
            try:
                await auth.party(event, rider["id"])
                await auth.proof(uid, nominator=True)
            except HTTPException as exc:
                if exc.status_code == 404:
                    continue
                raise
            yield {"event_id": event, "rider_id": rider["id"], "event_title": auth.event["title"],
                   "barn_name": auth.barn_name, "rider_name": auth.rider.get("full_name") or "Rider"}


async def subjects(db, user):
    async def read(store):
        return {"items": [subject async for subject in subjects_for(store, user)]}
    return await transaction(db, read)


async def nomination_parties(db, user, event_id, rider_ids):
    async def read(store):
        return sorted([s["rider_id"] async for s in subjects_for(store, user, event_id, rider_ids)])
    try:
        return await transaction(db, read) if rider_ids else []
    except HTTPException as exc:
        if exc.status_code != 503:
            raise
        # An unavailable optional capability must preserve the ordinary Training read.
        return []
