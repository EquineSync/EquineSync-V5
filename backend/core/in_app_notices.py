"""The one way an in-app notification row is created (founder C47, PR 2).

"Any communication with minor must always have guardian attached regardless of
sender." Every writer of a ``notifications`` row (the bell) calls one of the
three functions here instead of the collection, and a source scan
(tests/test_in_app_notice_chokepoint.py) refuses any other creation.

They mirror the Mongo calls the writers already made, take the same arguments
and return the same result, so with C47 off (core.minor_sender_policy.in_effect)
nothing changes. With it on, a row for someone the recipient rules treat as a
minor (core.minor_communication.resolve_minor_recipients) is routed by the same
rule as a message:

- 13 to 17 with a current guardian: the minor keeps the row and each guardian
  gets a copy;
- under 13 or unknown age: the guardians get it instead (guardian-only);
- no guardian who may receive it (none current, or withheld under HLF-115):
  nothing is written, never the minor alone; except (founder C77, 3 Nov 2026,
  17:06Z) an account or billing notice (``ACCOUNT_AND_BILLING_CATEGORIES``) to an
  account holder whose age is only unknown (no record anywhere holds an age:
  core.minor_communication.no_age_on_file), which is written for them as given.
  Every other notice to them is still held, and so is any notice to someone a
  record shows is a minor.

Only a guardian whose own link to the minor stands gets a copy (the full check
HLC notices use, core.care_item_instructions.guardian_stands_for_minor: a
restricted, disputed, suspended or expired link refuses it). A copy is the same
row for that guardian, with its own stable id (``<id>:guardian:<guardian id>``,
written once, before the minor's own row), ``guardian_copy_for`` naming the
minor, the title prefixed with the minor's first name and no link (the minor's
page is not the guardian's). A writer that has already applied the rules to its
own rows (HLC notices, transfer reviews, planned rides, access notices,
broadcasts, message notices) passes ``already_routed=True`` and is written as
given. A writer whose notice reports a decision one of the guardians made writes
inside ``told_already``: that guardian counts as reached (so the minor's own row
stands as it would) but gets no copy. Marking a row read and other updates are
not creation and stay where they are.

A row that names a barn (``barn_id``) other than its reader's home barn says which one in its title and summary (the
bell shows the summary): someone who works at a second barn gets notices from it, and nothing else on the row shows
which barn they are about (the bell opens that barn for them). Rows without a barn, and rows for the reader's own
barn, are written as given. A guardian's copy says the same as the row it copies.

Every row rerouted or held while C47 is on leaves one ids-free audit row
(``minor_communication.in_app_notice_routed``: the event type, what happened and
how many guardian copies), so a notice a minor did not get is visible.
"""
from __future__ import annotations

import contextlib
import contextvars
import copy
import hashlib
import json
import logging
from typing import Any, Dict, List, Mapping, Optional, Tuple

logger = logging.getLogger(__name__)

COLLECTION = "notifications"
_COPY_DROPS = ("link", "link_label")

# Founder C77 (3 Nov 2026, 17:06Z): the notice categories that still reach an account holder whose age is unknown
# (no age on file) and who has no guardian who may receive them. A closed list: anything not named here is held.
ACCOUNT_AND_BILLING_CATEGORIES = frozenset({
    "account",           # the account holder's own account requests (testimonial consent; guardian document copies)
    "billing",           # invoices, payments, payment recovery, refunds, disputes, chargebacks, barn credit
    "trainer_packages",  # lesson package purchases, credits and expiry
})


class _Result:
    """What a write returns when the minor's own row was not written: ``held`` (nobody got it) or
    ``guardian_only`` (only the guardians did). See ``outcome``."""

    acknowledged = True

    def __init__(self, inserted_id: Any = None, upserted_id: Any = None, inserted_ids: Optional[List[Any]] = None,
                 held: bool = False, guardian_only: bool = False):
        self.inserted_id = inserted_id
        self.upserted_id = upserted_id
        self.inserted_ids = inserted_ids or []
        self.matched_count = 0
        self.modified_count = 0
        self.held = held
        self.guardian_only = guardian_only


HELD = "held"
GUARDIAN_ONLY = "guardian_only"


def outcome(result: Any) -> Optional[str]:
    """For a caller that records delivery: ``HELD`` when the row reached nobody (a minor with no guardian who
    may receive it), ``GUARDIAN_ONLY`` when only the guardians got it, None when the row was written as given."""
    if getattr(result, "held", False) is True:
        return HELD
    if getattr(result, "guardian_only", False) is True:
        return GUARDIAN_ONLY
    return None


def _collection(db):
    return db.notifications


# Guardians a caller already knows must not get a copy of the row it is about to write (a guardian withheld, under
# HLF-115, for another of the reader's profiles than the one routing reads). Set with excluding_guardians, so the
# writers' signatures (which tests stub) stay as they are; copies are left out before anything is written.
_EXCLUDED_GUARDIANS: contextvars.ContextVar = contextvars.ContextVar("in_app_notices_excluded_guardians",
                                                                    default=frozenset())


@contextlib.contextmanager
def excluding_guardians(guardian_ids):
    """Within this block, routing copies no row to these guardians (birthdate corrections, #1512's review)."""
    token = _EXCLUDED_GUARDIANS.set(frozenset(str(g) for g in guardian_ids or ()))
    try:
        yield
    finally:
        _EXCLUDED_GUARDIANS.reset(token)


# Guardians who already know what the row says, because they made the decision it reports (FF-24-R003) or were sent
# their own notice of it (core/lesson_notices.deliver). Unlike an excluded guardian, each still counts as a guardian
# the row reached: a 13 to 17 reader keeps their own row and an under-13's row is not held. They just get no copy.
# Set with told_already.
_TOLD_GUARDIANS: contextvars.ContextVar = contextvars.ContextVar("in_app_notices_told_guardians", default=frozenset())
# Marks such a guardian's entry in _decide's copies: counted like a copy, never written (_write_copies, _written).
_TOLD = "told_already"


@contextlib.contextmanager
def told_already(guardian_ids):
    """Within this block, routing writes these guardians no copy but counts them as told."""
    token = _TOLD_GUARDIANS.set(frozenset(str(g) for g in guardian_ids or () if g))
    try:
        yield
    finally:
        _TOLD_GUARDIANS.reset(token)


def _written(copies: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The copies that are rows to write: all of them, but for a guardian already told."""
    return [c for c in copies if not c.get(_TOLD)]


def _in_effect() -> bool:
    from core.minor_sender_policy import in_effect  # call time: harnesses stub core modules
    return in_effect()


async def _first_name(db, user_id: str) -> str:
    row = await db.users.find_one({"id": user_id}, {"_id": 0, "full_name": 1})
    name = str((row or {}).get("full_name") or "").strip()
    return name.split()[0] if name else "your rider"


def _base(doc: Mapping[str, Any], filter: Optional[Mapping[str, Any]] = None) -> str:
    """A stable id to derive copy ids from: the row's (or the upsert key's) id, else a hash of the upsert filter."""
    if filter:   # an upsert: its key decides, never a row id that may be new on each retry
        for key in ("_id", "id"):
            if filter.get(key):
                return str(filter[key])
        return "n" + hashlib.sha256(json.dumps(filter, sort_keys=True, default=str).encode()).hexdigest()[:24]
    for key in ("_id", "id"):
        if doc.get(key):
            return str(doc[key])
    return ""


async def _note(db, doc: Mapping[str, Any], keep: bool, copies: List[Dict[str, Any]]) -> None:
    """One ids-free audit row for a row C47 changed (fail-open, like every audit write)."""
    from core import audit  # call time: harnesses stub core modules
    written = _written(copies)
    told = len(copies) - len(written)
    if keep and not copies:     # changed yet kept alone: only the C77 account or billing notice
        outcome = "account_notice_unknown_age"
    elif keep and not written:  # kept, and every guardian it reached already knew
        outcome = "guardian_already_told"
    else:
        outcome = "held_no_guardian" if not keep and not copies else ("guardian_only" if not keep else "guardian_copied")
    if outcome == "held_no_guardian":
        logger.info("in-app notice held: no guardian may receive it (event_type=%s)", doc.get("event_type"))
    await audit.record(action="minor_communication.in_app_notice_routed", user=None, request=None,
                       barn_id=doc.get("barn_id"), resource_type="notification", resource_id=None,
                       metadata={"event_type": doc.get("event_type"), "outcome": outcome, "guardian_copies": len(written),
                                 **({"guardians_already_told": told} if told else {})},
                       _db=db)


async def _decide(db, doc: Mapping[str, Any], base: str) -> Tuple[bool, bool, List[Dict[str, Any]]]:
    """(the rules changed this row, keep it for its own reader, guardian copies to write)."""
    uid = str(doc.get("user_id") or "").strip()
    if not uid:
        return False, True, []
    from core import minor_communication
    from core.minor_communication import RULE_GUARDIAN_COPY, guardians_judged_by_the_caller, resolve_minor_recipients
    with guardians_judged_by_the_caller():   # each guardian is judged below, with no scope, as HLC notices are
        resolved = await resolve_minor_recipients(db, barn_id=str(doc.get("barn_id") or "primary"), user_ids=[uid])
    if not resolved:
        return False, True, []
    item = resolved[0]
    from core.care_item_instructions import guardian_stands_for_minor
    excluded = _EXCLUDED_GUARDIANS.get()
    guardians = [str(g) for g in item.get("guardian_user_ids") or []
                 if g and str(g) != uid and str(g) not in excluded and await guardian_stands_for_minor(db, str(g), item)]
    keep = item.get("rule") == RULE_GUARDIAN_COPY and bool(guardians)
    if not guardians:
        if (str(item.get("minor_status") or "") == "unknown" and doc.get("category") in ACCOUNT_AND_BILLING_CATEGORIES
                and await minor_communication.no_age_on_file(db, user_id=uid)):
            return True, True, []        # founder C77: the account holder's own account or billing notice
        return True, False, []
    told = _TOLD_GUARDIANS.get()
    name = await _first_name(db, uid)
    copies = [{"user_id": gid, _TOLD: True} for gid in guardians if gid in told]   # counted, never written
    for gid in (g for g in guardians if g not in told):
        row = copy.deepcopy(dict(doc))
        for key in _COPY_DROPS:
            row.pop(key, None)
        row.update({"user_id": gid, "guardian_copy_for": uid,
                    "title": f"For {name}: {row.get('title') or ''}".strip()[:200]})
        new_id = f"{base}:guardian:{gid}" if base else None
        if new_id:
            row["id"] = row["_id"] = new_id
        else:
            row.pop("_id", None)
        copies.append(row)
    return True, keep, copies


async def _write_copies(db, copies: List[Dict[str, Any]], session: Any = None) -> Tuple[Any, int]:
    """Each copy written once (an upsert on its own id), in the caller's session if any."""
    extra = {"session": session} if session is not None else {}
    last, created = None, 0
    for row in _written(copies):
        if row.get("_id") is not None:
            last = await _collection(db).update_one({"_id": row["_id"]}, {"$setOnInsert": row}, upsert=True, **extra)
            created += 1 if getattr(last, "upserted_id", None) is not None else 0
        else:
            last = await _collection(db).insert_one(row, **extra)
            created += 1
    return last, created


async def _named(db, row: Mapping[str, Any]) -> Dict[str, Any]:
    """The row, with the barn in its title and summary when that isn't the reader's home barn. A lookup that
    fails leaves them as they were: the notice matters more than the label."""
    barn_id, uid, title = row.get("barn_id"), row.get("user_id"), row.get("title")
    if not barn_id or not uid or not isinstance(title, str):
        return row
    try:
        from core.tenancy import find_barn_doc, resolve_barn_id
        person = await db.users.find_one({"id": uid}, {"_id": 0, "barn_id": 1})
        if person is None or resolve_barn_id(person) == barn_id:
            return row
        name = ((await find_barn_doc(db, barn_id, {"_id": 0, "name": 1})) or {}).get("name")
    except Exception:
        logger.warning("The barn name for an inbox notice was unavailable")
        return row
    if not isinstance(name, str) or not name.strip():
        return row
    named = dict(row)
    for field in ("title", "summary"):  # a writer's own text may already name the barn
        if isinstance(row.get(field), str) and name not in row[field]:
            named[field] = f"{name}: {row[field]}"
    return named


async def insert_one(db, doc: Dict[str, Any], *, already_routed: bool = False, **kwargs) -> Any:
    """``db.notifications.insert_one(doc, **kwargs)``, routed for a minor reader while C47 is on."""
    doc = await _named(db, doc)
    if already_routed or not _in_effect():
        return await _collection(db).insert_one(doc, **kwargs)
    changed, keep, copies = await _decide(db, doc, _base(doc))
    copied, _n = await _write_copies(db, copies, kwargs.get("session"))
    result = await _collection(db).insert_one(doc, **kwargs) if keep else None
    if changed:
        await _note(db, doc, keep, copies)
    if result is not None:
        return result
    return _Result(inserted_id=getattr(copied, "upserted_id", None) or getattr(copied, "inserted_id", None),
                   held=not copies, guardian_only=bool(copies))


async def insert_many(db, docs: List[Dict[str, Any]], *, already_routed: bool = False, **kwargs) -> Any:
    """``db.notifications.insert_many(docs, **kwargs)``, each row routed while C47 is on."""
    named = [await _named(db, doc) for doc in docs]
    if any(new is not old for new, old in zip(named, docs)):
        docs = named
    if already_routed or not _in_effect():
        return await _collection(db).insert_many(docs, **kwargs)
    kept, notes = [], []
    for doc in docs:
        changed, keep, copies = await _decide(db, doc, _base(doc))
        await _write_copies(db, copies, kwargs.get("session"))
        if keep:
            kept.append(doc)
        if changed:
            notes.append((doc, keep, copies))
    result = await _collection(db).insert_many(kept, **kwargs) if kept else _Result()
    for doc, keep, copies in notes:
        await _note(db, doc, keep, copies)
    return result


async def _upsert_routing(db, row, key, notified_guardians):
    changed, keep, copies = await _decide(db, row, _base(row, key))
    if notified_guardians is not None and copies:
        if any(copy["user_id"] not in notified_guardians for copy in copies):
            return False, False, [], _Result(held=True)
        if not keep:
            return False, False, [], _Result(guardian_only=True)
        # The caller has already fulfilled the guardian copies.
        return False, True, [], None
    return changed, keep, copies, None


async def direct_inbox_available(db, row, *, notified_guardians):
    """Project the preverified caller's current direct inbox decision without performing the upsert."""
    if not _in_effect():
        return True
    _, keep, _, refusal = await _upsert_routing(db, row, {"_id": row["id"]}, notified_guardians)
    return keep and refusal is None


async def update_one(db, filter: Dict[str, Any], update: Dict[str, Any], *, upsert: bool = False,
                     already_routed: bool = False, notified_guardians=None, **kwargs) -> Any:
    """An upsert that creates a row (``{"$setOnInsert": row}``, ``upsert=True``), routed while C47 is on.
    Any other update is passed through unchanged."""
    row = (update or {}).get("$setOnInsert")
    if upsert and isinstance(row, dict) and set(update) == {"$setOnInsert"}:
        named = await _named(db, row)
        if named is not row:
            row, update = named, {"$setOnInsert": named}
    if (already_routed or not _in_effect() or not upsert or not isinstance(row, dict)
            or set(update) != {"$setOnInsert"}):
        return await _collection(db).update_one(filter, update, upsert=upsert, **kwargs)
    changed, keep, copies, refusal = await _upsert_routing(db, row, filter, notified_guardians)
    if refusal is not None:
        return refusal
    copied, created = await _write_copies(db, copies, kwargs.get("session"))
    result = await _collection(db).update_one(filter, update, upsert=True, **kwargs) if keep else None
    if changed and (created or getattr(result, "upserted_id", None) is not None or (not keep and not _written(copies))):
        await _note(db, row, keep, copies)
    if result is not None:
        return result
    return _Result(upserted_id=getattr(copied, "upserted_id", None), held=not copies, guardian_only=bool(copies))
