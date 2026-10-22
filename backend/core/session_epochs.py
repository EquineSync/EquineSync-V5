"""Private, strictly typed session provenance shared by supported issuers.

Missing fields alone retain the specified legacy compatibility. A reset marker
never disappears when later logout/MFA operations advance the session epoch.
This module has no database, configuration or provider side effects.
"""

MAX_EPOCH = (1 << 63) - 1
RESET_MARKER = "password_reset_session_version"


def epoch(value):
    # BSON Int64 is an int subclass; bool is not an admitted integer epoch.
    if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= MAX_EPOCH:
        raise ValueError("Session unavailable")
    return int(value)


def user_epoch(user):
    current = epoch(user["session_version"]) if "session_version" in user else 0
    if RESET_MARKER in user and epoch(user[RESET_MARKER]) > current:
        raise ValueError("Session unavailable")
    return current


def proof_epoch(user, proof, field="session_version"):
    """Return the authenticated snapshot epoch, never a later user's epoch.

    Legacy missing-epoch refresh/challenge/device/reset proofs are admitted
    only before the first reset marker. Explicit malformed values never fall
    back to that path. Callers retain this result across subsequent awaits.
    """
    current = user_epoch(user)
    if field not in proof:
        if RESET_MARKER in user:
            raise ValueError("Session unavailable")
        return current
    if epoch(proof[field]) != current:
        raise ValueError("Session unavailable")
    return current


def epoch_query(user):
    """Compare against the original snapshot, including real field absence."""
    user_epoch(user)
    return {key: user[key] if key in user else {"$exists": False}
            for key in ("session_version", RESET_MARKER)}


def access_revoked(user, payload):
    try:
        # MFA challenges and remembered devices are not bearer credentials.
        # Existing access JWTs have no purpose; future explicit access is safe.
        if "purpose" in payload and payload["purpose"] != "access":
            return True
        current = user_epoch(user)
        supplied = epoch(payload["sv"]) if "sv" in payload else 0
        return supplied != current
    except (ValueError, TypeError):
        return True
