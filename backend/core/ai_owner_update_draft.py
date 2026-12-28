"""T3 owner update draft from the week's shared training (FF-38-R011, Trainer package).

Behind ``AI_FEATURES=assistant_owner_update``; the subject is one horse id. Founder B20
(27 Oct 2026, docs/AI_ASSISTANT_PACKAGES.md): a plain-language owner update drafted from
the trainer's owner-visible training logs for that horse, each sentence citing a log.

* Who: a trainer who may author owner updates (``owner_update:create``), for a horse they
  may read, from sessions they taught or teach as a covering trainer (the T1 rule).
* Sources: only sessions marked owner-visible, from the last seven barn-local days up to
  today, and only the fields the owner already sees on the shared ledger
  (core/training_projection.owner_training_summary: date, discipline, exercises,
  homework, trainer). Lessons carry no owner-visible mark, so none are read. Names of
  riders in the barn not known to be adults become "the rider" (the update is for the
  owner, who is not barn staff).
* It writes nothing. The trainer copies the cited points into the existing owner update
  composer and saves a draft there; sensitive updates still need a second approver
  (routes/owner_updates.py, unchanged), and publishing is the existing button.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from core.ai_cited_summaries import Spec, fail
from core.ai_features import ASSISTANT_OWNER_UPDATE
from core.ai_minor_names import barn_minor_names, day, horse_name_sent, redactor, scrub
from core.barn_scope import role_of

FEATURE = ASSISTANT_OWNER_UPDATE
ROLES = frozenset({"trainer"})
DAYS = 7
CAP = 30
READ = 500
SHARED = ("date", "discipline", "exercises", "homework", "trainer_name")


async def actor(db, user):
    from core.ai_workflows import current_actor
    from core.permissions import has_capability
    reader = await current_actor(db, user)
    if role_of(reader) not in ROLES or not has_capability(reader, "owner_update:create"):
        fail("Owner update drafts are for trainers who write owner updates.", 403)
    return reader


async def sources(db, reader, horse_id):
    from core import barn_grants
    from core.barn_clock import barn_zone
    from core.horse_scope import horse_read_filter
    from core.tenancy import barn_filter, resolve_barn_id
    from core.training_projection import owner_training_summary

    horse = await db.horses.find_one(horse_read_filter(reader, {"id": horse_id}), {"_id": 0, "id": 1, "name": 1, "barn_name": 1})
    if not horse:
        fail("Horse not found.", 404)
    clean = redactor(await barn_minor_names(db, reader))
    name = horse.get("barn_name") or horse.get("name") or "The horse"
    zone = await barn_zone(db, resolve_barn_id(reader))
    today = datetime.now(timezone.utc).astimezone(zone).date()
    first = (today - timedelta(days=DAYS - 1)).isoformat()
    teachers = {reader["id"], *await barn_grants.cover_grantor_ids(db, reader)}
    # owner_visible shares a session with the owner of its horse_id (every owner ledger reads by horse_id),
    # so only those rows; a row whose work another horse did as substitute does not describe this horse.
    # One horse's shared sessions in one week is a small set; who taught each is checked here.
    query = barn_filter(reader, {"horse_id": horse["id"], "owner_visible": True,
                                 "date": {"$gte": first, "$lt": (today + timedelta(days=1)).isoformat()}})
    read = await db.training.find(query, {"_id": 0}).sort([("date", -1), ("id", 1)]).to_list(READ + 1)
    found = [row for row in read[:READ]
             if row.get("owner_visible") is True and row.get("substitute_horse_id") in (None, "", horse["id"])
             and (row.get("trainer_id") in teachers or row.get("trainer_user_id") in teachers)
             and not (row.get("cancelled") or row.get("status") == "cancelled")]
    rows = []
    for row in found[:CAP]:
        shared = owner_training_summary(row, horse)
        rows.append({"id": "training:" + row["id"], "kind": "shared_training",
                     "label": clean(f"Training {day(shared.get('date'))}", 120),
                     "values": {key: clean(shared.get(key), 500) for key in SHARED if shared.get(key) not in (None, "")},
                     "as_of": row.get("owner_shared_at") or row.get("created_at")})
    scope = {"horse_id": horse["id"], "horse": horse_name_sent(name, clean), "from": first, "to": today.isoformat(), "days": DAYS}
    # Rows past the read bound are counted as left out too, so the summary never looks complete when it is not.
    omitted = max(0, len(found) - CAP) + max(0, len(read) - READ)
    return {"scope": scrub(scope, clean), "sources": [scrub(row, clean) for row in rows], "omitted": omitted}


SPEC = Spec(
    kind="owner-update", feature=FEATURE, label="Owner update draft", actor=actor, sources=sources, subject=True,
    notice="A draft from the training you shared with the owner this week. Read it, edit it, and save it as a draft update yourself.",
    prompt=("Draft a short, warm, plain-language update for the horse's owner about this week's training, from the "
            "separately identified shared training logs. Each point is one or two sentences the trainer could send, and "
            "cites the logs it draws on. Describe only what the logs say: no opinion on the horse's health or soundness, "
            "no promises, and nothing that is not in a log. If there are few logs, say so plainly."),
)
