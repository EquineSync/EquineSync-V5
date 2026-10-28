"""Agreement lifecycle, subject-agnostic: guided change, ending soon, term then
month-to-month continuation, and agreed temporary pauses.

Founder rules (accepted answers, Oct 2026):

* QR-103, guided change: a proposed version is compared with the current one
  and shows its effective date. It needs the acceptor's approval, and is
  pending, approved or declined. A pending or declined proposal never
  overwrites the current terms, approval and effect stay distinct, and a
  pending proposal never extends an expired agreement.
* QR-104, ending soon: a fixed term shows "Ending soon" inside the subject's
  window, with Renew unchanged, Renew with changes, or End on the agreed date.
  A version may say up front that the fixed term continues month to month. Its
  continuation terms (the subject decides which: price, notice and so on) are
  disclosed and accepted with the version. An accepted continuation then shows
  as scheduled and runs month to month without a new signature each month.
  Nothing continues by default or by silent migration.
* QR-106, agreed pause: a pause records its dates, expected return and each
  effect the subject requires it to state (charges, allowances, a held slot,
  ...). It is reviewed before it applies and again at return. It has no
  automatic effect: it never freezes charges, extends the term, refunds or
  reinstates anything. Only an agreed ``end_date_effect_days`` moves the end
  date.

A subject (a provider service plan, later a trainer billing agreement) supplies
a ``Subject`` naming the terms each version must carry, the effects each pause
must state and the continuation terms a month-to-month option must disclose.
The library keeps the record as a plain dict in the subject's own collection
and never decides who may act. The subject's module checks the caller and
passes ``by`` as offeror or acceptor. Dates are ISO ``YYYY-MM-DD`` strings;
times are UTC ISO strings. This module has no switch of its own: each
subject's routes are gated by that subject's feature switch.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException

PROPOSED, ACCEPTED, DECLINED, WITHDRAWN = "proposed", "accepted", "declined", "withdrawn"
RETURNED = "returned"   # a pause whose return was reviewed and recorded
MONTH_TO_MONTH = "month_to_month"
END_ON_AGREED_DATE = "end_on_agreed_date"

NOT_STARTED, ACTIVE, ENDING_SOON = "not_started", "active", "ending_soon"
CONTINUATION_SCHEDULED, CONTINUING, PAUSED, ENDED = "continuation_scheduled", "continuing", "paused", "ended"


@dataclass(frozen=True)
class Subject:
    kind: str
    terms_keys: Tuple[str, ...]                 # every version's terms must name these
    pause_effect_keys: Tuple[str, ...]          # every pause must state each of these effects
    continuation_terms_keys: Tuple[str, ...]    # a month-to-month option must disclose these
    ending_soon_days: int = 30
    limits: Dict[str, int] = field(default_factory=lambda: {"versions": 50, "pauses": 50})


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _day(value: Any) -> Optional[str]:
    if value is None:
        return None
    try:
        return date.fromisoformat(value).isoformat() if isinstance(value, str) else None
    except ValueError:
        return None


def _require_day(value: Any, name: str) -> str:
    out = _day(value)
    if not out:
        raise HTTPException(422, f"{name} is a date (YYYY-MM-DD).")
    return out


def _require(keys: Tuple[str, ...], given: Any, what: str) -> Dict[str, Any]:
    if not isinstance(given, dict):
        raise HTTPException(422, f"{what} must be an object.")
    missing = [k for k in keys if k not in given or given[k] is None]
    if missing:
        raise HTTPException(422, f"{what} must state: {', '.join(missing)}.")
    return dict(given)


def terms_hash(version: Dict[str, Any]) -> str:
    """What an acceptance binds to: the terms, the dates and the continuation as proposed."""
    keys = ("terms", "effective_from", "ends_on", "continuation", "continuation_terms")
    material = {k: version.get(k) for k in keys}
    return hashlib.sha256(json.dumps(material, sort_keys=True, separators=(",", ":"),
                                     default=str).encode()).hexdigest()


def _version(subject: Subject, *, number: int, by: str, terms: Any, effective_from: Any, ends_on: Any,
             continuation: Any, continuation_terms: Any) -> Dict[str, Any]:
    start = _require_day(effective_from, "effective_from")
    end = _day(ends_on) if ends_on is not None else None
    if ends_on is not None and not end:
        raise HTTPException(422, "ends_on is a date (YYYY-MM-DD) or null.")
    if end and end < start:
        raise HTTPException(422, "ends_on is on or after effective_from.")
    if continuation not in (None, MONTH_TO_MONTH):
        raise HTTPException(422, f"continuation is null or {MONTH_TO_MONTH}.")
    if continuation and not end:
        raise HTTPException(422, "Month-to-month continuation follows a fixed term, so it needs ends_on.")
    cont_terms = _require(subject.continuation_terms_keys, continuation_terms, "continuation_terms") \
        if continuation else None
    row = {"number": number, "status": PROPOSED, "terms": _require(subject.terms_keys, terms, "terms"),
           "effective_from": start, "ends_on": end, "continuation": continuation,
           "continuation_terms": cont_terms, "proposed_by": by, "proposed_at": _now(),
           "decided_by": None, "decided_at": None}
    row["terms_hash"] = terms_hash(row)
    return row


def new_agreement(subject: Subject, *, subject_id: str, offeror_id: str, acceptor_ids: List[str], terms: Any,
                  effective_from: Any, ends_on: Any = None, continuation: Any = None,
                  continuation_terms: Any = None) -> Dict[str, Any]:
    """A new agreement whose first version is proposed by the offeror and waits for an acceptor."""
    acceptors = sorted({a for a in acceptor_ids or [] if isinstance(a, str) and a})
    if not acceptors or offeror_id in acceptors:
        raise HTTPException(422, "An agreement needs an acceptor other than the person offering it.")
    first = _version(subject, number=1, by=offeror_id, terms=terms, effective_from=effective_from,
                     ends_on=ends_on, continuation=continuation, continuation_terms=continuation_terms)
    return {"id": f"agr_{uuid.uuid4().hex[:24]}", "subject_kind": subject.kind, "subject_id": subject_id,
            "offeror_id": offeror_id, "acceptor_ids": acceptors, "versions": [first], "pauses": [],
            "end_decisions": [], "created_at": _now(), "revision": 0}


def _pending(agreement: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    return next((v for v in agreement.get("versions") or [] if v.get("status") == PROPOSED), None)


def governing_version(agreement: Dict[str, Any], on: str) -> Optional[Dict[str, Any]]:
    """The accepted version in force on ``on``: the latest accepted one whose effective date has come.
    A proposed or declined version never governs (QR-103)."""
    accepted = [v for v in agreement.get("versions") or []
                if v.get("status") == ACCEPTED and v.get("effective_from") <= on]
    return max(accepted, key=lambda v: (v["effective_from"], v["number"]), default=None)


def propose(subject: Subject, agreement: Dict[str, Any], *, by: str, terms: Any, effective_from: Any,
            ends_on: Any = None, continuation: Any = None, continuation_terms: Any = None,
            today: Optional[str] = None) -> Dict[str, Any]:
    """A guided change, or a renewal (unchanged or with changes): a new proposed version. One at a time."""
    if by != agreement.get("offeror_id") and by not in agreement.get("acceptor_ids", []):
        raise HTTPException(403, "Only a party to the agreement proposes a change.")
    if _pending(agreement):
        raise HTTPException(409, "A proposed change is already waiting for a decision; withdraw it first.")
    versions = agreement.get("versions") or []
    if len(versions) >= subject.limits["versions"]:
        raise HTTPException(409, "This agreement has too many versions; start a new one.")
    start = _require_day(effective_from, "effective_from")
    if start < (today or date.today().isoformat()):
        raise HTTPException(422, "A change takes effect today or later.")
    row = _version(subject, number=max(v["number"] for v in versions) + 1, by=by, terms=terms,
                   effective_from=start, ends_on=ends_on, continuation=continuation,
                   continuation_terms=continuation_terms)
    return {**agreement, "versions": versions + [row]}


def compare(agreement: Dict[str, Any], number: int, *, today: Optional[str] = None) -> Dict[str, Any]:
    """What a proposed version changes against the version governing today (QR-103)."""
    target = next((v for v in agreement.get("versions") or [] if v["number"] == number), None)
    if not target:
        raise HTTPException(404, "Version not found")
    current = governing_version(agreement, today or date.today().isoformat()) or {}
    keys = sorted(set((current.get("terms") or {})) | set(target.get("terms") or {}))
    changed = {k: {"from": (current.get("terms") or {}).get(k), "to": (target.get("terms") or {}).get(k)}
               for k in keys if (current.get("terms") or {}).get(k) != (target.get("terms") or {}).get(k)}
    for k in ("ends_on", "continuation", "continuation_terms"):
        if current.get(k) != target.get(k):
            changed[k] = {"from": current.get(k), "to": target.get(k)}
    return {"number": number, "status": target["status"], "effective_from": target["effective_from"],
            "current_number": current.get("number"), "changed": changed, "terms_hash": target["terms_hash"]}


def decide(agreement: Dict[str, Any], number: int, *, by: str, accept: bool, terms_hash_seen: Optional[str]
           ) -> Dict[str, Any]:
    """An acceptor approves or declines a proposed version, against the exact terms they were shown."""
    target = next((v for v in agreement.get("versions") or [] if v["number"] == number), None)
    if not target:
        raise HTTPException(404, "Version not found")
    if target.get("status") != PROPOSED:
        raise HTTPException(409, "This version is not waiting for a decision.")
    if by == target.get("proposed_by") or (by not in agreement.get("acceptor_ids", [])
                                           and by != agreement.get("offeror_id")):
        raise HTTPException(403, "The other party decides on a proposed change.")
    if accept and (terms_hash_seen != target["terms_hash"] or terms_hash(target) != target["terms_hash"]):
        raise HTTPException(409, "These are not the terms on record. Reload them and decide again.")
    decided = {**target, "status": ACCEPTED if accept else DECLINED, "decided_by": by, "decided_at": _now()}
    return {**agreement, "versions": [decided if v["number"] == number else v for v in agreement["versions"]]}


def withdraw(agreement: Dict[str, Any], number: int, *, by: str) -> Dict[str, Any]:
    target = next((v for v in agreement.get("versions") or [] if v["number"] == number), None)
    if not target or target.get("status") != PROPOSED or target.get("proposed_by") != by:
        raise HTTPException(409, "Only the person who proposed a pending version withdraws it.")
    gone = {**target, "status": WITHDRAWN, "decided_by": by, "decided_at": _now()}
    return {**agreement, "versions": [gone if v["number"] == number else v for v in agreement["versions"]]}


def end_on_agreed_date(agreement: Dict[str, Any], *, by: str, today: Optional[str] = None) -> Dict[str, Any]:
    """Either party ends the agreement on its agreed end date (QR-104). It stops an accepted continuation
    from that date; a party whose continuation terms need notice is held to them by the subject."""
    if by != agreement.get("offeror_id") and by not in agreement.get("acceptor_ids", []):
        raise HTTPException(403, "Only a party to the agreement ends it.")
    on = today or date.today().isoformat()
    current = governing_version(agreement, on)
    if not current or not current.get("ends_on"):
        raise HTTPException(409, "Only a fixed-term agreement in force ends on its agreed date.")
    decision = {"choice": END_ON_AGREED_DATE, "version": current["number"], "ends_on": current["ends_on"],
                "by": by, "at": _now()}
    return {**agreement, "end_decisions": list(agreement.get("end_decisions") or []) + [decision]}


def _accepted_pauses(agreement: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [p for p in agreement.get("pauses") or [] if p.get("status") in (ACCEPTED, RETURNED)]


def effective_end(agreement: Dict[str, Any], version: Dict[str, Any]) -> Optional[str]:
    """The fixed end date, moved only by the days accepted pauses explicitly agreed to add (QR-106)."""
    if not version.get("ends_on"):
        return None
    extra = sum(int(p.get("end_date_effect_days") or 0) for p in _accepted_pauses(agreement)
                if p.get("version") == version["number"])
    return (date.fromisoformat(version["ends_on"]) + timedelta(days=extra)).isoformat()


def _continues(agreement: Dict[str, Any], version: Dict[str, Any]) -> bool:
    ended = any(d.get("choice") == END_ON_AGREED_DATE and d.get("version") == version["number"]
                for d in agreement.get("end_decisions") or [])
    return version.get("continuation") == MONTH_TO_MONTH and not ended


def _month_period(start: date, on: date) -> Tuple[str, str]:
    """The monthly continuation period containing ``on``, counted in whole months from ``start``."""
    months = (on.year - start.year) * 12 + (on.month - start.month)
    if on.day < start.day:
        months -= 1

    def shift(n: int) -> date:
        y, m = divmod(start.month - 1 + n, 12)
        year, month = start.year + y, m + 1
        last = (date(year + (month == 12), month % 12 + 1, 1) - timedelta(days=1)).day
        return date(year, month, min(start.day, last))
    return shift(months).isoformat(), (shift(months + 1) - timedelta(days=1)).isoformat()


def state_on(subject: Subject, agreement: Dict[str, Any], on: Optional[str] = None) -> Dict[str, Any]:
    """Where the agreement stands on a day: which version governs, its end, any pause, and the state."""
    day = on or date.today().isoformat()
    version = governing_version(agreement, day)
    pending = _pending(agreement)
    out: Dict[str, Any] = {"on": day, "version": (version or {}).get("number"),
                           "pending_version": (pending or {}).get("number"), "ends_on": None, "period": None,
                           "pause": None}
    if not version:
        return {**out, "state": NOT_STARTED}
    end = effective_end(agreement, version)
    out["ends_on"] = end
    pause = next((p for p in agreement.get("pauses") or [] if p.get("status") == ACCEPTED
                  and p["starts_on"] <= day and (p.get("returned_on") or "9999-12-31") > day), None)
    if end and day > end:
        if not _continues(agreement, version):
            return {**out, "state": ENDED}
        first = date.fromisoformat(end) + timedelta(days=1)
        start, stop = _month_period(first, date.fromisoformat(day))
        out["period"] = {"starts_on": start, "ends_on": stop}
        state = CONTINUING
    elif end and (date.fromisoformat(end) - date.fromisoformat(day)).days <= subject.ending_soon_days:
        state = CONTINUATION_SCHEDULED if _continues(agreement, version) else ENDING_SOON
    else:
        state = ACTIVE
    if pause:
        out["pause"] = {**{k: pause.get(k) for k in ("id", "starts_on", "expected_return_on", "effects",
                                                     "end_date_effect_days")},
                        # it stays paused until the return is reviewed and recorded (QR-106)
                        "return_due": day >= pause["expected_return_on"]}
        return {**out, "state": PAUSED, "underlying_state": state}
    return {**out, "state": state}


def propose_pause(subject: Subject, agreement: Dict[str, Any], *, by: str, starts_on: Any,
                  expected_return_on: Any, effects: Any, end_date_effect_days: Any = 0,
                  today: Optional[str] = None) -> Dict[str, Any]:
    """An agreed temporary pause, stating each effect the subject requires (QR-106)."""
    if by != agreement.get("offeror_id") and by not in agreement.get("acceptor_ids", []):
        raise HTTPException(403, "Only a party to the agreement proposes a pause.")
    if any(p.get("status") == PROPOSED for p in agreement.get("pauses") or []):
        raise HTTPException(409, "A proposed pause is already waiting for a decision.")
    if len(agreement.get("pauses") or []) >= subject.limits["pauses"]:
        raise HTTPException(409, "This agreement has too many pauses.")
    start = _require_day(starts_on, "starts_on")
    back = _require_day(expected_return_on, "expected_return_on")
    now = today or date.today().isoformat()
    if start < now or back <= start:
        raise HTTPException(422, "A pause starts today or later and its expected return is after its start.")
    current = governing_version(agreement, start)
    if not current or state_on(subject, agreement, start)["state"] in (ENDED, NOT_STARTED):
        raise HTTPException(409, "A pause applies to an agreement in force on its start date.")
    if not isinstance(end_date_effect_days, int) or isinstance(end_date_effect_days, bool) \
            or not 0 <= end_date_effect_days <= 366:
        raise HTTPException(422, "end_date_effect_days is a whole number of days from 0 to 366.")
    row = {"id": f"pause_{uuid.uuid4().hex[:16]}", "status": PROPOSED, "version": current["number"],
           "starts_on": start, "expected_return_on": back,
           "effects": _require(subject.pause_effect_keys, effects, "effects"),
           "end_date_effect_days": end_date_effect_days, "proposed_by": by, "proposed_at": _now(),
           "decided_by": None, "decided_at": None, "returned_on": None, "return_review": None}
    return {**agreement, "pauses": list(agreement.get("pauses") or []) + [row]}


def decide_pause(agreement: Dict[str, Any], pause_id: str, *, by: str, accept: bool) -> Dict[str, Any]:
    pause = next((p for p in agreement.get("pauses") or [] if p.get("id") == pause_id), None)
    if not pause:
        raise HTTPException(404, "Pause not found")
    if pause.get("status") != PROPOSED:
        raise HTTPException(409, "This pause is not waiting for a decision.")
    if by == pause.get("proposed_by") or (by not in agreement.get("acceptor_ids", [])
                                          and by != agreement.get("offeror_id")):
        raise HTTPException(403, "The other party decides on a proposed pause.")
    done = {**pause, "status": ACCEPTED if accept else DECLINED, "decided_by": by, "decided_at": _now()}
    return {**agreement, "pauses": [done if p["id"] == pause_id else p for p in agreement["pauses"]]}


def record_return(agreement: Dict[str, Any], pause_id: str, *, by: str, returned_on: Any, review: Any,
                  today: Optional[str] = None) -> Dict[str, Any]:
    """The return is reviewed and recorded before services resume (QR-106); nothing resumes on its own."""
    if by != agreement.get("offeror_id") and by not in agreement.get("acceptor_ids", []):
        raise HTTPException(403, "Only a party to the agreement records a return.")
    pause = next((p for p in agreement.get("pauses") or [] if p.get("id") == pause_id), None)
    if not pause or pause.get("status") != ACCEPTED:
        raise HTTPException(409, "Only an agreed pause has a return.")
    back = _require_day(returned_on, "returned_on")
    if back < pause["starts_on"] or back > (today or date.today().isoformat()):
        raise HTTPException(422, "returned_on is between the pause's start and today.")
    if not isinstance(review, str) or not review.strip() or len(review) > 2000:
        raise HTTPException(422, "review is a short note of what was checked before resuming.")
    done = {**pause, "status": RETURNED, "returned_on": back,
            "return_review": {"by": by, "note": review.strip(), "at": _now()}}
    return {**agreement, "pauses": [done if p["id"] == pause_id else p for p in agreement["pauses"]]}


async def save(db, collection: str, before: Dict[str, Any], after: Dict[str, Any]) -> Dict[str, Any]:
    """Write ``after`` only if nobody changed the record since ``before`` was read."""
    rev = before.get("revision", 0)
    body = {k: v for k, v in after.items() if k not in ("_id", "revision")}
    result = await db[collection].update_one({"id": before["id"], "revision": rev},
                                             {"$set": {**body, "revision": rev + 1, "updated_at": _now()}})
    if result.matched_count != 1:
        raise HTTPException(409, "The agreement changed. Reload it and try again.")
    return await db[collection].find_one({"id": before["id"]}, {"_id": 0})
