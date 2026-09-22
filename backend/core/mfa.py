"""G1 WS-E identity (ES-FEAT-IDENTITY-004): a second factor on sign-in.

Time-based one-time passwords (RFC 6238, 30-second steps, six digits) with
any authenticator app, plus eight single-use recovery codes. No new
dependency: HMAC-SHA1 over the time counter, as the RFC specifies. The
secret is stored on the user row; recovery codes are stored hashed.
Passkeys (WebAuthn) are not in this build; the row's launch need, a second
factor for staff and owner accounts, is met by the authenticator app.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
from typing import List, Optional, Tuple

STEP_SECONDS = 30
DIGITS = 6
WINDOW = 1  # accept the previous and next step for clock drift
RECOVERY_CODES = 8


def generate_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def _key(secret: str) -> bytes:
    padded = secret.strip().replace(" ", "").upper()
    padded += "=" * (-len(padded) % 8)
    return base64.b32decode(padded, casefold=True)


def totp_at(secret: str, counter: int) -> str:
    digest = hmac.new(_key(secret), struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF) % (10 ** DIGITS)
    return str(code).zfill(DIGITS)


def totp_now(secret: str, now: Optional[float] = None) -> str:
    return totp_at(secret, int((now or time.time()) // STEP_SECONDS))


def verify_totp(secret: str, code: str, now: Optional[float] = None, window: int = WINDOW) -> bool:
    code = (code or "").strip().replace(" ", "")
    if not code.isdigit() or len(code) != DIGITS or not secret:
        return False
    counter = int((now or time.time()) // STEP_SECONDS)
    return any(hmac.compare_digest(totp_at(secret, counter + delta), code) for delta in range(-window, window + 1))


def otpauth_uri(email: str, secret: str, issuer: str = "EquineSync") -> str:
    from urllib.parse import quote
    return f"otpauth://totp/{quote(issuer)}:{quote(email)}?secret={secret}&issuer={quote(issuer)}&algorithm=SHA1&digits={DIGITS}&period={STEP_SECONDS}"


def new_recovery_codes() -> Tuple[List[str], List[str]]:
    """(plain codes shown once, sha256 hashes stored)."""
    plain = ["-".join(secrets.token_hex(2) for _ in range(3)) for _ in range(RECOVERY_CODES)]
    return plain, [hash_recovery(c) for c in plain]


def hash_recovery(code: str) -> str:
    return hashlib.sha256((code or "").strip().lower().replace(" ", "").encode("utf-8")).hexdigest()


def consume_recovery(hashes: List[str], code: str) -> Optional[List[str]]:
    """The remaining hashes if `code` matched one, else None."""
    h = hash_recovery(code)
    if h not in (hashes or []):
        return None
    return [x for x in hashes if x != h]
