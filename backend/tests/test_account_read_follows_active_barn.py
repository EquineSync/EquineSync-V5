"""Lead's ruling, 13 Nov 2026: a read that names an account is served only from the request's active barn.

Thirteen reads (the horses and dashboard pilot reads, the pulse, and seven task_engine reads; see READS) took
``?account_id=`` and chose that barn themselves from
the person's membership rows, with no role or role-status check, while the request kept the person's HOME role. So a
person who is staff at home and holds any row in barn B read B as staff: the full record of every horse there, where as
a rider in B they get only what each owner chose to share (FD-2026-10-02-43 item 7).

Now ``core.auth.get_current_user`` alone chooses the barn and its role (``X-Active-Barn``, after the membership is
checked). A named account that is not that barn answers the same generic 404 as a barn the person holds no row in.
No client sends ``account_id`` on these reads; the switcher sends ``X-Active-Barn``. Real app and MongoDB, sent as a
person would.
"""
from __future__ import annotations

from core.active_barn import HEADER
from core.auth import create_token

HOME, B = "barn_acct_home", "barn_acct_b"
SECRET = "SECRET-VET-NOTE"
READS = ("/api/horses", "/api/horses/h_b", "/api/dashboard/summary", "/api/dashboard/barn-board", "/api/pulse/today",
         "/api/pulse/visibility-policy",
         # task_engine.py: the same resolver, so the same gate (lead, 13 Nov 2026: thirteen reads in all)
         "/api/task-templates", "/api/tasks", "/api/tasks/conflicts", "/api/tasks/today", "/api/horses/h_b/timeline",
         "/api/staff/mgr/activity", "/api/tasks/analytics/summary",
         # FF-01-R003 (R003-2b): the readiness read takes account_id through the same resolver.
         "/api/dashboard/readiness")


def _seed(db):
    db.barns.insert_many([{"id": HOME, "name": "Home Barn", "status": "active"},
                          {"id": B, "name": "Barn B", "status": "active"}])
    person = {"barn_id": HOME, "workspace": "barn", "email_verified": True, "account_status": "active",
              "role_status": "active", "minor_status": "adult"}
    db.users.insert_many([
        {"id": "mgr", "email": "mgr@example.com", "full_name": "Home Manager", "role": "barn_manager", **person},
        {"id": "stranger", "email": "stranger@example.com", "full_name": "Other Manager", "role": "barn_manager", **person},
        {"id": "owner_b", "email": "owner_b@example.com", "full_name": "Owner B", "role": "horse_owner",
         **{**person, "barn_id": B}},
    ])
    # The home manager is only a rider in barn B.
    db.account_memberships.insert_one({"id": "am_mgr_b", "user_id": "mgr", "barn_id": B, "account_id": B,
                                       "account_type": "facility", "source": "invite", "role": "rider",
                                       "role_status": "active", "membership_status": "active"})
    db.horses.insert_one({"id": "h_b", "barn_id": B, "name": "Bay", "status": "active", "owner_user_id": "owner_b",
                          "owner_ids": ["owner_b"], "vet_notes": SECRET})


def _h(uid, role="barn_manager", **extra):
    return {"Authorization": f"Bearer {create_token(uid, role, HOME)}", **extra}


def test_naming_another_barn_without_switching_is_not_found_on_every_read(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    answers = {}
    for who in ("mgr", "stranger"):          # a row in B, and none: the same answer
        for path in READS:
            got = client.get(path, headers=_h(who), params={"account_id": B})
            answers[(who, path)] = (got.status_code, got.json())
            assert SECRET not in got.text
    for path in READS:
        assert answers[("mgr", path)][0] == 404, (path, answers[("mgr", path)])
        assert answers[("mgr", path)] == answers[("stranger", path)], path


def test_switching_to_the_barn_serves_it_under_the_role_held_there(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    for params in ({}, {"account_id": B}):   # naming the active barn is the same as naming none
        listed = client.get("/api/horses", headers=_h("mgr", **{HEADER: B}), params=params)
        assert listed.status_code == 200, listed.text
        assert [h["id"] for h in listed.json()] == ["h_b"] and SECRET not in listed.text     # the shared view only
        one = client.get("/api/horses/h_b", headers=_h("mgr", **{HEADER: B}), params=params)
        assert one.status_code == 200 and SECRET not in one.text, one.text
    pulse = client.get("/api/pulse/today", headers=_h("mgr", **{HEADER: B}))
    assert pulse.status_code == 200, pulse.text
    assert (pulse.json()["scope"]["barn_id"], pulse.json()["scope"]["role"]) == (B, "rider")
    # A switch to a barn the person holds no row in is refused before any read.
    assert client.get("/api/horses", headers=_h("stranger", **{HEADER: B})).status_code == 403


def test_the_person_still_reads_their_home_barn_with_or_without_naming_it(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.horses.insert_one({"id": "h_home", "barn_id": HOME, "name": "Home Horse", "status": "active", "vet_notes": "home"})
    for params in ({}, {"account_id": HOME}):
        got = client.get("/api/horses", headers=_h("mgr"), params=params)
        assert got.status_code == 200 and [h["id"] for h in got.json()] == ["h_home"], got.text
        assert got.json()[0]["vet_notes"] == "home"                                       # staff at home: the record


def test_a_role_less_row_never_reaches_the_pulse_under_the_home_role(client, isolated_app_database):
    """With #1465 and this PR together (lead, 13 Nov 2026): the pulse trusts the role core.auth decided, and core.auth
    never decides the home role for a membership with no role. A home manager whose only row in barn B has no role is
    refused at the switch, before the visibility policy or the pulse is reached. On this PR without #1465 the switch
    carried the home role and the manager check passed."""
    from core.active_barn import NOT_A_MEMBER
    db = isolated_app_database
    _seed(db)
    db.account_memberships.update_one({"id": "am_mgr_b"}, {"$set": {"role": None}})
    switched = _h("mgr", **{HEADER: B})
    answers = [client.get("/api/pulse/visibility-policy", headers=switched),
               client.put("/api/pulse/visibility-policy", headers=switched, json={"mode": "community"}),
               client.get("/api/pulse/today", headers=switched)]
    assert [(a.status_code, a.json().get("detail")) for a in answers] == [(403, NOT_A_MEMBER)] * 3
    assert db.barn_visibility_policies.count_documents({"barn_id": B}) == 0      # the PUT changed nothing



# ---------------------------------------------------------------- the pulse serves the active barn (lead, 13 Nov 2026)

def test_at_home_with_no_home_row_the_pulse_is_the_home_barns_under_the_home_role(client, isolated_app_database):
    """mgr holds a row in B and none for HOME (sign-up writes none; the startup backfill writes it later). The pulse
    used to take its barn from a matching row, so at home it answered scope "none" and a 404 for the policy."""
    db = isolated_app_database
    _seed(db)
    pulse = client.get("/api/pulse/today", headers=_h("mgr"))
    assert pulse.status_code == 200, pulse.text
    scope = pulse.json()["scope"]
    assert (scope["kind"], scope["barn_id"], scope["role"]) == ("facility", HOME, "barn_manager")
    read = client.get("/api/pulse/visibility-policy", headers=_h("mgr"))
    assert read.status_code == 200 and read.json()["barn_id"] == HOME, read.text
    wrote = client.put("/api/pulse/visibility-policy", headers=_h("mgr"), json={"mode": "community"})
    assert wrote.status_code == 200 and wrote.json()["barn_id"] == HOME, wrote.text
    assert db.barn_visibility_policies.count_documents({"barn_id": B}) == 0


def test_a_row_naming_another_barn_never_serves_or_writes_that_barn(client, isolated_app_database):
    """A row whose barn_id differs from its account_id (one exists in production, F-30-10) used to make the pulse
    serve its barn_id under the active barn's role."""
    db = isolated_app_database
    _seed(db)
    db.account_memberships.insert_one({"id": "am_skew", "user_id": "mgr", "account_id": HOME, "barn_id": B,
                                       "account_type": "facility", "source": "invite", "role": "barn_manager",
                                       "role_status": "active", "membership_status": "active"})
    scope = client.get("/api/pulse/today", headers=_h("mgr")).json()["scope"]
    assert (scope["barn_id"], scope["account_id"]) == (HOME, HOME)
    wrote = client.put("/api/pulse/visibility-policy", headers=_h("mgr"), json={"mode": "community"})
    assert wrote.status_code == 200 and wrote.json()["barn_id"] == HOME, wrote.text
    assert db.barn_visibility_policies.count_documents({"barn_id": B}) == 0


def test_a_private_workspace_person_and_a_privileged_platform_reader_read_as_before(client, isolated_app_database,
                                                                                    monkeypatch):
    from core import privileged_session
    db = isolated_app_database
    _seed(db)
    db.users.insert_one({"id": "solo", "email": "solo@example.com", "full_name": "Solo Owner", "role": "horse_owner",
                         "barn_id": "ws_solo", "workspace": "private", "email_verified": True,
                         "account_status": "active", "role_status": "active", "minor_status": "adult"})
    solo = client.get("/api/pulse/today", headers={"Authorization": f"Bearer {create_token('solo', 'horse_owner', 'ws_solo')}"})
    assert solo.status_code == 200 and solo.json()["scope"]["kind"] == "individual_owner", solo.text
    assert client.get("/api/pulse/visibility-policy",
                      headers={"Authorization": f"Bearer {create_token('solo', 'horse_owner', 'ws_solo')}"}).status_code == 404
    monkeypatch.setattr(privileged_session, "ok", lambda _user: True)
    db.users.insert_one({"id": "staff", "email": "staff@example.com", "full_name": "Platform Staff", "role": "admin",
                         "platform_role": "platform_admin", "barn_id": HOME, "workspace": "barn", "email_verified": True,
                         "account_status": "active", "role_status": "active", "minor_status": "adult"})
    platform = client.get("/api/pulse/today", headers={"Authorization": f"Bearer {create_token('staff', 'admin', HOME)}"})
    assert platform.status_code == 200 and platform.json()["scope"]["kind"] == "platform", platform.text


def test_a_row_for_the_active_barn_can_only_narrow_the_policy(client, isolated_app_database):
    """A home manager whose row for the home barn is still pending review is refused the visibility policy: the
    request's role decides who may manage it, and a row for that barn can only take that away."""
    db = isolated_app_database
    _seed(db)
    db.account_memberships.insert_one({"id": "am_home_pending", "user_id": "mgr", "account_id": HOME, "barn_id": HOME,
                                       "account_type": "facility", "source": "invite", "role": "barn_manager",
                                       "role_status": "active", "membership_status": "pending_review"})
    assert client.get("/api/pulse/visibility-policy", headers=_h("mgr")).status_code == 403


def test_an_ended_or_suspended_row_for_the_barn_is_not_the_same_as_no_row(client, isolated_app_database):
    """CodeRabbit on #1467: with no selectable row, a person whose row for this barn ended or was suspended is refused
    the policy and gets no facility pulse there; one with no row at all still reads it."""
    db = isolated_app_database
    _seed(db)
    for status in ("ended", "suspended"):
        db.account_memberships.delete_many({"id": "am_home_left"})
        db.account_memberships.insert_one({"id": "am_home_left", "user_id": "mgr", "account_id": HOME, "barn_id": HOME,
                                           "account_type": "facility", "source": "invite", "role": "barn_manager",
                                           "role_status": "active", "membership_status": status})
        assert client.get("/api/pulse/visibility-policy", headers=_h("mgr")).status_code == 403, status
        assert client.put("/api/pulse/visibility-policy", headers=_h("mgr"), json={"mode": "community"}).status_code == 403
        assert client.get("/api/pulse/today", headers=_h("mgr")).json()["scope"]["kind"] != "facility", status
    assert db.barn_visibility_policies.count_documents({"barn_id": HOME}) == 0



def _private_owner(db, uid="solo_owner"):
    db.users.insert_one({"id": uid, "email": f"{uid}@example.com", "full_name": "Private Owner", "role": "barn_owner",
                         "barn_id": f"ws_{uid}", "workspace": "private", "email_verified": True,
                         "account_status": "active", "role_status": "active", "minor_status": "adult"})
    return {"Authorization": f"Bearer {create_token(uid, 'barn_owner', f'ws_{uid}')}"}


def test_a_private_workspace_owner_with_a_facility_row_gets_no_facility_pulse_or_policy(client, isolated_app_database):
    """Lead's reviewer, 14 Nov 2026: the private-workspace check in routes/pulse.py _pulse_barn is load-bearing. A
    private barn_owner holding a facility row elsewhere and no row of their own would otherwise pass the manager check
    and read and write a policy keyed on their own workspace id."""
    db = isolated_app_database
    _seed(db)
    headers = _private_owner(db)
    db.account_memberships.insert_one({"id": "am_solo_b", "user_id": "solo_owner", "account_id": B, "barn_id": B,
                                       "account_type": "facility", "source": "invite", "role": "rider",
                                       "role_status": "active", "membership_status": "active"})
    assert client.get("/api/pulse/visibility-policy", headers=headers).status_code == 404
    assert client.put("/api/pulse/visibility-policy", headers=headers, json={"mode": "community"}).status_code == 404
    assert client.get("/api/pulse/today", headers=headers).json()["scope"]["kind"] != "facility"
    assert db.barn_visibility_policies.count_documents({}) == 0


def test_an_ended_row_beside_a_current_row_for_the_same_barn_still_serves_the_member(client, isolated_app_database):
    """core/barn_staff_end.py ends a staff row while a person may keep another row for the same barn: the current row
    is the active context, so the ended one never locks them out."""
    db = isolated_app_database
    _seed(db)
    db.account_memberships.insert_many([
        {"id": "am_home_ended", "user_id": "mgr", "account_id": HOME, "barn_id": HOME, "account_type": "facility",
         "source": "invite", "role": "groom", "role_status": "active", "membership_status": "ended"},
        {"id": "am_home_now", "user_id": "mgr", "account_id": HOME, "barn_id": HOME, "account_type": "facility",
         "source": "invite", "role": "barn_manager", "role_status": "active", "membership_status": "active"},
    ])
    scope = client.get("/api/pulse/today", headers=_h("mgr")).json()["scope"]
    assert (scope["kind"], scope["barn_id"]) == ("facility", HOME)
    assert client.get("/api/pulse/visibility-policy", headers=_h("mgr")).status_code == 200
    wrote = client.put("/api/pulse/visibility-policy", headers=_h("mgr"), json={"mode": "community"})
    assert wrote.status_code == 200 and wrote.json()["barn_id"] == HOME, wrote.text


def test_writing_the_policy_while_naming_another_barn_is_not_found_and_writes_nothing(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    for who in ("mgr", "stranger"):
        wrote = client.put("/api/pulse/visibility-policy", headers=_h(who), params={"account_id": B},
                           json={"mode": "community"})
        assert (wrote.status_code, wrote.json()["detail"]) == (404, "Resource not found"), (who, wrote.text)
    assert db.barn_visibility_policies.count_documents({}) == 0
