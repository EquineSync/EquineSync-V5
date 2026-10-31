"""Founder decision 27 Oct 2026 ("All three", FOUNDER_ROW_DECISIONS B18): an
active leasee reads the leased horse's provider visits, visit prep and
provider documents, read-only, as the owner does (core/provider_lessee_reads.py)."""
from datetime import datetime, timedelta, timezone

import pytest

from core.auth import create_token

BARN = "plr-barn"
OWNER, LESSEE, OTHER = "plr-owner", "plr-lessee", "plr-other"
ROLES = {OWNER: "horse_owner", LESSEE: "horse_owner", OTHER: "horse_owner"}
VISITS = "/api/horses/plr-h1/provider-visits"
PREP = "/api/horses/plr-h1/visit-prep"
DOCS = "/api/horses/plr-h1/provider-documents"


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "provider_visits,visit_prep")


def h(uid):
    return {"Authorization": "Bearer " + create_token(uid, ROLES[uid], BARN), "X-Active-Barn": BARN}


def seed(db, *, ends_at=None, listed=True, granted=True):
    db.barns.insert_one({"id": BARN, "name": "Lease barn", "status": "active"})
    for uid, role in ROLES.items():
        db.users.insert_one({"id": uid, "barn_id": BARN, "role": role, "full_name": uid.title(),
                             "email": uid + "@example.invalid", "email_verified": True,
                             "account_status": "active", "role_status": "active"})
        db.account_memberships.insert_one({"id": f"m-{uid}", "user_id": uid, "account_id": BARN, "barn_id": BARN,
                                           "account_type": "facility", "role": role, "role_status": "active",
                                           "membership_status": "active"})
    db.horses.insert_one({"id": "plr-h1", "barn_id": BARN, "name": "Bella", "owner_id": OWNER,
                          "lessee_user_ids": [LESSEE] if listed else []})
    if granted:
        future = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
        db.horse_access_grants.insert_one({"id": "plr-lease", "barn_id": BARN, "horse_id": "plr-h1",
                                           "grant_type": "lessee", "grantee_user_id": LESSEE, "status": "active",
                                           "scope": ["read", "request"], "ends_at": ends_at or future})
    db.provider_visits.insert_one({"id": "plr-visit", "provider_user_id": "plr-vet", "provider_name": "Dr Vet",
                                   "barn_id": BARN, "horse_ids": ["plr-h1"], "category": "vet",
                                   "service": "Spring shots", "timing": {"mode": "day", "day": "2030-05-01"},
                                   "status": "planned", "results": [], "created_at": "2030-01-01T00:00:00+00:00",
                                   "revision": 0})
    db.provider_visit_prep_lists.insert_one({"id": "plr-prep", "provider_user_id": "plr-vet", "horse_id": "plr-h1",
                                             "barn_id": BARN, "day": "2030-05-01", "status": "open",
                                             "items": [{"key": "i1", "label": "Has she eaten?",
                                                        "kind": "readiness", "answer": None,
                                                        "recorded_at": None}]})
    db.provider_documents.insert_one({"id": "plr-doc", "horse_id": "plr-h1", "barn_id": BARN, "status": "uploaded",
                                      "provider_user_id": "plr-vet", "filename": "coggins.pdf",
                                      "storage_key": "k/plr-doc", "mime_type": "application/pdf",
                                      "created_at": "2030-01-01T00:00:00+00:00"})
    return db


def test_an_active_leasee_reads_all_three_as_the_owner_does(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    for url in (VISITS, PREP, DOCS):
        mine, theirs = client.get(url, headers=h(LESSEE)), client.get(url, headers=h(OWNER))
        assert mine.status_code == 200, (url, mine.text)
        assert len(mine.json()["items"]) == len(theirs.json()["items"]) == 1, url
    assert client.get(DOCS, headers=h(LESSEE)).json()["viewer"] == "lessee"
    assert [v["id"] for v in client.get(VISITS, headers=h(LESSEE)).json()["items"]] == ["plr-visit"]


def test_a_leasee_reads_and_never_writes(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    r = client.post(f"{PREP}/plr-prep/items/i1", headers=h(LESSEE), json={"value": "yes"})
    assert r.status_code == 403 and "leasee reads visit prep" in r.json()["detail"]
    assert db.provider_visit_prep_lists.find_one({"id": "plr-prep"})["items"][0]["answer"] is None
    # The owner passes the leasee gate and meets the record path's own check (the seeded vet holds no grant).
    owner = client.post(f"{PREP}/plr-prep/items/i1", headers=h(OWNER), json={"value": "yes"})
    assert owner.status_code == 409 and "no longer holds a grant" in owner.json()["detail"]


@pytest.mark.parametrize("state", ["ended", "unlisted", "no_grant", "revoked"])
def test_a_lease_that_is_not_live_reads_nothing(client, isolated_app_database, enabled, state):
    past = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    db = seed(isolated_app_database, ends_at=past if state == "ended" else None,
              listed=state != "unlisted", granted=state != "no_grant")
    if state == "revoked":
        db.horse_access_grants.update_one({"id": "plr-lease"}, {"$set": {"status": "revoked"}})
    for url in (VISITS, PREP, DOCS):
        assert client.get(url, headers=h(LESSEE)).status_code in (403, 404), (state, url)


def test_a_removed_leasee_gets_the_fence(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.horses.update_one({"id": "plr-h1"}, {"$set": {"removed_custodian_user_ids": [LESSEE]}})
    for url in (VISITS, PREP, DOCS):
        assert client.get(url, headers=h(LESSEE)).status_code == 404, url


def test_another_owner_in_the_barn_still_reads_nothing(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    for url in (VISITS, PREP, DOCS):
        assert client.get(url, headers=h(OTHER)).status_code in (403, 404), url


def test_another_users_lease_on_the_horse_is_not_mine(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.horse_access_grants.update_one({"id": "plr-lease"}, {"$set": {"grantee_user_id": OTHER}})
    for url in (VISITS, PREP, DOCS):
        assert client.get(url, headers=h(LESSEE)).status_code in (403, 404), url


class _Rows:
    def __init__(self, rows):
        self.rows = rows

    async def to_list(self, _n):
        return self.rows


class _FakeDb:
    """The helper's two reads, enough to pin the role and account checks."""
    def __init__(self, me):
        future = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
        lease = {"status": "active", "ends_at": future}
        self.users = type("U", (), {"find_one": staticmethod(lambda *_a, **_k: _done(me))})()
        self.grants = type("G", (), {"find": staticmethod(lambda *_a, **_k: _Rows([lease]))})()

    def __getitem__(self, _name):
        return self.grants


async def _done(value):
    return value


@pytest.mark.parametrize("role,status,expected", [
    ("horse_owner", "active", True), ("rider", "active", True),
    ("trainer", "active", False), ("horse_owner", "suspended", False)])
def test_the_lessee_role_and_a_current_account_are_both_required(role, status, expected):
    import asyncio
    from core.provider_lessee_reads import is_active_lessee
    me = {"id": LESSEE, "role": role, "barn_id": BARN, "account_status": status, "role_status": "active"}
    horse = {"id": "plr-h1", "barn_id": BARN, "lessee_user_ids": [LESSEE]}
    assert asyncio.run(is_active_lessee(_FakeDb(me), {"id": LESSEE, "role": role}, horse)) is expected


def test_a_leasee_download_is_audited_as_the_leasee(client, isolated_app_database, enabled, monkeypatch):
    from core import provider_documents as pdocs
    db = seed(isolated_app_database)
    fake = type("S", (), {"prepare_read": staticmethod(lambda **_k: "https://storage.invalid/signed")})()
    monkeypatch.setattr(pdocs, "get_provider", lambda: fake)
    r = client.get(f"{DOCS}/plr-doc/download", headers=h(LESSEE))
    assert r.status_code == 200 and r.json()["url"] == "https://storage.invalid/signed"
    row = db.audit_log.find_one({"action": "provider.document.read"})
    assert row["metadata"]["viewer"] == "lessee"


def test_after_a_move_the_old_barns_lease_reads_nothing(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.horses.update_one({"id": "plr-h1"}, {"$set": {"barn_id": "plr-barn-2"}})   # the lease stays in plr-barn
    for url in (VISITS, PREP, DOCS):
        assert client.get(url, headers=h(LESSEE)).status_code in (403, 404), url


def test_a_leasee_sees_the_current_barns_visits_the_owner_every_barns(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.provider_visits.insert_one({"id": "plr-visit-old", "provider_user_id": "plr-vet", "provider_name": "Dr Vet",
                                   "barn_id": "plr-barn-old", "horse_ids": ["plr-h1"], "category": "vet",
                                   "service": "Last year's shots", "timing": {"mode": "day", "day": "2029-05-01"},
                                   "status": "planned", "results": [], "created_at": "2029-01-01T00:00:00+00:00",
                                   "revision": 0})
    assert [v["id"] for v in client.get(VISITS, headers=h(LESSEE)).json()["items"]] == ["plr-visit"]
    assert len(client.get(VISITS, headers=h(OWNER)).json()["items"]) == 2


def test_an_active_leasee_reads_what_the_provider_typed_as_the_owner_does(client, isolated_app_database, enabled):
    # Founder Q2 (31 Oct 2026): an active leasee is on the owner side for what the provider typed; barn
    # management is not (lead decision, 31 Oct).
    db = seed(isolated_app_database)
    db.provider_visits.update_one({"id": "plr-visit"}, {"$set": {"results": [{
        "horse_id": "plr-h1", "version": 1, "corrects_version": None, "outcome": "completed",
        "service_performed": "Shots", "notes": "Leasee may read this", "remaining_work": "Booster due",
        "follow_up_due": None, "performed_on": "2030-01-02", "recorded_at": "2030-01-02T00:00:00+00:00",
        "recorded_by": "plr-vet", "operation_id": None}]}})
    out = client.get(VISITS, headers=h(LESSEE))
    assert out.status_code == 200, out.text
    result = out.json()["items"][0]["result"]
    assert (result["notes"], result["service_performed"], result["remaining_work"]) == (
        "Leasee may read this", "Shots", "Booster due")


def test_a_suspended_leasee_reads_nothing(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.users.update_one({"id": LESSEE}, {"$set": {"account_status": "suspended"}})
    for url in (VISITS, PREP, DOCS):
        assert client.get(url, headers=h(LESSEE)).status_code in (401, 403, 404), url


def test_a_horse_and_lease_with_no_barn_read_nothing(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.horses.update_one({"id": "plr-h1"}, {"$unset": {"barn_id": ""}})
    db.horse_access_grants.update_one({"id": "plr-lease"}, {"$unset": {"barn_id": ""}})
    for url in (VISITS, PREP, DOCS):
        assert client.get(url, headers=h(LESSEE)).status_code in (403, 404), url
