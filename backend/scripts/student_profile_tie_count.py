#!/usr/bin/env python3
"""Read-only count: stored student profile ids on rider records and lessons, by whether each names a current profile in
its row's barn, and by who made each row (issue #1736, step 3).

From #1736 on, a rider record's ``student_profile_id`` and a lesson's own are checked when they are written: the writer
must be barn management, and the profile must exist, must not have ended, and must be in the record's barn
(core/student_profile_ties.py). Rows written before then were stored as given, and a trainer could write them. This
script tells the lead, per barn, how many stored ids name no current profile in their row's barn as they are stored,
and who made the rows that carry them, before anything is decided about them. It writes nothing and has no apply step.

LEAD-RUN, on staging first, with the read-only connection from 1Password: never put it on a command line. It imports
no app code and runs under ``python -I``. It reads four collections, ``student_profiles``, ``users`` (id, barn id and
role only), ``riders`` and ``lessons``, and never prints names, person ids or profile ids: only barn ids and counts.

Per barn, for ``riders`` and for ``lessons``, each row whose ``student_profile_id`` is set (anything but None and "")
counts in ``tied`` and in exactly one of the next five, as the value is stored:
- ``stands``: a profile with that id is in the row's barn and has not ended;
- ``profile_missing``: no profile has that id;
- ``profile_other_barn``: the profile is in another barn (a row naming no barn counts here: it is in no profile's barn);
- ``profile_ended``: the profile is in the row's barn but has ended (deleted, archived, or a status of deleted,
  archived or inactive: core/rider_access.is_live_record, copied here);
- ``malformed``: a string with spaces around it, or of only spaces: the readers that decide a tie
  (core/child_rider_trainers, core/rider_access) match ids exactly and drop only None and "", so there such a value ties
  nothing, and beside another record's real id it breaks that tie (the staff rider profile's guardian list is one
  reader that trims: it shows a padded id's profile's guardians); or not a string at all, which a reader may match (an
  equality query matches an array's element) or fail on. #1736's check trims a new id, and reads one of only spaces as
  no tie.

The same rows count again, each in exactly one of four, by who made the row (``created_by`` on a rider record,
``created_by_user_id`` on a lesson since #1745). In the code on main ``bde4e079`` only a row's creation writes its tie,
and an approved request's lesson is made by its approver; so, for rows written under that code, the maker is who wrote
the tie through the app. The role they held then is not kept: it is read from the role on their user record now,
whether or not that account can still sign in. So these say which rows to look at, not what a maker could do when they
wrote the tie:
- ``maker_management_now``: the maker's home barn is the row's barn and their role there is admin, barn owner or barn
  manager;
- ``maker_other_now``: the maker's home barn is the row's barn, in any other role (a trainer among them);
- ``maker_not_home_here``: no user record has that id (one from elsewhere, or a record removed outside the app), or
  the maker's home barn is another (a guest member counts here: memberships are not read). An account deleted in the
  app keeps its record, its role and its barn (core/account_lifecycle), and counts by them like any other;
- ``maker_not_recorded``: the row names no maker (rider records before their maker was kept, lessons before #1745).

``stands_maker_other_now``, ``stands_maker_not_home_here`` and ``stands_maker_not_recorded`` are on top of those: the
rows whose profile ``stands``, by their maker, where that maker is not management now. Only ``stands_maker_other_now``
is known to hold ties the role half of the check would refuse today (a maker at home in this barn, in another role).
``stands_maker_not_home_here`` may hold some too, unjudged: a guest member's role in a barn comes from their membership
there, which is not read. A maker not recorded cannot be judged. Beside the profile
counts, the ties the role half is known to refuse, whatever their profile, are in ``maker_other_now``.
"""
from __future__ import annotations

import json
import os
import sys
import warnings
from collections import defaultdict

OUTCOMES = ("stands", "profile_missing", "profile_other_barn", "profile_ended", "malformed")
MAKER_OUTCOMES = ("maker_management_now", "maker_other_now", "maker_not_home_here", "maker_not_recorded")
STANDS_BY_MAKER = ("stands_maker_other_now", "stands_maker_not_home_here", "stands_maker_not_recorded")
COUNTS = ("tied", *OUTCOMES, *MAKER_OUTCOMES, *STANDS_BY_MAKER)
COLLECTIONS = ("riders", "lessons")
ENDED_STATUSES = ("deleted", "archived", "inactive")   # core/rider_access._ENDED_PROFILE; a test keeps the two equal
MANAGEMENT_ROLES = ("admin", "barn_owner", "barn_manager")   # core/barn_scope.BARN_MANAGEMENT_ROLES; a test keeps them equal
MAKER_FIELDS = {"riders": "created_by", "lessons": "created_by_user_id"}
HOME_BARN_WHEN_UNSET = "primary"   # core/tenancy.resolve_barn_id


def _key(value):
    return value if isinstance(value, str) and value else None


def ended(profile):
    return bool(profile.get("deleted_at") or profile.get("archived_at")
                or str(profile.get("status") or "").strip().lower() in ENDED_STATUSES)


def outcome(row, profiles):
    value = row.get("student_profile_id")
    if not isinstance(value, str) or value != value.strip():
        return "malformed"
    profile = profiles.get(value)
    if profile is None:
        return "profile_missing"
    barn = _key(row.get("barn_id"))
    if not barn or _key(profile.get("barn_id")) != barn:
        return "profile_other_barn"
    return "profile_ended" if ended(profile) else "stands"


def maker(row, field, people):
    person = people.get(_key(row.get(field)))
    if not _key(row.get(field)):
        return "maker_not_recorded"
    barn = _key(row.get("barn_id"))
    if person is None or not barn or (_key(person.get("barn_id")) or HOME_BARN_WHEN_UNSET) != barn:
        return "maker_not_home_here"
    role = str(person.get("role") or "").strip().lower()
    return "maker_management_now" if role in MANAGEMENT_ROLES else "maker_other_now"


def count(db):
    profiles = {row["id"]: row for row in db.student_profiles.find(
        {}, {"_id": 0, "id": 1, "barn_id": 1, "deleted_at": 1, "archived_at": 1, "status": 1}) if _key(row.get("id"))}
    people = {row["id"]: row for row in db.users.find({}, {"_id": 0, "id": 1, "barn_id": 1, "role": 1}) if _key(row.get("id"))}
    out = defaultdict(lambda: {name: dict.fromkeys(COUNTS, 0) for name in COLLECTIONS})
    for name in COLLECTIONS:
        for row in getattr(db, name).find({}, {"_id": 0, "barn_id": 1, "student_profile_id": 1, MAKER_FIELDS[name]: 1}):
            value = row.get("student_profile_id")
            if value is None or value == "":
                continue
            counts = out[_key(row.get("barn_id")) or "unknown"][name]
            counts["tied"] += 1
            profile, made_by = outcome(row, profiles), maker(row, MAKER_FIELDS[name], people)
            counts[profile] += 1
            counts[made_by] += 1
            if profile == "stands" and made_by != "maker_management_now":
                counts["stands_" + made_by] += 1
    return {"barns": {barn: counts for barn, counts in sorted(out.items())},
            "totals": {name: {k: sum(c[name][k] for c in out.values()) for k in COUNTS} for name in COLLECTIONS}}


def main() -> int:
    from pymongo import MongoClient
    url, name = os.environ.get("MONGO_URL"), os.environ.get("DB_NAME")
    if not url or not name:
        print("Set MONGO_URL and DB_NAME", file=sys.stderr)
        return 2
    client = None
    try:  # a client parses the URL and can quote part of it: reported by type only
        with warnings.catch_warnings():  # pymongo warns about a bad URL option by quoting its value
            warnings.simplefilter("ignore")
            client = MongoClient(url, serverSelectionTimeoutMS=5000)
        print(json.dumps(count(client[name]), indent=2, sort_keys=True))
    except Exception as exc:  # never echo a value
        print(f"Count failed: {type(exc).__name__}", file=sys.stderr)
        return 1
    finally:
        if client is not None:
            client.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
