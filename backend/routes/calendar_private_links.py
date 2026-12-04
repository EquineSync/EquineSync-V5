"""Private calendar imports and removal of retained connections in the active barn."""
from typing import Any

from fastapi import Body, Depends, HTTPException, Request

from core.permissions import require_capability

PATH = "/calendar-import/connections"


async def fetched(db, user, connection_id, expected_revision=None):
    from core import calendar_link_connections as connections, calendar_link_fetch, calendar_private_links as links
    lease = await connections.start_fetch(db, user, connection_id, expected_revision=expected_revision)
    try:
        text = await calendar_link_fetch.fetch_calendar(lease.url)
        digest = links.feed_digest(text)
    except calendar_link_fetch.CalendarFetchError as error:
        await connections.finish_fetch(db, user, lease, success=False)
        status, message = {
            "timeout": (504, "The calendar provider took too long. Try again later."),
            "too_large": (422, "This calendar exceeds the import size limit."),
            "invalid_link": (422, "This private calendar link could not be opened securely."),
            "invalid_feed": (422, "The provider did not return a usable calendar."),
        }.get(error.code, (502, "The calendar provider is unavailable. Try again later or replace the link."))
        raise HTTPException(status, {"code": "calendar_link_fetch_failed", "message": message}) from None
    except HTTPException:
        await connections.finish_fetch(db, user, lease, success=False)
        raise
    await connections.finish_fetch(db, user, lease, success=True)
    return lease, text, digest


def attach(router, db, get_current_user, commit_rows):
    from core import calendar_private_links as links

    gate = [Depends(links.require_enabled)]

    @router.get("/calendar-import/availability")
    async def availability(user=Depends(get_current_user)):
        from core import barn_scope, calendar_import, training_features
        role = barn_scope.role_of(user)
        can_select = role in calendar_import.IMPORTING_MANAGEMENT
        can_supply = can_select or role == "trainer"
        file_import = calendar_import.enabled() and can_supply
        private = links.enabled() and role in barn_scope.BARN_LEAD_ROLES
        offered = {"file_import": file_import, "private_links": private, "can_supply": file_import,
                   "can_select_trainer": file_import and can_select}
        if not private and role in barn_scope.BARN_LEAD_ROLES and training_features.calendar_link_retention_enabled():
            from core import calendar_link_connections as connections
            if await connections.removable_connections(db, user):
                offered["disconnect_only"] = True
        if not (file_import or private or offered.get("disconnect_only")):
            raise HTTPException(404, "Not found")
        return offered

    @router.get("/calendar-import/removable-connections", dependencies=[Depends(links.require_retention)])
    async def removable_connections(user=Depends(get_current_user)):
        from core import calendar_link_connections as connections
        if links.enabled():
            raise HTTPException(404, "Not found")
        return {"connections": await connections.removable_connections(db, user)}

    @router.get(PATH, dependencies=gate)
    async def list_connections(user=Depends(get_current_user)):
        from core import barn_scope, calendar_import, calendar_link_connections as connections
        rows = await connections.list_connections(db, user)
        return {"connections": rows, "can_supply": barn_scope.role_of(user) in calendar_import.IMPORTING_MANAGEMENT | {"trainer"}}

    @router.post(PATH, dependencies=gate)
    async def create_connection(body: dict[str, Any] = Body(...), user=Depends(get_current_user)):
        from core import calendar_link_connections as connections
        return await connections.create_connection(db, user, body.get("trainer_user_id"), body.get("url"))

    @router.put(PATH + "/{connection_id}", dependencies=gate)
    async def replace_connection(connection_id: str, body: dict[str, Any] = Body(...), user=Depends(get_current_user)):
        from core import calendar_link_connections as connections
        return await connections.replace_connection(db, user, connection_id, body.get("url"))

    @router.delete(PATH + "/{connection_id}", dependencies=[Depends(links.require_retention)])
    async def disconnect(connection_id: str, user=Depends(get_current_user)):
        from core import calendar_link_connections as connections
        if links.enabled():
            await connections.disconnect(db, user, connection_id)
        else:
            await connections.disconnect_retained(db, user, connection_id)
        return {"disconnected": True}

    @router.post(PATH + "/{connection_id}/preview", dependencies=gate)
    async def preview(connection_id: str, user=Depends(get_current_user)):
        from core import calendar_import, calendar_link_connections as connections
        lease, text, digest = await fetched(db, user, connection_id)
        result = await calendar_import.preview(db, user, text, trainer_user_id=lease.trainer_user_id, connection_id=connection_id)
        receipt = links.issue_receipt(actor=user["id"], barn=lease.barn_id, trainer=lease.trainer_user_id,
                                      connection=connection_id, revision=lease.revision,
                                      digest=digest + ":" + calendar_import.review_context(result["barn_timezone"], result["rows"]))
        await connections.mark_used(db, user, lease)
        return {**result, "receipt": receipt}

    async def current_supplier(connection_id: str, user=Depends(get_current_user)):
        from core import calendar_link_connections as connections
        # Prune a revoked relationship even when its former supplier can no longer write training records.
        await connections.check_revision(db, user, connection_id, None)
        return user

    @router.post(
        PATH + "/{connection_id}/commit",
        dependencies=[*gate, Depends(require_capability("training:write", current_supplier))],
    )
    async def commit(connection_id: str, request: Request, body: dict[str, Any] = Body(...), user=Depends(get_current_user)):
        from core import calendar_import, calendar_link_connections as connections
        from core.tenancy import resolve_barn_id
        receipt = links.read_receipt(body.get("receipt"), actor=user["id"], barn=resolve_barn_id(user), connection=connection_id)
        lease, text, digest = await fetched(db, user, connection_id, expected_revision=receipt["revision"])
        plan = await calendar_import.commit_plan(db, user, text, trainer_user_id=lease.trainer_user_id,
                                                 choices=body.get("rows"), connection_id=connection_id)
        links.check_snapshot(receipt, trainer=lease.trainer_user_id, revision=lease.revision,
                             digest=digest + ":" + plan["review_context"])

        async def guard(session):
            await connections.guard_write(db, user, connection_id, lease.revision, session=session)
        try:
            result = await commit_rows(plan, request, user, guard)
        except connections.ConnectionAccessChanged:
            # If an authority check found a revoked connection in an aborted row transaction, durably clean it up.
            await connections.check_revision(db, user, connection_id, lease.revision)
            raise
        try:
            await connections.mark_used(db, user, lease)
        except connections.ConnectionAccessChanged:
            # The confirmed rows and their audit are durable. A later disconnect or replacement wins
            # for the credential; it cannot turn a completed import into a failed response.
            pass
        return result
