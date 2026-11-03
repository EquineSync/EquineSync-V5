"""_name_withholding_helpers: a withheld name is still caught anywhere readable, but random ciphertext that
happens to contain the same letters is not a failure (3 Nov 2026, a gate failed on "...Bfs1MiaTqRj...")."""
import pytest

from _name_withholding_helpers import assert_name_withheld


def test_a_name_in_any_readable_field_is_caught():
    with pytest.raises(AssertionError):
        assert_name_withheld("Mia", [{"id": "j1", "draft_result": {"notes": ["Mia left the gate open"]}}], "jobs")
    with pytest.raises(AssertionError):
        assert_name_withheld("Mia", [{"inline_original": {"version": 1, "note": "Mia"}}], "sources")


def test_opaque_envelope_bytes_are_not_searched():
    sealed = {"version": 1, "job_id": None, "wrap_nonce": "x1MiaQ", "data_nonce": "MiaMia", "wrapped_key": "kMia",
              "ciphertext": None}  # no ciphertext, so nothing to open
    assert_name_withheld("Mia", [{"id": "s1", "inline_original": sealed, "receipt": {"nonce_b64": "Mia", "ciphertext_b64": "Mia"}}], "sources")
