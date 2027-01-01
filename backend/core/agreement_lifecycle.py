"""Agreement lifecycle, subject-agnostic: guided change, ending soon, term then
month-to-month continuation, and agreed temporary pauses.

Founder rules (accepted answers, Oct 2026):

* QR-103, guided change: a proposed version is compared with the current one
  and shows its effective date. It needs the other side's approval, and is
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

Rules this module keeps so that nothing rewrites the past:
* a version or pause can be accepted only before its effective or start date;
* ending a month-to-month continuation takes effect at the end of a future
  monthly period, after the notice its accepted continuation terms give;
* a pause moves the end date only when it starts inside the fixed term;
* a returned pause still shows on the days it covered.

Withdrawing an end decision (founder, 28 Oct 2026): the party who chose "End on
the agreed date" may withdraw it, with the other side's consent, before the end
date. The decision stays in history marked withdrawn and ends nothing; either
party may end again later.

Parties come in two sides: the offeror, and the acceptors. A proposal from one
side is decided by the other. Any one acceptor decides for the acceptor side,
and the subject's module picks who the acceptors are. A subject (a provider
service plan, later a trainer billing agreement) supplies a ``Subject``. It
names the terms each version must carry, the effects each pause must state,
the continuation terms a month-to-month option must disclose and which of them
holds the notice period, with optional validators for its own rules (a
continuation price rule, the meaning of a pause effect). The library keeps the
record as a plain dict in the subject's own collection and never decides who
may act. Dates are ISO ``YYYY-MM-DD`` strings and times are UTC ISO strings.
This module has no switch of its own: each subject's routes are gated by that
subject's feature switch.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from fastapi import HTTPException

PROPOSED, ACCEPTED, DECLINED, WITHDRAWN = "proposed", "accepted", "declined", "withdrawn"
RETURNED = "returned"   # a pause whose return was reviewed and recorded
MONTH_TO_MONTH = "month_to_month"
END_ON_AGREED_DATE = "end_on_agreed_date"

NOT_STARTED, ACTIVE, ENDING_SOON = "not_started", "active", "ending_soon"
CONTINUATION_SCHEDULED, CONTINUING, PAUSED, ENDED = "continuation_scheduled", "continuing", "paused", "ended"


class _Keep:
    def __repr__(self) -> str:
        return "KEEP"


KEEP: Any = _Keep()   # in ``propose``: carry the latest agreed version's value forward unchanged

Validator = Callable[[Dict[str, Any]], Optional[str]]   # returns a refusal reason, or None
# (continuation_terms, terms) -> a refusal reason or None: e.g. a continuation price rule against the term price
ContinuationValidator = Callable[[Dict[str, Any], Dict[str, Any]], Optional[str]]


@dataclass(frozen=True)
class Subject:
    kind: str
    terms_keys: Tuple[str, ...]                 # every version's terms must name these
    pause_effect_keys: Tuple[str, ...]          # every pause must state each of these effects
    continuation_terms_keys: Tuple[str, ...]    # a month-to-month option must disclose these
    notice_days_key: Optional[str] = None       # which continuation term holds the notice to end, in days
    ending_soon_days: int = 30
    validate_terms: Optional[Validator] = None
    validate_continuation: Optional[ContinuationValidator] = None   # e.g. the subject's continuation price rule
    validate_pause_effects: Optional[Validator] = None
    max_versions: int = 50
    max_pauses: int = 50
    ending_soon_days_key: Optional[str] = None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _today(today: Optional[str]) -> str:
    return today or datetime.now(timezone.utc).date().isoformat()


def _day(value: Any) -> Optional[str]:
    try:
        return date.fromisoformat(value).isoformat() if isinstance(value, str) else None
    except ValueError:
        return None


def _require_day(value: Any, name: str) -> str:
    out = _day(value)
    if not out:
        raise HTTPException(422, f"{name} is a date (YYYY-MM-DD).")
    return out


def _plus(day: str, days: int) -> str:
    return (date.fromisoformat(day) + timedelta(days=days)).isoformat()


def _require(keys: Tuple[str, ...], given: Any, what: str, check: Optional[Validator]) -> Dict[str, Any]:
    if not isinstance(given, dict):
        raise HTTPException(422, f"{what} must be an object.")
    missing = [k for k in keys if k not in given or given[k] is None]
    if missing:
        raise HTTPException(422, f"{what} must state: {', '.join(missing)}.")
    why = check(dict(given)) if check else None
    if why:
        raise HTTPException(422, why)
    return dict(given)


def _hash(material: Dict[str, Any]) -> str:
    raw = json.dumps(material, sort_keys=True, separators=(",", ":"), default=str).encode()
    return hashlib.sha256(raw).hexdigest()


def terms_hash(version: Dict[str, Any], agreement_id: Optional[str] = None) -> str:
    """What an acceptance binds to: this agreement, this version, its terms, dates and continuation."""
    keys = ("number", "terms", "effective_from", "ends_on", "continuation", "continuation_terms")
    return _hash({"agreement": agreement_id or version.get("agreement_id"), **{k: version.get(k) for k in keys}})


def _side(agreement: Dict[str, Any], who: str) -> Optional[str]:
    if who == agreement.get("offeror_id"):
        return "offeror"
    return "acceptor" if who in (agreement.get("acceptor_ids") or []) else None


def _require_party(agreement: Dict[str, Any], who: str, what: str) -> str:
    side = _side(agreement, who)
    if not side:
        raise HTTPException(403, f"Only a party to the agreement {what}.")
    return side


def _other_side_decides(agreement: Dict[str, Any], proposer: str, decider: str) -> None:
    """The decider is on the other side from the proposer. A proposer no longer a party has no side, and then
    nobody can stand in as "the other side" (their own former side could otherwise approve it)."""
    side, theirs = _side(agreement, decider), _side(agreement, proposer)
    if not side or not theirs or side == theirs:
        raise HTTPException(403, "The other side of the agreement decides on a proposal.")


def _may_decide(agreement: Dict[str, Any], proposer: str, decider: str, accept: bool) -> None:
    """Accepting always needs the other side. Declining does too while the proposer is a party; once they
    have left, any current party (not the proposer) may decline, so a stranded proposal never blocks the
    agreement."""
    if accept or _side(agreement, proposer):
        _other_side_decides(agreement, proposer, decider)
    elif not _side(agreement, decider) or decider == proposer:
        raise HTTPException(403, "Only a party to the agreement declines a proposal.")


def _version(subject: Subject, agreement_id: str, *, number: int, by: str, terms: Any, effective_from: Any,
             ends_on: Any, continuation: Any, continuation_terms: Any,
             served_end: Optional[str] = None) -> Dict[str, Any]:
    start = _require_day(effective_from, "effective_from")
    end = _day(ends_on) if ends_on is not None else None
    if ends_on is not None and not end:
        raise HTTPException(422, "ends_on is a date (YYYY-MM-DD) or null.")
    if continuation not in (None, MONTH_TO_MONTH):
        raise HTTPException(422, f"continuation is null or {MONTH_TO_MONTH}.")
    if continuation and not end:
        raise HTTPException(422, "Month-to-month continuation follows a fixed term, so it needs ends_on.")
    # A change made while continuing keeps the fixed term already served (``served_end``, the end of the
    # continuing version it replaces) and continues month to month; any other past end is refused.
    if end and end < start and not (continuation == MONTH_TO_MONTH and served_end and end == served_end):
        raise HTTPException(422, "ends_on is on or after effective_from (a change made while continuing keeps "
                                 "the fixed term already served).")
    main_terms = _require(subject.terms_keys, terms, "terms", subject.validate_terms)
    cont_terms = None
    if continuation:
        cont_terms = _require(subject.continuation_terms_keys, continuation_terms, "continuation_terms", None)
        why = subject.validate_continuation(dict(cont_terms), dict(main_terms)) if subject.validate_continuation \
            else None
        if why:
            raise HTTPException(422, why)
    if cont_terms and subject.notice_days_key:
        notice = cont_terms.get(subject.notice_days_key)
        if not isinstance(notice, int) or isinstance(notice, bool) or not 0 <= notice <= 366:
            raise HTTPException(422, f"continuation_terms.{subject.notice_days_key} is a whole number of days.")
    row = {"agreement_id": agreement_id, "number": number, "status": PROPOSED,
           "terms": main_terms,
           "effective_from": start, "ends_on": end, "continuation": continuation,
           "continuation_terms": cont_terms, "proposed_by": by, "proposed_at": _now(),
           "decided_by": None, "decided_at": None}
    row["terms_hash"] = terms_hash(row)
    return row


def new_agreement(subject: Subject, *, subject_id: str, offeror_id: str, acceptor_ids: List[str], terms: Any,
                  effective_from: Any, ends_on: Any = None, continuation: Any = None,
                  continuation_terms: Any = None, today: Optional[str] = None) -> Dict[str, Any]:
    """A new agreement whose first version is proposed by the offeror and waits for an acceptor."""
    acceptors = sorted({a for a in acceptor_ids or [] if isinstance(a, str) and a})
    if not acceptors or offeror_id in acceptors:
        raise HTTPException(422, "An agreement needs an acceptor other than the person offering it.")
    if _require_day(effective_from, "effective_from") < _today(today):
        raise HTTPException(422, "An agreement takes effect today or later.")
    agreement_id = f"agr_{uuid.uuid4().hex[:24]}"
    first = _version(subject, agreement_id, number=1, by=offeror_id, terms=terms, effective_from=effective_from,
                     ends_on=ends_on, continuation=continuation, continuation_terms=continuation_terms)
    return {"id": agreement_id, "subject_kind": subject.kind, "subject_id": subject_id, "offeror_id": offeror_id,
            "acceptor_ids": acceptors, "versions": [first], "pauses": [], "end_decisions": [],
            "created_at": _now(), "revision": 0}


def agreed_baseline(subject: Subject, *, subject_id: str, offeror_id: str, acceptor_ids: List[str], terms: Any,
                    effective_from: Any, agreed_by: str, agreed_at: str) -> Dict[str, Any]:
    """An agreement already agreed elsewhere (a signed document, FF-30-R009), recorded as its accepted version 1, so
    every later change to it is a proposal under QR-103. Its date may be past: it records what was agreed, it does not
    agree anything now."""
    acceptors = sorted({a for a in acceptor_ids or [] if isinstance(a, str) and a})
    if not acceptors or offeror_id in acceptors:
        raise HTTPException(422, "An agreement needs an acceptor other than the person offering it.")
    agreement_id = f"agr_{uuid.uuid4().hex[:24]}"
    first = _version(subject, agreement_id, number=1, by=offeror_id, terms=terms, effective_from=effective_from,
                     ends_on=None, continuation=None, continuation_terms=None)
    first.update(status=ACCEPTED, decided_by=agreed_by, decided_at=agreed_at)
    return {"id": agreement_id, "subject_kind": subject.kind, "subject_id": subject_id, "offeror_id": offeror_id,
            "acceptor_ids": acceptors, "versions": [first], "pauses": [], "end_decisions": [],
            "created_at": _now(), "revision": 0}


def _find(rows: List[Dict[str, Any]], key: str, value: Any, what: str) -> Dict[str, Any]:
    row = next((r for r in rows or [] if r.get(key) == value), None)
    if not row:
        raise HTTPException(404, f"{what} not found")
    return row


def _replace(rows: List[Dict[str, Any]], key: str, new: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [new if r.get(key) == new[key] else r for r in rows]


def _pending(agreement: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    return next((v for v in agreement.get("versions") or [] if v.get("status") == PROPOSED), None)


def governing_version(agreement: Dict[str, Any], on: str) -> Optional[Dict[str, Any]]:
    """The accepted version in force on ``on``: of the accepted versions whose effective date has come, the
    one agreed last (only one proposal is open at a time, so the number orders agreement). A proposed or
    declined version never governs (QR-103)."""
    accepted = [v for v in agreement.get("versions") or []
                if v.get("status") == ACCEPTED and v.get("effective_from") <= on]
    return max(accepted, key=lambda v: v["number"], default=None)


def _latest_accepted(agreement: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    return max((v for v in agreement.get("versions") or [] if v.get("status") == ACCEPTED),
               key=lambda v: v["number"], default=None)


def _superseded(agreement: Dict[str, Any], number: int, effective_from: str, today: str) -> List[int]:
    """Agreed versions not yet in effect that a version numbered ``number``, taking effect on
    ``effective_from``, would replace before they ever govern: those starting on or after it. One starting
    earlier still governs until the new one takes effect, so it is not replaced."""
    return sorted(v["number"] for v in agreement.get("versions") or []
                  if v.get("status") == ACCEPTED and v["number"] < number and v["effective_from"] > today
                  and v["effective_from"] >= effective_from)


def propose(subject: Subject, agreement: Dict[str, Any], *, by: str, terms: Any, effective_from: Any,
            ends_on: Any = KEEP, continuation: Any = KEEP, continuation_terms: Any = KEEP,
            supersede: bool = False, today: Optional[str] = None) -> Dict[str, Any]:
    """A guided change, or a renewal (unchanged or with changes): a new proposed version, one at a time.
    The term, continuation and continuation terms carry forward from the latest agreed version unless the
    proposal names them, so a price change never silently drops a continuation."""
    _require_party(agreement, by, "proposes a change")
    latest = _latest_accepted(agreement)
    decision = _end_decision(agreement, latest) if latest else None
    if decision:   # a change never revives a continuation someone has ended (QR-104: no silent migration)
        raise HTTPException(409, f"This agreement ends on {decision['ends_on']}; a change cannot undo that. "
                                 "Agree a new one instead.")
    if _pending(agreement):
        raise HTTPException(409, "A proposed change is already waiting for a decision; withdraw it first.")
    versions = agreement.get("versions") or []
    if len(versions) >= subject.max_versions:
        raise HTTPException(409, "This agreement has too many versions; start a new one.")
    if _require_day(effective_from, "effective_from") < _today(today):
        raise HTTPException(422, "A change takes effect today or later.")
    number = max(v["number"] for v in versions) + 1
    if _superseded(agreement, number, _require_day(effective_from, "effective_from"), _today(today)) \
            and not supersede:
        raise HTTPException(409, "An agreed change or renewal has not taken effect yet; this would replace it. "
                                 "Propose with supersede to replace it.")
    base = latest or {}
    served = effective_end(agreement, base) if base.get("continuation") == MONTH_TO_MONTH else None
    row = _version(subject, agreement["id"], number=number, by=by, terms=terms, served_end=served,
                   effective_from=effective_from,
                   # the end as it stands, agreed pause extensions included
                   ends_on=(effective_end(agreement, base) if base else None) if ends_on is KEEP else ends_on,
                   continuation=base.get("continuation") if continuation is KEEP else continuation,
                   continuation_terms=base.get("continuation_terms") if continuation_terms is KEEP
                   else continuation_terms)
    return {**agreement, "versions": versions + [row]}


def compare(agreement: Dict[str, Any], number: int, *, today: Optional[str] = None) -> Dict[str, Any]:
    """What a proposed version changes against the version it would follow (QR-103): the one governing the
    day before it takes effect (or today, if later). So a change to an agreement not started yet compares
    with the agreed version, and one after an agreed renewal compares with that renewal. When nothing governs
    that day (a change taking effect on or before the agreed version's own start, which it would replace), it
    compares with the latest agreed version before it, so the other side sees what moves (lead, 2 Nov 2026).
    Only versions numbered before it count, so a version already decided is never compared with a later one
    agreed since; and an accepted version keeps the versions it replaced (``replaced_versions``), which are
    never taken as governing (they never did), so it reads the same on any later day: as it read while
    proposed."""
    target = _find(agreement.get("versions"), "number", number, "Version")
    before = (date.fromisoformat(target["effective_from"]) - timedelta(days=1)).isoformat()
    replaced = set(target.get("replaced_versions") or [])
    earlier = [v for v in agreement.get("versions") or [] if v["number"] < number]
    governing = governing_version({**agreement, "versions": [v for v in earlier if v["number"] not in replaced]},
                                  max(before, _today(today)))
    current = governing or max((v for v in earlier if v.get("status") == ACCEPTED), key=lambda v: v["number"],
                               default=None) or {}
    old, new = current.get("terms") or {}, target.get("terms") or {}
    changed = {k: {"from": old.get(k), "to": new.get(k)} for k in sorted(set(old) | set(new))
               if old.get(k) != new.get(k)}
    for k in ("ends_on", "continuation", "continuation_terms"):
        if current.get(k) != target.get(k):
            changed[k] = {"from": current.get(k), "to": target.get(k)}
    if current and effective_end(agreement, current) != current.get("ends_on"):   # agreed pauses moved it
        changed.setdefault("ends_on", {"from": current.get("ends_on"), "to": target.get("ends_on")})
        changed["ends_on"]["from_effective"] = effective_end(agreement, current)
    return {"number": number, "status": target["status"], "effective_from": target["effective_from"],
            "current_number": current.get("number"), "changed": changed, "terms_hash": target["terms_hash"],
            "supersedes": list(target["replaced_versions"]) if "replaced_versions" in target
            else _superseded(agreement, number, target["effective_from"], _today(today))}


def decide(agreement: Dict[str, Any], number: int, *, by: str, accept: bool, terms_hash_seen: Optional[str],
           today: Optional[str] = None) -> Dict[str, Any]:
    """The other side approves or declines a proposed version, against the exact terms they were shown,
    and only before its effective date passes (a late acceptance would rewrite days already lived)."""
    target = _find(agreement.get("versions"), "number", number, "Version")
    if target.get("status") != PROPOSED:
        raise HTTPException(409, "This version is not waiting for a decision.")
    _may_decide(agreement, target.get("proposed_by"), by, accept)
    latest = _latest_accepted(agreement)
    if accept and latest and _end_decision(agreement, latest):   # ended since it was proposed
        raise HTTPException(409, "This agreement has been ended on its agreed date since this was proposed; "
                                 "it can no longer be accepted.")
    if accept and target["effective_from"] < _today(today):
        raise HTTPException(409, "This proposal's effective date has passed; propose it again with a new date.")
    if accept and (terms_hash_seen != target["terms_hash"]
                   or terms_hash(target, agreement["id"]) != target["terms_hash"]):
        raise HTTPException(409, "These are not the terms on record. Reload them and decide again.")
    decided = {**target, "status": ACCEPTED if accept else DECLINED, "decided_by": by, "decided_at": _now()}
    if accept:   # kept, so a later compare shows what this replaced, whatever day it is read (lead, 2 Nov 2026)
        decided["replaced_versions"] = _superseded(agreement, number, target["effective_from"], _today(today))
    return {**agreement, "versions": _replace(agreement["versions"], "number", decided)}


def withdraw(agreement: Dict[str, Any], number: int, *, by: str) -> Dict[str, Any]:
    target = _find(agreement.get("versions"), "number", number, "Version")
    if target.get("status") != PROPOSED or target.get("proposed_by") != by:
        raise HTTPException(409, "Only the person who proposed a pending version withdraws it.")
    gone = {**target, "status": WITHDRAWN, "decided_by": by, "decided_at": _now()}
    return {**agreement, "versions": _replace(agreement["versions"], "number", gone)}


def _accepted_pauses(agreement: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [p for p in agreement.get("pauses") or [] if p.get("status") in (ACCEPTED, RETURNED)]


def effective_end(agreement: Dict[str, Any], version: Dict[str, Any]) -> Optional[str]:
    """The fixed end date, moved only by the days agreed pauses inside the term explicitly added (QR-106)."""
    if not version.get("ends_on"):
        return None
    extra = sum(int(p.get("end_date_effect_days") or 0) for p in _accepted_pauses(agreement)
                if p.get("version") == version["number"])
    return _plus(version["ends_on"], extra)


def _shift(start: date, n: int) -> date:
    y, m = divmod(start.month - 1 + n, 12)
    year, month = start.year + y, m + 1
    last = (date(year + (month == 12), month % 12 + 1, 1) - timedelta(days=1)).day
    return date(year, month, min(start.day, last))


def month_period(first: str, on: str) -> Tuple[str, str]:
    """The monthly continuation period containing ``on``: periods start on ``first``'s day of the month,
    clamped to short months, and each runs to the day before the next starts."""
    start, day = date.fromisoformat(first), date.fromisoformat(on)
    k = max(0, (day.year - start.year) * 12 + (day.month - start.month))   # never too low: a calendar month
    while k > 0 and _shift(start, k) > day:                                   # back one when the day falls
        k -= 1                                                                # before this month's (clamped) start
    return _shift(start, k).isoformat(), (_shift(start, k + 1) - timedelta(days=1)).isoformat()


def _end_decision(agreement: Dict[str, Any], version: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The end decision in force on this version (a withdrawn one ends nothing)."""
    return next((d for d in agreement.get("end_decisions") or []
                 if d.get("choice") == END_ON_AGREED_DATE and d.get("version") == version["number"]
                 and d.get("status") != WITHDRAWN), None)


def _renewed(agreement: Dict[str, Any], version: Dict[str, Any]) -> bool:
    """A later agreed version that runs beyond this one's end (open-ended, continuing or ending later)."""
    end = effective_end(agreement, version)
    return any(v.get("status") == ACCEPTED and v["number"] > version["number"]
               and (not v.get("ends_on") or v.get("continuation") == MONTH_TO_MONTH
                    or (end and (effective_end(agreement, v) or "") > end))
               for v in agreement["versions"])


def end_on_agreed_date(subject: Subject, agreement: Dict[str, Any], *, by: str,
                       today: Optional[str] = None) -> Dict[str, Any]:
    """Either party ends the agreement on its agreed date (QR-104). Before the fixed end it ends there, and
    any accepted continuation does not start. During a continuation it ends at the end of the monthly
    period that contains today plus the continuation's notice, never on a day already passed."""
    _require_party(agreement, by, "ends it")
    now = _today(today)
    current = governing_version(agreement, now)
    if not current or not current.get("ends_on"):
        raise HTTPException(409, "Only a fixed-term agreement in force ends on its agreed date.")
    if _end_decision(agreement, current):
        raise HTTPException(409, "This agreement already ends on an agreed date.")
    if _renewed(agreement, current):
        raise HTTPException(409, "An agreed renewal follows; change or end that version instead.")
    end = effective_end(agreement, current)
    continues = current.get("continuation") == MONTH_TO_MONTH
    if now > end and not continues:
        raise HTTPException(409, "This agreement has already ended.")
    terms = current.get("continuation_terms") or {}
    notice = int(terms.get(subject.notice_days_key) or 0) if continues and subject.notice_days_key else 0
    noticed = _plus(now, notice)
    # The fixed end, or, when the accepted continuation's notice runs past it, the end of that month.
    ends = end if noticed <= end else month_period(_plus(end, 1), noticed)[1]
    decision = {"id": f"end_{uuid.uuid4().hex[:16]}", "choice": END_ON_AGREED_DATE, "status": ACCEPTED,
                "withdrawal": None, "version": current["number"], "ends_on": ends, "by": by,
                "at": _now()}
    return {**agreement, "end_decisions": list(agreement.get("end_decisions") or []) + [decision]}


def _pause_on(agreement: Dict[str, Any], day: str) -> Optional[Dict[str, Any]]:
    """The agreed pause covering ``day``, including one since returned (it still covered that day)."""
    return next((p for p in _accepted_pauses(agreement)
                 if p["starts_on"] <= day and (p.get("returned_on") or "9999-12-31") > day), None)


def _days_until(day: str, later: str) -> int:
    return (date.fromisoformat(later) - date.fromisoformat(day)).days


def state_on(subject: Subject, agreement: Dict[str, Any], on: Optional[str] = None) -> Dict[str, Any]:
    """Where the agreement stands on a day: which version governs, its end, any pause, and the state."""
    day = _today(on)
    version = governing_version(agreement, day)
    pending = _pending(agreement)
    live = pending if pending and pending["effective_from"] >= day else None
    out: Dict[str, Any] = {"on": day, "version": (version or {}).get("number"),
                           "pending_version": (live or {}).get("number"),
                           "expired_proposal": (pending or {}).get("number") if pending and not live else None,
                           "ends_on": None, "period": None, "continuation_terms": None, "pause": None}
    if not version:
        return {**out, "state": NOT_STARTED}
    end = effective_end(agreement, version)
    decision = _end_decision(agreement, version)
    out["ends_on"] = decision["ends_on"] if decision else end
    reminder_days = subject.ending_soon_days
    if subject.ending_soon_days_key:
        reminder_days = version["terms"].get(subject.ending_soon_days_key, reminder_days)
        if type(reminder_days) is not int or reminder_days < 0:
            raise HTTPException(409, "The recorded reminder needs review.")
    continues = version.get("continuation") == MONTH_TO_MONTH
    if end and day > end:
        if not continues or (decision and day > decision["ends_on"]):
            return {**out, "state": ENDED}
        start, stop = month_period(_plus(end, 1), day)
        out.update({"period": {"starts_on": start, "ends_on": stop},
                    "continuation_terms": version.get("continuation_terms")})
        state = ENDING_SOON if decision and _days_until(day, decision["ends_on"]) <= reminder_days \
            else CONTINUING
    elif end and not _renewed(agreement, version) and _days_until(day, end) <= reminder_days:
        state = CONTINUATION_SCHEDULED if continues and not decision else ENDING_SOON
    else:
        state = ACTIVE
    pause = _pause_on(agreement, day)
    if pause:
        out["pause"] = {**{k: pause.get(k) for k in ("id", "starts_on", "expected_return_on", "effects",
                                                     "end_date_effect_days", "returned_on")},
                        # it stays paused until the return is reviewed and recorded (QR-106)
                        "return_due": day >= pause["expected_return_on"]}
        return {**out, "state": PAUSED, "underlying_state": state}
    return {**out, "state": state}


def _pause_hash(agreement_id: str, pause: Dict[str, Any]) -> str:
    keys = ("id", "version", "starts_on", "expected_return_on", "effects", "end_date_effect_days")
    return _hash({"agreement": agreement_id, **{k: pause.get(k) for k in keys}})


def propose_pause(subject: Subject, agreement: Dict[str, Any], *, by: str, starts_on: Any,
                  expected_return_on: Any, effects: Any, end_date_effect_days: Any = 0,
                  today: Optional[str] = None) -> Dict[str, Any]:
    """An agreed temporary pause, stating each effect the subject requires (QR-106). One open proposal at a
    time, never overlapping another agreed pause, and an end-date effect only inside the fixed term."""
    _require_party(agreement, by, "proposes a pause")
    pauses = list(agreement.get("pauses") or [])
    if any(p.get("status") == PROPOSED for p in pauses):
        raise HTTPException(409, "A proposed pause is already waiting for a decision; withdraw it first.")
    if len(pauses) >= subject.max_pauses:
        raise HTTPException(409, "This agreement has too many pauses.")
    start = _require_day(starts_on, "starts_on")
    back = _require_day(expected_return_on, "expected_return_on")
    if start < _today(today) or back <= start:
        raise HTTPException(422, "A pause starts today or later and its expected return is after its start.")
    for other in _accepted_pauses(agreement):
        if start < (other.get("returned_on") or "9999-12-31") and other["starts_on"] < back:
            raise HTTPException(409, "This overlaps another agreed pause.")
    current = governing_version(agreement, start)
    if not current or state_on(subject, agreement, start)["state"] in (ENDED, NOT_STARTED):
        raise HTTPException(409, "A pause applies to an agreement in force on its start date.")
    if not isinstance(end_date_effect_days, int) or isinstance(end_date_effect_days, bool) \
            or not 0 <= end_date_effect_days <= 366:
        raise HTTPException(422, "end_date_effect_days is a whole number of days from 0 to 366.")
    end = effective_end(agreement, current)
    if end_date_effect_days and (not end or start > end):
        raise HTTPException(422, "Only a pause inside a fixed term can move its end date.")
    if end_date_effect_days and (_end_decision(agreement, current) or _renewed(agreement, current)):
        raise HTTPException(409, "The end of this term is already settled (an agreed end or renewal); a pause "
                                 "cannot move it.")
    row = {"id": f"pause_{uuid.uuid4().hex[:16]}", "status": PROPOSED, "version": current["number"],
           "starts_on": start, "expected_return_on": back,
           "effects": _require(subject.pause_effect_keys, effects, "effects", subject.validate_pause_effects),
           "end_date_effect_days": end_date_effect_days, "proposed_by": by, "proposed_at": _now(),
           "decided_by": None, "decided_at": None, "returned_on": None, "return_review": None}
    row["effects_hash"] = _pause_hash(agreement["id"], row)
    return {**agreement, "pauses": pauses + [row]}


def decide_pause(agreement: Dict[str, Any], pause_id: str, *, by: str, accept: bool,
                 effects_hash_seen: Optional[str], today: Optional[str] = None) -> Dict[str, Any]:
    """The other side accepts or declines a pause, as shown to them and before it starts."""
    pause = _find(agreement.get("pauses"), "id", pause_id, "Pause")
    if pause.get("status") != PROPOSED:
        raise HTTPException(409, "This pause is not waiting for a decision.")
    _may_decide(agreement, pause.get("proposed_by"), by, accept)
    if accept and pause["starts_on"] < _today(today):
        raise HTTPException(409, "This pause's start date has passed; propose it again with new dates.")
    version = _find(agreement.get("versions"), "number", pause.get("version"), "Version")
    if accept and pause.get("end_date_effect_days") and (_end_decision(agreement, version)
                                                         or _renewed(agreement, version)):
        raise HTTPException(409, "The end of this term has been settled since this pause was proposed; it can "
                                 "no longer move it.")
    if accept and (effects_hash_seen != pause.get("effects_hash")
                   or _pause_hash(agreement["id"], pause) != pause.get("effects_hash")):
        raise HTTPException(409, "These are not the pause terms on record. Reload them and decide again.")
    done = {**pause, "status": ACCEPTED if accept else DECLINED, "decided_by": by, "decided_at": _now()}
    return {**agreement, "pauses": _replace(agreement["pauses"], "id", done)}


def withdraw_pause(agreement: Dict[str, Any], pause_id: str, *, by: str) -> Dict[str, Any]:
    pause = _find(agreement.get("pauses"), "id", pause_id, "Pause")
    if pause.get("status") != PROPOSED or pause.get("proposed_by") != by:
        raise HTTPException(409, "Only the person who proposed a pending pause withdraws it.")
    gone = {**pause, "status": WITHDRAWN, "decided_by": by, "decided_at": _now()}
    return {**agreement, "pauses": _replace(agreement["pauses"], "id", gone)}


def record_return(agreement: Dict[str, Any], pause_id: str, *, by: str, returned_on: Any, review: Any,
                  today: Optional[str] = None) -> Dict[str, Any]:
    """The return is reviewed and recorded before services resume (QR-106); nothing resumes on its own."""
    _require_party(agreement, by, "records a return")
    pause = _find(agreement.get("pauses"), "id", pause_id, "Pause")
    if pause.get("status") != ACCEPTED:
        raise HTTPException(409, "Only an agreed pause that has not returned has a return.")
    back = _require_day(returned_on, "returned_on")
    if back != _today(today) or back <= pause["starts_on"]:
        raise HTTPException(422, "A return is recorded on the day services resume (today), after the pause began; "
                                 "earlier paused days stay paused.")
    if not isinstance(review, str) or not review.strip() or len(review) > 2000:
        raise HTTPException(422, "review is a short note of what was checked before resuming.")
    done = {**pause, "status": RETURNED, "returned_on": back,
            "return_review": {"by": by, "note": review.strip(), "at": _now()}}
    return {**agreement, "pauses": _replace(agreement["pauses"], "id", done)}


async def save(db, collection: str, before: Dict[str, Any], after: Dict[str, Any]) -> Dict[str, Any]:
    """Write ``after`` only if nobody changed the record since ``before`` was read."""
    rev = before.get("revision", 0)
    body = {k: v for k, v in after.items() if k not in ("_id", "revision")}
    result = await db[collection].update_one({"id": before["id"], "revision": rev},
                                             {"$set": {**body, "revision": rev + 1, "updated_at": _now()}})
    if result.matched_count != 1:
        raise HTTPException(409, "The agreement changed. Reload it and try again.")
    return await db[collection].find_one({"id": before["id"]}, {"_id": 0})


def _standing_decision(agreement: Dict[str, Any], decision_id: str) -> Dict[str, Any]:
    if not isinstance(decision_id, str) or not decision_id:
        raise HTTPException(404, "End decision not found")
    decision = _find(agreement.get("end_decisions"), "id", decision_id, "End decision")
    if decision.get("status") == WITHDRAWN:
        raise HTTPException(409, "This end decision was already withdrawn.")
    return decision


def propose_end_withdrawal(agreement: Dict[str, Any], decision_id: str, *, by: str,
                           today: Optional[str] = None) -> Dict[str, Any]:
    """The party who chose to end asks to withdraw that choice, before the end date (founder, 28 Oct 2026)."""
    _require_party(agreement, by, "asks to withdraw an end")
    decision = _standing_decision(agreement, decision_id)
    if decision.get("by") != by:
        raise HTTPException(403, "Only the party who chose to end asks to withdraw that choice.")
    if _today(today) >= decision["ends_on"]:
        raise HTTPException(409, "The end date has come; the agreement ends as chosen.")
    if (decision.get("withdrawal") or {}).get("status") == PROPOSED:
        raise HTTPException(409, "A withdrawal is already waiting for the other side.")
    withdrawal = {"status": PROPOSED, "proposed_at": _now(), "decided_by": None, "decided_at": None}
    return {**agreement, "end_decisions": _replace(agreement["end_decisions"], "id",
                                                   {**decision, "withdrawal": withdrawal})}


def decide_end_withdrawal(agreement: Dict[str, Any], decision_id: str, *, by: str, accept: bool,
                          today: Optional[str] = None) -> Dict[str, Any]:
    """The other side consents (the end decision is withdrawn) or declines (it stands), before the end date."""
    decision = _standing_decision(agreement, decision_id)
    withdrawal = decision.get("withdrawal") or {}
    if withdrawal.get("status") != PROPOSED:
        raise HTTPException(409, "No withdrawal is waiting for a decision.")
    _other_side_decides(agreement, decision.get("by"), by)
    if accept and _today(today) >= decision["ends_on"]:
        raise HTTPException(409, "The end date has come; the agreement ends as chosen.")
    done = {**withdrawal, "status": ACCEPTED if accept else DECLINED, "decided_by": by, "decided_at": _now()}
    updated = {**decision, "withdrawal": done, **({"status": WITHDRAWN, "withdrawn_at": _now()} if accept else {})}
    return {**agreement, "end_decisions": _replace(agreement["end_decisions"], "id", updated)}


def cancel_end_withdrawal(agreement: Dict[str, Any], decision_id: str, *, by: str) -> Dict[str, Any]:
    """The party who asked takes the request back; the end decision stands."""
    decision = _standing_decision(agreement, decision_id)
    withdrawal = decision.get("withdrawal") or {}
    if withdrawal.get("status") != PROPOSED or decision.get("by") != by:
        raise HTTPException(409, "Only the party who asked takes back a pending withdrawal.")
    done = {**withdrawal, "status": WITHDRAWN, "decided_by": by, "decided_at": _now()}
    return {**agreement, "end_decisions": _replace(agreement["end_decisions"], "id", {**decision, "withdrawal": done})}
