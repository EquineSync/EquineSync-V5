"""FU-HLC-01: with the switch off, ``links_for`` gives no link even for a photo that is current.

test_media_attachments.py asks ``links_for`` with the switch off while the photo is only pending, which it would not
link with the switch on either. Here the photo is confirmed first: the link is there with the switch on, and the
switch alone takes it away. Real MongoDB and the in-memory store, through test_media_attachments.py's ``world``.
"""
from __future__ import annotations

import test_media_attachments as mt
from core import media_attachments as ma

world = mt.world


def test_with_the_switch_off_a_current_photo_has_no_link(world):
    async def scenario(db, store):
        intent = await mt._uploaded(db, store)
        await ma.confirm(db, mt.ANN, mt.SPEC, "w-1", intent["media_id"])
        assert set(await ma.links_for(db, mt.SPEC, ["w-1"], "display")) == {"w-1"}
        mt.SWITCH["on"] = False
        rows = await mt._rows(db)
        assert await ma.links_for(db, mt.SPEC, ["w-1"], "display") == {}
        assert await mt._rows(db) == rows
    world(scenario)
