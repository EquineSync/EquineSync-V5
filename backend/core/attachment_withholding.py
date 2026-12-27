"""FF-31-R002 PR C: withholding a sent message attachment. Dormant.

Behind ``COMMS_FEATURES=attachment_read_recheck`` (core/attachment_scan.py): with the switch off the route answers 404
and nothing is read or written.

The founder's CM-19: "barn management may withhold any sent attachment in their barn". Its sub-text: "Who withheld it,
and when, is recorded". The lead's start (#1701, 7 Dec 2026): the uploader may withhold their own sent file too.

* ``POST /messages/attachments/{id}/withhold``: the uploader of a sent file, or barn management of its barn (their
  current role there, read now), withholds it. Anyone else, a file that isn't sent, or one in another barn gets the
  same 404 as a file that doesn't exist.
* The audit entry (``message.attachment.withheld``: the actor, the barn, the time, and the file's and message's ids,
  never its name) is written first, in the same transaction as the withholding (review 1), so it is stored exactly
  when the withholding is: if it can't be stored, nothing is withheld (503); of two withholds at once, the one that
  finds the file already withheld on its retry stores nothing.
* Withholding is recorded once, on every row of the file (``withheld``: at, by and by_user_id; legacy duplicate rows
  share an id), and never undone (nothing approved). A file with any withheld copy is withheld: withholding it again
  answers the same, with no second audit entry.
* A commit whose answer is lost is read back: a file now withheld answers withheld; otherwise 503
  ``WITHHOLD_UNCONFIRMED``, and nothing is claimed.
* Readers then see a neutral placeholder, never the file's own name, type or size, and nothing opens the file
  (core/attachment_scan.py, ``placeholder``).
* A withhold stops new reads and new links, not ones already under way (B5, the lead on #2110). A download link issued
  before the withhold is a signed link to the store, which nothing here can revoke: it may still be followed until it
  expires, up to 15 minutes after it was issued. A download already fetching the file's bytes when the withhold
  commits completes, and so does a list read that began before it.
* A withheld file stays withheld if the switch is turned off again (B4): nothing opens it, and a list that reads the
  files leaves it out (core/attachment_scan.py).
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Optional

from fastapi import Depends, HTTPException, Request

from core import attachment_scan

ACTION = "message.attachment.withheld"


def _not_found() -> None:
    raise HTTPException(404, "Attachment not found")


async def _manages(db, barn_id: str, user_id: str) -> bool:
    """Barn management of this barn now: their current role here, not the one in their token."""
    from core.barn_scope import BARN_MANAGEMENT_ROLES
    from core.facility_maintenance import barn_principal
    person = await barn_principal(db, barn_id, user_id)
    return bool(person) and str(person.get("role") or "").strip().lower() in BARN_MANAGEMENT_ROLES


class _Inserts:
    def __init__(self, collection, session):
        self._collection, self._session = collection, session

    async def insert_one(self, document, **kwargs):
        return await self._collection.insert_one(document, session=self._session, **kwargs)


class _AuditInTransaction:
    """The audit store as this transaction writes it: the entry commits, or aborts, with the withholding."""

    def __init__(self, db, session):
        self.audit_log = _Inserts(db.audit_log, session)


UNCONFIRMED = {"code": "WITHHOLD_UNCONFIRMED",
               "message": "We couldn't confirm that the file was withheld. Check it before trying again."}


async def withhold(db, user: Dict[str, Any], attachment_id: Any, request: Optional[Request] = None) -> Dict[str, Any]:
    if not attachment_scan.recheck_enabled():
        raise HTTPException(404, "Not Found")
    from pymongo.errors import PyMongoError
    from pymongo.read_concern import ReadConcern
    from pymongo.write_concern import WriteConcern
    from core import audit
    from core.tenancy import resolve_barn_id
    barn = resolve_barn_id(user)
    if not (isinstance(attachment_id, str) and 0 < len(attachment_id) <= 256 and isinstance(barn, str) and barn):
        _not_found()
    sent = {"id": attachment_id, "barn_id": barn, "status": "uploaded", "message_id": {"$type": "string"}}
    allowed = []        # set once this person may withhold this file: only then is a failed transaction read back

    async def work(session):
        allowed.clear()      # each attempt checks permission afresh (review 4)
        rows = await db.message_attachments.find(sent, {"_id": 0}, session=session).to_list(50)
        if not rows:
            _not_found()
        if any(r.get("uploader_user_id") == user.get("id") for r in rows):
            by = "uploader"
        elif await _manages(db, barn, user.get("id")):
            by = "management"
        else:
            _not_found()
        allowed.append(by)
        if any("withheld" in r for r in rows):   # judged by id (review 2): any withheld copy withholds the file
            return {"withheld": True}
        message_id = rows[0]["message_id"]
        await audit.record_required(action=ACTION, user=user, barn_id=barn, request=request, resource_type="message",
                                    resource_id=message_id,
                                    metadata={"attachment_id": attachment_id, "message_id": message_id, "by": by},
                                    _db=_AuditInTransaction(db, session))
        at = datetime.now(timezone.utc).isoformat()
        await db.message_attachments.update_many(
            {**sent, "withheld": {"$exists": False}},
            {"$set": {"withheld": {"at": at, "by": by, "by_user_id": user.get("id")}}}, session=session)
        return {"withheld": True}

    try:
        async with await db.client.start_session() as session:
            return await session.with_transaction(work, read_concern=ReadConcern("snapshot"),
                                                  write_concern=WriteConcern("majority"), max_commit_time_ms=10000)
    except PyMongoError:
        # Motor 3.3.1 commits once, inside its context manager, so a commit whose answer was lost lands here (review
        # 2). Only for someone already found allowed to withhold this file (review 3), read again what this route
        # writes, a ``withheld`` record on a sent copy here, majority-committed: withheld, by this request or another,
        # or not confirmed.
        if allowed:
            try:
                stored = db.message_attachments.with_options(read_concern=ReadConcern("majority"))
                if await stored.find_one({**sent, "withheld": {"$exists": True}}, {"_id": 1}):
                    return {"withheld": True}
            except PyMongoError:
                pass
        raise HTTPException(503, dict(UNCONFIRMED)) from None


def register_routes(router, db, get_current_user):
    @router.post("/messages/attachments/{attachment_id}/withhold")
    async def withhold_attachment(attachment_id: str, request: Request, user=Depends(get_current_user)):
        return await withhold(db, user, attachment_id, request)
