"""Revoke the development certificate this TestFlight run made, and only that one.

Xcode signs the archive with a development certificate. On a fresh GitHub runner it has none with a private key,
so it creates one through the API key on every run (shown in the developer portal as "Created via API"), and the
private key leaves with the runner. Left alone these pile up until Apple's per-team limit stops new runs. The
upload is signed with Apple's cloud-managed distribution certificate, which this never touches.

Only certificates whose private key is in this runner's keychain count (a signing identity), so the candidates are
what this run created. Each is revoked only when App Store Connect lists exactly one development certificate with
its serial, named "Created via API". Nothing else is ever revoked. Run from .github/workflows/ios-testflight.yml
with ASC_KEY_ID, ASC_ISSUER_ID and the key file; it prints no key, token or id. Standard library plus the
runner's openssl only, so nothing is downloaded while the key file is on disk.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import http.client
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from typing import Iterable, List, Optional, Tuple

API = "https://api.appstoreconnect.apple.com/v1/certificates"
MARK = "Created via API"
DEVELOPMENT_TYPES = ("DEVELOPMENT", "IOS_DEVELOPMENT")
MAX_PAGES = 10


def _der_len(der: bytes, i: int) -> Tuple[int, int]:
    """(length, index of the first content byte) for the DER length starting at i."""
    first = der[i]
    if first < 0x80:
        return first, i + 1
    n = first & 0x7F
    return int.from_bytes(der[i + 1:i + 1 + n], "big"), i + 1 + n


def _serial_of(der: bytes) -> int:
    """The serial number of an X.509 certificate: Certificate > TBSCertificate > [0] version? > INTEGER."""
    if der[0] != 0x30:
        raise ValueError("not a certificate")
    _, i = _der_len(der, 1)
    if der[i] != 0x30:
        raise ValueError("not a certificate")
    _, i = _der_len(der, i + 1)
    if der[i] == 0xA0:
        length, start = _der_len(der, i + 1)
        i = start + length
    if der[i] != 0x02:
        raise ValueError("no serial number")
    length, start = _der_len(der, i + 1)
    return int.from_bytes(der[start:start + length], "big")


def certs_in(pem_text: str) -> List[Tuple[str, str]]:
    """(upper-case hex serial without leading zeros, upper-case SHA-1 of the DER) for each certificate in a PEM bundle."""
    out = []
    for body in re.findall(r"-----BEGIN CERTIFICATE-----(.*?)-----END CERTIFICATE-----", pem_text, re.S):
        der = base64.b64decode("".join(body.split()))
        out.append((format(_serial_of(der), "X"), hashlib.sha1(der).hexdigest().upper()))
    return out


def keychain_serials(run=subprocess.run) -> Tuple[List[str], str]:
    """Serials of the "Created via API" certificates whose private key is in this runner's keychains, and a line of
    counts (no values) saying what was looked at."""
    identities = run(["security", "find-identity", "-p", "codesigning"], capture_output=True, text=True)
    if identities.returncode != 0:
        raise RuntimeError("security find-identity failed")
    held = set(re.findall(r"\b([0-9A-F]{40})\b", identities.stdout))
    found = run(["security", "find-certificate", "-a", "-c", MARK, "-p"], capture_output=True, text=True)
    certs = certs_in(found.stdout) if found.returncode == 0 else []
    serials = [serial for serial, sha1 in certs if sha1 in held]
    counts = (f"{len(held)} signing identities, {len(certs)} \"{MARK}\" certificates, "
              f"{len(serials)} with their private key on this runner")
    return serials, counts


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _raw_signature(der: bytes) -> bytes:
    """An ECDSA DER signature (SEQUENCE of r, s) as the 64-byte r || s that ES256 uses."""
    _, i = _der_len(der, 1)
    parts = []
    for _ in range(2):
        length, start = _der_len(der, i + 1)
        parts.append(der[start:start + length].lstrip(b"\x00").rjust(32, b"\x00"))
        i = start + length
    return b"".join(parts)


def token(key_path: str, key_id: str, issuer: str, now: Optional[int] = None, run=subprocess.run) -> str:
    """A 10-minute ES256 token for the App Store Connect API, signed by openssl with the .p8 key."""
    now = int(now if now is not None else time.time())
    header = {"alg": "ES256", "kid": key_id, "typ": "JWT"}
    claims = {"iss": issuer, "iat": now, "exp": now + 600, "aud": "appstoreconnect-v1"}
    signing_input = ".".join(_b64(json.dumps(part, separators=(",", ":")).encode()) for part in (header, claims))
    signed = run(["openssl", "dgst", "-sha256", "-sign", key_path], input=signing_input.encode(), capture_output=True)
    if signed.returncode != 0 or not signed.stdout:
        raise RuntimeError("openssl could not sign the token")
    return f"{signing_input}.{_b64(_raw_signature(signed.stdout))}"


def _norm(serial: str) -> str:
    return str(serial or "").upper().lstrip("0")


def pick(rows: List[dict], serial: str) -> Optional[str]:
    """The id of the one development certificate named "Created via API" with this serial, or None."""
    rows = [r for r in rows if _norm((r.get("attributes") or {}).get("serialNumber")) == _norm(serial)]
    if len(rows) != 1:
        return None
    attrs = rows[0].get("attributes") or {}
    names = " ".join(str(attrs.get(k) or "") for k in ("name", "displayName"))
    if attrs.get("certificateType") not in DEVELOPMENT_TYPES or MARK not in names:
        return None
    return rows[0].get("id")


def _call(method: str, url: str, bearer: str) -> Tuple[int, dict]:
    """(HTTP status, JSON body); status 0 when App Store Connect could not be reached."""
    req = urllib.request.Request(url, method=method, headers={"Authorization": f"Bearer {bearer}"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = resp.read()
            return resp.status, (json.loads(body) if body else {})
    except urllib.error.HTTPError as exc:
        return exc.code, {}
    except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError):
        return 0, {}


def development_certificates(bearer: str, call=_call) -> Tuple[int, List[dict]]:
    """Every development certificate on the team, matched locally so serial formatting can't hide one."""
    fields = "certificateType,serialNumber,name,displayName"
    url = f"{API}?filter[certificateType]={','.join(DEVELOPMENT_TYPES)}&fields[certificates]={fields}&limit=200"
    rows: List[dict] = []
    for _ in range(MAX_PAGES):
        status, page = call("GET", url, bearer)
        if status != 200:
            return status, []
        rows.extend(page.get("data") or [])
        url = (page.get("links") or {}).get("next")
        if not url:
            return 200, rows
        if not str(url).startswith(API + "?"):
            return -1, []               # the token only ever goes to the certificates endpoint
    return -1, []


def revoke(serials: Iterable[str], bearer: str, call=_call) -> List[str]:
    """Revoke each matching certificate; return one line per serial, naming only its last six characters."""
    serials = list(serials)
    status, rows = development_certificates(bearer, call)
    if status != 200:
        why = "unexpected paging" if status == -1 else f"App Store Connect answered {status}"
        return [f"…{s[-6:]}: not checked ({why}); left in place" for s in serials]
    lines = []
    for serial in serials:
        tail = serial[-6:]
        cert_id = pick(rows, serial)
        if cert_id is None:
            lines.append(f"…{tail}: not one API-made development certificate; left in place")
            continue
        status, _ = call("DELETE", f"{API}/{cert_id}", bearer)
        lines.append(f"…{tail}: revoked" if status in (200, 204) else f"…{tail}: revoke answered {status}; left in place")
    return lines


def main() -> int:
    try:
        serials, counts = keychain_serials()
        print(counts)
        if not serials:
            if os.environ.get("ARCHIVE_OUTCOME") != "success":
                print("no API-made development certificate on this runner; nothing to revoke")
                return 0
            # On a fresh runner a successful archive always made one; finding none means an assumption here is wrong.
            lines = ["the archive succeeded but no API-made development certificate was found; nothing revoked"]
        else:
            key_id, issuer = os.environ["ASC_KEY_ID"], os.environ["ASC_ISSUER_ID"]
            key_path = os.path.join(os.environ["RUNNER_TEMP"], "asc", f"AuthKey_{key_id}.p8")
            lines = revoke(serials, token(key_path, key_id, issuer))
    except Exception as exc:  # never a traceback, and never any value from the environment
        lines = [f"stopped before revoking ({type(exc).__name__}); left in place"]
    for line in lines:
        print(line)
    if any(not line.endswith(": revoked") for line in lines):
        print("::warning::a certificate this run made may still be active; revoke any leftover "
              "\"Created via API\" development certificate in the developer portal")
    return 0


if __name__ == "__main__":
    sys.exit(main())
