#!/usr/bin/env python3
"""Riders who came of age but whose rider row still says minor (FF-04-R013 follow-up).

Before this fix, the adulthood transition (and anything else that made a
student profile adult) left a typed ``age`` under 18, or a non-adult
``minor_status``, on the rider rows linked to that profile. With no birthdate
on the row, ``rider_access.adult_on_every_record`` reads that as minor, so the
rider stays hidden from payers' account links and from their own login.

Read-only by default: lists every rider row linked to a student profile that
is adult today (``minor_status_for_student``, in the rider's own barn) whose
row facts still say minor. Ids, barn ids and flags only: no names, emails,
birthdates or ages.

With ``--apply`` it corrects exactly the rows it listed, as a completed transition now
does (``core.adulthood._settle_rider_rows``): minor_status adult, a typed age
under 18 or unreadable replaced by the age the profile's birthdate gives
(unset if unreadable), a row's own birthdate never changed (a row whose own
birthdate says minor is reported, not changed), and an audit row per change.
The founder runs ``--apply`` against production; staging first.

    MONGO_URL=... DB_NAME=... python backend/scripts/repair_adult_rider_rows.py            # inventory
    MONGO_URL=... DB_NAME=... python backend/scripts/repair_adult_rider_rows.py --apply    # repair
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from motor.motor_asyncio import AsyncIOMotorClient  # noqa: E402

from core import adulthood  # noqa: E402
from core.mongo import mongo_client_kwargs  # noqa: E402
from core.minor_safety import MINOR_STATUS_ADULT, minor_status_for_student  # noqa: E402


def _row_says_minor(rider) -> dict:
    """Which of the row's own facts still say minor (adult_on_every_record's row checks)."""
    flags = {}
    if str(rider.get("minor_status") or "").strip().lower() not in ("", "unknown", MINOR_STATUS_ADULT):
        flags["minor_status_not_adult"] = True
    if not rider.get("birthdate") and rider.get("age") is not None and not adulthood._typed_adult(rider.get("age")):
        flags["typed_age_not_adult"] = True
    return flags


async def run(apply: bool) -> dict:
    url = os.environ["MONGO_URL"]
    client = AsyncIOMotorClient(url, **{"serverSelectionTimeoutMS": 15000, **mongo_client_kwargs(url)})
    db = client[os.environ["DB_NAME"]]
    today = adulthood.today_utc()
    now = datetime.now(timezone.utc).isoformat()
    report = {"database": os.environ["DB_NAME"], "apply": apply, "today": today.isoformat(),
              "riders_to_correct": [], "profiles_corrected": 0, "rider_ids_updated": [],
              "rider_ids_birthdate_conflict": []}
    by_profile = {}
    try:
        async for rider in db.riders.find({"student_profile_id": {"$nin": [None, ""]}}, {"_id": 0}):
            flags = _row_says_minor(rider)
            if not flags:
                continue
            profile = await db.student_profiles.find_one(
                {"id": rider["student_profile_id"], "barn_id": rider.get("barn_id")}, {"_id": 0})
            if not profile or minor_status_for_student(profile, as_of=today) != MINOR_STATUS_ADULT:
                continue  # still a minor, or not this barn's profile: nothing to correct
            report["riders_to_correct"].append({"rider_id": rider.get("id"), "barn_id": rider.get("barn_id"),
                                                "student_profile_id": profile["id"],
                                                "has_own_birthdate": bool(rider.get("birthdate")), **flags})
            by_profile.setdefault(profile["id"], (profile, []))[1].append(rider["id"])
        if apply:
            for pid, (profile, listed) in by_profile.items():
                done = await db[adulthood.COLLECTION].find_one({"student_profile_id": pid}, {"_id": 0, "id": 1})
                case = {"id": (done or {}).get("id"), "student_profile_id": pid, "barn_id": profile.get("barn_id")}
                # Only the rows listed above are written: never another barn's row on the same profile.
                result = await adulthood._settle_rider_rows(db, case, profile, today=today, now=now,
                                                            source="repair_adult_rider_rows", rider_ids=listed)
                report["profiles_corrected"] += 1
                report["rider_ids_updated"] += result["rider_ids_updated"]
                report["rider_ids_birthdate_conflict"] += result["rider_ids_birthdate_conflict"]
    finally:
        client.close()
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="correct the rows listed (default: list only)")
    args = parser.parse_args()
    print(json.dumps(asyncio.run(run(args.apply)), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
