"""FF-27-R002: the directory's credential badge shows only credentials a platform reviewer checked (the founder,
24 Dec 2026: "The badge shows only reviewed credentials"). Each search result carries ``reviewed_credentials``, from
core/provider_credentials.py's own effective status. Real application, normal JWT, test DB; every credential is made
through the provider's claim and the reviewer's decision routes. The seed and helpers are test_provider_directory.py's."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from core import provider_credentials as pc
from tests.test_provider_directory import ADMIN, VET, VET2, h, publish, search, seed, step_ups  # noqa: F401

CLAIM = {"kind": "veterinary_license", "credential_label": "Veterinary licence", "issuer": "Synthetic State Board",
         "jurisdiction": "us-ky", "license_number": "SYN-0001", "claimed_expires_at": "2030-12-31"}
VERIFY = {"source": "https://board.example.invalid/lookup (synthetic)", "identity_match": True,
          "authority_status_seen": "Active", "evidence_note": "Synthetic rehearsal record"}
EXPIRES = (datetime.now(timezone.utc) + timedelta(days=365)).isoformat()


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "directory,credentials")


def claim(client, uid=VET, **over):
    r = client.post("/api/service-provider/credentials", headers=h(uid), json={**CLAIM, **over})
    assert r.status_code in (200, 201), r.text
    return r.json()["id"]


def decide(client, cid, action, revision, **extra):
    r = client.post(f"/api/admin/provider-credentials/{cid}/decision", headers=h(ADMIN),
                    json={"action": action, "expected_revision": revision, **extra})
    assert r.status_code == 200, r.text
    return r.json()


def badges(client, uid=VET):
    by_name = {"pd-vet": "Bluegrass Equine Vet", "pd-vet2": "Second Vet"}
    rows = [row for row in search(client).json()["items"] if row["display_name"] == by_name[uid]]
    assert len(rows) == 1
    return rows[0]["reviewed_credentials"]


def test_a_claim_never_shows_and_the_reviewed_credential_shows_without_its_number_or_evidence(
        client, isolated_app_database, on, step_ups):
    seed(isolated_app_database)
    publish(client)
    cid = claim(client)
    assert badges(client) == []                     # claimed, waiting for review: never a badge
    decide(client, cid, "verify", 0, expires_at=EXPIRES, **VERIFY)
    # The jurisdiction as the credential stores it: routes/provider_credentials.py upper-cases it at the claim.
    assert badges(client) == [{"kind": "veterinary_license", "label": "Veterinary licence", "jurisdiction": "US-KY",
                               "restricted": False, "expires_at": EXPIRES}]
    text = json.dumps(search(client).json())
    for secret in ("SYN-0001", "Synthetic State Board", "board.example.invalid", "Synthetic rehearsal record", ADMIN):
        assert secret not in text


def test_a_restricted_credential_is_marked_and_an_adverse_one_loses_its_badge(client, isolated_app_database, on,
                                                                              step_ups):
    seed(isolated_app_database)
    publish(client)
    cid = claim(client)
    decide(client, cid, "verify", 0, expires_at=EXPIRES, **VERIFY)
    decide(client, cid, "restrict", 1, restrictions=["No controlled substances"], reason="Board order")
    assert [b["restricted"] for b in badges(client)] == [True]
    decide(client, cid, "suspend", 2, reason="Board suspension")
    assert badges(client) == []
    decide(client, cid, "reinstate", 3, reason="Reinstated", expires_at=EXPIRES, **VERIFY)
    assert [b["restricted"] for b in badges(client)] == [True]
    decide(client, cid, "revoke", 4, reason="Board revocation")
    assert badges(client) == []


def test_an_expired_credential_loses_its_badge(client, isolated_app_database, on, step_ups, monkeypatch):
    seed(isolated_app_database)
    publish(client)
    decide(client, claim(client), "verify", 0, expires_at=EXPIRES, **VERIFY)
    assert len(badges(client)) == 1
    later = datetime.now(timezone.utc) + timedelta(days=400)
    monkeypatch.setattr(pc, "now_utc", lambda: later)
    assert badges(client) == []                     # no grace period (D-V10)


def test_each_listing_shows_only_its_own_providers_credentials(client, isolated_app_database, on, step_ups):
    seed(isolated_app_database)
    publish(client)
    publish(client, VET2, name="Second Vet")
    decide(client, claim(client), "verify", 0, expires_at=EXPIRES, **VERIFY)
    claim(client, VET2, license_number="SYN-0002")              # VET2's claim is not reviewed
    assert len(badges(client)) == 1 and badges(client, VET2) == []


def test_no_badge_shows_while_credentials_are_off(client, isolated_app_database, on, step_ups, monkeypatch):
    seed(isolated_app_database)
    publish(client)
    decide(client, claim(client), "verify", 0, expires_at=EXPIRES, **VERIFY)
    monkeypatch.setenv("PROVIDER_FEATURES", "directory")
    assert badges(client) == []
