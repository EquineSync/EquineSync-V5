""".github/scripts/revoke_run_dev_cert.py: each TestFlight run revokes the development certificate it made, found by
serial number among the runner's signing identities, and nothing else (3 Nov 2026: two runs had left two behind)."""
import datetime
import hashlib
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import jwt
import yaml
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.x509.oid import NameOID

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("revoke_run_dev_cert", ROOT / ".github" / "scripts" / "revoke_run_dev_cert.py")
revoke_mod = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(revoke_mod)


def _cert(serial):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Apple Development: Created via API (TEAM)")])
    now = datetime.datetime(2026, 11, 3, tzinfo=datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(serial).not_valid_before(now).not_valid_after(now + datetime.timedelta(days=365))
            .sign(key, hashes.SHA256()))
    pem = cert.public_bytes(serialization.Encoding.PEM).decode()
    return pem, hashlib.sha1(cert.public_bytes(serialization.Encoding.DER)).hexdigest().upper()


def _key_file(path):
    key = ec.generate_private_key(ec.SECP256R1())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                       serialization.NoEncryption()))
    return key


def _row(cert_id, serial, kind="DEVELOPMENT", name="Apple Development: Created via API"):
    return {"id": cert_id, "attributes": {"serialNumber": serial, "certificateType": kind, "name": name,
                                          "displayName": "Created via API" if "Created via API" in name else name}}


def test_serials_and_fingerprints_are_read_from_the_der_without_any_library():
    (pem_a, sha_a), (pem_b, sha_b) = _cert(0x0ABC123), _cert(0x7F00FF00AA)
    # A serial whose top bit is set is DER-encoded with a leading zero byte; the longest allowed is 20 bytes.
    (pem_c, _), (pem_d, _) = _cert(0x80FFEE), _cert(int("1" + "0" * 39, 16))
    assert revoke_mod.certs_in(pem_a + "junk\n" + pem_b) == [("ABC123", sha_a), ("7F00FF00AA", sha_b)]
    assert revoke_mod.certs_in(pem_c + pem_d) == [("80FFEE", revoke_mod.certs_in(pem_c)[0][1]),
                                                  ("1" + "0" * 39, revoke_mod.certs_in(pem_d)[0][1])]
    assert revoke_mod.certs_in("") == []


def test_only_certificates_whose_private_key_is_on_the_runner_are_candidates():
    (held_pem, held_sha), (public_pem, _) = _cert(0xABC123), _cert(0xDEF456)
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        if args[1] == "find-identity":
            return SimpleNamespace(returncode=0, stdout=f'  1) {held_sha} "Apple Development: Created via API (T)"\n'
                                                        "     1 identities found\n")
        return SimpleNamespace(returncode=0, stdout=held_pem + public_pem)
    assert revoke_mod.keychain_serials(run) == (
        ["ABC123"], '1 signing identities, 2 "Created via API" certificates, 1 with their private key on this runner')
    assert calls == [["security", "find-identity", "-p", "codesigning"],
                     ["security", "find-certificate", "-a", "-c", "Created via API", "-p"]]

    def none_found(args, **kwargs):             # security exits non-zero when nothing matches the label
        return SimpleNamespace(returncode=0 if args[1] == "find-identity" else 44, stdout="")
    assert revoke_mod.keychain_serials(none_found)[0] == []

    def identities_unreadable(args, **kwargs):
        return SimpleNamespace(returncode=0 if args[1] == "find-certificate" else 1, stdout=held_pem)
    try:
        revoke_mod.keychain_serials(identities_unreadable)
        raise AssertionError("an unreadable identity list must not look like an empty one")
    except RuntimeError:
        pass


def test_only_one_api_made_development_certificate_with_that_serial_is_picked():
    assert revoke_mod.pick([_row("c1", "ABC123")], "ABC123") == "c1"
    assert revoke_mod.pick([_row("c1", "00abc123")], "ABC123") == "c1"            # padded or lower case
    assert revoke_mod.pick([_row("c1", "ABC123", kind="DISTRIBUTION")], "ABC123") is None
    assert revoke_mod.pick([_row("c1", "ABC123", name="Apple Development: Rian Ray")], "ABC123") is None
    assert revoke_mod.pick([_row("c1", "ABC123"), _row("c2", "0ABC123")], "ABC123") is None
    assert revoke_mod.pick([_row("c1", "DEF456")], "ABC123") is None
    assert revoke_mod.pick([], "ABC123") is None


def test_the_team_list_is_read_once_matched_locally_and_only_what_was_picked_is_deleted():
    calls = []
    page2 = "https://api.appstoreconnect.apple.com/v1/certificates?cursor=2"

    def call(method, url, bearer):
        calls.append((method, url))
        if method == "GET" and url == page2:
            return 200, {"data": [_row("c2", "DEF456", kind="DISTRIBUTION"), _row("c3", "0999999")]}
        if method == "GET":
            return 200, {"data": [_row("c1", "00ABC123")], "links": {"next": page2}}
        return 204, {}
    lines = revoke_mod.revoke(["ABC123", "DEF456", "999999"], "token", call)
    assert [m for m, _ in calls] == ["GET", "GET", "DELETE", "DELETE"]
    assert "filter[certificateType]=DEVELOPMENT,IOS_DEVELOPMENT" in calls[0][1] and "serialNumber]=" not in calls[0][1]
    assert [u.rsplit("/", 1)[1] for m, u in calls if m == "DELETE"] == ["c1", "c3"]
    assert lines == ["…ABC123: revoked", "…DEF456: not one API-made development certificate; left in place",
                     "…999999: revoked"]


def test_a_failed_list_or_revoke_is_reported_not_raised():
    assert revoke_mod.revoke(["ABC123"], "t", lambda m, u, b: (401, {})) == [
        "…ABC123: not checked (App Store Connect answered 401); left in place"]
    assert revoke_mod.revoke(["ABC123"], "t", lambda m, u, b: (0, {})) == [
        "…ABC123: not checked (App Store Connect answered 0); left in place"]
    endless = lambda m, u, b: (200, {"data": [], "links": {"next": revoke_mod.API + "?cursor=again"}})
    assert revoke_mod.revoke(["ABC123"], "t", endless) == ["…ABC123: not checked (unexpected paging); left in place"]
    elsewhere = []

    def foreign_next(method, url, bearer):
        elsewhere.append(url)
        return 200, {"data": [], "links": {"next": "https://example.com/v1/certificates?cursor=2"}}
    assert revoke_mod.revoke(["ABC123"], "t", foreign_next) == ["…ABC123: not checked (unexpected paging); left in place"]
    assert len(elsewhere) == 1                   # the token never goes to a host the response names
    refused = lambda m, u, b: (200, {"data": [_row("c1", "ABC123")]}) if m == "GET" else (409, {})
    assert revoke_mod.revoke(["ABC123"], "t", refused) == ["…ABC123: revoke answered 409; left in place"]


def test_the_token_is_a_short_lived_es256_token_signed_by_openssl(tmp_path):
    key = _key_file(tmp_path / "AuthKey_TESTKEY123.p8")
    token = revoke_mod.token(str(tmp_path / "AuthKey_TESTKEY123.p8"), "TESTKEY123", "issuer-1", now=1_793_700_000)
    assert jwt.get_unverified_header(token) == {"alg": "ES256", "kid": "TESTKEY123", "typ": "JWT"}
    claims = jwt.decode(token, key.public_key(), algorithms=["ES256"], audience="appstoreconnect-v1",
                        options={"verify_exp": False})
    assert claims == {"iss": "issuer-1", "iat": 1_793_700_000, "exp": 1_793_700_600, "aud": "appstoreconnect-v1"}


def test_short_and_sign_padded_signature_halves_become_32_bytes_each():
    for r, s in ((1, 2), (2 ** 255, 2 ** 256 - 1), (2 ** 248 - 1, 2 ** 255 + 7)):
        assert revoke_mod._raw_signature(encode_dss_signature(r, s)) == r.to_bytes(32, "big") + s.to_bytes(32, "big")


def test_main_signs_with_the_key_file_the_workflow_wrote(tmp_path, monkeypatch, capsys):
    key = _key_file(tmp_path / "asc" / "AuthKey_K1.p8")
    seen = {}

    def fake_revoke(serials, bearer):
        seen["claims"] = jwt.decode(bearer, key.public_key(), algorithms=["ES256"], audience="appstoreconnect-v1")
        return [f"…{s[-6:]}: revoked" for s in serials]
    monkeypatch.setattr(revoke_mod, "keychain_serials", lambda: (["ABC123"], "counts"))
    monkeypatch.setattr(revoke_mod, "revoke", fake_revoke)
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    monkeypatch.setenv("ASC_KEY_ID", "K1")
    monkeypatch.setenv("ASC_ISSUER_ID", "issuer-1")
    assert revoke_mod.main() == 0
    assert seen["claims"]["iss"] == "issuer-1"
    assert capsys.readouterr().out == "counts\n…ABC123: revoked\n"


def test_any_problem_warns_without_a_traceback_or_an_environment_value(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(revoke_mod, "keychain_serials", lambda: (["ABC123"], "counts"))
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))                      # no key file there
    monkeypatch.setenv("ASC_KEY_ID", "KEY-ID-VALUE")
    monkeypatch.setenv("ASC_ISSUER_ID", "ISSUER-VALUE")
    assert revoke_mod.main() == 0
    out = capsys.readouterr().out
    assert out.startswith("counts\nstopped before revoking (RuntimeError); left in place\n::warning::")
    assert "KEY-ID-VALUE" not in out and "ISSUER-VALUE" not in out and str(tmp_path) not in out


def test_no_certificate_after_a_failed_archive_means_nothing_is_called(monkeypatch, capsys):
    monkeypatch.setattr(revoke_mod, "keychain_serials", lambda: ([], "counts"))
    monkeypatch.setenv("ARCHIVE_OUTCOME", "failure")
    monkeypatch.delenv("ASC_KEY_ID", raising=False)
    assert revoke_mod.main() == 0
    assert capsys.readouterr().out == "counts\nno API-made development certificate on this runner; nothing to revoke\n"


def test_no_certificate_after_a_successful_archive_warns_instead_of_passing_quietly(monkeypatch, capsys):
    monkeypatch.setattr(revoke_mod, "keychain_serials", lambda: ([], "counts"))
    monkeypatch.setenv("ARCHIVE_OUTCOME", "success")
    monkeypatch.delenv("ASC_KEY_ID", raising=False)
    assert revoke_mod.main() == 0
    out = capsys.readouterr().out.splitlines()
    assert out[1] == "the archive succeeded but no API-made development certificate was found; nothing revoked"
    assert out[2].startswith("::warning::")


def test_an_unreadable_identity_list_warns(monkeypatch, capsys):
    def fail():
        raise RuntimeError("security find-identity failed")
    monkeypatch.setattr(revoke_mod, "keychain_serials", fail)
    assert revoke_mod.main() == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "stopped before revoking (RuntimeError); left in place" and out[1].startswith("::warning::")


def test_the_workflow_revokes_after_the_upload_and_before_the_key_file_is_removed():
    steps = yaml.safe_load((ROOT / ".github" / "workflows" / "ios-testflight.yml").read_text())["jobs"]["testflight"]["steps"]
    names = [s.get("name") for s in steps]
    revoke_step = steps[names.index("Revoke this run's development certificate")]
    assert names.index("Upload to TestFlight") < names.index("Revoke this run's development certificate") \
        < names.index("Remove the private files")
    assert steps[names.index("Archive")]["id"] == "archive"
    assert revoke_step["if"] == "${{ always() && steps.archive.outcome != 'skipped' }}"
    assert revoke_step["continue-on-error"] is True
    assert revoke_step["run"].strip() == "python3 -I .github/scripts/revoke_run_dev_cert.py"   # nothing installed
    assert revoke_step["env"] == {"ASC_KEY_ID": "${{ secrets.ASC_API_KEY_ID }}",
                                  "ASC_ISSUER_ID": "${{ secrets.ASC_API_ISSUER_ID }}",
                                  "ARCHIVE_OUTCOME": "${{ steps.archive.outcome }}"}
    writer = next(s for s in steps if 'base64 --decode > "$RUNNER_TEMP/asc/AuthKey_$ASC_KEY_ID.p8"' in s.get("run", ""))
    assert writer["env"]["ASC_KEY_ID"] == revoke_step["env"]["ASC_KEY_ID"]
