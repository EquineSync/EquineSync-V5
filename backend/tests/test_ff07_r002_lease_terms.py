"""FF-07-R002 (interim): the lessee grant records the lease it serves.

- A grant can carry the lease terms as the grantor entered them: an agreement
  reference, the lease's start, permitted uses from the founder's fixed list
  (31 Oct 2026) plus a note, and a proposed end. They can be recorded at grant
  time or later, by whoever may revoke the grant, with a version check.
- They are a record, not a rule: access starts and ends exactly as before,
  nothing implies the lessee accepted them, and both sides are told so.
"""
from __future__ import annotations

import asyncio
import sys
from datetime import timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import test_leasee_grants as fd08t  # noqa: E402
from test_launch_migrations import NOW  # noqa: E402
from core import access_editor_commands as aec  # noqa: E402
from core import leasee_grants as lg  # noqa: E402

_quiet_audit = fd08t._quiet_audit

TERMS = {"agreement_reference": "Signed paper lease, barn office", "starts_on": "2026-11-01",
         "permitted_uses": ["shows", "riding"], "uses_note": "Weekends only", "proposed_end_on": "2027-04-30"}


def _terms(db, by, grant_id, **body):
    return fd08t._client(db, by).put(f"/api/horses/h-bella/leasee-grants/{grant_id}/terms", json=body)


def test_a_grant_records_the_lease_terms_without_changing_access(_quiet_audit):
    db = fd08t._db()
    r = fd08t._grant(db, fd08t.OWNER, user_id="lessee-1", terms=TERMS)
    assert r.status_code == 200, r.text
    g = r.json()["grant"]
    terms = g["lease_terms"]
    # Stored in the fixed list's order, stamped with who recorded them.
    assert terms["permitted_uses"] == ["riding", "shows"]
    assert {k: terms[k] for k in ("agreement_reference", "starts_on", "uses_note", "proposed_end_on")} == {
        k: TERMS[k] for k in ("agreement_reference", "starts_on", "uses_note", "proposed_end_on")}
    assert terms["recorded_by_user_id"] == "owner-1" and terms["recorded_at"]
    assert g["lease_terms_version"] == 1
    assert g["history"][0]["event"] == "granted" and g["history"][0]["lease_terms"] == terms
    # Access exactly as before: active now, the lessee listed, the lease's own start not applied.
    assert g["status"] == "active" and g["ends_at"] is None
    assert fd08t._horse(db)["lessee_user_ids"] == ["lessee-1"]
    assert asyncio.run(lg.leased_horse_ids(db, fd08t.LESSEE)) == ["h-bella"]
    # No acceptance is invented anywhere on the row.
    row = fd08t._grant_row(db, g["id"])
    assert not any("accept" in key for key in row) and not any("accept" in key for key in terms)
    # The audit keeps the shape, never the free text.
    meta = _quiet_audit[-1]["metadata"]
    assert meta["lease_terms_recorded"] is True and meta["permitted_uses"] == ["riding", "shows"]
    assert meta["has_agreement_reference"] is True and meta["starts_on"] == "2026-11-01"
    assert "Weekends only" not in str(meta) and "barn office" not in str(meta)


def test_a_grant_without_terms_is_unchanged():
    db = fd08t._db()
    g = fd08t._grant(db, fd08t.OWNER, user_id="lessee-1").json()["grant"]
    assert g["lease_terms"] is None and g["lease_terms_version"] == 0
    assert "lease_terms" not in g["history"][0]
    # Empty fields count as no terms.
    blank = {"agreement_reference": " ", "permitted_uses": [], "uses_note": ""}
    g2 = fd08t._grant(db, fd08t.OWNER, user_id="rider-1", terms=blank).json()["grant"]
    assert g2["lease_terms"] is None


def test_terms_are_validated_against_the_fixed_list_and_the_dates():
    db = fd08t._db()
    bad_use = fd08t._grant(db, fd08t.OWNER, user_id="lessee-1", terms={"permitted_uses": ["breeding"]})
    assert bad_use.status_code == 422 and "Turnout and handling" in bad_use.json()["detail"]
    backwards = fd08t._grant(db, fd08t.OWNER, user_id="lessee-1",
                             terms={"starts_on": "2026-12-01", "proposed_end_on": "2026-11-01"})
    assert backwards.status_code == 422
    not_a_date = fd08t._grant(db, fd08t.OWNER, user_id="lessee-1", terms={"starts_on": "1 Nov"})
    assert not_a_date.status_code == 422
    assert db.horse_access_grants.rows == []
    # Wrongly typed fields are refused as input errors, never a crash.
    for wrong in ({"agreement_reference": 5}, {"permitted_uses": [{"a": 1}]}, {"uses_note": ["x"]},
                  {"starts_on": 20261101}, {"permitted_uses": "riding"}):
        try:
            lg.clean_terms(wrong)
        except ValueError:
            continue
        raise AssertionError(wrong)
    assert lg.PERMITTED_USES == ("riding", "lessons", "shows", "turnout_and_handling", "care_decisions")


def test_terms_are_recorded_later_by_whoever_may_revoke_with_a_version_check(_quiet_audit):
    db = fd08t._db()
    by_trainer = fd08t._grant(db, fd08t.TRAINER, user_id="rider-1").json()["grant"]["id"]
    by_owner = fd08t._grant(db, fd08t.OWNER, user_id="lessee-1").json()["grant"]["id"]
    # A trainer records only on their own grant; a groom and the lessee on none.
    assert _terms(db, fd08t.TRAINER, by_owner, terms=TERMS).status_code == 403
    assert _terms(db, fd08t.GROOM, by_trainer, terms=TERMS).status_code == 403
    assert _terms(db, fd08t.LESSEE, by_owner, terms=TERMS).status_code == 403
    assert _terms(db, fd08t.OWNER, "nope", terms=TERMS).status_code == 404

    first = _terms(db, fd08t.OWNER, by_trainer, terms=TERMS, expected_version=0)
    assert first.status_code == 200, first.text
    g = first.json()["grant"]
    assert g["lease_terms_version"] == 1 and g["lease_terms"]["recorded_by_user_id"] == "owner-1"
    assert g["history"][-1]["event"] == "terms_recorded" and g["history"][-1]["previous_lease_terms"] is None
    assert first.json()["record_only_notice"] == lg.RECORD_ONLY_NOTICE
    assert _quiet_audit[-1]["action"] == "leasee_grant.terms_recorded"
    assert _quiet_audit[-1]["metadata"]["version"] == 1
    notice = next(n for n in db.notifications.rows if n["event_type"] == "leasee_grant.terms_recorded")
    assert notice["user_id"] == "rider-1"

    # A stale editor (opened at version 0) is refused; the current version records.
    stale = _terms(db, fd08t.TRAINER, by_trainer, terms={"permitted_uses": ["lessons"]}, expected_version=0)
    assert stale.status_code == 409
    assert fd08t._grant_row(db, by_trainer)["lease_terms"]["permitted_uses"] == ["riding", "shows"]
    second = _terms(db, fd08t.TRAINER, by_trainer, terms={"permitted_uses": ["lessons"]}, expected_version=1)
    assert second.status_code == 200, second.text
    g = second.json()["grant"]
    assert g["lease_terms"]["permitted_uses"] == ["lessons"] and g["lease_terms_version"] == 2
    assert g["history"][-1]["previous_lease_terms"]["permitted_uses"] == ["riding", "shows"]
    # Clearing is recorded the same way.
    cleared = _terms(db, fd08t.MANAGER, by_trainer, terms=None, expected_version=2)
    assert cleared.status_code == 200 and cleared.json()["grant"]["lease_terms"] is None
    assert cleared.json()["grant"]["lease_terms_version"] == 3
    # Access never moved.
    assert sorted(fd08t._horse(db)["lessee_user_ids"]) == ["lessee-1", "rider-1"]


def test_terms_are_refused_on_an_ended_or_lapsed_grant(monkeypatch):
    db = fd08t._db()
    monkeypatch.setattr("core.leasee_grants.now_utc", lambda: NOW)
    revoked = fd08t._grant(db, fd08t.OWNER, user_id="lessee-1").json()["grant"]["id"]
    fd08t._client(db, fd08t.OWNER).post(f"/api/horses/h-bella/leasee-grants/{revoked}/revoke", json={"reason": "ended"})
    assert _terms(db, fd08t.OWNER, revoked, terms=TERMS).status_code == 409
    lapsing = fd08t._grant(db, fd08t.OWNER, user_id="rider-1",
                           ends_at=(NOW + timedelta(days=2)).isoformat()).json()["grant"]["id"]
    monkeypatch.setattr("core.leasee_grants.now_utc", lambda: NOW + timedelta(days=3))
    assert _terms(db, fd08t.OWNER, lapsing, terms=TERMS).status_code == 409
    assert fd08t._grant_row(db, lapsing)["lease_terms"] is None


def test_a_pending_grant_takes_terms_and_keeps_them_when_it_activates():
    db = fd08t._db()
    pending = fd08t._grant(db, fd08t.OWNER, email="new@x.test").json()["grant"]
    assert pending["status"] == "pending"
    r = _terms(db, fd08t.OWNER, pending["id"], terms=TERMS, expected_version=0)
    assert r.status_code == 200, r.text
    # Nobody to tell yet.
    assert not [n for n in db.notifications.rows if n["event_type"] == "leasee_grant.terms_recorded"]
    newcomer = {"id": "new-1", "role": "rider", "barn_id": "barn-1", "email": "new@x.test"}
    db.users.rows.append(dict(newcomer))
    assert asyncio.run(lg.activate_pending_grants(db, newcomer)) == 1
    row = fd08t._grant_row(db, pending["id"])
    assert row["status"] == "active" and row["lease_terms"]["agreement_reference"] == TERMS["agreement_reference"]


def test_both_sides_read_the_terms_the_use_options_and_the_notice():
    db = fd08t._db()
    fd08t._grant(db, fd08t.OWNER, user_id="lessee-1", terms=TERMS)
    listing = fd08t._client(db, fd08t.OWNER).get("/api/horses/h-bella/leasee-grants").json()
    assert listing["record_only_notice"] == lg.RECORD_ONLY_NOTICE
    assert [o["value"] for o in listing["permitted_use_options"]] == list(lg.PERMITTED_USES)
    assert listing["items"][0]["lease_terms"]["uses_note"] == "Weekends only"
    mine = fd08t._client(db, fd08t.LESSEE).get("/api/me/leasee-grants").json()
    assert mine["items"][0]["lease_terms"]["proposed_end_on"] == "2027-04-30"
    assert mine["record_only_notice"] == lg.RECORD_ONLY_NOTICE
    assert "does not hold, sign or enforce the lease contract" in lg.RECORD_ONLY_NOTICE


def test_the_terms_write_is_a_registered_access_command_and_documented():
    actions = {(name, action): handler for name, action, handler, _ in aec.GROUPS["leasee_grants"]}
    assert actions[("access_lease", "terms")] == "record_leasee_terms"
    doc = (ROOT / "docs" / "LEASEE_ACCESS.md").read_text(encoding="utf-8")
    for needle in ("FF-07-R002", "/terms", "record_only_notice", "turnout and handling"):
        assert needle in doc, needle


@pytest.mark.requires_mongo
def test_the_terms_command_records_through_the_editor_path_with_a_safe_receipt(_require_mongo):
    """The panel records terms through the registered access command: the
    receipt carries no private text, a replay returns the same receipt, and a
    stale version is refused."""
    import httpx
    from test_access_editor_recovery import access_app, access_seed, run_db
    from core.recovery_care_editors import SOURCE_VERSION

    async def check(db):
        await access_seed(db)
        user = {"id": "owner", "barn_id": "barn", "role": "horse_owner"}
        adapter = "care_editor_access_lease"
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=access_app(db, user)),
                                     base_url="http://test") as client:
            async def command(action, request_id, data):
                source = await client.get("/editor-sources/" + adapter, params={"subject_id": "horse"})
                assert source.status_code == 200, source.text
                body = {"request_id": request_id, "data": data, "base_version": source.json()["source_version"],
                        "context": {"subject_id": "horse", "record_id": None, "source_version": SOURCE_VERSION}}
                path = f"/editor-commands/{adapter}/{action}"
                return path, body, await client.post(path, json=body)

            _, _, created = await command("create", "lease-terms-create", {"user_id": "rider"})
            assert created.status_code == 200 and created.json()["state"] == "completed", created.text
            grant = await db.horse_access_grants.find_one({"grantee_user_id": "rider"})
            terms = {**TERMS, "uses_note": "Synthetic private uses note",
                     "agreement_reference": "Synthetic private agreement"}
            path, body, recorded = await command(
                "terms", "lease-terms-record", {"grant_id": grant["id"], "terms": terms, "expected_version": 0})
            assert recorded.status_code == 200 and recorded.json()["state"] == "completed", recorded.text
            assert "Synthetic" not in str(recorded.json())
            assert (await client.post(path, json=body)).json() == recorded.json()
            receipts = await db.registered_editor_command_receipts.find({}).to_list(10)
            assert "Synthetic" not in str(receipts)
            row = await db.horse_access_grants.find_one({"id": grant["id"]})
            assert row["lease_terms"]["uses_note"] == "Synthetic private uses note"
            assert row["lease_terms_version"] == 1 and row["status"] == "active"
            # Mistakes and stale versions are rejected before the receipt is
            # claimed, so nothing is left held pending (review finding 2).
            _, _, stale = await command(
                "terms", "lease-terms-stale", {"grant_id": grant["id"], "terms": None, "expected_version": 0})
            assert stale.status_code == 409 and "changed since you opened" in stale.text, stale.text
            backwards = {"starts_on": "2026-12-01", "proposed_end_on": "2026-11-01"}
            _, _, bad = await command(
                "terms", "lease-terms-backwards", {"grant_id": grant["id"], "terms": backwards, "expected_version": 1})
            assert bad.status_code == 422, bad.text
            _, _, bad_create = await command("create", "lease-create-backwards",
                                             {"email": "later@example.test", "terms": backwards})
            assert bad_create.status_code == 422, bad_create.text
            for rid in ("lease-terms-stale", "lease-terms-backwards", "lease-create-backwards"):
                assert not await db.registered_editor_command_receipts.find_one(
                    {"request_id": rid, "state": "pending"}), rid
            assert (await db.horse_access_grants.find_one({"id": grant["id"]}))["lease_terms_version"] == 1
            assert not await db.horse_access_grants.find_one({"grantee_email": "later@example.test"})
            # A terms action whose inbox notice did not land can be repaired like create and revoke.
            paths = {getattr(r, "path", "") for r in access_app(db, user).routes}
            assert f"/editor-commands/{adapter}/terms/{{request_id}}/local-notices" in paths

    run_db(check)



@pytest.mark.requires_mongo
def test_a_lease_draft_with_terms_is_kept_in_the_account_copy(_require_mongo):
    """The panel's draft now carries the terms editor (termsFor, termsDraft) and
    the grant form's nested terms; the account copy accepts that shape."""
    import httpx
    from test_access_editor_recovery import access_app, access_seed, run_db
    from test_input_recovery import encrypted  # recovery settings come from conftest's test defaults
    from core.recovery_care_editors import SOURCE_VERSION

    async def check(db):
        await access_seed(db)
        user = {"id": "owner", "barn_id": "barn", "role": "horse_owner"}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=access_app(db, user)),
                                     base_url="http://test") as client:
            ctx = {"adapter": "care_editor_access_lease", "subject_id": "horse", "record_id": None,
                   "source_version": SOURCE_VERSION}
            opened = await client.post("/recovery-drafts/open", json=ctx)
            assert opened.status_code == 200, opened.text
            form = {"grant": {"target": "rider", "ends_at": "", "note": "", "terms": {**TERMS, "permitted_uses": ["riding"]}},
                    "revokeFor": None, "revokeReason": "", "termsFor": {"id": "hag_1", "version": 2},
                    "termsDraft": {**TERMS}}
            saved = await client.put("/recovery-drafts/" + opened.json()["draft_id"],
                                     json=encrypted(opened.json(), {"form": form, "baseVersion": "old",
                                                                    "pendingCreate": None}))
            assert saved.status_code == 200, saved.text

    run_db(check)


def test_the_lessee_view_shows_the_terms_now_not_earlier_or_cleared_ones():
    db = fd08t._db()
    gid = fd08t._grant(db, fd08t.OWNER, user_id="lessee-1", terms=TERMS).json()["grant"]["id"]
    assert _terms(db, fd08t.OWNER, gid, terms={"permitted_uses": ["riding"]}, expected_version=1).status_code == 200
    mine = fd08t._client(db, fd08t.LESSEE).get("/api/me/leasee-grants").json()["items"][0]
    assert mine["lease_terms"]["permitted_uses"] == ["riding"] and mine["lease_terms"]["uses_note"] is None
    assert [h["event"] for h in mine["history"]] == ["granted", "terms_recorded"]
    assert "Weekends only" not in str(mine["history"]) and "barn office" not in str(mine["history"])
    # The grantor keeps the full record.
    theirs = fd08t._client(db, fd08t.OWNER).get("/api/horses/h-bella/leasee-grants").json()["items"][0]
    assert theirs["history"][-1]["previous_lease_terms"]["uses_note"] == "Weekends only"
