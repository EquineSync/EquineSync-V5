"""One atomic password-reset effect, with no sequential fallback or providers.

The caller prepares the password hash and server timestamp once. Driver
transaction retries repeat only database reads/writes in the same session;
audit/email work and any public retry stay outside this boundary.
"""
from datetime import datetime, timezone

from fastapi import HTTPException
from pymongo.errors import PyMongoError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from core import admin_setup
from core.auth_tokens import PURPOSE_PASSWORD_RESET, _hash
from core.session_epochs import MAX_EPOCH, RESET_MARKER, epoch_query, proof_epoch


def invalid():
    raise HTTPException(400, "Invalid or expired reset token")


def unconfirmed():
    return HTTPException(503, {
        "code": "password_reset_outcome_unconfirmed",
        "message": "The password reset result could not be confirmed. Try signing in with your new password before requesting another reset link. Do not automatically submit this reset again.",
    })


async def reset_sessions(db, raw_token, password_hash, now):
    if not isinstance(raw_token, str) or not raw_token:
        invalid()
    token_hash = _hash(raw_token)
    stamp = now.astimezone(timezone.utc).isoformat()

    async def apply(session):
        records = await db.auth_tokens.find(
            {"token_hash": token_hash, "purpose": PURPOSE_PASSWORD_RESET},
            session=session).to_list(2)
        if len(records) != 1:
            invalid()
        rec = records[0]
        if rec.get("used") is not False or "_id" not in rec:
            invalid()
        try:
            expires = datetime.fromisoformat(rec["expires_at"])
            if expires.tzinfo is None or expires < now:
                invalid()
        except (KeyError, TypeError, ValueError):
            invalid()
        user_id = rec.get("user_id")
        if not isinstance(user_id, str) or not user_id:
            invalid()
        people = await db.users.find({"id": user_id}, session=session).to_list(2)
        if len(people) != 1 or people[0].get("id") != user_id or "_id" not in people[0]:
            invalid()
        user = people[0]
        try:
            current = proof_epoch(user, rec)
            expected = epoch_query(user)
        except ValueError:
            invalid()
        if current == MAX_EPOCH:
            invalid()
        claimed = await db.auth_tokens.update_one(
            {"_id": rec["_id"], "token_hash": token_hash,
             "purpose": PURPOSE_PASSWORD_RESET, "used": False},
            {"$set": {"used": True, "used_at": stamp}}, session=session)
        if claimed.matched_count != 1:
            invalid()
        which = {"_id": user["_id"], **expected}
        fields = {"password_hash": password_hash, RESET_MARKER: current + 1, "mfa_trusted_devices": []}
        verified_now = admin_setup.is_marked(user.get("password_hash")) and user.get("email_verified") is not True
        if admin_setup.is_marked(user.get("password_hash")):
            # An account a platform administrator set up, given its first password through a link mailed to its
            # address: that proves the address (the lead on #1670, 7881200950, point 2). Keyed on the marker this
            # read, which is in the write's filter, so the two cannot drift apart.
            which["password_hash"] = user["password_hash"]
            fields["email_verified"] = True
        changed = await db.users.update_one(
            which, {"$set": fields, "$inc": {"session_version": 1}}, session=session)
        if changed.matched_count != 1:
            invalid()
        await db.auth_tokens.update_many(
            {"user_id": user_id, "purpose": PURPOSE_PASSWORD_RESET, "used": False},
            {"$set": {"used": True, "used_at": stamp}}, session=session)
        # Every device's session ends here, as with sign out everywhere: the reason (core/lost_device.py
        # ALL_SESSIONS_ENDED) keeps each one on the person's device list, so a lost one can still be reported.
        await db.refresh_tokens.update_many(
            {"user_id": user_id, "revoked": False},
            {"$set": {"revoked": True, "revoked_reason": "all_sessions_ended"}}, session=session)
        # Audit receives only the existing actor identity fields after commit. ``verified_now`` says the address was
        # proven by this write, so the route binds what was addressed to it, as verify-email does; it is not audited.
        return {**{key: user[key] for key in ("id", "email", "role", "barn_id") if key in user},
                **({"verified_now": True} if verified_now else {})}

    try:
        async with await db.client.start_session() as session:
            return await session.with_transaction(
                apply, read_concern=ReadConcern("snapshot"),
                write_concern=WriteConcern("majority"), max_commit_time_ms=10000)
    except (PyMongoError, NotImplementedError):
        # Includes unsupported topology and ambiguous commit results. Neither
        # proves that a dispatched reset had no effect; never replay it here.
        raise unconfirmed() from None
