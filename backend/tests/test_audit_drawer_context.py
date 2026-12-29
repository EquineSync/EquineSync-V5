"""FF-43-R004 PR 4: the admin portal's audit row detail serves a row's typed context, for its drawer
(IDENTITY_FEATURES=audit_context, the lead's PR 1 answers on #1672, 7862021769, point 4).

With the switch on, ``GET /api/admin/portal/audit-logs/{ref}`` adds the row's ``context`` and ``context_invalid``,
shaped by the portal's own boundary:
- the operator, the authority and the correlation id as stored;
- the reason's text with any Stripe-shaped id redacted, as the portal's other free text is;
- ``before`` and ``after`` keep ``resource_type``, ``fields`` and ``version``, and their ``id`` becomes the same
  resource reference the row's own ``resource_id`` does: shown for a user or a barn, a subscription's ``as_`` ref,
  dropped for any other type.

With the switch off the detail is exactly as before. The list never serves either field. Who may open a row is
unchanged: billing_admin's four prefixes, and a safeguarding case's party.
"""
from __future__ import annotations

import pytest

from core import audit
from core.logging_config import audit_correlation_var
from privileged_session_support import establish_privileged_session
from routes.admin_portal import audit_logs as portal
from routes.admin_portal._helpers import _admin_ref

BARN = "barn-drawer"
TODAY_KEYS = {"admin_ref", "ts", "action", "actor_email", "actor_user_id", "resource_type", "outcome",
              "status_code", "metadata", "resource"}
SUPPORT = {"id": "drawer-support", "role": "admin", "platform_role": "support_admin", "barn_id": BARN,
           "email": "drawer-support@example.invalid"}
TYPED = {"authority": {"kind": "platform_role", "ref": "support_admin"},
         "reason": {"text": "Typed 2019 for 1979; refund on sub_1AbCdEfGhIjKlMnO first"},
         "before": {"resource_type": "user", "id": "kid-1", "fields": ["birthdate", "minor_status"], "version": 3},
         "after": {"resource_type": "user", "id": "kid-1", "fields": ["birthdate", "minor_status"], "version": 4}}
READERS = {"drawer-super": "super_admin", "drawer-platform": "platform_admin", "drawer-support": "support_admin",
           "drawer-auditor": "read_only_auditor", "drawer-billing": "billing_admin"}


@pytest.fixture
def world(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Synthetic Barn", "status": "active"})
    for uid, platform in READERS.items():
        db.users.insert_one({"id": uid, "barn_id": BARN, "role": "admin", "platform_role": platform,
                             "full_name": uid, "email": f"{uid}@example.invalid", "email_verified": True,
                             "account_status": "active", "role_status": "active"})
    return db


def _write(db, *, action="account.birthdate_corrected", context=None, resource_type="user", resource_id="kid-1"):
    """Store one row as the app writes it with the switch on, during a request whose correlation id is corr-drawer."""
    token = audit_correlation_var.set("corr-drawer")
    try:
        entry = dict(audit.build_entry(action=action, user=SUPPORT, barn_id=BARN, resource_type=resource_type,
                                       resource_id=resource_id, metadata={"old_birthdate": "2019-08-15"},
                                       context=context))
    finally:
        audit_correlation_var.reset(token)
    db.audit_log.insert_one(entry)
    return _admin_ref("al", entry["_id"])


def _headers(db, uid="drawer-support"):
    return {"Authorization": "Bearer " + establish_privileged_session(db, uid, role="admin", barn_id=BARN)}


def _detail(client, db, ref, uid="drawer-support"):
    got = client.get(f"/api/admin/portal/audit-logs/{ref}", headers=_headers(db, uid))
    assert got.status_code == 200, got.text
    return got.json()["row"]


def _part(row, name):
    """One part of the served context, or None: a missing part fails the test's own comparison."""
    return (row.get("context") or {}).get(name)


def _switch(monkeypatch, on):
    monkeypatch.setenv("IDENTITY_FEATURES", "audit_context" if on else "")


@pytest.mark.parametrize("context", [None, TYPED, {"authority": {"kind": "?"}}], ids=["plain", "typed", "invalid"])
def test_with_the_switch_off_the_detail_is_as_before(client, world, monkeypatch, context):
    _switch(monkeypatch, True)
    ref = _write(world, context=context)
    stored = world.audit_log.find_one({"action": "account.birthdate_corrected"})
    assert "context" in stored   # the row holds a context, at least its correlation id
    _switch(monkeypatch, False)   # a rollback: the switch goes off again
    assert set(_detail(client, world, ref)) == TODAY_KEYS


def test_the_detail_serves_a_typed_context_shaped_for_the_portal(client, world, monkeypatch):
    _switch(monkeypatch, True)
    ref = _write(world, context=TYPED)
    row = _detail(client, world, ref)
    assert set(row) == TODAY_KEYS | {"context"}
    assert row.get("context") == {
        "operator": {"user_id": "drawer-support", "role": "admin", "platform_role": "support_admin"},
        "authority": {"kind": "platform_role", "ref": "support_admin"},
        "reason": {"text": "Typed 2019 for 1979; refund on [stripe_id_redacted] first"},
        "before": {"resource_type": "user", "fields": ["birthdate", "minor_status"], "version": 3,
                   "resource": {"kind": "user", "admin_ref": "kid-1"}},
        "after": {"resource_type": "user", "fields": ["birthdate", "minor_status"], "version": 4,
                  "resource": {"kind": "user", "admin_ref": "kid-1"}},
        "correlation_id": "corr-drawer",
    }


def test_a_row_with_only_a_correlation_id_serves_just_that(client, world, monkeypatch):
    _switch(monkeypatch, True)
    row = _detail(client, world, _write(world))
    assert (row.get("context"), "context_invalid" in row) == ({"correlation_id": "corr-drawer"}, False)


def test_an_invalid_context_is_served_as_not_recorded_with_its_reason(client, world, monkeypatch):
    _switch(monkeypatch, True)
    row = _detail(client, world, _write(world, context={"authority": {"kind": "system", "ref": "x"}}))
    assert set(row) == TODAY_KEYS | {"context", "context_invalid"}
    assert (row.get("context_invalid"), row.get("context")) == ("authority: unknown kind",
                                                                {"correlation_id": "corr-drawer"})


def test_a_row_with_no_context_at_all_serves_neither_field(client, world, monkeypatch):
    _switch(monkeypatch, True)
    entry = dict(audit.build_entry(action="account.birthdate_corrected", user=SUPPORT, barn_id=BARN,
                                   resource_type="user", resource_id="kid-1"))
    assert "context" not in entry   # written outside a request
    world.audit_log.insert_one(entry)
    assert set(_detail(client, world, _admin_ref("al", entry["_id"]))) == TODAY_KEYS


def test_a_reference_names_a_subscription_by_its_admin_ref_and_drops_any_other_id(client, world, monkeypatch):
    _switch(monkeypatch, True)
    world.subscriptions.insert_one({"id": "sub-row-7", "barn_id": BARN})
    sub = world.subscriptions.find_one({"id": "sub-row-7"})
    context = {"authority": {"kind": "platform_role", "ref": "support_admin"},
               "before": {"resource_type": "subscription", "id": "sub-row-7", "fields": ["status"]},
               "after": {"resource_type": "medication_log", "id": "log-9", "fields": ["voided"]}}
    row = _detail(client, world, _write(world, context=context))
    assert _part(row, "before") == {"resource_type": "subscription", "fields": ["status"],
                                    "resource": {"kind": "subscription", "admin_ref": _admin_ref("as", sub["_id"])}}
    assert _part(row, "after") == {"resource_type": "medication_log", "fields": ["voided"]}
    assert "log-9" not in str(row)


def test_on_behalf_of_stays_with_the_operator(client, world, monkeypatch):
    _switch(monkeypatch, True)
    context = {**TYPED, "on_behalf_of": {"kind": "user", "id": "kid-1"}}
    row = _detail(client, world, _write(world, context=context))
    assert _part(row, "operator") == {"user_id": "drawer-support", "role": "admin", "platform_role": "support_admin",
                                      "on_behalf_of": {"kind": "user", "id": "kid-1"}}


@pytest.mark.parametrize("uid", ["drawer-auditor", "drawer-support", "drawer-super", "drawer-platform"])
def test_every_unscoped_platform_reader_is_served_the_context(client, world, monkeypatch, uid):
    """Each platform role that may open any row (``_AUDIT_UNSCOPED_ROLES``); billing_admin is below."""
    _switch(monkeypatch, True)
    row = _detail(client, world, _write(world, context=TYPED), uid=uid)
    assert _part(row, "authority") == {"kind": "platform_role", "ref": "support_admin"}


def test_billing_admin_reads_the_context_only_on_a_row_in_its_scope(client, world, monkeypatch):
    _switch(monkeypatch, True)
    outside = _write(world, context=TYPED)
    inside = _write(world, action="admin.portal.read.subscriptions", context=TYPED)
    refused = client.get(f"/api/admin/portal/audit-logs/{outside}", headers=_headers(world, "drawer-billing"))
    assert (refused.status_code, "kid-1" in refused.text) == (404, False)
    row = _detail(client, world, inside, uid="drawer-billing")
    assert _part(row, "reason") == {"text": "Typed 2019 for 1979; refund on [stripe_id_redacted] first"}


@pytest.mark.parametrize("on", [False, True], ids=["off", "on"])
def test_the_list_serves_neither_field(client, world, monkeypatch, on):
    _switch(monkeypatch, True)
    _write(world, context=TYPED)
    _write(world, context={"authority": {"kind": "?"}})
    _switch(monkeypatch, on)
    got = client.get("/api/admin/portal/audit-logs", headers=_headers(world),
                     params={"action_prefix": "account.birthdate_corrected"})
    assert got.status_code == 200, got.text
    items = got.json()["items"]
    assert len(items) == 2
    assert [sorted({"context", "context_invalid"} & set(item)) for item in items] == [[], []]
    assert not set(portal._AUDIT_CONTEXT_FIELDS) & set(portal._AUDIT_SAFE_FIELDS)   # the list's projection
