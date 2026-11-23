"""FF-42-R001 H0 (APG-01 P01-H, design note #1673): the platform authority table
`core/platform_authority.py` must say exactly what the APG-01 matrix says.

The table is a record. Nothing decides a request from it yet; H1 to H3 wire it
route by route. These tests read the matrix CSV, its companion document, the
portal's section map and the app's route list. They start nothing.

Each test imports the table itself, so a missing or broken table fails every
test here by name instead of stopping collection."""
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


def test_a_section_read_runs_for_exactly_the_section_the_portal_shows(rows):
    from routes.admin_portal._helpers import SECTION_CAPABILITIES

    table = _table().AUTHORITY
    for r in rows:
        if not _gated(r):
            continue
        a = table[_key(r)]
        if r["surface"].startswith("portal.") and r["d02_authority_class"] == "section_read":
            assert a.section is not None, _key(r)  # every portal section read names its section
        if a.section is not None:
            assert a.section in SECTION_CAPABILITIES, (_key(r), a.section)
            assert a.execute == frozenset(SECTION_CAPABILITIES[a.section]), (_key(r), a.section)
            assert r["method"] == "GET", _key(r)


def test_every_entry_is_a_route_the_app_serves_and_a_retired_row_is_served_by_nothing(rows):
    from server import app

    served = {f"{m} {route.path}" for route in app.routes for m in (getattr(route, "methods", None) or ())}
    table = _table().AUTHORITY
    assert not sorted(set(table) - served)
    retired = [r for r in rows if _change(r).startswith("none (route retired")]
    assert [_key(r) for r in retired] == ["POST /api/admin/users/{user_id}/grant-facility-access"]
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
