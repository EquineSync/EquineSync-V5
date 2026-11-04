"""An age of infinity on a rider row is an age that can't be read, not a crash on the person's lessons page."""
from __future__ import annotations

import asyncio

import pytest

from core import rider_access

UNREADABLE = [float("inf"), float("-inf"), float("nan"), "abc", None]


@pytest.mark.parametrize("age", UNREADABLE, ids=str)
def test_the_stored_band_is_unknown(age):
    assert rider_access.minor_status_for_rider_fields(age, None) == "unknown"


@pytest.mark.parametrize("age", UNREADABLE, ids=str)
def test_it_isn_t_an_adult(age):
    assert rider_access.rider_is_adult({"age": age}) is False


@pytest.mark.parametrize("age", UNREADABLE, ids=str)
def test_it_isn_t_adult_on_every_record(age):
    assert asyncio.run(rider_access.adult_on_every_record(None, {"age": age})) is False


def test_a_readable_adult_age_still_reads_adult():
    assert rider_access.minor_status_for_rider_fields(30, None) == "adult"
    assert rider_access.rider_is_adult({"age": 30}) is True
    assert asyncio.run(rider_access.adult_on_every_record(None, {"age": 30})) is True
