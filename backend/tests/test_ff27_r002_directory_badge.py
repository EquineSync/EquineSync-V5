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


def test_a_verified_label_changes_only_by_a_new_claim_that_waits_for_review(
        client, isolated_app_database, on, step_ups, monkeypatch):
    """The badge reads "Reviewed: <label>", so its label must be words a reviewer saw: set at the claim and never edited
    after. Every write a verified credential takes leaves the label as reviewed. New words come only with a new claim
    of the number, which waits for review as the first did, and shows only once it is verified."""
    db = isolated_app_database
    seed(db)
    publish(client)
    cid = claim(client)
    decide(client, cid, "verify", 0, expires_at=EXPIRES, **VERIFY)
    new_words = {"credential_label": "Equine practice licence"}
    again = client.post("/api/service-provider/credentials", headers=h(VET), json={**CLAIM, **new_words})
    assert again.status_code == 409, again.text                      # one record per number
    answered = client.post(f"/api/service-provider/credentials/{cid}/answer", headers=h(VET),
                           json={"evidence": "A new board letter", **new_words})
    assert answered.status_code == 409, answered.text                # only a declined claim is answered
    decide(client, cid, "restrict", 1, restrictions=["No controlled substances"], reason="Board order", **new_words)
    assert db[pc.COLLECTION].find_one({"id": cid})["credential_label"] == "Veterinary licence"
    assert [b["label"] for b in badges(client)] == ["Veterinary licence"]
    assert "Equine practice licence" not in json.dumps(search(client).json())
    # Expired, the number is claimed again with new words: a new row, waiting for review, with no badge until verified.
    later = datetime.now(timezone.utc) + timedelta(days=400)
    monkeypatch.setattr(pc, "now_utc", lambda: later)
    renewal = claim(client, **new_words)
    assert db[pc.COLLECTION].find_one({"id": renewal})["status"] == pc.PENDING_REVIEW and badges(client) == []
    decide(client, renewal, "verify", 0, expires_at=(later + timedelta(days=365)).isoformat(), **VERIFY)
    assert [b["label"] for b in badges(client)] == ["Equine practice licence"]


def test_only_a_new_claim_writes_a_credential_label():
    """The same rule in the server's code: a credential's label is written only into the row a claim inserts, which
    starts as pending_review (core/provider_credentials.new_credential, called once by the claim route). No other dict
    names it except as a projection, no other call passes it, and nothing assigns or sets it into a row, so a later edit path
    can't put unreviewed words after "Reviewed:"."""
    import ast
    from pathlib import Path

    backend = Path(__file__).resolve().parents[1]
    found = []
    for path in sorted(backend.rglob("*.py")):
        if "tests" in path.relative_to(backend).parts:
            continue
        where = path.relative_to(backend).as_posix()
        for node in ast.walk(ast.parse(path.read_text(), filename=where)):
            if isinstance(node, ast.Dict):
                keys = {k.value: v for k, v in zip(node.keys, node.values) if isinstance(k, ast.Constant)}
                if "credential_label" in keys:
                    value, status = keys["credential_label"], keys.get("status")
                    projection = isinstance(value, ast.Constant) and value.value in (0, 1, True, False)
                    waits = status is not None and ast.unparse(status).endswith("PENDING_REVIEW")
                    found.append(("dict", where, projection or waits))
            elif isinstance(node, ast.Call):
                if any(kw.arg == "credential_label" for kw in node.keywords):
                    found.append(("call", where, ast.unparse(node.func).endswith("new_credential")))
                if (isinstance(node.func, ast.Attribute) and node.func.attr in ("setdefault", "__setitem__") and node.args
                        and isinstance(node.args[0], ast.Constant) and node.args[0].value == "credential_label"):
                    found.append(("set", where, False))
            elif isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for target in targets:
                    if (isinstance(target, ast.Subscript) and isinstance(target.slice, ast.Constant)
                            and target.slice.value == "credential_label"):
                        found.append(("assign", where, False))
    assert [f for f in found if not f[2]] == []
    # The scan sees the one real write, so it can't pass by finding nothing.
    assert ("dict", "core/provider_credentials.py", True) in found and ("call", "routes/provider_credentials.py", True) in found
