"""An import cell holding a number too large to be a whole number is a value that can't be read, not a failed import."""
from __future__ import annotations

import pytest

from core.onboarding_import_kinds import _maybe_int


@pytest.mark.parametrize("cell", ["inf", "-inf", "Infinity", "1e999", "nan", "abc", "", None, float("inf")], ids=str)
def test_a_cell_that_can_t_be_a_whole_number_reads_as_nothing(cell):
    assert _maybe_int(cell) is None


@pytest.mark.parametrize("cell, number", [("12", 12), ("12.7", 12), (30, 30), ("0", 0), ("-3", -3)], ids=str)
def test_a_readable_cell_still_reads(cell, number):
    assert _maybe_int(cell) == number
