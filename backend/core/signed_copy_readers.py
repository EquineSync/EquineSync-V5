"""Who may open a stored signed agreement and its certificate (FF-30-R006 F1c), behind
COMMS_FEATURES=docusign_signed_copies + signature_webhook_gate.

Founder SC-2 (2026-11-22T10:56:19Z): "the signers, the issuing barn's management, trainers, and a verified guardian of
a minor's agreement". Founder SC-2r (2026-11-22T10:59:55Z): "yes, that horse's or rider's own trainers".

The agreement's signed copy is the one core/docusign_signed_copies verified and kept: the request's own, or, for a
minor's agreement, the counted guardian copy's (the request's ``guardian_consent.row_id``; a minor's request never
carries an envelope). Each kind of reader is re-checked at every read:

* **the signers** of an adult's agreement: the people its envelope went to (core/signer_copies.sent_copy);
* **a verified guardian** of a minor's agreement: a guardian who qualifies now (guardian_envelopes.still_verified, the
  guard used at send and at settlement). That includes the guardian who signed: once their link ends they no longer
  open it;
* **the issuing barn's management** (core/barn_scope.BARN_MANAGEMENT_ROLES, in the request's barn);
* **that horse's or rider's own trainers** (``own_trainer`` below): on the facts C72 already counts and, for a child
  rider's agreement that is not a lease, on the grounds core/child_rider_trainers reads (founder SC-3). No others.

Both routes apply this one rule, and the rule checks every ground itself, whoever calls it. The routes differ only in
which requests they will load: My Documents' route, the requests My Documents shows an owner, parent or rider, in
the barn core/owner_document_contexts.read_barn scopes the read to; the staff route, the requests of the signed-in
barn. So a signer with a staff role (a trainer signs a service agreement) opens their own copy on the staff route,
while their account is in that barn. Everyone else
gets ``NotFound``, which the routes turn into one 404 that names nothing: the same answer for a request that does
not exist, a copy that is not verified, a part that is not one, and the switch being off.

The bytes are read back from the private store, checked against the hash recorded when they were kept, and given
only after the audit row for the read is acknowledged (core/audit.record_required). About the agreement the row
holds ids and the hash: no title, and nobody else's name. For a trainer it also holds the ground the open rested on,
by ids (#1747 PR 2): the kind of ground, the record that satisfied it, and what tied it to the child. Like every audit row it records who acted (their id, email
address and role) and from where.
"""
from __future__ import annotations

import hashlib
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

READ_ACTION = "document_request.signed_copy.read"
DOCUMENT, CERTIFICATE = "document", "certificate"
PARTS = {DOCUMENT: "signed-agreement", CERTIFICATE: "signing-certificate"}      # part -> the served file's name
SIGNER, GUARDIAN, MANAGEMENT, TRAINER = "signer", "guardian", "management", "trainer"
HORSE, CLIENT_LINK = "horse", "client_link"          # a trainer's grounds besides a child's (core/child_rider_trainers)
KEPT, CHECKING, NOT_CHECKED = "kept", "checking", "not_checked"


class NotFound(Exception):
    """Nothing here for this person. The one refusal; it names nothing."""


class Unreadable(Exception):
    """The kept bytes cannot be given now: the store did not answer, or they are not what was hashed when kept."""


async def kept_copy(db, request: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The row that carries the agreement's verified signed copy: the request itself, or, for a minor's agreement,
    the counted guardian copy (this request's, in this barn). None while no copy is verified."""
    from core import docusign_signed_copies as copies
    from core import guardian_envelopes
    from core.document_workflows import DOCUMENT_REQUESTS_COLLECTION
    if (request.get(copies.FIELD) or {}).get("state") == copies.VERIFIED:
        return request
    counted = (request.get(guardian_envelopes.CONSENT_FIELD) or {}).get("row_id")
    if not counted:
        return None
    return await db[DOCUMENT_REQUESTS_COLLECTION].find_one(
        {"id": counted, "barn_id": request.get("barn_id"), guardian_envelopes.PARENT_FIELD: request.get("id"),
         f"{copies.FIELD}.state": copies.VERIFIED}, {"_id": 0})


def _child_footing(fact: Dict[str, Any]) -> Dict[str, Any]:
    """A child's ground as a trainer's open records it (#1747 PR 2): the kind of ground, the id of the record that
    satisfied it (and an agreement's version), and what ties it to the child."""
    from core import child_rider_trainers as rule
    record, tie = fact["record"], fact["tie"]
    footing: Dict[str, Any] = {"ground": fact["kind"], "record_id": record.get("id")}
    if fact["kind"] == rule.AGREEMENT:
        footing["version"] = (fact.get("version") or {}).get("version")
    footing["tie"] = ({"kind": rule.BY_RIDER_RECORD, "rider_id": (tie.get("rider") or {}).get("id")}
                      if tie["kind"] == rule.BY_RIDER_RECORD else {"kind": tie["kind"]})
    return footing


def _as_recorded(footing: Any) -> Optional[Dict[str, Any]]:
    """The footing as the open's required row keeps it: ids and fixed kinds only, whatever it was built from (the
    lead, 28 Nov 2026: "no names, no free text, nothing about a child beyond the ids the row already carries"). None,
    which the panel reads as "footing not recorded", where it cannot name the record that let the trainer in, or, for
    a child's ground, what tied it to the child."""
    from core import child_rider_trainers as rule
    if not isinstance(footing, dict):
        return None
    ground, rid = footing.get("ground"), footing.get("record_id")
    if ground not in (rule.LESSON, rule.PLACE, rule.AGREEMENT, HORSE, CLIENT_LINK) or not isinstance(rid, str) or not rid:
        return None
    kept: Dict[str, Any] = {"ground": ground, "record_id": rid}
    if ground == rule.AGREEMENT and isinstance(footing.get("version"), int):
        kept["version"] = footing["version"]
    if ground == HORSE and footing.get("by") in ("roster", "assignment"):
        kept["by"] = footing["by"]
    if ground in (rule.LESSON, rule.PLACE, rule.AGREEMENT):
        tie = footing.get("tie") if isinstance(footing.get("tie"), dict) else {}
        if tie.get("kind") == rule.BY_RIDER_RECORD and isinstance(tie.get("rider_id"), str) and tie.get("rider_id"):
            kept["tie"] = {"kind": rule.BY_RIDER_RECORD, "rider_id": tie["rider_id"]}
        elif tie.get("kind") in (rule.BY_LESSON, rule.BY_AGREEMENT):
            kept["tie"] = {"kind": tie["kind"]}
        else:
            return None                                   # a child's ground with no tie it can name is not said
    return kept


async def own_trainer(db, *, request: Dict[str, Any], copy: Dict[str, Any], user: Dict[str, Any]) -> bool:
    """Whether this user is that horse's or rider's own trainer for this copy (``trainer_footing``)."""
    return await trainer_footing(db, request=request, copy=copy, user=user) is not None


async def trainer_footing(db, *, request: Dict[str, Any], copy: Dict[str, Any],
                          user: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The ground this user opens the copy on as that horse's or rider's own trainer, or None. A trainer's open records
    it in its required row (#1747 PR 2).

    Founder SC-2r: "that horse's or rider's own trainers", on the facts C72 already counts (lead, 27 Nov 2026):

    * the horse: the agreement's ``horse_id`` is on this trainer's roster (trainer_authority.roster: the owner side's
      grant, a client link, a training enrollment that covers today, or the trainer owning the horse);
    * the rider: an active, live client link between this trainer and the agreement's ``subject_user_id`` in this
      barn (trainer_authority.active_link over core/trainer_clients), for a trainer who is a current member of the
      barn (trainer_authority.current_here, the check ``roster`` makes before any of its grounds counts).

    The barn's plain trainer assignment on the horse record counts only when trainer_authority.ASSIGNMENT_COUNTS
    does (C72 Q2; the founder's answer of 3 Nov 2026 is that it does not), so this rule reads that one flag and
    follows it.

    A minor's agreement has no client-link ground: a link to the minor's parent does not say which child. For a
    minor's agreement that is not a lease, the child's own trainer is the one core/child_rider_trainers finds
    (founder SC-3, SC-3r, SC-3s): a lesson still to come, a standing place not ended, or a training agreement in
    force that names the child, each tied to the child by a stored id."""
    from core import guardian_envelopes, leasee_grants, trainer_authority
    uid, barn_id = user.get("id"), request.get("barn_id")
    if (user.get("role") or "").strip().lower() != "trainer" or not isinstance(uid, str) or not uid:
        return None
    horse_id = request.get("horse_id")
    if horse_id:
        if horse_id in await trainer_authority.roster(db, barn_id, uid):
            return {"ground": HORSE, "record_id": horse_id, "by": "roster"}
        if trainer_authority.ASSIGNMENT_COUNTS:
            horse = await db.horses.find_one({"id": horse_id, "barn_id": barn_id}, {"_id": 0})
            if horse and leasee_grants.is_assigned_trainer(user, horse):
                return {"ground": HORSE, "record_id": horse_id, "by": "assignment"}
    if copy.get(guardian_envelopes.PARENT_FIELD):
        # A child rider's agreement. One that names a horse is opened through the horse only (above). For one that
        # does not, founder SC-3, SC-3r and SC-3s say which trainer is the child's own (core/child_rider_trainers):
        # the record it finds first is the one the open rests on.
        if horse_id:
            return None
        from core import child_rider_trainers
        fact = await child_rider_trainers.first_record(
            db, barn_id=barn_id, student_profile_id=request.get("subject_student_profile_id"), trainer_id=uid)
        if not fact:
            return None
        try:
            return _child_footing(fact)
        except Exception as exc:  # noqa: BLE001 - the rule let the trainer in; only what it rested on cannot be said
            logger.warning("signed copy: a trainer's ground could not be said: %s", type(exc).__name__)
            return {}                                     # let in, as today; the row says the footing is not recorded
    subject = request.get("subject_user_id")
    if not subject or not await trainer_authority.current_here(db, barn_id, uid):
        return None
    link = await trainer_authority.active_link(db, barn_id=barn_id, trainer_user_id=uid, client_user_id=subject)
    return {"ground": CLIENT_LINK, "record_id": link.get("id")} if link is not None else None


async def still_holds(db, *, request: Dict[str, Any], user: Dict[str, Any], footing: Dict[str, Any]) -> bool:
    """Whether a horse or client-link footing a trainer's open recorded is among this trainer's grounds today
    (#1747 PR 2), asked of that ground itself, with the checks ``trainer_footing`` makes for it: not of whichever
    ground the rule would try first. A child's grounds are asked of core/child_rider_trainers.records_now."""
    from core import leasee_grants, trainer_authority
    uid, barn_id = user.get("id"), request.get("barn_id")
    if (user.get("role") or "").strip().lower() != "trainer" or not isinstance(uid, str) or not uid:
        return False
    if footing.get("ground") == HORSE:
        horse_id = footing.get("record_id")
        if not horse_id or horse_id != request.get("horse_id"):
            return False
        if footing.get("by") == "roster":
            return horse_id in await trainer_authority.roster(db, barn_id, uid)
        if footing.get("by") == "assignment" and trainer_authority.ASSIGNMENT_COUNTS:
            horse = await db.horses.find_one({"id": horse_id, "barn_id": barn_id}, {"_id": 0})
            return bool(horse and leasee_grants.is_assigned_trainer(user, horse))
        return False
    if footing.get("ground") == CLIENT_LINK:
        subject = request.get("subject_user_id")
        if not subject or not await trainer_authority.current_here(db, barn_id, uid):
            return False
        link = await trainer_authority.active_link(db, barn_id=barn_id, trainer_user_id=uid, client_user_id=subject)
        return link is not None and link.get("id") == footing.get("record_id")
    return False


def manages(user: Dict[str, Any], request: Dict[str, Any]) -> bool:
    """The issuing barn's management: a management role whose barn, by the resolver the barn filter uses, is the
    request's. The reader rule and the management panel (core/signed_copy_footing) both ask this."""
    from core.barn_scope import BARN_MANAGEMENT_ROLES
    from core.tenancy import resolve_barn_id
    return (user.get("role") or "") in BARN_MANAGEMENT_ROLES and resolve_barn_id(user) == request.get("barn_id")


async def reader(db, *, request: Dict[str, Any], copy: Dict[str, Any], user: Dict[str, Any]) -> Optional[str]:
    """What this person is to this agreement's kept copy, or None (``reading``)."""
    return (await reading(db, request=request, copy=copy, user=user))[0]


async def reading(db, *, request: Dict[str, Any], copy: Dict[str, Any],
                  user: Dict[str, Any]) -> Tuple[Optional[str], Optional[Dict[str, Any]]]:
    """What this person is to this agreement's kept copy, or None: the issuing barn's management (a management role
    whose barn, by the resolver the barn filter uses, is the request's), a signer (an adult's agreement), a guardian
    verified now (a minor's agreement), or that horse's or rider's own trainer, with the ground the trainer opens on
    (one answer, so the open records the ground it was let in on). Each ground is checked here, against the request
    itself: none rests on how the caller loaded ``request``."""
    from core import guardian_envelopes, signer_copies
    uid = str(user.get("id") or "")
    if not uid:
        return None, None
    if manages(user, request):
        return MANAGEMENT, None
    if copy.get(guardian_envelopes.PARENT_FIELD):
        if await guardian_envelopes.still_verified(db, request, uid):
            return GUARDIAN, None
    else:
        sent = await signer_copies.sent_copy(db, request=request, user_id=uid)
        if sent is not None and sent.get("id") == copy.get("id"):
            return SIGNER, None
    footing = await trainer_footing(db, request=request, copy=copy, user=user)
    return (TRAINER, footing) if footing is not None else (None, None)


async def _staff_withheld(db, request: Dict[str, Any], user: Dict[str, Any]) -> bool:
    """Whether the agreement's student is withheld from this management or trainer reader (core/student_reach): they
    are answered as for anyone else, with NotFound. A signer's and a guardian's own copy are not read here."""
    from core import student_reach
    return await student_reach.request_withheld(db, user, request)


async def _stored_bytes(key: Optional[str]) -> Optional[bytes]:
    import storage
    if not key:
        return None
    try:
        return await storage.get_provider().fetch(key)
    except Exception as exc:  # noqa: BLE001 - a store that cannot answer; its text may hold a provider value
        logger.warning("the signed-copy store did not answer: %s", type(exc).__name__)
        return None


async def open_part(db, *, request: Optional[Dict[str, Any]], user: Dict[str, Any], part: str,
                    http_request: Any = None) -> Tuple[bytes, str]:
    """The bytes of one part of the agreement's kept copy and the name to serve them under, for a permitted reader.
    Raises NotFound for everyone and everything else, and Unreadable when the bytes cannot be given. The audit row
    is required before the bytes are returned."""
    from core import audit
    from core import docusign_signed_copies as copies
    if not request or not copies.enabled() or part not in PARTS:
        raise NotFound()
    copy = await kept_copy(db, request)
    kind, footing = await reading(db, request=request, copy=copy, user=user) if copy else (None, None)
    if not kind or (kind in (MANAGEMENT, TRAINER) and await _staff_withheld(db, request, user)):
        raise NotFound()
    signed = copy.get(copies.FIELD) or {}
    recorded = signed.get(f"{part}_sha256")
    data = await _stored_bytes(signed.get(f"{part}_key"))
    if data is None or not recorded or hashlib.sha256(data).hexdigest() != recorded:
        logger.warning("signed copy of document request %s could not be given: %s", request.get("id"),
                       "not read" if data is None else "hash")
        raise Unreadable()
    await audit.record_required(
        action=READ_ACTION, user=user, request=http_request, barn_id=request.get("barn_id"),
        resource_type="document_request", resource_id=request.get("id"),
        metadata={"part": part, "reader": kind, "copy_request_id": copy.get("id"), "sha256": recorded,
                  **({"footing": _as_recorded(footing)} if kind == TRAINER else {})}, _db=db)
    return data, f"{PARTS[part]}-{re.sub(r'[^A-Za-z0-9_-]', '', str(request.get('id') or ''))}.pdf"


# ---------- what the two lists say ----------

def _is_test(row: Dict[str, Any]) -> bool:
    """A DocuSign sandbox signature, by the mode the copy was kept in, else the mode its envelope was sent in."""
    from core import docusign_envelopes as envelopes
    from core import docusign_signed_copies as copies
    mode = (row.get(copies.FIELD) or {}).get("mode") or (
        (row.get(envelopes.SEND_FIELD) or {}).get("sent") or {}).get("mode")
    return mode == envelopes.MODE_SANDBOX


def _all_test(signed: List[Tuple[Dict[str, Any], str]], status: str) -> bool:
    """Whether every copy this status speaks of is a sandbox signature. A live one is never called a test."""
    return all(_is_test(copy) for copy, own in signed if own == status)


def _own_standing(row: Dict[str, Any]) -> Optional[str]:
    """Where one envelope's signed copy stands: kept, being checked, could not be checked, or nothing to say."""
    from core import docusign_signed_copies as copies
    state = (row.get(copies.FIELD) or {}).get("state")
    if state == copies.VERIFIED:
        return KEPT
    if state in (copies.FAILED, copies.MISMATCH):
        return NOT_CHECKED
    if state == copies.PENDING or copies.is_checkable(row):
        return CHECKING
    return None


async def standing(db, requests: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """For the requests with something to say: {request id: {"status", "test", "copy"}}. A request with an envelope
    of its own is read from itself. A minor's request is read from its guardian copies: kept once the counted copy
    is verified; being checked while a signed copy still is; could not be checked when every signed copy ended so."""
    from core import guardian_envelopes
    from core.document_workflows import DOCUMENT_REQUESTS_COLLECTION
    out: Dict[str, Dict[str, Any]] = {}
    through_guardians = []
    for row in requests:
        status = _own_standing(row)
        if status:
            out[row["id"]] = {"status": status, "test": _is_test(row), "copy": row if status == KEPT else None}
        elif not row.get("provider_envelope_id"):
            through_guardians.append(row)
    if not through_guardians:
        return out
    copies_of: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    found = await db[DOCUMENT_REQUESTS_COLLECTION].find(
        {guardian_envelopes.PARENT_FIELD: {"$in": [r["id"] for r in through_guardians]}}, {"_id": 0}).to_list(None)
    for copy in found:
        copies_of.setdefault((copy.get(guardian_envelopes.PARENT_FIELD), copy.get("barn_id")), []).append(copy)
    for row in through_guardians:
        signed = [(copy, _own_standing(copy)) for copy in copies_of.get((row["id"], row.get("barn_id")), [])]
        signed = [(copy, status) for copy, status in signed if status]
        counted = (row.get(guardian_envelopes.CONSENT_FIELD) or {}).get("row_id")
        kept = next((copy for copy, status in signed if status == KEPT and copy.get("id") == counted), None)
        if kept:
            out[row["id"]] = {"status": KEPT, "test": _is_test(kept), "copy": kept}
        elif any(status == CHECKING for _, status in signed):
            out[row["id"]] = {"status": CHECKING, "test": _all_test(signed, CHECKING), "copy": None}
        elif signed and all(status == NOT_CHECKED for _, status in signed):
            out[row["id"]] = {"status": NOT_CHECKED, "test": _all_test(signed, NOT_CHECKED), "copy": None}
    return out


def _say(row: Dict[str, Any], seen: Dict[str, Any], can_open: bool) -> None:
    row["signed_copy_status"], row["signed_copy_test"], row["signed_copy_can_open"] = seen["status"], seen["test"], can_open


async def annotate_staff_rows(db, *, rows: List[Dict[str, Any]], requests: List[Dict[str, Any]]) -> None:
    """Barn management's list: where each signed copy stands. Management may open a kept one."""
    seen = await standing(db, requests)
    for row in rows:
        if row.get("id") in seen:
            _say(row, seen[row["id"]], seen[row["id"]]["status"] == KEPT)


async def annotate_signer_rows(db, *, documents: List[Dict[str, Any]], requests: List[Dict[str, Any]],
                               user: Dict[str, Any]) -> None:
    """My Documents: where each signed copy stands, and whether this person may open a kept one. The line is said
    to everyone My Documents already shows the request to; only the downloads follow the reader rule. So a guardian
    whose link has ended still reads "kept", with nothing to open."""
    seen = await standing(db, requests)
    by_id = {row["id"]: row for row in requests}
    for doc in documents:
        found = seen.get(doc.get("id")) if doc.get("kind") == "document_request" else None
        if not found:
            continue
        can_open = found["status"] == KEPT and await reader(
            db, request=by_id[doc["id"]], copy=found["copy"], user=user) is not None
        _say(doc, found, can_open)
