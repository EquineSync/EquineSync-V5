"""Link a barn's owner record to the EquineSync account its owner signs in with (founder 14b, 9 Nov 2026; the lead's six
conditions, 19:52Z the same day).

Founder 14b: "Offer a secure, verified invitation to review the request without requiring a paid subscription." An
owner on file as an owner record, with no account, can't be told about or decide anything for their horse. Barn
management invites them from the record; accepting links the record to the accepting account, and the owner then
decides as any owner does.

This is the first writer of an owner record's account link: until now the people fields of an owner record
(core/leasee_grants.RECORD_PEOPLE_FIELDS) were read, never written, by any code path. The lead's conditions:

1. The link is made only by accepting an invitation sent from that specific record: a single-use token, bound to the
   record and the barn, that expires. An account with the same email never links on its own (no matching at sign-up or
   sign-in).
2. The accepting account's verified email must equal the email saved on the record when the invitation was sent
   (trimmed, lowercased). If the record's email changes after sending, the invitation dies. Never by name.
3. The link and every unlink are audited: who, which record, which invitation.
4. Barn management (who edits owner records) sees the link and can undo it; undoing removes the owner's decision rights,
   which come only from the link.
5. One account per record: an invitation to a record already linked is refused, naming who at the barn can act.
6. Behind HLC_FEATURES=owner_invitations (off).
"""
from __future__ import annotations

import hashlib
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from core import barn_scope, hlc_features

COLLECTION = "owner_record_invitations"
FEATURE = hlc_features.OWNER_INVITATIONS
LINK_FIELD = "linked_user_id"
EXPIRES_DAYS = 14
PENDING, ACCEPTED, REVOKED = "pending", "accepted", "revoked"
# The role a barn's owner invitation grants (routes/invites.py, account_memberships.invite_membership_from_user).
OWNER_ROLE = "horse_owner"


def enabled() -> bool:
    return hlc_features.enabled(FEATURE)


def normalize_email(value: Any) -> str:
    return value.strip().lower() if isinstance(value, str) else ""


def hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def people_fields() -> tuple:
    """Every field a reader takes as an account on the record: RECORD_PEOPLE_FIELDS and the account_user_id that
    care_item_instructions, care_group_visits, horse_owner_needed, trainer_authority and the owners list also read.
    Condition 5 counts all of them, so a record naming any account is never linked to a second one."""
    from core.leasee_grants import RECORD_PEOPLE_FIELDS
    return (*RECORD_PEOPLE_FIELDS, "account_user_id")


def linked_to(record: Dict[str, Any]) -> List[str]:
    """Every account the record already names, in any of the people fields the readers use."""
    ids: List[str] = []
    for field in people_fields():
        value = record.get(field)
        for uid in (value if isinstance(value, list) else [value]):
            if isinstance(uid, str) and uid and uid not in ids:
                ids.append(uid)
    return ids


async def who_can_act(db, barn_id: str) -> List[str]:
    """The barn's owner and managers by name, for a refusal that says who to ask."""
    from core import barn_members
    ids = await barn_members.member_ids(db, barn_id, barn_scope.BARN_MANAGEMENT_ROLES)
    if not ids:
        return []
    rows = await db.users.find({"id": {"$in": ids}}, {"_id": 0, "full_name": 1}).to_list(None)
    return sorted(r.get("full_name") for r in rows if r.get("full_name"))


async def refuse_if_linked(db, record: Dict[str, Any]) -> None:
    if linked_to(record):
        names = await who_can_act(db, record.get("barn_id"))
        act = "can undo the link" if record.get(LINK_FIELD) else "manage this owner record"
        who = f" {', '.join(names)} at the barn {act}." if names else f" Barn management {act}."
        raise HTTPException(409, {"code": "owner_record_linked",
                                  "message": "This owner record is already linked to an EquineSync account." + who})


async def create(db, *, record: Dict[str, Any], user: Dict[str, Any]) -> Dict[str, Any]:
    """A new single-use invitation for this record, at its email as it stands now. Any earlier pending one is revoked,
    so only the newest link works. Returns the row and the raw token (sent, never stored)."""
    await refuse_if_linked(db, record)
    email = normalize_email(record.get("email"))
    if not email:
        raise HTTPException(422, {"code": "owner_record_no_email",
                                  "message": "Add the owner's email to their record first, then invite them."})
    now = _now()
    await db[COLLECTION].update_many({"owner_record_id": record["id"], "status": PENDING},
                                     {"$set": {"status": REVOKED, "revoked_at": now.isoformat(), "revoked_reason": "replaced"}})
    raw = secrets.token_urlsafe(32)
    row = {"id": f"ori_{uuid.uuid4().hex[:24]}", "token_hash": hash_token(raw), "owner_record_id": record["id"],
           "barn_id": record.get("barn_id"), "email": email, "status": PENDING, "sent_by_user_id": user.get("id"),
           "created_at": now.isoformat(), "expires_at": (now + timedelta(days=EXPIRES_DAYS)).isoformat()}
    await db[COLLECTION].insert_one(dict(row))
    return {**row, "token": raw}


async def _home(db, uid: str) -> Dict[str, Any]:
    """The account as stored, with its home barn resolved: never the request's view, which an active-barn header
    switches to another barn and role (core/active_barn.py)."""
    from core.tenancy import resolve_barn_id
    stored = await db.users.find_one({"id": uid}, {"_id": 0, "password_hash": 0}) or {"id": uid}
    return {**stored, "barn_id": resolve_barn_id(stored)}


async def refuse_if_works_at_the_barn(db, *, user: Dict[str, Any], invitation: Dict[str, Any]) -> None:
    """Founder 14b is the owner reviewing the barn's requests, so no one at the barn can stand in for them: the sender,
    and any account with a staff or management role in the record's barn (its home barn or an active membership), is
    refused, even if the record's email was set to theirs. Such a person is named on a horse directly, in the open."""
    from core.account_memberships import MEMBERSHIP_COLLECTION
    uid, barn_id = user.get("id"), invitation.get("barn_id")
    stored = await _home(db, uid)
    staff = barn_scope.BARN_STAFF_ROLES
    rows = await db[MEMBERSHIP_COLLECTION].find(
        {"user_id": uid, "membership_status": "active", "$or": [{"barn_id": barn_id}, {"account_id": barn_id}]},
        {"_id": 0, "role": 1}).to_list(50)
    works_here = uid == invitation.get("sent_by_user_id") \
        or (stored.get("barn_id") == barn_id and barn_scope.role_of(stored) in staff) \
        or any(barn_scope.role_of(r) in staff for r in rows)
    if works_here:
        raise HTTPException(403, {"code": "owner_invitation_barn_staff",
                                  "message": "An account that works at this barn can't accept its owner invitations."})


async def refuse_if_guardian_managed(db, user: Dict[str, Any], *, invitation: Dict[str, Any]) -> None:
    """As a barn's invitation does (routes/invites.py, founder answer 13): a child's login a guardian now manages is
    refused, with the words the sign-in page shows."""
    import os
    if "under_13_guardian_profiles" not in (os.environ.get("IDENTITY_FEATURES") or "").lower():
        return
    from core.guardian_managed_login import GUARDIAN_MANAGED_MESSAGE, guardian_managed
    stored = await _home(db, user.get("id"))
    if await guardian_managed(db, stored):
        from core import audit
        await audit.record(action="owner_invitation.accept_blocked", user=stored, resource_type="owner_invitation",
                           resource_id=invitation.get("id"), outcome="denied", status_code=403,
                           metadata={"reason_code": "guardian_managed"}, _db=db)
        raise HTTPException(403, GUARDIAN_MANAGED_MESSAGE)


async def accept(db, *, raw_token: str, user: Dict[str, Any]) -> Dict[str, Any]:
    """Link the record to this account, once, on every condition; else refuse and link nothing."""
    bad = HTTPException(404, {"code": "owner_invitation_invalid",
                              "message": "This invitation link isn't valid any more. Ask the barn to send a new one."})
    if not isinstance(raw_token, str) or not raw_token:
        raise bad
    row = await db[COLLECTION].find_one({"token_hash": hash_token(raw_token)}, {"_id": 0})
    return await _accept_row(db, row, user, bad=bad)


async def _accept_row(db, row: Optional[Dict[str, Any]], user: Dict[str, Any], *, bad: HTTPException,
                      guardian_agreed: bool = False) -> Dict[str, Any]:
    """The checks and the link, for the invitation the token named, or (``guardian_agreed``) the one a minor's
    accept waited on (core.guardian_first_joins), which is then not held again."""
    if not row or row.get("status") != PENDING:
        raise bad
    if (row.get("expires_at") or "") < _now().isoformat():
        raise bad
    record = await db.owners.find_one({"id": row["owner_record_id"], "barn_id": row.get("barn_id")}, {"_id": 0})
    if not record or normalize_email(record.get("email")) != row["email"]:
        raise bad   # the record is gone, or its email changed since sending: the invitation died with it
    # Condition 2: a verified inbox, by the codebase's rule for binding anything addressed to an email
    # (core/config.inbox_proven): only an explicit email_verified False is unproven. A missing flag is a legacy or
    # backfilled account, or one made by accepting an emailed barn invite, which proved the inbox.
    from core.config import inbox_proven
    if normalize_email(user.get("email")) != row["email"] or not inbox_proven(user):
        raise HTTPException(403, {"code": "owner_invitation_wrong_account",
                                  "message": "Sign in with the verified email address this invitation was sent to."})
    await refuse_if_works_at_the_barn(db, user=user, invitation=row)
    await refuse_if_guardian_managed(db, user, invitation=row)
    await refuse_if_linked(db, record)
    if not guardian_agreed:
        await hold_for_guardian(db, row, user, record=record)
    unlinked = {"$and": [{"$or": [{f: {"$exists": False}}, {f: None}, {f: ""}, {f: []}]} for f in people_fields()]}
    now = _now().isoformat()
    claimed = await db[COLLECTION].update_one({"id": row["id"], "status": PENDING},
                                              {"$set": {"status": ACCEPTED, "accepted_by_user_id": user.get("id"),
                                                        "accepted_at": now}})
    if not claimed.modified_count:
        raise bad
    linked = await db.owners.update_one({"id": record["id"], "barn_id": record.get("barn_id"), "email": record.get("email"),
                                         **unlinked},   # an email edited meanwhile links nothing
                                        {"$set": {LINK_FIELD: user.get("id"), "linked_at": now,
                                                  "linked_via_invitation_id": row["id"]}})
    if not linked.modified_count:   # linked meanwhile: undo the claim, say so
        await db[COLLECTION].update_one({"id": row["id"]}, {"$set": {"status": REVOKED, "revoked_at": now,
                                                                     "revoked_reason": "already_linked"}})
        await refuse_if_linked(db, await db.owners.find_one({"id": record["id"]}, {"_id": 0}) or record)
        raise bad
    try:
        membership = await join_barn(db, user=user, record=record, invitation=row, now=now)
    except Exception:
        # The owner is never left linked to a barn they can't open: the link and the invitation are undone together.
        await db.owners.update_one({"id": record["id"], LINK_FIELD: user.get("id"), "linked_via_invitation_id": row["id"]},
                                   {"$unset": {LINK_FIELD: "", "linked_at": "", "linked_via_invitation_id": ""}})
        await db[COLLECTION].update_one({"id": row["id"]}, {"$set": {"status": REVOKED, "revoked_at": now,
                                                                     "revoked_reason": "membership_failed"}})
        raise
    return {"invitation": row, "record": {**record, LINK_FIELD: user.get("id")}, "membership": membership}


async def hold_for_guardian(db, row: Dict[str, Any], user: Dict[str, Any], *, record: Dict[str, Any]) -> None:
    """Founder, 24 Dec 2026 (IDENTITY_FEATURES=guardian_first_joins): a minor's existing login is linked and joins the
    record's barn only once a parent or guardian agrees. Before the claim, so only the wait is written."""
    from core import guardian_first_joins as joins
    stored = await _home(db, user.get("id"))
    try:
        await joins.hold(db, kind=joins.OWNER_RECORD, invitation=row, barn_id=record.get("barn_id"), user=stored,
                         role=OWNER_ROLE)
    except joins.Held as held:
        from core import audit
        # Filed with the platform, as a refused accept is (refuse_if_guardian_managed).
        await audit.record(action="owner_invitation.accept_held", user=stored, resource_type="owner_invitation",
                           resource_id=row.get("id"), outcome="denied", status_code=held.status,
                           barn_id=audit.PLATFORM_AUDIT_BARN_ID, metadata={"reason_code": held.code}, _db=db)
        raise HTTPException(held.status, {"code": held.code, "message": held.message})


async def complete_for_guardian(db, wait: Dict[str, Any], minor: Dict[str, Any]) -> Dict[str, Any]:
    """A guardian agreed to a minor's waiting accept (core.guardian_first_joins.answer): the record is linked and the
    minor joins its barn as their own accept would have done, and the barn is told as then. Raises
    guardian_first_joins.Refused when the invitation can't be accepted now, with nothing linked."""
    from core import guardian_first_joins as joins
    if not enabled():
        # The owner-record routes are behind owner_invitations, and so is a link a guardian's agreement makes: a wait
        # opened before the switch went off links nothing while it is off. No lapse, so the wait stands for the
        # switch to come back on.
        barn = await joins.barn_name(db, wait.get("barn_id"))
        raise joins.Refused(409, joins.cant_join_sentence(joins.first_name(minor), barn))
    closed = joins.Refused(410, joins.LAPSED_WORDS)
    row = await db[COLLECTION].find_one({"id": wait.get("invitation_id")}, {"_id": 0})
    if not row or not joins._same_link(wait, row):
        raise closed
    try:
        # Every check the minor's own accept ran, as things stand now (the address, a verified inbox, not staff there,
        # not a managed child's login, the record not linked meanwhile), and then the link.
        done = await _accept_row(db, row, minor, bad=HTTPException(410, joins.LAPSED_WORDS), guardian_agreed=True)
    except HTTPException as refusal:
        if refusal.status_code == 410:
            raise closed from refusal
        # Those refusals speak to the minor; the guardian is told only that it can't go ahead now.
        name = await joins.barn_name(db, row.get("barn_id"))
        raise joins.Refused(409, joins.cant_join_sentence(joins.first_name(minor), name),
                            lapse="account_changed") from refusal
    await after_link(db, done, minor, request=None)
    return {"barn_id": done["record"].get("barn_id"), "membership_id": done["membership"].get("membership_id")}


async def after_link(db, done: Dict[str, Any], user: Dict[str, Any], *, request: Any) -> Dict[str, Any]:
    """What follows a link, whoever's answer made it: management is told, the link is audited, waiting requests are
    told again. Returns what the accept answers."""
    from core import audit
    invitation, record = done["invitation"], done["record"]
    # The lead (9 Nov 21:58Z): a second pair of eyes at the barn, recorded on the link's audit row.
    try:
        second = await tell_management(db, record=record, invitation=invitation, user=user, now=_now().isoformat())
    except Exception:  # noqa: BLE001 - the link stands; the audit row says no one was told
        import logging
        logging.getLogger(__name__).exception("owner record link: telling management failed")
        second = {"told": [], "no_second_reviewer": False, "failed": True}
    told, meant = second.get("told", []), second.get("recipients", [])
    reviewer = ("no second reviewer at the barn" if second.get("no_second_reviewer")
                else "telling management failed" if second.get("failed") or not told
                else "told some of the barn's other management" if len(told) < len(meant)
                else "told the barn's other management")
    await audit.record(action="owner_record.linked", user=user, request=request, resource_type="owner_record",
                       resource_id=record["id"], barn_id=record.get("barn_id"),
                       metadata={"invitation_id": invitation["id"], "sent_by_user_id": invitation.get("sent_by_user_id"),
                                 "membership": done["membership"],   # the lead: the barn membership, same row
                                 "second_reviewer": reviewer, "told_user_ids": second.get("told", [])},
                       _db=db)
    try:
        await renotify_waiting_requests(db, record)
    except Exception:  # noqa: BLE001 - the link stands; a waiting request can still be retried by its requester
        import logging
        logging.getLogger(__name__).exception("owner record link: re-notifying waiting requests failed")
    barn = await db.barns.find_one({"id": record.get("barn_id")}, {"_id": 0, "name": 1}) or {}
    return {"owner_record_id": record["id"], "barn_id": record.get("barn_id"), "barn_name": barn.get("name"),
            "linked": True, "joined_barn": bool(done["membership"].get("attached")),
            "home_barn": bool(done["membership"].get("home_barn"))}


async def join_barn(db, *, user: Dict[str, Any], record: Dict[str, Any], invitation: Dict[str, Any],
                    now: str) -> Dict[str, Any]:
    """The lead's ruling (9 Nov 2026, 21:31Z): accepting makes the owner a member of the record's barn, exactly as a
    barn's owner invitation does (routes/invites.py), so the person named can open the horse and decide. Only the
    owner role a barn's owner invitation grants, never staff or management. An account already a member of that barn
    keeps its role and nothing changes. One still in its private workspace moves into the barn (FD-2026-10-05-47) only if
    it is already a horse owner or has no role yet; one with any other role, or in another barn, keeps its role and
    workspace and gains this barn as an added membership (the lead, 15 Nov 2026: an owner invitation never overwrites
    an account's role). Undoing the link leaves the membership: that
    is the barn's to end through its member removal."""
    from core import barn_joining
    from core.account_memberships import MEMBERSHIP_COLLECTION, upsert_invite_membership
    barn_id, uid = record.get("barn_id"), user.get("id")
    user = await _home(db, uid)
    private = barn_joining.in_private_workspace(user)
    if not private and user.get("barn_id") == barn_id:
        return {"attached": False, "barn_id": barn_id, "role": user.get("role"), "home_barn": True}
    existing = await db[MEMBERSHIP_COLLECTION].find_one(
        {"user_id": uid, "barn_id": barn_id, "membership_status": "active"}, {"_id": 0, "id": 1, "role": 1})
    if existing:
        return {"attached": False, "barn_id": barn_id, "role": existing.get("role"), "membership_id": existing.get("id"),
                "home_barn": False}
    grant = {"id": invitation["id"], "role": OWNER_ROLE, "invited_by_id": invitation.get("sent_by_user_id")}
    # Moving in rewrites the account's role to the grant's (barn_joining.attach_fields_for_invite), so only an account
    # that is already a horse owner, or has none yet, moves; a trainer, rider or provider stays as they are.
    if private and (user.get("role") or "").strip().lower() not in ("", OWNER_ROLE):
        private = False
    if private:
        before = {k: user.get(k) for k in ("barn_id", "role", "workspace")}
        attach = barn_joining.attach_fields_for_invite(user, grant, barn_id, now)
        moved = await db.users.update_one({"id": uid, "workspace": barn_joining.WORKSPACE_PRIVATE}, {"$set": attach})
        private = bool(moved.modified_count)
    try:
        membership = await upsert_invite_membership(db, user, invite=grant, barn_id=barn_id, is_primary=private)
    except Exception:
        if private:   # the account goes back to its own workspace, as it was
            await db.users.update_one({"id": uid, "joined_via_invite_id": invitation["id"]},
                                      {"$set": before, "$unset": {"previous_workspace_id": "", "joined_barn_at": "",
                                                                  "joined_via_invite_id": ""}})
        raise
    # The lead, 15 Nov 2026, after 21n (#1479): joining by this invitation answers the person's own request to join this
    # barn, so it does not linger, as a barn's invitation does (routes/invites.py). It is clean-up: a failure here is
    # logged and never undoes the join or the link (accept() would otherwise unlink and revoke a member's invitation).
    try:
        await withdraw_own_join_requests(db, user_id=uid, barn_id=barn_id, now=now)
    except Exception:
        import logging
        logging.getLogger(__name__).exception("owner record link: withdrawing the person's own join request failed")
    return {"attached": True, "barn_id": barn_id, "role": OWNER_ROLE, "membership_id": membership.get("id"),
            "moved_from_private_workspace": private, "home_barn": private}


async def withdraw_own_join_requests(db, *, user_id: str, barn_id: str, now: str) -> None:
    """The person's own pending requests to join this barn, withdrawn. Only theirs, only to this barn, only pending: a
    request already decided keeps its status and date."""
    await db.barn_join_requests.update_many({"user_id": user_id, "barn_id": barn_id, "status": "pending"},
                                            {"$set": {"status": "withdrawn", "decided_at": now}})


async def unlink(db, *, record: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Remove the account link the invitation made. Returns what was removed, or None if nothing was linked by one."""
    uid, via = record.get(LINK_FIELD), record.get("linked_via_invitation_id")
    if not uid or not via:   # only a link an invitation made; any other is not this screen's to undo
        return None
    done = await db.owners.update_one({"id": record["id"], "barn_id": record.get("barn_id"), LINK_FIELD: uid,
                                       "linked_via_invitation_id": via},
                                      {"$unset": {LINK_FIELD: "", "linked_at": "", "linked_via_invitation_id": ""}})
    return {"user_id": uid, "invitation_id": record.get("linked_via_invitation_id")} if done.modified_count else None


RECENT_RECORD_DAYS = 30


async def _record_horses(db, record: Dict[str, Any]) -> List[Dict[str, Any]]:
    from core import leasee_grants as owners
    clauses = [{f: record["id"]} for f in owners.OWNER_FIELDS] + [{f: record["id"]} for f in owners.OWNER_LIST_FIELDS]
    return await db.horses.find({"barn_id": record.get("barn_id"), "$or": clauses}, {"_id": 0}).to_list(200)


async def tell_management(db, *, record: Dict[str, Any], invitation: Dict[str, Any], user: Dict[str, Any],
                          now: str) -> Dict[str, Any]:
    """The lead's ruling (9 Nov 2026, 21:58Z) on the limit that the barn is the source of the owner's email: each link
    is told to the barn's owner and managers other than the sender, a second pair of eyes at the barn. It names the
    horses, the linked account's name and email, and who sent the invitation. Nothing records a change to an owner
    record's email (no product path edits it after POST /owners creates it; see _recently_added), so the
    notice says when the record, and so its email, was added if that was within 30 days before the invitation.
    Returns who was told, and whether there was no second reviewer at the barn, for the link's audit row."""
    from core import barn_members, in_app_notices  # C47: the one in-app notice writer (call time)
    barn_id = record.get("barn_id")
    managers = await barn_members.member_ids(db, barn_id, barn_scope.BARN_MANAGEMENT_ROLES)
    recipients = sorted({m for m in managers if m and m not in (invitation.get("sent_by_user_id"), user.get("id"))})
    if not recipients:
        return {"told": [], "no_second_reviewer": True}
    sender = await db.users.find_one({"id": invitation.get("sent_by_user_id")}, {"_id": 0, "full_name": 1}) or {}
    horses = await _record_horses(db, record)
    names = [h.get("name") for h in horses if h.get("name")]
    horse_words = ", ".join(names) if names else "their horses"
    who = user.get("full_name") or "An account"
    try:
        recent = await _recently_added(db, record, invitation)
    except Exception:  # noqa: BLE001 - the notice still goes, without the line about when the record was added
        recent = ""
    told: List[str] = []
    for uid in recipients:
        notice_id = f"orl_linked_{invitation['id']}_{uid}"
        try:
            await in_app_notices.insert_one(db, {
                "_id": notice_id, "id": notice_id, "user_id": uid, "barn_id": barn_id, "event_id": invitation["id"],
                "event_type": "owner_record.linked", "category": "account",
                "title": f"{record.get('full_name') or 'An owner record'} is now linked to an EquineSync account",
                "summary": (f"{who} ({user.get('email')}) accepted the owner invitation {sender.get('full_name') or 'the barn'} "
                            f"sent, and now decides as the owner of {horse_words}.{recent} If that isn't the owner, "
                            "undo the link on the Owners page."),
                "link": "/owners", "link_label": "Owners", "task_id": None,
                "subject_horse_ids": [h["id"] for h in horses if h.get("id")], "occurred_at": now, "read_at": None,
                "created_at": now})
            told.append(uid)
        except Exception:  # noqa: BLE001 - the link stands; the audit row says who was and wasn't told
            import logging
            logging.getLogger(__name__).exception("owner record link: telling management failed")
    return {"told": told, "no_second_reviewer": False, "recipients": recipients}


async def _recently_added(db, record: Dict[str, Any], invitation: Dict[str, Any]) -> str:
    """Who set the record's email, and when, if within 30 days before the invitation. No product path edits an owner
    record's email after it is created, so creation is when it was set. A record added from the Owners page goes
    through Quick Add: its _id is "quickadd:<receipt id>", and that receipt (quick_add_command_receipts) keeps who
    added it. Only existing records are read; nothing new is stored."""
    stored = await db.owners.find_one({"id": record["id"]}, {"_id": 1, "created_at": 1}) or {}
    try:
        created = datetime.fromisoformat(str(stored.get("created_at")).replace("Z", "+00:00"))
        sent = datetime.fromisoformat(str(invitation.get("created_at")).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return ""   # no creation date recorded: nothing to say
    if not created.tzinfo or created < sent - timedelta(days=RECENT_RECORD_DAYS):
        return ""
    by = ""
    key = stored.get("_id")
    if isinstance(key, str) and key.startswith("quickadd:"):
        from core.quick_add_commands import COLLECTION as QUICK_ADD_RECEIPTS
        receipt = await db[QUICK_ADD_RECEIPTS].find_one({"_id": key[len("quickadd:"):], "barn_id": record.get("barn_id")},
                                                         {"_id": 0, "actor_id": 1}) or {}
        person = await db.users.find_one({"id": receipt.get("actor_id")}, {"_id": 0, "full_name": 1}) \
            if receipt.get("actor_id") else None
        if person and person.get("full_name"):
            by = f" by {person['full_name']}"
    return f" The owner record, and so its email, was added{by} on {created.date().isoformat()}."


async def renotify_waiting_requests(db, record: Dict[str, Any], *, every_pending: bool = False) -> None:
    """The owner can now be told: every identity request waiting on a horse this record owns is tried again if nobody
    who could decide was told, or if it went to the profile's manager because the owner couldn't be reached (founder
    answer 18; core/horse_identity_requests.notify_decider marks it via "profile_manager"). Linked, the owner is
    reachable and decides, so they are told; each notice is written once per person, so no one hears twice. A failure
    never undoes the link.

    ``every_pending`` (after an unlink): every pending request is tried again, so a request the linked owner was told
    of goes back to whoever decides now (founder answer 18: the profile's manager, or the barn's management)."""
    from core import horse_identity_requests as requests
    horses = await _record_horses(db, record)
    now = _now().isoformat()
    for horse in horses:
        waiting = await db[requests.COLLECTION].find(
            {"horse_id": horse["id"], "barn_id": horse.get("barn_id"), "status": requests.PENDING,
             **({} if every_pending else {"$or": [{"notification.state": {"$ne": requests.NOTIFIED}},
                                                  {"notification.via": "profile_manager"}]})},
            {"_id": 0}).to_list(100)
        for row in waiting:
            await requests.notify_decider(db, row, horse, now=now)
