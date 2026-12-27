"""Turning 18 (#1672): before accepting, a rider is told that accepting can end a guardian's access.

Approved by the product owner on 25 December 2026 (recorded on #2341, 8067059827): the billing-responsibility and
trainer-agreement acceptance screens show "If you accept, you'll be paying for yourself here. A guardian who pays
nothing for you here will lose their guardian access at this barn." The line is shown only when it is true of today's
code: IDENTITY_FEATURES names billing_takeover_ends_link, and the signed-in login is an adult rider with an active
guardian link at this barn. Real app and MongoDB, synthetic people only."""
from __future__ import annotations

import pytest

from core import billing_takeover as bt
from core.auth import create_token

BARN, OTHER_BARN = "barn_gan", "barn_gan_other"
RIDER, MUM = "rider_gan", "mum_gan"
PROFILE = "sp_gan"
URL = "/api/billing/guardian-access-notice"


@pytest.fixture
def world(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_many([{"id": BARN, "name": "North barn"}, {"id": OTHER_BARN, "name": "South barn"}])
    for uid, role, name in ((RIDER, "rider", "Robin Vale"), (MUM, "parent", "Morgan Vale")):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": name, "role": role,
                             "barn_id": BARN, "email_verified": True, "account_status": "active",
                             "role_status": "active", "minor_status": "adult"})
    db.student_profiles.insert_one({"id": PROFILE, "barn_id": BARN, "minor_status": "adult", "linked_user_id": RIDER,
                                    "display_name": "Robin"})
    db.guardian_links.insert_one({"id": "gl_gan", "barn_id": BARN, "student_profile_id": PROFILE,
                                  "guardian_user_id": MUM, "status": "active", "version": 1})
    return db


def _on(monkeypatch):
    monkeypatch.setenv(bt.ENV_VAR, bt.FEATURE)


def _shown(client, uid=RIDER, role="rider"):
    resp = client.get(URL, headers={"Authorization": f"Bearer {create_token(uid, role, BARN)}"})
    assert resp.status_code == 200, resp.text
    assert resp.headers.get("cache-control") == "no-store"
    return resp.json()


def test_an_adult_rider_with_an_active_guardian_link_here_is_shown_the_line(client, world, monkeypatch):
    _on(monkeypatch)
    assert _shown(client) == {"show": True}


def test_with_the_switch_off_the_line_is_not_shown(client, world):
    assert _shown(client) == {"show": False}


def test_a_parent_accepting_is_not_shown_the_line(client, world, monkeypatch):
    _on(monkeypatch)
    assert _shown(client, MUM, "parent") == {"show": False}


def test_a_link_at_another_barn_does_not_show_the_line(client, world, monkeypatch):
    _on(monkeypatch)
    world.guardian_links.update_one({"id": "gl_gan"}, {"$set": {"barn_id": OTHER_BARN}})
    assert _shown(client) == {"show": False}


def test_an_ended_link_does_not_show_the_line(client, world, monkeypatch):
    _on(monkeypatch)
    world.guardian_links.update_one({"id": "gl_gan"}, {"$set": {"status": "revoked"}})
    assert _shown(client) == {"show": False}


@pytest.mark.parametrize("status", ["minor_13_to_17", "unknown"])
def test_only_an_adult_rider_is_shown_the_line(client, world, monkeypatch, status):
    _on(monkeypatch)
    world.student_profiles.update_one({"id": PROFILE}, {"$set": {"minor_status": status}})
    assert _shown(client) == {"show": False}
