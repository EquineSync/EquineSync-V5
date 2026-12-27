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
        # As the writers record a finished change (lead, 17 Nov): the horse, the status and the date that dates it.
        collection, fields = transfer
        status, at = ("accepted", "accepted_at") if collection == "horse_transfer_requests" else ("completed", "created_at")
        db.seed(collection, [{"id": "t-1", "horse_id": "h", "status": status, at: stamp, **fields}])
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
    db = _db(transfer=("horse_transfer_requests", {"from_owner_people": ["seller"], "to_owner_user_id": "buyer"}),
             barn_id="b")   # the sale names its buyer, as every writer records it
    db.seed("users", [{"id": "buyer", "role": "horse_owner", "barn_id": "b", "account_status": "active"}])
    base = {"horse_id": "h", "barn_id": "b", "status": "published", "visibility": "owner_facing"}
    media_before = {**base, "id": "m1", "kind": "routine", "legacy_source": "owner_media_updates",
                    "created_at": BEFORE, "published_at": BEFORE}
    media_after = {**media_before, "id": "m2", "created_at": AFTER, "published_at": AFTER}
    routine_before = {**base, "id": "r1", "kind": "routine", "created_at": BEFORE, "published_at": BEFORE}
    assert asyncio.run(oue.care_update_audience(db, media_before)) == []
    assert asyncio.run(oue.care_update_audience(db, media_after)) == ["buyer"]
    # FF-11-R005 (the lead, 6 Dec 2026: FF11-1 "rules out showing earlier updates to a later owner"): a routine
    # update from before the sale is no longer emailed to the buyer either.
    assert asyncio.run(oue.care_update_audience(db, routine_before)) == []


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


T1, T2 = "2026-06-01T12:00:00+00:00", STAMP          # an older management note, then the last change of hands
BEFORE_T1, BETWEEN = "2026-05-01T09:00:00+00:00", "2026-09-01T09:00:00+00:00"


def _two_sales(*, t1_people=None):
    """H: Olive's until T1 (a management note to owner record R, no list unless given), then R's, then Sam's from T2
    (a staged acceptance whose list names Sam: he stood behind R at that sale)."""
    db = _DB()
    db.seed("horses", [{"id": "h", "owner_id": "sam", "owner_user_id": "sam", "owner_user_ids": ["sam"],
                        "ownership_transfer_last_id": "t-2", "ownership_transfer_last_at": T2}])
    t1 = {"id": "t-1", "horse_id": "h", "status": "completed", "created_at": T1, "from_owner_id": "olive"}
    if t1_people is not None:
        t1["from_owner_people"] = t1_people
    db.seed("horse_transfers", [t1])
    db.seed("horse_transfer_requests", [{"id": "t-2", "horse_id": "h", "status": "accepted", "accepted_at": T2,
                                         "from_owner_people": ["rec-r", "sam"]}])
    return db


SALES_ROWS = [_row("billing-before-t1", "billing", at=BEFORE_T1), _row("billing-between", "billing", at=BETWEEN),
              _row("routine-before-t1", "routine", at=BEFORE_T1), _row("billing-after", "billing", at=AFTER)]


def test_an_owner_who_continued_through_the_last_sale_is_fenced_at_the_sale_their_ownership_began():
    """Independent review of #1551: exemption at the last transfer must not open rows from before an earlier sale the
    reader was no part of. Walk back to the newest recorded change whose list does not name the reader."""
    assert _shown(_two_sales(), ["sam"], rows=SALES_ROWS) == {"billing-between", "routine-before-t1", "billing-after"}
    # On every recorded list: an owner before every recorded change, so no fence.
    assert _shown(_two_sales(t1_people=["olive", "sam"]), ["sam"], rows=SALES_ROWS) == {r["id"] for r in SALES_ROWS}


def test_an_unreadable_history_fails_closed_to_the_last_sale():
    db = _two_sales()
    coll = db["horse_transfers"]

    def find(*_a, **_k):
        raise RuntimeError("unreadable")
    coll.find = find
    assert _shown(db, ["sam"], rows=SALES_ROWS) == {"routine-before-t1", "billing-after"}


def test_a_stamp_id_with_no_stamp_date_hides_fenced_rows():
    db = _db(transfer=("horse_transfer_requests", {"from_owner_people": ["seller"]}), stamp=None,
             ownership_transfer_last_id="t-1")
    assert _shown(db, ["buyer"]) == {"routine"}


def test_dates_are_read_whatever_their_form():
    from datetime import datetime, timezone
    db = _db(transfer=("horse_transfer_requests", {"from_owner_people": ["seller"]}))
    rows = [_row("dt-after", "billing", at=None, created_at=datetime(2026, 11, 16, 13, 0, tzinfo=timezone.utc)),
            _row("z-after", "billing", at="2026-11-16T13:00:00Z"),
            _row("naive-before", "billing", at="2026-11-01T09:00:00")]
    assert _shown(db, ["buyer"], rows=rows) == {"dt-after", "z-after"}


def test_a_row_written_before_the_sale_and_published_after_stays_the_sellers():
    db = _db(transfer=("horse_transfer_requests", {"from_owner_people": ["seller"]}))
    rows = [{"id": "late", "horse_id": "h", "kind": "billing", "created_at": BEFORE, "published_at": AFTER}]
    assert _shown(db, ["buyer"], rows=rows) == set()


def test_an_undated_change_in_the_history_fails_closed_to_the_last_sale():
    db = _two_sales()
    db["horse_transfers"].rows[0]["created_at"] = None
    assert _shown(db, ["sam"], rows=SALES_ROWS) == {"routine-before-t1", "billing-after"}


def test_a_history_past_the_cap_fails_closed_to_the_last_sale(monkeypatch):
    """Lead, 17 Nov 01:18Z: the walk is bounded. Past the cap it is not read on, and the fence stays at the last sale."""
    monkeypatch.setattr(period, "HISTORY_CAP", 2)
    db = _two_sales()
    db.seed("horse_transfers", [{"id": "t-0", "horse_id": "h", "status": "completed", "created_at": "2026-01-01T00:00:00+00:00",
                                 "from_owner_id": "someone"}])
    assert _shown(db, ["sam"], rows=SALES_ROWS) == {"routine-before-t1", "billing-after"}
    monkeypatch.setattr(period, "HISTORY_CAP", 3)   # within the cap, the walk cuts at T1 as before
    assert _shown(_two_sales(), ["sam"], rows=SALES_ROWS) == {"billing-between", "routine-before-t1", "billing-after"}


def test_the_cut_is_at_the_newest_sale_that_does_not_name_the_reader():
    """Three recorded sales, the two older ones naming nobody: the cut is at T1, the newest one that does not name
    Sam, so a row between T0 and T1 stays fenced too."""
    db = _two_sales()
    db.seed("horse_transfers", [{"id": "t-0", "horse_id": "h", "status": "completed", "created_at": "2026-01-01T00:00:00+00:00",
                                 "from_owner_id": "someone"}])
    rows = SALES_ROWS + [_row("billing-t0-t1", "billing", at="2026-03-01T09:00:00+00:00")]
    assert _shown(db, ["sam"], rows=rows) == {"billing-between", "routine-before-t1", "billing-after"}


def test_an_unreadable_last_sale_date_fences_even_a_reader_on_every_list():
    """CodeRabbit on #1551: an unreadable latest stamp must not let the walk read every change and open the rows."""
    db = _two_sales(t1_people=["olive", "sam"])
    db.horses.rows[0]["ownership_transfer_last_at"] = "not a date"
    assert _shown(db, ["sam"], rows=SALES_ROWS) == {"routine-before-t1"}


def test_each_identity_continues_through_the_history_on_its_own():
    """CodeRabbit on #1551: a guardian's copy for two wards. Ann is on the last sale's list only and Ben on the older
    one only. Neither owned the horse across both sales, so one must not carry the other back past T1."""
    db = _two_sales()
    db.horses.rows[0].update({"owner_user_ids": ["ann", "ben"], "owner_user_id": "ann", "owner_id": "ann"})
    db["horse_transfer_requests"].rows[0]["from_owner_people"] = ["ann"]
    db["horse_transfers"].rows[0]["from_owner_people"] = ["ben"]
    rows = [{**r} for r in SALES_ROWS]
    out = asyncio.run(period.owner_updates_readable(db, rows, reader_ids=["guardian"],
                                                    guarded={"h": [("ann", "Ann"), ("ben", "Ben")]}))
    assert {r["id"] for r in out} == {"billing-between", "routine-before-t1", "billing-after"}


def test_a_copy_for_several_wards_reads_what_one_ward_may_read_on_their_own():
    """Ann owned through T1 and T2 (named on both lists), Ben only through T2. Ann may read what was written between
    T0 and T1 on her own, so the copy for both shows it; it shows nothing from before T0."""
    db = _two_sales()
    db.horses.rows[0].update({"owner_user_ids": ["ann", "ben"], "owner_user_id": "ann", "owner_id": "ann"})
    db["horse_transfer_requests"].rows[0]["from_owner_people"] = ["ann", "ben"]
    db["horse_transfers"].rows[0]["from_owner_people"] = ["ann"]
    db.seed("horse_transfers", [{"id": "t-0", "horse_id": "h", "status": "completed",
                                 "created_at": "2026-01-01T00:00:00+00:00", "from_owner_id": "someone"}])
    rows = [_row("billing-before-t0", "billing", at="2025-12-01T09:00:00+00:00"),
            _row("billing-t0-t1", "billing", at="2026-03-01T09:00:00+00:00"), _row("billing-after", "billing", at=AFTER)]
    out = asyncio.run(period.owner_updates_readable(db, rows, reader_ids=["guardian"],
                                                    guarded={"h": [("ann", "Ann"), ("ben", "Ben")]}))
    assert {r["id"] for r in out} == {"billing-t0-t1", "billing-after"}


def test_a_copy_for_several_wards_is_unfenced_when_one_ward_owned_throughout():
    """Ann is on every recorded list (an owner before every change); Ben joined at T2's list only. Ann may read it all
    on her own, so the copy for both shows it all."""
    db = _two_sales(t1_people=["olive", "ann"])
    db.horses.rows[0].update({"owner_user_ids": ["ann", "ben"], "owner_user_id": "ann", "owner_id": "ann"})
    db["horse_transfer_requests"].rows[0]["from_owner_people"] = ["ann", "ben"]
    rows = [{**r} for r in SALES_ROWS]
    out = asyncio.run(period.owner_updates_readable(db, rows, reader_ids=["guardian"],
                                                    guarded={"h": [("ann", "Ann"), ("ben", "Ben")]}))
    assert {r["id"] for r in out} == {r["id"] for r in SALES_ROWS}


def test_a_guardian_reaching_a_horse_a_ward_owns_through_a_record_is_fenced_at_the_last_sale():
    """Follow-up review of #1551: guardian_horse_ids also admits a horse a ward owns through an owner record. No ward
    is then named on the owner fields, which must fence at the last change, not open everything."""
    rows = [{"id": "m-before", "data": {"horse_id": "h"}, "created_at": BEFORE},
            {"id": "m-after", "data": {"horse_id": "h"}, "created_at": AFTER}]
    db = _db(owner="rec-k", transfer=("horse_transfers", {"from_owner_id": "olive"}))
    out = asyncio.run(period.legacy_media_readable(db, rows, reader_ids=["parent"], guarded_horses=["h"], wards=["kid"]))
    assert [r["id"] for r in out] == ["m-after"]


def test_the_walk_still_runs_with_exactly_the_cap_of_changes(monkeypatch):
    monkeypatch.setattr(period, "HISTORY_CAP", 2)   # _two_sales records exactly two changes
    assert _shown(_two_sales(), ["sam"], rows=SALES_ROWS) == {"billing-between", "routine-before-t1", "billing-after"}



# --- the lead's full read of #1551 (17 Nov) ---------------------------------------------------------------------------

def test_a_stamped_change_the_walk_cannot_find_fences_at_the_last_sale():
    """A: the stamped row carries another horse id (a merge) or no status: the walk must not read "every list names
    the reader" from an empty history."""
    db = _db(transfer=("horse_transfer_requests", {"from_owner_people": ["seller", "buyer"], "horse_id": "h-old"}))
    assert _shown(db, ["buyer"]) == FENCED
    db = _db(transfer=("horse_transfer_requests", {"from_owner_people": ["seller", "buyer"], "status": None}))
    assert _shown(db, ["buyer"]) == FENCED


def test_a_horse_with_a_transfer_row_the_walk_cannot_date_fences_at_the_last_sale():
    """CHECK: a row with no status (an older row) may be a sale the walk would miss; fail closed."""
    db = _two_sales()
    db.seed("horse_transfers", [{"id": "t-old", "horse_id": "h", "created_at": "2026-02-01T00:00:00+00:00",
                                 "from_owner_id": "someone"}])
    assert _shown(db, ["sam"], rows=SALES_ROWS) == {"routine-before-t1", "billing-after"}


def test_a_reader_id_that_is_not_a_string_fails_closed():
    """B: user.get("id") can be None; that reader is never taken for a non-owner."""
    db = _db(transfer=("horse_transfer_requests", {"from_owner_people": ["seller"]}))
    assert _shown(db, [None]) == {"routine"}
    assert _shown(db, ["buyer", ""]) == {"routine"}
    out = asyncio.run(period.legacy_media_readable(db, [{"id": "m", "data": {"horse_id": "h"}, "created_at": AFTER}],
                                                   reader_ids=[None], owner_links=["buyer"]))
    assert out == []


def test_an_unreadable_created_at_is_undated_whatever_published_at_says():
    """C: rule 2 dates a row by its creation; an unreadable one is undated, so fenced."""
    db = _db(transfer=("horse_transfer_requests", {"from_owner_people": ["seller"]}))
    rows = [{"id": "garbled", "horse_id": "h", "kind": "billing", "created_at": "garbled", "published_at": AFTER}]
    assert _shown(db, ["buyer"], rows=rows) == set()


def test_a_legacy_row_migrated_without_its_date_stays_undated():
    """D: the migration gave an undated legacy row the run's time as created_at, so a pre-sale row migrated after a
    sale read as post-sale. The migrated row keeps the legacy date (or none) and the fence reads that."""
    from datetime import datetime, timezone
    from core import launch_migrations as lm
    after_sale = datetime(2026, 11, 17, 6, 0, tzinfo=timezone.utc)
    undated = lm.owner_update_from_legacy({"id": "omu-x", "barn_id": "b", "data": {"caption": "Bath"}}, "h", after_sale)
    dated = lm.owner_update_from_legacy({"id": "omu-y", "barn_id": "b", "created_at": AFTER, "data": {"caption": "Ride"}},
                                        "h", after_sale)
    assert undated["legacy_created_at"] is None and dated["legacy_created_at"] == AFTER
    db = _db(transfer=("horse_transfer_requests", {"from_owner_people": ["seller"]}))
    rows = [{**undated, "id": "undated"}, {**dated, "id": "dated-after"}]
    assert _shown(db, ["buyer"], rows=rows) == {"dated-after"}


def test_transfers_that_never_finished_are_not_changes_of_hands():
    """A pending or declined transfer is not a change of hands: the walk passes over it (it has no date to give)."""
    db = _two_sales(t1_people=["olive", "sam"])
    db.seed("horse_transfer_requests", [{"id": "t-pending", "horse_id": "h", "status": "pending_acceptance"},
                                        {"id": "t-declined", "horse_id": "h", "status": "declined"}])
    assert _shown(db, ["sam"], rows=SALES_ROWS) == {r["id"] for r in SALES_ROWS}


def test_an_owner_record_on_the_horse_counts_only_when_it_is_of_the_horses_own_barn():
    """#1888, the lead's ruling on 4015cd75 (item 1): cut_for resolves an owner record named on the horse to the people
    linked to it now, as the readers of an owner update read a record (core/leasee_grants.people_named_here): a record
    of the horse's own barn. Then the buyer behind it owns the horse now and is fenced at the last change. A record of
    another barn names no one here, and a horse with no barn reads no record, even one that has no barn either (the
    fresh review of 1b928830, finding 4), so its person is no owner and reads as before (a lessee, FD-08)."""
    for horse_barn, record_barn, expected in (("barn", "barn", STAMP), ("barn", "other-barn", None), (None, None, None)):
        db = _db(owner="rec-1", transfer=("horse_transfers", {"from_owner_id": "seller"}),
                 **({"barn_id": horse_barn} if horse_barn else {}))
        db.seed("owners", [{"id": "rec-1", "user_ids": ["buyer"], **({"barn_id": record_barn} if record_barn else {})}])
        assert asyncio.run(period.cut_for(db, ["buyer"], "h")) == expected, (horse_barn, record_barn)


def test_a_ward_who_owns_through_a_record_is_judged_as_themselves():
    """#1888, the lead's ruling on 4015cd75 (item 1), for each ward a guardian reads for: kid owns h through an owner
    record of its barn (no ward named on the owner fields) and was on the last sale's list. Judged as kid, who owned
    the horse before that change too, the guardian's copy keeps what was written before it. The control: kid not on
    the list is fenced at the last change."""
    rows = [{"id": "m-before", "data": {"horse_id": "h"}, "created_at": BEFORE}]
    for listed, expected in ((["kid"], ["m-before"]), (["olive"], [])):
        db = _db(owner="rec-k", barn_id="barn", transfer=("horse_transfer_requests", {"from_owner_people": listed}))
        db.seed("owners", [{"id": "rec-k", "barn_id": "barn", "linked_user_id": "kid"}])
        out = asyncio.run(period.legacy_media_readable(db, rows, reader_ids=["parent"], guarded_horses=["h"], wards=["kid"]))
        assert [r["id"] for r in out] == expected, listed



def test_a_horse_never_sold_is_unfenced_before_any_owner_record_is_read():
    """The fresh review of ed8b7a82 (finding 2): with no change of hands recorded nobody is fenced, so cut_for answers
    that before it reads owner records. An owner record it could not read then hides nothing on a horse never sold.
    The control: once the horse has changed hands, the same unreadable record fails closed."""
    def unreadable(*_args, **_kwargs):
        raise RuntimeError("owner records unreadable")
    for stamp, expected in ((None, None), (STAMP, period.EVERY_ROW)):
        db = _db(owner="rec-1", stamp=stamp, barn_id="barn", transfer=("horse_transfers", {"from_owner_id": "seller"}) if stamp else None)
        db["owners"].find = unreadable
        assert asyncio.run(period.cut_for(db, ["les"], "h")) == expected, stamp
