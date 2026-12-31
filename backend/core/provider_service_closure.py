"""Service versus financial closure (FF-46-R008), behind ``PROVIDER_FEATURES=service_closure``.

Founder adoption 27 Oct 2026 (Business V2.1, Barn V3.1, BPF-FD-016/018) and the founder's answer of
31 Oct 2026 (10:11Z, via the lead): "once visit confirmed by provider, info from visit may automatically
go into horses care ledger. Owner does not need to confirm a visit occurred. Owner should have options to
raise a question related to visit, or raise concern if there is an inaccuracy or inconsistency."

* **Service closes when the provider records it.** A horse's part of a visit is closed when the
  provider's latest result for that horse is ``completed`` (core/provider_visits.py). There is no owner
  confirm step. That completion goes into the horse's care ledger automatically (``sync_ledger``, through
  Care's writer core/care_provider_visits.py, with its provenance): structured values only, namely the
  visit's category, the provider, the day the work was done and the follow-up date. Nothing the provider
  typed (the service label, what was performed, notes, remaining work) is sent: it stays guarded and is
  shared only at the owner's approval (founder, 31 Oct 2026 13:10Z; follow-up FF-46-R008-F1). A correction to a result
  that is no longer complete takes the entry out of the history; a later completion brings it back. A
  refusal from Care (the same version with changed facts, or a horse no longer in the visit's barn) is
  audited and never undoes the provider's own result.
* **Money is its own record.** An invoice may name the visit it bills (``provider_visit_id``, stamped at
  issue when the provider names one of their own visits on that horse). The closure view shows the
  service state and the money state side by side and never derives one from the other: an unpaid
  invoice does not reopen a service, and a closed service does not mark an invoice paid.
* **Nothing is held for a balance** (BPF-FD-018). The view, the visit's results and the owner's own
  visit reads never consult a balance.
* **The owner's options.** The horse's current adult owner, or a minor owner's verified guardian (the
  deciders of core/provider_dormancy.deciders), can *ask a question*: a message to the visit's provider
  on the existing send path, naming the visit. An owner can *raise a concern* about an inaccuracy or
  inconsistency: a ``service_complaint`` on the dispute intake (core/dispute_cases.py), linked to the
  visit. The intake does not yet take a guardian's case for a minor (it says so), so a guardian's concern
  is refused there until it does.
"""
from __future__ import annotations

import uuid
from typing import Any, Dict, Optional

from fastapi import HTTPException

from core import provider_features
from core import provider_visits as pv

FEATURE = "service_closure"
MAX_QUESTION = 4000
SETTLED = ("paid", "refunded")
INVOICE_FIELDS = ("id", "status", "total", "due_date", "created_at", "paid_at", "voided_at",
                  "refunded_amount_cents", "settlement_status")
IN_FLIGHT = ("processing", "awaiting_authorization")   # a bank payment started and not yet settled


def enabled(env=None) -> bool:
    return provider_features.enabled(FEATURE, env)


async def _visit(db, visit_id: str) -> Dict[str, Any]:
    row = await db[pv.COLLECTION].find_one({"id": visit_id}, {"_id": 0}) if isinstance(visit_id, str) else None
    if not row:
        raise HTTPException(404, "Visit not found")
    return row


async def _decider_horse(db, user: Dict[str, Any], visit: Dict[str, Any], horse_id: str):
    """The horse on this visit that the user decides for (owner, or a minor owner's verified guardian), with
    whom they act for; 404 otherwise, so a stranger learns nothing about the visit."""
    from core.provider_dormancy import deciders
    if horse_id not in (visit.get("horse_ids") or []):
        raise HTTPException(404, "Visit not found")
    horse = await db.horses.find_one({"id": horse_id}, {"_id": 0})
    if not horse:
        raise HTTPException(404, "Visit not found")
    who = await deciders(db, horse)
    if user.get("id") not in who or user.get("id") == visit.get("provider_user_id"):
        raise HTTPException(404, "Visit not found")
    return horse, who[user["id"]]


def _follow_up(latest: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    # Structured values only (founder, 31 Oct 2026 13:10Z: the provider's own words stay guarded and are shared
    # only at the owner's approval): the follow-up date, never the typed remaining-work text.
    due = latest.get("follow_up_due")
    return {"due_date": due, "services": []} if isinstance(due, str) and due else None


async def _completed_at(db, visit: Dict[str, Any], mine: list, latest: Dict[str, Any]) -> str:
    """When the work was done: the day it was performed, at noon in the visit's barn (a calendar day with no
    invented hour that a zone shift could move to another day); else when the first result was recorded, so
    a correction does not move the ledger's date."""
    performed = latest.get("performed_on")
    if isinstance(performed, str) and performed:
        from datetime import date, datetime, time
        from core.barn_clock import barn_zone
        try:
            return datetime.combine(date.fromisoformat(performed), time(12, 0),
                                    await barn_zone(db, visit.get("barn_id"))).isoformat()
        except ValueError:
            pass
    return mine[0].get("recorded_at") or latest.get("recorded_at")


async def sync_ledger(db, visit: Dict[str, Any], horse_id: str, *, user=None, request=None
                      ) -> Optional[Dict[str, Any]]:
    """After a provider writes a horse's result: the latest result, if completed, goes into the care ledger
    through Care's writer; a correction away from completed takes it out. Safe to repeat (Care's writer is
    idempotent per result version), so a retried result write heals a ledger write that did not happen."""
    if not enabled():
        return None
    import logging
    from core import audit
    from core import care_provider_visits as care
    mine = sorted((r for r in visit.get("results") or [] if r.get("horse_id") == horse_id),
                  key=lambda r: r.get("version") or 0)
    if not mine:
        return None
    latest = mine[-1]
    where = {"barn_id": visit.get("barn_id"), "visit_id": visit.get("id"), "horse_id": horse_id,
             "result_version": latest.get("version")}
    from core import provider_word_sharing as ws
    try:
        # First, so a kept approval is on the new version when the ledger below asks for it.
        followed = await ws.follow_correction(db, visit, horse_id)
    except Exception:   # the result is saved and the ledger write still runs; the next write to this result finishes it
        logging.getLogger(__name__).exception("Word approval did not follow the correction on visit %s", visit.get("id"))
        followed = []
    for action, share_id in followed:
        try:
            await audit.record(action=f"provider_visit.words_{action}_on_correction", user=user, request=request,
                               barn_id=visit.get("barn_id"), resource_type="provider_visit", resource_id=visit.get("id"),
                               metadata={"horse_id": horse_id, "result_version": latest.get("version"), "share_id": share_id})
        except Exception:
            logging.getLogger(__name__).exception("Audit of word approval %s failed", share_id)
    from core.authorship import AUTHOR_FIELDS   # at call time: harnesses stub core modules
    try:
        if latest.get("outcome") == "completed":
            out = await care.record_completed_visit(
                db, **where,
                provider={"user_id": visit.get("provider_user_id"), "name": visit.get("provider_name") or "Provider",
                          **{k: visit[k] for k in AUTHOR_FIELDS if k in visit}},   # 14a: as the visit recorded it
                completed_at=await _completed_at(db, visit, mine, latest),
                # Structured values only: the visit's category (an enum) and the dates. The service label and
                # what was performed are typed by the provider, so they stay guarded like the notes.
                category=visit.get("category") if visit.get("category") in pv.CATEGORIES else "other", services=[],
                result=None, follow_up=_follow_up(latest))
            # A share the owner side made before this entry existed, or one a correction kept, joins it now.
            shared = await ws.ledger_share(db, visit, horse_id)
            if shared and shared.startswith("provider_visit_"):   # Care refused the share: on record, never retried
                await audit.record(action="provider_visit.words_ledger_refused", user=user, request=request,
                                   barn_id=visit.get("barn_id"), resource_type="provider_visit",
                                   resource_id=visit.get("id"),
                                   metadata={"horse_id": horse_id, "result_version": latest.get("version"),
                                             "code": shared})
            return {"ledger": "recorded", "replayed": bool(out.get("replayed"))}
        if any(r.get("outcome") == "completed" for r in mine[:-1]):
            await care.retract_completed_visit(db, **where)
            return {"ledger": "retracted"}
        return None
    except HTTPException as exc:   # Care refused: the provider's result stands; the refusal is on record
        await audit.record(action="provider_visit.ledger_refused", user=user, request=request,
                           barn_id=visit.get("barn_id"), resource_type="provider_visit", resource_id=visit.get("id"),
                           metadata={"horse_id": horse_id, "result_version": latest.get("version"),
                                     "status": exc.status_code})
        detail = exc.detail if isinstance(exc.detail, dict) else {}
        return {"ledger": "refused", "status": exc.status_code, "code": detail.get("code")}
    except Exception:   # the result is saved; the ledger write did not happen, and a replay of the write heals it
        logging.getLogger(__name__).exception("Care ledger write failed for visit %s", visit.get("id"))
        await audit.record(action="provider_visit.ledger_failed", user=user, request=request,
                           barn_id=visit.get("barn_id"), resource_type="provider_visit", resource_id=visit.get("id"),
                           metadata={"horse_id": horse_id, "result_version": latest.get("version")})
        return {"ledger": "failed"}


# FF-10-R010 (G-064): Care's entry for this visit was changing, so the write did not happen yet; a resend writes it.
_RESEND_HEALS = ("provider_visit_entry_busy",)


def ledger_outcome(synced: Any) -> Optional[str]:
    """What the results answer says about the care ledger, from what sync_ledger returned: "failed" where sending the
    same result again can write the entry (the write failed, or the entry was busy), "refused" where it can't (Care
    refused it), and None when nothing went wrong or there was nothing to write."""
    if not isinstance(synced, dict):
        return None
    if synced.get("ledger") == "failed":
        return "failed"
    if synced.get("ledger") == "refused":
        return "failed" if synced.get("code") in _RESEND_HEALS else "refused"
    return None


async def link_for_invoice(db, provider: Dict[str, Any], *, visit_id: str, horse_id: str) -> str:
    """The visit an invoice may name: the provider's own, not cancelled, with this horse on it."""
    visit = await _visit(db, visit_id)
    if visit.get("provider_user_id") != provider.get("id"):
        raise HTTPException(404, "Visit not found")
    if visit.get("status") == "cancelled":
        raise HTTPException(409, "A cancelled visit cannot be billed.")
    if horse_id not in (visit.get("horse_ids") or []):
        raise HTTPException(422, "The invoice's horse is not on that visit.")
    return visit["id"]


async def closure(db, user: Dict[str, Any], visit_id: str, horse_id: str) -> Dict[str, Any]:
    """The service state and the money state of one horse's part of a visit, side by side."""
    visit = await _visit(db, visit_id)
    horse, acting_for = await _decider_horse(db, user, visit, horse_id)
    own = next((v for v in await pv.for_horse(db, horse, owner=True, provider_words=True)   # a decider: the owner side
                if v.get("id") == visit_id), None)
    if own is None:
        raise HTTPException(404, "Visit not found")
    # Only the reader's own money and concerns: invoices billed to them (or to the minor they act for) or
    # that they pay, and cases they filed. A later owner never sees an earlier owner's bills or cases.
    billed_to = [i for i in (user.get("id"), acting_for) if i]
    invoices = await db.provider_invoices.find(
        {"provider_visit_id": visit_id, "horse_id": horse_id,
         "$or": [{"owner_id": {"$in": billed_to}}, {"payer_user_id": user.get("id")}]},
        {"_id": 0, **{f: 1 for f in INVOICE_FIELDS}}).sort("created_at", 1).to_list(50)
    concerns = await db.dispute_cases.find(
        {"visit_id": visit_id, "horse_id": horse_id, "opened_by": user.get("id")},
        {"_id": 0, "id": 1, "kind": 1, "status": 1, "created_at": 1}).sort("created_at", 1).to_list(50)
    # Money from the invoices alone (a void one bills nothing): open while any is unpaid, processing while a
    # bank payment is on its way, settled once each is paid or refunded.
    live = [i for i in invoices if i.get("status") != "void"]
    unpaid = [i for i in live if i.get("status") not in SETTLED]
    money = ("not_invoiced" if not live else
             "settled" if not unpaid else
             "processing" if all(i.get("settlement_status") in IN_FLIGHT for i in unpaid) else "open")
    return {"visit_id": visit_id, "horse_id": horse_id, "acting_for": acting_for,
            "service": {"state": own.get("state"), "closed": own.get("state") == "completed", "visit": own},
            "money": {"state": money, "invoices": invoices},
            "concerns": concerns}


async def ask_question(db, user: Dict[str, Any], visit_id: str, horse_id: str, text: Any, request=None
                       ) -> Dict[str, Any]:
    """A message to the visit's provider, naming the visit, on the one send path (its gates apply)."""
    from core.provider_messaging import compose_message
    body = (text or "").strip()[:MAX_QUESTION] if isinstance(text, str) else ""
    if not body:
        raise HTTPException(422, "Write your question.")
    visit = await _visit(db, visit_id)
    horse, _acting_for = await _decider_horse(db, user, visit, horse_id)
    provider_id = visit.get("provider_user_id")
    subject = f"Question about the {visit.get('service') or 'visit'} for {horse.get('name') or 'your horse'}"
    doc = {"to_user_id": provider_id, "subject": subject[:200], "body": body, "visibility": "provider",
           "participant_user_ids": [provider_id, user["id"]], "horse_id": horse["id"],
           "horse_name": horse.get("name"), "provider_visit_id": visit_id}
    # Not "provider_message": that marks a message the provider sent (their sent review and editor inventory).
    sent = await compose_message(db, user, doc, request, new_id=lambda: str(uuid.uuid4()),
                                 barn_id=horse.get("barn_id"))
    return {"message_id": sent.get("id"), "visit_id": visit_id, "horse_id": horse_id}


async def raise_concern(db, user: Dict[str, Any], visit_id: str, horse_id: str, summary: Any,
                        operation_id: Optional[str] = None) -> Dict[str, Any]:
    """A service complaint about this visit on the dispute intake, linked to it. The intake decides who may
    file: today an owner named on the horse itself. A guardian (the intake has no guardian path yet) or an
    owner named only through an owner record is told so here, rather than meeting the intake's 404."""
    from core import dispute_cases
    from core.leasee_grants import is_owner_of
    visit = await _visit(db, visit_id)
    horse, acting_for = await _decider_horse(db, user, visit, horse_id)
    if not dispute_cases.enabled():
        raise HTTPException(409, "Concerns are not open yet.")
    if acting_for or not is_owner_of(user, horse):
        raise HTTPException(409, "A concern is filed by the owner named on the horse; ask a question instead "
                                 "for now.")
    return await dispute_cases.open_case(db, user, {"kind": "service_complaint", "visit_id": visit_id,
                                                    "horse_id": horse_id, "summary": summary,
                                                    "operation_id": operation_id})
