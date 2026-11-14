"""Build-Next-15C-B - barn visibility policy tests.

This phase lets barn leaders choose whether owner-safe facility roles see a
count-only total horse summary. It must not expose alerts, request details,
staff notes, task payloads, audit diffs, Stripe IDs, or other private fields.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

from fastapi import HTTPException

from routes import pulse
from routes.pulse import build_today_pulse, normalize_barn_visibility_policy
from backend.tests.test_build_next_15a_today_pulse_contract import FakeDb, _membership


ROOT = Path(__file__).resolve().parents[2]


def _switched(barn_id: str, role: str, *, home):
    """The person as core.auth.get_current_user leaves them once X-Active-Barn named ``barn_id``
    (core.active_barn.apply_active_barn): that barn and that membership's role, the home barn and role kept aside."""
    return {"id": "u_multi", "barn_id": barn_id, "role": role, "home_barn_id": home[0], "home_role": home[1]}


def _owner_user(role: str = "horse_owner"):
    return {"id": f"u_{role}", "role": role, "barn_id": "barn_a"}


def _owner_membership(role: str = "horse_owner"):
    return _membership(user_id=f"u_{role}", role=role, relationship_type=role)


def test_owner_safe_facility_roles_default_to_siloed_zero_barn_wide_horse_count():
    db = FakeDb(
        account_memberships=[_owner_membership()],
        barns=[{"id": "barn_a", "status": "active"}],
        horses=[
            {"id": "h1", "barn_id": "barn_a"},
            {"id": "h2", "barn_id": "barn_a"},
        ],
    )

    body = asyncio.run(build_today_pulse(db, _owner_user()))

    assert body["cards"]["horse_care"]["visible"] is True
    assert body["cards"]["horse_care"]["visibility_policy"] == "siloed"
    assert body["cards"]["horse_care"]["horses"] == 0
    assert body["cards"]["horse_care"]["open_alerts"] == 0
    assert body["cards"]["horse_care"]["urgent_alerts"] == 0


def test_community_policy_exposes_only_owner_safe_total_horse_count():
    db = FakeDb(
        account_memberships=[_owner_membership("parent")],
        barns=[{"id": "barn_a", "status": "active"}],
        barn_visibility_policies=[
            {
                "barn_id": "barn_a",
                "mode": "community",
                "owner_safe_summary_counts": {"total_horses": True, "open_alerts": True},
            }
        ],
        horses=[
            {"id": "h1", "barn_id": "barn_a", "staff_note": "horse private note"},
            {"id": "h2", "barn_id": "barn_a"},
        ],
        horse_ledger_alerts=[
            {
                "barn_id": "barn_a",
                "status": "open",
                "severity": "urgent",
                "triggers": ["owner unsafe trigger"],
                "source_check_id": "chk_hidden",
            }
        ],
        service_requests=[
            {
                "barn_id": "barn_a",
                "source": "owner_care_ledger",
                "status": "new",
                "staff_note": "request private note",
            }
        ],
        account_usage_limits=[
            {"account_id": "barn_a", "stripe_subscription_id": "sub_hidden"}
        ],
    )

    body = asyncio.run(build_today_pulse(db, _owner_user("parent")))

    assert body["cards"]["horse_care"]["visibility_policy"] == "community"
    assert body["cards"]["horse_care"]["horses"] == 2
    assert body["cards"]["horse_care"]["open_alerts"] == 0
    assert body["cards"]["horse_care"]["urgent_alerts"] == 0
    assert body["cards"]["owner_requests"]["visible"] is False
    assert body["cards"]["plan_usage"]["visible"] is False
    serialized = json.dumps(body).lower()
    assert "owner unsafe trigger" not in serialized
    assert "chk_hidden" not in serialized
    assert "private note" not in serialized
    assert "sub_hidden" not in serialized


def test_custom_policy_can_keep_owner_safe_total_horse_count_off():
    db = FakeDb(
        account_memberships=[_owner_membership("rider")],
        barns=[{"id": "barn_a", "status": "active"}],
        barn_visibility_policies=[
            {
                "barn_id": "barn_a",
                "mode": "custom",
                "owner_safe_summary_counts": {"total_horses": False},
            }
        ],
        horses=[
            {"id": "h1", "barn_id": "barn_a"},
            {"id": "h2", "barn_id": "barn_a"},
        ],
    )

    body = asyncio.run(build_today_pulse(db, _owner_user("rider")))

    assert body["cards"]["horse_care"]["visibility_policy"] == "custom"
    assert body["cards"]["horse_care"]["horses"] == 0


def test_visibility_policy_normalization_fails_closed_and_drops_unknown_toggles():
    policy = normalize_barn_visibility_policy(
        {
            "mode": "surprise",
            "owner_safe_summary_counts": {
                "total_horses": True,
                "open_alerts": True,
                "staff_notes": True,
            },
        }
    )

    assert policy["mode"] == "siloed"
    assert policy["owner_safe_summary_counts"] == {"total_horses": False}


def test_visibility_policy_denies_global_manager_on_requested_owner_only_membership():
    db = FakeDb(
        account_memberships=[
            _membership(id="m_manager", account_id="barn_manager", barn_id="barn_manager", user_id="u_multi", role="barn_manager", is_primary=True),
            _membership(id="m_owner", account_id="barn_owner_only", barn_id="barn_owner_only", user_id="u_multi", role="horse_owner", relationship_type="owner", is_primary=False),
        ],
        barns=[
            {"id": "barn_manager", "status": "active"},
            {"id": "barn_owner_only", "status": "active"},
        ],
    )

    try:
        asyncio.run(
            pulse._resolve_visibility_policy_barn(
                db,
                _switched("barn_owner_only", "horse_owner", home=("barn_manager", "barn_manager")),
                account_id="barn_owner_only",
            )
        )
    except HTTPException as exc:
        assert exc.status_code == 403
    else:
        raise AssertionError("Owner-only membership must not inherit manager powers from another facility")


def test_visibility_policy_serves_a_manager_switched_into_their_barn_from_an_owner_home():
    db = FakeDb(
        account_memberships=[
            _membership(id="m_owner", account_id="barn_owner", barn_id="barn_owner", user_id="u_multi", role="horse_owner", relationship_type="owner", is_primary=True),
            _membership(id="m_manager", account_id="barn_manager", barn_id="barn_manager", user_id="u_multi", role="barn_manager", is_primary=False),
        ],
        barns=[
            {"id": "barn_owner", "status": "active"},
            {"id": "barn_manager", "status": "active"},
        ],
    )

    barn_id = asyncio.run(
        pulse._resolve_visibility_policy_barn(
            db,
            _switched("barn_manager", "barn_manager", home=("barn_owner", "horse_owner")),
            account_id="barn_manager",
        )
    )

    assert barn_id == "barn_manager"


def test_today_pulse_in_a_barn_switched_to_as_owner_uses_that_role_not_the_home_manager_role():
    db = FakeDb(
        account_memberships=[
            _membership(id="m_manager", account_id="barn_manager", barn_id="barn_manager", user_id="u_multi", role="barn_manager", is_primary=True),
            _membership(id="m_owner", account_id="barn_owner_only", barn_id="barn_owner_only", user_id="u_multi", role="horse_owner", relationship_type="owner", is_primary=False),
        ],
        barns=[
            {"id": "barn_manager", "status": "active"},
            {"id": "barn_owner_only", "status": "active"},
        ],
        horses=[
            {"id": "h1", "barn_id": "barn_owner_only"},
            {"id": "h2", "barn_id": "barn_owner_only"},
        ],
        horse_ledger_alerts=[
            {
                "barn_id": "barn_owner_only",
                "status": "open",
                "severity": "urgent",
                "triggers": ["owner unsafe trigger"],
                "source_check_id": "chk_hidden",
            }
        ],
        service_requests=[
            {
                "barn_id": "barn_owner_only",
                "source": "owner_care_ledger",
                "status": "new",
                "staff_note": "request private note",
            }
        ],
    )

    body = asyncio.run(
        build_today_pulse(
            db,
            _switched("barn_owner_only", "horse_owner", home=("barn_manager", "barn_manager")),
            account_id="barn_owner_only",
        )
    )

    assert body["scope"]["role"] == "horse_owner"
    assert body["cards"]["todays_work"]["visible"] is False
    assert body["cards"]["horse_care"]["visible"] is True
    assert body["cards"]["horse_care"]["horses"] == 0
    assert body["cards"]["horse_care"]["open_alerts"] == 0
    assert body["cards"]["horse_care"]["urgent_alerts"] == 0
    assert body["cards"]["owner_requests"]["visible"] is False
    assert body["cards"]["plan_usage"]["visible"] is False
    serialized = json.dumps(body).lower()
    assert "owner unsafe trigger" not in serialized
    assert "chk_hidden" not in serialized
    assert "private note" not in serialized


def test_today_pulse_in_a_barn_switched_to_as_manager_uses_that_role_not_the_home_owner_role():
    db = FakeDb(
        account_memberships=[
            _membership(id="m_owner", account_id="barn_owner", barn_id="barn_owner", user_id="u_multi", role="horse_owner", relationship_type="owner", is_primary=True),
            _membership(id="m_manager", account_id="barn_manager", barn_id="barn_manager", user_id="u_multi", role="barn_manager", is_primary=False),
        ],
        barns=[
            {"id": "barn_owner", "status": "active"},
            {"id": "barn_manager", "status": "active"},
        ],
        horses=[{"id": "h1", "barn_id": "barn_manager"}],
        service_requests=[
            {"barn_id": "barn_manager", "source": "owner_care_ledger", "status": "new"},
        ],
    )

    body = asyncio.run(
        build_today_pulse(
            db,
            _switched("barn_manager", "barn_manager", home=("barn_owner", "horse_owner")),
            account_id="barn_manager",
        )
    )

    assert body["scope"]["role"] == "barn_manager"
    assert body["cards"]["todays_work"]["visible"] is True
    assert body["cards"]["horse_care"]["horses"] == 1
    assert body["cards"]["owner_requests"]["visible"] is True
    assert body["cards"]["owner_requests"]["pending"] == 1
    assert body["cards"]["plan_usage"]["visible"] is True


def test_visibility_policy_settings_ui_is_count_only_and_manager_gated():
    settings = (ROOT / "frontend" / "src" / "pages" / "Settings.jsx").read_text(encoding="utf-8")

    assert 'data-testid="barn-visibility-policy-card"' in settings
    assert 'api.get("/account/context")' in settings
    assert 'api.get("/pulse/visibility-policy")' in settings
    assert 'api.put("/pulse/visibility-policy"' in settings
    assert "VISIBILITY_POLICY_ROLES" in settings
    assert "activeFacilityRole" in settings
    assert "activeContext?.membership_status === \"active\"" in settings
    assert "Community Count" in settings
    assert "Siloed" in settings
    assert "staff notes" in settings
    assert "alert details" in settings
    assert "open_alerts" not in settings
    assert "urgent_alerts" not in settings


def test_a_named_account_that_is_not_the_active_barn_is_not_found_for_either_pulse_read():
    """Lead, 13 Nov 2026: a read that names an account is served only from the request's active barn, under the role
    core.auth decided. A manager at home naming the barn where they are only an owner, without switching to it, gets
    the generic 404 a non-member gets, from both the policy and the pulse; so does a barn they hold no row in."""
    db = FakeDb(
        account_memberships=[
            _membership(id="m_manager", account_id="barn_manager", barn_id="barn_manager", user_id="u_multi", role="barn_manager", is_primary=True),
            _membership(id="m_owner", account_id="barn_owner_only", barn_id="barn_owner_only", user_id="u_multi", role="horse_owner", relationship_type="owner", is_primary=False),
        ],
        barns=[{"id": "barn_manager", "status": "active"}, {"id": "barn_owner_only", "status": "active"}],
    )
    at_home = {"id": "u_multi", "barn_id": "barn_manager", "role": "barn_manager", "home_barn_id": "barn_manager",
               "home_role": "barn_manager"}
    from starlette.exceptions import HTTPException as AnyHTTPException   # the base of FastAPI's, raised by either path
    answers = []
    for named in ("barn_owner_only", "barn_nowhere"):
        for read in (pulse._resolve_visibility_policy_barn, build_today_pulse):
            try:
                asyncio.run(read(db, dict(at_home), account_id=named))
            except AnyHTTPException as exc:
                answers.append((exc.status_code, exc.detail))
            else:
                answers.append("served")
    assert answers == [(404, "Resource not found")] * 4


def test_the_role_core_auth_decided_governs_the_pulse_not_a_stale_membership_row():
    """Review of #1467: a manager demoted to groom whose home membership row still says barn_manager kept the manager
    pulse and could change the visibility policy, because both read the row's role. They now read the role
    core.auth.get_current_user decided."""
    db = FakeDb(
        account_memberships=[_membership(id="m_home", account_id="barn_home", barn_id="barn_home", user_id="u_multi",
                                         role="barn_manager", is_primary=True)],
        barns=[{"id": "barn_home", "status": "active"}],
    )
    demoted = {"id": "u_multi", "barn_id": "barn_home", "role": "groom", "home_barn_id": "barn_home", "home_role": "groom"}
    from starlette.exceptions import HTTPException as AnyHTTPException
    try:
        asyncio.run(pulse._resolve_visibility_policy_barn(db, dict(demoted)))
    except AnyHTTPException as exc:
        assert exc.status_code == 403
    else:
        raise AssertionError("a groom must not reach the visibility policy through a stale manager row")
    body = asyncio.run(build_today_pulse(db, dict(demoted)))
    assert (body["scope"]["barn_id"], body["scope"]["role"]) == ("barn_home", "groom")
