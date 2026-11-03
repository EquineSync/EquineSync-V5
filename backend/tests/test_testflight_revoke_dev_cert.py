""".github/scripts/revoke_run_dev_cert.py: each TestFlight run revokes the development certificate it made, found by
serial number in the runner's keychain, and nothing else (3 Nov 2026: two runs had left two behind)."""
import datetime
import importlib.util
from pathlib import Path

import jwt
import yaml
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("revoke_run_dev_cert", ROOT / ".github" / "scripts" / "revoke_run_dev_cert.py")
revoke_mod = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(revoke_mod)


def _cert_pem(serial):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Apple Development: Created via API (TEAM)")])
    now = datetime.datetime(2026, 11, 3, tzinfo=datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(serial).not_valid_before(now).not_valid_after(now + datetime.timedelta(days=365))
            .sign(key, hashes.SHA256()))
    return cert.public_bytes(serialization.Encoding.PEM).decode()


def _row(cert_id, serial, kind="DEVELOPMENT", name="Apple Development: Created via API"):
    return {"id": cert_id, "attributes": {"serialNumber": serial, "certificateType": kind, "name": name,
                                          "displayName": "Created via API" if "Created via API" in name else name}}


def test_every_certificate_in_the_keychain_bundle_is_read_by_serial():
    bundle = _cert_pem(0x0ABC123) + _cert_pem(0x7F00FF00AA)
    assert revoke_mod.serials_in(bundle) == ["ABC123", "7F00FF00AA"]
    assert revoke_mod.serials_in("") == []


def test_only_one_api_made_development_certificate_with_that_serial_is_picked():
    assert revoke_mod.pick({"data": [_row("c1", "ABC123")]}, "ABC123") == "c1"
    assert revoke_mod.pick({"data": [_row("c1", "00ABC123")]}, "ABC123") == "c1"            # leading zeros
    assert revoke_mod.pick({"data": [_row("c1", "ABC123", kind="DISTRIBUTION")]}, "ABC123") is None
    assert revoke_mod.pick({"data": [_row("c1", "ABC123", name="Apple Development: Rian Ray")]}, "ABC123") is None
    assert revoke_mod.pick({"data": [_row("c1", "ABC123"), _row("c2", "ABC123")]}, "ABC123") is None
    assert revoke_mod.pick({"data": [_row("c1", "DEF456")]}, "ABC123") is None
    assert revoke_mod.pick({"data": []}, "ABC123") is None


def test_revoke_deletes_only_what_it_picked_and_reports_the_rest():
    calls = []

    def call(method, url, bearer):
        calls.append((method, url))
        if method == "GET" and "ABC123" in url:
            return 200, {"data": [_row("c1", "ABC123")]}
        if method == "GET" and "DEF456" in url:
            return 200, {"data": [_row("c2", "DEF456", kind="DISTRIBUTION")]}
        if method == "GET":
            return 401, {}
        return 204, {}
    lines = revoke_mod.revoke(["ABC123", "DEF456", "999999"], "token", call)
    assert [m for m, _ in calls] == ["GET", "DELETE", "GET", "GET"]
    assert calls[1][1].endswith("/v1/certificates/c1")
    assert lines == ["…ABC123: revoked", "…DEF456: not one API-made development certificate; left in place",
                     "…999999: not checked (App Store Connect answered 401); left in place"]


def test_a_refused_revoke_is_reported_not_raised():
    def call(method, url, bearer):
        return (200, {"data": [_row("c1", "ABC123")]}) if method == "GET" else (409, {})
    assert revoke_mod.revoke(["ABC123"], "token", call) == ["…ABC123: revoke answered 409; left in place"]


def test_the_token_is_a_short_lived_es256_token_for_the_api(tmp_path):
    key = ec.generate_private_key(ec.SECP256R1())
    path = tmp_path / "AuthKey_TESTKEY123.p8"
    path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                       serialization.NoEncryption()))
    token = revoke_mod.token(str(path), "TESTKEY123", "issuer-1", now=1_793_700_000)
    assert jwt.get_unverified_header(token) == {"alg": "ES256", "kid": "TESTKEY123", "typ": "JWT"}
    claims = jwt.decode(token, key.public_key(), algorithms=["ES256"], audience="appstoreconnect-v1",
                        options={"verify_exp": False})
    assert claims == {"iss": "issuer-1", "iat": 1_793_700_000, "exp": 1_793_700_600, "aud": "appstoreconnect-v1"}


def test_no_certificate_on_the_runner_means_nothing_is_called(monkeypatch, capsys):
    monkeypatch.setattr(revoke_mod, "keychain_serials", lambda: [])
    monkeypatch.delenv("ASC_KEY_ID", raising=False)
    assert revoke_mod.main() == 0
    assert "nothing to revoke" in capsys.readouterr().out


def test_the_workflow_revokes_after_the_upload_and_before_the_key_file_is_removed():
    steps = yaml.safe_load((ROOT / ".github" / "workflows" / "ios-testflight.yml").read_text())["jobs"]["testflight"]["steps"]
    names = [s.get("name") for s in steps]
    revoke_step = steps[names.index("Revoke this run's development certificate")]
    assert names.index("Upload to TestFlight") < names.index("Revoke this run's development certificate") \
        < names.index("Remove the private files")
    assert steps[names.index("Archive")]["id"] == "archive"
    assert revoke_step["if"] == "${{ always() && steps.archive.outcome != 'skipped' }}"
    assert revoke_step["continue-on-error"] is True
    assert ".github/scripts/revoke_run_dev_cert.py" in revoke_step["run"]
    assert '"PyJWT==2.12.1" "cryptography==48.0.1"' in revoke_step["run"]
