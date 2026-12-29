"""G-179: the Owner Updates card lists each owner update in the digest email's words, so a change on either side fails here.

updates_count counts payload.owner_updates (owner_digest.build_digest_for_owner), and OwnerDigestCard.jsx draws them
as _owner_update_line prints them: update_title's two shapes, "your horse" for a missing name, then " · " and the
day as _fmt_short prints it (%b %-d, in UTC), with no date part when there is no publish time. No database.
"""
from __future__ import annotations

import pathlib
from datetime import datetime, timezone

import owner_digest
from core.owner_update_email import update_title

CARD = (pathlib.Path(__file__).resolve().parents[2] / "frontend" / "src" / "components" / "OwnerDigestCard.jsx").read_text(
    encoding="utf-8")
MARK = "\x00"


def test_both_title_shapes_are_the_cards_templates():
    for corrected in (False, True):
        shape = update_title(MARK, corrected)
        assert shape.count(MARK) == 1
        assert "`" + shape.replace(MARK, "${name}") + "`" in CARD, shape


def test_a_missing_name_reads_the_same_on_the_card():
    prefix = update_title(MARK, False).split(MARK)[0]
    fallback = update_title(None, False)[len(prefix):]
    assert fallback == "your horse"
    assert update_title(None, True) == update_title(MARK, True).replace(MARK, fallback)
    assert f'horseName || "{fallback}"' in CARD


def test_the_date_part_is_the_cards():
    title = update_title("Bella", False)
    line = owner_digest._owner_update_line({"horse_name": "Bella", "published_at": "2026-12-27T23:30:00+00:00"})
    assert line.startswith(title) and line.endswith("Dec 27")   # late on the UTC day: still that day
    separator = line[len(title):-len("Dec 27")]
    assert "`${title}" + separator + "${when}`" in CARD
    months = [owner_digest._fmt_short(datetime(2026, m, 1, tzinfo=timezone.utc)).split(" ")[0] for m in range(1, 13)]
    assert "const MONTHS = [" + ", ".join(f'"{m}"' for m in months) + "];" in CARD
    assert owner_digest._fmt_short(datetime(2026, 12, 7, tzinfo=timezone.utc)) == "Dec 7"   # no leading zero
    assert "${MONTHS[at.getUTCMonth()]} ${at.getUTCDate()}" in CARD
    assert owner_digest._owner_update_line({"horse_name": "Bella", "corrected": True}) == update_title("Bella", True)
