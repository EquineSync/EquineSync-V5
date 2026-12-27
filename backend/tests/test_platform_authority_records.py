"""FF-42-R001 H0 (APG-01 P01-H, design note #1673): the platform authority table
`core/platform_authority.py` must say exactly what the APG-01 matrix says.

The table is a record. Nothing decides a request from it yet; H1 to H3 wire it
route by route. These tests read the matrix CSV, its companion document, the
portal's section map and the app's route list. They start nothing.

The tests that read the table import it themselves, so a missing or broken table
fails them by name instead of stopping collection."""
from __future__ import annotations

import csv
import importlib
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DOCS = ROOT / "docs" / "admin_portal"
MATRIX = DOCS / "APG-01_PERMISSION_MATRIX_D02_D05.csv"
COMPANION = DOCS / "APG-01_PERMISSION_MATRIX_D02_D05.md"

CODES = {"SA": "super_admin", "PA": "platform_admin", "SUP": "support_admin",
         "BA": "billing_admin", "AUD": "read_only_auditor"}
CODE = {role: code for code, role in CODES.items()}
ROLE = re.compile(r"\b(SA|PA|SUP|BA|AUD)\b")
ROUTE = re.compile(r"`((?:GET|POST|PUT|PATCH|DELETE) /api/[^`]+)`")


def _table():
    return importlib.import_module("core.platform_authority")


def _roles(text: str) -> frozenset:
    return frozenset(CODES[c] for c in ROLE.findall(text))


@pytest.fixture(scope="module")
def rows():
    with MATRIX.open(encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def _key(r) -> str:
    return f"{r['method']} {r['path']}"


def _is_p01h(r) -> bool:
    return r["owning_packet"].startswith("P01-H")


def _change(r) -> str:
    return r["p01h_change_from_current"]


def _gated(r) -> bool:
    """A route P01-H gates: its packet's, not a product route, not retired."""
    return _is_p01h(r) and not _change(r).startswith("none (")


def _is_change(r) -> bool:
    """A role or gate change P01-H still has to make."""
    return _is_p01h(r) and not _change(r).startswith(("unchanged", "none (", "as the list"))


def _expected(r) -> dict:
    """What the matrix says, read straight from its columns:
    - who may run the route now: the target's leading roles (the dry-run roles
      where the route has an apply), less any role the D-04 limit holds at zero;
    - who may apply, where there is a dry run;
    - who is only eligible for a later D-04 delegation (grants nothing);
    - who passes but sees a narrower scope;
    - whether the route runs outside production only."""
    target, limit = r["d02_target_allowed"], r["d04_execution_limit"]
    apply = None
    if "apply:" in target:
        dry, _, applied = target.partition("apply:")
        run, apply = _roles(dry), _roles(applied.split("(")[0])
    else:
        run = _roles(target.split("(")[0])
    zero = _roles(" ".join(re.findall(r"\b(?:SA|PA|SUP|BA|AUD)(?= zero)", limit)))
    if "every other role zero" in limit:
        zero |= run - {"super_admin"}
    eligible = (run - (run - zero)) | frozenset().union(
        *(_roles(m) for m in re.findall(r"((?:\b(?:SA|PA|SUP|BA|AUD)\b\s+)+)eligible", target)))
    scoped = _roles(" ".join(re.findall(r"\b(?:SA|PA|SUP|BA|AUD)(?= scoped)", target)
                             + re.findall(r"\((SA|PA|SUP|BA|AUD):", target)))
    return {"execute": run - zero, "apply": apply, "eligible": eligible, "scoped": scoped,
            "non_production_only": "non-production only" in target}


def test_every_route_p01h_gates_has_exactly_one_entry_and_nothing_else_does(rows):
    gated = [_key(r) for r in rows if _gated(r)]
    assert len(gated) == len(set(gated))
    table = _table().AUTHORITY
    assert set(table) == set(gated), {"missing": sorted(set(gated) - set(table)),
                                      "extra": sorted(set(table) - set(gated))}


def test_each_entry_runs_exactly_the_roles_the_matrix_lets_run_now(rows):
    table = _table().AUTHORITY
    wrong = {}
    for r in rows:
        if not _gated(r):
            continue
        a, want = table[_key(r)], _expected(r)
        got = {"execute": a.execute, "apply": a.apply, "eligible": a.eligible, "scoped": a.scoped,
               "non_production_only": a.non_production_only}
        if got != want:
            wrong[_key(r)] = {"table": got, "matrix": want}
    assert not wrong, wrong


def test_the_founder_passes_every_gate_and_eligibility_grants_nothing():
    pa = _table()
    for key, a in pa.AUTHORITY.items():
        assert "super_admin" in a.execute, key
        assert a.apply is None or "super_admin" in a.apply, key
        assert not (a.eligible & a.execute), key  # an eligible role does not run the route now
        assert a.scoped <= a.execute, key
        assert a.execute <= pa.PLATFORM_ROLES, key


def test_money_actions_run_as_the_founder_only_with_billing_admin_eligible_later():
    a = _table().AUTHORITY
    for path in ("/api/admin/billing/subscriptions/{subscription_id}/refund",
                 "/api/admin/billing/subscriptions/{subscription_id}/void",
                 "/api/admin/billing/subscriptions/{subscription_id}/credit",
                 "/api/admin/billing/provider-invoices/{invoice_id}/void",
                 "/api/admin/billing/provider-invoices/{invoice_id}/refund",
                 "/api/admin/billing/operations/{operation_id}/reconcile"):
        e = a[f"POST {path}"]
        assert e.execute == {"super_admin"} and e.eligible == {"billing_admin"}, path


# The section a read follows: the one its matrix `surface` names, except the routes listed here.
SURFACE_SECTION = {
    "portal.dashboard": "dashboard", "portal.users": "users", "portal.facilities": "facilities",
    "portal.horses": "horses", "portal.subscriptions": "subscriptions", "portal.billing": "billing",
    "portal.audit": "audit_logs", "portal.support": "support", "portal.alerts": "alerts",
    "portal.reports": "reports", "portal.integrations": "integrations", "portal.settings": "settings",
    "portal.assist": "assist", "legacy.billing": "billing", "billing.actions": "billing",
}
SECTION_EXCEPTIONS = {
    "GET /api/admin/portal/platform-roles": "platform_roles",
    "GET /api/admin/portal/approvals": "approvals",
    "GET /api/admin/portal/assist/features": "features",  # assist.FEATURES_ROLES
    "GET /api/admin/portal/assist/naming": "features",  # assist.FEATURES_ROLES
    "GET /api/admin/portal/reports/export.csv": None,  # its own export allowlist, reports.REPORTS_CSV_ROLES
    "GET /api/admin/barns": None,  # the barn list: no section of its own
    "GET /api/admin/billing/operations/{operation_id}": "billing",  # its row: "billing section read"
}
READS = ("section_read", "configuration_read", "financial_receipt_read", "export_read")


def _section(r):
    if r["method"] != "GET" or r["d02_authority_class"] not in READS:
        return None
    return SECTION_EXCEPTIONS.get(_key(r), SURFACE_SECTION.get(r["surface"]))


def test_a_read_follows_the_section_its_surface_names_and_runs_for_exactly_that_section(rows):
    from routes.admin_portal._helpers import SECTION_CAPABILITIES

    table = _table().AUTHORITY
    for r in rows:
        if not _gated(r):
            continue
        a, want = table[_key(r)], _section(r)
        assert a.section == want, (_key(r), a.section, want)
        if want is not None:
            assert want in SECTION_CAPABILITIES, (_key(r), want)
            assert a.execute == frozenset(SECTION_CAPABILITIES[want]), (_key(r), want)


def test_a_route_with_a_dry_run_names_what_its_dry_run_loses(rows):
    every = frozenset(CODES.values())
    dry_runs = [r for r in rows if _gated(r) and "apply:" in r["current_allowed"]]
    assert [_key(r) for r in dry_runs] == ["POST /api/admin/retention/run"]
    for r in dry_runs:
        today = r["current_allowed"].split("apply:")[0]
        lost = (every if "any platform" in today else _roles(today)) - _expected(r)["execute"]
        said = _change(r).partition("dry run")[2]
        if lost:
            assert "remove" in said and all(re.search(rf"\b{CODE[role]}\b", said) for role in lost), \
                (_key(r), sorted(lost), _change(r))
        else:
            assert "unchanged" in said, (_key(r), _change(r))


def _kept_out(r) -> bool:
    """The row says the route is refused in production."""
    return bool(re.search(r"\b(?:403|404|blocked|prohibited) in prod", " ".join(
        (r["current_allowed"], r["apg00_proposed_target"], r["reconciliation"]))))


def _kept_out_unsaid(rows) -> list:
    """The gated rows refused in production whose target does not say so, where the table reads it."""
    return [_key(r) for r in rows if _gated(r) and _kept_out(r) and not _expected(r)["non_production_only"]]


def test_a_route_the_matrix_keeps_out_of_production_says_so_in_its_target(rows):
    """The table reads "non-production only" from the target, so a route the matrix refuses in production must say
    so there. No gated route is kept out today: the seed and the tenant reset were, and both are retired. So the check
    is also run on rows made up from them, as a route kept out of production would be recorded."""
    assert [_key(r) for r in rows if _gated(r) and _kept_out(r)] == []
    assert [key for key, a in _table().AUTHORITY.items() if a.non_production_only] == []
    by = {_key(r): r for r in rows}
    live = {**by["POST /api/admin/tenant-reset"], "p01h_change_from_current": "unchanged roles (enforce server-side)",
            "apg00_proposed_target": "SA", "reconciliation": "super-admin only"}
    for words in ("SA (403 in production)", "SA; 404 in prod", "SA; blocked in production",
                  "SA; prohibited in production"):
        for column in ("current_allowed", "apg00_proposed_target", "reconciliation"):
            said = {**live, "current_allowed": "SA", column: words}
            assert _gated(said) and _kept_out(said), (column, words)
            assert _kept_out_unsaid([said]) == [], (column, words)  # its target says "non-production only"
            assert _kept_out_unsaid([{**said, "d02_target_allowed": "SA"}]) == [_key(live)], (column, words)
    assert not _kept_out({**live, "current_allowed": "SA"})


def test_every_entry_is_a_route_the_app_serves_and_a_retired_row_is_served_by_nothing(rows):
    from server import app

    served = {f"{m} {route.path}" for route in app.routes for m in (getattr(route, "methods", None) or ())}
    table = _table().AUTHORITY
    assert not sorted(set(table) - served)
    retired = [r for r in rows if _change(r).startswith("none (route retired")]
    assert [_key(r) for r in retired] == ["POST /api/admin/users/{user_id}/grant-facility-access",
                                          "POST /api/admin/tenant-reset", "POST /api/seed"]
    for r in retired:
        assert _key(r) not in served, _key(r)
        assert not ROLE.findall(r["current_allowed"]), r["current_allowed"]


def test_legal_hold_placement_is_recorded_as_built(rows):
    from routes import retention

    by = {_key(r): r for r in rows}
    r = by["POST /api/admin/retention/legal-holds"]
    assert _roles(r["current_allowed"]) == frozenset(retention._HOLD_PLACE_ROLES) == {"super_admin"}
    assert _change(r).startswith("unchanged"), _change(r)
    assert _table().AUTHORITY["POST /api/admin/retention/legal-holds"].execute == {"super_admin"}


def _companion_changes() -> tuple[list, int]:
    """The routes the companion document's change table lists, and the total it states."""
    text = COMPANION.read_text(encoding="utf-8")
    start = text.index("## What P01-H must change")
    section = text[start:text.index("\n## ", start + 1)]
    listed, total = [], None
    for line in section.splitlines():
        if not line.startswith("| "):
            continue
        if line.startswith("| **Total**"):
            total = int(re.search(r"\*\*(\d+)\*\*\s*\|\s*$", line).group(1))
            continue
        listed += ROUTE.findall(line.rsplit("|", 2)[-2])
    return listed, total


def test_the_companion_document_lists_every_change_the_matrix_records_once(rows):
    changes = [_key(r) for r in rows if _is_change(r)]
    listed, total = _companion_changes()
    assert len(listed) == len(set(listed)), sorted({k for k in listed if listed.count(k) > 1})
    assert set(listed) == set(changes), {"not listed": sorted(set(changes) - set(listed)),
                                         "not a change": sorted(set(listed) - set(changes))}
    assert total == len(changes)
    heading = re.search(r"## What P01-H must change: (\d+) role / gate changes", COMPANION.read_text(encoding="utf-8"))
    assert heading and int(heading.group(1)) == len(changes)


def test_the_companion_document_states_the_matrix_row_count(rows):
    text = COMPANION.read_text(encoding="utf-8")
    stated = re.search(r"`APG-01_PERMISSION_MATRIX_D02_D05\.csv` \(\*\*(\d+) rows\*\*", text)
    assert stated and int(stated.group(1)) == len(rows)
