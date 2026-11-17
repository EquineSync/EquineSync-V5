"""FF-31-R009, F5a-1: the rule in core/ownership_period, on a fake DB (no Mongo). The routes, on the three real
owner-change paths, are in test_ff31_r009_pre_sale_owner_reads.py.

- A reader whose ownership did not begin with the horse's last change of hands keeps their reads. Only a list of the
  owners before it, recorded on the transfer row at the time (from_owner_people, or from_owner_user_id), says so.
  The people behind from_owner_id are never worked out later: that is who stands behind the record now, and using it
  to exempt someone fails open (lead, 16 Nov).
- A guardian's copy is judged as the minor it is for.
- Only owners are fenced: a lessee's reads are unchanged (FD-08).
- Fail closed: no date on the row, an unreadable stamp, a missing transfer row or an unreadable horse all hide.
"""
from __future__ import annotations

import asyncio

from core import ownership_period as period

from .test_community_help import _DB

STAMP = "2026-11-16T12:00:00+00:00"
BEFORE, AFTER = "2026-11-01T09:00:00+00:00", "2026-11-16T13:00:00+00:00"


def _db(*, owner="buyer", transfer=None, stamp=STAMP, **horse):
    db = _DB()
    row = {"id": "h", "owner_id": owner, "owner_user_id": owner, "owner_user_ids": [owner], **horse}
    if stamp:
        row.update({"ownership_transfer_last_id": "t-1", "ownership_transfer_last_at": stamp})
    db.seed("horses", [row])
    if transfer:
        collection, fields = transfer
        db.seed(collection, [{"id": "t-1", **fields}])
    return db


def _row(uid, kind, at=BEFORE, **extra):
    return {"id": uid, "horse_id": "h", "kind": kind, "created_at": at, "published_at": at, **extra}


ROWS = [_row("billing", "billing"), _row("incident", "incident"), _row("routine", "routine"),
        _row("media", "routine", legacy_source="owner_media_updates"), _row("billing-after", "billing", at=AFTER)]


def _shown(db, readers, rows=ROWS, guarded=None):
    out = asyncio.run(period.owner_updates_readable(db, rows, reader_ids=readers, guarded=guarded))
    return {r["id"] for r in out}


KEPT, FENCED = {r["id"] for r in ROWS}, {"routine", "billing-after"}


def test_a_buyer_is_fenced_and_an_earlier_owner_keeps_their_reads():
    db = _db(transfer=("horse_transfer_requests", {"from_owner_people": ["seller"], "from_owner_user_id": "seller"}))
    assert _shown(db, ["buyer"]) == FENCED
    db = _db(transfer=("horse_transfer_requests", {"from_owner_people": ["seller", "buyer"]}))
    assert _shown(db, ["buyer"]) == KEPT
    db = _db(transfer=("horse_transfer_requests", {"from_owner_people": [], "from_owner_user_id": "buyer"}))
    assert _shown(db, ["buyer"]) == KEPT


def test_from_owner_id_alone_never_exempts():
    db = _db(transfer=("horse_transfers", {"from_owner_id": "buyer"}))
    assert _shown(db, ["buyer"]) == FENCED
    # Once HLC records the earlier owners on a management note too, the list is read there.
    db = _db(transfer=("horse_transfers", {"from_owner_id": "seller", "from_owner_people": ["seller", "buyer"]}))
    assert _shown(db, ["buyer"]) == KEPT


def test_no_stamp_no_fence():
    assert _shown(_db(stamp=None), ["buyer"]) == KEPT


def test_a_guardian_copy_is_judged_as_the_minor():
    db = _db(owner="kid", transfer=("horse_transfer_requests", {"from_owner_people": ["guardian"]}))
    assert _shown(db, ["guardian"], guarded={"h": [("kid", "Ana")]}) == FENCED
    db = _db(owner="kid", transfer=("horse_transfer_requests", {"from_owner_people": ["kid"]}))
    assert _shown(db, ["guardian"], guarded={"h": [("kid", "Ana")]}) == KEPT


def test_a_reader_who_is_not_an_owner_now_is_not_fenced():
    """A lessee reads through the lease (FD-08); this fence is about owners."""
    db = _db(transfer=("horse_transfer_requests", {"from_owner_people": ["seller"]}))
    assert _shown(db, ["lessee"]) == KEPT


def test_fail_closed():
    assert _shown(_db(), ["buyer"]) == FENCED                                   # stamp, no transfer row
    db = _db(transfer=("horse_transfer_requests", {"from_owner_people": "seller"}))   # not a list
    assert _shown(db, ["buyer"]) == FENCED
    undated = [_row("billing-undated", "billing", at=None), _row("routine-undated", "routine", at=None)]
    db = _db(transfer=("horse_transfer_requests", {"from_owner_people": ["seller"]}))
    assert _shown(db, ["buyer"], rows=undated) == {"routine-undated"}
    # An unreadable stamp or horse hides every fenced-kind row, after the sale too.
    assert _shown(_db(stamp="not a date", transfer=("horse_transfer_requests", {"from_owner_people": []})),
                  ["buyer"]) == {"routine"}

    class Broken(_DB):
        def __getitem__(self, name):
            coll = super().__getitem__(name)
            if name == "horses":
                async def find_one(*_a, **_k):
                    raise RuntimeError("unreadable")
                coll.find_one = find_one
            return coll
    broken = Broken()
    assert _shown(broken, ["buyer"]) == {"routine"}


def test_legacy_media_rows_follow_the_horses_they_name():
    db = _db(transfer=("horse_transfer_requests", {"from_owner_people": ["seller"]}))
    rows = [{"id": "m-before", "data": {"horse_id": "h"}, "created_at": BEFORE},
            {"id": "m-after", "data": {"horse_id": "h"}, "created_at": AFTER},
            {"id": "m-top", "horse_id": "h", "created_at": BEFORE},
            {"id": "m-person", "data": {"owner_user_id": "seller"}, "created_at": BEFORE}]
    out = asyncio.run(period.legacy_media_readable(db, rows, reader_ids=["buyer"]))
    assert {r["id"] for r in out} == {"m-after", "m-person"}


def test_a_migrated_media_update_is_not_emailed_to_a_buyer():
    """Lead, 16 Nov: migrated legacy media are routine, so they can be emailed (per update or in the daily digest;
    digest_updates asks care_update_audience for each candidate). The legacy module still takes new rows and the
    migration can run again, keeping a row's own date, so a pre-sale row can land in a digest window after the
    sale. care_update_audience therefore applies the same rule."""
    from core import owner_update_email as oue
    db = _db(transfer=("horse_transfer_requests", {"from_owner_people": ["seller"]}), barn_id="b")
    db.seed("users", [{"id": "buyer", "role": "horse_owner", "barn_id": "b", "account_status": "active"}])
    base = {"horse_id": "h", "barn_id": "b", "status": "published", "visibility": "owner_facing"}
    media_before = {**base, "id": "m1", "kind": "routine", "legacy_source": "owner_media_updates",
                    "created_at": BEFORE, "published_at": BEFORE}
    media_after = {**media_before, "id": "m2", "created_at": AFTER, "published_at": AFTER}
    routine_before = {**base, "id": "r1", "kind": "routine", "created_at": BEFORE, "published_at": BEFORE}
    assert asyncio.run(oue.care_update_audience(db, media_before)) == []
    assert asyncio.run(oue.care_update_audience(db, media_after)) == ["buyer"]
    assert asyncio.run(oue.care_update_audience(db, routine_before)) == ["buyer"]


def test_a_horse_that_cannot_be_found_hides_every_fenced_row():
    db = _db(transfer=("horse_transfer_requests", {"from_owner_people": ["seller"]}))
    rows = [{**r, "horse_id": "gone"} for r in ROWS]
    assert _shown(db, ["buyer"], rows=rows) == {"routine"}


def test_an_owner_record_on_the_list_never_exempts_whoever_stands_behind_it_now():
    """Lead, 16 Nov 22:03Z (after HLC's #1548 review): exempt only by plain membership of the recorded list. A row can
    hold a raw owner-record id (HLC's management rows, after a failed lookup). The record is linked to the buyer now,
    but who stands behind it now is not who owned the horse at the sale, so the buyer stays fenced."""
    db = _db(transfer=("horse_transfers", {"from_owner_id": "rec-1", "from_owner_people": ["rec-1"]}))
    db.seed("owners", [{"id": "rec-1", "user_ids": ["buyer"], "user_id": "buyer", "linked_user_id": "buyer"}])
    assert _shown(db, ["buyer"]) == FENCED


def test_owner_record_links_say_who_owns_now_but_never_exempt():
    db = _db(owner="rec-1", transfer=("horse_transfers", {"from_owner_id": "seller", "from_owner_people": ["rec-1"]}))
    rows = [{"id": "m-before", "data": {"horse_id": "h"}, "created_at": BEFORE}]
    out = asyncio.run(period.legacy_media_readable(db, rows, reader_ids=["buyer"], owner_links=["rec-1"]))
    assert out == []


def test_a_guardian_reaching_a_wards_horse_is_judged_as_the_ward():
    """A parent reaches a minor owner's horse as a verified guardian (care_item_instructions.guardian_horse_ids).
    The parent is no owner, but reads for the ward: the fence is the ward's."""
    rows = [{"id": "m-before", "data": {"horse_id": "h"}, "created_at": BEFORE}]
    db = _db(owner="kid", transfer=("horse_transfer_requests", {"from_owner_people": ["parent"]}))
    out = asyncio.run(period.legacy_media_readable(db, rows, reader_ids=["parent"], guarded_horses=["h"], wards=["kid"]))
    assert out == []   # the parent's own place on the list does not count; the ward's does
    db = _db(owner="kid", transfer=("horse_transfer_requests", {"from_owner_people": ["kid"]}))
    out = asyncio.run(period.legacy_media_readable(db, rows, reader_ids=["parent"], guarded_horses=["h"], wards=["kid"]))
    assert [r["id"] for r in out] == ["m-before"]


def test_a_guardians_candidate_ward_who_does_not_own_the_horse_does_not_exempt():
    rows = [{"id": "m-before", "data": {"horse_id": "h"}, "created_at": BEFORE}]
    db = _db(owner="kid", transfer=("horse_transfer_requests", {"from_owner_people": ["other-kid"]}))
    out = asyncio.run(period.legacy_media_readable(db, rows, reader_ids=["parent"], guarded_horses=["h"],
                                                   wards=["kid", "other-kid"]))
    assert out == []


def test_a_parent_who_owns_the_horse_too_is_judged_as_themselves():
    """CodeRabbit on #1551: guardian_horse_ids also returns a horse the parent co-owns with the ward. A parent who
    owns it now is judged as themselves, so their own place on the recorded list keeps their reads."""
    rows = [{"id": "m-before", "data": {"horse_id": "h"}, "created_at": BEFORE}]
    db = _db(owner="parent", transfer=("horse_transfer_requests", {"from_owner_people": ["parent"]}),
             owner_user_ids=["parent", "kid"], secondary_owner_ids=["kid"])
    out = asyncio.run(period.legacy_media_readable(db, rows, reader_ids=["parent"], guarded_horses=["h"], wards=["kid"]))
    assert [r["id"] for r in out] == ["m-before"]
