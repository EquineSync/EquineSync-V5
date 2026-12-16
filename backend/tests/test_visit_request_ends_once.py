"""A visit request that ends without an answer ends once (core/provider_visit_requests.py): two looks that overlap tell
the provider once and record one close, and a deletion that stops at one request has finished the one before it."""
import pytest

import test_account_deletion_requests as deletion
import test_provider_visit_requests as vq
from test_care_editor_recovery import run_db

from core import account_lifecycle as al
from core import provider_visit_requests as vr


def test_two_looks_that_overlap_tell_the_provider_once(client, isolated_app_database, monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "visit_requests,provider_visits,guardian_visit_requests")
    db = vq.seed(isolated_app_database)
    kid, guard = vq._minor_and_guardian(db)
    try:
        db.guardian_links.update_one({"id": "gl_vq2"}, {"$set": {"authority_scopes": ["RELATIONSHIP_ADMINISTRATION"]}})
        db.horses.update_one({"id": "vq-h1"}, {"$set": {"owner_id": kid}})
        rid = vq.ask(client, guard).json()["id"]
        db.guardian_links.update_one({"id": "gl_vq2"}, {"$set": {"status": "suspended"}})
        real, overlapped = vr._asker_stands, []

        async def stands(database, row):
            if not overlapped:   # this look has read the request as open; another one closes it before this one can
                overlapped.append(row["status"])
                assert (await vr._close_if_lapsed(database, dict(row)))["status"] == "closed"
            return await real(database, row)
        monkeypatch.setattr(vr, "_asker_stands", stands)

        listed = client.get("/api/service-provider/visit-requests", headers=vq.h(vq.VET))
        assert [(r["id"], r["status"]) for r in listed.json()["items"]] == [(rid, "withdrawn")]
        assert overlapped == ["open"]
        told = {"user_id": vq.VET, "event_type": "provider_visit_request.withdrawn", "event_id": rid}
        assert db.notifications.count_documents(told) == 1
        assert db.audit_log.count_documents({"action": "provider_visit_request.closed", "resource_id": rid}) == 1
    finally:
        for uid in (kid, guard):
            vq.ROLES.pop(uid, None)


class _StopsAtTheSecondRequest:
    """The real database, except that no write reaches the second visit request."""

    def __init__(self, real):
        self.real, self.seen = real, []

    def __getitem__(self, name):
        rows, outer = self.real[name], self
        if name != deletion.VISIT:
            return rows

        class _Rows:
            def __getattr__(_, attr):
                return getattr(rows, attr)

            async def update_one(_, query, *args, **kwargs):
                if query["id"] not in outer.seen:
                    outer.seen.append(query["id"])
                if query["id"] != outer.seen[0]:
                    raise RuntimeError("synthetic database failure")
                return await rows.update_one(query, *args, **kwargs)
        return _Rows()

    def __getattr__(self, name):
        return self[name]


def test_the_first_requests_visit_is_cancelled_before_the_second_request_is_touched():
    async def check(db):
        await db.users.insert_one(dict(deletion.LEE))
        await db[deletion.VISIT].insert_many([deletion._visit("r-a", "u-1"), deletion._visit("r-b", "u-1")])
        await db.provider_visits.insert_many([deletion._planned("r-a", "v-a"), deletion._planned("r-b", "v-b")])
        stopping = _StopsAtTheSecondRequest(db)
        with pytest.raises(RuntimeError):
            await al.anonymize_and_deactivate_user(stopping, deletion.LEE, performed_by=deletion.LEE)
        assert len(stopping.seen) == 2
        first, second = stopping.seen
        requests = {r["id"]: (r["status"], vr.CANCEL_DUE in r) async for r in db[deletion.VISIT].find({})}
        visits = {v["operation_id"]: v["status"] async for v in db.provider_visits.find({})}
        assert visits == {f"visit-request-{first}": "cancelled", f"visit-request-{second}": "planned"}
        assert requests == {first: ("withdrawn", False), second: ("open", False)}
        assert (await db.users.find_one({"id": "u-1"}))["account_status"] == "active"
    run_db(check)
