"""The P01-A staging specimen script's safety logic, tested without any network or database.

backend/scripts/apg_p01a_staging_specimens.py writes synthetic fixtures to
staging. These tests pin the parts that keep it bounded (Codex delta review
R-D02): target binding and production refusal; the marker set on every row;
sentinel targets kept apart from valid login actors; no platform role on any
fixture; a run-specific search term; cleanup limited to this run's rows;
redaction; and checks that fail on an empty search or a missing denial.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND / "scripts"))

import apg_p01a_staging_specimens as s  # noqa: E402

ORIGIN = "https://equinesync-api-app-development.onrender.com"
URI = "mongodb+srv://example.invalid/"


def test_target_binding_refuses_wrong_hosts_unconfirmed_and_production_databases():
    s.validate_target(ORIGIN, "staging_db", "staging_db", URI)
    for origin in ("http://equinesync-api-app-development.onrender.com", "https://api.equine-sync.com",
                   "https://evil.example"):
        with pytest.raises(s.Refused):
            s.validate_target(origin, "staging_db", "staging_db", URI)
    with pytest.raises(s.Refused):
        s.validate_target(ORIGIN, "staging_db", "other_db", URI)
    for name in ("equinesync_production", "EquineSync", "my_prod_copy"):
        with pytest.raises(s.Refused):
            s.validate_target(ORIGIN, name, name, URI)
    for bad in (None, "", "https://x"):
        with pytest.raises(s.Refused):
            s.validate_target(ORIGIN, "staging_db", "staging_db", bad)


def _fixtures():
    fx = s.build_fixtures("abcd1234", "2026-10-13T00:00:00+00:00")
    actors = [fx["make_login_actor"](suf, role, barn)[0] for suf, role, barn in fx["login_actor_specs"]]
    return fx, actors


def test_every_fixture_row_carries_the_full_marker_set_and_run_id():
    fx, actors = _fixtures()
    rows = fx["targets"] + actors + [fx["barn"], fx["horse"], fx["ticket"]]
    assert len(rows) == 7
    for row in rows:
        for k, v in s.MARKERS.items():
            assert row[k] == v, (row["id"], k)
        assert row["fixture_id"] == row["id"] and row["apg_run_id"] == "abcd1234"
        assert row["id"].startswith("apg-p01a-abcd1234-")


def test_sentinel_targets_never_log_in_and_login_actors_hold_no_sentinel():
    fx, actors = _fixtures()
    for t in fx["targets"]:
        assert t["password_hash"].startswith(s.SENTINEL)  # cannot authenticate
        assert isinstance(t["session_version"], int)       # valid session state, not a sentinel string
        assert t["email"].endswith("@" + s.FIXTURE_DOMAIN)
    for a in actors:
        assert s.SENTINEL not in repr(a)
        assert a["password_hash"].startswith("$2")          # a real bcrypt hash
        assert a["email_verified"] is True and a["session_version"] == 0 and a["mfa_enabled"] is False
    assert sorted(a["role"] for a in actors) == ["admin", "horse_owner"]  # a Barn Admin and a customer
    badmin = [a for a in actors if a["role"] == "admin"][0]
    assert badmin["barn_id"] == fx["barn_id"]
    cust = [a for a in actors if a["role"] == "horse_owner"][0]
    assert cust["barn_id"] != fx["barn_id"]
    for row in fx["targets"] + actors:
        assert "platform_role" not in row   # no fixture is ever given a platform role


def test_search_term_is_run_specific_and_matches_the_target_by_name_substring():
    fx, _ = _fixtures()
    secret = [t for t in fx["targets"] if t["id"] == fx["secret_id"]][0]
    assert fx["search_term"] in secret["full_name"] and "abcd1234" in fx["search_term"]


def test_cleanup_is_limited_to_this_runs_created_rows():
    fx, actors = _fixtures()
    ids = s.created_ids(fx, actors)
    assert ids["users"] == [r["id"] for r in fx["targets"] + actors]
    f = s.cleanup_filter("abcd1234", ids["users"])
    assert f == {"apg_run_id": "abcd1234", "fixture_provenance": "apg_synthetic", "id": {"$in": ids["users"]}}


def test_redaction_removes_tokens_and_challenges():
    out = s.redact({"token": "t", "nested": [{"Authorization": "Bearer x", "challenge": "c", "ok": 1}]})
    assert out == {"token": "[redacted]", "nested": [{"Authorization": "[redacted]", "challenge": "[redacted]",
                                                      "ok": 1}]}


def _good_results(secret_id):
    user = {f: "x" for f in s.REQUIRED_ACCOUNT_FIELDS}
    return {
        "search": {"status": 200, "body": [{"id": secret_id}]},
        "account": {"status": 200, "body": {"user": user}},
        "horse": {"status": 200, "body": {"horse": {}}},
        "facility": {"status": 200, "body": {"facility": {}}},
        "no_reason": {"status": 422}, "denied_customer": {"status": 403}, "denied_barn_admin": {"status": 403},
    }


def test_checks_pass_on_good_results_and_fail_on_empty_search_sentinel_or_missing_denial():
    sid = "apg-p01a-abcd1234-u-secret"
    assert all(c["result"] == "PASS" for c in s.evaluate(_good_results(sid), sid))
    empty = _good_results(sid)
    empty["search"]["body"] = []
    assert any(c["result"] == "FAIL" and "canary" in c["check"] for c in s.evaluate(empty, sid))
    leak = _good_results(sid)
    leak["account"]["body"]["user"]["mfa_secret"] = "SENTINEL-mfa_secret-DO-NOT-RETURN"
    assert any(c["result"] == "FAIL" and c["check"].startswith("account") for c in s.evaluate(leak, sid))
    allowed = _good_results(sid)
    allowed["denied_barn_admin"]["status"] = 200
    assert any(c["result"] == "FAIL" and "barn_admin" in c["check"] for c in s.evaluate(allowed, sid))


def test_dry_run_writes_nothing_and_prints_no_secret(capsys, monkeypatch, tmp_path):
    monkeypatch.setenv("MONGO_URL", URI)
    rc = s.main(["--api-origin", ORIGIN, "--db-name", "staging_db", "--confirm-db-name", "staging_db",
                 "--operator-email", "operator@fixtures.equinesync.invalid",
                 "--evidence-out", str(tmp_path / "e.json")])
    out = capsys.readouterr().out
    assert rc == 0 and "dry run: nothing written" in out
    assert s.SENTINEL not in out and URI not in out
    assert not (tmp_path / "e.json").exists()
