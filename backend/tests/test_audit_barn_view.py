"""A barn reader of the audit log never learns from it that a horse has a minor owner (the lead, 12 Nov 2026).

When a guardian ends a dormant provider's access for a minor owner, the audit rows record the guardian's reason code
and, on the dormancy row, the minor each horse was ended for. GET /api/audit-logs shows a barn admin or manager those
rows with the reason as "Removed" and without on_behalf_of; a platform reader (support included) sees the full record;
the stored rows are unchanged (audit is never rewritten). A source scan keeps any new guardian-named reason code or
minor-id metadata key from reaching barn readers unnoticed.

Real application, normal JWT, test DB; the provider dormancy world, ended through its real route."""
from __future__ import annotations

import ast
import re
from pathlib import Path

from core import audit_barn_view as view
from core.auth import create_token
from core.provider_dormancy import GUARDIAN_REVOKE_REASON, OWNER_REVOKE_REASON
from test_provider_dormancy import BARN, GUARD, MINE, VET, enabled, guardianship, run, seed  # noqa: F401
from test_provider_dormancy import h as dormancy_h

BACKEND = Path(__file__).resolve().parents[1]
READERS = {   # id: (barn role, platform role)
    "au-manager": ("barn_manager", None),
    "au-admin": ("admin", None),
    "au-platform": ("admin", "platform_admin"),
    "au-support": ("admin", "support_admin"),
}


def h(uid):
    if uid in READERS:
        return {"Authorization": "Bearer " + create_token(uid, READERS[uid][0], BARN), "X-Active-Barn": BARN}
    return dormancy_h(uid)


def _world(db, client):
    seed(db)
    guardianship(db)
    for uid, (role, platform) in READERS.items():
        db.users.insert_one({"id": uid, "barn_id": BARN, "role": role, "full_name": uid.title(),
                             "email": f"{uid}@example.invalid", "email_verified": True, "account_status": "active",
                             "role_status": "active", **({"platform_role": platform} if platform else {})})
        db.account_memberships.insert_one({"id": f"m-{uid}", "user_id": uid, "account_id": BARN, "barn_id": BARN,
                                           "account_type": "facility", "role": role, "role_status": "active",
                                           "membership_status": "active"})
    assert run(client)["owners_told"] >= 1
    ended = client.post(f"{MINE}/{VET}/revoke", headers=h(GUARD))   # the minor's guardian ends the vet
    assert ended.status_code == 200, ended.text


def _rows(client, uid, action):
    got = client.get("/api/audit-logs", headers=h(uid), params={"action": action})
    assert got.status_code == 200, (uid, got.text)
    return got.json()["items"]


def test_barn_readers_read_removed_and_no_minor_and_platform_readers_the_full_record(client, isolated_app_database,
                                                                                       enabled):
    db = isolated_app_database
    _world(db, client)
    for uid in ("au-manager", "au-admin"):
        revoked = _rows(client, uid, "ledger_grant.revoked")
        assert revoked and {r["metadata"]["reason"] for r in revoked} == {view.REMOVED}, uid
        [dormancy] = _rows(client, uid, "provider_dormancy.owner_revoked")
        assert "on_behalf_of" not in dormancy["metadata"], uid
        assert dormancy["metadata"]["horse_ids"] == ["do-h3"], uid   # what was ended stays
    for uid in ("au-platform", "au-support"):
        revoked = _rows(client, uid, "ledger_grant.revoked")
        assert {r["metadata"]["reason"] for r in revoked} == {GUARDIAN_REVOKE_REASON}, uid
        [dormancy] = _rows(client, uid, "provider_dormancy.owner_revoked")
        assert dormancy["metadata"]["on_behalf_of"] == {"do-h3": "do-kid"}, uid
    # never rewritten
    stored = db.audit_log.find_one({"action": "provider_dormancy.owner_revoked"})
    assert stored["metadata"]["on_behalf_of"] == {"do-h3": "do-kid"}
    assert db.audit_log.find_one({"action": "ledger_grant.revoked"})["metadata"]["reason"] == GUARDIAN_REVOKE_REASON


def test_the_adult_owners_reason_is_masked_alongside_so_removed_marks_no_minor():
    assert {GUARDIAN_REVOKE_REASON, OWNER_REVOKE_REASON} <= view.MASKED_REASONS
    barn = {"id": "x", "role": "barn_manager"}
    row = {"metadata": {"reason": OWNER_REVOKE_REASON, "on_behalf_of": {}, "nested": [{"reason": GUARDIAN_REVOKE_REASON}]}}
    assert view.shown(row, barn)["metadata"] == {"reason": view.REMOVED, "nested": [{"reason": view.REMOVED}]}
    assert row["metadata"]["reason"] == OWNER_REVOKE_REASON   # a copy


# ---- the source scan ------------------------------------------------------------------------------------------------

REASON_KEYS = {"reason", "reason_code", "revoked_reason", "revoke_reason"}
MINOR_KEYS = {"on_behalf_of", "for_minor", "minor_user_id", "minor_id", "student_user_id", "student_id",
              "for_user_id", "ward_user_id"}
CODE = re.compile(r"^[a-z0-9_]*guardian[a-z0-9_]*$")


def _sources():
    for folder in ("core", "routes", "scripts"):
        for path in sorted((BACKEND / folder).rglob("*.py")):
            yield path.relative_to(BACKEND).as_posix(), ast.parse(path.read_text(encoding="utf-8"))


def _guardian_codes(tree):
    """Identifier-shaped guardian-named strings used as a reason: a reason key's value, a reason= argument, or a
    constant whose name says REASON."""
    for node in ast.walk(tree):
        values = []
        if isinstance(node, ast.Dict):
            values += [v for k, v in zip(node.keys, node.values) if isinstance(k, ast.Constant) and k.value in REASON_KEYS]
        if isinstance(node, ast.Call):
            values += [kw.value for kw in node.keywords if kw.arg in REASON_KEYS]
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and "REASON" in t.id for t in node.targets):
            values.append(node.value)
        for value in values:
            if isinstance(value, ast.Constant) and isinstance(value.value, str) and CODE.match(value.value):
                yield node.lineno, value.value


def _audit_minor_keys(tree):
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "record"
                and isinstance(node.func.value, ast.Name) and node.func.value.id == "audit"):
            for kw in node.keywords:
                if kw.arg == "metadata" and isinstance(kw.value, ast.Dict):
                    for key in kw.value.keys:
                        if isinstance(key, ast.Constant) and key.value in MINOR_KEYS:
                            yield node.lineno, key.value


def test_every_guardian_named_reason_code_is_masked_or_reviewed_for_barn_readers():
    known = view.MASKED_REASONS | set(view.REVIEWED_REASONS)
    unknown = sorted({f"{name}:{line} {code}" for name, tree in _sources() for line, code in _guardian_codes(tree)
                      if code not in known})
    assert not unknown, ("A guardian-named reason code can reach barn readers of the audit log. Mask it in "
                         f"core/audit_barn_view.MASKED_REASONS or review it in REVIEWED_REASONS: {unknown}")
    # nothing reviewed or masked that no longer exists, so the lists stay true
    seen = {code for _name, tree in _sources() for _line, code in _guardian_codes(tree)}
    assert set(view.REVIEWED_REASONS) <= seen and GUARDIAN_REVOKE_REASON in seen


def test_every_minor_id_key_in_audit_metadata_is_dropped_for_barn_readers():
    found = sorted({f"{name}:{line} {key}" for name, tree in _sources() for line, key in _audit_minor_keys(tree)
                    if key not in view.MINOR_ID_KEYS})
    assert not found, ("An audit row's metadata names a minor for barn readers. Drop the key in "
                       f"core/audit_barn_view.MINOR_ID_KEYS: {found}")
