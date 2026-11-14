"""Lead's ruling, 13 Nov 2026: a read that names an account is served only from the request's active barn.

The Build-Next-3C pilot reads (``GET /horses``, ``/horses/{id}``, ``/dashboard/summary``, ``/dashboard/barn-board``)
and the pulse (``/pulse/today``, ``/pulse/visibility-policy``) took ``?account_id=`` and chose that barn themselves from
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
         "/api/pulse/visibility-policy")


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
