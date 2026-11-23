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

from core import horse_ledger_grants, leasee_grants, signup_requirements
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


class InviteCreate(BaseModel):
    email: EmailStr
    full_name: Optional[str] = None
    role: str
    barn_id: Optional[str] = "primary"
    message: Optional[str] = None


class InviteAccept(signup_requirements.AgreementChoices):
    agreement_preview: bool = False
    token: str
    password: str
    full_name: Optional[str] = None
    # FF-04-R008: a rider invite records the rider's date of birth, as rider
    # sign-up does, so the account never reaches messaging without an age.
    birthdate: Optional[str] = None


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat()


def hash_token(t: str) -> str:
    return hashlib.sha256(t.encode("utf-8")).hexdigest()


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

        @router.get("")
        async def list_invites_full(user=Depends(get_current_user)):
            if _is_trainer(user):  # a trainer sees the invitations they sent
                scope = barn_filter(user, {"invited_by_id": user["id"]})
            else:
                require_setup_role(user)
                scope = barn_filter(user)
            rows = [invite_holds.public_invite(r) for r in
                    await db.invites.find(scope, RESPONSE_PROJECTION).sort("created_at", -1).to_list(500)]
            # R1: when the barn can next mail each pending row's address (None: now); the screen shows it on Resend.
            pending = sorted({r["email"] for r in rows if r.get("status") == "pending" and r.get("email")})
            after = await outbound_invites.available_at(db, actor=user, barn_id=resolve_barn_id(user), addresses=pending)
            for row in rows:
                row["mail_available_at"] = after.get(row.get("email")) if row.get("status") == "pending" else None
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
            inv = await db.invites.find_one(scope)
            if not inv:
                raise HTTPException(404, "Invite not found")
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
            except BaseException:
                await outbound_invites.release(db, claim)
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
            current_invite = await db.invites.find_one({**_invite_scope(user, invite_id), "status": "pending"})
            if not current_invite: raise HTTPException(404, "No pending invite found")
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
                raise HTTPException(404, "No pending invite found")
            await track("invite.revoked", {"invite_id": invite_id}, user["id"])
            await audit.record(
                action="invite.revoked", user=user, request=request,
                resource_type="invite", resource_id=invite_id,
            )
            return {"ok": True}

    if include_public:
        @router.get("/verify")
        async def verify_invite(token: str):
            inv = await db.invites.find_one({"token_hash": hash_token(token)}, RESPONSE_PROJECTION)
            if not inv:
                raise HTTPException(404, "Invalid invitation link")
            if inv.get("status") != "pending":
                raise HTTPException(410, f"This invitation is {inv.get('status')}")
            try:
                exp = datetime.fromisoformat(inv["expires_at"])
                if exp.tzinfo is None:
                    exp = exp.replace(tzinfo=timezone.utc)
                if exp < _now_utc():
                    await db.invites.update_one({"id": inv["id"]}, {"$set": {"status": "expired"}})
                    raise HTTPException(410, "This invitation has expired")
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
            return inv

        @router.post("/accept")
        async def accept_invite(body: InviteAccept, request: Request):
            inv = await db.invites.find_one({"token_hash": hash_token(body.token)})
            if not inv:
                raise HTTPException(404, "Invalid invitation")
            if inv.get("status") != "pending":
                raise HTTPException(410, f"Invitation is {inv.get('status')}")
            exp = datetime.fromisoformat(inv["expires_at"])
            if exp.tzinfo is None:
                exp = exp.replace(tzinfo=timezone.utc)
            if exp < _now_utc():
                if not body.agreement_preview:
                    await db.invites.update_one({"id": inv["id"]}, {"$set": {"status": "expired"}})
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

            async def rider_age_gate(account):
                becomes_rider = inv.get("role") == "rider" and (
                    not account or barn_joining.in_private_workspace(account) or account.get("role") == "rider")
                # A new account gives its date here; an existing one with no age is asked at its next sign-in.
                existing_rider = account and account.get("role") == "rider"
                asked = becomes_rider or existing_rider or (birthdate_required and not account)
                if not asked or (account and (signup_birthdate.has_age(account) if birthdate_required
                                              else (account.get("minor_status") or account.get("birthdate")))):
                    return None
                if account:  # where a barn record speaks for the age, the barn corrects it, not the account
                    from core.minor_communication import barn_records_age_for
                    if await barn_records_age_for(db, account):
                        return None
                if not body.birthdate:
                    if existing_rider and not becomes_rider:
                        raise HTTPException(422, {"code": "invite_birthdate_required",
                                                  "message": "Enter your date of birth to continue with your rider account."})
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

            rider_age = None if existing_user else await rider_age_gate(None)
            def own_acceptance():
                receipt = signup_requirements.consent_record(body.model_dump(), now_iso=_iso(_now_utc()),
                                                            ip=invite_ip, source="invitation")
                if receipt is None:
                    raise HTTPException(422, "Agree to the Terms of Service and the Privacy Policy.")
                return receipt

            _, invite_ip = await client_meta(request)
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
                accepted_user = existing_user
                accepted_existing_user = True
            else:
                if len(body.password) < 8:
                    raise HTTPException(400, "Password must be at least 8 characters")
                if body.agreement_preview:
                    return {"agreement_actor": "self"}
                full_name = (body.full_name or inv.get("full_name")
                             or inv["email"].split('@')[0]).strip()
                agreement = own_acceptance()
                accepted_user = {
                    "signup_consent": agreement,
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
                await db.users.insert_one(accepted_user)
                accepted_existing_user = False
            protected = None
            if accepted_existing_user:
                rider_age = await rider_age_gate(accepted_user)
                # An adult birthdate supplied here cannot override a child's
                # linked barn records. Use the application's authoritative age resolution.
                from core.minor_communication import protected_account_student_id
                protected = None if rider_age else await protected_account_student_id(
                    db, barn_id=invite_barn, user_id=accepted_user["id"])
                if body.agreement_preview:
                    return {"agreement_actor": "guardian" if protected is not None else "self"}
                if protected is None:
                    agreement = own_acceptance()

            async def persist_membership(db, accepted_user, inv, agreement):
                # A guardian-approved admission passes its transaction-bound database here.
                attached_from_private = False
                if accepted_existing_user:
                    if not accepted_user.get("signup_consent") or accepted_user.get("signup_consent_pending"):
                        await db.users.update_one({"id": accepted_user["id"], "signup_consent": accepted_user.get("signup_consent"),
                                                   "signup_consent_pending": accepted_user.get("signup_consent_pending")},
                                                  {"$set": {"signup_consent": agreement, "signup_consent_pending": False}})
                    if rider_age:  # only where no age is recorded yet; never overwrites one
                        written = await db.users.update_one(
                            {"id": accepted_user["id"], "minor_status": {"$in": [None, "", "unknown"]}, "birthdate": {"$in": [None, ""]}},
                            {"$set": rider_age})
                        if written.matched_count != 1:
                            raise HTTPException(409, "Your age was recorded meanwhile. Accept the invitation again.")
                        accepted_user = {**accepted_user, **rider_age}

                # FD-2026-10-05-47: an account added by a barn belongs to that barn.
                # An existing account already in a barn is never overwritten (the
                # BN4 rule above stands). One that signed up on its own and is
                # still in its private workspace has no barn to protect: it is
                # attached to the inviting barn with the invited role, so it is
                # never offered "create a barn or join one".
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
                await db.invites.update_one(
                    {"id": inv["id"]},
                    {"$set": {"status": "accepted",
                              "signup_consent": agreement,
                              "accepted_at": _iso(_now_utc()),
                              "accepted_user_id": accepted_user["id"],
                              "accepted_existing_user": accepted_existing_user,
                              "accepted_membership_id": membership["id"]}},
                )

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

            if protected is not None:
                from routes.student_guardians import commit_guardian_invitation
                accepted_user, membership, has_setup_role = await commit_guardian_invitation(
                    db, inv, protected, accepted_user, persist_membership)
            else:
                accepted_user, membership, has_setup_role = await persist_membership(db, accepted_user, inv, agreement)

            from core.session_epochs import user_epoch
            source_epoch = user_epoch(accepted_user)
            token = create_token(accepted_user["id"], accepted_user["role"], resolve_barn_id(accepted_user), session_version=source_epoch)
            ua, ip = await client_meta(request)
            refresh = await issue_refresh_token(db, accepted_user["id"], session_version=source_epoch, user_agent=ua, ip=ip)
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
                    if not target: raise HTTPException(404, "No current pending invitation found.")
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
