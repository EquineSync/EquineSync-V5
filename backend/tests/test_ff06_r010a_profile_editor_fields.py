"""FF-06-R010 (a): the Edit Details page offers only fields PATCH /horses/{id} lets that person change. Its fields are
within _HORSE_EDIT_FIELDS, and the ones only barn management sends within _HORSE_MANAGER_FIELDS. Identity details
(the identity page), stall and turnout (their plans), feed (the feed plan), the photo (its own control) and the
trainer and rider assignment are left out. Read from the page's source, so a field added there that the server would
refuse or ignore fails here. No database."""
from __future__ import annotations

import re
from pathlib import Path

from core import horse_identity_authority as authority
from routes import horses

PAGE = Path(__file__).resolve().parents[2] / "frontend" / "src" / "pages" / "HorseProfileEdit.jsx"


def _keys(name: str) -> list:
    src = PAGE.read_text(encoding="utf-8")
    block = re.search(rf"export const {name} = \[(.*?)\n\];", src, re.S)
    assert block, f"{name} not found in {PAGE.name}"
    keys = re.findall(r'\{ key: "([a-z_]+)"', block.group(1))
    assert keys, f"{name} lists no fields"
    return keys


def test_every_field_is_one_the_server_lets_this_person_change():
    assert set(_keys("FIELDS")) <= horses._HORSE_EDIT_FIELDS
    assert set(_keys("MANAGER_FIELDS")) <= horses._HORSE_MANAGER_FIELDS


def test_fields_with_their_own_page_or_flow_are_not_here():
    offered = set(_keys("FIELDS")) | set(_keys("MANAGER_FIELDS"))
    assert not offered & set(authority.FIELDS)
    assert not offered & {"stall", "turnout_group", "turnout_schedule", "feed_plan", "photo_url", "trainer_id", "rider_id"}
