"""The provider credential reviewer routes (#546) are named in the audit
inventory, and the decision keeps its own step-up before any effect.

Records only: reads the policy module and the route source; starts nothing.
"""
from pathlib import Path

from core import audit_policy as ap

ROUTES = Path(__file__).resolve().parents[1] / "routes" / "provider_credentials.py"
CREDENTIAL_ROUTES = [
    ("GET", "/api/admin/provider-credentials"),
    ("GET", "/api/admin/provider-credentials/{credential_id}"),
    ("POST", "/api/admin/provider-credentials/{credential_id}/decision"),
    ("POST", "/api/admin/provider-credentials/{credential_id}/reopen"),
]


def test_reviewer_routes_are_a_named_gap_not_unclassified():
    for method, path in CREDENTIAL_ROUTES:
        assert ap.classify(method, path) == "outside_p01e", (method, path)


def test_reopen_handler_steps_up_before_any_database_access():
    source = ROUTES.read_text(encoding="utf-8")
    start = source.index("async def reopen(")
    ends = [i for i in (source.find("@router", start), source.find("return router", start)) if i != -1]
    body = source[start:min(ends)]
    step_up = body.index("        privileged_session.enforce_step_up(user)\n")  # a code line, not a comment
    first_db = min(i for i in (body.find("db["), body.find("db.")) if i != -1)
    assert step_up < first_db


def test_decision_handler_steps_up_before_any_database_access():
    source = ROUTES.read_text(encoding="utf-8")
    start = source.index("async def decide(")
    ends = [i for i in (source.find("@router", start), source.find("return router", start)) if i != -1]
    body = source[start:min(ends)]
    step_up = body.index("        privileged_session.enforce_step_up(user)\n")  # a code line, not a comment
    first_db = min(i for i in (body.find("db["), body.find("db.")) if i != -1)
    assert step_up < first_db
