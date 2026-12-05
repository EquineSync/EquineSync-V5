"""Primary account sign-in. Gmail import and Calendar authorization have independent custody."""
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.security import HTTPBearer
from pydantic import BaseModel

from core import audit, auth_abuse, google_account_signin as google, privileged_session
from core.config import login_attempt_window_minutes, login_lockout_enabled, login_lockout_minutes, login_max_attempts
from core.client_ip import client_ip
from core.guardian_managed_login import ended_login_status
from core.login_attempts import check_lockout, clear_attempts, record_failure
from core.rate_limit import auth_rate_limiter
from core.session_epochs import epoch_query, user_epoch


class PasswordProof(BaseModel):
    password: str


class GoogleProof(BaseModel):
    credential: str
    nonce: str
    device_token: str | None = None


def build_router(db, get_current_user, finish_signin, verify_password, now_iso):
    bearer = HTTPBearer()
    router = APIRouter(prefix="/auth/google", dependencies=[Depends(auth_rate_limiter)])

    @router.get("/config")
    async def config(response: Response):
        response.headers["Cache-Control"] = "no-store, private"
        return {"client_id": google.client_id()}

    @router.post("/challenge")
    async def login_challenge():
        return await google.challenge(db, "login")

    async def check_account_lock(user):
        key = auth_abuse.lockout_key(user["email"], True) if auth_abuse.enabled() else user["email"].lower()
        if login_lockout_enabled() and await check_lockout(db, key):
            raise HTTPException(423, "Account temporarily locked. Try again later.")
        return key

    async def link_context(request, user):
        claims = request.state.auth_claims
        sid = claims.get("sid")
        if not sid or ended_login_status(user):
            raise HTTPException(401, "Sign in again.")
        if privileged_session.holds_platform_role(user):
            privileged_session.enforce_step_up(user)
        # Authenticated challenge and finish must be the same current sign-in;
        # normal refresh rotates the token but keeps the sid, and logout ends it.
        if not await db.refresh_tokens.find_one({
            "session_claims.sid": sid, "user_id": user["id"], "session_version": user_epoch(user),
            "revoked": False, "expires_at": {"$gt": now_iso()},
        }, {"_id": 1}):
            raise HTTPException(401, "Sign in again.")
        return {"actor": user["id"], "session": sid, "epoch": user_epoch(user),
                "generation": user.get(google.GENERATION)}

    async def check_password(request, user, password):
        key = await check_account_lock(user)
        account = await db.users.find_one({"id": user["id"], **epoch_query(user)}, {"password_hash": 1})
        if not account or not verify_password(password, account.get("password_hash", "")):
            if login_lockout_enabled():
                await record_failure(db, key, max_attempts=login_max_attempts(),
                                     window_minutes=login_attempt_window_minutes(),
                                     lockout_minutes=login_lockout_minutes(), ip=client_ip(request))
            raise HTTPException(401, "Invalid credentials")

    @router.get("/link")
    async def link_status(response: Response, user=Depends(get_current_user)):
        response.headers["Cache-Control"] = "no-store, private"
        return {"linked": bool(user.get(google.SUBJECT))}

    @router.post("/link/challenge")
    async def link_challenge(request: Request, body: PasswordProof, user=Depends(get_current_user)):
        google.required_audience()
        context = await link_context(request, user)
        await check_password(request, user, body.password)
        return await google.challenge(db, "link", context)

    @router.post("/link")
    async def link(request: Request, body: GoogleProof, user=Depends(get_current_user)):
        context = await link_context(request, user)
        key = await google.consume(db, "link", body.credential, body.nonce, context)
        # Certificate retrieval can yield while the starter logs out or their
        # authority changes. Revalidate the actual bearer, then its session,
        # before the generation-fenced update can commit.
        current = await get_current_user(await bearer(request), request)
        if await link_context(request, current) != context:
            raise HTTPException(401, "Sign in again.")
        await google.bind(db, current, key)
        await audit.record(action="auth.google.linked", user=user, request=request,
                           resource_type="account", resource_id=user["id"])
        return {"linked": True}

    @router.post("/unlink")
    async def unlink(request: Request, body: PasswordProof, user=Depends(get_current_user)):
        await link_context(request, user)
        await check_password(request, user, body.password)
        changed = await db.users.update_one({
            "id": user["id"], **epoch_query(user), google.GENERATION: user.get(google.GENERATION),
            google.SUBJECT: user.get(google.SUBJECT),
        }, {"$unset": {google.SUBJECT: ""}, "$set": {google.GENERATION: uuid.uuid4().hex}})
        if not changed.matched_count:
            raise HTTPException(409, "Account link changed. Try again.")
        await audit.record(action="auth.google.unlinked", user=user, request=request,
                           resource_type="account", resource_id=user["id"])
        return {"linked": False}

    @router.post("/login")
    async def login(request: Request, body: GoogleProof):
        key = await google.consume(db, "login", body.credential, body.nonce)
        user = await db.users.find_one({google.SUBJECT: key})
        if not user:
            raise HTTPException(401, google.INVALID)
        attempt_key = await check_account_lock(user)
        if login_lockout_enabled():
            await clear_attempts(db, attempt_key)
        return await finish_signin(user, request, body.device_token, "google")

    return router
