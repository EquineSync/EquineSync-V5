"""routes/invites.py — Magic-link invites + accept flow.

Phase-F extraction. All collaborators (mailer, token issuance, base-url
resolver, analytics tracker, role constants) are injected so this module
stays free of server.py imports.
"""
from __future__ import annotations

import hashlib
import os
import secrets
from datetime import datetime, timezone, timedelta
from functools import partial
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pymongo.errors import DuplicateKeyError
from pydantic import BaseModel, EmailStr

from core import horse_ledger_grants, leasee_grants
from core import provider_client_requests
from core.account_memberships import upsert_invite_membership
from core import barn_joining
from core.tenancy import find_barn_doc, PRIMARY_BARN_ID, barn_filter, resolve_barn_id
from core import audit
from core import outbound_invites
from core import invite_holds
from core.invitation_operations import RESPONSE_PROJECTION
from core.config import is_production
from core.minor_safety import account_creation_decision, minor_status_from_birthdate
from core import invite_acceptance
import anyio


class InviteCreate(BaseModel):
    email: EmailStr
    full_name: Optional[str] = None
    role: str
    barn_id: Optional[str] = "primary"
    message: Optional[str] = None


class InviteAccept(BaseModel):
    token: str
    password: str
    full_name: Optional[str] = None
    # FF-04-R008: a rider invite records the rider's date of birth, as rider
    # sign-up does, so the account never reaches messaging without an age.
    birthdate: Optional[str] = None
    # #1587 PR 3: the agreement on the invitation form, as on sign-up: each document's yes and the two versions the form
    # showed. Typed Any so the model doesn't read "true" or 1 as a yes; only an exact true is one.
    accept_terms: Any = None
    accept_privacy: Any = None
    terms_version: Any = None
    privacy_version: Any = None


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat()


def hash_token(t: str) -> str:
    return hashlib.sha256(t.encode("utf-8")).hexdigest()


# FF-04-R001 (IDENTITY_FEATURES=invite_checks, off by default): the checks GET /invites names on a pending row.
REMAINING_CHECKS_FEATURE = "invite_checks"
REMAINING_BIRTHDATE, REMAINING_TERMS, REMAINING_GUARDIAN = "birthdate", "terms", "guardian"
REMAINING_EXPIRED = "expired"


def remaining_checks_enabled(env: Optional[Dict[str, str]] = None) -> bool:
    raw = (env if env is not None else os.environ).get("IDENTITY_FEATURES") or ""
    return REMAINING_CHECKS_FEATURE in {part.strip().lower() for part in raw.split(",") if part.strip()}


def _as_aware(value: Any) -> Optional[datetime]:
    """A stored ISO time as an aware UTC time, or None for anything else (a row with no deadline names none)."""
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def new_token_pair() -> tuple[str, str]:
    raw = secrets.token_urlsafe(32)
    return raw, hash_token(raw)


# A trainer adds clients; staff and management roles are management's to invite.
TRAINER_INVITABLE_ROLES = frozenset({"horse_owner", "parent", "rider"})


async def _record_accept_blocked(user: dict, request: Request, invite_id: str) -> None:
    """A guardian-managed child's refused accept, filed under the platform's own audit barn (lead, 13 Nov 2026).
    Under the child's home barn it told those managers the child tried to join another barn; under the inviting barn
    it would tell that barn the address is a child's account. The child's own export still reads it. Kept out of the
    accept handler's existing-account branch, which writes nothing about the person's barn or role."""
    await audit.record(
        action="invite.accept_blocked", user=user, request=request, barn_id=audit.PLATFORM_AUDIT_BARN_ID,
        resource_type="invite", resource_id=invite_id, outcome="denied", status_code=403,
        metadata={"reason_code": "guardian_managed"},
    )


def build_router(
    *,
    db,
    get_current_user,
    require_setup_role,
    roles: List[str],
    role_labels: Dict[str, str],
    onboarding_steps: List[dict],
    mailer_send,
    track,
    base_url_from_request,
    create_token,
    hash_pwd,
    verify_pwd,
    user_safe,
    client_meta,
    issue_refresh_token,
    jwt_exp_hours: int,
    new_id,
    include_protected: bool = True,
    include_public: bool = True,
) -> APIRouter:
    router = APIRouter(prefix="/invites", tags=["invites"])

    if include_protected:
        def _is_trainer(user) -> bool:
            return (user.get("role") or "").strip().lower() == "trainer"

        def _invite_scope(user, invite_id: str):
            """Management acts on any of the barn's invitations; a trainer
            only on the ones they sent."""
            if _is_trainer(user):
                return barn_filter(user, {"id": invite_id, "invited_by_id": user["id"]})
            require_setup_role(user)
            return barn_filter(user, {"id": invite_id})

        async def _add_remaining_checks(rows) -> None:
            """FF-04-R001 (IDENTITY_FEATURES=invite_checks): each pending row's ``remaining_checks``, what still stands
            between it and the invitee's joining, read from what the accept itself asks (the lead, #1672 8128195438):
            a date of birth for a new account (``birthdate_required``), the agreement (``account_terms``), a parent or
            guardian's agreement (``awaiting_guardian``, set above with ``guardian_first_joins``), and a link past its
            deadline. A row that isn't pending carries none."""
            from core import signup_birthdate
            from core import signup_requirements as signup_rules
            pending = [r for r in rows if r.get("status") == "pending"]
            if not pending:
                return
            asks_birthdate = signup_birthdate.enabled()
            known = set()
            if asks_birthdate:
                emails = sorted({r["email"] for r in pending if r.get("email")})
                known = {u["email"] for u in await db.users.find(
                    {"email": {"$in": emails}}, {"_id": 0, "email": 1}).to_list(len(emails) or 1)}
            asks_terms = signup_rules.account_terms_enabled()
            now = _now_utc()
            for row in pending:
                checks = []
                if asks_birthdate and row.get("email") not in known:
                    checks.append(REMAINING_BIRTHDATE)
                if asks_terms:
                    checks.append(REMAINING_TERMS)
                if row.get("awaiting_guardian") is True:
                    checks.append(REMAINING_GUARDIAN)
                deadline = _as_aware(row.get("expires_at"))
                if deadline is not None and deadline <= now:
                    checks.append(REMAINING_EXPIRED)
                row["remaining_checks"] = checks

        @router.get("")
        async def list_invites_full(user=Depends(get_current_user)):
            if _is_trainer(user):  # a trainer sees the invitations they sent
                scope = barn_filter(user, {"invited_by_id": user["id"]})
            else:
                require_setup_role(user)
                scope = barn_filter(user)
            await invite_acceptance.release_lapsed(db, scope)   # FF-04-R001: settle claims left by a stopped process
            rows = [invite_holds.public_invite(r) for r in
                    await db.invites.find(scope, RESPONSE_PROJECTION).sort("created_at", -1).to_list(500)]
            # R1: when the barn can next mail each pending row's address (None: now); the screen shows it on Resend.
            pending = sorted({r["email"] for r in rows if r.get("status") == "pending" and r.get("email")})
            after = await outbound_invites.available_at(db, actor=user, barn_id=resolve_barn_id(user), addresses=pending)
            for row in rows:
                row["mail_available_at"] = after.get(row.get("email")) if row.get("status") == "pending" else None
            # Founder, 24 Dec 2026 (IDENTITY_FEATURES=guardian_first_joins): an accept waiting for a parent or guardian.
            from core import guardian_first_joins
            if guardian_first_joins.enabled():
                waiting = await guardian_first_joins.awaiting_ids(db, guardian_first_joins.BARN_INVITE, rows)
                for row in rows:
                    row["awaiting_guardian"] = row.get("id") in waiting
            if remaining_checks_enabled():
                await _add_remaining_checks(rows)   # FF-04-R001
            return rows

        @router.post("")
        async def create_invite_with_link(body: InviteCreate, request: Request,
                                          user=Depends(get_current_user)):
            # FD-2026-10-05-47: a trainer adds their own clients (a horse
            # owner, a parent or guardian, a rider) to the barn they work in.
            # Staff and management roles are still management's to invite.
            if _is_trainer(user):
                if body.role not in TRAINER_INVITABLE_ROLES:
                    raise HTTPException(403, "A trainer invites owners, parents and riders; barn management invites staff")
            else:
                require_setup_role(user)
            if body.role not in roles:
                raise HTTPException(400, "Invalid role")
            email_l = body.email.lower()
            existing = await db.invites.find_one(barn_filter(user, {"email": email_l, "status": "pending"}))
            if existing:
                raise HTTPException(409, "An invite for this email is already pending — resend or revoke it first")
            raw_token, token_hash = new_token_pair()
            ttl_days = int(os.environ.get("INVITE_TTL_DAYS", "7"))
            expires_at = _now_utc() + timedelta(days=ttl_days)
            # Security: ignore any client-supplied barn_id and bind the invite to the
            # inviter's own barn (Phase 4D — a barn-2 admin can only invite into barn 2).
            invite_barn_id = resolve_barn_id(user)
            barn = await find_barn_doc(db, invite_barn_id, {"_id": 0, "name": 1}) or {}

            invite = {
                "id": new_id(),
                "email": email_l,
                "full_name": body.full_name,
                "role": body.role,
                "barn_id": invite_barn_id,
                "token_hash": token_hash,
                "status": "pending",
                "message": body.message,
                "invited_by_id": user["id"],
                "invited_by_name": user["full_name"],
                "expires_at": _iso(expires_at),
                "created_at": _iso(_now_utc()),
                "sends": [],
            }
            # R1: one mail to a typed address, counted before anything is written; given back if nothing goes.
            claim = await outbound_invites.spend(db, actor=user, barn_id=invite_barn_id, address=email_l, kind="invite")
            from core.invitation_operations import reserve
            try:
                await reserve(db, invite_barn_id, email_l, invite["id"])
                await db.invites.insert_one(invite)
            except BaseException:
                await outbound_invites.release(db, claim)
                raise

            accept_url = f"{base_url_from_request(request)}/accept-invite?token={raw_token}"

            invite_scope = barn_filter(user, {"id": invite["id"]})

            async def hold_invitation(send_id: Optional[str] = None) -> None:
                """C47: a minor's address gets no accept mail; its claim stays spent, as a send's does
                (core/invite_holds). The guardians get the link-free notice."""
                await invite_holds.write_send(db.invites, invite_scope, send_id, {
                    "at": _iso(_now_utc()), "status": invite_holds.HELD},
                    also_set={invite_holds.HELD: True})
                from core.minor_communication import tell_guardians_of_invite
                await tell_guardians_of_invite(db, email=email_l, barn_name=barn.get("name") or "EquineSync",
                                               send=mailer_send, source={"kind": "invite", "id": invite["id"]}, held=True)

            async def record_unknown_send(send_id: Optional[str] = None) -> None:
                await invite_holds.write_send(db.invites, invite_scope, send_id, {
                    "at": _iso(_now_utc()), "status": "unknown"})

            async def send_accept_mail(send_id: Optional[str] = None) -> Dict[str, Any]:
                mail = await mailer_send(
                    to=email_l,
                    subject=f"You're invited to {barn.get('name') or 'EquineSync'}",
                    template="onboarding_invite",
                    preserve_ambiguity=True,   # R1: a timeout after the provider took it is "unknown", never "error"
                    variables={
                        "barn_name": barn.get("name") or "EquineSync",
                        "invitee_name": (body.full_name or email_l.split('@')[0]).strip() or "rider",
                        "inviter_name": user["full_name"],
                        "role_label": role_labels.get(body.role, body.role.replace('_', ' ')),
                        "accept_url": accept_url,
                        "ttl_days": ttl_days,
                    },
                )
                if mail.get("status") == "error":
                    await outbound_invites.release(db, claim)   # the provider refused it: nothing went, nothing counts
                await invite_holds.write_send(db.invites, invite_scope, send_id, {
                    "at": _iso(_now_utc()), "status": mail.get("status"), "id": mail.get("id")})
                if mail.get("status") != "error":   # R1: a refused send was given back; its guardian copies would go uncounted
                    from core.minor_communication import tell_guardians_of_invite
                    await tell_guardians_of_invite(db, email=email_l, barn_name=barn.get("name") or "EquineSync", send=mailer_send,
                                                   source={"kind": "invite", "id": invite["id"]})
                return mail

            out, pending = None, None
            if invite_holds.in_effect():
                # C47 silent hold: the send entry and the answer are written before anything about this address is
                # read or sent, so both are the same for every address in content and timing; the hold decision and
                # the send start only once this handler has nothing left to do, and settle that entry.
                send_id = await invite_holds.open_send(db.invites, invite_scope, at=_iso(_now_utc()))
                out = invite_holds.public_invite(await db.invites.find_one(invite_scope, RESPONSE_PROJECTION))
                pending = invite_holds.classify_and_send(
                    db, email_l, partial(hold_invitation, send_id), partial(send_accept_mail, send_id),
                    partial(record_unknown_send, send_id))
                mail = {"status": invite_holds.SAVED, "dev": False}   # no private link while the policy is on
            else:
                mail = await send_accept_mail()
            try:
                await track("invite.sent",
                            {"invite_id": invite["id"], "role": body.role,
                             "dev_mode": mail.get("dev", False)},
                            user["id"])
                if out is None:
                    out = invite_holds.public_invite(
                        await db.invites.find_one(barn_filter(user, {"id": invite["id"]}), RESPONSE_PROJECTION))
                if mail.get("dev") and not is_production():   # never in production, sandbox fallback included (lead, 9 Nov)
                    out["dev_accept_url"] = accept_url
                await audit.record(
                    action="invite.created", user=user, request=request,
                    resource_type="invite", resource_id=invite["id"],
                    metadata={"role": body.role},
                )
            finally:
                invite_holds.after_response(pending)   # last: the handler awaits nothing once the send has started
            return out

        @router.post("/{invite_id}/resend")
        async def resend_invite(invite_id: str, request: Request, user=Depends(get_current_user)):
            scope = _invite_scope(user, invite_id)
            await invite_acceptance.release_lapsed(db, scope)   # FF-04-R001: settle claims left by a stopped process
            inv = await db.invites.find_one(scope)
            if not inv:
                raise HTTPException(404, "Invite not found")
            if inv.get("status") == invite_acceptance.ACCEPTING:   # FF-04-R001: an acceptance holds it
                await invite_acceptance.refuse_change(db, scope, HTTPException(409, "The invitation changed. Refresh and try again."))
            if inv.get("status") != "pending":
                raise HTTPException(400, f"Invite is {inv.get('status')}")
            raw_token, token_hash = new_token_pair()
            ttl_days = int(os.environ.get("INVITE_TTL_DAYS", "7"))
            expires_at = _now_utc() + timedelta(days=ttl_days)
            expected = getattr(request.state, "editor_invite_version", None)
            if expected and commands.version(invite_holds.public_invite({k: v for k, v in inv.items() if k not in RESPONSE_PROJECTION})) != expected:
                raise HTTPException(409, "The invitation changed before the reminder could be sent.")
            claim = await outbound_invites.spend(db, actor=user, barn_id=inv.get("barn_id"), address=inv["email"],
                                                 kind="invite_resend")
            try:   # everything up to the mail: a failure here sent nothing, so the send is given back
                await commands.cas_fields(db.invites, scope, invite_holds.without_settlement(inv), {"token_hash": token_hash,
                    "expires_at": _iso(expires_at), "updated_at": _iso(_now_utc())})
                barn = await find_barn_doc(db, inv.get("barn_id", "primary"), {"_id": 0, "name": 1}) or {}
                accept_url = f"{base_url_from_request(request)}/accept-invite?token={raw_token}"
            except BaseException as failure:
                await outbound_invites.release(db, claim)
                if isinstance(failure, HTTPException) and failure.status_code == 409:   # FF-04-R001: lost to a claim?
                    await invite_acceptance.refuse_change(db, scope, failure)   # or the change it lost to, as before
                raise
            async def send_reminder_mail(send_id: Optional[str] = None) -> Dict[str, Any]:
                mail = await mailer_send(
                    to=inv["email"],
                    subject=f"Reminder: your invitation to {barn.get('name') or 'EquineSync'}",
                    template="onboarding_invite",
                    preserve_ambiguity=True,   # R1: a timeout after the provider took it is "unknown", never "error"
                    variables={
                        "barn_name": barn.get("name") or "EquineSync",
                        "invitee_name": (inv.get("full_name") or inv["email"].split('@')[0]),
                        "inviter_name": user["full_name"],
                        "role_label": role_labels.get(inv["role"], inv["role"].replace('_', ' ')),
                        "accept_url": accept_url,
                        "ttl_days": ttl_days,
                    },
                )
                if mail.get("status") == "error":
                    await outbound_invites.release(db, claim)
                await invite_holds.write_send(db.invites, scope, send_id, {
                    "at": _iso(_now_utc()), "status": mail.get("status"), "id": mail.get("id"), "resend": True})
                if mail.get("status") != "error":   # R1: as on create
                    from core.minor_communication import tell_guardians_of_invite
                    await tell_guardians_of_invite(db, email=inv["email"], barn_name=barn.get("name") or "EquineSync", send=mailer_send,
                                                   source={"kind": "invite", "id": invite_id})
                return mail

            async def hold_reminder(send_id: Optional[str] = None) -> None:
                """As on create: a held invitation's reminder sends no accept mail; its claim stays spent."""
                await invite_holds.write_send(db.invites, scope, send_id, {
                    "at": _iso(_now_utc()), "status": invite_holds.HELD, "resend": True},
                    also_set={invite_holds.HELD: True})
                from core.minor_communication import tell_guardians_of_invite
                await tell_guardians_of_invite(db, email=inv["email"], barn_name=barn.get("name") or "EquineSync",
                                               send=mailer_send, source={"kind": "invite", "id": invite_id}, held=True)

            async def record_unknown_reminder(send_id: Optional[str] = None) -> None:
                await invite_holds.write_send(db.invites, scope, send_id, {
                    "at": _iso(_now_utc()), "status": "unknown", "resend": True})

            out, pending = None, None
            if invite_holds.in_effect():
                # C47 silent hold: as on create, the entry and the answer come first, and the send starts last; every
                # reminder re-decides the hold.
                send_id = await invite_holds.open_send(db.invites, scope, at=_iso(_now_utc()), resend=True)
                out = invite_holds.public_invite(await db.invites.find_one(scope, RESPONSE_PROJECTION))
                pending = invite_holds.classify_and_send(
                    db, inv["email"], partial(hold_reminder, send_id), partial(send_reminder_mail, send_id),
                    partial(record_unknown_reminder, send_id))
                mail = {"status": invite_holds.SAVED, "dev": False}
            else:
                mail = await send_reminder_mail()
            try:
                await track("invite.resent", {"invite_id": invite_id}, user["id"])
                if out is None:
                    out = invite_holds.public_invite(await db.invites.find_one(scope, RESPONSE_PROJECTION))
                if mail.get("dev") and not is_production():   # never in production, sandbox fallback included (lead, 9 Nov)
                    out["dev_accept_url"] = accept_url
                await audit.record(
                    action="invite.resent", user=user, request=request,
                    resource_type="invite", resource_id=invite_id,
                )
            finally:
                invite_holds.after_response(pending)
            return out

        @router.post("/{invite_id}/revoke")
        async def revoke_invite(invite_id: str, request: Request, user=Depends(get_current_user)):
            await invite_acceptance.release_lapsed(db, _invite_scope(user, invite_id))   # FF-04-R001, as resend
            current_invite = await db.invites.find_one({**_invite_scope(user, invite_id), "status": "pending"})
            if not current_invite:   # FF-04-R001: an invitation an acceptance holds is refused, never revoked half done
                await invite_acceptance.refuse_change(db, _invite_scope(user, invite_id),
                                                      HTTPException(404, "No pending invite found"))
            expected = getattr(request.state, "editor_invite_version", None)
            if expected and commands.version(invite_holds.public_invite({k: v for k, v in current_invite.items() if k not in RESPONSE_PROJECTION})) != expected:
                raise HTTPException(409, "The invitation changed before withdrawal.")
            res = await db.invites.update_one(
                invite_holds.without_settlement(current_invite),   # a send settling meanwhile is not an edit
                {"$set": {"status": "revoked",
                          "revoked_at": _iso(_now_utc()),
                          "revoked_by": user["full_name"]}},
            )
            if res.matched_count == 0:
                await invite_acceptance.refuse_change(db, _invite_scope(user, invite_id),
                                                      HTTPException(404, "No pending invite found"))
            await track("invite.revoked", {"invite_id": invite_id}, user["id"])
            await audit.record(
                action="invite.revoked", user=user, request=request,
                resource_type="invite", resource_id=invite_id,
            )
            return {"ok": True}

    if include_public:
        @router.get("/verify")
        async def verify_invite(token: str):
            # FF-04-R001: one read of the row, claim included; what the response must not show is dropped after.
            row = await db.invites.find_one({"token_hash": hash_token(token)}, {"_id": 0})
            if not row:
                raise HTTPException(404, "Invalid invitation link")
            row = await invite_acceptance.settle_lapsed(db, row)   # a claim left by a stopped process is settled first
            if not row:   # a resend replaced this link meanwhile
                raise HTTPException(404, "Invalid invitation link")
            inv = {k: v for k, v in row.items() if RESPONSE_PROJECTION.get(k, 1) != 0}
            if inv.get("status") != "pending":
                raise invite_acceptance.closed_answer(inv.get("status"))
            try:
                exp = datetime.fromisoformat(inv["expires_at"])
                if exp.tzinfo is None:
                    exp = exp.replace(tzinfo=timezone.utc)
                if exp < _now_utc():   # FF-04-R001: never over a revoke or a resend
                    await invite_acceptance.expire(db, inv["id"], inv["expires_at"])
                    # Whatever the expiry write did, answer this link as it now stands, if it still is one: its status
                    # after a lost write may be another link's (a resend's replacement, being accepted or expired).
                    same = await db.invites.find_one({"id": inv["id"], "token_hash": row.get("token_hash")},
                                                     {"_id": 0, "status": 1})
                    if not same:   # gone, or a resend replaced this link (a new link, a new deadline)
                        raise HTTPException(404, "Invalid invitation link")
                    # its own link: expired if still pending (its deadline passed), else as it now is
                    status = "expired" if same.get("status") == "pending" else same.get("status")
                    if status == "expired":
                        raise HTTPException(410, "This invitation has expired")
                    raise invite_acceptance.closed_answer(status)   # revoked, accepted, or claimed meanwhile
            except KeyError:
                pass
            barn = await find_barn_doc(
                db, inv.get("barn_id", "primary"),
                {"_id": 0, "name": 1, "facility_type": 1},
            ) or {}
            inv["barn"] = barn
            # IDENTITY_FEATURES=birthdate_required (founder, 9 Nov 2026): the accept page asks every new account.
            # True when accepting would create a new account (an existing one is asked at its next sign-in).
            from core import signup_birthdate
            inv["birthdate_required"] = signup_birthdate.enabled() and not await db.users.find_one(
                {"email": inv.get("email")}, {"_id": 0, "id": 1})
            # #1587 PR 3 (IDENTITY_FEATURES=account_terms): the form asks for the agreement, new account or existing.
            from core import signup_requirements as signup_rules
            inv["terms_required"] = signup_rules.account_terms_enabled()
            if inv["terms_required"]:
                # FF-02-R009: the pair the accept checks, so a page that shows an older version says so before it sends.
                inv.update(terms_version=signup_rules.TERMS_VERSION, privacy_version=signup_rules.PRIVACY_VERSION)
            # Founder, 24 Dec 2026 (IDENTITY_FEATURES=guardian_first_joins): this link's accept waits for a parent or
            # guardian, so the page says so instead of asking again. Only while the switch is on.
            from core import guardian_first_joins
            if guardian_first_joins.enabled():
                inv["awaiting_guardian"] = bool(await guardian_first_joins.awaiting_ids(
                    db, guardian_first_joins.BARN_INVITE, [row]))
            return inv

        @router.post("/accept")
        async def accept_invite(body: InviteAccept, request: Request):
            # FF-04-R001: the claim taken below is settled on every way out (given back, or accepted incomplete).
            async with invite_acceptance.Acceptance(db) as acceptance:
                with anyio.fail_after(invite_acceptance.REQUEST_SECONDS):   # never outlives its claim
                    return await _accept_invite(body, request, acceptance)

        async def _accept_invite(body: InviteAccept, request: Request, acceptance):
            inv = await db.invites.find_one({"token_hash": hash_token(body.token)})
            if not inv:
                raise HTTPException(404, "Invalid invitation")
            inv = await invite_acceptance.settle_lapsed(db, inv)   # FF-04-R001: a stopped process's claim, first
            if not inv:   # a resend replaced this link meanwhile
                raise HTTPException(404, "Invalid invitation")
            if inv.get("status") != "pending":   # one answer for every link that can't be accepted
                raise HTTPException(410, invite_acceptance.NO_LONGER_VALID)
            # FF-04-R001: before the account, the membership or any grant is written; every check below reads the claim.
            inv = await acceptance.claim(inv)
            exp = datetime.fromisoformat(inv["expires_at"])
            if exp.tzinfo is None:
                exp = exp.replace(tzinfo=timezone.utc)
            if exp < _now_utc():   # under this request's claim: nothing is granted, and no revoke can land meanwhile
                await invite_acceptance.expire(db, inv["id"], inv["expires_at"], acceptance.claim_id)
                raise HTTPException(410, "Invitation expired")
            # Phase 4D: bind the new user to the INVITE's barn. An invite with no
            # barn at all (legacy) binds to the primary barn. An invite that names
            # a barn which exists in neither barn collection is refused rather
            # than silently rebound (F-25-2, 26 Sep 2026: the check read only the
            # `barn` collection, the UAT barn lives in `barns`, and the invitee
            # landed in a barn that does not exist).
            invite_barn = inv.get("barn_id") or PRIMARY_BARN_ID
            if invite_barn != PRIMARY_BARN_ID:
                barn_exists = await find_barn_doc(db, invite_barn, {"_id": 0, "id": 1})
                if not barn_exists:
                    raise HTTPException(409, "This invitation's barn no longer exists. Ask the barn to send a new invitation.")

            existing_user = await db.users.find_one({"email": inv["email"]}, {"_id": 0})
            # FF-04-R008: the same age gate as rider sign-up, for an account
            # that would become a rider with no age recorded. An account
            # already in another barn keeps its role (below), so only a new
            # account, a private-workspace one, or a rider is asked. A new
            # account is checked before it is created; an existing one only
            # after its password is verified, so the token alone learns nothing.
            # IDENTITY_FEATURES=birthdate_required (founder, 9 Nov 2026): a new account of any role gives its date of
            # birth under the same gate; an existing account of another role with no age may give it here, and is
            # otherwise asked at its next sign-in. A recorded age is never replaced.
            from core import signup_birthdate
            birthdate_required = signup_birthdate.enabled()
            # #1587 PR 3: the agreement on the invitation form, checked as sign-up checks it (IDENTITY_FEATURES=
            # account_terms): the versions shown first (a stale page reloads before anything else), then each
            # document's own yes. A new account is checked before the age gate, an existing one after its password, so
            # the link alone learns nothing; a child's own login isn't asked here. Nothing is written before either
            # refusal, so the invitation can still be accepted.
            from core import signup_requirements as signup_rules
            from core import terms_prompt
            agreement = body.model_dump()
            # An existing account's agreement sent on the form is kept below whatever the switch (#2084): both yeses,
            # exactly true, and the current versions shown. The one name for it, so the linked-age read (only when its
            # answer is used) and the record can't drift apart (#1587, 7806935640).
            agreement_to_keep = (not signup_rules.missing_agreements(agreement)
                                 and signup_rules.versions_refusal(agreement, required=True) is None)
            terms_required = signup_rules.account_terms_enabled()

            async def agreement_gate(account=None):
                if not terms_required:
                    return
                refusal = signup_rules.versions_refusal(agreement, required=True)
                missing = [] if refusal else signup_rules.missing_agreements(agreement)
                if not refusal and not missing:
                    return
                code = "legal_versions_changed" if refusal else "agreements_required"
                # Under the platform's own audit barn, never the inviting barn or the person's home barn. An existing
                # account's refusal (after its password) is the person's own row, so their export reads it, as
                # _record_accept_blocked's is.
                await audit.record(
                    action="invite.accept_blocked", request=request, barn_id=audit.PLATFORM_AUDIT_BARN_ID,
                    **({"user": account} if account else {"actor_email": inv["email"]}),
                    resource_type="invite", resource_id=inv["id"], outcome="denied", status_code=409 if refusal else 422,
                    metadata={"reason_code": code, "role": inv.get("role")},
                )
                if refusal:
                    raise HTTPException(409, refusal)
                raise HTTPException(422, signup_rules.agreements_refusal(missing))

            async def rider_age_gate(account):
                becomes_rider = inv.get("role") == "rider" and (
                    not account or barn_joining.in_private_workspace(account) or account.get("role") == "rider")
                # A new account gives its date here; an existing one with no age is asked at its next sign-in.
                asked = becomes_rider or (birthdate_required and not account)
                if not asked or (account and (signup_birthdate.has_age(account) if birthdate_required
                                              else (account.get("minor_status") or account.get("birthdate")))):
                    return None
                if account:  # where a barn record speaks for the age, the barn corrects it, not the account
                    from core.minor_communication import barn_records_age_for
                    if await barn_records_age_for(db, account):
                        return None
                if not body.birthdate:
                    raise HTTPException(422, "Enter your date of birth to accept a rider invitation." if becomes_rider
                                        else signup_birthdate.MISSING_MESSAGE)
                rider_minor_status = minor_status_from_birthdate(body.birthdate)
                if birthdate_required and rider_minor_status == "unknown":
                    raise HTTPException(422, signup_birthdate.INVALID_MESSAGE)
                gate = account_creation_decision(rider_minor_status)
                if gate["decision"] != "allow":
                    await audit.record(
                        action="invite.accept_blocked", actor_email=inv["email"], request=request,
                        resource_type="invite", resource_id=inv["id"], outcome="denied",
                        metadata={"reason_code": gate["reason_code"], "role": inv.get("role")},
                    )
                    raise HTTPException(403, signup_birthdate.refusal_detail(gate) if birthdate_required
                                        else {"code": gate["reason_code"], "message": gate["message"]})
                return {"birthdate": body.birthdate, "minor_status": rider_minor_status}

            if not existing_user:
                await agreement_gate()
            rider_age = None if existing_user else await rider_age_gate(None)
            if existing_user:
                if not verify_pwd(body.password, existing_user.get("password_hash", "")):
                    raise HTTPException(401, "Invalid email or password")
                # Founder answer 13: a child's login a guardian now manages is refused here, after the password and
                # before any membership, grant or invite change, with the words the sign-in page shows.
                if "under_13_guardian_profiles" in (os.environ.get("IDENTITY_FEATURES") or "").lower():
                    from core.guardian_managed_login import guardian_managed, GUARDIAN_MANAGED_MESSAGE
                    if await guardian_managed(db, existing_user):
                        await _record_accept_blocked(existing_user, request, inv["id"])
                        raise HTTPException(403, GUARDIAN_MANAGED_MESSAGE)
                # A login whose own row records no age takes its linked profile's age (#1587, point 9), read only when
                # the answer is used: the form asks (account_terms), or an agreement on the request would be kept. A
                # plain acceptance with the switch off reads nothing.
                if terms_required or agreement_to_keep:
                    await terms_prompt.load_linked_age(db, existing_user, always=True)
                if terms_prompt.asked_or_not_when_unreadable(existing_user):
                    await agreement_gate(existing_user)
                accepted_user = existing_user
                accepted_existing_user = True
            else:
                if len(body.password) < 8:
                    raise HTTPException(400, "Password must be at least 8 characters")
                full_name = (body.full_name or inv.get("full_name")
                             or inv["email"].split('@')[0]).strip()
                accepted_user = {
                    "id": new_id(),
                    "email": inv["email"],
                    "full_name": full_name,
                    "role": inv["role"],
                    "barn_id": invite_barn,
                    "password_hash": hash_pwd(body.password),
                    "created_at": _iso(_now_utc()),
                    "via_invite_id": inv["id"],
                    **(rider_age or {}),
                }
                # #1587 PR 3: the versions shown, kept as sign-up keeps them, whatever the switch (nothing without both
                # yeses). USER_SECRET_FIELDS keeps it out of every response.
                consent = signup_rules.consent_record(agreement, now_iso=accepted_user["created_at"],
                                                      ip=(await client_meta(request))[1], source="invitation")
                if consent:
                    accepted_user["signup_consent"] = consent
                await acceptance.granting(accepted_user["id"])   # FF-04-R001: a new account in the barn is access
                await db.users.insert_one(accepted_user)
                accepted_existing_user = False
            if accepted_existing_user:
                rider_age = await rider_age_gate(accepted_user)
                if rider_age:  # only where no age is recorded yet; never overwrites one
                    written = await db.users.update_one(
                        {"id": accepted_user["id"], "minor_status": {"$in": [None, "", "unknown"]}, "birthdate": {"$in": [None, ""]}},
                        {"$set": rider_age})
                    if written.matched_count != 1:
                        raise HTTPException(409, "Your age was recorded meanwhile. Accept the invitation again.")
                    accepted_user = {**accepted_user, **rider_age}

            # Founder, 24 Dec 2026 (IDENTITY_FEATURES=guardian_first_joins): a minor's existing login joins another barn
            # only once a parent or guardian agrees. Before anything is granted; only the wait is written.
            if accepted_existing_user:
                from core import guardian_first_joins
                try:
                    await guardian_first_joins.hold(db, kind=guardian_first_joins.BARN_INVITE, invitation=inv,
                                                    barn_id=invite_barn, user=accepted_user, role=inv.get("role"))
                except guardian_first_joins.Held as held:
                    await audit.record(
                        action="invite.accept_held", user=accepted_user, request=request,
                        barn_id=audit.PLATFORM_AUDIT_BARN_ID, resource_type="invite", resource_id=inv["id"],
                        outcome="denied", status_code=held.status, metadata={"reason_code": held.code},
                    )
                    raise HTTPException(held.status, held.message)
            await acceptance.granting(accepted_user["id"])   # FF-04-R001: from here a failure is settled on what it wrote
            # #1587 PR 3: an existing account that agreed on this form, to the current pair, keeps it as the agreement at
            # sign-in keeps one, whatever the switch. A pair that isn't current isn't recorded: that record names the
            # current pair. A child's own login isn't asked, so nothing is recorded for it.
            if (accepted_existing_user and agreement_to_keep
                    and terms_prompt.asked_or_not_when_unreadable(accepted_user)):
                prior_state = terms_prompt.status_for(accepted_user)["state"]
                record = terms_prompt.acceptance_record(now_iso=_iso(_now_utc()), ip=(await client_meta(request))[1],
                                                        prior_state=prior_state, source="invitation")
                await db.users.update_one({"id": accepted_user["id"]}, {"$set": {"terms_acceptance": record}})
                accepted_user = {**accepted_user, "terms_acceptance": record}
                # Filed under the platform's own audit barn, as a refused accept is (_record_accept_blocked): under the
                # person's home barn it would tell those managers their member accepted an invitation elsewhere (the
                # lead's ruling A, 13 Nov 2026). The person's own export still reads it.
                await audit.record(
                    action="auth.terms_accepted", user=accepted_user, request=request,
                    barn_id=audit.PLATFORM_AUDIT_BARN_ID, resource_type="user", resource_id=accepted_user["id"],
                    metadata={"terms_version": record["terms_version"], "privacy_version": record["privacy_version"],
                              "prior_state": prior_state, "source": "invitation"},
                )
            accepted_user, membership, has_setup_role = await _grant(
                inv, accepted_user, invite_barn, acceptance, accepted_existing_user=accepted_existing_user)

            from core.session_epochs import user_epoch
            source_epoch = user_epoch(accepted_user)
            # FF-39-R009: the acceptance is a password sign-in; its time and factor go in both tokens, and a refresh
            # carries them forward (no session id: an ordinary sign-in opens no session row).
            signed_in = {"amr": ["pwd"], "auth_time": _iso(_now_utc())}
            token = create_token(accepted_user["id"], accepted_user["role"], resolve_barn_id(accepted_user), session_version=source_epoch,
                                 session_claims=signed_in)
            ua, ip = await client_meta(request)
            refresh = await issue_refresh_token(db, accepted_user["id"], session_version=source_epoch, user_agent=ua, ip=ip,
                                                session_claims=signed_in)
            await track("invite.accepted",
                        {"invite_id": inv["id"], "role": inv["role"], "existing_user": accepted_existing_user},
                        accepted_user["id"])
            # Filed under the inviting barn, as invite.created/resent/revoked are (lead's ruling A, 13 Nov 2026): under the
            # person's home barn it told those managers their member joined elsewhere, and its absence told the inviting
            # barn the person already had an account. A barn reader never sees existing_user (core/audit_barn_view).
            # The actor's role is the one they now hold in this barn, not their home role: an existing trainer invited
            # as an owner would otherwise show "trainer" here, telling this barn the account and its role elsewhere.
            await audit.record(
                action="invite.accepted", user=accepted_user, request=request, barn_id=invite_barn,
                actor_role=membership.get("role") or inv["role"],
                resource_type="invite", resource_id=inv["id"],
                metadata={"role": inv["role"], "existing_user": accepted_existing_user},
            )
            return {
                "token": token,
                "refresh_token": refresh,
                "expires_in_seconds": jwt_exp_hours * 3600,
                "user": user_safe(accepted_user),
                "accepted_existing_user": accepted_existing_user,
                "membership": {k: membership.get(k) for k in (
                    "id", "account_id", "account_type", "barn_id", "role",
                    "membership_status", "relationship_type", "is_primary",
                )},
                "auto_launch_onboarding": has_setup_role,
            }

        async def _grant(inv, accepted_user, invite_barn, acceptance, *, accepted_existing_user, accepted_fields=None):
            """What accepting grants, once every check has passed and ``acceptance.granting`` was called for the account.
            The invitee's own accept and a guardian's agreement to a minor's waiting accept (guardian_first_joins) both
            grant here, so the two can't drift apart. Returns the account as it now stands, the membership, and whether
            the role opens the barn's setup."""
            # FD-2026-10-05-47: an account added by a barn belongs to that barn.
            # An existing account already in a barn is never overwritten (the
            # BN4 rule in the accept route stands). One that signed up on its own and is
            # still in its private workspace has no barn to protect: it is
            # attached to the inviting barn with the invited role, so it is
            # never offered "create a barn or join one".
            attached_from_private = False
            if accepted_existing_user and barn_joining.in_private_workspace(accepted_user):
                attach = barn_joining.attach_fields_for_invite(accepted_user, inv, invite_barn, _iso(_now_utc()))
                await db.users.update_one({"id": accepted_user["id"]}, {"$set": attach})
                accepted_user = {**accepted_user, **attach}
                attached_from_private = True

            membership = await upsert_invite_membership(
                db,
                accepted_user,
                invite=inv,
                barn_id=invite_barn,
                is_primary=(not accepted_existing_user) or attached_from_private,
            )
            # 21n (lead, 15 Nov 2026): the barn's invitation answers the person's own request to join that barn, so the
            # request does not linger (as core.barn_joining.decide withdraws the others when one is approved).
            await db.barn_join_requests.update_many(
                {"user_id": accepted_user["id"], "barn_id": invite_barn, "status": "pending"},
                {"$set": {"status": "withdrawn", "decided_at": _iso(_now_utc())}},
            )
            # FD-08: leasee grants issued to this email on horses in the
            # invite's barn become active once the account is in that barn.
            # The invite reached this email, so accepting it proves the inbox, verified flag or not.
            await leasee_grants.activate_pending_grants(db, {**accepted_user, "barn_id": invite_barn}, via_invite=True)
            await horse_ledger_grants.activate_pending_grants(db, {**accepted_user, "barn_id": invite_barn}, via_invite=True)
            await provider_client_requests.attach_pending_requests(db, accepted_user, via_invite=True)  # FD-2026-09-28-38 item 3, Phase B
            acceptance.finish(await db.invites.update_one(
                acceptance.held(),   # FF-04-R001: marked accepted only under this request's own claim
                {"$set": {"status": "accepted",
                          "accepted_at": _iso(_now_utc()),
                          "accepted_user_id": accepted_user["id"],
                          "accepted_existing_user": accepted_existing_user,
                          "accepted_membership_id": membership["id"],
                      **(accepted_fields or {})},
                 "$unset": {invite_acceptance.CLAIM_FIELD: ""}},
            ))

            has_setup_role = inv["role"] in ("admin", "barn_manager")
            # FF-05-R001: progress is per person and barn; joining this barn starts this barn's.
            # Made only when missing, in one step, so a second accept or a setup read alongside never collides.
            try:
                await db.onboarding_progress.update_one(
                    {"user_id": accepted_user["id"], "barn_id": invite_barn},
                    {"$setOnInsert": {
                        "steps": {s["id"]: "pending" for s in onboarding_steps},
                        "current_step": onboarding_steps[0]["id"],
                        "data": {},
                        "completed": not has_setup_role,
                        "auto_launch": has_setup_role,
                        "created_at": _iso(_now_utc()),
                        "updated_at": _iso(_now_utc()),
                    }},
                    upsert=True)
            except DuplicateKeyError:
                pass

            return accepted_user, membership, has_setup_role

        async def _complete_for_guardian(db_, wait, minor, guardian):
            """A guardian agreed (core.guardian_first_joins.answer): the minor joins as their own accept would have made
            them, under a new claim on the invitation and on the link they used. Raises guardian_first_joins.Refused
            when it can't be accepted now, with nothing granted."""
            from core import guardian_first_joins as joins
            closed = joins.Refused(410, joins.LAPSED_WORDS)
            async with invite_acceptance.Acceptance(db) as acceptance:
                with anyio.fail_after(invite_acceptance.REQUEST_SECONDS):   # never outlives its claim
                    inv = await db.invites.find_one({"id": wait.get("invitation_id")}, {"_id": 0})
                    inv = await invite_acceptance.settle_lapsed(db, inv) if inv else None
                    if not inv or inv.get("status") != "pending" or not joins._same_link(wait, inv):
                        raise closed
                    try:
                        inv = await acceptance.claim(inv)
                    except HTTPException:
                        raise closed
                    exp = joins._when(inv.get("expires_at"))
                    if exp is None or exp < _now_utc():   # under this claim: nothing is granted
                        await invite_acceptance.expire(db, inv["id"], inv["expires_at"], acceptance.claim_id)
                        raise closed
                    invite_barn = inv.get("barn_id") or PRIMARY_BARN_ID
                    if invite_barn != PRIMARY_BARN_ID and not await find_barn_doc(db, invite_barn, {"_id": 0, "id": 1}):
                        raise joins.Refused(409, "This invitation's barn no longer exists. The barn can send a new invitation.",
                                            lapse="barn_gone")
                    # As the minor's own accept found them: the invitation's address still names this account, and it
                    # isn't a child's login a guardian now manages (founder answer 13). Else the guardian is told only
                    # that it can't go ahead now.
                    changed = joins.Refused(409, joins.cant_join_sentence(joins.first_name(minor),
                                                                          await joins.barn_name(db, invite_barn)),
                                            lapse="account_changed")
                    named = await db.users.find_one({"email": inv["email"]}, {"_id": 0, "id": 1})
                    if not named or named.get("id") != minor.get("id"):
                        raise changed
                    if "under_13_guardian_profiles" in (os.environ.get("IDENTITY_FEATURES") or "").lower():
                        from core.guardian_managed_login import guardian_managed
                        if await guardian_managed(db, minor):
                            raise changed
                    try:
                        await acceptance.granting(minor["id"])
                    except HTTPException:
                        raise closed
                    joined, membership, _ = await _grant(inv, minor, invite_barn, acceptance, accepted_existing_user=True,
                                                         accepted_fields={"accepted_after_guardian": True})
            await track("invite.accepted", {"invite_id": inv["id"], "role": inv["role"], "existing_user": True}, joined["id"])
            # Filed as the invitee's own accept is (above): under the inviting barn, the actor the account that joined, in
            # the role it now holds there. Which guardian agreed is filed with the platform (guardian.join_answered).
            await audit.record(
                action="invite.accepted", user=joined, barn_id=invite_barn,
                actor_role=membership.get("role") or inv["role"], resource_type="invite", resource_id=inv["id"],
                metadata={"role": inv["role"], "existing_user": True, "after_guardian": True},
            )
            return {"barn_id": invite_barn, "membership_id": membership.get("id")}

        # Founder, 24 Dec 2026 (IDENTITY_FEATURES=guardian_first_joins): a parent or guardian answers a minor's waiting
        # acceptance, of a barn's invitation or an owner record's. Mounted with the public routes, so without the barn's
        # facility dependencies: the guardian decides about their child, whichever barn they are signed in to.
        def _require_guardian_first() -> None:
            from core import guardian_first_joins
            if not guardian_first_joins.enabled():
                raise HTTPException(404, "Not Found")

        @router.get("/guardian-asks")
        async def guardian_asks(user=Depends(get_current_user)):
            _require_guardian_first()
            from core import guardian_first_joins
            return {"items": await guardian_first_joins.asks_for(db, user)}

        @router.post("/guardian-asks/{wait_id}/{answer}")
        async def answer_guardian_ask(wait_id: str, answer: str, user=Depends(get_current_user)):
            _require_guardian_first()
            if answer not in ("agree", "decline"):
                raise HTTPException(404, "Not Found")
            from core import guardian_first_joins as joins
            from core import owner_record_links

            async def complete(db_, wait, minor, guardian):
                if wait.get("kind") == joins.OWNER_RECORD:
                    return await owner_record_links.complete_for_guardian(db, wait, minor)
                return await _complete_for_guardian(db, wait, minor, guardian)

            try:
                done = await joins.answer(db, user, wait_id, agree=answer == "agree", complete=complete)
            except joins.Refused as refused:
                raise HTTPException(refused.status, refused.message)
            return {**{k: done[k] for k in ("id", "answer", "barn_name", "child_name")},
                    "items": await joins.asks_for(db, user)}

    if include_protected:
        from core import onboarding_commands as commands

        async def invite_setup_preflight(body, user, source_version):
            require_setup_role(user)
            if source_version != "new": raise HTTPException(409, "This invite requires a new editor.")
            if body.role not in roles: raise HTTPException(400, "Invalid role")
            if await db.invites.find_one(barn_filter(user, {"email": body.email.lower(), "status": "pending"})):
                raise HTTPException(409, "An invite for this email is already pending. Review that invitation.")
            await outbound_invites.check(db, actor=user, barn_id=resolve_barn_id(user), address=body.email.lower(), kind="invite")

        command_router = APIRouter()
        commands.register_command(command_router, db=db, get_current_user=get_current_user, action="staff-invite", model=InviteCreate,
                                  execute=commands.legacy_execute(create_invite_with_link, with_request=True), preflight=invite_setup_preflight,
                                  data_fields={"email", "full_name", "role", "message"},
                                  refused_before_write=(outbound_invites.LimitReached,))
        from core import recovery_workspace as workspace
        from core.editor_commands import register_editor_command

        class InviteTarget(BaseModel):
            target_id: str

        async def workspace_source(user, context):
            await workspace.authorize(db, user, context)
            return commands.version(await workspace.invitation_source(db, user))

        def register_invite_source(adapter):
            @command_router.get("/editor-sources/" + adapter)
            async def invite_source(subject_id: str, response: Response, review: bool=False, user=Depends(get_current_user)):
                response.headers["Cache-Control"] = "no-store"
                context = {"adapter": adapter, "subject_id": subject_id, "record_id": None, "source_version": workspace.SOURCE_VERSION}
                await workspace.authorize(db,user,context)
                await invite_acceptance.release_lapsed(db, barn_filter(user))   # FF-04-R001: as the barn's list does
                rows=await workspace.invitation_source(db,user)
                result={"source_version":commands.version(rows)}
                if review:result['review']=[{'label':'invitation','values':{k:row[k] for k in ('id','email','full_name','role','status','created_at','updated_at') if k in row}} for row in rows]
                return result

        def register_invite_action(adapter, action, model):
            async def preflight(parsed, user, context, base):
                if base != await workspace_source(user, context): raise HTTPException(409, "Invitations changed. Review the current list before acting.")
                if action == "create":
                    if parsed.role not in roles: raise HTTPException(422, "Invalid role")
                    if _is_trainer(user) and parsed.role not in TRAINER_INVITABLE_ROLES: raise HTTPException(403, "Trainers invite clients; management invites staff.")
                    if await db.invites.find_one(barn_filter(user, {"email": parsed.email.lower(), "status": "pending"})): raise HTTPException(409, "An invitation is already pending. Review that invitation.")
                    await outbound_invites.check(db, actor=user, barn_id=resolve_barn_id(user), address=parsed.email.lower(), kind="invite")
                else:
                    target = await db.invites.find_one({**_invite_scope(user, parsed.target_id), "status": "pending"}, {"_id": 0, "email": 1, "barn_id": 1})
                    if not target:   # FF-04-R001: an invitation an acceptance holds is answered as the direct routes do
                        await invite_acceptance.refuse_change(db, _invite_scope(user, parsed.target_id),
                                                              HTTPException(404, "No current pending invitation found."))
                    if action == "resend":   # R1: an ordinary refusal comes back as the receipt's fixed words
                        await outbound_invites.check(db, actor=user, barn_id=target.get("barn_id"), address=target.get("email") or "", kind="invite_resend")
            async def execute(parsed, request, user, context, base, request_id):
                if action == "create":
                    try:
                        await preflight(parsed, user, context, base)   # its limit check only reads
                        return await create_invite_with_link(parsed, request, user)
                    except outbound_invites.LimitReached as refusal:
                        # R1: another send spent the budget after the framework's own preflight, so this re-run's check,
                        # or the spend in create_invite_with_link (before the reservation and the invitation), refused.
                        # Nothing was saved: the receipt reads as refused, with the limit's fixed words, never held (#1454).
                        from core.editor_commands import ModuleActionNotApplied
                        raise ModuleActionNotApplied({"actor_id": user["id"], "barn_id": resolve_barn_id(user), "request_id": request_id,
                            "action": action, "subject_id": context["subject_id"], "target_id": None,
                            "effect": "not_recorded"}, refusal.detail) from refusal
                # Only reads; a refusal here (another manager withdrew it, the list changed) saved nothing. Its text is
                # stored on the receipt and shown, so a refusal added here must be fixed text naming no one.
                try:
                    await preflight(parsed, user, context, base)
                    # Bind the exact reviewed snapshot, not a newer target read.
                    snapshot = await workspace.invitation_source(db, user)
                    if base != commands.version(snapshot): raise HTTPException(409, "Invitations changed. Review the current list before acting.")
                    target = next((row for row in snapshot if row.get("id") == parsed.target_id and row.get("status") == "pending"), None)
                    if not target: raise HTTPException(404, "No current pending invitation found.")
                except HTTPException as refusal:
                    if not 400 <= refusal.status_code < 500: raise
                    from core.editor_commands import ModuleActionNotApplied
                    raise ModuleActionNotApplied({"actor_id": user["id"], "barn_id": resolve_barn_id(user), "request_id": request_id,
                        "action": action, "subject_id": context["subject_id"], "target_id": parsed.target_id,
                        "effect": "not_recorded"}, refusal.detail) from refusal
                # From here resend_invite and revoke_invite write and send mail, so any refusal in them stays held, except
                # the invitation mail limit, which resend_invite raises before it writes anything.
                request.state.editor_invite_version = commands.version(target)
                try:
                    result = await (resend_invite(parsed.target_id, request, user) if action == "resend" else revoke_invite(parsed.target_id, request, user))
                except outbound_invites.LimitReached as refusal:
                    # R1: spent by another send between the check above and this one. resend_invite spends before it writes
                    # anything, so nothing was saved: the receipt reads as refused, with the limit's fixed words.
                    from core.editor_commands import ModuleActionNotApplied
                    raise ModuleActionNotApplied({"actor_id": user["id"], "barn_id": resolve_barn_id(user), "request_id": request_id,
                        "action": action, "subject_id": context["subject_id"], "target_id": parsed.target_id,
                        "effect": "not_recorded"}, refusal.detail) from refusal
                return {"id": parsed.target_id, **result}
            def projection(result):
                ack = {"id": result["id"]}
                if "sends" in result: ack["mail_status"] = (result.get("sends") or [{}])[-1].get("status")
                return ack
            register_editor_command(command_router, db=db, get_current_user=get_current_user, adapter=adapter, action=action, model=model,
                authorize=workspace.authorize, execute=execute, preflight=preflight, project_result=projection,
                data_fields={"email", "full_name", "role", "message"} if action == "create" else {"target_id"})

        register_invite_source("workspace_invite")
        register_invite_source("workspace_invite_action")
        register_invite_action("workspace_invite", "create", InviteCreate)
        register_invite_action("workspace_invite_action", "resend", InviteTarget)
        register_invite_action("workspace_invite_action", "revoke", InviteTarget)

        # Keep existing /invites paths intact and expose the common command
        # API beside them, without prefix traversal or duplicate endpoints.
        combined = APIRouter()
        combined.include_router(router)
        combined.include_router(command_router)
        return combined
    return router
