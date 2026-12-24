"""Who decides a provider's credential or listing (founder, Q24-1, 15 Nov 2026: "platform only").

Platform and super admins decide; support admins see the queue but don't decide. This holds for every credential
decision (verify, reject, suspend, revoke, reinstate, restrict) and every directory decision (publish, reject,
restrict, lift). Reading the queue, a credential's detail and a listing's reviews stays open to all three. The
credential detail says whether its reader decides (`can_decide`), so the admin screen offers decisions only to
whoever the decision route accepts.

Real application, normal JWT, test DB; the privileged session is stubbed as in test_provider_credentials.py."""
import pytest

import test_provider_credentials as tpc
import test_provider_directory as tpd

DECIDERS = ("super_admin", "platform_admin")


def _as(db, uid, platform_role):
    db.users.update_one({"id": uid}, {"$set": {"platform_role": platform_role}})


def _revision(db, cid):
    return db.provider_credentials.find_one({"id": cid})["revision"]


def _status(db, cid):
    return db.provider_credentials.find_one({"id": cid})["status"]


@pytest.mark.parametrize("platform_role", ["super_admin", "platform_admin", "support_admin"])
def test_every_reviewer_reads_the_queue_and_the_detail_and_is_told_whether_they_decide(
        client, isolated_app_database, platform_role, monkeypatch, step_ups):
    monkeypatch.setenv("PROVIDER_FEATURES", "credentials")
    db = tpc.seed(isolated_app_database)
    cid = tpc.claim(client).json()["id"]
    _as(db, tpc.ADMIN, platform_role)
    queue = client.get("/api/admin/provider-credentials", headers=tpc.ADMIN_H())
    assert queue.status_code == 200 and [r["id"] for r in queue.json()["items"]] == [cid]
    detail = client.get(f"/api/admin/provider-credentials/{cid}", headers=tpc.ADMIN_H())
    assert detail.status_code == 200
    assert detail.json()["can_decide"] is (platform_role in DECIDERS)


@pytest.mark.parametrize("platform_role", ["billing_admin", "read_only_auditor"])
def test_other_platform_roles_neither_read_nor_decide(client, isolated_app_database, platform_role, monkeypatch,
                                                      step_ups):
    monkeypatch.setenv("PROVIDER_FEATURES", "credentials")
    db = tpc.seed(isolated_app_database)
    cid = tpc.claim(client).json()["id"]
    _as(db, tpc.ADMIN, platform_role)
    assert client.get("/api/admin/provider-credentials", headers=tpc.ADMIN_H()).status_code == 403
    assert client.get(f"/api/admin/provider-credentials/{cid}", headers=tpc.ADMIN_H()).status_code == 403
    assert tpc.decide(client, cid, "verify", 0, expires_at=tpc.future(), **tpc.VERIFY).status_code == 403
    assert _status(db, cid) == "pending_review"


@pytest.fixture
def step_ups(monkeypatch):
    calls = []
    monkeypatch.setattr(tpc.privileged_session, "enforce", lambda user: {"ok": True})
    monkeypatch.setattr(tpc.privileged_session, "touch_activity", lambda user, db=None: None)
    monkeypatch.setattr(tpc.privileged_session, "enforce_step_up",
                        lambda user, now=None: calls.append(user.get("id")) or {"ok": True})
    return calls


def test_a_support_admin_makes_no_credential_decision_even_with_step_up(client, isolated_app_database, monkeypatch,
                                                                        step_ups):
    """Each of the six decisions, from a state that allows it: refused for a support admin with nothing changed,
    then made by a platform admin, which proves the refusal was the role's and not the state's."""
    monkeypatch.setenv("PROVIDER_FEATURES", "credentials")
    db = tpc.seed(isolated_app_database)
    cid = tpc.claim(client).json()["id"]
    other = tpc.claim(client, body={**tpc.CLAIM, "license_number": "SYN-0002"}).json()["id"]
    steps = [
        (other, "reject", {"reason": "No match on the board's register"}),
        (cid, "verify", {"expires_at": tpc.future(), **tpc.VERIFY}),
        (cid, "restrict", {"reason": "Board limits", "restrictions": ["No surgery"]}),
        (cid, "suspend", {"reason": "Board suspension"}),
        (cid, "reinstate", {"reason": "Reinstated", "expires_at": tpc.future(), **tpc.VERIFY}),
        (cid, "revoke", {"reason": "Board revocation"}),
    ]
    for row, action, extra in steps:
        before = (_status(db, row), _revision(db, row))
        _as(db, tpc.ADMIN, "support_admin")
        refused = tpc.decide(client, row, action, before[1], **extra)
        assert refused.status_code == 403, (action, refused.text)
        assert (_status(db, row), _revision(db, row)) == before, action
        _as(db, tpc.ADMIN, "platform_admin")
        made = tpc.decide(client, row, action, before[1], **extra)
        assert made.status_code == 200, (action, made.text)
    assert _status(db, cid) == "revoked" and _status(db, other) == "rejected"


def test_a_super_admin_decides(client, isolated_app_database, monkeypatch, step_ups):
    monkeypatch.setenv("PROVIDER_FEATURES", "credentials")
    db = tpc.seed(isolated_app_database)
    cid = tpc.claim(client).json()["id"]
    _as(db, tpc.ADMIN, "super_admin")
    assert tpc.decide(client, cid, "verify", 0, expires_at=tpc.future(), **tpc.VERIFY).status_code == 200
    assert _status(db, cid) == "verified"


# ---- the directory ------------------------------------------------------------------------------------------------

def test_a_support_admin_reads_the_directory_queue_and_reviews_but_makes_no_listing_decision(
        client, isolated_app_database, monkeypatch, step_ups):
    monkeypatch.setenv("PROVIDER_FEATURES", "directory,directory_reviews")
    db = tpd.seed(isolated_app_database)
    vid = tpd.draft(client).json()["id"]
    assert tpd.submit(client).status_code == 200

    _as(db, tpd.ADMIN, "support_admin")
    queue = client.get("/api/admin/provider-directory/queue", headers=tpd.h(tpd.ADMIN))
    assert queue.status_code == 200 and vid in str(queue.json())
    for decision in ("publish", "reject"):
        assert tpd.decide(client, vid, decision).status_code == 403, decision
    assert db.provider_listing_versions.find_one({"id": vid})["status"] == "submitted"
    _as(db, tpd.ADMIN, "platform_admin")   # a decider can reject what the support admin couldn't
    assert tpd.decide(client, vid, "reject", "Needs a service area").status_code == 200
    vid = tpd.draft(client).json()["id"]
    assert tpd.submit(client).status_code == 200

    _as(db, tpd.ADMIN, "platform_admin")
    assert tpd.decide(client, vid).status_code == 200
    lid = tpd.search(client).json()["items"][0]["listing_id"]
    tpd.may_review(db)   # FF-27-R005: a review needs a completed visit or a paid invoice
    assert client.post(f"/api/directory/providers/{lid}/reviews", headers=tpd.h(tpd.OWNER),
                       json={"rating": 4, "text": "On time"}).status_code == 201

    _as(db, tpd.ADMIN, "support_admin")
    assert client.get(f"/api/admin/provider-directory/listings/{lid}/reviews",
                      headers=tpd.h(tpd.ADMIN)).status_code == 200
    restrict = {"reason": "Complaint under review", "notice": "Paused while we look into a complaint"}
    assert client.post(f"/api/admin/provider-directory/listings/{lid}/restrict", headers=tpd.h(tpd.ADMIN),
                       json=restrict).status_code == 403
    assert tpd.search(client).json()["items"], "a refused restrict leaves the listing searchable"

    _as(db, tpd.ADMIN, "platform_admin")
    assert client.post(f"/api/admin/provider-directory/listings/{lid}/restrict", headers=tpd.h(tpd.ADMIN),
                       json=restrict).status_code == 200
    _as(db, tpd.ADMIN, "support_admin")
    assert client.post(f"/api/admin/provider-directory/listings/{lid}/lift", headers=tpd.h(tpd.ADMIN),
                       json={"reason": "Resolved"}).status_code == 403
    assert not tpd.search(client).json()["items"], "a refused lift leaves the listing restricted"
    _as(db, tpd.ADMIN, "platform_admin")
    assert client.post(f"/api/admin/provider-directory/listings/{lid}/lift", headers=tpd.h(tpd.ADMIN),
                       json={"reason": "Resolved"}).status_code == 200


def test_a_decider_is_not_offered_their_own_credential(client, isolated_app_database, monkeypatch, step_ups):
    """A platform admin who is also a provider reads their own claim's detail, which says they don't decide it, as
    the decision route refuses them (never your own); another decider reading it is told they do."""
    monkeypatch.setenv("PROVIDER_FEATURES", "credentials")
    db = tpc.seed(isolated_app_database)
    _as(db, tpc.VET, "platform_admin")
    cid = tpc.claim(client).json()["id"]
    mine = client.get(f"/api/admin/provider-credentials/{cid}", headers=tpc.VET_H())
    assert mine.status_code == 200 and mine.json()["can_decide"] is False
    assert client.get(f"/api/admin/provider-credentials/{cid}", headers=tpc.ADMIN_H()).json()["can_decide"] is True
