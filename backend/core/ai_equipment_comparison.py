"""Optional AI equipment comparison while building a tack setup (FF-25-R007), a private draft.

Behind ``FACILITY_FEATURES=equipment_comparison`` (and ``tack_setups``, where it is
used); generation also needs the AI provider.

QR-113 (accepted): find and compare authorized equipment while building a setup,
with reasons, location, condition and loan status; a human verifies fit; no
reservation or order authority.

* Who: the people who keep a horse's setups (tack_setups.may_manage_horse) and
  may use AI drafts: barn management, the horse's trainer, its owner.
* Which items: barn staff see current barn property and their own client items;
  anyone else sees only the items they own or keep (as core/tack_loans does), so
  the barn's inventory stays staff-only (core/barn_scope.py). Another client's
  tack is never offered, and retired items are left out.
* What the model sees: each item's name, category, condition, location and notes,
  and its loan status (on loan and when it is due back, out of service, waiting
  for a review after a return). It never sees who holds an item.
* What comes back: points comparing the selected items for the stated need, each
  citing the items it compares; a point citing nothing selected is dropped and
  counted. Location, condition and loan status shown beside a point are the
  server's current record, not the model's words.
* It reserves nothing, orders nothing and changes no setup: the person checks fit.
"""
from __future__ import annotations

import hashlib
import json

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from core.ai_minor_names import barn_minor_names, horse_name_sent, redactor, shorten, withheld_fields
from core.ai_workflows import current_actor
from core.tenancy import resolve_barn_id

FEATURE = "equipment_comparison"
SCHEMA = "equipment-comparison:v1"
SOURCE_TYPE = "equipment_comparison"
OUTPUT = "private_equipment_comparison"
CONTEXT_KEY = "equipment_comparison_context"
PRIVATE = {"Cache-Control": "private, no-store", "Vary": "Authorization, X-Active-Barn"}
ITEM_FIELDS = ("name", "category", "condition", "location", "notes")
LEFT_OUT_CONDITIONS = {"retired"}
MAX_CANDIDATES = 500
MAX_SOURCES = 12
BOUNDARY = {"reserved": False, "ordered": False, "setup_changed": False}
# The people who keep a horse's setups (core/tack_setups.may_manage_horse) and may use AI drafts
# (routes/ai_assistant.AI_DRAFT_ALLOWED_ROLES; a parent may not).
ROLES = frozenset({"admin", "barn_owner", "barn_manager", "trainer", "horse_owner"})


def enabled() -> bool:
    from core import facility_features
    return facility_features.enabled(FEATURE) and facility_features.enabled("tack_setups")


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode()).hexdigest()


def fail(message, status=409):
    raise HTTPException(status, {"code": "equipment_comparison_unavailable", "message": message}, headers=PRIVATE)


class Prepare(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str = Field(min_length=8, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")
    horse_id: str = Field(min_length=1, max_length=128)
    source_version: str = Field(pattern=r"^[a-f0-9]{64}$")
    source_ids: list[str] = Field(min_length=1, max_length=MAX_SOURCES)
    need: str = Field(min_length=3, max_length=1000)


async def current_comparison_actor(db, user, horse_id):
    if not enabled():
        fail("Equipment comparison is not available.", 404)
    from core import tack_setups
    actor = await current_actor(db, user)
    if str(actor.get("role") or "").lower() not in ROLES:
        fail("Equipment comparison is for the people who keep a horse's setups.", 403)
    barn_id = resolve_barn_id(actor)
    if not isinstance(horse_id, str) or not await db.horses.find_one(
            {"id": horse_id, "barn_id": barn_id, "archived_at": {"$exists": False}}, {"_id": 0, "id": 1}):
        fail("Horse not found.", 404)
    if not await tack_setups.may_manage_horse(db, actor, barn_id, horse_id):
        fail("Only the people who keep this horse's setups compare equipment for it.", 403)
    return actor


def _text(value, limit=500):
    return shorten(value, limit) if isinstance(value, str) else value if isinstance(value, (int, float, bool)) or value is None else None


def _client_owner(item, profile):
    """The client who owns an item (on its record, or in its loan settings), else None."""
    own = item.get("ownership") if isinstance(item.get("ownership"), dict) else {}
    if own.get("kind") == "client":
        return (own.get("owner") or {}).get("id") or "unknown"
    if (profile or {}).get("ownership") == "client":
        return ((profile or {}).get("owner") or {}).get("id") or "unknown"
    return None


async def _offered(db, actor, barn_id):
    """Every item this person may use, each a citable source (no cap)."""
    from core import barn_scope, tack_loans
    staff = barn_scope.is_barn_staff(actor)
    uid = actor.get("id")
    items = await db.equipment_items.find({"barn_id": barn_id, "archived_at": {"$exists": False}}, {"_id": 0}).to_list(2000)
    ids = [i["id"] for i in items]
    profiles = {p["item_id"]: p for p in await db[tack_loans.PROFILES].find(
        {"barn_id": barn_id, "item_id": {"$in": ids}}, {"_id": 0, "history": 0}).to_list(2000)}
    out_on_loan = {r["item_id"]: r for r in await db[tack_loans.LOANS].find(
        {"barn_id": barn_id, "item_id": {"$in": ids}, "state": "out"}, {"_id": 0, "item_id": 1, "expected_return_at": 1}).to_list(2000)}
    review = {r["item_id"] for r in await db[tack_loans.LOANS].find(
        {"barn_id": barn_id, "item_id": {"$in": ids}, "review_pending": True}, {"_id": 0, "item_id": 1}).to_list(2000)}
    restricted = {r["target"]["id"] for r in await db.maintenance_issues.find(
        {"barn_id": barn_id, "target.kind": "equipment_item", "target.id": {"$in": ids}, "service.restricted": True},
        {"_id": 0, "target.id": 1}).to_list(2000)}
    sources = []
    for item in sorted(items, key=lambda i: (str((i.get("data") or {}).get("name") or "").lower(), i["id"])):
        data = item.get("data") or {}
        if data.get("condition") in LEFT_OUT_CONDITIONS:
            continue
        profile = profiles.get(item["id"]) or {}
        owner = _client_owner(item, profile)
        if owner is not None and owner != uid:
            continue  # another client's tack is never offered
        keeps = uid in {c.get("id") for c in profile.get("custodians") or []}
        if not staff and owner != uid and not keeps:
            continue  # the barn's inventory is staff-only; a client sees what they own or keep
        loan = out_on_loan.get(item["id"])
        status = {"on_loan": bool(loan), "due_back": (loan or {}).get("expected_return_at"),
                  "out_of_service": item["id"] in restricted, "waiting_for_review": item["id"] in review,
                  "lendable": bool(profile.get("loanable"))}
        fields = ITEM_FIELDS if staff else tuple(f for f in ITEM_FIELDS if f != "notes")  # staff notes stay with staff
        sources.append({"id": "item:" + item["id"], "kind": "equipment_item", "item_id": item["id"],
                        "label": shorten(str(data.get("name") or "Equipment item"), 120),
                        "owner": "you" if owner else "barn",
                        "values": {key: _text(data.get(key), 300) for key in fields if data.get(key) not in (None, "")},
                        "loan_status": status, "as_of": item.get("updated_at") or item.get("created_at")})
    for row in sources:
        row["sha256"] = digest(row)
    return sources


async def context(db, user, horse_id):
    """The horse and the equipment this person may use, each item a citable source."""
    actor = await current_comparison_actor(db, user, horse_id)
    barn_id = resolve_barn_id(actor)
    horse = await db.horses.find_one({"id": horse_id, "barn_id": barn_id}, {"_id": 0, "id": 1, "name": 1})
    offered = await _offered(db, actor, barn_id)
    result = {"horse": {"id": horse["id"], "name": horse.get("name")}, "sources": offered[:MAX_CANDIDATES],
              "total": len(offered), "truncated": len(offered) > MAX_CANDIDATES}
    return {**result, "source_version": digest(result)}


def _facts(source):
    """What the page shows beside a point: the current record, never the model's paraphrase."""
    values = source.get("values") or {}
    return {"item_id": source["item_id"], "name": source["label"], "condition": values.get("condition"),
            "location": values.get("location"), "loan_status": source.get("loan_status"), "owner": source.get("owner")}


def _private_projection(job: dict) -> dict:
    return {k: v for k, v in job.items() if k not in ("draft_result", "raw_result")}


class Comparisons:
    def __init__(self, db, create_job=None):
        self.db, self.create_job = db, create_job

    async def _prior(self, actor, request_id):
        identity = "ai_create_" + hashlib.sha256(json.dumps([resolve_barn_id(actor), actor["id"], request_id], separators=(",", ":")).encode()).hexdigest()
        return await self.db.ai_draft_jobs.find_one({"_id": identity, "user_id": actor["id"], "barn_id": resolve_barn_id(actor)}, {"_id": 0})

    async def prepare(self, user, body: Prepare, request):
        from routes.ai_assistant import DraftJobCreateIn, _job_projection
        actor = await current_comparison_actor(self.db, user, body.horse_id)
        prior = await self._prior(actor, body.request_id)
        if prior is not None:
            ctx = prior.get(CONTEXT_KEY) or {}
            if prior.get("source_type") != SOURCE_TYPE or ctx.get("selected_source_ids") != body.source_ids \
                    or ctx.get("horse_id") != body.horse_id or ctx.get("need_sha256") != digest(body.need):
                fail("That request id belongs to a different comparison.")
            return {"job": _private_projection(_job_projection(prior)), "request_id": body.request_id, "replayed": True}
        current = await context(self.db, user, body.horse_id)
        if body.source_version != current["source_version"]:
            fail("The equipment changed. Refresh before comparing.")
        available = {row["id"]: row for row in current["sources"]}
        if len(set(body.source_ids)) != len(body.source_ids) or any(key not in available for key in body.source_ids):
            fail("Select current equipment you may use.", 422)
        clean = redactor(await barn_minor_names(self.db, actor))
        original = {"schema": SCHEMA, "source_version": current["source_version"],
                    "horse": {"id": current["horse"]["id"], "name": horse_name_sent(current["horse"]["name"], clean)},
                    "sources": withheld_fields([available[key] for key in body.source_ids], clean), "need": clean(body.need, None),
                    "need_author": "The person building the setup; unverified"}
        text = json.dumps(original, sort_keys=True, ensure_ascii=False)
        if len(text) > 16000:
            fail("The selected equipment is too large for one comparison. Select fewer.", 422)
        metadata = {"source_version": body.source_version, "request_id": body.request_id, "horse_id": body.horse_id,
                    "selected_source_ids": body.source_ids, "need_sha256": digest(body.need), "schema": SCHEMA}
        response = await self.create_job(DraftJobCreateIn(
            idempotency_key=body.request_id, source_type=SOURCE_TYPE, requested_output=OUTPUT, source_text=text,
            prompt=("Compare the separately identified equipment items for the stated need. Every point cites the item "
                    "source IDs it compares and gives the reasons, taking condition, location and loan status into "
                    "account. Say what the person must check for fit. Do not claim an item fits, reserve or order "
                    "anything, change a setup, or name who holds an item.")),
            request, actor, comparison_context=metadata)
        await current_comparison_actor(self.db, user, body.horse_id)
        if isinstance(response, dict) and isinstance(response.get("job"), dict):
            response = {**response, "job": _private_projection(response["job"])}
        return {**response, "request_id": body.request_id}

    async def load(self, user, job_id):
        actor = await current_actor(self.db, user)
        job = await self.db.ai_draft_jobs.find_one({"id": job_id, "user_id": actor["id"], "barn_id": resolve_barn_id(actor),
                                                    "source_type": SOURCE_TYPE}, {"_id": 0})
        if not job or job.get("deleted_at"):
            fail("Comparison not found.", 404)
        actor = await current_comparison_actor(self.db, user, (job.get(CONTEXT_KEY) or {}).get("horse_id"))
        return actor, job

    async def read(self, user, job_id):
        from core.ai_original_sources import original_source
        from routes.ai_assistant import _job_projection
        actor, job = await self.load(user, job_id)
        horse_id = (job.get(CONTEXT_KEY) or {}).get("horse_id")
        original = json.loads((await original_source(self.db, actor, job_id))["source"]["text"])
        if original.get("schema") != SCHEMA:
            fail("The comparison source could not be verified.")
        current = await context(self.db, actor, horse_id)
        # Whether an item is still offered is the per-item rule, not its place in the capped list.
        now = {row["id"]: row for row in await _offered(self.db, actor, resolve_barn_id(actor))}
        allowed = {row["id"]: row for row in original["sources"]}
        raw = (job.get("draft_result") or {}).get(SOURCE_TYPE) or {}
        points, dropped = [], 0
        for point in raw.get("points", []):
            ids = point.get("source_ids") or []
            if not ids or any(key not in allowed for key in ids):
                dropped += 1
                continue
            # Facts beside a point are today's record; an item no longer offered says so.
            points.append({"text": point.get("text"), "source_ids": ids, "fit_checks": point.get("fit_checks") or [],
                           "items": [_facts(now[key]) if key in now else {"item_id": allowed[key]["item_id"],
                                     "name": allowed[key]["label"], "no_longer_available": True} for key in ids]})
        await current_comparison_actor(self.db, user, horse_id)
        return {"job": _private_projection(_job_projection(job)), "request_id": (job.get(CONTEXT_KEY) or {}).get("request_id"),
                "original": {"need": original.get("need"), "horse": original.get("horse"),
                             "sources": [{"id": s["id"], "label": s["label"]} for s in original["sources"]]},
                "source_current": current["source_version"] == original["source_version"],
                "comparison": {"points": points, "dropped_uncited_points": dropped, **BOUNDARY},
                "effect": "private_review_only"}

    async def receipt(self, user, request_id):
        actor = await current_actor(self.db, user)
        job = await self._prior(actor, request_id)
        if not job or job.get("source_type") != SOURCE_TYPE:
            fail("The comparison receipt is unavailable. Keep this request; do not submit again.", 404)
        return await self.read(actor, job["id"])

    async def recent(self, user, horse_id):
        actor = await current_comparison_actor(self.db, user, horse_id)
        rows = await self.db.ai_draft_jobs.find({"user_id": actor["id"], "barn_id": resolve_barn_id(actor), "source_type": SOURCE_TYPE,
                                                 f"{CONTEXT_KEY}.horse_id": horse_id, "deleted_at": None},
                                                {"_id": 0, "id": 1, "created_at": 1, "status": 1}
                                                ).sort("created_at", -1).limit(20).to_list(20)
        return {"jobs": rows}
