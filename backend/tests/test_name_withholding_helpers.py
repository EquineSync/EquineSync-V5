"""_name_withholding_helpers: a withheld name is still caught anywhere readable and inside a sealed source, but
random ciphertext that happens to contain the same letters is not a failure (3 Nov 2026, a gate failed on
"...Bfs1MiaTqRj...")."""
import hashlib

import pytest

from _name_withholding_helpers import assert_name_withheld
from core.ai_original_sources import seal
from test_ai_care_checklists import environment  # noqa: F401  (autouse key setup)


def _sealed_source(text):
    raw = text.encode("utf-8")
    row = {"id": "src1", "barn_id": "barn", "user_id": "u1", "source_type": "voice_transcript", "mime_type": "text/plain",
           "status": "inline_ready", "byte_size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
    row["inline_original"] = seal(row, "job1", text)
    return row


def test_a_name_in_any_readable_field_is_caught():
    with pytest.raises(AssertionError):
        assert_name_withheld("Mia", [{"id": "j1", "draft_result": {"notes": ["Mia left the gate open"]}}], "jobs")
    with pytest.raises(AssertionError):  # an opaque-looking key outside a sealed envelope is still searched
        assert_name_withheld("Mia", [{"payload": {"ciphertext": "Mia Lowe"}}], "jobs")


def test_a_name_inside_a_sealed_source_is_caught_by_opening_it():
    with pytest.raises(AssertionError, match="sealed source"):
        assert_name_withheld("Mia", [_sealed_source("Mia left the arena gate open")], "sources")
    assert_name_withheld("Mia", [_sealed_source("the rider left the arena gate open")], "sources")


def test_the_sealed_envelope_bytes_themselves_are_not_searched(monkeypatch):
    import _name_withholding_helpers as helpers
    monkeypatch.setattr(helpers, "_open", lambda row, job_id: "the rider left the arena gate open")
    envelope = {"version": 1, "job_id": "job1", "ciphertext": "x1MiaQ", "wrap_nonce": "Mia", "data_nonce": "kMia", "wrapped_key": "Miaa"}
    assert_name_withheld("Mia", [{"id": "src1", "inline_original": envelope}], "sources")
    with pytest.raises(AssertionError):  # any other key in the envelope is still searched
        assert_name_withheld("Mia", [{"id": "src1", "inline_original": {**envelope, "note": "Mia"}}], "sources")
