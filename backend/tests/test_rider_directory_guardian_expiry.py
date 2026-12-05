"""The ordinary rider directory checks a recorded guardian expiry at read time."""

import pytest

from test_rider_directory_authority import FUTURE, rows
from test_rider_profile import db


@pytest.mark.parametrize(("expiry", "expected"), [
    pytest.param("not-a-date", [], id="unreadable"),
    pytest.param(FUTURE, ["r_minor"], id="future"),
    pytest.param(None, ["r_minor"], id="absent"),
])
def test_directory_requires_a_readable_expiry_when_one_is_recorded(client, db, expiry, expected):
    if expiry is not None:
        db.guardian_links.update_one({"id": "gl"}, {"$set": {"expires_at": expiry}})
    result = rows(client, "guardian_rp")
    assert [row["id"] for row in result] == expected
