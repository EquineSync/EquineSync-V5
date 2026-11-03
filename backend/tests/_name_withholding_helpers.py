"""Checking that a withheld name appears nowhere in stored rows, without false failures from ciphertext.

A short name such as "Mia" can occur by chance inside random base64 (3 Nov 2026: "...Bfs1MiaTqRj..." in a
sealed source failed an unrelated PR's gate). So the opaque parts of an encryption envelope are left out of the
text search, and each sealed original source is opened and its plaintext checked instead.
"""
from core.ai_original_sources import _open

# Values that are random bytes by construction (core/ai_original_sources.seal and the recovery envelopes).
OPAQUE_KEYS = {"ciphertext", "wrap_nonce", "data_nonce", "wrapped_key", "nonce_b64", "ciphertext_b64"}


def _without_opaque(value):
    if isinstance(value, dict):
        return {key: _without_opaque(item) for key, item in value.items() if key not in OPAQUE_KEYS}
    if isinstance(value, (list, tuple)):
        return [_without_opaque(item) for item in value]
    return value


def assert_name_withheld(name, rows, label=""):
    """No stored value names `name`, and no sealed original source decrypts to text that does."""
    rows = list(rows)
    assert name not in str(_without_opaque(rows)), label
    for row in rows:
        envelope = row.get("inline_original") if isinstance(row, dict) else None
        if isinstance(envelope, dict) and envelope.get("ciphertext"):
            assert name not in _open(row, envelope.get("job_id")), f"{label}: sealed source"
