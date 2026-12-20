"""Dispute cases: distinct, linkable kinds with an accountable workflow
(FF-27-R008). Behind ``PROVIDER_FEATURES=disputes``.

Founder adoption 27 Oct 2026 of the BPF PIA (Item 09) decisions:

* **BPF-FD-016**: keep invoice disputes, payment disputes, unauthorized-payment
  reports, chargebacks, service complaints and contractual disputes distinct
  but linkable.
* **BPF-WF-009**: intake, classify, protective hold if needed, evidence,
  response, outcome, obligation treatment, correction or appeal, close.
* **BPF-SM-008** (status): draft, submitted, received, under_review,
  awaiting_information, partially_resolved / resolved; alternates withdrawn,
  rejected_for_operational_use, externally_confirmed, archived. The last three
  are for platform and processor flows and are never set here.
* **BPF-FD-025 / BPF-AI-008**: AI may not adjudicate. Nothing here calls a
  model; every step is a person's recorded act.
* **BPF-BR-014 / BR-018**: nothing is overwritten (responses, information
  requests, evidence and outcome proposals are appended; every step is in
  ``events``), and a dispute names the invoice lines it covers.

**One store for every kind** (agreed with Finance, 27 Oct 2026). This module
owns the store and the provider-invoice cases. ``chargeback`` cases are not
opened here: Finance's future ``charge.dispute.*`` handler creates or links
them in the same collection, and must match only *verified* links (below).
Refunds and voids stay in their own flow (routes/service_provider_payments.py,
recorded in ``provider_billing_actions``); a case links to what that flow did.

**Row contract** for any writer of this collection: ``id``, ``kind``,
``status``, ``version`` (int), ``opened_by``, ``respondent_user_id``,
``links`` (list of {type, id, verified, asserted_by}), and the append-only
lists ``evidence``, ``responses``, ``information_requests``, ``events``.
Readers here tolerate missing lists and refuse a row without ``status``.

**Whose rows these routes serve.** The parties' reads and every action here
(``get``, ``mine`` and everything ``_act`` drives) serve only the rows this
module opens: ``source`` ``provider_invoice`` or ``provider_visit``
(``OWN_SOURCES``), or no ``source`` (a row from before it was recorded). A row
another writer keeps in the store (it always names its own ``source``) (Finance's
chargebacks, ``source`` ``processor``, and its barn-invoice cases) is
answered 404 here and never listed, so no one here can move it; Finance
serves its own (agreed 1 Nov 2026). ``ROUTES_ACT_ONLY_ON_PROVIDER_ROWS`` says
so to those writers.

**Who.** The invoice's payer opens a case, answers information
requests, accepts or appeals a proposed outcome, confirms an unverifiable
correction, and may withdraw while it is open. The invoice's provider
acknowledges, reviews, asks for information, responds, proposes an outcome
and records the correction. Neither side settles the case alone. Sign-in
already refuses a suspended, deleted, disabled, pending or rejected account.
The payer is decided from current access by ``_party_now``: the invoice's
``owner_id``, or under the payer designation (FF-27-R010) whoever pays it now,
so a lapsed designee reads nothing and the owner then reads without acting.

**The hold.** While a case on named lines is open, the provider's automatic
payment reminders skip that invoice (``held_invoice_ids``), and
``disputed_amounts`` says how much of each line is disputed, so undisputed
lines stay owed (BPF-REQ-053). One open case per invoice line, enforced by a
unique index, so holds never stack, even for concurrent requests.

**Close.** Accepting an outcome closes the case only when nothing changes the
obligation (``no_change``). Otherwise the case waits for the correction. A
refund or void closes it once the provider links a ``provider_billing_actions``
row of that action on this invoice, made after the outcome was accepted, for
at least the accepted amount, and not already used to close another case
(verified). A credit, rework or other correction closes once the payer
confirms it was done; the payer may instead say it was not done, which sends
it back to the provider with the record kept. The hold stays on until then,
so an accepted refund that was never issued never reads resolved. A treatment
the invoice cannot take (a refund on an unpaid invoice, a void on a paid one)
is refused when it is proposed and when it is accepted; if it becomes
impossible later, the outcome goes back to review, kept in the outcome
history. The payer may reopen an accepted outcome at any time (they could
withdraw anyway); the provider only once the invoice can no longer take it,
so the provider never backs out of what the payer accepted. A billing action closes at most one case: the claim is a
unique index, so concurrent corrections cannot share it.

Open for the founder or Finance (not built): a deadline or escalation to
platform Claims when the parties do not agree (an appeal returns to the same
provider), and notifications to the other party.

A case restricts nothing: no service, record or welfare information is
withheld because a case is open (BPF-FD-018).

**Service complaints and remedies (FF-46-R010; founder decision 27 Oct 2026,
"Separate remedies", BPF-FD-016 and BPF-FD-015).** A client files a service
complaint linked to the visit or the invoice (a visit-linked complaint is
filed by an owner of a horse on that visit). The provider responds and may
offer one or more remedies, each recorded and accepted or declined separately
by the client:

* **rework**: a new visit. The provider links a visit it planned for the
  complaint's horse after the client accepted (not cancelled, not already
  used for another remedy), and the client confirms the rework was done;
* **apology**: the message itself, delivered when the client accepts it;
* **financial correction**: only through the normal paths (BPF-FD-015): a
  refund, checked against ``provider_billing_actions`` as for any case, or a
  credit, which the client confirms. Only on an invoice-linked complaint.

A complaint is settled by remedies, not by an outcome, so the outcome steps
do not apply to it. Financial remedies together never exceed the invoice
total, and each refund settles one remedy only. The client may release an
accepted remedy the provider cannot carry out, closes the complaint once
nothing accepted is still owed, and withdrawing marks every open remedy
withdrawn.
EquineSync records and never adjudicates. Nothing here reads or writes the
care record: a complaint never hides or withholds it.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from core import provider_features
from core.leasee_grants import _known_minor, is_owner_of
from core.minor_communication import resolve_minor_recipients
from core.provider_access import is_provider_user
from core.tenancy import resolve_barn_id

FEATURE = "disputes"
COLLECTION = "dispute_cases"
KINDS = ("invoice_dispute", "payment_dispute", "unauthorized_payment_report", "chargeback",
         "service_complaint", "contractual_dispute")
OPENED_HERE = tuple(k for k in KINDS if k != "chargeback")   # chargebacks come from the processor (Finance)
# Why a dispute isn't taken from this account. The age check also holds an age it can't confirm, and that person may
# be an adult, so only someone recorded as a minor is told they are under 18.
REFUSED_UNDER_18 = "A dispute can't be raised from an account for someone under 18. Ask your guardian or the barn."
REFUSED_AGE_UNKNOWN = "A dispute can't be raised here, because we can't confirm your age. Ask the barn."
LINE_KINDS = ("invoice_dispute", "payment_dispute", "unauthorized_payment_report")
LINK_TYPES = ("invoice", "payment_intent", "charge", "refund_receipt", "stripe_dispute", "dispute_case",
              "provider_visit", "billing_action")
OPEN = ("submitted", "received", "under_review", "awaiting_information")
RESOLUTIONS = {"full": "resolved", "partial": "partially_resolved", "no_change": "resolved"}
TREATMENTS = ("no_change", "credit", "refund", "void", "rework", "other")
VERIFIED_TREATMENTS = ("refund", "void")     # recorded in provider_billing_actions
AMOUNT_TREATMENTS = ("refund", "credit")     # carry the accepted amount
PAID = ("paid", "refunded")                  # what the provider refund route accepts
MINE_BATCHES = 10                            # mine() reads at most this many batches to fill a page
MAX_LINKS = 20            # per request
MAX_CASE_LINKS = 100      # per case
MAX_EVIDENCE = 50         # per case
MAX_EXCHANGES = 25        # responses, information requests or outcome proposals per case
REMEDY_KINDS = ("rework", "apology", "financial_correction")
FINANCIAL_METHODS = ("refund", "credit")
MAX_REMEDIES = 10
OWN_SOURCES = ("provider_invoice", "provider_visit")   # the rows these routes read and act on
# Read by Finance's writers (core/finance chargebacks, FF-34-R005): rows of other sources are never served here.
ROUTES_ACT_ONLY_ON_PROVIDER_ROWS = True
OWED = ("accepted", "awaiting_confirmation")   # remedy states still owed to the client
LIVE = ("offered",) + OWED                     # remedy states a withdrawal ends
UNNAMED: Any = object()                        # a release that does not say which record it read (None: it read none)


def enabled(env=None) -> bool:
    return provider_features.enabled(FEATURE, env)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _text(value: Any, limit: int) -> Optional[str]:
    return (value.strip()[:limit] or None) if isinstance(value, str) else None


def _money(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return round(float(value), 2)


def _list(row: Dict[str, Any], key: str) -> List[Any]:
    value = row.get(key)
    return list(value) if isinstance(value, list) else []


async def ensure_indexes(db) -> None:
    """Idempotent; called before each new case so lifespan.py needs no edit."""
    await db[COLLECTION].create_index("id", unique=True, name="dispute_cases_id")
    await db[COLLECTION].create_index([("opened_by", 1), ("created_at", -1)], name="dispute_cases_by_opener")
    await db[COLLECTION].create_index([("invoice_owner_id", 1), ("created_at", -1)],
                                      name="dispute_cases_by_invoice_owner",
                                      partialFilterExpression={"invoice_owner_id": {"$type": "string"}})
    await db[COLLECTION].create_index([("respondent_user_id", 1), ("created_at", -1)],
                                      name="dispute_cases_by_respondent")
    await db[COLLECTION].create_index([("invoice_id", 1), ("protective_hold", 1)], name="dispute_cases_by_invoice")
    # mine()'s distinct over provider-invoice cases in the person's barn.
    await db[COLLECTION].create_index([("barn_id", 1), ("source", 1), ("invoice_id", 1)],
                                      name="dispute_cases_by_barn_source_invoice")
    await db[COLLECTION].create_index([("links.type", 1), ("links.id", 1), ("links.verified", 1)],
                                      name="dispute_cases_by_link")
    await db[COLLECTION].create_index([("opened_by", 1), ("operation_id", 1)], unique=True,
                                      partialFilterExpression={"operation_id": {"$type": "string"}},
                                      name="dispute_cases_operation")
    # One open case per invoice line: a held line cannot be held twice, even by concurrent requests.
    # Line-less holds (a chargeback written by Finance) are outside it.
    await db[COLLECTION].create_index([("invoice_id", 1), ("lines.index", 1)], unique=True,
                                      partialFilterExpression={"protective_hold": True,
                                                               "lines.index": {"$exists": True}},
                                      name="dispute_cases_one_line_hold")
    # A billing action closes at most one case.
    await db[COLLECTION].create_index("verified_action_ids", unique=True,
                                      partialFilterExpression={"verified_action_ids": {"$exists": True}},
                                      name="dispute_cases_one_case_per_action")
    # One service complaint per invoice (withdrawing clears the key), so a complaint's financial
    # remedies are capped by the invoice total across complaints, not only within one case.
    await db[COLLECTION].create_index("complaint_invoice_id", unique=True,
                                      partialFilterExpression={"complaint_invoice_id": {"$type": "string"}},
                                      name="dispute_cases_one_complaint_per_invoice")
    # A rework visit settles at most one remedy, even across cases and concurrent fulfilments.
    await db[COLLECTION].create_index("claimed_visit_ids", unique=True,
                                      partialFilterExpression={"claimed_visit_ids": {"$exists": True}},
                                      name="dispute_cases_one_remedy_per_visit")


def _links(raw: Any, uid: Optional[str]) -> List[Dict[str, Any]]:
    """Links a party asserts. They are kept as ``verified: False``: the store
    never treats a party's claim that a charge or payment is theirs as fact."""
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > MAX_LINKS:
        raise HTTPException(422, f"links is a list of at most {MAX_LINKS} {{type, id}} entries.")
    out, seen = [], set()
    for item in raw:
        kind = item.get("type") if isinstance(item, dict) else None
        ref = _text(item.get("id"), 120) if isinstance(item, dict) else None
        if kind not in LINK_TYPES or not ref:
            raise HTTPException(422, f"Each link needs a type ({', '.join(LINK_TYPES)}) and an id.")
        if kind == "invoice":
            raise HTTPException(422, "A case is about one invoice, linked when it opens.")
        if (kind, ref) not in seen:
            seen.add((kind, ref))
            out.append({"type": kind, "id": ref, "verified": False, "asserted_by": uid})
    return out


def _merge_links(existing: List[Dict[str, Any]], extra: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Add new links; a verified link upgrades a party's earlier unverified copy of it."""
    by_key = {(link["type"], link["id"]): link for link in extra}
    merged = []
    for link in existing:
        key = (link.get("type"), link.get("id")) if isinstance(link, dict) else None
        newer = by_key.pop(key, None) if key else None
        merged.append(newer if newer and newer.get("verified") and not link.get("verified") else link)
    merged += list(by_key.values())
    if len(merged) > MAX_CASE_LINKS:
        raise HTTPException(409, f"A case holds at most {MAX_CASE_LINKS} links.")
    return merged


def _lines(invoice: Dict[str, Any], raw: Any, kind: str) -> List[Dict[str, Any]]:
    items = invoice.get("items") if isinstance(invoice.get("items"), list) else []
    if not raw:
        if kind == "invoice_dispute":
            raise HTTPException(422, "Name the invoice lines this dispute covers.")
        return []
    if not isinstance(raw, list):
        raise HTTPException(422, "lines is a list of {index, amount}.")
    out, seen = [], set()
    for entry in raw:
        index = entry.get("index") if isinstance(entry, dict) else None
        if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < len(items) or index in seen:
            raise HTTPException(422, "Each line names a distinct invoice line by its index.")
        seen.add(index)
        item = items[index] if isinstance(items[index], dict) else {}
        line_amount = _money(item.get("amount")) or 0.0
        amount = line_amount if entry.get("amount") is None else _money(entry.get("amount"))
        if amount is None or not 0 < amount <= line_amount:
            raise HTTPException(422, "A disputed amount is a number above zero and at most the line's amount.")
        out.append({"index": index, "description": item.get("description"),
                    "line_amount": line_amount, "disputed_amount": amount})
    return out


def _instant(value: Any) -> Optional[datetime]:
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _feasible(treatment: Optional[str], invoice: Dict[str, Any]) -> Optional[str]:
    """Why the invoice cannot take this treatment now, or None."""
    status = invoice.get("status")
    if treatment == "refund" and status not in PAID:
        return "Only a paid invoice can be refunded; propose a void or a credit instead."
    if treatment == "void" and status in PAID + ("void",):
        return "A paid or voided invoice cannot be voided; propose a refund instead."
    return None


def _event(step: str, by: Optional[str], **detail: Any) -> Dict[str, Any]:
    return {"step": step, "by": by, "at": _now(), **{k: v for k, v in detail.items() if v is not None}}


async def open_case(db, user, body: Dict[str, Any]) -> Dict[str, Any]:
    uid = user.get("id")
    kind = body.get("kind")
    if kind == "chargeback":
        raise HTTPException(422, "A chargeback case comes from the card network, not from this form.")
    if kind not in OPENED_HERE:
        raise HTTPException(422, f"kind must be one of: {', '.join(OPENED_HERE)}")
    if await resolve_minor_recipients(db, barn_id=user.get("barn_id"), user_ids=[uid]):
        # The resolver folds the person's records into one status, so a 13 to 17 profile beside an account that says
        # "unknown" reads as unknown there. Each age record is read on its own here, as a temporary request's refusal
        # does (temporary_requests.why_not_ask), so someone recorded as a minor is told so.
        known = await _known_minor(db, uid, user.get("barn_id") or "")
        raise HTTPException(403, REFUSED_UNDER_18 if known else REFUSED_AGE_UNKNOWN)
    operation_id = _text(body.get("operation_id"), 120)
    if operation_id:
        earlier = await db[COLLECTION].find_one({"opened_by": uid, "operation_id": operation_id}, {"_id": 0})
        if earlier:
            return await _replay_if_party(db, user, earlier, body)
    if body.get("visit_id") and body.get("invoice_id"):
        raise HTTPException(422, "A complaint is about a visit or an invoice, not both.")
    if kind == "service_complaint" and body.get("visit_id"):
        subject = await _visit_subject(db, user, body)
    else:
        subject = await _invoice_subject(db, user, body)
    summary = _text(body.get("summary"), 2000)
    if not summary:
        raise HTTPException(422, "Describe what is disputed.")
    invoice = subject.pop("_invoice", None)
    lines = _lines(invoice, body.get("lines"), kind) if invoice and kind in LINE_KINDS else []
    links = subject.pop("_links") + _links(body.get("links"), uid)
    row = {
        "id": f"dsp_{uuid.uuid4().hex[:24]}", "kind": kind, "status": "draft", "version": 1,
        "operation_id": operation_id, **subject, "opened_by": uid, "summary": summary, "lines": lines,
        "disputed_amount": round(sum(line["disputed_amount"] for line in lines), 2),
        "protective_hold": False, "links": links, "evidence": [], "responses": [], "information_requests": [],
        "outcome": None, "outcome_history": [], "treatment": None, "remedies": [],
        "complaint_invoice_id": None,   # claimed at submission (_submitted), so a stranded draft holds nothing
        "events": [_event("intake", uid, kind=kind)], "created_at": _now(), "closed_at": None,
    }
    if not body.get("draft"):
        await _refuse_held_lines(db, row)
        staged = _submitted(row, uid)
        row["events"] = row["events"] + staged.pop("_new_events")
        row.update(staged)
    await ensure_indexes(db)
    try:
        await db[COLLECTION].insert_one(dict(row))
    except DuplicateKeyError as exc:
        # A concurrent retry may have written it first, whichever unique index reported the clash.
        earlier = await db[COLLECTION].find_one({"opened_by": uid, "operation_id": operation_id},
                                                {"_id": 0}) if operation_id else None
        if earlier:
            return await _replay_if_party(db, user, earlier, body)
        if "dispute_cases_one_complaint_per_invoice" in str(exc):
            raise HTTPException(409, "A complaint about this invoice is already on record; add to it there.") \
                from None
        raise HTTPException(409, "An open dispute already covers one of these invoice lines.") from None
    return {**row, "_created": True}


async def _replay_if_party(db, user, earlier: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, Any]:
    """A retry returns the earlier case only to someone who is still a party to it (a lapsed
    designee replaying their own request reads nothing)."""
    if not is_own_row(earlier) or not await _party_now(db, earlier, user):
        # A 404, the answer a fresh create gives someone with no access to the invoice (an owner whose invoice
        # another adult now pays gets 403 there), so a replay never shows them the case as it stands now; another
        # writer's row under the same operation id is never returned here.
        raise HTTPException(404, "Invoice not found")
    return _replay(earlier, body)


async def _invoice_subject(db, user, body: Dict[str, Any]) -> Dict[str, Any]:
    """The invoice's payer raises a case about it. Under FF-27-R010
    (PROVIDER_FEATURES=payer_designation) that is the current payer: the adult or
    barn the owner designated for this provider, else the owner; an owner whose
    invoice another adult pays reads the case but does not raise it."""
    from core import provider_payer_designation as ppd
    uid = user.get("id")
    if ppd.enabled():
        invoice = await db.provider_invoices.find_one({"id": body.get("invoice_id")}, {"_id": 0})
        access = await ppd.provider_invoice_access(db, user, invoice) if invoice else None
        if not access:
            raise HTTPException(404, "Invoice not found")
        if access["access"] != "payer":
            raise HTTPException(403, "Someone else pays this invoice; they raise a dispute about it.")
    else:
        invoice = await db.provider_invoices.find_one({"id": body.get("invoice_id"), "owner_id": uid}, {"_id": 0})
    if not invoice:
        raise HTTPException(404, "Invoice not found")
    if invoice.get("provider_user_id") in (None, uid):
        raise HTTPException(422, "This invoice has no other party to answer a dispute.")
    if invoice.get("status") == "void":
        raise HTTPException(409, "This invoice was voided; nothing on it is owed.")
    return {"source": "provider_invoice", "barn_id": invoice.get("barn_id"), "horse_id": invoice.get("horse_id"),
            # The horse owner reads a case the designated payer raised (the welfare view).
            "invoice_owner_id": invoice.get("owner_id") if invoice.get("owner_id") != uid else None,
            "invoice_id": invoice["id"], "visit_id": None, "respondent_user_id": invoice.get("provider_user_id"),
            "respondent_name": invoice.get("provider_name"), "_invoice": invoice,
            "_links": [{"type": "invoice", "id": invoice["id"], "verified": True, "asserted_by": None}]}


async def _visit_subject(db, user, body: Dict[str, Any]) -> Dict[str, Any]:
    """A service complaint about a visit, filed by an owner of a horse on it."""
    visit = await db.provider_visits.find_one({"id": body.get("visit_id")}, {"_id": 0})
    if not visit:
        raise HTTPException(404, "Visit not found")
    wanted = body.get("horse_id")
    ids = [h for h in visit.get("horse_ids") or [] if not wanted or h == wanted]
    horses = await db.horses.find({"id": {"$in": ids}}, {"_id": 0}).to_list(len(ids) or 1) if ids else []
    horse = next((h for h in horses if _owns(user, h)), None)
    if not horse:
        raise HTTPException(404, "Visit not found")
    if visit.get("provider_user_id") in (None, user.get("id")):
        raise HTTPException(422, "This visit has no other party to answer a complaint.")
    return {"source": "provider_visit", "barn_id": visit.get("barn_id"), "horse_id": horse["id"],
            "invoice_id": None, "visit_id": visit["id"], "respondent_user_id": visit.get("provider_user_id"),
            "respondent_name": visit.get("provider_name"),
            "_links": [{"type": "provider_visit", "id": visit["id"], "verified": True, "asserted_by": None}]}


async def offer_visit_complaints(db, user, horse: Dict[str, Any], items: List[Dict[str, Any]]) -> None:
    """On the owner side's read of a horse's visits (core/provider_visits.for_horse): ``can_complain``, whether this
    person can raise a service complaint about each one, by the rules the intake applies (open_case, _visit_subject),
    so the page never offers one it refuses. A minor, a guardian and an owner named only through an owner record
    cannot yet. Nothing is added while disputes are off."""
    if not items or not enabled():
        return
    uid = user.get("id")
    may = _owns(user, horse) and not await resolve_minor_recipients(db, barn_id=user.get("barn_id"), user_ids=[uid])
    for item in items:
        item["can_complain"] = bool(may and item.get("provider_user_id") not in (None, uid))


def _owns(user, horse: Dict[str, Any]) -> bool:
    try:
        return is_owner_of(user, horse)
    except TypeError:   # a malformed stored owner list is not ownership
        return False


def _replay(earlier: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, Any]:
    """The same operation_id returns the case it made, but only for the same request."""
    asked = sorted(line.get("index") for line in body.get("lines") or [] if isinstance(line, dict))
    held = sorted(line.get("index") for line in earlier.get("lines") or [] if isinstance(line, dict))
    same_lines = asked == held
    if earlier.get("invoice_id") != body.get("invoice_id") or earlier.get("kind") != body.get("kind") \
            or (earlier.get("visit_id") or None) != (body.get("visit_id") or None) \
            or (earlier.get("visit_id") and body.get("horse_id") and earlier.get("horse_id") != body.get("horse_id")) \
            or not same_lines:
        raise HTTPException(409, "This operation_id was used for a different dispute.")
    return {**earlier, "_created": False}


async def _refuse_held_lines(db, row: Dict[str, Any]) -> None:
    """One open case per invoice line, so holds never stack (a double submit
    or an overlapping case is refused, not added)."""
    wanted = {line["index"] for line in row.get("lines") or []}
    if wanted & set(await disputed_amounts(db, row["invoice_id"])):
        raise HTTPException(409, "An open dispute already covers one of these invoice lines.")


def _submitted(row: Dict[str, Any], uid: Optional[str]) -> Dict[str, Any]:
    events = [_event("classify", uid, kind=row.get("kind"))]
    hold = bool(row.get("lines"))
    if hold:
        events.append(_event("protective_hold", uid, amount=row.get("disputed_amount")))
    out = {"status": "submitted", "protective_hold": hold, "_new_events": events}
    if row.get("kind") == "service_complaint" and row.get("invoice_id"):
        out["complaint_invoice_id"] = row["invoice_id"]   # one service complaint per invoice
    return out


def _unsent(row: Dict[str, Any]) -> bool:
    """Never submitted: a draft, or one its author withdrew. Submitting a case records a ``classify`` event
    (_submitted), so a withdrawn case without one was only ever a draft."""
    return row.get("status") == "draft" or (row.get("status") == "withdrawn" and not any(
        isinstance(event, dict) and event.get("step") == "classify" for event in _list(row, "events")))


def _party(row: Dict[str, Any], uid: Optional[str]) -> Optional[str]:
    """A draft is the payer's own until submitted, and stays theirs if it is withdrawn unsent (_unsent); the
    provider does not see it. The horse owner of an invoice a designated payer disputes reads it ("owner") and
    acts on nothing."""
    if not uid:
        return None
    if uid == row.get("opened_by"):
        return "opener"
    if uid == row.get("respondent_user_id") and not _unsent(row):
        return "respondent"
    if uid == row.get("invoice_owner_id") and not _unsent(row):
        return "owner"
    return None


async def _party_now(db, row: Dict[str, Any], user) -> Optional[str]:
    """The party this person is to the case now. Under FF-27-R010
    (PROVIDER_FEATURES=payer_designation) an invoice case's payer side is whoever
    pays the invoice now (provider_invoice_access): the designated adult, any of a
    barn payer's billing staff, or the owner again once a designation lapses. A
    person who no longer pays reads nothing; the owner of an invoice someone else
    pays reads the case ("owner"). A draft stays its author's own."""
    from core import provider_payer_designation as ppd
    if row.get("source") != "provider_invoice" or not ppd.enabled() \
            or _party(row, user.get("id")) == "respondent":
        return _party_given(row, user.get("id"), None, designation_on=False)
    invoice = await db.provider_invoices.find_one({"id": row.get("invoice_id")}, {"_id": 0})
    access = await ppd.provider_invoice_access(db, user, invoice) if invoice else None
    return _party_given(row, user.get("id"), (access or {}).get("access"), designation_on=True)


def _party_given(row: Dict[str, Any], uid: Optional[str], access: Optional[str], *,
                 designation_on: bool) -> Optional[str]:
    """``_party_now`` once the invoice access (payer / owner_view / None) is known.
    With the designation switch off, the owner is the payer again: a case a designee
    opened passes to the invoice owner, and the designee reads nothing. A lapse can
    leave no one on the payer side able to act (Finance's access rule decides who
    pays; an owner who fails it cannot pay the invoice either); the provider still can."""
    base = _party(row, uid)
    if row.get("source") != "provider_invoice" or base == "respondent":
        return base
    if not designation_on:
        owner = row.get("invoice_owner_id")
        if not owner:      # the owner opened it: today's rule
            return base
        if _unsent(row):
            return None
        return "opener" if uid == owner else None
    if _unsent(row):
        return "opener" if base == "opener" and access == "payer" else None
    return {"payer": "opener", "owner_view": "owner"}.get(access)


def is_own_row(row: Dict[str, Any]) -> bool:
    """A case this module opened (a provider invoice or visit, or a row from before ``source`` was recorded), not
    another writer's: every other writer names its own ``source`` (core/dispute_case_contract requires it), and
    a chargeback is never opened here."""
    return row.get("kind") != "chargeback" and (row.get("source") is None or row.get("source") in OWN_SOURCES)


_OWN_QUERY = {"kind": {"$ne": "chargeback"}, "$or": [{"source": {"$in": list(OWN_SOURCES)}}, {"source": None}]}


# What an owner who is not the invoice's own owner reads of a case (C98 co-owner view, lead 11 Nov 2026): that it
# exists, its status, kind (the reason category), amounts and outcome; never the payer's own words or attachments
# (summary, evidence notes and links, answers, responses, events, the outcome's explanation, a correction's note and
# the payer's reason for rejecting it, and every person's id). Someone who raised
# it, pays it now, answers it, or is the invoice's owner reads the whole case, as before.
SHARED_OWNER_FIELDS = ("id", "kind", "status", "version", "source", "barn_id", "horse_id", "invoice_id", "visit_id",
                       "respondent_name", "disputed_amount", "protective_hold", "created_at", "closed_at")
SHARED_OWNER_LINE_FIELDS = ("index", "description", "line_amount", "disputed_amount")
SHARED_OWNER_OUTCOME_FIELDS = ("state", "resolution", "obligation_treatment", "amount", "at")
SHARED_OWNER_TREATMENT_FIELDS = ("state", "kind", "confirmed_at")   # never the correction notes or their history


def for_reader(row: Dict[str, Any], party: Optional[str], uid: Optional[str]) -> Dict[str, Any]:
    """The case as this reader may see it. Only an "owner" reader who is not the invoice's owner (an owner who may
    choose that invoice's payer, under co_owner_payers) gets the shared view; everyone else gets the row."""
    if party != "owner" or (uid and uid in (row.get("opened_by"), row.get("invoice_owner_id"))):
        return row   # an owner who raised it (invoice_owner_id is None then) or the invoice's owner: the whole case
    out = {k: row[k] for k in SHARED_OWNER_FIELDS if k in row}
    out["lines"] = [{k: line[k] for k in SHARED_OWNER_LINE_FIELDS if k in line}
                    for line in row.get("lines") or [] if isinstance(line, dict)]
    outcome = row.get("outcome")
    out["outcome"] = {k: outcome[k] for k in SHARED_OWNER_OUTCOME_FIELDS if k in outcome} \
        if isinstance(outcome, dict) else None
    treatment = row.get("treatment")
    out["treatment"] = {k: treatment[k] for k in SHARED_OWNER_TREATMENT_FIELDS if k in treatment} \
        if isinstance(treatment, dict) else None
    out["details_withheld"] = True
    return out


async def get(db, user, case_id: str) -> Dict[str, Any]:
    row = await db[COLLECTION].find_one({"id": case_id}, {"_id": 0})
    party = await _party_now(db, row, user) if row and is_own_row(row) else None
    if not party:
        raise HTTPException(404, "Case not found")
    return for_reader(row, party, user.get("id"))


async def mine(db, user, *, limit: int = 100, before: Optional[str] = None) -> List[Dict[str, Any]]:
    from core import provider_payer_designation as ppd
    uid = user.get("id")
    if not uid:
        return []
    who: List[Dict[str, Any]] = [{"opened_by": uid}, {"respondent_user_id": uid, "status": {"$ne": "draft"}},
                                 {"invoice_owner_id": uid, "status": {"$ne": "draft"}}]
    on = ppd.enabled()
    access: Dict[str, str] = {}
    if on:   # cases on the invoices this person pays, or as the owner views, now (only invoices with cases)
        scope = {"source": "provider_invoice", "barn_id": resolve_barn_id(user)}
        with_cases = await db[COLLECTION].distinct("invoice_id", scope)
        if with_cases:
            for inv in await ppd.visible_provider_invoices(db, user, {"id": {"$in": with_cases}}):
                access[inv["id"]] = inv["payer_access"]["access"]
        if access:
            who.append({"invoice_id": {"$in": sorted(access)}, "source": "provider_invoice"})
    size = max(1, min(limit, 200))
    visible: List[Dict[str, Any]] = []
    after: Optional[Dict[str, Any]] = None   # the last row read; the next batch continues strictly after it
    # Keep reading older rows (newest first, id breaking ties) until the page is full, for up to MINE_BATCHES
    # batches; past that the page can still come back short, with older readable cases left for `before`.
    for _ in range(MINE_BATCHES):
        query: Dict[str, Any] = {"$and": [{"$or": who}, _OWN_QUERY]}   # only this module's rows (is_own_row)
        if before:
            query["created_at"] = {"$lt": before}
        if after:
            query = {"$and": [query, {"$or": [{"created_at": {"$lt": after["created_at"]}},
                                              {"created_at": after["created_at"], "id": {"$lt": after["id"]}}]}]}
        rows = await db[COLLECTION].find(query, {"_id": 0}).sort([("created_at", -1), ("id", -1)]) \
            .to_list(size * 3)
        for row in rows:
            party = _party_given(row, uid, access.get(row.get("invoice_id")),
                                 designation_on=on and row.get("source") == "provider_invoice")
            if party:
                visible.append(for_reader(row, party, uid))
        if len(visible) >= size or len(rows) < size * 3 or not rows[-1].get("created_at"):
            break
        after = rows[-1]
    return visible[:size]


async def _act(db, user, case_id: str, *, who: str, statuses: tuple, change, replay=None) -> Dict[str, Any]:
    """Load, check the actor and the status, apply ``change(row)`` -> ($set, event
    or [events]), and write it only if nobody else moved the case first.

    ``replay(row)`` says whether this request already landed (a repeat of the same request id): checked once the
    actor is known to be a party now and before the status, so a repeat answers the case even after it moved on and
    writes nothing; and again when the write loses the version race, in case what moved the case was the request's
    own first copy. A replayed answer carries ``_replayed`` so the route writes no second audit row."""
    row = await get(db, user, case_id)
    if who not in ("opener", "respondent"):   # the horse owner of a payer's case reads it and acts on nothing
        raise HTTPException(403, "Only the payer or the invoice's provider can do that.")
    if await _party_now(db, row, user) != who:
        raise HTTPException(403, "Only the payer can do that." if who == "opener" else
                            "Only the invoice's provider can do that.")
    if who == "respondent" and not is_provider_user(user):
        raise HTTPException(403, "Service provider account required")
    if replay is not None and replay(row):
        return {**for_reader(row, who, user.get("id")), "_replayed": True}
    status = row.get("status")
    if status not in statuses:
        raise HTTPException(409, f"The case is {str(status).replace('_', ' ')}; that step does not apply now.")
    updates, events = change(row)
    events = events if isinstance(events, list) else [events]
    version = row.get("version")
    result = await db[COLLECTION].update_one(
        {"id": case_id, "version": version},
        {"$set": {**updates, "version": (version if isinstance(version, int) else 0) + 1},
         "$push": {"events": {"$each": events}}})
    if result.matched_count != 1:
        fresh = await db[COLLECTION].find_one({"id": case_id}, {"_id": 0}) if replay is not None else None
        if fresh and replay(fresh):
            return {**for_reader(fresh, who, user.get("id")), "_replayed": True}
        raise HTTPException(409, "The case changed. Reload it and try again.")
    # Answered as the reads answer (get, mine): the case as this reader may see it. Only the payer or the invoice's
    # provider gets this far and each reads the whole case, so the answer is the stored row today; a rule added to
    # for_reader then covers what a step returns as well.
    return for_reader(await db[COLLECTION].find_one({"id": case_id}, {"_id": 0}), who, user.get("id"))


def _cap(items: List[Any], limit: int, what: str) -> None:
    if len(items) >= limit:
        raise HTTPException(409, f"A case holds at most {limit} {what}.")


def _sent_before(items: List[Any], request_id: Optional[str], uid: Optional[str], sender: str = "by") -> bool:
    """Whether this person's request with this id already added one of these items (a request id repeats only its own
    sender's request). ``sender`` is the field an item keeps its sender in."""
    return bool(request_id) and any(isinstance(item, dict) and item.get("request_id") == request_id
                                    and item.get(sender) == uid for item in items)


def _named(pending_at: Any, named: Optional[str], what: str, undone: str) -> None:
    """A step that names what it confirms (the ``at`` it read) is refused when what is pending now is another one,
    before anything is written. A step that names nothing confirms whatever is pending, as before."""
    if named is not None and pending_at != named:
        raise HTTPException(409, f"A newer {what} replaced the one you read; nothing was {undone}.")


def _pending(row: Dict[str, Any]) -> Optional[str]:
    """What the case is waiting on, if anything: a proposal for the payer, or a correction."""
    if (row.get("outcome") or {}).get("state") == "proposed":
        return "proposal"
    if (row.get("treatment") or {}).get("state") in ("awaiting_correction", "awaiting_confirmation"):
        return "correction"
    return None


async def submit(db, user, case_id: str) -> Dict[str, Any]:
    row = await get(db, user, case_id)
    if row.get("status") == "draft" and await _party_now(db, row, user) == "opener":
        await _refuse_held_lines(db, row)

    def change(r):
        staged = _submitted(r, user["id"])
        return {k: v for k, v in staged.items() if k != "_new_events"}, staged["_new_events"]
    await ensure_indexes(db)
    try:
        return await _act(db, user, case_id, who="opener", statuses=("draft",), change=change)
    except DuplicateKeyError as exc:   # another case started holding one of these lines, or the invoice
        if "dispute_cases_one_complaint_per_invoice" in str(exc):
            raise HTTPException(409, "A complaint about this invoice is already on record; add to it there.") \
                from None
        raise HTTPException(409, "An open dispute already covers one of these invoice lines.") from None


async def acknowledge(db, user, case_id: str) -> Dict[str, Any]:
    return await _act(db, user, case_id, who="respondent", statuses=("submitted",),
                      change=lambda row: ({"status": "received"}, _event("received", user["id"])))


async def start_review(db, user, case_id: str) -> Dict[str, Any]:
    return await _act(db, user, case_id, who="respondent", statuses=("received",),
                      change=lambda row: ({"status": "under_review"}, _event("review", user["id"])))


async def request_information(db, user, case_id: str, question: Any) -> Dict[str, Any]:
    text = _text(question, 1000)
    if not text:
        raise HTTPException(422, "Say what information is needed.")

    def change(row):
        asked = _list(row, "information_requests")
        _cap(asked, MAX_EXCHANGES, "information requests")
        if _pending(row):
            raise HTTPException(409, "The case is waiting on the payer's decision or a correction.")
        entry = {"question": text, "asked_by": user["id"], "asked_at": _now(), "answer": None}
        return ({"status": "awaiting_information", "information_requests": asked + [entry]},
                _event("information_requested", user["id"]))
    return await _act(db, user, case_id, who="respondent", statuses=("received", "under_review"), change=change)


async def provide_information(db, user, case_id: str, answer: Any) -> Dict[str, Any]:
    text = _text(answer, 2000)
    if not text:
        raise HTTPException(422, "Give the information asked for.")

    def change(row):
        asked = [dict(r) for r in _list(row, "information_requests") if isinstance(r, dict)]
        if not asked or asked[-1].get("answer") is not None:
            raise HTTPException(409, "No question is waiting for an answer.")
        asked[-1].update({"answer": text, "answered_at": _now()})
        return ({"status": "under_review", "information_requests": asked}, _event("information_provided", user["id"]))
    return await _act(db, user, case_id, who="opener", statuses=("awaiting_information",), change=change)


async def add_evidence(db, user, case_id: str, note: Any, links: Any,
                       request_id: Optional[str] = None) -> Dict[str, Any]:
    """A request id makes a repeat of the same send add nothing (``_act``'s replay): a send whose answer was lost and
    which is sent again adds one item. Without one, every send adds an item, as before."""
    text, extra = _text(note, 2000), _links(links, user.get("id"))
    if not text and not extra:
        raise HTTPException(422, "Add a note or a link.")
    rid = _text(request_id, 120)
    row = await get(db, user, case_id)
    who = await _party_now(db, row, user)

    def change(r):
        evidence = _list(r, "evidence")
        _cap(evidence, MAX_EVIDENCE, "evidence items")
        item = {"by": user["id"], "party": who, "note": text, "links": extra, "at": _now(),
                **({"request_id": rid} if rid else {})}
        return ({"evidence": evidence + [item], "links": _merge_links(_list(r, "links"), extra)},
                _event("evidence", user["id"]))
    return await _act(db, user, case_id, who=who, statuses=OPEN, change=change,
                      replay=lambda r: _sent_before(_list(r, "evidence"), rid, user.get("id")))


async def respond(db, user, case_id: str, text_in: Any, request_id: Optional[str] = None) -> Dict[str, Any]:
    """A request id makes a repeat of the same send add nothing, as for evidence."""
    text = _text(text_in, 4000)
    if not text:
        raise HTTPException(422, "Write the response.")
    rid = _text(request_id, 120)

    def change(row):
        responses = _list(row, "responses")
        _cap(responses, MAX_EXCHANGES, "responses")
        if _pending(row):
            raise HTTPException(409, "The payer is deciding on a proposal, or a correction is due; "
                                "the response cannot change now.")
        entry = {"text": text, "by": user["id"], "at": _now(), **({"request_id": rid} if rid else {})}
        return {"status": "under_review", "responses": responses + [entry]}, _event("response", user["id"])
    return await _act(db, user, case_id, who="respondent", statuses=("received", "under_review"), change=change,
                      replay=lambda r: _sent_before(_list(r, "responses"), rid, user.get("id")))


async def propose_outcome(db, user, case_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    resolution, treatment = body.get("resolution"), body.get("obligation_treatment")
    if resolution not in RESOLUTIONS:
        raise HTTPException(422, f"resolution must be one of: {', '.join(RESOLUTIONS)}")
    if treatment not in TREATMENTS:
        raise HTTPException(422, f"obligation_treatment must be one of: {', '.join(TREATMENTS)}")
    if (resolution == "no_change") != (treatment == "no_change"):
        raise HTTPException(422, "No change to the obligation goes with a no_change resolution, and only with it.")
    summary = _text(body.get("summary"), 2000)
    if not summary:
        raise HTTPException(422, "Explain the proposed outcome.")
    amount = _money(body.get("amount"))
    if treatment in AMOUNT_TREATMENTS and not (amount and amount > 0):
        raise HTTPException(422, f"A {treatment} outcome names its amount.")
    if treatment not in AMOUNT_TREATMENTS and body.get("amount") is not None:
        raise HTTPException(422, "Only a refund or credit outcome carries an amount.")
    current = await get(db, user, case_id)
    if current.get("kind") == "service_complaint":
        raise HTTPException(409, "A service complaint is settled by remedies, each accepted separately.")
    invoice = await db.provider_invoices.find_one({"id": current.get("invoice_id")},
                                                  {"_id": 0, "status": 1, "total": 1}) or {}
    why = _feasible(treatment, invoice)
    if why:
        raise HTTPException(409, why)
    if amount and amount > (_money(invoice.get("total")) or 0):
        raise HTTPException(422, "The amount is more than the invoice total.")

    def change(row):
        if not _list(row, "responses"):
            raise HTTPException(409, "Record a response before proposing an outcome.")
        if _pending(row):
            raise HTTPException(409, "An outcome or a correction is already waiting.")
        _cap(_list(row, "outcome_history"), MAX_EXCHANGES, "outcome proposals")
        outcome = {"state": "proposed", "resolution": resolution, "obligation_treatment": treatment,
                   "amount": amount if treatment in AMOUNT_TREATMENTS else None,
                   "summary": summary, "by": user["id"], "at": _now()}
        return ({"outcome": outcome}, _event("outcome_proposed", user["id"], resolution=resolution,
                                             obligation_treatment=treatment))
    return await _act(db, user, case_id, who="respondent", statuses=("under_review",), change=change)


def _closing(row: Dict[str, Any], uid: Optional[str], ts: str) -> tuple:
    outcome = row.get("outcome") or {}
    status = RESOLUTIONS.get(outcome.get("resolution"))
    if not status:
        raise HTTPException(409, "This case's outcome cannot be read; it needs operator attention.")
    return ({"status": status, "protective_hold": False, "closed_at": ts},
            _event("close", uid, status=status, resolution=outcome.get("resolution"),
                   obligation_treatment=outcome.get("obligation_treatment")))


async def accept_outcome(db, user, case_id: str, proposal_at: Optional[str] = None) -> Dict[str, Any]:
    """``proposal_at`` names the proposal the payer read (its ``at``): a newer one pending is not accepted for it."""
    current = await get(db, user, case_id)
    if (current.get("outcome") or {}).get("state") == "proposed":
        _named((current.get("outcome") or {}).get("at"), proposal_at, "proposal", "accepted")
    invoice = await db.provider_invoices.find_one({"id": current.get("invoice_id")}, {"_id": 0, "status": 1}) or {}
    why = _feasible((current.get("outcome") or {}).get("obligation_treatment"), invoice)
    if why:
        raise HTTPException(409, "The invoice can no longer take this outcome: " + why)

    def change(row):
        outcome = row.get("outcome") or {}
        if outcome.get("state") != "proposed":
            raise HTTPException(409, "There is no proposed outcome to accept.")
        _named(outcome.get("at"), proposal_at, "proposal", "accepted")
        ts = _now()
        accepted = {**outcome, "state": "accepted", "accepted_at": ts}
        event = _event("outcome_accepted", user["id"], resolution=outcome.get("resolution"))
        if outcome.get("obligation_treatment") == "no_change":
            updates, close = _closing({**row, "outcome": accepted}, user["id"], ts)
            return {**updates, "outcome": accepted}, [event, close]
        # BPF-WF-009 obligation treatment: the case stays open, and the hold stays on, until the correction exists.
        return ({"outcome": accepted,
                 "treatment": {"state": "awaiting_correction", "kind": outcome.get("obligation_treatment")}},
                [event, _event("obligation_treatment", user["id"], state="awaiting_correction")])
    return await _act(db, user, case_id, who="opener", statuses=("under_review",), change=change)


async def appeal_outcome(db, user, case_id: str, reason: Any) -> Dict[str, Any]:
    text = _text(reason, 2000)
    if not text:
        raise HTTPException(422, "Say why the proposed outcome is not accepted.")

    def change(row):
        outcome = row.get("outcome") or {}
        if outcome.get("state") != "proposed":
            raise HTTPException(409, "There is no proposed outcome to appeal.")
        appealed = {**outcome, "state": "appealed", "appeal": text, "appealed_at": _now()}
        history = _list(row, "outcome_history") + [appealed]
        return {"outcome": None, "outcome_history": history}, _event("appeal", user["id"])
    return await _act(db, user, case_id, who="opener", statuses=("under_review",), change=change)


async def record_correction(db, user, case_id: str, *, links: Any, note: Any) -> Dict[str, Any]:
    """The provider records the correction it made. A refund or void must link
    a ``billing_action`` of that action on this invoice, which is checked, and
    closes the case; anything else waits for the payer's confirmation."""
    extra = _links(links, user.get("id"))
    text = _text(note, 2000)
    row = await get(db, user, case_id)
    kind = (row.get("treatment") or {}).get("kind")
    verified: List[Dict[str, Any]] = []
    if kind in VERIFIED_TREATMENTS:
        outcome = row.get("outcome") or {}
        ids = [link["id"] for link in extra if link["type"] == "billing_action"]
        actions = await db.provider_billing_actions.find(
            {"id": {"$in": ids}, "invoice_id": row.get("invoice_id"), "action": kind},
            {"_id": 0, "id": 1, "amount_cents": 1, "created_at": 1}).to_list(len(ids)) if ids else []
        used = set(await db[COLLECTION].distinct("treatment.links.id", {
            "id": {"$ne": case_id}, "treatment.state": "verified",
            "treatment.links.id": {"$in": ids}})) if ids else set()
        need = round((outcome.get("amount") or 0) * 100)
        accepted_at = _instant(outcome.get("accepted_at"))
        fit = [a for a in actions if a["id"] not in used and accepted_at and _instant(a.get("created_at"))
               and _instant(a.get("created_at")) >= accepted_at
               and (kind != "refund" or (isinstance(a.get("amount_cents"), int) and a["amount_cents"] >= need))]
        if not fit:
            raise HTTPException(422, f"Link the {kind} made on this invoice after the outcome was accepted"
                                     f"{' for at least the accepted amount' if kind == 'refund' else ''}, "
                                     "not one already used to close another case.")
        verified = [{"type": "billing_action", "id": a["id"], "verified": True, "asserted_by": None} for a in fit]
    elif not text:
        raise HTTPException(422, "Say what was done.")
    checked = {(v["type"], v["id"]) for v in verified}
    asserted = [link for link in extra if (link["type"], link["id"]) not in checked]

    def change(r):
        treatment = r.get("treatment") or {}
        if treatment.get("state") != "awaiting_correction":
            raise HTTPException(409, "No correction is due on this case.")
        ts = _now()
        links_out = _merge_links(_list(r, "links"), verified + asserted)
        done = {**treatment, "recorded_by": user["id"], "recorded_at": ts, "note": text, "links": verified + asserted}
        if verified:
            updates, close = _closing(r, user["id"], ts)
            # verified_action_ids is uniquely indexed: a concurrent correction using the same action loses.
            return ({**updates, "links": links_out, "treatment": {**done, "state": "verified"},
                     "verified_action_ids": [v["id"] for v in verified]},
                    [_event("correction", user["id"], verified=True), close])
        return ({"links": links_out, "treatment": {**done, "state": "awaiting_confirmation"}},
                _event("correction", user["id"], verified=False))
    await ensure_indexes(db)
    try:
        return await _act(db, user, case_id, who="respondent", statuses=("under_review",), change=change)
    except DuplicateKeyError:
        raise HTTPException(422, "That billing action already closed another case.") from None


async def reopen_outcome(db, user, case_id: str, reason: Any) -> Dict[str, Any]:
    """An accepted outcome goes back to review, kept in the outcome history; the hold stays on.
    The payer may do this at any time. The provider only when the invoice can no longer take the
    treatment (paid after a void was accepted, say): it never backs out of what the payer accepted."""
    text = _text(reason, 2000)
    if not text:
        raise HTTPException(422, "Say why the accepted outcome cannot be carried out.")
    row = await get(db, user, case_id)
    who = await _party_now(db, row, user)
    if who == "respondent":
        invoice = await db.provider_invoices.find_one({"id": row.get("invoice_id")}, {"_id": 0, "status": 1}) or {}
        if not _feasible((row.get("treatment") or {}).get("kind"), invoice):
            raise HTTPException(409, "The invoice can still take the accepted outcome; carry it out, "
                                     "or the payer may reopen it.")

    def change(r):
        if (r.get("treatment") or {}).get("state") != "awaiting_correction":
            raise HTTPException(409, "Only an accepted outcome still waiting for its correction can be reopened.")
        history = _list(r, "outcome_history")
        _cap(history, MAX_EXCHANGES, "outcome proposals")
        kept = {**(r.get("outcome") or {}), "state": "reopened", "reopened_by": user["id"], "reopened_at": _now(),
                "reason": text, "treatment": r.get("treatment")}
        return {"outcome": None, "treatment": None, "outcome_history": history + [kept]}, \
            _event("outcome_reopened", user["id"])
    return await _act(db, user, case_id, who=who, statuses=("under_review",), change=change)


async def reject_correction(db, user, case_id: str, reason: Any) -> Dict[str, Any]:
    """The payer says a correction they cannot see was not done: back to the provider, record kept."""
    text = _text(reason, 2000)
    if not text:
        raise HTTPException(422, "Say what was not done.")

    def change(row):
        treatment = row.get("treatment") or {}
        if treatment.get("state") != "awaiting_confirmation":
            raise HTTPException(409, "No correction is waiting for your confirmation.")
        _cap(list(treatment.get("history") or []), MAX_EXCHANGES, "correction rounds")
        history = list(treatment.get("history") or []) + [
            {k: treatment.get(k) for k in ("recorded_by", "recorded_at", "note", "links")}
            | {"rejected_by": user["id"], "rejected_at": _now(), "reason": text}]
        kept = {"state": "awaiting_correction", "kind": treatment.get("kind"), "history": history}
        return {"treatment": kept}, _event("correction_disputed", user["id"])
    return await _act(db, user, case_id, who="opener", statuses=("under_review",), change=change)


async def confirm_correction(db, user, case_id: str, correction_at: Optional[str] = None) -> Dict[str, Any]:
    """``correction_at`` names the correction the payer read (its ``recorded_at``): a newer one is not confirmed."""
    def change(row):
        treatment = row.get("treatment") or {}
        if treatment.get("state") != "awaiting_confirmation":
            raise HTTPException(409, "No correction is waiting for your confirmation.")
        _named(treatment.get("recorded_at"), correction_at, "correction", "confirmed")
        ts = _now()
        updates, close = _closing(row, user["id"], ts)
        return ({**updates, "treatment": {**treatment, "state": "confirmed", "confirmed_at": ts}},
                [_event("correction_confirmed", user["id"]), close])
    return await _act(db, user, case_id, who="opener", statuses=("under_review",), change=change)


async def withdraw(db, user, case_id: str) -> Dict[str, Any]:
    def change(row):
        updates: Dict[str, Any] = {"status": "withdrawn", "protective_hold": False, "closed_at": _now()}
        if row.get("complaint_invoice_id") is not None:   # a withdrawn complaint frees its invoice
            updates["complaint_invoice_id"] = None
        outcome = row.get("outcome")
        if isinstance(outcome, dict) and outcome.get("state") == "proposed":
            updates["outcome"] = {**outcome, "state": "withdrawn"}
        treatment = row.get("treatment")
        if isinstance(treatment, dict) and treatment.get("state") in ("awaiting_correction", "awaiting_confirmation"):
            updates["treatment"] = {**treatment, "state": "withdrawn"}
        remedies = [dict(r) for r in _list(row, "remedies") if isinstance(r, dict)]
        if any(r.get("state") in LIVE for r in remedies):
            for r in remedies:
                if r.get("state") in LIVE:
                    r.update({"state": "withdrawn", "withdrawn_at": updates["closed_at"]})
            updates["remedies"] = remedies
        return updates, _event("close", user["id"], status="withdrawn")
    return await _act(db, user, case_id, who="opener", statuses=("draft",) + OPEN, change=change)


async def disputed_amounts(db, invoice_id: str) -> Dict[int, float]:
    """Amounts held apart by open cases, by invoice line index, so collection
    can keep the undisputed lines owed (BPF-BR-018, BPF-TEST-053). Every close
    releases the hold, so the flag alone says what is still held."""
    out: Dict[int, float] = {}
    async for row in db[COLLECTION].find({"invoice_id": invoice_id, "protective_hold": True},
                                         {"_id": 0, "lines": 1, "source": 1, "kind": 1}):
        if not is_own_row(row):   # another writer's row holds nothing here
            continue
        for line in row.get("lines") or []:
            if isinstance(line, dict) and isinstance(line.get("index"), int):
                amount = _money(line.get("disputed_amount")) or 0.0
                out[line["index"]] = round(out.get(line["index"], 0.0) + amount, 2)
    return out


async def held_invoice_ids(db, invoice_ids: List[str]) -> Set[str]:
    """Which of these invoices an open case holds; payment reminders skip them."""
    if not invoice_ids:
        return set()
    rows = await db[COLLECTION].find({"invoice_id": {"$in": list(invoice_ids)}, "protective_hold": True},
                                     {"_id": 0, "invoice_id": 1, "source": 1, "kind": 1}).to_list(None)
    return {row.get("invoice_id") for row in rows if is_own_row(row)}   # another writer's row holds nothing here


# --- service complaint remedies (FF-46-R010) ---------------------------------------------------

def _remedy(row: Dict[str, Any], remedy_id: str) -> tuple:
    remedies = [dict(r) for r in _list(row, "remedies") if isinstance(r, dict)]
    found = next((r for r in remedies if r.get("id") == remedy_id), None)
    if not found:
        raise HTTPException(404, "Remedy not found")
    return remedies, found


def _complaint_only(row: Dict[str, Any]) -> None:
    if row.get("kind") != "service_complaint":
        raise HTTPException(409, "Remedies belong to service complaints.")


async def offer_remedy(db, user, case_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """A request id makes a repeat of the same offer add nothing, as for evidence."""
    kind = body.get("kind")
    if kind not in REMEDY_KINDS:
        raise HTTPException(422, f"kind must be one of: {', '.join(REMEDY_KINDS)}")
    detail = _text(body.get("detail"), 2000)
    if not detail:
        raise HTTPException(422, "Describe the remedy (for an apology, the apology itself).")
    rid = _text(body.get("request_id"), 120)

    def sent(r):
        return _sent_before(_list(r, "remedies"), rid, user.get("id"), sender="offered_by")
    current = await get(db, user, case_id)
    if await _party_now(db, current, user) != "respondent":   # before anything about the invoice is said
        raise HTTPException(403, "Only the invoice's provider can do that.")
    if sent(current):   # before the invoice is checked: it may have changed since the first copy landed
        return await _act(db, user, case_id, who="respondent", statuses=(), change=None, replay=sent)
    remedy: Dict[str, Any] = {"id": f"rmd_{uuid.uuid4().hex[:16]}", "kind": kind, "detail": detail,
                              "state": "offered", "offered_by": user.get("id"), "offered_at": _now(),
                              **({"request_id": rid} if rid else {})}
    if kind == "financial_correction":
        method, amount = body.get("method"), _money(body.get("amount"))
        if method not in FINANCIAL_METHODS:
            raise HTTPException(422, f"method must be one of: {', '.join(FINANCIAL_METHODS)}")
        if not (amount and amount > 0):
            raise HTTPException(422, "A financial correction names its amount.")
        if not current.get("invoice_id"):
            raise HTTPException(409, "A financial correction needs an invoice-linked complaint.")
        invoice = await db.provider_invoices.find_one({"id": current["invoice_id"]},
                                                      {"_id": 0, "status": 1, "total": 1}) or {}
        why = _feasible(method, invoice) or (
            "This invoice was voided; nothing on it is owed." if invoice.get("status") == "void" else None)
        if why:
            raise HTTPException(409, why)
        remedy.update({"method": method, "amount": amount, "_total": _money(invoice.get("total")) or 0})
    elif kind == "rework" and not current.get("horse_id"):
        raise HTTPException(409, "A rework needs the complaint's horse.")
    elif body.get("method") is not None or body.get("amount") is not None:
        raise HTTPException(422, "Only a financial correction carries a method and an amount.")

    total = remedy.pop("_total", None)

    def change(row):
        _complaint_only(row)
        remedies = [r for r in _list(row, "remedies") if isinstance(r, dict)]
        _cap(remedies, MAX_REMEDIES, "remedies")
        if total is not None:   # inside the version fence, so concurrent offers cannot pass the total together
            offered = sum(_money(r.get("amount")) or 0 for r in remedies
                          if r.get("kind") == "financial_correction"
                          and r.get("state") not in ("declined", "withdrawn", "released"))
            if round(offered + remedy["amount"], 2) > total:
                raise HTTPException(422, "Financial remedies together would exceed the invoice total.")
        return ({"status": "under_review", "remedies": remedies + [remedy]},
                _event("remedy_offered", user["id"], remedy=remedy["id"], kind=kind))
    return await _act(db, user, case_id, who="respondent", statuses=("received", "under_review"), change=change,
                      replay=sent)


async def decide_remedy(db, user, case_id: str, remedy_id: str, *, decision: str, reason: Any,
                        fulfilled_at: Any = UNNAMED) -> Dict[str, Any]:
    """The client accepts or declines an offered remedy, or releases an accepted one the
    provider cannot carry out (the record says so; nothing is judged). A release may name the
    record the client read by its ``fulfilled_at`` (None: there was none): a remedy the provider has recorded as
    done since is not released for it. Accept and decline need no name: only an offered remedy is decided, and an
    offer never changes."""
    if decision not in ("accept", "decline", "release"):
        raise HTTPException(422, "decision is accept, decline or release.")
    why = _text(reason, 1000)
    if decision == "release" and not why:
        raise HTTPException(422, "Say why the remedy is released.")
    current = await get(db, user, case_id)
    if await _party_now(db, current, user) != "opener":
        raise HTTPException(403, "Only the payer can do that.")
    _, wanted = _remedy(current, remedy_id) if current.get("kind") == "service_complaint" else (None, {})
    if decision == "accept" and wanted.get("kind") == "financial_correction":
        invoice = await db.provider_invoices.find_one({"id": current.get("invoice_id")}, {"_id": 0, "status": 1}) or {}
        why_not = _feasible(wanted.get("method"), invoice) or (
            "This invoice was voided; nothing on it is owed." if invoice.get("status") == "void" else None)
        if why_not:
            raise HTTPException(409, "The invoice can no longer take this remedy: " + why_not)

    def change(row):
        _complaint_only(row)
        remedies, found = _remedy(row, remedy_id)
        ts = _now()
        if decision == "release":
            if found.get("state") not in OWED:
                raise HTTPException(409, "Only an accepted remedy that is still owed can be released.")
            if fulfilled_at is not UNNAMED and found.get("fulfilled_at") != fulfilled_at:
                raise HTTPException(409, "The provider recorded this remedy as done since you read it; "
                                         "nothing was released.")
            found.update({"state": "released", "released_at": ts, "reason": why})
            return {"remedies": remedies}, _event("remedy_released", user["id"], remedy=remedy_id)
        if found.get("state") != "offered":
            raise HTTPException(409, "This remedy has already been decided.")
        if decision == "decline":
            found.update({"state": "declined", "decided_at": ts, "reason": why})
        else:
            # An apology is delivered by being accepted; the rest are owed until fulfilled.
            found.update({"state": "done" if found.get("kind") == "apology" else "accepted", "decided_at": ts})
        step = "remedy_accepted" if decision == "accept" else "remedy_declined"
        return {"remedies": remedies}, _event(step, user["id"], remedy=remedy_id)
    return await _act(db, user, case_id, who="opener", statuses=("under_review",), change=change)


async def fulfil_remedy(db, user, case_id: str, remedy_id: str, *, links: Any, note: Any,
                        request_id: Optional[str] = None) -> Dict[str, Any]:
    """The provider records doing what the client accepted. Rework links a visit it planned for
    the complaint's horse after acceptance; a refund links that refund (checked); a credit waits
    for the client to confirm it. A request id makes a repeat of the same record add nothing, also after
    the client said it was not done: the remedy is owed again then, and the repeat is not a new record."""
    extra = _links(links, user.get("id"))
    text = _text(note, 2000)
    row = await get(db, user, case_id)
    if await _party_now(db, row, user) != "respondent":
        raise HTTPException(403, "Only the invoice's provider can do that.")
    _complaint_only(row)
    rid = _text(request_id, 120)

    def sent(r):   # as the remedy's record now, or as one the client said was not done (kept in its history)
        mine = _remedy(r, remedy_id)[1]
        return bool(rid) and any(isinstance(x, dict) and x.get("fulfil_request_id") == rid
                                 for x in [mine, *(mine.get("history") or [])])
    if sent(row):
        return await _act(db, user, case_id, who="respondent", statuses=(), change=None, replay=sent)
    _, found = _remedy(row, remedy_id)
    if found.get("state") != "accepted":
        raise HTTPException(409, "Only an accepted remedy is fulfilled.")
    accepted_at = _instant(found.get("decided_at"))
    verified: List[Dict[str, Any]] = []
    if found.get("kind") == "rework":
        ids = [link["id"] for link in extra if link["type"] == "provider_visit"]
        visits = await db.provider_visits.find(
            {"id": {"$in": ids}, "provider_user_id": user.get("id"), "horse_ids": row.get("horse_id"),
             "status": {"$ne": "cancelled"}}, {"_id": 0, "id": 1, "created_at": 1}).to_list(len(ids)) if ids else []
        fit = [v for v in visits if accepted_at and _instant(v.get("created_at"))
               and _instant(v.get("created_at")) >= accepted_at]
        # Only visits another case's remedy claimed count as used (an asserted link does not). This
        # case's own claims are left out so a rework the client said was not done yet can be re-linked
        # to the same visit; another remedy in this case is refused by ``taken`` inside the fence.
        used = set(await db[COLLECTION].distinct("claimed_visit_ids", {
            "id": {"$ne": case_id}, "claimed_visit_ids": {"$in": [v["id"] for v in fit]}})) if fit else set()
        fit = [v for v in fit if v["id"] not in used]
        if not fit:
            raise HTTPException(422, "Link a new visit planned for this horse after the rework was accepted, "
                                     "not one already used for another remedy.")
        verified = [{"type": "provider_visit", "id": fit[0]["id"], "verified": True, "asserted_by": None}]
        state = "awaiting_confirmation"   # the client confirms the rework was actually done
    elif found.get("method") == "refund":
        ids = [link["id"] for link in extra if link["type"] == "billing_action"]
        actions = await db.provider_billing_actions.find(
            {"id": {"$in": ids}, "invoice_id": row.get("invoice_id"), "action": "refund"},
            {"_id": 0, "id": 1, "amount_cents": 1, "created_at": 1}).to_list(len(ids)) if ids else []
        need = round((found.get("amount") or 0) * 100)
        fit = [a for a in actions if accepted_at and _instant(a.get("created_at"))
               and _instant(a.get("created_at")) >= accepted_at
               and isinstance(a.get("amount_cents"), int) and a["amount_cents"] >= need]
        if not fit:
            raise HTTPException(422, "Link the refund made on this invoice after the remedy was accepted, "
                                     "for at least its amount, not one used for another case.")
        verified = [{"type": "billing_action", "id": fit[0]["id"], "verified": True, "asserted_by": None}]
        state = "fulfilled"
    else:   # a credit: the client confirms it
        if not text:
            raise HTTPException(422, "Say how the credit was given.")
        await _refuse_void_credit(db, row)
        state = "awaiting_confirmation"

    def change(r):
        remedies, current = _remedy(r, remedy_id)
        if current.get("state") != "accepted":
            raise HTTPException(409, "Only an accepted remedy is fulfilled.")
        taken = set(_list(r, "verified_action_ids")) | {
            x.get("id") for other in remedies if other is not current for x in other.get("links") or []
            if isinstance(x, dict) and x.get("verified")}
        if any(v["id"] in taken for v in verified):
            raise HTTPException(422, "That refund or visit already settles another remedy.")
        current.update({"state": state, "fulfilled_by": user["id"], "fulfilled_at": _now(), "note": text,
                        "fulfil_request_id": rid,
                        "links": verified + [x for x in extra if (x["type"], x["id"]) not in
                                             {(v["type"], v["id"]) for v in verified}]})
        asserted = [x for x in extra if (x["type"], x["id"]) not in {(v["type"], v["id"]) for v in verified}]
        updates: Dict[str, Any] = {"remedies": remedies,
                                   "links": _merge_links(_list(r, "links"), verified + asserted)}
        actions = [v["id"] for v in verified if v["type"] == "billing_action"]
        if actions:   # the unique index on verified_action_ids: an action settles at most one case
            updates["verified_action_ids"] = _list(r, "verified_action_ids") + actions
        claimed = [v["id"] for v in verified if v["type"] == "provider_visit"
                   and v["id"] not in _list(r, "claimed_visit_ids")]
        if claimed:   # the unique index on claimed_visit_ids: a visit settles at most one remedy
            updates["claimed_visit_ids"] = _list(r, "claimed_visit_ids") + claimed
        return updates, _event("remedy_fulfilled" if state == "fulfilled" else "remedy_recorded", user["id"],
                               remedy=remedy_id)
    await ensure_indexes(db)
    try:
        return await _act(db, user, case_id, who="respondent", statuses=("under_review",), change=change, replay=sent)
    except DuplicateKeyError:
        raise HTTPException(422, "That refund or visit already settled another case.") from None


async def _refuse_void_credit(db, row: Dict[str, Any]) -> None:
    invoice = await db.provider_invoices.find_one({"id": row.get("invoice_id")}, {"_id": 0, "status": 1}) or {}
    if invoice.get("status") == "void":
        raise HTTPException(409, "This invoice was voided; a credit on it cannot be given. Release the remedy.")


async def confirm_remedy(db, user, case_id: str, remedy_id: str, *, confirmed: bool, reason: Any,
                         fulfilled_at: Optional[str] = None) -> Dict[str, Any]:
    """The client confirms a credit or a rework was done, or says it was not (back to
    accepted, record kept). A rework whose visit has since been cancelled cannot be confirmed.
    ``fulfilled_at`` names the record the client read: a newer one is neither confirmed nor refused for it."""
    why = _text(reason, 1000)
    if not confirmed and not why:
        raise HTTPException(422, "Say what was not done.")
    current = await get(db, user, case_id)
    if await _party_now(db, current, user) != "opener":
        raise HTTPException(403, "Only the payer can do that.")
    linked = [x.get("id") for r in _list(current, "remedies") if isinstance(r, dict) and r.get("id") == remedy_id
              for x in r.get("links") or [] if isinstance(x, dict) and x.get("type") == "provider_visit"]
    cancelled = bool(linked) and bool(await db.provider_visits.find_one(
        {"id": {"$in": linked}, "status": "cancelled"}, {"_id": 1}))
    wanted = next((r for r in _list(current, "remedies") if isinstance(r, dict) and r.get("id") == remedy_id), {})
    if confirmed and wanted.get("method") == "credit":
        await _refuse_void_credit(db, current)

    def change(row):
        _complaint_only(row)
        remedies, found = _remedy(row, remedy_id)
        if found.get("state") != "awaiting_confirmation":
            raise HTTPException(409, "Nothing on this remedy is waiting for your confirmation.")
        _named(found.get("fulfilled_at"), fulfilled_at, "record of this remedy",
               "confirmed" if confirmed else "recorded")
        ts = _now()
        if confirmed:
            if found.get("kind") == "rework" and cancelled:
                raise HTTPException(409, "The rework visit was cancelled; say it was not done, or release it.")
            found.update({"state": "fulfilled", "confirmed_at": ts})
        else:
            history = list(found.get("history") or [])
            _cap(history, MAX_EXCHANGES, "correction rounds")
            found.update({"state": "accepted", "history": history + [
                {k: found.get(k) for k in ("fulfilled_by", "fulfilled_at", "note", "fulfil_request_id")}
                | {"rejected_at": ts, "reason": why}]})
        return {"remedies": remedies}, _event("remedy_confirmed" if confirmed else "remedy_disputed", user["id"],
                                              remedy=remedy_id)
    return await _act(db, user, case_id, who="opener", statuses=("under_review",), change=change)


async def close_complaint(db, user, case_id: str) -> Dict[str, Any]:
    """The client closes the complaint once nothing accepted is still owed. EquineSync does not
    judge it; the record says which remedies were offered, accepted, declined and done."""
    def change(row):
        _complaint_only(row)
        remedies = [r for r in _list(row, "remedies") if isinstance(r, dict)]
        if any(r.get("state") in OWED for r in remedies):
            raise HTTPException(409, "An accepted remedy is still owed: it is fulfilled, or you release it.")
        if any(r.get("state") == "offered" for r in remedies):
            raise HTTPException(409, "Accept or decline each offered remedy first.")
        ts = _now()
        summary = {state: sum(1 for r in remedies if r.get("state") == state)
                   for state in ("fulfilled", "done", "declined", "released")}
        return ({"status": "resolved", "protective_hold": False, "closed_at": ts},
                _event("close", user["id"], status="resolved", remedies=summary))
    return await _act(db, user, case_id, who="opener", statuses=("received", "under_review"), change=change)
