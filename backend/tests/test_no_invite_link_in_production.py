"""Lead, 9 Nov 2026 (after #1251): in production no invite route hands its accept link to the inviter.

When mail isn't delivered (no API key, or the provider's sandbox refusing the address) the mailer reports
``dev: True``, and three routes then return ``dev_accept_url`` so a developer can open the invite. In production that
would let the inviter accept for the invitee without the invitee's inbox. It holds outside production, where it is the
dev and staging path the lead kept. Real app and Mongo; no mail is sent (the key is blanked, so the mailer only logs).
"""
from __future__ import annotations

import pytest

from test_c103_minor_owner_writes import BARN, _headers, _seed

MANAGER = _headers("manager", "barn_manager")


@pytest.fixture(autouse=True)
def _no_mail(monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "")   # the mailer logs instead of sending, and says dev: True


def _invite(client):
    return client.post("/api/invites", headers=MANAGER,
                       json={"email": "invitee@example.com", "role": "horse_owner", "barn_id": BARN})


def _guardian_invite(client):
    return client.post("/api/student-profiles/stu_minor/guardian-invites", headers=MANAGER,
                       json={"email": "parent-invitee@example.com", "relationship": "parent"})


@pytest.mark.parametrize("env,shown", [("production", False), ("test", True)])
def test_the_accept_link_is_never_returned_in_production(client, isolated_app_database, monkeypatch, env, shown):
    db = isolated_app_database
    _seed(db, client)
    monkeypatch.setenv("APP_ENV", env)
    created = _invite(client)
    assert created.status_code in (200, 201), created.text
    assert ("dev_accept_url" in created.json()) is shown
    resent = client.post(f"/api/invites/{created.json()['id']}/resend", headers=MANAGER)
    assert resent.status_code in (200, 201), resent.text
    assert ("dev_accept_url" in resent.json()) is shown
    guardian = _guardian_invite(client)
    assert guardian.status_code in (200, 201), guardian.text
    assert ("dev_accept_url" in guardian.json()) is shown


def test_every_route_that_returns_the_link_checks_production():
    """A source scan: any route that returns dev_accept_url does so only outside production."""
    from pathlib import Path
    import re
    routes = Path(__file__).resolve().parents[1] / "routes"
    sites = []
    for path in routes.glob("*.py"):
        for line in path.read_text(encoding="utf-8").splitlines():
            if re.search(r"""\[["']dev_accept_url["']\]\s*=""", line):
                sites.append(path.name)
    assert sorted(sites) == ["invites.py", "invites.py", "owner_record_links.py", "student_guardians.py"], sites
    guarded = 0
    for name in set(sites):
        text = (routes / name).read_text(encoding="utf-8")
        for match in re.finditer(r"""if ([^\n]+?):[^\n]*\n\s+out\[["']dev_accept_url["']\] = """, text):
            assert "not is_production()" in match.group(1), (name, match.group(1))
            guarded += 1
    assert guarded == len(sites), "every site that returns the link sits under a production check"
