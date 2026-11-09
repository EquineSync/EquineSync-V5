"""Checking that a withheld name appears nowhere in stored rows, without false failures from ciphertext.

A short name such as "Mia" can occur by chance inside random base64 (3 Nov 2026: "...Bfs1MiaTqRj..." in a
sealed source failed an unrelated PR's gate). So the opaque byte fields of a sealed original source are left out
of the text search, and each sealed source is opened and its plaintext checked instead.
"""
from core.ai_original_sources import _open

# The random-byte fields of core/ai_original_sources.seal's envelope (row["inline_original"]); only these, only as strings.
SEALED_BYTES = {"ciphertext", "wrap_nonce", "data_nonce", "wrapped_key"}


def _searchable(row):
    envelope = row.get("inline_original") if isinstance(row, dict) else None
    if not isinstance(envelope, dict):
        return row
    kept = {key: value for key, value in envelope.items() if not (key in SEALED_BYTES and isinstance(value, str))}
    return {**row, "inline_original": kept}


def assert_name_withheld(name, rows, label=""):
    """No stored value names `name`, and no sealed original source decrypts to text that does."""
    rows = list(rows)
    assert name not in str([_searchable(row) for row in rows]), label
    for row in rows:
        envelope = row.get("inline_original") if isinstance(row, dict) else None
        if isinstance(envelope, dict) and envelope.get("ciphertext"):
            assert name not in _open(row, envelope.get("job_id")), f"{label}: sealed source"
