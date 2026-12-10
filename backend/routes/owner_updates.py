"""routes/owner_updates.py — Phase 7A: Owner Update model + lifecycle.

The first concrete primitive of the Owner Trust Layer (see
``docs/OWNER_TRUST_FRAMEWORK.md`` §Approval Workflow / Update Types). An
*Owner Update* is a publishable note authored by barn staff about a specific
horse, with an explicit lifecycle and an internal/owner-facing visibility flag.

Boundary (7A — backend only):
  * Status vocabulary is the FULL enum ``draft | pending_review | published |
    archived`` for forward-compat, but 7A only wires the **non-sensitive**
    lifecycle: ``draft -> published`` and ``published -> archived``.
  * Sensitive-content review gating (``-> pending_review``) is **deferred to 7B**
    and intentionally NOT implemented here.
  * Barn-scoped (Phase-4 isolation) + owner-isolated reads (owners see only their
    own horses' published, owner-facing updates).
  * High-signal lifecycle events emit fail-open Phase-5 audit
    (``owner_update.published`` / ``owner_update.archived``) with minimal,
    non-PII metadata (``{kind, visibility}`` only).

No frontend, no task-engine/billing/onboarding changes.
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from core import audit
from core import leasee_grants as fd08
from core import communication_commands as commands
from pymongo.errors import DuplicateKeyError
from fastapi.responses import JSONResponse
from core.permissions import has_capability, require, require_capability
from core.tenancy import barn_filter, stamp_barn

OwnerUpdateKind = Literal["routine", "training", "wellness", "incident", "billing", "recap"]
Visibility = Literal["internal", "owner_facing"]

# Full lifecycle vocabulary (forward-compatible). 7A wires only the
# non-sensitive transitions; `pending_review` exists for 7B.
STATUS_VALUES = ("draft", "pending_review", "published", "archived")


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat()


class OwnerUpdateIn(BaseModel):
    request_id: Optional[str] = None
    horse_id: str
    body: str = Field(min_length=1)
    kind: OwnerUpdateKind = "routine"
    visibility: Visibility = "owner_facing"
    # Stored for forward-compat; 7A does NOT act on it (review gating is 7B).
    sensitive: bool = False


class OwnerUpdatePatch(BaseModel):
    request_id: Optional[str] = None
    source_version: Optional[str] = None
    body: Optional[str] = Field(default=None, min_length=1)
    kind: Optional[OwnerUpdateKind] = None
    visibility: Optional[Visibility] = None
    sensitive: Optional[bool] = None


class ReviewChangesIn(BaseModel):
    request_id: Optional[str] = None
    source_version: Optional[str] = None
    # Phase 7B: optional reviewer note stored on the update (capped). It is
    # surfaced internally but is NEVER written to the audit trail.
    review_note: Optional[str] = Field(default=None, max_length=500)


# FF-11-R005: the owner list holds the newest 500 updates the reader can open (core.helpers.LIST_LIMIT), read from
# pages of candidates this size until it is full or none are left.
_LIST_LIMIT = 500


def _after(row: dict):
    """The query clause for the updates after ``row`` in the owner list's order: newest publication time first, then the
    highest id; an update with no publication time comes last. None when ``row`` cannot be placed (the list then ends).
    Ids are ``new_id()`` text and publication times ISO text, and only those are placed here. A row stored with another
    type of publication time ends the list when it is the last of a page, and later pages pass it over; one stored with
    another type of id ends the list when it is the last of a page, and is otherwise read by its publication time."""
    at, rid = row.get("published_at"), row.get("id")
    if not isinstance(rid, str):
        return None
    if isinstance(at, str):
        return {"$or": [{"published_at": {"$lt": at}}, {"published_at": at, "id": {"$lt": rid}}, {"published_at": None}]}
    if at is None:
        return {"published_at": None, "id": {"$lt": rid}}
    return None


class PublicationIn(BaseModel):
    """FF-11-R005: what the publisher reviewed in the publication preview, sent back with the publish or approval
    that it binds: the request (a retry of the same one replays its receipt), the update's version, the exact
    owner-facing copy, and the people shown as its readers."""
    request_id: str = Field(min_length=1, max_length=200)
    reviewed_version: str = Field(min_length=1)
    body: str = Field(min_length=1)
    audience_user_ids: List[str]


STALE = "This update changed since you reviewed it. Review it again before publishing."
AUDIENCE_CHANGED = "Who reads this update changed since you reviewed it. Review it again before publishing."
RETRY_CHANGED = "This update was already published as reviewed. A changed copy or audience needs a fresh review."
_CHANGED = "The update changed. Review its current version before continuing."


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def build_router(*, db, get_current_user, list_collection, clean, new_id) -> APIRouter:
    router = APIRouter(tags=["owner-updates"])

    async def _write_current(scope, doc, changes, session=None):
        result = await db.owner_updates.update_one({**scope, "status": doc["status"], "updated_at": doc.get("updated_at")},
                                                   {"$set": changes}, **({"session": session} if session else {}))
        if not result.matched_count:
            raise HTTPException(409, _CHANGED)

    async def _email_readers(doc, user) -> None:
        """FF-29-R009 (COMMS_FEATURES=owner_update_email): queue the update for
        the readers who chose an email for each update. Never blocks a publish."""
        from core import owner_update_email as oue
        if not doc or not oue.enabled():
            return
        try:
            await oue.emit_care_update(db, doc, user.get("id"))
        except Exception:
            import logging
            logging.getLogger(__name__).exception("owner update email event failed for update=%s", doc.get("id"))

    def _as_published(doc):
        """Replay after archive (#1888, r4841719311): the publication a retry answers with is the one its receipt
        records, as the first answer gave it, even when the update was archived since (the archive changes only its
        status, who archived it and when, and its version). The stored update stays as it is."""
        if doc.get("status") == "published":
            return doc
        receipt = doc.get("publication") or {}
        return {**doc, "status": "published", "archived_at": None, "archived_by": None,
                "updated_at": receipt.get("published_at")}

    async def _with_readers(stored, answer=None):
        """#1888 item 3, the recheck's correction 3: a publication's answer (``answer``, else the stored update), with
        ``audience`` naming who of the readers it was published to can read it now
        (core/owner_update_publication.readers_now). The recorded readers stay on the update and its receipt as they
        were. Its answer names no one, and claims nothing about who reads it, for an update no longer published
        (archived since a retry raced it: read by no one now), one from before readers were recorded (read by dated
        evidence), or when who reads it now cannot be read (the review of this successor, findings 1, 3 and 5)."""
        from core import owner_update_publication as publication
        answer = stored if answer is None else answer
        recorded = publication.recorded(stored)
        if stored.get("status") != "published" or recorded is None:
            return answer
        try:
            readers = await publication.readers_now(db, stored, recorded)
        except Exception:  # noqa: BLE001 - the answer only; the publication stands
            import logging
            logging.getLogger(__name__).exception("owner update readers unreadable for update=%s", stored.get("id"))
            return answer
        return {**answer, "audience": readers}

    async def _replay(doc, user, action: str):
        """Replay authority (#1888): a retry of a publication already made answers with it, and queues its email in
        case the first request's never was, only while the person retrying may still publish (or approve) it now:
        read as the commit reads a publisher (their account, their role or membership here, the original action's
        capability by that role or a delegation standing now, the horse through the FD-27 fence, and the horse's own
        rule). Refused, nothing is queued and no staff document is returned. The email is queued from the update as it
        is stored, keyed by the update: nothing is delivered twice, and an update archived since has no reader."""
        from core import owner_update_publication as publication
        await publication.confirm_publisher(
            db, user, doc["horse_id"], may=publication.may_publish,
            capability="owner_update:publish" if action == "publish" else "owner_update:review")
        await _email_readers(doc, user)
        return await _with_readers(doc, _as_published(doc))

    async def _require_horse(user, horse_id: str, *, fenced: bool = True) -> None:
        # Reuses the Phase 6A contract: a foreign/absent horse id returns the
        # same generic 404 (no existence leak). Round D (#1864), FD-27: so does a horse whose owner removed the caller,
        # on every staff command on its updates and their receipts, as every other read of the horse gives them.
        # ``fenced=False``: the single read, which decides a removed custodian's guardian copy itself.
        from core import horse_scope
        query = horse_scope.horse_read_filter(user, {"id": horse_id}) if fenced else barn_filter(user, {"id": horse_id})
        if not await db.horses.find_one(query, {"_id": 0, "id": 1}):
            raise HTTPException(404, horse_scope.HORSE_NOT_FOUND)

    async def _require_publisher(user, horse_id: str) -> None:
        """FF-11-R005, FF11-2 (founder, 15 Nov 2026: "The horse's own trainers and barn management"): only they
        publish an update about the horse, in the current barn, and never someone its owner removed from it (FD-27:
        the horse's own 404, as every other horse read gives them). Checked before the update's state, so anyone
        else learns nothing of it."""
        from core import horse_scope, owner_update_publication as publication
        horse = await db.horses.find_one(horse_scope.horse_read_filter(user, {"id": horse_id}),
                                         {"_id": 0, "id": 1, **{field: 1 for field in fd08.TRAINER_FIELDS}})
        if not horse:
            raise HTTPException(404, horse_scope.HORSE_NOT_FOUND)
        publication.may_publish(user, horse)   # checked again when the publication is committed

    async def _audience_now(user, doc: dict, published_at: Optional[str]) -> list:
        """FF-11-R005, FF11-1: the owners and lessees of the horse now, the readers it is published to, read after its
        publication time was taken. A horse whose last change of hands is dated after that time has owners who were not
        its owners then, and a horse no longer in this barn has none to read here: 409 for either, and nothing is
        written. The publication preview reads them with no publication time (None): the change of hands is checked
        when the update is published, as the care-plan save checks it. An internal note reaches no owner, so its
        audience is no one."""
        from core import owner_update_publication as publication
        if doc.get("visibility") != "owner_facing":
            return []
        horse = await db.horses.find_one(barn_filter(user, {"id": doc["horse_id"]}), {"_id": 0})
        if horse is None:
            raise HTTPException(409, "The horse is no longer in this barn. Review the update before publishing.")
        if published_at is not None and publication.changed_hands_after(horse, published_at):
            raise HTTPException(409, "The horse's last change of hands is dated after this publication. Check who owns "
                                     "it before publishing.")
        return await publication.audience_at_publish(db, horse, published_at)   # a lease begun after it makes no reader

    async def _publish_as_reviewed(update_id: str, body: PublicationIn, request: Request, user, action: str):
        """FF-11-R005: publish (``publish``, from a draft) or approve (``approve``, from review) exactly what was
        reviewed. The receipt binds the copy (sha256), the reviewed version and the audience shown; a retry of the
        same request with those same values returns the publication and delivers nothing again, and one that changes
        them is refused for a fresh review. Before the first publication the update's version, its copy and who reads
        it must still be what the preview showed, or nothing is written or sent."""
        from core import owner_update_publication as publication
        scope = barn_filter(user, {"id": update_id})
        doc = await db.owner_updates.find_one(scope, {"_id": 0})
        if not doc:
            raise HTTPException(404, "Owner update not found")
        await _require_horse(user, doc["horse_id"])
        await _require_publisher(user, doc["horse_id"])
        key = commands.request_key(user, body.request_id, action)
        shown = sorted(set(body.audience_user_ids))
        receipt = doc.get("publication") or {}
        if receipt.get("request_key") == key:
            if (receipt.get("body_sha256") == _sha256(body.body) and receipt.get("reviewed_version") == body.reviewed_version
                    and receipt.get("audience_shown") == shown):
                # The same reviewed publication: already done. Its email event is queued again in case the first
                # attempt's never was; the event is keyed by the update, so nothing is delivered twice.
                return await _replay(doc, user, action)
            raise HTTPException(409, RETRY_CHANGED)
        if action == "publish":
            if doc["status"] != "draft":
                # 7A only publishes from draft. (Sensitive -> pending_review is 7B.)
                raise HTTPException(409, "Only draft updates can be published")
            if doc.get("sensitive"):
                # 7A guardrail: sensitive updates cannot be published until the 7B
                # review gate exists. Status is unchanged; no publish audit emitted.
                raise HTTPException(409, "Sensitive updates require review")
        else:
            if doc["status"] != "pending_review":
                raise HTTPException(409, "Only updates pending review can be approved")
            if doc.get("sensitive") and doc.get("author_user_id") == user["id"]:
                raise HTTPException(403, "Author cannot approve their own sensitive update")
        if body.reviewed_version != doc.get("updated_at") or body.body != doc.get("body"):
            raise HTTPException(409, STALE)
        from core import owner_update_readers as readers  # C47 row 13: may the author reach a minor reader
        stamp = await readers.stamp(db, doc.get("barn_id"), doc.get("author_user_id"))
        # FF-11-R005: the publication time is taken, then its readers are read, and nothing else is read between them
        # and the write (the sender stamp is read first), so a horse that leaves the barn during the stamp is refused.
        now = _iso(_now_utc())
        audience = await _audience_now(user, doc, now)
        if shown != audience:
            raise HTTPException(409, AUDIENCE_CHANGED)
        changes = {
            "status": "published", "published_at": now, "published_by": user["id"], "updated_at": now,
            **({"reviewed_by": user["id"]} if action == "approve" else {}),
            **stamp,
            publication.AUDIENCE: audience,
            "publication": {"request_key": key, "action": action, "body_sha256": _sha256(doc["body"]),
                            "reviewed_version": body.reviewed_version, "audience_shown": shown,
                            "audience_user_ids": audience, "published_by": user["id"], "published_at": now},
        }

        async def write(session):
            await _write_current(scope, doc, changes, session)
        try:
            # The B12 correction and round D (#1864): committed only while this publisher may still publish it, an
            # internal note too: still in this barn, with a role (or a delegation) that publishes or approves, for this
            # horse.
            await publication.commit_as_publisher(
                db, user, doc["horse_id"], write, may=publication.may_publish,
                capability="owner_update:publish" if action == "publish" else "owner_update:review")
        except HTTPException as refused:
            if refused.status_code != 409 or refused.detail != _CHANGED:
                raise   # the publisher's authority, refused as any publication by them is now

            # A retry of this same request that raced it and lost: the publication it asked for is the one written,
            # so it is answered with that, and nothing is delivered again (the email event is keyed by the update).
            current = await db.owner_updates.find_one(scope, {"_id": 0}) or {}
            written = current.get("publication") or {}
            if (written.get("request_key") == key and written.get("body_sha256") == _sha256(body.body)
                    and written.get("reviewed_version") == body.reviewed_version and written.get("audience_shown") == shown):
                return await _replay(current, user, action)
            raise
        await audit.record(
            action="owner_update.published" if action == "publish" else "owner_update.approved",
            user=user, request=request, resource_type="owner_update", resource_id=update_id,
            metadata={"kind": doc["kind"], "visibility": doc["visibility"]},
        )
        published = await db.owner_updates.find_one(scope, {"_id": 0})
        await _email_readers(published, user)
        return await _with_readers(published)

    async def _owner_horse_ids(user, only: Optional[str] = None) -> list[str]:
        """The horses of this barn the reader owns now, directly, through an owner record linked to them or through a
        lease: every one (#1888 item 4: a horse past any count is still theirs), the list's own limit applied to the
        updates it returns, never here. ``only``: that one horse, if it is one of them (the single read, by its exact
        subject)."""
        uid = user["id"]
        horses = await db.horses.find(
            barn_filter(
                user,
                {
                    **({"id": only} if only is not None else {}),
                    "$or": [
                        {"owner_id": uid},
                        {"primary_owner_id": uid},
                        {"secondary_owner_ids": uid},
                        {"owner_user_id": uid},
                        {"owner_user_ids": uid},
                        # #1888 (owner-record recipients): an owner record of this barn linked to them now.
                        *await fd08.owner_record_horse_clauses(db, uid, barn_filter(user)["barn_id"]),
                        fd08.lessee_ids_clause(await fd08.leased_horse_ids(db, user)),  # FD-08, through the lease (FF-07-R004)
                    ],
                },
            ),
            {"_id": 0, "id": 1},
        ).to_list(None)
        return [h["id"] for h in horses]

    # ---------------- Create (staff) ----------------

    # RF static source marker: @router.post("/owner-updates")
    @router.post(
        "/owner-updates",
        dependencies=[Depends(require_capability("owner_update:create", get_current_user))],
    )
    async def create_update(body: OwnerUpdateIn, user=Depends(get_current_user)):
        require(user, "owner_update:create")
        await _require_horse(user, body.horse_id)
        now = _iso(_now_utc())
        doc = body.model_dump(exclude={"request_id"})
        doc.update({
            "id": new_id(),
            "author_user_id": user["id"],
            "status": "draft",
            "created_at": now,
            "updated_at": now,
            "published_at": None,
            "published_by": None,
            "reviewed_by": None,
            "review_note": None,
            "archived_at": None,
            "archived_by": None,
        })
        stamp_barn(user, doc)
        if body.request_id:
            command = commands.receipt(user, body.request_id, "create", body.model_dump(exclude={"request_id"}), doc["id"])
            doc["_id"] = command["key"]
            doc["recovery_receipts"] = [command]
        try:
            await db.owner_updates.insert_one(doc)
        except DuplicateKeyError:
            existing = await db.owner_updates.find_one({"_id": doc["_id"]})
            if not existing or not commands.existing_receipt(existing, user, body.request_id, "create", body.model_dump(exclude={"request_id"})):
                raise HTTPException(409, "This create needs reconciliation")
            return clean(existing)
        return clean(doc)

    async def _owner_links(user, cache: dict) -> list:
        """#1888, r4866141555: the owner records of this barn linked to the reader now (core/leasee_grants
        RECORD_PEOPLE_FIELDS), read once per request (``cache``). The previous owner's fence counts them towards the
        reader being an owner now, judged as one, and towards nothing else (core/ownership_period.cut_for)."""
        key = ("owner_links", user["id"])
        if key not in cache:
            rows = await db.owners.find(
                barn_filter(user, {"$or": [{field: user["id"]} for field in fd08.RECORD_PEOPLE_FIELDS]}),
                {"_id": 0, "id": 1}).to_list(None)
            cache[key] = sorted({row["id"] for row in rows if isinstance(row.get("id"), str) and row["id"]})
        return cache[key]

    async def _owner_copy(doc, user, direct: bool, guarded, proof: dict, cuts: dict):
        """FF-11-R005, FF11-1: what an owner-side reader gets of a published update, or None. ``direct``: the horse is
        theirs and the minor-sender rule lets them read it (C47). Their own copy if it was published to them; failing
        that, on a horse they read for a ward, a guardian's copy for the wards it was published to. Either way, after
        the previous owner's fence (FF-31-R009, F5a-1, founder 3e-3), judged as themselves, or as each ward on their
        own. Only the owner's fields, never the reviewer's note or another staff field."""
        from core import owner_update_publication as publication
        from core import owner_update_readers as readers
        from core import ownership_period
        hid = doc.get("horse_id")
        if direct and await ownership_period.owner_update_readable(db, doc, reader_ids=[user["id"]], cache=cuts,
                                                                   owner_links=await _owner_links(user, cuts)) \
                and await publication.reaches(db, doc, [user["id"]], proof):
            return readers.owner_view(doc)
        if hid in guarded:
            # Each ward is judged on their own, by both checks: one ward passing the fence and another the publication
            # check is no ward who may read it.
            wards = [w for w in guarded[hid]
                     if await ownership_period.owner_update_readable(db, doc, reader_ids=[user["id"]],
                                                                     guarded={hid: [w]}, cache=cuts)
                     and await publication.reaches(db, doc, [w[0]], proof)]
            if wards:
                return readers.for_child(readers.owner_view(doc), wards, "body")
        return None

    async def _owner_side(user, owned, guarded, horse_ids, minor_reader: bool):
        """The published owner-facing updates of ``horse_ids`` an owner-side reader opens, newest first, at most
        _LIST_LIMIT: their own copy on a horse in ``owned``, a guardian's copy for the wards in ``guarded`` (_owner_copy).
        Returns them with the counts of updates hidden from and shown to a minor reader (C47)."""
        from core import owner_update_publication as publication
        from core import owner_update_readers as readers
        extra = {
            "horse_id": {"$in": horse_ids},
            "status": "published",
            "visibility": "owner_facing",
        }
        # FF-11-R005, FF11-1: the list's 500 are updates this reader can open. The query leaves out those published
        # to someone else; the rest are read a page at a time, newest first (by publication time, then id, so a page
        # of updates published at one moment is read past too), until 500 are readable or none are left. Each page
        # starts after the last one ends, so every pass reads rows not read before, and the reading ends.
        audience = publication.audience_clause([user["id"]] + [w for who in guarded.values() for w, _name in who])
        seen: set = set()
        out: list = []
        after = None
        proof: dict = {}
        cuts: dict = {}
        # C47: the updates hidden from a minor reader are counted across every page, and the read leaves one
        # ids-free audit row, as it did when the list was one read.
        authors: dict = {}
        hidden = shown = 0
        while True:
            clauses = [audience] if after is None else [audience, after]
            page = await db.owner_updates.find(barn_filter(user, {**extra, "$and": clauses}), {"_id": 0}) \
                .sort([("published_at", -1), ("id", -1)]).to_list(_LIST_LIMIT)
            fresh = [r for r in page if r.get("id") not in seen]
            if not fresh:
                break
            seen.update(r.get("id") for r in fresh)
            own = [r for r in fresh if r.get("horse_id") in owned]
            if minor_reader and own:
                kept = [r for r in own if await readers.minor_may_read_update(db, r, "author_user_id", authors)]
                hidden, shown, own = hidden + len(own) - len(kept), shown + len(kept), kept
            direct = {id(r) for r in own}
            for r in fresh:
                copy = await _owner_copy(r, user, id(r) in direct, guarded, proof, cuts)
                if copy is not None:
                    out.append(copy)
                    if len(out) >= _LIST_LIMIT:
                        break
            after = _after(page[-1]) if len(out) < _LIST_LIMIT and len(page) >= _LIST_LIMIT else None
            if after is None:
                break
        return out, hidden, shown

    async def _mark_may_publish(user, rows: list) -> None:
        """#1888, the lead's review of 93696836, item 4: each staff row says whether the person reading it may publish
        it (a draft) or approve it (one pending review), by the authority the server checks: the action's capability
        (by role or a delegation on this request) and the horse's own rule (its own trainers and barn management,
        core/owner_update_publication.may_publish). Authority only: the four-eyes rule on a sensitive update stays with
        its author, which the row already gives. Every other row says False. The rows are fenced already (FD-27)."""
        from core import owner_update_publication as publication
        needed = {"draft": "owner_update:publish", "pending_review": "owner_update:review"}
        ids = sorted({r.get("horse_id") for r in rows if r.get("status") in needed and isinstance(r.get("horse_id"), str)})
        horses = {h["id"]: h for h in await db.horses.find(
            barn_filter(user, {"id": {"$in": ids}}), {"_id": 0, "id": 1, **{f: 1 for f in fd08.TRAINER_FIELDS}}
        ).to_list(None)} if ids else {}
        def may(row) -> bool:
            capability, horse = needed.get(row.get("status")), horses.get(row.get("horse_id"))
            if capability is None or horse is None or not has_capability(user, capability):
                return False
            try:
                publication.may_publish(user, horse)
            except HTTPException:
                return False
            return True
        for row in rows:
            row["may_publish"] = may(row)

    # ---------------- List ----------------

    @router.get("/owner-updates")
    async def list_updates(
        horse_id: Optional[str] = None,
        status: Optional[str] = None,
        user=Depends(get_current_user),
    ):
        from core import owner_update_readers as readers  # C47 row 13 (call time: harnesses stub core modules)
        owner = user.get("role") == "horse_owner"
        # C47 row 13: a guardian whose link to a minor owner stands reads that horse's updates (empty with C47 off).
        guarded = await readers.guardian_horses(db, user) if owner or not has_capability(user, "owner_update:create") else {}
        if owner or guarded:
            # Owner view: only their own horses' published, owner-facing updates, and their wards'. A horse can be both
            # (a guardian who also owns their child's horse): each update is judged both ways (_owner_copy).
            owned = await _owner_horse_ids(user) if owner else []
            horse_ids = sorted(set(owned) | set(guarded))
            if horse_id is not None:
                # narrow to a single owned horse (foreign/unowned -> empty)
                horse_ids = [hid for hid in horse_ids if hid == horse_id]
            if not horse_ids:
                return []
            minor_reader = bool(owner and readers.in_effect() and await readers.is_minor_reader(db, user))
            out, hidden, shown = await _owner_side(user, owned, guarded, horse_ids, minor_reader)
            await readers.record_hidden_updates(db, user.get("barn_id"), "care", hidden, shown)
            return out

        # Staff view: barn-scoped full read (reuses the create capability set in
        # 7A; a dedicated read capability can be split out later if needed).
        if not has_capability(user, "owner_update:create"):
            raise HTTPException(403, "Insufficient role to view owner updates")
        from core import horse_scope
        # The B12 correction (#1864), FD-27: the updates of a horse whose owner removed this person, and so their
        # receipts, are left out, as every other read of the horse leaves it out for them.
        fenced = await horse_scope.fenced_horse_ids(db, user)
        # Round D (#1864): on such a horse, someone who independently qualifies as a guardian of its minor owner or
        # lessee reads what any guardian reads there (C47): the published owner-facing updates published to that ward,
        # as the guardian's copy with the child named, and nothing else of the horse.
        copies: list = []
        if fenced and status in (None, "published"):
            wards = {hid: who for hid, who in (await readers.guardian_horses(db, user)).items() if hid in fenced}
            ids = sorted(hid for hid in wards if horse_id is None or hid == horse_id)
            if ids:
                copies, _hidden, _shown = await _owner_side(user, [], wards, ids, False)
        extra: dict = {}
        if horse_id is not None:
            if horse_id in fenced:
                return copies
            extra["horse_id"] = horse_id
        elif fenced:
            extra["horse_id"] = {"$nin": fenced}
        if status is not None:
            extra["status"] = status
        staff = await list_collection(
            "owner_updates", barn_filter(user, extra), sort_field="created_at",
        )
        # A guardian's copy of a published update keeps its own fixed projection; with no ``may_publish`` the screens
        # offer it no publishing, as for any row that does not say True.
        await _mark_may_publish(user, staff)
        if not copies:
            return staff
        return sorted([*staff, *copies], key=lambda r: str(r.get("created_at") or ""), reverse=True)[:_LIST_LIMIT]

    @router.get("/owner-updates/command-receipts/{action}/{request_id}")
    async def command_receipt(action: str, request_id: str, user=Depends(get_current_user)):
        if action not in {"create", "edit", "review"}:
            raise HTTPException(404, "Receipt not found")
        require(user, "owner_update:review" if action == "review" else "owner_update:create")
        key = commands.request_key(user, request_id, action)
        doc = await db.owner_updates.find_one(barn_filter(user, {"recovery_receipts.key": key}), {"_id": 0})
        if not doc:
            raise HTTPException(404, "Receipt not found")
        await _require_horse(user, doc["horse_id"])
        return JSONResponse({"state": "completed", "result": {"id": doc["id"]}}, headers={"Cache-Control": "no-store, private"})

    # ---------------- Publication preview (FF-11-R005) ----------------

    @router.get(
        "/owner-updates/{update_id}/publication-preview",
        dependencies=[Depends(require_capability("owner_update:publish", get_current_user))],
    )
    async def publication_preview(update_id: str, user=Depends(get_current_user)):
        """What publishing or approving this update would send: the exact owner-facing copy, the version it is, and
        the people who would read it (FF11-1). Shown before publishing, and sent back with it. Approvers hold the
        review capability by role, and every role that does also publishes."""
        from core import owner_update_publication as publication
        require(user, "owner_update:publish")
        doc = await db.owner_updates.find_one(barn_filter(user, {"id": update_id}), {"_id": 0})
        if not doc:
            raise HTTPException(404, "Owner update not found")
        await _require_horse(user, doc["horse_id"])
        await _require_publisher(user, doc["horse_id"])
        if doc["status"] not in ("draft", "pending_review"):
            raise HTTPException(409, "Only an update that is not yet published has a publication preview")
        audience = await _audience_now(user, doc, None)
        # #1888 item 3, the recheck's correction 3: ``audience_user_ids`` are who it would be published to (bound by the
        # publication); ``audience`` names only those who can read it today. The draft carries no sender stamp yet, so
        # whether a minor reads it is decided now, as the stamp it would be given decides it.
        return JSONResponse({"update_id": doc["id"], "horse_id": doc["horse_id"], "body": doc["body"],
                             "reviewed_version": doc.get("updated_at"), "visibility": doc.get("visibility"),
                             "audience_user_ids": audience,
                             "audience": await publication.readers_now(db, doc, audience)},
                            headers={"Cache-Control": "no-store, private"})

    # ---------------- Read one ----------------

    @router.get("/owner-updates/{update_id}")
    async def get_update(update_id: str, user=Depends(get_current_user)):
        doc = await db.owner_updates.find_one(barn_filter(user, {"id": update_id}), {"_id": 0})
        if not doc:
            raise HTTPException(404, "Owner update not found")
        await _require_horse(user, doc["horse_id"], fenced=False)
        from core import owner_update_readers as readers  # C47 row 13 (call time: harnesses stub core modules)
        owner = user.get("role") == "horse_owner"
        guarded = None
        if not owner and has_capability(user, "owner_update:create"):
            from core import horse_scope
            if await db.horses.find_one(horse_scope.horse_read_filter(user, {"id": doc["horse_id"]}),
                                        {"_id": 0, "id": 1}):
                return doc
            # The B12 correction (#1864), FD-27: someone the horse's owner removed reads the horse's own 404, here as on
            # every other read of it, so neither the update nor its receipt. Round D: unless they independently qualify
            # as a guardian of its minor owner or lessee; then they read it only as any guardian does, below.
            guarded = await readers.guardian_horses(db, user, horse_ids=[doc["horse_id"]])
            if doc["horse_id"] not in guarded:
                raise HTTPException(404, horse_scope.HORSE_NOT_FOUND)
        hid = doc.get("horse_id")
        # #1888 item 4: the reader's standing on this update's horse alone (its exact subject), read now.
        owned = await _owner_horse_ids(user, only=hid) if owner else []
        if guarded is None:
            guarded = await readers.guardian_horses(db, user, horse_ids=[hid])   # empty with C47 off
        if not owner and hid not in guarded:
            raise HTTPException(403, "Insufficient role to view owner updates")
        if ((hid not in owned and hid not in guarded)
                or doc.get("status") != "published"
                or doc.get("visibility") != "owner_facing"):
            # Generic 404 — never leak the existence of an internal/draft note.
            raise HTTPException(404, "Owner update not found")
        direct = hid in owned and not (
            readers.in_effect() and await readers.is_minor_reader(db, user) and not await readers.visible_to_minor(
                db, [doc], author_field="author_user_id", kind="care", barn_id=doc.get("barn_id")))
        copy = await _owner_copy(doc, user, direct, guarded, {}, {})
        if copy is None:
            raise HTTPException(404, "Owner update not found")
        return copy

    # ---------------- Edit (draft only) ----------------

    @router.patch(
        "/owner-updates/{update_id}",
        dependencies=[Depends(require_capability("owner_update:create", get_current_user))],
    )
    async def edit_update(update_id: str, body: OwnerUpdatePatch, user=Depends(get_current_user)):
        require(user, "owner_update:create")
        scope = barn_filter(user, {"id": update_id})
        doc = await db.owner_updates.find_one(scope, {"_id": 0})
        if not doc:
            raise HTTPException(404, "Owner update not found")
        await _require_horse(user, doc["horse_id"])
        payload = body.model_dump(exclude={"request_id"})
        if body.request_id and commands.existing_receipt(doc, user, body.request_id, "edit", payload):
            return doc
        if doc["status"] != "draft":
            raise HTTPException(409, "Only draft updates can be edited")
        if body.request_id and body.source_version != doc.get("updated_at"):
            raise HTTPException(409, "The update changed. Review its current version before saving.")
        changes = {k: v for k, v in body.model_dump(exclude={"request_id", "source_version"}).items() if v is not None}
        if changes:
            changes["updated_at"] = _iso(_now_utc())
            update = {"$set": changes}
            if body.request_id:
                update["$push"] = {"recovery_receipts": commands.receipt(user, body.request_id, "edit", payload, update_id, body.source_version)}
            result = await db.owner_updates.update_one({**scope, "status": "draft", "updated_at": doc.get("updated_at")}, update)
            if not result.matched_count:
                current = await db.owner_updates.find_one(scope, {"_id": 0})
                if body.request_id and current and commands.existing_receipt(current, user, body.request_id, "edit", payload):
                    return current
                raise HTTPException(409, "The update changed. Review its current version before saving.")
        return await db.owner_updates.find_one(scope, {"_id": 0})

    # ---------------- Publish (draft -> published) ----------------

    @router.post(
        "/owner-updates/{update_id}/publish",
        dependencies=[Depends(require_capability("owner_update:publish", get_current_user))],
    )
    async def publish_update(update_id: str, body: PublicationIn, request: Request, user=Depends(get_current_user)):
        require(user, "owner_update:publish")
        return await _publish_as_reviewed(update_id, body, request, user, "publish")

    # ---------------- Phase 7B: review workflow ----------------

    @router.post(
        "/owner-updates/{update_id}/submit",
        dependencies=[Depends(require_capability("owner_update:create", get_current_user))],
    )
    async def submit_update(update_id: str, request: Request, user=Depends(get_current_user)):
        """draft -> pending_review. Any draft may be submitted; sensitive drafts
        MUST use this path (they cannot be published directly)."""
        require(user, "owner_update:create")
        scope = barn_filter(user, {"id": update_id})
        doc = await db.owner_updates.find_one(scope, {"_id": 0})
        if not doc:
            raise HTTPException(404, "Owner update not found")
        await _require_horse(user, doc["horse_id"])
        if doc["status"] != "draft":
            raise HTTPException(409, "Only draft updates can be submitted for review")
        now = _iso(_now_utc())
        await _write_current(scope, doc, {
            "status": "pending_review", "updated_at": now,
        })
        await audit.record(
            action="owner_update.submitted", user=user, request=request,
            resource_type="owner_update", resource_id=update_id,
            metadata={"kind": doc["kind"], "visibility": doc["visibility"]},
        )
        return await db.owner_updates.find_one(scope, {"_id": 0})

    @router.post(
        "/owner-updates/{update_id}/approve",
        dependencies=[Depends(require_capability("owner_update:review", get_current_user))],
    )
    async def approve_update(update_id: str, body: PublicationIn, request: Request, user=Depends(get_current_user)):
        """pending_review -> published, exactly as reviewed (FF-11-R005). Four-eyes: the author of a *sensitive*
        update cannot approve their own submission."""
        require(user, "owner_update:review")
        return await _publish_as_reviewed(update_id, body, request, user, "approve")

    @router.post(
        "/owner-updates/{update_id}/request-changes",
        dependencies=[Depends(require_capability("owner_update:review", get_current_user))],
    )
    async def request_changes(update_id: str, body: ReviewChangesIn, request: Request,
                              user=Depends(get_current_user)):
        """pending_review -> draft, with an optional reviewer note (stored,
        never audited)."""
        require(user, "owner_update:review")
        scope = barn_filter(user, {"id": update_id})
        doc = await db.owner_updates.find_one(scope, {"_id": 0})
        if not doc:
            raise HTTPException(404, "Owner update not found")
        await _require_horse(user, doc["horse_id"])
        payload = body.model_dump(exclude={"request_id"})
        if body.request_id and commands.existing_receipt(doc, user, body.request_id, "review", payload):
            return doc
        if doc["status"] != "pending_review":
            raise HTTPException(409, "Only updates pending review can be sent back")
        if body.request_id and body.source_version != doc.get("updated_at"):
            raise HTTPException(409, "The update changed. Review its current version before sending back.")
        now = _iso(_now_utc())
        note = (body.review_note or "").strip() or None
        update = {"$set": {"status": "draft", "reviewed_by": user["id"], "review_note": note, "updated_at": now}}
        if body.request_id:
            update["$push"] = {"recovery_receipts": commands.receipt(user, body.request_id, "review", payload, update_id, body.source_version)}
        result = await db.owner_updates.update_one({**scope, "status": "pending_review", "updated_at": doc.get("updated_at")}, update)
        if not result.matched_count:
            current = await db.owner_updates.find_one(scope, {"_id": 0})
            if body.request_id and current and commands.existing_receipt(current, user, body.request_id, "review", payload):
                return current
            raise HTTPException(409, "The update changed. Review its current version before sending back.")
        await audit.record(
            action="owner_update.changes_requested", user=user, request=request,
            resource_type="owner_update", resource_id=update_id,
            metadata={"kind": doc["kind"], "visibility": doc["visibility"]},
        )
        return await db.owner_updates.find_one(scope, {"_id": 0})

    # ---------------- Archive (published -> archived; soft, never deleted) ----------------

    @router.post(
        "/owner-updates/{update_id}/archive",
        dependencies=[Depends(require_capability("owner_update:archive", get_current_user))],
    )
    async def archive_update(update_id: str, request: Request, user=Depends(get_current_user)):
        require(user, "owner_update:archive")
        scope = barn_filter(user, {"id": update_id})
        doc = await db.owner_updates.find_one(scope, {"_id": 0})
        if not doc:
            raise HTTPException(404, "Owner update not found")
        await _require_horse(user, doc["horse_id"])
        if doc["status"] != "published":
            raise HTTPException(409, "Only published updates can be archived")
        now = _iso(_now_utc())
        await _write_current(scope, doc, {
            "status": "archived", "archived_at": now, "archived_by": user["id"], "updated_at": now,
        })
        await audit.record(
            action="owner_update.archived", user=user, request=request,
            resource_type="owner_update", resource_id=update_id,
            metadata={"kind": doc["kind"], "visibility": doc["visibility"]},
        )
        return await db.owner_updates.find_one(scope, {"_id": 0})

    return router
