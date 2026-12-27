"""O1 horse week: "How was Juniper's week?" (FF-38-R011, Owner package).

Behind ``AI_FEATURES=assistant_horse_week``; the subject is one horse id. Only a
horse owner, about a horse they own (the owner-updates rule), with paid coverage
(founder B26c and B26d, which correct B26: their own paid owner plan, or a paid
barn or trainer plan at the horse's barn; see paid_coverage) may ask.

It reads only what the owner already sees, for the last seven barn days:
training sessions shared with owners (the owner projection), published
owner-facing updates, the owner-safe health sections the horse ledger's owner
summary shows (vet visit titles, active medications, open injuries, wellness
status without any score), and horse documents (title, kind and dates only;
the files are not read). Founder B25: such records may be summarised, and every
summary carries a notice that it does not interpret the vet and is not medical
advice; a point drawn from one is marked so the page says so beside it.
Diagnosis, treatment and health scores stay reserved (FF-38-R009).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from core.ai_cited_summaries import KEPT, Spec, fail
from core.ai_features import ASSISTANT_HORSE_WEEK
from core.ai_minor_names import barn_minor_names, day, redactor, scrub
from core.barn_scope import role_of
from core.retained_archive import not_archived

FEATURE = ASSISTANT_HORSE_WEEK
ROLES = frozenset({"horse_owner"})
DAYS = 7
# Founder B26c (27 Oct 2026, corrects B26): "Owners on either paid owner tier, plus
# owners whose barn is on a paid barn plan. Free owners at a free barn don't get it."
OWNER_TIERS = frozenset({"individual_owner", "private_owner_plus"})
# B26d (27 Oct 2026, refines B26c): paid trainer plans count too, "so an owner invited by
# a paying trainer is covered the same way as one invited by a paying barn". The paid
# plans that host owners' workspaces (core/entitlements.customer_type_for_plan: facility,
# trainer, enterprise, community); provider plans stay out, providers host no owners.
# Since #708 a trainer plan is billed to the trainer's private workspace, so it covers the
# owners hosted there. Founder B26e (28 Oct 2026): "Only owners hosted in the trainer's own
# workspace are covered"; an owner a paying trainer invited into a free facility is not.
HOST_TIERS = frozenset({"starter_barn", "advanced_barn", "elite_barn", "enterprise", "community_program",
                        "trainer_no_lesson", "trainer_lesson_15", "trainer_lesson_50"})
CAP = 10
HEALTH_KINDS = frozenset({"vet_record", "medication", "injury", "wellness", "horse_document"})
NOTICE = ("This summary only restates your horse's records. It does not interpret your vet's or any provider's "
          "records and is not medical advice for your horse. Ask your vet about anything health-related.")


async def _owner_plan(db, user):
    from core.entitlements import is_entitlement_active_status, is_user_row_status_active, normalize_plan_code
    plan = normalize_plan_code(user.get("subscription_plan_code") or user.get("membership_tier"))
    if plan in OWNER_TIERS and is_user_row_status_active(user.get("subscription_status")):
        return plan
    rows = await db.subscriptions.find({"owner_user_id": user.get("id"), "plan_tier_code": {"$in": sorted(OWNER_TIERS)}},
                                       {"_id": 0}).to_list(20)
    from core.comped_plans import held_rows
    rows = await held_rows(db, rows)  # a comp counts only while its workspace holds it
    rows.sort(key=lambda r: str(r.get("updated_at") or r.get("created_at") or ""), reverse=True)
    # Any active owner-plan row counts (as core/provider_entitlements does): a newer
    # cancelled row for one plan does not hide another plan that is still paid.
    return next((r.get("plan_tier_code") for r in rows if is_entitlement_active_status(r.get("status"))), None)


async def _barn_plan(db, user):
    """The paid barn or trainer plan at the reader's active barn, which holds every horse they may ask about (_owned)."""
    from core.entitlements import is_entitlement_active_row, normalize_plan_code
    from core.store_subscriptions import current_subscription_for_barn
    from core.tenancy import resolve_barn_id
    barn = await db.barns.find_one({"id": resolve_barn_id(user)}, {"_id": 0, "subscription_id": 1})
    sub = await current_subscription_for_barn(db, barn)
    plan = normalize_plan_code((sub or {}).get("plan_tier_code"))
    # A barn or trainer plan can be a free period: the row is asked, its end included (PR C).
    if plan in HOST_TIERS and is_entitlement_active_row(sub):
        return plan
    return None


async def paid_coverage(db, user):
    return await _owner_plan(db, user) or await _barn_plan(db, user)


async def actor(db, user):
    from core.ai_workflows import current_actor
    reader = await current_actor(db, user)
    if role_of(reader) not in ROLES:
        fail("The horse week summary is for the horse's owner.", 403)
    if not await paid_coverage(db, reader):
        fail("The horse week summary comes with a paid owner plan, or a paid barn or trainer plan.", 403)
    return reader


def _owned(reader, horse_id):
    from core.leasee_grants import owner_clause
    from core.tenancy import barn_filter
    # The horse ledger's owner rule, which guards the health sections read here.
    # The FD-27 fence never reaches an owner.
    return barn_filter(reader, {"id": horse_id, **owner_clause(reader["id"])})


async def _minor_filter(db, reader) -> bool:
    from core import owner_update_readers
    return owner_update_readers.in_effect() and await owner_update_readers.is_minor_reader(db, reader)


def _kept(current) -> dict:
    """G-113: the published updates a week holds, by id, so a later read can check their authors."""
    return {"update_ids": sorted(row["id"].split(":", 1)[1] for row in current["sources"] if row.get("kind") == "owner_update")}


async def _held_from_reader(db, reader, stored, cache) -> bool:
    """G-113: a stored week holds an update whose author a guardian's contact restriction now keeps from this minor
    reader, read now whether or not C47 is on. A week stored without its update ids, or holding an update no longer
    found, is stale for a minor any active restriction protects. A failed read is stale. ``cache`` is shared by the
    weeks of one listing: the reader is resolved as a minor once."""
    from core import minor_contact_restrictions
    from core import owner_update_readers
    try:
        if ("minor", reader.get("id")) not in cache:
            cache[("minor", reader.get("id"))] = await owner_update_readers.minor_row(db, reader)
        minor = cache[("minor", reader.get("id"))]
        if minor is None or not minor.get("student_profile_id"):
            return False
        ids = (stored.get(KEPT) or {}).get("update_ids")
        found = await db.owner_updates.find({"id": {"$in": list(ids)}}, {"_id": 0, "id": 1, "barn_id": 1, "author_user_id": 1}
                                            ).to_list(len(ids)) if ids else []
        if ids is None or len(found) < len(set(ids)):
            return bool(await minor_contact_restrictions.active_for_students(db, [minor["student_profile_id"]]))
        for doc in found:
            if await owner_update_readers.author_restricted(db, minor, doc, "author_user_id", cache):
                return True
        return False
    except Exception:  # noqa: BLE001 - an unknown restriction leaves the stored week unserved
        return True


async def sources(db, reader, horse_id):
    from core.barn_clock import barn_zone
    from core.tenancy import barn_filter, resolve_barn_id
    from core.training_projection import owner_training_summary

    horse = await db.horses.find_one(_owned(reader, horse_id), {"_id": 0})
    if not horse:
        fail("Horse not found.", 404)
    # The owner is not barn staff: no young rider's name is sent (package minors rule).
    clean = redactor(await barn_minor_names(db, reader))
    name = horse.get("barn_name") or horse.get("name") or "Your horse"
    zone = await barn_zone(db, resolve_barn_id(reader))
    today = datetime.now(timezone.utc).astimezone(zone).date()
    first = (today - timedelta(days=DAYS - 1)).isoformat()
    since = datetime.combine(today - timedelta(days=DAYS - 1), datetime.min.time(), zone).astimezone(timezone.utc).isoformat()
    rows, omitted = [], 0

    def take(found):
        nonlocal omitted
        omitted += max(0, len(found) - CAP)
        return found[:CAP]

    last = today.isoformat()  # booked, future-dated records are not "this week"
    training = await db.training.find(barn_filter(reader, {"horse_id": horse["id"], "owner_visible": True,
                                                          "date": {"$gte": first, "$lte": last}}), {"_id": 0}).sort([("date", -1), ("id", 1)]).to_list(100)
    for row in take([r for r in training if not (r.get("cancelled") or r.get("status") == "cancelled")]):
        shared = owner_training_summary(row, horse)
        rows.append({"id": "training:" + row["id"], "kind": "shared_training", "label": clean(f"Training {day(shared.get('date'))}", 120),
                     "values": {key: clean(shared.get(key), 500) for key in ("date", "discipline", "exercises", "homework", "trainer_name")
                                if shared.get(key) not in (None, "")}, "as_of": shared.get("shared_at")})

    updates = await db.owner_updates.find(barn_filter(reader, {"horse_id": horse["id"], "status": "published", "visibility": "owner_facing",
                                                              "published_at": {"$gte": since}}), {"_id": 0}).sort([("published_at", -1), ("id", 1)]).to_list(100)
    from core import owner_update_readers
    # C47 row 13 and G-113: a minor's summary uses only the updates the app shows them, a contact restriction included
    # whether or not C47 is on.
    minor = await owner_update_readers.minor_row(db, reader)
    if minor is not None:
        updates = await owner_update_readers.visible_to_minor(db, updates, author_field="author_user_id", kind="ai_week",
                                                              barn_id=horse.get("barn_id"), minor=minor)
    from core import ownership_period   # FF-31-R009 (F5a-1, founder 3e-3): not the previous owner's billing or incident notes
    updates = await ownership_period.owner_updates_readable(db, updates, reader_ids=[reader["id"]])
    from core import owner_update_publication as publication   # FF-11-R005, FF11-1: only updates published to them
    proof: dict = {}
    updates = [row for row in updates if await publication.reaches(db, row, [reader["id"]], proof)]
    for row in take(updates):
        rows.append({"id": "update:" + row["id"], "kind": "owner_update", "label": clean(f"Update {day(row.get('published_at'))}", 120),
                     "values": {"kind": clean(row.get("kind"), 50), "body": clean(row.get("body"), 1500), "published_at": row.get("published_at")},
                     "as_of": row.get("published_at")})

    # The horse ledger owner summary's health sections (owner-safe fields), within the week where dated.
    from core.tenancy import current_barn_rows   # the current barn's rows: after a move the old barn keeps its originals
    here = current_barn_rows(horse)
    # FF-06-R008-A condition 2: current values only, and no entry marked as entered in error, a duplicate or on the
    # wrong horse. A correction's history and reasons never reach the model (only the fields below are read).
    from core.clinical_corrections import NOT_MARKED
    # G-071 (core/shared_visit_records): a visit for several horses is listed for each of them, and its title is the
    # whole visit's, so where another family's horse is on it the summary reads "Vet visit".
    from core import shared_visit_records as svr
    vets = await db.vet_records.find(not_archived({**svr.listing_every_horse(here), **NOT_MARKED, "date": {"$gte": first, "$lte": last}}), {"_id": 0}).sort([("date", -1), ("id", 1)]).to_list(100)
    mine = await svr.own_horses_on(db, reader, vets, horse.get("barn_id")) | {horse["id"]}
    vets = svr.for_readers(vets, mine, svr.VET, prefer=horse["id"])
    for row in take(vets):
        rows.append({"id": "vet:" + row["id"], "kind": "vet_record", "label": clean(f"Vet record {day(row.get('date'))}", 120),
                     "values": {"title": clean(row.get("title"), 200), "date": row.get("date")}, "as_of": row.get("date")})
    meds = await db.medications.find(not_archived({**here, "active": {"$ne": False}}), {"_id": 0}).sort([("name", 1), ("id", 1)]).to_list(100)
    for row in take(meds):
        rows.append({"id": "medication:" + row["id"], "kind": "medication", "label": clean(f"Medication: {row.get('name') or 'recorded'}", 120),
                     "values": {"name": clean(row.get("name"), 120), "dosage": clean(row.get("dosage"), 120),
                                "frequency": clean(row.get("frequency"), 120)}, "as_of": row.get("updated_at")})
    injuries = await db.injuries.find(not_archived({**here, **NOT_MARKED, "status": {"$ne": "resolved"}}), {"_id": 0}).sort([("id", 1)]).to_list(100)
    for row in take(injuries):
        rows.append({"id": "injury:" + row["id"], "kind": "injury", "label": clean(f"Injury: {row.get('title') or 'recorded'}", 120),
                     "values": {"title": clean(row.get("title"), 200), "status": clean(row.get("status"), 50)}, "as_of": row.get("updated_at")})
    wellness = await db.wellness.find(not_archived({**here, "created_at": {"$gte": since}}), {"_id": 0}).sort([("created_at", -1), ("id", 1)]).to_list(100)
    for row in take(wellness):
        # No score: a number that reads like a health score never reaches the AI.
        rows.append({"id": "wellness:" + row["id"], "kind": "wellness", "label": clean(f"Wellness check {day(row.get('created_at'))}", 120),
                     "values": {"status": clean(row.get("status"), 50), "summary": clean(row.get("summary"), 500)}, "as_of": row.get("created_at")})

    from core import horse_documents as hdocs
    # The documents the owner's list shows (core/horse_documents.list_for_horse), added this week.
    documents = await hdocs._coll(db).find({"horse_id": horse["id"], "archived_at": {"$exists": False},
                                            "status": {"$in": list(hdocs.LISTED_STATUSES)}, "created_at": {"$gte": since}},
                                           {"_id": 0}).sort([("created_at", -1), ("id", 1)]).to_list(100)
    for row in take(documents):
        # The document's description only; the file itself is not read. Who issued it stays out: that is a name someone
        # typed, often a vet's the model could not read, and it does not go back to the model.
        rows.append({"id": "document:" + row["id"], "kind": "horse_document", "label": clean(f"Document: {row.get('title') or row.get('kind') or 'added'}", 120),
                     "values": {"title": clean(row.get("title"), 200), "kind": clean(row.get("kind"), 60),
                                "issued_at": row.get("issued_at"), "expires_at": row.get("expires_at")}, "as_of": row.get("created_at")})

    scope = {"horse_id": horse["id"], "horse": name, "from": first, "to": today.isoformat(), "days": DAYS}
    return {"scope": scrub(scope, clean), "sources": [scrub(row, clean) for row in rows], "omitted": omitted}


SPEC = Spec(
    kind="horse-week", feature=FEATURE, label="Your horse's week", actor=actor, sources=sources, subject=True,
    notice=NOTICE, sensitive_kinds=HEALTH_KINDS, reader_filtered=_minor_filter, keep=_kept, stale_for=_held_from_reader,
    # FF-11-R005, FF11-1: a week built before updates were limited to the readers they were published to may hold
    # another reader's update, so it is stale and the next ask rebuilds it. G-071: so is a week built before a vet
    # visit for several horses read "Vet visit" for a reader who may not read every horse on it: it may hold the
    # whole visit's title.
    source_rule="g071-shared-visits-held",
    prompt=("Write a short, plain-language summary for the owner of how the horse's week went, from the separately "
            "identified records: shared training, published updates, vet visits, medications, injuries, wellness "
            "checks and documents. For any vet, provider, medication, injury or wellness record, restate only what "
            "the record says: do not interpret it, diagnose, suggest treatment, or give any opinion on the horse's "
            "health. If there are few records, say so instead of filling gaps."),
)
