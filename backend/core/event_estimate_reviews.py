"""FF-36-R001. An accepted event-party designation covers planning only.

An estimate shared with the payer and left unanswered expires 30 days after it was shared. For the assignment's
current share, expiry is worked out at each read from ``shared_at``, so it holds on time whether or not the sweep has
recorded it; a share superseded while still open never expires. A share keeps the state
"shared" with no response, and an expired one carries ``expired_at``: older screens accept those three states only.
It can no longer be answered. The sweep (``expire_unanswered``) records ``expired_at`` once, with a compare-and-set
on an unanswered share, serialized on the event as a planning command is, and owes each family member whose nomination
named the payer (never the payer) an in-app notice, written with a fixed id, and one email with the same words (``_emailed``).
The entry is pulled once both are done, and the next pass finishes what was lost. Who is told, and whether the words
add that they can send it again (``may_send_again``), are read again before every notice and email (``_to_say``).
Sending it again makes a new share with its own 30 days. Nothing else changes: no money moves and no invoice is touched.
"""
import html
import logging
from collections import Counter
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError, PyMongoError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from core import audit, finance_features, training_features
from core import training_event_costs as costs, training_events as te
from core.config import app_base_url, inbox_proven, rate_limit_enabled
from core.event_estimate_authority import (
    Authority, changed, choice, display_name, label_key, limited, one, open_choice, public_label, unavailable,
)
from core.student_contact_authority import Store
from core.tenancy import resolve_barn_id

logger = logging.getLogger("equinesync.event_estimate_reviews")
PARTIES = "event_estimate_designations"
SHARES = "event_estimate_shares"
COMMANDS = "event_estimate_commands"
PUBLIC = ("estimate_version", "state", "lines", "total_cents", "shared_at", "responded_at")
RETRY_GUIDANCE = "Check the current assignment before retrying the same action."
EXPIRES_AFTER = timedelta(days=30)
EXPIRED = "This estimate expired. It can be sent to you again."
SEND_AGAIN = " You can send it again."
NOTICES_OWED = "expiry_notices_owed"
# One row per expiry notice: the claim to email it, and what came of that (_emailed).
EXPIRY_EMAILS = "event_estimate_expiry_emails"
EMAIL_CLAIM_LOST = timedelta(hours=1)  # the sweep's interval: a claim this old was left by a pass that died
EMAIL_ATTEMPTS = 5
# Set by the sweep on an unanswered share no assignment holds as current: it was superseded, and a share is never made
# current again (each share() is a new id), so no later pass reads it.
NOT_CURRENT = "expiry_not_current_at"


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
        raise HTTPException(503, RETRY_GUIDANCE) from None


async def indexes(db):
    await db[te.ENTRIES].create_index([("rider_id", 1), ("barn_id", 1), ("state", 1), ("active", 1), ("event_id", 1)])
    await db[PARTIES].create_index([("barn_id", 1), ("event_id", 1), ("rider_id", 1)], unique=True)
    await db[PARTIES].create_index([("barn_id", 1), ("payer", 1)])
    await db[SHARES].create_index([("designation", 1), ("version", 1), ("payer", 1), ("sequence", 1)], unique=True)
    await db[COMMANDS].create_index([("barn_id", 1), ("actor", 1), ("request", 1)], unique=True)
    # FF-36-R001: what the expiry sweep reads.
    await db[PARTIES].create_index([("current", 1)])
    await db[SHARES].create_index([("state", 1), ("responded_at", 1), ("expired_at", 1), (NOT_CURRENT, 1), ("shared_at", 1)])
    await db[SHARES].create_index([(NOTICES_OWED + ".user_id", 1)], sparse=True)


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


async def known_choices(auth, actor):
    ids = {actor}
    if not auth.adult_party:
        links = await limited(auth.db.guardian_links.find({"student_profile_id": auth.student["id"],
            "barn_id": {"$in": [auth.barn, None]}, "status": "active"}))
        ids = {link["guardian_user_id"] for link in links if link.get("guardian_user_id")}
    else:
        # A rider who is 18 may name anyone by email; their guardians who still act for them are listed too.
        ids |= set(await auth.kept_guardians())
    eligible = []
    for uid in sorted(ids):
        try:
            proof = await auth.proof(uid, nominator=False)
            person, _ = await auth.adult(uid)
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
            continue
        eligible.append((person, proof))
    counts = Counter(label_key(display_name(person)) for person, _ in eligible)
    distinct = [(p, proof) for p, proof in eligible if counts[label_key(display_name(p))] == 1]
    return distinct, len(distinct) != len(eligible)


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
        known, ambiguous = await known_choices(auth, uid)
        items = [choice(scope, person, [proof, None]) for person, proof in known
                 if query.casefold() in display_name(person).casefold()]
        own = next((v for v in row["votes"] if v["by"] == user["id"]), None)
        own_name = None
        if own and await valid_vote(auth, own):
            person, _ = await auth.adult(own["to"])
            own_name = display_name(person)
        answer = {"items": items, "ambiguous_choices": ambiguous, "can_address": auth.adult_party, "version": row["version"],
                  "status": await visible_status(auth, row),
                  "own_nomination": bool(own), "own_nominee_name": own_name}
        # Only a nominator who may send it again reads here when it expired: the button depends on it.
        if row.get("current") and await may_send_again(auth, row, uid):
            when = expired_at(await store[SHARES].find_one({**share_scope(row), "_id": row["current"]}))
            if when:
                answer["estimate_expired_at"] = when
        return answer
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


def party_label(auth):
    label = {"event_title": public_label(auth.event["title"], "Training event", auth.event["id"]),
             "barn_name": public_label(auth.barn_name, "Current barn", auth.barn),
             "rider_name": public_label(auth.rider.get("full_name"), "Rider", auth.rider["id"])}
    if auth.event.get("start_date"):
        label["start_date"] = auth.event["start_date"]
    return label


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
            items.append({**summary(row), **party_label(auth)})
        if capability:
            async for _ in subjects_for(store, user):
                return {"available": True}
            return {"available": False}
        return {"items": items}
    return await transaction(db, read)


async def source(store, event):
    scope = {"barn_id": event["barn_id"], "event_id": event["id"]}
    record = await store[costs.COSTS].find_one(scope, {"version": 1, "items": 1}) or {"version": 0, "items": []}
    entries = await limited(store[te.ENTRIES].find({**scope, "active": True, "state": te.ENTERED},
        {"_id": 0, "id": 1, "rider_id": 1, "horse_id": 1, "state": 1}), 5000)
    basis = costs.estimate_version(record, entries)
    entry_ids = {}
    for entry in entries:
        entry_ids.setdefault(entry["rider_id"], []).append(entry["id"])
    parties = costs.party_estimates(record["items"], entries)
    for party in parties.values():
        for line in party["lines"]:
            line["inputs"].pop("horse_id", None)
    return basis, parties, entry_ids


def _instant(value):
    try:
        stamp = datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None
    return stamp if stamp is not None and stamp.utcoffset() is not None else None


def expired_at(share, now=None, *, live=True):
    """When an unanswered share expired, or None: the recorded instant, else, for the assignment's current share
    (``live``), 30 days after it was shared once that has passed. An earlier share was superseded while it could
    still be answered, so only an expiry already recorded on it counts."""
    if not share or share.get("state") != "shared" or share.get("responded_at") is not None:
        return None
    if isinstance(share.get("expired_at"), str):
        return share["expired_at"]
    shared = _instant(share.get("shared_at")) if live else None
    if shared is None:
        return None
    due = (shared + EXPIRES_AFTER).astimezone(timezone.utc)
    return due.isoformat() if due <= (now or datetime.now(timezone.utc)) else None


def unanswered(share_id):
    # The one compare-and-set every writer of an unanswered share uses: an answer and an expiry can't both land.
    return {"_id": share_id, "state": "shared", "responded_at": None, "expired_at": {"$exists": False}}


def public_snapshot(doc, now=None, *, live=True):
    view = {k: doc[k] for k in PUBLIC}
    when = expired_at(doc, now, live=live)
    if when:
        view["expired_at"] = when
    return view


def material_fingerprint(party):
    return te._digest(party) if party["lines"] else None


def continuous(row, event, party):
    # Earlier shares have no continuous material-change witness.
    return ("shared_material_version" in row
            and row["shared_material_version"] == row.get("material_version")
            and row.get("source_epoch") == event.get("estimate_source_epoch")
            and row.get("fingerprint") == material_fingerprint(party))


async def share(store, row, event, basis, party):
    material = row.get("material_version", 0)
    fields = {"material_version": material, "shared_material_version": material,
              "source_epoch": event.get("estimate_source_epoch"), "fingerprint": material_fingerprint(party)}
    if not party["lines"]:
        await store[PARTIES].update_one({"_id": row["_id"]}, {"$set": {**fields, "current": None}})
        return
    await store[costs.COSTS].update_one({"barn_id": row["barn_id"], "event_id": row["event_id"],
        "estimate_review_tracked": {"$ne": True}}, {"$set": {"estimate_review_tracked": True}})
    stamp = te._now()
    revision = te._new("share")
    sequence = row.get("share_sequence", 0) + 1
    snapshot = {"_id": revision, "estimate_version": revision, "sequence": sequence, "designation": row["_id"], "version": row["version"],
                "barn_id": row["barn_id"], "event_id": row["event_id"], "rider_id": row["rider_id"], "payer": row["payer"],
                "source_estimate_version": basis, "material_version": material,
                "lines": party["lines"], "total_cents": party["total_cents"], "state": "shared",
                "shared_at": stamp, "responded_at": None}
    await store[SHARES].insert_one(snapshot)
    fields.update(current=revision, share_sequence=sequence)
    await store[PARTIES].update_one({"_id": row["_id"]}, {"$set": fields})
    return snapshot


async def source_changed(db, event, session):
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
        # A partial roster cannot prove continuity. Fence the event once in
        # this Training write without walking or updating individual shares.
        await store[te.EVENTS].update_one({"barn_id": event["barn_id"], "id": event["id"]},
                                          {"$inc": {"estimate_source_epoch": 1}})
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
            fingerprint = material_fingerprint(party)
            if row["status"] == "active" and row.get("fingerprint") != fingerprint:
                row["material_version"] = row.get("material_version", 0) + 1
                await store[PARTIES].update_one({"_id": row["_id"]}, {"$set": {
                    "material_version": row["material_version"], "fingerprint": fingerprint}})
                if not enabled():
                    continue
                auth = Authority(store, row["barn_id"])
                try:
                    await auth.party(row["event_id"], row["rider_id"])
                    await require_payer(auth, row, row["payer"], {"active"})
                except HTTPException as exc:
                    if exc.status_code != 404:
                        raise
                    continue
                await auth.lock()
                await share(store, row, event, basis, party)


async def live_party(store, auth, row):
    basis, parties, _ = await source(store, auth.event)
    if row["rider_id"] not in parties:
        unavailable()
    return basis, parties[row["rider_id"]]


def share_scope(row):
    return {"designation": row["_id"], "version": row["version"], "payer": row["payer"], "barn_id": row["barn_id"]}


async def current_snapshot(store, row, party):
    if not party["lines"]:
        return None
    return await one(store, SHARES, {**share_scope(row), "_id": row["current"]})


async def assigned(store, user, identity):
    barn = resolve_barn_id(user)
    row = await one(store, PARTIES, {"_id": identity, "barn_id": barn, "payer": user["id"]})
    auth = Authority(store, barn)
    await auth.party(row["event_id"], row["rider_id"])
    return auth, row


async def review_view(store, row, current, recoverable=False):
    now = datetime.now(timezone.utc)
    expired = bool(current and expired_at(current, now))
    if expired:
        current = None  # an expired estimate is history only: it can't be answered
    cursor = store[SHARES].find(share_scope(row)).sort("sequence", 1)
    history = [public_snapshot(s, now, live=s["_id"] == row.get("current"))
               async for s in cursor if not current or s["_id"] != current["_id"] or s["responded_at"]]
    result = {"current": public_snapshot(current, now) if current else None, "history": history}
    if recoverable:
        result["can_recover_current"] = True
    if expired:  # still the assignment's current share, which is what send_again replaces
        result["can_send_again"] = True
    return result


async def review(db, user, identity):
    async def read(store):
        auth, row = await assigned(store, user, identity)
        await require_payer(auth, row, user["id"], {"active"})
        _, party = await live_party(store, auth, row)
        if not continuous(row, auth.event, party):
            return await review_view(store, row, None, recoverable=bool(party["lines"]))
        return await review_view(store, row, await current_snapshot(store, row, party))
    return await transaction(db, read)


async def command(db, user, op, body, *, identity=None, event=None, rider=None):
    uid = user["id"]
    rid = te.request_id_of(body.get("request_id"))
    request = {"barn_id": resolve_barn_id(user), "actor": uid, "request": rid}
    payload = te._digest([op, identity, event, rider, body])
    try:
        await indexes(db)
    except PyMongoError:
        raise HTTPException(503, RETRY_GUIDANCE) from None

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
            if op in {"respond", "recover"}:
                _, party = await live_party(store, auth, row)
                if (row["status"] != "active" or not continuous(row, auth.event, party)
                        or row.get("current") != receipt["estimate_version"]):
                    changed()
                saved = await current_snapshot(store, row, party)
                if op == "recover":
                    if saved["responded_at"]:
                        changed()
                    return await review_view(store, row, saved)
                return public_snapshot(saved)
            return receipt["result"]
        # Planning commands and Training source transitions serialize on this event.
        await store[te.EVENTS].update_one({"_id": auth.event["_id"]}, {"$inc": {"estimate_review_revision": 1}})
        if op in {"nominate", "withdraw", "end"}:
            result = await designate(store, auth, row, uid, op, body)
        elif op == "send_again":
            result = await send_again(store, auth, row, uid, body)
        elif op == "accept":
            if te._version(body) != row["version"] or row["status"] != "pending":
                changed()
            if body.get("accept") is not True:
                raise HTTPException(422, "Explicitly accept the assignment.")
            row["status"] = "active"
            await store[PARTIES].update_one({"_id": identity}, {"$set": {"status": "active", "accepted_at": te._now()}})
            basis, party = await live_party(store, auth, row)
            await share(store, row, auth.event, basis, party)
            result = summary(row)
        else:
            if row["status"] != "active" or row["version"] != te._version({"version": body.get("designation_version")}):
                changed()
            basis, party = await live_party(store, auth, row)
            if op == "recover":
                previous = await store[SHARES].find_one(share_scope(row), {"_id": 1}, sort=[("sequence", -1)])
                if (not party["lines"] or continuous(row, auth.event, party)
                        or "previous_estimate_version" not in body
                        or body["previous_estimate_version"] != (previous["_id"] if previous else None)):
                    changed()
                snap = await share(store, row, auth.event, basis, party)
                # The answer reads the row as its retry will: the new share is now current.
                result = await review_view(store, {**row, "current": snap["_id"]}, snap)
            else:
                if not continuous(row, auth.event, party):
                    changed()
                snap = await current_snapshot(store, row, party)
                if not snap or snap["estimate_version"] != body.get("estimate_version") or snap["responded_at"]:
                    changed()
                if expired_at(snap):
                    raise HTTPException(409, EXPIRED)
                decision = body.get("decision")
                if decision not in ("reviewed_for_planning", "declined"):
                    raise HTTPException(422, "Choose a planning response.")
                response = {"state": decision, "responded_at": te._now()}
                if (await store[SHARES].update_one(unanswered(snap["_id"]), {"$set": response})).matched_count != 1:
                    changed()
                result = public_snapshot({**snap, **response})
        await auth.lock()
        receipt_data = {"estimate_version": snap["estimate_version"]} if op in {"respond", "recover"} else {"result": result}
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


async def may_send_again(auth, row, uid):
    """A nominator whose own nomination names the accepted payer, while the estimate has lines (no fingerprint without)."""
    return (row["status"] == "active" and row.get("fingerprint")
            and any(v["by"] == uid and v["to"] == row["payer"] for v in row["votes"])
            and await visible_status(auth, row) == "active")


async def send_again(store, auth, row, uid, body):
    """A fresh share of the current estimate, for the same payer, only while the last one expired unanswered."""
    if te._version(body) != row["version"] or row["status"] != "active" or not row.get("current"):
        changed()
    if not await may_send_again(auth, row, uid):
        unavailable()
    previous = await one(store, SHARES, {**share_scope(row), "_id": row["current"]})
    when = expired_at(previous)
    if not when:
        changed()
    if "expired_at" not in previous:
        if (await store[SHARES].update_one(unanswered(previous["_id"]), {"$set": {"expired_at": when}})).matched_count != 1:
            changed()
    basis, party = await live_party(store, auth, row)
    if not party["lines"]:
        changed()
    await share(store, row, auth.event, basis, party)
    return summary(row)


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
        elif not auth.adult_party:
            known, _ = await known_choices(auth, uid)
            if not any(person["id"] == target for person, _ in known):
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
            yield {"event_id": event, "rider_id": rider["id"], **party_label(auth)}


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


async def _to_say(db, share_id, uid):
    """What this sender's notice says, read now: its names, and whether they could still send the estimate again. A
    sender who couldn't (another nomination or the assignment ended, or no lines are left) is still told it expired.
    None, and they are not told, once they may no longer choose this rider's payer (their link, consent, membership or
    account ended), while the rider's notices don't go to them (safeguarding.guardian_notice_exceptions), or once a newer
    estimate took this one's place."""
    from core.safeguarding import guardian_notice_exceptions

    async def read(store):
        share_row = await store[SHARES].find_one({"_id": share_id}, {"designation": 1})
        row = await store[PARTIES].find_one({"_id": share_row["designation"]})
        if not row or row.get("current") not in (None, share_id):
            return None
        auth = Authority(store, row["barn_id"])
        try:
            await auth.party(row["event_id"], row["rider_id"])
            await auth.proof(uid, nominator=True)
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
            return None
        if uid in await guardian_notice_exceptions(store, auth.student.get("id")):
            return None
        again = row.get("current") == share_id and await may_send_again(auth, row, uid)
        return {"barn_id": row["barn_id"], "again": bool(again), **party_label(auth)}
    return await transaction(db, read)


async def _expire(db, designation, share_id, now):
    async def write(store):
        row = await store[PARTIES].find_one({"_id": designation, "status": "active", "current": share_id})
        snap = await store[SHARES].find_one({**share_scope(row), "_id": share_id}) if row else None
        when = expired_at(snap, now)
        if not when or "expired_at" in snap:
            return "conflict"  # answered, sent again or ended since the page was read
        # As a planning command does: serialize on the event (a recover, a source change, an end or a withdrawal
        # writes it too), so none of them commits alongside this expiry.
        if (await store[te.EVENTS].update_one({"barn_id": row["barn_id"], "id": row["event_id"]},
                                               {"$inc": {"estimate_review_revision": 1}})).matched_count != 1:
            return "conflict"
        # Never the payer: an adult who named themselves sees it expired and is not told.
        owed = [{"user_id": v["by"]} for v in row["votes"] if v["to"] == row["payer"] != v["by"]]
        if (await store[SHARES].update_one(unanswered(share_id), {"$set": {"expired_at": when, NOTICES_OWED: owed}})
                ).matched_count != 1:
            return "conflict"
        return "expired"
    return await transaction(db, write)


def _notice(share, uid, say, at):
    return {
        "id": f"event-estimate-expired-{share['_id']}-{uid}",
        "user_id": uid,
        "barn_id": say["barn_id"],
        "event_id": share["_id"],
        "event_type": "event_estimate.expired",
        "category": "training",
        "title": "Estimate Expired",
        "summary": f"The estimate for {say['rider_name']} at {say['event_title']} expired after 30 days with no answer."
                   + (SEND_AGAIN if say["again"] else ""),
        "link": "/estimate-reviews",
        "link_label": "Open Estimate Reviews",
        "task_id": None,
        "subject_horse_ids": [],
        "occurred_at": share.get("expired_at") or at,
        "read_at": None,
        "created_at": at,
    }


async def _email(db, notice, again):
    """Email the notice's reader the words it was stored with, by the rules every email follows; whether they can send
    the estimate again is said as it is now, not as it was stored. Returns the outcome its claim keeps: "held" when
    nobody may be emailed, "error" only when the provider refused it."""
    import email_look
    import mailer
    from core.minor_communication import CHANNEL_EMAIL, resolve_delivery_recipients
    # email_enabled alone decides. Saved email rules name task events only, so asking them would email nobody.
    resolution = await resolve_delivery_recipients(
        db, channel=CHANNEL_EMAIL, recipient_user_ids=[notice["user_id"]], source={"kind": "event_estimate_share", "id": notice["event_id"]},
        actor_user={"id": None, "barn_id": notice["barn_id"], "role": "system"}, off_switches=("email_enabled",))
    # The stored row also names the barn, for a reader whose home barn is another (core/in_app_notices).
    notice = {**notice, **(await db.notifications.find_one({"_id": notice["id"]}, {"_id": 0, "title": 1, "summary": 1}) or {})}
    summary_now = notice["summary"].removesuffix(SEND_AGAIN) + (SEND_AGAIN if again else "")
    text, shown = f"{summary_now}\n\n", html.escape(summary_now)
    if app_base_url():
        link = app_base_url() + notice["link"]
        text += f"{notice['link_label']}: {link}\n\n"
        body = email_look.message(f'<p>{shown}</p><p><a href="{html.escape(link)}">{notice["link_label"]}</a></p>'
                                  "<p>— EquineSync</p>")
    else:
        body = email_look.message(f"<p>{shown}</p><p>— EquineSync</p>")
    statuses = []
    for delivery in resolution["deliveries"]:
        result = await mailer.send(
            to=delivery["address"], subject=f"EquineSync · {notice['title']}", text=text + "— EquineSync", html=body,
            preserve_ambiguity=True)  # a timeout after the provider took it is "unknown", never "error"
        statuses.append((result or {}).get("status") or "unknown")
    if not statuses:
        return "held"
    return next((status for status in statuses if status != "error"), "error")


async def _emailed(db, notice, again):
    """Email one expiry notice at most once. True when nothing more is to be sent: it went, it may have gone, nobody may
    be emailed, or the provider refused it EMAIL_ATTEMPTS times.

    The claim comes first and is keyed on the notice, so two passes never both send. A refused email gives its claim
    back for the next pass. A claim with no outcome is another pass still sending; once it is older than
    EMAIL_CLAIM_LOST that pass died, perhaps after sending, so the email is never sent again."""
    rows, now = db[EXPIRY_EMAILS], datetime.now(timezone.utc)  # the claim's own time, not the sweep's
    key, claim = {"_id": notice["id"]}, {"claimed_at": now.isoformat(), "outcome": None}
    try:
        await rows.insert_one({**key, **claim, "barn_id": notice["barn_id"], "attempts": 1})
    except DuplicateKeyError:
        taken = await rows.update_one({**key, "outcome": "error", "attempts": {"$lt": EMAIL_ATTEMPTS}},
                                      {"$set": claim, "$inc": {"attempts": 1}})
        if not taken.modified_count:
            held = await rows.find_one(key)
            if held["outcome"] is not None:
                return True
            if now - _instant(held["claimed_at"]) < EMAIL_CLAIM_LOST:
                return False
            await rows.update_one({**key, "outcome": None, "claimed_at": held["claimed_at"]}, {"$set": {"outcome": "unknown"}})
            return True
    try:
        outcome = await _email(db, notice, again)
    except Exception:  # before the email was handed over: the mailer answers a failed send, it never raises
        await rows.update_one({**key, **claim}, {"$set": {"outcome": "error"}})
        raise
    await rows.update_one({**key, **claim}, {"$set": {"outcome": outcome}})
    return outcome != "error"


async def send_owed(db, share_id, *, at):
    """Write each notice still owed on one share, once (keyed on the share and the reader), email it once, then pull
    it. One whose reader may no longer be told (``_to_say``) is pulled untold. False when one is left owed."""
    from core import in_app_notices  # C47: the one in-app notice writer
    snap = await db[SHARES].find_one({"_id": share_id}, {"_id": 1, "expired_at": 1, NOTICES_OWED: 1})
    sent = True
    for uid in [owed["user_id"] for owed in (snap or {}).get(NOTICES_OWED) or []]:
        try:
            say = await _to_say(db, share_id, uid)
            if say:
                notice = _notice(snap, uid, say, at)
                await in_app_notices.update_one(db, {"_id": notice["id"]}, {"$setOnInsert": notice}, upsert=True)
                if not await _emailed(db, notice, say["again"]):
                    sent = False
                    continue
            await db[SHARES].update_one({"_id": share_id}, {"$pull": {NOTICES_OWED: {"user_id": uid}}})
        except Exception:
            logger.exception("estimate %s: an expiry notice was not finished; it is retried", share_id)
            sent = False
    return sent


def due(now):
    """The unanswered shares shared 30 days ago or more that no pass has settled. ``shared_at`` is always a UTC ISO
    time (training_events._now), so the string order is the time order; expired_at decides each one exactly."""
    return {"state": "shared", "responded_at": None, "expired_at": {"$exists": False}, NOT_CURRENT: {"$exists": False},
            "shared_at": {"$lte": (now - EXPIRES_AFTER).isoformat()}}


async def expire_unanswered(db, *, now=None, limit=5000):
    """One pass: each assignment's current estimate that expired unanswered is recorded expired, and its senders are
    told. Notices still owed from an earlier pass are resent first. Outcome -> count; a no-op unless both switches
    are on. Reads the ones ``due``, oldest first: each one read leaves that set (expired, or marked as no assignment's
    current), so a pass never rereads the same ones. One that fails is retried by the next pass, never stopping the rest."""
    if not enabled():
        return {}
    await indexes(db)
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    at = now.isoformat()
    counts = Counter()

    async def settle(share_id):
        try:
            told = await send_owed(db, share_id, at=at)
        except Exception:
            logger.exception("estimate %s: its expiry notices could not be read; they are retried", share_id)
            told = False
        if not told:
            counts["notice_pending"] += 1

    async for snap in db[SHARES].find({NOTICES_OWED + ".user_id": {"$exists": True}}, {"_id": 1}).limit(limit):
        await settle(snap["_id"])

    candidates = await db[SHARES].find(due(now), {"_id": 1, "state": 1, "responded_at": 1, "shared_at": 1}
                                       ).sort("shared_at", 1).limit(limit).to_list(limit)
    for snap in candidates:
        try:
            holder = await db[PARTIES].find_one({"current": snap["_id"]}, {"_id": 1, "status": 1})
            if holder is None:
                await db[SHARES].update_one({**unanswered(snap["_id"]), NOT_CURRENT: {"$exists": False}},
                                            {"$set": {NOT_CURRENT: at}})
                continue
            if holder["status"] != "active" or not expired_at(snap, now):
                continue
            outcome = await _expire(db, holder["_id"], snap["_id"], now)
        except Exception:
            logger.exception("estimate %s: expiry not recorded; it is retried", snap["_id"])
            outcome = "error"
        counts[outcome] += 1
        if outcome == "expired":
            await settle(snap["_id"])
    return dict(counts)
