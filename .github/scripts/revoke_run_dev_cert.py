"""Revoke the development certificate this TestFlight run made, and only that one.

Xcode signs the archive with a development certificate. On a fresh GitHub runner it has none with a private key,
so it creates one through the API key on every run (shown in the developer portal as "Created via API"), and the
private key leaves with the runner. Left alone these pile up until Apple's per-team limit stops new runs. The
upload is signed with Apple's cloud-managed distribution certificate, which this never touches.

The certificate is found by its serial number in this runner's keychain, and is revoked only when App Store
Connect lists exactly one certificate with that serial, of a development type, named "Created via API". Nothing
else is ever revoked. Run from .github/workflows/ios-testflight.yml with ASC_KEY_ID, ASC_ISSUER_ID and the key file;
it prints no key, token or id.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from typing import Iterable, List, Optional

API = "https://api.appstoreconnect.apple.com/v1/certificates"
MARK = "Created via API"
DEVELOPMENT_TYPES = {"DEVELOPMENT", "IOS_DEVELOPMENT"}


def serials_in(pem_text: str) -> List[str]:
    """Upper-case hex serial numbers (no leading zeros) of every certificate in a PEM bundle."""
    from cryptography import x509
    serials = []
    for block in pem_text.split("-----END CERTIFICATE-----"):
        start = block.find("-----BEGIN CERTIFICATE-----")
        if start < 0:
            continue
        pem = block[start:] + "-----END CERTIFICATE-----\n"
        serials.append(format(x509.load_pem_x509_certificate(pem.encode()).serial_number, "X"))
    return serials


def keychain_serials() -> List[str]:
    """Serials of the API-made development certificates in this runner's keychains."""
    out = subprocess.run(["security", "find-certificate", "-a", "-c", MARK, "-p"], capture_output=True, text=True)
    return serials_in(out.stdout) if out.returncode == 0 else []


def token(key_path: str, key_id: str, issuer: str, now: Optional[int] = None) -> str:
    import jwt
    now = int(now if now is not None else time.time())
    with open(key_path) as fh:
        key = fh.read()
    return jwt.encode({"iss": issuer, "iat": now, "exp": now + 600, "aud": "appstoreconnect-v1"}, key,
                      algorithm="ES256", headers={"kid": key_id, "typ": "JWT"})


def pick(listing: dict, serial: str) -> Optional[str]:
    """The id of the one development certificate named "Created via API" with this serial, or None."""
    rows = [r for r in listing.get("data") or []
            if (r.get("attributes") or {}).get("serialNumber", "").upper().lstrip("0") == serial.upper().lstrip("0")]
    if len(rows) != 1:
        return None
    attrs = rows[0].get("attributes") or {}
    names = " ".join(str(attrs.get(k) or "") for k in ("name", "displayName"))
    if attrs.get("certificateType") not in DEVELOPMENT_TYPES or MARK not in names:
        return None
    return rows[0].get("id")


def _call(method: str, url: str, bearer: str) -> tuple[int, dict]:
    req = urllib.request.Request(url, method=method, headers={"Authorization": f"Bearer {bearer}"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = resp.read()
            return resp.status, (json.loads(body) if body else {})
    except urllib.error.HTTPError as exc:
        return exc.code, {}


def revoke(serials: Iterable[str], bearer: str, call=_call) -> List[str]:
    """Revoke each matching certificate; return one line per serial, naming only its last six characters."""
    lines = []
    for serial in serials:
        fields = "certificateType,serialNumber,name,displayName,expirationDate"
        status, listing = call("GET", f"{API}?filter[serialNumber]={serial}&fields[certificates]={fields}", bearer)
        tail = serial[-6:]
        if status != 200:
            lines.append(f"…{tail}: not checked (App Store Connect answered {status}); left in place")
            continue
        cert_id = pick(listing, serial)
        if cert_id is None:
            lines.append(f"…{tail}: not one API-made development certificate; left in place")
            continue
        status, _ = call("DELETE", f"{API}/{cert_id}", bearer)
        lines.append(f"…{tail}: revoked" if status in (200, 204) else f"…{tail}: revoke answered {status}; left in place")
    return lines


def main() -> int:
    serials = keychain_serials()
    if not serials:
        print("no API-made development certificate on this runner; nothing to revoke")
        return 0
    key_id, issuer = os.environ["ASC_KEY_ID"], os.environ["ASC_ISSUER_ID"]
    key_path = os.path.join(os.environ["RUNNER_TEMP"], "asc", f"AuthKey_{key_id}.p8")
    lines = revoke(serials, token(key_path, key_id, issuer))
    for line in lines:
        print(line)
    if any("revoked" not in line for line in lines):
        print("::warning::a development certificate made by this run is still active; revoke it in the developer portal")
    return 0


if __name__ == "__main__":
    sys.exit(main())
