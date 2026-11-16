"""How an owner or a barn brought a provider in (founder 21m, 15 Nov 2026: "free by invitation only"; the lead's
ruling, 15 Nov 2026). core/provider_brought_in, called from horse_ledger_grants.grant and activate_pending_grants.

- A share sent to an email before the account existed marks the account invited (``invited_by_id``), so
  ``provider_was_invited`` reads it and the provider is offered no self-signup trial.
- A share or a handover to an account that already existed is only recorded (``provider_brought_in``): today's trial
  rule holds for a lone sign-up (PF-1, PF-2 are the founder's).
- Only provider accounts; an existing mark is never replaced; a failed record never fails the share.

Real Mongo through the app's test database."""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

from core import horse_ledger_grants as hlg
from core import provider_brought_in as pbi
from routes.subscriptions import TRIAL_DAYS, provider_was_invited, trial_days_for

BARN = "pbi-barn"
OWNER, VET, BUYER = "pbi-owner", "pbi-vet", "pbi-buyer"
EMAIL = "pbi-vet@example.invalid"
T0 = datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)


def _run(fn):
    async def go():
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await fn(motor[os.environ["DB_NAME"]])
        finally:
            motor.close()
    return asyncio.run(go())


def _seed(db):
    db.users.insert_one({"id": OWNER, "barn_id": BARN, "role": "horse_owner", "full_name": "Owner",
                         "email": "pbi-owner@example.invalid", "account_status": "active", "role_status": "active",
                         "created_at": (T0 - timedelta(days=30)).isoformat()})
    db.horses.insert_one({"id": "pbi-h1", "barn_id": BARN, "name": "Pebble", "owner_id": OWNER})


def _provider(db, created_at, **extra):
    db.users.insert_one({"id": VET, "barn_id": None, "role": "veterinarian", "full_name": "Vet", "email": EMAIL,
                         "email_verified": True, "account_status": "active", "role_status": "active",
                         "created_at": created_at.isoformat(), **extra})
    return db.users.find_one({"id": VET}, {"_id": 0})


def _share(db, *, grantee=None, email=None, now=T0, via="ledger_share"):
    horse = db.horses.find_one({"id": "pbi-h1"}, {"_id": 0})
    owner = db.users.find_one({"id": OWNER}, {"_id": 0})
    return _run(lambda m: hlg.grant(m, horse=horse, grantor=owner, grantor_kind="owner", category="provider",
                                    grantee=grantee, grantee_email=email, redactions=[], ends_at=None, note=None,
                                    now=now, brought_in_via=via))


def _activate(db, user):
    return _run(lambda m: hlg.activate_pending_grants(m, user, now=T0 + timedelta(days=2)))


def _trial(db):
    user = db.users.find_one({"id": VET}, {"_id": 0})
    invited = _run(lambda m: provider_was_invited(m, user))
    return trial_days_for(user, "service_provider_premium", 0, invited=invited)


def test_a_share_sent_before_the_account_existed_marks_it_invited(isolated_app_database):
    db = isolated_app_database
    _seed(db)
    pending = _share(db, email=EMAIL)
    assert pending["status"] == "pending"
    user = _provider(db, T0 + timedelta(days=1))                     # signs up a day after the share was sent
    assert _activate(db, user) == 1
    row = db.users.find_one({"id": VET})
    assert row["invited_by_id"] == OWNER and row["invited_via_grant_id"] == pending["id"]
    assert [e["via"] for e in row[pbi.FIELD]] == ["ledger_share"]
    assert _trial(db) is None                                        # invited: upgrades with no trial


def test_a_lone_sign_up_that_later_receives_a_share_keeps_the_trial(isolated_app_database):
    """The lead's ruling (PF-1, PF-2 open): recorded, never marked, so the 14 days are still offered."""
    db = isolated_app_database
    _seed(db)
    user = _provider(db, T0 - timedelta(days=5))                     # signed up alone, before any share
    doc = _share(db, grantee=user)
    row = db.users.find_one({"id": VET})
    assert "invited_by_id" not in row
    assert row[pbi.FIELD] == [{"via": "ledger_share", "grant_id": doc["id"], "by_user_id": OWNER,
                               "at": doc["created_at"]}]
    assert _trial(db) == TRIAL_DAYS


def test_an_account_older_than_the_emailed_share_is_recorded_not_marked(isolated_app_database):
    """The share was sent to the email of an account that already existed (not yet bound): it didn't bring them in."""
    db = isolated_app_database
    _seed(db)
    user = _provider(db, T0 - timedelta(days=5))
    _share(db, email=EMAIL)
    assert _activate(db, user) == 1
    row = db.users.find_one({"id": VET})
    assert "invited_by_id" not in row and [e["via"] for e in row[pbi.FIELD]] == ["ledger_share"]
    assert _trial(db) == TRIAL_DAYS


def test_an_existing_mark_is_never_replaced(isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _share(db, email=EMAIL)
    user = _provider(db, T0 + timedelta(days=1), invited_by_id="pbi-barn-manager")   # a barn invited them first
    _activate(db, user)
    assert db.users.find_one({"id": VET})["invited_by_id"] == "pbi-barn-manager"


def test_an_account_with_no_creation_time_is_not_marked(isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _share(db, email=EMAIL)
    db.users.insert_one({"id": VET, "role": "veterinarian", "email": EMAIL, "email_verified": True,
                         "account_status": "active", "role_status": "active"})
    _activate(db, db.users.find_one({"id": VET}, {"_id": 0}))
    assert "invited_by_id" not in db.users.find_one({"id": VET})


def test_only_provider_accounts_are_recorded(isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.users.insert_one({"id": BUYER, "role": "horse_owner", "email": "pbi-buyer@example.invalid",
                         "created_at": T0.isoformat()})
    assert _run(lambda m: pbi.record(m, provider_user_id=BUYER, by_user_id=OWNER, via="ledger_share",
                                     grant_id="g", at=T0.isoformat())) is False
    assert pbi.FIELD not in db.users.find_one({"id": BUYER})


def test_a_failed_record_never_fails_the_share(isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    user = _provider(db, T0 - timedelta(days=5))

    async def boom(*a, **k):
        raise RuntimeError("synthetic: users unreachable")
    monkeypatch.setattr(pbi, "_provider", boom)
    doc = _share(db, grantee=user)
    assert db.horse_access_grants.find_one({"id": doc["id"]})["status"] == "active"
    assert pbi.FIELD not in db.users.find_one({"id": VET})


def test_naive_and_aware_times_compare(isolated_app_database):
    """A creation time stored without a zone is read as UTC, so it still compares with the share's."""
    db = isolated_app_database
    _seed(db)
    _share(db, email=EMAIL)
    user = _provider(db, (T0 + timedelta(days=1)).replace(tzinfo=None))
    _activate(db, user)
    assert db.users.find_one({"id": VET})["invited_by_id"] == OWNER


@pytest.fixture
def succession_on(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "succession")


def test_a_handover_to_an_existing_provider_is_recorded_as_succession(client, isolated_app_database, succession_on):
    import test_provider_succession as su
    db = su.seed(isolated_app_database)
    su._accepted(client, db)
    row = db.users.find_one({"id": su.NEXT})
    assert "invited_by_id" not in row                                # an existing account: recorded only
    assert [e["via"] for e in row.get(pbi.FIELD, [])] == ["succession"]


def test_a_provider_the_owner_names_is_recorded_as_succession(client, isolated_app_database, monkeypatch):
    """The naming path (an owner names the next provider, behind succession_naming) issues its own grant."""
    import test_provider_succession as su
    monkeypatch.setenv("PROVIDER_FEATURES", "succession,succession_naming")
    db = su.seed(isolated_app_database)
    assert su.unnamed(client).status_code == 201
    rid = su.requests_for(client, su.OWNER)[0]["id"]
    named = su.name_one(client, su.OWNER, rid)
    assert named.status_code == 200, named.text
    row = db.users.find_one({"id": su.NEXT})
    assert "invited_by_id" not in row
    assert [e["via"] for e in row.get(pbi.FIELD, [])] == ["succession"]


# ---- review round 1 ------------------------------------------------------------------------------------------------

def test_a_guarded_approval_is_recorded_once_as_a_client_request(client, isolated_app_database, monkeypatch):
    """With client_decision_guard on, the approval inserts its grants itself (not through grant()); each one it created
    is still recorded, once, even when the same operation is replayed."""
    import test_provider_client_decision_guard as g
    monkeypatch.setenv("PROVIDER_FEATURES", "client_decision_guard")
    db = g.seed(isolated_app_database)
    assert g.approve(client).status_code == 200
    assert g.approve(client).status_code == 200          # the same operation again: no second effect
    row = db.users.find_one({"id": g.VET})
    entries = row.get(pbi.FIELD, [])
    assert sorted(e["grant_id"] for e in entries) == sorted(gr["id"] for gr in g.provider_grants(db))
    assert {e["via"] for e in entries} == {"client_request"} and {e["by_user_id"] for e in entries} == {g.OWNER}
    assert "invited_by_id" not in row                    # recorded only (an open founder question)


def test_a_barn_invited_account_is_never_re_attributed_to_the_share(isolated_app_database):
    """A barn invited the provider after an owner's share was sent: accepting made the account with via_invite_id. The
    share is older, but the account is already marked, so its issuer is never written over the barn's invitation."""
    db = isolated_app_database
    _seed(db)
    _share(db, email=EMAIL)
    user = _provider(db, T0 + timedelta(days=1), via_invite_id="pbi-invite-1")
    _activate(db, user)
    assert "invited_by_id" not in db.users.find_one({"id": VET})


def test_an_invite_membership_also_counts_as_already_marked(isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _share(db, email=EMAIL)
    user = _provider(db, T0 + timedelta(days=1))
    db.account_memberships.insert_one({"id": "pbi-m1", "user_id": VET, "barn_id": "pbi-other", "role": "veterinarian",
                                       "invited_by_id": "pbi-barn-manager"})
    _activate(db, user)
    assert "invited_by_id" not in db.users.find_one({"id": VET})


def test_a_record_with_no_grant_id_writes_nothing(isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _provider(db, T0 - timedelta(days=5))
    assert _run(lambda m: pbi.record(m, provider_user_id=VET, by_user_id=OWNER, via="client_request",
                                     grant_id=None, at=T0.isoformat())) is False
    assert db[pbi.RECORDS].count_documents({}) == 0 and pbi.FIELD not in db.users.find_one({"id": VET})


def test_the_same_grant_is_recorded_once(isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _provider(db, T0 - timedelta(days=5))
    args = dict(provider_user_id=VET, by_user_id=OWNER, via="ledger_share", grant_id="pbi-g1", at=T0.isoformat())
    assert _run(lambda m: pbi.record(m, **args)) is True
    assert _run(lambda m: pbi.record(m, **args)) is False
    assert len(db.users.find_one({"id": VET})[pbi.FIELD]) == 1


def test_the_new_fields_stay_server_side():
    from core.helpers import _user_safe
    shown = _user_safe({"id": VET, pbi.FIELD: [{"via": "ledger_share"}], "invited_via_grant_id": "g",
                        "invited_by_id": OWNER})
    assert pbi.FIELD not in shown and "invited_via_grant_id" not in shown


def test_a_replay_after_the_list_drops_an_old_grant_records_nothing(isolated_app_database):
    """The account keeps the last 20 entries; a grant that fell out of them is still recorded only once, so replaying it
    never pushes out a newer entry (CodeRabbit on #1525)."""
    db = isolated_app_database
    _seed(db)
    _provider(db, T0 - timedelta(days=5))
    for n in range(1, pbi.HISTORY_LIMIT + 2):            # g1 .. g21: g1 falls out of the list
        assert _run(lambda m, n=n: pbi.record(m, provider_user_id=VET, by_user_id=OWNER, via="ledger_share",
                                              grant_id=f"g{n}", at=T0.isoformat())) is True
    before = [e["grant_id"] for e in db.users.find_one({"id": VET})[pbi.FIELD]]
    assert "g1" not in before and before[0] == "g2"
    assert _run(lambda m: pbi.record(m, provider_user_id=VET, by_user_id=OWNER, via="ledger_share",
                                     grant_id="g1", at=T0.isoformat())) is False
    assert [e["grant_id"] for e in db.users.find_one({"id": VET})[pbi.FIELD]] == before


def test_a_failed_list_write_leaves_the_grant_recordable(isolated_app_database, monkeypatch):
    """The marker is written first; if the account's list write then fails, the marker is removed, so replaying the
    same grant later records it (CodeRabbit on #1525)."""
    db = isolated_app_database
    _seed(db)
    _provider(db, T0 - timedelta(days=5))
    from motor.motor_asyncio import AsyncIOMotorCollection
    real = AsyncIOMotorCollection.update_one

    def flaky(self, filt, update, *a, **k):
        if self.name == "users" and pbi.FIELD in str(update):
            async def boom():
                raise RuntimeError("synthetic: users unreachable")
            return boom()
        return real(self, filt, update, *a, **k)
    args = dict(provider_user_id=VET, by_user_id=OWNER, via="ledger_share", grant_id="pbi-g9", at=T0.isoformat())
    monkeypatch.setattr(AsyncIOMotorCollection, "update_one", flaky)
    assert _run(lambda m: pbi.record(m, **args)) is False
    assert db[pbi.RECORDS].count_documents({}) == 0
    monkeypatch.undo()
    assert _run(lambda m: pbi.record(m, **args)) is True
    assert [e["grant_id"] for e in db.users.find_one({"id": VET})[pbi.FIELD]] == ["pbi-g9"]


def test_a_deleted_account_records_nothing_more(isolated_app_database):
    """A share or approval racing the account's deletion never puts the record back on the tombstone (#1536)."""
    db = isolated_app_database
    _seed(db)
    _provider(db, T0 - timedelta(days=5), account_status="deleted")
    assert _run(lambda m: pbi.record(m, provider_user_id=VET, by_user_id=OWNER, via="ledger_share",
                                     grant_id="pbi-gd", at=T0.isoformat())) is False
    assert pbi.FIELD not in db.users.find_one({"id": VET}) and db[pbi.RECORDS].count_documents({}) == 0


def test_an_account_deleted_after_it_was_read_records_and_marks_nothing(isolated_app_database, monkeypatch):
    """The check is in each write: when the account is deleted between _provider's read and the write, neither the
    record nor the mark lands, and no marker is kept (#1536)."""
    db = isolated_app_database
    _seed(db)
    stale = _provider(db, T0 - timedelta(days=5))
    db.users.update_one({"id": VET}, {"$set": {"account_status": "deleted"}})

    async def read_before_the_deletion(db_, user_id):
        return stale
    monkeypatch.setattr(pbi, "_provider", read_before_the_deletion)
    assert _run(lambda m: pbi.record(m, provider_user_id=VET, by_user_id=OWNER, via="ledger_share",
                                     grant_id="pbi-gr", at=T0.isoformat())) is False
    assert db[pbi.RECORDS].count_documents({}) == 0
    grant = {"id": "pbi-gr", "granted_by_user_id": OWNER, "created_at": (T0 - timedelta(days=9)).isoformat()}
    assert _run(lambda m: pbi.mark_invited_if_share_came_first(m, provider_user_id=VET, grant_row=grant)) is False
    row = db.users.find_one({"id": VET})
    assert pbi.FIELD not in row and "invited_by_id" not in row and "invited_via_grant_id" not in row
